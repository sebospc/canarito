"""Quake catalogs and the missed-quake check.

Every catalog turns its feed into the same event: {"id", "source", "time" (epoch s), "lat",
"lon", "mag"}. To add a national catalog, write one fetch function and add it to CATALOGS
with the area it covers; receptors inside that area use it on their own.
"""
import array
import bisect
import functools
import json
import math
import sys
import time
import urllib.parse
import urllib.request
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Google's alert radius by its own magnitude estimate, measured on 1,279 real alerts
# (Allen et al. 2025). Below M4.5 Google does not alert.
RADIUS_KM = {
    4.5: 31, 4.6: 37, 4.7: 45, 4.8: 53, 4.9: 64, 5.0: 78, 5.1: 94, 5.2: 113,
    5.3: 136, 5.4: 164, 5.5: 197, 5.6: 236, 5.7: 279, 5.8: 310, 5.9: 328,
    6.0: 346, 6.1: 367, 6.2: 385, 6.3: 405, 6.4: 424, 6.5: 443, 6.6: 462,
    6.7: 472, 6.8: 499, 7.7: 645, 7.8: 669,
}
# Google's magnitude differs from the catalogs' by tenths (an SGC M3.6 came as M4.46), so a
# quake that only reaches the receptor with this much more magnitude is "possibly missed".
MAGNITUDE_SLACK = 0.5
QUERY_RADIUS_KM = 700
QUERY_MIN_MAG = 3.5
SGC_RETRY_S = 5
SGC_FEED_DAYS = 5  # sgc() reads a feed of the last five days only
# Catalogs publish minutes after a quake; the alert itself comes within a minute.
SETTLE_S = 10 * 60
LOOK_BACK_S = 24 * 3600
# "Where the Android Earthquake Alerts System is active", with Google's spelling:
# https://support.google.com/android/answer/9319337?hl=en read on 2026-12-22, 214 entries. "You will only receive
# alerts in supported countries." Google changes it (98 entries until October 2026): read it again before a new test,
# before each app release, and when a country is said to have joined. After a change run tools/alert_areas.py: the server
# tells phones "covered" from that table, not from these names.
GOOGLE_ALERT_COUNTRIES = frozenset(" ".join("""
Afghanistan; Albania; Algeria; American Samoa; Andorra; Angola; Anguilla; Antigua and Barbuda; Argentina; Armenia;
Aruba; Australia; Austria; Azerbaijan; Bahamas; Bangladesh; Barbados; Belgium; Belize; Benin; Bermuda; Bhutan;
Bolivia; Bonaire, Saint Eustatius and Saba; Bosnia & Herzegovina; Botswana; Brazil; Brunei; Bulgaria; Burkina Faso;
Burundi; Cabo Verde; Cambodia; Cameroon; Cayman Islands; Central African Republic; Chad; Chile; Colombia; Comoros;
Cook Islands; Costa Rica; Côte d'Ivoire; Croatia; Cuba; Curacao; Cyprus; Czechia (Czech Republic); Democratic
Republic of the Congo; Denmark; Djibouti; Dominica; Dominican Republic; Ecuador; Egypt; El Salvador; Equatorial
Guinea; Eritrea; Estonia; Ethiopia; Falkland Islands; Faroe Islands; Fiji; Finland; France; French Guiana; French
Polynesia; Gabon; Gambia; Georgia; Germany; Ghana; Gibraltar; Greece; Greenland; Grenada; Guadeloupe; Guam;
Guatemala; Guernsey; Guinea; Guinea-Bissau; Guyana; Haiti; Honduras; Hungary; Iceland; India; Iran; Iraq; Isle of
Man; Israel; Italy; Jamaica; Jersey; Jordan; Kazakhstan; Kenya; Kiribati; Kosovo; Kyrgyzstan; Laos; Latvia; Lebanon;
Lesotho; Liberia; Libya; Liechtenstein; Lithuania; Luxembourg; Madagascar; Malawi; Malaysia; Maldives; Mali; Malta;
Marshall Islands; Martinique; Mauritania; Mauritius; Mayotte; Micronesia; Moldova; Monaco; Mongolia; Montenegro;
Montserrat; Mozambique; Myanmar (formerly Burma); Namibia; Nepal; Netherlands; New Caledonia; New Zealand;
Nicaragua; Niger; Nigeria; Niue; North Macedonia; Northern Mariana Islands; Norway; Oman; Pakistan; Palau;
Palestine; Panama; Papua New Guinea; Paraguay; Peru; Philippines; Poland; Portugal; Puerto Rico; Republic of Congo
(Congo-Brazzaville); Reunion; Romania; Rwanda; Saint Barthelemy; Saint Helena, Ascension and Tristan da Cunha; Saint
Kitts and Nevis; Saint Lucia; Saint Martin (French part); Saint Pierre and Miquelon; Saint Vincent and the
Grenadines; Samoa; San Marino; Sao Tome and Principe; Saudi Arabia; Senegal; Serbia; Seychelles; Sierra Leone;
Singapore; Sint Maarten; Slovakia; Slovenia; Solomon Islands; Somalia; South Africa; South Sudan; Spain; Sri Lanka;
Suriname; Svalbard and Jan Mayen; Swaziland; Sweden; Switzerland; Tajikistan; Tanzania; Thailand; Timor-Leste; Togo;
Tonga; Trinidad and Tobago; Tunisia; Turkey; Turkmenistan; Turks and Caicos Islands; Uganda; Ukraine; United Arab
Emirates; United Kingdom; United States Minor Outlying Islands; United States of America; Uruguay; Uzbekistan;
Vanuatu; Venezuela; Vietnam; Virgin Islands, British; Virgin Islands, U.S.; Wallis and Futuna; Zambia; Zimbabwe
""".split()).split("; "))
# Checked one by one as absent from that page the same day. Any other name is unknown, a misspelled one too.
GOOGLE_NO_ALERT_COUNTRIES = frozenset({
    "Bahrain", "Belarus", "Canada", "China", "Hong Kong", "Indonesia", "Ireland", "Japan", "Kuwait", "Macau", "Mexico",
    "Morocco", "Nauru", "North Korea", "Qatar", "Russia", "South Korea", "Sudan", "Syria", "Taiwan", "Tuvalu",
    "Western Sahara", "Yemen"})
