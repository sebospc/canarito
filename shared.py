"""The default shared server (`canarito.py serve --shared`): phones join with no QR, the server listens to
the cells its phones are in, and tells each phone by its own position rounded to 1 km. Design:
~/.canarito-beads/reports/shared-server-design.md. Per phone it keeps the push handle, the rounded
position and the hash of the phone's key, nothing else.

The listener (topic.py or the Rust client) is a separate process. It reads cells.txt, and the server
reads the listener's evidence file. No network path starts an alert."""
import collections
import concurrent.futures
import functools
import json
import math
import secrets
import threading
import time
import urllib.parse
from http.server import ThreadingHTTPServer

import appserver
import topic

DEFAULT_MAX_DEVICES = 50_000
REGISTER_PER_IP_PER_HOUR = 10
CELL_KEEP_S = 7 * 86400
CELLS_REFRESH_S = 3600
POSITION_FLUSH_S = 30
PUSH_BATCH = 1000  # the relay's limit for a bulk server (docs/app-contract.md section 5)
PUSH_PARALLEL = 30
TAIL_EVERY_S = 0.2
WATCH_EVERY_S = 60
# A login that dropped gets this long to come back before the channel counts as down.
DOWN_GRACE_S = appserver.DOWN_GRACE_S
# The listener writes "alive" once per heartbeat (120 s) while Google answers: two missed ones and a bit.
LIVE_S = 300
# Once a day each phone gets a push with no text that wakes the app to read its status (design section 6).
DAY_S = 86400
WAKE_EVERY_S = 600
# The canary (cn-agu.12): a topic that Google ignores looks exactly like no quake, so the channel is proven
# in two ways. A small identity of its own logs in to cells with a running crisis alert, which Google sends
# again at each login; and the catalogs are asked whether a quake that should have reached a phone came.
CANARY_EVERY_S = 3 * 3600
CANARY_WAIT_S = 60
# The canary's cells come from the evidence: a crisis alert that came within CANARY_WAIT_S of a login, in
# the last two days, narrowed to the cells every such login shared and no other login had (brain, cn-agu.12).
CRISIS_KINDS = {"sos_alert", "public_alert"}
REFERENCE_WINDOW_S = 2 * 86400
MISSED_EVERY_S = 30 * 60
MISSED_WINDOW_S = 6 * 3600
# How far around a phone the cells are listened to: a bit more than one level-8 cell (about 38 km).
AROUND_KM = 45
DOWN_KINDS = {"disconnected", "login_refused", "identity_failed"}

