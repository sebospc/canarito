"""The shared server on AWS Lambda (serverless-design.md section 3): one handler, `lambda_app.handler`, four
triggers told apart by the event's shape. shared.py does the work, aws_store.py keeps the state in the table.

One zip, two functions (Mimbre's stack): `canarito-server` has the function URL only (30 s, no right to invoke);
`canarito-jobs` gets the tick, the ALERT stream, the alarm events and the canary (900 s). The URL path never
invokes anything.

- Function URL event: the routes of shared.Api, the same paths and answers as docs/app-contract.md.
- DynamoDB stream event: each new ALERT row to Fanout.on_alert. With PUSH_FUNCTION set (canarito-jobs), the
  fan-out and the daily wake reach the relay by a direct invoke of that private function, not through the public
  relay URL, which a flood breaker may close; the test push of canarito-server still uses the URL. The Decider's state is the DECIDER row, written
  back with a version check; retries run inside the invocation while the alert is under 3 minutes old. A fan-out
  that fails raises, so the stream tries the batch again (twice, then drops it after 300 s: the stack's setting).
- {"job": "tick"} from EventBridge Scheduler, every minute: the jobs of design section 3c, in that order, each
  under its own failed:<what> notice. {"job": "canary"} is the canary, run by the tick as an async self-invoke.
- CloudWatch alarm state change from the default bus: an admin notice. A flood breaker's alarm (the stack closes the
  server's or the relay's URL past 3,000 calls a minute) also makes /v1/status read "alerts may not arrive" while it
  lasts, and its notice says which URL is closed.

Privacy (design section 4): nothing here logs the event, a body, the caller's address or anything that names a
phone. Two kinds of line are written: the method, path, status and duration of an HTTP request, and the `metric`
lines deploy/daily.py counts, which hold fixed codes and numbers only (the app's build number, from its User-Agent,
is the one thing read from a header). The address goes to the register limit, in memory, for one hour; behind
api.canarito.app (forwarder/) it is the one the forwarder passes on, believed only next to its key.

Rows used here, beside aws_store.py's (all in the one table):
    NOTICE / <key>        since, url            open problems, so each is told once across invocations
    NOTICE / relay        silent_at             also: when a round of pushes last reached no phone (0: one did since)
    DECIDER / -           quakes (JSON), version
    WAKE / -              woken_until           the daily wake's cursor
    JOB / <what>          last                  when each tick job last ran
    SERVER / -            started               first invocation: "down since" before any login
    CANARY / -            retired (JSON)        crises the canary found silent
    ID#canary / canary    identity (JSON)       the canary's own identity
    LEASE / A|B           run_id, started, heard, expires          written by the listener
    ALERT / <id>#<sha>    alert (JSON), received, expires          written by the listener
    LOGINLOG#<date> / <at>#<set>#<identity>   topics, crisis, expires   written by the listener
"""
import base64
import collections
import hmac
import json
import os
import pathlib
import re
import tempfile
import time
import urllib.request

import appserver
import aws_store
import shared

# The newest run started this long ago: start its successor. Under a 1,800 s timeout a run stops its logins at
# 1,755 s, so the next one has 45-105 s to log in (design section 1). A parameter: the timeout is the stack's.
HANDOVER_S = 1650
LEASE_SILENT_S = 180  # a lease whose run has not refreshed `heard` for this long is free
LISTENER_SETS = ("A", "B")
METER_WARN_SHARE = 0.8  # of the free Lambda requests, as AWS forecasts the month
DECIDER_TRIES = 5
# With nothing proven for this long the admin is told that it is not proven, which is no fault by itself. Twice the longest
# silence of the test listener on 50 city cells, 40 of which the witness has.
UNPROVEN_S = 5 * 86400
PROOF_CHECK_EVERY_S = 3600
# The stack's flood breakers (Mimbre, 2026-12-10): every Canarito alarm is named mimbre-canarito-*. A breaker
# reopens its URL after 5 quiet minutes, and its OK event clears the notice and the status.
BREAKERS = {"mimbre-canarito-flood-server": "server", "mimbre-canarito-flood-relay": "relay"}
URL_WORDS = {"es": {"server": "servidor", "relay": "relé"}, "en": {"server": "server", "relay": "relay"}}

