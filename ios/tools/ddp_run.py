"""Looks at the app on a simulator with agent-ddp. tools/ddp_app.sh makes BUILD (ddp and the app) first.

    ddp_run.py BUILD OUT screens [only=NAME] [size=SIZE] [lang=es|en]   every sample screen: a picture, and what ddp's checks say
    ddp_run.py BUILD OUT do COMMAND [ARGS...]                          one ddp command, for an agent looking around

Pictures go to OUT/shots. One is taken only after the text on screen was read and holds no phone number: the consent
screen and the shared server's Settings show the operator's.
"""
import json
import pathlib
import re
import subprocess
import sys

APP = "app.canarito"
PHONE = re.compile(r"\+?\d(?:[\s().-]{0,2}\d){8,}")
CONTACT = re.compile(r"tel[ée]fono|\bphone\s+[+(\d]", re.IGNORECASE)
SHARED = "shared-"
# Sample name: its launch arguments after "-state NAME", and what shows that it is there. A dictionary is a text per language.
SCREENS = {
    **{name: ([], "state") for name in ("covered", "not-covered", "checking", "unreachable", "relay-down", "receptor-down",
                                        "time-sensitive-off", "not-registered", "removed")},
    "notifications-off": ([], "notificationsButton"), "travel-warning": ([], "travelWarningButton"), "location-off": ([], "locationButton"),
    "alert": ([], "close"), "alert-late": ([], "lateTag"), "alert-drill": ([], "drillBand"), "alert-test": ([], "testBand"),
    "after": ([], "afterTitle"), "intro": ([], "continue"), "pair": ([], "pairLink"),
    **{name: ([], "serverCard") for name in ("shared", *(SHARED + state for state in (
        "not-listening", "checking", "starting", "unreachable", "relay-down", "receptor-down")))},
    "settings": (["-state", "covered", "-sheet", "settings"], {"es": "Qué se envía", "en": "What is sent"}),
    **{f"week-{week}": (["-state", "shared", "-week", week, "-sheet", "week"], "weekLabel")
       for week in ("stable", "proven", "canary", "intermittent", "unstable", "new", "unknown")},
}
LANGUAGES = ("es", "en")
SIZES = {"default": "default", "largest": "largest"}
PAGES = 12


class Broken(Exception):
    """ddp could not do a step: not a finding about the app."""


class Ddp:
    def __init__(self, build: pathlib.Path, out: pathlib.Path):
        self.binary, self.app, self.shots = build / "ddp", build / "Canarito.app", out / "shots"
        self.folder = build / "session"  # ddp keeps its session in the folder it runs in
        self.folder.mkdir(parents=True, exist_ok=True)

    def run(self, *words: str) -> subprocess.CompletedProcess:
        return subprocess.run([str(self.binary), *words], cwd=self.folder, capture_output=True, text=True, check=False)

    def must(self, *words: str) -> str:
        done = self.run(*words)
        if done.returncode:
            raise Broken(f"ddp {' '.join(words)}: exit {done.returncode}: {(done.stderr + done.stdout).strip()[:600]}")
        return done.stdout

    def elements(self) -> list:
        return json.loads(self.must("tree", "--json"))["elements"]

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


def launch_arguments(name: str, language: str) -> list:
    own, _ = SCREENS[name]
    words = (own or ["-state", name]) + ["-AppleLanguages", f"({language})", "-AppleLocale", "es_CO" if language == "es" else "en_US"]
    return [part for word in words for part in ("--arg", word)]


def look_at(ddp: Ddp, device: str, name: str, language: str, size: str) -> int:
    """Pages down until nothing moves; a picture and the checks of each page. Returns how many findings."""
    ddp.must("launch", device, "--app", APP, *launch_arguments(name, language))
    shown = SCREENS[name][1]
    ddp.must("wait", *(("text", shown[language]) if isinstance(shown, dict) else ("id", shown)), "--timeout", "20s")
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


def screens(ddp: Ddp, only: dict) -> int:
    names, sizes, languages = ([only[key]] if key in only else list(every) for key, every in
                               (("only", SCREENS), ("size", SIZES), ("lang", LANGUAGES)))
    device, broken, count = None, 0, 0
    try:
        started = json.loads(ddp.must("up", "--platform", "ios", "--install", str(ddp.app), "--app", APP, "--json").splitlines()[-1])
        device = started["device"]
        ddp.must("permission", "grant", "camera", "--device", device, "--app", APP)
        for size in sizes:
            ddp.must("set", "text-size", SIZES[size], "--device", device)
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
        if device:
            ended = ddp.run("down", device)
            print(f"down: exit {ended.returncode} {ended.stderr.strip()[:200]}", flush=True)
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


def main(words: list) -> int:
    if len(words) < 3 or words[2] not in ("screens", "do") or (words[2] == "do" and len(words) < 4):
        print(__doc__)
        return 2
    ddp = Ddp(pathlib.Path(words[0]).resolve(), pathlib.Path(words[1]).resolve())
    if words[2] == "do":
        try:
            return do(ddp, words[3:])
        except Broken as problem:
            print(f"BROKEN {problem}")
            return 1
    only = dict(word.split("=", 1) for word in words[3:] if "=" in word)
    known = {"only": SCREENS, "size": SIZES, "lang": LANGUAGES}
    wrong = [word for word in words[3:] if "=" not in word or word.split("=", 1)[0] not in known or word.split("=", 1)[1] not in known[word.split("=", 1)[0]]]
    if wrong:
        print(f"not known: {' '.join(wrong)}; the screens are {', '.join(SCREENS)}")
        return 2
    return screens(ddp, only)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
