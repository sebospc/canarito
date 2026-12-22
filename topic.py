#!/usr/bin/env python3
"""Receives Google's earthquake alerts with no Android: an anonymous checkin, then one push
connection (MCS) that subscribes to the map cells of the places to cover.

    topic.py listen --place home:4.711,-74.072 --place parents:6.25,-75.56
    topic.py status
    topic.py decode FILE.b64

A phone does the same: Play Services turns its location into an S2 level-8 cell (about 38 km)
and logs in to mtalk.google.com with the topic "ea.<cell>". Google publishes each alert to
the cells its area touches. Nothing here is documented by Google, so it can stop working
with no error: everything that arrives is kept raw, to compare with a real receptor.

The protocol (checkin, MCS framing, the topic field and the alert layout) follows
quake-alert-listener, MIT, Copyright (c) 2026 Juanipis & Contributors, and Chromium's GCM
client. The S2 cell code is adapted from it. Its licence: docs/licenses/quake-alert-listener.txt
"""
import argparse
import base64
import collections
import hashlib
import json
import math
import os
import random
import socket
import ssl
import struct
import sys
import threading
import time
import urllib.request
from pathlib import Path

import appserver

HOME = Path(os.environ.get("CANARITO_HOME", Path.home() / ".canarito")) / "topic"
CHECKIN_URL = "https://android.clients.google.com/checkin"
MCS_HOST = "mtalk.google.com"
MCS_PORTS = (5228, 443)  # 443 for networks that block 5228, as Chrome does
MCS_VERSION = 41
TAG_PING, TAG_ACK, TAG_LOGIN, TAG_LOGIN_RESPONSE, TAG_CLOSE, TAG_IQ, TAG_DATA = 0, 1, 2, 3, 4, 7, 8
CONTROL_CATEGORY = "com.google.android.gsf.gtalkservice"
# A real Play Services sends its own cell and 3 decoys. 4 is the only count known to be normal.
TOPICS_PER_IDENTITY = 4
# A test size: one login delivered on its 11th topic, the limit above that is not known.
WIDE_TOPICS = 50
HEARTBEAT_S = 120
HEARTBEAT_ACK_TIMEOUT_S = 60
CHECKIN_INTERVAL_S = 2 * 24 * 3600
CHECKIN_MIN_INTERVAL_S = 12 * 3600
MAX_FRAME_BYTES = 4 * 1024 * 1024
# A refused login gets a new identity. More than this a day means something else is wrong.
NEW_IDENTITIES_PER_DAY = 3
ALERT_TYPES = {1: "public_alert", 2: "sos_alert", 5: "earthquake"}
ALERT_MODES = {0: "live", 1: "silent", 2: "test", 3: "live"}
CONTOUR_MMI = {1: "5+", 2: "4", 3: "3"}


LOG_LOCK = threading.Lock()


def log(message):
    # One write under a lock: print() with several arguments writes them one by one, and the
    # listener threads ran two lines together in listen.log (alert 8fae3, 8-Dec-2026).
    with LOG_LOCK:
        sys.stdout.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}\n")
        sys.stdout.flush()


# ---------------------------------------------------------------- protobuf, schema-less

def varint(number):
    number &= (1 << 64) - 1
    out = bytearray()
    while number > 0x7F:
        out.append(number & 0x7F | 0x80)
        number >>= 7
    out.append(number)
    return bytes(out)


def read_varint(data, position):
    """(value, next position), or None when the buffer ends inside the varint."""
    value = 0
    for shift in range(0, 70, 7):
        if position >= len(data):
            return None
        byte = data[position]
        position += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, position
    raise ValueError("varint longer than 10 bytes")


def f_varint(tag, value):
    return varint(tag << 3) + varint(value)


def f_bytes(tag, value):
    return varint(tag << 3 | 2) + varint(len(value)) + value


def f_text(tag, value):
    return f_bytes(tag, value.encode())


def f_fixed64(tag, value):
    return varint(tag << 3 | 1) + struct.pack("<Q", value & 0xFFFFFFFFFFFFFFFF)


def parse(data):
    """{tag: [(wire type, value), ...]}. Truncated input returns what was read so far."""
    fields = {}
    position = 0
    try:
        while position < len(data):
            key, position = read_varint(data, position) or (None, len(data))
            if key is None:
                break
            tag, wire = key >> 3, key & 7
            if wire == 0:
                value, position = read_varint(data, position) or (None, len(data))
                if value is None:
                    break
            elif wire in (1, 5):
                size = 8 if wire == 1 else 4
                if position + size > len(data):
                    break
                value = data[position:position + size]
                position += size
            elif wire == 2:
                size, position = read_varint(data, position) or (None, len(data))
                if size is None or position + size > len(data):
                    break
                value = bytes(data[position:position + size])
                position += size
            else:
                break
            fields.setdefault(tag, []).append((wire, value))
    except ValueError:
        pass
    return fields


def first(fields, tag, wire=None):
    for found_wire, value in fields.get(tag, ()):
        if wire is None or found_wire == wire:
            return value
    return None


def message(fields, tag):
    return parse(first(fields, tag, 2) or b"")


def text(fields, tag):
    raw = first(fields, tag, 2)
    return raw.decode("utf-8", "replace") if raw is not None else None


def number(fields, tag):
    """A double, a float or an integer field as a Python number."""
    for wire, value in fields.get(tag, ()):
        if wire == 1:
            return struct.unpack("<d", value)[0]
        if wire == 5:
            return struct.unpack("<f", value)[0]
        if wire == 0:
            return value - (1 << 64) if value >> 63 else value
    return None


def timestamp(fields, tag):
    """A protobuf Timestamp {1 seconds, 2 nanos} as epoch seconds."""
    stamp = message(fields, tag)
    seconds = number(stamp, 1)
    return seconds + (number(stamp, 2) or 0) / 1e9 if seconds else None


