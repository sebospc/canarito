#!/usr/bin/env python3
"""Canarito: run an Android emulator that receives Google's earthquake early warnings at a
place you choose, and forward them through ntfy to any device you subscribe.

    canarito.py setup --name home --lat 4.711 --lon -74.072
    canarito.py run --name home
    canarito.py test --name home
    canarito.py evidence --name home
    canarito.py serve                       (what the iPhone app talks to)
    canarito.py pair --name home            (shows a QR that pairs an iPhone)

Needs Python 3.9+ and the Android SDK command line tools (sdkmanager, avdmanager) with
ANDROID_HOME set; a JDK only if you build the APK yourself, otherwise run downloads it.
Read README.md first: this is not an official alert system and it can miss alerts.
"""
import argparse
import base64
import hashlib
import json
import os
import platform
import queue
import secrets
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import appserver
import catalogs
import qr
import shared
import topic

PACKAGE = "app.canarito.receptor"
LISTENER = f"{PACKAGE}/.CaptureService"
CONFIG_DIR = Path(os.environ.get("CANARITO_HOME", Path.home() / ".canarito"))
DEFAULT_APK = Path(__file__).resolve().parent / "android/build/outputs/apk/debug/android-debug.apk"
# Used only when nothing was built locally. Pinned to one release and checked against this hash,
# so a replaced file on GitHub is refused instead of installed.
RELEASE_APK_URL = "https://github.com/sebospc/canarito/releases/download/v0.1.0/android-debug.apk"
RELEASE_APK_SHA256 = "c5f5612ba26399467896444e394431cf5358fa228452c6bd0bf073385f141239"
# setup --no-android: the client, as client/lambda-zip.sh builds it (the listener's bootstrap), from 3f4076d.
# ponytail: Linux x86_64 only; a Mac or a Raspberry Pi needs a build of its own (cn-agu.11 plan, ticket 6).
CLIENT_RELEASE_URL = "https://github.com/sebospc/canarito/releases/download/client-v0.1.0/canarito-topic-x86_64-linux"
CLIENT_SHA256 = "8a60a8c22e650c11cf83ec5eaf09d779f63ca000d0fe546b428d6ed5ed7e5fb5"
API_LEVEL = 35
# Play Services asks for a GPS fix once, some 5-7 minutes into a boot, and AEA keeps that
# position. A geo fix sent later changes nothing, so it is repeated through the whole window.
BOOT_WINDOW_S = 12 * 60
FIX_EVERY_S = 3
IDLE_EVERY_S = 30
# An alert was lost on 24-sep-2026 with a ~25 h old location. A fresh boot gets a fresh fix.
# ponytail: blind reboot, ~10 min without coverage each time; reading AEA's own location
# age from dumpsys (the old sensor-health.py) avoids the gap if it ever matters.
REBOOT_EVERY_S = 18 * 60 * 60
# A new emulator took 13 to 60 min before AEA registered, and 1 in 8 never did.
AEA_CHECK_EVERY_S = 5 * 60
AEA_GIVE_UP_S = 90 * 60
EMULATOR_DOWN_AFTER_S = 5 * 60
# adb can drop for a moment (its server dies with whichever receptor started it), while the
# emulator runs on. Only an emulator that stays unreachable this long is killed and started again.
EMULATOR_HUNG_AFTER_S = 10 * 60
# The family hears about a problem only when coverage is gone this long; the admin hears at once.
FAMILY_AFTER_S = 60 * 60
# The receptor keeps listening at the last known place, and ntfy still works without the app
# side, so these are not a loss of coverage. A country without Google's alerts never had any.
NOT_COVERAGE_LOSS = {"no_alerts_here", "alerts_here_unknown", "location_stale", "location_invalid", "relay", "app_server", "app_server_public", "reliability", "unproven", "witness_down", "missed_check", "catalogs_down"}
# A receptor that last showed life longer ago than this was down: it says so when it starts again.
DOWN_NOTICE_AFTER_S = 2 * 60
# A dead computer cannot say it is dead. One quiet message every morning means silence is the alarm.
DAILY_AT_HOUR = 8
# A gap between wall clock and monotonic clock this big means the computer was asleep.
SLEPT_AFTER_S = 60
# An emulator that dies at once must not be relaunched in a tight loop.
RESTART_EVERY_S = 60
MISSED_CHECK_EVERY_S = 10 * 60
# Catalogs that all fail for this long reach the admin. A quake is judged up to catalogs.LOOK_BACK_S (a day) after it,
# so a shorter outage loses nothing, and this leaves the admin most of that day to act.
CATALOGS_DOWN_AFTER_S = 6 * 3600
# Following receptors. Google takes a new location at most every 5 minutes and only after more
# than 1 km, so moving more often or for less changes nothing.
MOVE_AFTER_KM = 1.0
MOVE_EVERY_S = 5 * 60
HOME_KM = 5.0
ASLEEP_AFTER_S = 30 * 60
# OwnTracks stays quiet while a phone does not move, so silence is normal for hours at night.
# ponytail: fixed 6 h; a stricter check needs the phone to send a keep-alive.
NO_POSITION_AFTER_S = 6 * 3600
EMULATOR_GB = 4
# Without Android (setup --no-android, cn-agu.11): one client process listens to the cells of every such receptor.
CLIENT_IDENTITY_SET = "receptors"
# The witness areas (cn-agu.11.4, brain's ruling): 50 busy cells whose alerts prove that Google's channel and this
# computer work between the family's quakes; never that the family's own login does, which its heartbeat and the
# missed-quake check watch. A second client of their own, so the family's login never changes because of them. One list
# for this and the shared server's witness login.
WITNESS_IDENTITY_SET = "witness"
WITNESS_CELLS = Path(__file__).parent / "client" / "src" / "witness_cells.txt"
# With nothing proven for this long the admin hears that the channel is not proven, as lambda_app.UNPROVEN_S.
UNPROVEN_S = 5 * 86400
PROOF_CHECK_EVERY_S = 3600
# A move logs in to new cells; a new login that has not answered by then reaches the admin as not listening.
MOVE_NOTICE_AFTER_S = 15 * 60
# How often run reads the client's lines: a client that stopped reads as not covered this soon, well inside one
# heartbeat (120 s).
LOOK_EVERY_S = 5
# A first login takes a checkin and can wait a minute between tries: no notice before this.
NO_CHANNEL_AFTER_S = 5 * 60
HEARTBEAT_EVERY_S = 5 * 60
NO_ANDROID_YET = ("WARNING: without Android, Canarito only listens for now. It does not send the alerts yet.\n"
                  "Keep the emulator (setup without --no-android) for anyone who needs the alerts.")
# On since cn-agu.11.3, which sends the alerts. Off, a receptor without Android only listens: it never reads as
# covered to a phone, `pair` refuses it, the family link hears nothing from it, and its morning line says so.
NO_ANDROID_SENDS_ALERTS = True
# How often run reads the client's lines for alerts, as the shared server does: an alert waits for nothing slower.
TAIL_EVERY_S = 0.2
# The pauses between tries of an alert to the link, as the receptor app's (android Forwarder.java RETRY_BACKOFF_MS).
LINK_RETRY_S = (0, 0.5, 1, 2, 4)
# The alert's words. Take action: the receptor app's (android RelayPolicy.java). Be aware and late: the iPhone
# app's (ios/tools/translations_en.py). A test keeps the copies equal. Never a distance, never Google's words.
ALERT_WORDS = {
    "es": {"title": "Alerta de sismo", "late": "Alerta de sismo, aviso tardío",
           "take_action": ("Sismo M{:.1f} cerca de tu zona. Protégete ahora.", "Posible sismo cerca de tu zona. Protégete ahora."),
           "be_aware": ("Sismo M{:.1f} cerca de tu zona. Puede sentirse un temblor.",
                        "Posible sismo cerca de tu zona. Puede sentirse un temblor.")},
    "en": {"title": "Earthquake alert", "late": "Earthquake alert, late alert",
           "take_action": ("Earthquake M{:.1f} near you. Take cover now.", "Possible earthquake near you. Take cover now."),
           "be_aware": ("Earthquake M{:.1f} near you. You may feel shaking.", "Possible earthquake near you. You may feel shaking.")},
}

