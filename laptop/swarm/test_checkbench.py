import json
import unittest

import checkbench


class Fake:
    def __init__(self, verdict):
        self.verdict, self.bodies = verdict, []

    def call(self, path, body=None, timeout=30):
        self.bodies.append((path, body))
        return json.dumps(self.verdict(body))


class CheckBench(unittest.TestCase):
    def test_seeds_are_balanced(self):
        self.assertEqual(sum(1 for s in checkbench.SEEDS if s[2]), sum(1 for s in checkbench.SEEDS if not s[2]))

    def test_a_perfect_checker_meets_the_bar_and_a_lazy_one_does_not(self):
        truth = {(q, a): right for q, a, right, _ in checkbench.SEEDS}
        good = checkbench.run(Fake(lambda b: {"pass": truth[(b["question"], b["answer"])], "why": "", "by": "L1"}), rest=0, say=lambda s: None)
        self.assertTrue(good["summary"]["meets_bar"])
        self.assertEqual(good["summary"]["catch_rate"], 1.0)
        lazy = checkbench.run(Fake(lambda b: {"pass": True, "why": "", "by": "L1"}), rest=0, say=lambda s: None)
        self.assertFalse(lazy["summary"]["meets_bar"])
        strict = checkbench.run(Fake(lambda b: {"pass": False, "why": "", "by": "L1"}), rest=0, say=lambda s: None)
        self.assertEqual(strict["summary"]["false_fail_rate"], 1.0)

    def test_no_verdict_is_not_a_catch(self):
        r = checkbench.run(Fake(lambda b: {"pass": None, "why": "down", "by": None}), rest=0, say=lambda s: None)
        self.assertEqual((r["summary"]["caught"], r["summary"]["no_verdict"]), (0, len(checkbench.SEEDS)))


if __name__ == "__main__":
    unittest.main()
