"""python3 -m unittest ios/tools/test_ddp_run.py: ddp_run.py against a stand-in ddp, no simulator."""
import contextlib
import io
import json
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import ddp_run

STAND_IN = """#!/usr/bin/env python3
import json, pathlib, sys
here = pathlib.Path(__file__).parent; words = sys.argv[1:]
with open(here / "calls", "a") as calls: calls.write(" ".join(words) + "\\n")
with open(here / "folders", "a") as folders: folders.write(str(pathlib.Path.cwd()) + "\\n")
if words[0] in (here / "fails").read_text().split(): sys.exit("no such thing")
late = here / "late"  # what shows only once the state was read
if words[0] == "state" and late.exists(): (here / "shows").write_text((here / "shows").read_text() + late.read_text())
early = here / "early"  # what shows only until the state is read
if words[0] == "state" and early.exists(): early.unlink()
if words[0] == "wait" and words[1] == "text" and (words[2] not in (here / "shows").read_text() or words[2] == "No llegamos al servidor"):  # as ddp 0.7.0, which misses some
    print('{"error": "x", "code": "timeout"}'); sys.exit(1)
if words[0] == "state": print((here / ("away" if words[2] == "failing-read-began-away" else "failed")).read_text())
if words[0] == "prefs" and "background" in (here / "calls").read_text(): print((here / "prefs").read_text())
if words[0] == "up": print(json.dumps({"platform": "ios", "device": "SIM-1"}))
cold = here / "cold"  # how many more times the app does not start
if words[0] in ("up", "launch") and cold.exists() and int(cold.read_text()): cold.write_text(str(int(cold.read_text()) - 1)); sys.exit("could not start: No such process")
if words[0] == "tree":
    tree = json.loads((here / "tree").read_text()); shows = (here / "shows").read_text() + (early.read_text() if early.exists() else "")
    print(json.dumps({"elements": tree["elements"] + ([{"label": shows, "frame": [0, 0, 1, 1]}] if shows else [])}))
if words[0] == "check": print(json.dumps({"check": "all", "ok": False, "lines": ["SMALL TARGET close"]})); sys.exit(1)
if words[0] == "screenshot": pathlib.Path(words[1]).write_bytes(b"png")
"""


class DdpRunTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.build, self.out = pathlib.Path(folder.name, "build"), pathlib.Path(folder.name, "out")
        self.build.mkdir()
        (self.build / "ddp").write_text(STAND_IN)
        (self.build / "ddp").chmod(0o755)
        self.fails()
        self.app()
        self.screen("Avisos activos")
        clock = [0.0]  # only sleeping takes time, a second at least: each look at the tree starts a stand-in process
        self.enterContext(mock.patch.object(ddp_run.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + max(1, seconds))))
        self.enterContext(mock.patch.object(ddp_run.time, "monotonic", lambda: clock[0]))

    def app(self, shows="Avisos activos, Qué se envía", prefs="", failed="true", away="true"):
        (self.build / "away").write_text(away)
        (self.build / "failed").write_text(failed)
        (self.build / "shows").write_text(shows)
        (self.build / "prefs").write_text(prefs)

    def fails(self, *commands):
        (self.build / "fails").write_text(" ".join(commands))

    def screen(self, *labels):
        (self.build / "tree").write_text(json.dumps({"elements": [{"id": "state", "label": label, "frame": [0, 0, 1, 1]} for label in labels]}))

    def run_it(self, *words):
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            code = ddp_run.main([str(self.build), str(self.out), *words])
        return code, said.getvalue(), sorted(path.name for path in self.out.glob("shots/*"))

    def calls(self):
        return (self.build / "calls").read_text().splitlines()

    def test_a_screen_gets_a_picture_and_its_findings_and_the_simulator_goes(self):
        code, said, shots = self.run_it("screens", "only=covered", "lang=es", "size=largest")
        self.assertEqual((0, ["covered-es-largest-1.png"]), (code, shots))
        self.assertIn("FINDING covered-es-largest-1: SMALL TARGET close", said)
        self.assertIn("set text-size largest --device SIM-1", self.calls())
        self.assertEqual("down SIM-1", self.calls()[-1])

    def test_a_narrow_screen_is_the_same_sample_with_a_width(self):
        code, said, shots = self.run_it("screens", "only=narrow-settings", "lang=es", "size=default")
        self.assertEqual((0, ["narrow-settings-es-default-1.png"]), (code, shots), said)
        (launch,) = [call for call in self.calls() if call.startswith("launch")]
        self.assertIn("--arg -sheet --arg settings --arg -testWidth --arg 375", launch)
        (self.build / "calls").write_text("")
        self.run_it("screens", "only=settings", "lang=es", "size=default")
        self.assertNotIn("-testWidth", " ".join(self.calls()))

    def test_an_se_screen_is_the_same_sample_at_an_se_s_width_and_height_and_any_size_can_be_asked(self):
        code, said, shots = self.run_it("screens", "only=se-settings", "lang=es", "size=xxxl")
        self.assertEqual((0, ["se-settings-es-xxxl-1.png"]), (code, shots), said)
        (launch,) = [call for call in self.calls() if call.startswith("launch")]
        self.assertIn("--arg -sheet --arg settings --arg -testWidth --arg 375 --arg -testHeight --arg 667", launch)
        self.assertIn("set text-size extra-extra-extra-large --device SIM-1", self.calls())
        self.assertEqual(2, self.run_it("screens", "only=se-consent")[0])

    def test_narrow_alone_is_every_screen_and_never_the_operator_s(self):
        self.assertEqual(len(ddp_run.SCREENS), len(ddp_run.NARROW_SCREENS))
        self.assertEqual(2, self.run_it("screens", "only=narrow-consent")[0])
        with mock.patch.object(ddp_run, "look_at", return_value=0) as looked:
            self.run_it("screens", "only=narrow", "lang=en", "size=default")
        self.assertEqual(ddp_run.NARROW_SCREENS, [call.args[2] for call in looked.call_args_list])

    def folders(self, *words, out="out"):
        """The folders, so the ddp sessions, that the ddp commands of one run used."""
        (self.build / "folders").unlink(missing_ok=True)
        with contextlib.redirect_stdout(io.StringIO()):
            ddp_run.main([str(self.build), str(self.out.with_name(out)), *words])
        return set((self.build / "folders").read_text().split())

    def test_no_two_jobs_share_a_ddp_session(self):
        jobs = [self.folders(*words, out=f"run-{number}") for number, words in enumerate((
            ("screens", "only=covered", "lang=es", "size=default"), ("screens", "only=covered", "lang=es", "size=default"),
            ("screens", "only=old-background-read"), ("do", "tree")))]
        self.assertEqual([1, 1, 1, 1], [len(used) for used in jobs], "one job, one session")
        self.assertEqual(4, len(set.union(*jobs)))

    def test_commands_by_hand_keep_their_session_from_run_to_run(self):
        shared = self.folders("do", "up", "--platform", "ios", out="run-1")
        self.assertEqual(shared, self.folders("do", "tree", out="run-2"))
        mine = self.folders("do", "up", "--session", "mine", "--platform", "ios", out="run-3")
        self.assertEqual(mine, self.folders("do", "screenshot", "home", "--session", "mine", out="run-4"))
        self.assertNotEqual(shared, mine)
        self.assertEqual(self.build / "sessions" / "___mine", pathlib.Path(*self.folders("do", "tree", "--session", "../mine")))
        self.assertNotIn("--session", " ".join(self.calls()))

    def test_a_phone_number_on_screen_means_no_picture(self):
        for text in ("Correo a@b.co, teléfono +57 300 123 4567.", "Email a@b.co, phone (300) 123-4567.", "3001234567", "teléfono"):
            with self.subTest(text=text):
                self.screen("Qué se envía", text)
                for words in (("screens", "only=settings", "lang=es", "size=default"), ("do", "screenshot", "x")):
                    code, said, shots = self.run_it(*words)
                    self.assertEqual((1, []), (code, shots))
                    self.assertIn("phone number", said)

    def test_a_screen_that_cannot_be_read_means_no_picture(self):
        self.app(shows="")
        self.screen()
        self.assertEqual((1, []), self.run_it("do", "screenshot", "x")[::2])
        self.fails("tree")
        self.assertEqual((1, []), self.run_it("do", "screenshot", "x")[::2])

    def test_the_app_s_own_numbers_are_not_a_phone(self):
        self.screen("Sismo M5.4 cerca de tu zona", "Desde el 22 de diciembre de 2026, 04:56", "99.98 %")
        self.assertEqual((0, ["x.png"]), self.run_it("do", "screenshot", "x")[::2])

    def test_an_app_that_does_not_start_at_first_gets_another_try_and_no_simulator_stays(self):
        for cold, code, starts in ((0, 0, 0), (3, 0, 3), (4, 0, 4), (5, 1, 4)):
            with self.subTest(cold=cold):
                (self.build / "calls").write_text("")
                (self.build / "cold").write_text(str(cold))
                self.assertEqual(code, self.run_it("screens", "only=covered", "lang=es", "size=default")[0])
                calls = self.calls()
                self.assertEqual(starts, calls.count("launch SIM-1 --app app.canarito"))
                self.assertEqual((1, "down SIM-1"), (sum(call.startswith("up ") for call in calls), calls[-1]))

    def test_a_screen_that_never_comes_is_not_looked_at(self):
        code, said, shots = self.run_it("screens", "only=alert", "lang=es", "size=default")
        self.assertEqual((1, []), (code, shots))
        self.assertIn("close is not in the tree", said)

    def test_a_broken_step_is_not_a_clean_pass_and_the_simulator_goes(self):
        self.fails("launch")
        code, said, _ = self.run_it("screens", "only=covered", "lang=es", "size=default")
        self.assertEqual(1, code)
        self.assertIn("RESULT: 0 findings, 1 screens not looked at", said)
        self.assertEqual("down SIM-1", self.calls()[-1])

    def test_the_operator_s_screens_are_not_on_the_list(self):
        for name in ("consent", "consent-changed", "full"):
            self.assertEqual(2, self.run_it("screens", f"only={name}")[0])
        for arguments, _ in ddp_run.SCREENS.values():
            self.assertFalse("settings" in arguments and "shared" in arguments)

    def test_an_old_background_read_is_proved_only_with_no_error_on_home(self):
        code, said, shots = self.run_it("screens", "only=old-background-read")
        self.assertEqual((0, ["old-background-read.png"]), (code, shots), said)
        self.assertIn("RESULT: PROVED", said)
        self.assertIn("run wake-with-failing-read", self.calls())
        self.app(shows="Avisos activos No llegamos al servidor")
        code, said, _ = self.run_it("screens", "only=old-background-read")
        self.assertEqual((1, True), (code, "RESULT: NOT PROVED" in said), said)
        self.assertEqual("down SIM-1", self.calls()[-1])

    def test_a_wake_that_started_no_read_says_nothing_about_the_app(self):
        for shows in ("Avisos activos No llegamos al servidor", "Avisos activos"):
            with self.subTest(shows=shows):
                self.app(shows=shows, away="false")
                code, said, _ = self.run_it("screens", "only=old-background-read")
                self.assertEqual((1, True), (code, "RESULT: BROKEN" in said and "started no read" in said), said)

    def test_a_home_with_nothing_on_it_proves_nothing(self):
        ddp = ddp_run.Ddp(self.build, self.out, self.out / "session")
        self.app(shows="")
        self.screen()
        with self.assertRaises(ddp_run.Broken):
            ddp.shows(ddp_run.UNREACHABLE, 1)

    def test_an_error_that_the_next_read_takes_away_is_seen(self):
        (self.build / "early").write_text("No llegamos al servidor")
        code, said, _ = self.run_it("screens", "only=old-background-read")
        self.assertEqual((1, True), (code, "RESULT: NOT PROVED" in said), said)

    def test_an_error_that_shows_at_the_last_moment_is_seen(self):
        (self.build / "late").write_text("No llegamos al servidor")
        code, said, _ = self.run_it("screens", "only=old-background-read")
        self.assertEqual((1, True), (code, "RESULT: NOT PROVED" in said), said)

    def test_an_old_read_that_ended_before_coming_back_proves_nothing(self):
        for failed in ("false", "null", ""):
            with self.subTest(failed=failed):
                self.app(failed=failed)
                code, said, _ = self.run_it("screens", "only=old-background-read")
                self.assertEqual((1, True), (code, "RESULT: BROKEN" in said), said)

    def test_a_cut_background_read_is_proved_only_by_the_warning(self):
        self.app(prefs="notified-problem = serverUnreachable")
        code, said, _ = self.run_it("screens", "only=cut-background-read")
        self.assertEqual((0, True), (code, "RESULT: PROVED" in said), said)

    def test_a_cut_background_read_with_no_warning_is_not_proved(self):
        code, said, _ = self.run_it("screens", "only=cut-background-read")
        self.assertEqual((1, True), (code, "RESULT: NOT PROVED" in said), said)

    def test_a_flow_with_a_broken_step_proves_nothing(self):
        for step in ("up", "tap", "wait", "run", "background", "tree", "state", "screenshot"):
            with self.subTest(step=step):
                self.fails(step)
                code, said, _ = self.run_it("screens", "only=old-background-read")
                self.assertEqual((1, True), (code, "RESULT: BROKEN" in said), said)

    def test_other_ways_to_a_picture_are_refused(self):
        for command in ("annotate", "video", "compare", "walk", "batch"):
            self.assertEqual(1, self.run_it("do", command)[0])