# URLSession names the app and its build by itself: "Canarito/7 CFNetwork/... Darwin/...".
APP_BUILD = re.compile(r"Canarito/(\d{1,6}(?:\.\d{1,6}){0,2})(?: |$)")
# A status read this soon after the phone's wake was due counts as its answer: the wakes go out up to WAKE_EVERY_S
# after a phone's second of the day, and the rest is for iOS to run the app.
WAKE_ANSWER_S = shared.WAKE_EVERY_S + 600


def metric(kind, **fields):
    """One line for deploy/daily.py. Only fixed codes and numbers: never an id, a place or an error's text."""
    print(json.dumps({"canarito": "metric", "kind": kind, **fields}, separators=(",", ":")))


def fixed_code(text):
    return re.sub(r"[^A-Za-z0-9_:-]", "_", str(text))[:60]


def app_build(headers):
    found = APP_BUILD.match(headers.get("user-agent") or "")
    return found.group(1) if found else "none"


def post_notice(url, token, text, priority):
    """The admin link (ntfy). Never raises: a notice that cannot go out must not stop the job that found it."""
    headers = {"Title": "Canarito", "Priority": priority, "User-Agent": appserver.USER_AGENT,
               **({"Authorization": f"Bearer {token}"} if token else {})}
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=text.encode(), headers=headers), timeout=10):
            return True
    except (OSError, ValueError) as error:
        print(f"notice not sent: {type(error).__name__}")
        return False


class Aws:
    """The AWS calls besides the table, through boto3 (the Lambda runtime ships it). Tests use a fake with the same
    methods."""

    def __init__(self):
        import boto3
        self.boto3 = boto3
        self.functions_client = boto3.client("lambda")

    def invoke_async(self, function, payload):
        self.functions_client.invoke(FunctionName=function, InvocationType="Event", Payload=json.dumps(payload).encode())

    def invoke(self, function, payload):
        """(FunctionError or None, the function's answer) of a synchronous invoke."""
        answer = self.functions_client.invoke(FunctionName=function, InvocationType="RequestResponse",
                                              Payload=json.dumps(payload).encode())
        return answer.get("FunctionError"), json.loads(answer["Payload"].read() or b"null")

    def parameter(self, name):
        """An SSM SecureString, decrypted. Read once per cold start."""
        return self.boto3.client("ssm").get_parameter(Name=name, WithDecryption=True)["Parameter"]["Value"]

    def free_tier(self):
        """This month's free-tier rows of AWS Lambda for the whole account (Free Tier API, served from us-east-1)."""
        client, rows, token = self.boto3.client("freetier", region_name="us-east-1"), [], None
        while True:
            page = client.get_free_tier_usage(**({"nextToken": token} if token else {}))
            rows += [row for row in page.get("freeTierUsages", ()) if row.get("service") == "AWS Lambda"]
            token = page.get("nextToken")
            if not token:
                return rows


