// The demo server for App Review: a small stand-in that answers like a user's own server, so a reviewer can try "Use my
// own server" at any hour. It is not `canarito.py serve`: it has no receptor, never sends an earthquake alert and moves
// nothing. It answers what that server answers a phone paired with `--demo` (docs/app-contract.md, 2b to 4a and 2d).
//
// It stores nothing. A phone's device key is its own handle, already sealed by the relay, plus a signature only this
// Worker can make. Deleting the Worker ends every key at once. How to put it up and take it down: deploy/RUNBOOK.md 10.

const MAX_BODY = 2048;
const HANDLE = /^[\w-]{1,1000}$/; // base64url, as the relay seals it
// Under the app's own 15 s, so the app reads an answer instead of timing out.
const RELAY_TIMEOUT_MS = 12_000;
const TEST_ALERT = {
  receptor: "review", lang: "en", title: "Canarito", test: true,
  body: "Canarito test. If you see this, alerts reach your iPhone.",
};
const STATUS = { receptor: TEST_ALERT.receptor, covered: true, receptor_up: true, relay_ok: true, following: false };

const NO_STORE = { "cache-control": "no-store" };
const reply = (body) => Response.json(body, { headers: NO_STORE });
const done = () => new Response(null, { status: 204, headers: NO_STORE });
const fail = (status, error) => Response.json({ error }, { status, headers: NO_STORE });

const toHex = (buffer) => [...new Uint8Array(buffer)].map((byte) => byte.toString(16).padStart(2, "0")).join("");
const fromHex = (hex) => Uint8Array.from(hex.match(/../g) ?? [], (pair) => parseInt(pair, 16));
const bytes = (text) => new TextEncoder().encode(text);
const sha256 = async (text) => toHex(await crypto.subtle.digest("SHA-256", bytes(text)));
const relayKey = (env) => crypto.subtle.importKey("raw", fromHex(env.RELAY_SERVER_KEY), { name: "HMAC", hash: "SHA-256" }, false, ["sign", "verify"]);
const sign = async (env, text) => toHex(await crypto.subtle.sign("HMAC", await relayKey(env), bytes(text)));

// The relay's signatures start with a timestamp, so one can never pass for a device key or the other way round.
const signedPart = (handle) => bytes(`device:${handle}`);
const deviceKey = async (env, handle) =>
  `${handle}.${toHex(await crypto.subtle.sign("HMAC", await relayKey(env), signedPart(handle)))}`;

/** The handle inside a device key this Worker signed, or null. */
async function pairedHandle(request, env) {
  const [, handle, signature] = (request.headers.get("authorization") ?? "").match(/^Bearer ([\w-]{1,1000})\.([0-9a-f]{64})$/) ?? [];
  if (!handle) return null;
  const isOurs = await crypto.subtle.verify("HMAC", await relayKey(env), fromHex(signature), signedPart(handle));
  return isOurs ? handle : null;
}

/** The JSON object in the body, or the refusal to answer with. */
async function jsonBody(request) {
  if (Number(request.headers.get("content-length")) > MAX_BODY) return { refusal: fail(413, "too_large") };
  const text = await request.text();
  if (bytes(text).length > MAX_BODY) return { refusal: fail(413, "too_large") };
  try {
    const body = JSON.parse(text);
    if (body && typeof body === "object" && !Array.isArray(body)) return { body };
  } catch { /* refused below */ }
  return { refusal: fail(400, "bad_request") };
}

async function pair(request, env) {
  const { body, refusal } = await jsonBody(request);
  if (refusal) return refusal;
  const { secret, handle, name = "" } = body;
  if (typeof secret !== "string" || typeof handle !== "string" || typeof name !== "string" || !HANDLE.test(handle)) {
    return fail(400, "bad_request");
  }
  if (await sha256(secret) !== env.DEMO_SECRET_HASH) return fail(403, "bad_secret");
  return reply({
    device_id: `d_${(await sha256(handle)).slice(0, 8)}`, device_key: await deviceKey(env, handle),
    receptor: TEST_ALERT.receptor, language: TEST_ALERT.lang,
  });
}

async function updateDevice(request, handle) {
  const { body, refusal } = await jsonBody(request);
  if (refusal) return refusal;
  if (typeof body.handle !== "string" || !HANDLE.test(body.handle)) return fail(400, "bad_request");
  // The old handle is inside the key, so a new one needs a new key: bad_key makes the app ask to pair again instead of
  // saying all is well while tests go to a dead token. It only happens when iOS changes a phone's token mid-review.
  return body.handle === handle ? done() : fail(401, "bad_key");
}

const isCoordinate = (value, limit) => typeof value === "number" && Math.abs(value) <= limit;

async function ignorePosition(request) {
  const { body, refusal } = await jsonBody(request);
  if (refusal) return refusal;
  return isCoordinate(body.lat, 90) && isCoordinate(body.lon, 180) ? done() : fail(400, "bad_request");
}

async function sendTestAlert(handle, env) {
  const { success: isAllowed } = await env.TEST_LIMIT.limit({ key: handle });
  if (!isAllowed) return fail(429, "slow_down");
  const now = Math.floor(Date.now() / 1000);
  const alert = { ...TEST_ALERT, id: `test-${crypto.randomUUID().slice(0, 8)}`, sent_at: now };
  const body = JSON.stringify({ handles: [handle], alert, critical: false });
  try {
    const answer = await fetch(`${env.RELAY_ORIGIN}/v1/push`, {
      method: "POST", body, signal: AbortSignal.timeout(RELAY_TIMEOUT_MS),
      headers: {
        // Named, because Cloudflare refuses some unnamed or generic clients (403, error 1010).
        "user-agent": "canarito-demo",
        "content-type": "application/json", "x-canarito-server": env.RELAY_SERVER_ID,
        "x-canarito-timestamp": String(now), "x-canarito-signature": await sign(env, `${now}\n${body}`),
      },
    });
    const { results } = await answer.json();
    return answer.ok && results[0].status === "sent" ? done() : fail(502, "relay_failed");
  } catch {
    return fail(502, "relay_failed"); // the app shows it
  }
}

async function answer(request, env) {
  const route = `${request.method} ${new URL(request.url).pathname}`;
  if (route === "POST /v1/pair") return pair(request, env);

  const phoneRoutes = {
    "PUT /v1/device": (handle) => updateDevice(request, handle),
    "DELETE /v1/device": () => done(), // nothing is kept, so there is nothing to delete
    "GET /v1/status": () => reply(STATUS),
    "POST /v1/position": () => ignorePosition(request),
    "POST /v1/test": (handle) => sendTestAlert(handle, env),
  };
  if (!Object.hasOwn(phoneRoutes, route)) return fail(404, "not_found");
  const handle = await pairedHandle(request, env);
  return handle ? phoneRoutes[route](handle) : fail(401, "bad_key");
}

export default { fetch: answer };
