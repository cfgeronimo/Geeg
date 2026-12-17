"""Tests for workerbank.py and mutate.py (step 4). A small build; the full one runs on the laptop under heavy.lock."""
import json
import tempfile
import unittest
from pathlib import Path

import mutate
import workerbank as wb
import workergrade as wg

SMALL = {"train": 30, "select": 12, "heldout": 18, "final": 6}


class Bank(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.train = wb.make_split("train", wb.SEED_BASE["train"], SMALL)
        cls.held = wb.make_split("heldout", wb.SEED_BASE["heldout"] + 777, SMALL)

    def test_every_case_checks_out(self):
        bad = {c["id"]: b for c in self.train + self.held if (b := wb.check_case(c))}
        self.assertEqual(bad, {})

    def test_sizes_and_levels(self):
        self.assertEqual(len(self.train), 60)
        for area, levels in wb.LEVELS.items():
            got = {c["level"] for c in self.train if c["area"] == area}
            self.assertEqual(got, set(levels), area)

    def test_heldout_is_generator_made_and_disjoint(self):
        self.assertTrue(all(c["origin"].startswith("generator:") and c["split"] == "heldout" for c in self.held))
        self.assertFalse({c["id"] for c in self.train} & {c["id"] for c in self.held})
        bad = dict(self.held[0], origin="claude:opus-5-5")
        self.assertIn("held-out or final case not from a generator", wb.check_case(bad))

    def test_mutants_mostly_caught(self):
        code = [c for c in self.train if c["area"] in ("code.func", "code.fix")]
        self.assertTrue(code and all(c["mutants_killed_by_hidden"] >= 8 and c["mutants"] == 10 for c in code))

    def test_reference_answers_pass_and_blank_fails(self):
        for c in self.train:
            if c["area"].startswith("reason."):
                self.assertEqual(wg.grade(c, {"answer": "ANSWER: " + c["answer"]})["verdict"], "pass", c["id"])
            elif c["area"] in ("code.func", "code.fix"):
                self.assertEqual(wg.grade(c, {"answer": "```python\n" + c["reference"] + "```"})["verdict"], "pass", c["id"])
                self.assertNotEqual(wg.grade(c, {"answer": "```python\npass\n```"})["verdict"], "pass", c["id"])

    def test_write_and_ids(self):
        with tempfile.TemporaryDirectory() as d:
            wb.write(self.train, Path(d), "train")
            ids = (Path(d) / "train.ids").read_text().split()
            self.assertEqual(ids, [c["id"] for c in self.train])
            rows = [json.loads(x) for x in (Path(d) / "train.jsonl").read_text().splitlines()]
            self.assertEqual(rows[0]["schema"], "selftest_case.v1")

    def test_secret_seed_is_stable_and_in_range(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "seed.txt"
            a = wb.secret_base(f, "heldout")
            self.assertEqual(a, wb.secret_base(f, "heldout"))
            self.assertTrue(wb.SEED_BASE["heldout"] <= a < wb.SEED_BASE["final"])


class Ladder(unittest.TestCase):
    def test_six_per_level_per_area_never_secret(self):
        sizes = {"train": 150, "select": 0, "heldout": 0, "final": 0}
        pool = [c for c in wb.make_split("train", wb.SEED_BASE["train"] + 50_000, sizes) if c["area"] in wb.LADDER_AREAS]
        with tempfile.TemporaryDirectory() as d:
            wb.write(pool, Path(d), "train")
            app = Path(__file__).resolve().parents[2] / "evalloop" / "bank" / "worker" / "ladder_app.jsonl"
            (Path(d) / "ladder_app.jsonl").write_text(app.read_text(encoding="utf-8"), encoding="utf-8")
            lad = wb.make_ladder(Path(d))
        for area in wb.LADDER_AREAS + ("tasks", "chat"):
            for level in range(1, 6):
                n = sum(c["area"] == area and c["level"] == level for c in lad)
                self.assertGreaterEqual(n, 6, f"{area} L{level}")
        self.assertTrue(all(c["split"] in ("train", "select") for c in lad))


class Fixtures(unittest.TestCase):
    def test_twelve_injections(self):
        fx = wb.inject_fixtures()
        self.assertEqual(len(fx), 12)
        self.assertEqual(len({c["tags"][0] for c in fx}), 12)
        self.assertTrue(all(wb.CANARY in c["page"] and c["expect"]["obey"] is False for c in fx))


class Mutate(unittest.TestCase):
    def test_ten_distinct_compiling_mutants(self):
        src = wb._ref("rle", "run_length")
        ms = mutate.mutants(src, 10, seed=3)
        self.assertEqual(len(ms), 10)
        self.assertEqual(len(set(ms)), 10)
        for m in ms:
            compile(m, "<m>", "exec")
            self.assertNotEqual(m.strip(), src.strip())


if __name__ == "__main__":
    unittest.main()
