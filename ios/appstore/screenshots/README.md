# Screenshots

`es-MX/` and `en-US/`, five each, in this order: intro, covered, alert, unreachable, settings.
1320x2868 (6.9"), the size App Store Connect requires: an iPhone 18 Pro Max. `python3 ios/appstore/check.py`
fails on any other size.

They come from `StoreScreenshotsUITests` in `ios/CanaritoUITests`, a Debug build on the sample screens and fake
data of `Canarito/Samples.swift`. The app is on the Canarito server, except in settings.

- Never use the consent screen or the settings of a phone on the Canarito server: they show the operator's
  phone number. So settings is the one of a phone with an own server (canarito.example.org, receptor casa).
- The alert screen quotes the UNGRD guide word for word in Spanish. In English, Canarito's translation goes
  first and the Spanish quote under it, small (cn-kku): an en-US alert picture taken before that shows only Spanish.

## Retake

1. On a fresh iPhone 18 Pro Max Simulator, booted: `xcrun simctl status_bar <udid> override --time 9:41
   --dataNetwork wifi --wifiBars 3 --cellularMode active --cellularBars 4 --batteryState discharging --batteryLevel 100`
2. Run only `CanaritoUITests/StoreScreenshotsUITests` there. On another iPhone it is skipped and gives no picture.
3. Export the attachments of the result bundle. `store-es-MX-1-intro...png` is `es-MX/intro.png`, and so on.
4. Look at all ten, then run `python3 ios/appstore/check.py`.