# The server stores no language (owner, panel 1f3e40), so it sends keys and the iPhone fills in the text from
# its own strings in the phone's language. The words are in docs/app-contract.md section 4b: own wording,
# never Google's text or brand, never a distance.
ALERT_KEYS = {"take_action": ("ALERT_TAKE_ACTION_M", "ALERT_TAKE_ACTION"), "be_aware": ("ALERT_BE_AWARE_M", "ALERT_BE_AWARE")}
NOTICES = {
    "es": {"relay": "Servidor compartido: el relé no entrega ({error}).", "relay_ok": "Servidor compartido: el relé entrega otra vez.",
           "channel": "Servidor compartido: el canal de alertas está caído desde las {since}. Las alertas pueden no llegar.",
           "channel_ok": "Servidor compartido: el canal de alertas volvió.",
           "decider_failed": "Servidor compartido: no se pudo decidir a quién avisar de la alerta {alert} ({error}).",
           "alert_not_pushed": "Servidor compartido: {count} teléfonos no recibieron la alerta {alert} ({error}).",
           "failed": "Servidor compartido: {what} falla ({error}).", "failed_ok": "Servidor compartido: funciona otra vez.",
           "canary": "Servidor compartido: el canario no recibió nada de Google ({error}). Todos los teléfonos muestran ahora que las alertas pueden no llegar: el canal puede estar mudo.",
           "canary_ok": "Servidor compartido: el canario recibe otra vez.",
           "canary_ended": "Servidor compartido: la crisis {alert} ya no llega al conectar a {cells}; terminó o cambió, y el canario deja de usarla. Los teléfonos no se avisan por esto.",
           "canary_left_out": "Servidor compartido: el canario conoce más crisis de las que caben en una conexión de {limit} celdas; {count} quedan fuera por ahora.",
           "canary_left_out_ok": "Servidor compartido: el canario vuelve a probar todas las crisis que conoce.",
           "canary_error": "Servidor compartido: el canario no pudo conectarse ({error}). Los teléfonos no se avisan por esto.",
           "canary_error_ok": "Servidor compartido: el canario se conecta otra vez.",
           "canary_none": "Servidor compartido: no hay ninguna celda con una crisis en curso que sirva de referencia, así que el canario no puede probar el canal. Los teléfonos no se avisan por esto. Si conoces una, usa --canary-place LAT,LON.",
           "canary_none_ok": "Servidor compartido: el canario tiene otra vez una celda de referencia.",
           "unproven": "Servidor compartido: el canal de alertas está sin probar: en {days} días no llegó nada por él. Eso solo no es una falla: puede ser calma, o un canal que quedó mudo, y desde aquí no se distingue. Los teléfonos no se avisan por esto.",
           "unproven_ok": "Servidor compartido: llegó algo por el canal de alertas, así que funciona.",
           "missed": "Servidor compartido: el catálogo lista un sismo que debía llegar y no llegó: {quakes}. El canal puede estar mudo.",
           "missed_ok": "Servidor compartido: ya no hay sismos perdidos en las últimas 6 horas.",
           "possibly_missed": "Servidor compartido: el catálogo lista un sismo cerca del borde de lo que Google avisa, y no llegó alerta: {quakes}. Puede ser solo otra magnitud; los teléfonos no se avisan.",
           "possibly_missed_ok": "Servidor compartido: ya no hay sismos dudosos sin alerta en las últimas 6 horas.",
           "catalogs": "Servidor compartido: no se pudo revisar si faltan sismos ({error}).",
           "catalogs_ok": "Servidor compartido: la revisión de sismos perdidos funciona otra vez.",
           "cells_skipped": "Servidor compartido: {count} posiciones de teléfonos no se pudieron pasar a celdas. Las alertas de esas zonas pueden no llegar; las demás siguen igual.",
           "cells_skipped_ok": "Servidor compartido: todas las posiciones tienen otra vez sus celdas.",
           "alarm": "Servidor compartido: alarma de AWS {name} ({reason}).",
           "alarm_ok": "Servidor compartido: la alarma de AWS {name} volvió a estar bien.",
           "breaker": "Servidor compartido: AWS cerró la URL del {url} por exceso de llamadas (alarma {name}). Mientras siga cerrada, los teléfonos ven que las alertas pueden no llegar.",
           "breaker_ok": "Servidor compartido: la URL del {url} está abierta otra vez.",
           "meter": "Servidor compartido: AWS prevé {requests} de {limit} llamadas gratis de Lambda este mes, más del 80 %. GB-s: {gb_s}. Revisa antes de que cobre.",
           "meter_ok": "Servidor compartido: el uso de Lambda de este mes vuelve a caber en lo gratis."},
    "en": {"relay": "Shared server: the relay does not deliver ({error}).", "relay_ok": "Shared server: the relay delivers again.",
           "channel": "Shared server: the alert channel is down since {since}. Alerts may not arrive.",
           "channel_ok": "Shared server: the alert channel is back.",
           "decider_failed": "Shared server: could not decide whom to tell about alert {alert} ({error}).",
           "alert_not_pushed": "Shared server: {count} phones did not get alert {alert} ({error}).",
           "failed": "Shared server: {what} fails ({error}).", "failed_ok": "Shared server: works again.",
           "canary": "Shared server: the canary got nothing from Google ({error}). Every phone now shows that alerts may not arrive: the channel may be silent.",
           "canary_ok": "Shared server: the canary receives again.",
           "canary_ended": "Shared server: crisis {alert} no longer comes at login to {cells}; it ended or changed, and the canary stops using it. The phones are not warned for this.",
           "canary_left_out": "Shared server: the canary knows more crises than fit in one login of {limit} cells; {count} are left out for now.",
           "canary_left_out_ok": "Shared server: the canary tests every crisis it knows again.",
           "canary_error": "Shared server: the canary could not log in ({error}). The phones are not warned for this.",
           "canary_error_ok": "Shared server: the canary logs in again.",
           "canary_none": "Shared server: no cell with a running crisis alert to use as a reference, so the canary cannot test the channel. The phones are not warned for this. If you know one, use --canary-place LAT,LON.",
           "canary_none_ok": "Shared server: the canary has a reference cell again.",
           "unproven": "Shared server: the alert channel is not proven: nothing came through it in {days} days. That alone is not a fault: it may be calm, or a channel that went silent, and the server cannot tell which. The phones are not warned for this.",
           "unproven_ok": "Shared server: something came through the alert channel, so it works.",
           "missed": "Shared server: the catalog lists a quake that should have arrived and did not: {quakes}. The channel may be silent.",
           "missed_ok": "Shared server: no missed quakes in the last 6 hours any more.",
           "possibly_missed": "Shared server: the catalog lists a quake near the edge of what Google alerts, and no alert came: {quakes}. It may only be another magnitude; the phones are not warned.",
           "possibly_missed_ok": "Shared server: no doubtful quakes without an alert in the last 6 hours any more.",
           "catalogs": "Shared server: could not check for missed quakes ({error}).",
           "catalogs_ok": "Shared server: the missed-quake check works again.",
           "cells_skipped": "Shared server: {count} phone positions could not be turned into cells. Alerts for those areas may not arrive; the rest work as before.",
           "cells_skipped_ok": "Shared server: every position has its cells again.",
           "alarm": "Shared server: AWS alarm {name} ({reason}).",
           "alarm_ok": "Shared server: AWS alarm {name} is fine again.",
           "breaker": "Shared server: AWS closed the {url} URL for too many calls (alarm {name}). While it stays closed, the phones show that alerts may not arrive.",
           "breaker_ok": "Shared server: the {url} URL is open again.",
           "meter": "Shared server: AWS forecasts {requests} of {limit} free Lambda requests this month, over 80%. GB-s: {gb_s}. Check before it costs money.",
           "meter_ok": "Shared server: this month's Lambda use fits in the free amount again."},
}


def round_position(lat, lon):
    return round(lat, 2), round(lon, 2)


def place_name(position):
    return f"{position[0]:.2f},{position[1]:.2f}"


def read_position(body):
    """(lat, lon) rounded to 2 decimals, or None when the body is not a valid position."""
    lat, lon = body.get("lat"), body.get("lon")
    if not all(isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
               for value in (lat, lon)):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return round_position(lat, lon)


