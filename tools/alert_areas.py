#!/usr/bin/env python3
"""Writes google_alert_areas.bin, the table behind catalogs.google_alerts_at: where on Earth Google says it alerts.

    curl -LO https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_10m_admin_0_countries.geojson
    python3 tools/alert_areas.py ne_10m_admin_0_countries.geojson

Run it again when Google's list in catalogs.py changes. It takes about
a minute and a half on 8 processes. The outlines are Natural Earth's 1:10m
countries, version 5.2.0-pre, public domain, read on 2026-12-22.

The Earth is cut into squares, smaller and smaller, until every point of a square has the same answer:

    yes      land of a country on Google's list, or sea up to 100 km from it
    no       the same for a country that is not on the list
    unknown  closer than MARGIN_KM to both kinds, a territory Google's page does not settle, or the open sea

At sea the nearest land decides. MARGIN_KM is there because the outlines are drawn for a 1:10m map and because a phone's
position is rounded to about 1 km: near a border neither side wins. The smallest square is 0.011 degrees, about 1.2 km.
"""
import array
import collections
import json
import math
import multiprocessing
import pathlib
import sys
import zlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import catalogs  # noqa: E402

MARGIN_KM = 1.5
SEA_KM = 100
KM = 111.2
LEVELS = 15  # 360 / 2^15 degrees
CHUNK_LEVEL = 5  # 11.25 degrees: one job for a process
SEA_LEVEL = 10  # where the coast's 100 km end does not need small squares
YES, NO, UNKNOWN = catalogs.AREA_YES, catalogs.AREA_NO, catalogs.AREA_UNKNOWN
# Natural Earth's name for a country that Google's page spells in another way.
SPELLED = {
    "Republic of the Congo": "Republic of Congo (Congo-Brazzaville)",
    "Myanmar": "Myanmar (formerly Burma)",
    "Bosnia and Herzegovina": "Bosnia & Herzegovina",
    "Curaçao": "Curacao",
    "United States Virgin Islands": "Virgin Islands, U.S.",
    "British Virgin Islands": "Virgin Islands, British",
    "Saint-Barthélemy": "Saint Barthelemy",
    "Saint-Martin": "Saint Martin (French part)",
    "Saint Helena": "Saint Helena, Ascension and Tristan da Cunha",
    "São Tomé and Principe": "Sao Tome and Principe",
    "Faeroe Islands": "Faroe Islands",
    "Republic of Cabo Verde": "Cabo Verde",
    "Wallis and Futuna Islands": "Wallis and Futuna",
    "Federated States of Micronesia": "Micronesia",
    "Falkland Islands / Malvinas": "Falkland Islands",
    "Macao": "Macau",
    "Lao PDR": "Laos",
    "Åland Islands": "Finland",
    "Baikonur Cosmodrome": "Kazakhstan",
    "Republic of Korea": "South Korea",
    "Dem. Rep. Korea": "North Korea",
    "Russian Federation": "Russia",
    "Czech Republic": "Czechia (Czech Republic)",
    "Brunei Darussalam": "Brunei",
    "Kingdom of eSwatini": "Swaziland",
    "The Gambia": "Gambia",
    "United States": "United States of America",
}
# Too small or too empty to have an answer of its own: the land around it decides.
LEFT_OUT = {"Vatican", "Brazilian Island", "Southern Patagonian Ice Field"}
# Google's page does not settle these.
NOT_SETTLED = {
    "Dhekelia", "Akrotiri", "Northern Cyprus", "Cyprus U.N. Buffer Zone", "Somaliland", "US Naval Base Guantanamo Bay",
    "Siachen Glacier", "Bir Tawil", "Antarctica", "Pitcairn Islands", "French Southern and Antarctic Lands",
    "Heard I. and McDonald Islands", "Indian Ocean Territories", "British Indian Ocean Territory", "Norfolk Island",
    "South Georgia and the Islands", "Coral Sea Islands", "Spratly Islands", "Clipperton Island",
    "Ashmore and Cartier Islands", "Bajo Nuevo Bank (Petrel Islands)", "Serranilla Bank", "Scarborough Reef",
}


def kind_of(name):
    """YES, NO or UNKNOWN for a country of the map, None to leave it out. A name nobody placed stops the script."""
    if name in LEFT_OUT:
        return None
    if name in NOT_SETTLED:
        return UNKNOWN
    alerts = catalogs.google_alerts_in(SPELLED.get(name, name))
    if alerts is None:
        sys.exit(f"{name}: not on either list of catalogs.py, and not in SPELLED, LEFT_OUT or NOT_SETTLED")
    return YES if alerts else NO


def read_edges(path):
    """{kind: [(lon, lat, lon, lat)]}, long edges cut so that a straight one stays a straight one on the ground."""
    edges = {YES: [], NO: [], UNKNOWN: []}
    for feature in json.loads(pathlib.Path(path).read_text())["features"]:
        properties, geometry = feature["properties"], feature["geometry"]
        kind = kind_of(properties["NAME_LONG"])
        if kind is None:
            continue
        for polygon in geometry["coordinates"] if geometry["type"] == "MultiPolygon" else [geometry["coordinates"]]:
            for ring in polygon:
                for (lon1, lat1), (lon2, lat2) in zip(ring, ring[1:]):
                    pieces = max(1, math.ceil(max(abs(lon2 - lon1), abs(lat2 - lat1)) / 0.25))
                    for n in range(pieces):
                        edges[kind].append((lon1 + (lon2 - lon1) * n / pieces, lat1 + (lat2 - lat1) * n / pieces,
                                            lon1 + (lon2 - lon1) * (n + 1) / pieces, lat1 + (lat2 - lat1) * (n + 1) / pieces))
    return edges


