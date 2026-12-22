<p align="center">
  <img src="docs/canarito-banner.svg" alt="Canarito: earthquake early warnings on any device you own" width="100%">
</p>

<p align="center">
  <strong>Android phones get earthquake early warnings from Google. Canarito brings them to everything else.</strong>
</p>

<p align="center">
  <a href="https://apps.apple.com/app/canarito/id6821447675"><img alt="Canarito on the App Store" src="https://img.shields.io/badge/App_Store-Canarito-F5C842.svg?style=for-the-badge&labelColor=172226" height="28"></a>
  <a href="https://canarito.app/en/"><img alt="Site: canarito.app" src="https://img.shields.io/badge/site-canarito.app-56C2B6.svg?style=for-the-badge&labelColor=172226" height="28"></a>
  <img alt="iPhone with iOS 26 or later" src="https://img.shields.io/badge/iPhone-iOS_26+-E4ECEC.svg?style=for-the-badge&labelColor=172226" height="28">
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-E4ECEC.svg?style=for-the-badge&labelColor=172226" height="28"></a>
</p>

## New in 0.2: install, accept, and it works

<p align="center"><img src="docs/install.svg" alt="Install the app from the App Store, accept what the Canarito server keeps, and your alerts are on" width="100%"></p>

**The Canarito app now has its own server**, so you do not need to set one up: no account, no QR code
and nothing to run. A server of your own is [optional](#run-your-own-server), and you can switch between
the two in Settings. Everything that changed is in the [changelog](CHANGELOG.md).

<table width="100%">
  <tr>
    <td width="25%"><img alt="First screen of the app: it sounds when there is an earthquake, asks for your location, and has no accounts" src="ios/appstore/screenshots/en-US/intro.png" width="100%"></td>
    <td width="25%"><img alt="Home screen: Alerts on, the Canarito server covers you" src="ios/appstore/screenshots/en-US/covered.png" width="100%"></td>
    <td width="25%"><img alt="Alert screen: Earthquake M5.4 near your area, protect yourself now, with a drawing of a person under a table" src="ios/appstore/screenshots/en-US/alert.png" width="100%"></td>
    <td width="25%"><img alt="Home screen: We cannot reach the Canarito server, we do not know if alerts will reach you" src="ios/appstore/screenshots/en-US/unreachable.png" width="100%"></td>
  </tr>
  <tr>
    <td align="center"><sub>It says what it asks for</sub></td>
    <td align="center"><sub>You are covered</sub></td>
    <td align="center"><sub>An alert</sub></td>
    <td align="center"><sub>No server, and it says so</sub></td>
  </tr>
</table>

<p align="center"><sub>Screens of the app with sample data. The safety text on the alert is from Colombia's UNGRD guide: in English, Canarito's translation, with the original Spanish under it.</sub></p>

It is free and open source. It works only where Google sends earthquake alerts. It is not official and it can fail:
read [what can go wrong](#what-can-go-wrong).

## How it works

<p align="center"><img src="docs/mesh.svg" alt="Quake, Google, the Canarito server and the iPhone app; or receptors on your computer, ntfy, and any device that subscribes" width="100%"></p>

Google decides who gets an alert by the location the device reports. There are two ways to use
that, and the iPhone app works with either.

**The Canarito server** is the default. It has no Android in it: it connects to Google's push
service the way a phone does and listens to the areas where its phones are. When an alert
comes, it picks the phones inside the area that will shake and sends them a push through Apple.
It only sends to the iPhone app.

**Your own server** is optional. An Android emulator on your computer reports that it is at your
home, gets the alert, and Canarito sends it to your iPhone and to anything that reads an
[ntfy](https://ntfy.sh) link. In September 2026 real quakes in Colombia reached our emulators.
The ones inside the alert radius got the warning; the ones 478 km away got nothing.

## Start: the iPhone app

You need an iPhone with iOS 26 or later, in a country where Google sends earthquake alerts.
[Google's list](https://support.google.com/android/answer/9319337) does not include Mexico, Japan, Canada or Indonesia, among others.

1. Install [Canarito from the App Store](https://apps.apple.com/app/canarito/id6821447675). It is
   free.
2. Open it, tap Continue, and allow notifications and location. Choose "Always" for location, so
   the server still knows your area when you travel with the app closed.
3. Read what the Canarito server keeps and tap Accept.

In Settings, "Send a test alert" lets you hear it. For the first few minutes the app can say
"Alerts may not arrive", until the server starts listening to your area. In a country Google does not list it
keeps saying so: no alerts come there, and waiting does not change it. Within 1.5 km of a border with one of them it
says so too, because it cannot tell which side you are on, but an alert that comes still reaches you.

### What the server keeps

The Canarito server cannot work without your location. It gets it rounded to about 1 km, when you
join and when you move more than 1 km. It keeps that position, a sealed identifier that only
Canarito's push relay can open, and a fingerprint of the app's key. It does not keep your name,
email or IP address. To know if it works, it counts how many phones join with each app version and how
many answer its silent daily push, without recording which ones. "Leave this server", in Settings,
deletes your phone from it. The [privacy page](https://canarito.app/en/privacy/) has the details and who
answers for the data.

The server and the relay run on AWS, and their code is in this repository: [`shared.py`](shared.py),
[`lambda_app.py`](lambda_app.py), [`client/`](client) and [`relay/`](relay).

## Run your own server

This is for you if you want alerts on something that is not an iPhone, such as your mother's
phone, a laptop or a light in Home Assistant, or if you would rather not depend on the
Canarito server. What each way costs:

| | Canarito server | Your own computer | A cloud server (AWS) |
|---|---|---|---|
| **Money per month** | Free | Your electricity, which we have not measured | About US$30. Ours cost about US$1 a day in October 2026 |
| **RAM** | None of yours | About 3.4 GB per receptor (measured) | 16 GB |
| **What fits** | 5,000 phones today | 8 GB: home only. 16 GB: home and two people away | Home and two people away |
| **First start** | A few minutes | 2 minutes to boot, then 15 to 60 for Google's earthquake code | Three receptors ready within 20 minutes |
| **Who keeps it running** | Canarito | You. The computer has to stay on | You |

CPU, disk, network and the rest are in [what it costs](docs/self-hosting.md#what-it-costs).
To start you need macOS or Linux, Python 3.9 or newer, and the
[Android SDK command line tools](https://developer.android.com/studio#command-line-tools-only):

```bash
export ANDROID_HOME=/opt/homebrew/share/android-commandlinetools   # where yours is

python3 canarito.py setup --name home --lat 4.711 --lon -74.072    # your place, from any map
python3 canarito.py run --name home                                # leave it running
```

[Run your own server](docs/self-hosting.md) has the whole guide: what to install first,
[your iPhone](docs/self-hosting.md#your-iphone),
[any other device with ntfy](docs/self-hosting.md#everything-else-ntfy),
[a receptor that follows a person](docs/self-hosting.md#follow-a-person),
[a cloud server](docs/self-hosting.md#on-a-cloud-server) and
[how you know it works](docs/self-hosting.md#how-you-know-it-works).

## How much warning you get

<p align="center"><img src="docs/warning.svg" alt="Warning time by distance: none at 20 and 50 km, about 10 s at 100 km, 38 s at 200 km, 67 s at 300 km" width="100%"></p>

Measured with a receptor: Google's alert took 18.1 s and Canarito added 0.8 s. Google says that
only 36% of its own users get the alert before the shaking.

## What can go wrong

| Risk | What to know |
|---|---|
| Countries Google does not list | Canarito only gets what Google sends. [Google's list](https://support.google.com/android/answer/9319337) does not include Mexico, Japan, Canada, Indonesia, China, South Korea or Taiwan, among others. There Canarito cannot alert you, on either server, and the app does not show you as covered. Within 1.5 km of a border with one of them, on both sides, the app does not show you as covered either, though an alert that comes still reaches you. |
| Google's terms | Google's terms forbid passing its data on without permission, and Canarito has none. Running your own server also goes beyond the emulator's license, which covers app development only. That part is your decision. |
| Google can stop it | Neither way is an official feed. Google does not document the push service the Canarito server connects to, and its anti-abuse system reads the emulator's sensors. It did not block alerts in our tests, and you will get no notice from Google if that changes. |

### With the Canarito server

| Risk | What to know |
|---|---|
| A silent channel | If Google stopped sending, it would look the same as no quakes. Every 30 minutes the server checks the public catalogs for a quake that should have reached one of its phones, and every 3 hours it tests the connection when there is a running alert to test it with. If that shows a problem, the app says "Alerts may not arrive". Until then you would not know. |
| One server for everyone | If it stops, every phone on it stops getting alerts. The app says so when you open it, and warns you by itself after about 30 hours with no news from the server. |
| Location | With location on "While Using", the server stays with the area where you last opened the app. |
| Silent mode | With the iPhone in silent mode the alert does not sound. Apple allows that only with a special permission, which Canarito does not have. |
| No room | The server takes a limited number of phones, 5,000 today. If it is full the app tells you, and you can use your own server. |

### With your own server

An emulator can keep an old location, never register with Google, or stop when the computer sleeps.
The list is in [What can go wrong with your own server](docs/self-hosting.md#what-can-go-wrong-with-your-own-server).

<details>
<summary>Details behind each risk</summary>

- Android SDK License sections 3.1 and 3.4 allow the emulator "solely to develop
  applications"; section 8.1 forbids distributing data from Google APIs without permission.
  Google's Terms of Service forbid using its content without permission. The alert Canarito
  sends uses its own words, never Google's text or brand.
- Google's DroidGuard sampled the emulator's motion sensors while we watched. Delivery went on.
- Play Services takes a GPS fix some minutes into each boot and then keeps it. It updates the
  location at most every 5 minutes, and only after a move of more than 1 km. The app holds
  GPS open, and `run` feeds the position during every boot.
- On the Canarito server the text depends on how much Google expects your area to shake: "Take cover
  now" from intensity 5 (MMI), "You may feel shaking" for 3 and 4, and nothing below that.
- From a receptor, only the early warning goes out. The later notice (`eew_update`, which came
  5 min 21 s after the quake on 24-Sep) would turn "take cover" into wrong advice. If Google renames its alert
  channel, Canarito stops sending rather than guess.
- The text has no distance. With a receptor, Google's distance is from the emulator, not from you.
- Google's magnitude is its own estimate. A quake the Colombian Geological Service measured
  at M3.6 arrived from Google as M4.46.
- Google's alert radius is about 31 km for M4.5, 78 km for M5 and 346 km for M6, so an
  emulator far from you can stay silent during a quake you feel.

</details>

<details>
<summary>What we measured</summary>

Emulators, 22-Sep to 7-Oct-2026:

- 23-Sep, M4.5 near Chaparral, Colombia: the emulator 19.5 km away got the alert; three
  others 478 km or more away did not.
- 24-Sep, M4.48 near Chaparral: an emulator on a server in Brazil, with no Google account,
  got the early alert at +18.1 s. From the quake to a test phone took about 18.8 s.
- In 18 hours of sensor logs, Google's earthquake code never read the emulator's
  accelerometer, so the emulator does not help detect quakes.
- Google's alert radius follows a table by magnitude. Interpolating it matched the real radius
  within 0.4 km (median) on 69 Colombian alerts from Allen et al. 2025
  ([Zenodo 15498729](https://doi.org/10.5281/zenodo.15498729)). Depth barely changes it, which
  is why Bucaramanga, above a deep nest of quakes, gets the most alerts in Colombia.
- None of 65 Colombian alerts in three years was the full-screen kind.

The listener with no Android, 8 to 13-Dec-2026, on a computer, with 229 areas around the world:

- It got six live earthquake alerts, 5.4 to 29.4 s after the quake began by Google's clock and at
  most 0.2 s after Google issued each one. At least five of the six are in the USGS or EMSC catalogs.
- In the same days the catalogs list 34 quakes inside, or near the edge of, Google's alert radius
  of those areas that gave no alert. We do not know how many of them Google never sent.
- Those alerts were recorded, not sent to a phone.

</details>

<details>
<summary>History</summary>

Canarito started in September 2026 as a paid iPhone app for Colombia and Chile, with a fleet
of emulators on AWS, a gateway to Apple's push service and a native iOS app. It stopped before
launch. A paid product had no answer to the terms problem, and the servers cost money every
month. What was left was the part one family can run alone, which is now "your own server". In
December 2026 we found a way to get the alerts with no Android. That made a small shared server
possible, and the app now uses it by default. It is still free, with no company behind it.

One idea nobody has built yet: read the emulator's real location age instead of rebooting every
18 hours. Official access to the alert feed, from Google or a national seismological service,
would make all of this unnecessary.

</details>

> [!WARNING]
> Canarito is a hack around a system we don't own. It is not official, it breaks Google's
> terms, and it can miss an alert without telling you. Read [What can go wrong](#what-can-go-wrong).

<p align="center">
  <a href="CHANGELOG.md">Changelog</a> • <a href="docs/self-hosting.md">Your own server</a> • <a href="docs/app-contract.md">App and server contract</a> • <a href="https://canarito.app/en/privacy/">Privacy</a> • <a href="https://canarito.app/en/support/">Support</a>
</p>

<p align="center"><sub>MIT license. Not affiliated with Google. Android Earthquake Alerts is a Google service. Display type: Bricolage Grotesque, SIL Open Font License.</sub></p>