class Devices:
    """shared-devices.json, kept in memory: this server is the only process that uses it.
    ponytail: the whole file is rewritten on each join, leave and new handle (positions at most every 30 s):
    74 ms and 14.8 MB at 50,000 phones (measured 2026-12-08), so about 13 joins a second at that size. Past
    that, sqlite3 (stdlib) with one row per phone."""

    def __init__(self, path, max_devices=DEFAULT_MAX_DEVICES, clock=time.time):
        self.path, self.max_devices, self.clock = path, max_devices, clock
        self.lock = threading.Lock()
        try:
            self.devices = json.loads(path.read_text())
        except FileNotFoundError:
            self.devices = {}
        self.by_hash = {device["key_hash"]: device_id for device_id, device in self.devices.items()}
        self.at = collections.defaultdict(set)  # (lat, lon) -> device ids
        for device_id, device in self.devices.items():
            self.at[tuple(device["pos"])].add(device_id)
        self.version = 0  # goes up when the set of positions changes
        self.unsaved_since = None

    def _save(self):
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.devices, separators=(",", ":")))
        temporary.chmod(0o600)
        temporary.replace(self.path)
        self.unsaved_since = None

    def _place(self, device_id, position):
        old = self.devices[device_id].get("pos")
        if old is not None:
            self.at[tuple(old)].discard(device_id)
            if not self.at[tuple(old)]:
                del self.at[tuple(old)]
                self.version += 1
        if position is not None:
            if position not in self.at:
                self.version += 1
            self.at[position].add(device_id)
            self.devices[device_id]["pos"] = list(position)

    def register(self, handle, position):
        """{"device_id", "device_key"}, or None when the server is full."""
        key = secrets.token_hex(32)
        with self.lock:
            if len(self.devices) >= self.max_devices:
                return None
            device_id = "d_" + secrets.token_hex(8)
            self.devices[device_id] = {"handle": handle, "pos": None, "key_hash": appserver.sha(key)}
            self.by_hash[self.devices[device_id]["key_hash"]] = device_id
            self._place(device_id, position)
            self._save()
        return {"device_id": device_id, "device_key": key}

    def by_key(self, key):
        """(device_id, a copy of the device) for a device key, or None. The lookup is by the key's hash:
        a wrong key leaks nothing about the right ones."""
        with self.lock:
            device_id = self.by_hash.get(appserver.sha(key))
            return (device_id, dict(self.devices[device_id])) if device_id else None

    def set_handle(self, device_id, handle):
        with self.lock:
            if device_id in self.devices:
                self.devices[device_id]["handle"] = handle
                self._save()

    def set_position(self, device_id, position):
        with self.lock:
            if device_id not in self.devices:
                return
            self._place(device_id, position)
            if self.unsaved_since is None:
                self.unsaved_since = self.clock()
            # ponytail: a crash loses at most the last 30 s of moves; the app sends again after its next move.
            if self.clock() - self.unsaved_since >= POSITION_FLUSH_S:
                self._save()

    def flush(self):
        with self.lock:
            if self.unsaved_since is not None:
                self._save()

    def remove(self, device_id):
        with self.lock:
            device = self.devices.get(device_id)
            if device is None:
                return
            self._place(device_id, None)
            self.by_hash.pop(device["key_hash"], None)
            del self.devices[device_id]
            self._save()

    def forget(self, device_id, handle):
        """The relay called `handle` dead: remove the phone, unless it sent a new handle since."""
        with self.lock:
            if self.devices.get(device_id, {}).get("handle") != handle:
                return
        self.remove(device_id)

    def count(self):
        with self.lock:
            return len(self.devices)

    def positions(self):
        """(version, every position with a phone)."""
        with self.lock:
            return self.version, list(self.at)

    def ids_at(self, position):
        with self.lock:
            return list(self.at.get(tuple(position), ()))

    def ids(self):
        with self.lock:
            return list(self.devices)

    def handles(self, device_ids):
        with self.lock:
            return {device_id: self.devices[device_id]["handle"] for device_id in device_ids
                    if device_id in self.devices and self.devices[device_id].get("handle")}


@functools.lru_cache(maxsize=100_000)
def cells_around(lat, lon):
    """The level-8 cell of a point and the cells around it, out to a bit more than one cell's width: the
    buffer that has a phone's next cell listened to before the phone gets there.
    ponytail: sampled on a 5 x 5 grid, not S2 neighbour arithmetic; a cell under 22 km wide could fall
    between two samples. The upgrade is s2's GetAllNeighbors ported next to topic.cell_token."""
    tokens = set()
    km_per_lon_degree = 111.2 * max(math.cos(math.radians(lat)), 0.01)
    for north in (-1, -0.5, 0, 0.5, 1):
        for east in (-1, -0.5, 0, 0.5, 1):
            point_lat = max(-90.0, min(90.0, lat + north * AROUND_KM / 111.2))
            tokens.add(topic.cell_token(point_lat, lon + east * AROUND_KM / km_per_lon_degree))
    return frozenset(tokens)


def cells_for(positions):
    """(the cells around every position, how many positions were skipped). The cells of all the phones depend on
    this, so one position that fails must not take the others with it."""
    tokens, skipped = set(), 0
    for position in positions:
        try:
            tokens |= cells_around(*position)
        except Exception:  # noqa: BLE001 - whatever is wrong with one position, the rest still need their cells
            skipped += 1
    return tokens, skipped


class Cells:
    """cells.txt: what the listener must listen to. A cell stays 7 days after the last phone in or next to
    it left, so a commuter's cells are not added and dropped every day."""

    def __init__(self, path, clock=time.time):
        self.path, self.clock = path, clock
        self.last_needed = {}
        self.lock = threading.Lock()
        self.written = None

    def _write(self):
        current = sorted(self.last_needed)
        if current == self.written:
            return
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text("".join(f"{token}\n" for token in current))
        temporary.chmod(0o600)
        temporary.replace(self.path)  # atomic: the listener never reads half a list
        self.written = current

    def add(self, position):
        """A phone is here now."""
        with self.lock:
            now = self.clock()
            for token in cells_around(*position):
                self.last_needed[token] = now
            self._write()

    def refresh(self, positions):
        """Every position with a phone: their cells are needed now, the rest age out after CELL_KEEP_S. Returns how
        many positions were skipped."""
        tokens, skipped = cells_for(positions)
        with self.lock:
            now = self.clock()
            self.last_needed.update(dict.fromkeys(tokens, now))
            self.last_needed = {token: at for token, at in self.last_needed.items() if now - at < CELL_KEEP_S}
            self._write()
        return skipped


class ListenerState:
    """Which cells the listener is logged in to right now, from its evidence lines. A login counts only while
    its lines keep coming: a killed listener writes no last line, and its last login must not read as live."""

    def __init__(self, started):
        self.started = started  # "down since" when no login was ever seen
        self.identities = {}  # name -> {"cells": set, "up": bool, "since": epoch s, "heard": epoch s}
        self.lock = threading.Lock()

    def see(self, entry):
        kind, name, at = entry.get("kind"), entry.get("identity"), entry.get("at", 0)
        with self.lock:
            if kind == "login":
                cells = {topic_[3:] for topic_ in entry.get("topics") or () if topic_.startswith("ea.")}
                self.identities[name] = {"cells": cells, "up": True, "since": at, "heard": at}
            elif kind == "closed":
                # A login closed on purpose (make-before-break): its cells are on another login now.
                self.identities.pop(name, None)
            elif name not in self.identities:
                return
            elif kind in DOWN_KINDS and self.identities[name]["up"]:
                self.identities[name] = {**self.identities[name], "up": False, "since": at}
            elif kind in ("alive", "push") and self.identities[name]["up"]:
                self.identities[name]["heard"] = at

    def _live(self, identity, now):
        return identity["up"] and now - identity["heard"] <= LIVE_S

    def live_cells(self, now):
        with self.lock:
            return set().union(*(identity["cells"] for identity in self.identities.values() if self._live(identity, now)))

    def down_since(self, now):
        """When the channel went down, or None while it is fine. No live login at all is down too; a login
        whose lines stopped is down since its last line."""
        with self.lock:
            since = {name: identity["since"] if not identity["up"] else identity["heard"]
                     for name, identity in self.identities.items() if not self._live(identity, now)}
            if len(since) == len(self.identities):
                return min(since.values(), default=self.started)
            down = [at for name, at in since.items()
                    if self.identities[name]["up"] or now - at > DOWN_GRACE_S]
            return min(down, default=None)


