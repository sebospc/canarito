# App contract

One contract for three pieces: the iOS app, the Canarito server (`canarito.py`) and the push
relay (`relay/`). Version 1. If something here changes, the app, the server and the relay change
in the same commit.

All bodies are JSON (`Content-Type: application/json`), UTF-8. All URLs are HTTPS. Every error is
`{"error": "<code>"}` with the HTTP status in the table at the end. Examples use fake values.

## Who talks to whom

```
app  --QR-->      reads server URL, pairing secret, relay URL, server id
app  --relay-->   POST /v1/handles      (APNs token in, opaque handle out)
app  --server-->  POST /v1/pair         (secret + handle in, device key out)
app  --server-->  POST /v1/position     (every move)
server --relay--> POST /v1/push         (signed, one per alert)
relay --APNs-->   phone
```

The phone never talks to a receptor. The relay never talks to a server. The relay stores nothing:
no device, no pairing, no alert (see "Why the relay needs no database").

## 1. QR payload

The QR holds one URL. The iPhone camera can open it, and so can the in-app scanner.

```
canarito://pair?v=1&server=https%3A%2F%2Fcanarito.example.org&secret=3f9c...&relay=https%3A%2F%2Frelay.example.org&sid=a1b2...
```

| param | meaning |
|---|---|
| `v` | contract version, `1` |
| `server` | base URL of this server's app endpoints, no trailing slash |
| `secret` | pairing secret, 32 hex chars, single use, valid 10 minutes |
| `relay` | base URL of the push relay this server uses |
| `sid` | the server's id at that relay, 32 hex chars |

An app that sees `v` other than `1` says "update the app" and stops. `canarito.py pair --name X`
prints this QR in the terminal, writes `pair-X.png` and prints the URL as text (for a phone that
cannot scan).

## 2. Pairing

Done once per phone, in this order.

### 2a. App to relay: get a handle

`POST {relay}/v1/handles`

```json
{"server_id": "a1b2...", "apns_token": "<64+ hex chars>", "environment": "production"}
```

`environment` is `production` or `sandbox` (debug builds). Answer `200`:

```json
{"handle": "<base64url, opaque>"}
```

The handle is the APNs token sealed so that only the relay can open it, and bound to `server_id`.
The app treats it as a string. It asks for a new one whenever iOS gives it a new APNs token and
sends it to the server with `PUT /v1/device` (2c).

### 2b. App to server: pair

`POST {server}/v1/pair`

```json
{"secret": "3f9c...", "handle": "<from 2a>", "name": "Sebastian's iPhone"}
```

`name` is free text for the admin (max 60 chars). Answer `200`:

```json
{"device_id": "d_8f2a41c0", "device_key": "<64 hex chars>", "receptor": "sebastian", "language": "es"}
```

`device_key` is the app's only credential for the server. The app keeps it in the Keychain and
sends `Authorization: Bearer <device_key>` on every later call. `receptor` is the name of the
receptor this phone belongs to. `language` is `es` or `en`: the alert language of that receptor.
The secret is burned on first use. A wrong, used or expired secret gets `403 bad_secret`.

### 2c. New token or leaving

`PUT {server}/v1/device` (Bearer) with `{"handle": "<new handle>"}` answers `204`.
`DELETE {server}/v1/device` (Bearer) removes the phone from the server and answers `204`.

### 2d. Demo code (App Review)

`canarito.py pair --name X --demo` prints a QR with the same URL format whose secret is reusable
and never expires, until `pair --name X --demo-off`. The app sees no difference. On the server,
phones paired with it get `POST /v1/test` pushes only (rate: once per 10 s), never real alerts,
and their positions are ignored (`204`). Meant for a server with no real people.

If Apple asks for a server to test, Canarito puts up `demo/` at `https://demo.canarito.app`: a Cloudflare Worker that
answers as above and stores nothing. Its `device_key` is longer than 2b's, because it carries the handle, and a
`PUT /v1/device` with a new handle gets `401 bad_key`: the phone has to pair again.

### 2e. Shared server: joining with no QR

