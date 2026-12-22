// The two addresses compiled into every installed copy of the iPhone app. They never change; what they forward to can:
//     api.canarito.app    -> SERVER_ORIGIN, the shared server (shared.py, lambda_app.py)
//     relay.canarito.app  -> RELAY_ORIGIN, the push relay (relay/handler.js)
// Method, path, query and body go through untouched, and the same status and body come back. Nothing is written
// down: no log line, no storage, and wrangler.jsonc keeps Cloudflare's own Worker logs off.
// Going live and moving to a new server: deploy/RUNBOOK.md section 8.

const ORIGIN_OF_HOST = { "api.canarito.app": "SERVER_ORIGIN", "relay.canarito.app": "RELAY_ORIGIN" };

// Only what the server and the relay read. The app's build is in the User-Agent (deploy/daily.py counts it), and the
// relay checks its signature headers over the exact body bytes.
const REQUEST_HEADERS = ["authorization", "content-type", "user-agent",
  "x-canarito-server", "x-canarito-timestamp", "x-canarito-signature"];
const RESPONSE_HEADERS = ["content-type", "retry-after"];

// Under the app's own 15 s (ServerClient.swift), so the app gets an answer it can read instead of a timeout of its own.
const TIMEOUT_MS = 12_000;

// Every route of the server and the relay, and every call any app version makes, is under /v1/ (test.mjs reads them
// from their code). Anything else is a web scanner: answered here as the server would, so it never uses up the
// Lambda's concurrency while a phone is joining.
const ROUTES = "/v1/";

const fail = (status, error) => Response.json({ error }, { status, headers: { "cache-control": "no-store" } });

const picked = (headers, names) => new Headers(names.filter((name) => headers.has(name)).map((name) => [name, headers.get(name)]));

async function forward(request, env) {
  const url = new URL(request.url);
  const originName = ORIGIN_OF_HOST[url.hostname];
  if (!originName || !url.pathname.startsWith(ROUTES)) return fail(404, "not_found");

  const headers = picked(request.headers, REQUEST_HEADERS);
  if (originName === "SERVER_ORIGIN") {
    // The server allows 10 joins an hour from one address, and every call now reaches it from Cloudflare's. It believes
    // this address only next to the key, so nobody can invent one by calling the server directly.
    headers.set("x-canarito-address", request.headers.get("cf-connecting-ip") || "");
    headers.set("x-canarito-forwarder", env.FORWARDER_KEY || "");
  }
  try {
    const body = await request.arrayBuffer();
    const answer = await fetch(new URL(url.pathname + url.search, env[originName]), {
      method: request.method, headers, body: body.byteLength ? body : undefined,
      redirect: "manual", cache: "no-store", signal: AbortSignal.timeout(TIMEOUT_MS),
    });
    const text = await answer.arrayBuffer();
    const answerHeaders = picked(answer.headers, RESPONSE_HEADERS);
    answerHeaders.set("cache-control", "no-store");
    // A 204 may not carry a body, not even an empty one.
    return new Response(text.byteLength ? text : null, { status: answer.status, headers: answerHeaders });
  } catch (error) {
    return error.name === "TimeoutError" ? fail(504, "server_timeout") : fail(502, "server_unreachable");
  }
}

export default { fetch: forward };