NOTICES = {
    "es": {
        "emulator_down": "El receptor “{name}” no responde desde las {since}.",
        "emulator_down_ok": "El receptor “{name}” volvió a responder.",
        "no_channel": "“{name}” no está escuchando las alertas desde las {since}.",
        "no_channel_ok": "“{name}” volvió a escuchar las alertas.",
        "daily_listening": "{name}: escucha, pero todavía no envía alertas",
        "alert_link_failed": "Una alerta de “{name}” no llegó a su enlace de alertas después de 5 intentos: {error}",
        "alert_failed": "Llegó una alerta y Canarito no pudo decidir a quién avisar en “{name}”: {error}",
        "unproven": "En {days} días no llegó nada del canal de alertas de Google a este computador. Eso solo no es una falla: puede ser calma, o un canal que quedó mudo, y desde aquí no se distingue. Los teléfonos no se avisan por esto.",
        "unproven_ok": "Llegó algo del canal de alertas de Google: el canal y este computador funcionan.",
        "witness_down": "La conexión de prueba de este computador (las zonas testigo) se detuvo: {error}. Canarito la arranca otra vez. Mientras tanto solo falta la prueba de que el canal de Google llega aquí: los receptores siguen escuchando como antes.",
        "witness_down_ok": "La conexión de prueba (las zonas testigo) volvió a conectarse.",
        "missed_check": "La revisión de sismos perdidos de “{name}” falla: {error}. Mientras falle, un canal que quedó mudo no se nota.",
        "missed_check_ok": "La revisión de sismos perdidos de “{name}” funciona otra vez.",
        "catalogs_down": "No se puede revisar si “{name}” perdió algún sismo: ningún catálogo responde desde las {started} ({error}). Cada sismo se revisa hasta un día después.",
        "catalogs_down_ok": "La revisión de sismos perdidos de “{name}” vuelve a leer los catálogos.",
        "aea": "El servicio de sismos de Google no arrancó en “{name}” después de 90 minutos. Canarito reinicia el emulador cada 90 minutos hasta que arranque; si nunca arranca, borra el emulador {avd} y vuelve a correr setup.",
        "aea_ok": "El servicio de sismos de Google ya arrancó en “{name}”.",
        "provision": "No se pudo preparar la app en “{name}”: {error}",
        "provision_ok": "La app en “{name}” quedó lista.",
        "slept": "El computador estuvo suspendido de {start} a {end}. “{name}” no tuvo cobertura en ese tiempo.",
        "family_down": "Canarito “{name}” no tiene cobertura desde las {since}. Te avisamos cuando vuelva.",
        "family_ok": "Canarito “{name}” volvió a tener cobertura.",
        "missed": "Sismo M{mag} a {km} km de “{name}” a las {when} ({sources}). Este receptor no recibió aviso.",
        "possibly": "Posible aviso perdido: sismo M{mag} a {km} km de “{name}” a las {when} ({sources}). Google usa su propia magnitud, así que puede que no haya avisado.",
        "late": "Sismo M{mag} a {km} km de “{name}” a las {when} ({sources}). Solo llegó el aviso tardío de Google, no la alerta temprana.",
        "location_stale": "Canarito no sabe dónde está “{name}” desde las {since}. Revisa OwnTracks en su celular.",
        "location_stale_ok": "Canarito volvió a saber dónde está “{name}”.",
        "location_invalid": "Llegó una posición que Canarito no entiende para “{name}”: {error}",
        "location_invalid_ok": "Las posiciones de “{name}” vuelven a llegar bien.",
        "was_down": "Canarito “{name}” estuvo apagado de {start} a {end} y no tuvo cobertura en ese tiempo.{reason}",
        "reason_reboot": " El computador se reinició.",
        "family_was_down": "Canarito “{name}” no tuvo cobertura de {start} a {end}. Ya volvió.",
        "daily": "Canarito funciona. Si alguna mañana no llega este mensaje, Canarito está caído.\n{lines}",
        "daily_covered": "{name}: cubierto",
        "daily_relayed": "{name}: cubierto por el receptor de {host}",
        "daily_uncovered": "{name}: SIN COBERTURA",
        "daily_no_alerts": "{name}: SIN ALERTAS, Google no envía alertas de sismo en este país",
        "daily_alerts_unknown": "{name}: no se sabe si Google envía alertas de sismo en ese lugar",
        "no_alerts_here": "Google no envía alertas de sismo en el país donde está “{name}”, así que no le llegarán. Los celulares con la app ven que no tienen cobertura.",
        "no_alerts_here_ok": "“{name}” ya no está en un país sin alertas de sismo de Google.",
        "alerts_here_unknown": "No se sabe si Google envía alertas de sismo donde está “{name}”: está junto a una frontera, en el mar o en un lugar que la lista de Google no aclara. Los celulares con la app ven que no tienen cobertura. Si llega una alerta, se envía igual.",
        "alerts_here_unknown_ok": "“{name}” ya no está en un lugar donde no se sabe si Google envía alertas de sismo.",
        "daily_silent": "{name}: NO RESPONDE desde las {since}",
        "app_server": "El servidor de la app (canarito.py serve) no responde en este computador: {error}. Los celulares con la app no pueden emparejarse ni enviar su posición. Las alertas por ntfy siguen.",
        "app_server_ok": "El servidor de la app responde otra vez.",
        "app_server_public": "El servidor de la app funciona aquí, pero no se alcanza desde {url}: {error}. Los celulares con la app no pueden enviar su posición.",
        "app_server_public_ok": "El servidor de la app se alcanza otra vez desde fuera.",
        "reliability": "“{name}” no puede anotar qué tan confiable ha sido: {error}. Las alertas no se afectan.",
        "reliability_ok": "“{name}” volvió a anotar qué tan confiable ha sido.",
        "relay": "Las alertas a los celulares con la app no están saliendo de “{name}”: {error}. Las alertas por ntfy siguen funcionando.",
        "relay_ok": "Las alertas a los celulares con la app de “{name}” vuelven a salir.",
        "device_gone": "El celular “{device}” ya no recibe alertas de “{name}” (borró la app o cambió de servidor). Lo quité de la lista.",
        "alert_not_pushed": "Una alerta de “{name}” no llegó a {count} celular(es) con la app. {error}",
    },
    "en": {
        "emulator_down": "Receptor “{name}” has not answered since {since}.",
        "emulator_down_ok": "Receptor “{name}” is answering again.",
        "no_channel": "“{name}” has not been listening for alerts since {since}.",
        "no_channel_ok": "“{name}” is listening for alerts again.",
        "daily_listening": "{name}: listening, but does not send alerts yet",
        "alert_link_failed": "An alert from “{name}” did not reach its alert link after 5 tries: {error}",
        "alert_failed": "An alert arrived and Canarito could not decide whom to tell at “{name}”: {error}",
        "unproven": "In {days} days nothing came from Google's alert channel to this computer. That alone is not a fault: it may be calm, or a channel that went silent, and this computer cannot tell which. The phones are not warned for this.",
        "unproven_ok": "Something came from Google's alert channel: the channel and this computer work.",
        "witness_down": "This computer's test connection (the witness areas) stopped: {error}. Canarito starts it again. Meanwhile only the proof that Google's channel reaches this computer is missing: the receptors keep listening as before.",
        "witness_down_ok": "The test connection (the witness areas) is logged in again.",
        "missed_check": "The missed-quake check of “{name}” fails: {error}. While it fails, a channel that went silent goes unnoticed.",
        "missed_check_ok": "The missed-quake check of “{name}” works again.",
        "catalogs_down": "Canarito cannot check whether “{name}” missed a quake: no catalog has answered since {started} ({error}). Each quake is checked for up to a day after it.",
        "catalogs_down_ok": "The missed-quake check of “{name}” reads the catalogs again.",
        "aea": "Google's earthquake service did not start on “{name}” after 90 minutes. Canarito restarts the emulator every 90 minutes until it does; if it never does, delete the emulator {avd} and run setup again.",
        "aea_ok": "Google's earthquake service is now running on “{name}”.",
        "provision": "Could not set up the app on “{name}”: {error}",
        "provision_ok": "The app on “{name}” is set up.",
        "slept": "The computer was asleep from {start} to {end}. “{name}” had no coverage then.",
        "family_down": "Canarito “{name}” has no coverage since {since}. We will tell you when it is back.",
        "family_ok": "Canarito “{name}” has coverage again.",
        "missed": "Quake M{mag} {km} km from “{name}” at {when} ({sources}). This receptor got no alert.",
        "possibly": "Possibly missed: quake M{mag} {km} km from “{name}” at {when} ({sources}). Google uses its own magnitude, so it may not have alerted.",
        "late": "Quake M{mag} {km} km from “{name}” at {when} ({sources}). Only Google's later notice arrived, not the early alert.",
        "location_stale": "Canarito has not known where “{name}” is since {since}. Check OwnTracks on their phone.",
        "location_stale_ok": "Canarito knows where “{name}” is again.",
        "location_invalid": "A position for “{name}” arrived that Canarito does not understand: {error}",
        "location_invalid_ok": "Positions for “{name}” arrive fine again.",
        "was_down": "Canarito “{name}” was off from {start} to {end} and had no coverage then.{reason}",
        "reason_reboot": " The computer restarted.",
        "family_was_down": "Canarito “{name}” had no coverage from {start} to {end}. It is back.",
        "daily": "Canarito is working. If this message does not arrive some morning, Canarito is down.\n{lines}",
        "daily_covered": "{name}: covered",
        "daily_relayed": "{name}: covered by {host}'s receptor",
        "daily_uncovered": "{name}: NO COVERAGE",
        "daily_no_alerts": "{name}: NO ALERTS, Google does not send earthquake alerts in this country",
        "daily_alerts_unknown": "{name}: not known if Google sends earthquake alerts in that place",
        "no_alerts_here": "Google does not send earthquake alerts in the country where “{name}” is, so it will not get them. Phones with the app see that they are not covered.",
        "no_alerts_here_ok": "“{name}” is no longer in a country without Google's earthquake alerts.",
        "alerts_here_unknown": "It is not known if Google sends earthquake alerts where “{name}” is: it is next to a border, at sea, or in a place that Google's list does not settle. Phones with the app see that they are not covered. If an alert comes, it is sent all the same.",
        "alerts_here_unknown_ok": "“{name}” is no longer in a place where it is not known if Google sends earthquake alerts.",
        "daily_silent": "{name}: NOT ANSWERING since {since}",
        "app_server": "The app server (canarito.py serve) does not answer on this computer: {error}. Phones with the app cannot pair or send their position. Alerts through ntfy still work.",
        "app_server_ok": "The app server answers again.",
        "app_server_public": "The app server works here, but is not reachable from {url}: {error}. Phones with the app cannot send their position.",
        "app_server_public_ok": "The app server is reachable from outside again.",
        "reliability": "“{name}” cannot write down how reliable it has been: {error}. Alerts are not affected.",
        "reliability_ok": "“{name}” writes down how reliable it has been again.",
        "relay": "Alerts to phones with the app are not leaving “{name}”: {error}. Alerts through ntfy still work.",
        "relay_ok": "Alerts to phones with the app from “{name}” are leaving again.",
        "device_gone": "The phone “{device}” no longer gets alerts from “{name}” (the app was deleted or moved to another server). It was removed from the list.",
        "alert_not_pushed": "An alert from “{name}” did not reach {count} phone(s) with the app. {error}",
    },
}


def log(message):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), message, flush=True)


def sdk_root():
    root = os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT")
    if not root:
        sys.exit("Set ANDROID_HOME to your Android SDK (see docs/self-hosting.md).")
    return Path(root)


def sdk_tool(*parts):
    tool = sdk_root().joinpath(*parts)
    if not tool.exists():
        sys.exit(f"Missing {tool}. Install the Android SDK command line tools (docs/self-hosting.md).")
    return str(tool)


def system_image(machine):
    """An arm64 image on Apple Silicon and ARM Linux; an x86_64 one runs there only translated, if at all."""
    abi = "arm64-v8a" if machine.lower() in ("arm64", "aarch64") else "x86_64"
    # Play Store image: AEA ships inside Play Services, which plain google_apis images also have,
    # but this is the one measured receiving a real alert.
    return f"system-images;android-{API_LEVEL};google_apis_playstore;{abi}"


def relay_config(config, extra_urls=()):
    """What the app reads from files/relay.json. Only what the receptor needs. extra_urls are the
    links of people whose own following receptor sleeps near this one."""
    relay = {"notify_url": config["notify_url"], "name": config["name"], "language": config["language"]}
    for optional in ("notify_token", "heartbeat_url"):
        if config.get(optional):
            relay[optional] = config[optional]
    if extra_urls:
        relay["extra_urls"] = sorted(extra_urls)
    return json.dumps(relay, separators=(",", ":"), sort_keys=True)


def write_relay_command(relay_json):
    """Written from an argument, not stdin: adb sometimes delivered no stdin and left the file
    empty, and an empty relay.json is a receptor that never sends anything."""
    encoded = base64.b64encode(relay_json.encode()).decode()
    return f"run-as {PACKAGE} sh -c 'mkdir -p files && echo {encoded} | base64 -d > files/relay.json'"


def check_coordinates(lat, lon):
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError(f"lat {lat}, lon {lon} is not a place on Earth")


def config_path(name):
    return CONFIG_DIR / f"{name}.json"


def load_config(name):
    try:
        return json.loads(config_path(name).read_text())
    except FileNotFoundError:
        sys.exit(f"No receptor called {name}. Run: canarito.py setup --name {name} --lat ... --lon ...")


def free_port():
    """Each receptor gets its own console port, so several can run on one computer."""
    taken = set()
    for path in CONFIG_DIR.glob("*.json"):
        try:
            taken.add(json.loads(path.read_text())["port"])
        except (ValueError, KeyError):
            pass
    return next(port for port in range(5554, 5682, 2) if port not in taken)


def clock_time(epoch_s):
    return time.strftime("%H:%M", time.localtime(epoch_s))


def post_notice(url, token, body, priority="default", click=None):
    """Never raises: a notice that cannot go out is logged, and the receptor keeps running."""
    request = urllib.request.Request(url, method="POST", data=body.encode(),
                                     headers={"Title": "Canarito", "Priority": priority, "User-Agent": appserver.USER_AGENT})
    if click:
        request.add_header("Click", click)
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=10):
            return True
    except (OSError, ValueError) as error:
        log(f"NOTICE NOT SENT ({error}): {body}")
        return False


class Health:
    """What is wrong with one receptor right now. Each problem is told once when it starts and once
    when it ends: the admin at once, the family only when coverage is gone for FAMILY_AFTER_S."""

    def __init__(self, config, send, clock=time.time):
        self.config = config
        self.send = send  # send(audience, text, priority), audience "admin" or "family"
        self.clock = clock
        self.problems = {}
        self.family_told = False
        self.catalogs_failing_since = None  # report_missed: when every catalog started failing
        self.texts = NOTICES.get(config.get("language"), NOTICES["es"])

    def _text(self, key, **values):
        return self.texts[key].format(name=self.config["name"], avd=self.config.get("avd", ""), **values)

    def problem(self, key, **values):
        if key in self.problems:
            return
        self.problems[key] = self.clock()
        self.send("admin", self._text(key, since=clock_time(self.problems[key]), **values), "high")

    def _coverage_lost_since(self):
        return min((at for key, at in self.problems.items() if key not in NOT_COVERAGE_LOSS), default=None)

    def clear(self, key):
        if self.problems.pop(key, None) is None:
            return
        self.send("admin", self._text(f"{key}_ok"), "default")
        if self._coverage_lost_since() is None and self.family_told:
            self.family_told = False
            self.send("family", self._text("family_ok"), "default")

    def note(self, key, audience="admin", priority="high", **values):
        """Something that already ended, such as a sleep: one message, nothing to clear."""
        self.send(audience, self._text(key, **values), priority)

    def tick(self):
        since = self._coverage_lost_since()
        if since is not None and not self.family_told:
            if self.clock() - since > FAMILY_AFTER_S:
                self.family_told = True
                self.send("family", self._text("family_down", since=clock_time(since)), "high")


def alert_times(evidence_jsonl):
    """(early alerts, later notices): capture times in epoch seconds of Google's notifications."""
    early, late = [], []
    for line in evidence_jsonl.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        channel = event.get("channel_id") or ""
        if event.get("event_type") != "NOTIFICATION_POSTED" or not channel.startswith("eew"):
            continue
        (early if channel.startswith("eew_alert") else late).append(event["captured_at_ms"] / 1000)
    return early, late


