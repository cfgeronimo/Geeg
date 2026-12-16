"""Tests for split/codeops.py: exact tools code runs instead of a model. No network, no models."""
import json
import unittest
from decimal import Decimal

from split import codeops

ERRANDS = [{"name": "post office", "minutes": 15, "deadline": "12:00"},
           {"name": "dentist", "minutes": 60, "start": "10:00"},
           {"name": "groceries", "minutes": 45},
           {"name": "gym", "minutes": 60}]


class Calc(unittest.TestCase):
    def test_bat_and_ball(self):
        # bat + ball = 1.10, bat = ball + 1.00  ->  ball = (1.10 - 1.00) / 2
        self.assertEqual(codeops.run("calc", {"expr": "(1.10 - 1.00) / 2"}), "0.05")

    def test_no_float_noise(self):
        self.assertEqual(codeops.run("calc", {"expr": "0.1 + 0.2"}), "0.3")
        self.assertEqual(codeops.run("calc", {"expr": "1,500 * 3"}), "4500")
        self.assertEqual(codeops.run("calc", {"expr": "7 // 2 + 7 % 2"}), "4")
        self.assertEqual(codeops.run("calc", {"expr": "2 ** 10"}), "1024")
        self.assertEqual(codeops.run("calc", {"expr": "-(3 - 5.5)"}), "2.5")
        self.assertEqual(codeops.run("calc", {"expr": "10 ** 20"}), "100000000000000000000")
        self.assertEqual(codeops.run("calc", {"expr": "1 / 3"}), "0.333333333333")

    def test_safe_calc_returns_decimal(self):
        self.assertEqual(codeops.safe_calc("1.10 - 1.00"), Decimal("0.10"))

    def test_refuses_names_attributes_calls(self):
        for bad in ("x + 1", "__import__('os')", "(1).real", "abs(-1)", "'a' * 3", "[1, 2]", "1 if 1 else 2",
                    "", "2 ** 100000", "1 / 0"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                codeops.run("calc", {"expr": bad})

    def test_python_floor_and_mod(self):
        # Decimal's // and % round toward zero; calc must agree with Python (and a model's Python check)
        for e in ("-7 // 2", "-7 % 3", "7 % -3", "7.5 // 2", "-7.5 % 2"):
            with self.subTest(e=e):
                self.assertEqual(codeops.run("calc", {"expr": e}), codeops.fmt_number(eval(e)))  # noqa: S307 (test only)

    def test_huge_and_deep_are_value_errors(self):
        for bad in ("(10 ** 999) ** 999", "-" * 100000 + "1", "(" * 300 + "1" + ")" * 300, "1\x00"):
            with self.subTest(bad=bad[:20]), self.assertRaises(ValueError):
                codeops.run("calc", {"expr": bad})

    def test_unknown_op(self):
        with self.assertRaises(ValueError):
            codeops.run("rm", {})


class Dates(unittest.TestCase):
    def test_date_add(self):
        self.assertEqual(codeops.run("date_add", {"date": "2026-12-16T09:00", "minutes": 90}), "2026-12-16T10:30:00")
        self.assertEqual(codeops.run("date_add", {"date": "2026-12-31T23:30", "minutes": 45}), "2027-01-01T00:15:00")
        self.assertEqual(codeops.run("dates", {"date": "2026-12-16", "minutes": -60}), "2026-12-15T23:00:00")

    def test_bad_date(self):
        with self.assertRaises(ValueError):
            codeops.run("date_add", {"date": "Tuesday", "minutes": 5})


class Schedule(unittest.TestCase):
    def test_saturday(self):
        r = json.loads(codeops.run("schedule", {"errands": ERRANDS, "start": "09:00", "travel_min": 10}))
        self.assertEqual(sorted(r["order"]), sorted(e["name"] for e in ERRANDS))
        times = {t["name"]: t for t in r["times"]}
        self.assertLessEqual(times["post office"]["end"], "12:00")
        self.assertEqual(times["dentist"]["start"], "10:00")
        # earliest finish: groceries 09:00, dentist 10:00, post office 11:10, gym 11:35-12:35
        self.assertEqual(r["order"], ["groceries", "dentist", "post office", "gym"])
        self.assertEqual(r["times"][-1]["end"], "12:35")
        for a, b in zip(r["times"], r["times"][1:]):        # travel time between errands holds
            self.assertGreaterEqual(_m(b["start"]) - _m(a["end"]), 10)

    def test_no_order_fits(self):
        es = [{"name": "a", "minutes": 60, "start": "10:00"}, {"name": "b", "minutes": 60, "start": "10:30"}]
        r = json.loads(codeops.run("schedule", {"errands": es, "start": "09:00"}))
        self.assertEqual(r["error"], "no order fits")
        self.assertEqual(len(r["late"]), 1)

    def test_bad_errands_are_value_errors_and_zero_minutes_kept(self):
        for bad in (["junk"], [{"name": "a", "minutes": "lots"}], [{"name": "a", "minutes": -5}]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                codeops.run("schedule", {"errands": bad})
        r = json.loads(codeops.run("schedule", {"errands": [{"name": "drop key", "minutes": 0}]}))
        self.assertEqual(r["times"][0]["end"], "09:00")

    def test_too_many(self):
        with self.assertRaises(ValueError):
            codeops.run("schedule", {"errands": [{"name": str(i), "minutes": 5} for i in range(9)]})


def _m(hm):
    h, m = hm.split(":")
    return int(h) * 60 + int(m)


class Exec(unittest.TestCase):
    CODE = "```python\ndef add(a, b):\n    return a + b\n```"

    def test_pass_unittest(self):
        tests = ("import unittest\nfrom solution import add\n\nclass T(unittest.TestCase):\n"
                 "    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n")
        r = json.loads(codeops.run("exec_tests", {"code": self.CODE, "tests": tests}))
        self.assertTrue(r["pass"], r["out"])

    def test_pass_plain_asserts_and_functions(self):
        r = json.loads(codeops.run("exec_tests", {"code": self.CODE,
                                                  "tests": "assert add(1, 1) == 2\ndef test_x():\n    assert add(0, 0) == 0\n"}))
        self.assertTrue(r["pass"], r["out"])

    def test_fail(self):
        r = json.loads(codeops.run("exec_tests", {"code": self.CODE, "tests": "assert add(2, 2) == 5"}))
        self.assertFalse(r["pass"])
        self.assertIn("AssertionError", r["out"])
        self.assertLessEqual(len(r["out"]), 800)

    def test_no_tests_is_not_a_pass(self):
        for tests in ("", "# nothing here", "x = 1"):
            with self.subTest(tests=tests):
                self.assertFalse(json.loads(codeops.run("exec_tests", {"code": self.CODE, "tests": tests}))["pass"])

    def test_early_exit_is_not_a_pass(self):
        for code in ("import sys\nsys.exit(0)", "import os\nos._exit(0)"):
            with self.subTest(code=code):
                r = json.loads(codeops.run("exec_tests", {"code": code, "tests": "assert False"}))
                self.assertFalse(r["pass"], r["out"])

    def test_timeout(self):
        r = json.loads(codeops.run("exec_tests", {"code": "import time\ntime.sleep(30)", "tests": "pass",
                                                  "timeout_s": 1}))
        self.assertFalse(r["pass"])
        self.assertIn("timeout", r["out"])


class Extract(unittest.TestCase):
    def test_first_fence(self):
        t = "Here:\n```python\nx = 1\n```\nand\n```\ny = 2\n```"
        self.assertEqual(codeops.extract_code(t), "x = 1")
        self.assertEqual(codeops.run("extract_code", {"text": t}), "x = 1")

    def test_no_fence_and_cut_off(self):
        self.assertEqual(codeops.extract_code("  x = 1\n"), "x = 1")
        self.assertEqual(codeops.extract_code("```py\nx = 1\ny = 2"), "x = 1\ny = 2")


class Extras(unittest.TestCase):
    def test_sort_and_count(self):
        self.assertEqual(json.loads(codeops.run("sort", {"items": ["10", "9", "100"]})), ["9", "10", "100"])
        self.assertEqual(codeops.run("count", {"items": [1, 2, 3]}), "3")
        self.assertEqual(codeops.run("count", {"text": "a b a", "of": "a"}), "2")


if __name__ == "__main__":
    unittest.main()
