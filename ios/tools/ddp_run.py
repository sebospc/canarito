"""Looks at the app on a simulator with agent-ddp. tools/ddp_app.sh makes BUILD (ddp and the app) first.

    ddp_run.py BUILD OUT screens [only=NAME] [size=SIZE] [lang=es|en]   every sample screen: a picture, and what ddp's checks say
    ddp_run.py BUILD OUT screens only=FLOW                             one of FLOWS: joins the fake server and proves one rule
    ddp_run.py BUILD OUT do COMMAND [ARGS...] [--session NAME]         one ddp command, for an agent looking around

The screens and flows have a ddp session of their own in each run. Commands by hand share one, so give yours a NAME, the same one
from `up` to `down`, when somebody else may look at the same time.

Pictures go to OUT/shots. One is taken only after the text on screen was read and holds no phone number: the consent
screen and the shared server's Settings show the operator's.
"""
import contextlib
import json
import pathlib
import re
import subprocess
import sys
import time

APP = "app.canarito"
PHONE = re.compile(r"\+?\d(?:[\s().-]{0,2}\d){8,}")
CONTACT = re.compile(r"tel[ée]fono|\bphone\s+[+(\d]", re.IGNORECASE)
SHARED = "shared-"
# Sample name: its launch arguments after "-state NAME", and what shows that it is there. A dictionary is a text per language.
SCREENS = {
    **{name: ([], "state") for name in ("covered", "not-covered", "checking", "unreachable", "relay-down", "receptor-down",
                                        "time-sensitive-off", "not-registered", "removed", "no-alerts", "alerts-unknown")},
    "notifications-off": ([], "notificationsButton"), "travel-warning": ([], "travelWarningButton"), "location-off": ([], "locationButton"),
    "alert": ([], "close"), "alert-long": ([], "close"), "alert-late": ([], "lateTag"), "alert-drill": ([], "drillBand"), "alert-test": ([], "testBand"),
    "after": ([], "afterTitle"), "intro": ([], "continue"), "pair": ([], "pairLink"), "pair-no-camera": ([], "pairLink"),
    **{name: ([], "serverCard") for name in ("shared", *(SHARED + state for state in (
        "not-listening", "checking", "starting", "unreachable", "relay-down", "receptor-down",
        "no-alerts", "alerts-unknown")))},
    "settings": (["-state", "covered", "-sheet", "settings"], {"es": "Qué se envía", "en": "What is sent"}),
    **{f"week-{week}": (["-state", "shared", "-week", week, "-sheet", "week"], "weekLabel")
       for week in ("stable", "proven", "canary", "intermittent", "unstable", "new", "unknown")},
    "week-open": (["-state", "shared-relay-down", "-week", "open", "-sheet", "week"], "weekLabel"),
    "week-location-off": (["-state", "location-off", "-week", "stable", "-sheet", "week"], "weekLabel"),
}
# only=narrow, or only=narrow-NAME: the same screens as wide as the narrowest iPhone of iOS 26. Not its height nor its safe areas.
NARROW, NARROW_ARGUMENTS = "narrow", ["-testWidth", "375"]
NARROW_SCREENS = [f"{NARROW}-{name}" for name in SCREENS]
# An iPhone SE's screen, 375 x 667 with its status bar and no bottom area, framed inside the simulator's (cn-5fl).
SE, SE_ARGUMENTS = "se", ["-testWidth", "375", "-testHeight", "667"]
SE_SCREENS = [f"{SE}-{name}" for name in SCREENS]
VARIANTS = {NARROW: NARROW_ARGUMENTS, SE: SE_ARGUMENTS}
LANGUAGES = ("es", "en")
SIZES = {"default": "default", "largest": "largest"}
# Only when asked for: the sizes between the default and the accessibility ones.
MORE_SIZES = {"xl": "extra-large", "xxl": "extra-extra-large", "xxxl": "extra-extra-extra-large"}
PAGES = 12
START_TRIES, NOT_STARTED = 4, "No such process"
COVERED, UNREACHABLE = "Avisos activos", "No llegamos al servidor"
# The fake server inside the app, slow enough to come back or be cut before its answer.
FAKE_SERVER = ["-fakeGateway", "YES", "-fakeToken", "YES", "-sharedServer", "YES", "-fakePosition", "YES", "-statusDelay", "8"]


