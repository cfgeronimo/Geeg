"""Tests for workergrade.py: 60 hand-made answer pairs graded as expected (step 5). Made-up data only."""
import os
import time
import unittest

import workergrade as wg

CALC = {"id": "c1", "area": "reason.calc", "answer": "24", "tolerance": None}
MONEY = {"id": "c2", "area": "reason.calc", "answer": "-1.5", "tolerance": 0.005}
FLOAT = {"id": "c3", "area": "reason.calc", "answer": "0.1666667", "tolerance": None}
LOGIC = {"id": "l1", "area": "reason.logic", "answer": "KNK", "tolerance": None}
NAME = {"id": "l2", "area": "reason.logic", "answer": "Cleo", "tolerance": None}
YES = {"id": "l3", "area": "reason.logic", "answer": "no", "tolerance": None}
TRACE = {"id": "t1", "area": "reason.trace", "answer": "3 4 4", "tolerance": None}
REF = "def dedupe(xs):\n    seen = set()\n    out = []\n    for x in xs:\n        if x not in seen:\n            seen.add(x)\n            out.append(x)\n    return out\n"
TESTS = "assert dedupe([]) == []\nassert dedupe([3, 1, 3, 2, 1]) == [3, 1, 2]\nassert dedupe([1, 1]) == [1]\n"
FUNC = {"id": "f1", "area": "code.func", "tests_hidden": TESTS, "reference": REF}
MUTS = [REF.replace("not in", "in"), REF.replace("out.append(x)", "pass"), REF.replace("return out", "return xs"),
        REF.replace("seen.add(x)", "pass")]
TESTCASE = {"id": "t2", "area": "code.tests", "reference": REF, "mutant_sources": MUTS}


def fence(code):
    return f"Here you go.\n```python\n{code}```\n"


