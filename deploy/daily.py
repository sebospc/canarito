#!/usr/bin/env python3
"""One dated file a day for whoever watches the shared server: does Canarito work for people?

    python3 deploy/daily.py [--day YYYY-MM-DD]     write the file of one finished UTC day (default: yesterday)
    python3 deploy/daily.py check                  is yesterday's file there? Says `no_file <day>` when it is not

It reads the `metric` lines our functions write to their logs (lambda_app.py, relay/handler.js,
client/src/lambda.rs) and the Lambda metrics of the Canarito functions, through the aws CLI and a profile that
can only read (RUNBOOK section 7). It writes nothing to AWS and runs no Logs Insights query.

The file, ~/.canarito/daily/<day>.json, holds numbers and fixed codes only, each number beside the previous
file's:
    look_at       fixed codes of what a person should look at; empty on a quiet day
    nothing_new   true only when every source was read and look_at is empty. Silence never means fine: a day with
                  nothing to say has a file that says so, and a day with no file is a problem of its own
    sources       "ok", or the code of the error that kept it from being read; its numbers are then null, never 0
    numbers       {source: {name: {"now": ..., "before": ...}}}

Exit code: 0 nothing new, 1 something to look at (or no file), 2 the day cannot be read.
"""
import argparse
import collections
import datetime
import json
import pathlib
import re
import subprocess
import sys
import time

FOLDER = pathlib.Path.home() / ".canarito" / "daily"
PROFILE, REGION = "canarito-watch", "us-east-1"
# Each function's reserved concurrency, as the stack sets it. canarito-breaker has none: it runs on what the whole
# account has left, so a throttle there is the sign that the account ran out.
RESERVED = {"canarito-listener": 2, "canarito-server": 10, "canarito-jobs": 4, "canarito-relay": 40, "canarito-push": 30,
            "canarito-breaker": None}
LAMBDA_METRICS = {"Invocations": "Sum", "Errors": "Sum", "Throttles": "Sum", "ConcurrentExecutions": "Maximum"}
LOG_RETENTION_DAYS = 7  # the stack's log groups; an older day would read as zeros
SETTLING_S = 300  # the last lines and metrics of a day may not be readable yet
DAY_S = 86400

# ponytail: starting values, chosen before the first real phone. Tune them on the first weeks of files.
SLOW_PUSH_S = 10
SHORT_BY_S = 60  # a run stops its logins 45 s before its deadline (client/src/lambda.rs)
WAKE_DROP_POINTS = 10
PHONES_DROP_SHARE = 0.1
ENOUGH_PHONES = 20  # under this many, one phone moves a share too much to say anything
DAYS_WITHOUT_A_JOIN = 3

NO_BUILD = "none"  # lambda_app.app_build, when the caller did not say it is the app
CODE = re.compile(r"[A-Za-z0-9_:.-]{1,60}")


class NotRead(Exception):
    """A source could not be read. Holds a fixed code only: an AWS error's text can quote an account or a name."""


def code(value):
    return value if isinstance(value, str) and CODE.fullmatch(value) else "unknown"


def number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


# -- reading AWS

def aws(*arguments):
    command = ["aws", *arguments, "--profile", PROFILE, "--region", REGION, "--output", "json"]
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=900)
    except FileNotFoundError:
        raise NotRead("no_aws_cli") from None
    except subprocess.TimeoutExpired:
        raise NotRead("timeout") from None
    if done.returncode:
        named = re.search(r"An error occurred \((\w+)\)", done.stderr)
        raise NotRead(named.group(1) if named else f"aws_exit_{done.returncode}")
    try:
        return json.loads(done.stdout)
    except ValueError:
        raise NotRead("not_json") from None


def metric_lines(function, since, until):
    """The function's `metric` lines of the day, oldest first. The CLI follows nextToken by itself."""
    found = aws("logs", "filter-log-events", "--log-group-name", f"/aws/lambda/{function}",
                "--start-time", str(since * 1000), "--end-time", str(until * 1000 - 1),
                "--filter-pattern", '{ $.canarito = "metric" }')
    lines = []
    for event in sorted(found.get("events", ()), key=lambda event: event["timestamp"]):
        try:
            line = json.loads(event["message"])
        except ValueError:
            line = None
        lines.append(line if isinstance(line, dict) else {})
    return lines