class InvokeRelay:
    """appserver.RelayClient's push and wake, by a direct invoke of the private push function (canarito-push, the
    relay's own code with no URL). IAM, not the server key, decides who may call it; the relay still checks that
    each handle belongs to this server id. Every failure is a RelayError, so the fan-out tells it and retries."""

    def __init__(self, aws, function, server_id):
        self.aws, self.function, self.server_id = aws, function, server_id
        # A call for the current alert was throttled by Lambda or crashed in the function. Sticky: up to 30
        # batches run at once, so a later call that went fine must not clear it. TableFanout resets it per alert;
        # no alarm watches canarito-push, so it raises when phones are still unreached after the retries.
        self.hard_failure = False

    def push(self, handles, alert, critical=False):
        return self._results(handles, {"handles": handles, "alert": alert, "critical": critical})

    def wake(self, handles):
        return self._results(handles, {"handles": handles, "wake": True})

    def _results(self, handles, body):
        try:
            error, answer = self.aws.invoke(self.function, {"server_id": self.server_id, **body})
        except Exception as failure:  # noqa: BLE001 - boto3's throttling and network errors have no common class here
            code = getattr(failure, "response", {}).get("Error", {}).get("Code", "")
            if "TooManyRequestsException" in (type(failure).__name__, code):
                self.hard_failure = True
            raise appserver.RelayError(f"push function not reached ({type(failure).__name__})") from failure
        if error or not isinstance(answer, dict):
            if error:
                self.hard_failure = True
            raise appserver.RelayError(f"push function failed ({error or 'no answer'})")
        try:
            parsed = json.loads(answer.get("body") or "{}")
        except ValueError:
            parsed = {}
        if answer.get("statusCode") != 200:
            code = parsed.get("error", "") if isinstance(parsed, dict) else ""
            raise appserver.RelayError(f"push function answered {answer.get('statusCode')} {code}".strip(),
                                       answer.get("statusCode"), code)
        results = parsed.get("results") if isinstance(parsed, dict) else None
        if not isinstance(results, list) or len(results) != len(handles):
            raise appserver.RelayError("the push function answered something else than one result per phone")
        return results


class TableFanout(shared.Fanout):
    """shared.Fanout with the Decider's memory in the DECIDER row. Judge, then write back with the version as a
    condition; a lost race reads again and judges again, so two revisions at once still tell each place once, at
    the higher level. Judging happens before any push, so a retry never sends twice."""

    def __init__(self, table, *arguments, **options):
        super().__init__(*arguments, **options)
        self.table = table
        self.unreached = 0  # phones of this invocation's alerts that the push function never took
        self.not_reached = 0  # phones of the current alert that never got it, whatever the reason
        self.last_sent_at = None  # when a push was last accepted by Apple

    def on_alert(self, alert, received):
        relay = self.relay_loader()
        if hasattr(relay, "hard_failure"):
            relay.hard_failure = False
        self.tally.clear()
        self.not_reached, self.last_sent_at = 0, None
        told = super().on_alert(alert, received)
        timing = {}
        if self.last_sent_at is not None:
            timing["slowest_s"] = round(self.last_sent_at - received, 1)
            if alert.get("origin") is not None:
                timing["from_origin_s"] = round(self.last_sent_at - alert["origin"], 1)
        metric("fanout", due=sum(told.values()), unreached=self.not_reached, pushes=self.take_tally(), **timing)
        return told

    def take_tally(self):
        counts = {fixed_code(code): count for code, count in self.tally.items()}
        self.tally.clear()
        return counts

    def send_round(self, pending, alert):
        sent_before = self.tally["sent"]
        left = super().send_round(pending, alert)
        if self.tally["sent"] > sent_before:
            self.last_sent_at = self.clock()
        return left

    def retry_until_stale(self, pending, alert):
        left = super().retry_until_stale(pending, alert)
        self.not_reached += left
        if left and getattr(self.relay_loader(), "hard_failure", False):
            self.unreached += left
        return left

    def judge(self, alert, received):
        for _ in range(DECIDER_TRIES):
            row = self.table.get("DECIDER", "-") or {"version": 0, "quakes": "[]"}
            self.decider.quakes = json.loads(row["quakes"])
            decisions = self.decider.judge(alert, received)[0]
            if self.table.put_versioned({"pk": "DECIDER", "sk": "-", "quakes": json.dumps(self.decider.quakes),
                                         "version": row["version"] + 1}):
                return decisions
        raise RuntimeError(f"the DECIDER row changed {DECIDER_TRIES} times while judging")

    def judge_failed(self, failure):
        raise failure