def reported_path(name):
    return CONFIG_DIR / f"{name}.reported.json"


def check_missed(config, emulator, health, reported, lat, lon):
    """Tells the admin about quakes this receptor should have caught. Skips the round when the
    evidence cannot be read: no evidence must never read as "no alert"."""
    evidence = emulator.adb("exec-out", "run-as", PACKAGE, "cat", "files/notification-evidence.jsonl", timeout=60)
    if evidence is None:
        return
    report_missed(config, health, reported, lat, lon, *alert_times(evidence))


def report_missed(config, health, reported, lat, lon, early, late):
    """The catalog quakes this receptor got no alert for, told to the admin once each. `early` and `late`: when its
    alerts and Google's later notices came. Returns the quakes that should surely have reached it."""
    if catalogs.google_alerts_at(lat, lon) == "no":
        return []  # nothing to miss: the admin was told once that no alert comes here
    names = config.get("catalogs") or catalogs.catalogs_for(lat, lon)
    events, failed = catalogs.fetch_events(lat, lon, names, time.time())
    for failure in failed:
        log(f"catalog not read: {failure}")
    if len(failed) == len(names):
        health.catalogs_failing_since = health.catalogs_failing_since or time.time()
        if time.time() - health.catalogs_failing_since >= CATALOGS_DOWN_AFTER_S:
            health.problem("catalogs_down", started=clock_time(health.catalogs_failing_since), error="; ".join(failed))
        return []
    health.catalogs_failing_since = None
    health.clear("catalogs_down")
    findings = catalogs.missed(events, lat, lon, early, late, time.time(), reported)
    for event, km, verdict in findings:
        health.note(verdict, mag=f"{event['mag']:.1f}", km=f"{km:.0f}", when=clock_time(event["time"]),
                    sources=", ".join(event["sources"]))
    # Only quakes still inside the look-back window can come up again; older keys are dropped.
    recent = {key: when for key, when in reported.items() if when > time.time() - 2 * catalogs.LOOK_BACK_S}
    reported.clear()
    reported.update(recent)
    reported_path(config["name"]).write_text(json.dumps(recent))
    return [event for event, km, verdict in findings if verdict == "missed"]


def parse_position(text):
    """The location contract: a JSON object with numeric "lat" and "lon". OwnTracks sends exactly
    that with "_type": "location"; its other messages (status, waypoints) are skipped with None.
    Anything else raises ValueError, which the admin hears about. Rounded to about 1 km: Google
    needs no more, and nothing finer is kept."""
    message = json.loads(text)
    if not isinstance(message, dict):
        raise ValueError("not a JSON object")
    if message.get("_type", "location") != "location":
        return None
    lat, lon = message.get("lat"), message.get("lon")
    if not all(isinstance(value, (int, float)) and not isinstance(value, bool) for value in (lat, lon)):
        raise ValueError("lat and lon must be numbers")
    check_coordinates(lat, lon)
    return round(lat, 2), round(lon, 2)


def fixed_receptors():
    """(name, lat, lon) of every receptor on this computer that stays at its place."""
    found = []
    for path in sorted(CONFIG_DIR.glob("*.json")):
        try:
            config = json.loads(path.read_text())
            if "avd" in config and not config.get("follow"):
                found.append((config["name"], config["lat"], config["lon"]))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return found


class Follower:
    """Decides what a following receptor does. Pure, so it can be tested without an emulator:
    feed it positions, call step() on every loop, act on what it returns."""

    def __init__(self, home_receptors, clock=time.monotonic, home_covered=lambda name: True,
                 can_sleep=lambda: True):
        # A list, or a function for hosts that come and go (other people's awake receptors).
        self.home_receptors = home_receptors if callable(home_receptors) else (lambda: home_receptors)
        self.clock = clock
        # Someone who sleeps on this receptor needs it awake.
        self.can_sleep = can_sleep
        # Sleeping hands the alerts to the home receptor, so only a home receptor that can get them counts.
        self.home_covered = home_covered
        self.position = None
        self.applied = None
        self.applied_at = None
        self.near = None
        self.near_since = None
        self.asleep = False

    def update(self, lat, lon):
        self.position = (lat, lon)

    def nearest_home(self):
        hosts = self.home_receptors() if self.position else []
        near = sorted((catalogs.km_between(*self.position, lat, lon), name) for name, lat, lon in hosts)
        return next((name for km, name in near if km <= HOME_KM and self.home_covered(name)), None)

    def step(self):
        """One of "sleep", "wake", "move" or None."""
        if not self.position:
            return None
        now = self.clock()
        near = self.nearest_home()
        if near != self.near:
            self.near, self.near_since = near, now
        if self.asleep:
            if near is None:
                self.asleep = False
                # It boots where the person is now, so that counts as the move.
                self.applied, self.applied_at = self.position, now
                return "wake"
            return None
        if near and now - self.near_since >= ASLEEP_AFTER_S and self.can_sleep():
            self.asleep = True
            return "sleep"
        if self.applied is None or (
                catalogs.km_between(*self.applied, *self.position) > MOVE_AFTER_KM
                and now - self.applied_at >= MOVE_EVERY_S):
            self.applied, self.applied_at = self.position, now
            return "move"
        return None


def status_path(name):
    return CONFIG_DIR / f"{name}.status.json"


def read_status(name):
    try:
        status = json.loads(status_path(name).read_text())
        return status if isinstance(status, dict) else {}
    except (OSError, ValueError):
        return {}


def write_status(name, **fields):
    """Each receptor's process owns its file; others only read it. Replaced whole, so a reader
    never sees half a file."""
    status = {**read_status(name), **fields}
    temporary = status_path(name).with_suffix(".tmp")
    temporary.write_text(json.dumps(status))
    temporary.replace(status_path(name))


def can_relay(name):
    """Every receptor writes whether it can get alerts right now. No file means no."""
    return read_status(name).get("covered") is True


def home_covered(name):
    """Whether someone may sleep on it: it can get alerts and is not about to go down."""
    status = read_status(name)
    return status.get("covered") is True and not status.get("draining")


def safe_to_stop(name):
    """Nobody relies on this receptor and every other awake one can get alerts."""
    return not sleeping_neighbours(name) and others_covered(name)


def sleep_hosts(my_name):
    """Where a following receptor may sleep: fixed receptors, and the awake receptors of people
    whose name sorts before it. The order means two people never sleep on each other."""
    hosts = list(fixed_receptors())
    for path in sorted(CONFIG_DIR.glob("*.status.json")):
        name = path.name[:-len(".status.json")]
        status = read_status(name)
        position = status.get("position")
        if name < my_name and status.get("follow") and not status.get("asleep") and position:
            hosts.append((name, position[0], position[1]))
    return hosts


def sleeping_neighbours(my_name):
    """Alert links of people whose receptor relies on this one: asleep near it, or just woken
    and not yet able to get alerts itself."""
    links = []
    for path in CONFIG_DIR.glob("*.status.json"):
        status = read_status(path.name[:-len(".status.json")])
        if status.get("relay_by") == my_name and status.get("notify_url"):
            links.append(status["notify_url"])
    return sorted(links)


def receptor_position(name):
    status = read_status(name)
    if status.get("position"):
        return tuple(status["position"])
    try:
        config = json.loads(config_path(name).read_text())
        return config["lat"], config["lon"]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def app_position_path(name):
    return CONFIG_DIR / f"{name}.app-position.json"


def save_app_position(name, lat, lon):
    """Where the app intake leaves a phone's position for the receptor process. Replaced whole."""
    temporary = app_position_path(name).with_suffix(".tmp")
    temporary.write_text(json.dumps({"lat": lat, "lon": lon, "at": time.time()}))
    temporary.replace(app_position_path(name))


def read_app_position(name):
    """(lat, lon, at) of the last position the app sent, or None."""
    try:
        saved = json.loads(app_position_path(name).read_text())
        return saved["lat"], saved["lon"], saved["at"]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def relay_ok_path(name):
    return CONFIG_DIR / f"{name}.relay-failing"


def set_relay_ok(name, ok):
    """A file that exists while the last push to the relay failed. Not in the status file: alert
    threads write it while the receptor loop rewrites that one."""
    if ok:
        relay_ok_path(name).unlink(missing_ok=True)
    else:
        relay_ok_path(name).touch()


def receptor_language(name):
    try:
        return json.loads(config_path(name).read_text()).get("language", "es")
    except (OSError, ValueError, AttributeError):
        return "es"


def reliability_files(name):
    return appserver.ReliabilityFiles(CONFIG_DIR / f"{name}.reliability.json", CONFIG_DIR / f"{name}.proven.json")


def keep_reliability(name, health, planned_reboot):
    """One look at whether an alert could reach this receptor's phones, for the last 7 days of GET /v1/status. A
    failure here is told, and never stops the receptor."""
    try:
        status, now = now_status(name), time.time()
        # `listening`, not `covered`: a country where Google does not alert is no outage of this server.
        problem = ("receptor" if not status["listening"] and not planned_reboot else
                   "relay" if not status["relay_ok"] else
                   "maintenance" if not status["listening"] else None)
        appserver.keep_record(reliability_files(name), now, (problem, now) if problem else None)
        health.clear("reliability")
    except Exception as error:  # noqa: BLE001 - whatever it is, the receptor goes on
        health.problem("reliability", error=f"{type(error).__name__}: {error}")


def app_status(name):
    """What GET /v1/status tells a phone: whether its alerts can arrive right now, and how the last 7 days were."""
    last_7_days = appserver.last_7_days(reliability_files(name), time.time())
    return {**now_status(name), **({"last_7_days": last_7_days} if last_7_days else {})}


def alerts_at_receptor(name):
    """catalogs.google_alerts_at for the place where a receptor is now."""
    position = receptor_position(name)
    return catalogs.google_alerts_at(*position) if position else "unknown"


def now_status(name):
    """The status for a phone. `listening`: this receptor, or the one that sends for it, hears Google now. `covered` needs
    that and a country where Google alerts."""
    try:
        config = json.loads(config_path(name).read_text())
    except (OSError, ValueError):
        return {"receptor": name, "covered": False, "alerts_here": "unknown", "listening": False, "receptor_up": False,
                "relay_ok": True, "following": False}
    status = read_status(name)
    try:
        up = time.time() - float(alive_path(name).read_text()) <= DOWN_NOTICE_AFTER_S
    except (OSError, ValueError):
        up = False
    helped = bool(status.get("relay_by")) and home_covered(status["relay_by"])
    listening = up and (status.get("covered") is True or helped)
    alerts_here = alerts_at_receptor(name)
    return {"receptor": name, "covered": listening and alerts_here == "yes", "alerts_here": alerts_here,
            "listening": listening, "receptor_up": up, "relay_ok": not relay_ok_path(name).exists(),
            "following": bool(config.get("follow"))}


def tell_alerts_here(health, lat, lon):
    """Tells the admin once when the receptor is where Google does not alert, or where that is not known."""
    alerts_here = catalogs.google_alerts_at(lat, lon)
    for answer, key in (("no", "no_alerts_here"), ("unknown", "alerts_here_unknown")):
        if alerts_here == answer:
            health.problem(key)
        else:
            health.clear(key)


def country_note(lat, lon):
    """What setup says about the place, or nothing when Google alerts there."""
    return {"yes": "", "no": """
WARNING: Google does not send earthquake alerts in this country, so this receptor will not get any there.
The phones will read that they are not covered. The list of countries: https://support.google.com/android/answer/9319337
""", "unknown": """
WARNING: it is not known if Google sends earthquake alerts in this place. It is next to a border, at sea, or in a place that
Google's list does not settle. The phones will read that they are not covered. An alert that comes is sent all the same.
"""}[catalogs.google_alerts_at(lat, lon)]


def fallback_host(my_name, my_position, current):
    """While a receptor cannot get alerts (starting, restarting, waiting for Google), another one
    that can sends them to its people. An alert for a place some way off is better than none.
    Keeps the current one while it still can; otherwise the nearest that can."""
    can = [name for name in receptor_names() if name != my_name and can_relay(name)]
    if current in can:
        return current

    def km(name):
        position = receptor_position(name)
        return catalogs.km_between(*my_position, *position) if my_position and position else float("inf")
    return min(can, key=lambda name: (km(name), name), default=None)


def others_covered(my_name):
    """Every other receptor here can get alerts, so this one may go down for a while."""
    return all(can_relay(name) for name in receptor_names()
               if name != my_name and not read_status(name).get("asleep"))