A shared server (`canarito.py serve --shared`) has no pairing secret. The app carries its `server`,
`relay` and `sid` as constants, does step 2a, then the call below. For the Canarito server they are
`https://api.canarito.app` and `https://relay.canarito.app`, two names that never change: a Cloudflare Worker
(`forwarder/`) passes each call on to wherever the server and the relay run, and passes the answer back.

`POST {server}/v1/register`

```json
{"handle": "<from 2a>", "lat": 4.71, "lon": -74.07}
```

Answer `200` with `{"device_id": "d_...", "device_key": "<64 hex chars>"}`, used as in 2b. There is no
receptor and no name. The server keeps the handle, the position rounded to 2 decimals and the hash of
the key, nothing else. `429 slow_down`: more than 10 new phones in an hour from one address. `503 full`:
the server holds as many phones as it takes. `/v1/pair` answers `404` there. Sections 2c, 3 and 4a work
the same; the alert push is localized (4b), with `receptor: "canarito"` and an `id` that ends in its level.

## 3. Position

`POST {server}/v1/position` (Bearer)

```json
{"lat": 4.71, "lon": -74.07}
```

Numbers, WGS84. The server rounds to 2 decimals (about 1 km) and keeps nothing finer, the app
should round before sending too. Answer `204`. The server answers `429 slow_down` when the same
device sends more than once per 10 s; the app waits and sends the latest position later.

The app sends when the phone has moved more than about 1 km since the last position it sent, and
once after pairing. It need not send while still. The server does not need a heartbeat.

A phone paired to a receptor that does not follow (a fixed receptor at home) still gets `204`; the
position is ignored.

## 4. Alert push

The server sends an alert to the relay when its receptor posts one to the receptor's alert link
(the same event that goes to ntfy; both are sent). The app gets this APNs payload:

```json
{
  "aps": {
    "alert": {"title": "Alerta de sismo", "body": "Sismo M5.4 cerca de tu zona. Protégete ahora."},
    "sound": "canarito-alert.caf",
    "interruption-level": "time-sensitive"
  },
  "canarito": {
    "v": 1,
    "id": "ntfy-event-id",
    "receptor": "sebastian",
    "lang": "es",
    "sent_at": 1791650000,
    "magnitude": 5.4,
    "late": false
  }
}
```

- `title` and `body` are the receptor's own text, already in `es` or `en`. The app shows
  `aps.alert` as is and never rewrites it.
- `id` is the same for the same alert. The app drops an `id` it already showed (the server can
  send twice after a reconnect).
