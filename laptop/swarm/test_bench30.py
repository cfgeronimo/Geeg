"""The 30-task benchmark: scoring sheet and one real pass through the app's HTTP chat."""
import json
import unittest
from pathlib import Path

import bench30

TASKS = {t["id"]: t for t in json.loads((Path(__file__).parent / "results" / "benchmark30.json").read_text())["tasks"]}


class ScoreTest(unittest.TestCase):
    def test_scoring_sheet(self):
        self.assertEqual(bench30.score(TASKS["q1"], "Frank Herbert wrote it.", {}), (True, []))
        self.assertFalse(bench30.score(TASKS["q1"], "Isaac Asimov.", {})[0])
        self.assertFalse(bench30.score(TASKS["q3"], "scattering " * 90, {})[0])                       # too long
        self.assertFalse(bench30.score(TASKS["c1"], "```python\ndef slugify(t): ...\n```", {})[0])      # code on its word alone
        self.assertTrue(bench30.score(TASKS["c1"], "Done: 4 tests passed", {"product": {"kind": "code", "ok": True}})[0])
        self.assertFalse(bench30.score(TASKS["i1"], "here you go", {})[0])
        self.assertTrue(bench30.score(TASKS["i1"], "![x](geeg://product/a/picture.png)", {"product": {"kind": "image", "ok": True}})[0])
        self.assertFalse(bench30.score(TASKS["q1"], "Herbert", {"error": "No model is up"})[0])
        doc = "# Backups\n\n## Steps\n\n" + "copy your files to the drive every week. " * 40
        self.assertTrue(bench30.score(TASKS["w1"], doc, {"product": {"kind": "document", "ok": True}})[0])
        self.assertFalse(bench30.score(TASKS["w1"], doc, {"product": {"kind": "document", "ok": False}})[0])

    def test_run_counts(self):
        class Fake:
            def route(self, text):
                t = next(t for t in TASKS.values() if t["prompt"] == text)
                return {"route": t["route"], "tool": t.get("tool"), "product": t["product"]}

            def turn(self, text, brain, timeout=0):
                return ("Frank Herbert" if "Dune" in text else "no idea"), {"worker": "L1"}, self.route(text)
        out = bench30.run(Fake(), [TASKS["q1"], TASKS["q2"], TASKS["i1"]], "L1", say=lambda s: None)
        self.assertEqual((out["route_ok"], out["passed"], out["passed_without_images"], out["by_category"]),
                         (3, 1, 1, {"quick": "1/2", "image": "0/1"}))
        self.assertEqual(bench30.run(Fake(), [TASKS["q1"]], "auto", routes_only=True, say=lambda s: None)["route_ok"], 1)


class LiveTest(unittest.TestCase):
    def test_a_turn_through_the_app(self):
        from test_mind_chat import HttpTest, TOKEN
        h = HttpTest("test_chat_stream_round_trip_from_phone")
        h.setUp()
        try:
            text, meta, route = bench30.Client(h.base, TOKEN).turn("hello", "auto", 20)
            self.assertEqual(text.strip(), "hi los")
            self.assertEqual(meta["worker"], "L1")
            self.assertEqual(h.m.conversations(), [])           # the bench chat is cleaned up
        finally:
            h.tearDown()


if __name__ == "__main__":
    unittest.main()