def by_latitude(edges):
    """Tenth of a degree -> the edges that cross it, to tell if a point is inside by looking east."""
    rows = collections.defaultdict(list)
    for edge in edges:
        for row in range(math.floor(min(edge[1], edge[3]) * 10), math.floor(max(edge[1], edge[3]) * 10) + 1):
            rows[row].append(edge)
    return rows


def inside(rows, lon, lat):
    crossed = False
    for lon1, lat1, lon2, lat2 in rows.get(math.floor(lat * 10), ()):
        if (lat1 > lat) != (lat2 > lat) and lon < lon1 + (lat - lat1) * (lon2 - lon1) / (lat2 - lat1):
            crossed = not crossed
    return crossed


def distances(edges, lon, lat, scale):
    """Kilometres from the point to each edge."""
    found = []
    for lon1, lat1, lon2, lat2 in edges:
        x1, y1 = (lon1 - lon) * scale, (lat1 - lat) * KM
        dx, dy = (lon2 - lon1) * scale, (lat2 - lat1) * KM
        length = dx * dx + dy * dy
        t = 0.0 if length == 0 else max(0.0, min(1.0, -(x1 * dx + y1 * dy) / length))
        found.append(math.hypot(x1 + t * dx, y1 + t * dy))
    return found


class Chunk:
    def __init__(self, level_x, level_y):
        self.runs = []
        size = 360 / 2 ** CHUNK_LEVEL
        west, south = level_x * size - 180, level_y * size - 90
        reach = SEA_KM + 2 * MARGIN_KM + 30
        up = reach / KM
        aside = min(180, reach / (KM * max(0.02, math.cos(math.radians(min(89, max(abs(south - up), abs(south + size + up))))))))
        near = {kind: [(a + turn, b, c + turn, d) for turn in (-360, 0, 360) for a, b, c, d in EDGES[kind]
                       if max(b, d) >= south - up and min(b, d) <= south + size + up
                       and max(a, c) + turn >= west - aside and min(a, c) + turn <= west + size + aside]
                for kind in EDGES}
        self.square(CHUNK_LEVEL, level_x, level_y, near, dict.fromkeys(EDGES))

    def add(self, level, x, y, answer):
        code = 0
        for bit in range(level - 1, -1, -1):
            code = code << 2 | (y >> bit & 1) << 1 | (x >> bit & 1)
        self.runs.append((code << 2 * (LEVELS - level), answer))

    def square(self, level, x, y, near, known):
        """`near`: per kind, the edges that can be the nearest somewhere in the square. `known`: per kind, whether the
        whole square is inside (True) or outside (False), None when an edge may cross it."""
        size = 360 / 2 ** level
        lon, lat = (x + 0.5) * size - 180, (y + 0.5) * size - 90
        scale = KM * math.cos(math.radians(lat))
        radius = math.hypot(size / 2 * KM * math.cos(math.radians(max(0, abs(lat) - size / 2))), size / 2 * KM)
        away, kept, sure = {}, {}, {}
        for kind, edges in near.items():
            found = distances(edges, lon, lat, scale)
            nearest = min(found, default=math.inf)
            is_inside = known[kind] if known[kind] is not None else inside(ROWS[kind], lon, lat)
            sure[kind] = is_inside if nearest > radius * 1.05 else None
            away[kind] = 0.0 if is_inside else nearest
            reach = min(nearest + 2.1 * radius, SEA_KM + 3 * radius)
            kept[kind] = [edge for edge, km in zip(edges, found) if km <= reach]
        other = min(away[NO], away[UNKNOWN])
        for_yes, for_no = other - away[YES], min(away[YES], away[UNKNOWN]) - away[NO]
        slack = radius if level == LEVELS else 2 * radius
        land = min(away.values())
        if land - radius > SEA_KM or (level >= SEA_LEVEL and land + radius > SEA_KM):
            return self.add(level, x, y, UNKNOWN)
        if land + radius <= SEA_KM or math.isinf(land):
            if for_yes - slack >= MARGIN_KM:
                return self.add(level, x, y, YES)
            if for_no - slack >= MARGIN_KM:
                return self.add(level, x, y, NO)
            if for_yes + slack < MARGIN_KM and for_no + slack < MARGIN_KM:
                return self.add(level, x, y, UNKNOWN)
        if level == LEVELS:
            return self.add(level, x, y, UNKNOWN)
        for child_y in (0, 1):
            for child_x in (0, 1):
                self.square(level + 1, 2 * x + child_x, 2 * y + child_y, kept, sure)


def chunk_runs(place):
    return Chunk(*place).runs


def main(path):
    global EDGES, ROWS
    EDGES = read_edges(path)
    ROWS = {kind: by_latitude(edges) for kind, edges in EDGES.items()}
    side = 2 ** CHUNK_LEVEL
    with multiprocessing.get_context("fork").Pool(8) as pool:
        runs = sorted(run for found in pool.imap_unordered(chunk_runs, [(x, y) for x in range(side) for y in range(side // 2)])
                      for run in found)
    table = array.array("I")
    for code, answer in runs:
        if not table or table[-1] & 3 != answer:
            table.append(code << 2 | answer)
    if sys.byteorder == "big":
        table.byteswap()
    data = table.tobytes()
    packed = zlib.compress(b"".join(data[n::4] for n in range(4)), 9)
    (ROOT / "google_alert_areas.bin").write_bytes(packed)
    print(f"{len(runs)} squares, {len(table)} runs, {len(packed)} bytes")


if __name__ == "__main__":
    main(sys.argv[1])
