"use strict";
// node --test relay/   (Node 22, no dependencies). The fake APNs is a local HTTP/2 server.
const test = require("node:test");
const assert = require("node:assert");
const crypto = require("node:crypto");
const http2 = require("node:http2");
const { createRelay } = require("./handler");

const MASTER = "ab".repeat(32);
const { privateKey } = crypto.generateKeyPairSync("ec", { namedCurve: "P-256" });
const SECRETS = {
  master: MASTER, keyId: "KEY1234567", teamId: "TEAM123456", topic: "app.example.canarito",
  p8: privateKey.export({ type: "pkcs8", format: "pem" }),
};
const NOW = 1_791_650_000_000;
const TOKEN = "cd".repeat(32);

async function setup(apnsAnswer = () => ({ status: 200 }), { maxConcurrentStreams, allowDirect = false } = {}) {
  const received = [];
  const metrics = [];
  const secrets = { ...SECRETS };
  const server = http2.createServer(maxConcurrentStreams ? { settings: { maxConcurrentStreams } } : {});
  server.on("stream", (stream, headers) => {
    const chunks = [];
    stream.on("data", (chunk) => chunks.push(chunk));
    stream.on("end", () => {
      received.push({ headers, body: JSON.parse(Buffer.concat(chunks).toString()) });
      const answer = apnsAnswer(headers[":path"]);
      stream.respond({ ":status": answer.status });
      stream.end(answer.reason ? JSON.stringify({ reason: answer.reason }) : "");
    });
  });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  const origin = `http://127.0.0.1:${server.address().port}`;
  let clock = NOW;
  const relay = createRelay({
    readSecret: async () => secrets, origins: { production: origin, sandbox: origin }, now: () => clock, allowDirect,
    metric: (fields) => metrics.push(fields),
  });
  const call = (path, body, headers = {}) => relay({
    rawPath: path, requestContext: { http: { method: "POST" } }, headers,
    body: typeof body === "string" ? body : JSON.stringify(body),
  }).then((res) => ({ ...res, json: JSON.parse(res.body) }));
  const register = async () => (await call("/v1/servers", {})).json;
  const handleFor = async (serverId, token = TOKEN) =>
    (await call("/v1/handles", { server_id: serverId, apns_token: token, environment: "production" })).json.handle;
  const signedPush = (server, body, { timestamp = String(NOW / 1000), tamper = false } = {}) => {
    const raw = JSON.stringify(body);
    const signature = crypto.createHmac("sha256", Buffer.from(server.server_key, "hex")).update(`${timestamp}\n${raw}`).digest("hex");
    return call("/v1/push", raw, {
      "X-Canarito-Server": server.server_id, "X-Canarito-Timestamp": timestamp,
      "X-Canarito-Signature": tamper ? "0".repeat(64) : signature,
    });
  };
  // A direct invoke (canarito-push): the event is the push body plus server_id, with no HTTP envelope.
  const direct = (event) => relay(event).then((res) => ({ ...res, json: JSON.parse(res.body) }));
  return { call, direct, register, handleFor, signedPush, received, metrics, secrets, setClock: (ms) => { clock = ms; }, close: () => server.close() };
}

const ALERT = { id: "evt1", receptor: "sebastian", lang: "es", title: "Alerta de sismo",
  body: "Sismo M5.4 cerca de tu zona. Protégete ahora.", sent_at: NOW / 1000 };

test("a paired phone gets the alert with the contract payload and a signed JWT", async () => {
  const world = await setup();
  const server = await world.register();
  const handle = await world.handleFor(server.server_id);
  const res = await world.signedPush(server, { handles: [handle], alert: ALERT });
  assert.strictEqual(res.statusCode, 200);
  assert.deepStrictEqual(res.json.results, [{ status: "sent" }]);
  const [sent] = world.received;
  assert.strictEqual(sent.headers[":path"], `/3/device/${TOKEN}`);
  assert.strictEqual(sent.headers["apns-topic"], SECRETS.topic);
  assert.strictEqual(sent.headers["apns-expiration"], String(NOW / 1000 + 180));
  assert.strictEqual(sent.headers["apns-push-type"], "alert");
  assert.strictEqual(sent.headers["apns-priority"], "10");
  assert.strictEqual(sent.body.aps.alert.title, "Alerta de sismo");
  assert.strictEqual(sent.body.aps["interruption-level"], "time-sensitive");
  assert.strictEqual(sent.body.aps["content-available"], 1, "the open app must get the alert with notifications off");
  assert.strictEqual(sent.body.canarito.id, "evt1");
  const [head, claims, signature] = sent.headers.authorization.replace("bearer ", "").split(".");
  assert.deepStrictEqual(JSON.parse(Buffer.from(head, "base64url")), { alg: "ES256", kid: "KEY1234567" });
  assert.strictEqual(JSON.parse(Buffer.from(claims, "base64url")).iss, "TEAM123456");
  const ok = crypto.verify("sha256", Buffer.from(`${head}.${claims}`), { key: privateKey, dsaEncoding: "ieee-p1363" }, Buffer.from(signature, "base64url"));
  assert.ok(ok);
  world.close();
});