def lambda_metric(function, name, statistic, since, until):
    """One number for the day. CloudWatch has no point at all for a function nobody called: that is 0."""
    found = aws("cloudwatch", "get-metric-statistics", "--namespace", "AWS/Lambda", "--metric-name", name,
                "--dimensions", f"Name=FunctionName,Value={function}", "--statistics", statistic,
                "--period", str(DAY_S), "--start-time", iso(since), "--end-time", iso(until))
    # One day is one point. More than one would be a day cut in two: the sum, or the highest.
    values = [point[statistic] for point in found.get("Datapoints", ())]
    return int(max(values, default=0) if statistic == "Maximum" else sum(values))


def iso(at):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at))


# -- counting

def split(lines, kinds):
    """The lines by kind. One this program does not know is counted, never dropped in silence."""
    by_kind = collections.defaultdict(list)
    for line in lines:
        by_kind[line.get("kind") if line.get("kind") in kinds else "unknown"].append(line)
    return by_kind


def total(lines, field):
    return sum(number(line.get(field)) for line in lines)


def pushes(lines):
    counts = collections.Counter()
    for line in lines:
        found = line.get("pushes")
        for name, count in (found if isinstance(found, dict) else {}).items():
            counts[code(name)] += number(count)
    return counts


def read_jobs(lines):
    """Alerts judged and pushed, the daily wake, the canary, the open problems."""
    by_kind = split(lines, {"fanout", "wake", "canary", "pulse"})
    fanouts, wakes, pulses = by_kind["fanout"], by_kind["wake"], by_kind["pulse"]
    alert_pushes, wake_pushes = pushes(fanouts), pushes(wakes)
    numbers = {
        "alerts_judged": len(fanouts), "alerts_with_phones": sum(number(line.get("due")) > 0 for line in fanouts),
        "alert_phones_due": total(fanouts, "due"), "alert_phones_sent": alert_pushes["sent"],
        "alert_phones_dead": alert_pushes["gone"] + alert_pushes["rejected"],
        "alert_phones_not_reached": total(fanouts, "unreached"),
        # None on a day with no alert push: there is no time to report, and 0 would read as instant.
        "alert_slowest_push_s": max((number(line["slowest_s"]) for line in fanouts if "slowest_s" in line), default=None),
        "alert_slowest_from_origin_s": max((number(line["from_origin_s"]) for line in fanouts if "from_origin_s" in line),
                                           default=None),
        "wakes_due": total(wakes, "due"), "wakes_sent": wake_pushes["sent"],
        "wakes_dead": wake_pushes["gone"] + wake_pushes["rejected"],
        "pulses": len(pulses), "phones": number(pulses[-1].get("phones")) if pulses else None,
        "unknown_lines": len(by_kind["unknown"])}
    for name, count in (alert_pushes + wake_pushes).items():
        if name not in ("sent", "gone", "rejected"):
            numbers[f"push_refused.{name}"] = count
    for name, count in collections.Counter(code(line.get("code")) for line in by_kind["canary"]).items():
        numbers[f"canary.{name}"] = count
    problems = collections.Counter()
    for line in pulses:
        problems.update(code(name) for name in (line.get("open") if isinstance(line.get("open"), list) else ()))
    for name, count in problems.items():
        numbers[f"problem.{name}"] = count  # pulses it was open, 10 minutes each
    return numbers


def read_server(lines):
    """Phones that joined or tried to, by answer and app build, and wakes answered."""
    by_kind = split(lines, {"join", "handle_renewed", "wake_answered"})
    # Tries from the app only: a scanner's call carries no build, and must not stand in for a phone that never came.
    from_the_app = [line for line in by_kind["join"] if line.get("build") != NO_BUILD]
    numbers = {"joins": 0, "join_tries": len(from_the_app), "handles_renewed": len(by_kind["handle_renewed"]),
               "wakes_answered": len(by_kind["wake_answered"]), "unknown_lines": len(by_kind["unknown"])}
    for line in by_kind["join"]:
        answer = code(line.get("code"))
        numbers["joins"] += answer == "ok"
        name = f"join.{answer}.build_{code(line.get('build'))}"
        numbers[name] = numbers.get(name, 0) + 1
    return numbers


def read_relay(lines):
    """Handles the app asked the relay for: its first step of joining, before the server ever hears of it."""
    by_kind = split(lines, {"handle"})
    numbers = {"shared_handles": 0, "unknown_lines": len(by_kind["unknown"])}
    for line in by_kind["handle"]:
        answer, server = code(line.get("code")), code(line.get("server"))
        numbers["shared_handles"] += (answer, server) == ("ok", "shared")
        name = f"handle.{answer}.{server}"
        numbers[name] = numbers.get(name, 0) + 1
    return numbers


