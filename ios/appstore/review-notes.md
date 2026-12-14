# App Review notes (paste into App Store Connect, App Review Information)

For version 0.2, build 8, the first with the Canarito server. Paste what is between the two lines into Notes (4000
characters at most). Before pasting: the server answers at its final address, https://api.canarito.app, the policy at
https://canarito.app/privacy is live with no placeholder left, and the demo server is up (last section). Attach its QR
and write its link in place of [DEMO LINK]. The link is a key: never in this repo.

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
1. On the policy screen, or in Settings, tap "Use my own server".
2. Scan the attached demo QR, or paste this link into the field and tap "Use link" ("Usar enlace" in
   Spanish): [DEMO LINK]
3. Confirm the server name and tap Link. Home shows the server's state and test alerts work the same.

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
- Notifications: time-sensitive. Critical Alerts are not requested in this version.
- Camera: only to read the linking QR. The link can be pasted instead.
- No purchases, ads, tracking or third-party SDKs. Alerts pass through an open source push relay that
  stores nothing.
- Not an official alert system, and the app says so on the first screen and in Settings.

---

## Demo server (owner, before submitting)
Only for "Optional: a server of your own". The Canarito server needs no code.

The pairing code of a real server works once for 10 minutes. For review use demo mode, which
makes a reusable code (docs/app-contract.md, 2d):

1. On a server with no real people, run `canarito.py pair --name review --demo`. It prints the
   QR and the `canarito://pair?...` link, and writes `pair-review-demo.png`. That file is the key:
   keep it private.
2. Put the QR image as an attachment and the link text in the App Review notes field in App
   Store Connect (not in this repo).
3. Phones paired this way only get test alerts (one per 10 seconds), never real ones, and their
   positions are ignored. The home screen reads "Avisos activos" / "Alerts on".
4. After the review is approved, run `canarito.py pair --name review --demo-off`. It stops the
   code and removes the demo phones.

The server must be reachable over HTTPS for the whole review, and its push relay must be up
(the test alert goes through it to Apple). Check with one pairing and one test alert from a
real iPhone before submitting.
