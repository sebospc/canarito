<p align="center">
  <img src="docs/canarito-banner.svg" alt="Canarito: earthquake early warnings on any device you own" width="100%">
</p>

Android phones get earthquake early warnings from Google. Canarito brings them to everything
else. On an iPhone, install the free
[Canarito app](https://apps.apple.com/app/canarito/id6821447675), accept, and it works: the
warnings come from the Canarito server, with no account and nothing to set up. If you want them
on another device, such as your mother's phone, a laptop or a light in Home Assistant, you can
run Canarito on your own computer.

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

You need an iPhone with iOS 26 or later.

1. Install [Canarito from the App Store](https://apps.apple.com/app/canarito/id6821447675). It is
   free.
2. Open it, tap Continue, and allow notifications and location. Choose "Always" for location, so
   the server still knows your area when you travel with the app closed.
3. Read what the Canarito server keeps and tap Accept.

In Settings, "Send a test alert" lets you hear it. For the first few minutes the app can say
"Alerts may not arrive", until the server starts listening to your area.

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

This is for you if you want alerts on something that is not an iPhone, or if you would rather not
depend on the Canarito server. Your own server needs the Android emulator: the listener with no
Android works only as part of the Canarito server for now.

### Set up a receptor

You need macOS or Linux, Python 3.9 or newer, and the
[Android SDK command line tools](https://developer.android.com/studio#command-line-tools-only)
(`brew install --cask android-commandlinetools` on a Mac).

```bash
export ANDROID_HOME=/opt/homebrew/share/android-commandlinetools   # where yours is

python3 canarito.py setup --name home --lat 4.711 --lon -74.072    # your place, from any map
python3 canarito.py run --name home                                # leave it running
```

If you did not build the receptor app, `run` downloads it from the
[v0.1.0 release](https://github.com/sebospc/canarito/releases/tag/v0.1.0) and installs it
only if its SHA-256 matches the one written in `canarito.py`. To build it yourself instead
(JDK 17): `echo "sdk.dir=$ANDROID_HOME" > local.properties && ./gradlew :android:assembleDebug`.
It is a debug build. Install it only in the emulator, never on your own phone.

The first `setup` downloads Android, a few GB. `run` boots the emulator in about two minutes,
but Google's earthquake code inside it takes 15 to 60 minutes more the first time. Wait for
the line `AEA registered` in the log. Before it, the receptor cannot get anything.

### Your iPhone

Your computer runs `canarito.py serve` behind an HTTPS address. Then show a QR for the phone:

```bash
python3 canarito.py pair --name home --server-url https://… --relay-url https://relay.canarito.app
```

Both addresses are kept, so the next time `pair --name home` is enough. The relay is the piece that
holds Apple's push key. It passes the alert to Apple and stores nothing.

In the app, tap "Use my own server" when it asks you to accept the Canarito server, or later in
Settings, and scan the QR. The phone leaves the Canarito server only once yours accepts it, and it
uses one server at a time. The app shows if a receptor covers you, moves a receptor that follows
you when you travel, and opens the alert on screen with sound.

### Everything else: ntfy

<p align="center"><img src="docs/connect.svg" alt="Install ntfy, subscribe to your link, and the next alert arrives on that device" width="100%"></p>

`setup` prints a private topic name such as `canarito-3f9a…`. In the ntfy app, tap **+**, type
that name and tap Subscribe. That is all "subscribe" means. You can do it from the ntfy app on [iPhone](https://apps.apple.com/app/ntfy/id1625396347) or
[Android](https://play.google.com/store/apps/details?id=io.heckel.ntfy), from
[ntfy.sh/app](https://ntfy.sh/app) in any browser, or from anything that can read a URL:
Home Assistant has an ntfy integration, and `curl -s ntfy.sh/<topic>/json` works in a
script. On Android, mark the subscription as urgent so it rings.

If messages show inside ntfy on an iPhone but no notification appears, delete ntfy, install
it again, tap Allow when it asks about notifications, and only then add your topics. Adding
topics before allowing notifications can leave the phone without push.

On iPhone, ntfy cannot ring through silent mode or Focus, and the Canarito app cannot ring
through silent mode: Apple keeps that for apps with a special permission. If you want something
louder, a siren, a speaker or a light, subscribe it to the same link. Anything that can read ntfy
can act on the alert.

`setup` also prints an admin link, for whoever runs the computer. Canarito uses it on its own:
when the emulator stops answering, when Google's earthquake service does not start, when the
app could not be set up, and after the computer slept. It says so again when the problem
ends. Every 10 minutes it also checks the public quake catalogs (USGS and EMSC worldwide, plus
national ones such as Colombia's SGC where they exist) and reports any quake inside Google's
alert radius that reached no alert. Google uses its own magnitude, so a quake near the edge
is reported as "possibly missed". If coverage stays gone for an hour, the alert link gets one message too, so the family
knows. Never sign in to a Google account in the emulator: the one alert we lost with no
explanation was on an emulator signed in to a personal account.

`python3 canarito.py test --name home` sends a test message to both links and checks the
emulator.

<details>
<summary>More commands and options</summary>

| | |
|---|---|
| `canarito.py evidence --name home` | everything the app saw from Google, and every send, as JSON lines |
| `setup --name parents --lat … --lon …` | a second place. Each one is a full emulator, about 4 GB of RAM. |
| `--notify-url` | your own ntfy topic or server |
| `--admin-url` | your own ntfy topic for the admin link |
| `--notify-token` | ntfy access token, for a protected topic |
| `--heartbeat-url` | pinged every 5 minutes, for example by [healthchecks.io](https://healthchecks.io), which tells you when the receptor dies |
| `--language` | `es` (default) or `en` for the alert text |
| `--apk` | a prebuilt debug APK |

To keep it running after a restart of the computer, start `canarito.py run` from systemd or
launchd. With a self-hosted ntfy server, set `upstream-base-url: "https://ntfy.sh"` or
iPhones get the message late.

</details>

### Follow a person

The Canarito server already follows every phone on it. On your own server, a receptor can follow
one person's phone instead of staying at a place:

```bash
python3 canarito.py setup --name ana --follow --lat 4.711 --lon -74.072   # where it starts
python3 canarito.py run --name ana
```

With an iPhone, Ana pairs the Canarito app with `pair --name ana` and that is all: the app
sends her position. Without it, she subscribes ntfy to her own alert link, installs OwnTracks
([iPhone](https://apps.apple.com/app/owntracks/id692424691),
[Android](https://play.google.com/store/apps/details?id=org.owntracks.android)) and taps the
message Canarito sends her. OwnTracks then posts her position to a private location link, and
Canarito moves her receptor there after each move of more than 1 km, at most every 5 minutes.
Google itself takes a new location no more often than that.

When she has been within 5 km of another receptor for 30 minutes, her receptor sleeps to free
its memory, and that receptor also sends its alerts to her link. The other receptor can be a
fixed one, or the awake receptor of someone else who follows, so two people together use one
emulator. She sleeps only on a receptor that has Google's earthquake service running; if that
one breaks or leaves, hers wakes. While hers is starting again, the other keeps sending her
alerts, until hers can get them itself. Among people who follow, a name sleeps only on names
that sort before it, so two people never sleep on each other. Positions are rounded to about 1 km. On ntfy.sh they
pass through without being stored, but ntfy.sh sees them; `--location-url` points to your own
ntfy server instead.

Any app can feed the location link. The whole contract is one JSON message:

```json
{"lat": 4.711, "lon": -74.072}
```

<details>
<summary>Recipes: OwnTracks, Home Assistant, iPhone Shortcuts</summary>

- **OwnTracks**: `setup --follow` does it for you. On iPhone, first turn on "Allow
  external configuration" in OwnTracks' Settings, or it refuses the setup link with "URI or file
  configuration not allowed". Without the link: mode HTTP, URL = the location link. We tested the receptor side with messages in
  OwnTracks' format; a real phone has not been tested yet.
- **Home Assistant** (not tested yet): post the phone's position whenever it changes.

  ```yaml
  rest_command:
    canarito_ana:
      url: "https://ntfy.sh/canarito-where-...?cache=no"   # Ana's location link
      method: post
      payload: '{"lat": {{ state_attr("device_tracker.ana_phone", "latitude") }}, "lon": {{ state_attr("device_tracker.ana_phone", "longitude") }}}'
  automation:
    - alias: Canarito follows Ana
      trigger:
        - platform: state
          entity_id: device_tracker.ana_phone
          attribute: latitude
      action:
        - service: rest_command.canarito_ana
  ```
- **iPhone Shortcuts** (not tested yet): a personal automation, for example "when I leave
  home", that runs Get Current Location, then Get Contents of URL with method POST and a JSON
  body with `lat` and `lon` from that location.

Another app works too, as long as it sends that message. Pull requests with new recipes are
welcome.

</details>

### One computer for the family

Each receptor is a full emulator and uses about 3.4 GB of RAM (measured). One computer can
serve a family. If everyone who should get the alerts has OwnTracks, you need no fixed
receptor: one following receptor per person, and people near each other share one. Add a
fixed receptor only for a place with people who do not send their location. `remove --name
<receptor>` deletes one you no longer need. A 16 GB computer fits home plus two people away at the same time; an 8 GB one fits
home only. `setup` warns when the receptors would need more than 75% of the RAM.

### On a cloud server

A computer at home sleeps, loses power and reboots for updates. A small cloud server does not,
and it keeps your positions off your own network. In October 2026 we ran one on AWS for two people (home
plus two following receptors):

- **Instance**: `r8i.large` (2 vCPU, 16 GB) as spot, persistent, stopped (not terminated) on
  interruption so the emulators keep their Google registration. It must be launched with
  `--cpu-options NestedVirtualization=enabled`, or there is no `/dev/kvm` and the emulator
  never boots. About US$1 a day in sa-east-1 in October 2026, disk and public IP included.
- **No open ports**: a security group with no inbound rules, managed through AWS Systems
  Manager (`aws ssm send-command`) instead of SSH.
- **Setup**: [`cloud/aws-user-data.sh`](cloud/aws-user-data.sh) as user data on Ubuntu 24.04.
  It installs the SDK and a JRE (sdkmanager needs Java), clones this repo and adds a systemd
  unit. Then, as the `canarito` user, run `setup` for each receptor and
  `systemctl enable --now canarito@<name>`.
- Three emulators booting at once took 2 vCPU to a load of 11 for about ten minutes. They
  were all registered with Google within 20 minutes.

### How you know it works

- When a receptor starts after being off (a crash, a reboot, a cloud server taken back), it
  tells the admin link from when to when it had no coverage, and the family link too if it
  was more than an hour.
- Every morning at 8 the admin link gets one quiet message with each receptor's state. A dead
  computer cannot say it is dead, so this is the alarm: **if the morning message does not
  arrive, Canarito is down.**
- Before you stop a receptor by hand (an update, a restart), run `canarito.py drain --name <it>`.
  It wakes those who sleep on it and returns when stopping it leaves nobody uncovered. The
  18-hour reboot does the same by itself.
- To hear about it at once instead of the next morning, something outside the computer has to
  watch: `--heartbeat-url` with a check such as healthchecks.io.

## How much warning you get

<p align="center"><img src="docs/warning.svg" alt="Warning time by distance: none at 20 and 50 km, about 10 s at 100 km, 38 s at 200 km, 67 s at 300 km" width="100%"></p>

Measured with a receptor: Google's alert took 18.1 s and Canarito added 0.8 s. Google says that
only 36% of its own users get the alert before the shaking.

## What can go wrong

| Risk | What to know |
|---|---|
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

| Risk | What to know |
|---|---|
| Old location | On 24-Sep-2026 an emulator with a location about 25 hours old missed an alert. `run` reboots it every 18 hours, which leaves about 10 minutes without coverage each time. |
| AEA never starts | One in eight of our new emulators never registered. After 90 minutes the admin link tells you; delete that emulator and run `setup` again. |
| A following receptor trails | It moves at most every 5 minutes and Google takes a few minutes more, so the first minutes after a long trip can be uncovered. If OwnTracks stops sending, it stays at the last known place; after 6 hours without a position the admin link tells you. |
| Duplicates | A retry can deliver the same alert twice. We chose twice over never. |
| Public topics | Anyone who knows an ntfy.sh topic name can read it. `setup` picks a random name, so keep the link private. |
| Sleep | If the computer sleeps, the receptor stops. When it wakes, the admin link tells you for how long. Turn sleep off on that machine. |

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

## History

Canarito started in September 2026 as a paid iPhone app for Colombia and Chile, with a fleet
of emulators on AWS, a gateway to Apple's push service and a native iOS app. It stopped before
launch. A paid product had no answer to the terms problem, and the servers cost money every
month. What was left was the part one family can run alone, which is now "your own server". In
December 2026 we found a way to get the alerts with no Android. That made a small shared server
possible, and the app now uses it by default. It is still free, with no company behind it.

One idea nobody has built yet: read the emulator's real location age instead of rebooting every
18 hours. Official access to the alert feed, from Google or a national seismological service,
would make all of this unnecessary.

> [!WARNING]
> Canarito is a hack around a system we don't own. It is not official, it breaks Google's
> terms, and it can miss an alert without telling you. Read [What can go wrong](#what-can-go-wrong).


<p align="center"><sub>MIT license. Not affiliated with Google. Android Earthquake Alerts is a Google service. Display type: Bricolage Grotesque, SIL Open Font License.</sub></p>