def read_listener(lines):
    """Alerts heard, and how old each run was when it ended."""
    by_kind = split(lines, {"alert", "run_start", "run_end"})
    ends = by_kind["run_end"]
    ages = [number(line.get("age_s")) for line in ends if line.get("code") == "ended"]
    lost, running = 0, set()
    for line in lines:
        if line.get("kind") == "run_start":
            # The same set starts again and the run before it never said it ended: it was killed.
            lost += line.get("set") in running
            running.add(line.get("set"))
        elif line.get("kind") == "run_end":
            running.discard(line.get("set"))
    return {"alerts_heard": len(by_kind["alert"]), "runs_started": len(by_kind["run_start"]), "runs_ended": len(ages),
            "runs_short": sum(line.get("code") == "ended" and number(line.get("age_s")) < number(line.get("planned_s")) - SHORT_BY_S
                              for line in ends),
            "runs_failed": sum(line.get("code") != "ended" for line in ends), "runs_lost": lost,
            "youngest_end_s": min(ages, default=None), "unknown_lines": len(by_kind["unknown"])}


LOGS = {"jobs": read_jobs, "server": read_server, "relay": read_relay, "listener": read_listener}


def read_lambda(since, until):
    numbers = {}
    for function, reserved in RESERVED.items():
        short = function.removeprefix("canarito-")
        for name, statistic in LAMBDA_METRICS.items():
            numbers[f"{short}.{name}"] = lambda_metric(function, name, statistic, since, until)
        if reserved:
            numbers[f"{short}.concurrency_left"] = reserved - numbers[f"{short}.ConcurrentExecutions"]
    return numbers


def read_people(numbers, before):
    """What needs two sources: None when one of them was not read."""
    jobs, server, relay = numbers["jobs"], numbers["server"], numbers["relay"]
    people = {"wake_answer_pct": None, "handles_without_a_join_try": None, "days_without_a_join": None}
    if jobs and server and jobs["wakes_sent"]:
        people["wake_answer_pct"] = min(100, round(100 * server["wakes_answered"] / jobs["wakes_sent"]))
    if server and relay:
        # A phone that got its handle and never called the server: it should have arrived and did not.
        people["handles_without_a_join_try"] = max(0, relay["shared_handles"] - server["join_tries"] - server["handles_renewed"])
    days_before = before("people", "days_without_a_join")
    if server:
        people["days_without_a_join"] = 0 if server["joins"] else (days_before or 0) + 1
    else:
        people["days_without_a_join"] = days_before  # a day not read must not start the count again
    return people


# -- what to look at

def look_at(sources, numbers, before, missing_days):
    found = [f"not_read:{name}:{said}" for name, said in sources.items() if said != "ok"]
    found += [f"no_file:{day}" for day in missing_days]
    jobs, server, listener, functions, people = (
        collections.defaultdict(int, {name: value for name, value in (numbers[source] or {}).items() if value is not None})
        for source in ("jobs", "server", "listener", "lambda", "people"))
    found += [f"unknown_lines:{name}" for name in LOGS if (numbers[name] or {}).get("unknown_lines")]

    if numbers["jobs"] and numbers["listener"] and listener["alerts_heard"] > jobs["alerts_judged"]:
        found.append("alert_not_judged")
    if jobs["alert_phones_not_reached"]:
        found.append("alert_phones_not_reached")
    if jobs["alert_slowest_push_s"] > SLOW_PUSH_S:
        found.append("alert_push_slow")
    found += sorted(name for name in jobs if name.startswith(("push_refused.", "problem.")))
    if jobs["canary.silent"] or jobs["canary.error"]:
        found.append("canary_failed")
    if numbers["jobs"]:
        if not jobs["pulses"]:
            found.append("no_pulse")
        if not jobs["canary.answered"]:
            found.append("canary_proved_nothing")

    share, share_before = numbers["people"]["wake_answer_pct"], before("people", "wake_answer_pct")
    if jobs["wakes_sent"] >= ENOUGH_PHONES and None not in (share, share_before) and share <= share_before - WAKE_DROP_POINTS:
        found.append("fewer_phones_answer")
    phones_before = before("jobs", "phones") or 0
    if numbers["jobs"] and jobs["pulses"] and phones_before >= ENOUGH_PHONES \
            and jobs["phones"] < phones_before * (1 - PHONES_DROP_SHARE):
        found.append("fewer_phones")

    # A refused call with no build is a scanner, not a person. One that joined is a phone whose build the server could
    # not read, and then the app's refusals would pass for a scanner's: say so.
    found += sorted(name for name, count in server.items() if count and name.startswith("join.")
                    and name.startswith("join.ok.") == name.endswith(f".build_{NO_BUILD}"))
    found += sorted(name for name in (numbers["relay"] or {}) if name.startswith("handle.apns_unavailable."))
    if people["handles_without_a_join_try"]:
        found.append("handles_without_a_join_try")
    if people["days_without_a_join"] >= DAYS_WITHOUT_A_JOIN:
        found.append("no_new_phone_for_days")

    found += [f"listener_{name}" for name in ("runs_short", "runs_failed", "runs_lost") if listener[name]]
    for function in (name.removeprefix("canarito-") for name in RESERVED) if numbers["lambda"] else ():
        found += [f"{name.lower()}:{function}" for name in ("Errors", "Throttles") if functions[f"{function}.{name}"]]
        if function in ("listener", "jobs") and not functions[f"{function}.Invocations"]:
            found.append(f"never_ran:{function}")
    return found


