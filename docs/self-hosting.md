# Run your own server

From version 0.2 the iPhone app works without any of this: see the [README](../README.md#start-the-iphone-app).

This is for you if you want alerts on something that is not an iPhone, or if you would rather not
depend on the Canarito server. Your own server needs the Android emulator: the listener with no
Android works only as part of the Canarito server for now.

## What it costs

The Canarito server is here to compare. The cloud column is the AWS server we ran in October 2026 for a
home and two people who travel ([how it was set up](#on-a-cloud-server)).

| | Canarito server | Your own computer | A cloud server (AWS) |
|---|---|---|---|
| **Money per month** | Free | Your electricity. We have not measured it | About US$30: it cost about US$1 a day as a spot server in sa-east-1, disk and public IP included |
| **Paid to others** | Nothing | Nothing. ntfy has a free service, and the push relay holds Apple's key, so you need no Apple developer account | Only AWS |
| **RAM** | None of yours | About 3.4 GB per receptor (measured). Keep 4 GB free for each | 16 GB |
| **What fits** | 5,000 phones today | 8 GB: home only. 16 GB: home and two people away at the same time | Home and two people away at the same time |
| **CPU** | None of yours | Not measured | 2 vCPU. Three emulators booting at once took them to a load of 11 for about ten minutes |
| **Disk** | None of yours | A few GB to download Android. The total is not measured | In the price above. The size is not written down |
| **Network** | Your iPhone's connection | The iPhone app needs an HTTPS address that reaches your computer. ntfy does not. Traffic is not measured | No open ports. Traffic is not measured |
| **System** | iPhone with iOS 26 or later | macOS or Linux, with Python 3.9 or newer | Ubuntu 24.04 |
| **First start** | A few minutes | The download, about 2 minutes to boot, and 15 to 60 more until Google's earthquake code is ready | Three receptors registered with Google within 20 minutes |
| **Who keeps it running** | Canarito | You. The computer has to stay on and not sleep | You. AWS can take a spot server back, and there is no coverage until it returns |

## Set up a receptor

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

## Your iPhone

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

## Everything else: ntfy

<p align="center"><img src="connect.svg" alt="Install ntfy, subscribe to your link, and the next alert arrives on that device" width="100%"></p>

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
| `setup --name parents --lat … --lon …` | a second place. Each one is a full emulator: keep 4 GB of RAM free for it. |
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

## Follow a person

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

## One computer for the family

Each receptor is a full emulator and uses about 3.4 GB of RAM (measured). One computer can
serve a family. If everyone who should get the alerts has OwnTracks, you need no fixed
receptor: one following receptor per person, and people near each other share one. Add a
fixed receptor only for a place with people who do not send their location. `remove --name
<receptor>` deletes one you no longer need. A 16 GB computer fits home plus two people away at the same time; an 8 GB one fits
home only. `setup` warns when the receptors would need more than 75% of the RAM.

## On a cloud server

A computer at home sleeps, loses power and reboots for updates. A small cloud server does not,
and it keeps your positions off your own network. In October 2026 we ran one on AWS for two people (home
plus two following receptors):

- **Instance**: `r8i.large` (2 vCPU, 16 GB) as spot, persistent, stopped (not terminated) on
  interruption so the emulators keep their Google registration. It must be launched with
  `--cpu-options NestedVirtualization=enabled`, or there is no `/dev/kvm` and the emulator
  never boots. About US$1 a day in sa-east-1 in October 2026, disk and public IP included.
- **No open ports**: a security group with no inbound rules, managed through AWS Systems
  Manager (`aws ssm send-command`) instead of SSH.
- **Setup**: [`cloud/aws-user-data.sh`](../cloud/aws-user-data.sh) as user data on Ubuntu 24.04.
  It installs the SDK and a JRE (sdkmanager needs Java), clones this repo and adds a systemd
  unit. Then, as the `canarito` user, run `setup` for each receptor and
  `systemctl enable --now canarito@<name>`.
- Three emulators booting at once took 2 vCPU to a load of 11 for about ten minutes. They
  were all registered with Google within 20 minutes.

## How you know it works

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

## What can go wrong with your own server

| Risk | What to know |
|---|---|
| Old location | On 24-Sep-2026 an emulator with a location about 25 hours old missed an alert. `run` reboots it every 18 hours, which leaves about 10 minutes without coverage each time. |
| Countries without alerts | Google sends earthquake alerts only in [the countries on its list](https://support.google.com/android/answer/9319337). Mexico, Canada, Japan and Indonesia are not on it, for example. A receptor there works but gets no alerts. `setup`, the admin link and the morning message say so, and the app shows that you are not covered. Next to a border they say that it is not known. |
| AEA never starts | One in eight of our new emulators never registered. After 90 minutes the admin link tells you, and `run` restarts the emulator every 90 minutes until it registers. If it never does, delete that emulator and run `setup` again. |
| A following receptor trails | It moves at most every 5 minutes and Google takes a few minutes more, so the first minutes after a long trip can be uncovered. If OwnTracks stops sending, it stays at the last known place; after 6 hours without a position the admin link tells you. |
| Duplicates | A retry can deliver the same alert twice. We chose twice over never. |
| Public topics | Anyone who knows an ntfy.sh topic name can read it. `setup` picks a random name, so keep the link private. |
| Sleep | If the computer sleeps, the receptor stops. When it wakes, the admin link tells you for how long. Turn sleep off on that machine. |

The risks that both ways share, and the details behind each one, are in the README:
[What can go wrong](../README.md#what-can-go-wrong).
