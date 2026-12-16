"""Tests for workerpicks.py (step 7): model_by_kind.json from a fixture, checked by hand. Made-up rows."""
import json
import tempfile
import unittest
from pathlib import Path

import workerpicks as wp

CASES = {f"code.func-{i}": {"id": f"code.func-{i}", "area": "code.func", "level": 1 + i % 3, "split": "train"} for i in range(10)}
CASES.update({f"reason.calc-{i}": {"id": f"reason.calc-{i}", "area": "reason.calc", "level": 2, "split": "select"} for i in range(10)})
CASES["code.func-h1"] = {"id": "code.func-h1", "area": "code.func", "level": 1, "split": "heldout"}
DEV = "OnePlus 6 8GB"


def rows(model, kind, passes, secs, n=10, dev=DEV):
    return [{"case": f"{kind}-{i}", "model": model, "device": dev, "seconds": secs,
             "verdict": "pass" if i < passes else "fail"} for i in range(n)]


class T(unittest.TestCase):
    def test_fixture_by_hand(self):
        data = (rows("2B-Q8", "code.func", 7, 40) + rows("4B-Q4", "code.func", 8, 90)      # 70 vs 80: 4B wins
                + rows("2B-Q8", "reason.calc", 6, 30) + rows("4B-Q4", "reason.calc", 6, 80)  # tie: faster 2B wins
                + rows("0.8B", "reason.calc", 3, 5, n=5))                                     # under MIN_N: never picked
        data += [{"case": "code.func-h1", "model": "0.8B", "device": DEV, "seconds": 1, "verdict": "pass"}] * 50  # held-out: ignored
        data += [{"case": "code.func-1", "model": "2B-Q8", "device": DEV, "seconds": 1, "verdict": "excluded"}] * 5
        table, best = wp.picks(data, CASES, {"code.func-h1"})
        self.assertEqual(best[DEV]["code"]["model"], "4B-Q4")
        self.assertEqual(best[DEV]["reason"]["model"], "2B-Q8")
        self.assertEqual(best[DEV]["reason"]["why"], "best pass rate")
        self.assertNotIn("0.8B", [b["model"] for b in best[DEV].values()])
        self.assertEqual(table[DEV]["2B-Q8"]["kind"]["code"]["n"], 10)          # excluded rows not counted
        self.assertNotIn("code.func/1", json.dumps(table[DEV].get("0.8B", {})))  # held-out rows never used
        self.assertIn("code.func/2", table[DEV]["4B-Q4"]["level"])

    def test_close_and_faster(self):
        data = rows("A", "code.func", 8, 100) + rows("B", "code.func", 8, 50) + rows("C", "code.func", 7, 10)
        data = [dict(r) for r in data]
        # A 80, B 80 (faster), C 70 (10 points down): B
        _, best = wp.picks(data, CASES, set())
        self.assertEqual(best[DEV]["code"]["model"], "B")

    def test_cli_writes_files(self):
        with tempfile.TemporaryDirectory() as d:
            bank = Path(d) / "bank"
            bank.mkdir()
            (bank / "train.jsonl").write_text("".join(json.dumps(c) + "\n" for c in CASES.values()))
            (bank / "heldout.ids").write_text("code.func-h1\n")
            f = Path(d) / "rows.jsonl"
            f.write_text("".join(json.dumps(r) + "\n" for r in rows("2B", "code.func", 9, 20)))
            wp.main([str(f), "--bank", str(bank), "--out", d])
            self.assertEqual(json.loads((Path(d) / "model_by_kind.json").read_text())[DEV]["code"]["model"], "2B")


if __name__ == "__main__":
    unittest.main()
