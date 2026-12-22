# App Privacy answers (App Store Connect)

Matches `Canarito/PrivacyInfo.xcprivacy`.

The app sends a position rounded to 1 km and a sealed push handle off the phone: to the Canarito server, which the project runs and the app
joins right after install, or to a server the user links with a QR. The Canarito server makes the
developer a collector, so the answer is "collected" either way, never "no data". It keeps the sealed
push handle, the position rounded to 1 km and a hash of the device key, and no name, email, phone or
IP, so neither is linked to the user (owner decided 10-Oct; still true for the Canarito server, see
`site/build.py` PRIVACY, "Lo que guarda el servidor de Canarito").

The push token goes to the Canarito relay, which seals it and stores nothing. An own server also gets a
generic device name. Every request carries the app's version, which iOS adds. The Canarito server counts
joins per app version and how many phones answer its silent daily push, to know that it works. It records
no phone with those counts, so they add no data type below. The only purpose to declare, for both types, is App
Functionality, not Analytics (owner decision 14-Dec-2026).

Before the first contact with the Canarito server the app shows a consent screen and keeps the
answer on the phone, with the date and the policy date (Ley 1581). It is not an account and sends
nothing extra.

| Data type | Collected | Linked to user | Tracking | Purpose |
|---|---|---|---|---|
| Coarse Location (rounded to 1 km) | Yes | No (owner decision 10-Oct) | No | App Functionality |
| Device ID (push handle, hash of the device key) | Yes | No | No | App Functionality |
| Everything else | No | | | |

- Tracking: No. No ads, no data brokers, no third-party SDKs.
- Privacy policy URL: https://canarito.app/privacy (source: `site/build.py`, served by devops, cn-6g7).
- Encryption export: uses only HTTPS from the system (standard exempt). `ITSAppUsesNonExemptEncryption` is set to NO in project.yml.
- Age rating: 4+. Content rights: no third-party content, except the UNGRD safety text and
  pictograms quoted with source on the alert screen, which an English iPhone shows with Canarito's translation
  above the quote (owner to confirm the right to show them).
