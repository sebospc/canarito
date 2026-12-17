# TestFlight checklist (owner does Apple; nothing here is automated)

Before the first upload
- [ ] APNs key (.p8) created, key id and team id given to devops for the relay secret.
- [ ] Relay deployed with topic `app.canarito`, sandbox and production both answer.
- [ ] https://canarito.app/privacy live (cn-6g7) with no placeholder left, URL entered in App Store Connect. The app already links it.
- [ ] Canarito server deployed and answering at its final address, https://api.canarito.app, and the relay at https://relay.canarito.app (deploy/RUNBOOK.md section 8). These are fixed in every installed copy.
- [ ] `policyStart` in `SharedServer.swift` is today, the day of this build. `python3 site/build.py` (no `--draft`) ends with 0 and the site is deployed with it. A Release build does not compile while it is empty.
- [x] support@canarito.app receives mail: the policy, the app and the support page give it.
- [x] Screenshots retaken on the Canarito server (screenshots/README.md).
- [ ] Demo server up at https://demo.canarito.app (deploy/RUNBOOK.md section 10), QR and link in the App Review notes field (review-notes.md), tested from a real iPhone.
- [ ] Critical Alerts: request submitted by the owner. Build flag `CRITICAL_ALERTS` stays off until granted.

Build
- [ ] `xcodegen generate`, signing automatic with team BGKJDXR2L4, Archive, upload from Xcode.
- [ ] Raise `CURRENT_PROJECT_VERSION` on every upload, and `MARKETING_VERSION` when the last one is already on the App Store: Apple takes no more builds for it. Both in `project.yml` and, with `xcodegen generate`, in the committed project, which is what `tools/testflight.sh` archives.

On a real iPhone before inviting anyone (the Simulator cannot do these)
- [ ] First launch: Continue, allow both prompts, Accept. Home reads "Avisos activos" within a few minutes, with no QR.
- [ ] Pair with an own server: "Usar mi propio servidor", scan the real QR from the live host. The Canarito server drops the phone.
- [ ] Back to the Canarito server from Settings, then "Salir de este servidor": the server drops the phone.
- [ ] Test alert arrives with the app killed, with the phone locked, and in a Focus mode.
- [ ] Location "Always" prompt appears once; after granting, moving about 1.5 km sends one position (check server log).
- [ ] Turn off the own server: home screen goes to "No llegamos a tu servidor" within 2 minutes of opening.
- [ ] Unlink in Settings: the server drops the device.
- [ ] Dynamic Type at the largest size on intro, home and alert.
- [ ] VoiceOver reads home state and the alert screen.

Then
- [ ] Add testers (owner and partner first), watch one real day.
- [ ] Submit for review only with a settled demo.