- Optional, only when the server knows them: `magnitude` (number, read from the receptor's text),
  `occurred_at` (epoch s, not sent today, the receptor does not report it), `late: true` when the
  alert was more than 60 s old at send time, `test: true` for section 4a. Absent means the app
  shows only `aps.alert`.
- `sent_at` is epoch seconds when the receptor posted it. APNs `apns-expiration` is `sent_at + 180`:
  a warning older than 3 minutes is useless and is not delivered late.
- `interruption-level` is `time-sensitive` now. When Apple grants Critical Alerts the server sets
  `"critical": true` in the push request (section 5) and the relay sends `critical` with sound
  `{"critical": 1, "name": "canarito-alert.caf", "volume": 1.0}`. The app needs no change for the payload.

- Sound: real alerts, drills and test pushes (`canarito.test: true`) all use `canarito-alert.caf`, which
  the app ships. A test is there to hear how an alert sounds, and its text says it is a test.
- `canarito.drill: true`: a drill sent by `canarito.py drill --name X`, to the phones of that
  receptor only (never demo phones). Title starts with `SIMULACRO` or `DRILL`, and so does the
  body. The app shows the full alert screen and plays the sound, and must mark it as a drill on
  that screen. `id` starts with `drill-`. Limited to one per receptor every 10 minutes.

### 4a. Status and test

`GET {server}/v1/status` (Bearer) answers `200`:

```json
{"receptor": "sebastian", "covered": true, "alerts_here": "yes", "listening": true, "receptor_up": true, "relay_ok": true, "following": false}
```

`listening`: on an own server, this phone's receptor, or another one sending for it, hears Google now. An older one
leaves it out. On a shared server, the level-8 cell of this phone's position is in a live login of its listener.

A shared server adds `"channel_ok"` (no login of its listener has been down more than 5 minutes, at least
one is up, the last canary login did not find every running crisis it knows silent at once (it needs two or
more for that; one silent crisis is taken as ended and only the admin is told), and no catalog quake of the last 6 hours that
should have reached a phone is missing). `covered` there is `receptor_up`, `listening`, `channel_ok` and `alerts_here` `"yes"` together, and `following` is
always true. Either one false: the app says "alerts may not arrive", as for `receptor_up`. One exception: in the 3 minutes
after a join, `listening` false with `channel_ok` true reads as "starting to listen to your area", with no notification.

`covered`: this phone's receptor, or another one sending for it, can get alerts right now, and Google says that it sends
earthquake alerts where the phone is (`alerts_here` is `"yes"`).
`receptor_up`: the receptor process answered in the last 2 minutes. `relay_ok`: the last push to
the relay worked. `following`: the receptor follows phones. `receptor_up` or `relay_ok` false: the
app says "alerts may not arrive" on the home screen. No answer from the server: "server unreachable".

`alerts_here`: whether Google says that it sends earthquake alerts at the place the server has for this phone (on an own
server, where its receptor is). It is the reason when `covered` is false and nothing failed. The server works it out from
the position it already has, with a table in its own code (`catalogs.google_alerts_at`). It stores and sends nothing new.

| `alerts_here` | Where | What the app says (es / en) |
|---|---|---|
| `"yes"` | A country on [Google's list](https://support.google.com/android/answer/9319337), or the sea up to 100 km from it | Nothing about the country |
| `"no"` | A country that is not on the list, or the sea up to 100 km from it | "El servicio de alertas de sismo que usa Canarito no funciona en este país. No es una falla." / "The earthquake alert service that Canarito uses does not work in this country. Nothing is broken." |
| `"unknown"` | About 1.5 km or less from a border between both, farther out at sea, or a territory that Google's page does not settle | "No se sabe si el servicio de alertas de sismo que usa Canarito funciona donde estás." / "It is not known if the earthquake alert service that Canarito uses works where you are." |
| missing | An older server | Nothing: the app cannot tell |

The app never names Google: App Store guideline 2.3.10, `ios/appstore/check.py`.

Near a border neither side wins: the outlines are not exact and the position is rounded to about 1 km, so the app must not
say "Alerts on" there. At sea the nearest land decides. An alert is never held back because of this field: if Google sends
one for that area, it goes out as always. It is not an outage either, so it never counts in `last_7_days`. An app that does
not know the field reads `covered` false and says that alerts may not arrive.

A real failure goes before `"unknown"`: with `listening` or `channel_ok` false the app says that, not the border.

All of that is about now. A server may add `last_7_days`, how it has done lately (section 4d). The home screen
always follows the fields above: a good week never hides a problem now.

`POST {server}/v1/test` (Bearer) pushes one test alert to this device only, in the receptor's
language, with `canarito.test: true`. Answer `204`; `429 slow_down` when asked again within 10 min;
`502 relay_failed` when the relay did not deliver (the app shows it).

Debug builds of the app may use `http://` for `localhost` and `127.0.0.1` only. A pasted
`canarito://pair?...` URL works like the QR.

### 4b. Localized alerts (shared server)

A shared server stores no language (owner, panel 1f3e40), so it sends keys and the iPhone fills in
the text from its own strings, in the phone's language. The payload differs from the one above only in
`aps.alert` and in `canarito`, which has no `lang`:

```json
{"aps": {"alert": {"title-loc-key": "ALERT_TITLE", "loc-key": "ALERT_TAKE_ACTION_M", "loc-args": ["5.4"]}, ...},
 "canarito": {"v": 1, "id": "...:take_action", "receptor": "canarito", "sent_at": 1791650000, "magnitude": 5.4}}
```

The app ships these strings before any server sends the keys: iOS shows an unknown key as it is.
Its own reader of the payload changes too. Today it needs `aps.alert.body` and drops a push without
one (`AlertPayload.swift`), so a localized alert would show the system banner but never the alert
screen or its repeat-id check. When `body` is absent the app reads `title-loc-key`, `loc-key` and
`loc-args` and resolves them with its own strings, with a test in `CanaritoCoreTests`.

Deploy order: the relay first, then a server that sends keys. An older relay answers `400` to keys,
and the server reports the alert as not pushed.
`%@` is the magnitude, one decimal, written by the server. Same rules as every alert text: own
wording, never Google's words or brand, never a distance. On its own screen the app writes the number
again from `canarito.magnitude`, with the server's digits and the phone's decimal separator, as its
badge does ("M5,4" in Spanish). The lock screen banner keeps the server's dot: iOS fills it in there,
and the server does not know the phone's locale.

| key | es | en |
|---|---|---|
| `ALERT_TITLE` | Alerta de sismo | Earthquake alert |
| `ALERT_TAKE_ACTION_M` | Sismo M%@ cerca de tu zona. Protégete ahora. | Earthquake M%@ near you. Take cover now. |
| `ALERT_TAKE_ACTION` | Posible sismo cerca de tu zona. Protégete ahora. | Possible earthquake near you. Take cover now. |
| `ALERT_BE_AWARE_M` | Sismo M%@ cerca de tu zona. Puede sentirse un temblor. | Earthquake M%@ near you. You may feel shaking. |
| `ALERT_BE_AWARE` | Posible sismo cerca de tu zona. Puede sentirse un temblor. | Possible earthquake near you. You may feel shaking. |
| `TEST_TITLE` | Canarito | Canarito |
| `TEST_BODY` | Prueba de Canarito. Si ves esto, las alertas llegan a tu iPhone. | Canarito test. If you see this, alerts reach your iPhone. |

`take_action` is the MMI 5+ area, `be_aware` the MMI 3 and 4 areas. A self-hosted server keeps sending
finished text as above.

### 4c. Daily wake (shared server)

Once a day a shared server sends each phone a push with no text and no sound, at a second of the day
taken from the phone's id, so the day's pushes are spread out:

```json
{"aps": {"content-available": 1}, "canarito": {"v": 1, "wake": true}}
```

It goes as an APNs background push (`apns-push-type: background`, priority 5, expires after 12 h). The
app wakes, reads `GET /v1/status` and moves its local warning that the server went silent (design §6).
iOS may hold a background push back, and the next one comes 24 h after the last, so the app keeps that
warning about 30 h ahead, not 24. A wake is not retried: the next day's is the retry, and the app's own
warning covers a server that sends none. A `gone` answer removes the phone, as for an alert.

### 4d. The last 7 days (every server)

`GET {server}/v1/status` may carry one more field, the same for a shared server and for your own:

```json
"last_7_days": {
  "label": "stable", "since": 1791045200, "percent_up": 99.87, "outage_count": 2,
  "outages": [
    {"start": 1791648000, "end": null, "kind": "relay", "counted": true},
    {"start": 1791560000, "end": 1791560540, "kind": "maintenance", "counted": false}
  ],
  "proven": {"at": 1791400000, "by": "alert"}
}
```

It is absent from an older server, from a demo, and while the server has no record yet. Absent or unreadable means
unknown: the app shows nothing about the week, and never "stable". Nothing in it is about a phone or a person. On your
own server it is about the receptor of the phone that asks.

**What an outage is.** A time when the server could not have sent an alert, from 5 minutes on. Shorter ones are not
recorded. One that is still going on counts and has `end: null`. An outage has one `kind`, its first cause, and lasts
until nothing is wrong: a computer that was off and then needs 8 minutes to start its receptor had one outage.

| `kind` | Shared server | Your own server |
|---|---|---|
| `off` | the server itself did not run: it keeps a last-alive time and records the gap when it is back | `canarito.py run` did not run, or the computer slept |
| `channel` | a login of the listener has been down more than 5 minutes, none is up, or the canary found every crisis silent | - |
| `receptor` | - | `covered` is false: the emulator is down or not registered, and no other receptor sends for it |
| `relay` | a round of pushes that reached no phone, and none was reached in the 3 minutes before | `relay_ok` is false |
| `maintenance` | - | the receptor's planned reboot, every 18 h, started by `canarito.py run` itself |

Rules that keep the week honest:

- A phone waiting for its new cell (`listening` false) is not an outage.
- A catalog quake that brought no alert makes `channel_ok` false now and is not an outage: Google may not have alerted.
- A URL closed by a flood breaker makes `channel_ok` or `relay_ok` false now and is not an outage by itself: alerts still
  leave by another way. If pushes fail, that is a `relay` outage.
- On a shared server a failed round of pushes counts for 15 minutes, unless another one fails in that time. **Limit:** a
  server with few phones pushes a few times a day, so a relay that is down for hours shows only the minutes around each
  try. `relay_ok` stays false all that time.
- A `maintenance` of 15 minutes or less is listed with `counted: false`: it is in neither `percent_up` nor the label. Past
  15 minutes all of it counts. A restart that `run` did not plan is never maintenance, and one with another cause on top
  takes the kind of that cause.

**Fields.** `since`: when the record starts, epoch seconds; it may be more than 7 days ago. It starts the first time
nothing is wrong, so the hour an emulator takes to register the first time is not an outage. `percent_up`: of the last 7
days, or of the time since `since` when that is less; two decimals, rounded down, so 100 means no counted outage at all.
`outages`: those that touch the last 7 days, newest first, at most 50; `start` may be before the 7 days.
`outage_count`: how many there are without that limit.

**`label`**, the first that fits:

| `label` | When |
|---|---|
| `new` | less than 24 h of record. Never shown as stable, and no other label is given yet |
| `unstable` | up less than 99 % of the time (in a full week, more than 1 h 40 min of outages) |
| `intermittent` | 3 or more counted outages in the last 24 h. It stays until 24 h hold 1 or none |
| `stable` | everything else |

An app that meets a label or a kind it does not know shows it as unknown, never as stable.

**`proven`** is apart from the label: the last time something really came through Google's channel. `by` is `alert` (a
real earthquake alert was received) or `canary` (a canary login got a running crisis alert, shared server only) or `witness` (a login of the shared server
that listens to big cities and places with many quakes, and to no phone's area, got any live alert; phones never get its alerts). `null`:
not once since the record exists. A server can be `stable` with `proven: null`, which means "no sign of a fault", not
"seen working"; the app must say the difference.

The numbers are our own choice, not a standard. They are in one place, at the top of `appserver.py`.

## 5. Relay API

Base URL is `relay` from the QR. The relay is open source and anyone can run one; Canarito's own
runs on AWS Lambda.

### `POST /v1/servers`: register a server (once, by `canarito.py pair`)

No body. Answer `200`:

```json
{"server_id": "a1b2... (32 hex)", "server_key": "<64 hex>"}
```

The server stores both in `relay-server.json` (mode 600). The key is shown once by this call but
the relay can always recompute it, see below.

### `POST /v1/handles`: see 2a.

### `POST /v1/push`: send an alert

Headers:

| header | value |
|---|---|
| `X-Canarito-Server` | `server_id` |
| `X-Canarito-Timestamp` | epoch seconds, must be within 60 s of the relay's clock |
| `X-Canarito-Signature` | lowercase hex of `HMAC-SHA256(server_key, timestamp + "\n" + raw_body)` |

Body:

```json
{
  "handles": ["<handle>", "<handle>"],
  "alert": {"id": "ntfy-event-id", "receptor": "sebastian", "lang": "es",
            "title": "Alerta de sismo", "body": "Sismo M5.4 cerca de tu zona. Protégete ahora.",
            "sent_at": 1791650000},
  "critical": false
}
```

Or a wake (section 4c): `{"handles": [...], "wake": true}`, with no `alert` and no `critical: true`.
The relay sends it as a background push with no text.

The `alert` may instead be localized (section 4b): `title_loc_key` and `loc_key` (each `A-Z`, `0-9`
and `_`, starting with a letter, at most 64 chars) and `loc_args` (optional, at most 5 strings of at
most 40 chars), with no `lang`, `title` or `body`. Both shapes at once, or a key that is not a key,
is `400 bad_request`. The relay passes the keys to APNs unchanged.

Up to 100 handles and 32 KB of body. The server sends at most 15 handles per request, so an older relay with a 4 KB limit still works. A bulk server (below) may send up to 1,000 handles and 512 KB. Answer `200` when the request was valid, even when some
phones failed:

```json
{"results": [{"status": "sent"}, {"status": "gone"}, {"status": "failed", "reason": "apns_503"}]}
```

One result per handle, same order. `gone` means APNs said the token is dead (410 or
`BadDeviceToken`): the server removes that device and tells the admin. `failed` is retried by the
server for as long as the alert is under 3 minutes old. A handle that was sealed for another
`server_id` gets `{"status": "rejected"}` and nothing is sent to it.

Rate limit: 30 requests per minute per `server_id`, then `429 rate_limited` with `Retry-After`.

Bulk servers: the relay owner may list `server_id`s in the secret's `bulk` field (section 7). For those,
the limits are 1,000 handles, 512 KB of body and 1,200 requests per minute. It is meant for one shared
server with many phones, so that 30,000 phones go out as 30 requests instead of 2,000. Every other
server keeps the limits above. A server is never told whether it is bulk: it learns its limits from
`413` and `429`. A push body is refused with `413` before its signature is checked only when it is
over 512 KB; between 32 KB and 512 KB it is refused after the check, unless the server is bulk.

## 6. Failures are loud

- Server cannot reach the relay, the relay answers 5xx, or every handle `failed`: the receptor's
  health says `relay` is down and the admin gets a notice on the admin link (`high`). The same
  alert still goes to ntfy. When a push works again the admin gets a "relay ok" notice.
- Relay answers `401 bad_signature` or `bad_timestamp`: same notice, with the code. A wrong clock
  on the host is a real cause.
- `gone` devices: one admin notice per device, and the device is removed.
- App: when a push cannot be registered (no APNs token, `/v1/handles` fails, `/v1/pair` fails) the
  app shows it on screen. It never says "protected" without a registered handle.

## 7. Why the relay needs no database

- The relay has one master secret, the field `master` (random, 64 hex chars) of the same Secrets
  Manager JSON that holds the APNs key (`p8`, `keyId`, `teamId`, `topic`). `topic` is the bundle id.
  The optional `bulk` field is a list of `server_id`s with the bulk limits (section 5).
- `server_key = HMAC-SHA256(master, server_id)`. The relay recomputes it on every push, so it
  stores no server.
- `handle = AES-256-GCM(key derived from master, {apns_token, server_id, environment})`. The relay
  opens it on every push, checks `server_id` equals the signing server, then sends. So it stores
  no pairing and no token.
- Rate limit is a counter in the Lambda's memory. A Lambda concurrency cap bounds the total.
  ponytail: per container, so the real ceiling is 30/min times the concurrency cap; a table
  would make it exact and is not worth the state.
- Alert text passes through and is never logged. Logs hold status codes and server ids only.

## 8. Errors

| status | `error` | when |
|---|---|---|
| 400 | `bad_request` | body is not the shape above |
| 401 | `bad_signature` | relay: signature or server id wrong |
| 401 | `bad_timestamp` | relay: clock more than 60 s off |
| 401 | `bad_key` | server: missing or unknown device key |
| 403 | `bad_secret` | server: pairing secret wrong, used or expired |
| 403 | `wrong_server` | relay: handle belongs to another server (`/v1/push` reports it per handle) |
| 404 | `not_found` | server: unknown path |
| 413 | `too_large` | body over the limit |
| 429 | `rate_limited` | relay: over 30/min for this server |
| 429 | `slow_down` | server: position more than once per 10 s, or test more than once per 10 min, or (shared) more than 10 joins an hour from one address |
| 503 | `full` | shared server: no room for another phone |
| 502 | `server_unreachable` | forwarder: the server or the relay behind the name could not be reached |
| 504 | `server_timeout` | forwarder: it did not answer in 12 s |
| 502 | `relay_failed` | server: the relay did not deliver the test push |
| 502 | `apns_unavailable` | relay: APNs unreachable or not configured |