def tree(data, depth=0):
    """A readable dump of an unknown message, like `protoc --decode_raw`."""
    lines = []
    for tag, values in parse(data).items():
        for wire, value in values:
            pad = "  " * depth
            if wire == 0:
                lines.append(f"{pad}{tag}: {value}")
            elif wire == 1:
                lines.append(f"{pad}{tag}: {struct.unpack('<d', value)[0]!r} (fixed64 {struct.unpack('<Q', value)[0]})")
            elif wire == 5:
                lines.append(f"{pad}{tag}: {struct.unpack('<f', value)[0]!r} (fixed32)")
            else:
                inner = parse(value)
                # Text and nested messages share a wire type: a message must consume every byte.
                nested = inner and sum(len(v) for v in inner.values()) and _reencodes(value, inner)
                printable = value.isascii() and value.decode("ascii", "replace").isprintable()
                if nested and not (printable and len(value) < 4):
                    lines.append(f"{pad}{tag} {{")
                    lines.extend(tree(value, depth + 1))
                    lines.append(f"{pad}}}")
                elif printable:
                    lines.append(f"{pad}{tag}: {value.decode()!r}")
                else:
                    lines.append(f"{pad}{tag}: <{len(value)} bytes> {value[:24].hex()}")
    return lines


def _reencodes(data, fields):
    position = 0
    while position < len(data):
        key = read_varint(data, position)
        if key is None or key[0] >> 3 not in fields or key[0] >> 3 == 0:
            return False
        tag_wire, position = key
        wire = tag_wire & 7
        if wire == 0:
            step = read_varint(data, position)
            if step is None:
                return False
            position = step[1]
        elif wire == 1:
            position += 8
        elif wire == 5:
            position += 4
        elif wire == 2:
            step = read_varint(data, position)
            if step is None:
                return False
            position = step[1] + step[0]
        else:
            return False
    return position == len(data)


# ---------------------------------------------------------------- S2 cell of a place

_LOOKUP_BITS, _SWAP, _INVERT = 4, 1, 2
_LOOKUP_POS = [0] * 1024
_POS_TO_IJ = [[0, 1, 3, 2], [0, 2, 3, 1], [3, 2, 0, 1], [3, 1, 0, 2]]
_POS_TO_ORIENTATION = [_SWAP, 0, 0, _SWAP | _INVERT]


def _fill_lookup(level, i, j, start_orientation, position, orientation):
    if level == _LOOKUP_BITS:
        _LOOKUP_POS[(((i << _LOOKUP_BITS) + j) << 2) + start_orientation] = (position << 2) + orientation
        return
    for index, ij in enumerate(_POS_TO_IJ[orientation]):
        _fill_lookup(level + 1, (i << 1) + (ij >> 1), (j << 1) + (ij & 1), start_orientation,
                     (position << 2) + index, orientation ^ _POS_TO_ORIENTATION[index])


for _orientation in range(4):
    _fill_lookup(0, 0, 0, _orientation, 0, _orientation)


def cell_token(lat, lon, level=8):
    """The S2 cell token of a place. Level 8 (about 38 km) is what Play Services subscribes to."""
    phi, theta = math.radians(max(-90.0, min(90.0, lat))), math.radians((lon + 180.0) % 360.0 - 180.0)
    x, y, z = math.cos(phi) * math.cos(theta), math.cos(phi) * math.sin(theta), math.sin(phi)
    point = (x, y, z)
    face = max(range(3), key=lambda axis: abs(point[axis]))
    if point[face] < 0:
        face += 3
    # Divide by the face's own axis only, the longest one: on the equator or at longitude 0 another one is 0.
    u, v = (side / point[face % 3] for side in ((y, z), (-x, z), (-x, -y), (z, y), (z, -x), (-y, -x))[face])

    def to_ij(coordinate):
        s = 0.5 * math.sqrt(1 + 3 * coordinate) if coordinate >= 0 else 1 - 0.5 * math.sqrt(1 - 3 * coordinate)
        return max(0, min((1 << 30) - 1, int(math.floor((1 << 30) * s))))

    i, j = to_ij(u), to_ij(v)
    cell = face << 60
    bits = face & _SWAP
    mask = (1 << _LOOKUP_BITS) - 1
    for k in range(7, -1, -1):
        bits += ((i >> (k * _LOOKUP_BITS)) & mask) << (_LOOKUP_BITS + 2)
        bits += ((j >> (k * _LOOKUP_BITS)) & mask) << 2
        bits = _LOOKUP_POS[bits]
        cell |= (bits >> 2) << (k * 2 * _LOOKUP_BITS)
        bits &= _SWAP | _INVERT
    leaf = cell * 2 + 1
    lowest_bit = 1 << (2 * (30 - level))
    return format((leaf & -lowest_bit) | lowest_bit, "016x").rstrip("0")