def read_new_lines(path, position):
    """(complete lines added since position, new position). position is (inode, offset): a new file in its
    place, or one that shrank, was rotated and is read from the start."""
    try:
        stat = path.stat()
    except FileNotFoundError:
        return [], (None, 0)
    inode, offset = position
    if inode != stat.st_ino or stat.st_size < offset:
        offset = 0
    if stat.st_size == offset:
        return [], (stat.st_ino, offset)
    with open(path, "rb") as handle:
        handle.seek(offset)
        data = handle.read(stat.st_size - offset)
    end = data.rfind(b"\n") + 1  # a line still being written waits for the next read
    lines = []
    for raw in data[:end].splitlines():
        try:
            lines.append(json.loads(raw))
        except ValueError:
            continue
    return lines, (stat.st_ino, offset + end)


class Notices:
    """The admin link: each problem told once when it starts and once when it ends."""

    def __init__(self, send, language="es", clock=time.time):
        self.send, self.clock = send, clock
        self.texts = NOTICES.get(language, NOTICES["es"])
        self.open = set()

    def problem(self, key, text=None, **values):
        if key not in self.open:
            self.open.add(key)
            self.send(self.texts[text or key].format(**values), "high")

    def clear(self, key, text=None, **values):
        if key in self.open:
            self.open.discard(key)
            self.send(self.texts[f"{text or key}_ok"].format(**values), "default")

    def note(self, key, **values):
        self.send(self.texts[key].format(**values), "high")


class Fanout:
    """From one decoded alert to the phones it concerns: one Decider for the life of the server over the
    distinct 1 km positions, then every phone at each position, in batches to the relay."""

    def __init__(self, devices, relay_loader, notices, clock=time.time, sleep=time.sleep,
                 batch=PUSH_BATCH, parallel=PUSH_PARALLEL, retry=None):
        self.devices, self.relay_loader, self.notices = devices, relay_loader, notices
        # Retries run away from the evidence reader, which must never wait (a revision or the next quake).
        self.retry = retry or (lambda work: threading.Thread(target=work, daemon=True).start())
        self.clock, self.sleep = clock, sleep
        self.batch, self.parallel = batch, parallel
        self.decider = topic.Decider([])
        self.places_version = None
        self.relay_ok = True
        self.relay_silent_at = None  # when a round last reached no phone at all; None once one did
        self.reached_at = 0  # when a round last reached a phone
        self.last_failure = None
        # What the relay answered, by fixed code: sent, gone and rejected once per phone, a failure once per try.
        self.tally = collections.Counter()
        self.took_action_at = {}  # device id -> when it was last sent take_action

    def sync_places(self):
        version, positions = self.devices.positions()
        if version != self.places_version:
            self.decider.set_places([{"name": place_name(position), "lat": position[0], "lon": position[1]}
                                     for position in positions])
            self.places_version = version

    def on_alert(self, alert, received):
        """Returns {(level, late): number of phones} for what was sent."""
        self.sync_places()
        try:
            decisions = self.judge(alert, received)
        except Exception as failure:  # noqa: BLE001 - the rule must never fail silently
            self.notices.note("decider_failed", alert=alert.get("id"), error=f"{type(failure).__name__}: {failure}")
            return self.judge_failed(failure)
        groups = collections.defaultdict(list)
        for decision in decisions:
            position = tuple(float(part) for part in decision["place"].split(","))
            groups[(decision["level"], decision["status"] == "late")].extend(self.devices.ids_at(position))
        # Every group goes out once before any retry, the phones told to take action first.
        leftovers = []
        for level, late in sorted(groups, key=lambda group: (group[0] != "take_action", group[1])):
            out = self.alert_for(alert, level, late, received)
            if level == "take_action":
                self.took_action_at = {device_id: at for device_id, at in self.took_action_at.items()
                                       if received - at < appserver.ALERT_TTL_S}
                self.took_action_at.update(dict.fromkeys(groups[(level, late)], received))
            pending = self.send_round(self.devices.handles(groups[(level, late)]), out)
            if pending:
                leftovers.append((pending, out))
        for pending, out in leftovers:
            self.retry(lambda pending=pending, out=out: self.retry_until_stale(pending, out))
        return {group: len(device_ids) for group, device_ids in groups.items()}

    def judge(self, alert, received):
        """The Decider's decisions. lambda_app.py keeps its state in the table between invocations."""
        return self.decider.judge(alert, received)[0]

    def judge_failed(self, failure):
        """Nothing is sent for that alert. Here the reader goes on; lambda_app.py raises, so the stream retries."""
        return {}

    def alert_for(self, alert, level, late, received):
        magnitude = alert.get("magnitude")
        with_magnitude, without = ALERT_KEYS[level]
        # The level is in the id: an upgrade to take_action is a new alert for the app, a repeat is not.
        out = {"id": f"{alert['id']}:{level}", "receptor": "canarito", "sent_at": int(received),
               "title_loc_key": "ALERT_TITLE", "loc_key": with_magnitude if magnitude is not None else without,
               "loc_args": [f"{magnitude:.1f}"] if magnitude is not None else []}
        if magnitude is not None:
            out["magnitude"] = magnitude
        if late:
            out["late"] = True
        return out

    def push_batch(self, relay, handles, alert):
        """alert None: the daily wake."""
        try:
            return relay.wake(handles) if alert is None else relay.push(handles, alert)
        except appserver.RelayError as error:
            return error

    def send_round(self, pending, alert):
        """One try for every phone in pending ({device_id: handle}), in parallel batches. Returns the phones
        still to try. Gone and rejected phones are forgotten."""
        failure, any_sent = None, False
        relay = self.relay_loader()
        if relay is None:
            failure = "no relay configured"
        else:
            ids = list(pending)
            batches = [ids[start:start + self.batch] for start in range(0, len(ids), self.batch)]
            with concurrent.futures.ThreadPoolExecutor(self.parallel) as pool:
                answers = list(pool.map(lambda chunk: self.push_batch(relay, [pending[i] for i in chunk], alert),
                                        batches))
            for chunk, answer in zip(batches, answers):
                if isinstance(answer, Exception):
                    failure = str(answer)
                    self.tally["relay_error"] += len(chunk)
                    continue
                for device_id, result in zip(chunk, answer):
                    status = result.get("status") if isinstance(result, dict) else None
                    if status in ("sent", "gone", "rejected"):
                        self.tally[status] += 1
                    if status == "sent":
                        any_sent = True
                        del pending[device_id]
                    elif status in ("gone", "rejected"):
                        # ponytail: no notice per phone here; at this size the admin would drown in them.
                        self.devices.forget(device_id, pending[device_id])
                        del pending[device_id]
                    else:
                        failure = result.get("reason", "unknown") if isinstance(result, dict) else "unknown"
                        self.tally[failure] += 1
        if failure:
            self.notices.problem("relay", error=failure)
            self.relay_ok = False
        else:
            self.notices.clear("relay")
            self.relay_ok = True
        # One phone's failed push, or the retries for it alone, is no outage of the relay: the others got theirs.
        now = int(self.clock())
        if any_sent:
            self.reached_at = now
        self.relay_silent_at = now if failure and now - self.reached_at > appserver.ALERT_TTL_S else None
        self.last_failure = failure
        return pending

    def retry_until_stale(self, pending, alert):
        """Like appserver.deliver_alert: every phone that did not get it is tried again while the alert is
        under 3 minutes old. Returns how many never got it."""
        while pending:
            if self.clock() - alert["sent_at"] > appserver.ALERT_TTL_S:
                self.notices.note("alert_not_pushed", count=len(pending), alert=alert["id"],
                                  error=self.last_failure or "")
                return len(pending)
            self.sleep(appserver.RETRY_EVERY_S)
            if alert["id"].endswith(":be_aware"):
                # A phone told to take action since then must not get the weaker alert last.
                # ponytail: any take_action within the alert's 3 minutes counts as the same quake.
                pending = {device_id: handle for device_id, handle in pending.items()
                           if self.took_action_at.get(device_id, 0) < alert["sent_at"] - 90}
                if not pending:
                    return 0
            pending = self.send_round(pending, alert)
        return 0


