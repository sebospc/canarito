"use strict";
// Canarito push relay. Stateless: servers and pairings are proven by HMAC and AES-GCM keyed from
// one master secret, so nothing about a server, a phone or an alert is stored. docs/app-contract.md.
//
// Two ways in. A function URL request (it always has requestContext.http) is checked as the contract says:
// signed by the server's key. A direct invoke with no HTTP envelope, {server_id, handles, alert | wake},
// skips the key, so it is off unless the function's env has DIRECT_INVOKE=1. Only the shared server's
// private copy has it (canarito-push: no URL, only canarito-jobs may invoke it), so a flood that closes the
// public URL does not stop earthquake pushes. The public relay answers a direct event 400 whatever IAM
// allows. Handles are still bound to their server_id in both.
const crypto = require("node:crypto");
const apns = require("./apns");

// Every server gets the first; the sids in the secret's `bulk` list get the second (a shared server with many phones).
const LIMITS = {
  normal: { handles: 100, bodyBytes: 32 * 1024, perMinute: 30 }, // 100 handles of up to 300 chars, plus the alert
  bulk: { handles: 1000, bodyBytes: 512 * 1024, perMinute: 1200 },
};
const CLOCK_SKEW_S = 60;
const ALERT_TTL_S = 180;
// A wake that arrives hours late still moves the app's warning; one older than half a day is dropped.
const WAKE_TTL_S = 12 * 3600;
const SECRET_CACHE_MS = 5 * 60 * 1000;
const HEX_TOKEN = /^[0-9a-fA-F]{64,200}$/;
const HEX_ID = /^[0-9a-f]{32}$/;

const reply = (statusCode, body, headers = {}) => ({
  statusCode,
  headers: { "content-type": "application/json", ...headers },
  body: JSON.stringify(body),
});
const fail = (statusCode, error, headers) => reply(statusCode, { error }, headers);

const hmac = (keyBytes, text) => crypto.createHmac("sha256", keyBytes).update(text).digest();

function serverKey(master, serverId) {
  return hmac(Buffer.from(master, "hex"), `server:${serverId}`).toString("hex");
}

function seal(master, plain) {
  const iv = crypto.randomBytes(12);
  const cipher = crypto.createCipheriv("aes-256-gcm", hmac(Buffer.from(master, "hex"), "handle"), iv);
  const body = Buffer.concat([cipher.update(JSON.stringify(plain)), cipher.final()]);
  return Buffer.concat([iv, cipher.getAuthTag(), body]).toString("base64url");
}

// null for anything that is not a handle this relay sealed.
function open(master, handle) {
  try {
    const raw = Buffer.from(handle, "base64url");
    const decipher = crypto.createDecipheriv("aes-256-gcm", hmac(Buffer.from(master, "hex"), "handle"), raw.subarray(0, 12));
    decipher.setAuthTag(raw.subarray(12, 28));
    const plain = JSON.parse(Buffer.concat([decipher.update(raw.subarray(28)), decipher.final()]).toString());
    return plain && plain.t && plain.s && plain.e ? plain : null;
  } catch {
    return null;
  }
}

function safeEqualHex(a, b) {
  const left = Buffer.from(String(a), "utf8");
  const right = Buffer.from(String(b), "utf8");
  return left.length === right.length && crypto.timingSafeEqual(left, right);
}

// A key of the app's own strings, never free text: an unknown key is shown as is, so it must read as a key.
const LOC_KEY = /^[A-Z][A-Z0-9_]{0,63}$/;
const MAX_LOC_ARGS = 5;
const MAX_LOC_ARG_CHARS = 40;

const filled = (alert, keys) => keys.every((key) => typeof alert[key] === "string" && alert[key]);

// Two shapes: finished text in the server's language (title, body, lang), or keys the iPhone fills in
// from its own strings in the phone's language (title_loc_key, loc_key, loc_args). Never both.
function validAlert(alert) {
  if (!alert || typeof alert !== "object" || !filled(alert, ["id", "receptor"]) || !Number.isFinite(alert.sent_at)) return false;
  const localized = ["title_loc_key", "loc_key", "loc_args"].some((key) => key in alert);
  if (!localized) return filled(alert, ["lang", "title", "body"]);
  const args = alert.loc_args === undefined ? [] : alert.loc_args;
  return !["lang", "title", "body"].some((key) => key in alert)
    && LOC_KEY.test(alert.title_loc_key || "") && LOC_KEY.test(alert.loc_key || "")
    && Array.isArray(args) && args.length <= MAX_LOC_ARGS
    && args.every((arg) => typeof arg === "string" && arg.length <= MAX_LOC_ARG_CHARS);
}

