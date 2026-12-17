"""Swarm token lines go to the laptop token log in its format: counts only, once per run, undoable."""
import json
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "worker-agent"))


class SwarmTokensTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        os.environ["GEEG_TOKEN_LOG"] = self.tmp.name
        self.addCleanup(os.environ.pop, "GEEG_TOKEN_LOG", None)
        import swarmtokens
        self.st = swarmtokens

    def rows(self):
        return [json.loads(l) for p in Path(self.tmp.name).glob("tokens-*.jsonl")
                for l in p.read_text(encoding="utf-8").splitlines()]

    def test_a_call_from_timings_and_one_from_usage(self):
        self.st.call("P3", "agent", 7, timings={"prompt_n": 100, "cache_n": 400, "predicted_n": 50}, seconds=2.5)
        self.st.call("L1", "bake", "chat-d01", usage={"prompt_tokens": 30, "completion_tokens": 9})
        self.st.call("P1", "swarm", 8, timings={})                       # nothing measured: no line
        r = self.rows()
        self.assertEqual([(x["brain"], x["prompt"], x["completion"], x["cached"], x["source"], x["task"]) for x in r],
                         [("P3", 100, 50, 400, "agent", "7"), ("L1", 30, 9, None, "bake", "chat-d01")])
        self.assertTrue(all(set(x) <= {"at", *self.st.KEEP} for x in r))  # counts only, never text

    def test_eval_lines_once_per_run_and_undo(self):
        lines = [{"brain": "P1", "prompt": 10, "completion": 5, "cached": 2, "seconds": 1, "source": "eval",
                  "kind": "m", "task": "chat-d01"},
                 {"brain": "claude-judge", "prompt": 900, "completion": 80, "cached": 0, "seconds": 0, "source": "eval",
                  "kind": "judge", "task": "r1", "estimated": True}]
        self.assertEqual(self.st.eval_run("r1", lines), 2)
        self.assertEqual(self.st.eval_run("r1", lines), 0)
        self.assertTrue(any(x.get("estimated") for x in self.rows()))
        self.assertEqual(self.st.undo("r1"), 2)
        self.assertEqual(self.rows(), [])

    def test_hub_writes_one_line_per_agent_call(self):
        import agent_hub as ah
        db = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        db.row_factory = sqlite3.Row
        ws = [{"id": "P2", "token": "t", "model": "m"}]
        old = ah.FARM_HOLD
        ah.FARM_HOLD = Path(self.tmp.name) / "hold.json"
        self.addCleanup(setattr, ah, "FARM_HOLD", old)
        hub = ah.AgentHub(db, threading.RLock(), lambda: ws, archive=None, rng=lambda: 0.99,
                          workmem_path=Path(self.tmp.name) / "pool.db")
        tid = hub.submit({"type": "research", "prompt": "made-up question", "worker": "P2"})["id"]
        hub.next_for(ws[0])
        hub.result(ws[0], {"task": tid, "ok": True, "result": "made-up", "calls": [
            {"prompt_n": 40, "cache_n": 200, "predicted_n": 20, "s": 1.0},
            {"prompt_n": 12, "cache_n": 260, "predicted_n": 33, "s": 2.0}]})
        r = [x for x in self.rows() if x["source"] == "agent"]
        self.assertEqual([(x["brain"], x["prompt"], x["completion"], x["cached"], x["task"]) for x in r],
                         [("P2", 40, 20, 200, str(tid)), ("P2", 12, 33, 260, str(tid))])


if __name__ == "__main__":
    unittest.main()