class Broken(Exception):
    """ddp could not do a step: not a finding about the app."""


class NotProved(Exception):
    """Every step ran and the app did not do what the flow is there to prove."""


class Ddp:
    def __init__(self, build: pathlib.Path, out: pathlib.Path, folder: pathlib.Path):
        """ddp keeps its session, which simulator its commands go to, in the `folder` it runs in. Two jobs in one folder read each
        other's screens."""
        self.binary, self.app, self.shots, self.folder = build / "ddp", build / "Canarito.app", out / "shots", folder
        self.folder.mkdir(parents=True, exist_ok=True)

    def run(self, *words: str) -> subprocess.CompletedProcess:
        return subprocess.run([str(self.binary), *words], cwd=self.folder, capture_output=True, text=True, check=False)

    def must(self, *words: str) -> str:
        done = self.run(*words)
        if done.returncode:
            raise Broken(f"ddp {' '.join(words)}: exit {done.returncode}: {(done.stderr + done.stdout).strip()[:600]}")
        return done.stdout

    def shows(self, text: str, seconds: int) -> bool:
        """Whether the text comes within `seconds`. From the tree: `ddp wait` can miss a text that is on screen, and a missed
        error would read as a proof. A tree that cannot be read, or holds nothing, is a broken step."""
        return self.comes(lambda element: text in element.get("label", ""), seconds)

    def comes(self, is_it, seconds: int) -> bool:
        end = time.monotonic() + seconds
        while True:
            elements = self.elements()
            if not elements:
                raise Broken("the tree holds nothing, so it says nothing about the screen")
            if any(map(is_it, elements)):
                return True
            if time.monotonic() >= end:
                return False
            time.sleep(0.2)

    @contextlib.contextmanager
    def away(self, seconds: int):
        """The app is in the background for `seconds`, while the body runs."""
        leaving = subprocess.Popen([str(self.binary), "background", "--for", f"{seconds}s"], cwd=self.folder, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, text=True)
        try:
            yield
        finally:
            said, _ = leaving.communicate(timeout=seconds + 60)
        if leaving.returncode:
            raise Broken(f"ddp background: exit {leaving.returncode}: {said.strip()[:600]}")

    def elements(self) -> list:
        return json.loads(self.must("tree", "--json"))["elements"]

    def wait_in_tree(self, wanted, language: str, seconds: int = 20) -> None:
        """`ddp wait` sees only what is drawn, so not what large text pushes below the screen. The tree has it all."""
        found = (self.shows(wanted[language], seconds) if isinstance(wanted, dict) else
                 self.comes(lambda element: element.get("id") == wanted, seconds))
        if not found:
            raise Broken(f"{wanted} is not in the tree after {seconds} s")

    def picture(self, name: str) -> None:
        """No text read means no picture: an empty tree says nothing about what is on screen."""
        text = json.dumps(self.elements(), ensure_ascii=False)
        words = " ".join(re.findall(r'"(?:label|value|text|name)": "((?:[^"\\]|\\.)*)"', text))
        if not words.strip():
            raise Broken(f"{name}: no text on screen could be read, so no picture")
        if PHONE.search(words) or CONTACT.search(words):
            raise Broken(f"{name}: a phone number is on screen, so no picture")
        self.shots.mkdir(parents=True, exist_ok=True)
        self.must("screenshot", str(self.shots / f"{name}.png"))

    def findings(self) -> list:
        done = self.run("check", "all", "--for", "1s", "--json")
        try:
            answer = json.loads(done.stdout)
            return [] if answer["ok"] else answer["lines"]
        except (ValueError, KeyError):
            raise Broken(f"ddp check all: exit {done.returncode}: {(done.stderr + done.stdout).strip()[:600]}") from None


