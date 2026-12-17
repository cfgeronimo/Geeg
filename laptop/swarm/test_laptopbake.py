"""Laptop model candidate through /handoff (stubs only): the slice, one at a time, lock check, busy stop."""
import json
import tempfile
import unittest
from pathlib import Path

import laptopbake as lb

BANK = ([{"id": f"chat-d{i:02}", "area": "chat", "set": "dev", "say": f"hi {i}"} for i in range(12)]
        + [{"id": "coding-d01", "area": "coding", "set": "dev", "say": "code", "tests": "assert 1"},
           {"id": "tasks-d07", "area": "tasks", "set": "dev", "say": "garage code?", "expect": {"all": ["4421"]}},
           {"id": "tasks-d01", "area": "tasks", "set": "dev", "say": "a timer", "expect": {"all": ["timer"]}}])


class Lap:
    def __init__(self, busy=0, err=None):
        self.busy, self.err, self.posts, self.n = busy, err, [], 0

    def post(self, url, body, tok):
        self.posts.append(body)
        if self.busy:
            self.busy -= 1
            return 503, {}
        if self.err:
            return self.err, {}
        self.n += 1
        return 201, {"id": f"t{self.n}", "state": "queued"}

    def get(self, url, tok):
        return 200, {"state": "completed", "final": True, "text": "Timer set." if "t" in url else "x",
                     "model": "Made-up-9B.Q4_K_M"}


class LaptopBakeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "evalloop"
        self.cmds, self.sleeps = [], []

    def go(self, lap, free=lambda: True, cases=None):
        return lb.run("r1", cases or lb.slice50(BANK), lap.post, lap.get, "tok", "http://x/handoff", root=self.root,
                      sh=lambda c, cwd: self.cmds.append(c) or 0, sleep=self.sleeps.append, free=free,
                      log=lambda m: None)

    def test_slice_is_ten_per_area_single_turn_without_memory_or_tests(self):
        ids = [c["id"] for c in lb.slice50(BANK)]
        self.assertEqual(len([i for i in ids if i.startswith("chat")]), 10)
        self.assertNotIn("coding-d01", ids)
        self.assertNotIn("tasks-d07", ids)
        self.assertIn("tasks-d01", ids)

    def test_requests_go_to_L1_thinking_off_with_rests(self):
        lap = Lap()
        out = self.go(lap)
        self.assertTrue(all(b["worker"] == "L1" and b["thinking"] is False and b["max_tokens"] == 300
                            and b["source"] == "evalloop" for b in lap.posts))
        self.assertEqual(self.sleeps.count(60), len(lap.posts) - 1)
        rows = [json.loads(l) for l in (self.root / "runs" / "r1" / "results.jsonl").read_text().splitlines()]
        self.assertTrue(all(r["device"] == "Laptop GTX 1660 Ti" and r["model"] == "Made-up-9B.Q4_K_M" for r in rows))
        self.assertEqual(out["answered"], 11)
        self.assertIn(["git", "push", "-q"], self.cmds)

    def test_three_busy_in_a_row_stops(self):
        out = self.go(Lap(busy=3))
        self.assertEqual(out["stopped"], "the laptop answered busy three times in a row")
        self.assertEqual(out["answered"], 0)

    def test_waits_while_another_job_has_the_lock(self):
        state = {"n": 0}

        def free():
            state["n"] += 1
            return state["n"] > 2
        lap = Lap()
        self.go(lap, free=free, cases=lb.slice50(BANK)[:1])
        self.assertEqual(self.sleeps[:2], [30, 30])
        out = self.go(Lap(), free=lambda: False, cases=lb.slice50(BANK)[:1])
        self.assertEqual(out["stopped"], "the heavy lock stayed taken for 30 min")

    def test_server_error_stops(self):
        out = self.go(Lap(err=502))
        self.assertEqual(out["stopped"], "the laptop app answered handoff 502")

    def test_never_the_model_port(self):
        self.assertNotRegex(Path(lb.__file__).read_text(encoding="utf-8"), r"(?<![0-9a-fA-F])8091(?![0-9a-fA-F])")


if __name__ == "__main__":
    unittest.main()