class App:
    """One per warm container. Every invocation loads what it needs from the table first: another container may
    have changed it."""

    def __init__(self, table, aws, relay_loader, send_notice, listener, own_function, admin_link="", language="es",
                 max_devices=shared.DEFAULT_MAX_DEVICES, meter=True, handover_s=HANDOVER_S, breakers=None,
                 breaker_prefix=None, push_loader=None, forwarder_key_hash="", clock=time.time,
                 sleep=time.sleep, canary=shared.canary_login, world_events=None, home=None):
        self.table, self.aws, self.clock = table, aws, clock
        self.listener, self.own_function = listener, own_function
        # The listener reads no environment: the tick hands it the admin link with each start.
        if admin_link and not admin_link.startswith("https://"):
            raise ValueError("the admin link must be https")
        self.admin_link = admin_link
        # Flood-breaker alarms: {alarm name: "server" or "relay"}, and/or a name prefix whose kind is read from the
        # name ("relay" in it, else "server"). Names are the stack's.
        self.breakers, self.breaker_prefix = dict(BREAKERS if breakers is None else breakers), breaker_prefix
        self.closed = set()  # "server" / "relay": URLs a breaker closed, from the NOTICE rows
        self.url_words = URL_WORDS.get(language, URL_WORDS["es"])
        self.meter_on, self.handover_s = meter, handover_s
        self.forwarder_key_hash = forwarder_key_hash
        self.home = pathlib.Path(home or tempfile.gettempdir()) / "canarito-server"
        self.home.mkdir(parents=True, exist_ok=True)
        server = shared.Server(self.home, None, None, relay_loader, send_notice, language, max_devices, clock, sleep,
                               retry=lambda work: work(), canary=canary, world_events=world_events,
                               devices=aws_store.Devices(table, max_devices, clock), cells=aws_store.Cells(table, clock),
                               reliability=aws_store.Reliability(table))
        # Alerts and wakes: the private push function when there is one; the test push keeps relay_loader.
        server.fanout = TableFanout(table, server.devices, push_loader or relay_loader, server.notices, clock, sleep,
                                    retry=lambda work: work())
        self.server, self.api = server, shared.Api(server, clock)
        self.notices_loaded = set()
        self.relay_silent_loaded = None
        self.wake_answered = {}  # device id -> when its wake answer was counted, in this container's memory only

    # -- state between invocations

    def started(self, now):
        row = self.table.get("SERVER", "-")
        if row is None:
            self.table.put({"pk": "SERVER", "sk": "-", "started": int(now)})
            return int(now)
        return row["started"]

    def load(self, now):
        """The listener's logins and the open problems; the ok flags of /v1/status follow from the second."""
        server = self.server
        server.started = self.started(now)
        server.state = aws_store.listener_state(self.table, server.started, now)
        rows = self.table.query("NOTICE")
        self.notices_loaded = {row["sk"] for row in rows}
        self.closed = {row["url"] for row in rows if row["sk"].startswith("breaker:")}
        server.notices.open = set(self.notices_loaded)
        server.fanout.relay_ok = "relay" not in self.notices_loaded
        self.relay_silent_loaded = next((row.get("silent_at") for row in rows if row["sk"] == "relay"), None) or None
        server.fanout.relay_silent_at = self.relay_silent_loaded
        server.canary_ok = "canary" not in self.notices_loaded
        server.missed_ok = "missed" not in self.notices_loaded

    def save_notices(self):
        """Only what this invocation opened or closed: a problem another container opened meanwhile stays."""
        now = int(self.clock())
        for key in self.server.notices.open - self.notices_loaded:
            self.table.put({"pk": "NOTICE", "sk": key, "since": now,
                            **({"url": self.breaker_kind(key[8:])} if key.startswith("breaker:") else {})})
        for key in self.notices_loaded - self.server.notices.open:
            self.table.delete("NOTICE", key)
        silent_at = self.server.fanout.relay_silent_at
        if "relay" in self.server.notices.open and silent_at != self.relay_silent_loaded:
            self.table.update("NOTICE", "relay", {"silent_at": silent_at or 0})
        self.relay_silent_loaded = silent_at
        self.notices_loaded = set(self.server.notices.open)

    def guarded(self, what, step):
        """As Server.run_forever: a job that fails is told once, and its recovery too."""
        try:
            result = step()
            self.server.notices.clear(f"failed:{what}", "failed")
            return result
        except Exception as failure:  # noqa: BLE001 - a job that dies silently is a silent server
            self.server.notices.problem(f"failed:{what}", "failed", what=what, error=f"{type(failure).__name__}: {failure}")
            return None

    # -- the four triggers

    def handle(self, event):
        if "http" in (event.get("requestContext") or {}):
            return self.http(event)
        if "Records" in event:
            return self.stream(event["Records"])
        if event.get("source") == "aws.cloudwatch":
            return self.alarm(event["detail"])
        if event.get("job") == "tick":
            return self.tick()
        if event.get("job") == "canary":
            return self.canary()
        # A Lambda error reaches the admin link through the Errors alarm; the event itself is never printed.
        raise ValueError("unknown event")

    def caller_address(self, headers, source_ip):
        """The phone's address. A call through the forwarder arrives from Cloudflare's, shared by every phone, and the
        10 joins an hour would be for all of them together. Its header counts only with the key whose sha256 the stack
        sets: anybody can call this URL directly and write a header. No key is never right, even if the stack was
        given the hash of an empty one."""
        given = headers.get("x-canarito-forwarder", "")
        if given and hmac.compare_digest(appserver.sha(given), self.forwarder_key_hash):
            return headers.get("x-canarito-address") or source_ip
        return source_ip

    def http(self, event):
        began = time.monotonic()
        request = event["requestContext"]["http"]
        method, path = request["method"], event.get("rawPath") or request.get("path", "")
        headers = {name.lower(): value for name, value in (event.get("headers") or {}).items()}
        text = event.get("body") or ""
        if event.get("isBase64Encoded"):
            text = base64.b64decode(text).decode(errors="replace")
        if (method, path) == ("GET", "/v1/status"):
            self.load(self.clock())
        joining = (method, path) == ("POST", "/v1/register")
        address = self.caller_address(headers, request.get("sourceIp", ""))
        try:
            status, body = self.api.answer(method, path, headers.get("authorization", ""),
                                           text if len(text.encode()) <= appserver.MAX_BODY else None, address)
        except Exception:
            if joining:
                metric("join", code="crashed", build=app_build(headers))
            raise
        if joining:
            metric("join", code="ok" if status == 200 else body["error"], build=app_build(headers))
        elif (method, path, status) == ("PUT", "/v1/device", 204):
            metric("handle_renewed")
        elif (method, path, status) == ("GET", "/v1/status", 200):
            self.count_wake_answer(headers["authorization"][7:])
        if (method, path, status) == ("GET", "/v1/status", 200) and self.closed:
            # A closed URL: the server cannot hear the phones, or cannot reach them. Never "covered" meanwhile.
            body = {**body, "covered": False, "channel_ok": body["channel_ok"] and "server" not in self.closed,
                    "relay_ok": body["relay_ok"] and "relay" not in self.closed}
        print(f"{method} {path} {status} {round((time.monotonic() - began) * 1000)} ms")
        return {"statusCode": status, "headers": {"content-type": "application/json"} if body is not None else {},
                "body": json.dumps(body) if body is not None else ""}

    def count_wake_answer(self, key):
        """A status read in the minutes after this phone's daily wake: the wake reached it and the app ran. The line
        says only that one phone answered.
        ponytail: once per phone and container, and a person who opens the app in those minutes counts too. Good
        enough to compare one day with the next; a `seen` date on the phone's row would be exact, and would be one
        more thing kept about a phone."""
        now, device_id = self.clock(), aws_store.device_id_for(key)
        if (now - self.server.wake_slot(device_id)) % shared.DAY_S > WAKE_ANSWER_S:
            return
        self.wake_answered = {name: at for name, at in self.wake_answered.items() if now - at <= WAKE_ANSWER_S}
        if device_id not in self.wake_answered:
            self.wake_answered[device_id] = now
            metric("wake_answered")

    def stream(self, records):
        """New ALERT rows. A failure is told and raised: the stream gives the batch again. What the Decider already
        wrote down is not told twice on that retry."""
        self.load(self.clock())
        sent = 0
        self.server.fanout.unreached = 0
        try:
            for record in records:
                image = (record.get("dynamodb") or {}).get("NewImage") or {}
                if record.get("eventName") != "INSERT" or image.get("pk", {}).get("S") != "ALERT":
                    continue
                alert = json.loads(image["alert"]["S"])
                if alert.get("kind") == "earthquake" and alert.get("mode") == "live":
                    received = float(image["received"]["N"])
                    sent += sum(self.server.fanout.on_alert(alert, received).values())
                    self.server.prove(received, "alert")
            if self.server.fanout.unreached:
                # Every group of every alert got its retries first; then the Lambda error is the alarm.
                raise RuntimeError(f"the push function was throttled or failed until the alerts were 3 minutes "
                                   f"old: {self.server.fanout.unreached} phones not reached")
            self.server.notices.clear("failed:the fan-out", "failed")
        except Exception as failure:
            self.server.notices.problem("failed:the fan-out", "failed", what="the fan-out",
                                        error=f"{type(failure).__name__}: {failure}")
            raise
        finally:
            self.save_notices()
        return {"phones": sent}

    def breaker_kind(self, name):
        if name in self.breakers:
            return self.breakers[name]
        if self.breaker_prefix and name.startswith(self.breaker_prefix):
            return "relay" if "relay" in name else "server"
        return None

    def alarm(self, detail):
        self.load(self.clock())
        name, state, kind = detail["alarmName"], detail["state"], self.breaker_kind(detail["alarmName"])
        notices = self.server.notices
        if kind and state["value"] == "ALARM":
            notices.problem(f"breaker:{name}", "breaker", name=name, url=self.url_words[kind])
        elif kind and state["value"] == "OK":
            notices.clear(f"breaker:{name}", "breaker", url=self.url_words[kind])
        elif state["value"] == "ALARM":
            notices.problem(f"alarm:{name}", "alarm", name=name, reason=state.get("reason", ""))
        elif state["value"] == "OK":
            notices.clear(f"alarm:{name}", "alarm", name=name)
        self.save_notices()

    def tick(self):
        """Design section 3c, in order. A job with a period runs when that long passed since it last did."""
        now = self.clock()
        self.load(now)
        server = self.server
        jobs = (("listener runs", 0, self.start_listener),
                ("the watch", 0, server.watch_once),
                ("the daily wake", shared.WAKE_EVERY_S, self.wake),
                ("the reliability record", 0, server.record_once),  # after the wake, whose pushes try the relay
                ("the missed-quake check", shared.MISSED_EVERY_S, self.missed),
                ("the canary", shared.CANARY_EVERY_S, lambda: self.aws.invoke_async(self.own_function, {"job": "canary"})),
                ("the proof check", PROOF_CHECK_EVERY_S, self.check_proof),
                ("cells", shared.DAY_S, server.refresh_cells),
                ("positions", shared.DAY_S, self.recount_positions),
                ("the free-tier meter", shared.DAY_S, self.meter))
        last = {row["sk"]: row["last"] for row in self.table.query("JOB")}
        ran = []
        for what, every, step in jobs:
            if every and now - last.get(what, 0) < every:
                continue
            # A tick AWS delivered twice read the same row: only one of the two may run the job. Two canaries at
            # once log in with the one ID#canary identity, and Google drops one of them.
            if every and not self.table.put_if({"pk": "JOB", "sk": what, "last": int(now)}, "last", last.get(what)):
                continue
            self.guarded(what, step)
            ran.append(what)
        self.save_notices()
        if "the daily wake" in ran:
            # Every open problem, not only the new ones: one that lasts for days must not read as a quiet day.
            metric("pulse", phones=server.devices.count(), open=sorted(fixed_code(key) for key in server.notices.open))
        return {"ran": ran}

    def canary(self):
        now = self.clock()
        self.load(now)
        server = self.server
        server.reference = self.crisis_reference(now)
        row = self.table.get("CANARY", "-")
        server.retired = json.loads(row["retired"]) if row else {}
        identity = self.table.get("ID#canary", "canary")
        server.canary_identity.write_text(identity["identity"] if identity else "{}")
        result = self.guarded("the canary", server.canary_once)
        problems = server.notices.open
        # A notice may be open from an earlier run, so the order is from what only this run can have left.
        metric("canary", code="answered" if result else "error" if "failed:the canary" in problems
               else "nothing_to_test" if "canary_none" in problems else "error" if "canary_error" in problems
               else "silent" if "canary" in problems else "reference_ended")
        self.table.put({"pk": "ID#canary", "sk": "canary", "identity": server.canary_identity.read_text()})
        self.table.put({"pk": "CANARY", "sk": "-", "retired": json.dumps(server.retired)})
        self.save_notices()
        return {"answered": result}

    # -- the tick's jobs that need the table

    def start_listener(self):
        """Design section 1: start a run when no lease is live, or when the newest run is old enough that its
        successor must log in before it stops. The run takes the free set's lease itself."""
        now = self.clock()
        live = {row["sk"]: row for row in self.table.query("LEASE")
                if row["expires"] >= now and row.get("heard", row["started"]) >= now - LEASE_SILENT_S}
        if live and now - max(row["started"] for row in live.values()) < self.handover_s:
            return None
        free = next((name for name in LISTENER_SETS if name not in live), None)
        if free is not None:
            self.aws.invoke_async(self.listener, {"set": free, "admin": self.admin_link})
        return free

    def wake(self):
        row = self.table.get("WAKE", "-")
        if row:
            self.server.woken_until = row["woken_until"]
        else:
            vars(self.server).pop("woken_until", None)
        fanout = self.server.fanout
        fanout.tally.clear()
        woken = self.server.wake_once()
        metric("wake", due=woken, pushes=fanout.take_tally())
        self.table.put({"pk": "WAKE", "sk": "-", "woken_until": int(self.server.woken_until)})
        return woken

    def missed(self):
        now = self.clock()
        self.server.received = []
        for row in self.table.query("ALERT"):
            alert = json.loads(row["alert"])
            if row["expires"] >= now and alert.get("origin") is not None and alert.get("lat") is not None:
                self.server.received.append({"origin": alert["origin"], "lat": alert["lat"], "lon": alert["lon"]})
        return self.server.missed_once()

    def check_proof(self):
        """The listener's witness login should prove the channel every few days. Calm and a silent channel look the same
        from here, so this goes to the admin and never to the phones."""
        proof = self.server.reliability.read_proof()
        silent_s = self.clock() - (proof["at"] if proof else self.server.started)
        if silent_s >= UNPROVEN_S:
            self.server.notices.problem("unproven", days=int(silent_s // shared.DAY_S))
        else:
            self.server.notices.clear("unproven")

    def crisis_reference(self, now):
        """shared.CrisisReference from the LOGINLOG rows of the last two days (one partition per UTC date)."""
        reference = shared.CrisisReference()
        for days_ago in range(3):
            date = time.strftime("%Y-%m-%d", time.gmtime(now - days_ago * shared.DAY_S))
            for row in self.table.query(f"LOGINLOG#{date}"):
                if row["expires"] >= now:
                    reference.logins.append({"at": float(row["sk"].split("#")[0]), "topics": set(row.get("topics") or ()),
                                             "crisis": set(row.get("crisis") or ())})
        return reference

    def recount_positions(self):
        """POS rows from the phones themselves: the empty ones go, and a count off by a crash is set right.
        ponytail: a phone that joins during the count is off by one until tomorrow's."""
        counts = collections.Counter(row["pos"] for row in self.table.all_devices())
        for row in self.table.query("POS"):
            if counts.get(row["sk"], 0) <= 0:
                self.table.delete("POS", row["sk"])
            elif counts[row["sk"]] != row["n"]:
                self.table.put({"pk": "POS", "sk": row["sk"], "n": counts[row["sk"]]})
            counts.pop(row["sk"], None)
        for place, count in counts.items():
            self.table.put({"pk": "POS", "sk": place, "n": count})

    def meter(self):
        """AWS's own forecast of this month's free Lambda use, for the whole account: the free amount is shared with
        everything else in it. A notice when the requests forecast passes 80 % of the free ones; GB-seconds go in
        the text for information. Off when the account's owner runs this meter itself (METER=off)."""
        if not self.meter_on:
            return None
        rows = self.aws.free_tier()
        requests = next((row for row in rows if "Request" in row.get("usageType", "")), None)
        gb_s = next((row for row in rows if "GB-Second" in row.get("usageType", "")), None)
        if requests is None:
            raise RuntimeError("the Free Tier API returned no Lambda request row")
        forecast, limit = requests["forecastedUsageAmount"], requests["limit"]
        seconds = f"{gb_s['forecastedUsageAmount']:,.0f} / {gb_s['limit']:,.0f}" if gb_s else "?"
        if forecast > METER_WARN_SHARE * limit:
            self.server.notices.problem("meter", requests=f"{forecast:,.0f}", limit=f"{limit:,.0f}", gb_s=seconds)
        else:
            self.server.notices.clear("meter")
        return forecast / limit


def from_environment(environ=os.environ):
    """The App the deployed function runs, from its environment (names are the stack's parameters): TABLE,
    LISTENER_FUNCTION and PUSH_FUNCTION (canarito-jobs only), RELAY_URL, RELAY_SERVER_ID, LANGUAGE, MAX_DEVICES, METER (on | off),
    HANDOVER_S, BREAKER_ALARMS ("name=server,name=relay"), BREAKER_PREFIX, FORWARDER_KEY_HASH (64 hex characters, the
    sha256 of the forwarder's key; empty: nobody's word is taken for an address), and the names of two SSM SecureStrings,
    ADMIN_LINK_PARAMETER and RELAY_KEY_PARAMETER, read once per cold start."""
    aws = Aws()
    admin_link = aws.parameter(environ.get("ADMIN_LINK_PARAMETER", "/canarito/admin-link"))
    relay = appserver.RelayClient(environ["RELAY_URL"], environ["RELAY_SERVER_ID"],
                                  aws.parameter(environ.get("RELAY_KEY_PARAMETER", "/canarito/relay-server-key")))
    pusher = InvokeRelay(aws, environ["PUSH_FUNCTION"], environ["RELAY_SERVER_ID"]) if environ.get("PUSH_FUNCTION") else None
    return App(aws_store.DynamoTable(environ.get("TABLE", aws_store.TABLE)), aws, lambda: relay,
               lambda text, priority: post_notice(admin_link, None, text, priority),
               listener=environ.get("LISTENER_FUNCTION", ""), own_function=environ["AWS_LAMBDA_FUNCTION_NAME"],
               admin_link=admin_link,
               breakers=dict(pair.split("=", 1) for pair in environ["BREAKER_ALARMS"].split(",") if "=" in pair)
               if environ.get("BREAKER_ALARMS") else None,
               breaker_prefix=environ.get("BREAKER_PREFIX") or None,
               push_loader=(lambda: pusher) if pusher else None,
               forwarder_key_hash=environ.get("FORWARDER_KEY_HASH", ""),
               language=environ.get("LANGUAGE", "es"),
               max_devices=int(environ.get("MAX_DEVICES", shared.DEFAULT_MAX_DEVICES)),
               meter=environ.get("METER", "on") != "off", handover_s=int(environ.get("HANDOVER_S", HANDOVER_S)))


APP = None


def handler(event, context):
    global APP
    if APP is None:
        APP = from_environment()
    return APP.handle(event)