def canary_login(identity_path, topics, expect=(), wait_s=CANARY_WAIT_S):
    """Logs an identity of its own in to `topics` and returns the ids of the crisis alerts Google pushes within
    wait_s (a running crisis is sent again at each login); it stops early once every id in `expect` came. A
    refused login forgets the identity, so the next run checks in afresh."""
    try:
        identity = json.loads(identity_path.read_text())
    except (OSError, ValueError):
        identity = {}
    if not identity or time.time() - identity.get("last_checkin", 0) >= identity.get("checkin_interval_s", 0):
        identity = topic.checkin(identity)
        topic.save_private(identity_path, identity)
    connection = topic.Connection(identity, topics)
    try:
        try:
            connection.connect()
        except topic.LoginRefused:
            topic.save_private(identity_path, {})
            raise
        seen = set()
        deadline = time.monotonic() + wait_s
        while time.monotonic() < deadline and not (expect and seen >= set(expect)):
            frame = connection.next_frame()
            if frame and frame[0] == topic.TAG_DATA and topic.text(frame[1], 5) == "com.google.android.gms":
                raw = topic.first(frame[1], 21, 2)
                seen.update(alert["id"] for alert in (topic.decode_alerts(raw) if raw else [])
                            if alert.get("kind") in CRISIS_KINDS and alert.get("id"))
        return seen
    finally:
        connection.close()


class CrisisReference:
    """Cells where Google sends a running crisis alert again at each login, read from the listener's evidence:
    the reference the canary needs. A push carries no cell, so the cell is narrowed down: the cells every
    login that got the alert shared, minus those of logins since then that did not get it. Only an answer of
    1 to 4 cells is used, the topics one small login carries."""

    def __init__(self):
        self.logins = []  # {"at", "topics": set, "crisis": set of alert ids}
        self.last = {}  # identity -> its newest login
        self.lock = threading.Lock()  # the evidence reader adds, the canary reads and prunes

    def see(self, entry):
        with self.lock:
            self._see(entry)

    def _see(self, entry):
        kind, name, at = entry.get("kind"), entry.get("identity"), entry.get("at", 0)
        if kind == "login":
            self.last[name] = {"at": at, "topics": set(entry.get("topics") or ()), "crisis": set()}
            self.logins.append(self.last[name])
        elif kind == "push" and name in self.last and at - self.last[name]["at"] <= CANARY_WAIT_S:
            self.last[name]["crisis"].update(alert["id"] for alert in entry.get("alerts") or ()
                                             if alert.get("kind") in CRISIS_KINDS and alert.get("id"))

    def references(self, now, retired=None):
        """{crisis alert id: its topics ("ea.<cell>")} for every crisis narrowed to 1 to 4 cells, the one a login
        got most recently first. An id in `retired` ({id: when}) is left out unless a listener login got it
        again after that."""
        with self.lock:
            self.logins = [login for login in self.logins if now - login["at"] <= REFERENCE_WINDOW_S]
            found = {}
            newest = {}
            for login in self.logins:
                for alert_id in login["crisis"]:
                    newest[alert_id] = max(newest.get(alert_id, 0), login["at"])
            for alert_id in sorted(newest, key=lambda alert_id: (-newest[alert_id], alert_id)):
                hits = [login for login in self.logins if alert_id in login["crisis"]]
                if (retired or {}).get(alert_id, -1) >= max(login["at"] for login in hits):
                    continue
                first = min(login["at"] for login in hits)
                cells = set.intersection(*(login["topics"] for login in hits)) - set().union(
                    *(login["topics"] for login in self.logins if alert_id not in login["crisis"] and login["at"] >= first))
                if 0 < len(cells) <= topic.TOPICS_PER_IDENTITY:
                    found[alert_id] = sorted(cells)
            return found


