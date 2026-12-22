"""python3 -m unittest ios/tools/test_ddp_run.py: ddp_run.py against a stand-in ddp, no simulator."""
import contextlib
import io
import json
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import ddp_run

STAND_IN = """#!/usr/bin/env python3
import json, pathlib, sys
here = pathlib.Path(__file__).parent; words = sys.argv[1:]
with open(here / "calls", "a") as calls: calls.write(" ".join(words) + "\\n")
if words[0] in (here / "fails").read_text().split(): sys.exit("no such thing")
if words[0] == "up": print(json.dumps({"platform": "ios", "device": "SIM-1"}))
if words[0] == "tree": print((here / "tree").read_text())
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
        self.screen("Avisos activos")

    def fails(self, *commands):
        (self.build / "fails").write_text(" ".join(commands))

    def screen(self, *labels):
        (self.build / "tree").write_text(json.dumps({"elements": [{"label": label, "frame": [0, 0, 1, 1]} for label in labels]}))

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

    def test_a_phone_number_on_screen_means_no_picture(self):
        for text in ("Correo a@b.co, teléfono +57 300 123 4567.", "Email a@b.co, phone (300) 123-4567.", "3001234567", "teléfono"):
            with self.subTest(text=text):
                self.screen("Ajustes", text)
                for words in (("screens", "only=settings", "lang=es", "size=default"), ("do", "screenshot", "x")):
                    code, said, shots = self.run_it(*words)
                    self.assertEqual((1, []), (code, shots))
                    self.assertIn("phone number", said)

    def test_a_screen_that_cannot_be_read_means_no_picture(self):
        self.screen()
        self.assertEqual((1, []), self.run_it("do", "screenshot", "x")[::2])
        self.fails("tree")
        self.assertEqual((1, []), self.run_it("do", "screenshot", "x")[::2])

    def test_the_app_s_own_numbers_are_not_a_phone(self):
        self.screen("Sismo M5.4 cerca de tu zona", "Desde el 22 de diciembre de 2026, 04:56", "99.98 %")
        self.assertEqual((0, ["x.png"]), self.run_it("do", "screenshot", "x")[::2])

    def test_a_broken_step_is_not_a_clean_pass_and_the_simulator_goes(self):
        self.fails("wait")
        code, said, _ = self.run_it("screens", "only=covered", "lang=es", "size=default")
        self.assertEqual(1, code)
        self.assertIn("RESULT: 0 findings, 1 screens not looked at", said)
        self.assertEqual("down SIM-1", self.calls()[-1])

    def test_the_operator_s_screens_are_not_on_the_list(self):
        for name in ("consent", "consent-changed", "full"):
            self.assertEqual(2, self.run_it("screens", f"only={name}")[0])
        for arguments, _ in ddp_run.SCREENS.values():
            self.assertFalse("settings" in arguments and "shared" in arguments)

    def test_other_ways_to_a_picture_are_refused(self):
        for command in ("annotate", "video", "compare", "walk", "batch"):
            self.assertEqual(1, self.run_it("do", command)[0])


if __name__ == "__main__":
    unittest.main()
