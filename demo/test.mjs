// node demo/test.mjs   (Node 22, no dependencies). `fetch` is replaced by the relay's own code (relay/handler.js) with a
// local HTTP/2 server as Apple: no test leaves this computer.
import assert from "node:assert";
import crypto from "node:crypto";
import { readFileSync } from "node:fs";
import http2 from "node:http2";
import { after, afterEach, mock, test } from "node:test";
import relayCode from "../relay/handler.js";
import worker from "./worker.mjs";

const read = (path) => readFileSync(new URL(path, import.meta.url), "utf8");
const CONFIG = JSON.parse(read("./wrangler.jsonc").replace(/^\s*\/\/.*$/gm, ""));
const SECRET = "3f".repeat(16);

const pushes = [];
let appleAnswer = { status: 200 };
const apple = http2.createServer();
apple.on("stream", (stream) => {
  const chunks = [];
  stream.on("data", (chunk) => chunks.push(chunk));
  stream.on("end", () => {
    pushes.push(JSON.parse(Buffer.concat(chunks).toString()));
    stream.respond({ ":status": appleAnswer.status });
    stream.end(appleAnswer.reason ? JSON.stringify({ reason: appleAnswer.reason }) : "");
  });
});
await new Promise((resolve) => apple.listen(0, "127.0.0.1", resolve));
after(() => apple.close());

const origin = `http://127.0.0.1:${apple.address().port}`;
const { privateKey } = crypto.generateKeyPairSync("ec", { namedCurve: "P-256" });
const relay = relayCode.createRelay({
  origins: { production: origin, sandbox: origin }, metric: () => {},
  readSecret: async () => ({ master: "ab".repeat(32), keyId: "KEY1234567", teamId: "TEAM123456", topic: "app.canarito",
    p8: privateKey.export({ type: "pkcs8", format: "pem" }) }),
});
const atRelay = async (path, body, headers = {}) => {
  const answer = await relay({ rawPath: path, requestContext: { http: { method: "POST" } }, headers, body });
  return new Response(answer.body, { status: answer.statusCode, headers: answer.headers });
};
const registration = await (await atRelay("/v1/servers", "")).json();
const newHandle = async (letter = "c") => (await (await atRelay("/v1/handles", JSON.stringify(
  { server_id: registration.server_id, apns_token: letter.repeat(64), environment: "production" }))).json()).handle;

/** A Worker environment whose limit allows one test per phone, until `forget()`. */
function environment() {
  const tested = new Set();
  return {
    RELAY_ORIGIN: CONFIG.vars.RELAY_ORIGIN, RELAY_SERVER_ID: registration.server_id, RELAY_SERVER_KEY: registration.server_key,
    DEMO_SECRET_HASH: crypto.createHash("sha256").update(SECRET).digest("hex"),
    TEST_LIMIT: { limit: async ({ key }) => ({ success: !tested.has(key) && Boolean(tested.add(key)) }) },
    forget: () => tested.clear(),
  };
}

const env = environment();
const call = async (method, path, { key, body } = {}) => {
  const response = await worker.fetch(new Request(`https://demo.canarito.app${path}`, {
    method, headers: key ? { authorization: `Bearer ${key}` } : {},
    body: body === undefined || typeof body === "string" ? body : JSON.stringify(body),
  }), env);
  const text = await response.text();
  return [response.status, text && JSON.parse(text)];
};
const pairPhone = async (handle) => (await call("POST", "/v1/pair", { body: { secret: SECRET, handle, name: "iPhone" } }))[1];

afterEach(() => { mock.restoreAll(); env.forget(); pushes.length = 0; appleAnswer = { status: 200 }; });

const throughTheRelay = () => mock.method(globalThis, "fetch", (url, { body, headers }) => {
  assert.equal(url, "https://relay.canarito.app/v1/push");
  assert.equal(headers["user-agent"], "canarito-demo"); // Cloudflare refuses some unnamed clients
  return atRelay("/v1/push", body, headers);
});

test("the demo code pairs any number of phones, with the answer of contract 2b", async () => {
  for (const letter of ["a", "b"]) {
    const paired = await pairPhone(await newHandle(letter));
    assert.match(paired.device_id, /^d_[0-9a-f]{8}$/);
    assert.deepEqual([paired.receptor, paired.language], ["review", "en"]);
    assert.equal((await call("GET", "/v1/status", { key: paired.device_key }))[0], 200);
  }
});

test("a wrong code, a wrong shape and a body over the limit are refused as the contract says", async () => {
  const handle = await newHandle();
  assert.deepEqual(await call("POST", "/v1/pair", { body: { secret: "00".repeat(16), handle } }), [403, { error: "bad_secret" }]);
  for (const body of ["", "[]", "null", "{", { secret: SECRET }, { secret: SECRET, handle: "" }, { secret: SECRET, handle: "a.b" },
    { secret: SECRET, handle, name: 7 }]) {
    assert.deepEqual(await call("POST", "/v1/pair", { body }), [400, { error: "bad_request" }], JSON.stringify(body));
  }
  assert.deepEqual(await call("POST", "/v1/pair", { body: { secret: SECRET, handle, name: "á".repeat(1500) } }), [413, { error: "too_large" }]);
});

