// node forwarder/test.mjs   (Node 22, no dependencies). `fetch` is replaced: no test leaves the process.
import assert from "node:assert";
import { readFileSync } from "node:fs";
import { afterEach, mock, test } from "node:test";
import worker from "./worker.mjs";

const ENV = { SERVER_ORIGIN: "https://server.example.org", RELAY_ORIGIN: "https://relay.example.org", FORWARDER_KEY: "the-key" };

afterEach(() => mock.restoreAll());

/** Sends one request through the Worker. Returns the app's answer and what the origin was sent. */
async function through(url, init = {}, answer = () => Response.json({ ok: true }), env = ENV) {
  const sent = [];
  mock.method(globalThis, "fetch", async (target, options) => {
    sent.push({ url: String(target), ...options, headers: Object.fromEntries(options.headers) });
    return answer(options);
  });
  const response = await worker.fetch(new Request(url, init), env);
  return { response, sent };
}

test("method, path, query, body and the needed headers reach the server, the phone's address next to the key", async () => {
  const body = JSON.stringify({ handle: "h1", lat: 4.71, lon: -74.07 });
  const { response, sent: [call] } = await through("https://api.canarito.app/v1/register?x=1%2F2", {
    method: "POST", body,
    headers: { "content-type": "application/json", "user-agent": "Canarito/7 CFNetwork/3860.100.1 Darwin/25.0.0",
      authorization: "Bearer k", "cf-connecting-ip": "203.0.113.7", cookie: "c=1", "cf-ipcountry": "CO" },
  });
  assert.equal(call.url, "https://server.example.org/v1/register?x=1%2F2");
  assert.equal(call.method, "POST");
  assert.equal(Buffer.from(call.body).toString(), body);
  assert.deepEqual(call.headers, {
    authorization: "Bearer k", "content-type": "application/json", "user-agent": "Canarito/7 CFNetwork/3860.100.1 Darwin/25.0.0",
    "x-canarito-address": "203.0.113.7", "x-canarito-forwarder": "the-key",
  });
  assert.deepEqual([call.redirect, call.cache], ["manual", "no-store"]);
  assert.deepEqual([response.status, await response.json()], [200, { ok: true }]);
});

test("a caller cannot choose its own address or key", async () => {
  const { sent: [call] } = await through("https://api.canarito.app/v1/register", {
    method: "POST", body: "{}", headers: { "cf-connecting-ip": "203.0.113.7", "x-canarito-address": "198.51.100.9", "x-canarito-forwarder": "guess" },
  });
  assert.equal(call.headers["x-canarito-address"], "203.0.113.7");
  assert.equal(call.headers["x-canarito-forwarder"], "the-key");
});

test("the relay gets the signed bytes as they came and never the phone's address or the key", async () => {
  const raw = Buffer.from('{"handles": ["á"],  "wake":true}\n');
  const { sent: [call] } = await through("https://relay.canarito.app/v1/push", {
    method: "POST", body: raw,
    headers: { "x-canarito-server": "a1", "x-canarito-timestamp": "1", "x-canarito-signature": "ff", "cf-connecting-ip": "203.0.113.7" },
  });
  assert.equal(call.url, "https://relay.example.org/v1/push");
  assert.ok(Buffer.from(call.body).equals(raw));
  assert.deepEqual(call.headers, { "x-canarito-server": "a1", "x-canarito-timestamp": "1", "x-canarito-signature": "ff" });
});

test("every answer comes back with its own status and body", async () => {
  for (const [status, error] of [[400, "bad_request"], [401, "bad_key"], [404, "not_found"], [413, "too_large"], [429, "slow_down"], [503, "full"]]) {
    const { response } = await through("https://api.canarito.app/v1/register", { method: "POST", body: "{}" }, () => Response.json({ error }, { status }));
    assert.deepEqual([response.status, await response.json()], [status, { error }]);
    assert.equal(response.headers.get("content-type"), "application/json");
  }
  const limited = await through("https://relay.canarito.app/v1/push", { method: "POST", body: "{}" },
    () => Response.json({ error: "rate_limited" }, { status: 429, headers: { "retry-after": "12", "x-amzn-requestid": "r" } }));
  assert.equal(limited.response.headers.get("retry-after"), "12");
  assert.equal(limited.response.headers.get("x-amzn-requestid"), null);
});

