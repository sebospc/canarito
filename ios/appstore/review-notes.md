# App Review notes (paste into App Store Connect, App Review Information)

For version 0.2, build 8, the first with the Canarito server. Paste what is between the two lines into Notes (4000
characters at most). Before pasting: the server answers at its final address, https://api.canarito.app, the policy at
https://canarito.app/privacy is live with no placeholder left, and the demo server is up (last section). Attach its QR
and write its link in place of [DEMO LINK]. The link is a key: never in this repo. `python3 ios/appstore/check.py`
counts the characters, with room for the link.

---

Canarito shows earthquake alerts. It works right after install with the Canarito server, which the
developer runs. There is no account and no sign-in. A server of the user's own is optional, linked
by QR code.

## How to review
1. Open the app and tap Continue. Allow notifications and location.
2. The next screen says what the Canarito server keeps, who runs it and how to delete it. Tap Accept.
   Home shows the server's state. For the first few minutes it can read "Alerts may not arrive" while the
   server starts listening to your area.
3. Open Settings (gear icon) and tap "Send a test alert". In a few seconds the test alert screen opens in
   the app and sounds. The Canarito server allows one test every 10 minutes.
4. "Leave this server", in Settings, deletes the phone from the server.

## Optional: a server of your own
For this we run a demo server: a small stand-in that answers like a user's own server and sends only test alerts.
1. On the policy screen, or in Settings, tap "Use my own server".
2. Scan the attached demo QR, or paste this link into the field and tap "Use link" ("Usar enlace" in
   Spanish): [DEMO LINK]
3. Confirm the server name, demo.canarito.app, and tap Link. Home shows the server's state. "Send a test alert"
   works the same, once every 10 seconds, and its text is in English.

## With notifications off
- The app joins, shows the server's state and shows alerts while it is open, as in step 3.
- Home reads "Alerts while the app is open" and has a small card with a button to turn notifications on
  in Settings. Nothing is blocked and the app does not ask again.
- With notifications on, alerts also arrive when the app is closed.

## With location off
- The Canarito server cannot be joined without a location: it sends each phone only the alerts for its
  area, so it has to know the area. The policy screen says so after Accept, and offers "Use my own server",
  which links and works without location.
- If location is turned off later, the app keeps working and home shows a small card saying the server does not
  know where the phone is, with a button to allow location.

## Notes
- Location: "Always" keeps the area right when the app is closed (significant-change monitoring only). Only a
  position rounded to 1 km is sent, only to the server in use.
- Data: the Canarito server keeps a sealed push identifier, the position rounded to 1 km and a hash of the device
  key, until the user leaves. No name, email or IP address. It counts joins per app version and how many phones
  answer its silent daily push, without recording which ones. With a server of the user's own, nothing is kept
  by the developer.
- Requests to the Canarito server and to the push relay pass through Cloudflare, which forwards them.
- Notifications: time-sensitive. Critical Alerts are not requested in this version.
- Camera: only to read the linking QR. The link can be pasted instead.
- No purchases, ads, tracking or third-party SDKs. Alerts pass through an open source push relay that
  stores nothing.
- Not an official alert system, and the app says so on the first screen and in Settings.

---

## Demo server (before submitting)
Only for "Optional: a server of your own". The Canarito server needs no code.

The pairing code of a real server works once, for 10 minutes. The demo server, https://demo.canarito.app, takes one
reusable code. It is a stand-in (`demo/`), not `canarito.py serve`: it stores nothing, sends test alerts only and drops
the positions it gets.

1. Put it up: deploy/RUNBOOK.md section 10. That writes the link and its QR to a private folder, never to this repo.
2. In App Store Connect, attach the QR image and write the link in place of [DEMO LINK].
3. Check it with one pairing and one test alert from a real iPhone, on the TestFlight build. Home reads
   "Avisos activos" / "Alerts on".
4. Keep it up until Apple has answered. Then take it down, same section. The code stops working at once.
