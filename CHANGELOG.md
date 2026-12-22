# Changelog

Changes that users will notice, newest first.

Two numbers look alike here. **0.1 and 0.2 are versions of the iPhone app**, as the App Store shows them.
**v0.1.0 is a release on GitHub**: the receptor app that runs inside the Android emulator. The server code
has no version of its own: `git pull` gives you the latest, and its changes are listed under the app version
they came with.

## Next app version (not released yet)

### Added

- The server card on home says how the server's last 7 days went: stable, intermittent or unstable. Tap it to see each day, the latest outages with their cause, and when an alert last came through. A problem now always goes first. It needs a server that keeps this record, the Canarito server or your own after a `git pull`. With an older one the card stays as it was.
- On an iPhone in English, the safety advice on the alert, drill, test, late and after screens is now in English. The original Spanish from Colombia's UNGRD guide stays under it in small text, and the source line says that the translation is Canarito's. In Spanish nothing changes.

### Fixed

- With a very large text size, the server's address, the command that links it and the Canarito server's email no longer break with a hyphen that is not part of them, as in "canarito.ex-ample.org". They go to a new line only after a dot, a slash, an @ or a space, or get smaller. The command now has a line of its own and breaks only at a space, so "canarito.py" stays whole.
- With a very large text size, the alert screen keeps the number and the unit together: "Happened 35 s ago" no longer splits after "35".
- The server, the Canarito one or your own after a `git pull`, no longer says that you are covered where Google does not send earthquake alerts, such as Mexico, Canada, Japan or Hong Kong, or where that is not known, such as right at a border. App versions 0.2 and 0.2.1 show their warning there instead of "Alerts on", with no update needed. On your own server, `setup`, the admin link and the morning message say it too. If Google does send an alert there, it still reaches you.
- Where Google does not send earthquake alerts, the app says so: "The earthquake alert service that Canarito uses does not work in this country". Next to a border it says that it is not known. It needs a server that sends the reason, the Canarito server or your own after a `git pull`.
- Someone who crosses a border into a country without earthquake alerts gets at most one notification a day about it. Real failures are still told every time.
- When iOS ends the app's check in the background because the server does not answer, the app sends "Your earthquake alerts may not arrive". Before, it said nothing that time.
- A check that started before you came back to the app no longer shows, for a moment, that the server cannot be reached.
- With a very large text size, the title of the alert screen no longer breaks inside a word ("Earthqu / ake alert"). The magnitude goes under it when both do not fit.
- With a very large text size, the title on home and the row titles of the first screen no longer break inside a word either, as "Comproband / o" did in Spanish. A title whose longest word does not fit gets a little smaller.
- With VoiceOver, when home's state changes the iPhone now reads its title and its explanation, the words on the screen. Before, it read a piece of the app's code in place of the explanation. It now also speaks when only the explanation changes, for example from one problem to another with the same title.
- In Spanish with a very large text size, the server's last 7 days keep a number with its unit: "Duró 10 minutos" no longer splits after "10".
- On the screen to link your own server, the note about the camera is no longer cut with a large text size. The box grows with it. VoiceOver reads that note now: before, it never said that the camera is not allowed.
- The clock at the top of the yellow alert screen can be read now, also on a test alert. With the Canarito server, the sentence and the badge show the same number, written the way your phone's region writes it, such as M5,4. On your own server the sentence is the receptor's own text and still uses a dot.
- On a small iPhone such as an SE, the alert screen shows the title, the sentence, the safety advice and Close without scrolling. The picture gets smaller when there is no room for all of it. The space between the lines of the alert screens is smaller on every iPhone, so the drill alert fits too. When even a small picture does not fit, and at the largest text sizes, the safety advice comes before the picture.
- With location turned off, home says "Alerts on for your last known area" in place of "Alerts on", and so does the server's week. The server keeps the last area it has, so the title no longer reads as if it knew where you are now.

## 0.2.1 (not released yet)

### Fixed