def distance_km(lat1, lon1, lat2, lon2):
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    a = (math.sin(math.radians(lat2 - lat1) / 2) ** 2
         + math.cos(phi1) * math.cos(phi2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 2 * 6371.0 * math.asin(math.sqrt(min(1.0, a)))


# ---------------------------------------------------------------- identity (checkin)

def checkin_request(identity):
    """The request a Pixel 6 with Play Services sends. Both projects that got real alerts use it."""
    build = (f_text(1, "google/oriole/oriole:14/UP1A.231005.007/10754064:user/release-keys")
             + f_text(2, "oriole") + f_text(3, "Google") + f_text(4, "g5123b-230810-230919-B-10762410")
             + f_text(5, "slider-1.2-10492471") + f_text(6, "android-google") + f_varint(7, int(time.time()))
             + f_varint(8, 240913000) + f_text(9, "oriole") + f_varint(10, 34) + f_text(11, "Pixel 6")
             + f_text(12, "Google") + f_text(13, "oriole") + f_varint(14, 0))
    checkin = f_bytes(1, build) + f_varint(2, 0) + f_varint(9, 0) + f_varint(12, 1)  # 12: DEVICE_ANDROID_OS
    body = f_varint(2, identity.get("android_id", 0))
    if identity.get("digest"):
        body += f_text(3, identity["digest"])
    return (body + f_bytes(4, checkin) + f_text(6, "en_US") + f_text(12, "UTC")
            + f_fixed64(13, identity.get("security_token", 0)) + f_varint(14, 3) + f_varint(22, 0))


def checkin(identity):
    """A new identity when `identity` is empty, else a refresh of the same one."""
    request = urllib.request.Request(CHECKIN_URL, data=checkin_request(identity), method="POST",
                                     headers={"Content-Type": "application/x-protobuf"})
    with urllib.request.urlopen(request, timeout=15) as response:
        answer = parse(response.read())
    android_id, token = first(answer, 7, 1), first(answer, 8, 1)
    if not android_id or not token:
        raise RuntimeError("checkin answered without an identity")
    settings = {text(setting, 1): text(setting, 2)
                for setting in (parse(raw) for wire, raw in answer.get(5, ()) if wire == 2)}
    try:
        interval = int(settings.get("checkin_interval") or CHECKIN_INTERVAL_S)
    except ValueError:
        interval = CHECKIN_INTERVAL_S
    return {**identity,
            "android_id": struct.unpack("<Q", android_id)[0], "security_token": struct.unpack("<Q", token)[0],
            "digest": text(answer, 4) or identity.get("digest"), "last_checkin": time.time(),
            "checkin_interval_s": max(CHECKIN_MIN_INTERVAL_S, min(interval, 7 * 24 * 3600)),
            "created_at": identity.get("created_at", time.time())}


def save_private(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(f".tmp{os.getpid()}")
    with open(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as handle:
        json.dump(content, handle, indent=2)
    os.replace(temporary, path)


# ---------------------------------------------------------------- the alert

def decode_alerts(raw):
    """Every alert in one push payload (Google's AlertBatch)."""
    batch = parse(raw)
    return [decode_alert(parse(alert)) for wire, alert in batch.get(2, ()) if wire == 2]


def decode_alert(alert):
    header = message(alert, 1)
    quake = message(message(alert, 14), 1)
    epicentre = message(quake, 2)
    kind = ALERT_TYPES.get(number(alert, 3), "earthquake" if quake else f"type-{number(alert, 3)}")
    decoded = {
        "id": text(header, 3) or text(header, 1),
        "kind": kind,
        "mode": ALERT_MODES.get(number(alert, 2) or 0, f"mode-{number(alert, 2)}"),
        "issued": timestamp(header, 2),
    }
    if quake:
        magnitude = number(quake, 1)
        depth_m = number(quake, 3)
        decoded.update({
            "magnitude": round(magnitude, 2) if magnitude is not None else None,
            "lat": number(epicentre, 1), "lon": number(epicentre, 2),
            "depth_km": round(depth_m / 1000.0, 1) if depth_m else None,
            "origin": timestamp(quake, 4),
            "wave_speed_mps": number(quake, 5),
            "contours": decode_contours(message(alert, 6)),
        })
    else:
        decoded["title"] = crisis_title(alert)
        decoded["source"] = text(message(alert, 12), 1)
    return decoded


def crisis_title(alert):
    """Weather and SOS alerts share the channel. Their English title is enough to count them."""
    titles = {}
    for wire, raw in alert.get(9, ()):
        if wire != 2:
            continue
        localized = parse(raw)
        public, sos = message(localized, 2), message(localized, 3)
        titles[text(localized, 1)] = text(public, 1) or text(sos, 2)
    return titles.get("en") or next(iter(titles.values()), None)


def decode_contours(region):
    """[{"mmi": "5+", "ring": [(lat, lon), ...]} | {"mmi": ..., "center": (lat, lon), "radius_km": r}]"""
    contours = []
    for wire, raw in message(region, 2).get(1, ()):
        if wire != 2:
            continue
        zone = parse(raw)
        mmi = CONTOUR_MMI.get(number(zone, 1), f"level-{number(zone, 1)}")
        ring = [(number(vertex, 1), number(vertex, 2))
                for vertex in (parse(point) for wire_p, point in message(zone, 2).get(1, ()) if wire_p == 2)]
        if ring:
            contours.append({"mmi": mmi, "ring": ring})
        circle = message(zone, 3)
        if circle:
            center = message(circle, 1)
            contours.append({"mmi": mmi, "center": (number(center, 1), number(center, 2)),
                             "radius_km": round((number(circle, 2) or 0) / 1000.0, 1)})
    return contours


def inside(contour, lat, lon):
    if "ring" not in contour:
        return distance_km(lat, lon, *contour["center"]) <= contour["radius_km"]
    # ponytail: flat ray casting on lat/lon. Fine for rings a few hundred km wide away from the
    # poles and the date line; a spherical test if an alert area ever crosses either.
    ring, hit = contour["ring"], False
    for (lat1, lon1), (lat2, lon2) in zip(ring, ring[1:] + ring[:1]):
        if (lat1 > lat) != (lat2 > lat) and lon < lon1 + (lat - lat1) * (lon2 - lon1) / (lat2 - lat1):
            hit = not hit
    return hit


def strongest_contour(alert, lat, lon):
    """The highest intensity contour a place is inside, or None."""
    levels = [contour["mmi"] for contour in alert.get("contours", ()) if inside(contour, lat, lon)]
    return min(levels, key=list(CONTOUR_MMI.values()).index) if levels else None


# ---------------------------------------------------------------- the decision rule

# The rule Google describes in public: "be aware" inside the MMI 3 and 4 areas, "take action" inside
# MMI 5+. Two alerts within 90 s and 150 km are one quake. No magnitude floor of our own: Google's
# "M4.5 and up" is its own floor, and it sent 8fae3 (Panama, 8-Dec-2026) live at M4.45.
LEVELS = {"3": "be_aware", "4": "be_aware", "5+": "take_action"}
SAME_QUAKE_S, SAME_QUAKE_KM = 90, 150
S_WAVE_MPS = 3500  # crustal S wave, used when the alert carries no speed of its own


def s_wave_arrival(alert, lat, lon):
    """When the damaging shaking reaches a place: straight line from the hypocentre at a constant speed."""
    km = math.hypot(distance_km(lat, lon, alert["lat"], alert["lon"]), alert.get("depth_km") or 0)
    return alert["origin"] + km * 1000 / (alert.get("wave_speed_mps") or S_WAVE_MPS)


class Decider:
    """Who is told, at what level and how many seconds before the shaking, one alert at a time."""

    def __init__(self, places):
        self.places = places
        self.quakes = []  # {"lat", "lon", "origin", "told": {place name: level}, "nobody_inside": bool}
        self.lock = threading.Lock()  # one Decider for every listener: the same quake comes on many sockets

    def set_places(self, places):
        """A new list of places, swapped under the lock: a judge in progress sees the old list or the new one,
        never half of each. What was told per quake stays, so a revision does not re-tell anyone."""
        with self.lock:
            self.places = places

    def same_quake(self, alert):
        self.quakes = [quake for quake in self.quakes if alert["origin"] - quake["origin"] < 3600]
        for quake in self.quakes:
            if (abs(alert["origin"] - quake["origin"]) <= SAME_QUAKE_S
                    and distance_km(alert["lat"], alert["lon"], quake["lat"], quake["lon"]) <= SAME_QUAKE_KM):
                return quake
        quake = {"lat": alert["lat"], "lon": alert["lon"], "origin": alert["origin"], "told": {}}
        self.quakes.append(quake)
        return quake

    @staticmethod
    def counts(alert):
        return (alert["kind"] == "earthquake" and alert["mode"] == "live" and alert.get("origin") is not None
                and alert.get("lat") is not None)

    def judge(self, alert, received):
        """(decisions, reached nobody). The second is True once per quake when an alert that counts has no
        listed place inside any contour: without it that alert leaves no trace and silence looks like safety."""
        with self.lock:
            decisions = self.decide(alert, received)
            if decisions or not self.counts(alert):
                return decisions, False
            quake = self.same_quake(alert)
            if quake.get("nobody_inside") or any(strongest_contour(alert, place["lat"], place["lon"])
                                                 for place in self.places):
                return decisions, False
            quake["nobody_inside"] = True
            return decisions, True

    def decide(self, alert, received):
        if not self.counts(alert):
            return []
        quake = self.same_quake(alert)
        decisions = []
        for place in self.places:
            level = LEVELS.get(strongest_contour(alert, place["lat"], place["lon"]))
            told = quake["told"].get(place["name"])
            # A revision or a second alert for the same quake only ever raises the level.
            if level is None or told == "take_action" or told == level:
                continue
            # Late is told too: the S-wave time is an estimate, shaking lasts well past it,
            # and silence must never look like safety (brain ruling on cn-agu.9, 2026-12-08).
            warning_s = s_wave_arrival(alert, place["lat"], place["lon"]) - received
            quake["told"][place["name"]] = level
            decisions.append({"place": place["name"], "level": level, "warning_s": round(warning_s, 1),
                              "status": "in_time" if warning_s >= 0 else "late", "upgrade": told is not None})
        return decisions


# ---------------------------------------------------------------- the connection

class LoginRefused(ConnectionError):
    pass


class Connection:
    """One identity, one socket, up to TOPICS_PER_IDENTITY cells."""

    def __init__(self, identity, topics):
        self.identity, self.topics = identity, topics
        self.socket = None
        self.buffer = bytearray()
        self.received = 0  # stream id: every packet we got this session, the login response is 1
        self.last_ping = self.awaiting_ack_since = None
        self.last_heard = None  # monotonic time of the last packet from the server

    def login_packet(self):
        android_id = self.identity["android_id"]
        setting = lambda name, value: f_bytes(8, f_text(1, name) + f_text(2, value))  # noqa: E731
        request = (f_text(1, "android-34") + f_text(2, "mcs.android.com") + f_text(3, str(android_id))
                   + f_text(4, str(android_id)) + f_text(5, str(self.identity["security_token"]))
                   + f_text(6, f"android-{android_id:x}") + setting("new_vc", "1")
                   + setting("hbping", str(HEARTBEAT_S * 1000))
                   + f_varint(12, 0) + f_varint(14, 1) + f_varint(16, 2) + f_varint(17, 1)
                   # 29 is the field no public proto names: the topics this socket listens to.
                   + b"".join(f_text(29, topic) for topic in self.topics))
        return bytes([MCS_VERSION, TAG_LOGIN]) + varint(len(request)) + request

    def connect(self):
        self.close()
        error = None
        for port in MCS_PORTS:
            try:
                plain = socket.create_connection((MCS_HOST, port), timeout=15)
                plain.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
                self.socket = ssl.create_default_context().wrap_socket(plain, server_hostname=MCS_HOST)
                break
            except OSError as failure:
                error = failure
        if self.socket is None:
            raise error
        self.buffer = bytearray()
        self.socket.sendall(self.login_packet())
        while len(self.buffer) < 1:
            self.fill(required=True)
        if self.buffer[0] != MCS_VERSION:
            raise ConnectionError(f"unexpected MCS version {self.buffer[0]}")
        del self.buffer[:1]
        frame = None
        while frame is None:
            frame = self.pop_frame() or self.fill(required=True)
        tag, payload = frame
        if tag != TAG_LOGIN_RESPONSE:
            raise ConnectionError(f"expected a login response, got tag {tag}")
        error_code = number(message(parse(payload), 3), 1)
        if error_code:
            raise LoginRefused(f"login refused, code {error_code}: {text(message(parse(payload), 3), 2)}")
        self.received = 1
        self.last_ping = time.monotonic()
        self.awaiting_ack_since = None
        self.socket.settimeout(1.0)

    def close(self):
        if self.socket is not None:
            try:
                self.socket.close()
            except OSError:
                pass
            self.socket = None

    def fill(self, required=False):
        try:
            chunk = self.socket.recv(16384)
        except (socket.timeout, ssl.SSLWantReadError):
            if required:
                raise socket.timeout("no answer from the push server")
            return None
        if not chunk:
            raise ConnectionResetError("the push server closed the connection")
        self.buffer.extend(chunk)
        return None

    def pop_frame(self):
        """One whole (tag, payload) from the buffer, or None. A frame may span TLS records."""
        if not self.buffer:
            return None
        size = read_varint(self.buffer, 1)
        if size is None:
            return None
        length, start = size
        if length > MAX_FRAME_BYTES:
            raise ConnectionError(f"frame of {length} bytes: the stream is corrupt")
        if len(self.buffer) < start + length:
            return None
        frame = self.buffer[0], bytes(self.buffer[start:start + length])
        del self.buffer[:start + length]
        return frame

    def send(self, tag, payload):
        self.socket.sendall(bytes([tag]) + varint(len(payload)) + payload)

    def next_frame(self):
        """The next (tag, fields) from the server, or None after a quiet second. Keeps the link alive."""
        now = time.monotonic()
        if now - self.last_ping >= HEARTBEAT_S:
            # last_stream_id_received (2) also tells the server what arrived, so it is not sent again.
            self.send(TAG_PING, f_varint(2, self.received))
            self.last_ping = now
            self.awaiting_ack_since = self.awaiting_ack_since or now
        if self.awaiting_ack_since and now - self.awaiting_ack_since > HEARTBEAT_ACK_TIMEOUT_S:
            raise ConnectionError("no heartbeat answer in 60 s")
        frame = self.pop_frame()
        if frame is None:
            self.fill()
            frame = self.pop_frame()
            if frame is None:
                return None
        tag, payload = frame
        fields = parse(payload)
        self.received += 1
        self.awaiting_ack_since = None  # any packet proves the link is alive, as in Chrome
        self.last_heard = time.monotonic()
        if tag == TAG_PING:
            self.send(TAG_ACK, f_varint(2, self.received))
        elif tag == TAG_CLOSE:
            raise ConnectionResetError("the push server sent Close")
        elif tag == TAG_DATA:
            if number(fields, 24) == 1:  # immediate_ack
                self.send(TAG_IQ, f_varint(2, 1) + f_text(3, "") + f_bytes(7, f_varint(1, 13) + f_bytes(2, b""))
                          + f_varint(10, self.received))
            if text(fields, 5) == CONTROL_CATEGORY:
                self.answer_idle_notification(fields)
        return tag, fields

    def answer_idle_notification(self, fields):
        """The server asks whether we are idle. Chrome answers false, so we stay a live client."""
        for wire, raw in fields.get(7, ()):
            if wire == 2 and text(parse(raw), 1) == "IdleNotification":
                self.send(TAG_DATA, f_text(3, "gcm@android.com") + f_text(5, CONTROL_CATEGORY)
                          + f_bytes(7, f_text(1, "IdleNotification") + f_text(2, "false"))
                          + f_varint(11, self.received) + f_varint(17, 0) + f_varint(18, int(time.time())))
                return


# ---------------------------------------------------------------- the listener

class Evidence:
    """Everything that happens, one JSON line each, so a run can be compared with a real receptor."""

    def __init__(self, path):
        self.path, self.lock = path, threading.Lock()
        path.parent.mkdir(parents=True, exist_ok=True)

    def write(self, kind, **fields):
        line = json.dumps({"at": round(time.time(), 3), "kind": kind, **fields}, ensure_ascii=False)
        with self.lock, open(self.path, "a") as handle:
            handle.write(line + "\n")


class Listener(threading.Thread):
    """Keeps one identity logged in and records every push it gets."""

    def __init__(self, name, places, evidence, decider, notify_url=None):
        super().__init__(name=name, daemon=True)
        self.places, self.evidence, self.decider, self.notify_url = places, evidence, decider, notify_url
        self.identity_path = HOME / f"{name}.identity.json"
        self.identity = json.loads(self.identity_path.read_text()) if self.identity_path.exists() else {}
        self.topics = [f"ea.{place['cell']}" for place in places]
        self.seen = collections.OrderedDict()
        self.new_identities = collections.deque(maxlen=NEW_IDENTITIES_PER_DAY)

    def refresh_identity(self, fresh=False):
        if fresh:
            day_ago = time.time() - 86400
            if len(self.new_identities) == NEW_IDENTITIES_PER_DAY and self.new_identities[0] > day_ago:
                raise RuntimeError(f"{NEW_IDENTITIES_PER_DAY} new identities in a day, not asking for another")
            self.new_identities.append(time.time())
            self.identity = {}
        self.identity = checkin(self.identity)
        save_private(self.identity_path, self.identity)
        self.evidence.write("checkin", identity=self.name, fresh=fresh or None,
                            interval_s=self.identity["checkin_interval_s"])

    def checkin_due(self):
        return time.time() - self.identity.get("last_checkin", 0) >= self.identity.get("checkin_interval_s", 0)

    def run(self):
        backoff = 3
        while True:
            connection = None
            started = time.monotonic()
            try:
                if not self.identity or self.checkin_due():
                    self.refresh_identity()
                connection = Connection(self.identity, self.topics)
                connection.connect()
                log(f"{self.name}: logged in, listening to {', '.join(self.topics)}")
                self.evidence.write("login", identity=self.name, topics=self.topics)
                alive_written = time.monotonic()
                while True:
                    frame = connection.next_frame()
                    alive_written = self.note_alive(connection, alive_written)
                    if frame and frame[0] == TAG_DATA:
                        self.on_data(frame[1])
                    if self.checkin_due():
                        self.refresh_identity()
            except LoginRefused as refusal:
                self.report("login_refused", refusal)
                try:
                    self.refresh_identity(fresh=True)
                except Exception as failure:  # noqa: BLE001 - the thread must outlive any failure
                    self.report("identity_failed", failure)
            except Exception as failure:  # noqa: BLE001
                self.report("disconnected", failure)
            finally:
                if connection:
                    connection.close()
            backoff = 3 if time.monotonic() - started >= 60 else min(backoff * 2, 60)
            time.sleep(backoff + random.uniform(0, backoff / 2))

    def note_alive(self, connection, alive_written):
        """One "alive" line per heartbeat interval while the server keeps answering, so a reader of the
        evidence can tell a live login from a dead process whose last line was a login. 20 s under the
        heartbeat: the answer to a ping comes a little early or late, and a line skipped for 119.9 s would
        leave only one heartbeat of margin under a reader's 300 s."""
        if connection.last_heard is not None and connection.last_heard - alive_written >= HEARTBEAT_S - 20:
            self.evidence.write("alive", identity=self.name)
            return connection.last_heard
        return alive_written

    def report(self, kind, failure):
        log(f"{self.name}: {kind}: {failure}")
        self.evidence.write(kind, identity=self.name, error=f"{type(failure).__name__}: {failure}")

    def on_data(self, fields):
        received = time.time()
        raw = first(fields, 21, 2)
        category = text(fields, 5)
        if category == CONTROL_CATEGORY:
            return
        app_data = {text(pair, 1): text(pair, 2)
                    for pair in (parse(item) for wire, item in fields.get(7, ()) if wire == 2)}
        digest = hashlib.sha256(raw or b"").hexdigest()[:16]
        repeated = digest in self.seen
        self.seen[digest] = True
        while len(self.seen) > 512:
            self.seen.popitem(last=False)
        alerts = []
        if raw and category == "com.google.android.gms":
            try:
                alerts = decode_alerts(raw)
            except Exception as failure:  # noqa: BLE001 - a format change must be recorded, not crash us
                self.report("undecodable", failure)
        reached_nobody = []
        for alert in alerts:
            if alert["kind"] == "earthquake":
                alert["places"] = self.place_view(alert)
                if self.decider and alert["mode"] == "live" and not repeated:
                    try:
                        alert["decisions"], nobody = self.decider.judge(alert, received)
                    except Exception as failure:  # noqa: BLE001 - the rule must never cost the alert itself
                        alert["decisions"], nobody = None, False
                        self.report("decider_failed", failure)
                    if nobody:
                        reached_nobody.append(alert)
        # Raw payload always kept: the decoder can be wrong, the bytes cannot.
        self.evidence.write("push", identity=self.name, sender=text(fields, 3), category=category,
                            app_data=app_data, persistent_id=text(fields, 9), sha=digest,
                            repeated=repeated or None, alerts=alerts,
                            raw=base64.b64encode(raw).decode() if raw and not repeated else None)
        for alert in reached_nobody:
            self.evidence.write("nobody_inside", identity=self.name, alert=alert["id"], magnitude=alert["magnitude"],
                                lat=alert["lat"], lon=alert["lon"], origin=alert["origin"])
        for alert in alerts:
            log(f"{self.name}: {self.describe(alert)}{' (repeated)' if repeated else ''}")
            if alert["kind"] == "earthquake" and alert["mode"] == "live" and not repeated:
                self.notify(alert)

    def place_view(self, alert):
        """What this alert means at each place we listen for: distance and intensity contour."""
        if alert.get("lat") is None:
            return []
        return [{"name": place["name"], "km": round(distance_km(place["lat"], place["lon"], alert["lat"], alert["lon"])),
                 "mmi": strongest_contour(alert, place["lat"], place["lon"])} for place in self.places]

    @staticmethod
    def describe(alert, received=None):
        """received: when it arrived, for a line written later; the listener's own log line uses now."""
        if alert["kind"] != "earthquake":
            return f"{alert['kind']} [{alert['mode']}] {alert.get('title')!r}"
        delay = f", {(received or time.time()) - alert['origin']:.1f} s after origin" if alert.get("origin") else ""
        where = "; ".join(f"{view['name']} {view['km']} km, MMI {view['mmi'] or 'outside'}" for view in alert.get("places", ()))
        return (f"EARTHQUAKE [{alert['mode']}] M{alert.get('magnitude')} at {alert.get('lat'):.2f}, {alert.get('lon'):.2f}"
                f"{delay}. {where}")

    def notify(self, alert):
        """Tells a test link, never the family's alert link: this path is not proven yet."""
        if not self.notify_url:
            return
        body = f"PRUEBA cliente sin Android. {self.describe(alert)}"
        request = urllib.request.Request(self.notify_url, data=body.encode(), method="POST",
                                         headers={"Title": "Canarito topic test", "Priority": "default",
                                                  "User-Agent": appserver.USER_AGENT})
        try:
            urllib.request.urlopen(request, timeout=10).close()
        except OSError as failure:
            self.report("notify_failed", failure)


def parse_place(value):
    name, _, position = value.partition(":")
    lat, lon = (float(part) for part in position.split(","))
    return {"name": name, "lat": lat, "lon": lon, "cell": cell_token(lat, lon)}


def listen(args):
    places = [parse_place(value) for value in args.place]
    wide = [parse_place(value) for value in args.wide_place]
    evidence = Evidence(HOME / "evidence.jsonl")
    groups = [places[start:start + TOPICS_PER_IDENTITY] for start in range(0, len(places), TOPICS_PER_IDENTITY)]
    # The wide cells test Google's topic cap and are never told: no Decider for them, or a wide socket that
    # got the quake first would mark the places told and the --place push, the one that notifies, would carry none.
    decider = Decider(places)
    listeners = [Listener(f"listener{index}", group, evidence, decider, args.notify_url)
                 for index, group in enumerate(groups, 1)]
    # The test of "does Google cap topics per login": many cells on one socket, never notified twice.
    for index, start in enumerate(range(0, len(wide), WIDE_TOPICS), 1):
        listeners.append(Listener("wide" if index == 1 else f"wide{index}", wide[start:start + WIDE_TOPICS],
                                  evidence, None))
    by_cell = {place["cell"]: place for place in wide + places}
    save_private(HOME / "places.json", list(by_cell.values()))
    for listener in listeners:
        listener.start()
        time.sleep(2)  # not all identities at Google's door in the same second
    log(f"{len(by_cell)} cells on {len(listeners)} connections, evidence in {evidence.path}")
    while True:
        time.sleep(3600)


def status(_args):
    """What the evidence file holds: connections, pushes per kind, the last earthquake alerts."""
    entries = read_evidence()
    counts, last = collections.Counter(), {}
    for entry in entries:
        counts[entry["kind"]] += 1
        last[entry["kind"]] = entry["at"]
        for alert in entry.get("alerts") or ():
            counts[f"alert:{alert['kind']}:{alert['mode']}"] += 1
    stamp = lambda at: time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(at))  # noqa: E731
    for kind in sorted(counts):
        print(f"{counts[kind]:6}  {kind:32} {'last ' + stamp(last[kind]) if kind in last else ''}")
    for arrivals in list(earthquake_alerts(entries).values())[-10:]:
        first_at, _, alert = arrivals[0]
        # Each connection saw it against its own places: keep the ones it concerns, from all of them.
        views = {view["name"]: view for _, _, seen in arrivals for view in seen.get("places", ())
                 if view["mmi"] or view["km"] <= REPORT_KM}
        print(stamp(first_at), Listener.describe({**alert, "places": sorted(views.values(), key=lambda v: v["km"])},
                                                 first_at), f"[by {', '.join(identity for _, identity, _ in arrivals)}]")


def earthquake_alerts(entries):
    """id -> [(at, identity, the alert as that connection saw it)], first arrival first, repeats left out:
    the same alert reaches every connection whose cells it covers."""
    grouped = {}
    for entry in entries:
        for alert in entry.get("alerts") or ():
            if alert["kind"] == "earthquake" and not entry.get("repeated"):
                grouped.setdefault(alert["id"], []).append((entry["at"], entry["identity"], alert))
    return grouped


def read_evidence():
    with open(HOME / "evidence.jsonl") as handle:
        return [json.loads(line) for line in handle]


# The listener writes a line at least every 120 s while it is connected (note_alive). No line from any connection for
# this long: the service, or the whole computer, was off.
SERVICE_SILENCE_S = 300


def corrected_times(entries):
    """The time of each entry, in file order. A computer whose clock runs ahead until it syncs after a boot writes
    lines from the future: no line can be later than a line written after it."""
    times, latest = [], float("inf")
    for entry in reversed(entries):
        latest = min(latest, entry["at"])
        times.append(latest)
    return times[::-1]


def service_off(entries, now):
    """(stretches with the service off as (from, to), since when that can be told). Before the first "alive" line a
    quiet listener and a stopped one look the same: with none at all the second value is None."""
    times = corrected_times(entries)
    first_alive = next((n for n, entry in enumerate(entries) if entry["kind"] == "alive"), None)
    if first_alive is None:
        return [], None
    times = times[first_alive:]
    return [(a, b) for a, b in zip(times, times[1:] + [now]) if b - a > SERVICE_SILENCE_S], times[0]


def gaps(entries, off=()):
    """Per identity: (disconnects, seconds without a connection outside the `off` stretches). An alert in a gap is
    lost."""
    down_since, result = {}, collections.defaultdict(lambda: [0, 0.0])
    for entry, at in zip(entries, corrected_times(entries)):
        identity = entry.get("identity")
        if entry["kind"] in ("disconnected", "login_refused") and identity not in down_since:
            down_since[identity] = at
            result[identity][0] += 1
        elif entry["kind"] == "login" and identity in down_since:
            down = down_since.pop(identity)
            result[identity][1] += at - down - sum(max(0.0, min(at, b) - max(down, a)) for a, b in off)
    return result


COUNTRY_SLUGS = {"burma-myanmar": "Myanmar (formerly Burma)"}  # how USGS, and so the made names, call it


def country_of(place, countries):
    """The country of a place: from `countries` (name -> country), or from a name made as town-country-cell, like
    "sarangani-philippines-32f69". None when neither says it: a guess from the position could be wrong at a border."""
    import catalogs
    if place["name"] in countries:
        return countries[place["name"]]
    town, _, cell = place["name"].rpartition("-")
    if cell != place["cell"]:
        return None
    slugs = {"-".join("".join(c if c.isalnum() else " " for c in country.lower()).split()): country
             for country in catalogs.GOOGLE_ALERT_COUNTRIES | catalogs.GOOGLE_NO_ALERT_COUNTRIES} | COUNTRY_SLUGS
    # The longest one: "papua-new-guinea" also ends in "guinea".
    found = max((slug for slug in slugs if town.endswith("-" + slug)), key=len, default=None)
    return slugs[found] if found else None


REPORT_KM = 300
WORLD_LIMIT = 20000


def told_places(entries, places):
    """The --place places: the cells of every connection that is not a wide one (see listen)."""
    cells = {name.removeprefix("ea.") for entry in entries if entry["kind"] == "login"
             and not entry["identity"].startswith("wide") for name in entry.get("topics", ())}
    return [place for place in places if place["cell"] in cells]


def world_events(since):
    """Every quake the catalogs list since `since`, the whole Earth in one query per catalog.
    Returns (events, problems): a catalog that failed or hit WORLD_LIMIT is a problem, never "no quakes"."""
    import catalogs
    events, problems = [], []
    for name, query in (("USGS", catalogs.usgs), ("EMSC", catalogs.emsc)):
        try:
            found = query(None, None, since, limit=WORLD_LIMIT)
        except (OSError, ValueError, KeyError) as error:
            problems.append(f"{name} failed: {error}")
            continue
        events += found
        if len(found) >= WORLD_LIMIT:
            problems.append(f"{name}: truncated at {WORLD_LIMIT} events, quakes after the last one are not checked")
    try:
        events += catalogs.sgc(0, 0, since)  # the SGC feed is one file for all of Colombia, not a query
    except (OSError, ValueError, KeyError) as error:
        problems.append(f"SGC failed: {error}")
    else:
        if since.timestamp() < time.time() - catalogs.SGC_FEED_DAYS * 86400:
            problems.append(f"SGC: only the last {catalogs.SGC_FEED_DAYS} days, older Colombian quakes come from "
                            "USGS and EMSC alone")
    return events, problems


def same_quake(event, alert):
    return (abs(event["time"] - alert["origin"]) <= SAME_QUAKE_S
            and distance_km(event["lat"], event["lon"], alert["lat"], alert["lon"]) <= SAME_QUAKE_KM)


def report(_args):
    """One block per earthquake alert: who got it and how fast, the places it concerns, and whether a
    catalog lists the quake. Then every catalog quake that should have reached a listed place and did not,
    in groups by what Google does there, and the time the service was off or a connection was down (an alert in
    either is lost). countries.json next to places.json, {"tokyo": "Japan"}, gives the country of a place."""
    import catalogs  # only this command needs the catalogs and the network
    from datetime import datetime, timezone

    entries = read_evidence()
    places = json.loads((HOME / "places.json").read_text())
    countries_file = HOME / "countries.json"
    countries = json.loads(countries_file.read_text()) if countries_file.exists() else {}
    told = told_places(entries, places)
    alerts = {alert_id: (arrivals[0][2], [(at, identity, seen.get("decisions")) for at, identity, seen in arrivals])
              for alert_id, arrivals in earthquake_alerts(entries).items() if arrivals[0][2]["mode"] == "live"}
    started = entries[0]["at"]
    since = datetime.fromtimestamp(started - 300, timezone.utc)  # an alert can come a little after its origin
    events, problems = world_events(since)
    quakes = catalogs.merge(events)
    print(f"Listening since {datetime.fromtimestamp(started, timezone.utc):%Y-%m-%d %H:%M} UTC, {len(alerts)} live "
          f"earthquake alerts, {len(told)} told places, {len(places) - len(told)} wide cells.")
    print(f"Catalogs since then, whole Earth: {len(quakes)} quakes" + "".join(f"; {problem}" for problem in problems))
    now = time.time()
    off, known_since = service_off(entries, now)
    print_service_off(off, known_since, started, now)
    told_names = {place["name"] for place in told}
    for alert, arrivals in alerts.values():
        if alert.get("origin") is None or alert.get("lat") is None:
            print(f"\n{alert['id']}  M{alert.get('magnitude')}: no origin or epicentre in the alert, nothing to judge")
            continue
        print(f"\n{alert['id']}  M{alert['magnitude']} at {alert['lat']:.2f}, {alert['lon']:.2f}, "
              f"depth {alert.get('depth_km')} km")
        first_at = arrivals[0][0]
        print(f"  origin {datetime.fromtimestamp(alert['origin'], timezone.utc):%Y-%m-%d %H:%M:%S} UTC, received "
              f"{first_at - alert['origin']:.1f} s after it, {first_at - alert['issued']:.1f} s after Google issued "
              f"it, by {', '.join(identity for _, identity, _ in arrivals)}")
        # What the listener decided when it has it; older evidence has none, so judge it here the same way.
        recorded = next((decisions for _, _, decisions in arrivals if decisions is not None), None)
        decisions = {d["place"]: d for d in (recorded if recorded is not None else Decider(told).decide(alert, first_at))}
        near = sorted((distance_km(p["lat"], p["lon"], alert["lat"], alert["lon"]), p["name"],
                       strongest_contour(alert, p["lat"], p["lon"])) for p in places)
        for km, name, mmi in [row for row in near if row[2] or row[0] <= REPORT_KM]:
            decision = decisions.get(name)
            verdict = (f"{decision['level']}, {decision['warning_s']:+.1f} s to the S wave ({decision['status']})"
                       if decision else "wide cell, not told" if name not in told_names else "outside every contour")
            print(f"  {name:32} {km:5.0f} km  MMI {mmi or '-':3} {verdict}")
        if not any(row[2] or row[0] <= REPORT_KM for row in near):
            print(f"  no listed place inside a contour or within {REPORT_KM} km")
        match = next((quake for quake in quakes if same_quake(quake, alert)), None)
        if match:
            print(f"  catalog: {'+'.join(match['sources'])} M{match['mag']}, "
                  f"{distance_km(match['lat'], match['lon'], alert['lat'], alert['lon']):.0f} km from Google's "
                  f"epicentre, origin {match['time'] - alert['origin']:+.1f} s from Google's")
        else:
            print("  catalog: not yet listed" + (" (see the catalog problems above)" if problems else ""))

    print("\nCatalog quakes near a listed place that brought no alert:")
    received = [alert for alert, _ in alerts.values() if alert.get("origin") is not None and alert.get("lat") is not None]
    google_alerts = {place["name"]: catalogs.google_alerts_in(country_of(place, countries)) for place in places}
    groups = {group: [] for group in MISSED_GROUPS}
    for event in quakes:
        magnitude = event["mag"] or 0
        reached = [(place["name"], km) for place in places
                   for km in [distance_km(place["lat"], place["lon"], event["lat"], event["lon"])]
                   if event["time"] >= started and km <= catalogs.radius_km(magnitude + catalogs.MAGNITUDE_SLACK)]
        if not reached or any(same_quake(event, alert) for alert in received):
            continue
        when = datetime.fromtimestamp(event["time"], timezone.utc).strftime("%m-%d %H:%M:%S")
        group = missed_group([(google_alerts[name], km <= catalogs.radius_km(magnitude)) for name, km in reached])
        listening = ("" if known_since is not None and event["time"] >= known_since else " [not known if it was listening]")
        if any(a <= event["time"] <= b for a, b in off):
            listening = " [service off]"
        groups[group].append((listening, f"  NOT RECEIVED {when} M{event['mag']} {'+'.join(event['sources'])}: "
                              + ", ".join(f"{name}{'' if name in told_names else ' (wide)'} {km:.0f} km"
                                          for name, km in reached) + listening))
    for group, lines in groups.items():
        if lines:
            was_off = sum(listening == " [service off]" for listening, _ in lines)
            print(f"\n {group}: {len(lines)}, {was_off} of them with the service off")
            print("\n".join(line for _, line in lines))
    if not any(groups.values()):
        print("  none" + (", but see the catalog problems above" if problems else ""))
    print()
    lost = gaps(entries, off)
    for identity, (count, seconds) in sorted(lost.items()):
        print(f"{identity}: {count} disconnects, {seconds:.0f} s without a connection while the service was on")
    if not lost:
        print("no connection was lost" + (" while the service was on" if off else ""))


EXPECTED = "Google alerts in this country, and the quake was strong and near enough by the catalog"
POSSIBLE = "Google alerts in this country, but only if it measured the quake stronger than the catalog"
UNKNOWN_COUNTRY = "Country not known, so not known if Google alerts there"
NOT_ALERTED = "Google does not alert in this country, nothing was expected"
MISSED_GROUPS = (EXPECTED, POSSIBLE, UNKNOWN_COUNTRY, NOT_ALERTED)


def missed_group(reached):
    """The group of a missed quake from its places, as (does Google alert there, is it inside the radius of the
    catalog magnitude). The place that expects most decides."""
    if (True, True) in reached:
        return EXPECTED
    alerts_there = {alerts for alerts, _ in reached}
    return POSSIBLE if True in alerts_there else UNKNOWN_COUNTRY if None in alerts_there else NOT_ALERTED


def print_service_off(off, known_since, started, now):
    from datetime import datetime, timezone

    def utc(at):
        return datetime.fromtimestamp(at, timezone.utc).strftime("%m-%d %H:%M")
    if known_since is None:
        print("Service off: not known, this evidence has no alive lines.")
        return
    hours = sum(b - a for a, b in off) / 3600
    print(f"Service off: {hours:.2f} h of {(now - started) / 3600:.2f} h, every alert in them is lost"
          + "".join(f"; {utc(a)} to {utc(b)}" for a, b in off))
    if known_since - started > SERVICE_SILENCE_S:
        print(f"  Not known before {utc(known_since)}: {(known_since - started) / 3600:.2f} h with no alive lines yet.")


def decode(args):
    raw = base64.b64decode(Path(args.file).read_text())
    print("\n".join(tree(raw)))
    print(json.dumps(decode_alerts(raw), indent=2))


def main():
    # "@file" reads one argument per line: a long list of places lives in a file, not in a command line.
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], fromfile_prefix_chars="@")
    commands = parser.add_subparsers(dest="command", required=True)
    listen_parser = commands.add_parser("listen", help="connect and record everything that arrives")
    listen_parser.add_argument("--place", action="append", required=True, metavar="NAME:LAT,LON")
    listen_parser.add_argument("--wide-place", action="append", default=[], metavar="NAME:LAT,LON",
                               help="a place for the one extra connection that carries all of them")
    listen_parser.add_argument("--notify-url", help="a test ntfy link that hears each live earthquake alert")
    listen_parser.set_defaults(run=listen)
    commands.add_parser("status", help="summary of the evidence file").set_defaults(run=status)
    commands.add_parser("report", help="what arrived against the quake catalogs, and time offline").set_defaults(run=report)
    decode_parser = commands.add_parser("decode", help="dump a base64 push payload")
    decode_parser.add_argument("file")
    decode_parser.set_defaults(run=decode)
    args = parser.parse_args()
    args.run(args)


if __name__ == "__main__":
    sys.exit(main())