def missed_quakes(events, positions, received, since, until):
    """(expected, possible): catalog quakes between since and until that match no alert that came. Expected:
    a phone within the radius Google alerts for that magnitude, as catalogs.missed counts a miss. Possible:
    a phone only within the slack band (magnitude + 0.5), where a catalog's magnitude may simply differ
    from Google's, or one where it is not known if Google alerts; those go to the admin, never to every phone.
    A phone where Google does not alert misses nothing: a quake in Japan must not put every phone in doubt."""
    import catalogs
    expected, possible = [], []
    where = {"yes": [], "no": [], "unknown": []}
    for position in positions:
        where[catalogs.google_alerts_at(*position)].append(position)

    def nearest_km(event, places):
        return min((topic.distance_km(lat, lon, event["lat"], event["lon"]) for lat, lon in places), default=math.inf)
    for event in catalogs.merge(events):
        if not since <= event["time"] < until or any(topic.same_quake(event, alert) for alert in received):
            continue
        nearest = nearest_km(event, where["yes"])
        if nearest <= catalogs.radius_km(event["mag"]):
            expected.append(event)
        elif min(nearest, nearest_km(event, where["unknown"])) <= catalogs.radius_km((event["mag"] or 0) + catalogs.MAGNITUDE_SLACK):
            possible.append(event)
    return expected, possible


class RegisterLimit:
    """At most REGISTER_PER_IP_PER_HOUR new phones per address and hour. In memory only, for one hour."""

    def __init__(self, clock=time.time):
        self.clock = clock
        self.times = {}
        self.lock = threading.Lock()

    def allow(self, address):
        with self.lock:
            now = self.clock()
            if len(self.times) > 10_000:
                self.times = {key: times for key, times in self.times.items() if now - times[-1] < 3600}
            times = [at for at in self.times.get(address, []) if now - at < 3600]
            if len(times) >= REGISTER_PER_IP_PER_HOUR:
                self.times[address] = times
                return False
            self.times[address] = times + [now]
            return True