# The two lists on a map, made by tools/alert_areas.py: run it again when a list changes.
ALERT_AREAS_PATH = Path(__file__).with_name("google_alert_areas.bin")
AREA_YES, AREA_NO, AREA_UNKNOWN = 0, 1, 2
AREA_LEVELS = 15  # squares of 360 / 2^15 degrees, about 1.2 km
# Two catalogs reporting one quake.
SAME_QUAKE_S = 60
SAME_QUAKE_KM = 100
# An alert belongs to a quake when it was captured this soon after it.
ALERT_WINDOW_S = (-60, 10 * 60)


def radius_km(mag):
    if mag is None or mag < 4.5:
        return 0.0
    keys = sorted(RADIUS_KM)
    if mag >= keys[-1]:
        return float(RADIUS_KM[keys[-1]])
    low = max(k for k in keys if k <= mag)
    high = min(k for k in keys if k >= mag)
    if low == high:
        return float(RADIUS_KM[low])
    return RADIUS_KM[low] + (mag - low) / (high - low) * (RADIUS_KM[high] - RADIUS_KM[low])


def google_alerts_in(country):
    """True or False when Google's page settles it, None when it does not."""
    if country in GOOGLE_ALERT_COUNTRIES:
        return True
    return False if country in GOOGLE_NO_ALERT_COUNTRIES else None


@functools.lru_cache(maxsize=1)
def alert_areas():
    """The table as sorted numbers: where a run of squares starts on the curve below, and in the last two bits its answer."""
    planes = zlib.decompress(ALERT_AREAS_PATH.read_bytes())
    count = len(planes) // 4
    data = bytearray(len(planes))
    for n in range(4):
        data[n::4] = planes[n * count:(n + 1) * count]
    table = array.array("I", bytes(data))
    if sys.byteorder == "big":
        table.byteswap()
    return table


def google_alerts_at(lat, lon):
    """"yes", "no" or "unknown": whether Google says that it sends earthquake alerts where this point is. Unknown near a
    border between both, at the open sea, and in the places that Google's page does not settle."""
    side = 1 << AREA_LEVELS
    x = int((lon + 180) % 360 / 360 * side)
    y = min(int((lat + 90) / 360 * side), side // 2 - 1)
    square = 0
    for bit in range(AREA_LEVELS - 1, -1, -1):  # the bits of x and y in turns: near squares get near numbers
        square = square << 2 | (y >> bit & 1) << 1 | (x >> bit & 1)
    table = alert_areas()
    return ("yes", "no", "unknown")[table[bisect.bisect_right(table, square << 2 | 3) - 1] & 3]


def km_between(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(a))


def fetch_json(url, user_agent="canarito"):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": user_agent}),
                                timeout=20) as response:
        # FDSN services answer 204 with no body when nothing matches. That is "no quakes", not a failure.
        body = response.read()
        return json.loads(body) if body else {}


def usgs(lat, lon, since, limit=None):
    """lat None: the whole Earth. limit: at most that many events, so a full answer can be told apart."""
    area = {} if lat is None else {"latitude": lat, "longitude": lon, "maxradiuskm": QUERY_RADIUS_KM}
    feed = fetch_json("https://earthquake.usgs.gov/fdsnws/event/1/query?" + urllib.parse.urlencode({
        "format": "geojson", "starttime": since.strftime("%Y-%m-%dT%H:%M:%S"), "minmagnitude": QUERY_MIN_MAG,
        **area, **({"limit": limit} if limit else {})}))
    return [{"id": f["id"], "source": "USGS", "time": f["properties"]["time"] / 1000,
             "lat": f["geometry"]["coordinates"][1], "lon": f["geometry"]["coordinates"][0],
             "mag": f["properties"].get("mag")} for f in feed.get("features", [])]