const LOCALIZED = { id: "q1:take_action", receptor: "canarito", sent_at: NOW / 1000, magnitude: 6.1,
  title_loc_key: "ALERT_TITLE", loc_key: "ALERT_TAKE_ACTION_M", loc_args: ["6.1"] };

test("a localized alert reaches APNs as keys the phone fills in, with no language and no text", async (t) => {
  const world = await setup();
  t.after(() => world.close());
  const server = await world.register();
  const handle = await world.handleFor(server.server_id);
  const res = await world.signedPush(server, { handles: [handle], alert: LOCALIZED });
  assert.deepStrictEqual(res.json.results, [{ status: "sent" }]);
  const [sent] = world.received;
  assert.deepStrictEqual(sent.body.aps.alert, { "title-loc-key": "ALERT_TITLE", "loc-key": "ALERT_TAKE_ACTION_M", "loc-args": ["6.1"] });
  assert.deepStrictEqual(sent.body.canarito, { v: 1, id: "q1:take_action", receptor: "canarito", sent_at: NOW / 1000, magnitude: 6.1 });
  assert.strictEqual(sent.body.aps.sound, "canarito-alert.caf");
  const { loc_args: _, ...noArgs } = LOCALIZED;
  assert.strictEqual((await world.signedPush(server, { handles: [handle], alert: noArgs })).statusCode, 200);
  assert.deepStrictEqual(world.received[1].body.aps.alert["loc-args"], []);
});

test("a localized alert must be keys only: free text, both shapes or big arguments are refused", async (t) => {
  const world = await setup();
  t.after(() => world.close());
  const server = await world.register();
  const handle = await world.handleFor(server.server_id);
  const refused = [
    { ...LOCALIZED, title: "Alerta", body: "x", lang: "es" }, // both shapes
    { ...LOCALIZED, lang: "es" },
    { ...LOCALIZED, loc_key: "Sismo cerca, protégete" }, // text where a key goes
    { ...LOCALIZED, loc_key: "alert_take_action" },
    { ...LOCALIZED, title_loc_key: undefined },
    { ...LOCALIZED, loc_args: ["1", "2", "3", "4", "5", "6"] },
    { ...LOCALIZED, loc_args: ["x".repeat(41)] },
    { ...LOCALIZED, loc_args: [6.1] },
    { ...LOCALIZED, loc_args: "6.1" },
    { ...ALERT, title: "" }, // the text shape still needs all three
  ];
  for (const alert of refused) {
    assert.strictEqual((await world.signedPush(server, { handles: [handle], alert })).json.error, "bad_request", JSON.stringify(alert));
  }
  assert.strictEqual(world.received.length, 0);
});

test("a wake push has no text and no sound, goes as a background push, and dead phones are reported gone", async (t) => {
  const world = await setup((path) => (path.endsWith("ee".repeat(32)) ? { status: 410, reason: "Unregistered" } : { status: 200 }));
  t.after(() => world.close());
  const server = await world.register();
  const handles = [await world.handleFor(server.server_id), await world.handleFor(server.server_id, "ee".repeat(32))];
  const res = await world.signedPush(server, { handles, wake: true });
  assert.deepStrictEqual(res.json.results, [{ status: "sent" }, { status: "gone" }]);
  const [sent] = world.received;
  assert.deepStrictEqual(sent.body, { aps: { "content-available": 1 }, canarito: { v: 1, wake: true } });
  assert.strictEqual(sent.headers["apns-push-type"], "background");
  assert.strictEqual(sent.headers["apns-priority"], "5");
  assert.strictEqual(sent.headers["apns-expiration"], String(NOW / 1000 + 12 * 3600));
  const refused = [{ wake: true, alert: ALERT }, { wake: true, critical: true }, { wake: false }, { wake: "yes" }];
  for (const extra of refused) {
    assert.strictEqual((await world.signedPush(server, { handles, ...extra })).json.error, "bad_request", JSON.stringify(extra));
  }
  assert.strictEqual(world.received.length, 2);
});