class Server:
    """Everything the shared server holds, so the HTTP side and the threads share one of each."""

    def __init__(self, config_dir, evidence_path, cells_path, relay_loader, send_notice, language="es",
                 max_devices=DEFAULT_MAX_DEVICES, clock=time.time, sleep=time.sleep, retry=None,
                 canary_places=None, canary=canary_login, world_events=None, devices=None, cells=None, reliability=None):
        """`devices`, `cells` and `reliability` replace the files with another store of the same methods (aws_store.py)."""
        self.clock, self.sleep = clock, sleep
        self.devices = devices or Devices(config_dir / "shared-devices.json", max_devices, clock)
        self.cells = cells or Cells(cells_path, clock)
        self.reliability = reliability or appserver.ReliabilityFiles(config_dir / "shared-reliability.json",
                                                                     config_dir / "shared-proven.json")
        self.state = ListenerState(clock())
        self.notices = Notices(send_notice, language, clock)
        self.fanout = Fanout(self.devices, relay_loader, self.notices, clock, sleep, retry=retry)
        self.relay_loader = relay_loader
        self.register_limit = RegisterLimit(clock)
        self.evidence_path = evidence_path
        self.wake_path = config_dir / "shared-woken-until"
        self.started = clock()
        self.canary_identity = config_dir / "canary.identity.json"
        # --canary-place overrides the cells read from the evidence.
        self.canary_override = [f"ea.{topic.cell_token(lat, lon)}" for lat, lon in canary_places or ()]
        self.reference = CrisisReference()
        self.retired = {}  # crisis alert id -> when the canary found it silent
        self.canary, self.world_events = canary, world_events or topic.world_events
        self.canary_ok = self.missed_ok = True
        self.received = []  # every live earthquake alert that came: {"origin", "lat", "lon"}
        self.position = (None, 0)

    def wake_slot(self, device_id):
        """The second of the day this phone is woken: from its id, so the day's wakes are spread evenly
        and each phone gets one every 24 h."""
        return int(appserver.sha(device_id)[:8], 16) % DAY_S

    def wake_once(self):
        """Wakes the phones whose second of the day passed since the last call. Not retried: a phone that
        misses one gets the next, and the app warns by itself if none comes. Dead phones are forgotten."""
        now = self.clock()
        since = getattr(self, "woken_until", None)
        if since is None:
            # Kept on disk: after a restart the phones whose second fell in the downtime are woken now,
            # not a day later (when their app would already warn that the server is silent).
            try:
                since = float(self.wake_path.read_text())
            except (OSError, ValueError):
                since = now - WAKE_EVERY_S  # never run before
        self.woken_until = now
        self.wake_path.write_text(str(now))
        if now - since >= DAY_S:
            due = self.devices.ids()
        else:
            start, end = since % DAY_S, now % DAY_S
            inside = (lambda slot: start <= slot < end) if start <= end else (lambda slot: slot >= start or slot < end)
            due = [device_id for device_id in self.devices.ids() if inside(self.wake_slot(device_id))]
        if due:
            self.fanout.send_round(self.devices.handles(due), None)
        return len(due)

    def start_tail(self):
        """Reads the evidence written so far for the listener's state only: an old alert is not sent again."""
        lines, self.position = read_new_lines(self.evidence_path, (None, 0))
        for entry in lines:
            self.state.see(entry)
            self.reference.see(entry)
        self.refresh_cells()

    def refresh_cells(self):
        skipped = self.cells.refresh(self.devices.positions()[1])
        if skipped:
            self.notices.problem("cells_skipped", count=skipped)
        else:
            self.notices.clear("cells_skipped")

    def tail_once(self):
        lines, self.position = read_new_lines(self.evidence_path, self.position)
        for entry in lines:
            self.state.see(entry)
            self.reference.see(entry)
            if entry.get("kind") != "push" or entry.get("repeated"):
                continue
            for alert in entry.get("alerts") or ():
                if alert.get("kind") == "earthquake" and alert.get("mode") == "live":
                    if alert.get("origin") is not None and alert.get("lat") is not None:
                        self.received = [seen for seen in self.received if self.clock() - seen["origin"] < 2 * 86400]
                        self.received.append({"origin": alert["origin"], "lat": alert["lat"], "lon": alert["lon"]})
                    received = entry.get("at") or self.clock()
                    self.fanout.on_alert(alert, received)
                    self.prove(received, "alert")

    def watch_once(self):
        now = self.clock()
        down = self.state.down_since(now)
        if down is not None:
            self.notices.problem("channel", since=time.strftime("%H:%M", time.localtime(down)))
        else:
            self.notices.clear("channel")
        self.devices.flush()

    def outage(self, now):
        """(kind, since when) of what keeps alerts from leaving, or None: the rules of docs/app-contract.md section 4d.
        A missed quake is left out on purpose, as Google may not have alerted."""
        down = self.state.down_since(now)
        if down is not None:
            return "channel", down
        if not self.canary_ok:
            return "channel", now
        silent_at = self.fanout.relay_silent_at
        if silent_at is not None and now - silent_at <= appserver.PUSH_FAILURE_MEMORY_S:
            return "relay", silent_at
        return None

    def record_once(self):
        now = self.clock()
        appserver.keep_record(self.reliability, now, self.outage(now))

    def prove(self, at, by):
        """Never raises: the next alert must go out even when this cannot be written down."""
        try:
            appserver.keep_proof(self.reliability, at, by)
            self.notices.clear("failed:the last proof", "failed")
        except Exception as failure:  # noqa: BLE001 - whatever the store's failure is, it is told
            self.notices.problem("failed:the last proof", "failed", what="the last proof",
                                 error=f"{type(failure).__name__}: {failure}")

    def canary_once(self):
        """One canary login to the cells of every known reference at once (brain, cn-31v.10). A crisis ends
        some day, and one reference that goes silent cannot tell an ended crisis from a dead channel:
        - one silent while another arrives: it ended; retired, the admin is told, the phones are not;
        - every reference silent, and there were at least two: the channel is suspect, every phone warns;
        - a single reference silent: retired, the admin is told (the phones only warn on two or more);
        - no reference, or a canary that cannot log in: the admin is told, the phones are not.
        Returns None when nothing was tested, else whether the channel answered."""
        now = self.clock()
        references = ({"--canary-place": self.canary_override} if self.canary_override
                      else self.reference.references(now, self.retired))
        if not references:
            self.notices.problem("canary_none")
            self.notices.clear("canary")
            self.canary_ok = True
            return None
        self.notices.clear("canary_none")
        # Whole references only, newest first, up to the topics one login carries: a cell cut off would make its
        # crisis read as silent.
        topics, left_out = set(), []
        for alert_id, cells in list(references.items()):
            if len(topics | set(cells)) <= topic.WIDE_TOPICS:
                topics |= set(cells)
            else:
                left_out.append(alert_id)
                del references[alert_id]
        if left_out:
            self.notices.problem("canary_left_out", count=len(left_out), limit=topic.WIDE_TOPICS)
        else:
            self.notices.clear("canary_left_out")
        topics = sorted(topics)
        expect = set(references) - {"--canary-place"}
        try:
            seen = self.canary(self.canary_identity, topics, expect)
        except Exception as failure:  # noqa: BLE001 - a canary that cannot run is told, never silent
            self.notices.problem("canary_error", error=f"{type(failure).__name__}: {failure}")
            return None
        self.notices.clear("canary_error")
        arrived = {alert_id for alert_id in references if alert_id in seen or (alert_id == "--canary-place" and seen)}
        silent = set(references) - arrived
        if not arrived and len(references) >= 2:
            self.canary_ok = False
            self.notices.problem("canary", error=f"none of {len(references)} running crises came again at login "
                                                 f"({', '.join(sorted(references))})")
            return False
        for alert_id in sorted(silent):
            if alert_id != "--canary-place":
                self.retired[alert_id] = now
            self.notices.note("canary_ended", alert=alert_id, cells=", ".join(references[alert_id]))
        self.canary_ok = True
        self.notices.clear("canary")
        if arrived:
            self.prove(now, "canary")
        return bool(arrived)

    def missed_once(self):
        """Catalog quakes of the last 6 hours (once the catalogs had time to list them) that should have reached
        a phone and did not come. A catalog that cannot be read is told too: it is never read as "none"."""
        from datetime import datetime, timezone
        now = self.clock()
        since = max(self.started, now - MISSED_WINDOW_S)
        events, problems = self.world_events(datetime.fromtimestamp(since, timezone.utc))
        if problems:
            self.notices.problem("catalogs", error="; ".join(problems))
        else:
            self.notices.clear("catalogs")
        import catalogs
        missed, possible = missed_quakes(events, self.devices.positions()[1], self.received, since,
                                         now - catalogs.SETTLE_S)

        def described(quakes):
            return "; ".join(f"M{event['mag']} {event['lat']:.2f}, {event['lon']:.2f} "
                             f"{time.strftime('%H:%M', time.gmtime(event['time']))} UTC" for event in quakes)
        self.missed_ok = not missed
        for key, quakes in (("missed", missed), ("possibly_missed", possible)):
            if quakes:
                self.notices.problem(key, quakes=described(quakes))
            else:
                self.notices.clear(key)
        return missed

    def status(self, device):
        import catalogs
        now = self.clock()
        live = self.state.live_cells(now)
        listening = bool(device.get("pos")) and topic.cell_token(*device["pos"]) in live
        channel_ok = self.state.down_since(now) is None and self.canary_ok and self.missed_ok
        up = bool(live)
        last_7_days = appserver.last_7_days(self.reliability, now)
        # Only what the phone is told depends on the country. An alert that comes for its area goes out all the same.
        alerts_here = catalogs.google_alerts_at(*device["pos"]) if device.get("pos") else "unknown"
        return {"receptor": "canarito", "covered": up and listening and channel_ok and alerts_here == "yes",
                "alerts_here": alerts_here, "receptor_up": up, "relay_ok": self.fanout.relay_ok, "following": True, "listening": listening, "channel_ok": channel_ok,
                **({"last_7_days": last_7_days} if last_7_days else {})}

    def test_push(self, device):
        alert = {"id": f"test-{secrets.token_hex(4)}", "receptor": "canarito", "test": True,
                 "sent_at": int(self.clock()), "title_loc_key": "TEST_TITLE", "loc_key": "TEST_BODY", "loc_args": []}
        try:
            relay = self.relay_loader()
            result = relay.push([device["handle"]], alert)[0] if relay else {"status": "failed"}
        except appserver.RelayError:
            result = {"status": "failed"}
        return isinstance(result, dict) and result.get("status") == "sent"

    def run_forever(self, bind, port):
        self.start_tail()

        def loop(what, step, every):
            while True:
                try:
                    step()
                    self.notices.clear(f"failed:{what}", "failed")
                except Exception as failure:  # noqa: BLE001 - a thread that dies is a silent server
                    self.notices.problem(f"failed:{what}", "failed", what=what, error=f"{type(failure).__name__}: {failure}")
                self.sleep(every)

        for what, step, every in (("reading the evidence", self.tail_once, TAIL_EVERY_S),
                                  ("the watch", self.watch_once, WATCH_EVERY_S),
                                  ("the reliability record", self.record_once, WATCH_EVERY_S),
                                  ("the daily wake", self.wake_once, WAKE_EVERY_S),
                                  ("the canary", self.canary_once, CANARY_EVERY_S),
                                  ("the missed-quake check", self.missed_once, MISSED_EVERY_S),
                                  ("cells.txt", self.refresh_cells, CELLS_REFRESH_S)):
            threading.Thread(target=loop, args=(what, step, every), daemon=True).start()
        make_server(bind, port, self).serve_forever()


