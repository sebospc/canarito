# App Review notes (paste into App Store Connect, App Review Information)

For version 0.2, build 8, the first with the Canarito server. Paste what is between the two lines into Notes (4000
characters at most; `python3 ios/appstore/check.py` counts them). Before pasting: the server answers at its final
address, https://api.canarito.app, and the policy at https://canarito.app/privacy is live with no placeholder left.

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
"Use my own server", on the policy screen and in Settings, links the app to a server that the user installs
and runs, from our open source code: https://github.com/sebospc/canarito. It needs the QR code or the link
which that server makes, so it cannot be tried without one. The app works in full without it: every step
above uses the Canarito server. If you want to test this part, tell us and we will put up a demo server: a
small stand-in that answers like a user's own server.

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

## If Apple asks for a server to test
Nothing to do before submitting: no demo server is up, and the notes offer one. If Apple asks:

1. Put it up and check it with a phone, as deploy/RUNBOOK.md section 10 says. It needs the owner's yes.
2. Answer in App Store Connect with the QR attached and the link in the text. The link is a key: never in this repo. Say
   what it is: "This is a small stand-in that answers like a user's own server and sends only test alerts. In the app, tap
   'Use my own server', then scan the QR or paste the link. 'Send a test alert' works once every 10 seconds."
3. Keep it up until Apple has answered, then take it down, same section.