def emsc(lat, lon, since, limit=None):
    """Same arguments as usgs()."""
    area = {} if lat is None else {"lat": lat, "lon": lon, "maxradius": round(QUERY_RADIUS_KM / 111.2, 2)}
    feed = fetch_json("https://www.seismicportal.eu/fdsnws/event/1/query?" + urllib.parse.urlencode({
        "format": "json", "starttime": since.strftime("%Y-%m-%dT%H:%M:%S"), "minmag": QUERY_MIN_MAG,
        **area, **({"limit": limit} if limit else {})}))
    return [{"id": f["id"], "source": "EMSC",
             "time": datetime.fromisoformat(f["properties"]["time"].replace("Z", "+00:00")).timestamp(),
             "lat": f["properties"]["lat"], "lon": f["properties"]["lon"], "mag": f["properties"].get("mag")}
            for f in feed.get("features", [])]


def sgc(lat, lon, since):
    """Servicio Geológico Colombiano. USGS misses many small Colombian quakes (it never listed
    the M4.5 of 23-Sep-2026 that reached our emulator). The feed holds the last five days."""
    # api.sgc.gov.co/biweekly answered 403 to everyone on 8-Dec-2026. This feed answers 403 too
    # unless the User-Agent starts with "Mozilla/".
    url = "https://archive.sgc.gov.co/feed/v1.0.1/summary/five_days_all.json"
    user_agent = "Mozilla/5.0 (compatible; canarito; +https://github.com/sebospc/canarito)"
    try:
        feed = fetch_json(url, user_agent)
    except OSError:
        # On 8-Dec-2026 it refused one request with 403 and served the next a moment later.
        # A second failure in a row is reported.
        time.sleep(SGC_RETRY_S)
        feed = fetch_json(url, user_agent)
    events = []
    # A static file, never legitimately empty: a missing "features" is a failure, not "no quakes".
    for f in feed["features"]:
        props = f["properties"]
        if props.get("agency") != "SGC" or props.get("type", "earthquake") != "earthquake":
            continue
        # utcTime has no seconds. The middle of the minute keeps the error under 30 s, inside SAME_QUAKE_S.
        when = datetime.strptime(props["utcTime"], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc) + timedelta(seconds=30)
        if when < since:
            continue
        event_lat, event_lon = f["geometry"]["coordinates"][:2]  # this feed puts latitude first, unlike GeoJSON
        events.append({"id": f["id"], "source": "SGC", "time": when.timestamp(),
                       "lat": event_lat, "lon": event_lon, "mag": props.get("mag")})
    return events


# name: (fetch, area as (min lat, max lat, min lon, max lon), or None for the whole world)
CATALOGS = {
    "usgs": (usgs, None),
    "emsc": (emsc, None),
    "sgc": (sgc, (-4.3, 13.6, -82.0, -66.8)),
}


def catalogs_for(lat, lon):
    return [name for name, (_, area) in CATALOGS.items()
            if area is None or (area[0] <= lat <= area[1] and area[2] <= lon <= area[3])]


def fetch_events(lat, lon, names, now_s):
    """Events from every catalog that answered, and the names of those that did not."""
    since = datetime.fromtimestamp(now_s - LOOK_BACK_S, timezone.utc)
    events, failed = [], []
    for name in names:
        try:
            events.extend(CATALOGS[name][0](lat, lon, since))
        except (OSError, ValueError, KeyError) as error:
            failed.append(f"{name}: {error}")
    return events, failed


def merge(events):
    """One entry per quake. The larger magnitude wins, which expects more of the receptor."""
    merged = []
    for event in sorted(events, key=lambda e: e["time"]):
        twin = next((m for m in merged if abs(m["time"] - event["time"]) <= SAME_QUAKE_S
                     and km_between(m["lat"], m["lon"], event["lat"], event["lon"]) <= SAME_QUAKE_KM), None)
        if twin is None:
            merged.append({**event, "sources": [event["source"]], "key": f"{event['source']}:{event['id']}"})
        else:
            twin["sources"].append(event["source"])
            twin["mag"] = max(twin["mag"] or 0, event["mag"] or 0)
    return merged


def missed(events, lat, lon, alert_times, late_times, now_s, reported):
    """Quakes this receptor should have alerted on and did not: (event, km, verdict) with verdict
    "missed" inside the radius of the catalog magnitude, "possibly" only inside the radius of
    magnitude + MAGNITUDE_SLACK, "late" when only Google's later notice arrived. Every quake judged,
    alerted or not, goes into `reported` (key -> quake time) so it is judged once."""
    findings = []
    for event in merge(events):
        if event["key"] in reported or not SETTLE_S <= now_s - event["time"] <= LOOK_BACK_S:
            continue
        km = km_between(lat, lon, event["lat"], event["lon"])
        if km > radius_km((event["mag"] or 0) + MAGNITUDE_SLACK):
            continue
        reported[event["key"]] = event["time"]
        def near(times):
            return any(ALERT_WINDOW_S[0] <= t - event["time"] <= ALERT_WINDOW_S[1] for t in times)
        if near(alert_times):
            continue
        if near(late_times):
            findings.append((event, km, "late"))
        else:
            findings.append((event, km, "missed" if km <= radius_km(event["mag"]) else "possibly"))
    return findings