- When joining the Canarito server fails, the app says why right above the button. Before, the reason was at the end of the text, off screen, and "Connecting…" only went back to "Accept".
- "Accept" asks for your location if the iPhone has no answer saved, for example after "Allow Once" or on a phone restored from a backup. Before, it waited 15 seconds and failed.
- A location reading that fails is asked for again, for up to 45 seconds, and a recent one that the iPhone already has also works. A refused location and a location that was not found are now two different messages, and the first has a button to Settings.
- Right after joining, home says that the Canarito server is starting to listen to your area, which takes about a minute, and turns to "Alerts on" by itself. Before, it showed a warning and sent an urgent notification. If the server is not listening after 3 minutes, the warning comes as before.
- When you come back to the app it says "Checking" until the server answers. Before, it could say that it could not reach the server while it was still asking, because of a failed or old answer from the last time.
- The app registers for notifications again at every launch, so a new identifier from Apple reaches your server. If that registration fails while you join, the app tries up to three times.

## 0.2 (2026-12-19)

### Added

- The app works as soon as you install it. Accept what the Canarito server keeps and it listens to your area, with no account, no QR code and no computer of yours.
- A screen before you join says what the Canarito server keeps, who runs it and how to delete it. "Leave this server", in Settings, deletes your phone from it.
- Switch between the Canarito server and your own in Settings. The phone leaves the old one only once the new one accepts it.
- On the Canarito server the alert comes in the language of your phone, Spanish or English, and its text depends on how much your area is expected to shake: "Take cover now" or "You may feel shaking".
- The app warns you by itself after about 30 hours with no news from the Canarito server, and says so when the server is full.
- [A privacy policy](https://canarito.app/en/privacy/) for the Canarito server, in force from 14 December 2026.
- The code of the Canarito server is in this repository, with its listener, which gets Google's alerts with no Android emulator.

### Changed

- A server of your own is now optional. If you already linked one, it keeps working as before.

### Fixed

- Own server: registering at the push relay and sending alerts to the app work again. The relay's address refused the name Python gives itself. If you run your own server, do `git pull`, then restart `canarito.py serve` and every `canarito.py run`: `run` is the one that sends the real alerts, so a drill can pass while they still fail. Before you stop each `run`, use `canarito.py drain --name <receptor>`.
- Own server: the missed-quake check reads Colombia's SGC catalog from its new address, since the old one started to refuse everyone, and no longer takes an empty answer from EMSC as a failure. This one also needs the restart of `canarito.py run`.
- Text that scrolls in the app stays below the clock.

## 0.1 (2026-10-27)

The first version of the iPhone app on the App Store. It needs a server of your own.

### Added

- Link the iPhone to your server by scanning the QR of `canarito.py pair`. `canarito.py serve` is what the app talks to.
- The alert opens on screen with its own sound. Home says if you are covered, if alerts may not arrive or if the server cannot be reached.
- The app sends its position, rounded to about 1 km, so a receptor can follow you when you travel.
- Notifications and location are optional. With notifications off, alerts still show while the app is open.
- `canarito.py drill` sends a marked drill (SIMULACRO) to the phones of one receptor, by the same path as a real alert.
- Receptors look after each other: people near each other share one, and one that cannot get alerts has the nearest one send them.
- A quiet message every morning on the admin link, and a notice of how long a receptor was off.
- `canarito.py drain`, to stop a receptor and leave nobody uncovered, and `canarito.py remove`, to delete one.
- A recipe to run it on an AWS server.

### Fixed

- A receptor that does not register with Google in 90 minutes restarts its emulator.
- Restarting one receptor no longer takes the others down with it.

## v0.1.0 (2026-10-07)

The first public version, and [the release](https://github.com/sebospc/canarito/releases/tag/v0.1.0) that holds the
receptor app. Install that APK only in the emulator, never on your own phone.

### Added

- A receptor: an Android emulator on your computer that reports your place, gets Google's earthquake alerts and sends them to any device through ntfy.
- Receptors that follow a person's phone, with OwnTracks or any app that can send a position.
- An admin link that hears when a receptor stops working and when it is back. The family hears it after an hour without coverage.
- A check every 10 minutes against the public quake catalogs, which reports quakes that gave no alert.
- `canarito.py run` downloads the receptor app and installs it only if its SHA-256 matches.
