"""Bake-off at the worker servers (stubs only): tiers, case pick, always back on the serving model."""
import json
import tempfile
import threading
import unittest
from pathlib import Path

import workerbake as wb

BANK = [
    {"id": "coding-d01", "area": "coding", "set": "dev", "say": "Write is_even(n).",
     "expect": {"all": ["def is_even"]}, "tests": "assert is_even(4)"},
    {"id": "chat-d02", "area": "chat", "set": "dev", "say": "hey", "rubric": "natural"},
    {"id": "tasks-d07", "area": "tasks", "set": "dev", "say": "what is the garage code", "expect": {"all": ["4421"]}},
    {"id": "chat-d11", "area": "chat", "set": "dev", "turns": ["a", "b"]},
    {"id": "chat-h01", "area": "chat", "set": "heldout", "say": "yo"},
]


class FakeWorker:
    log = []

    def __init__(self, wid, w, slow=None, dead=None, trip=None):
        self.id, self.model, self.files, self.pushed = wid, "Serving.gguf", {"Serving.gguf"}, []
        self.slow, self.dead, self.trip, self.n = slow, dead, trip, 0

    def serving(self): return self.model
    def has(self): return set(self.files)

    def push(self, m):
        self.files.add(m); self.pushed.append(m); FakeWorker.log.append(("push", self.id, m))

    def switch(self, m): self.model = m; FakeWorker.log.append(("switch", self.id, m))
    def ready(self): return self.model != self.dead
    def guards(self): return 1 if self.model == self.trip and self.n else 0

    def chat(self, say):
        self.n += 1
        if say == "Say OK.":
            return "OK", 0.1
        if self.model == self.slow:
            return "late", 200
        return ("```python\ndef is_even(n):\n    return n % 2 == 0\n```" if "is_even" in say else "Hey there."), 2.0

    def run_tests(self, code): return "def is_even" in code

    def remove_pushed(self):
        for m in self.pushed:
            self.files.discard(m)
        self.pushed = []


class WorkerBakeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "evalloop"
        (self.root / "bank").mkdir(parents=True)
        self.cmds, FakeWorker.log = [], []
        self.workers = {}

    def go(self, phones, **kw):
        def make(wid, w):
            self.workers[wid] = FakeWorker(wid, w, **kw)
            return self.workers[wid]
        cases = wb.single_turn(BANK, ("dev",))
        return wb.run(phones, cases, make=make, root=self.root, sh=lambda c, cwd: self.cmds.append(c) or 0,
                      log=lambda m: None, farm=Path(self.tmp.name) / "farm")

    def test_tiers(self):
        self.assertEqual(len(wb.fits(4, "moto g")), 2)
        self.assertEqual(len(wb.fits(6, "ONEPLUS A5010")), 5)
        self.assertEqual(len(wb.fits(6, "Pixel 4")), 6)
        self.assertEqual(len(wb.fits(8, "ONEPLUS A5010")), 6)

    def test_only_single_turn_dev_cases_without_memory_recall(self):
        self.assertEqual([c["id"] for c in wb.single_turn(BANK, ("dev",))], ["coding-d01", "chat-d02"])

    def test_every_phone_ends_on_its_serving_model_and_pushed_models_go(self):
        out = self.go([("P5", {"serial": "x5", "ram_gb": 4, "model": "moto g"}),
                       ("P1", {"serial": "x1", "ram_gb": 8, "model": "ONEPLUS A5010"})])
        for w in self.workers.values():
            self.assertEqual(w.model, "Serving.gguf")
            self.assertEqual(w.files, {"Serving.gguf"})
        self.assertTrue(all(r["answers"] for r in out if "restored" in r))
        runs = [r for r in out if "run" in r]
        self.assertEqual(len(runs), 2 + 6)
        res = [json.loads(l) for l in (self.root / "runs" / runs[0]["run"] / "results.jsonl").read_text().splitlines()]
        self.assertEqual({r["case"]: r["fixed"] for r in res}, {"coding-d01": "pass", "chat-d02": "open"})
        self.assertTrue(all(r["model"] and r["device"] and r["ms"] for r in res))
        self.assertIn(["git", "push", "-q"], self.cmds)

    def test_slow_dead_or_guard_tripped_models_stop_and_are_named(self):
        m = "Huihui-Qwen3.5-0.8B-abliterated.Q8_0.gguf"
        out = self.go([("P5", {"serial": "x5", "ram_gb": 4})], slow=m)
        self.assertEqual([r["stopped"] for r in out if r.get("model") == m], [None])  # 2 slow answers: timeout rows, no stop (3 in a row stop)
        out = self.go([("P5", {"serial": "x5", "ram_gb": 4})], dead=m)
        self.assertEqual([r["stopped"] for r in out if r.get("model") == m], ["server did not come up with this model"])
        out = self.go([("P5", {"serial": "x5", "ram_gb": 4})], trip=m)
        self.assertEqual([r["stopped"] for r in out if r.get("model") == m], ["memory guard tripped"])
        self.assertEqual(self.workers["P5"].model, "Serving.gguf")

    def test_one_push_at_a_time(self):
        seen, busy = [], threading.Lock()
        orig = FakeWorker.push

        def push(s, m):
            self.assertTrue(busy.acquire(blocking=False))
            try:
                orig(s, m)
            finally:
                busy.release()
        FakeWorker.push = push
        self.addCleanup(setattr, FakeWorker, "push", orig)
        self.go([(f"P{i}", {"serial": f"x{i}", "ram_gb": 6}) for i in (1, 2, 3)])

    def test_no_model_port_or_judge(self):
        src = Path(wb.__file__).read_text(encoding="utf-8")
        self.assertNotRegex(src, r"(?<![0-9a-fA-F])8091(?![0-9a-fA-F])")