test("optional alert facts reach the app, junk does not", async () => {
  const world = await setup();
  const server = await world.register();
  const handle = await world.handleFor(server.server_id);
  await world.signedPush(server, { handles: [handle], alert: { ...ALERT, magnitude: 5.4, late: true, test: true, occurred_at: "x", evil: 1 } });
  assert.deepStrictEqual(world.received[0].body.canarito, { v: 1, id: "evt1", receptor: "sebastian", lang: "es",
    sent_at: NOW / 1000, magnitude: 5.4, late: true, test: true });
  world.close();
});

test("critical alerts only when the server asks", async () => {
  const world = await setup();
  const server = await world.register();
  const handle = await world.handleFor(server.server_id);
  await world.signedPush(server, { handles: [handle], alert: ALERT, critical: true });
  assert.strictEqual(world.received[0].body.aps["interruption-level"], "critical");
  world.close();
});

test("real alerts, drills and tests all use the Canarito sound, the payload says which", async () => {
  const world = await setup();
  const server = await world.register();
  const handle = await world.handleFor(server.server_id);
  for (const [extra, critical] of [[{}, false], [{ drill: true }, false], [{ test: true }, false], [{}, true], [{ test: true }, true]]) {
    await world.signedPush(server, { handles: [handle], alert: { ...ALERT, ...extra }, critical });
  }
  const sounds = world.received.map(({ body }) => body.aps.sound);
  assert.deepStrictEqual(sounds, ["canarito-alert.caf", "canarito-alert.caf", "canarito-alert.caf",
    { critical: 1, name: "canarito-alert.caf", volume: 1.0 }, { critical: 1, name: "canarito-alert.caf", volume: 1.0 }]);
  const flags = world.received.map(({ body }) => [body.canarito.test, body.canarito.drill]);
  assert.deepStrictEqual(flags, [[undefined, undefined], [undefined, true], [true, undefined], [undefined, undefined], [true, undefined]]);
  world.close();
});

test("a handle paired to another server is rejected and nothing reaches APNs", async () => {
  const world = await setup();
  const mine = await world.register();
  const other = await world.register();
  const theirHandle = await world.handleFor(other.server_id);
  const res = await world.signedPush(mine, { handles: [theirHandle, "garbage"], alert: ALERT });
  assert.deepStrictEqual(res.json.results, [{ status: "rejected" }, { status: "rejected" }]);
  assert.strictEqual(world.received.length, 0);
  world.close();
});

test("bad signature, stale clock and unknown server are refused", async () => {
  const world = await setup();
  const server = await world.register();
  const handle = await world.handleFor(server.server_id);
  const body = { handles: [handle], alert: ALERT };
  assert.strictEqual((await world.signedPush(server, body, { tamper: true })).json.error, "bad_signature");
  assert.strictEqual((await world.signedPush(server, body, { timestamp: String(NOW / 1000 - 120) })).json.error, "bad_timestamp");
  const forged = { server_id: "f".repeat(32), server_key: "0".repeat(64) };
  assert.strictEqual((await world.signedPush(forged, body)).statusCode, 401);
  assert.strictEqual(world.received.length, 0);
  world.close();
});

test("31st push in a minute gets 429, next minute works", async () => {
  const world = await setup();
  const server = await world.register();
  const handle = await world.handleFor(server.server_id);
  const body = { handles: [handle], alert: ALERT };
  for (let i = 0; i < 30; i++) assert.strictEqual((await world.signedPush(server, body)).statusCode, 200);
  const limited = await world.signedPush(server, body);
  assert.strictEqual(limited.statusCode, 429);
  assert.ok(Number(limited.headers["retry-after"]) > 0);
  world.setClock(NOW + 61_000);
  assert.strictEqual((await world.signedPush(server, body, { timestamp: String(NOW / 1000 + 61) })).statusCode, 200);
  world.close();
});