def client_address(handler):
    """The phone's address. Behind the local TLS front it is the last X-Forwarded-For entry, the one the
    front itself added; any other sender cannot set it."""
    peer = handler.client_address[0]
    forwarded = handler.headers.get("X-Forwarded-For")
    if peer in ("127.0.0.1", "::1") and forwarded:
        return forwarded.split(",")[-1].strip()
    return peer


class Api:
    """docs/app-contract.md for a shared server, with no socket: /v1/register instead of /v1/pair, the rest as
    before. The threaded server below and lambda_app.py both answer through `answer`. The 10 s limits on position
    and test live here, in memory."""

    def __init__(self, server, clock=time.time):
        self.server, self.clock = server, clock
        self.last_position, self.last_test = {}, {}

    @staticmethod
    def parse(text):
        """The JSON object of a request body, or the failure to answer: as appserver.JsonHandler.json_body."""
        if text is None:
            return None, (413, {"error": "too_large"})
        try:
            parsed = json.loads(text)
        except ValueError:
            parsed = None
        return (parsed, None) if isinstance(parsed, dict) else (None, (400, {"error": "bad_request"}))

    def answer(self, method, path, authorization, text, address):
        """(status, JSON body or None). `text` is the request body, None when it was over appserver.MAX_BODY;
        `address` the caller's, used for the register limit only and never kept past the hour."""
        server = self.server
        if (method, path) == ("POST", "/v1/register"):
            return self.register(text, address)
        if path not in ("/v1/device", "/v1/position", "/v1/status", "/v1/test"):
            return 404, {"error": "not_found"}
        found = server.devices.by_key(authorization[7:]) if authorization.startswith("Bearer ") else None
        if not found:
            return 401, {"error": "bad_key"}
        device_id, device = found
        now = self.clock()
        if (method, path) == ("PUT", "/v1/device"):
            body, failure = self.parse(text)
            if failure:
                return failure
            handle = body.get("handle")
            if not isinstance(handle, str) or not 0 < len(handle) <= 1000:
                return 400, {"error": "bad_request"}
            server.devices.set_handle(device_id, handle)
            return 204, None
        if (method, path) == ("DELETE", "/v1/device"):
            server.devices.remove(device_id)
            return 204, None
        if (method, path) == ("GET", "/v1/status"):
            return 200, server.status(device)
        if (method, path) == ("POST", "/v1/position"):
            body, failure = self.parse(text)
            if failure:
                return failure
            if now - self.last_position.get(device_id, -appserver.POSITION_EVERY_S) < appserver.POSITION_EVERY_S:
                return 429, {"error": "slow_down"}
            position = read_position(body)
            if position is None:
                return 400, {"error": "bad_request"}
            self.last_position[device_id] = now
            server.devices.set_position(device_id, position)
            server.cells.add(position)
            return 204, None
        if (method, path) == ("POST", "/v1/test"):
            if now - self.last_test.get(device_id, -appserver.TEST_EVERY_S) < appserver.TEST_EVERY_S:
                return 429, {"error": "slow_down"}
            self.last_test[device_id] = now
            return (204, None) if server.test_push(device) else (502, {"error": "relay_failed"})
        return 404, {"error": "not_found"}

    def register(self, text, address):
        body, failure = self.parse(text)
        if failure:
            return failure
        handle, position = body.get("handle"), read_position(body)
        if not isinstance(handle, str) or not 0 < len(handle) <= 1000 or position is None:
            return 400, {"error": "bad_request"}
        if not self.server.register_limit.allow(address):
            return 429, {"error": "slow_down"}
        registered = self.server.devices.register(handle, position)
        if registered is None:
            return 503, {"error": "full"}
        try:
            self.server.cells.add(position)
        except Exception:
            # The phone gets an error and no key: without this its row would stay, and each new try would add one.
            self.server.devices.remove(registered["device_id"])
            raise
        return 200, registered


def make_server(bind, port, server, clock=time.time):
    api = Api(server, clock)

    class Handler(appserver.JsonHandler):
        def route(self, method):
            length = int(self.headers.get("Content-Length") or 0)
            text = self.rfile.read(length).decode(errors="replace") if length <= appserver.MAX_BODY else None
            status, body = api.answer(method, urllib.parse.urlsplit(self.path).path,
                                      self.headers.get("Authorization", ""), text, client_address(self))
            self.reply(status, body)

    return ThreadingHTTPServer((bind, port), Handler)
