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

## 1. Build (brain, this PC)

    python3 deploy/build.py <commit>

It reads the files from the commit itself, not the working tree, and writes `build/deploy/server.zip` and
`build/deploy/relay.zip` (git-ignored). One line per zip: sha256 in hex, then `CodeSha256` in base64 (the form
Lambda shows), size, path, and `smoke: ok`. The same commit always gives the same bytes: run it twice if in
doubt, and compare the hex with the sha256 written on the landing note. A smoke that is not `ok` stops the
deploy: the handler did not import with the network off and no AWS SDK, which is what a cold start does first.

## 2. Upload (brain, profile canarito-deploy)

    export AWS_PROFILE=canarito-deploy AWS_REGION=us-east-1

The relay first: a server that sends alert keys needs a relay that knows them (docs/app-contract.md 4b).

    for function in canarito-relay canarito-push; do
      aws lambda update-function-code --function-name "$function" \
        --zip-file fileb://build/deploy/relay.zip --query CodeSha256 --output text
    done
    for function in canarito-server canarito-jobs; do
      aws lambda update-function-code --function-name "$function" \
        --zip-file fileb://build/deploy/server.zip --query CodeSha256 --output text
    done

Each answer must equal the `CodeSha256` that build.py printed for that zip. Then read it back once the update
is done (`Successful`; `InProgress` means ask again in a few seconds):

    for function in canarito-relay canarito-push canarito-server canarito-jobs; do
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
`POST /v1/servers`). `RELAY_URL` is the relay's function URL with no trailing slash.

    answer=$(curl -sf -X POST "$RELAY_URL/v1/servers" -H 'Content-Type: application/json' -d '{}')
    echo "$answer" | jq -j .server_key \
     | aws ssm put-parameter --name /canarito/relay-server-key --type SecureString --overwrite \
         --value file:///dev/stdin --profile $OWNER --region us-east-1
    echo "$answer" | jq -r .server_id   # not secret: 32 hex characters
    unset answer

- `/canarito/relay-server-key`: 64 lowercase hex characters, no newline (`jq -j`).
- The `server_id` goes to Mimbre for the stack's `RELAY_SERVER_ID` parameter, with the relay URL as
  `RELAY_URL`, and into the relay's bulk list (the shared server sends up to 1,000 handles per push):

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
   minute is the tick. Its jobs print nothing; their failures go to the admin link as "Servidor compartido: …
   falla". Until the first listener run logs in, the admin link says the alert channel is down, then that it
   is back.
2. **The server's routes (brain).** With `SERVER_URL` the server's function URL: `curl -s -X POST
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