test("dead tokens are reported gone, other APNs errors failed", async () => {
  const world = await setup((path) => path.endsWith("11".repeat(32)) ? { status: 410, reason: "Unregistered" }
    : path.endsWith("22".repeat(32)) ? { status: 503 } : { status: 200 });
  const server = await world.register();
  const handles = [await world.handleFor(server.server_id, "11".repeat(32)),
    await world.handleFor(server.server_id, "22".repeat(32)), await world.handleFor(server.server_id)];
  const res = await world.signedPush(server, { handles, alert: ALERT });
  assert.deepStrictEqual(res.json.results, [{ status: "gone" }, { status: "failed", reason: "apns_503" }, { status: "sent" }]);
  world.close();
});

test("APNs unreachable is failed, not a silent 200 sent", async () => {
  const world = await setup();
  const server = await world.register();
  const handle = await world.handleFor(server.server_id);
  world.close();
  const res = await world.signedPush(server, { handles: [handle], alert: ALERT });
  assert.deepStrictEqual(res.json.results, [{ status: "failed", reason: "apns_unreachable" }]);
});

test("an alert older than 3 minutes is not sent late", async () => {
  const world = await setup();
  const server = await world.register();
  const handle = await world.handleFor(server.server_id);
  const res = await world.signedPush(server, { handles: [handle], alert: { ...ALERT, sent_at: NOW / 1000 - 200 } });
  assert.deepStrictEqual(res.json.results, [{ status: "failed", reason: "expired" }]);
  assert.strictEqual(world.received.length, 0);
  world.close();
});

test("bad shapes and big bodies", async () => {
  const world = await setup();
  const server = await world.register();
  assert.strictEqual((await world.call("/v1/handles", { server_id: server.server_id, apns_token: "xyz", environment: "production" })).json.error, "bad_request");
  assert.strictEqual((await world.signedPush(server, { handles: [], alert: ALERT })).json.error, "bad_request");
  // An unsigned push may be as big as a bulk one until its signature is checked, never bigger.
  assert.strictEqual((await world.call("/v1/push", "x".repeat(40000))).json.error, "bad_signature");
  assert.strictEqual((await world.call("/v1/push", "x".repeat(513 * 1024))).statusCode, 413);
  assert.strictEqual((await world.call("/v1/handles", "x".repeat(40000))).statusCode, 413);
  world.close();
});

test("100 handles in one push fit", async () => {
  const world = await setup();
  const server = await world.register();
  const handles = [];
  for (let i = 0; i < 100; i++) handles.push(await world.handleFor(server.server_id, i.toString(16).padStart(2, "0").repeat(32)));
  const res = await world.signedPush(server, { handles, alert: ALERT });
  assert.strictEqual(res.statusCode, 200);
  assert.strictEqual(res.json.results.length, 100);
  world.close();
});

const tokenFor = (i) => i.toString(16).padStart(64, "0");
const handlesFor = async (world, serverId, count) =>
  Promise.all(Array.from({ length: count }, (_, i) => world.handleFor(serverId, tokenFor(i))));

test("a server not in the bulk list keeps 100 handles, 32 KB and 30 a minute", async (t) => {
  const world = await setup();
  t.after(() => world.close());
  const server = await world.register();
  world.secrets.bulk = ["0".repeat(32)];
  const handles = await handlesFor(world, server.server_id, 101);
  assert.strictEqual((await world.signedPush(server, { handles, alert: ALERT })).json.error, "bad_request");
  assert.strictEqual((await world.signedPush(server, { handles: ["x".repeat(33 * 1024)], alert: ALERT })).statusCode, 413);
  const body = { handles: ["h"], alert: ALERT };
  // The 101-handle push counted, the 413 did not: the body limit is checked before the rate.
  for (let i = 0; i < 29; i++) assert.strictEqual((await world.signedPush(server, body)).statusCode, 200);
  assert.strictEqual((await world.signedPush(server, body)).statusCode, 429);
  assert.strictEqual(world.received.length, 0);
});

test("a bulk server sends 1000 handles in one push, even when APNs allows only 100 streams at a time", async (t) => {
  const world = await setup(undefined, { maxConcurrentStreams: 100 });
  t.after(() => world.close());
  const server = await world.register();
  world.secrets.bulk = [server.server_id];
  const handles = await handlesFor(world, server.server_id, 1000);
  const res = await world.signedPush(server, { handles, alert: ALERT });
  assert.strictEqual(res.statusCode, 200);
  assert.strictEqual(res.json.results.length, 1000);
  assert.ok(res.json.results.every((result) => result.status === "sent"));
  assert.deepStrictEqual(new Set(world.received.map((r) => r.headers[":path"])),
    new Set(Array.from({ length: 1000 }, (_, i) => `/3/device/${tokenFor(i)}`)));
  assert.strictEqual((await world.signedPush(server, { handles: [...handles, handles[0]], alert: ALERT })).json.error, "bad_request");
});