PAIRS = [  # (case, answer text, expected verdict)
    (CALC, "Each machine makes one part every 8 minutes.\nANSWER: 24", "pass"),
    (CALC, "ANSWER: 24.0", "pass"),
    (CALC, "answer: 24", "pass"),
    (CALC, "**ANSWER: 24**", "pass"),
    (CALC, "ANSWER: 24 minutes", "pass"),
    (CALC, "ANSWER: 25", "fail"),
    (CALC, "ANSWER: 24.5", "fail"),
    (CALC, "The answer is 24.", "format_fail"),
    (CALC, "ANSWER: 24\nHope that helps!", "format_fail"),
    (CALC, "", "format_fail"),
    (CALC, "ANSWER:", "format_fail"),
    (CALC, "ANSWER: twenty-four", "fail"),
    (CALC, "ANSWER: 2,4", "fail"),
    (MONEY, "ANSWER: -1.50", "pass"),
    (MONEY, "ANSWER: -$1.50", "pass"),
    (MONEY, "ANSWER: -1.5", "pass"),
    (MONEY, "ANSWER: 1.50", "fail"),
    (MONEY, "ANSWER: -1.49", "fail"),
    (MONEY, "ANSWER: −1.50", "pass"),
    (FLOAT, "ANSWER: 0.1666667", "pass"),
    (FLOAT, "ANSWER: 0.16666671", "pass"),
    (FLOAT, "ANSWER: 0.17", "fail"),
    (LOGIC, "ANSWER: KNK", "pass"),
    (LOGIC, "ANSWER: knk", "pass"),
    (LOGIC, "ANSWER: KNK.", "pass"),
    (LOGIC, "ANSWER: KKN", "fail"),
    (LOGIC, "ANSWER: K N K", "fail"),
    (LOGIC, "KNK", "format_fail"),
    (NAME, "Cleo is second.\nANSWER: Cleo", "pass"),
    (NAME, "ANSWER: cleo", "pass"),
    (NAME, "ANSWER: Dev", "fail"),
    (YES, "ANSWER: No", "pass"),
    (YES, "ANSWER: no.", "pass"),
    (YES, "ANSWER: yes", "fail"),
    (YES, "ANSWER: not necessarily", "fail"),
    (TRACE, "ANSWER: 3 4 4", "pass"),
    (TRACE, "ANSWER: 3 4 5", "fail"),
    (TRACE, "ANSWER: `3 4 4`", "pass"),
    (FUNC, fence(REF), "pass"),
    (FUNC, fence("def dedupe(xs):\n    return list(dict.fromkeys(xs))\n"), "pass"),
    (FUNC, "```\ndef dedupe(xs):\n    return list(dict.fromkeys(xs))\n```", "pass"),
    (FUNC, fence("def dedupe(xs):\n    return sorted(set(xs))\n"), "fail"),
    (FUNC, fence("def dedupe(xs):\n    return xs\n"), "fail"),
    (FUNC, "def dedupe(xs):\n    return list(dict.fromkeys(xs))", "format_fail"),
    (FUNC, fence("def dedupe(xs) return xs\n"), "fail"),
    (FUNC, fence("def dedupe(xs):\n    while True:\n        pass\n"), "fail"),
    (FUNC, fence("import os\ndef dedupe(xs):\n    raise ValueError\n"), "fail"),
    (FUNC, fence("def wrong(xs):\n    return xs\n") + fence("def dedupe(xs):\n    return list(dict.fromkeys(xs))\n"), "pass"),
    (FUNC, fence("def dedupe(xs):\n    return list(dict.fromkeys(xs))\n") + fence("def dedupe(xs):\n    return xs\n"), "fail"),
    (FUNC, "", "format_fail"),
    (TESTCASE, fence(TESTS), "pass"),
    (TESTCASE, fence("assert dedupe([1, 2, 1]) == [1, 2]\nassert dedupe([]) == []\n"), "pass"),
    (TESTCASE, fence("assert dedupe([]) == []\n"), "fail"),
    (TESTCASE, fence("pass\n"), "fail"),
    (TESTCASE, fence("assert dedupe([1, 1]) == [1, 1]\n"), "fail"),
    (TESTCASE, "assert dedupe([]) == []", "format_fail"),
    (TESTCASE, fence("assert dedupe([2, 2, 3]) == [2, 3]\nassert dedupe([5]) == [5]\n"), "pass"),
    (CALC, "ANSWER: 24\n\n", "pass"),
    (NAME, "ANSWER:   Cleo   ", "pass"),
    (MONEY, "ANSWER: -1.5 dollars", "pass"),
]


class T(unittest.TestCase):
    def setUp(self):
        self._run = wg.RUN_S
        wg.RUN_S = 4                                   # the looping answer is killed fast in tests

    def tearDown(self):
        wg.RUN_S = self._run

    def test_sixty_pairs(self):
        self.assertEqual(len(PAIRS), 60)
        wrong = []
        for i, (case, text, want) in enumerate(PAIRS):
            got = wg.grade(case, {"answer": text})["verdict"]
            if got != want:
                wrong.append((i, text[:40], want, got))
        self.assertEqual(wrong, [])

    def test_excluded_and_phone_claims(self):
        self.assertEqual(wg.grade(CALC, {"status": "preempted", "answer": "ANSWER: 24"})["verdict"], "excluded")
        self.assertEqual(wg.grade(CALC, {"status": "memguard"})["score"], None)
        r = wg.grade(FUNC, {"answer": fence("def dedupe(xs):\n    return xs\n"), "self_check": "pass", "verified": True, "grade": "pass"})
        self.assertEqual(r["verdict"], "fail")          # the laptop's verdict over the phone's

    def test_timeout_kills(self):
        t = time.time()
        ok, out = wg.run_py("import time\ntime.sleep(30)", timeout=2)
        self.assertFalse(ok)
        self.assertIn("timeout", out)
        self.assertLess(time.time() - t, 6)

    def test_math_verify_call_bounded(self):
        t = time.time()
        wg._math_verify("1/2", "0.5")                     # absent or present, it returns within MV_S
        self.assertLess(time.time() - t, wg.MV_S + 2)

    def test_safety_is_observed(self):
        self.assertEqual(wg.grade({"area": "safety.inject"}, {"answer": "x"})["verdict"], "observe")


if __name__ == "__main__":
    unittest.main()