def alive_path(name):
    return CONFIG_DIR / f"{name}.alive"


def boot_time():
    try:
        with open("/proc/stat") as stat:
            return next(int(line.split()[1]) for line in stat if line.startswith("btime"))
    except (OSError, StopIteration, ValueError):
        return None


def down_notice(health, last_alive, now, booted_at):
    """Tells about the time this receptor was off: the admin always, the family when it was long."""
    if last_alive is None or now - last_alive <= DOWN_NOTICE_AFTER_S:
        return
    reason = health._text("reason_reboot") if booted_at and booted_at > last_alive else ""
    start, end = clock_time(last_alive), clock_time(now)
    health.note("was_down", start=start, end=end, reason=reason)
    if now - last_alive > FAMILY_AFTER_S:
        health.note("family_was_down", audience="family", start=start, end=end)


def daily_lines(texts, names, now):
    """One line per receptor for the morning message, from the files each receptor keeps."""
    lines = []
    for name in names:
        status = read_status(name)
        try:
            alive = float(alive_path(name).read_text())
        except (OSError, ValueError):
            alive = 0
        if now - alive > DOWN_NOTICE_AFTER_S:
            lines.append(texts["daily_silent"].format(name=name, since=clock_time(alive) if alive else "?"))
        elif (alerts_here := alerts_at_receptor(name)) != "yes":
            lines.append(texts["daily_no_alerts" if alerts_here == "no" else "daily_alerts_unknown"].format(name=name))
        elif status.get("covered"):
            lines.append(texts["daily_covered"].format(name=name))
        elif status.get("relay_by") and home_covered(status["relay_by"]):
            lines.append(texts["daily_relayed"].format(name=name, host=status["relay_by"]))
        else:
            lines.append(texts["daily_uncovered"].format(name=name))
    return lines


def receptor_names():
    names = []
    for path in sorted(CONFIG_DIR.glob("*.json")):
        try:
            config = json.loads(path.read_text())
            if isinstance(config, dict) and "avd" in config:
                names.append(config["name"])
        except (OSError, ValueError, KeyError):
            continue
    return names


def maybe_daily(config, health, now, names=None, marker="daily.sent", lines=None):
    """The receptor whose name sorts first sends the morning message for the whole computer. `names`, `marker` and
    `lines` are those of the receptors without Android, which one `run` keeps apart from the emulators."""
    names = receptor_names() if names is None else names
    lines = daily_lines if lines is None else lines
    if not names or names[0] != config["name"] or time.localtime(now).tm_hour < DAILY_AT_HOUR:
        return
    sent = CONFIG_DIR / marker
    today = time.strftime("%Y-%m-%d", time.localtime(now))
    try:
        if sent.read_text() == today:
            return
    except OSError:
        pass
    sent.write_text(today)
    health.note("daily", priority="low", lines="\n".join(lines(health.texts, names, now)))


def follow_topic(url, token, on_event, resume=False):
    """Reads an ntfy topic for ever, on its own thread. ntfy streams one JSON line per event; a
    dropped connection is retried, never fatal. With resume, a retry asks for what came after the
    last event seen, so an alert posted during the gap is not lost."""
    base = urllib.parse.urlsplit(url)._replace(query="").geturl().rstrip("/") + "/json"
    last_id = None
    while True:
        request = urllib.request.Request(base + (f"?since={last_id}" if resume and last_id else ""),
                                         headers={"User-Agent": appserver.USER_AGENT})
        if token:
            request.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(request, timeout=90) as stream:
                for line in stream:
                    event = json.loads(line)
                    last_id = event.get("id") or last_id
                    on_event(event)
        except (OSError, ValueError) as error:
            log(f"{base}: {error}; reconnecting")
        time.sleep(10)


def follow_locations(url, token, on_message):
    """Reads the location link for ever (OwnTracks posts there)."""
    follow_topic(url, token, lambda event: on_message(event.get("message", "")) if event.get("event") == "message" else None)


def owntracks_link(location_url, name):
    """Opens OwnTracks already pointed at the location link: HTTP mode, moves only."""
    settings = {"_type": "configuration", "mode": 3, "url": location_url, "monitoring": 1,
                "username": name, "deviceId": "canarito", "tid": name[:2]}
    encoded = base64.b64encode(json.dumps(settings).encode()).decode()
    return "owntracks:///config?inline=" + urllib.parse.quote(encoded, safe="")


def total_ram_gb():
    try:
        if sys.platform == "darwin":
            return int(subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True).stdout) / 2**30
        with open("/proc/meminfo") as meminfo:
            return int(meminfo.readline().split()[1]) / 2**20
    except (OSError, ValueError):
        return None