test("a bulk body over 512 KB is refused before anything is sent", async (t) => {
  const world = await setup();
  t.after(() => world.close());
  const server = await world.register();
  world.secrets.bulk = [server.server_id];
  const big = { handles: ["x".repeat(600 * 1024)], alert: ALERT };
  assert.strictEqual((await world.signedPush(server, big)).statusCode, 413);
  assert.strictEqual((await world.call("/v1/handles", "x".repeat(40000))).statusCode, 413);
  assert.strictEqual(world.received.length, 0);
});

test("a bulk server gets 1200 pushes a minute, then 429", async (t) => {
  const world = await setup();
  t.after(() => world.close());
  const server = await world.register();
  const other = await world.register();
  world.secrets.bulk = [server.server_id];
  const body = { handles: [await world.handleFor(server.server_id)], alert: ALERT };
  for (let i = 0; i < 1200; i++) assert.strictEqual((await world.signedPush(server, { ...body, handles: ["h"] })).statusCode, 200);
  assert.strictEqual((await world.signedPush(server, body)).statusCode, 429);
  const otherBody = { handles: ["h"], alert: ALERT };
  for (let i = 0; i < 30; i++) assert.strictEqual((await world.signedPush(other, otherBody)).statusCode, 200);
  assert.strictEqual((await world.signedPush(other, otherBody)).statusCode, 429);
});

test("a signed push with no phones is the health check: 400 when configured, 502 when not", async () => {
  const world = await setup();
  const server = await world.register();
  assert.strictEqual((await world.signedPush(server, { handles: [], alert: ALERT })).json.error, "bad_request");
  assert.strictEqual(world.received.length, 0);
  world.close();
  const relay = createRelay({ readSecret: async () => ({ master: MASTER }), now: () => NOW });
  const call = (path, body, headers) => relay({ rawPath: path, requestContext: { http: { method: "POST" } }, headers, body });
  const registered = JSON.parse((await call("/v1/servers", "{}", {})).body);
  const raw = JSON.stringify({ handles: [], alert: ALERT });
  const signature = crypto.createHmac("sha256", Buffer.from(registered.server_key, "hex")).update(`${NOW / 1000}\n${raw}`).digest("hex");
  const res = await call("/v1/push", raw, { "x-canarito-server": registered.server_id, "x-canarito-timestamp": String(NOW / 1000), "x-canarito-signature": signature });
  assert.strictEqual(res.statusCode, 502);
});

test("a secret without master fails loud with 502", async () => {
  const relay = createRelay({ readSecret: async () => ({ keyId: "x" }), now: () => NOW });
  const res = await relay({ rawPath: "/v1/servers", requestContext: { http: { method: "POST" } }, headers: {}, body: "" });
  assert.strictEqual(res.statusCode, 502);
});

test("a secret that is not JSON is never logged, not even a piece of it", async (t) => {
  const secret = "Zq8vXw3kPm7nRt2yLc5hJd9fGb4sAe6u";
  const logged = [];
  t.mock.method(console, "error", (...parts) => logged.push(parts.join(" ")));
  const relay = createRelay({ readSecret: async () => JSON.parse(secret), now: () => NOW, allowDirect: true });
  const http = await relay({ rawPath: "/v1/servers", requestContext: { http: { method: "POST" } }, headers: {}, body: "" });
  const direct = await relay({ server_id: "ab".repeat(16), handles: [], alert: {} });
  assert.strictEqual(http.statusCode, 502);
  assert.strictEqual(direct.statusCode, 502);
  assert.deepStrictEqual(logged, ["secret not usable: SyntaxError", "relay error: SyntaxError"]);
  for (let start = 0; start + 4 <= secret.length; start++) {
    assert.ok(!logged.join("\n").includes(secret.slice(start, start + 4)), "secret text in the log");
  }
});

