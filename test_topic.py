"""python3 -m unittest test_topic"""
import base64
import io
import json
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import catalogs
import topic

# A real alert as it came over the wire (Panama, 31-Oct-2026), published by quake-alert-listener (MIT).
PANAMA = base64.b64decode((Path(__file__).parent / "testdata/quake_panama_20261031.b64").read_text())
# The first real alert this client got itself: Panama, 8-Dec-2026, live at M4.45, one MMI 3 contour.
PANAMA_M445 = base64.b64decode((Path(__file__).parent / "testdata/quake_panama_20261208.b64").read_text())


class Protobuf(unittest.TestCase):
    def test_varint_round_trip(self):
        for value in (0, 1, 127, 128, 300, 2 ** 32, 2 ** 63):
            self.assertEqual(topic.read_varint(topic.varint(value), 0), (value, len(topic.varint(value))))

    def test_truncated_varint_is_not_an_error(self):
        self.assertIsNone(topic.read_varint(b"\x80", 0))

    def test_parse_keeps_repeated_fields_in_order(self):
        fields = topic.parse(topic.f_text(29, "ea.8e443") + topic.f_text(29, "ea.8fb27") + topic.f_varint(2, 7))
        self.assertEqual([value for _, value in fields[29]], [b"ea.8e443", b"ea.8fb27"])
        self.assertEqual(topic.number(fields, 2), 7)

    def test_truncated_message_returns_what_was_read(self):
        whole = topic.f_varint(1, 5) + topic.f_text(2, "abcdef")
        self.assertEqual(topic.number(topic.parse(whole[:-3]), 1), 5)


class SlowFile(io.StringIO):
    """A log file that lets other threads run between writes, as a real disk write does."""

    def write(self, text):
        time.sleep(0.0001)
        return super().write(text)


class Log(unittest.TestCase):
    def test_lines_from_parallel_listeners_stay_whole(self):
        output = SlowFile()
        message = "EARTHQUAKE " + "x" * 200
        threads = [threading.Thread(target=lambda: [topic.log(message) for _ in range(50)]) for _ in range(4)]
        with mock.patch("sys.stdout", output):
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        lines = output.getvalue().splitlines()
        self.assertEqual(len(lines), 200)
        self.assertTrue(all(line[19:] == " " + message for line in lines))


class Cells(unittest.TestCase):
    def test_tokens_match_the_published_ones(self):
        self.assertEqual(topic.cell_token(6.2442, -75.5812), "8e443")  # Medellín
        self.assertEqual(topic.cell_token(-33.4489, -70.6693), "9662d")  # Santiago

    def test_tokens_on_the_equator_and_at_longitude_0(self):
        """One coordinate of the point is exactly 0 there. The tokens are those of the s2sphere library."""
        for place, token in (((0.0, 0.0), "10001"), ((0.0, -78.45), "91d59"), ((51.48, 0.0), "48761"), ((5.0, 0.0), "101ff"),
                             ((0.0, 90.0), "30001"), ((0.0, -90.0), "90001"), ((90.0, 0.0), "50001"), ((-90.0, 0.0), "b0001")):
            self.assertEqual(topic.cell_token(*place), token, place)


class Login(unittest.TestCase):
    def test_login_carries_every_topic_in_field_29(self):
        connection = topic.Connection({"android_id": 42, "security_token": 7}, ["ea.8e443", "ea.8fb27"])
        packet = connection.login_packet()
        self.assertEqual(packet[:2], bytes([topic.MCS_VERSION, topic.TAG_LOGIN]))
        length, start = topic.read_varint(packet, 2)
        request = topic.parse(packet[start:start + length])
        self.assertEqual([value for _, value in request[29]], [b"ea.8e443", b"ea.8fb27"])
        self.assertEqual(topic.text(request, 5), "7")

    def test_frame_split_across_reads_is_reassembled(self):
        connection = topic.Connection({"android_id": 1, "security_token": 1}, [])
        frame = bytes([topic.TAG_DATA]) + topic.varint(300) + b"x" * 300
        connection.buffer.extend(frame[:150])
        self.assertIsNone(connection.pop_frame())
        connection.buffer.extend(frame[150:])
        self.assertEqual(connection.pop_frame(), (topic.TAG_DATA, b"x" * 300))