class Emulator:
    def __init__(self, config):
        self.config = config
        self.serial = f"emulator-{config['port']}"
        self.adb_path = sdk_tool("platform-tools", "adb")
        self.position = (config["lat"], config["lon"])
        self.extra_urls = []

    def adb(self, *args, timeout=30, check=False):
        try:
            result = subprocess.run([self.adb_path, "-s", self.serial, *args],
                                    capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            if check:
                raise RuntimeError(f"adb {' '.join(args)} timed out")
            return None
        if check and result.returncode != 0:
            raise RuntimeError(f"adb {' '.join(args)}: {result.stderr.strip() or result.stdout.strip()}")
        return result.stdout if result.returncode == 0 else None

    def start(self):
        emulator = sdk_tool("emulator", "emulator")
        log(f"starting emulator {self.config['avd']} on port {self.config['port']}")
        # Cold boot every time: a snapshot would bring back an old location.
        return subprocess.Popen(
            [emulator, "-avd", self.config["avd"], "-port", str(self.config["port"]), "-no-window",
             "-no-audio", "-no-snapshot", "-no-boot-anim", "-gpu", "swiftshader_indirect"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def process_pattern(self):
        """Matches this receptor's emulator in the process list, and no other receptor's."""
        return f"-avd {self.config['avd']} -port {self.config['port']} "

    def process_alive(self):
        return subprocess.run(["pgrep", "-f", "--", self.process_pattern()],
                              capture_output=True).returncode == 0

    def kill_process(self):
        subprocess.run(["pkill", "-f", "--", self.process_pattern()], capture_output=True)

    def uptime_s(self):
        output = self.adb("shell", "cat", "/proc/uptime", timeout=5)
        try:
            return float(output.split()[0])
        except (AttributeError, IndexError, ValueError):
            return None

    def boot_id(self):
        output = self.adb("shell", "cat", "/proc/sys/kernel/random/boot_id", timeout=5)
        return output.strip() if output else None

    def booted(self):
        return (self.adb("shell", "getprop", "sys.boot_completed", timeout=5) or "").strip() == "1"

    def geo_fix(self):
        # The console wants longitude first.
        self.adb("emu", "geo", "fix", str(self.position[1]), str(self.position[0]), timeout=5)

    def stop(self):
        self.adb("emu", "kill", timeout=20)

    def aea_registered(self):
        """Play Services' earthquake code asks for location under this name once it is alive.
        Without it the emulator looks healthy and can never get an alert."""
        dump = self.adb("shell", "dumpsys", "activity", "service", "com.google.android.gms", timeout=90)
        return dump is not None and "earthquake_alerting" in dump

    def provision(self, apk):
        """Installs the app and its config. Safe to repeat; runs after every boot."""
        if PACKAGE not in (self.adb("shell", "pm", "list", "packages", PACKAGE) or ""):
            # -g grants location: without it the GPS keeper cannot hold GPS open, later geo
            # fixes are ignored and the location ages until AEA stops alerting.
            self.adb("install", "-r", "-g", str(apk), timeout=120, check=True)
        dump = self.adb("shell", "dumpsys", "package", PACKAGE) or ""
        if "android.permission.ACCESS_FINE_LOCATION: granted=true" not in dump:
            raise RuntimeError("the app has no location permission; reinstall it with -g")
        if (self.adb("shell", "cmd", "location", "is-location-enabled") or "").strip() != "true":
            # Only when off: switching it off and on wipes the last location.
            self.adb("shell", "cmd", "location", "set-location-enabled", "true", check=True)
        self.write_relay()

    def write_relay(self):
        relay_json = relay_config(self.config, self.extra_urls)
        for attempt in range(3):
            self.adb("shell", write_relay_command(relay_json))
            # Without a sync a stop soon after can lose the file.
            self.adb("shell", "sync")
            if self.adb("exec-out", "run-as", PACKAGE, "cat", "files/relay.json") == relay_json:
                break
            time.sleep(2)
        else:
            raise RuntimeError("relay.json did not read back as written: the receptor would send nothing")
        # Rebind so the listener reads the config now and not at its next 5 min beat.
        self.adb("shell", "cmd", "notification", "disallow_listener", LISTENER)
        self.adb("shell", "cmd", "notification", "allow_listener", LISTENER, check=True)


def topic_of(ntfy_url):
    return urllib.parse.urlsplit(ntfy_url).path.strip("/")


def server_hint(ntfy_url):
    host = urllib.parse.urlsplit(ntfy_url).netloc
    return "" if host == "ntfy.sh" else f"Turn on \"Use another server\" and enter https://{host}. "


def setup(args):
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    existing = json.loads(config_path(args.name).read_text()) if config_path(args.name).exists() else {}
    # A random topic: anyone who knows an ntfy.sh topic name can read it and post to it.
    notify_url = args.notify_url or existing.get("notify_url") or f"https://ntfy.sh/canarito-{secrets.token_hex(12)}"
    admin_url = args.admin_url or existing.get("admin_url") or f"https://ntfy.sh/canarito-admin-{secrets.token_hex(12)}"
    # cache=no: ntfy passes each position on and stores none.
    location_url = (args.location_url or existing.get("location_url")
                    or f"https://ntfy.sh/canarito-where-{secrets.token_hex(12)}?cache=no") if args.follow else ""
    config = {
        "name": args.name,
        "avd": f"canarito-{args.name}",
        "lat": args.lat,
        "lon": args.lon,
        "port": existing.get("port") or free_port(),
        "notify_url": notify_url,
        "admin_url": admin_url,
        "notify_token": args.notify_token or existing.get("notify_token", ""),
        "heartbeat_url": args.heartbeat_url or existing.get("heartbeat_url", ""),
        "language": args.language,
    }
    if args.follow:
        config["follow"] = True
        config["location_url"] = location_url
    if args.no_android:
        fetch_client()
        config = {key: value for key, value in config.items() if key not in ("avd", "port")} | {"android": False}
        if args.no_witness or existing.get("witness") is False:
            config["witness"] = False
    else:
        prepare_emulator(args.name, config)
    config_path(args.name).write_text(json.dumps(config, indent=2) + "\n")
    config_path(args.name).chmod(0o600)
    print(f"""
Receptor "{args.name}" ready at {args.lat}, {args.lon}.
{country_note(args.lat, args.lon)}
On each device that should get the alerts:
  1. Install ntfy (App Store, Google Play) or open https://ntfy.sh/app in a browser.
  2. In ntfy, tap + and type this topic name: {topic_of(notify_url)}
     {server_hint(notify_url)}Then tap Subscribe.
  3. Allow notifications. On Android, set the subscription to "urgent" so it can ring.

For you, who runs this computer, add a second topic the same way: {topic_of(admin_url)}
It tells you when this receptor stops working and when it is back, and about quakes it missed.

Then start it, and leave it running:
  canarito.py run --name {args.name}
""")
    if args.no_android and not NO_ANDROID_SENDS_ALERTS:
        print(NO_ANDROID_YET)
    if config.get("witness") is False:
        print("No witness login on this computer: nothing proves that Google's channel still works between quakes.\n"
              "Only the check against the quake catalogs remains, and it finds a silent channel only after a quake.\n")
    if args.follow:
        link = owntracks_link(location_url, args.name)
        sent = post_notice(notify_url, config["notify_token"], "Toca aquí con OwnTracks instalado para que Canarito "
                           "te siga. / Tap here with OwnTracks installed so Canarito can follow you.", click=link)
        print(f"""This receptor follows {args.name}. On {args.name}'s phone:
  1. Add the alert topic above in ntfy.
  2. Install OwnTracks (App Store or Google Play). On iPhone, open its Settings and turn on
     "Allow external configuration" first: OwnTracks blocks setup links until you do.
  3. Tap the Canarito message that just arrived{"" if sent else " (it could not be sent; open the link below instead)"}.
     It opens OwnTracks already set up. The same link: {link}
  If the link does not work, set OwnTracks by hand: mode HTTP, URL {location_url}
""")
        if urllib.parse.urlsplit(location_url).hostname == "ntfy.sh":
            print("The position passes through ntfy.sh on its way to this computer. ntfy.sh does not store it,\n"
                  "but it sees it. To keep it on your own server, run setup again with --location-url.\n")


def prepare_emulator(name, config):
    """The emulator's part of setup: the RAM warning, Android's SDK and the AVD."""
    others = [path for path in CONFIG_DIR.glob("*.json")
              if path.name.count(".") == 1 and path != config_path(name)]
    ram = total_ram_gb()
    if ram and (len(others) + 1) * EMULATOR_GB > 0.75 * ram:
        print(f"WARNING: {len(others) + 1} receptors need about {(len(others) + 1) * EMULATOR_GB} GB of RAM and this "
              f"computer has {ram:.0f} GB. An emulator without memory is killed while it boots.")
    image = system_image(platform.machine())
    sdkmanager = sdk_tool("cmdline-tools", "latest", "bin", "sdkmanager")
    image_dir = sdk_root().joinpath(*image.split(";"))
    missing = [package for package, path in (("platform-tools", sdk_root() / "platform-tools"),
                                             ("emulator", sdk_root() / "emulator"),
                                             (image, image_dir)) if not path.exists()]
    if missing:
        log(f"installing {', '.join(missing)} (a few GB the first time)")
        subprocess.run([sdkmanager, *missing], check=True)
    avd_home = Path(os.environ.get("ANDROID_AVD_HOME", Path.home() / ".android/avd"))
    if not (avd_home / f"{config['avd']}.avd").exists():
        avdmanager = sdk_tool("cmdline-tools", "latest", "bin", "avdmanager")
        subprocess.run([avdmanager, "create", "avd", "--name", config["avd"], "--package", image,
                        "--device", "pixel_8"], input="no\n", text=True, check=True)


def verified_download(url, expected_sha256, target):
    """Downloads url to target only when its SHA-256 matches; returns whether it did."""
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": appserver.USER_AGENT}),
                                timeout=60) as response:
        data = response.read()
    if hashlib.sha256(data).hexdigest() != expected_sha256:
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return True


def fetch_client():
    """The client next to the configs, downloaded once and kept only when its SHA-256 matches. When it cannot be had,
    it exits saying what to do, before setup writes anything."""
    system, machine = platform.system(), platform.machine()
    if (system, machine) != ("Linux", "x86_64"):
        sys.exit(f"There is no client built for {system} {machine} yet. Run setup without --no-android: the emulator "
                 "works on this computer.")
    client = CONFIG_DIR / "canarito-topic"
    if client.exists() and hashlib.sha256(client.read_bytes()).hexdigest() == CLIENT_SHA256:
        return
    print(f"Downloading the client from {CLIENT_RELEASE_URL}")
    downloaded = client.with_name("canarito-topic.download")
    try:
        fetched = verified_download(CLIENT_RELEASE_URL, CLIENT_SHA256, downloaded)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            sys.exit(f"The client is not published yet at {CLIENT_RELEASE_URL}. Nothing was set up. For now, run setup "
                     "without --no-android.")
        sys.exit(f"Could not download the client ({error}). Nothing was set up. Try again later.")
    except OSError as error:
        sys.exit(f"Could not download the client ({error}). Nothing was set up. Try again later.")
    if not fetched:
        sys.exit("The downloaded client does not match the expected SHA-256. It was not kept, and nothing was set up.")
    downloaded.chmod(0o755)
    downloaded.replace(client)  # a client that is running keeps its old file


def find_apk(path):
    apk = Path(path)
    if apk.exists():
        return apk
    if apk != DEFAULT_APK:
        sys.exit(f"No APK at {apk}.")
    released = CONFIG_DIR / f"canarito-{RELEASE_APK_SHA256[:12]}.apk"
    if released.exists() and hashlib.sha256(released.read_bytes()).hexdigest() == RELEASE_APK_SHA256:
        return released
    print(f"No local build. Downloading the released APK from {RELEASE_APK_URL}")
    try:
        if verified_download(RELEASE_APK_URL, RELEASE_APK_SHA256, released):
            return released
        sys.exit("The downloaded APK does not match the expected SHA-256. Not installing it. "
                 "Build it yourself (docs/self-hosting.md).")
    except OSError as error:
        sys.exit(f"Could not download the APK ({error}). Build it yourself (docs/self-hosting.md) or pass --apk.")


WATCHDOG_EVERY_S = 60
# One failed check can be a blip; two in a row are a problem.
WATCHDOG_FAILS = 2


def probe_app_server(url, opener=urllib.request.urlopen):
    """None when a Canarito app server answers at url, else why not. An unauthenticated request
    must come back 401 bad_key as JSON: a tunnel's own error page, a 502 or another program on the
    port is not our server."""
    request = urllib.request.Request(url.rstrip("/") + "/v1/status", headers={"User-Agent": appserver.USER_AGENT})
    try:
        with opener(request, timeout=5):
            return "answered without a key"
    except urllib.error.HTTPError as error:
        try:
            if error.code == 401 and json.loads(error.read()).get("error") == "bad_key":
                return None
        except (ValueError, AttributeError):
            pass
        return f"answered {error.code}, not Canarito"
    except (OSError, ValueError) as error:
        return str(error)


def watch_app_server(health, devices, opener=urllib.request.urlopen):
    """One round: checks the local port and the public URL. Silent when the app server was never
    set up. The public check only runs when the local one passes, so one cause gives one notice."""
    saved = devices.snapshot()
    if not saved.get("serve_port"):
        return
    local = probe_app_server(f"http://127.0.0.1:{saved['serve_port']}", opener)
    report(health, "app_server", local)
    if local is None and saved["server_url"]:
        report(health, "app_server_public", probe_app_server(saved["server_url"], opener), url=saved["server_url"])


def report(health, key, error, **values):
    if error is None:
        health.strikes[key] = 0
        health.clear(key)
        return
    health.strikes[key] = health.strikes.get(key, 0) + 1
    if health.strikes[key] >= WATCHDOG_FAILS:
        health.problem(key, error=error, **values)


def start_watchdog(config, health, names=None):
    """The receptor whose name sorts first watches the app server for the whole computer."""
    names = receptor_names() if names is None else names
    if not names or names[0] != config["name"]:
        return
    devices = appserver.Devices(CONFIG_DIR)
    health.strikes = {}

    def loop():
        while True:
            try:
                watch_app_server(health, devices)
            except Exception as error:  # a broken watchdog must say so, not die quietly
                log(f"WATCHDOG ERROR: {error!r}")
            time.sleep(WATCHDOG_EVERY_S)
    threading.Thread(target=loop, daemon=True).start()


def start_alert_forwarding(config, health):
    """Every alert this receptor posts to its link also goes to the phones with the app, through
    the relay. Read from the link itself so the Android side stays as it is. The relay and the
    phones are looked up per alert, so pairing a phone needs no restart."""
    devices = appserver.Devices(CONFIG_DIR)
    name = config["name"]

    def forward(event):
        alert = appserver.alert_from_event(event, name, config["language"], time.time())
        if not alert:
            return
        if time.time() - alert["sent_at"] > appserver.ALERT_TTL_S:
            log(f"alert {alert['id']} is too old to push; skipped")
        else:
            threading.Thread(target=appserver.deliver_alert, daemon=True, args=(
                devices, lambda: appserver.load_relay(CONFIG_DIR), health, name, alert,
                lambda ok: set_relay_ok(name, ok))).start()
        try:
            appserver.keep_proof(reliability_files(name), alert["sent_at"], "alert")
        except OSError as error:
            health.problem("reliability", error=error)
    threading.Thread(target=follow_topic, daemon=True,
                     args=(config["notify_url"], config.get("notify_token"), forward, True)).start()

    def check_relay_forever():
        while True:
            try:
                appserver.check_relay(devices, lambda: appserver.load_relay(CONFIG_DIR), health, name,
                                      lambda ok: set_relay_ok(name, ok))
            except Exception as error:  # a broken check must say so, not die quietly
                log(f"RELAY CHECK ERROR: {error!r}")
            time.sleep(appserver.RELAY_CHECK_EVERY_S)
    threading.Thread(target=check_relay_forever, daemon=True).start()


def run(args):
    config = load_config(args.name)
    if config.get("android") is False:
        return run_without_android()
    apk = find_apk(args.apk)
    links = {"family": config["notify_url"], "admin": config.get("admin_url") or config["notify_url"]}
    health = Health(config, lambda audience, text, priority: post_notice(
        links[audience], config.get("notify_token"), text, priority))
    emulator = Emulator(config)
    start_alert_forwarding(config, health)
    start_watchdog(config, health)
    process = None
    provisioned_boot = None
    aea_seen = False
    aea_checked_at = 0
    down_since = None
    missed_checked_at = -MISSED_CHECK_EVERY_S
    try:
        reported = dict(json.loads(reported_path(config["name"]).read_text()))
    except (OSError, ValueError, TypeError):
        reported = {}
    started_at = -RESTART_EVERY_S
    covered = None
    planned_reboot = False  # from the 18 h reboot until this receptor can get alerts again
    reboot_asked_at_uptime = None  # until a new boot shows that the guest did reboot
    last_uptime = 0
    follower = None
    if config.get("follow"):
        follower = Follower(lambda: sleep_hosts(config["name"]), home_covered=home_covered,
                            can_sleep=lambda: not sleeping_neighbours(config["name"]))
        positions, invalid = [], []

        def on_message(text):
            try:
                position = parse_position(text)
            except ValueError as error:
                invalid.append(str(error))
                return
            if position:
                positions.append(position)

        try:
            saved = read_status(config["name"]).get("position")
        except (TypeError, AttributeError):
            saved = None
        # Until the phone sends a position, the receptor is where setup put it.
        follower.update(*(saved or (config["lat"], config["lon"])))
        if saved:
            emulator.position = tuple(saved)
        last_position_at = last_app_position_at = time.time()
        position_seen = False
        threading.Thread(target=follow_locations, daemon=True,
                         args=(config["location_url"], config.get("notify_token"), on_message)).start()
    try:
        last_alive = float(alive_path(config["name"]).read_text())
    except (OSError, ValueError):
        last_alive = None
    down_notice(health, last_alive, time.time(), boot_time())
    # A host that was sending for this receptor keeps doing so until this one can get alerts.
    relay_by = read_status(config["name"]).get("relay_by")
    # Starts awake and unable to get alerts, whatever an old file says.
    write_status(config["name"], covered=False, asleep=False, draining=False,
                 follow=bool(config.get("follow")), notify_url=config["notify_url"])
    last_wall, last_mono = time.time(), time.monotonic()
    while True:
        # Monotonic time stops while the computer sleeps; the wall clock does not.
        wall, mono = time.time(), time.monotonic()
        if (wall - last_wall) - (mono - last_mono) > SLEPT_AFTER_S:
            health.note("slept", start=clock_time(last_wall), end=clock_time(wall))
        last_wall, last_mono = wall, mono
        alive_path(config["name"]).write_text(str(wall))
        maybe_daily(config, health, wall)
        tell_alerts_here(health, *(follower or emulator).position)

        if follower:
            from_app = read_app_position(config["name"])
            if from_app and from_app[2] > last_app_position_at:
                last_app_position_at = from_app[2]
                positions.append((round(from_app[0], 2), round(from_app[1], 2)))
            if positions and not position_seen:
                log("first position from the location link")
                position_seen = True
            while positions:
                follower.update(*positions.pop(0))
                last_position_at = wall
                health.clear("location_stale")
                health.clear("location_invalid")
            if invalid:
                health.problem("location_invalid", error=invalid[-1])
                invalid.clear()
            if wall - last_position_at > NO_POSITION_AFTER_S:
                health.problem("location_stale")
            action = follower.step()
            if action in ("move", "wake"):
                emulator.position = follower.position
            if action == "move":
                log(f"moving to {follower.position[0]}, {follower.position[1]}")
            elif action == "sleep":
                log(f"asleep: {config['name']} is near {follower.near}, which sends the alerts")
                relay_by = follower.near
                emulator.stop()
                aea_seen = False
                covered = planned_reboot = False
            elif action == "wake":
                # relay_by stays: the host keeps sending until this receptor can get alerts itself.
                log(f"awake: {config['name']} left {relay_by}")
            if action:
                write_status(config["name"], asleep=follower.asleep, relay_by=relay_by,
                             covered=covered is True, position=follower.position)
            if follower.asleep:
                down_since = None
                health.clear("emulator_down")
                keep_reliability(config["name"], health, planned_reboot)
                health.tick()
                time.sleep(IDLE_EVERY_S)
                continue

        uptime = emulator.uptime_s()
        if uptime is not None:
            if uptime < last_uptime:
                aea_seen = False  # a new boot: what the last one had registered is gone
                reboot_asked_at_uptime = None
            elif reboot_asked_at_uptime is not None:
                # The boot that was told to reboot still answers: it did not, and a later crash is no maintenance.
                planned_reboot = False
            last_uptime = uptime
        # Read by following receptors before they sleep on this one.
        now_covered = uptime is not None and aea_seen and provisioned_boot is not None
        if now_covered != covered:
            covered = now_covered
            if covered:
                relay_by = None
                planned_reboot = False
            write_status(config["name"], covered=covered, relay_by=relay_by)
        if not covered:
            fallback = fallback_host(config["name"], emulator.position, relay_by)
            if fallback != relay_by:
                log(f"no coverage here yet; {fallback or 'NO receptor'} sends the alerts meanwhile")
                relay_by = fallback
                write_status(config["name"], relay_by=relay_by)
        keep_reliability(config["name"], health, planned_reboot)
        if uptime is None:
            down_since = down_since or mono
            if mono - down_since > EMULATOR_DOWN_AFTER_S:
                health.problem("emulator_down")
            # 9-oct-2026: restarting one receptor's service took adb down for the others, they started
            # a second emulator over their running one and lost coverage. A live process is left alone.
            alive = emulator.process_alive()
            if alive and mono - down_since > EMULATOR_HUNG_AFTER_S:
                log("emulator unreachable for 10 min; killing it to start again")
                emulator.kill_process()
                alive = False
            if not alive and (process is None or process.poll() is not None) and mono - started_at >= RESTART_EVERY_S:
                process = emulator.start()
                started_at = mono
        else:
            down_since = None
            health.clear("emulator_down")
        booting = uptime is None or uptime < BOOT_WINDOW_S
        # A following receptor repeats its fix: one fix is enough with the GPS keeper, a repeat is free.
        if booting or follower:
            emulator.geo_fix()
        if uptime is not None and emulator.booted():
            boot_id = emulator.boot_id()
            if boot_id and boot_id != provisioned_boot:
                try:
                    emulator.provision(apk)
                    provisioned_boot = boot_id
                    write_status(config["name"], draining=False)
                    # A reboot can come back without AEA, so every boot is checked again.
                    aea_seen, aea_checked_at = False, 0
                    health.clear("provision")
                    log("receptor provisioned; listening for alerts")
                except RuntimeError as error:
                    health.problem("provision", error=error)
                    log(f"PROVISION FAILED, retrying: {error}")
            if not aea_seen and mono - aea_checked_at > AEA_CHECK_EVERY_S:
                aea_checked_at = mono
                aea_seen = emulator.aea_registered()
                if aea_seen:
                    health.clear("aea")
                    log("AEA registered: this receptor can get alerts")
                elif uptime > AEA_GIVE_UP_S:
                    health.problem("aea")
                    log(f"AEA NOT REGISTERED after {uptime / 60:.0f} min; restarting the emulator. If it never "
                        f"registers, delete the AVD {config['avd']} and run setup again.")
                    # On 9-oct-2026 two receptors stayed unregistered for 10 h after a host restart,
                    # through a M8 quake; a plain restart registered both in 6 min.
                    emulator.stop()
            # One at a time, and only once those sleeping on this one are awake and can get alerts:
            # draining makes them wake, and this one keeps sending their alerts until they can.
            if uptime > REBOOT_EVERY_S and not read_status(config["name"]).get("draining"):
                write_status(config["name"], draining=True)
            if uptime > REBOOT_EVERY_S and safe_to_stop(config["name"]):
                log("rebooting for a fresh location")
                # Asked again of a boot that ignored it, the reboot is not planned any more: it is no longer known
                # whether it will happen, and an unknown state must read as an outage.
                if emulator.adb("reboot") is not None and reboot_asked_at_uptime is None:
                    planned_reboot, reboot_asked_at_uptime = True, uptime
                # Long enough for the guest to drop off adb, so this does not fire twice.
                time.sleep(IDLE_EVERY_S)
            if provisioned_boot == boot_id:
                neighbours = sleeping_neighbours(config["name"])
                if neighbours != emulator.extra_urls:
                    emulator.extra_urls = neighbours
                    try:
                        emulator.write_relay()
                        log(f"also sending to {len(neighbours)} sleeping following receptor(s)")
                    except RuntimeError as error:
                        log(f"could not update the links: {error}")
            if mono - missed_checked_at > MISSED_CHECK_EVERY_S:
                missed_checked_at = mono
                check_missed(config, emulator, health, reported, *emulator.position)
        health.tick()
        time.sleep(FIX_EVERY_S if booting else IDLE_EVERY_S)


def receptors_without_android():
    """The config of every receptor here that listens with the client instead of an emulator, by name."""
    found = []
    for path in sorted(CONFIG_DIR.glob("*.json")):
        try:
            config = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(config, dict) and config.get("android") is False:
            found.append(config)
    return found


def client_home(identity_set=CLIENT_IDENTITY_SET):
    """A client's own folder: its identities, its evidence and its lock. Never topic.py's `topic/`: two clients on
    one identity make Google drop one of them."""
    return CONFIG_DIR / "topic-rust" / identity_set


def start_client(cells_path, identity_set):
    """The listener without Android, following a cells file. `setup --no-android` put it next to the configs."""
    return subprocess.Popen([str(CONFIG_DIR / "canarito-topic"), "listen", "--cells", str(cells_path),
                             "--identity-set", identity_set], env={**os.environ, "CANARITO_HOME": str(CONFIG_DIR)})


class ClientProcess:
    """One canarito-topic process, started again a minute after it stops, and the new lines of its evidence. The lines
    an earlier process wrote say nothing about this one."""

    def __init__(self, cells_path, identity_set):
        self.cells_path, self.identity_set = cells_path, identity_set
        self.evidence = client_home(identity_set) / "evidence.jsonl"
        try:
            stat = self.evidence.stat()
            self.position = (stat.st_ino, stat.st_size)
        except FileNotFoundError:
            self.position = (None, 0)
        # Started from the first look: one that cannot start (missing, not executable) is retried and reaches the
        # admin link as not listening, never a quiet exit.
        self.process, self.started_at = None, -RESTART_EVERY_S

    def keep_running(self, mono):
        """What ended the process or kept it from starting since the last call, or None. A process that ended took its
        logins with it, and a killed client writes no last line."""
        exit_code = self.process.poll() if self.process is not None else None
        stopped = None
        if exit_code is not None:
            stopped = f"exit {exit_code}"
            log(f"the {self.identity_set} client stopped ({stopped}); starting it again")
            self.process = None
        if self.process is None and mono - self.started_at >= RESTART_EVERY_S:
            self.started_at = mono
            try:
                self.process = start_client(self.cells_path, self.identity_set)
            except OSError as error:
                stopped = stopped or str(error)
                log(f"could not start the {self.identity_set} client: {error}")
        return stopped

    def new_lines(self):
        lines, self.position = shared.read_new_lines(self.evidence, self.position)
        return lines

    def stop(self):
        if self.process is not None:
            self.process.terminate()


def send_soon(work):
    """Every send of the run without Android goes on its own: an alert never waits for a notice, a link or a relay."""
    threading.Thread(target=work, daemon=True).start()


NOTICE_LINES = {}  # link -> the queue of its notices, each emptied by a thread of its own
NOTICE_LINES_LOCK = threading.Lock()


def post_in_order(url, token, text, priority):
    """Notices to one link go one after the other: a problem and its end arrive in the order they were told. Alerts never
    wait behind them: they have their own way out."""
    with NOTICE_LINES_LOCK:
        if url not in NOTICE_LINES:
            NOTICE_LINES[url] = queue.Queue()
            threading.Thread(target=post_from, args=(url, NOTICE_LINES[url]), daemon=True).start()
    NOTICE_LINES[url].put((token, text, priority))


def post_from(url, line):
    while True:
        token, text, priority = line.get()
        post_notice(url, token, text, priority)


def notice_sender(config):
    links = {"family": config["notify_url"], "admin": config.get("admin_url") or config["notify_url"]}

    def send(audience, text, priority):
        if audience == "family" and not NO_ANDROID_SENDS_ALERTS:
            log(f"not for the family while nothing is sent to them: {text}")  # "coverage is back" would be false
            return
        post_in_order(links[audience], config.get("notify_token"), text, priority)
    return send


def alert_words(language, magnitude, level, late):
    """(title, body) of an alert in the receptor's language."""
    words = ALERT_WORDS.get(language, ALERT_WORDS["es"])
    with_magnitude, without = words[level]
    return words["late" if late else "title"], with_magnitude.format(magnitude) if magnitude is not None else without


def send_to_link(config, title, body, health):
    """One alert to the receptor's alert link, urgent, tried again as the receptor app does. The admin hears when it
    never got there."""
    headers = {"Title": title, "Priority": "urgent", "Tags": "rotating_light", "User-Agent": appserver.USER_AGENT,
               **({"Authorization": f"Bearer {config['notify_token']}"} if config.get("notify_token") else {})}
    error = None
    for pause in LINK_RETRY_S:
        time.sleep(pause)
        try:
            request = urllib.request.Request(config["notify_url"], method="POST", data=body.encode(), headers=headers)
            with urllib.request.urlopen(request, timeout=10):
                return True
        except (OSError, ValueError) as failure:
            error = failure
    health.note("alert_link_failed", error=error)
    return False


class ReceptorsWithoutAndroid:
    """What run knows about each receptor without Android: where it is, whether it can get alerts, and what it was sent.
    An alert goes to each receptor it concerns by shared.py's rule (topic.Decider): its alert link and its paired phones,
    each on its own. The Decider tells each receptor once per quake, however many logins heard it."""

    def __init__(self, configs, healths, now):
        self.configs, self.healths = configs, healths
        self.devices = appserver.Devices(CONFIG_DIR)
        self.places = {}
        for config in configs:
            saved = read_status(config["name"]).get("position") if config.get("follow") else None
            # Until the phone sends a position, a following receptor is where it was last, or where setup put it.
            self.places[config["name"]] = tuple(saved) if isinstance(saved, list) and len(saved) == 2 else (
                config["lat"], config["lon"])
        self.decider = topic.Decider([])
        self.place_decider()
        self.heard = []  # when each live earthquake alert came, for the missed-quake check
        self.missed_until = dict.fromkeys(self.places, 0)
        self.shown = dict.fromkeys(self.places, (False, False))  # (listening, covered) as the status file has them
        self.uncovered_since = dict.fromkeys(self.places, now)
        self.moved_at = dict.fromkeys(self.places)
        self.pinged_at = dict.fromkeys(self.places, 0.0)
        self.position_at = dict.fromkeys(self.places, now)
        self.app_position_at = dict.fromkeys(self.places, now)
        self.incoming = {name: [] for name in self.places}
        self.invalid = {name: [] for name in self.places}

    def place_decider(self):
        self.decider.set_places([{"name": name, "lat": lat, "lon": lon} for name, (lat, lon) in self.places.items()])

    def on_alert(self, alert, received):
        if alert.get("kind") == "earthquake" and alert.get("mode") == "live":
            self.heard = [*(at for at in self.heard if received - at < 2 * catalogs.LOOK_BACK_S), received]
        if not NO_ANDROID_SENDS_ALERTS:
            return
        try:
            decisions = self.decider.judge(alert, received)[0]
        except Exception as failure:  # noqa: BLE001 - the rule must never fail silently
            for health in self.healths.values():
                health.note("alert_failed", error=f"{type(failure).__name__}: {failure}")
            return
        by_name = {config["name"]: config for config in self.configs}
        for decision in decisions:
            self.send(by_name[decision["place"]], alert, decision["level"], decision["status"] == "late", received)

    def send(self, config, alert, level, late, received):
        name, health, language = config["name"], self.healths[config["name"]], config.get("language", "es")
        magnitude = alert.get("magnitude")
        title, body = alert_words(language, magnitude, level, late)
        # docs/app-contract.md section 3. The level is in the id: an upgrade to take action is a new alert for the app.
        phone = {"id": f"{alert['id']}:{level}", "receptor": name, "lang": language,
                 "title": alert_words(language, magnitude, level, False)[0], "body": body, "sent_at": int(received),
                 **({"magnitude": magnitude} if magnitude is not None else {}), **({"late": True} if late else {})}
        send_soon(lambda: send_to_link(config, title, body, health))
        send_soon(lambda: appserver.deliver_alert(self.devices, lambda: appserver.load_relay(CONFIG_DIR), health, name,
                                                  phone, lambda ok: set_relay_ok(name, ok)))

    def prove(self, at, by):
        """Something really came through Google's channel: any alert, on any cell, the witness areas' too."""
        for name, health in self.healths.items():
            try:
                appserver.keep_proof(reliability_files(name), at, by)
            except OSError as error:
                health.problem("reliability", error=error)

    def admins(self):
        """One receptor's Health per admin link: a notice about this computer, not about one receptor, reaches each
        admin once."""
        first = {}
        for config in self.configs:
            first.setdefault(config.get("admin_url") or config["notify_url"], self.healths[config["name"]])
        return list(first.values())

    def check_proof(self, now, started):
        """Calm and a silent channel look the same from here, so this goes to the admin and never to the phones."""
        proofs = [reliability_files(name).read_proof() for name in self.healths]
        silent_s = now - max((proof["at"] for proof in proofs if proof), default=started)
        for health in self.admins():
            if silent_s >= UNPROVEN_S:
                health.problem("unproven", days=int(silent_s // 86400))
            else:
                health.clear("unproven")

    def location_message(self, name):
        """What follow_locations calls with each message of a following receptor's location link."""
        def heard(text):
            try:
                position = parse_position(text)
            except ValueError as error:
                self.invalid[name].append(str(error))
                return
            if position:
                self.incoming[name].append(position)
        return heard

    def follow(self, config, now):
        """One look at where a following receptor's person is. Returns whether it moved: its new cells are then
        listened to with a login of their own, and its old ones stay until that login has answered."""
        name, health = config["name"], self.healths[config["name"]]
        from_app = read_app_position(name)
        if from_app and from_app[2] > self.app_position_at[name]:
            self.app_position_at[name] = from_app[2]
            self.incoming[name].append((round(from_app[0], 2), round(from_app[1], 2)))
        moved = False
        while self.incoming[name]:
            position = self.incoming[name].pop(0)
            self.position_at[name] = now
            health.clear("location_stale")
            health.clear("location_invalid")
            if position != self.places[name]:
                log(f"{name} moves to {position[0]}, {position[1]}")
                self.places[name], self.moved_at[name], moved = position, now, True
        if moved:
            self.place_decider()
            write_status(name, position=list(self.places[name]))
        if self.invalid[name]:
            health.problem("location_invalid", error=self.invalid[name][-1])
            self.invalid[name].clear()
        if now - self.position_at[name] > NO_POSITION_AFTER_S:
            health.problem("location_stale")
        return moved

    def look(self, config, live, now):
        """Covered while a live login holds the cell of its place now, it sends alerts, and no quake it surely should
        have heard went unheard."""
        name, health = config["name"], self.healths[config["name"]]
        listening = topic.cell_token(*self.places[name]) in live
        covered = listening and NO_ANDROID_SENDS_ALERTS and now >= self.missed_until[name]
        alive_path(name).write_text(str(now))
        if (listening, covered) != self.shown[name]:
            self.shown[name] = (listening, covered)
            write_status(name, covered=covered, listening=listening)
        if listening:
            self.uncovered_since[name] = self.moved_at[name] = None
            health.clear("no_channel")
            if config.get("heartbeat_url") and now - self.pinged_at[name] >= HEARTBEAT_EVERY_S:
                self.pinged_at[name] = now
                threading.Thread(target=ping, args=(config["heartbeat_url"],), daemon=True).start()
        else:
            self.uncovered_since[name] = self.uncovered_since[name] or now
            wait = MOVE_NOTICE_AFTER_S if self.moved_at[name] is not None else NO_CHANNEL_AFTER_S
            if now - self.uncovered_since[name] > wait:
                health.problem("no_channel")
        tell_alerts_here(health, *self.places[name])
        keep_reliability(name, health, False)
        health.tick()

    def check_missed(self, reported):
        """One round of the missed-quake check, each receptor at its place now. A quake it surely should have heard and
        that came on no login keeps it from reading as covered for MISSED_WINDOW_S after the quake, as on the shared
        server. There are no later notices from Google here, only the alerts."""
        for config in self.configs:
            name, health = config["name"], self.healths[config["name"]]
            try:
                missed = report_missed(config, health, reported[name], *self.places[name], self.heard, [])
            except Exception as failure:  # noqa: BLE001 - only this check sees a deaf channel: its failure is told
                health.problem("missed_check", error=f"{type(failure).__name__}: {failure}")
                continue
            health.clear("missed_check")
            for event in missed:
                self.missed_until[name] = max(self.missed_until[name], event["time"] + shared.MISSED_WINDOW_S)


def listening_lines(texts, names, now):
    """The morning lines while a receptor without Android only listens: never "covered"."""
    return [texts["daily_listening" if read_status(name).get("listening") else "daily_uncovered"].format(name=name)
            for name in names]


def ping(url):
    """--heartbeat-url: something outside this computer hears that it still listens."""
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": appserver.USER_AGENT}), timeout=10):
            pass
    except (OSError, ValueError) as error:
        log(f"heartbeat not sent: {error}")


def start_relay_check(name, health, devices):
    """Between alerts, as for an emulator: the admin and the app hear that the relay is down before a quake finds out."""
    def loop():
        while True:
            try:
                appserver.check_relay(devices, lambda: appserver.load_relay(CONFIG_DIR), health, name,
                                      lambda ok: set_relay_ok(name, ok))
            except Exception as error:  # a broken check must say so, not die quietly
                log(f"RELAY CHECK ERROR: {error!r}")
            time.sleep(appserver.RELAY_CHECK_EVERY_S)
    threading.Thread(target=loop, daemon=True).start()


def start_missed_check(receptors):
    """Every MISSED_CHECK_EVERY_S, away from the loop that reads the alerts: the catalogs can take a minute."""
    reported = {}
    for name in receptors.places:
        try:
            reported[name] = dict(json.loads(reported_path(name).read_text()))
        except (OSError, ValueError, TypeError):
            reported[name] = {}

    def loop():
        while True:
            time.sleep(MISSED_CHECK_EVERY_S)
            try:
                receptors.check_missed(reported)
            except Exception as error:  # a broken check must say so, not die quietly
                log(f"MISSED CHECK ERROR: {error!r}")
    threading.Thread(target=loop, daemon=True).start()


def witness_cells_file():
    """The witness areas, in the cells file of their own client. Raises OSError without the list."""
    tokens = [line.strip() for line in WITNESS_CELLS.read_text().splitlines() if not line.startswith("#")]
    path = CONFIG_DIR / "witness-cells.txt"
    path.write_text("".join(f"{token}\n" for token in tokens if token))
    return path


def run_without_android():
    """Every receptor set up with --no-android, in one process. One client listens to all their cells and a second one
    to the witness areas. A receptor is covered while a live login of the first holds the cell of its place."""
    import fcntl
    import signal
    lock = open(CONFIG_DIR / "no-android.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.close()
        sys.exit("Another `canarito.py run` already listens for every receptor without Android.")
    if not NO_ANDROID_SENDS_ALERTS:
        log(NO_ANDROID_YET)
    configs = receptors_without_android()
    names = [config["name"] for config in configs]
    started = now = time.time()
    healths = {config["name"]: Health(config, notice_sender(config), time.time) for config in configs}
    receptors = ReceptorsWithoutAndroid(configs, healths, now)
    for config in configs:
        try:
            last_alive = float(alive_path(config["name"]).read_text())
        except (OSError, ValueError):
            last_alive = None
        down_notice(healths[config["name"]], last_alive, now, boot_time())
        write_status(config["name"], covered=False, listening=False, asleep=False, draining=False,
                     follow=bool(config.get("follow")), notify_url=config["notify_url"])
    start_watchdog(configs[0], healths[names[0]], names)
    for config in configs:
        start_relay_check(config["name"], healths[config["name"]], receptors.devices)
    start_missed_check(receptors)
    followers = [config for config in configs if config.get("follow")]
    for config in followers:
        threading.Thread(target=follow_locations, daemon=True, args=(
            config["location_url"], config.get("notify_token"), receptors.location_message(config["name"]))).start()
    cells = shared.Cells(CONFIG_DIR / "cells.txt")
    cells.refresh(receptors.places.values())
    family = ClientProcess(cells.path, CLIENT_IDENTITY_SET)
    witness_on = all(config.get("witness") is not False for config in configs)
    clients = [family]
    if witness_on:
        try:
            clients.append(ClientProcess(witness_cells_file(), WITNESS_IDENTITY_SET))
        except OSError as error:  # a partial copy of the repository: told as a test connection that never started
            for health in receptors.admins():
                health.problem("witness_down", error=error)
    # Stopped by systemd or by hand: a client left running would keep its identities locked from the next one.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    state = shared.ListenerState(now)
    looked_at = proof_checked_at = -LOOK_EVERY_S
    try:
        while True:
            now, mono = time.time(), time.monotonic()
            if family.keep_running(mono):
                state = shared.ListenerState(now)
            # The witness's end stops only the proof: covered stays, and the family's client goes on.
            for witness in clients[1:]:
                stopped = witness.keep_running(mono)
                for health in receptors.admins() if stopped else ():
                    health.problem("witness_down", error=stopped)
            for client in clients:
                for entry in client.new_lines():
                    if client is family:
                        state.see(entry)
                    elif entry.get("kind") == "login":
                        for health in receptors.admins():
                            health.clear("witness_down")
                    if entry.get("kind") != "push":
                        continue
                    received = entry.get("at") or now
                    # A witness area's alert proves the channel and reaches nobody.
                    if client is family and not entry.get("repeated"):
                        for alert in entry.get("alerts") or ():
                            receptors.on_alert(alert, received)
                    # After the alert, which waits for no file.
                    receptors.prove(received, "alert" if client is family else "witness")
            if mono - looked_at < LOOK_EVERY_S:
                time.sleep(TAIL_EVERY_S)
                continue
            looked_at = mono
            moved = [receptors.follow(config, now) for config in followers]  # every follower looked at, every time
            if any(moved):
                cells.refresh(receptors.places.values())
            live = state.live_cells(now) if family.process is not None else set()
            for config in configs:
                receptors.look(config, live, now)
            if witness_on and mono - proof_checked_at >= PROOF_CHECK_EVERY_S:
                proof_checked_at = mono
                receptors.check_proof(now, started)
            maybe_daily(configs[0], healths[names[0]], now, names, "daily-no-android.sent",
                        daily_lines if NO_ANDROID_SENDS_ALERTS else listening_lines)
            time.sleep(TAIL_EVERY_S)
    finally:
        for client in clients:
            client.stop()
        lock.close()


def test(args):
    config = load_config(args.name)
    request = urllib.request.Request(config["notify_url"], method="POST",
                                     data="Canarito test. If you see this, the phone side works.".encode(),
                                     headers={"Title": "Canarito test", "Tags": "white_check_mark",
                                              "User-Agent": appserver.USER_AGENT})
    if config.get("notify_token"):
        request.add_header("Authorization", f"Bearer {config['notify_token']}")
    with urllib.request.urlopen(request, timeout=10) as response:
        print(f"ntfy answered {response.status}: check your phone.")
    if config.get("admin_url") and post_notice(config["admin_url"], config.get("notify_token"),
                                               "Canarito test on the admin link."):
        print("admin link: test sent.")
    if config.get("android") is False:
        print(f"listening: {'yes' if read_status(args.name).get('listening') else 'NO'}")
        if not NO_ANDROID_SENDS_ALERTS:
            print(NO_ANDROID_YET)
        return
    emulator = Emulator(config)
    relay = emulator.adb("exec-out", "run-as", PACKAGE, "cat", "files/relay.json", timeout=10)
    listeners = emulator.adb("shell", "settings", "get", "secure", "enabled_notification_listeners", timeout=10) or ""
    uptime = emulator.uptime_s()
    print(f"emulator {emulator.serial}: {'up %.0f min' % (uptime / 60) if uptime else 'NOT RUNNING'}")
    print(f"relay.json: {'ok' if relay == relay_config(config) else 'MISSING OR STALE'}")
    print(f"listener: {'allowed' if PACKAGE in listeners else 'NOT ALLOWED'}")
    if uptime:
        print(f"AEA: {'registered' if emulator.aea_registered() else 'NOT REGISTERED (normal up to 60 min after the first boot)'}")
    print("A real alert can only be tested by a real quake. See README.md, What can go wrong.")


def evidence(args):
    output = Emulator(load_config(args.name)).adb(
        "exec-out", "run-as", PACKAGE, "cat", "files/notification-evidence.jsonl", timeout=30)
    if output is None:
        sys.exit("Could not read the evidence file. Is the emulator running?")
    sys.stdout.write(output)


def drain(args):
    """Before stopping a receptor by hand (an update, a restart): wakes those who sleep on it and
    waits until stopping it leaves nobody without coverage. The receptor clears it when it starts."""
    if load_config(args.name).get("android") is False:
        print(f"Nothing to wait for: nobody relies on {args.name} without Android. Stop it when you want.")
        return
    write_status(args.name, draining=True)
    while not safe_to_stop(args.name):
        print("waiting: others are still starting or rely on it", flush=True)
        time.sleep(IDLE_EVERY_S)
    print(f"Safe to stop {args.name} now.")


def remove(args):
    """Deletes a receptor: its emulator and every file Canarito keeps for it."""
    config = load_config(args.name)
    if config.get("avd"):
        avdmanager = sdk_tool("cmdline-tools", "latest", "bin", "avdmanager")
        subprocess.run([avdmanager, "delete", "avd", "--name", config["avd"]], check=False)
    for path in (config_path(args.name), status_path(args.name), alive_path(args.name), reported_path(args.name),
                 app_position_path(args.name), relay_ok_path(args.name),
                 reliability_files(args.name).record_path, reliability_files(args.name).proof_path):
        path.unlink(missing_ok=True)
    print(f"Receptor \"{args.name}\" removed. If a service runs it (systemd canarito@{args.name}), disable it.")


def reachable_url(url):
    """HTTPS, or plain HTTP only for this computer (a simulator): a phone must never send its
    position or key in the clear over a network."""
    parts = urllib.parse.urlsplit(url)
    return parts.scheme == "https" and bool(parts.hostname) or (
        parts.scheme == "http" and parts.hostname in ("localhost", "127.0.0.1"))


def pair(args):
    """Shows a QR that pairs one iPhone with a receptor. The secret works once, for 10 minutes."""
    if load_config(args.name).get("android") is False and not NO_ANDROID_SENDS_ALERTS:
        sys.exit(NO_ANDROID_YET)
    devices = appserver.Devices(CONFIG_DIR)
    if args.demo_off:
        print(f"Demo mode off: the demo code no longer works, {devices.end_demo()} demo phone(s) removed.")
        return
    if args.server_url:
        if not reachable_url(args.server_url):
            sys.exit("--server-url must be https:// (http:// only for localhost).")
        devices.set_server_url(args.server_url)
    server_url = devices.snapshot()["server_url"]
    if not server_url:
        sys.exit("Say where phones reach this server, once: canarito.py pair --name NAME --server-url https://...")
    relay = appserver.load_relay(CONFIG_DIR)
    if args.relay_url and (not relay or relay.url != args.relay_url.rstrip("/")):
        if not reachable_url(args.relay_url):
            sys.exit("--relay-url must be https:// (http:// only for localhost).")
        try:
            relay = appserver.register_relay(CONFIG_DIR, args.relay_url)
        except appserver.RelayError as error:
            sys.exit(f"Could not register at the relay: {error}")
    if not relay:
        sys.exit("Say which push relay to use, once: canarito.py pair --name NAME --relay-url https://...")
    url = appserver.pairing_url(server_url, devices.new_pairing(args.name, time.time(), demo=args.demo), relay)
    modules = qr.encode(url)
    image = CONFIG_DIR / (f"pair-{args.name}-demo.png" if args.demo else f"pair-{args.name}.png")
    image.write_bytes(qr.png(modules))
    image.chmod(0o600)
    print(qr.terminal(modules))
    if args.demo:
        print(f"""
DEMO CODE for App Review. It works for any number of phones until you run:
  canarito.py pair --name {args.name} --demo-off
Phones paired with it get test alerts only, never real ones, and their positions are ignored.
Use it only on a server with no real people. Keep {image} private: it is the key.
{url}
""")
        return
    print(f"""
Open the Canarito app and scan this code. It pairs one phone with "{args.name}" and stops working
after 10 minutes. Delete {image} when done.
No camera? Paste this in the app instead:
{url}
""")


def drill(args):
    """A fake alert, clearly marked, through the real push path to the phones of one receptor only:
    the app shows its full alert screen and plays the alert sound. It does not touch the receptor's
    ntfy link, so nobody on Android sees it, and it is limited to one every 10 minutes."""
    config = load_config(args.name)
    wait = appserver.drill_wait(CONFIG_DIR / f"{args.name}.drill-at", time.time())
    if wait:
        sys.exit(f"A drill was sent less than 10 minutes ago. Try again in {int(wait // 60) + 1} min.")
    devices = appserver.Devices(CONFIG_DIR)
    phones = len(devices.handles_for(args.name))
    if not phones:
        sys.exit(f'No phones are paired with "{args.name}" (demo phones never get drills).')
    health = Health(config, lambda audience, text, priority: post_notice(
        config.get("admin_url") or config["notify_url"], config.get("notify_token"), text, priority))
    alert = appserver.drill_alert(args.name, config["language"], time.time())
    log(f"drill {alert['id']} to {phones} phone(s) of {args.name}")
    missed = appserver.deliver_alert(devices, lambda: appserver.load_relay(CONFIG_DIR), health, args.name,
                                     alert, lambda ok: set_relay_ok(args.name, ok))
    if missed:
        sys.exit(f"The drill did not reach {missed} of {phones} phone(s). The admin link has the reason.")
    print(f"Drill sent to {phones} phone(s).")


def parse_canary_place(value):
    lat, lon = (float(part) for part in value.split(","))
    check_coordinates(lat, lon)
    return lat, lon


def serve(args):
    """What the app talks to: pairing, positions, status. Put HTTPS in front of it (a tunnel or a
    reverse proxy); it listens on this computer only unless told otherwise."""
    if args.shared:
        if not (args.evidence and args.cells and args.admin_url):
            sys.exit("--shared needs --evidence, --cells and --admin-url")
        if args.canary_place and len(args.canary_place) > 4:
            sys.exit("--canary-place: at most 4, the topics a real phone sends")
        import shared
        server = shared.Server(CONFIG_DIR, Path(args.evidence).expanduser(), Path(args.cells).expanduser(),
                               lambda: appserver.load_relay(CONFIG_DIR),
                               lambda text, priority: post_notice(args.admin_url, args.admin_token, text, priority),
                               args.language, args.max_devices,
                               canary_places=args.canary_place)
        log(f"shared app server on {args.bind}:{args.port}")
        server.run_forever(args.bind, args.port)
        return
    appserver.Devices(CONFIG_DIR).set_serve_port(args.port)
    server = appserver.make_server(args.bind, args.port, appserver.Devices(CONFIG_DIR),
                                   lambda: appserver.load_relay(CONFIG_DIR), app_status, receptor_language,
                                   save_app_position, parse_position)
    log(f"app server on {args.bind}:{args.port}")
    server.serve_forever()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)

    setup_parser = commands.add_parser("setup", help="create or update a receptor")
    setup_parser.add_argument("--name", default="home")
    setup_parser.add_argument("--lat", type=float, required=True)
    setup_parser.add_argument("--lon", type=float, required=True)
    setup_parser.add_argument("--notify-url", help="ntfy topic URL (default: a new random ntfy.sh topic)")
    setup_parser.add_argument("--follow", action="store_true",
                              help="this receptor follows one person's phone (lat/lon is where it starts)")
    setup_parser.add_argument("--location-url", help="ntfy topic URL the phone posts its position to")
    setup_parser.add_argument("--admin-url", help="ntfy topic URL for health notices (default: a new random ntfy.sh topic)")
    setup_parser.add_argument("--notify-token", help="ntfy access token, for a protected topic")
    setup_parser.add_argument("--heartbeat-url", help="pinged every 5 min, e.g. a healthchecks.io check")
    setup_parser.add_argument("--language", choices=("es", "en"), default="es")
    # Hidden until it sends alerts too (cn-agu.11.3); the last patch of cn-agu.11 makes it the default.
    setup_parser.add_argument("--no-android", action="store_true", help=argparse.SUPPRESS)
    # Hidden with --no-android until cn-agu.11.5 writes the docs: this computer makes no witness login.
    setup_parser.add_argument("--no-witness", action="store_true", help=argparse.SUPPRESS)
    setup_parser.set_defaults(handler=setup)

    run_parser = commands.add_parser("run", help="start the receptor and keep it alive (foreground)")
    run_parser.add_argument("--name", default="home")
    run_parser.add_argument("--apk", default=str(DEFAULT_APK))
    run_parser.set_defaults(handler=run)

    test_parser = commands.add_parser("test", help="send a test message and check the receptor")
    test_parser.add_argument("--name", default="home")
    test_parser.set_defaults(handler=test)

    evidence_parser = commands.add_parser("evidence", help="print everything the receptor captured")
    evidence_parser.add_argument("--name", default="home")
    evidence_parser.set_defaults(handler=evidence)

    drain_parser = commands.add_parser("drain", help="wait until a receptor can be stopped without leaving anyone uncovered")
    drain_parser.add_argument("--name", required=True)
    drain_parser.set_defaults(handler=drain)

    remove_parser = commands.add_parser("remove", help="delete a receptor and its emulator")
    remove_parser.add_argument("--name", required=True)
    remove_parser.set_defaults(handler=remove)

    pair_parser = commands.add_parser("pair", help="show a QR that pairs an iPhone with a receptor")
    pair_parser.add_argument("--name", required=True)
    pair_parser.add_argument("--server-url", help="https URL phones use to reach this server (kept for next time)")
    pair_parser.add_argument("--relay-url", help="push relay URL; registers this server there (kept for next time)")
    pair_parser.add_argument("--demo", action="store_true",
                             help="App Review: a reusable code whose phones get test alerts only (off by default)")
    pair_parser.add_argument("--demo-off", action="store_true", help="turn demo mode off and remove its phones")
    pair_parser.set_defaults(handler=pair)

    drill_parser = commands.add_parser("drill", help="send a marked drill alert to the iPhones of a receptor")
    drill_parser.add_argument("--name", required=True)
    drill_parser.set_defaults(handler=drill)

    serve_parser = commands.add_parser("serve", help="run the server the iPhone app talks to")
    serve_parser.add_argument("--bind", default="127.0.0.1")
    serve_parser.add_argument("--port", type=int, default=8787)
    serve_parser.add_argument("--shared", action="store_true",
                              help="the default shared server: phones join with no QR (docs/app-contract.md)")
    serve_parser.add_argument("--evidence", help="shared: the listener's evidence file, read for alerts")
    serve_parser.add_argument("--cells", help="shared: where to write the cells the listener must listen to")
    serve_parser.add_argument("--admin-url", help="shared: ntfy topic URL for the admin's notices")
    serve_parser.add_argument("--admin-token", help="shared: ntfy access token for --admin-url")
    serve_parser.add_argument("--language", choices=("es", "en"), default="es", help="shared: language of the admin's notices (alerts use the phone's)")
    serve_parser.add_argument("--max-devices", type=int, default=50_000, help="shared: phones before 503 full")
    serve_parser.add_argument("--canary-place", action="append", type=parse_canary_place, metavar="LAT,LON",
                              help="shared: a place with a running crisis alert, for the canary login "
                                   "(repeatable, up to 4; default: read from the evidence)")
    serve_parser.set_defaults(handler=serve)

    args = parser.parse_args(argv)
    if getattr(args, "lat", None) is not None:
        try:
            check_coordinates(args.lat, args.lon)
        except ValueError as error:
            parser.error(str(error))
    args.handler(args)


if __name__ == "__main__":
    main()