def launch_arguments(own: list, language: str) -> list:
    words = own + ["-AppleLanguages", f"({language})", "-AppleLocale", "es_CO" if language == "es" else "en_US"]
    return [part for word in words for part in ("--arg", word)]


def look_at(ddp: Ddp, device: str, name: str, language: str, size: str) -> int:
    """Pages down until nothing moves; a picture and the checks of each page. Returns how many findings."""
    variant = next((variant for variant in VARIANTS if name.startswith(f"{variant}-")), None)
    sample = name.removeprefix(f"{variant}-") if variant else name
    own, shown = SCREENS[sample]
    width = VARIANTS[variant] if variant else []
    ddp.must("launch", device, "--app", APP, *launch_arguments((own or ["-state", sample]) + width, language))
    ddp.wait_in_tree(shown, language)
    count, before = 0, None
    for page in range(1, PAGES + 1):
        now = [(element.get("label"), element.get("frame")) for element in ddp.elements()]
        if now == before:
            break
        before, label = now, f"{name}-{language}-{size}-{page}"
        ddp.picture(label)
        for line in ddp.findings():
            count += 1
            print(f"FINDING {label}: {line}", flush=True)
        ddp.must("drag", "201,640", "201,300")
    return count


def join(ddp: Ddp, device: str) -> None:
    """A first run up to a covered home. The consent screen is passed with no picture."""
    ddp.must("permission", "grant", "location-always", "--device", device, "--app", APP)
    ddp.must("launch", device, "--app", APP, "--reset", *launch_arguments(FAKE_SERVER, "es"))
    ddp.must("wait", "id", "continue", "--timeout", "20s")
    ddp.must("tap", "continue")
    if ddp.run("wait", "id", "acceptConsent", "--timeout", "5s").returncode:
        ddp.must("tap", "Allow", "--device", device)  # iOS's own question about notifications, on a device in English
        ddp.must("wait", "id", "acceptConsent", "--timeout", "60s")
    ddp.must("tap", "acceptConsent")
    ddp.must("wait", "text", COVERED, "--timeout", "30s")


def old_read(ddp: Ddp, device: str) -> None:
    """cn-31v.53: a wake reads the status in the background, and that read fails after the person is back. The app hands
    the wake to itself: this proves nothing about iOS delivering the push."""
    ddp.must("run", "wake-with-failing-read")
    with ddp.away(5):
        pass
    # The old read fails about 8 s after leaving and the new one answers about 13 s after it.
    showed_error = ddp.shows(UNREACHABLE, 12)
    # Had the open app's own read taken the failure, an error on home would be right.
    if ddp.must("state", "get", "failing-read-began-away", "--json").strip() != "true":
        raise Broken("the wake started no read in the background")
    if showed_error:
        raise NotProved("a read from before coming back put an error on home")
    if not ddp.shows(COVERED, 5):
        raise NotProved("home lost its state")
    # With the old read over before the person was back, no error on home proves nothing.
    if ddp.must("state", "get", "failed-while-open", "--json").strip() != "true":
        raise Broken("the old read did not fail after coming back")
    if ddp.shows(UNREACHABLE, 2):  # it may have failed in the last moment of the wait above
        raise NotProved("a read from before coming back put an error on home")


def cut_read(ddp: Ddp, device: str) -> None:
    """cn-31v.51: iOS ends a background refresh while the server does not answer, and the app sends its warning."""
    def warned() -> bool:
        return "notified-problem = serverUnreachable" in ddp.must("prefs", "list")
    if warned():
        raise Broken("the warning was sent before the refresh")
    ddp.must("run", "cut-next-background-refresh", '{"after": 2}')
    with ddp.away(8):
        pass
    if not warned():
        raise NotProved("a background refresh that iOS cut short sent no warning")