# -- the file

def day_file(folder, day):
    return folder / f"{day}.json"


def days_with_a_file(folder):
    return sorted(datetime.date.fromisoformat(path.stem) for path in folder.glob("????-??-??.json"))


def build(day, folder):
    """The day's file as a dict."""
    since = int(datetime.datetime.combine(day, datetime.time(), datetime.timezone.utc).timestamp())
    until = since + DAY_S
    earlier = [found for found in days_with_a_file(folder) if found < day]
    previous = json.loads(day_file(folder, earlier[-1]).read_text()) if earlier else None
    missing = [earlier[-1] + datetime.timedelta(days=gap) for gap in range(1, (day - earlier[-1]).days)] if earlier else []

    def before(source, name):
        """The previous file's number. A code it does not list is 0 if it read that source, else unknown."""
        if previous is None or previous["numbers"].get(source) is None:
            return None
        return previous["numbers"][source].get(name, {"now": 0})["now"]

    sources, numbers = {}, {}
    readers = {name: lambda name=name: LOGS[name](metric_lines(f"canarito-{name}", since, until)) for name in LOGS}
    for name, read in (*readers.items(), ("lambda", lambda: read_lambda(since, until))):
        try:
            numbers[name], sources[name] = read(), "ok"
        except NotRead as failure:
            numbers[name], sources[name] = None, code(str(failure))
    numbers["people"] = read_people(numbers, before)
    found = look_at(sources, numbers, before, missing)

    def beside(source):
        if numbers[source] is None:
            return None
        # A code of the previous file that did not come today is shown going to 0.
        gone = ((previous or {}).get("numbers", {}).get(source) or {}).keys() - numbers[source].keys()
        today = {**numbers[source], **{name: 0 for name in gone if (before(source, name) or 0) > 0}}
        return {name: {"now": value, "before": before(source, name)} for name, value in sorted(today.items())}
    return {"day": str(day), "before_is": str(earlier[-1]) if earlier else None, "look_at": found,
            "nothing_new": not found, "sources": sources, "numbers": {source: beside(source) for source in numbers}}


def said(made):
    return f"nothing_new {made['day']}" if made["nothing_new"] else "\n".join(f"look_at {made['day']} {name}" for name in made["look_at"])


def main(arguments=None, now=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("action", nargs="?", choices=("write", "check"), default="write")
    parser.add_argument("--day", type=datetime.date.fromisoformat)
    parser.add_argument("--folder", type=pathlib.Path, default=FOLDER)
    options = parser.parse_args(arguments)
    settled = datetime.datetime.fromtimestamp((now or time.time()) - SETTLING_S, datetime.timezone.utc).date()
    day = options.day or settled - datetime.timedelta(days=1)
    path = day_file(options.folder, day)
    if options.action == "check":
        if not path.exists():
            print(f"no_file {day}")
            return 1
        made = json.loads(path.read_text())
        print(said(made))
        return 0 if made["nothing_new"] else 1
    if not settled - datetime.timedelta(days=LOG_RETENTION_DAYS - 1) <= day < settled:
        print(f"{day} cannot be read: it is not over, or its logs are already deleted ({LOG_RETENTION_DAYS} days)", file=sys.stderr)
        return 2
    options.folder.mkdir(parents=True, exist_ok=True)
    made = build(day, options.folder)
    unfinished = path.with_suffix(".part")
    unfinished.write_text(json.dumps(made, indent=1) + "\n")
    unfinished.replace(path)
    print(path)
    print(said(made))
    return 0 if made["nothing_new"] else 1


if __name__ == "__main__":
    sys.exit(main())