test("a direct invoke pushes with no key, and handles stay bound to their server", async () => {
  const world = await setup(undefined, { allowDirect: true });
  const server = await world.register();
  const other = await world.register();
  const handle = await world.handleFor(server.server_id);
  const res = await world.direct({ server_id: server.server_id, handles: [handle], alert: LOCALIZED });
  assert.strictEqual(res.statusCode, 200);
  assert.deepStrictEqual(res.json.results, [{ status: "sent" }]);
  assert.strictEqual(world.received.length, 1);
  const wake = await world.direct({ server_id: server.server_id, handles: [handle], wake: true });
  assert.deepStrictEqual(wake.json.results, [{ status: "sent" }]);
  const elsewhere = await world.direct({ server_id: other.server_id, handles: [handle], alert: LOCALIZED });
  assert.deepStrictEqual(elsewhere.json.results, [{ status: "rejected" }]);
  assert.strictEqual((await world.direct({ server_id: "nope", handles: [handle], alert: LOCALIZED })).statusCode, 400);
  assert.strictEqual((await world.direct({ server_id: server.server_id, handles: [], alert: LOCALIZED })).statusCode, 400);
  assert.strictEqual(world.received.length, 2, "only the two good ones reached APNs");
  world.close();
});

test("an HTTP request whose body imitates the direct event still needs the server's key", async () => {
  const world = await setup();
  const server = await world.register();
  const handle = await world.handleFor(server.server_id);
  const imitation = { server_id: server.server_id, handles: [handle], alert: LOCALIZED };
  for (const path of ["/v1/push", "/", ""]) {
    const res = await world.call(path, imitation);
    assert.ok([400, 401].includes(res.statusCode), `${path}: ${res.statusCode}`);
  }
  assert.strictEqual((await world.call("/v1/push", imitation, { "X-Canarito-Server": server.server_id })).json.error, "bad_signature");
  assert.strictEqual(world.received.length, 0, "nothing reached APNs");
  world.close();
});

test("the direct event is refused unless DIRECT_INVOKE=1 (the public relay never takes it)", async () => {
  const world = await setup();
  const server = await world.register();
  const handle = await world.handleFor(server.server_id);
  const res = await world.direct({ server_id: server.server_id, handles: [handle], alert: LOCALIZED });
  assert.strictEqual(res.statusCode, 400);
  assert.strictEqual(world.received.length, 0, "nothing reached APNs");
  world.close();
  const { handler } = require("./handler");
  delete process.env.DIRECT_INVOKE;
  assert.strictEqual((await handler({ server_id: server.server_id, handles: [handle], alert: LOCALIZED })).statusCode, 400,
    "the exported handler, with no env, refuses before reading any secret");
});

test("a handle asked for is one metric line: its code and whose server, nothing of the phone", async () => {
  const relay = await setup();
  const shared = await relay.register();
  const other = await relay.register();
  relay.secrets.bulk = [shared.server_id];
  await relay.handleFor(shared.server_id);
  await relay.handleFor(other.server_id);
  assert.equal((await relay.call("/v1/handles", { server_id: shared.server_id, apns_token: "x", environment: "production" })).statusCode, 400);
  assert.equal((await relay.call("/v1/handles", "not json")).statusCode, 400);
  relay.close();
  assert.deepEqual(relay.metrics, [
    { kind: "handle", code: "ok", server: "shared" }, { kind: "handle", code: "ok", server: "other" },
    { kind: "handle", code: "bad_request", server: "shared" }, { kind: "handle", code: "bad_request", server: "other" },
  ]);
});

test("a handle refused because the secret cannot be read is counted too", async () => {
  const metrics = [];
  const relay = createRelay({ readSecret: async () => ({}), metric: (fields) => metrics.push(fields) });
  const answer = await relay({ rawPath: "/v1/handles", requestContext: { http: { method: "POST" } }, headers: {}, body: "{}" });
  assert.equal(answer.statusCode, 502);
  assert.deepEqual(metrics, [{ kind: "handle", code: "apns_unavailable", server: "unknown" }]);
});

test("the metric line on stdout is one whole JSON line", async () => {
  const written = [];
  const relay = createRelay({ readSecret: async () => ({ ...SECRETS }) });
  const write = process.stdout.write;
  process.stdout.write = (text) => written.push(text);
  try {
    await relay({ rawPath: "/v1/handles", requestContext: { http: { method: "POST" } }, headers: {}, body: "{}" });
  } finally {
    process.stdout.write = write;
  }
  assert.deepEqual(written, ['{"canarito":"metric","kind":"handle","code":"bad_request","server":"other"}\n']);
});