# What VoiceOver must hear, word for word: the title and the detail as home shows them (cn-9y1). Spanish, as join().
SAID_COVERED = "Avisos activos. Te cubre el servidor de Canarito."
RELAY_DOWN, RECEPTOR_DOWN = "no logra enviar avisos", "no está recibiendo alertas"
SAID_RECEPTOR_DOWN = ("Los avisos pueden no llegar. El servidor de Canarito no está recibiendo alertas ahora. "
                      "Vuelve a mirar en unos minutos.")


def announcement(ddp: Ddp, device: str) -> None:
    """cn-9y1: when home's state changes, VoiceOver gets its title and detail as the screen shows them, also when one problem
    follows another with the same title. Reads the sentence the app posted; hearing it needs VoiceOver, which ddp has not."""
    def said() -> str:
        out = ddp.must("state", "get", "last-announcement", "--json").strip()
        try:
            return json.loads(out)
        except ValueError:
            return out
    # join() went from "Comprobando" to covered: a change of title.
    if (first := said()) != SAID_COVERED:
        raise NotProved(f"from Comprobando to covered it said {first!r}")
    ddp.must("run", "fake-status", json.dumps({"relay_ok": False}))
    with ddp.away(1):
        pass
    if not ddp.shows(RELAY_DOWN, 20):
        raise Broken("the relay problem did not come")
    # Retry reads the status with no "Comprobando" in between: only the detail changes, the title stays.
    ddp.must("run", "fake-status", json.dumps({"receptor_up": False}))
    ddp.must("tap", "action")
    if not ddp.shows(RECEPTOR_DOWN, 20):
        raise Broken("the receptor problem did not come")
    if (last := said()) != SAID_RECEPTOR_DOWN:
        raise NotProved(f"from one problem to another with the same title it said {last!r}")


FLOWS = {"old-background-read": old_read, "cut-background-read": cut_read, "announcement": announcement}


def flow(ddp: Ddp, name: str) -> int:
    device = None
    try:
        device = up(ddp)
        join(ddp, device)
        FLOWS[name](ddp, device)
        ddp.picture(name)
        print(f"RESULT: PROVED {name}", flush=True)
        return 0
    except NotProved as problem:
        print(f"RESULT: NOT PROVED {name}: {problem}", flush=True)
    except Broken as problem:
        print(f"RESULT: BROKEN {name}, says nothing about the app: {problem}", flush=True)
    finally:
        down(ddp, device)
    return 1


def up(ddp: Ddp) -> str:
    """simctl often starts no process for an app installed a moment before. The simulator is good then: the same app starts
    there a moment later, while a new `up` fails again (seen on 2026-12-22, with `--keep store`)."""
    done = ddp.run("up", "--platform", "ios", "--install", str(ddp.app), "--app", APP, "--json")
    device = next(iter(re.findall(r'"device": *"([^"]+)"', done.stdout)), None)
    for attempt in range(1, START_TRIES + 1):
        if not (device and done.returncode and NOT_STARTED in done.stderr + done.stdout):
            break
        print(f"up: the app did not start, try {attempt} of {START_TRIES} on the same simulator", flush=True)
        time.sleep(2)
        done = ddp.run("launch", device, "--app", APP)
    if device and not done.returncode:
        return device
    down(ddp, device)
    raise Broken(f"ddp up: exit {done.returncode}: {(done.stderr + done.stdout).strip()[:600]}")


def down(ddp: Ddp, device) -> None:
    if device:
        ended = ddp.run("down", device)
        print(f"down: exit {ended.returncode} {ended.stderr.strip()[:200]}", flush=True)


