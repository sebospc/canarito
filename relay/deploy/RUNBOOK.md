# Relay deploy runbook

For a relay of your own. The Canarito relay itself runs in Mimbre's AWS stack: deploy/RUNBOOK.md is its
runbook, and its section 5 says which parts of this file still apply there (the secret's format, "Rotate the
key", the `bulk` list).

Nothing here runs without the owner's OK. Region: `us-east-1` (APNs is in the US, Budgets
and billing data live there, cheapest prices). Host latency from sa-east-1 does not matter:
one push is one call, ~150 ms.

Set once: `export AWS_REGION=us-east-1`. Use a profile that is not the live host's role.

## First deploy

1. Owner, on his Mac, with the .p8 on disk. The key goes from the file to AWS, never through a
   chat or a repo. Needs `jq`.

       jq -n --rawfile p8 /path/AuthKey_XXXXXXXXXX.p8 \
          --arg keyId XXXXXXXXXX --arg teamId YYYYYYYYYY --arg topic com.example.canarito \
          --arg master "$(openssl rand -hex 32)" \
          '{p8:$p8,keyId:$keyId,teamId:$teamId,topic:$topic,master:$master}' \
        | aws secretsmanager create-secret --name canarito/apns --secret-string file:///dev/stdin --tags Key=project,Value=canarito-relay

   (`canarito-server` must read these five fields from the secret JSON. `master` is 64 random hex chars, generated inline and never printed or saved.)

2. Stack, with the placeholder code:

       aws cloudformation deploy --stack-name canarito-relay \
         --template-file relay/deploy/template.yaml \
         --capabilities CAPABILITY_NAMED_IAM \
         --parameter-overrides MaxConcurrency=0

   `MaxConcurrency=0` means no reservation. Lambda keeps 100 unreserved executions in the account,
   so it can reserve at most the account limit minus 100. The default limit is 1,000, but new
   accounts may get a lower one that AWS raises with use, and the number is not published. Read
   it with `aws lambda get-account-settings` (`AccountLimit.ConcurrentExecutions`). Above 100,
   redeploy with `MaxConcurrency=5`; at 100 or less no function can reserve any, so ask for an
   increase (Service Quotas, Lambda, "Concurrent executions") and redeploy after.

3. Real code (`handler.js` and `node_modules` if any at the zip root, built from `relay/`):

       (cd relay && zip -qr ../relay.zip . -x 'deploy/*' 'test*') 
       aws lambda update-function-code --function-name canarito-relay --zip-file fileb://relay.zip
       aws cloudformation describe-stacks --stack-name canarito-relay \
         --query 'Stacks[0].Outputs[0].OutputValue' --output text

   Delete `relay.zip` after. Do not commit it.

4. Budget by tag (optional, makes Pergamon's Lambdas not count). Tags `project=canarito-relay` are on
   every resource in the stack and on the secret. Cost allocation tags only work after:
   a) the resources exist and have billed once (the tag key appears in Billing, up to 24 h);
   b) the account owner (management account) activates `project` in Billing > Cost allocation tags,
      up to 24 h more.
   Then: `aws cloudformation deploy ... --parameter-overrides BudgetFilter=tag`.
   Until then the budget uses the service filter, which counts every Lambda, Secrets Manager
   and CloudWatch cost in the account.

5. Check: call the URL with a bad server key, expect 401/403 and a line in
   `/aws/lambda/canarito-relay`. Then one real push to the owner's phone.

## Known limits

- The per-server rate limit lives in Lambda memory, so it is per container. With the cap of 5
  concurrent containers it is bounded, not exact. Accepted. A strict limit needs a table.

## Roll back

- Code: rebuild the zip from the previous git commit and repeat step 3.
- Infra: `git checkout <old> -- relay/deploy/template.yaml` and repeat step 2.
- Stop everything now: `aws lambda put-function-concurrency --function-name canarito-relay
  --reserved-concurrent-executions 0`. Back on: same command with 5.
- Remove: `aws cloudformation delete-stack --stack-name canarito-relay` (the secret is not in the
  stack, delete it by hand with `aws secretsmanager delete-secret --secret-id canarito/apns`).

## Rotate the key

New .p8 in the Apple portal (owner), then change only `p8` and `keyId` in the current secret. Every
other field stays as it is, `master` and `bulk` included: a put with a rebuilt JSON would drop them.

    aws secretsmanager get-secret-value --secret-id canarito/apns --query SecretString --output text \
     | jq --rawfile p8 /path/AuthKey_NEW.p8 --arg keyId NEWKEYID '.p8 = $p8 | .keyId = $keyId' \
     | aws secretsmanager put-secret-value --secret-id canarito/apns --secret-string file:///dev/stdin

## Bulk servers

A server whose `server_id` is in the secret's optional `bulk` list may send 1,000 handles and 512 KB
per push, 1,200 pushes a minute (every other server: 100 handles, 32 KB, 30 a minute). Meant for a
shared server with many phones; only the owner adds one. The relay reads the secret again within 5
minutes, no redeploy.

    aws secretsmanager get-secret-value --secret-id canarito/apns --query SecretString --output text \
     | jq --arg sid SERVER_ID '.bulk = ((.bulk // []) + [$sid] | unique)' \
     | aws secretsmanager put-secret-value --secret-id canarito/apns --secret-string file:///dev/stdin

A bulk server sends many pushes at once (30 for 30,000 phones), so `MaxConcurrency` must be at least
40 before it is used (an account limit of at least 140, see step 2), or pushes queue behind the cap and arrive late. Raise the function `Timeout`
(10 s in template.yaml) to 30 s at the same time: one send may wait 8 s, 1,000 sends queue behind
APNs' stream limit, and a Lambda killed at its timeout returns 5xx for the whole batch, so the server
retries phones that were already sent (the app drops the repeated `id`, but it is still a second
push). Before any bulk sid is added, run the load test against the APNs sandbox and record the time
to the last result of one 1,000-handle push; it must stay well under the timeout.

Never rotate `master` as part of this. A new `master` invalidates every pairing and handle, so
every phone has to pair again. Only do it if `master` leaked, and tell the server operators first.

The relay caches the secret in memory (TTL max 5 min, canarito-server's code). To apply it at once:
`aws lambda update-function-configuration --function-name canarito-relay --environment
"Variables={SECRET_ID=canarito/apns,ROTATED=$(date +%s)}"`. Send a test push, then revoke the old key
in the Apple portal.

## Budget off switch

At US$5 actual spend the budget attaches `canarito-relay-off` (deny `GetSecretValue`) to the
relay role. The relay answers 5xx, servers see it as down. Billing data lags up to ~12 h, so the
concurrency cap is the real brake and the budget the backstop. To turn on again: detach the policy

    aws iam detach-role-policy --role-name canarito-relay \
      --policy-arn arn:aws:iam::<account>:policy/canarito-relay-off
