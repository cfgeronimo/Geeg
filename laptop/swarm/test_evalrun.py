"""The one-line eval round (stubs only)."""
import tempfile
import unittest
from pathlib import Path

import evalrun as er


class EvalRunTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "evalloop"
        (self.root / "runs" / f"{er.time.strftime('%Y%m%d')}-01").mkdir(parents=True)
        self.calls, self.lines = [], []
        self.old = er.find_model
        er.find_model = lambda n: Path("C:/Models") / n
        self.addCleanup(setattr, er, "find_model", self.old)

    def app(self, run_id, model, **kw):
        self.calls.append((run_id, model.name, kw))
        return {"run": run_id, "answers": 3, "errors": 0, "pass": 1, "fail": 1, "open": 1,
                "phones": {"P1": {"answers": 3, "median_s": 2.0, "stopped": None, "clean": True}}}

    def test_serving_model_one_run_with_build_and_sets(self):
        er.main(["--build", "c3181f4", "--phones", "P1,P2", "--sets", "dev"], app=self.app, log=self.lines.append,
                root=self.root)
        (run_id, name, kw), = self.calls
        self.assertTrue(run_id.endswith("-02"))
        self.assertEqual(name, er.SERVING)
        self.assertEqual((kw["phones"], kw["sets"], kw["meta"]), (("P1", "P2"), ("dev",), {"build": "c3181f4", "memory_tier": 1, "memory_items": 5, "sha": None}))
        self.assertEqual((kw["tier"], kw["pack_items"]), (1, 0))
        self.assertIn("pass 1 / fail 1 / open 1", self.lines[0])

    def test_all_four_app_models_get_their_own_run_ids(self):
        er.main(["--build", "b", "--models", "all"], app=self.app, log=self.lines.append, root=self.root)
        ids = [c[0] for c in self.calls]
        self.assertEqual(len(set(ids)), 4)
        self.assertTrue(all("-02-" in i for i in ids))
        self.assertNotIn("P8", self.calls[0][2]["phones"])

    def test_a_model_the_app_does_not_take_is_named_not_run(self):
        er.main(["--build", "b", "--models", "Other.gguf"], app=self.app, log=self.lines.append, root=self.root)
        self.assertEqual(self.calls, [])
        self.assertIn("not run", self.lines[0])

    def test_workers_and_laptop_routes(self):
        got = []
        er.main(["--build", "b", "--via", "workers", "--phones", "P5"], bake=lambda *a, **k: got.append(a) or [{"x": 1}],
                log=self.lines.append, root=self.root)
        self.assertEqual([w for w, _ in got[0][0]], ["P5"])
        er.main(["--build", "b", "--via", "laptop"], laptop=lambda run_id, cases, **k: {"run": run_id},
                log=self.lines.append, root=self.root)
        self.assertIn("bake-L1", self.lines[-1])


if __name__ == "__main__":
    unittest.main()
