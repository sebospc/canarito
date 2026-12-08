"use strict";
// APNs over HTTP/2 with a token (ES256) JWT. Only node:http2 and node:crypto.
const http2 = require("node:http2");
const crypto = require("node:crypto");

const ORIGINS = {
  production: "https://api.push.apple.com",
  sandbox: "https://api.sandbox.push.apple.com",
};
// Apple wants a token refreshed no sooner than 20 min and no later than 60.
const JWT_MAX_AGE_S = 40 * 60;
const REQUEST_TIMEOUT_MS = 8000;
// Reasons that mean the token itself is dead, not that APNs is having a bad day.
const DEAD_TOKEN_REASONS = new Set(["BadDeviceToken", "Unregistered", "DeviceTokenNotForTopic"]);

const b64url = (buffer) => Buffer.from(buffer).toString("base64url");

function makeJwt({ p8, keyId, teamId }, nowS) {
  const header = b64url(JSON.stringify({ alg: "ES256", kid: keyId }));
  const claims = b64url(JSON.stringify({ iss: teamId, iat: nowS }));
  const signature = crypto.sign("sha256", Buffer.from(`${header}.${claims}`), {
    key: p8,
    dsaEncoding: "ieee-p1363",
  });
  return `${header}.${claims}.${b64url(signature)}`;
}

function jwtCache() {
  let cached = null;
  return (credentials, nowS) => {
    if (!cached || nowS - cached.at > JWT_MAX_AGE_S || cached.keyId !== credentials.keyId) {
      cached = { at: nowS, keyId: credentials.keyId, jwt: makeJwt(credentials, nowS) };
    }
    return cached.jwt;
  };
}

// The sound the iOS app ships. A test push keeps the system sound: it must not sound like a quake.
const ALERT_SOUND = "canarito-alert.caf";

function alertPayload(alert, critical) {
  const sound = alert.test === true ? "default" : ALERT_SOUND;
  // content-available also hands the alert to the open app when notifications are off (guideline 4.5.4):
  // iOS drops the banner then, but still wakes the app, which shows the alert screen itself.
  const text = alert.loc_key
    ? { "title-loc-key": alert.title_loc_key, "loc-key": alert.loc_key, "loc-args": alert.loc_args || [] }
    : { title: alert.title, body: alert.body };
  const aps = { alert: text, sound, "interruption-level": "time-sensitive", "content-available": 1 };
  if (critical) {
    aps.sound = { critical: 1, name: sound, volume: 1.0 };
    aps["interruption-level"] = "critical";
  }
  const canarito = { v: 1, id: alert.id, receptor: alert.receptor, sent_at: alert.sent_at };
  if (alert.lang) canarito.lang = alert.lang; // a localized alert has none: the phone's language decides
  // Optional facts the app shows next to the text; passed on only when the server knew them.
  for (const key of ["magnitude", "occurred_at"]) if (Number.isFinite(alert[key])) canarito[key] = alert[key];
  for (const key of ["late", "test", "drill"]) if (alert[key] === true) canarito[key] = true;
  return { aps, canarito };
}

// One HTTP/2 connection for all the handles of one push request.
function openApns(origin, topic) {
  const session = http2.connect(origin);
  let sessionError = null;
  session.on("error", (error) => { sessionError = error; });

  // wake: a background push (content-available only), which APNs wants as type background, priority 5.
  function send({ token, jwt, payload, expiration, wake = false }) {
    return new Promise((resolve) => {
      if (sessionError) return resolve({ status: 0, reason: "unreachable" });
      const request = session.request({
        ":method": "POST",
        ":path": `/3/device/${token}`,
        authorization: `bearer ${jwt}`,
        "apns-topic": topic,
        "apns-push-type": wake ? "background" : "alert",
        "apns-priority": wake ? "5" : "10",
        "apns-expiration": String(expiration),
      });
      const chunks = [];
      let status = 0;
      request.setTimeout(REQUEST_TIMEOUT_MS, () => request.close(http2.constants.NGHTTP2_CANCEL));
      request.on("response", (headers) => { status = headers[":status"]; });
      request.on("data", (chunk) => chunks.push(chunk));
      request.on("error", () => resolve({ status: 0, reason: "unreachable" }));
      request.on("close", () => {
        let reason = "";
        try { reason = JSON.parse(Buffer.concat(chunks).toString() || "{}").reason || ""; } catch { /* body is optional */ }
        resolve({ status, reason: status ? reason : "unreachable" });
      });
      request.end(JSON.stringify(payload));
    });
  }
  return { send, close: () => session.close() };
}

// A daily push with no text: the app wakes, reads its server's status and moves its own warning
// that the server went silent. Nothing is shown and nothing sounds.
function wakePayload() {
  return { aps: { "content-available": 1 }, canarito: { v: 1, wake: true } };
}

// "sent", "gone" or "failed" plus a reason a human can read in the admin notice.
function outcome({ status, reason }) {
  if (status === 200) return { status: "sent" };
  if (status === 410 || DEAD_TOKEN_REASONS.has(reason)) return { status: "gone" };
  return { status: "failed", reason: status ? `apns_${status}${reason ? `_${reason}` : ""}` : "apns_unreachable" };
}

module.exports = { ORIGINS, jwtCache, alertPayload, wakePayload, openApns, outcome, makeJwt };