class Alive(unittest.TestCase):
    """One "alive" line per heartbeat while the server answers, and none once it is silent."""

    def test_an_alive_line_once_per_heartbeat_while_the_server_answers(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        evidence = topic.Evidence(Path(folder.name) / "evidence.jsonl")
        with mock.patch("topic.HOME", Path(folder.name)):  # never the running listener's identity files
            listener = topic.Listener("wide3", [], evidence, None)
        connection = topic.Connection({}, [])
        written = 1000.0
        for heard in (1030.0, 1119.9, 1120.0, 1200.0, 1240.0, 1500.0):  # 119.9 s: an answer a bit early still counts
            connection.last_heard = heard
            written = listener.note_alive(connection, written)
        lines = [json.loads(line) for line in evidence.path.read_text().splitlines()]
        self.assertEqual([(line["kind"], line["identity"]) for line in lines], [("alive", "wide3")] * 3)
        self.assertEqual(written, 1500.0)
        connection.last_heard = 1500.0  # nothing new from the server: no more lines however long it waits
        self.assertEqual(listener.note_alive(connection, written), 1500.0)

    def test_answers_a_little_early_each_time_still_give_one_line_per_heartbeat(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        evidence = topic.Evidence(Path(folder.name) / "evidence.jsonl")
        with mock.patch("topic.HOME", Path(folder.name)):
            listener = topic.Listener("wide3", [], evidence, None)
        connection = topic.Connection({}, [])
        written = 1000.0
        for heard in (1119.9, 1239.8, 1359.7):  # every answer 0.1 s inside the 120 s heartbeat
            connection.last_heard = heard
            written = listener.note_alive(connection, written)
        self.assertEqual(len(evidence.path.read_text().splitlines()), 3)


class Alert(unittest.TestCase):
    def setUp(self):
        (self.alert,) = topic.decode_alerts(PANAMA)

    def test_real_alert_decodes(self):
        self.assertEqual(self.alert["id"], "8fad9-2026-10-31T15:50:25.645Z")
        self.assertEqual((self.alert["kind"], self.alert["mode"]), ("earthquake", "live"))
        self.assertEqual(self.alert["magnitude"], 5.0)
        self.assertAlmostEqual(self.alert["lat"], 7.4815, places=3)
        self.assertAlmostEqual(self.alert["lon"], -80.2544, places=3)
        self.assertAlmostEqual(self.alert["origin"], 1793461820.42, places=2)
        self.assertGreater(self.alert["issued"], self.alert["origin"])

    def test_three_contours_strongest_first(self):
        self.assertEqual([contour["mmi"] for contour in self.alert["contours"]], ["5+", "4", "3"])

    def test_a_place_gets_the_strongest_contour_it_is_inside(self):
        self.assertEqual(topic.strongest_contour(self.alert, self.alert["lat"], self.alert["lon"]), "5+")
        self.assertEqual(topic.strongest_contour(self.alert, 7.41, -80.44), "4")  # Tonosí, 22 km
        self.assertIsNone(topic.strongest_contour(self.alert, 8.98, -79.52))  # Panama City, 185 km

    def test_circle_contour(self):
        circle = {"mmi": "3", "center": (4.0, -74.0), "radius_km": 50.0}
        self.assertTrue(topic.inside(circle, 4.3, -74.0))
        self.assertFalse(topic.inside(circle, 5.0, -74.0))

    def test_garbage_does_not_raise(self):
        self.assertEqual(topic.decode_alerts(b"\xff\xff\xff"), [])


class Decision(unittest.TestCase):
    PLACES = [{"name": "Tonosí", "lat": 7.41, "lon": -80.44},  # MMI 4, S wave at +6.9 s
              {"name": "Las Tablas", "lat": 7.7646, "lon": -80.2742},  # MMI 4, +9.5 s
              {"name": "Chitré", "lat": 7.9614, "lon": -80.4289},  # MMI 3, +16.5 s
              {"name": "Panama City", "lat": 8.9824, "lon": -79.5199}]  # outside
    RECEIVED = 1793461828.784  # when quake-alert-listener got it, 8.4 s after Google's origin

    def setUp(self):
        (self.alert,) = topic.decode_alerts(PANAMA)
        self.decider = topic.Decider(self.PLACES)

    def told(self, alert, received):
        return {d["place"]: (d["level"], d["warning_s"], d["status"], d["upgrade"]) for d in self.decider.decide(alert, received)}

    def test_a_place_the_shaking_already_reached_is_told_late_and_outside_is_not(self):
        self.assertEqual(self.told(self.alert, self.RECEIVED),
                         {"Tonosí": ("be_aware", -1.5, "late", False), "Las Tablas": ("be_aware", 1.1, "in_time", False),
                          "Chitré": ("be_aware", 8.1, "in_time", False)})

    def test_test_and_silent_alerts_tell_nobody(self):
        for change in ({"mode": "test"}, {"mode": "silent"}):
            self.assertEqual(self.told({**self.alert, **change}, self.alert["origin"]), {})

    def test_a_revision_tells_a_place_again_only_to_raise_the_level(self):
        early = self.alert["origin"] + 1
        only_mmi3 = {**self.alert, "contours": [c for c in self.alert["contours"] if c["mmi"] == "3"]}
        self.assertEqual(self.told(only_mmi3, early)["Tonosí"], ("be_aware", 5.9, "in_time", False))
        # A second id 2 s and a few km off is the same quake (Tolima, 3-Nov-2026, came as 8e397 and 8e491).
        second = {**self.alert, "id": "other", "origin": self.alert["origin"] + 2, "lat": self.alert["lat"] + 0.05}
        self.assertEqual(self.told(second, early + 1), {})
        stronger = {**second, "contours": [{"mmi": "5+", "center": (7.41, -80.44), "radius_km": 5}]}
        self.assertEqual(self.told(stronger, early + 1), {"Tonosí": ("take_action", 7.6, "in_time", True)})
        self.assertEqual(self.told(only_mmi3, early + 2), {})  # never back down to be_aware

    def test_googles_live_alert_below_m45_is_told_too(self):
        (alert,) = topic.decode_alerts(PANAMA_M445)
        self.assertEqual((alert["mode"], alert["magnitude"]), ("live", 4.45))
        places = [{"name": "Río Grande 8fae3", "lat": 7.7846, "lon": -81.4214},  # 7 km
                  {"name": "Río Grande 8fb1d", "lat": 7.6897, "lon": -81.4229},  # 11 km
                  {"name": "Zapotillo", "lat": 7.7808, "lon": -81.5336},  # 19 km
                  {"name": "Montijo", "lat": 7.7, "lon": -81.1}]  # 30 km, outside
        decisions = topic.Decider(places).decide(alert, alert["issued"] + 0.15)
        self.assertEqual({d["place"]: d["level"] for d in decisions},
                         {"Río Grande 8fae3": "be_aware", "Río Grande 8fb1d": "be_aware", "Zapotillo": "be_aware"})

    def test_a_quake_far_away_or_much_later_is_a_new_quake(self):
        self.told(self.alert, self.alert["origin"])
        later = {**self.alert, "origin": self.alert["origin"] + 91}
        self.assertEqual(set(self.told(later, later["origin"])), {"Tonosí", "Las Tablas", "Chitré"})
        far = {**self.alert, "origin": self.alert["origin"] + 2, "lat": self.alert["lat"] + 1.8}  # 200 km north
        self.assertEqual(set(self.told(far, far["origin"])), {"Tonosí", "Las Tablas", "Chitré"})


class Wiring(unittest.TestCase):
    """The Panama push as it came off the socket, through Listener.on_data into the evidence file."""
    STANZA = topic.parse(topic.f_text(5, "com.google.android.gms") + topic.f_bytes(21, PANAMA))

    def evidence_after(self, places, listeners=1, decider=None, notify=None):
        places = [{**place, "cell": topic.cell_token(place["lat"], place["lon"])} for place in places]
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "evidence.jsonl"
        evidence = topic.Evidence(path)
        decider = topic.Decider(places) if decider is None else decider
        with mock.patch("time.time", return_value=Decision.RECEIVED), mock.patch("topic.HOME", Path(folder.name)):
            for index in range(listeners):
                listener = topic.Listener(f"test{index}", places, evidence, decider)
                listener.notify = notify or mock.Mock()
                listener.on_data(self.STANZA)
        return [json.loads(line) for line in path.read_text().splitlines()]

    def test_the_push_line_carries_each_place_result(self):
        (push,) = self.evidence_after(Decision.PLACES)
        self.assertEqual({d["place"]: (d["level"], d["warning_s"], d["status"]) for d in push["alerts"][0]["decisions"]},
                         {"Tonosí": ("be_aware", -1.5, "late"), "Las Tablas": ("be_aware", 1.1, "in_time"),
                          "Chitré": ("be_aware", 8.1, "in_time")})

    def test_an_alert_that_reaches_no_place_gets_its_own_line_once(self):
        lines = self.evidence_after([{"name": "Panama City", "lat": 8.9824, "lon": -79.5199}], listeners=2)
        self.assertEqual([line["kind"] for line in lines], ["push", "nobody_inside", "push"])
        self.assertEqual(lines[1]["alert"], "8fad9-2026-10-31T15:50:25.645Z")
        self.assertEqual(lines[0]["alerts"][0]["decisions"], [])

    def test_a_failing_rule_never_costs_the_push_line_or_the_notice(self):
        broken, notify = mock.Mock(), mock.Mock()
        broken.judge.side_effect = ValueError("bad contour")
        failed, push = self.evidence_after(Decision.PLACES, decider=broken, notify=notify)
        self.assertEqual((push["kind"], push["alerts"][0]["decisions"]), ("push", None))
        self.assertTrue(push["raw"])
        self.assertEqual((failed["kind"], failed["error"]), ("decider_failed", "ValueError: bad contour"))
        notify.assert_called_once()

    def test_a_listener_without_a_rule_still_records_the_push(self):
        (push,) = self.evidence_after(Decision.PLACES, decider=False)  # no rule, like the wide sockets
        self.assertNotIn("decisions", push["alerts"][0])


class Report(unittest.TestCase):
    """Today's 8fae3 as the evidence holds it: four connections got it, one of them twice."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        (alert,) = topic.decode_alerts(PANAMA_M445)
        self.alert, at = alert, alert["origin"] + 29.36
        places = [{"name": "rio-grande", "lat": 7.7846, "lon": -81.4214}, {"name": "montijo", "lat": 7.7, "lon": -81.1},
                  {"name": "tokyo", "lat": 35.68, "lon": 139.69}]
        for place in places:
            place["cell"] = topic.cell_token(place["lat"], place["lon"])
        (self.home / "places.json").write_text(json.dumps(places))
        self.lines = [{"at": at - 3000, "kind": "login", "identity": "listener1",
                       "topics": [f"ea.{places[1]['cell']}", f"ea.{places[2]['cell']}"]},
                      {"at": at - 2999, "kind": "login", "identity": "wide", "topics": [f"ea.{places[0]['cell']}"]}]
        self.lines += [{"at": at + 0.003 * n, "kind": "push", "identity": identity, "repeated": None, "alerts": [alert]}
                       for n, identity in enumerate(["wide3", "wide2", "wide", "listener2"])]
        self.lines.append({"at": at + 0.01, "kind": "push", "identity": "wide3", "repeated": True, "alerts": [alert]})

    def report(self, events=(), problems=()):
        (self.home / "evidence.jsonl").write_text("".join(json.dumps(line) + "\n" for line in self.lines))
        output = io.StringIO()
        with mock.patch("topic.HOME", self.home), mock.patch("sys.stdout", output), \
                mock.patch("topic.world_events", return_value=(list(events), list(problems))) as fetch:
            topic.report(None)
        return output.getvalue(), fetch

    def quake(self, **change):
        return {"id": "e1", "source": "EMSC", "time": self.alert["origin"] + 9.7, "lat": 7.80, "lon": -80.6,
                "mag": 4.6, **change}

    def test_one_block_per_alert_with_the_receive_delay_and_only_near_places(self):
        text, fetch = self.report()
        self.assertEqual(text.count("8fae3-2026-12-08T19:51:42.677Z"), 1)
        self.assertIn("received 29.4 s after it", text)
        self.assertIn("by wide3, wide2, wide, listener2\n", text)
        self.assertRegex(text, r"rio-grande +7 km +MMI 3 +wide cell, not told")
        self.assertRegex(text, r"montijo +30 km +MMI - +outside every contour")
        self.assertNotIn("tokyo", text)
        self.assertIn("catalog: not yet listed", text)
        self.assertEqual(fetch.call_count, 1)

    def test_a_catalog_quake_near_the_alert_is_shown_as_its_match(self):
        text, _ = self.report([self.quake()])
        self.assertRegex(text, r"catalog: EMSC M4.6, 84 km from Google's epicentre, origin \+9.7 s")
        self.assertRegex(text, r"brought no alert:\n  none\n")

    def test_a_catalog_quake_no_connection_received_is_reported(self):
        tokyo = self.quake(id="t1", time=self.alert["origin"] + 600, lat=35.6, lon=139.7, mag=5.5)
        text, _ = self.report([tokyo])
        self.assertRegex(text, r"NOT RECEIVED .* M5.5 EMSC: tokyo 9 km")

    def test_a_far_strong_quake_reaching_a_place_is_reported(self):
        # M7.2 + 0.5 reaches 669 km: this one is 597 km from Tokyo, far outside the old 300 km areas.
        far = self.quake(id="k1", time=self.alert["origin"] + 900, lat=40.9, lon=141.3, mag=7.2)
        text, _ = self.report([far])
        self.assertRegex(text, r"NOT RECEIVED .* M7.2 EMSC: tokyo 597 km")

    def test_a_wide_cell_that_missed_a_quake_is_marked_wide(self):
        near_rio = self.quake(id="w1", time=self.alert["origin"] + 4000, lat=7.79, lon=-81.42, mag=4.6)
        text, _ = self.report([near_rio])
        self.assertRegex(text, r"NOT RECEIVED .*: rio-grande \(wide\) 1 km, montijo 37 km")

    def test_a_missed_quake_says_if_google_alerts_in_that_country(self):
        def group_of(countries, **change):
            (self.home / "countries.json").write_text(json.dumps(countries))
            quake = self.quake(**{"id": "t1", "time": self.alert["origin"] + 600, "lat": 35.6, "lon": 139.7, "mag": 5.5, **change})
            text, _ = self.report([quake])
            return next(line for line in text.splitlines() if line.endswith("with the service off"))
        self.assertIn("Google does not alert in this country, nothing was expected: 1, 0 of them", group_of({"tokyo": "Japan"}))
        self.assertIn("near enough by the catalog: 1", group_of({"tokyo": "Philippines"}))
        self.assertIn("stronger than the catalog: 1", group_of({"tokyo": "Philippines"}, mag=4.2))
        for countries in ({}, {"tokyo": "Jappan"}):  # nobody said it, or misspelled: never "does not alert"
            self.assertIn("Country not known, so not known if Google alerts there: 1", group_of(countries))

    def test_the_place_that_expects_most_decides_the_group(self):
        self.assertEqual(topic.missed_group([(False, True), (True, True)]), topic.EXPECTED)
        self.assertEqual(topic.missed_group([(False, True), (True, False)]), topic.POSSIBLE)
        self.assertEqual(topic.missed_group([(False, True), (None, True)]), topic.UNKNOWN_COUNTRY)

    def test_a_country_is_read_only_from_a_name_that_was_made_with_one(self):
        def country(name, cell="68f09"):
            return topic.country_of({"name": name, "cell": cell}, {})
        self.assertEqual(country("finschhafen-papua-new-guinea-68f09"), "Papua New Guinea")
        self.assertEqual(country("shwebo-burma-myanmar-68f09"), "Myanmar (formerly Burma)")
        self.assertEqual(country("noda-japan-68f09"), "Japan")
        self.assertIsNone(country("new-mexico"))
        self.assertIsNone(country("noda-japan-68f09", cell="8fae3"))
        self.assertFalse(catalogs.GOOGLE_ALERT_COUNTRIES & catalogs.GOOGLE_NO_ALERT_COUNTRIES)

    def stopped_for_an_hour(self):
        """Alive until +600 s. Stopped with no "disconnected" line. Back at +4200 s with the clock one hour ahead for
        its first line, as this PC does after a boot."""
        at = self.lines[-1]["at"]
        self.lines += [{"at": at + s, "kind": "alive", "identity": "wide"} for s in range(0, 601, 120)]
        self.lines.append({"at": at + 4200 + 3600, "kind": "login", "identity": "wide", "topics": []})
        self.lines += [{"at": at + s, "kind": "alive", "identity": "wide"} for s in range(4200, 4801, 120)]
        return at

    def test_the_time_the_service_was_off_is_counted_and_its_quakes_are_marked(self):
        at = self.stopped_for_an_hour()
        quakes = [self.quake(id=f"q{s}", time=at + s, lat=35.6, lon=139.7, mag=5.5) for s in (300, 2000)]
        with mock.patch("time.time", return_value=at + 4900):
            text, _ = self.report(quakes)
        self.assertIn("Service off: 1.00 h of 2.19 h", text)
        self.assertEqual([line.endswith("[service off]") for line in text.splitlines() if "NOT RECEIVED" in line], [False, True])
        self.assertIn(": 2, 1 of them with the service off", text)
        with mock.patch("time.time", return_value=at + 4800 + 7200):  # and it is off right now
            self.assertIn("Service off: 3.00 h", self.report()[0])

    def test_with_no_alive_lines_the_off_time_is_not_known_and_never_zero(self):
        tokyo = self.quake(time=self.alert["origin"] + 600, lat=35.6, lon=139.7, mag=5.5)
        text, _ = self.report([tokyo])
        self.assertIn("Service off: not known", text)
        self.assertRegex(text, r"NOT RECEIVED .*\[not known if it was listening\]")

    def test_a_disconnect_that_ends_in_a_stop_counts_only_the_time_the_service_was_on(self):
        at = self.stopped_for_an_hour()
        n = next(n for n, line in enumerate(self.lines) if line["at"] == at + 600)
        self.lines.insert(n + 1, {"at": at + 600, "kind": "disconnected", "identity": "wide", "error": "x"})
        with mock.patch("time.time", return_value=at + 4900):
            self.assertIn("wide: 1 disconnects, 0 s without a connection while the service was on", self.report()[0])

    def test_a_catalog_problem_is_never_read_as_none(self):
        text, _ = self.report([], ["EMSC: truncated at 20000 events, quakes after the last one are not checked"])
        self.assertIn("whole Earth: 0 quakes; EMSC: truncated", text)
        self.assertIn("catalog: not yet listed (see the catalog problems above)", text)
        self.assertIn("  none, but see the catalog problems above", text)

    def test_world_events_asks_each_catalog_once_and_flags_a_full_answer(self):
        usgs = {"features": [{"id": "us1", "properties": {"time": 1796759507000, "mag": 4.7},
                              "geometry": {"coordinates": [-81.3, 7.7, 10]}}]}
        emsc = {"features": [{"id": "em1", "properties": {"time": "2026-12-08T19:51:47Z", "lat": 7.8, "lon": -80.6,
                                                          "mag": 4.6}}] * topic.WORLD_LIMIT}
        since = datetime(2026, 12, 8, tzinfo=timezone.utc)
        with mock.patch("catalogs.fetch_json", side_effect=[usgs, emsc]) as fetch, \
                mock.patch("catalogs.sgc", side_effect=OSError("403")):
            events, problems = topic.world_events(since)
        self.assertEqual(fetch.call_count, 2)
        self.assertNotIn("latitude", fetch.call_args_list[0][0][0])
        self.assertEqual(events[0], {"id": "us1", "source": "USGS", "time": 1796759507.0, "lat": 7.7, "lon": -81.3,
                                     "mag": 4.7})
        self.assertEqual(len(events), 1 + topic.WORLD_LIMIT)
        self.assertEqual([problem.split(":")[0] for problem in problems], ["EMSC", "SGC failed"])

    def test_a_window_longer_than_the_sgc_feed_is_a_catalog_limit(self):
        now = datetime.now(timezone.utc)
        for days, expected in ((6, ["SGC"]), (4, [])):
            with mock.patch("catalogs.fetch_json", return_value={"features": []}), \
                    mock.patch("catalogs.sgc", return_value=[]):
                _, problems = topic.world_events(now - timedelta(days=days))
            self.assertEqual([problem.split(":")[0] for problem in problems], expected, days)
        text, _ = self.report([], problems=["SGC: only the last 5 days"])
        self.assertIn("  none, but see the catalog problems above", text)

    def test_status_shows_each_alert_once_with_seconds_to_receipt(self):
        for line, km in zip(self.lines[2:6], (7, 16000, 30, 109)):
            line["alerts"] = [{**self.alert, "places": [{"name": f"{line['identity']}-place", "km": km,
                                                         "mmi": "3" if km == 7 else None}]}]
        (self.home / "evidence.jsonl").write_text("".join(json.dumps(line) + "\n" for line in self.lines))
        output = io.StringIO()
        an_hour_later = self.alert["origin"] + 3600
        with mock.patch("topic.HOME", self.home), mock.patch("sys.stdout", output), \
                mock.patch("time.time", return_value=an_hour_later):
            topic.status(None)
        (line,) = [line for line in output.getvalue().splitlines() if "EARTHQUAKE" in line]
        self.assertIn("29.4 s after origin", line)
        self.assertIn("wide3-place 7 km, MMI 3; wide-place 30 km, MMI outside; listener2-place 109 km", line)
        self.assertNotIn("wide2-place", line)
        self.assertTrue(line.endswith("[by wide3, wide2, wide, listener2]"))

    def test_an_alert_with_no_origin_does_not_stop_the_report(self):
        self.lines[2]["alerts"] = [{**self.alert, "id": "no-origin", "origin": None}]
        text, _ = self.report()
        self.assertIn("no-origin  M4.45: no origin or epicentre in the alert", text)
        self.assertIn("8fae3-2026-12-08T19:51:42.677Z", text)


if __name__ == "__main__":
    unittest.main()