class AnnouncementFlowTest(unittest.TestCase):
    """cn-9y1's flow against a fake ddp: the sentences the app posted decide PROVED or NOT PROVED."""

    class FakeDdp:
        def __init__(self, said):
            self.said, self.calls, self.screen = list(said), [], ""

        def must(self, *words):
            self.calls.append(" ".join(words))
            if words[:3] == ("state", "get", "last-announcement"):
                return json.dumps(self.said.pop(0))
            if words[0] == "tap":
                self.screen = ddp_run.RECEPTOR_DOWN
            return ""

        @contextlib.contextmanager
        def away(self, seconds):
            yield
            self.screen = ddp_run.RELAY_DOWN

        def shows(self, text, seconds):
            return text in self.screen

    def test_the_title_and_the_detail_as_on_screen_also_when_only_the_detail_changes(self):
        ddp = self.FakeDdp([ddp_run.SAID_COVERED, ddp_run.SAID_RECEPTOR_DOWN])
        ddp_run.announcement(ddp, "SIM-1")
        self.assertIn('run fake-status {"relay_ok": false}', ddp.calls)
        self.assertEqual(['run fake-status {"receptor_up": false}', "tap action"], ddp.calls[-3:-1])

    def test_a_key_read_out_as_code_is_not_proved(self):
        ddp = self.FakeDdp(['Avisos activos. LocalizedStringKey(key: "Te cubre el servidor de Canarito.", hasFormatting: false)'])
        with self.assertRaisesRegex(ddp_run.NotProved, "from Comprobando to covered"):
            ddp_run.announcement(ddp, "SIM-1")

    def test_a_detail_that_changed_unsaid_is_not_proved(self):
        relay = "Los avisos pueden no llegar. El servidor de Canarito no logra enviar avisos a los iPhone. Vuelve a mirar en unos minutos."
        with self.assertRaisesRegex(ddp_run.NotProved, "same title"):
            ddp_run.announcement(self.FakeDdp([ddp_run.SAID_COVERED, relay]), "SIM-1")


if __name__ == "__main__":
    unittest.main()