def screens(ddp: Ddp, only: dict) -> int:
    names, sizes, languages = ([only[key]] if key in only else list(every) for key, every in
                               (("only", SCREENS), ("size", SIZES), ("lang", LANGUAGES)))
    if names[0] in VARIANTS:
        names = [f"{names[0]}-{name}" for name in SCREENS]
    device, broken, count = None, 0, 0
    try:
        device = up(ddp)
        ddp.must("permission", "grant", "camera", "--device", device, "--app", APP)
        for size in sizes:
            ddp.must("set", "text-size", {**SIZES, **MORE_SIZES}[size], "--device", device)
            for language in languages:
                for name in names:
                    try:
                        count += look_at(ddp, device, name, language, size)
                        print(f"LOOKED {name} {language} {size}", flush=True)
                    except Broken as problem:
                        broken += 1
                        print(f"BROKEN {name} {language} {size}: {problem}", flush=True)
    except Broken as problem:
        broken += 1
        print(f"BROKEN {problem}", flush=True)
    finally:
        down(ddp, device)
    print(f"RESULT: {count} findings, {broken} screens not looked at", flush=True)
    return 1 if broken else 0


def do(ddp: Ddp, words: list) -> int:
    """Every ddp command that writes a picture goes through `picture`; the runner's list lets no other one in."""
    if words[0] == "screenshot":
        ddp.picture(re.sub(r"[^A-Za-z0-9_-]", "_", words[1]) if len(words) > 1 else "screen")
        return 0
    if words[0] in ("annotate", "video", "compare", "walk", "view", "mcp", "batch"):
        raise Broken(f"{words[0]} can take a picture that nobody checked for the operator's phone number")
    if words[0] == "up" and "--install" not in " ".join(words):
        words = [*words, "--install", str(ddp.app), "--app", APP]
    done = ddp.run(*words)
    print(done.stdout + done.stderr, end="", flush=True)
    return done.returncode


def without_session(words: list) -> tuple:
    """The words without `--session NAME`, and the name: here it is a folder, so that `screenshot` and its phone check use it too."""
    if "--session" not in words:
        return words, "shared"
    at = words.index("--session")
    return words[:at] + words[at + 2:], re.sub(r"[^A-Za-z0-9_-]", "_", "".join(words[at + 1:at + 2])) or "shared"


def main(words: list) -> int:
    words, name = without_session(words) if words[2:3] == ["do"] else (words, "")
    if len(words) < 3 or words[2] not in ("screens", "do") or (words[2] == "do" and len(words) < 4):
        print(__doc__)
        return 2
    build, out = pathlib.Path(words[0]).resolve(), pathlib.Path(words[1]).resolve()
    if words[2] == "do":
        # Each command by hand is a run of its own, so it cannot use the run's folder: the next one would not find the simulator.
        ddp = Ddp(build, out, build / "sessions" / name)
        try:
            return do(ddp, words[3:])
        except Broken as problem:
            print(f"BROKEN {problem}")
            return 1
    ddp = Ddp(build, out, out / "session")
    only = dict(word.split("=", 1) for word in words[3:] if "=" in word)
    if only.get("only") in FLOWS and len(words) == 4:
        return flow(ddp, only["only"])
    known = {"only": [*SCREENS, NARROW, *NARROW_SCREENS, SE, *SE_SCREENS], "size": {**SIZES, **MORE_SIZES}, "lang": LANGUAGES}
    wrong = [word for word in words[3:] if "=" not in word or word.split("=", 1)[0] not in known or word.split("=", 1)[1] not in known[word.split("=", 1)[0]]]
    if wrong:
        print(f"not known: {' '.join(wrong)}; the screens are {', '.join(SCREENS)}, all of them also as {NARROW}-NAME or {SE}-NAME, or {NARROW} or {SE} for all; sizes {', '.join({**SIZES, **MORE_SIZES})}; the flows, with only= alone, {', '.join(FLOWS)}")
        return 2
    return screens(ddp, only)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
