"""research_trial.py with a fake webgate and a fake phone: arms, grading, the trafilatura switch, the summary."""
from __future__ import annotations

import types
import unittest

import research_trial as rt


class FakeGate:
    def __init__(self, wg):
        self.wg, self.leased = wg, []

    def lease(self, job):
        self.leased.append(job)
        return {"ok": True}

    def evidence(self, phone, job, q):
        text = self.wg.extract("<html>raw page</html>", "cleaned page text with boilerplate " * 20)
        return {"text": text, "chars": len(text), "sources": [{"n": 1}], "shape": "Answer, then [n]."}


def fake_wg():
    wg = types.SimpleNamespace()
    wg.extract = lambda body, cleaned: "trafilatura main text: the code is 429."   # the installed path
    return wg


class Trial(unittest.TestCase):
    def setUp(self):
        self.wg = fake_wg()
        self.gate = FakeGate(self.wg)
        self.sent = []

    def ask(self, url, token, msgs):
        self.sent.append(msgs)
        user = msgs[-1]["content"]
        ans = "429 [1]" if "429" in user else "I am not sure."
        return {"answer": ans, "prompt_n": len(user) // 4, "prompt_s": 1.0, "gen_s": 0.5, "gen_n": 5}

    def test_arms_and_grading(self):
        rows = rt.run("u", "t", self.gate, self.wg, [rt.CASES[0]], ["none", "plain", "trafilatura"], ask=self.ask,
                      log=lambda *a: None)
        by = {r["arm"]: r for r in rows}
        self.assertFalse(by["none"]["right"])
        self.assertFalse(by["plain"]["right"])          # plain got the cleaned page, which lacks the answer
        self.assertTrue(by["trafilatura"]["right"] and by["trafilatura"]["cited"])
        self.assertLess(by["trafilatura"]["prompt_n"], by["plain"]["prompt_n"])
        self.assertEqual(self.wg.extract("", "x"), "trafilatura main text: the code is 429.")   # restored
        self.assertEqual(self.sent[0][-1]["content"], rt.CASES[0]["q"])                     # no evidence for none
        self.assertTrue(all(j["phone"] == "*" and j["lane"] == "practice" for j in self.gate.leased))

    def test_missing_trafilatura_skips_the_arm(self):
        rows = rt.run("u", "t", self.gate, self.wg, [rt.CASES[0]], ["trafilatura"], ask=self.ask,
                      has_trafilatura=False, log=lambda *a: None)
        self.assertEqual(rows[0]["skipped"], "trafilatura not installed")
        self.assertEqual(self.sent, [])

    def test_web_failure_is_a_row(self):
        def broken(phone, job, q):
            raise OSError("no network")
        self.gate.evidence = broken
        rows = rt.run("u", "t", self.gate, self.wg, [rt.CASES[0]], ["plain"], ask=self.ask, log=lambda *a: None)
        self.assertIn("web failed", rows[0]["note"])
        self.assertEqual(rows[0]["evidence_chars"], 0)

    def test_hold_wraps_each_question(self):
        held = []

        class Hold:
            def __init__(self, what):
                self.what = what

            def __enter__(self):
                held.append(self.what)

            def __exit__(self, *a):
                return False

        rt.run("u", "t", self.gate, self.wg, rt.CASES[:2], ["none"], ask=self.ask, log=lambda *a: None, hold=Hold)
        self.assertEqual(len(held), 2)

    def test_grade_whole_words_and_summary(self):
        self.assertTrue(rt.grade("It is Fe, iron.", ["iron"]))
        self.assertFalse(rt.grade("port 54321", ["5432"]))
        rows = [{"arm": "plain", "right": True, "cited": True, "not_in_sources": False, "prompt_n": 800,
                 "evidence_chars": 3000, "web_s": 4.0, "prompt_s": 30.0, "gen_s": 3.0},
                {"arm": "trafilatura", "right": True, "cited": True, "not_in_sources": False, "prompt_n": 500,
                 "evidence_chars": 1800, "web_s": 4.2, "prompt_s": 18.0, "gen_s": 3.0}]
        s = {x["arm"]: x for x in rt.summary(rows)}
        self.assertEqual((s["plain"]["tokens_read_mean"], s["trafilatura"]["seconds_mean"]), (800, 25.2))


if __name__ == "__main__":
    unittest.main()