if __name__ == "__main__":
    unittest.main()


class ChunkedTest(unittest.TestCase):
    def test_one_model_per_chunk_and_stop_between(self):
        import workerbake as wb
        phones = [("P1", {"ram_gb": 8, "model": "OnePlus 5T"}), ("P5", {"ram_gb": 4, "model": "moto g"})]
        cases = [{"id": f"{a}-{i}", "area": a, "say": "made-up"} for a in ("chat", "tasks") for i in range(30)]
        calls, answers = [], iter([None, None, "someone waits"])
        out = wb.chunked(phones, cases, 40, stop=lambda: next(answers),
                         run_=lambda here, pick, ms: calls.append(([w for w, _ in here], len(pick), ms)) or [],
                         log=lambda m: None)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0], (["P1", "P5"], 40, ["Huihui-Qwen3.5-0.8B-abliterated.Q8_0.gguf"]))
        self.assertEqual(out["stopped"], "someone waits")
        self.assertTrue(out["left"])
        self.assertEqual({c["area"] for c in wb.spread(cases, 40)}, {"chat", "tasks"})


class ServingTest(unittest.TestCase):
    def test_serving_parses_and_never_empty(self):
        import tempfile
        import workerbake as wb
        d = Path(tempfile.mkdtemp())
        (d / "workers" / "P1").mkdir(parents=True)
        (d / "workers" / "P1" / "serve.json").write_text('{"model": "rec.gguf"}')

        class P:
            GEEG_ROOT = d
            conf = 'MODEL="a.gguf"\nTHREADS=4\n'

            def su(self, s, cmd, check=False):
                return self.conf
        w = wb.Worker.__new__(wb.Worker)
        w.p, w.id, w.s = P(), "P1", "x"
        self.assertEqual(w.serving(), "a.gguf")
        w.p.conf = "MODEL=\nTHREADS=4\n"
        self.assertEqual(w.serving(), "rec.gguf")
        with self.assertRaises(ValueError):
            w.switch("")
