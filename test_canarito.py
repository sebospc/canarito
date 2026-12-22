"""python3 -m unittest test_canarito"""
import base64
import collections
import io
import hmac
import hashlib
import importlib.util
import urllib.error
import urllib.parse
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import appserver
import aws_store
import canarito
import catalogs
import qr
import shared

CONFIG = {"name": "home", "notify_url": "https://ntfy.sh/canarito-x", "language": "es",
          "notify_token": "", "heartbeat_url": "", "lat": 4.7, "lon": -74.1, "port": 5554}


class CanaritoTest(unittest.TestCase):
    def test_relay_config_sends_only_what_the_receptor_needs(self):
        relay = json.loads(canarito.relay_config(CONFIG))
        self.assertEqual(relay, {"name": "home", "notify_url": "https://ntfy.sh/canarito-x", "language": "es"})
        with_token = json.loads(canarito.relay_config({**CONFIG, "notify_token": "tk", "heartbeat_url": "https://hc/x"}))
        self.assertEqual(with_token["notify_token"], "tk")
        self.assertEqual(with_token["heartbeat_url"], "https://hc/x")

    def test_relay_file_is_written_from_an_argument_and_decodes_back(self):
        relay = canarito.relay_config(CONFIG)
        command = canarito.write_relay_command(relay)
        self.assertTrue(command.startswith("run-as app.canarito.receptor "))
        encoded = command.split("echo ", 1)[1].split(" ", 1)[0]
        self.assertEqual(base64.b64decode(encoded).decode(), relay)
        # Nothing the shell would expand inside the single quotes.
        self.assertNotIn("'", encoded)

    def test_picks_the_image_for_the_host_cpu(self):
        self.assertTrue(canarito.system_image("arm64").endswith(";arm64-v8a"))
        self.assertTrue(canarito.system_image("aarch64").endswith(";arm64-v8a"))
        self.assertTrue(canarito.system_image("x86_64").endswith(";x86_64"))
        self.assertIn("google_apis_playstore", canarito.system_image("x86_64"))

    def test_rejects_places_off_the_planet(self):
        canarito.check_coordinates(-33.45, -70.66)
        for lat, lon in ((91, 0), (0, 181), (-90.1, 0)):
            with self.assertRaises(ValueError):
                canarito.check_coordinates(lat, lon)
        with self.assertRaises(SystemExit):
            canarito.main(["setup", "--lat", "95", "--lon", "0"])

    def test_each_receptor_gets_its_own_port(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.object(canarito, "CONFIG_DIR", Path(home)):
            self.assertEqual(canarito.free_port(), 5554)
            Path(home, "a.json").write_text(json.dumps({"port": 5554}))
            Path(home, "b.json").write_text("not json")
            self.assertEqual(canarito.free_port(), 5556)


class HealthTest(unittest.TestCase):
    def setUp(self):
        self.now = 1_000_000.0
        self.sent = []
        self.health = canarito.Health({"name": "casa", "avd": "canarito-casa", "language": "es"},
                                      lambda audience, text, priority: self.sent.append((audience, text)),
                                      clock=lambda: self.now)


    def test_notices_reach_a_link_in_the_order_they_were_told_and_alerts_do_not_wait_behind_them(self):
        arrived, gate = [], threading.Event()

        def slow_post(url, token, text, priority="default", click=None):
            if text == "first":
                gate.wait(5)
            arrived.append(text)
        url = f"https://ntfy.example/order-{os.getpid()}-{time.monotonic_ns()}"
        with mock.patch.object(canarito, "post_notice", slow_post), \
                mock.patch("urllib.request.urlopen", return_value=io.BytesIO(b"{}")):
            canarito.post_in_order(url, "", "first", "high")
            canarito.post_in_order(url, "", "second", "default")
            self.assertTrue(canarito.send_to_link({"notify_url": url}, "Alerta de sismo", "texto", None),
                            "an alert goes out while a notice is stuck")
            time.sleep(0.2)
            self.assertEqual(arrived, [], "the second waits for the first")
            gate.set()
            for _ in range(50):
                if len(arrived) == 2:
                    break
                time.sleep(0.05)
        self.assertEqual(arrived, ["first", "second"])
    def test_tells_the_admin_once_when_it_starts_and_once_when_it_ends(self):
        self.health.problem("emulator_down")
        self.health.problem("emulator_down")
        self.health.tick()
        self.assertEqual([audience for audience, _ in self.sent], ["admin"])
        self.assertIn("casa", self.sent[0][1])
        self.health.clear("emulator_down")
        self.health.clear("emulator_down")
        self.assertEqual(len(self.sent), 2)
        self.assertIn("volvió", self.sent[1][1])

    def test_tells_the_family_only_after_an_hour_without_coverage(self):
        self.health.problem("aea")
        self.now += canarito.FAMILY_AFTER_S - 1
        self.health.tick()
        self.assertNotIn("family", [audience for audience, _ in self.sent])
        self.now += 2
        self.health.tick()
        self.health.tick()
        family = [text for audience, text in self.sent if audience == "family"]
        self.assertEqual(len(family), 1)
        self.assertIn("no tiene cobertura", family[0])

    def test_family_hears_it_is_back_only_when_every_problem_ended(self):
        self.health.problem("aea")
        self.health.problem("emulator_down")
        self.now += canarito.FAMILY_AFTER_S + 1
        self.health.tick()
        self.health.clear("aea")
        self.assertEqual(len([audience for audience, _ in self.sent if audience == "family"]), 1)
        self.health.clear("emulator_down")
        self.assertIn("volvió a tener cobertura", self.sent[-1][1])
        self.assertEqual(self.sent[-1][0], "family")

    def test_a_short_problem_never_reaches_the_family(self):
        self.health.problem("provision", error="boom")
        self.health.clear("provision")
        self.now += canarito.FAMILY_AFTER_S * 2
        self.health.tick()
        self.assertEqual([audience for audience, _ in self.sent], ["admin", "admin"])

    def test_a_lost_location_is_not_told_to_the_family_as_no_coverage(self):
        self.health.problem("location_stale")
        self.now += canarito.FAMILY_AFTER_S * 5
        self.health.tick()
        self.assertEqual([audience for audience, _ in self.sent], ["admin"])
        self.health.problem("aea")
        self.now += canarito.FAMILY_AFTER_S + 1
        self.health.tick()
        self.health.clear("aea")
        self.assertEqual([audience for audience, _ in self.sent][-1], "family")
        self.assertIn("volvió a tener cobertura", self.sent[-1][1])

    def test_says_when_it_was_off_and_tells_the_family_only_when_it_was_long(self):
        canarito.down_notice(self.health, None, self.now, None)
        canarito.down_notice(self.health, self.now - 60, self.now, None)
        self.assertEqual(self.sent, [])
        canarito.down_notice(self.health, self.now - 600, self.now, self.now - 300)
        self.assertEqual([audience for audience, _ in self.sent], ["admin"])
        self.assertIn("se reinició", self.sent[0][1])
        canarito.down_notice(self.health, self.now - canarito.FAMILY_AFTER_S - 1, self.now, None)
        self.assertEqual([audience for audience, _ in self.sent], ["admin", "admin", "family"])
        self.assertNotIn("se reinició", self.sent[1][1])

    def test_morning_message_once_a_day_from_one_receptor_with_every_state(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.object(canarito, "CONFIG_DIR", Path(home)):
            for name in ("ana", "beto", "carla", "dani"):
                Path(home, f"{name}.json").write_text(json.dumps({"name": name, "avd": name, "lat": 4.71, "lon": -74.07}))
                Path(home, f"{name}.alive").write_text(str(self.now))
            Path(home, "dani.alive").write_text(str(self.now - 3600))
            canarito.write_status("ana", covered=True)
            canarito.write_status("beto", covered=False, relay_by="ana")
            canarito.write_status("carla", covered=False)
            morning = time.mktime(time.localtime(self.now)[:3] + (9, 0, 0, 0, 0, -1))
            for path in Path(home).glob("*.alive"):
                path.write_text(str(morning - (3600 if path.name == "dani.alive" else 0)))
            canarito.maybe_daily({"name": "beto"}, self.health, morning)
            self.assertEqual(self.sent, [])
            canarito.maybe_daily({"name": "ana"}, self.health, morning - 2 * 3600)
            self.assertEqual(self.sent, [])
            canarito.maybe_daily({"name": "ana"}, self.health, morning)
            canarito.maybe_daily({"name": "ana"}, self.health, morning + 60)
            self.assertEqual(len(self.sent), 1)
            text = self.sent[0][1]
            for line in ("ana: cubierto", "beto: cubierto por el receptor de ana", "carla: SIN COBERTURA", "dani: NO RESPONDE"):
                self.assertIn(line, text)

    def test_every_problem_has_text_in_both_languages(self):
        for texts in canarito.NOTICES.values():
            for key in ("emulator_down", "aea", "provision"):
                self.assertIn(key, texts)
                self.assertIn(f"{key}_ok", texts)
        self.assertEqual(canarito.NOTICES["es"].keys(), canarito.NOTICES["en"].keys())

    def test_a_notice_that_cannot_go_out_does_not_stop_the_receptor(self):
        self.assertFalse(canarito.post_notice("http://127.0.0.1:1/x", "", "hola"))

    def test_every_call_to_a_link_names_canarito_as_its_user_agent(self):
        # A person's own ntfy behind Cloudflare refuses Python's default one (403, error 1010).
        import lambda_app
        import topic
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        with mock.patch("topic.HOME", Path(folder.name)):  # never the running listener's identity files
            listener = topic.Listener("t", [], topic.Evidence(Path(folder.name, "e.jsonl")), None,
                                      notify_url="https://ntfy.example/test-x")

        class Opened(Exception):
            """Ends the call at its first request, also the topic reader's endless loop."""

        paths = {"a receptor's notice": lambda: canarito.post_notice("https://ntfy.example/admin-x", "", "hola"),
                 "the topic a receptor follows": lambda: canarito.follow_topic("https://ntfy.example/x", "", print),
                 "canarito.py test": lambda: canarito.main(["test", "--name", "home"]),
                 "the shared server's admin notice": lambda: lambda_app.post_notice("https://ntfy.example/admin-x", "",
                                                                                    "hola", "high"),
                 "the topic client's test link": lambda: listener.notify({"kind": "test", "mode": "live", "title": "x"})}
        for path, call in paths.items():
            requests = []

            def urlopen(request, timeout=None):
                requests.append(request)
                raise Opened

            with self.subTest(path):
                with mock.patch("urllib.request.urlopen", urlopen), \
                        mock.patch.object(canarito, "load_config", return_value=CONFIG), self.assertRaises(Opened):
                    call()
                self.assertEqual([request.get_header("User-agent") for request in requests], ["canarito"])


# Chaparral, Colombia: the 23-Sep-2026 M4.5 reached an emulator 19.5 km away.
CHAPARRAL = (3.72, -75.48)
QUAKE_T = 1_790_190_000.0


def quake(source="USGS", mag=4.5, km_north=19.5, dt=0.0, ident="a"):
    return {"id": ident, "source": source, "time": QUAKE_T + dt, "mag": mag,
            "lat": CHAPARRAL[0] + km_north / 111.2, "lon": CHAPARRAL[1]}


class MissedQuakeTest(unittest.TestCase):
    def judge(self, events, early=(), late=(), now=QUAKE_T + 3600, reported=None):
        return catalogs.missed(events, *CHAPARRAL, list(early), list(late), now,
                               {} if reported is None else reported)

    def test_radius_follows_googles_table(self):
        self.assertEqual(catalogs.radius_km(4.4), 0)
        self.assertEqual(catalogs.radius_km(4.5), 31)
        self.assertAlmostEqual(catalogs.radius_km(5.05), 86, delta=0.5)
        self.assertEqual(catalogs.radius_km(9.0), 669)

    def test_a_quake_inside_the_radius_with_no_alert_is_missed(self):
        [(event, km, verdict)] = self.judge([quake()])
        self.assertEqual(verdict, "missed")
        self.assertAlmostEqual(km, 19.5, delta=0.5)

    def test_an_alert_soon_after_the_quake_means_nothing_to_report(self):
        self.assertEqual(self.judge([quake()], early=[QUAKE_T + 18]), [])

    def test_only_the_late_notice_is_reported_as_late(self):
        [(_, _, verdict)] = self.judge([quake()], late=[QUAKE_T + 321])
        self.assertEqual(verdict, "late")

    def test_inside_only_with_more_magnitude_is_possibly_missed(self):
        # M4.2 has no radius; M4.7 (4.2 + 0.5) reaches 45 km.
        [(_, _, verdict)] = self.judge([quake(mag=4.2, km_north=40)])
        self.assertEqual(verdict, "possibly")
        self.assertEqual(self.judge([quake(mag=4.2, km_north=60)]), [])

    def test_two_catalogs_are_one_quake_and_the_larger_magnitude_counts(self):
        [(event, _, verdict)] = self.judge([quake("USGS", mag=4.3, ident="u"), quake("EMSC", mag=4.6, dt=20, ident="e")])
        self.assertEqual(event["sources"], ["USGS", "EMSC"])
        self.assertEqual(verdict, "missed")

    def test_each_quake_is_judged_once_and_only_after_it_settles(self):
        reported = {}
        self.assertEqual(self.judge([quake()], now=QUAKE_T + 60, reported=reported), [])
        self.assertEqual(len(self.judge([quake()], reported=reported)), 1)
        self.assertEqual(self.judge([quake()], reported=reported), [])

    def test_national_catalogs_apply_only_inside_their_area(self):
        self.assertIn("sgc", catalogs.catalogs_for(4.711, -74.072))
        self.assertNotIn("sgc", catalogs.catalogs_for(-33.45, -70.66))
        self.assertEqual(catalogs.catalogs_for(35.68, 139.69), ["usgs", "emsc"])

    def test_catalogs_that_all_fail_for_hours_reach_the_admin_once_and_their_return_too(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        clock, sent, answers = [time.mktime((2026, 12, 22, 7, 0, 0, 0, 0, -1))], [], []

        class Clock:
            time = staticmethod(lambda: clock[0])

            def __getattr__(self, name):
                return getattr(time, name)
        config = {"name": "casa", "language": "es"}
        health = canarito.Health(config, lambda audience, text, priority: sent.append((audience, text)), lambda: clock[0])
        names = catalogs.catalogs_for(*CHAPARRAL)
        with mock.patch.object(canarito, "CONFIG_DIR", Path(folder.name)), mock.patch.object(canarito, "time", Clock()), \
                mock.patch.object(catalogs, "fetch_events", lambda *_: answers.pop(0)):
            for hour in range(8):  # every catalog fails from 7:00 to 14:00, then they answer again
                clock[0] += 3600 if hour else 0
                answers.append(([], [f"{name}: timed out" for name in names]) if hour < 7 else ([], []))
                canarito.report_missed(config, health, {}, *CHAPARRAL, [], [])
            for _ in range(2):  # a catalog that answers once more says nothing new
                answers.append(([], []))
                canarito.report_missed(config, health, {}, *CHAPARRAL, [], [])
        texts = canarito.NOTICES["es"]
        self.assertEqual(sent, [
            ("admin", texts["catalogs_down"].format(name="casa", started="07:00", error="; ".join(f"{name}: timed out" for name in names))),
            ("admin", texts["catalogs_down_ok"].format(name="casa"))], "once at 6 hours, never the family")
        self.assertEqual(health.family_told, False)

    def test_reads_early_alerts_and_late_notices_from_the_evidence(self):
        evidence = "\n".join(json.dumps(e) for e in (
            {"event_type": "NOTIFICATION_POSTED", "channel_id": "eew_alert_v2", "captured_at_ms": 1000},
            {"event_type": "NOTIFICATION_POSTED", "channel_id": "eew_update", "captured_at_ms": 2000},
            {"event_type": "NOTIFICATION_POSTED", "channel_id": "finder", "captured_at_ms": 3000},
            {"event_type": "RELAY_ATTEMPT", "captured_at_ms": 4000})) + "\nnot json"
        self.assertEqual(canarito.alert_times(evidence), ([1.0], [2.0]))


class GoogleAlertsHereTest(unittest.TestCase):
    """google_alert_areas.bin, on cities at both sides of borders and coasts."""
    ALERTS = {"San Diego": (32.72, -117.16), "Chula Vista": (32.64, -117.08), "McAllen": (26.20, -98.23), "Seattle": (47.61, -122.33),
              "Buffalo": (42.89, -78.88), "Tecun Uman": (14.68, -92.14), "Corozal": (18.39, -88.39), "Singapore": (1.29, 103.85),
              "Johor Bahru": (1.49, 103.74), "Kuching": (1.55, 110.34), "Dili": (-8.56, 125.57), "Lao Cai": (22.48, 103.97),
              "Belfast": (54.60, -5.93), "Derry": (55.00, -7.32), "Ceuta": (35.89, -5.31), "Khobar": (26.28, 50.21),
              "Honolulu": (21.31, -157.86), "Adak": (51.88, -176.65), "Taveuni": (-16.85, -179.97), "San Andres": (12.58, -81.70),
              "Bogota": (4.71, -74.07), "Buenaventura": (3.88, -77.03), "Manila": (14.60, 120.98), "Istanbul": (41.01, 28.98)}
    NO_ALERTS = {"Tijuana": (32.49, -116.96), "Mexicali": (32.62, -115.45), "Ciudad Juarez": (31.69, -106.42),
                 "Tapachula": (14.90, -92.26), "Cancun": (21.16, -86.85), "Vancouver": (49.28, -123.12), "Toronto": (43.65, -79.38),
                 "Hong Kong": (22.28, 114.16), "Macau": (22.20, 113.54), "Shenzhen": (22.54, 114.06), "Taipei": (25.03, 121.56),
                 "Kinmen": (24.44, 118.32), "Tokyo": (35.68, 139.69), "Yonaguni": (24.46, 122.99), "Busan": (35.18, 129.08),
                 "Batam": (1.12, 104.05), "Kuta": (-8.72, 115.17), "Atambua": (-9.11, 124.89), "Jayapura": (-2.53, 140.72),
                 "Vladivostok": (43.12, 131.89), "Dublin": (53.35, -6.26), "Letterkenny": (54.95, -7.73), "Tangier": (35.77, -5.80),
                 "Laayoune": (27.15, -13.20), "Manama": (26.23, 50.59), "Doha": (25.29, 51.53), "Nauru": (-0.53, 166.93)}
    # In a town that touches the border no side wins, nor at the open sea, nor where Google's page settles nothing.
    UNKNOWN = {"San Ysidro": (32.55, -117.04), "Tijuana centre": (32.53, -117.04), "El Paso centre": (31.76, -106.49),
               "Detroit": (42.33, -83.05), "Windsor": (42.31, -83.04), "Niagara Falls": (43.09, -79.07), "Narva": (59.38, 28.19),
               "Melilla": (35.29, -2.94), "the Pacific": (0, -150), "the date line": (0, 180), "the South Pole": (-90, 0),
               "the North Pole": (90, 0), "north Nicosia": (35.20, 33.36)}

    def test_each_side_of_a_border_or_a_coast_gets_its_own_answer(self):
        for answer, places in (("yes", self.ALERTS), ("no", self.NO_ALERTS), ("unknown", self.UNKNOWN)):
            for name, place in places.items():
                with self.subTest(name):
                    self.assertEqual(catalogs.google_alerts_at(*place), answer)

    def test_no_country_is_on_both_lists(self):
        self.assertEqual(catalogs.GOOGLE_ALERT_COUNTRIES & catalogs.GOOGLE_NO_ALERT_COUNTRIES, frozenset())

    def test_setup_and_the_morning_message_say_it(self):
        self.assertEqual(canarito.country_note(*self.ALERTS["Bogota"]), "")
        self.assertIn("does not send", canarito.country_note(*self.NO_ALERTS["Tokyo"]))
        self.assertIn("not known", canarito.country_note(*self.UNKNOWN["Detroit"]))
        with tempfile.TemporaryDirectory() as home, mock.patch.object(canarito, "CONFIG_DIR", Path(home)):
            for name, (lat, lon) in (("a", self.NO_ALERTS["Tokyo"]), ("b", self.UNKNOWN["Detroit"]), ("c", self.ALERTS["Bogota"])):
                Path(home, f"{name}.json").write_text(json.dumps({"name": name, "avd": name, "lat": lat, "lon": lon}))
                Path(home, f"{name}.alive").write_text("1000")
                canarito.write_status(name, covered=True)
            lines = canarito.daily_lines(canarito.NOTICES["en"], ["a", "b", "c"], 1000)
        self.assertEqual(lines, ["a: NO ALERTS, Google does not send earthquake alerts in this country",
                                 "b: not known if Google sends earthquake alerts in that place", "c: covered"])


class CatalogFeedTest(unittest.TestCase):
    def serve(self, body):
        urlopen = mock.patch("urllib.request.urlopen").start()
        self.addCleanup(mock.patch.stopall)
        urlopen.return_value.__enter__.return_value.read.return_value = body
        return urlopen

    def test_usgs_and_emsc_ask_an_area_or_the_whole_earth(self):
        urlopen = self.serve(b'{"features": []}')
        since = datetime(2026, 12, 5, tzinfo=timezone.utc)
        for query, area_key in ((catalogs.usgs, "maxradiuskm"), (catalogs.emsc, "maxradius")):
            query(4.711, -74.072, since)
            near = urllib.parse.parse_qs(urllib.parse.urlsplit(urlopen.call_args[0][0].full_url).query)
            query(None, None, since, limit=20000)
            world = urllib.parse.parse_qs(urllib.parse.urlsplit(urlopen.call_args[0][0].full_url).query)
            self.assertIn(area_key, near)
            self.assertNotIn("limit", near)
            self.assertNotIn(area_key, world)
            self.assertEqual(world["limit"], ["20000"])

    def test_an_empty_answer_is_no_quakes_not_a_failure(self):
        # EMSC answers HTTP 204 with no body when nothing matches.
        self.serve(b"")
        self.assertEqual(catalogs.emsc(4.711, -74.072, datetime(2026, 12, 5, tzinfo=timezone.utc)), [])

    def test_sgc_feed_parses_latitude_first_and_skips_other_agencies_and_old_events(self):
        urlopen = self.serve((Path(__file__).parent / "testdata/sgc_five_days_sample.json").read_bytes())
        events = catalogs.sgc(4.711, -74.072, datetime(2026, 12, 5, tzinfo=timezone.utc))
        self.assertTrue(urlopen.call_args[0][0].get_header("User-agent").startswith("Mozilla/"))
        self.assertEqual([e["id"] for e in events], ["SGC2026ydeafj", "SGC2026yddiet"])
        self.assertEqual(events[0]["source"], "SGC")
        self.assertEqual(events[0]["time"], datetime(2026, 12, 8, 15, 47, 30, tzinfo=timezone.utc).timestamp())
        self.assertAlmostEqual(events[0]["lat"], 6.804, places=3)
        self.assertAlmostEqual(events[0]["lon"], -73.063, places=3)
        self.assertEqual(events[0]["mag"], 2.3)

    def test_an_empty_sgc_feed_is_a_failure_not_silence(self):
        self.serve(b"")
        events, failed = catalogs.fetch_events(4.711, -74.072, catalogs.catalogs_for(4.711, -74.072), time.time())
        self.assertEqual(len(failed), 1)
        self.assertEqual(events, [])
        self.assertTrue(failed[0].startswith("sgc"), failed)

    def sgc_answers(self, *answers):
        urlopen = self.serve((Path(__file__).parent / "testdata/sgc_five_days_sample.json").read_bytes())
        urlopen.side_effect = [urlopen.return_value if answer == 200 else
                               urllib.error.HTTPError("https://archive.sgc.gov.co", answer, "Forbidden", {}, None)
                               for answer in answers]
        sleep = mock.patch("time.sleep").start()
        return lambda: catalogs.sgc(4.711, -74.072, datetime(2026, 12, 5, tzinfo=timezone.utc)), sleep

    def test_a_stray_sgc_refusal_is_retried_once_after_a_pause(self):
        sgc, sleep = self.sgc_answers(403, 200)
        self.assertEqual(len(sgc()), 2)
        sleep.assert_called_once_with(catalogs.SGC_RETRY_S)

    def test_two_sgc_refusals_in_a_row_are_a_failure(self):
        sgc, _ = self.sgc_answers(403, 403, 200)
        with self.assertRaises(urllib.error.HTTPError):
            sgc()


class FollowingReceptorTest(unittest.TestCase):
    HOME = [("casa", 4.71, -74.07)]

    def setUp(self):
        self.now = 0.0
        self.follower = canarito.Follower(self.HOME, clock=lambda: self.now)

    def test_reads_owntracks_and_plain_positions_rounded_to_about_a_kilometer(self):
        self.assertEqual(canarito.parse_position('{"_type":"location","lat":4.711234,"lon":-74.072987,"tst":1}'), (4.71, -74.07))
        self.assertEqual(canarito.parse_position('{"lat":-33.4489,"lon":-70.6693}'), (-33.45, -70.67))
        self.assertIsNone(canarito.parse_position('{"_type":"status","android":{}}'))
        for bad in ('[1,2]', '{"lat":"4.7","lon":-74}', '{"lat":true,"lon":1}', '{"lat":95,"lon":0}', 'nope'):
            with self.assertRaises(ValueError):
                canarito.parse_position(bad)

    def test_moves_only_after_a_kilometer_and_five_minutes(self):
        self.follower.update(4.90, -74.07)  # about 21 km from home
        self.assertEqual(self.follower.step(), "move")
        self.follower.update(5.00, -74.07)  # 11 km more, but only a minute later
        self.now += 60
        self.assertIsNone(self.follower.step())
        self.now += canarito.MOVE_EVERY_S
        self.assertEqual(self.follower.step(), "move")
        self.follower.update(5.005, -74.07)  # 0.6 km more, long after
        self.now += canarito.MOVE_EVERY_S * 3
        self.assertIsNone(self.follower.step())

    def test_sleeps_after_half_an_hour_home_and_wakes_when_leaving(self):
        self.follower.update(4.72, -74.07)  # 1 km from home
        self.follower.step()
        self.now += canarito.ASLEEP_AFTER_S - 1
        self.assertNotEqual(self.follower.step(), "sleep")
        self.now += 1
        self.assertEqual(self.follower.step(), "sleep")
        self.assertEqual(self.follower.near, "casa")
        self.follower.update(4.73, -74.07)  # still home
        self.assertIsNone(self.follower.step())
        self.follower.update(4.80, -74.07)  # 10 km away
        self.assertEqual(self.follower.step(), "wake")
        self.assertEqual(self.follower.applied, (4.80, -74.07))

    def test_never_sleeps_on_a_home_receptor_that_cannot_get_alerts(self):
        # 9-oct-2026: a phone slept on "casa" while casa had no AEA, and a M8 quake went unheard.
        home_ok = {"casa": False}
        follower = canarito.Follower(self.HOME, clock=lambda: self.now, home_covered=lambda name: home_ok[name])
        follower.update(4.72, -74.07)
        follower.step()
        self.now += canarito.ASLEEP_AFTER_S * 3
        self.assertNotEqual(follower.step(), "sleep")
        home_ok["casa"] = True
        follower.step()
        self.now += canarito.ASLEEP_AFTER_S
        self.assertEqual(follower.step(), "sleep")
        home_ok["casa"] = False
        self.assertEqual(follower.step(), "wake")

    def test_home_coverage_comes_from_the_fixed_receptor_status_and_missing_means_no(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.object(canarito, "CONFIG_DIR", Path(home)):
            self.assertFalse(canarito.home_covered("casa"))
            Path(home, "casa.status.json").write_text(json.dumps({"covered": True}))
            self.assertTrue(canarito.home_covered("casa"))
            Path(home, "casa.status.json").write_text(json.dumps({"covered": False}))
            self.assertFalse(canarito.home_covered("casa"))
            Path(home, "casa.status.json").write_text("garbage")
            self.assertFalse(canarito.home_covered("casa"))

    def test_a_short_stop_at_home_does_not_put_it_to_sleep(self):
        self.follower.update(4.71, -74.07)
        self.follower.step()
        self.now += 600
        self.follower.update(4.90, -74.07)
        self.follower.step()
        self.now += canarito.ASLEEP_AFTER_S
        self.assertNotEqual(self.follower.step(), "sleep")

    def test_home_receptor_also_sends_to_people_sleeping_near_it(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.object(canarito, "CONFIG_DIR", Path(home)):
            Path(home, "ana.status.json").write_text(json.dumps({"asleep": True, "relay_by": "casa", "notify_url": "https://ntfy.sh/ana"}))
            Path(home, "luis.status.json").write_text(json.dumps({"asleep": False, "relay_by": None, "notify_url": "https://ntfy.sh/luis"}))
            Path(home, "eva.status.json").write_text(json.dumps({"asleep": True, "relay_by": "finca", "notify_url": "https://ntfy.sh/eva"}))
            self.assertEqual(canarito.sleeping_neighbours("casa"), ["https://ntfy.sh/ana"])
            Path(home, "casa.json").write_text(json.dumps({"name": "casa", "avd": "a", "lat": 4.7, "lon": -74.1, "port": 5554}))
            Path(home, "ana.json").write_text(json.dumps({"name": "ana", "avd": "b", "lat": 4.7, "lon": -74.1, "port": 5556, "follow": True}))
            self.assertEqual(canarito.fixed_receptors(), [("casa", 4.7, -74.1)])
            self.assertEqual(canarito.free_port(), 5558)
        relay = json.loads(canarito.relay_config(CONFIG, ["https://ntfy.sh/b", "https://ntfy.sh/a"]))
        self.assertEqual(relay["extra_urls"], ["https://ntfy.sh/a", "https://ntfy.sh/b"])
        self.assertNotIn("extra_urls", json.loads(canarito.relay_config(CONFIG)))

    def test_a_just_woken_receptor_is_still_sent_alerts_until_it_can_get_them(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.object(canarito, "CONFIG_DIR", Path(home)):
            canarito.write_status("sebastian", asleep=False, covered=False, relay_by="novia",
                                  notify_url="https://ntfy.sh/s")
            self.assertEqual(canarito.sleeping_neighbours("novia"), ["https://ntfy.sh/s"])
            canarito.write_status("sebastian", covered=True, relay_by=None)
            self.assertEqual(canarito.sleeping_neighbours("novia"), [])
            self.assertEqual(canarito.read_status("sebastian")["notify_url"], "https://ntfy.sh/s")

    def test_people_sleep_only_on_awake_receptors_of_names_before_theirs(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.object(canarito, "CONFIG_DIR", Path(home)):
            canarito.write_status("ana", follow=True, asleep=False, position=[4.60, -74.08])
            canarito.write_status("beto", follow=True, asleep=True, position=[4.60, -74.08])
            canarito.write_status("zoe", follow=True, asleep=False, position=[4.60, -74.08])
            self.assertEqual(canarito.sleep_hosts("carla"), [("ana", 4.60, -74.08)])
            self.assertEqual(canarito.sleep_hosts("ana"), [])

    def test_a_receptor_someone_sleeps_on_stays_awake(self):
        follower = canarito.Follower(self.HOME, clock=lambda: self.now, can_sleep=lambda: False)
        follower.update(4.72, -74.07)
        follower.step()
        self.now += canarito.ASLEEP_AFTER_S * 3
        self.assertIsNone(follower.step())
        self.assertFalse(follower.asleep)

    def test_a_receptor_that_cannot_get_alerts_falls_back_to_the_nearest_one_that_can(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.object(canarito, "CONFIG_DIR", Path(home)):
            for name, lat in (("ana", 4.60), ("beto", 3.16), ("carla", 4.70)):
                Path(home, f"{name}.json").write_text(json.dumps({"name": name, "avd": name, "lat": lat, "lon": -74.1}))
            canarito.write_status("ana", covered=False)
            canarito.write_status("beto", covered=True)
            canarito.write_status("carla", covered=True)
            self.assertEqual(canarito.fallback_host("ana", (4.60, -74.1), None), "carla")
            self.assertEqual(canarito.fallback_host("ana", (4.60, -74.1), "beto"), "beto")
            canarito.write_status("carla", covered=False)
            self.assertEqual(canarito.fallback_host("ana", (4.60, -74.1), "carla"), "beto")
            canarito.write_status("beto", covered=False)
            self.assertIsNone(canarito.fallback_host("ana", (4.60, -74.1), "beto"))

    def test_reboots_only_while_every_other_awake_receptor_can_get_alerts(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.object(canarito, "CONFIG_DIR", Path(home)):
            for name in ("ana", "beto", "carla"):
                Path(home, f"{name}.json").write_text(json.dumps({"name": name, "avd": name, "lat": 6, "lon": -75}))
            canarito.write_status("beto", covered=True)
            canarito.write_status("carla", covered=False, asleep=True)
            self.assertTrue(canarito.others_covered("ana"))
            canarito.write_status("beto", covered=False)
            self.assertFalse(canarito.others_covered("ana"))

    def test_each_emulator_process_is_told_apart_from_the_others(self):
        with mock.patch.object(canarito, "sdk_tool", return_value="adb"):
            five = canarito.Emulator({"avd": "canarito-ana", "port": 5554, "lat": 1, "lon": 1})
            fifty = canarito.Emulator({"avd": "canarito-ana2", "port": 5556, "lat": 1, "lon": 1})
        started_as = "qemu -avd canarito-ana2 -port 5556 -no-window"
        self.assertIn(fifty.process_pattern(), started_as)
        self.assertNotIn(five.process_pattern(), started_as)

    def test_a_receptor_about_to_go_down_wakes_its_sleepers_and_still_sends_until_they_can(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.object(canarito, "CONFIG_DIR", Path(home)):
            for name in ("ana", "beto"):
                Path(home, f"{name}.json").write_text(json.dumps({"name": name, "avd": name, "lat": 6, "lon": -75}))
            canarito.write_status("ana", covered=True, draining=True)
            canarito.write_status("beto", covered=False, asleep=True, relay_by="ana", notify_url="https://ntfy.sh/b")
            self.assertFalse(canarito.home_covered("ana"))
            self.assertEqual(canarito.fallback_host("beto", (6, -75), "ana"), "ana")
            self.assertFalse(canarito.safe_to_stop("ana"))
            canarito.write_status("beto", asleep=False)
            self.assertFalse(canarito.safe_to_stop("ana"))
            canarito.write_status("beto", covered=True, relay_by=None)
            self.assertTrue(canarito.safe_to_stop("ana"))

    def test_owntracks_link_carries_the_location_link(self):
        import urllib.parse
        link = canarito.owntracks_link("https://ntfy.sh/canarito-where-x?cache=no", "ana")
        self.assertTrue(link.startswith("owntracks:///config?inline="))
        settings = json.loads(base64.b64decode(urllib.parse.unquote(link.split("inline=", 1)[1])))
        self.assertEqual(settings["url"], "https://ntfy.sh/canarito-where-x?cache=no")
        self.assertEqual(settings["mode"], 3)


class FakeRelay:
    """Stands in for the relay: answers per handle from a script, and remembers what it was sent."""

    def __init__(self, answers, max_handles=None, checks=()):
        self.answers = list(answers)
        self.url, self.server_id = "https://relay.example.org", "a1" * 16
        self.pushes = []
        self.max_handles = max_handles  # an old relay refuses a body over 4 KB, about 18 handles
        self.checks = list(checks)

    def check(self):
        outcome = self.checks.pop(0) if self.checks else None
        if outcome:
            raise appserver.RelayError(outcome)

    def wake(self, handles):
        return self.push(handles, None)

    def push(self, handles, alert, critical=False):
        if self.max_handles and len(handles) > self.max_handles:
            raise appserver.RelayError("relay answered 413 too_large")
        self.pushes.append((list(handles), alert))
        answer = self.answers.pop(0) if self.answers else "sent"
        if isinstance(answer, Exception):
            raise answer
        return [{"status": answer} if isinstance(answer, str) else answer for _ in handles]


class AppTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.config_dir = Path(self.folder.name)
        patcher = mock.patch.object(canarito, "CONFIG_DIR", self.config_dir)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.devices = appserver.Devices(self.config_dir)
        self.now = 1_000_000.0
        self.sent = []
        self.health = canarito.Health({"name": "sebastian", "language": "es"},
                                      lambda audience, text, priority: self.sent.append((audience, text)),
                                      clock=lambda: self.now)

    def pair_phone(self, handle="handle-1", name="iPhone"):
        secret = self.devices.new_pairing("sebastian", self.now)
        return self.devices.pair(secret, handle, name, self.now)

    # --- pairing and the HTTP side
    def serve(self, relay=None):
        import threading
        import urllib.request
        (self.config_dir / "sebastian.json").write_text(json.dumps({**CONFIG, "name": "sebastian", "avd": "x", "follow": True}))
        server = appserver.make_server("127.0.0.1", 0, self.devices, lambda: relay, canarito.app_status,
                                       canarito.receptor_language, canarito.save_app_position,
                                       canarito.parse_position, clock=lambda: self.now)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_address[1]}"

        def call(method, path, body=None, key=None):
            headers = {"Authorization": f"Bearer {key}"} if key else {}
            request = urllib.request.Request(base + path, method=method, headers=headers,
                                             data=json.dumps(body).encode() if body is not None else None)
            try:
                with urllib.request.urlopen(request) as response:
                    text = response.read()
                    return response.status, json.loads(text) if text else None
            except urllib.error.HTTPError as error:
                return error.code, json.loads(error.read())
        return call

    def test_a_secret_pairs_one_phone_once_and_only_in_time(self):
        call = self.serve()
        secret = self.devices.new_pairing("sebastian", self.now)
        status, paired = call("POST", "/v1/pair", {"secret": secret, "handle": "h1", "name": "iPhone"})
        self.assertEqual((status, paired["receptor"], paired["language"]), (200, "sebastian", "es"))
        self.assertEqual(call("POST", "/v1/pair", {"secret": secret, "handle": "h2"})[1], {"error": "bad_secret"})
        self.assertEqual(call("POST", "/v1/pair", {"secret": "nope", "handle": "h2"})[0], 403)
        late = self.devices.new_pairing("sebastian", self.now)
        self.now += appserver.PAIRING_TTL_S + 1
        self.assertEqual(call("POST", "/v1/pair", {"secret": late, "handle": "h3"})[0], 403)
        self.assertEqual(call("POST", "/v1/pair", {"handle": "h3"})[0], 400)
        # Keys are stored hashed.
        self.assertNotIn(paired["device_key"], (self.config_dir / "devices.json").read_text())

    def test_position_is_rounded_saved_for_the_receptor_and_rate_limited(self):
        call = self.serve()
        key = self.pair_phone()["device_key"]
        self.assertEqual(call("POST", "/v1/position", {"lat": 4.711234, "lon": -74.072987}, key)[0], 204)
        lat, lon, _ = canarito.read_app_position("sebastian")
        self.assertEqual((lat, lon), (4.71, -74.07))
        self.assertEqual(call("POST", "/v1/position", {"lat": 5, "lon": -74}, key)[1], {"error": "slow_down"})
        self.now += appserver.POSITION_EVERY_S
        self.assertEqual(call("POST", "/v1/position", {"lat": 95, "lon": 0}, key)[0], 400)
        self.assertEqual(call("POST", "/v1/position", {"lat": 5, "lon": -74})[0], 401)
        self.assertEqual(call("POST", "/v1/position", {"lat": 5, "lon": -74}, "wrong")[0], 401)

    def test_status_says_covered_only_when_the_receptor_is_up_and_covered(self):
        call = self.serve()
        key = self.pair_phone()["device_key"]
        self.assertEqual(call("GET", "/v1/status", key=key)[1],
                         {"receptor": "sebastian", "covered": False, "alerts_here": "yes", "listening": False, "receptor_up": False,
                          "relay_ok": True, "following": True})
        canarito.alive_path("sebastian").write_text(str(time.time()))
        canarito.write_status("sebastian", covered=True)
        canarito.set_relay_ok("sebastian", False)
        self.assertEqual(call("GET", "/v1/status", key=key)[1],
                         {"receptor": "sebastian", "covered": True, "alerts_here": "yes", "listening": True, "receptor_up": True,
                          "relay_ok": False, "following": True})

    def test_at_a_border_a_receptor_that_does_not_hear_says_so_and_one_that_hears_does_not(self):
        call = self.serve()
        key = self.pair_phone()["device_key"]
        config = {**CONFIG, "name": "sebastian", "avd": "x", "lat": 42.33, "lon": -83.05}  # Detroit
        (self.config_dir / "sebastian.json").write_text(json.dumps(config))
        canarito.alive_path("sebastian").write_text(str(time.time()))
        for hears in (False, True):
            with self.subTest(hears=hears):
                canarito.write_status("sebastian", covered=hears)
                status = call("GET", "/v1/status", key=key)[1]
                self.assertEqual({field: status[field] for field in ("alerts_here", "listening", "receptor_up", "covered")},
                                 {"alerts_here": "unknown", "listening": hears, "receptor_up": True, "covered": False})

    def test_a_phone_can_change_its_token_and_leave(self):
        call = self.serve()
        paired = self.pair_phone()
        self.assertEqual(call("PUT", "/v1/device", {"handle": "new"}, paired["device_key"])[0], 204)
        self.assertEqual(self.devices.handles_for("sebastian"), {paired["device_id"]: "new"})
        self.assertEqual(call("DELETE", "/v1/device", key=paired["device_key"])[0], 204)
        self.assertEqual(self.devices.handles_for("sebastian"), {})
        self.assertEqual(call("GET", "/v1/status", key=paired["device_key"])[0], 401)

    def test_test_push_goes_to_that_phone_once_per_ten_minutes_and_a_relay_failure_shows(self):
        relay = FakeRelay(["sent", "failed"])
        call = self.serve(relay)
        key = self.pair_phone()["device_key"]
        self.assertEqual(call("POST", "/v1/test", key=key)[0], 204)
        handles, alert = relay.pushes[0]
        self.assertEqual((handles, alert["test"], alert["lang"]), (["handle-1"], True, "es"))
        self.assertEqual(call("POST", "/v1/test", key=key)[1], {"error": "slow_down"})
        self.now += appserver.TEST_EVERY_S
        self.assertEqual(call("POST", "/v1/test", key=key)[1], {"error": "relay_failed"})

    def test_no_relay_makes_the_test_fail_loud(self):
        call = self.serve(None)
        self.assertEqual(call("POST", "/v1/test", key=self.pair_phone()["device_key"])[1], {"error": "relay_failed"})

    # --- the QR
    def test_the_qr_url_carries_what_the_app_needs_and_the_code_draws(self):
        import urllib.parse
        relay = FakeRelay([])
        url = appserver.pairing_url("https://canarito.example.org", "s" * 32, relay)
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        self.assertEqual(url.split("?")[0], "canarito://pair")
        self.assertEqual({key: value[0] for key, value in query.items()},
                         {"v": "1", "server": "https://canarito.example.org", "secret": "s" * 32,
                          "relay": "https://relay.example.org", "sid": "a1" * 16})
        modules = qr.encode(url)
        self.assertEqual(len(modules), len(modules[0]))
        self.assertTrue(all(modules[0][:7]) and all(modules[6][:7]))  # finder pattern, top left
        self.assertEqual(qr.png(modules)[:8], b"\x89PNG\r\n\x1a\n")
        with self.assertRaises(ValueError):
            qr.encode("x" * 400)

    def test_pair_command_writes_the_png_with_a_private_mode_and_burns_nothing_without_a_relay(self):
        (self.config_dir / "sebastian.json").write_text(json.dumps({**CONFIG, "name": "sebastian", "avd": "x"}))
        with self.assertRaises(SystemExit):
            canarito.main(["pair", "--name", "sebastian", "--server-url", "http://example.org"])
        with self.assertRaises(SystemExit) as no_relay:
            canarito.main(["pair", "--name", "sebastian", "--server-url", "https://canarito.example.org"])
        self.assertIn("relay", str(no_relay.exception))
        self.assertEqual(self.devices.snapshot()["pairings"], {})
        (self.config_dir / "relay-server.json").write_text(json.dumps(
            {"url": "https://relay.example.org", "server_id": "a1" * 16, "server_key": "b2" * 32}))
        with mock.patch("builtins.print"):
            canarito.main(["pair", "--name", "sebastian"])
        self.assertEqual(len(self.devices.snapshot()["pairings"]), 1)
        self.assertEqual((self.config_dir / "pair-sebastian.png").stat().st_mode & 0o777, 0o600)

    # --- demo mode (App Review)
    def test_demo_code_is_off_by_default_and_a_normal_secret_stays_single_use(self):
        self.assertEqual(self.devices.snapshot()["pairings"], {})
        secret = self.devices.new_pairing("sebastian", self.now)
        self.assertIsNotNone(self.devices.pair(secret, "h", "a", self.now))
        self.assertIsNone(self.devices.pair(secret, "h", "a", self.now))

    def test_demo_code_pairs_many_phones_never_expires_and_new_one_replaces_old(self):
        secret = self.devices.new_pairing("sebastian", self.now, demo=True)
        later = self.now + 365 * 86400
        self.assertIsNotNone(self.devices.pair(secret, "h1", "a", later))
        self.assertIsNotNone(self.devices.pair(secret, "h2", "b", later))
        newer = self.devices.new_pairing("sebastian", self.now, demo=True)
        self.assertIsNone(self.devices.pair(secret, "h3", "c", later))
        self.assertIsNotNone(self.devices.pair(newer, "h3", "c", later))
        normal = self.devices.new_pairing("sebastian", self.now)
        self.assertIsNotNone(self.devices.pair(newer, "h4", "d", later), "a normal pairing keeps the demo code")
        self.assertIsNotNone(self.devices.pair(normal, "h5", "e", self.now))

    def test_demo_phones_get_test_pushes_only_and_cannot_move_a_receptor(self):
        relay = FakeRelay(["sent", "sent"])
        call = self.serve(relay)
        real = self.pair_phone("real-handle")
        demo = self.devices.pair(self.devices.new_pairing("sebastian", self.now, demo=True), "demo-handle", "Reviewer", self.now)
        self.assertEqual(self.devices.handles_for("sebastian"), {real["device_id"]: "real-handle"})
        self.deliver(relay)
        self.assertEqual(relay.pushes[0][0], ["real-handle"])
        self.assertEqual(call("POST", "/v1/test", key=demo["device_key"])[0], 204)
        self.assertEqual(relay.pushes[1][0], ["demo-handle"])
        self.now += appserver.DEMO_TEST_EVERY_S
        self.assertEqual(call("POST", "/v1/test", key=demo["device_key"])[0], 204)
        self.assertEqual(call("POST", "/v1/position", {"lat": 4.7, "lon": -74.1}, demo["device_key"])[0], 204)
        self.assertIsNone(canarito.read_app_position("sebastian"))
        self.assertEqual(call("GET", "/v1/status", key=demo["device_key"])[1]["covered"], True)

    def test_turning_demo_off_removes_its_phones_and_the_code_but_not_real_phones(self):
        secret = self.devices.new_pairing("sebastian", self.now, demo=True)
        demo = self.devices.pair(secret, "h", "Reviewer", self.now)
        real = self.pair_phone()
        self.assertEqual(self.devices.end_demo(), 1)
        self.assertIsNone(self.devices.by_key(demo["device_key"]))
        self.assertIsNotNone(self.devices.by_key(real["device_key"]))
        self.assertIsNone(self.devices.pair(secret, "h", "x", self.now))

    def test_demo_devices_are_capped(self):
        secret = self.devices.new_pairing("sebastian", self.now, demo=True)
        for number in range(appserver.MAX_DEMO_DEVICES + 5):
            self.devices.pair(secret, "h", "x", self.now + number)
        self.assertEqual(sum(1 for d in self.devices.snapshot()["devices"].values() if d.get("demo")),
                         appserver.MAX_DEMO_DEVICES)

    def test_pair_command_demo_and_off(self):
        (self.config_dir / "sebastian.json").write_text(json.dumps({**CONFIG, "name": "sebastian", "avd": "x"}))
        (self.config_dir / "relay-server.json").write_text(json.dumps(
            {"url": "https://relay.example.org", "server_id": "a1" * 16, "server_key": "b2" * 32}))
        with mock.patch("builtins.print") as shown:
            canarito.main(["pair", "--name", "sebastian", "--server-url", "https://canarito.example.org", "--demo"])
            self.assertIn("--demo-off", " ".join(str(call.args[0]) for call in shown.call_args_list))
        self.assertTrue(next(iter(self.devices.snapshot()["pairings"].values()))["demo"])
        self.assertEqual((self.config_dir / "pair-sebastian-demo.png").stat().st_mode & 0o777, 0o600)
        with mock.patch("builtins.print"):
            canarito.main(["pair", "--name", "sebastian", "--demo-off"])
        self.assertEqual(self.devices.snapshot()["pairings"], {})

    # --- alerts to the relay
    def test_only_the_urgent_alert_becomes_a_push_with_magnitude_and_late(self):
        event = {"event": "message", "id": "e1", "time": 1000, "priority": 5, "title": "Alerta de sismo",
                 "message": "Sismo M5.4 cerca de tu zona. Protégete ahora."}
        alert = appserver.alert_from_event(event, "sebastian", "es", 1010)
        self.assertEqual(alert, {"id": "e1", "receptor": "sebastian", "lang": "es", "title": "Alerta de sismo",
                                 "body": event["message"], "sent_at": 1000, "magnitude": 5.4})
        self.assertTrue(appserver.alert_from_event(event, "sebastian", "es", 1061)["late"])
        for quiet in ({**event, "priority": 4}, {**event, "priority": None}, {**event, "event": "open"}):
            self.assertIsNone(appserver.alert_from_event(quiet, "sebastian", "es", 1010))

    def deliver(self, relay, sent_at=None):
        flags = []
        sleeps = []

        def sleep(seconds):
            sleeps.append(seconds)
            self.now += seconds
        alert = {"id": "e1", "receptor": "sebastian", "sent_at": sent_at or self.now}
        appserver.deliver_alert(self.devices, lambda: relay, self.health, "sebastian", alert, flags.append,
                                clock=lambda: self.now, sleep=sleep)
        return flags, sleeps

    def test_alert_reaches_every_phone_of_the_receptor_and_not_another_one(self):
        self.pair_phone("h1")
        self.pair_phone("h2")
        other = self.devices.pair(self.devices.new_pairing("novia", self.now), "h3", "x", self.now)
        relay = FakeRelay(["sent"])
        flags, _ = self.deliver(relay)
        self.assertEqual(sorted(relay.pushes[0][0]), ["h1", "h2"])
        self.assertEqual((flags, self.sent), ([True], []))
        self.assertIn(other["device_id"], self.devices.snapshot()["devices"])

    def test_a_relay_that_fails_is_told_to_the_admin_retried_and_cleared_when_it_works(self):
        self.pair_phone()
        flags, sleeps = self.deliver(FakeRelay([appserver.RelayError("relay answered 502"), "failed", "sent"]))
        self.assertEqual(flags, [False, False, True])
        self.assertEqual(len(sleeps), 2)
        self.assertEqual(len(self.sent), 2)  # one "relay down", one "relay ok", not one per retry
        self.assertIn("502", self.sent[0][1])
        self.assertEqual(self.sent[0][0], "admin")
        self.assertIn("vuelven a salir", self.sent[1][1])

    def test_an_alert_that_never_gets_through_ends_with_a_notice_and_stops_when_too_old(self):
        self.pair_phone()
        relay = FakeRelay([appserver.RelayError("relay not reachable")] * 100)
        flags, sleeps = self.deliver(relay)
        self.assertLessEqual(len(sleeps) * appserver.RETRY_EVERY_S, appserver.ALERT_TTL_S + appserver.RETRY_EVERY_S)
        self.assertEqual(set(flags), {False})
        self.assertIn("1 celular", self.sent[-1][1])

    def test_no_relay_configured_is_loud(self):
        self.pair_phone()
        flags, _ = self.deliver(None)
        self.assertEqual(flags[0], False)
        self.assertIn("pair --relay-url", self.sent[0][1])

    def test_a_dead_token_removes_the_phone_and_tells_the_admin_once(self):
        paired = self.pair_phone(name="Ana's iPhone")
        flags, _ = self.deliver(FakeRelay(["gone"]))
        self.assertEqual(self.devices.handles_for("sebastian"), {})
        self.assertEqual(len(self.sent), 1)
        self.assertIn("Ana's iPhone", self.sent[0][1])
        self.assertEqual(flags, [True])

    def test_a_receptor_without_phones_never_calls_the_relay(self):
        relay = FakeRelay([])
        self.deliver(relay)
        self.assertEqual(relay.pushes, [])

    def test_a_drill_is_marked_reaches_only_that_receptors_phones_and_is_rate_limited(self):
        self.pair_phone("h1")
        self.devices.pair(self.devices.new_pairing("novia", self.now), "h3", "x", self.now)
        demo = self.devices.pair(self.devices.new_pairing("sebastian", self.now, demo=True), "hd", "review", self.now)
        for language, marker in (("es", "SIMULACRO"), ("en", "DRILL")):
            alert = appserver.drill_alert("sebastian", language, self.now)
            self.assertTrue(alert["drill"] and not alert.get("test"))
            self.assertIn(marker, alert["title"])
            self.assertTrue(alert["body"].startswith(marker))
            self.assertNotEqual(alert["id"], appserver.drill_alert("sebastian", language, self.now)["id"])
        relay = FakeRelay(["sent"])
        appserver.deliver_alert(self.devices, lambda: relay, self.health, "sebastian", alert,
                                lambda ok: None, clock=lambda: self.now, sleep=lambda s: None)
        self.assertEqual(relay.pushes[0][0], ["h1"])  # not novia's phone, not the demo phone
        self.assertIn(demo["device_id"], self.devices.snapshot()["devices"])
        stamp = self.config_dir / "sebastian.drill-at"
        self.assertEqual(appserver.drill_wait(stamp, self.now), 0)
        self.assertGreater(appserver.drill_wait(stamp, self.now + 60), 0)
        self.assertEqual(appserver.drill_wait(stamp, self.now + appserver.DRILL_EVERY_S), 0)

    def test_drill_command_pushes_once_and_refuses_a_second_one(self):
        self.pair_phone("h1")
        relay = FakeRelay(["sent"])
        config = {"name": "sebastian", "language": "en", "notify_url": "https://ntfy.example/x"}
        with mock.patch.object(canarito, "load_config", return_value=config), \
                mock.patch.object(appserver, "load_relay", return_value=relay), \
                mock.patch.object(canarito, "post_notice") as notice:
            canarito.main(["drill", "--name", "sebastian"])
            with self.assertRaises(SystemExit):
                canarito.main(["drill", "--name", "sebastian"])
        self.assertEqual(len(relay.pushes), 1)
        self.assertEqual(relay.pushes[0][1]["title"], "Canarito DRILL")
        notice.assert_not_called()  # nothing went to the receptor's family link

    def test_twenty_phones_all_get_the_alert_through_a_relay_that_refuses_big_requests(self):
        for number in range(20):
            self.pair_phone(f"h{number}")
        relay = FakeRelay([], max_handles=18)
        flags, sleeps = self.deliver(relay)
        self.assertEqual([len(handles) for handles, _ in relay.pushes], [15, 5])
        self.assertEqual(sorted(h for handles, _ in relay.pushes for h in handles), sorted(f"h{n}" for n in range(20)))
        self.assertEqual((flags, sleeps, self.sent), ([True], [], []))

    def test_one_chunk_failing_is_loud_and_only_that_chunk_is_retried(self):
        for number in range(20):
            self.pair_phone(f"h{number:02d}")
        relay = FakeRelay([appserver.RelayError("relay answered 502"), "sent", "sent"])
        flags, sleeps = self.deliver(relay)
        self.assertIn("502", self.sent[0][1])
        self.assertEqual(flags, [False, True])
        self.assertEqual(len(sleeps), 1)
        first_try, second_chunk, retry = (handles for handles, _ in relay.pushes)
        self.assertEqual(len(second_chunk), 5)
        self.assertEqual(sorted(retry), sorted(h for h in first_try))

    # --- relay checked between alerts
    def check(self, relay, ahead=0):
        flags = []
        appserver.check_relay(self.devices, lambda: relay, self.health, "sebastian", flags.append,
                              clock=lambda: self.now + ahead, sleep=lambda seconds: None)
        return flags

    def test_a_dead_relay_is_found_before_any_alert_and_clears_when_it_is_back(self):
        self.pair_phone()
        flags = self.check(FakeRelay([], checks=["relay not reachable", "relay not reachable"]))
        self.assertEqual(flags, [False])
        self.assertIn("relay not reachable", self.sent[0][1])
        self.assertEqual(self.check(FakeRelay([])), [True])
        self.assertIn("vuelven a salir", self.sent[1][1])

    def test_one_failed_check_is_confirmed_before_it_is_told(self):
        self.pair_phone()
        self.assertEqual(self.check(FakeRelay([], checks=["blip"])), [True])
        self.assertEqual(self.sent, [])

    def test_no_phones_no_check_and_no_relay_with_phones_is_loud(self):
        relay = FakeRelay([], checks=["never used"])
        self.assertEqual(self.check(relay), [])
        self.pair_phone()
        self.assertEqual(self.check(None), [False])
        self.assertIn("pair --relay-url", self.sent[0][1])

    def test_a_recent_failed_push_is_not_cleared_by_a_check_that_cannot_see_apns(self):
        self.pair_phone()
        self.health.push_failed_at = self.now
        self.health.problem("relay", error="apns_403")
        self.assertEqual(self.check(FakeRelay([]), ahead=60), [])
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.check(FakeRelay([]), ahead=appserver.PUSH_FAILURE_MEMORY_S), [True])

    def test_client_check_accepts_only_the_relays_400_bad_request(self):
        import io

        def client(code, body=b""):
            def opener(request, timeout):
                if code == 200:
                    class Ok:
                        def __enter__(self): return self
                        def __exit__(self, *args): return False
                        def read(self): return b"{}"
                    return Ok()
                raise urllib.error.HTTPError(request.full_url, code, "x", {}, io.BytesIO(body))
            return appserver.RelayClient("https://relay.example.org", "a1" * 16, "b2" * 32, opener=opener)
        client(400, b'{"error":"bad_request"}').check()
        for bad in (client(401, b'{"error":"bad_signature"}'), client(502, b'{"error":"apns_unavailable"}'),
                    client(200), client(400, b'{"error":"other"}')):
            with self.assertRaises(appserver.RelayError):
                bad.check()

    def test_request_is_signed_the_way_the_relay_checks_it(self):
        seen = {}

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return b'{"results":[{"status":"sent"}]}'

        def opener(request, timeout):
            seen.update(url=request.full_url, headers={k.lower(): v for k, v in request.header_items()}, body=request.data.decode())
            return Response()
        client = appserver.RelayClient("https://relay.example.org/", "a1" * 16, "b2" * 32, clock=lambda: 1_791_650_000, opener=opener)
        self.assertEqual(client.push(["h"], {"id": "x"}), [{"status": "sent"}])
        expected = hmac.new(bytes.fromhex("b2" * 32), ("1791650000\n" + seen["body"]).encode(), "sha256").hexdigest()
        self.assertEqual(seen["headers"]["x-canarito-signature"], expected)
        self.assertEqual((seen["url"], seen["headers"]["x-canarito-server"], seen["headers"]["x-canarito-timestamp"]),
                         ("https://relay.example.org/v1/push", "a1" * 16, "1791650000"))
        self.assertEqual(client.wake(["h"]), [{"status": "sent"}])
        self.assertEqual(json.loads(seen["body"]), {"handles": ["h"], "wake": True})  # no alert, no text


class ReliabilityTest(unittest.TestCase):
    """The rules of docs/app-contract.md section 4d, with the clock faked: one look a minute, as both servers do."""
    MINUTE, HOUR, DAY = 60, 3600, 86400

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = appserver.ReliabilityFiles(Path(folder.name) / "r.json", Path(folder.name) / "p.json")
        self.start = self.now = 1_796_759_526

    def look(self, seconds, kind=None):
        """Looks once a minute for that long, with that problem since the first look."""
        since = self.now
        for _ in range(0, seconds, self.MINUTE):
            appserver.keep_record(self.store, self.now, (kind, since) if kind else None)
            self.now += self.MINUTE

    def week(self):
        return appserver.last_7_days(self.store, self.now)

    def shown(self):
        return [((outage["end"] or self.now) - outage["start"], outage["kind"], outage["counted"]) for outage in self.week()["outages"]]

    def test_no_record_says_nothing_and_a_damaged_one_starts_again_as_new(self):
        self.assertIsNone(self.week())
        self.look(3 * self.DAY)
        self.assertEqual(self.week()["label"], "stable")
        self.store.record_path.write_text("{half a rec")
        self.assertIsNone(self.week())
        self.look(self.HOUR)
        self.assertEqual(self.week()["label"], "new")

    def test_the_record_starts_when_the_server_first_works(self):
        self.look(self.HOUR, "receptor")
        self.assertIsNone(self.week())
        self.look(self.DAY + self.HOUR)
        self.assertEqual((self.week()["since"], self.week()["label"], self.week()["percent_up"]),
                         (self.start + self.HOUR, "stable", 100))

    def test_less_than_a_day_of_record_is_new_whatever_happened(self):
        self.look(self.HOUR)
        for _ in range(4):
            self.look(6 * self.MINUTE, "off")
            self.look(self.HOUR)
        self.assertEqual((self.week()["label"], self.week()["outage_count"]), ("new", 4))
        self.assertLess(self.week()["percent_up"], 99)
        self.now = self.start + self.DAY - 1
        self.assertEqual(self.week()["label"], "new")

    def test_an_outage_counts_from_5_minutes_on(self):
        self.look(2 * self.DAY)
        self.look(4 * self.MINUTE, "channel")
        self.look(self.HOUR)
        self.assertEqual((self.week()["percent_up"], self.shown()), (100, []))
        self.look(5 * self.MINUTE, "channel")
        self.assertEqual(self.shown(), [(300, "channel", True)], "still going on")
        self.assertIsNone(self.week()["outages"][0]["end"])
        self.look(self.HOUR)
        self.assertEqual(self.shown(), [(300, "channel", True)])

    def test_under_99_percent_is_unstable_for_as_long_as_the_week_holds_it(self):
        self.look(7 * self.DAY)
        self.look(100 * self.MINUTE, "relay")
        self.look(self.HOUR)
        self.assertEqual((self.week()["label"], self.week()["percent_up"]), ("stable", 99.0))
        self.look(6 * self.MINUTE, "relay")
        self.look(self.HOUR)
        self.assertEqual((self.week()["label"], self.week()["percent_up"]), ("unstable", 98.94))
        self.look(7 * self.DAY)
        self.assertEqual((self.week()["label"], self.week()["percent_up"], self.week()["outages"]), ("stable", 100, []))

    def test_an_outage_older_than_the_window_counts_only_for_its_part_inside(self):
        self.look(self.DAY)
        self.look(self.DAY, "channel")
        self.look(6 * self.DAY + self.DAY // 2)
        self.assertAlmostEqual(self.week()["percent_up"], 100 * 13 / 14, places=1)

    def test_three_outages_in_a_day_are_intermittent_until_a_day_holds_one_or_none(self):
        self.look(2 * self.DAY)
        labels = []
        for _ in range(3):
            self.look(5 * self.MINUTE, "channel")
            self.look(4 * self.HOUR)
            labels.append(self.week()["label"])
        self.assertEqual(labels, ["stable", "stable", "intermittent"])
        last_ended = self.now - 4 * self.HOUR
        second_ended = last_ended - 4 * self.HOUR - 5 * self.MINUTE
        self.look(second_ended + self.DAY - self.now - self.HOUR)
        self.assertEqual(self.week()["label"], "intermittent", "two are left in the last 24 h: it does not jump")
        self.look(2 * self.HOUR)
        self.assertEqual(self.week()["label"], "stable", "one is left")

    def test_the_servers_own_time_off_is_recorded_when_it_is_back(self):
        self.look(3 * self.DAY)
        self.now += 3 * self.HOUR
        self.assertIsNone(self.week()["outages"][0]["end"], "a reader sees it before the server is back")
        self.assertEqual(self.week()["label"], "unstable")
        self.look(self.HOUR)
        ((lasted, kind, counted),) = self.shown()
        self.assertEqual((kind, counted), ("off", True))
        self.assertAlmostEqual(lasted, 3 * self.HOUR, delta=3 * self.MINUTE)

    def test_a_missed_look_or_two_is_not_time_off(self):
        self.look(2 * self.DAY)
        for _ in range(50):
            self.now += 2 * self.MINUTE
            self.look(self.MINUTE)
        self.assertEqual(self.shown(), [])

    def test_off_and_then_starting_is_one_outage(self):
        self.look(2 * self.DAY)
        self.now += 10 * self.MINUTE
        self.look(8 * self.MINUTE, "receptor")
        self.look(self.HOUR)
        ((lasted, kind, _),) = self.shown()
        self.assertEqual(kind, "off")
        self.assertAlmostEqual(lasted, 18 * self.MINUTE, delta=3 * self.MINUTE)

    def test_a_problem_said_to_be_older_than_the_last_good_look_does_not_rewrite_the_past(self):
        # shared.ListenerState answers "since the server first started" when every login row is gone.
        self.look(3 * self.DAY)
        appserver.keep_record(self.store, self.now, ("channel", self.start - 90 * self.DAY))
        self.now += 10 * self.MINUTE
        ((lasted, _, _),) = self.shown()
        self.assertLess(lasted, 20 * self.MINUTE)

    def test_a_planned_reboot_counts_only_past_15_minutes(self):
        self.look(2 * self.DAY)
        for _ in range(4):
            self.look(15 * self.MINUTE, "maintenance")
            self.look(self.HOUR)
        self.assertEqual((self.week()["label"], self.week()["percent_up"]), ("stable", 100))
        self.assertEqual(self.shown(), [(900, "maintenance", False)] * 4)
        self.look(16 * self.MINUTE, "maintenance")
        self.look(self.HOUR)
        self.assertEqual(self.shown()[0], (960, "maintenance", True))
        self.assertLess(self.week()["percent_up"], 100)

    def test_another_cause_during_a_planned_reboot_is_not_excused(self):
        self.look(2 * self.DAY)
        self.look(5 * self.MINUTE, "maintenance")
        self.look(3 * self.MINUTE, "relay")
        self.look(self.HOUR)
        self.assertEqual(self.shown(), [(480, "relay", True)])
        self.look(2 * self.MINUTE, "maintenance")
        self.now += 8 * self.MINUTE
        self.look(self.HOUR)
        self.assertEqual(self.shown()[0][1:], ("off", True))

    def test_the_list_is_newest_first_and_capped_and_the_count_is_not(self):
        self.look(self.DAY)
        for _ in range(60):
            self.look(5 * self.MINUTE, "channel")
            self.look(5 * self.MINUTE)
        week = self.week()
        self.assertEqual((len(week["outages"]), week["outage_count"]), (appserver.MAX_OUTAGES_SHOWN, 60))
        starts = [outage["start"] for outage in week["outages"]]
        self.assertEqual(starts, sorted(starts, reverse=True))
        self.assertGreater(starts[0], self.now - 11 * self.MINUTE)

    def test_the_proof_is_the_newest_and_apart_from_the_label(self):
        self.look(2 * self.DAY)
        self.assertEqual((self.week()["label"], self.week()["proven"]), ("stable", None))
        appserver.keep_proof(self.store, self.now, "alert")
        appserver.keep_proof(self.store, self.now - 60, "canary")
        self.assertEqual(self.week()["proven"], {"at": self.now, "by": "alert"})


class OwnServerReliabilityTest(unittest.TestCase):
    """canarito.run itself over a simulated emulator and a faked clock: what a reboot leaves in the record."""

    class Over(Exception):
        pass

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.now = 1_796_759_526.0
        test = self

        class Time:
            time = staticmethod(lambda: test.now)
            monotonic = staticmethod(lambda: test.now)

            @staticmethod
            def sleep(seconds):
                test.now += seconds
                if test.now >= test.until:
                    raise test.Over

            def __getattr__(self, name):
                return getattr(time, name)

        class Emulator:
            """Answers adb 90 s after a boot starts, finished booting at 180 s, registered with Google after `registers_s`."""
            serial, extra_urls, position = "emulator-5554", [], (4.7, -74.1)

            def __init__(self, config):
                test.emulator = self
                self.boot_at, self.registers_s, self.reboots = test.now, 360, 0

            def uptime_s(self):
                up = test.now - self.boot_at
                return up if up >= 90 else None

            def adb(self, *command, **_):
                assert command == ("reboot",), command
                self.reboots += 1
                self.boot_at = test.now + 5
                return ""

            def booted(self):
                return test.now - self.boot_at >= 180

            def boot_id(self):
                return str(self.boot_at)

            def aea_registered(self):
                return test.now - self.boot_at >= self.registers_s

            process_alive = staticmethod(lambda: True)
            provision = geo_fix = write_relay = stop = kill_process = staticmethod(lambda *_: None)

        self.alert_forwarding = canarito.start_alert_forwarding  # the real one, before `run` gets a fake
        config = {**CONFIG, "avd": "x"}
        (self.folder / "home.json").write_text(json.dumps(config))
        for name, value in (("CONFIG_DIR", self.folder), ("time", Time()), ("Emulator", Emulator), ("log", lambda *_: None),
                            ("load_config", lambda name: config), ("find_apk", lambda apk: None),
                            ("post_notice", lambda *_: True), ("start_alert_forwarding", lambda *_: None),
                            ("start_watchdog", lambda *_: None), ("check_missed", lambda *_: None),
                            ("maybe_daily", lambda *_: None)):
            patcher = mock.patch.object(canarito, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_for(self, seconds):
        """A fresh `canarito.py run` each time, as after a restart of its service."""
        self.until = self.now + seconds
        with self.assertRaises(self.Over):
            canarito.run(mock.Mock(apk=None))

    def week(self):
        return canarito.app_status("home")["last_7_days"]

    def test_the_planned_reboots_of_a_healthy_week_do_not_count(self):
        self.run_for(7 * 86400)
        self.assertEqual(self.emulator.reboots, 9)
        week = self.week()
        self.assertEqual((week["label"], week["percent_up"], week["outage_count"]), ("stable", 100, 9))
        self.assertEqual({(outage["kind"], outage["counted"]) for outage in week["outages"]}, {("maintenance", False)})

    def test_a_planned_reboot_that_takes_too_long_counts(self):
        original = canarito.Emulator.__init__

        def slow_after_the_first(emulator, config):
            original(emulator, config)
            emulator.aea_registered = lambda: self.now - emulator.boot_at >= (360 if not emulator.reboots else 1500)
        with mock.patch.object(canarito.Emulator, "__init__", slow_after_the_first):
            self.run_for(30 * 3600)
        (outage,) = self.week()["outages"]
        self.assertEqual((outage["kind"], outage["counted"]), ("maintenance", True))
        self.assertGreater(outage["end"] - outage["start"], 1500)

    def test_a_reboot_nobody_planned_counts_once(self):
        crash_at = self.now + 22 * 3600
        original = canarito.Emulator.uptime_s

        def crashing(emulator):
            if self.now >= crash_at > emulator.boot_at and not getattr(emulator, "crashed", False):
                emulator.crashed, emulator.boot_at = True, self.now
            return original(emulator)
        with mock.patch.object(canarito.Emulator, "uptime_s", crashing):
            self.run_for(30 * 3600)
        self.assertEqual([(outage["kind"], outage["counted"]) for outage in self.week()["outages"]],
                         [("receptor", True), ("maintenance", False)])

    def test_a_reboot_the_guest_ignores_does_not_excuse_a_later_crash(self):
        crash_at = self.now + 22 * 3600
        original = canarito.Emulator.uptime_s

        def ignored(emulator, *command, **_):
            emulator.reboots += 1
            return ""  # adb answers, and the guest goes on as if nothing was asked

        def crashing(emulator):
            if self.now >= crash_at > emulator.boot_at and not getattr(emulator, "crashed", False):
                emulator.crashed, emulator.boot_at = True, self.now
            return original(emulator)
        with mock.patch.object(canarito.Emulator, "adb", ignored), mock.patch.object(canarito.Emulator, "uptime_s", crashing):
            self.run_for(30 * 3600)
        self.assertGreater(self.emulator.reboots, 1, "asked again while the guest ignored it")
        self.assertEqual([(outage["kind"], outage["counted"]) for outage in self.week()["outages"]], [("receptor", True)])

    def test_run_that_was_off_is_an_outage_and_a_relay_that_fails_too(self):
        self.run_for(17 * 3600)
        self.now += 2 * 3600
        self.assertEqual(self.week()["outages"][0]["kind"], "off")
        self.run_for(3600)
        (off,) = self.week()["outages"]
        self.assertEqual(off["kind"], "off")
        self.assertGreater(off["end"] - off["start"], 2 * 3600)
        canarito.set_relay_ok("home", False)
        keep = mock.Mock()
        for _ in range(12):
            self.now += 30
            canarito.keep_reliability("home", keep, False)
        self.assertEqual(self.week()["outages"][0]["kind"], "relay")

    def test_a_country_without_alerts_is_told_once_and_is_no_outage(self):
        told = []
        config = {**CONFIG, "avd": "x", "lat": 19.43, "lon": -99.13}
        (self.folder / "home.json").write_text(json.dumps(config))
        with mock.patch.object(canarito, "load_config", lambda name: config), \
                mock.patch.object(canarito.Emulator, "position", (19.43, -99.13)), \
                mock.patch.object(canarito, "post_notice", side_effect=lambda link, token, text, priority: told.append((link, text))):
            self.run_for(2 * 86400)
            status = canarito.app_status("home")
        self.assertEqual((status["covered"], status["alerts_here"], status["receptor_up"]), (False, "no", True))
        self.assertEqual([outage["counted"] for outage in status["last_7_days"]["outages"]], [False, False], "its two planned reboots")
        (notice,) = [(link, text) for link, text in told if "país" in text]
        self.assertEqual(notice[0], config.get("admin_url") or config["notify_url"])
        self.assertIn("Google no envía alertas de sismo en el país", notice[1])

    def test_a_real_alert_on_the_link_proves_the_channel_and_a_notice_does_not(self):
        self.run_for(3600)
        received = []
        with mock.patch.object(canarito, "follow_topic", lambda url, token, forward, *_: received.append(forward)), \
                mock.patch.object(appserver, "deliver_alert"), mock.patch.object(appserver, "check_relay"):
            self.until = float("inf")
            with mock.patch.object(canarito.threading, "Thread", self.inline_thread):
                self.alert_forwarding(CONFIG, mock.Mock())
            received[0]({"event": "message", "priority": 4, "id": "n", "time": int(self.now), "message": "Canarito"})
            self.assertIsNone(self.week()["proven"])
            received[0]({"event": "message", "priority": 5, "id": "a", "time": int(self.now), "message": "Sismo M5.4"})
        self.assertEqual(self.week()["proven"], {"at": int(self.now), "by": "alert"})

    @staticmethod
    def inline_thread(target, daemon=None, args=()):
        """Runs what the link's reader does at once; the relay's endless check is left out."""
        return mock.Mock(start=lambda: target(*args) if args else None)

    def test_a_record_of_the_wrong_shape_leaves_the_field_out_and_is_told(self):
        for damaged in ("[]", '{"since": 1}', "7"):
            with self.subTest(damaged=damaged):
                canarito.reliability_files("home").record_path.write_text(damaged)
                status = canarito.app_status("home")
                self.assertNotIn("last_7_days", status)
                self.assertIn("covered", status)
                health = mock.Mock()
                canarito.keep_reliability("home", health, False)
                self.assertEqual(health.problem.call_args.args, ("reliability",))
        canarito.reliability_files("home").record_path.write_text("{}")
        self.assertNotIn("last_7_days", canarito.app_status("home"))
        canarito.write_status("home", covered=True)
        canarito.alive_path("home").write_text(str(self.now))
        canarito.keep_reliability("home", mock.Mock(), False)
        self.assertEqual(self.week()["label"], "new", "an empty one starts again")

    def test_a_record_that_cannot_be_written_is_told_once_and_does_not_stop_the_receptor(self):
        with mock.patch.object(canarito, "post_notice", side_effect=lambda link, token, text, priority: told.append(text)):
            told = []
            with mock.patch.object(appserver.ReliabilityFiles, "write", side_effect=OSError("disk full")):
                self.run_for(3600)
        self.assertEqual([text for text in told if "confiable" in text],
                         ["“home” no puede anotar qué tan confiable ha sido: OSError: disk full. Las alertas no se afectan."])


class WithoutAndroidTest(unittest.TestCase):
    """setup --no-android and its `run` over a fake client that writes the evidence lines the Rust client writes."""

    class Over(Exception):
        pass

    BOGOTA, MEDELLIN = (4.711, -74.072), (6.244, -75.574)

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.now = time.mktime((2026, 12, 22, 7, 0, 0, 0, 0, -1))  # 7:00 here, so the run crosses the 8:00 message
        self.events, self.clients, self.witnesses, self.sent, self.listening, self.covered = [], [], [], [], [], []
        self.receptors = []  # run's ReceptorsWithoutAndroid, for the missed-quake rounds
        self.login_after = [20]  # seconds after its start that each next client logs in; None: never
        self.new_login_after = 20  # seconds from new cells in the file to their login; None: never
        test = self

        class Time:
            time = staticmethod(lambda: test.now)
            monotonic = staticmethod(lambda: test.now)

            @staticmethod
            def sleep(seconds):
                test.now += seconds
                while test.events and test.events[0][0] <= test.now:
                    test.events.pop(0)[1]()
                for client in test.clients + test.witnesses:
                    client.step()
                if test.now >= test.until:
                    raise test.Over

            def __getattr__(self, name):
                return getattr(time, name)

        class Client:
            """canarito-topic listen --cells: logs in to the cells in its cells file, then answers every heartbeat. A
            changed file gets a login of its own for the new cells, 20 s later; the old login stays, as the pool does."""

            def __init__(self, cells_path, identity_set):
                self.cells_path, self.identity_set, self.code, self.started = cells_path, identity_set, None, test.now
                self.login_after, self.heard, self.logins = 20, None, []
                if identity_set == canarito.WITNESS_IDENTITY_SET:
                    test.witnesses.append(self)
                else:
                    self.login_after = test.login_after.pop(0) if test.login_after else 20
                    test.clients.append(self)

            def poll(self):
                return self.code

            def terminate(self):
                self.code = -15

            def write(self, **entry):
                path = canarito.client_home(self.identity_set) / "evidence.jsonl"
                path.parent.mkdir(parents=True, exist_ok=True)
                with open(path, "a") as evidence:
                    evidence.write(json.dumps({"at": test.now, "identity": "id1", **entry}) + "\n")

            def push(self, raw, identity="id1"):
                import topic
                self.write(kind="push", identity=identity, sha="aa", alerts=topic.decode_alerts(raw))

            def step(self):
                if self.code is not None or self.login_after is None or test.now - getattr(self, "looked", -9) < 5:
                    return
                self.looked = test.now  # as often as run looks: reading the file at every tick makes the suite slow
                cells = set(self.cells_path.read_text().split())
                new = cells - {cell for login in self.logins for cell in login}
                if self.heard is None and test.now - self.started >= self.login_after:
                    self.logins.append(cells)
                    self.write(kind="login", topics=[f"ea.{token}" for token in sorted(cells)])
                    self.heard = test.now
                elif self.heard is not None and new:
                    self.new_since = getattr(self, "new_since", None) or test.now
                    if test.new_login_after is not None and test.now - self.new_since >= test.new_login_after:
                        self.logins.append(new)
                        self.write(kind="login", identity=f"id{len(self.logins)}",
                                   topics=[f"ea.{token}" for token in sorted(new)])
                        self.new_since = None
                elif self.heard is not None and test.now - self.heard >= 120:
                    for number in range(1, len(self.logins) + 1):
                        self.write(kind="alive", identity=f"id{number}")
                    self.heard = test.now

        write_status = canarito.write_status

        def recorded(name, **fields):
            if "listening" in fields:
                test.listening.append((test.now, name, fields["listening"]))
            if "covered" in fields:
                test.covered.append(fields["covered"])
            write_status(name, **fields)

        for name, value in (("CONFIG_DIR", self.folder), ("time", Time()), ("log", lambda *_: None),
                            ("start_client", Client), ("boot_time", lambda: None), ("write_status", recorded),
                            ("post_notice", lambda url, token, text, priority="default", click=None:
                             test.sent.append((url, text)) or True)):
            patcher = mock.patch.object(canarito, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.watchdog = mock.patch.object(canarito, "start_watchdog").start()
        mock.patch.object(canarito, "fetch_client").start()  # ClientFetchTest covers the download
        mock.patch.object(canarito, "send_soon", lambda work: work()).start()  # each send in turn, so the test can read it
        mock.patch.object(canarito, "start_relay_check").start()
        mock.patch.object(canarito, "start_missed_check", self.receptors.append).start()
        mock.patch.object(canarito, "post_in_order", lambda url, token, text, priority:
                          canarito.post_notice(url, token, text, priority)).start()  # in order, and at once
        self.relay, self.linked = FakeRelay([]), []
        mock.patch.object(appserver, "load_relay", lambda config_dir: test.relay).start()
        mock.patch.object(appserver.Devices, "handles_for", lambda devices, receptor: {f"{receptor}-phone": f"h-{receptor}"}).start()

        def urlopen(request, timeout=None):
            test.linked.append((request.full_url, dict(request.header_items()), request.data.decode(), test.now))
            return io.BytesIO(b"{}")
        mock.patch("urllib.request.urlopen", urlopen).start()
        self.addCleanup(mock.patch.stopall)
        mock.patch("signal.signal").start()  # the test runner keeps its own SIGTERM
        for name, (lat, lon) in (("casa", self.BOGOTA), ("padres", self.MEDELLIN)):
            with mock.patch("sys.stdout", io.StringIO()):
                canarito.main(["setup", "--no-android", "--name", name, "--lat", str(lat), "--lon", str(lon),
                               "--notify-url", f"https://ntfy.example/{name}", "--admin-url", f"https://ntfy.example/admin-{name}"])

    def run_for(self, seconds):
        self.until = self.now + seconds
        with self.assertRaises(self.Over):
            canarito.main(["run", "--name", "padres"])

    def told(self, url):
        return [text for to, text in self.sent if to == url]

    def test_setup_without_android_needs_no_sdk(self):
        for sends in (True, False):
            output = io.StringIO()
            with mock.patch.object(canarito, "sdk_tool", side_effect=AssertionError("the SDK was used")), \
                    mock.patch.object(canarito, "NO_ANDROID_SENDS_ALERTS", sends), mock.patch("sys.stdout", output):
                canarito.main(["setup", "--no-android", "--name", "finca", "--lat", "4.337", "--lon", "-74.364"])
            self.assertEqual("does not send the alerts yet" in output.getvalue(), not sends)
        config = json.loads((self.folder / "finca.json").read_text())
        self.assertEqual((config["android"], "avd" in config, "port" in config), (False, False, False))
        self.assertEqual((self.folder / "finca.json").stat().st_mode & 0o777, 0o600)
        self.assertEqual((canarito.receptor_names(), canarito.fixed_receptors()), ([], []), "the emulators' lists")

    def test_one_client_listens_for_every_receptor_and_a_stopped_one_reads_as_not_covered_at_once(self):
        stop_at = self.now + 600
        self.events.append((stop_at, lambda: setattr(self.clients[0], "code", 1)))
        self.run_for(1200)
        cells = set((self.folder / "cells.txt").read_text().split())
        self.assertEqual(cells, set(shared.cells_around(*self.BOGOTA)) | set(shared.cells_around(*self.MEDELLIN)))
        self.assertEqual(len(self.clients), 2, "started again after it stopped")
        casa = [(at, listening) for at, name, listening in self.listening if name == "casa"]
        self.assertEqual([listening for _, listening in casa], [False, True, False, True])
        self.assertLessEqual(casa[2][0] - stop_at, canarito.LOOK_EVERY_S)
        self.assertLess(canarito.LOOK_EVERY_S, 120, "well inside one heartbeat")
        self.assertEqual([listening for at, name, listening in self.listening if name == "padres"], [False, True, False, True])
        self.assertEqual(self.covered, [False, False, True, True, False, False, True, True], "as listening, both receptors")
        self.assertTrue(canarito.now_status("casa")["covered"])
        self.assertEqual(self.sent, [], "a gap of a minute is no notice")
        self.watchdog.assert_called_once()
        self.assertEqual(self.watchdog.call_args.args[2], ["casa", "padres"])

    def test_no_listening_is_told_to_the_admin_then_after_an_hour_to_the_family_and_its_end_too(self):
        self.login_after = [2 * 3600]
        self.run_for(2 * 3600 + 60)
        texts = canarito.NOTICES["es"]
        for name in ("casa", "padres"):
            self.assertEqual([text for text in self.told(f"https://ntfy.example/admin-{name}") if "Canarito funciona" not in text],
                             [texts["no_channel"].format(name=name, since="07:05"), texts["no_channel_ok"].format(name=name)])
            self.assertEqual(self.told(f"https://ntfy.example/{name}"),
                             [texts["family_down"].format(name=name, since="07:05"), texts["family_ok"].format(name=name)])
        (daily,) = [text for text in self.told("https://ntfy.example/admin-casa") if "Canarito funciona" in text]
        self.assertIn("casa: SIN COBERTURA\npadres: SIN COBERTURA", daily)
        self.assertTrue((self.folder / "daily-no-android.sent").exists())
        self.assertFalse((self.folder / "daily.sent").exists(), "the emulators keep their own morning message")

    def test_with_the_switch_off_it_only_listens_never_covered_for_a_phone_and_cannot_be_paired(self):
        mock.patch.object(canarito, "NO_ANDROID_SENDS_ALERTS", False).start()
        self.run_for(3700)  # past 8:00, listening since 7:00
        for name in ("casa", "padres"):
            self.assertTrue(canarito.read_status(name)["listening"])
            self.assertFalse(canarito.app_status(name)["covered"], "what GET /v1/status gives a paired phone")
        self.assertNotIn(True, self.covered)
        (daily,) = [text for text in self.told("https://ntfy.example/admin-casa") if "Canarito funciona" in text]
        self.assertIn("casa: escucha, pero todavía no envía alertas\npadres: escucha, pero todavía no envía alertas", daily)
        with self.assertRaises(SystemExit) as refused:
            canarito.main(["pair", "--name", "casa", "--server-url", "https://casa.example.org"])
        self.assertEqual(str(refused.exception), canarito.NO_ANDROID_YET)
        self.assertFalse((self.folder / "devices.json").exists(), "nothing was paired")

    def receptor_at_rio_grande(self):
        """Inside the contour of the Panama alert of 2026-12-08, the receptor's phone paired as h-panama."""
        with mock.patch("sys.stdout", io.StringIO()):
            canarito.main(["setup", "--no-android", "--name", "panama", "--lat", str(SharedTest.RIO_GRANDE[0]),
                           "--lon", str(SharedTest.RIO_GRANDE[1]), "--notify-url", "https://ntfy.example/panama",
                           "--admin-url", "https://ntfy.example/admin-panama"])
        import topic
        (alert,) = topic.decode_alerts(SharedTest.PANAMA_M445)
        return alert, topic.LEVELS[topic.strongest_contour(alert, *SharedTest.RIO_GRANDE)]

    def hear_at(self, after_s, identities=("id1",)):
        self.events.append((self.now + after_s, lambda: [self.clients[-1].push(SharedTest.PANAMA_M445, identity)
                                                         for identity in identities]))

    def test_the_words_are_the_receptor_apps_and_the_iphone_apps(self):
        here = Path(__file__).parent
        java = (here / "android/src/main/java/app/canarito/receptor/RelayPolicy.java").read_text()
        app = (here / "ios/tools/translations_en.py").read_text()
        keys = {key: (es, en) for key, es, en in re.findall(r'"(ALERT_[A-Z_]+)": \("([^"]+)", "([^"]+)"\)', app)}
        late = re.search(r'"Aviso tardío": "([^"]+)"', app).group(1)
        for index, language in enumerate(("es", "en")):
            words = canarito.ALERT_WORDS[language]
            self.assertIn(f'"{words["title"]}"', java)
            self.assertEqual(words["title"], keys["ALERT_TITLE"][index])
            for template in words["take_action"]:
                self.assertIn('"' + template.replace("{:.1f}", "%.1f") + '"', java)
            self.assertEqual(words["be_aware"], (keys["ALERT_BE_AWARE_M"][index].replace("%@", "{:.1f}"),
                                                 keys["ALERT_BE_AWARE"][index]))
            self.assertIn(("aviso tardío", late.lower())[index], words["late"].lower())
            for text in (*words["take_action"], *words["be_aware"], words["late"]):
                self.assertNotRegex(text, r"\d+ ?km|Google|Android", "no distance, none of Google's words")

    def test_an_alert_reaches_the_link_and_the_phones_once_however_many_logins_heard_it(self):
        alert, level = self.receptor_at_rio_grande()
        self.now = alert["origin"] - 30  # the client logs in at +20 and hears it at the origin
        self.hear_at(30, identities=("id1", "id2"))
        self.run_for(60)
        title, body = canarito.alert_words("es", alert["magnitude"], level, False)
        ((url, headers, text, at),) = self.linked
        self.assertEqual((url, headers["Title"], headers["Priority"], text), ("https://ntfy.example/panama", title, "urgent", body))
        self.assertLessEqual(at - alert["origin"], canarito.TAIL_EVERY_S, "sent at the next read of the client's lines")
        ((handles, phone),) = self.relay.pushes
        self.assertEqual(handles, ["h-panama"])
        self.assertEqual(phone, {"id": f"{alert['id']}:{level}", "receptor": "panama", "lang": "es", "title": title,
                                 "body": body, "sent_at": int(alert["origin"]), "magnitude": alert["magnitude"]})

    def test_a_late_alert_is_marked_late_and_a_country_without_google_alerts_still_gets_it(self):
        alert, level = self.receptor_at_rio_grande()  # the clock is 14 days after this quake
        self.hear_at(30)
        with mock.patch.object(catalogs, "google_alerts_at", return_value="no"):
            self.run_for(60)
        ((_, headers, text, _),) = self.linked
        self.assertEqual((headers["Title"], text), canarito.alert_words("es", alert["magnitude"], level, True))
        ((_, phone),) = self.relay.pushes
        self.assertIs(phone["late"], True)
        self.assertEqual(phone["title"], canarito.ALERT_WORDS["es"]["title"], "the app marks it late itself")

    def test_the_link_and_the_phones_never_wait_for_each_other_and_a_link_that_fails_is_told(self):
        alert, _ = self.receptor_at_rio_grande()
        works = []
        mock.patch.object(canarito, "send_soon", works.append).start()
        self.hear_at(30)
        self.run_for(60)
        self.assertEqual(len(works), 2, "two sends of their own, neither run yet")
        to_link, to_phones = works
        to_phones()
        self.assertEqual((len(self.relay.pushes), self.linked), (1, []), "the phones got it with the link not tried")
        self.until = float("inf")
        with mock.patch("urllib.request.urlopen", side_effect=OSError("ntfy is down")):
            self.assertFalse(to_link())
        works.pop()()  # the admin's notice, sent on its own too
        self.assertEqual(self.told("https://ntfy.example/admin-panama"),
                         [canarito.NOTICES["es"]["alert_link_failed"].format(name="panama", error="ntfy is down")])

    def follower(self):
        """ana follows her phone, from Bogotá. Her location link's messages go in through self.locate[0]."""
        self.locate = []
        mock.patch.object(canarito, "follow_locations", lambda url, token, heard: self.locate.append(heard)).start()
        with mock.patch("sys.stdout", io.StringIO()):
            canarito.main(["setup", "--no-android", "--follow", "--name", "ana", "--lat", str(self.BOGOTA[0]),
                           "--lon", str(self.BOGOTA[1]), "--notify-url", "https://ntfy.example/ana",
                           "--admin-url", "https://ntfy.example/admin-ana"])
        self.sent.clear()  # the OwnTracks link setup sends

    def locate_at(self, after_s, text):
        self.events.append((self.now + after_s, lambda: self.locate[0](text)))

    def test_a_move_is_listened_to_with_a_new_login_and_the_old_place_stays_until_it_answered(self):
        self.follower()
        self.locate_at(600, json.dumps({"_type": "location", "lat": SharedTest.RIO_GRANDE[0], "lon": SharedTest.RIO_GRANDE[1]}))
        self.hear_at(700)
        self.run_for(800)
        heard = [(at - self.now + 800, listening) for at, name, listening in self.listening if name == "ana"]
        self.assertEqual([listening for at, listening in heard], [False, True, False, True])
        (_, gone), (back, _) = heard[2], heard[3]
        self.assertLessEqual(heard[3][0] - heard[2][0], 30, "not covered only until the new login answered")
        cells = set((self.folder / "cells.txt").read_text().split())
        self.assertLessEqual(set(shared.cells_around(*self.BOGOTA)) | set(shared.cells_around(*SharedTest.RIO_GRANDE)), cells,
                             "the old place stays in the file")
        self.assertEqual(canarito.read_status("ana")["position"], [round(SharedTest.RIO_GRANDE[0], 2), round(SharedTest.RIO_GRANDE[1], 2)])
        self.assertEqual(canarito.now_status("ana")["alerts_here"], catalogs.google_alerts_at(*SharedTest.RIO_GRANDE))
        self.assertEqual([url for url, *_ in self.linked], ["https://ntfy.example/ana"], "the alert where she is now")
        self.assertEqual(self.told("https://ntfy.example/admin-ana"), [], "a move that answered is no news")

    def test_a_move_whose_login_does_not_answer_reaches_the_admin_at_15_minutes(self):
        self.follower()
        self.new_login_after = None
        self.locate_at(600, json.dumps({"lat": SharedTest.RIO_GRANDE[0], "lon": SharedTest.RIO_GRANDE[1]}))  # 07:10
        self.run_for(600 + canarito.MOVE_NOTICE_AFTER_S + 30)
        self.assertEqual(self.told("https://ntfy.example/admin-ana"), [canarito.NOTICES["es"]["no_channel"].format(
            name="ana", since="07:25")], "once, at 15 minutes, not at 5")

    def test_positions_from_the_app_count_bad_ones_and_none_for_hours_reach_the_admin(self):
        self.follower()
        mock.patch.object(canarito, "NO_POSITION_AFTER_S", 1200).start()
        self.locate_at(300, "not a position")
        self.events.append((self.now + 600, lambda: canarito.save_app_position("ana", *SharedTest.RIO_GRANDE)))
        self.run_for(1900)
        texts = canarito.NOTICES["es"]
        self.assertEqual(self.told("https://ntfy.example/admin-ana"), [
            texts["location_invalid"].format(name="ana", error="Expecting value: line 1 column 1 (char 0)"),
            texts["location_invalid_ok"].format(name="ana"), texts["location_stale"].format(name="ana", since="07:30")])
        self.assertEqual(canarito.read_status("ana")["position"], [round(SharedTest.RIO_GRANDE[0], 2), round(SharedTest.RIO_GRANDE[1], 2)])

    def test_a_quake_that_came_on_no_login_keeps_that_receptor_from_reading_as_covered(self):
        unheard = {"source": "usgs", "id": "a", "time": self.now + 300, "lat": 4.65, "lon": -74.1, "mag": 5.0}
        heard = {"source": "usgs", "id": "b", "time": self.now + 990, "lat": 6.2, "lon": -75.6, "mag": 5.0}
        self.events.append((self.now + 1000, lambda: self.clients[-1].push(SharedTest.PANAMA_M445)))  # an alert came
        rounds = self.now + 1000 + catalogs.SETTLE_S + 60
        self.events.append((rounds, lambda: self.receptors[0].check_missed({"casa": {}, "padres": {}})))
        with mock.patch.object(catalogs, "fetch_events", lambda lat, lon, names, now: ([unheard, heard], [])):
            self.run_for(rounds - self.now + 30)
        self.assertEqual([canarito.now_status(name)["covered"] for name in ("casa", "padres")], [False, True])
        self.assertEqual(self.told("https://ntfy.example/admin-casa"), [canarito.NOTICES["es"]["missed"].format(
            name="casa", mag="5.0", km="7", when="07:05", sources="usgs")])
        self.assertEqual(self.told("https://ntfy.example/admin-padres"), [])
        self.assertEqual(self.receptors[0].missed_until["casa"], unheard["time"] + shared.MISSED_WINDOW_S)

    def test_a_missed_quake_check_that_fails_reaches_each_admin_until_a_round_ends_well(self):
        for at in (self.now + 600, self.now + 1200):
            self.events.append((at, lambda: self.receptors[0].check_missed({"casa": {}, "padres": {}})))
        calls = []

        def fetch_events(lat, lon, names, now):
            calls.append(now)
            if len(calls) <= 2:  # the first round, one call per receptor
                raise ValueError("no 'mag' in the catalog's answer")
            return [], []
        with mock.patch.object(catalogs, "fetch_events", fetch_events):
            self.run_for(1300)
        texts = canarito.NOTICES["es"]
        for name in ("casa", "padres"):
            self.assertEqual(self.told(f"https://ntfy.example/admin-{name}"), [
                texts["missed_check"].format(name=name, error="ValueError: no 'mag' in the catalog's answer"),
                texts["missed_check_ok"].format(name=name)])
        self.assertEqual(self.told("https://ntfy.example/casa"), [], "never the family")

    def test_a_missing_witness_list_is_told_as_a_test_connection_that_never_started(self):
        mock.patch.object(canarito, "WITNESS_CELLS", self.folder / "nowhere.txt").start()
        self.run_for(120)
        self.assertEqual(self.witnesses, [])
        self.assertEqual(len(self.told("https://ntfy.example/admin-casa")), 1)
        self.assertTrue(self.told("https://ntfy.example/admin-casa")[0].startswith("La conexión de prueba"))
        self.assertTrue(canarito.now_status("casa")["covered"], "covered stays")

    def test_the_witness_areas_have_a_client_of_their_own_and_their_alerts_reach_nobody(self):
        self.receptor_at_rio_grande()
        self.events.append((self.now + 60, lambda: self.witnesses[-1].push(SharedTest.PANAMA_M445)))
        self.run_for(120)
        witness_cells = {line for line in canarito.WITNESS_CELLS.read_text().splitlines() if not line.startswith("#")}
        ((witness_login,),) = [client.logins for client in self.witnesses]
        self.assertEqual((witness_login, len(witness_cells)), (witness_cells, 50))
        ((family_login,),) = [client.logins for client in self.clients]
        self.assertEqual(family_login, set(shared.cells_for([self.BOGOTA, self.MEDELLIN, SharedTest.RIO_GRANDE])[0]),
                         "the family's login has its own cells only")
        self.assertEqual((self.linked, self.relay.pushes), ([], []), "a witness area's alert reaches nobody")
        self.assertEqual(canarito.reliability_files("panama").read_proof(), {"at": int(self.now - 60), "by": "witness"})

    def test_five_days_with_nothing_through_the_channel_reach_the_admin_once_never_the_family(self):
        for name in ("casa", "padres"):
            appserver.keep_proof(canarito.reliability_files(name), self.now - canarito.UNPROVEN_S - 60, "alert")
        self.events.append((self.now + 1800, lambda: self.witnesses[-1].push(SharedTest.PANAMA_M445)))
        self.run_for(canarito.PROOF_CHECK_EVERY_S + 60)
        texts = canarito.NOTICES["es"]
        told = self.told("https://ntfy.example/admin-casa")
        self.assertEqual(told[:2], [texts["unproven"].format(days=5), texts["unproven_ok"]])
        self.assertEqual(told[2:], [texts["daily"].format(lines="casa: cubierto\npadres: cubierto")], "then the 8:00 line")
        self.assertEqual(self.told("https://ntfy.example/casa"), [], "never the family")
        self.assertTrue(canarito.now_status("casa")["covered"], "covered stays")

    def test_a_witness_that_stops_reaches_the_admin_and_changes_nothing_else(self):
        def stop():
            self.witnesses[-1].code = 1
        self.events.append((self.now + 300, stop))
        self.run_for(600)
        texts = canarito.NOTICES["es"]
        for admin in ("admin-casa", "admin-padres"):
            self.assertEqual(self.told(f"https://ntfy.example/{admin}"),
                             [texts["witness_down"].format(error="exit 1"), texts["witness_down_ok"]], "each admin once")
        self.assertEqual((len(self.witnesses), len(self.clients)), (2, 1), "started again; the family's client goes on")
        self.assertEqual(self.covered, [False, False, True, True], "covered did not change")
        self.assertEqual(self.told("https://ntfy.example/casa"), [], "never the family")

    def test_a_computer_without_the_witness_login_is_told_once_at_setup(self):
        output = io.StringIO()
        for flags in (["--no-witness"], []):  # once off, setup again keeps it off
            with mock.patch("sys.stdout", output):
                canarito.main(["setup", "--no-android", *flags, "--name", "casa", "--lat", str(self.BOGOTA[0]),
                               "--lon", str(self.BOGOTA[1]), "--notify-url", "https://ntfy.example/casa",
                               "--admin-url", "https://ntfy.example/admin-casa"])
        self.assertIn("No witness login", output.getvalue())
        self.assertIs(json.loads((self.folder / "casa.json").read_text())["witness"], False)
        appserver.keep_proof(canarito.reliability_files("casa"), self.now - canarito.UNPROVEN_S - 60, "alert")
        self.run_for(120)
        self.assertEqual((self.witnesses, self.told("https://ntfy.example/admin-casa")), ([], []))

    def test_a_client_that_cannot_start_is_tried_again_and_told_never_a_quiet_exit(self):
        tries = []

        def missing(cells_path, identity_set):
            tries.append(self.now)
            raise FileNotFoundError(2, "No such file or directory", "canarito-topic")
        with mock.patch.object(canarito, "start_client", missing):
            self.run_for(canarito.NO_CHANNEL_AFTER_S + 60)
        self.assertGreater(len(tries), 5, "tried again every minute")
        texts = canarito.NOTICES["es"]
        for name in ("casa", "padres"):
            self.assertEqual(self.told(f"https://ntfy.example/admin-{name}"), [
                texts["witness_down"].format(error="[Errno 2] No such file or directory: 'canarito-topic'"),
                texts["no_channel"].format(name=name, since="07:05")])
            self.assertFalse(canarito.now_status(name)["covered"])

    def test_a_second_run_finds_the_first_one_and_ends(self):
        import fcntl
        with open(self.folder / "no-android.lock", "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(SystemExit) as ended:
                canarito.main(["run", "--name", "casa"])
        self.assertIn("already listens", str(ended.exception))
        self.assertEqual(self.clients, [])


class ClientFetchTest(unittest.TestCase):
    """setup --no-android gets the client from the release, keeps it only when its SHA-256 matches, and says what to do
    when it cannot."""

    BINARY = b"\x7fELF the client"

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.opened = []
        for target, value in (("CONFIG_DIR", self.folder), ("CLIENT_SHA256", hashlib.sha256(self.BINARY).hexdigest())):
            patcher = mock.patch.object(canarito, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        for name, value in (("system", "Linux"), ("machine", "x86_64")):
            patcher = mock.patch(f"platform.{name}", return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def fetch(self, answer):
        def urlopen(request, timeout=None):
            self.opened.append(request.full_url)
            if isinstance(answer, Exception):
                raise answer
            return io.BytesIO(answer)
        with mock.patch("urllib.request.urlopen", urlopen), mock.patch("sys.stdout", io.StringIO()):
            canarito.fetch_client()

    def client(self):
        return self.folder / "canarito-topic"

    def test_the_right_file_is_kept_and_can_run(self):
        self.fetch(self.BINARY)
        self.assertEqual(self.opened, [canarito.CLIENT_RELEASE_URL])
        self.assertEqual(self.client().read_bytes(), self.BINARY)
        self.assertEqual(self.client().stat().st_mode & 0o777, 0o755)
        self.fetch(AssertionError("downloaded twice"))  # already here and right: no download
        self.assertEqual(len(self.opened), 1)

    def test_a_wrong_file_is_never_kept(self):
        with self.assertRaises(SystemExit) as refused:
            self.fetch(b"something else")
        self.assertIn("does not match the expected SHA-256", str(refused.exception))
        self.assertEqual(sorted(path.name for path in self.folder.iterdir()), [])

    def test_no_network_and_a_release_not_published_say_so_and_set_nothing_up(self):
        for failure, words in ((urllib.error.URLError("Name or service not known"), "Could not download the client"),
                               (urllib.error.HTTPError(canarito.CLIENT_RELEASE_URL, 404, "Not Found", {}, None),
                                "The client is not published yet")):
            with self.subTest(words), self.assertRaises(SystemExit) as refused:
                with mock.patch("sys.stdout", io.StringIO()):
                    with mock.patch("urllib.request.urlopen", side_effect=failure):
                        canarito.main(["setup", "--no-android", "--name", "casa", "--lat", "4.711", "--lon", "-74.072"])
            self.assertIn(words, str(refused.exception))
            self.assertIn("Nothing was set up", str(refused.exception))
            self.assertEqual(sorted(path.name for path in self.folder.iterdir()), [], "no config, no file")

    def test_another_computer_is_told_that_the_emulator_works_there(self):
        for system, machine in (("Darwin", "arm64"), ("Linux", "aarch64")):
            with self.subTest(system=system, machine=machine), mock.patch("platform.system", return_value=system), \
                    mock.patch("platform.machine", return_value=machine), self.assertRaises(SystemExit) as refused:
                self.fetch(AssertionError("downloaded on the wrong computer"))
            self.assertIn(f"no client built for {system} {machine}", str(refused.exception))
            self.assertIn("the emulator works", str(refused.exception))
        self.assertEqual(self.opened, [])


class BehindCloudflareTest(unittest.TestCase):
    """relay.canarito.app is behind Cloudflare, and so is many a person's own server. Cloudflare refuses Python's default
    User-Agent (403, error code 1010), so every call that can reach one must say another name."""

    def setUp(self):
        class Cloudflare(BaseHTTPRequestHandler):
            def answer(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if self.headers.get("User-Agent", "").startswith("Python-urllib"):
                    status, body = 403, b"error code: 1010"
                elif self.path == "/v1/servers":
                    status, body = 200, json.dumps({"server_id": "a1" * 16, "server_key": "b2" * 32}).encode()
                elif self.path == "/v1/push":
                    status, body = 200, b'{"results":[{"status":"sent"}]}'
                else:
                    status, body = 401, b'{"error":"bad_key"}'
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            do_GET = do_POST = answer

            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(("127.0.0.1", 0), Cloudflare)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_port}"

    def test_pythons_default_name_is_refused(self):
        with self.assertRaises(urllib.error.HTTPError) as refused:
            urllib.request.urlopen(self.url + "/v1/status", timeout=5)
        self.assertEqual((refused.exception.code, refused.exception.read()), (403, b"error code: 1010"))

    def test_a_persons_own_server_registers_at_the_relay_and_sends_alerts(self):
        with tempfile.TemporaryDirectory() as folder:
            relay = appserver.register_relay(Path(folder), self.url)
        self.assertEqual(relay.push(["h"], {"id": "x"}), [{"status": "sent"}])
        self.assertEqual(relay.wake(["h"]), [{"status": "sent"}])

    def test_the_watchdog_sees_a_healthy_public_address(self):
        self.assertIsNone(canarito.probe_app_server(self.url))


class SharedTest(unittest.TestCase):
    """The default shared server (shared.py): join with no QR, cells.txt, alerts from the listener's evidence.
    Every case runs twice: on the files (here) and on the DynamoDB store's in-memory table (SharedOnTableTest)."""
    store = "file"
    PANAMA_M445 = base64.b64decode((Path(__file__).parent / "testdata/quake_panama_20261208.b64").read_text())
    RIO_GRANDE, ZAPOTILLO, MONTIJO, TOKYO = (7.7846, -81.4214), (7.7808, -81.5336), (7.7, -81.1), (35.68, 139.69)

    def setUp(self):
        import shared
        import topic
        self.shared, self.topic = shared, topic
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        self.now = 1_796_759_526.0
        self.relay = FakeRelay([])
        self.notices = []
        self.evidence = self.dir / "evidence.jsonl"
        self.evidence.write_text("")
        self.events = []  # pushes and sleeps, in order
        self.retries = []  # retry work handed off by the evidence reader, run by the test when it wants
        self.table = aws_store.FakeTable()
        self.server = self.make_server(lambda text, priority: self.notices.append((text, priority)), max_devices=50,
                                       retry=self.retries.append)

    def make_server(self, send_notice, max_devices=50, **options):
        """A Server on this test's store: the same files, or the same table, so a second one reads as a restart."""
        if self.store == "table":
            options.update(devices=aws_store.Devices(self.table, max_devices, lambda: self.now),
                           cells=aws_store.Cells(self.table, lambda: self.now))
        return self.shared.Server(self.dir, self.evidence, self.dir / "cells.txt", lambda: self.relay, send_notice, "es",
                                  max_devices=max_devices, clock=lambda: self.now, sleep=self.advance, **options)

    def stored_devices(self):
        """{device_id: what is kept about it}, read back from the store itself."""
        if self.store == "table":
            return {row["device_id"]: {name: value for name, value in row.items() if name not in ("pk", "sk", "device_id")}
                    for (pk, _), row in self.table.rows.items() if pk.startswith("DEV#")}
        self.server.devices.flush()
        return json.loads((self.dir / "shared-devices.json").read_text())

    def stored_cells(self):
        if self.store == "table":
            return self.server.cells.tokens()
        return set((self.dir / "cells.txt").read_text().split())

    def advance(self, seconds):
        self.events.append(("sleep", seconds))
        self.now += seconds

    def serve(self):
        import threading
        import urllib.request
        server = self.shared.make_server("127.0.0.1", 0, self.server, clock=lambda: self.now)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_address[1]}"

        def call(method, path, body=None, key=None, headers=None):
            headers = {**({"Authorization": f"Bearer {key}"} if key else {}), **(headers or {})}
            request = urllib.request.Request(base + path, method=method, headers=headers,
                                             data=json.dumps(body).encode() if body is not None else None)
            try:
                with urllib.request.urlopen(request) as response:
                    text = response.read()
                    return response.status, json.loads(text) if text else None
            except urllib.error.HTTPError as error:
                text = error.read()
                return error.code, json.loads(text) if text else None
        return call

    def append(self, *lines):
        with open(self.evidence, "a") as handle:
            handle.write("".join(json.dumps(line) + "\n" for line in lines))

    def login(self, identity, *positions, at=None):
        return {"at": at or self.now, "kind": "login", "identity": identity,
                "topics": [f"ea.{self.topic.cell_token(*position)}" for position in positions]}

    def panama_push(self, at, repeated=None, **changes):
        (alert,) = self.topic.decode_alerts(self.PANAMA_M445)
        return {"at": at, "kind": "push", "identity": "wide3", "repeated": repeated, "alerts": [{**alert, **changes}]}

    def test_a_phone_joins_with_no_qr_and_only_handle_position_and_key_hash_are_kept(self):
        call = self.serve()
        stderr = io.StringIO()
        with mock.patch("sys.stderr", stderr):
            status, joined = call("POST", "/v1/register", {"handle": "h1", "lat": 4.71234, "lon": -74.07219})
        self.assertEqual((status, sorted(joined)), (200, ["device_id", "device_key"]))
        self.assertEqual(stderr.getvalue(), "")  # no request log: it would hold the address
        key = joined["device_key"]
        if self.store == "table":
            # The id is a hash of the key, and the row holds nothing else but the handle and the rounded position.
            self.assertEqual(self.stored_devices(), {joined["device_id"]: {"handle": "h1", "pos": "4.71,-74.07"}})
            self.assertEqual(joined["device_id"], "d_" + appserver.sha(key)[:32])
            self.assertNotIn("127.0.0.1", repr(self.table.rows))
        else:
            self.assertEqual(self.stored_devices(), {joined["device_id"]: {
                "handle": "h1", "pos": [4.71, -74.07], "key_hash": appserver.sha(key)}})
            self.assertNotIn("127.0.0.1", (self.dir / "shared-devices.json").read_text())
            self.assertEqual(oct((self.dir / "shared-devices.json").stat().st_mode & 0o777), "0o600")
        self.assertEqual(call("POST", "/v1/pair", {"secret": "x", "handle": "h"})[0], 404)
        self.assertEqual(call("GET", "/v1/status", key="wrong")[0], 401)
        self.assertEqual(call("POST", "/v1/position", {"lat": 6.25184, "lon": -75.56359}, key=key)[0], 204)
        self.assertEqual(call("POST", "/v1/position", {"lat": 6.3, "lon": -75.5}, key=key)[1], {"error": "slow_down"})
        self.assertIn(self.stored_devices()[joined["device_id"]]["pos"], ([6.25, -75.56], "6.25,-75.56"))
        self.assertEqual(call("PUT", "/v1/device", {"handle": "h2"}, key=key)[0], 204)
        self.assertEqual(self.server.devices.handles([joined["device_id"]]), {joined["device_id"]: "h2"})
        self.assertEqual(call("POST", "/v1/register", {"handle": "h1", "lat": 91, "lon": 0})[0], 400)
        self.assertEqual(call("DELETE", "/v1/device", key=key)[0], 204)
        self.assertEqual((call("GET", "/v1/status", key=key)[0], self.server.devices.count()), (401, 0))

    def test_ten_phones_an_hour_per_address_and_a_cap_on_the_total(self):
        call = self.serve()
        join = lambda address: call("POST", "/v1/register", {"handle": "h", "lat": 4.71, "lon": -74.07},
                                    headers={"X-Forwarded-For": f"10.9.9.9, {address}"})[0]
        self.assertEqual([join("203.0.113.5") for _ in range(11)], [200] * 10 + [429])
        self.assertEqual(join("203.0.113.6"), 200)  # behind the local front, the address it added counts
        self.now += 3601
        self.assertEqual(join("203.0.113.5"), 200)
        for n in range(38):
            join(f"198.51.100.{n}")
        self.assertEqual(self.server.devices.count(), 50)
        self.assertEqual(call("POST", "/v1/register", {"handle": "h", "lat": 4.71, "lon": -74.07},
                              headers={"X-Forwarded-For": "198.51.100.200"}), (503, {"error": "full"}))

    def test_the_cells_around_a_phone_cover_everything_one_cell_width_away(self):
        for lat, lon in ((4.71, -74.07), SharedTest.RIO_GRANDE, (60.17, 24.94), (-33.45, -70.67), (45.0, 45.0)):
            around = self.shared.cells_around(lat, lon)
            self.assertIn(self.topic.cell_token(lat, lon), around)
            self.assertGreaterEqual(len(around), 9)
            for north_km in range(-38, 39, 4):
                for east_km in range(-38, 39, 4):
                    point = (lat + north_km / 111.2, lon + east_km / (111.2 * math.cos(math.radians(lat))))
                    self.assertIn(self.topic.cell_token(*point), around, (lat, lon, north_km, east_km))

    def test_a_phone_on_the_equator_or_at_longitude_0_joins_moves_and_is_listened_for(self):
        call = self.serve()
        for handle, position in (("greenwich", (51.48, 0.0)), ("equator", (0.0, -78.45)), ("both", (0.0, 0.0))):
            status, joined = call("POST", "/v1/register", {"handle": handle, "lat": position[0], "lon": position[1]})
            self.assertEqual(status, 200, position)
            self.assertLessEqual(set(self.shared.cells_around(*position)), self.stored_cells())
            self.server.state.see(self.login("a", position))
            self.assertTrue(call("GET", "/v1/status", key=joined["device_key"])[1]["listening"], position)
        key = joined["device_key"]
        self.assertEqual(call("POST", "/v1/position", {"lat": 0.004, "lon": 109.33}, key=key)[0], 204)  # rounds to 0
        self.server.refresh_cells()
        self.assertLessEqual(set(self.shared.cells_around(0.0, 109.33)), self.stored_cells())
        self.assertEqual(self.notices, [])

    def broken_at(self, position):
        """cells_around failing for one position, whatever the reason."""
        real = self.shared.cells_around

        def cells_around(lat, lon):
            if (lat, lon) == position:
                raise ArithmeticError("no cell")
            return real(lat, lon)
        return mock.patch.object(self.shared, "cells_around", cells_around)

    def test_a_position_that_fails_is_skipped_and_told_and_the_other_phones_keep_their_cells(self):
        rio, tokyo = self.shared.round_position(*SharedTest.RIO_GRANDE), self.TOKYO
        self.server.devices.register("h1", tokyo)
        self.server.devices.register("h2", rio)
        with self.broken_at(tokyo):
            for _ in range(9):  # longer than a cell is kept
                self.server.refresh_cells()
                self.assertEqual(self.stored_cells(), set(self.shared.cells_around(*rio)))
                self.now += 86400
            self.assertEqual(self.notices, [("Servidor compartido: 1 posiciones de teléfonos no se pudieron pasar a celdas. "
                                             "Las alertas de esas zonas pueden no llegar; las demás siguen igual.", "high")])
            self.server.start_tail()  # a restart with the bad position still there
        self.server.refresh_cells()
        self.assertLessEqual(set(self.shared.cells_around(*tokyo)), self.stored_cells())
        self.assertEqual(self.notices[-1], ("Servidor compartido: todas las posiciones tienen otra vez sus celdas.", "default"))
        self.assertEqual(self.shared.NOTICES["es"].keys(), self.shared.NOTICES["en"].keys())

    def test_a_join_that_fails_leaves_no_phone_behind(self):
        api = self.shared.Api(self.server, lambda: self.now)
        body = json.dumps({"handle": "h1", "lat": self.TOKYO[0], "lon": self.TOKYO[1]})
        with self.broken_at(self.TOKYO):
            for _ in range(2):
                with self.assertRaises(ArithmeticError):
                    api.answer("POST", "/v1/register", "", body, "203.0.113.7")
        self.assertEqual((self.server.devices.count(), self.server.devices.positions()[1], self.stored_devices()), (0, [], {}))
        self.assertEqual(api.answer("POST", "/v1/register", "", body, "203.0.113.7")[0], 200)
        self.assertEqual(self.server.devices.count(), 1)

    def test_cells_txt_holds_the_cells_of_phones_and_drops_them_a_week_after_the_last_phone_left(self):
        rio = self.server.devices.register("h1", self.shared.round_position(*SharedTest.RIO_GRANDE))
        self.server.cells.add(self.shared.round_position(*SharedTest.RIO_GRANDE))
        self.server.devices.register("h2", self.shared.round_position(*self.TOKYO))
        self.server.cells.add(self.shared.round_position(*self.TOKYO))
        self.assertEqual(self.stored_cells(),
                         set(self.shared.cells_around(7.78, -81.42)) | set(self.shared.cells_around(35.68, 139.69)))
        self.assertFalse((self.dir / "cells.tmp").exists())
        self.server.devices.remove(rio["device_id"])
        self.now += 6 * 86400
        self.server.cells.refresh(self.server.devices.positions()[1])
        self.assertIn(self.topic.cell_token(*SharedTest.RIO_GRANDE), self.stored_cells())
        self.now += 86400 + 1
        self.server.cells.refresh(self.server.devices.positions()[1])
        self.assertEqual(self.stored_cells(), set(self.shared.cells_around(35.68, 139.69)))

    def test_8fae3_from_the_evidence_file_reaches_the_phones_inside_and_no_one_else(self):
        joined = {name: self.server.devices.register(f"h-{name}", self.shared.round_position(*position))["device_id"]
                  for name, position in (("rio1", SharedTest.RIO_GRANDE), ("rio2", SharedTest.RIO_GRANDE),
                                         ("zapotillo", self.ZAPOTILLO), ("montijo", self.MONTIJO), ("tokyo", self.TOKYO))}
        (alert,) = self.topic.decode_alerts(self.PANAMA_M445)
        at = alert["origin"] + 29.36  # when it came on 8-Dec-2026
        self.append(self.login("wide3", SharedTest.RIO_GRANDE, self.MONTIJO, at=at - 3000),
                    self.panama_push(at - 5000, id="older-alert", origin=alert["origin"] - 5000))
        self.server.start_tail()
        self.server.tail_once()
        self.assertEqual(self.relay.pushes, [])  # what was in the file before the start is not sent again
        self.now = at
        self.append(self.panama_push(at), self.panama_push(at + 0.01, repeated=True))
        self.server.tail_once()
        ((handles, sent),) = self.relay.pushes
        self.assertEqual(sorted(handles), ["h-rio1", "h-rio2", "h-zapotillo"])
        # No language and no text: the iPhone fills in its own strings (docs/app-contract.md 4b).
        self.assertEqual(sent, {"id": f"{alert['id']}:be_aware", "receptor": "canarito", "sent_at": int(at),
                                "title_loc_key": "ALERT_TITLE", "loc_key": "ALERT_BE_AWARE_M", "loc_args": ["4.5"],
                                "magnitude": 4.45, "late": True})  # 29 s after origin, 7 km away: the shaking had passed
        self.append(self.panama_push(at + 2, id="revision"))  # a revision tells no one twice
        self.server.tail_once()
        self.assertEqual(len(self.relay.pushes), 1)
        self.assertEqual(self.server.devices.count(), len(joined))

    def test_a_phone_that_arrives_during_a_quake_is_told_and_the_others_not_again(self):
        (alert,) = self.topic.decode_alerts(self.PANAMA_M445)
        at = alert["origin"] + 1
        self.server.devices.register("h-rio", self.shared.round_position(*SharedTest.RIO_GRANDE))
        self.server.start_tail()
        self.now = at
        self.append(self.panama_push(at))
        self.server.tail_once()
        decider = self.server.fanout.decider
        self.server.devices.register("h-zapotillo", self.shared.round_position(*self.ZAPOTILLO))
        self.append(self.panama_push(at + 3, id="revision"))
        self.server.tail_once()
        self.assertIs(self.server.fanout.decider, decider)  # one Decider for the life of the server
        self.assertEqual([handles for handles, _ in self.relay.pushes], [["h-rio"], ["h-zapotillo"]])

    def test_partial_lines_wait_and_a_rotated_file_is_read_from_the_start(self):
        self.server.start_tail()
        with open(self.evidence, "a") as handle:
            handle.write('{"at": %s, "kind": "login", "identity": "a", "topics": ["ea.8fae3"]' % self.now)
        self.server.tail_once()
        self.assertEqual(self.server.state.live_cells(self.now), set())
        with open(self.evidence, "a") as handle:
            handle.write("}\n")
        self.server.tail_once()
        self.assertEqual(self.server.state.live_cells(self.now), {"8fae3"})
        rotated = self.dir / "evidence.new"  # rotation by rename: a new file of the same size
        rotated.write_text(json.dumps({"at": self.now, "kind": "login", "identity": "b", "topics": ["ea.8fb1d"]}) + "\n")
        rotated.replace(self.evidence)
        self.server.tail_once()
        self.assertEqual(self.server.state.live_cells(self.now), {"8fae3", "8fb1d"})

    def test_many_phones_go_in_batches_of_1000_and_dead_ones_are_forgotten(self):
        position = self.shared.round_position(*SharedTest.RIO_GRANDE)
        self.server.devices.max_devices = 3000
        with mock.patch.object(self.shared.Devices, "_save"):
            ids = [self.server.devices.register(f"h{n}", position)["device_id"] for n in range(2500)]
        failed_once = []

        class Relay:  # answers by handle: the batches go out in parallel, in no fixed order
            def push(_, handles, alert):
                if "h0" in handles and not failed_once:
                    failed_once.append(True)
                    raise appserver.RelayError("relay answered 503")
                self.relay.pushes.append((handles, alert))
                return [{"status": "gone" if 1000 <= int(handle[1:]) < 2000 else "sent"} for handle in handles]
        self.relay = Relay()
        self.relay.pushes = []
        (alert,) = self.topic.decode_alerts(self.PANAMA_M445)
        self.now = alert["origin"] + 1
        sent = self.server.fanout.on_alert(alert, self.now)
        self.assertEqual(sent, {("be_aware", False): 2500})
        (retry,) = self.retries
        retry()
        self.assertEqual(sorted(len(handles) for handles, _ in self.relay.pushes), [500, 1000, 1000])  # + 1 refused
        self.assertIn("h0", self.relay.pushes[-1][0])  # the failed batch went again, after the others
        self.assertEqual(self.server.devices.count(), 1500)  # the 1000 APNs called gone
        self.assertEqual([priority for _, priority in self.notices], ["high", "default"])  # relay down, then ok
        self.assertEqual(set(self.server.devices.handles(ids)), set(ids) - {ids[n] for n in range(1000, 2000)})

    def test_phones_told_to_take_action_go_first_and_a_failing_phone_never_holds_up_the_reader(self):
        origin = self.now - 2
        alert = {"id": "near", "kind": "earthquake", "mode": "live", "origin": origin, "issued": origin + 1,
                 "lat": 4.6, "lon": -74.1, "depth_km": 10, "magnitude": 6.1,
                 "contours": [{"mmi": "5+", "center": (4.6, -74.1), "radius_km": 15},
                              {"mmi": "3", "center": (4.6, -74.1), "radius_km": 80}]}
        self.server.devices.register("far", (4.9, -74.1))  # 33 km: be_aware
        self.server.devices.register("near", (4.61, -74.1))  # 1 km: take_action
        events = self.events

        class Relay:
            def push(_, handles, sent):
                events.append(("push", sent["id"], tuple(handles)))
                return [{"status": "failed", "reason": "apns_503"} if handle == "far" else {"status": "sent"}
                        for handle in handles]
        self.relay = Relay()
        self.server.start_tail()
        self.append({"at": self.now, "kind": "push", "identity": "a", "repeated": None, "alerts": [alert]})
        self.server.tail_once()
        self.assertEqual(self.events, [("push", "near:take_action", ("near",)), ("push", "near:be_aware", ("far",))])
        (retry,) = self.retries  # the reader returned without a single sleep; the retry waits on its own
        self.assertEqual(retry(), 1)  # "far" never got it, and the admin is told
        self.assertEqual(self.events[2], ("sleep", appserver.RETRY_EVERY_S))
        self.assertTrue(all(event[1:] == ("near:be_aware", ("far",)) for event in self.events[2:] if event[0] == "push"))
        self.assertIn("1 teléfonos no recibieron la alerta near:be_aware (apns_503)", self.notices[-1][0])

    def test_a_be_aware_retry_stops_for_a_phone_that_was_told_to_take_action_since(self):
        origin = self.now - 2
        base = {"kind": "earthquake", "mode": "live", "origin": origin, "issued": origin + 1, "lat": 4.6,
                "lon": -74.1, "depth_km": 10, "magnitude": 6.1}
        weak = {**base, "id": "first", "contours": [{"mmi": "3", "center": (4.6, -74.1), "radius_km": 80}]}
        strong = {**base, "id": "revision", "contours": [{"mmi": "5+", "center": (4.6, -74.1), "radius_km": 80}]}
        self.server.devices.register("phone", (4.7, -74.1))
        events, answers = self.events, iter([{"status": "failed", "reason": "apns_503"}])

        class Relay:
            def push(_, handles, sent):
                events.append(("push", sent["id"]))
                return [next(answers, {"status": "sent"}) for _ in handles]
        self.relay = Relay()
        self.server.fanout.on_alert(weak, self.now)
        self.server.fanout.on_alert(strong, self.now + 1)
        (retry,) = self.retries
        self.assertEqual(retry(), 0)
        self.assertEqual([event for event in self.events if event[0] == "push"],
                         [("push", "first:be_aware"), ("push", "revision:take_action")])

    def test_a_listener_whose_lines_stop_is_not_listening_any_more(self):
        call = self.serve()
        key = call("POST", "/v1/register", {"handle": "h", "lat": SharedTest.RIO_GRANDE[0], "lon": SharedTest.RIO_GRANDE[1]})[1]["device_key"]
        self.server.start_tail()
        self.append(self.login("wide3", SharedTest.RIO_GRANDE))
        self.server.tail_once()
        for _ in range(3):  # Google keeps answering: one "alive" line per heartbeat
            self.now += 120
            self.append({"at": self.now, "kind": "alive", "identity": "wide3"})
            self.server.tail_once()
            self.assertEqual(call("GET", "/v1/status", key=key)[1]["listening"], True)
        last_line = self.now
        self.now += 300  # the listener is killed: no last line, the login is still the newest state
        self.assertEqual(call("GET", "/v1/status", key=key)[1]["listening"], True)
        self.now += 1
        status = call("GET", "/v1/status", key=key)[1]
        self.assertEqual({k: status[k] for k in ("listening", "channel_ok", "receptor_up", "covered")},
                         {"listening": False, "channel_ok": False, "receptor_up": False, "covered": False})
        self.assertEqual(self.server.state.down_since(self.now), last_line)
        self.server.watch_once()
        self.assertIn("canal de alertas", self.notices[-1][0])
        self.append({"at": self.now, "kind": "alive", "identity": "wide3"})
        self.server.tail_once()
        self.assertEqual(call("GET", "/v1/status", key=key)[1]["covered"], True)

    def test_a_quake_with_no_magnitude_and_a_test_push_are_keys_too(self):
        alert = {"id": "q", "magnitude": None}
        self.assertEqual(self.server.fanout.alert_for(alert, "take_action", False, 100.4),
                         {"id": "q:take_action", "receptor": "canarito", "sent_at": 100, "title_loc_key": "ALERT_TITLE",
                          "loc_key": "ALERT_TAKE_ACTION", "loc_args": []})
        self.assertTrue(self.server.test_push({"handle": "h"}))
        ((handles, sent),) = self.relay.pushes
        self.assertEqual((handles, sent["title_loc_key"], sent["loc_key"], sent["loc_args"], sent["test"]),
                         (["h"], "TEST_TITLE", "TEST_BODY", [], True))
        self.assertFalse({"lang", "title", "body"} & set(sent))

    def test_every_phone_is_woken_once_a_day_spread_over_the_day(self):
        self.server.devices.max_devices = 2000
        with mock.patch.object(self.shared.Devices, "_save"):
            ids = {self.server.devices.register(f"h{n}", (4.71, -74.07))["device_id"]: f"h{n}" for n in range(1440)}
        self.server.wake_once()  # the first call after a start covers the last 10 minutes only
        first = sum(len(handles) for handles, _ in self.relay.pushes)
        self.assertLess(first, 40)
        self.relay.pushes.clear()
        counts = []
        for _ in range(144):  # one day, every 10 minutes
            self.now += self.shared.WAKE_EVERY_S
            counts.append(self.server.wake_once())
        woken = collections.Counter(handle for handles, _ in self.relay.pushes for handle in handles)
        self.assertEqual(set(woken), set(ids.values()))
        self.assertEqual(set(woken.values()), {1})  # each phone once in the day
        self.assertLessEqual(max(counts), 30)  # 10 per 10 minutes on average: no burst
        self.assertTrue(all(alert is None for _, alert in self.relay.pushes))
        self.relay.pushes.clear()
        self.now += 2 * 86400  # down for two days: everyone is woken at once on the way back
        self.assertEqual(self.server.wake_once(), 1440)
        # A restart after 3 hours down: the new process wakes the phones of those 3 hours, from the store.
        if self.store == "file":
            self.server.devices._save()  # the phones were added above with saving switched off
        restarted = self.make_server(lambda text, priority: None, max_devices=self.shared.DEFAULT_MAX_DEVICES)
        self.now += 3 * 3600
        self.assertEqual(restarted.wake_once(), sum(1 for device_id in ids if (
            self.now - 3 * 3600) % 86400 <= restarted.wake_slot(device_id) < self.now % 86400))
        self.assertGreater(restarted.devices.count(), 1000)

    def test_a_wake_answered_gone_forgets_the_phone_and_a_failed_one_waits_for_tomorrow(self):
        kept = self.server.devices.register("kept", (4.71, -74.07))["device_id"]
        dead = self.server.devices.register("dead", (4.71, -74.07))["device_id"]
        failing = self.server.devices.register("failing", (4.71, -74.07))["device_id"]
        answers = {"kept": {"status": "sent"}, "dead": {"status": "gone"}, "failing": {"status": "failed", "reason": "apns_503"}}

        class Relay:
            calls = []

            def wake(_, handles):
                Relay.calls.append(list(handles))
                return [answers[handle] for handle in handles]
        self.relay = Relay()
        self.now += 2 * 86400
        self.server.woken_until = self.now - 2 * 86400
        self.assertEqual(self.server.wake_once(), 3)
        self.assertEqual(set(self.server.devices.ids()), {kept, failing})
        self.assertEqual(len(Relay.calls), 1)  # no retry, no sleep: tomorrow's wake is the retry
        self.assertEqual(self.events, [])
        self.assertIn("apns_503", self.notices[-1][0])

    def live_phone(self, call):
        key = call("POST", "/v1/register", {"handle": "h", "lat": SharedTest.RIO_GRANDE[0], "lon": SharedTest.RIO_GRANDE[1]})[1]["device_key"]
        self.server.state.see(self.login("wide3", SharedTest.RIO_GRANDE))
        self.assertEqual(call("GET", "/v1/status", key=key)[1]["channel_ok"], True)
        return key

    def crisis_push(self, identity, at, alert_id="cmid:2344b296f4fac74a", kind="sos_alert"):
        return {"at": at, "kind": "push", "identity": identity, "repeated": None,
                "alerts": [{"id": alert_id, "kind": kind, "mode": "live", "title": "South Florida floods"}]}

    def references(self, *crises):
        """Listener logins that each got one crisis at login: (identity, alert id, cells)."""
        for identity, alert_id, cells in crises:
            self.server.reference.see({"at": self.now, "kind": "login", "identity": identity,
                                       "topics": [f"ea.{cell}" for cell in cells]})
            self.server.reference.see(self.crisis_push(identity, self.now + 0.5, alert_id=alert_id))

    def canary_answers(self, *answers):
        """The canary logs in once per answer: a set of crisis ids that came, or an exception."""
        calls, answers = [], iter(answers)

        def canary(identity_path, topics, expect):
            calls.append((sorted(topics), sorted(expect)))
            answer = next(answers)
            if isinstance(answer, Exception):
                raise answer
            return answer
        self.server.canary = canary
        return calls

    def test_one_crisis_that_ended_while_another_arrives_is_retired_and_the_phones_stay_quiet(self):
        call = self.serve()
        key = self.live_phone(call)
        self.references(("miami", "cmid:floods", ["88d9b"]), ("manila", "cmid:typhoon", ["33a85", "33a87"]))
        calls = self.canary_answers({"cmid:typhoon"}, {"cmid:typhoon"})
        self.assertTrue(self.server.canary_once())
        self.assertEqual(calls[0], (["ea.33a85", "ea.33a87", "ea.88d9b"], ["cmid:floods", "cmid:typhoon"]))  # one login
        self.assertEqual(call("GET", "/v1/status", key=key)[1]["channel_ok"], True)
        self.assertIn("la crisis cmid:floods ya no llega al conectar a ea.88d9b", self.notices[-1][0])
        self.assertIn("Los teléfonos no se avisan por esto", self.notices[-1][0])
        self.assertTrue(self.server.canary_once())  # the ended one is not asked for again
        self.assertEqual(calls[1], (["ea.33a85", "ea.33a87"], ["cmid:typhoon"]))
        self.assertEqual(len(self.notices), 1)

    def test_every_reference_silent_in_one_login_warns_every_phone_until_one_comes_back(self):
        call = self.serve()
        key = self.live_phone(call)
        self.references(("miami", "cmid:floods", ["88d9b"]), ("manila", "cmid:typhoon", ["33a85"]))
        self.canary_answers(set(), set(), {"cmid:floods", "cmid:typhoon"})
        self.assertFalse(self.server.canary_once())
        status = call("GET", "/v1/status", key=key)[1]
        self.assertEqual((status["channel_ok"], status["covered"]), (False, False))
        self.assertIn("none of 2 running crises came again at login", self.notices[-1][0])
        self.assertIn("Todos los teléfonos muestran ahora", self.notices[-1][0])
        self.assertFalse(self.server.canary_once())
        self.assertEqual(len(self.notices), 1)  # told once
        self.assertEqual(self.server.retired, {})  # nothing is called ended when everything is silent
        self.assertTrue(self.server.canary_once())
        self.assertEqual(self.notices[-1], ("Servidor compartido: el canario recibe otra vez.", "default"))
        self.assertEqual(call("GET", "/v1/status", key=key)[1]["channel_ok"], True)

    def test_a_single_silent_reference_is_retired_and_only_the_admin_hears(self):
        call = self.serve()
        key = self.live_phone(call)
        self.references(("miami", "cmid:floods", ["88d9b"]))
        calls = self.canary_answers(set(), {"cmid:floods"})
        self.assertFalse(self.server.canary_once())
        self.assertEqual(call("GET", "/v1/status", key=key)[1]["channel_ok"], True)
        self.assertIn("cmid:floods ya no llega", self.notices[-1][0])
        self.assertIsNone(self.server.canary_once())  # no reference left: the admin hears that too
        self.assertIn("no hay ninguna celda", self.notices[-1][0])
        self.now += 3600  # a listener login gets the same crisis again: it is a reference once more
        self.references(("miami", "cmid:floods", ["88d9b"]))
        self.assertTrue(self.server.canary_once())
        self.assertEqual(calls[-1], (["ea.88d9b"], ["cmid:floods"]))
        self.assertEqual([priority for _, priority in self.notices], ["high", "high", "default"])

    def test_with_no_crisis_cell_known_only_the_admin_hears_and_a_new_one_is_used(self):
        call = self.serve()
        key = self.live_phone(call)
        calls = self.canary_answers({"cmid:2344b296f4fac74a"})
        self.server.start_tail()
        self.assertIsNone(self.server.canary_once())
        self.assertEqual(calls, [])  # nothing to log in to
        self.assertEqual(call("GET", "/v1/status", key=key)[1]["channel_ok"], True)
        self.assertIn("Los teléfonos no se avisan por esto", self.notices[-1][0])
        self.assertIsNone(self.server.canary_once())
        self.assertEqual(len(self.notices), 1)
        self.append({"at": self.now, "kind": "login", "identity": "listener3",
                     "topics": ["ea.54907", "ea.56c8b", "ea.88d9b", "ea.89d31"]},
                    self.crisis_push("listener3", self.now + 0.4))
        self.server.tail_once()
        self.assertTrue(self.server.canary_once())
        self.assertEqual(calls, [(["ea.54907", "ea.56c8b", "ea.88d9b", "ea.89d31"], ["cmid:2344b296f4fac74a"])])
        self.assertEqual(self.notices[-1], ("Servidor compartido: el canario tiene otra vez una celda de referencia.", "default"))

    def test_a_canary_that_cannot_log_in_is_told_and_the_phones_stay_quiet(self):
        call = self.serve()
        key = self.live_phone(call)
        self.references(("miami", "cmid:floods", ["88d9b"]), ("manila", "cmid:typhoon", ["33a85"]))
        self.canary_answers(self.topic.LoginRefused("login refused: 401"), {"cmid:floods", "cmid:typhoon"})
        self.assertIsNone(self.server.canary_once())
        self.assertIn("LoginRefused: login refused: 401", self.notices[-1][0])
        self.assertEqual(call("GET", "/v1/status", key=key)[1]["channel_ok"], True)
        self.assertTrue(self.server.canary_once())
        self.assertEqual(self.notices[-1], ("Servidor compartido: el canario se conecta otra vez.", "default"))

    def test_more_crises_than_one_login_carries_are_left_out_whole_and_not_called_ended(self):
        for n in range(13):  # 13 crises of 4 cells: 52 cells, one login carries 50
            self.now += 1
            self.references((f"l{n}", f"cmid:{n:02}", [f"{n:02x}{k}" for k in range(4)]))
        calls = self.canary_answers({f"cmid:{n:02}" for n in range(1, 13)})
        self.assertTrue(self.server.canary_once())
        topics, expect = calls[0]
        self.assertEqual((len(topics), expect), (48, [f"cmid:{n:02}" for n in range(1, 13)]))  # the oldest left out
        self.assertEqual(self.server.retired, {})  # left out is not ended
        self.assertIn("1 quedan fuera por ahora", self.notices[-1][0])

    def test_with_canary_place_any_crisis_counts_and_its_silence_is_told_to_the_admin(self):
        self.server.canary_override = ["ea.88d9b"]
        calls = self.canary_answers({"cmid:any"}, set())
        self.assertTrue(self.server.canary_once())
        self.assertEqual(calls[0], (["ea.88d9b"], []))
        self.assertFalse(self.server.canary_once())
        self.assertTrue(self.server.canary_ok)
        self.assertIn("--canary-place ya no llega", self.notices[-1][0])

    def test_the_reference_cells_are_narrowed_from_the_logins_that_got_the_crisis_and_those_that_did_not(self):
        reference = self.shared.CrisisReference()
        t = self.now
        wide = [f"ea.{n:05x}" for n in range(50)]
        lines = [
            {"at": t - 3 * 86400, "kind": "login", "identity": "old", "topics": ["ea.aaaaa"]},  # older than 2 days
            self.crisis_push("old", t - 3 * 86400 + 1, alert_id="cmid:old"),
            {"at": t - 600, "kind": "login", "identity": "wide", "topics": wide},
            self.crisis_push("wide", t - 599),
        ]
        for line in lines:
            reference.see(line)
        self.assertEqual(reference.references(t), {})  # 50 candidate cells: too many to tell which one
        reference.see({"at": t - 500, "kind": "login", "identity": "b", "topics": ["ea.00003", "ea.00007", "ea.fffff"]})
        reference.see(self.crisis_push("b", t - 470))
        self.assertEqual(reference.references(t), {"cmid:2344b296f4fac74a": ["ea.00003", "ea.00007"]})
        reference.see({"at": t - 400, "kind": "login", "identity": "c", "topics": ["ea.00007"]})
        reference.see(self.crisis_push("c", t - 300))  # 100 s after its login: not the re-send at login
        self.assertEqual(reference.references(t), {"cmid:2344b296f4fac74a": ["ea.00003"]})
        self.assertEqual(reference.references(t, {"cmid:2344b296f4fac74a": t - 450}), {})  # retired after b's login
        self.assertEqual(reference.references(t, {"cmid:2344b296f4fac74a": t - 550}),
                         {"cmid:2344b296f4fac74a": ["ea.00003"]})  # b's login got it after it was retired: back
        reference.see({"at": t - 200, "kind": "login", "identity": "d", "topics": ["ea.00003"]})
        self.assertEqual(reference.references(t), {})  # the crisis ended: a login to its cell got nothing
        reference.see(self.crisis_push("d", t - 199, kind="earthquake"))
        self.assertEqual(reference.references(t), {})  # an earthquake is not a crisis reference

    def test_the_canary_login_returns_the_crises_that_came_and_forgets_a_refused_identity(self):
        def crisis_stanza(alert_id):
            return (self.topic.TAG_DATA, {"crisis": alert_id})
        frames, refuse = [], []
        topic = self.topic

        class Connection:
            def __init__(self, identity, topics):
                self.identity, self.topics = identity, topics

            def connect(self):
                if refuse:
                    raise topic.LoginRefused("refused")

            def next_frame(self):
                return frames.pop(0) if frames else None

            def close(self):
                pass
        path = self.dir / "canary.identity.json"
        fresh = {"android_id": 1, "security_token": 2, "last_checkin": time.time(), "checkin_interval_s": 86400}
        decoded = {"a": [{"id": "cmid:a", "kind": "sos_alert"}], "b": [{"id": "cmid:b", "kind": "public_alert"}],
                   "q": [{"id": "quake", "kind": "earthquake"}]}
        with mock.patch.object(self.topic, "Connection", Connection), \
                mock.patch.object(self.topic, "checkin", return_value=fresh) as checkin, \
                mock.patch.object(self.topic, "text", return_value="com.google.android.gms"), \
                mock.patch.object(self.topic, "first", side_effect=lambda fields, *_: fields["crisis"]), \
                mock.patch.object(self.topic, "decode_alerts", side_effect=lambda raw: decoded[raw]):
            frames += [None, (self.topic.TAG_DATA, {"crisis": "q"}), (self.topic.TAG_DATA, {"crisis": "a"}),
                       (self.topic.TAG_DATA, {"crisis": "b"})]
            started = time.monotonic()
            self.assertEqual(self.shared.canary_login(path, ["ea.88d9b"], {"cmid:a", "cmid:b"}, wait_s=30),
                             {"cmid:a", "cmid:b"})
            self.assertLess(time.monotonic() - started, 5)  # stops as soon as every expected crisis came
            self.assertEqual((json.loads(path.read_text()), oct(path.stat().st_mode & 0o777)), (fresh, "0o600"))
            self.assertEqual(self.shared.canary_login(path, ["ea.88d9b"], {"cmid:a"}, wait_s=0.05), set())
            self.assertEqual(checkin.call_count, 1)  # the identity is kept between runs
            refuse.append(True)
            with self.assertRaises(self.topic.LoginRefused):
                self.shared.canary_login(path, ["ea.88d9b"], wait_s=0.05)
            self.assertEqual(json.loads(path.read_text()), {})  # the next run checks in afresh

    def test_a_catalog_quake_near_a_phone_with_no_alert_makes_the_channel_suspect(self):
        import catalogs
        (alert,) = self.topic.decode_alerts(self.PANAMA_M445)
        self.now = alert["origin"] + catalogs.SETTLE_S + 60
        self.server.started = alert["origin"] - 3600
        call = self.serve()
        key = self.live_phone(call)
        quake = {"time": alert["origin"] + 1, "lat": alert["lat"], "lon": alert["lon"], "mag": 4.6, "source": "EMSC", "id": "e1"}
        far = {**quake, "lat": 35.68, "lon": 139.69, "mag": 6.0, "id": "e2"}  # no phone near Tokyo
        small = {**quake, "mag": 3.9, "id": "e3", "time": alert["origin"] - 600}  # below what Google alerts
        asked = []
        catalog = {"events": [quake, far, small], "problems": []}

        def world_events(since):
            asked.append(since.timestamp())
            return list(catalog["events"]), list(catalog["problems"])
        self.server.world_events = world_events
        (missed,) = self.server.missed_once()
        self.assertEqual(missed["id"], "e1")
        self.assertAlmostEqual(asked[0], alert["origin"] - 3600, places=3)  # from the server start, not before
        self.assertEqual(call("GET", "/v1/status", key=key)[1]["channel_ok"], False)
        self.assertIn("M4.6 7.76, -81.36 19:51 UTC", self.notices[-1][0])
        self.assertEqual(self.notices[-1][1], "high")
        self.server.received.append({"origin": alert["origin"], "lat": alert["lat"], "lon": alert["lon"]})
        self.assertEqual(self.server.missed_once(), [])  # the alert did come: not missed
        self.assertEqual(self.notices[-1][1], "default")
        self.assertEqual(call("GET", "/v1/status", key=key)[1]["channel_ok"], True)
        catalog["problems"] = ["USGS failed: timed out"]
        self.server.missed_once()
        self.assertIn("USGS failed: timed out", self.notices[-1][0])  # a catalog that fails is never read as "none"
        self.assertEqual(call("GET", "/v1/status", key=key)[1]["channel_ok"], True)

    def test_only_a_quake_google_surely_alerts_warns_every_phone_and_one_at_the_edge_goes_to_the_admin(self):
        import catalogs
        (alert,) = self.topic.decode_alerts(self.PANAMA_M445)
        self.now = alert["origin"] + catalogs.SETTLE_S + 60
        self.server.started = alert["origin"] - 3600
        call = self.serve()
        key = self.live_phone(call)
        lat, lon = SharedTest.RIO_GRANDE
        edge = {"time": alert["origin"] - 900, "lat": lat + 20 / 111.2, "lon": lon, "mag": 4.2, "source": "SGC", "id": "e4"}
        catalog = [edge]
        self.server.world_events = lambda since: (list(catalog), [])
        self.assertEqual(self.server.missed_once(), [])  # M4.2 at 20 km: Google alerts nothing below M4.5 there
        self.assertEqual(call("GET", "/v1/status", key=key)[1]["channel_ok"], True)
        self.assertIn("cerca del borde", self.notices[-1][0])
        self.assertIn("los teléfonos no se avisan", self.notices[-1][0])
        sure = {"time": alert["origin"] - 1800, "lat": lat + 50 / 111.2, "lon": lon, "mag": 5.0, "source": "USGS", "id": "e5"}
        catalog.append(sure)
        (missed,) = self.server.missed_once()  # M5.0 at 50 km: inside the 78 km Google alerts for M5.0
        self.assertEqual(missed["id"], "e5")
        self.assertEqual(call("GET", "/v1/status", key=key)[1]["channel_ok"], False)
        catalog.clear()
        self.server.missed_once()
        self.assertEqual(call("GET", "/v1/status", key=key)[1]["channel_ok"], True)
        self.assertEqual([priority for _, priority in self.notices], ["high", "high", "default", "default"])

    def test_a_quake_still_settling_in_the_catalogs_is_not_judged_yet(self):
        import catalogs
        (alert,) = self.topic.decode_alerts(self.PANAMA_M445)
        self.server.devices.register("h", self.shared.round_position(*SharedTest.RIO_GRANDE))
        self.server.started = alert["origin"] - 3600
        self.now = alert["origin"] + catalogs.SETTLE_S - 1
        quake = {"time": alert["origin"], "lat": alert["lat"], "lon": alert["lon"], "mag": 4.6, "source": "EMSC", "id": "e1"}
        self.server.world_events = lambda since: ([quake], [])
        self.assertEqual(self.server.missed_once(), [])

    def working_for(self, seconds, alive=True):
        """The watch and the record once a minute, with a listener whose login stays alive."""
        for _ in range(int(seconds) // 60):
            self.now += 60
            if alive:
                self.server.state.see({"at": self.now, "kind": "alive", "identity": "wide1"})
            self.server.record_once()

    def week(self, call, key):
        return call("GET", "/v1/status", key=key)[1]["last_7_days"]

    def test_status_carries_the_last_7_days_and_a_restart_keeps_them(self):
        call = self.serve()
        key = self.join_and_listen(call)
        self.assertNotIn("last_7_days", call("GET", "/v1/status", key=key)[1])
        self.working_for(2 * 86400)
        self.assertEqual(self.week(call, key), {"label": "stable", "since": int(self.now) - 2 * 86400 + 60, "percent_up": 100,
                                                "outage_count": 0, "outages": [], "proven": None})
        self.working_for(1200, alive=False)  # the listener is killed
        self.assertEqual([outage["kind"] for outage in self.week(call, key)["outages"]], ["channel"])
        self.working_for(600)
        self.now += 7200
        self.server = self.make_server(lambda *_: None)
        self.server.state.see(self.login("wide1", SharedTest.RIO_GRANDE))
        self.server.record_once()
        call = self.serve()
        self.assertEqual([outage["kind"] for outage in self.week(call, key)["outages"]], ["off", "channel"])
        self.assertEqual(self.week(call, key)["label"], "unstable")

    def join_and_listen(self, call):
        key = call("POST", "/v1/register", {"handle": "h", "lat": SharedTest.RIO_GRANDE[0], "lon": SharedTest.RIO_GRANDE[1]})[1]["device_key"]
        self.server.state.see(self.login("wide1", SharedTest.RIO_GRANDE))
        return key

    def test_a_phone_where_google_does_not_alert_is_never_covered_and_its_alert_still_goes_out(self):
        call = self.serve()
        for name, place, alerts_here in (("San Diego", (32.72, -117.16), "yes"), ("Tijuana", (32.49, -116.96), "no"),
                                         ("the border", (32.54, -117.03), "unknown"), ("Hong Kong", (22.28, 114.16), "no")):
            with self.subTest(name):
                key = call("POST", "/v1/register", {"handle": name, "lat": place[0], "lon": place[1]})[1]["device_key"]
                self.server.state.see(self.login("wide1", place))
                status = call("GET", "/v1/status", key=key)[1]
                self.assertEqual({field: status[field] for field in ("covered", "alerts_here", "listening", "channel_ok", "receptor_up")},
                                 {"covered": alerts_here == "yes", "alerts_here": alerts_here, "listening": True,
                                  "channel_ok": True, "receptor_up": True})
        (alert,) = self.topic.decode_alerts(self.PANAMA_M445)
        call("POST", "/v1/register", {"handle": "h-rio", "lat": SharedTest.RIO_GRANDE[0], "lon": SharedTest.RIO_GRANDE[1]})
        with mock.patch.object(catalogs, "google_alerts_at", lambda lat, lon: "no"):
            self.server.start_tail()
            self.append({"at": self.now, "kind": "push", "identity": "wide1", "alerts": [{**alert, "mode": "live"}]})
            self.server.tail_once()
        self.assertIn(["h-rio"], [list(handles) for handles, _ in self.relay.pushes])

    def test_a_quake_where_google_does_not_alert_puts_no_phone_in_doubt(self):
        import shared
        def judge(place):
            quake = {"id": "a", "source": "USGS", "time": 1000.0, "mag": 6.5, "lat": place[0], "lon": place[1]}
            expected, possible = shared.missed_quakes([quake], [place], [], 0, 2000)
            return len(expected), len(possible)
        self.assertEqual(judge(SharedTest.RIO_GRANDE), (1, 0))
        self.assertEqual(judge((19.43, -99.13)), (0, 0), "Mexico City")
        self.assertEqual(judge((32.54, -117.03)), (0, 1), "at the border only the admin hears it")

    def test_a_missed_quake_warns_now_and_leaves_the_week_alone(self):
        call = self.serve()
        key = self.join_and_listen(call)
        self.working_for(2 * 86400)
        self.server.missed_ok = False
        self.working_for(6 * 3600)
        self.assertFalse(call("GET", "/v1/status", key=key)[1]["channel_ok"])
        self.assertEqual((self.week(call, key)["label"], self.week(call, key)["outages"]), ("stable", []))

    def test_a_silent_canary_is_a_channel_outage_and_a_cell_not_listened_to_is_none(self):
        call = self.serve()
        self.join_and_listen(call)
        tokyo = call("POST", "/v1/register", {"handle": "t", "lat": self.TOKYO[0], "lon": self.TOKYO[1]})[1]["device_key"]
        self.working_for(2 * 86400)
        self.assertFalse(call("GET", "/v1/status", key=tokyo)[1]["listening"])
        self.assertEqual(self.week(call, tokyo)["outages"], [])
        self.server.canary_ok = False
        self.working_for(600)
        self.assertEqual([outage["kind"] for outage in self.week(call, tokyo)["outages"]], ["channel"])

    def test_one_failed_round_of_pushes_counts_15_minutes_and_one_phone_among_others_none(self):
        call = self.serve()
        key = self.join_and_listen(call)
        self.working_for(2 * 86400)
        self.relay.push = lambda handles, alert: [{"status": "sent"}, {"status": "failed", "reason": "apns"}]
        self.server.fanout.send_round({"d_1": "h1", "d_2": "h2"}, None)
        self.assertFalse(self.server.fanout.relay_ok)
        self.relay.push = lambda handles, alert: [{"status": "failed", "reason": "apns"}]
        self.server.fanout.send_round({"d_2": "h2"}, None)  # its retry alone
        self.working_for(3600)
        self.assertEqual(self.week(call, key)["outages"], [])
        self.server.fanout.send_round({"d_2": "h2"}, None)
        self.working_for(6 * 3600)
        self.assertFalse(call("GET", "/v1/status", key=key)[1]["relay_ok"], "now still says it")
        (outage,) = self.week(call, key)["outages"]
        self.assertEqual(outage["kind"], "relay")
        self.assertLessEqual(outage["end"] - outage["start"], 16 * 60)

    def test_a_relay_that_keeps_failing_is_one_long_outage(self):
        call = self.serve()
        key = self.join_and_listen(call)
        self.working_for(2 * 86400)
        self.relay.push = lambda handles, alert: [{"status": "failed", "reason": "apns"}]
        for _ in range(12):
            self.server.fanout.send_round({"d_1": "h1"}, None)
            self.working_for(600)
        (outage,) = self.week(call, key)["outages"]
        self.assertGreaterEqual(self.now - outage["start"], 7200)

    def test_a_real_alert_and_an_answered_canary_prove_the_channel(self):
        call = self.serve()
        key = self.join_and_listen(call)
        self.working_for(600)
        self.server.start_tail()
        (alert,) = self.topic.decode_alerts(self.PANAMA_M445)
        for mode, expected in (("test", None), ("live", {"at": int(self.now), "by": "alert"})):
            self.append({"at": self.now, "kind": "push", "identity": "wide1", "alerts": [{**alert, "mode": mode}]})
            self.server.tail_once()
            self.assertEqual(self.week(call, key)["proven"], expected)
        self.now += 3600
        self.server.canary_override = ["ea.8fae3"]
        self.server.canary = lambda path, topics, expect: set()
        self.server.canary_once()
        self.assertEqual(self.week(call, key)["proven"]["by"], "alert", "a silent canary proves nothing")
        self.server.canary = lambda path, topics, expect: {"cmid:floods"}
        self.server.canary_once()
        self.assertEqual(self.week(call, key)["proven"], {"at": int(self.now), "by": "canary"})

    def test_a_proof_that_cannot_be_written_is_told_and_the_next_alert_still_goes_out(self):
        with mock.patch.object(self.server.reliability, "write_proof", side_effect=OSError("disk full")):
            self.server.prove(self.now, "alert")
            self.server.prove(self.now, "alert")
        self.assertEqual([text for text, _ in self.notices], ["Servidor compartido: the last proof falla (OSError: disk full)."])
        self.server.prove(self.now, "alert")
        self.assertEqual(len(self.notices), 2)

    def test_no_login_ever_seen_is_down_since_the_server_started(self):
        self.assertEqual(self.server.state.down_since(self.now + 600), self.now)

    def test_status_says_whether_the_phones_cell_is_listened_to_and_the_channel_is_up(self):
        call = self.serve()
        key = call("POST", "/v1/register", {"handle": "h", "lat": SharedTest.RIO_GRANDE[0], "lon": SharedTest.RIO_GRANDE[1]})[1]["device_key"]
        tokyo = call("POST", "/v1/register", {"handle": "t", "lat": self.TOKYO[0], "lon": self.TOKYO[1]})[1]["device_key"]
        self.assertEqual(call("GET", "/v1/status", key=key)[1], {
            "receptor": "canarito", "covered": False, "alerts_here": "yes", "receptor_up": False, "relay_ok": True, "following": True,
            "listening": False, "channel_ok": False})  # no login yet: unknown is never shown as fine
        self.server.state.see(self.login("a", SharedTest.RIO_GRANDE))
        self.server.state.see(self.login("b", self.MONTIJO))
        self.assertEqual(call("GET", "/v1/status", key=key)[1]["covered"], True)
        self.assertEqual({k: call("GET", "/v1/status", key=tokyo)[1][k] for k in ("covered", "listening", "channel_ok")},
                         {"covered": False, "listening": False, "channel_ok": True})
        self.server.state.see({"at": self.now, "kind": "disconnected", "identity": "b"})
        self.assertEqual(call("GET", "/v1/status", key=key)[1]["channel_ok"], True)  # a reconnect gets 5 minutes
        self.now += 301
        self.server.state.see({"at": self.now, "kind": "alive", "identity": "a"})
        self.assertEqual(call("GET", "/v1/status", key=key)[1]["channel_ok"], False)
        self.server.watch_once()
        self.assertIn("canal de alertas", self.notices[-1][0])
        self.server.state.see({"at": self.now, "kind": "closed", "identity": "b"})  # closed on purpose
        self.server.watch_once()
        self.assertEqual(self.notices[-1], ("Servidor compartido: el canal de alertas volvió.", "default"))
        self.assertEqual(call("GET", "/v1/status", key=key)[1]["covered"], True)


class SharedOnTableTest(SharedTest):
    """Every SharedTest case on aws_store (the DynamoDB store) over its in-memory table."""
    store = "table"


class AwsStoreTest(unittest.TestCase):
    """What only the table has: rows past `expires`, the COUNT cap and POS counts (serverless-design.md section 2)."""

    def setUp(self):
        self.now = 1_796_759_526
        self.table = aws_store.FakeTable()

    def test_an_expired_login_row_does_not_exist(self):
        live = {"pk": "LOGIN", "sk": "B#wide1", "cells": ["8fae3"], "up": True, "since": self.now - 600,
                "heard": self.now - 30, "expires": self.now + 3570}
        # A run killed at its timeout: still "up", heard 2 h ago, its 1 h TTL passed but the row not deleted yet.
        dead = {"pk": "LOGIN", "sk": "A#wide1", "cells": ["8fae3"], "up": True, "since": self.now - 9000,
                "heard": self.now - 7200, "expires": self.now - 3600}
        self.table.put(live)
        self.table.put(dead)
        state = aws_store.listener_state(self.table, started=self.now - 86400, now=self.now)
        self.assertEqual((state.down_since(self.now), state.live_cells(self.now)), (None, {"8fae3"}))
        self.table.delete("LOGIN", "B#wide1")
        state = aws_store.listener_state(self.table, started=self.now - 86400, now=self.now)
        self.assertEqual(state.down_since(self.now), self.now - 86400, "no live login at all is down")

    def test_an_expired_cell_row_is_not_listened_to(self):
        cells = aws_store.Cells(self.table, clock=lambda: self.now)
        self.table.put({"pk": "CELL", "sk": "8fae3", "expires": self.now - 1})
        self.table.put({"pk": "CELL", "sk": "8fae5", "expires": self.now + 1})
        self.assertEqual(cells.tokens(), {"8fae5"})

    def test_the_cap_holds_and_positions_count_phones(self):
        devices = aws_store.Devices(self.table, max_devices=2, clock=lambda: self.now)
        first = devices.register("h1", (4.71, -74.07))
        second = devices.register("h2", (4.71, -74.07))
        self.assertIsNone(devices.register("h3", (6.25, -75.56)), "full")
        self.assertEqual((devices.count(), devices.positions()[1]), (2, [(4.71, -74.07)]))
        version = devices.positions()[0]
        devices.set_position(first["device_id"], (6.25, -75.56))
        self.assertEqual(devices.positions()[1], [(4.71, -74.07), (6.25, -75.56)])
        self.assertNotEqual(devices.positions()[0], version)
        devices.remove(second["device_id"])
        devices.remove(second["device_id"])  # a second DELETE changes nothing
        self.assertEqual((devices.count(), devices.positions()[1]), (1, [(6.25, -75.56)]))
        self.assertIsNotNone(devices.register("h3", (6.25, -75.56)), "room again")
        self.assertEqual(devices.ids_at((6.25, -75.56)) and sorted(devices.handles(devices.ids_at((6.25, -75.56))).values()),
                         ["h1", "h3"])
        self.assertIsNone(devices.by_key("not a key"))

    def test_a_dead_handle_forgets_the_phone_only_if_it_did_not_send_a_new_one(self):
        import shared
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for devices in (aws_store.Devices(self.table), shared.Devices(Path(folder.name) / "devices.json")):
            phone = devices.register("old", (4.71, -74.07))["device_id"]
            devices.ids_at((4.71, -74.07))  # the fan-out read "old"
            devices.set_handle(phone, "new")  # meanwhile the phone sent a new token
            devices.forget(phone, "old")  # and the relay called the old one dead
            self.assertEqual(devices.handles([phone]), {phone: "new"})
            devices.forget(phone, "new")
            self.assertEqual(devices.count(), 0)


class FakeAws:
    """lambda_app.Aws: remembers the async invokes, answers the Free Tier API from a script."""

    def __init__(self):
        self.invoked, self.failures, self.push_answers = [], [], []
        self.free_tier_rows = [{"service": "AWS Lambda", "usageType": "Global-Request", "forecastedUsageAmount": 300_000,
                                "limit": 1_000_000},
                               {"service": "AWS Lambda", "usageType": "Global-Lambda-GB-Second",
                                "forecastedUsageAmount": 380_000, "limit": 400_000}]
        self.free_tier_calls = 0

    def invoke_async(self, function, payload):
        if self.failures:
            raise self.failures.pop(0)
        self.invoked.append((function, payload))

    def free_tier(self):
        self.free_tier_calls += 1
        return self.free_tier_rows

    def invoke(self, function, payload):
        """A synchronous invoke of the push function: answers as relay/handler.js does, or as scripted
        (an exception, or a status per handle)."""
        self.invoked.append((function, payload))
        answer = self.push_answers.pop(0) if self.push_answers else "sent"
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, tuple):  # (FunctionError, payload) as the Lambda API gives them
            return answer
        return None, {"statusCode": 200, "body": json.dumps({"results": [{"status": answer}] * len(payload["handles"])})}


class LambdaAppTest(unittest.TestCase):
    """lambda_app.py, one fake event per trigger, on the in-memory table (design core-2)."""

    def setUp(self):
        import lambda_app
        import shared
        import topic
        self.lambda_app, self.shared, self.topic = lambda_app, shared, topic
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.now = 1_796_759_526.0
        self.table, self.relay, self.aws, self.notices = aws_store.FakeTable(), FakeRelay([]), FakeAws(), []
        self.canaries = []
        quiet = mock.patch("sys.stdout", io.StringIO())  # the request log line; its test reads it itself
        quiet.start()
        self.addCleanup(quiet.stop)
        self.app = lambda_app.App(self.table, self.aws, lambda: self.relay, lambda text, priority: self.notices.append(text),
                                  listener="canarito-listener", own_function="canarito-server",
                                  admin_link="https://ntfy.example.org/admin-x", clock=lambda: self.now,
                                  sleep=self.advance, canary=self.canary, world_events=lambda since: ([], []), home=folder.name)

    def advance(self, seconds):
        self.now += seconds

    def canary(self, identity_path, topics, expect):
        self.canaries.append(topics)
        identity_path.write_text('{"android_id": 7}')
        return set(expect)

    def url(self, method, path, body=None, key=None, address="203.0.113.7", raw=None):
        event = {"version": "2.0", "rawPath": path, "headers": {"Authorization": f"Bearer {key}"} if key else {},
                 "requestContext": {"http": {"method": method, "path": path, "sourceIp": address}},
                 "body": raw if raw is not None else (json.dumps(body) if body is not None else None),
                 "isBase64Encoded": False}
        answer = self.app.handle(event)
        return answer["statusCode"], json.loads(answer["body"]) if answer["body"] else None

    def join(self, handle="h1", position=SharedTest.RIO_GRANDE, address="203.0.113.7"):
        return self.url("POST", "/v1/register", {"handle": handle, "lat": position[0], "lon": position[1]}, address=address)

    def alert_record(self, **changes):
        (alert,) = self.topic.decode_alerts(SharedTest.PANAMA_M445)
        alert = {**alert, **changes}
        return {"eventName": "INSERT", "dynamodb": {"NewImage": {
            "pk": {"S": "ALERT"}, "sk": {"S": f"{alert['id']}#abc"}, "alert": {"S": json.dumps(alert)},
            "received": {"N": str(alert["origin"] + 1)}, "expires": {"N": str(int(self.now) + 172800)}}}}, alert

    def test_the_function_url_answers_as_the_contract_and_logs_no_address_key_or_body(self):
        output = io.StringIO()
        with mock.patch("sys.stdout", output):
            status, joined = self.join()
            key = joined["device_key"]
            self.assertEqual(status, 200)
            status, answer = self.url("GET", "/v1/status", key=key)
            self.assertEqual((status, answer["listening"], answer["channel_ok"]), (200, False, False))  # no login yet
            encoded = base64.b64encode(json.dumps({"lat": 6.25, "lon": -75.56}).encode()).decode()
            answer = self.app.handle({"rawPath": "/v1/position", "headers": {"authorization": f"Bearer {key}"},
                                      "requestContext": {"http": {"method": "POST", "sourceIp": "203.0.113.7"}},
                                      "body": encoded, "isBase64Encoded": True})
            self.assertEqual(answer["statusCode"], 204)
            self.assertEqual(self.url("POST", "/v1/register", raw="x" * 3000)[0], 413)
            self.assertEqual(self.url("GET", "/v1/nothing")[0], 404)
            self.assertEqual(self.url("GET", "/v1/status", key="wrong")[0], 401)
            self.assertEqual([self.join(address="198.51.100.9")[0] for _ in range(11)], [200] * 10 + [429])
        log = output.getvalue()
        self.assertIn("POST /v1/register 200", log)
        for secret in ("203.0.113.7", "198.51.100.9", key, "h1", "6.25"):
            self.assertNotIn(secret, log)

    def join_through_the_forwarder(self, phone, key="the-key", cloudflare="162.158.0.1"):
        return self.app.handle({
            "rawPath": "/v1/register", "body": json.dumps({"handle": f"h-{phone}", "lat": 7.78, "lon": -81.42}),
            "headers": {"x-canarito-address": phone, "x-canarito-forwarder": key},
            "requestContext": {"http": {"method": "POST", "sourceIp": cloudflare}}})["statusCode"]

    def test_behind_the_forwarder_the_join_limit_counts_each_phones_own_address(self):
        self.app.forwarder_key_hash = hashlib.sha256(b"the-key").hexdigest()
        self.assertEqual({self.join_through_the_forwarder(f"203.0.113.{number}") for number in range(30)}, {200})
        self.assertEqual([self.join_through_the_forwarder("198.51.100.9") for _ in range(11)], [200] * 10 + [429])

    def test_an_address_without_the_right_key_is_not_believed(self):
        for key_hash, key in ((hashlib.sha256(b"the-key").hexdigest(), "a guess"), ("", ""), ("", "the-key"),
                              (hashlib.sha256(b"").hexdigest(), "")):
            with self.subTest(key_hash=key_hash, key=key):
                self.app.forwarder_key_hash = key_hash
                self.app.server.register_limit.times.clear()
                answers = [self.join_through_the_forwarder(f"203.0.113.{number}", key) for number in range(11)]
                self.assertEqual(answers, [200] * 10 + [429], "ten for the one address that really called")

    def test_an_alert_row_reaches_the_phones_and_a_retry_or_revision_tells_no_one_twice(self):
        self.join("h-rio")
        record, alert = self.alert_record()
        self.assertEqual(self.app.handle({"Records": [record]}), {"phones": 1})
        ((handles, sent),) = self.relay.pushes
        self.assertEqual((handles, sent["loc_key"]), (["h-rio"], "ALERT_BE_AWARE_M"))
        self.assertEqual(self.table.get("DECIDER", "-")["version"], 1)
        self.app.handle({"Records": [record, self.alert_record(id="revision")[0]]})  # the stream gives it again
        self.assertEqual(len(self.relay.pushes), 1)
        self.assertEqual(self.table.get("DECIDER", "-")["version"], 3)
        self.assertEqual(self.app.handle({"Records": [{"eventName": "REMOVE", "dynamodb": {}}]}), {"phones": 0})

    def test_a_lost_decider_race_judges_again_and_the_place_is_told_once(self):
        self.join("h-rio")
        write = self.table.put_versioned

        def another_container_first(item):
            self.table.put_versioned = write
            write(item)  # the other container judged the same alert and told the place
            return False
        self.table.put_versioned = another_container_first
        self.assertEqual(self.app.handle({"Records": [self.alert_record()[0]]}), {"phones": 0})
        self.assertEqual((self.relay.pushes, self.table.get("DECIDER", "-")["version"]), ([], 2))

    def test_a_fan_out_that_fails_is_told_and_raised_so_the_stream_retries(self):
        self.join("h-rio")
        broken = mock.Mock(side_effect=OSError("table unreachable"))
        with mock.patch.object(self.table, "put_versioned", broken), self.assertRaises(OSError):
            self.app.handle({"Records": [self.alert_record()[0]]})
        self.assertTrue(any("la alerta" in text for text in self.notices))  # decider_failed
        self.assertTrue(any("the fan-out falla (OSError: table unreachable)" in text for text in self.notices))
        self.assertIsNotNone(self.table.get("NOTICE", "failed:the fan-out"))
        self.app.handle({"Records": [self.alert_record()[0]]})
        self.assertEqual((self.notices[-1], self.table.get("NOTICE", "failed:the fan-out")),
                         ("Servidor compartido: funciona otra vez.", None))

    def test_the_schedule_input_in_the_runbook_reaches_the_tick_and_awss_default_event_does_not(self):
        runbook = (Path(__file__).parent / "deploy/RUNBOOK.md").read_text()
        (documented,) = re.findall(r"^    Input: '(.+)'$", runbook, re.MULTILINE)
        with mock.patch.object(self.lambda_app, "APP", self.app):
            self.assertIn("the watch", self.lambda_app.handler(json.loads(documented), None)["ran"])
            default = {"version": "0", "detail-type": "Scheduled Event", "source": "aws.scheduler", "resources": [], "detail": "{}"}
            with self.assertRaisesRegex(ValueError, "unknown event"):
                self.lambda_app.handler(default, None)

    def test_the_tick_starts_listener_runs_by_the_lease_rule(self):
        self.assertEqual(self.app.start_listener(), "A")  # no lease at all
        lease = {"pk": "LEASE", "sk": "A", "run_id": "r1", "started": self.now, "heard": self.now, "expires": self.now + 1800}
        self.table.put(lease)
        self.assertIsNone(self.app.start_listener())  # a young run listens
        self.now += 1649
        self.table.put({**lease, "heard": self.now})
        self.assertIsNone(self.app.start_listener())
        self.now += 1
        self.table.put({**lease, "heard": self.now})
        self.assertEqual(self.app.start_listener(), "B")  # 1,650 s old: its successor starts now
        self.table.put({"pk": "LEASE", "sk": "B", "run_id": "r2", "started": self.now, "heard": self.now, "expires": self.now + 1800})
        self.assertIsNone(self.app.start_listener())  # both live, the newest young
        self.now += 181  # B's run went silent (crashed), A's ended
        self.table.put({**lease, "heard": self.now - 200})
        self.assertEqual(self.app.start_listener(), "A")
        admin = "https://ntfy.example.org/admin-x"
        self.assertEqual([payload for _, payload in self.aws.invoked],
                         [{"set": "A", "admin": admin}, {"set": "B", "admin": admin}, {"set": "A", "admin": admin}])
        with self.assertRaises(ValueError):
            self.lambda_app.App(self.table, self.aws, None, None, "l", "s", admin_link="http://ntfy.example.org/x")

    def test_the_tick_runs_each_job_in_order_when_due_and_a_failing_job_is_told_once(self):
        first = self.app.handle({"job": "tick"})
        self.assertEqual(first["ran"], ["listener runs", "the watch", "the daily wake", "the reliability record", "the missed-quake check",
                                        "the canary", "the proof check", "cells", "positions", "the free-tier meter"])
        self.assertEqual(self.aws.invoked, [("canarito-listener", {"set": "A", "admin": "https://ntfy.example.org/admin-x"}),
                                            ("canarito-server", {"job": "canary"})])
        self.assertEqual(sum("canal de alertas" in text for text in self.notices), 1)  # no login: the channel is down
        self.now += 60
        self.aws.failures = [RuntimeError("throttled")]
        self.assertEqual(self.app.handle({"job": "tick"})["ran"], ["listener runs", "the watch", "the reliability record"])
        self.assertEqual(sum("canal de alertas" in text for text in self.notices), 1, "told once, across invocations")
        self.assertIn("Servidor compartido: listener runs falla (RuntimeError: throttled).", self.notices)
        self.now += 60
        self.app.handle({"job": "tick"})
        self.assertEqual(self.notices[-1], "Servidor compartido: funciona otra vez.")
        self.now += 600
        self.assertIn("the daily wake", self.app.handle({"job": "tick"})["ran"])

    def test_a_phone_at_longitude_0_does_not_stop_the_daily_cells_of_the_others(self):
        bogota = (4.71, -74.07)
        for handle, position in (("h-bogota", bogota), ("h-greenwich", (51.48, 0.0)), ("h-equator", (0.0, -78.45))):
            self.assertEqual(self.join(handle, position)[0], 200)
        for day in range(9):  # longer than a cell is kept, and nobody moves
            self.app.handle({"job": "tick"})
            self.assertLessEqual(set(self.shared.cells_around(*bogota)), self.app.server.cells.tokens(), day)
            self.now += 86400
        self.assertFalse(any("celdas" in text or "cells" in text for text in self.notices), self.notices)

    def test_the_daily_wake_keeps_its_cursor_in_the_table(self):
        self.join("h-wake")
        self.table.put({"pk": "WAKE", "sk": "-", "woken_until": int(self.now) - 2 * 86400})
        self.assertEqual(self.app.wake(), 1)  # down for two days: everyone at once
        self.assertEqual(self.relay.pushes, [(["h-wake"], None)])
        self.assertEqual(self.table.get("WAKE", "-")["woken_until"], int(self.now))

    def test_positions_are_recounted_from_the_phones(self):
        self.join("h1")
        self.join("h2", (6.25, -75.56))
        self.table.put({"pk": "POS", "sk": "7.78,-81.42", "n": 3})  # off after a crash
        self.table.put({"pk": "POS", "sk": "6.25,-75.56", "n": 0})
        self.table.put({"pk": "POS", "sk": "1.00,1.00", "n": 0})  # nobody left there
        self.app.recount_positions()
        self.assertEqual({row["sk"]: row["n"] for row in self.table.query("POS")}, {"6.25,-75.56": 1, "7.78,-81.42": 1})

    def test_an_alarm_is_told_once_and_its_end_too(self):
        alarm = {"source": "aws.cloudwatch", "detail-type": "CloudWatch Alarm State Change",
                 "detail": {"alarmName": "canarito-listener-invocations", "state": {"value": "ALARM", "reason": "no run in 35 min"}}}
        self.app.handle(alarm)
        self.app.handle(alarm)
        self.assertEqual(self.notices, ["Servidor compartido: alarma de AWS canarito-listener-invocations (no run in 35 min)."])
        self.app.handle({**alarm, "detail": {**alarm["detail"], "state": {"value": "OK"}}})
        self.assertEqual(self.notices[-1], "Servidor compartido: la alarma de AWS canarito-listener-invocations volvió a estar bien.")
        self.assertEqual(self.table.query("NOTICE"), [])

    def test_the_meter_warns_on_aws_forecast_of_requests_and_can_be_off(self):
        self.assertEqual(self.app.meter(), 0.3)
        self.assertEqual(self.notices, [], "GB-seconds near the limit are only told inside a requests notice")
        self.aws.free_tier_rows[0]["forecastedUsageAmount"] = 850_000
        self.app.meter()
        self.assertEqual(self.notices, ["Servidor compartido: AWS prevé 850,000 de 1,000,000 llamadas gratis de Lambda "
                                        "este mes, más del 80 %. GB-s: 380,000 / 400,000. Revisa antes de que cobre."])
        self.app.meter_on = False
        calls = self.aws.free_tier_calls
        self.assertIsNone(self.app.meter())
        self.assertEqual(self.aws.free_tier_calls, calls)

    def test_the_canary_job_reads_crises_from_the_login_rows_and_keeps_its_identity(self):
        self.assertEqual(self.app.handle({"job": "canary"}), {"answered": None})  # no reference cell known
        self.assertIn("ninguna celda", self.notices[-1])
        date = time.strftime("%Y-%m-%d", time.gmtime(self.now))
        self.table.put({"pk": f"LOGINLOG#{date}", "sk": f"{int(self.now) - 600}#A#wide1", "topics": ["ea.8fae3"],
                        "crisis": ["crisis-1"], "expires": int(self.now) + 86400})
        self.table.put({"pk": f"LOGINLOG#{date}", "sk": f"{int(self.now) - 500}#A#wide2", "topics": ["ea.8fae5"],
                        "crisis": ["crisis-2"], "expires": int(self.now) - 1})  # past expires: does not exist
        self.assertEqual(self.app.handle({"job": "canary"}), {"answered": True})
        self.assertEqual(self.canaries, [["ea.8fae3"]])
        self.assertEqual(self.table.get("ID#canary", "canary")["identity"], '{"android_id": 7}')

    def test_a_flood_breaker_alarm_makes_status_unhealthy_and_names_the_closed_url(self):
        self.app.breakers, self.app.breaker_prefix = {"canarito-server-flood": "server"}, "canarito-flood-"
        key = self.join("h-rio")[1]["device_key"]
        self.table.put({"pk": "LOGIN", "sk": "A#wide1", "cells": [self.topic.cell_token(7.78, -81.42)], "up": True,
                        "since": self.now - 60, "heard": self.now - 10, "expires": self.now + 3600})
        self.assertTrue(self.url("GET", "/v1/status", key=key)[1]["covered"])

        def alarm(name, value):
            self.app.handle({"source": "aws.cloudwatch", "detail-type": "CloudWatch Alarm State Change",
                             "detail": {"alarmName": name, "state": {"value": value, "reason": "3,214 calls in 1 min"}}})
        alarm("canarito-server-flood", "ALARM")
        self.assertEqual(self.notices[-1], "Servidor compartido: AWS cerró la URL del servidor por exceso de llamadas "
                                           "(alarma canarito-server-flood). Mientras siga cerrada, los teléfonos ven que "
                                           "las alertas pueden no llegar.")
        status = self.url("GET", "/v1/status", key=key)[1]
        self.assertEqual((status["covered"], status["channel_ok"], status["relay_ok"]), (False, False, True))
        alarm("canarito-flood-relay-url", "ALARM")  # by prefix; "relay" in the name
        self.assertIn("URL del relé", self.notices[-1])
        self.assertFalse(self.url("GET", "/v1/status", key=key)[1]["relay_ok"])
        alarm("canarito-server-flood", "OK")
        alarm("canarito-flood-relay-url", "OK")
        self.assertEqual(self.notices[-2:], ["Servidor compartido: la URL del servidor está abierta otra vez.",
                                             "Servidor compartido: la URL del relé está abierta otra vez."])
        self.assertTrue(self.url("GET", "/v1/status", key=key)[1]["covered"])

    def tick_for(self, minutes):
        for _ in range(minutes):
            self.now += 60
            self.table.put({"pk": "LOGIN", "sk": "A#wide1", "cells": [self.topic.cell_token(7.78, -81.42)], "up": True,
                            "since": self.now - 60, "heard": self.now - 10, "expires": self.now + 3600})
            self.app.handle({"job": "tick"})

    def week(self, key):
        return self.url("GET", "/v1/status", key=key)[1]["last_7_days"]

    def test_a_quiet_day_of_ticks_writes_the_record_720_times_and_the_status_reads_it(self):
        key = self.join()[1]["device_key"]
        self.tick_for(5)
        written, put = [], self.table.put
        self.table.put = lambda item: (written.append((item["pk"], len(json.dumps(item)))), put(item))
        self.tick_for(1440)
        sizes = [size for pk, size in written if pk == "RELIABILITY"]
        self.assertEqual(len(sizes), 720)
        self.assertLess(max(sizes), 1024, "one write unit each")
        self.assertNotIn("PROVEN", {pk for pk, _ in written})
        self.assertEqual((self.week(key)["label"], self.week(key)["percent_up"]), ("stable", 100))

    def test_a_closed_url_alone_is_not_an_outage_and_ticks_that_stopped_are(self):
        key = self.join()[1]["device_key"]
        self.tick_for(1500)
        for name in ("flood-server", "flood-relay"):
            self.app.handle({"source": "aws.cloudwatch", "detail": {"alarmName": f"mimbre-canarito-{name}", "state": {"value": "ALARM"}}})
        self.tick_for(120)
        status = self.url("GET", "/v1/status", key=key)[1]
        self.assertEqual((status["channel_ok"], status["relay_ok"]), (False, False))
        self.assertEqual((status["last_7_days"]["label"], status["last_7_days"]["outages"]), ("stable", []))
        self.now += 1800
        self.assertEqual([(outage["kind"], outage["end"]) for outage in self.week(key)["outages"]], [("off", None)])

    def test_a_relay_that_reached_nobody_is_remembered_across_invocations_for_15_minutes(self):
        key = self.join()[1]["device_key"]
        self.tick_for(1500)
        self.relay.answers = [appserver.RelayError("503")]
        self.app.server.fanout.reached_at = 0
        self.now = self.now - self.now % 86400 + self.app.server.wake_slot(self.table.all_devices()[0]["device_id"]) + 86400
        self.table.put({"pk": "WAKE", "sk": "-", "woken_until": int(self.now) - 300})
        self.table.put({"pk": "RELIABILITY", "sk": "-", "version": 1, "record": json.dumps(
            {"since": int(self.now) - 3 * 86400, "alive": int(self.now), "open": None, "outages": [], "flapping": False})})
        self.tick_for(1)
        self.assertTrue(self.table.get("NOTICE", "relay")["silent_at"])
        self.app.server.fanout.relay_silent_at = None  # another container, with no memory of it
        self.tick_for(10)
        self.assertEqual([(outage["kind"], outage["end"]) for outage in self.week(key)["outages"]], [("relay", None)])
        self.tick_for(60)
        (outage,) = self.week(key)["outages"]
        self.assertLessEqual(outage["end"] - outage["start"], 17 * 60)
        self.assertFalse(self.url("GET", "/v1/status", key=key)[1]["relay_ok"])

    def test_an_alert_from_the_stream_and_the_canary_prove_the_channel(self):
        key = self.join()[1]["device_key"]
        self.tick_for(2)
        self.assertIsNone(self.week(key)["proven"])
        record, alert = self.alert_record()
        self.app.handle({"Records": [record]})
        self.assertEqual(self.week(key)["proven"], {"at": int(alert["origin"] + 1), "by": "alert"})

    def test_a_damaged_record_leaves_the_field_out_of_the_status_and_the_tick_tells_it(self):
        key = self.join()[1]["device_key"]
        self.tick_for(2)
        self.assertIn("last_7_days", self.url("GET", "/v1/status", key=key)[1])
        for damaged in ("{half a rec", "[]", "{}", '{"since": 1}'):
            with self.subTest(damaged=damaged):
                self.table.put({"pk": "RELIABILITY", "sk": "-", "version": 5, "record": damaged})
                code, status = self.url("GET", "/v1/status", key=key)
                self.assertEqual((code, status["covered"], "last_7_days" in status), (200, True, False))
        self.tick_for(1)
        self.assertTrue(any("the reliability record falla" in text for text in self.notices))

    def test_five_days_with_nothing_proven_is_told_once_to_the_admin_and_not_to_the_phones(self):
        key = self.join()[1]["device_key"]
        told = lambda: [text for text in self.notices if "sin probar" in text or "así que funciona" in text]  # noqa: E731
        self.tick_for(1)
        self.now += 5 * 86400 - 120
        self.tick_for(1)
        self.assertEqual(told(), [])
        self.now += 3600
        self.tick_for(1)
        self.now += 3600
        self.tick_for(1)
        self.assertEqual(told(), ["Servidor compartido: el canal de alertas está sin probar: en 5 días no llegó nada por él. Eso "
                                  "solo no es una falla: puede ser calma, o un canal que quedó mudo, y desde aquí no se "
                                  "distingue. Los teléfonos no se avisan por esto."])
        self.assertTrue(self.url("GET", "/v1/status", key=key)[1]["channel_ok"])
        self.table.put({"pk": "PROVEN", "sk": "-", "at": int(self.now), "by": "witness"})  # as lambda.rs writes it
        self.now += 3600
        self.tick_for(1)
        self.assertEqual(told()[1:], ["Servidor compartido: llegó algo por el canal de alertas, así que funciona."])
        self.assertEqual(self.week(key)["proven"]["by"], "witness")

    def test_a_proof_row_in_the_stream_reaches_no_phone(self):
        self.join()
        record, _ = self.alert_record()
        record["dynamodb"]["NewImage"]["pk"] = {"S": "PROVEN"}
        self.assertEqual(self.app.handle({"Records": [record]}), {"phones": 0})
        self.assertEqual(self.relay.pushes, [])

    def test_two_ticks_at_the_same_moment_run_the_canary_once(self):
        canaries = lambda: sum(payload == {"job": "canary"} for _, payload in self.aws.invoked)
        for _ in range(2):  # the first time, with no JOB row yet, and when the canary is due again
            stale = self.table.query("JOB")  # what a second tick that AWS delivered at the same moment reads
            before = canaries()
            self.assertIn("the canary", self.app.handle({"job": "tick"})["ran"])
            read = self.table.query
            with mock.patch.object(self.table, "query", lambda pk: stale if pk == "JOB" else read(pk)):
                second = self.app.handle({"job": "tick"})["ran"]
            self.assertEqual(canaries() - before, 1)
            self.assertEqual(second, ["listener runs", "the watch", "the reliability record"])
            self.now += self.shared.CANARY_EVERY_S

    def test_two_ticks_at_once_do_not_undo_each_other(self):
        first, second = aws_store.Reliability(self.table), aws_store.Reliability(self.table)
        self.assertEqual((first.read(), second.read()), (None, None))
        first.write({"since": 1})
        second.write({"since": 2})
        self.assertEqual(second.read(), {"since": 1})
        second.write({"since": 3})
        self.assertEqual(first.read(), {"since": 3})

    def test_the_stacks_breaker_alarm_names_are_the_default(self):
        alarm = {"source": "aws.cloudwatch", "detail": {"alarmName": "mimbre-canarito-flood-relay", "state": {"value": "ALARM"}}}
        self.app.handle(alarm)
        self.assertIn("URL del relé", self.notices[-1])
        self.assertEqual(self.table.get("NOTICE", "breaker:mimbre-canarito-flood-relay")["url"], "relay")
        self.app.handle({**alarm, "detail": {**alarm["detail"], "state": {"value": "OK"}}})
        self.assertEqual(self.table.query("NOTICE"), [])

    def test_the_url_function_never_invokes_anything(self):
        self.aws.failures = [AssertionError("the URL path invoked")] * 10
        key = self.join()[1]["device_key"]
        for method, path, body in (("GET", "/v1/status", None), ("POST", "/v1/position", {"lat": 6.25, "lon": -75.56}),
                                   ("POST", "/v1/test", None), ("PUT", "/v1/device", {"handle": "h2"}),
                                   ("DELETE", "/v1/device", None)):
            self.assertLess(self.url(method, path, body, key=key)[0], 300, path)
        self.assertEqual(self.aws.invoked, [])

    def test_a_throttled_relay_in_the_fan_out_is_told_never_silent(self):
        self.join("h-rio")
        self.relay.answers = [appserver.RelayError("relay answered 429 rate_limited", 429, "rate_limited")] * 100
        record, alert = self.alert_record()
        self.now = alert["origin"] + 1
        self.assertEqual(self.app.handle({"Records": [record]}), {"phones": 1})
        self.assertIn("Servidor compartido: el relé no entrega (relay answered 429 rate_limited).", self.notices)
        self.assertTrue(any("1 teléfonos no recibieron la alerta" in text for text in self.notices))  # after 3 minutes
        self.assertIsNotNone(self.table.get("NOTICE", "relay"))

    def with_push_function(self):
        pusher = self.lambda_app.InvokeRelay(self.aws, "canarito-push", "b2" * 16)
        self.app.server.fanout.relay_loader = lambda: pusher

    def test_with_a_push_function_alerts_and_wakes_go_by_direct_invoke_and_the_test_push_by_the_url(self):
        self.with_push_function()
        key = self.join("h-rio")[1]["device_key"]
        record, alert = self.alert_record()
        self.assertEqual(self.app.handle({"Records": [record]}), {"phones": 1})
        ((function, payload),) = self.aws.invoked
        self.assertEqual((function, payload["server_id"], payload["handles"], payload["critical"]),
                         ("canarito-push", "b2" * 16, ["h-rio"], False))
        self.assertEqual(payload["alert"]["loc_key"], "ALERT_BE_AWARE_M")
        self.table.put({"pk": "WAKE", "sk": "-", "woken_until": int(self.now) - 2 * 86400})
        self.app.wake()
        self.assertEqual(self.aws.invoked[-1][1], {"server_id": "b2" * 16, "handles": ["h-rio"], "wake": True})
        self.assertEqual(self.relay.pushes, [], "the public relay URL was not used for alerts or wakes")
        self.assertEqual(self.url("POST", "/v1/test", key=key)[0], 204)
        self.assertEqual(len(self.relay.pushes), 1, "the test push goes through the URL")

    def test_a_dead_handle_answered_by_the_push_function_is_forgotten(self):
        self.with_push_function()
        self.join("h-rio")
        self.aws.push_answers = ["gone"]
        self.app.handle({"Records": [self.alert_record()[0]]})
        self.assertEqual(self.app.server.devices.count(), 0)

    def push_function_failing(self, answer):
        """Every invoke fails with `answer` for the alert's 3 minutes: told, retried, then raised."""
        self.with_push_function()
        self.join("h-rio")
        self.aws.push_answers = [answer] * 100
        record, alert = self.alert_record()
        self.now = alert["origin"] + 1
        with self.assertRaises(RuntimeError) as raised:
            self.app.handle({"Records": [record]})
        self.assertIn("1 phones not reached", str(raised.exception))
        self.assertGreater(len(self.aws.invoked), 3, "retried inside the alert's 3 minutes first")
        self.assertTrue(any("1 teléfonos no recibieron la alerta" in text for text in self.notices))
        self.assertIsNotNone(self.table.get("NOTICE", "failed:the fan-out"))
        self.assertEqual(self.app.server.devices.count(), 1, "a failure is not a dead phone")
        return alert

    def test_a_throttled_push_function_is_told_and_then_raised(self):
        throttled = type("TooManyRequestsException", (Exception,), {})
        self.push_function_failing(throttled("Rate exceeded"))
        self.assertIn("Servidor compartido: el relé no entrega (push function not reached (TooManyRequestsException)).",
                      self.notices)

    def test_a_push_function_that_crashes_is_told_and_then_raised(self):
        alert = self.push_function_failing(("Unhandled", {"errorMessage": "x"}))
        self.assertIn("Servidor compartido: el relé no entrega (push function failed (Unhandled)).", self.notices)
        self.aws.push_answers = []  # it works again: the next alert goes out and the notices close
        self.app.handle({"Records": [self.alert_record(id="next", origin=alert["origin"] + 7200)[0]]})
        self.assertIn("Servidor compartido: el relé entrega otra vez.", self.notices)
        self.assertEqual(self.notices[-1], "Servidor compartido: funciona otra vez.")

    def test_a_throttle_then_answers_that_still_fail_is_raised_too(self):
        throttled = type("TooManyRequestsException", (Exception,), {})
        alert = self.push_function_failing(throttled("Rate exceeded"))  # raised once all calls are throttled
        self.aws.push_answers = [throttled("Rate exceeded")] + ["failed"] * 100  # later calls run, APNs fails
        self.aws.invoked.clear()
        self.now = alert["origin"] + 7201
        with self.assertRaises(RuntimeError):
            self.app.handle({"Records": [self.alert_record(id="next", origin=alert["origin"] + 7200)[0]]})
        self.assertGreater(len(self.aws.invoked), 3)

    def test_a_relay_refusal_through_the_push_function_is_told_but_not_raised(self):
        self.with_push_function()
        self.join("h-rio")
        self.aws.push_answers = [(None, {"statusCode": 429, "body": '{"error":"rate_limited"}'})] * 100
        record, alert = self.alert_record()
        self.now = alert["origin"] + 1
        self.app.handle({"Records": [record]})
        self.assertIn("Servidor compartido: el relé no entrega (push function answered 429 rate_limited).", self.notices)

    def metrics(self, work):
        """The metric lines `work` wrote, as deploy/daily.py reads them."""
        output = io.StringIO()
        with mock.patch("sys.stdout", output):
            try:
                work()
            except Exception:  # noqa: BLE001 - what it wrote before it failed is the point
                pass
        lines = [json.loads(line) for line in output.getvalue().splitlines() if line.startswith("{")]
        self.assertTrue(all(line.pop("canarito") == "metric" for line in lines))
        return lines

    def test_a_fan_out_counts_who_was_due_who_got_it_and_how_late(self):
        self.join("h-rio")
        record, alert = self.alert_record()
        self.now = alert["origin"] + 4
        self.assertEqual(self.metrics(lambda: self.app.handle({"Records": [record]})),
                         [{"kind": "fanout", "due": 1, "unreached": 0, "pushes": {"sent": 1}, "slowest_s": 3.0, "from_origin_s": 4.0}])
        self.assertEqual(self.metrics(lambda: self.app.handle({"Records": [record]})),
                         [{"kind": "fanout", "due": 0, "unreached": 0, "pushes": {}}], "judged again, nobody due")

    def test_a_refused_push_is_counted_by_its_code_and_the_phone_as_not_reached(self):
        self.with_push_function()
        self.join("h-rio")
        refused = json.dumps({"results": [{"status": "failed", "reason": "apns_403_InvalidProviderToken"}]})
        self.aws.push_answers = [(None, {"statusCode": 200, "body": refused})] * 100
        record, alert = self.alert_record()
        self.now = alert["origin"] + 1
        (line,) = self.metrics(lambda: self.app.handle({"Records": [record]}))
        self.assertEqual((line["due"], line["unreached"], list(line["pushes"])), (1, 1, ["apns_403_InvalidProviderToken"]))
        self.assertNotIn("slowest_s", line)

    def test_the_wake_and_the_pulse_are_counted_and_an_open_problem_stays_in_every_pulse(self):
        self.join("h-rio")
        self.table.put({"pk": "WAKE", "sk": "-", "woken_until": int(self.now) - 2 * 86400})
        lines = self.metrics(lambda: self.app.handle({"job": "tick"}))
        self.assertEqual(lines, [{"kind": "wake", "due": 1, "pushes": {"sent": 1}}, {"kind": "pulse", "phones": 1, "open": ["channel"]}])
        self.now += 60
        self.assertEqual(self.metrics(lambda: self.app.handle({"job": "tick"})), [], "one every 10 minutes")
        self.now += 600
        self.assertEqual(self.metrics(lambda: self.app.handle({"job": "tick"}))[-1], {"kind": "pulse", "phones": 1, "open": ["channel"]})

    def test_a_wake_answer_is_a_status_read_soon_after_the_phones_second_and_counts_once(self):
        key = self.join("h-rio")[1]["device_key"]
        slot = self.app.server.wake_slot(aws_store.device_id_for(key))
        status = lambda: self.url("GET", "/v1/status", key=key)  # noqa: E731
        self.now = self.now // 86400 * 86400 + slot - 5
        self.assertEqual(self.metrics(status), [], "before its wake: the person opened the app")
        self.now += 400
        self.assertEqual(self.metrics(status), [{"kind": "wake_answered"}])
        self.assertEqual(self.metrics(status), [], "the same answer is not two phones")
        self.now += 1200
        self.assertEqual(self.metrics(status), [])
        self.now += 86400 - 1000
        self.assertEqual(self.metrics(status), [{"kind": "wake_answered"}], "the next day's")

    def test_a_join_is_counted_by_its_answer_and_the_apps_build(self):
        def join(body, agent="Canarito/7 CFNetwork/3860.100.1 Darwin/25.0.0"):
            return self.metrics(lambda: self.app.handle({
                "rawPath": "/v1/register", "headers": {"User-Agent": agent}, "body": json.dumps(body),
                "requestContext": {"http": {"method": "POST", "sourceIp": "203.0.113.7"}}}))
        good = {"handle": "h1", "lat": 7.78, "lon": -81.42}
        self.assertEqual(join(good), [{"kind": "join", "code": "ok", "build": "7"}])
        self.assertEqual(join({"handle": "h1"}), [{"kind": "join", "code": "bad_request", "build": "7"}])
        self.assertEqual(join(good, agent="curl/8.5 203.0.113.7"), [{"kind": "join", "code": "ok", "build": "none"}])
        self.assertEqual(join(good, agent='Canarito/7"x" CFNetwork'), [{"kind": "join", "code": "ok", "build": "none"}])
        with mock.patch.object(self.table, "add", side_effect=OSError("table unreachable")):
            self.assertEqual(join(good), [{"kind": "join", "code": "crashed", "build": "7"}])

    def test_the_canary_line_says_what_the_canary_proved(self):
        run = lambda: self.metrics(lambda: self.app.handle({"job": "canary"}))  # noqa: E731
        self.assertEqual(run(), [{"kind": "canary", "code": "nothing_to_test"}])
        date = time.strftime("%Y-%m-%d", time.gmtime(self.now))
        for number in (1, 2):
            self.table.put({"pk": f"LOGINLOG#{date}", "sk": f"{int(self.now) - 600 + number}#A#wide{number}",
                            "topics": [f"ea.8fae{number}"], "crisis": [f"crisis-{number}"], "expires": int(self.now) + 86400})
        self.assertEqual(run(), [{"kind": "canary", "code": "answered"}])
        self.app.server.canary = mock.Mock(return_value=set())
        self.assertEqual(run(), [{"kind": "canary", "code": "silent"}])
        self.app.server.canary = mock.Mock(side_effect=OSError("no route"))
        self.assertIsNotNone(self.table.get("NOTICE", "canary"), "still open from the silent run")
        self.assertEqual(run(), [{"kind": "canary", "code": "error"}])
        for number in (1, 2):
            self.table.delete(f"LOGINLOG#{date}", f"{int(self.now) - 600 + number}#A#wide{number}")
        self.assertIsNotNone(self.table.get("NOTICE", "canary_error"), "still open from the failed run")
        self.assertEqual(run(), [{"kind": "canary", "code": "nothing_to_test"}])

    def test_an_unknown_event_is_an_error_and_is_not_printed(self):
        output = io.StringIO()
        with mock.patch("sys.stdout", output), self.assertRaises(ValueError):
            self.app.handle({"secret": "203.0.113.7"})
        self.assertEqual(output.getvalue(), "")


@unittest.skipUnless(os.environ.get("CANARITO_DYNAMODB_LOCAL") and importlib.util.find_spec("boto3"),
                     "needs DynamoDB Local (CANARITO_DYNAMODB_LOCAL=http://127.0.0.1:18000) and boto3")
class LocalDynamoTest(unittest.TestCase):
    """aws_store.DynamoTable against DynamoDB Local: the calls FakeTable stands in for, and one local run of the
    Lambda app (fake events, fake relay) from a register to an ALERT row to the relay."""

    def setUp(self):
        import secrets
        import boto3
        self.client_args = {"endpoint_url": os.environ["CANARITO_DYNAMODB_LOCAL"], "region_name": "us-east-1",
                            "aws_access_key_id": "local", "aws_secret_access_key": "local"}
        self.name = f"canarito-test-{secrets.token_hex(4)}"
        client = boto3.client("dynamodb", **self.client_args)
        client.create_table(
            TableName=self.name, BillingMode="PROVISIONED",
            ProvisionedThroughput={"ReadCapacityUnits": 10, "WriteCapacityUnits": 10},
            AttributeDefinitions=[{"AttributeName": name, "AttributeType": "S"} for name in ("pk", "sk", "pos")],
            KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}],
            GlobalSecondaryIndexes=[{"IndexName": "by_pos", "KeySchema": [{"AttributeName": "pos", "KeyType": "HASH"}],
                                     "Projection": {"ProjectionType": "INCLUDE", "NonKeyAttributes": ["handle", "device_id"]},
                                     "ProvisionedThroughput": {"ReadCapacityUnits": 5, "WriteCapacityUnits": 5}}])
        self.addCleanup(client.delete_table, TableName=self.name)
        self.table = aws_store.DynamoTable(self.name, **self.client_args)
        self.now = 1_796_759_526

    def test_the_table_calls_answer_as_the_fake_does(self):
        table, fake = self.table, aws_store.FakeTable()
        for each in (table, fake):
            self.assertEqual([each.add("COUNT", "-", 1, below=2), each.add("COUNT", "-", 1, below=2),
                              each.add("COUNT", "-", 1, below=2)], [1, 2, None])
            each.put({"pk": "DEV#d_1", "sk": "-", "device_id": "d_1", "handle": "h", "pos": "4.71,-74.07"})
            self.assertEqual((each.update("DEV#d_1", "-", {"handle": "h2"}), each.update("DEV#none", "-", {"handle": "x"})),
                             (True, False))
            self.assertIsNone(each.delete("DEV#d_1", "-", only_if={"handle": "h"}))
            self.assertEqual(each.by_pos("4.71,-74.07")[0]["handle"], "h2")
            self.assertEqual([row["device_id"] for row in each.all_devices()], ["d_1"])
            self.assertEqual(each.delete("DEV#d_1", "-", only_if={"handle": "h2"})["device_id"], "d_1")
            self.assertEqual([each.put_versioned({"pk": "DECIDER", "sk": "-", "quakes": "[]", "version": version})
                              for version in (1, 1, 2, 4)], [True, False, True, False])
            self.assertEqual([each.put_if({"pk": "JOB", "sk": "the canary", "last": last}, "last", old)
                              for last, old in ((10, None), (11, None), (12, 10), (13, 10))], [True, False, True, False])
            self.assertEqual(each.get("JOB", "the canary")["last"], 12)
            each.put({"pk": "CELL", "sk": "8fae3", "expires": self.now})
            self.assertEqual(each.query("CELL"), [{"pk": "CELL", "sk": "8fae3", "expires": self.now}])
            self.assertEqual(each.get("COUNT", "-")["n"], 2)

    def test_a_local_run_registers_a_phone_and_an_alert_row_reaches_the_relay(self):
        import lambda_app
        import topic
        from boto3.dynamodb.types import TypeSerializer
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        relay = FakeRelay([])
        app = lambda_app.App(self.table, FakeAws(), lambda: relay, lambda text, priority: None, "canarito-listener",
                             "canarito-server", clock=lambda: self.now, sleep=lambda seconds: None, home=folder.name)
        with mock.patch("sys.stdout", io.StringIO()):
            answer = app.handle({"rawPath": "/v1/register", "headers": {},
                                 "requestContext": {"http": {"method": "POST", "sourceIp": "203.0.113.7"}},
                                 "body": json.dumps({"handle": "h-rio", "lat": 7.7846, "lon": -81.4214})})
        self.assertEqual(answer["statusCode"], 200)
        (alert,) = topic.decode_alerts(SharedTest.PANAMA_M445)
        row = {"pk": "ALERT", "sk": f"{alert['id']}#abc", "alert": json.dumps(alert), "received": int(alert["origin"]) + 1,
               "expires": self.now + 172800}
        self.table.put(row)  # as the listener's sink writes it
        image = {name: TypeSerializer().serialize(value) for name, value in self.table.get("ALERT", row["sk"]).items()}
        self.assertEqual(app.handle({"Records": [{"eventName": "INSERT", "dynamodb": {"NewImage": image}}]}), {"phones": 1})
        self.assertEqual([handles for handles, _ in relay.pushes], [["h-rio"]])
        self.assertEqual(self.table.get("DECIDER", "-")["version"], 1)


class DeployBuildTest(unittest.TestCase):
    """deploy/build.py: what goes into the server zip, and a smoke that fails when a cold start would."""

    def setUp(self):
        spec = importlib.util.spec_from_file_location("deploy_build", Path(__file__).parent / "deploy" / "build.py")
        self.build = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.build)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)

    def test_the_server_zip_holds_every_local_module_its_files_import(self):
        here = Path(__file__).parent
        local = {path.stem for path in here.glob("*.py")}
        imported = set()
        for name in self.build.SERVER:
            if not name.endswith(".py"):
                continue
            imported |= set(re.findall(r"^\s*(?:import|from) (\w+)", (here / name).read_text(), re.MULTILINE)) & local
        self.assertEqual(imported - {Path(name).stem for name in self.build.SERVER}, set())

    def zipped(self, text):
        path = self.dir / f"server-{len(list(self.dir.iterdir()))}.zip"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("lambda_app.py", text)
            for name in ("catalogs.py", "google_alert_areas.bin"):
                archive.write(Path(__file__).with_name(name), name)
        return path

    def test_the_smoke_fails_on_an_aws_sdk_or_network_use_at_import(self):
        smoke = [sys.executable, "-I", "-c", self.build.PYTHON_SMOKE]
        self.assertEqual(self.build.smoke(self.zipped("APP = None\ndef handler(event, context): pass\n"), smoke), (True, "server ok"))
        ok, said = self.build.smoke(self.zipped("import boto3\nAPP = None\ndef handler(event, context): pass\n"), smoke)
        self.assertFalse(ok)
        self.assertIn("boto3 must not load before an event", said)
        ok, said = self.build.smoke(self.zipped("import socket\nsocket.create_connection(('example.org', 443))\n"), smoke)
        self.assertFalse(ok)
        self.assertIn("network is off", said)


class DailyFileTest(unittest.TestCase):
    """deploy/daily.py on a fake aws CLI: what a day's file holds, and that a day not read never reads as quiet."""
    DAY = 1_796_774_400  # 2026-12-09T00:00:00Z

    def setUp(self):
        spec = importlib.util.spec_from_file_location("deploy_daily", Path(__file__).parent / "deploy" / "daily.py")
        self.daily = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.daily)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        self.lines = {
            "listener": [{"kind": "run_start", "set": "A"}, {"kind": "alert"},
                         {"kind": "run_end", "set": "A", "code": "ended", "age_s": 1757.0, "planned_s": 1800}],
            "jobs": [{"kind": "fanout", "due": 30, "unreached": 0, "pushes": {"sent": 29, "gone": 1}, "slowest_s": 2.1, "from_origin_s": 19.4},
                     {"kind": "wake", "due": 30, "pushes": {"sent": 30}}, {"kind": "canary", "code": "answered"},
                     {"kind": "pulse", "phones": 29, "open": []}],
            "server": [{"kind": "join", "code": "ok", "build": "7"}] + [{"kind": "wake_answered"}] * 24,
            "relay": [{"kind": "handle", "code": "ok", "server": "shared"}]}
        self.metrics, self.refused, self.calls = {}, {}, []
        patched = mock.patch.object(self.daily.subprocess, "run", self.aws)
        patched.start()
        self.addCleanup(patched.stop)

    def aws(self, command, **_):
        self.calls.append(command)
        value = lambda flag: command[command.index(flag) + 1]  # noqa: E731
        if command[1] == "logs":
            name = value("--log-group-name").removeprefix("/aws/lambda/canarito-")
            if name in self.refused:
                return mock.Mock(returncode=254, stdout="", stderr=self.refused[name])
            events = [{"timestamp": self.DAY * 1000 + index, "message": line if isinstance(line, str)
                       else json.dumps({"canarito": "metric", **line}) + "\n"} for index, line in enumerate(self.lines[name])]
            return mock.Mock(returncode=0, stdout=json.dumps({"events": events[::-1]}))
        function, metric = value("--dimensions").split("Value=canarito-")[1], value("--metric-name")
        number = self.metrics.get((function, metric), 1 if metric in ("Invocations", "ConcurrentExecutions") else None)
        points = [] if number is None else [{value("--statistics"): float(number)}]
        return mock.Mock(returncode=0, stdout=json.dumps({"Datapoints": points}))

    def run_day(self, *arguments, days=0):
        output = io.StringIO()
        with mock.patch("sys.stdout", output), mock.patch("sys.stderr", output):
            exit_code = self.daily.main([*arguments, "--folder", str(self.dir)], now=self.DAY + (days + 1) * 86400 + 600)
        self.said = output.getvalue()
        path = self.dir / f"{time.strftime('%Y-%m-%d', time.gmtime(self.DAY + days * 86400))}.json"
        return exit_code, json.loads(path.read_text()) if path.exists() else None

    def test_a_quiet_day_says_nothing_new_and_holds_the_numbers(self):
        exit_code, made = self.run_day()
        self.assertEqual((exit_code, made["look_at"], made["nothing_new"]), (0, [], True))
        self.assertIn("nothing_new 2026-12-09", self.said)
        now = {name: {key: cell["now"] for key, cell in cells.items()} for name, cells in made["numbers"].items()}
        self.assertEqual((now["jobs"]["alert_phones_due"], now["jobs"]["alert_phones_sent"], now["jobs"]["alert_phones_dead"],
                          now["jobs"]["alert_slowest_push_s"], now["jobs"]["phones"]), (30, 29, 1, 2.1, 29))
        self.assertEqual(now["people"], {"wake_answer_pct": 80, "handles_without_a_join_try": 0, "days_without_a_join": 0})
        self.assertEqual((now["listener"]["alerts_heard"], now["listener"]["youngest_end_s"]), (1, 1757))
        self.assertEqual((now["lambda"]["push.concurrency_left"], now["lambda"]["push.Throttles"]), (29, 0))
        self.assertIsNone(made["numbers"]["jobs"]["phones"]["before"], "the first file has nothing to compare with")

    def test_it_only_reads_and_only_with_the_watch_profile(self):
        self.run_day()
        self.assertEqual({tuple(call[1:3]) for call in self.calls},
                         {("logs", "filter-log-events"), ("cloudwatch", "get-metric-statistics")})
        self.assertTrue(all(call[call.index("--profile") + 1] == "canarito-watch" for call in self.calls))

    def test_yesterdays_numbers_are_beside_todays_and_a_code_that_stopped_goes_to_zero(self):
        self.lines["jobs"][0]["pushes"]["apns_403_InvalidProviderToken"] = 4
        self.assertIn("push_refused.apns_403_InvalidProviderToken", self.run_day()[1]["look_at"])
        self.lines["jobs"][0]["pushes"] = {"sent": 30}
        self.lines["server"] = self.lines["server"][:13]  # 12 of 30 answered
        exit_code, made = self.run_day(days=1)
        self.assertEqual(made["numbers"]["jobs"]["push_refused.apns_403_InvalidProviderToken"], {"now": 0, "before": 4})
        self.assertEqual(made["numbers"]["people"]["wake_answer_pct"], {"now": 40, "before": 80})
        self.assertEqual((exit_code, made["look_at"], made["before_is"]), (1, ["fewer_phones_answer"], "2026-12-09"))

    def test_a_source_that_cannot_be_read_is_null_and_named_without_the_errors_text(self):
        self.refused["jobs"] = ("An error occurred (AccessDeniedException) when calling the FilterLogEvents operation: "
                                "User: arn:aws:sts::123456789012:assumed-role/x is not authorized")
        exit_code, made = self.run_day()
        self.assertEqual((exit_code, made["look_at"]), (1, ["not_read:jobs:AccessDeniedException"]))
        self.assertIsNone(made["numbers"]["jobs"])
        self.assertIsNone(made["numbers"]["people"]["wake_answer_pct"]["now"])
        self.assertNotIn("123456789012", json.dumps(made) + self.said)

    def test_a_server_not_read_is_not_fewer_phones_answering(self):
        self.run_day()
        self.refused["server"] = "Unable to locate credentials"
        self.assertEqual(self.run_day(days=1)[1]["look_at"], ["not_read:server:aws_exit_254"])

    def test_what_a_person_would_notice_is_named(self):
        self.lines["listener"] += [{"kind": "alert"}, {"kind": "run_start", "set": "B"}, {"kind": "run_start", "set": "B"},
                                   {"kind": "run_end", "set": "B", "code": "ended", "age_s": 900, "planned_s": 1800}]
        self.lines["jobs"] = [{"kind": "fanout", "due": 2, "unreached": 1, "pushes": {"sent": 1}, "slowest_s": 41},
                              {"kind": "canary", "code": "silent"}, {"kind": "pulse", "phones": 2, "open": ["channel"]}]
        self.lines["server"] = [{"kind": "join", "code": "full", "build": "7"}, {"kind": "join", "code": "bad_request", "build": "none"}]
        self.lines["relay"] += [{"kind": "handle", "code": "ok", "server": "shared"}, {"kind": "handle", "code": "ok", "server": "other"}]
        self.metrics = {("push", "Throttles"): 3, ("jobs", "Invocations"): None}
        self.assertEqual(self.run_day()[1]["look_at"], [
            "alert_not_judged", "alert_phones_not_reached", "alert_push_slow", "problem.channel", "canary_failed",
            "canary_proved_nothing", "join.full.build_7", "handles_without_a_join_try", "listener_runs_short",
            "listener_runs_lost", "never_ran:jobs", "throttles:push"])

    def test_phones_that_never_arrive_are_counted_day_after_day(self):
        self.lines["server"] = [{"kind": "wake_answered"}] * 24
        self.lines["relay"] = []
        self.assertEqual([self.run_day(days=days)[1]["look_at"] for days in range(3)], [[], [], ["no_new_phone_for_days"]])
        self.refused["server"] = "Unable to locate credentials"
        self.assertEqual(self.run_day(days=3)[1]["numbers"]["people"]["days_without_a_join"], {"now": 3, "before": 3})

    def test_a_join_whose_build_is_not_read_is_named(self):
        self.lines["server"][0]["build"] = "none"
        self.assertIn("join.ok.build_none", self.run_day()[1]["look_at"])

    def test_only_codes_and_numbers_get_into_the_file(self):
        self.lines["jobs"][0]["pushes"] = {"a token: abc def": 2, "sent": "many"}
        self.lines["jobs"] += [{"kind": "a person's words"}, "not json"]
        made = self.run_day()[1]
        self.assertNotIn("abc def", json.dumps(made))
        self.assertNotIn("words", json.dumps(made))
        self.assertEqual(made["numbers"]["jobs"]["push_refused.unknown"]["now"], 2)
        self.assertEqual(made["numbers"]["jobs"]["unknown_lines"]["now"], 2)
        self.assertIn("unknown_lines:jobs", made["look_at"])

    def test_a_day_with_no_file_is_told_by_the_check_and_by_the_next_file(self):
        self.assertEqual(self.run_day("check")[0], 1)
        self.assertEqual(self.said, "no_file 2026-12-09\n")
        self.run_day()
        self.assertEqual((self.run_day("check")[0], self.said), (0, "nothing_new 2026-12-09\n"))
        self.assertEqual(self.run_day(days=3)[1]["look_at"], ["no_file:2026-12-10", "no_file:2026-12-11"])

    def test_a_day_that_is_not_over_or_past_the_logs_is_refused(self):
        for day in ("2026-12-10", "2026-12-03"):
            self.assertEqual(self.run_day("--day", day)[0], 2, day)
        self.assertEqual((self.calls, list(self.dir.iterdir())), ([], []))


class WatchdogTest(unittest.TestCase):
    """The app server being down must reach the admin, once, and its return too."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.devices = appserver.Devices(Path(self.folder.name))
        self.devices.set_serve_port(8787)
        self.devices.set_server_url("https://canarito.example.org")
        self.sent = []
        self.health = canarito.Health({"name": "sebastian", "language": "es"},
                                      lambda audience, text, priority: self.sent.append((audience, text, priority)))
        self.health.strikes = {}
        self.up = {"127.0.0.1": True, "canarito.example.org": True}
        self.public_page = None

    def opener(self, request, timeout):
        import io
        host = urllib.parse.urlsplit(request.full_url).hostname
        if not self.up[host]:
            raise OSError("Connection refused")
        code, body = self.public_page if host == "canarito.example.org" and self.public_page else (401, b'{"error":"bad_key"}')
        raise urllib.error.HTTPError(request.full_url, code, "x", {}, io.BytesIO(body))

    def round(self):
        canarito.watch_app_server(self.health, self.devices, self.opener)

    def test_nothing_is_watched_until_serve_has_run(self):
        devices = appserver.Devices(Path(self.folder.name) / "other")
        Path(self.folder.name, "other").mkdir()
        canarito.watch_app_server(self.health, devices, self.opener)
        self.assertEqual(self.sent, [])

    def test_healthy_server_says_nothing(self):
        for _ in range(3):
            self.round()
        self.assertEqual(self.sent, [])

    def test_local_down_is_told_to_the_admin_after_two_misses_once_and_clears(self):
        self.up["127.0.0.1"] = False
        self.round()
        self.assertEqual(self.sent, [])
        self.round()
        self.round()
        self.assertEqual([(a, p) for a, _, p in self.sent], [("admin", "high")])
        self.assertIn("canarito.py serve", self.sent[0][1])
        self.up["127.0.0.1"] = True
        self.round()
        self.assertEqual(len(self.sent), 2)
        self.assertIn("responde otra vez", self.sent[1][1])

    def test_public_down_with_local_up_names_the_url(self):
        self.up["canarito.example.org"] = False
        self.round()
        self.round()
        self.assertIn("https://canarito.example.org", self.sent[0][1])
        self.assertEqual(len(self.sent), 1)

    def test_a_tunnel_error_page_is_not_our_server(self):
        self.public_page = (502, b"<html>Bad gateway</html>")
        self.round()
        self.round()
        self.assertIn("502", self.sent[0][1])

    def test_a_dead_local_server_gives_one_notice_not_two(self):
        self.up.update({"127.0.0.1": False, "canarito.example.org": False})
        for _ in range(4):
            self.round()
        self.assertEqual(len(self.sent), 1)

    def test_app_side_problems_never_reach_the_family(self):
        self.up["127.0.0.1"] = False
        for _ in range(2):
            self.round()
        self.health.problem("relay", error="x")
        self.health.clock = lambda: time.time() + canarito.FAMILY_AFTER_S * 2
        self.health.tick()
        self.assertEqual({audience for audience, _, _ in self.sent}, {"admin"})

    def test_only_a_canarito_401_counts_as_up(self):
        def probe(code, body):
            import io

            def opener(request, timeout):
                raise urllib.error.HTTPError(request.full_url, code, "x", {}, io.BytesIO(body))
            return canarito.probe_app_server("http://127.0.0.1:1", opener)
        self.assertIsNone(probe(401, b'{"error":"bad_key"}'))
        self.assertIsNotNone(probe(401, b'{"error":"other"}'))
        self.assertIsNotNone(probe(404, b"nope"))


class SubscribeTextTest(unittest.TestCase):
    def test_the_topic_is_what_people_type_in_ntfy(self):
        self.assertEqual(canarito.topic_of("https://ntfy.sh/canarito-ab12"), "canarito-ab12")
        self.assertEqual(canarito.server_hint("https://ntfy.sh/canarito-ab12"), "")
        self.assertIn("https://ntfy.example.org", canarito.server_hint("https://ntfy.example.org/canarito-ab12"))


class ApkDownloadTest(unittest.TestCase):
    def test_a_file_with_another_hash_is_never_written(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "served.apk"
            source.write_bytes(b"tampered")
            target = Path(folder) / "out.apk"
            good = hashlib.sha256(b"tampered").hexdigest()
            self.assertFalse(canarito.verified_download(source.as_uri(), "0" * 64, target))
            self.assertFalse(target.exists())
            self.assertTrue(canarito.verified_download(source.as_uri(), good, target))
            self.assertEqual(target.read_bytes(), b"tampered")


class SiteBuildTest(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("site_build", Path(__file__).parent / "site" / "build.py")
        self.build = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.build)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.public = Path(folder.name)

    def run_build(self, *arguments):
        with mock.patch("sys.stderr", io.StringIO()) as errors:
            return self.build.main(list(arguments), self.public), errors.getvalue()

    def test_an_unfilled_placeholder_writes_nothing(self):
        self.build.PRIVACY["en"]["intro"] = "Run by {OWNER_NAME}."
        code, errors = self.run_build()
        self.assertEqual(code, 1)
        self.assertIn("en/privacy/index.html: {OWNER_NAME}", errors)
        self.assertEqual(list(self.public.iterdir()), [])

    def test_draft_writes_every_page_and_warns(self):
        self.build.PRIVACY["en"]["intro"] = "Run by {OWNER_NAME}."
        code, errors = self.run_build("--draft")
        self.assertEqual(code, 0)
        self.assertIn("Run by {OWNER_NAME}.", (self.public / "en/privacy/index.html").read_text())
        self.assertTrue((self.public / "index.html").exists())
        self.assertIn("Do not deploy", errors)

    def test_filled_pages_build_without_the_flag(self):
        for strings in [*self.build.PAGES.values(), *self.build.PRIVACY.values(), *self.build.SUPPORT.values()]:
            for key, value in strings.items():
                if isinstance(value, str):
                    strings[key] = self.build.PLACEHOLDER.sub("filled", value)
            if "sections" in strings:
                strings["sections"] = tuple((heading, tuple(self.build.PLACEHOLDER.sub("filled", p) for p in paragraphs))
                                            for heading, paragraphs in strings["sections"])
        code, errors = self.run_build()
        self.assertEqual((code, errors), (0, ""))
        self.assertTrue((self.public / "privacy/index.html").exists())

    def with_policy_start(self, value):
        swift = re.sub(r"(static let policyStart = ).*", lambda line: line[1] + value, self.build.SHARED_SERVER.read_text())
        self.assertIn(f"static let policyStart = {value}\n", swift, "the line site/build.py reads has changed")
        self.build.SHARED_SERVER = self.public / "SharedServer.swift"
        self.build.SHARED_SERVER.write_text(swift)

    def test_the_policys_day_comes_from_the_app_and_the_site_is_not_written_without_it(self):
        self.with_policy_start("nil as String?")
        self.assertEqual({name for _, name in self.build.unfilled(self.build.rendered())}, {"{EFFECTIVE_DATE}"})
        self.assertEqual(self.run_build()[0], 1)
        self.assertEqual(self.run_build("--draft")[0], 0)

    def test_the_policys_day_is_written_in_words_in_both_languages(self):
        self.with_policy_start('"2026-12-20"')
        self.assertEqual(self.run_build(), (0, ""))
        self.assertIn("Esta política rige desde el 20 de diciembre de 2026.", (self.public / "privacy/index.html").read_text())
        self.assertIn("This policy applies from 20 December 2026.", (self.public / "en/privacy/index.html").read_text())

    def test_a_day_the_app_cannot_read_is_refused(self):
        self.with_policy_start('"20 de diciembre"')
        self.assertEqual(self.run_build()[0], 1)
        self.build.SHARED_SERVER.write_text('    static let policyStart = "2026-13-40"\n')
        with self.assertRaises(ValueError):
            self.run_build()

    def test_the_committed_site_is_what_the_build_writes(self):
        for path, html in self.build.rendered().items():
            self.assertEqual((self.build.PUBLIC / path).read_text(), html, f"{path}: run python3 site/build.py")



class SharedServerConstantsTest(unittest.TestCase):
    """What every installed copy of the app carries about the Canarito server, against the places that repeat it."""

    def setUp(self):
        here = Path(__file__).parent
        self.swift = (here / "ios/CanaritoCore/Sources/CanaritoCore/SharedServer.swift").read_text()
        self.forwarder = (here / "forwarder/wrangler.jsonc").read_text()
        self.worker = (here / "forwarder/worker.mjs").read_text()
        spec = importlib.util.spec_from_file_location("site_build", here / "site" / "build.py")
        self.site = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.site)

    def constant(self, name):
        return re.search(rf'{name}: String = "([^"]+)"', self.swift).group(1)

    def test_the_consent_screen_names_the_same_person_as_the_policy(self):
        for language, policy in self.site.PRIVACY.items():
            who = policy["sections"][0][1][0]
            for name in ("operatorName", "operatorPlace", "email", "phone"):
                self.assertIn(self.constant(name), who, f"{language}: {name}")

    def test_the_operators_phone_number_is_only_where_the_law_asks_for_it(self):
        """It is a person's own number. The app (consent and Settings) and the privacy page, in one place each."""
        here, number = Path(__file__).parent, self.constant("phone").split()[-1]
        files = [path for folder in ("ios", "site", "docs", "deploy", "relay", "forwarder", "demo")
                 for path in (here / folder).rglob("*")
                 if path.suffix in (".swift", ".py", ".md", ".html", ".xcstrings", ".yml", ".js", ".mjs", ".jsonc")
                 and not {".build", "node_modules", ".wrangler"} & set(path.parts)]
        self.assertEqual({str(path.relative_to(here)) for path in [*files, here / "README.md"] if number in path.read_text()},
                         {"ios/CanaritoCore/Sources/CanaritoCore/SharedServer.swift", "site/build.py",
                          "site/public/privacy/index.html", "site/public/en/privacy/index.html"})

    def test_the_apps_two_addresses_are_the_forwarders(self):
        hosts = re.findall(r'URL\(string: "https://([^"]+)"\)', self.swift)
        self.assertEqual(hosts, ["api.canarito.app", "relay.canarito.app"])
        self.assertEqual(re.findall(r'"pattern": "([^"]+)"', self.forwarder), hosts)
        self.assertEqual(re.findall(r'"([a-z.]+\.canarito\.app)": "', self.worker), hosts)


class ReviewNotesLimitTest(unittest.TestCase):
    """App Store Connect takes 4,000 characters of App Review notes."""

    def check(self, notes):
        appstore = Path(__file__).parent / "ios" / "appstore"
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "check.py").write_text((appstore / "check.py").read_text())
            (Path(folder) / "review-notes.md").write_text(f"# How to paste\n\n---\n\n{notes}\n\n---\n\n## After\n")
            done = subprocess.run([sys.executable, Path(folder) / "check.py"], capture_output=True, text=True)
        return done.returncode, done.stdout

    def test_notes_up_to_the_limit_pass_and_one_more_character_fails(self):
        self.assertEqual(self.check("x" * 4000), (0, ""))
        self.assertEqual(self.check("x" * 4001), (1, "review-notes.md: the notes are 4001, limit 4000\n"))


def demo_prepare():
    spec = importlib.util.spec_from_file_location("demo_prepare", Path(__file__).parent / "demo" / "prepare.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class DemoServerTest(unittest.TestCase):
    """demo/prepare.py: what the App Review demo server needs, made once and kept private."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name) / "demo"
        self.folder.mkdir(mode=0o755)
        self.registrations = []

    def register(self, folder, url):
        self.registrations.append(folder)
        appserver.relay_file(folder).write_text(json.dumps(
            {"url": url, "server_id": "a1" * 16, "server_key": "b2" * 32}))
        return appserver.load_relay(folder)

    def test_the_link_and_the_workers_secrets_belong_together_and_only_this_user_reads_them(self):
        demo_prepare().prepare(self.folder, self.register)
        link = urllib.parse.urlsplit((self.folder / "demo-link.txt").read_text().strip())
        query = dict(urllib.parse.parse_qsl(link.query))
        self.assertEqual((link.scheme, query["server"], query["relay"], query["sid"]),
                         ("canarito", "https://demo.canarito.app", "https://relay.canarito.app", "a1" * 16))
        self.assertEqual(json.loads((self.folder / "worker-secrets.json").read_text()), {
            "RELAY_SERVER_ID": "a1" * 16, "RELAY_SERVER_KEY": "b2" * 32,
            "DEMO_SECRET_HASH": hashlib.sha256(query["secret"].encode()).hexdigest()})
        self.assertTrue((self.folder / "demo-qr.png").read_bytes().startswith(b"\x89PNG"))
        self.assertEqual(self.folder.stat().st_mode & 0o777, 0o700)
        for name in ("demo-link.txt", "demo-qr.png", "worker-secrets.json"):
            self.assertEqual((self.folder / name).stat().st_mode & 0o777, 0o600, name)

    def test_a_second_run_keeps_the_link_and_does_not_register_again(self):
        demo_prepare().prepare(self.folder, self.register)
        first = {path.name: path.read_bytes() for path in self.folder.iterdir()}
        demo_prepare().prepare(self.folder, self.register)
        self.assertEqual({path.name: path.read_bytes() for path in self.folder.iterdir()}, first)
        self.assertEqual(len(self.registrations), 1)

    def test_the_worker_has_the_name_the_secrets_and_the_relay_of_the_link(self):
        config = (Path(__file__).parent / "demo" / "wrangler.jsonc").read_text()
        prepare = demo_prepare()
        prepare.prepare(self.folder, self.register)
        self.assertEqual(f"https://{re.search(r'"pattern": "([^"]+)"', config).group(1)}", prepare.SERVER_URL)
        self.assertEqual(re.search(r'"RELAY_ORIGIN": "([^"]+)"', config).group(1), prepare.RELAY_URL)
        required = json.loads(re.search(r'"required": (\[.+?\])', config).group(1))
        self.assertEqual(set(required), set(json.loads((self.folder / "worker-secrets.json").read_text())))


class AppVersionTest(unittest.TestCase):
    def test_the_committed_xcode_project_carries_the_versions_of_project_yml(self):
        """testflight.sh archives the committed project: a number raised only in project.yml uploads the old build again."""
        ios = Path(__file__).parent / "ios"
        spec, project = (ios / "project.yml").read_text(), (ios / "Canarito.xcodeproj/project.pbxproj").read_text()
        for name in ("MARKETING_VERSION", "CURRENT_PROJECT_VERSION"):
            wanted = re.search(rf'{name}: "([^"]+)"', spec).group(1)
            self.assertEqual(set(re.findall(rf"{name} = ([^;]+);", project)), {wanted}, f"{name}: run xcodegen generate")


class PushKeysTest(unittest.TestCase):
    """The alert keys a shared server sends are the ones the iPhone app ships, with the contract's text."""

    def setUp(self):
        spec = importlib.util.spec_from_file_location("translations_en", Path(__file__).parent / "ios" / "tools" / "translations_en.py")
        translations = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(translations)
        self.push_keys, self.guide_en = translations.PUSH_KEYS, translations.GUIDE_EN

    def test_keys_and_text_match_app_contract_4b(self):
        contract = (Path(__file__).parent / "docs" / "app-contract.md").read_text()
        rows = re.findall(r"^\| `([A-Z_]+)` \| (.+?) \| (.+?) \|$", contract, re.MULTILINE)
        self.assertEqual({key: (es, en) for key, es, en in rows}, self.push_keys)

    def test_every_key_the_server_sends_ships_in_the_app_catalog(self):
        sent = {"ALERT_TITLE", "TEST_TITLE", "TEST_BODY"} | {key for pair in shared.ALERT_KEYS.values() for key in pair}
        self.assertLessEqual(sent, self.push_keys.keys())
        catalog = json.loads((Path(__file__).parent / "ios" / "Canarito" / "Localizable.xcstrings").read_text())["strings"]
        for key, (es, en) in self.push_keys.items():
            self.assertEqual(catalog[key]["localizations"]["es"]["stringUnit"]["value"], es)
            self.assertEqual(catalog[key]["localizations"]["en"]["stringUnit"]["value"], en)

    def test_every_quote_of_the_guide_has_canaritos_english_in_the_app_catalog(self):
        swift = (Path(__file__).parent / "ios/CanaritoCore/Sources/CanaritoCore/GuideText.swift").read_text()
        quotes = {}
        for name, value in re.findall(r"public static let (\w+) = (.+)", swift):
            quotes[name] = "".join(quotes.get(part, part.strip('"')) for part in value.split(" + "))
        self.assertEqual(set(quotes.values()), self.guide_en.keys(), "a new edition of the guide needs its translation")
        catalog = json.loads((Path(__file__).parent / "ios" / "Canarito" / "Localizable.xcstrings").read_text())["strings"]
        for quote, en in self.guide_en.items():
            self.assertEqual(catalog[quote]["localizations"]["es"]["stringUnit"]["value"], quote)
            self.assertEqual(catalog[quote]["localizations"]["en"]["stringUnit"]["value"], en)


if __name__ == "__main__":
    unittest.main()
