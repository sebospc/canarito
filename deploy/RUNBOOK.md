# Shared server deploy runbook (Mimbre's AWS stack)

The Canarito shared server runs in Mimbre's AWS account, `us-east-1`, in a stack that Mimbre builds and owns
(bead mb-c5c5j, template `backend/infra/canarito-server.yaml` in Mimbre's repo). That stack makes the roles,
functions, table, alarms and schedule. From here only two things happen:

- the brain uploads code with profile `canarito-deploy` (UpdateFunctionCode and GetFunction, logs and metrics
  read; no invoke, no configuration change);
- the owner sets three secrets from his own terminal. A secret never goes through a chat, a ticket or a repo.

Nothing here runs without the owner's yes for that deploy.

| Function | Runtime | Handler | Code |
|---|---|---|---|
| `canarito-server` (function URL, 30 s) | python3.13, x86_64 | `lambda_app.handler` | `server.zip` |
| `canarito-jobs` (tick, ALERT stream, alarms, canary; 900 s) | python3.13, x86_64 | `lambda_app.handler` | `server.zip` |
| `canarito-relay` (function URL) | nodejs22.x, arm64 | `handler.handler` | `relay.zip` |
| `canarito-push` (no URL; only canarito-jobs may invoke it) | nodejs22.x, arm64 | `handler.handler` | `relay.zip` |
| `canarito-listener` | provided.al2023, x86_64 | `bootstrap` | `listener.zip`, from `client/lambda-zip.sh` with the commit checked out (it prints the shas) |

The stack has one schedule, every minute, and its only target is `canarito-jobs`. The target must send exactly this
event:

    Input: '{"job":"tick"}'

- **Without `Input`** AWS sends an event of its own, and `canarito-jobs` ends every minute with
  `ValueError: unknown event` and its Errors alarm. On 2026-12-13 that stopped the tick for 6 minutes.
- **The canary has no schedule.** Every 3 hours the tick invokes `canarito-jobs` itself with `{"job":"canary"}`.
- **A tick that AWS sends twice is almost always harmless.** A second listener run for the same set finds the lease
  taken and ends. A job that does not run every minute (the daily wake, the canary and the rest) writes its `JOB` row
  before it runs, and only if the row still holds what the tick read, so of two ticks at the same moment one runs it
  and the other skips it. Two canaries would log in with one identity and Google would drop one. The jobs of every
  minute can still run twice; at worst an admin notice comes twice.

`canarito-push` is the relay's code with no URL. `canarito-jobs` has `PUSH_FUNCTION=canarito-push` and sends every
earthquake alert and daily wake to it by a direct invoke. That event skips the server key, so the relay code only
takes it on a function whose env has `DIRECT_INVOKE=1`: canarito-push and nothing else. canarito-relay must not
have it, whatever its invoke permissions say. No alarm watches canarito-push, so when an invoke stays throttled or
crashing for an alert's 3 minutes, canarito-jobs ends with an error (its Errors alarm) after the admin notice.
The flood breakers close only public doors:

| Breaker in ALARM | Stops | Keeps working |
|---|---|---|
| `mimbre-canarito-flood-relay` (canarito-relay at 0) | phones getting a handle (new joins, a new APNs token), canarito-server's test push, outside servers | earthquake alerts and wakes (canarito-push) |
| `mimbre-canarito-flood-server` (canarito-server at 0) | every app call: join, position, status, test, leave | the listener, alerts and wakes (canarito-jobs) |

While either is in ALARM, `/v1/status` reads "alerts may not arrive" and the admin link says which URL is closed.

The stack sets `MAX_DEVICES=5000` on canarito-server and canarito-jobs (the code's default is 50,000), so the
requests stay inside the free tier. Phone 5,001 gets `503 full` from `/v1/register` (docs/app-contract.md) and
can still pair with a server of its own. Raising the cap is a change to Mimbre's stack, not to this code.

Profile `canarito-deploy` cannot read the stack. The two function URLs are its outputs `ServerUrl` and `RelayUrl`:
ask Mimbre for them. They are written `$SERVER_URL` and `$RELAY_URL` below, with no trailing slash.

## 1. Build (brain, this PC)

    python3 deploy/build.py <commit>

It reads the files from the commit itself, not the working tree, and writes `build/deploy/server.zip` and
`build/deploy/relay.zip` (git-ignored). One line per zip: sha256 in hex, then `CodeSha256` in base64 (the form
Lambda shows), size, path, and `smoke: ok`. The same commit always gives the same bytes: run it twice if in
doubt, and compare the hex with the sha256 written on the landing note. A smoke that is not `ok` stops the
deploy: the handler did not import with the network off and no AWS SDK, which is what a cold start does first.

The listener's zip comes from the Rust side, with the same commit checked out and no change in `client/`. It is a
cargo release build, so it runs under a heavy slot:

    python3 ~/Documents/agent-suite/tools/team/slots.py request heavy canarito-brain --minutes 15 \
        --run "client/lambda-zip.sh"
    client/lambda-zip.sh          # writes build/deploy/listener.zip, prints its sha256 and CodeSha256
    python3 ~/Documents/agent-suite/tools/team/slots.py free heavy canarito-brain

## 2. Order and upload (brain, profile canarito-deploy)

The first deploy goes in this order. Mimbre runs the two stack deploys; the brain uploads; the owner sets the
secrets.

1. **Stack deploy 1 (Mimbre).** `RelayServerId` empty and `ScheduleEnabled=false`: the stack's condition
   `TickOn` keeps the minute tick off, so no listener starts and no job runs before the server has its relay id.
2. **relay.zip to canarito-relay and canarito-push (brain).** The relay first: 3b needs it, and a server that
   sends alert keys needs a relay that knows them (docs/app-contract.md 4b).
3. **3a, 3b, 3c (owner).** The `server_id` from 3b goes to Mimbre.
4. **server.zip to canarito-server and canarito-jobs, listener.zip to canarito-listener (brain).** Before the
   tick is on, so its first run already has this code and nothing fails on placeholder code.
5. **Stack deploy 2 (Mimbre).** `RelayServerId` set to that id (the functions' `RELAY_SERVER_ID`),
   `ForwarderKeyHash` set to the hash from section 8, and `ScheduleEnabled=true`. The new environment starts fresh containers. If this deploy also changes a
   function's code in the template, upload step 4 again right after it and check that it took.
6. **Section 4, the checks.**

A later deploy of new code is only steps 2 and 4, the relay first.

    export AWS_PROFILE=canarito-deploy AWS_REGION=us-east-1

    for function in canarito-relay canarito-push; do
      aws lambda update-function-code --function-name "$function" \
        --zip-file fileb://build/deploy/relay.zip --query CodeSha256 --output text
    done

    for function in canarito-server canarito-jobs; do
      aws lambda update-function-code --function-name "$function" \
        --zip-file fileb://build/deploy/server.zip --query CodeSha256 --output text
    done
    aws lambda update-function-code --function-name canarito-listener \
      --zip-file fileb://build/deploy/listener.zip --query CodeSha256 --output text

Each answer must equal the `CodeSha256` that build.py or lambda-zip.sh printed for that zip. Then read it back
once the update is done (`Successful`; `InProgress` means ask again in a few seconds):

    for function in canarito-relay canarito-push canarito-server canarito-jobs canarito-listener; do
      aws lambda get-function --function-name "$function" \
        --query 'Configuration.[FunctionName,LastUpdateStatus,CodeSha256]' --output text
    done

Roll back: build the previous landed commit and repeat this section. A secret changed in section 3 reaches
the functions at their next cold start; uploading the same zip again forces one.

## 3. The three secrets (owner, own terminal)

Use the owner's own profile on Mimbre's account (written `$OWNER` below): `canarito-deploy` cannot write
secrets. The commands need `aws`, `jq` and `openssl`. Values are piped from a file or a command into AWS, never
typed into a chat and never echoed, except the two noted as not secret.

### 3a. `canarito/apns` (Secrets Manager): the APNs key, for the relay

One JSON object with these fields (relay/handler.js reads them):

| Field | Format |
|---|---|
| `p8` | the whole `AuthKey_XXXXXXXXXX.p8` file, PEM text with its BEGIN and END lines |
| `keyId` | the key's 10-character id from the Apple portal |
| `teamId` | the 10-character Apple team id |
| `topic` | the app's bundle id: `app.canarito` |
| `master` | 64 lowercase hex characters, random, generated once (below) and never printed |
| `bulk` | optional, a list of server ids with the bulk limits (3c) |

If the stack already made the secret (`aws secretsmanager describe-secret --secret-id canarito/apns --profile
$OWNER` answers), use `put-secret-value`; if not, `create-secret --name canarito/apns` with the same input:

    jq -n --rawfile p8 /path/AuthKey_XXXXXXXXXX.p8 \
       --arg keyId XXXXXXXXXX --arg teamId YYYYYYYYYY --arg topic app.canarito \
       --arg master "$(openssl rand -hex 32)" \
       '{p8:$p8,keyId:$keyId,teamId:$teamId,topic:$topic,master:$master,bulk:[]}' \
     | aws secretsmanager put-secret-value --secret-id canarito/apns \
         --secret-string file:///dev/stdin --profile $OWNER --region us-east-1

`master` signs every server key and seals every push handle. A new one undoes every pairing, so it is set once
here and never rotated with the key (relay/deploy/RUNBOOK.md, "Rotate the key", changes only `p8` and `keyId`).

### 3b. The shared server's id and key at the relay

After 3a and the relay's code are in, the relay hands out a server id and key (docs/app-contract.md 5,
`POST /v1/servers`).

    answer=$(curl -sf -X POST "$RELAY_URL/v1/servers" -H 'Content-Type: application/json' -d '{}')
    echo "$answer" | jq -j .server_key \
     | aws ssm put-parameter --name /canarito/relay-server-key --type SecureString --overwrite \
         --value file:///dev/stdin --profile $OWNER --region us-east-1
    echo "$answer" | jq -r .server_id   # not secret: 32 hex characters
    unset answer

- `/canarito/relay-server-key`: 64 lowercase hex characters, no newline (`jq -j`).
- The `server_id` goes to Mimbre for the stack parameter `RelayServerId` (stack deploy 2, step 5 in section 2), and
  into the relay's bulk list (the shared server sends up to 1,000 handles per push):

      aws secretsmanager get-secret-value --secret-id canarito/apns --query SecretString --output text \
          --profile $OWNER --region us-east-1 \
       | jq --arg sid SERVER_ID '.bulk = ((.bulk // []) + [$sid] | unique)' \
       | aws secretsmanager put-secret-value --secret-id canarito/apns \
           --secret-string file:///dev/stdin --profile $OWNER --region us-east-1

  The relay reads the secret again within 5 minutes.

### 3c. `/canarito/admin-link` (SSM SecureString): where every failure goes

An ntfy topic URL. It must start with `https://`: the server refuses to start with anything else, and the
tick hands the same link to each listener run. The topic name is the only protection, so make it unguessable.
The link is shown once so the owner can subscribe to it in the ntfy app:

    link="https://ntfy.sh/canarito-admin-$(openssl rand -hex 16)"
    echo "Subscribe to: $link"   # the owner's own screen only
    printf %s "$link" | aws ssm put-parameter --name /canarito/admin-link --type SecureString --overwrite \
        --value file:///dev/stdin --profile $OWNER --region us-east-1
    unset link

## 4. Deploy-day checks

1. **Logs (brain).** `aws logs tail /aws/lambda/canarito-jobs --since 15m`: a `START`/`REPORT` pair every
   minute is the tick, and every 10 minutes it writes a `wake` and a `pulse` line (section 7). `unknown event`
   means the schedule's `Input` is wrong or missing (see the top of this page). Its jobs' failures go to the
   admin link as "Servidor compartido: … falla". Until the first listener run logs in, the admin link says the
   alert channel is down, then that it is back.
2. **The server's routes (brain).** `curl -s -X POST
   "$SERVER_URL/v1/register" -d '{"handle":"deploy-check","lat":4.71,"lon":-74.07}'` gives a `device_key`;
   `curl -s "$SERVER_URL/v1/status" -H "Authorization: Bearer <key>"` gives the status; `curl -s -X DELETE
   "$SERVER_URL/v1/device" -H "Authorization: Bearer <key>"` removes it (204). If a wake comes before the
   DELETE, the relay answers `rejected` for the fake handle and the server forgets it by itself. Its cells
   (around 4.71, -74.07, Bogotá) stay in the listener's list for 7 days after the DELETE, as for any phone
   that left: harmless.
3. **The relay (brain).** `curl -s -X POST "$RELAY_URL/v1/push" -d '{}'` answers 401 (`bad_signature`).
4. **A test push (owner).** From an iPhone on the shared server, Settings, «Enviar aviso de prueba». Needs the app
   build that points at this server (cn-31v.9).
5. **Free Tier API field names (owner).** lambda_app.py reads `freeTierUsages[].service == "AWS Lambda"`,
   `usageType` containing `Request` or `GB-Second`, `forecastedUsageAmount` and `limit`. Compare with
   `aws freetier get-free-tier-usage --region us-east-1 --profile $OWNER`. A mismatch is loud, not silent: the
   admin link gets "the free-tier meter falla" once a day until it is fixed.
6. **The flood breaker (owner or Mimbre; canarito-deploy cannot).** AWS does not say whether a call to a URL
   whose function is set to 0 counts in `Throttles` or in `UrlRequestCount`. While canarito-relay is at 0, no
   phone can join and no test push goes out (alerts still go through canarito-push), so pick a quiet minute and
   keep it to one minute.
   - Read the stack's value first, to put back exactly that: `aws lambda get-function-concurrency
     --function-name canarito-relay`.
   - Close it: `aws lambda put-function-concurrency --function-name canarito-relay
     --reserved-concurrent-executions 0`, then call `$RELAY_URL` a few times.
   - Put it back: the same command with the value read. If the read printed nothing there was no reservation,
     and `aws lambda delete-function-concurrency --function-name canarito-relay` restores that.
   - Read both metrics for that minute: `aws cloudwatch get-metric-statistics --namespace AWS/Lambda
     --metric-name Throttles` and `--metric-name UrlRequestCount`, dimension `FunctionName=canarito-relay`,
     period 60.

   If neither counted, the breaker cannot reopen by itself; tell Mimbre.

## 5. relay/deploy/ is now for people who run their own relay

The Canarito relay runs in Mimbre's stack. In relay/deploy/, `template.yaml` and these parts of RUNBOOK.md are
only for someone hosting a relay of their own, and do not apply here: "First deploy" steps 2 to 5 (the stack,
`MaxConcurrency`, the upload, the budget by tag, the check), "Known limits", "Roll back", the bulk server's
`MaxConcurrency` and `Timeout` advice, and "Budget off switch". Here, Mimbre's stack fixes concurrency, timeout,
alarms and budgets, and section 2 above is the upload. Still true for both: the secret's format (its step 1,
and 3a above), "Rotate the key" and the `bulk` list command.

## 6. The AWS actions each function's code calls

Checked against the code at the commit of this runbook, so a stack's roles can be compared with it. CloudWatch
Logs writes come on top, as for any Lambda, and `kms:Decrypt` if the SSM parameters or the secret use a customer
key (none with the default `aws/ssm` and `aws/secretsmanager` keys). Table `canarito-server`, index `by_pos`.

| Function | Actions | Where |
|---|---|---|
| canarito-server | `dynamodb:GetItem`, `PutItem`, `UpdateItem`, `DeleteItem`, `Query` on the table; `ssm:GetParameter` on `/canarito/admin-link` and `/canarito/relay-server-key` | aws_store.py `DynamoTable`; lambda_app.py `Aws.parameter`, `from_environment` |
| canarito-jobs | the same, plus `dynamodb:Query` and `dynamodb:Scan` on `by_pos`; the stream read on the table (`DescribeStream`, `GetRecords`, `GetShardIterator`, `ListStreams`); `lambda:InvokeFunction` on canarito-listener, canarito-jobs itself (the canary) and canarito-push; `freetier:GetFreeTierUsage` | aws_store.py `by_pos`, `all_devices`; lambda_app.py `Aws.invoke_async`, `Aws.invoke`, `Aws.free_tier` |
| canarito-listener | `dynamodb:PutItem`, `DeleteItem`, `Query` on the table | client/src/dynamo.rs |
| canarito-relay, canarito-push | `secretsmanager:GetSecretValue` on `canarito/apns` | relay/handler.js |

canarito-server reads no index: the fan-out and the wakes, which read `by_pos`, run only in canarito-jobs.

## 7. The daily file: does Canarito work for people?

`deploy/daily.py` writes one file per UTC day, `~/.canarito/daily/<day>.json`: numbers and fixed codes only, each
number beside the previous file's. It reads the `metric` lines the functions log and the Lambda metrics of the
Canarito functions. It needs the `aws` CLI and the read-only profile `canarito-watch`, never `canarito-deploy`.

    python3 deploy/daily.py          # every day, after 00:05 UTC: writes yesterday's file
    python3 deploy/daily.py check    # is yesterday's file there, and what does it say?

| Who | When | What |
|---|---|---|
| the watching agent | every day after 00:05 UTC | writes the file, reads it, reports what is in `look_at` |
| the brain | at the start of each session | `check`. It does not depend on the agent, so an agent that stopped is seen |

- **Nothing new is said, never assumed.** A quiet day's file has `"nothing_new": true` and the program prints
  `nothing_new <day>`. `no_file <day>` means nobody looked that day; the next file names the missing days too.
- **A day not read is not a quiet day.** A source that fails has `null` numbers and `not_read:<source>:<code>` in
  `look_at`.
- **The logs last 7 days.** A missing day can be written with `--day YYYY-MM-DD` until then, oldest first.

| Question | Numbers | `look_at` codes |
|---|---|---|
| Did every alert go out, and how fast? | listener `alerts_heard`; jobs `alerts_judged`, `alert_phones_due`, `_sent`, `_dead`, `_not_reached`, `alert_slowest_push_s` (from our receipt), `alert_slowest_from_origin_s` | `alert_not_judged`, `alert_phones_not_reached`, `alert_push_slow` |
| Does the channel answer, and do the phones? | jobs `canary.*`, `phones`, `wakes_sent`; server `wakes_answered`; people `wake_answer_pct` | `canary_failed`, `canary_proved_nothing`, `fewer_phones_answer`, `fewer_phones` |
| Does Apple refuse us? | jobs `push_refused.<code>`, one per try. `_dead` is a phone whose token ended: normal | `push_refused.<code>`. `apns_403_*` stops every phone |
| Is there room to run? | lambda `<function>.Throttles`, `.concurrency_left`, `.Errors` | `throttles:<function>`, `errors:<function>`, `never_ran:<function>` |
| Do the listener's runs live their whole life? | listener `youngest_end_s` (about 1,755 to 1,785 is whole), `runs_short`, `runs_lost`, `runs_failed` | `listener_runs_*` |
| Who should have arrived and did not? | relay `shared_handles`; server `join.<code>.build_<n>`; people `handles_without_a_join_try`, `days_without_a_join` | `join.<code>.build_<n>`, `handle.apns_unavailable.*`, `handles_without_a_join_try`, `no_new_phone_for_days` |
| Is a known problem still open? | jobs `problem.<code>`: how many of the day's 10-minute pulses it was open | `problem.<code>`, `no_pulse` |

What it cannot see: a phone that never reaches the relay or the server leaves no line anywhere. The only trace is
`days_without_a_join` going up. `wakes_answered` is a status read in the 20 minutes after a phone's wake, so it is
good for comparing one day with the next and is not an exact count. The build number comes from the User-Agent iOS
writes by itself; `join.ok.build_none` in `look_at` means that reading it stopped working.

### The profile's rights

Role `canarito-watch`, in Mimbre's stack. The same AWS user may assume it and `canarito-deploy`, so it is the profile
that keeps the watching agent from uploading code, not its identity; a user of its own would be the stronger wall.
All the role can do:

| Action | On |
|---|---|
| `logs:FilterLogEvents` | the log groups of canarito-listener, canarito-server, canarito-jobs and canarito-relay |
| `cloudwatch:GetMetricStatistics` | `*`, us-east-1 only. AWS has [no resource or condition key](https://docs.aws.amazon.com/service-authorization/latest/reference/list_amazoncloudwatch.html) to narrow it to one function, so it could read other functions' numbers; the program asks for Canarito's six only |

### Alarms

No new alarm. What someone must act on the same day already reaches the admin link or the owner's email: the canary,
the channel, a relay that does not deliver and a closed URL by notice; a silent tick or listener, a failed fan-out
and a flood by alarm. Everything else waits for the daily file.

### Cost

- **Alarms and custom metrics: 0 new.** An alarm is $0.10 a month per metric it reads, a custom metric $0.30
  ([pricing](https://aws.amazon.com/cloudwatch/pricing/)).
- **Metrics:** 24 `GetMetricStatistics` calls a day, about 720 a month. They count in the free million
  ([billing](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/cloudwatch_billing.html)); past it, $0.01
  per 1,000, so under one cent.
- **Logs Insights: 0 queries a day.** It is charged by the data it scans. `FilterLogEvents` is not in AWS's list of
  charged log operations (same billing page), though no page says in words that it is free.
- **Log lines:** at 5,000 phones about 5,000 short lines a day, near 10 MB a month, of the 5 GB free ones that are
  shared with Mimbre. Past those it is $0.50 per GB, under one cent.

## 8. The app's two addresses: api.canarito.app and relay.canarito.app

Every installed copy of the app carries these two names (`SharedServer.swift`), so they never change. A Cloudflare
Worker, `forwarder/`, passes each call on to the function URLs `ServerUrl` and `RelayUrl`. The names say what they
are and not who hosts them, and they are apart from the site's, so a site deploy cannot break the app.

The Worker sends the phone's IP to the server next to a key (`FORWARDER_KEY`). The server needs it: it allows 10 joins
an hour per address, and without it every phone in the world would share Cloudflare's. The stack holds only the key's
sha256, `ForwarderKeyHash`, the server's `FORWARDER_KEY_HASH`. Earthquake alerts and wakes do not pass here: they go
from AWS to Apple.

Only paths under `/v1/` are passed on: every route of the server and the relay, and every call any app version makes,
is there (`forwarder/test.mjs` reads them from the code). The Worker answers anything else itself with
`{"error":"not_found"}` 404, as the server would, so web scanners (`/.env`, `/.git/config`, `/robots.txt`) do not use
up the server's calls. Scanners that call the function URLs directly do not pass here.

### Check without deploying

    node forwarder/test.mjs
    cd forwarder && npx wrangler deploy --dry-run

### Going live (each time only with the owner's yes)

What changes at Cloudflare, all of it:

| Change | How |
|---|---|
| A new Worker `canarito-forwarder`, with no `workers.dev` address and its logs off | `wrangler deploy` |
| Its three secrets: `SERVER_ORIGIN`, `RELAY_ORIGIN`, `FORWARDER_KEY` | the same command |
| DNS records and certificates for `api.canarito.app` and `relay.canarito.app` | [made by Cloudflare](https://developers.cloudflare.com/workers/configuration/routing/custom-domains/) from the `routes` in `wrangler.jsonc`. It fails if one of the names already has a CNAME |
| Bot Fight Mode off for the zone, if it is on | dashboard, Security. It [may challenge an app's calls and takes no exceptions](https://developers.cloudflare.com/bots/get-started/bot-fight-mode/) |
| Browser Integrity Check off for the two names | dashboard, Rules, a Configuration Rule for both hostnames |

The site's Worker, `canarito-landing`, is not touched.

1. From the folder `forwarder/`, in one terminal, with the two stack outputs in `$SERVER_URL` and `$RELAY_URL`
   (`https://`, no path):

       key=$(openssl rand -hex 32)
       jq -n --arg server "$SERVER_URL" --arg relay "$RELAY_URL" --arg key "$key" \
          '{SERVER_ORIGIN: $server, RELAY_ORIGIN: $relay, FORWARDER_KEY: $key}' \
        | npx wrangler deploy --secrets-file /dev/stdin
       printf %s "$key" | sha256sum | cut -c1-64     # ForwarderKeyHash. Not secret
       unset key

2. The hash goes to Mimbre for the stack parameter `ForwarderKeyHash`. Until that deploy the names work, but all
   phones together get 10 joins an hour per Cloudflare address: do it before anybody installs the app.
3. Check:

       curl -s -w ' %{http_code}\n' https://api.canarito.app/v1/status                           # {"error":"bad_key"} 401
       curl -s -w ' %{http_code}\n' -X POST https://relay.canarito.app/v1/push -d '{}'           # {"error":"bad_signature"} 401
       curl -s -w ' %{http_code}\n' https://api.canarito.app/.env                                 # {"error":"not_found"} 404

   The last one is answered by the Worker: `aws logs tail /aws/lambda/canarito-server --since 5m` shows no
   `GET /.env` line for it. An HTML page instead of JSON is Cloudflare answering, not us: look at the two dashboard
   settings above. Then, once
   the stack has the hash, 11 joins as in section 4 check 2 (through `https://api.canarito.app`) give ten 200 and one
   429 from one computer, and a twelfth from another network gives 200. Remove each with its `DELETE`.
4. On the day of the store build, fill in `policyStart` in
   `ios/CanaritoCore/Sources/CanaritoCore/SharedServer.swift` as that comment says. It is the only place: the privacy
   page takes its day from there. Then `python3 site/build.py`, with no `--draft`, must end with 0, and the site goes
   live the same day. While it is empty, that command writes nothing and a Release build of the app does not compile.

### New Worker code, once it is live (each time only with the owner's yes)

From `forwarder/`:

    node test.mjs && npx wrangler deploy

A code deploy leaves the three secrets as they are. Then the three checks of step 3 above. To go back, deploy the
previous commit's `worker.mjs` the same way.

### Moving to a new server

The phones' keys live in the old server's table: the new one needs the same rows, or every phone has to join again.
Then, from `forwarder/`, with no app release and no code change:

    printf %s "$NEW_SERVER_URL" | npx wrangler secret put SERVER_ORIGIN     # live at once
    printf %s "$NEW_RELAY_URL" | npx wrangler secret put RELAY_ORIGIN

The relay also needs the same `master` (3a), or every handle stops opening. A secret cannot be read back, so write down
in the landing note which address was set. To go back, put the old one again. A new server needs the key's hash too. A
new key: `wrangler secret put FORWARDER_KEY`, then its hash to the stack; between the two, the join limit is the
shared one.

### Limits

- **100,000 calls a day** on Cloudflare's free plan, for the [whole account](https://developers.cloudflare.com/workers/platform/limits/),
  until midnight UTC. 5,000 phones use about 25,000 (150 calls a month each, estimated). Past it, Cloudflare answers with its
  own error page: nobody joins, positions stay where they were and the app says it cannot reach the server. Alerts
  still go out, to the last position. A flood can use the day up from outside, and the stack's breaker does not help
  there. Workers Paid is [$5 a month with 10 million calls](https://developers.cloudflare.com/workers/platform/pricing/).
- The relay name carries the pushes of people's own servers too. They count in the same 100,000.
- The function URLs still answer directly. Nothing depends on them being unknown, but they are not written down in
  this repo.

## 9. When canarito-jobs needs more memory

It has 128 MB (`MemorySize`, in Mimbre's stack). On 2026-12-13, with no phones, its REPORT lines said 100 to 104 MB.
A Lambda that goes over is killed: its Errors alarm rings, and an alert it was sending waits for the stream's retry.

**Raise it to 256 MB before the app is public, or as soon as a day's highest value reaches 115 MB.** Read it once a
day while phones are joining:

    aws logs tail /aws/lambda/canarito-jobs --since 1d --filter-pattern REPORT \
      | grep -o 'Max Memory Used: [0-9]* MB' | sort -k4 -n | tail -1

What holds it, measured on 2026-12-14 on a PC: the zip of 93a2726, Python 3.13, boto3 1.44.23 and a local stand-in
for AWS. These are differences, to add to the 100 to 104 MB:

| What | Memory |
|---|---|
| boto3 and its clients (Lambda, SSM, DynamoDB) | about 31 to 35 MB, already in the 100 to 104 |
| Python, our code and what it imports | about 23 to 27 MB, already in the 100 to 104 |
| 5,000 phones, few cells | +15 to 21 MB |
| 500 cells listened to, no phones | +23 MB |
| 1,000 cells, no phones | +47 MB |
| 2,500 cells, no phones | +97 MB |
| 5,000 phones and 2,500 cells | +109 MB |

The same code took 60 MB on the PC. The other 40 MB or so are probably Lambda's own runtime; that was not measured.

- **Cells weigh more than phones.** The canary reads every listener login of the last 48 hours, each with its cells.
  Phones in one city share their cells. 50 phones spread over all of Colombia need about 490: up to 127 MB of the 128.
- **It grows late.** New cells take 48 hours to fill those logins, so the value keeps rising for two days after a
  busy day. The 115 MB leave room for that, but not for a launch.
- **256 MB hold the full 5,000 phones with 2,500 cells** (about 213 MB).
- **Cost:** 128 MB more are 5,400 GB-seconds a month for each second a tick lasts, and up to 1,800 for the canary. The
  free 400,000 are shared with the listener (about 357,700) and the rest of the account: check with Mimbre.

## 10. The demo server for App Review: demo.canarito.app

**Not up by default: it goes up only if Apple asks for a server to test, and comes down after.**

With it Apple's reviewer can try "Use my own server" without having one. `demo/` is a Cloudflare Worker that answers like a
user's own server in demo mode (docs/app-contract.md, 2d). It is a stand-in, not `canarito.py serve`: it stores nothing
and sends test alerts only. It is a Worker and not a server on somebody's computer so that it answers at any hour of a
review that can take days.

Check without deploying:

    node demo/test.mjs
    cd demo && npx wrangler deploy --dry-run

Going live, each time only with the owner's yes. From the repo's folder:

| Step | What changes outside this computer | Undo |
|---|---|---|
| 1. `python3 demo/prepare.py ~/.canarito-demo` | One `POST /v1/servers` at relay.canarito.app, which answers with an id and a key and keeps nothing | Delete the folder |
| 2. `cd demo && npx wrangler deploy --secrets-file /dev/stdin < ~/.canarito-demo/worker-secrets.json` | A new Worker `canarito-demo` with its three secrets, and the DNS record and certificate of demo.canarito.app | `npx wrangler delete canarito-demo`, see below |
| 3. The checks below | Nothing | |
| 4. The QR and the link go to Apple in the answer to its question (ios/appstore/review-notes.md, last section) | Apple has the link | Taking the Worker down ends it |

Step 1 writes the link (`demo-link.txt`), its QR (`demo-qr.png`) and the secrets, readable by this user only, and prints
file names, never the link. Run again, it keeps the same link.

Checks:

    curl -s -w ' %{http_code}\n' https://demo.canarito.app/v1/status                  # {"error":"bad_key"} 401
    curl -s -w ' %{http_code}\n' -X POST https://demo.canarito.app/v1/pair \
         -d '{"secret":"00","handle":"x"}'                                            # {"error":"bad_secret"} 403

An HTML page or `error code: 1010` is Cloudflare answering, not the Worker: section 8 has the two dashboard settings. The
certificate of a new name can take some minutes. Only a phone proves the whole way, so pair one with the link and send a
test alert: "sent" in the app means the relay and Apple took it.

Taking it down, after Apple has answered: `npx wrangler delete canarito-demo`, then look that demo.canarito.app no longer
answers. Every phone paired with it reads that its server cannot be reached. Cloudflare
[keeps the name's certificate](https://developers.cloudflare.com/workers/configuration/routing/custom-domains/#certificates)
until somebody deletes it in the dashboard (SSL/TLS, Edge Certificates); left there, it does nothing. A new link: take it
down, delete `~/.canarito-demo`, start again.

Its calls count in the account's 100,000 a day (section 8, Limits).

## 11. The witness: proving that Google's channel works

Each listener run starts one more login, `witness`, once the phones' logins are in. It listens to 50 areas
(`client/src/witness_cells.txt`): 40 cities, for crisis alerts and quakes, and 10 places with many quakes. Whatever arrives
there writes the row `PROVEN`, at most once an hour, and nothing else: no phone gets its alerts, and its failures warn no
phone. `/v1/status` shows the last proof in `last_7_days.proven`. After 5 days with none, the admin link says the channel is
not proven.

**That notice means "not proven", not "broken".** By two years of USGS quakes, 25 of 725 windows of 5 days had no quake that
could alert in these areas, and Google does not alert for every one that could. Before you look for a fault, check that
`witness: logged in` appears once per run, and compare with the test listener as below. A push there and none here is a sign
of a fault. Silence in both is not.

**Switch it off, with no new build.** One row does it. It counts from the next listener run, 30 minutes at most:

    aws dynamodb put-item --table-name canarito-server --region us-east-1 --profile $OWNER \
      --item '{"pk":{"S":"SETTING"},"sk":{"S":"witness-off"}}'

The next run's first log line then says `0 witness cells`. To switch it on again, delete the row:

    aws dynamodb delete-item --table-name canarito-server --region us-east-1 --profile $OWNER \
      --key '{"pk":{"S":"SETTING"},"sk":{"S":"witness-off"}}'

Faster, if Google starts refusing the phones' logins too: upload the previous `listener.zip` (section 2). A run already
going keeps its code and its witness until it ends.

**The first live run is the first test of 50 areas in one login from an AWS address.** Watch it for an hour:

    aws logs tail /aws/lambda/canarito-listener --since 1h --follow --region us-east-1 --profile $OWNER \
      | grep -E 'witness|login_refused|identity_failed'

- `witness: logged in` once per run: fine.
- `witness: login_refused`, or `witness: disconnected` within a minute of its login: it stops by itself until the next run,
  which tries once more. It asks for a new identity at most once a day per set. The same in every run: switch it off.
- `login_refused` on an `id` login, which is a phone's: switch the witness off at once.

Then compare with the test listener on the owner's PC, which listens to the same cells and to many more, on its
five `wide` logins. A push there for one of the witness's cells should appear here as a `witness:` line within about a
minute. One there and not here is the first sign of a deaf server.