// Fixed window per server id, in this container's memory. Concurrency cap bounds the total.
function rateLimiter(now) {
  const windows = new Map();
  return (serverId, perMinute) => {
    const nowMs = now();
    for (const [id, window] of windows) if (nowMs - window.start >= 60000) windows.delete(id);
    const window = windows.get(serverId) || { start: nowMs, count: 0 };
    window.count += 1;
    windows.set(serverId, window);
    return window.count > perMinute ? Math.ceil((60000 - (nowMs - window.start)) / 1000) : 0;
  };
}

const limitsFor = (secrets, serverId) => (Array.isArray(secrets.bulk) && secrets.bulk.includes(serverId) ? LIMITS.bulk : LIMITS.normal);

// One line for deploy/daily.py per handle asked for: the answer's fixed code, and whether it was for a server on the
// bulk list (the shared server) or another one. Never the token, the handle, the id or a header. Written straight to
// stdout: console.log would put a time and a request id before the JSON, and the log filter reads whole JSON lines.
const writeMetric = (fields) => process.stdout.write(`${JSON.stringify({ canarito: "metric", ...fields })}\n`);

function createRelay({ readSecret, origins = apns.ORIGINS, now = Date.now, allowDirect = false, metric = writeMetric }) {
  const jwt = apns.jwtCache();
  const overLimit = rateLimiter(now);
  let secret = null;
  let secretAt = 0;

  async function config() {
    if (!secret || now() - secretAt > SECRET_CACHE_MS) {
      secret = await readSecret();
      secretAt = now();
    }
    return secret;
  }

  function registerServer(master) {
    const serverId = crypto.randomBytes(16).toString("hex");
    return reply(200, { server_id: serverId, server_key: serverKey(master, serverId) });
  }

  function makeHandle(master, body) {
    if (!body || !HEX_ID.test(body.server_id || "") || !HEX_TOKEN.test(body.apns_token || "")
        || !["production", "sandbox"].includes(body.environment)) return fail(400, "bad_request");
    return reply(200, { handle: seal(master, { t: body.apns_token, s: body.server_id, e: body.environment }) });
  }

  async function push(secrets, event, rawBody) {
    const serverId = event.headers["x-canarito-server"] || "";
    const timestamp = event.headers["x-canarito-timestamp"] || "";
    if (!HEX_ID.test(serverId)) return fail(401, "bad_signature");
    const expected = hmac(Buffer.from(serverKey(secrets.master, serverId), "hex"), `${timestamp}\n${rawBody}`).toString("hex");
    if (!safeEqualHex(expected, event.headers["x-canarito-signature"] || "")) return fail(401, "bad_signature");
    if (!/^\d+$/.test(timestamp) || Math.abs(now() / 1000 - Number(timestamp)) > CLOCK_SKEW_S) return fail(401, "bad_timestamp");
    const limits = limitsFor(secrets, serverId);
    if (Buffer.byteLength(rawBody) > limits.bodyBytes) return fail(413, "too_large");
    const wait = overLimit(serverId, limits.perMinute);
    if (wait) return fail(429, "rate_limited", { "retry-after": String(wait) });

    let body;
    try { body = JSON.parse(rawBody); } catch { return fail(400, "bad_request"); }
    return send(secrets, serverId, limits, body);
  }

  // A direct invoke: the push body plus server_id, no envelope and no key (IAM already decided).
  async function direct(secrets, event) {
    const serverId = event.server_id || "";
    if (!HEX_ID.test(serverId)) return fail(400, "bad_request");
    const limits = limitsFor(secrets, serverId);
    const wait = overLimit(serverId, limits.perMinute);
    if (wait) return fail(429, "rate_limited", { "retry-after": String(wait) });
    const { handles, alert, critical, wake } = event;
    return send(secrets, serverId, limits, { handles, alert, critical, wake });
  }

  async function send(secrets, serverId, limits, body) {
    // Before the shape check, so a signed push with no phones doubles as a health check:
    // 400 means up and configured, 502 means the APNs settings are missing.
    if (!secrets.p8 || !secrets.keyId || !secrets.teamId || !secrets.topic) return fail(502, "apns_unavailable");
    const { handles, alert, critical = false, wake } = body || {};
    // Either an alert or a wake ({"wake": true}, no alert): never both, and a wake is never critical.
    const shapeOk = wake === undefined ? validAlert(alert) && typeof critical === "boolean"
      : wake === true && alert === undefined && critical === false;
    if (!Array.isArray(handles) || handles.length < 1 || handles.length > limits.handles
        || !handles.every((handle) => typeof handle === "string") || !shapeOk) {
      return fail(400, "bad_request");
    }

    const payload = wake ? apns.wakePayload() : apns.alertPayload(alert, critical);
    const expiration = wake ? Math.floor(now() / 1000) + WAKE_TTL_S : Math.floor(alert.sent_at) + ALERT_TTL_S;
    const opened = handles.map((handle) => open(secrets.master, handle));
    const sessions = {};
    const token = jwt(secrets, Math.floor(now() / 1000));
    try {
      const results = await Promise.all(opened.map(async (device) => {
        if (!device || device.s !== serverId) return { status: "rejected" };
        if (expiration * 1000 < now()) return { status: "failed", reason: "expired" };
        sessions[device.e] = sessions[device.e] || apns.openApns(origins[device.e], secrets.topic);
        return apns.outcome(await sessions[device.e].send({ token: device.t, jwt: token, payload, expiration, wake: wake === true }));
      }));
      return reply(200, { results });
    } finally {
      Object.values(sessions).forEach((session) => session.close());
    }
  }

  return async function handler(event) {
    try {
      if (!event || !event.requestContext) {
        if (!allowDirect) return fail(400, "bad_request");
        const secrets = await config();
        if (!secrets || !/^[0-9a-f]{64}$/.test(secrets.master || "")) throw new Error("no master");
        return await direct(secrets, event || {});
      }
      const method = event.requestContext.http.method;
      const path = event.rawPath;
      const headers = Object.fromEntries(Object.entries(event.headers || {}).map(([key, value]) => [key.toLowerCase(), value]));
      const rawBody = event.isBase64Encoded ? Buffer.from(event.body || "", "base64").toString() : event.body || "";
      // A push body is checked again against its server's own limit once the signature is proven.
      const bodyLimit = path === "/v1/push" ? LIMITS.bulk.bodyBytes : LIMITS.normal.bodyBytes;
      if (Buffer.byteLength(rawBody) > bodyLimit) return fail(413, "too_large");
      if (method !== "POST") return fail(400, "bad_request");

      let secrets;
      try {
        secrets = await config();
        if (!secrets || !/^[0-9a-f]{64}$/.test(secrets.master || "")) throw new Error("no master");
      } catch (error) {
        // Never the message: JSON.parse quotes part of the text it could not read, here the secret itself.
        console.error("secret not usable:", error.message === "no master" ? "no master" : error.name);
        if (path === "/v1/handles") metric({ kind: "handle", code: "apns_unavailable", server: "unknown" });
        return fail(502, "apns_unavailable");
      }
      const request = { headers, requestContext: event.requestContext };
      if (path === "/v1/servers") return registerServer(secrets.master);
      if (path === "/v1/handles") {
        let body = null;
        try { body = JSON.parse(rawBody); } catch { /* makeHandle refuses it */ }
        const answer = makeHandle(secrets.master, body);
        metric({ kind: "handle", code: answer.statusCode === 200 ? "ok" : "bad_request",
          server: limitsFor(secrets, body && body.server_id) === LIMITS.bulk ? "shared" : "other" });
        return answer;
      }
      if (path === "/v1/push") return await push(secrets, request, rawBody);
      return fail(400, "bad_request");
    } catch (error) {
      // Log the class only: an error message could carry a token or alert text.
      console.error("relay error:", error.name);
      return fail(502, "apns_unavailable");
    }
  };
}

let handler = null;
exports.handler = async (event) => {
  // The direct event on a function without DIRECT_INVOKE=1: refused before the SDK loads or a secret is read.
  if (!(event && event.requestContext) && process.env.DIRECT_INVOKE !== "1") return fail(400, "bad_request");
  if (!handler) {
    // The AWS SDK v3 ships inside the nodejs22.x runtime.
    const { SecretsManagerClient, GetSecretValueCommand } = require("@aws-sdk/client-secrets-manager");
    const client = new SecretsManagerClient({});
    handler = createRelay({
      allowDirect: process.env.DIRECT_INVOKE === "1",
      readSecret: async () => JSON.parse((await client.send(new GetSecretValueCommand({ SecretId: process.env.SECRET_ID }))).SecretString),
    });
  }
  return handler(event);
};
exports.createRelay = createRelay;
exports.serverKey = serverKey;
