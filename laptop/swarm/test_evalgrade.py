"""Tests for evalgrade.py. Made-up data only."""
import json
import tempfile
import unittest
from pathlib import Path

import evalbrain as eb
import evalgrade as eg


def case(i, **kw):
    c = {"id": f"chat-d{i}", "area": "chat", "set": "dev", "say": f"q{i}", "rubric": "short", "level": 1,
         "tag": "instruction following"}
    c.update(kw)
    return c


class T(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        cs = [case(0), case(1, level=4), case(2, must=True), case(3, tag="safety"), case(4, rubric="confirm"), case(5)]
        eb.dump(self.root / "bank" / "chat.jsonl", cs)
        (self.root / "bank" / "rubrics.json").write_text(json.dumps({"short": {"v": 1, "text": "x"}, "confirm": {"v": 1, "text": "y"}}))
        eb.dump(self.root / "runs" / "r" / "results.jsonl",
                [{"case": c["id"], "trial": 0, "phone": "P1", "answer": f"a{c['id']}", "fixed": "open"} for c in cs])
        eb.packet(self.root, "r")

    def tearDown(self):
        self.tmp.cleanup()

    def test_split_routes_hard_items_to_top(self):
        out = eg.split(self.root, "r")
        self.assertEqual((out["cheap"], out["top"]), (2, 4))
        top = {it["case"] for it in eg._items(self.root / "runs/r/packet-top.jsonl")}
        self.assertEqual(top, {"chat-d1", "chat-d2", "chat-d3", "chat-d4"})

    def test_top_rubrics_from_routes_file(self):
        (self.root / "judge_routes.json").write_text(json.dumps({"top_rubrics": ["short"]}))
        self.assertEqual(eg.split(self.root, "r")["cheap"], 0)

    def test_escalate_border_and_merge_top_wins(self):
        eg.split(self.root, "r")
        d = self.root / "runs/r"
        cheap = eg._items(d / "packet-cheap.jsonl")
        eb.dump(d / "verdicts-cheap.jsonl", [{"key": cheap[0]["key"], "score": 4, "why": "ok"},
                                             {"key": cheap[1]["key"], "score": 2, "why": "ok", "tag": "personality"}])
        self.assertEqual(eg.escalate(self.root, "r")["escalated"], 1)
        self.assertEqual(eg.escalate(self.root, "r")["escalated"], 0)   # not twice
        top = eg._items(d / "packet-top.jsonl")
        eb.dump(d / "verdicts-top.jsonl", [{"key": it["key"], "score": 4 if it["key"] == cheap[1]["key"] else 3,
                                            "why": "t", "tag": "personality"} for it in top])
        info = eg.merge(self.root, "r")
        self.assertEqual(info["judged_by"], {"cheap": 1, "top": 5})
        self.assertEqual(info["escalated_flipped"], 1)
        eb.take_verdicts(self.root, "r")                                 # evalbrain accepts the merged file
        self.assertTrue(eb.cache(self.root)[cheap[1]["key"]]["pass"])

    def test_merge_refuses_missing(self):
        eg.split(self.root, "r")
        with self.assertRaises(ValueError):
            eg.merge(self.root, "r")

    def test_agree(self):
        a, b = self.root / "a.jsonl", self.root / "b.jsonl"
        eb.dump(a, [{"key": "k1", "score": 3}, {"key": "k2", "score": 1}, {"key": "k3", "score": 4}])
        eb.dump(b, [{"key": "k1", "score": 3}, {"key": "k2", "score": 3}, {"key": "k3", "score": 4}])
        out = eg.agree(a, b)
        self.assertEqual(out["b_passed_what_a_failed"], ["k2"])
        self.assertAlmostEqual(out["groups"]["all"]["passfail"], 0.667, places=3)


if __name__ == "__main__":
    unittest.main()