test("a 204 stays a 204, and GET and DELETE carry no body", async () => {
  for (const method of ["GET", "DELETE", "PUT"]) {
    const { response, sent: [call] } = await through("https://api.canarito.app/v1/device", { method, ...(method === "PUT" ? { body: "{}" } : {}) },
      () => new Response(null, { status: 204 }));
    assert.deepEqual([response.status, await response.text(), call.method], [204, "", method]);
    assert.equal(call.body === undefined, method !== "PUT");
  }
});

test("a server that does not answer is a 502 or a 504 the app reads as try later", async () => {
  const unreachable = await through("https://api.canarito.app/v1/status", {}, () => { throw new TypeError("network"); });
  assert.deepEqual([unreachable.response.status, await unreachable.response.json()], [502, { error: "server_unreachable" }]);
  mock.restoreAll();
  const late = await through("https://api.canarito.app/v1/status", {}, ({ signal }) => {
    assert.ok(signal instanceof AbortSignal);
    throw new DOMException("late", "TimeoutError");
  });
  assert.deepEqual([late.response.status, await late.response.json()], [504, { error: "server_timeout" }]);
  mock.restoreAll();
  const unset = await through("https://api.canarito.app/v1/status", {}, undefined, {});
  assert.deepEqual([unset.response.status, unset.sent], [502, []]);
});

/** The quoted paths in a file of the repo: the routes it answers or the calls it makes. */
const pathsIn = (file) => [...readFileSync(new URL(`../${file}`, import.meta.url), "utf8").matchAll(/"(\/[A-Za-z0-9_.\/-]+)"/g)].map(([, path]) => path);

test("every route of the server and the relay, and every call of the app, gets through", async () => {
  const routes = new Set(["shared.py", "relay/handler.js", "ios/CanaritoCore/Sources/CanaritoAdapters/ServerClient.swift"].flatMap(pathsIn));
  for (const known of ["/v1/register", "/v1/push", "/v1/handles"]) assert.ok(routes.has(known), `${known} was not read`);
  for (const host of ["api.canarito.app", "relay.canarito.app"]) {
    for (const path of routes) {
      const { response, sent } = await through(`https://${host}${path}?x=1`, { method: "POST", body: "{}" });
      assert.equal(sent.length, 1, `${host}${path} did not reach its origin`);
      assert.equal(response.status, 200);
      mock.restoreAll();
    }
  }
});

test("a web scanner's path is answered here, with no call behind it", async () => {
  for (const path of ["/", "/.env", "/.git/config", "/robots.txt", "/js/app.js", "/wp-login.php", "/v1", "/v1/../.env", "/V1/status"]) {
    for (const host of ["api.canarito.app", "relay.canarito.app"]) {
      const { response, sent } = await through(`https://${host}${path}`);
      assert.deepEqual([response.status, await response.json(), sent], [404, { error: "not_found" }, []], `${host}${path}`);
      mock.restoreAll();
    }
  }
});

test("a host that is not one of the two names goes nowhere", async () => {
  const { response, sent } = await through("https://canarito-forwarder.example.workers.dev/v1/status");
  assert.deepEqual([response.status, sent], [404, []]);
});

test("nothing is logged, here or by Cloudflare", async () => {
  const written = [];
  for (const name of ["log", "info", "warn", "error", "debug"]) mock.method(console, name, (...words) => written.push(words));
  await through("https://api.canarito.app/v1/status", {}, () => { throw new Error("secret detail"); });
  assert.deepEqual(written, []);
  const config = JSON.parse(readFileSync(new URL("./wrangler.jsonc", import.meta.url), "utf8").replace(/^\s*\/\/.*$/gm, ""));
  assert.deepEqual(config.observability, { enabled: false, logs: { enabled: false, invocation_logs: false } });
  assert.deepEqual([config.workers_dev, config.preview_urls], [false, false]);
});