test("status reads covered, position is taken and dropped, leaving answers 204", async () => {
  const { device_key: key } = await pairPhone(await newHandle());
  assert.deepEqual(await call("GET", "/v1/status", { key }),
    [200, { receptor: "review", covered: true, receptor_up: true, relay_ok: true, following: false }]);
  assert.deepEqual(await call("POST", "/v1/position", { key, body: { lat: 37.33, lon: -122.03 } }), [204, ""]);
  for (const body of [{ lat: 91, lon: 0 }, { lat: "1", lon: 0 }, { lat: 1 }]) {
    assert.deepEqual(await call("POST", "/v1/position", { key, body }), [400, { error: "bad_request" }]);
  }
  assert.deepEqual(await call("DELETE", "/v1/device", { key }), [204, ""]);
});

test("a test alert reaches the phone, marked as a test, and a second one in a row waits", async () => {
  const relayCalls = throughTheRelay();
  const { device_key: key } = await pairPhone(await newHandle());
  assert.deepEqual(await call("POST", "/v1/test", { key }), [204, ""]);
  assert.deepEqual(pushes[0].aps.alert, { title: "Canarito", body: "Canarito test. If you see this, alerts reach your iPhone." });
  assert.equal(pushes[0].aps.sound, "canarito-alert.caf");
  assert.deepEqual([pushes[0].canarito.test, pushes[0].canarito.receptor, pushes[0].canarito.lang], [true, "review", "en"]);
  assert.match(pushes[0].canarito.id, /^test-[0-9a-f]{8}$/);
  assert.deepEqual(await call("POST", "/v1/test", { key }), [429, { error: "slow_down" }]);
  assert.deepEqual([pushes.length, relayCalls.mock.callCount()], [1, 1]);
});

test("a test that did not reach the phone says so", async () => {
  const { device_key: key } = await pairPhone(await newHandle());
  const failures = {
    "Apple refuses the token": () => { appleAnswer = { status: 410, reason: "Unregistered" }; throughTheRelay(); },
    "the relay refuses the signature": () => mock.method(globalThis, "fetch", async () => Response.json({ error: "bad_signature" }, { status: 401 })),
    "the relay is down": () => mock.method(globalThis, "fetch", async () => { throw new TypeError("network"); }),
    "an HTML page answers": () => mock.method(globalThis, "fetch", async () => new Response("<html>")),
  };
  for (const [name, arrange] of Object.entries(failures)) {
    mock.restoreAll();
    env.forget();
    arrange();
    assert.deepEqual(await call("POST", "/v1/test", { key }), [502, { error: "relay_failed" }], name);
  }
});

test("only a key this Worker signed opens anything", async () => {
  const { device_key: key } = await pairPhone(await newHandle("a"));
  const [handle, signature] = key.split(".");
  const asRelaySignature = crypto.createHmac("sha256", Buffer.from(registration.server_key, "hex")).update(handle).digest("hex");
  const forged = [undefined, "x", handle, `${handle}.${"0".repeat(64)}`, `${await newHandle("b")}.${signature}`, `${handle}.${asRelaySignature}`];
  for (const [method, path] of [["GET", "/v1/status"], ["POST", "/v1/position"], ["POST", "/v1/test"], ["PUT", "/v1/device"], ["DELETE", "/v1/device"]]) {
    for (const wrong of forged) assert.deepEqual(await call(method, path, { key: wrong }), [401, { error: "bad_key" }], `${method} ${path} ${wrong}`);
  }
});

test("the same push handle is fine; a new one asks the phone to pair again", async () => {
  const handle = await newHandle();
  const { device_key: key } = await pairPhone(handle);
  assert.deepEqual(await call("PUT", "/v1/device", { key, body: { handle } }), [204, ""]);
  assert.deepEqual(await call("PUT", "/v1/device", { key, body: { handle: await newHandle("d") } }), [401, { error: "bad_key" }]);
  assert.deepEqual(await call("PUT", "/v1/device", { key, body: {} }), [400, { error: "bad_request" }]);
});

test("any other path or method is 404, the shared server's join included", async () => {
  for (const [method, path] of [["GET", "/"], ["POST", "/v1/register"], ["GET", "/v1/pair"], ["POST", "/v1/status"], ["GET", "/constructor"]]) {
    assert.deepEqual(await call(method, path), [404, { error: "not_found" }], `${method} ${path}`);
  }
});

test("the test text and its pace are the ones of a user's own server", () => {
  const server = read("../appserver.py");
  assert.ok(server.includes('"Canarito test. If you see this, alerts reach your iPhone."'));
  assert.equal(CONFIG.ratelimits[0].simple.period, Number(server.match(/^DEMO_TEST_EVERY_S = (\d+)$/m)[1]));
  assert.equal(CONFIG.ratelimits[0].simple.limit, 1);
});

test("nothing is logged, here or by Cloudflare, and no secret is in the config", async () => {
  const written = [];
  for (const name of ["log", "info", "warn", "error", "debug"]) mock.method(console, name, (...words) => written.push(words));
  mock.method(globalThis, "fetch", async () => { throw new Error("secret detail"); });
  const { device_key: key } = await pairPhone(await newHandle());
  await call("POST", "/v1/test", { key });
  assert.deepEqual(written, []);
  assert.deepEqual(CONFIG.observability, { enabled: false, logs: { enabled: false, invocation_logs: false } });
  assert.deepEqual([CONFIG.workers_dev, CONFIG.preview_urls], [false, false]);
  assert.deepEqual(Object.keys(CONFIG.vars), ["RELAY_ORIGIN"]);
  assert.deepEqual(CONFIG.routes, [{ pattern: "demo.canarito.app", custom_domain: true }]);
});
