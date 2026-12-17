"""Smallest first, checked, then escalate."""
import tempfile
import unittest

import ladder
from ladder import Ladder


class FakeLearner:
    def __init__(self, counts=None):
        self.counts, self.seen = counts or {}, []

    def quality(self, kind, model, tokens=None):
        return self.counts.get((kind, model), (0, 0))

    knobs: dict = {}

    def knob(self, name, default):
        return self.knobs.get(name, default)

    def record_quality(self, kind, model, ok, weight=1.0, tokens=None):
        self.seen.append((kind, model, ok))


def rung(level, model, label, answer, verdict=None, retry=None, expect=5):
    return {"level": level, "model": model, "label": label, "expect_s": expect, "ask": (lambda q: answer() if callable(answer) else answer),
            "retry": (lambda q: retry) if retry else None, "retry_label": label + "b",
            "check": (lambda msgs, mt, fmt=None: verdict) if verdict else None, "check_label": "checker"}


PASS, FAIL = '{"pass": true, "why": ""}', '{"pass": false, "why": "wrong capital"}'
TOP = {"level": "helm", "model": "claude", "label": "Claude"}


class LadderTest(unittest.TestCase):
    def test_difficulty(self):
        for text, kind, want in (("thanks!", "", 0), ("Who wrote Dune?", "QUICK_ANSWER", 1), ("Why is the sky blue?", "QUICK_ANSWER", 2),
                                 ("Design a caching strategy for my API", "QUICK_ANSWER", 3), ("fix this", "CODE_OR_BUILD", 3)):
            self.assertEqual(ladder.difficulty(text, kind), want, text)

    def test_cheap_checks(self):
        self.assertIsNone(ladder.cheap_check("Who wrote Dune?", "Frank Herbert."))
        self.assertEqual(ladder.cheap_check("q", ""), "empty answer")
        self.assertIn("refused", ladder.cheap_check("q", "I can't help with that."))
        self.assertIn("offered", ladder.cheap_check("q", "Would you like me to look that up?"))
        self.assertIn("exact result", ladder.cheap_check("What is 4,812 times 379?", "About 1.8 million.", "Calculator: 4,812 times 379 = 1,823,748"))
        self.assertIsNone(ladder.cheap_check("What is 4,812 times 379?", "It's 1,823,748.", "Calculator: 4,812 times 379 = 1,823,748"))
        self.assertIn("not in the given text", ladder.cheap_check("Extract the years from this: built in 1999 and 2004.", "1987, 2011, 2020"))

    def test_judge_reads_loose_replies(self):
        self.assertEqual(ladder.judge(lambda m, t, f: 'Sure: {"pass": false, "why": "x"} done', "q", "a"), (False, "x"))
        self.assertEqual(ladder.judge(lambda m, t, f: "no idea", "q", "a")[0], None)
        self.assertEqual(ladder.judge(lambda m, t, f: 1 / 0, "q", "a")[0], None)

    def test_cold_start_goes_by_difficulty(self):
        ld = Ladder(FakeLearner())
        models = {"phone": "2b", "L1": "9b", "helm": "claude"}
        self.assertEqual([ld.start("QUICK_ANSWER", d, models) for d in (1, 2, 3)], [0, 1, 2])
        self.assertEqual(ld.start("QUICK_ANSWER", 3, {"phone": "2b", "L1": "9b"}), 1)

    def test_a_proven_small_model_starts_and_a_failed_one_is_skipped(self):
        ld = Ladder(FakeLearner({("QUICK_ANSWER", "2b"): (18, 2), ("BIG_THINKING", "2b"): (2, 10), ("BIG_THINKING", "9b"): (9, 1)}))
        models = {"phone": "2b", "L1": "9b", "helm": "claude"}
        self.assertEqual(ld.start("QUICK_ANSWER", 3, models), 0)       # earned it: 90% over 20 tries, whatever the difficulty
        self.assertEqual(ld.start("BIG_THINKING", 1, models), 1)       # the phone has a record and it is bad

    def test_pass_fail_retry_and_climb(self):
        lr = FakeLearner()
        r = Ladder(lr).climb("Capital of Australia?", "QUICK_ANSWER", 1, [rung("phone", "2b", "P5", "Canberra.", PASS), rung("L1", "9b", "L1", "x", PASS), TOP])
        self.assertEqual((r["text"], r["by"], r["checked_by"]), ("Canberra.", "P5", "checker"))
        self.assertEqual(lr.seen, [("QUICK_ANSWER", "2b", True)])
        lr = FakeLearner()
        r = Ladder(lr).climb("Capital of Australia?", "QUICK_ANSWER", 1,
                             [rung("phone", "2b", "P5", "Sydney.", FAIL, retry="Sydney."), rung("L1", "9b", "L1", "Canberra.", PASS), TOP])
        self.assertEqual((r["by"], [c["result"] for c in r["climbs"]]), ("L1", ["fail", "skipped", "pass"]))   # fail fast
        self.assertEqual(lr.seen, [("QUICK_ANSWER", "2b", False), ("QUICK_ANSWER", "9b", True)])
        lr = FakeLearner()
        lr.knobs = {"fail_fast": 0}
        r = Ladder(lr).climb("Capital of Australia?", "QUICK_ANSWER", 1,
                             [rung("phone", "2b", "P5", "Sydney.", FAIL, retry="Sydney."), rung("L1", "9b", "L1", "Canberra.", PASS), TOP])
        self.assertEqual((r["by"], [c["result"] for c in r["climbs"]]), ("L1", ["fail", "fail", "pass"]))
        self.assertEqual(lr.seen, [("QUICK_ANSWER", "2b", False), ("QUICK_ANSWER", "2b", False), ("QUICK_ANSWER", "9b", True)])
        self.assertIn("P5 fail (wrong capital), checked by checker", ladder.say(r["climbs"]))

    def test_a_device_error_still_gets_the_retry(self):
        def down(q):
            raise OSError("phone gone")
        r = Ladder(FakeLearner()).climb("Capital of Australia?", "QUICK_ANSWER", 1,
                                        [rung("phone", "2b", "P5", down, PASS, retry="Canberra."), rung("L1", "9b", "L1", "x", PASS), TOP])
        self.assertEqual([c["result"] for c in r["climbs"]], ["error", "pass"])
        r = Ladder(FakeLearner()).climb("q?", "QUICK_ANSWER", 1, [rung("phone", "2b", "P5", "", PASS), rung("L1", "9b", "L1", "I can't help with that.", PASS), TOP])
        self.assertEqual((r["text"], r["top"]), (None, 2))               # everything below failed: the caller runs the top

    def test_time_budget_goes_straight_to_the_top(self):
        clock = [0.0]

        def slow():
            clock[0] += 50
            return "Sydney."
        r = Ladder(FakeLearner(), now=lambda: clock[0]).climb("q?", "QUICK_ANSWER", 1,
                                                              [rung("phone", "2b", "P5", slow, FAIL), rung("L1", "9b", "L1", "Canberra.", PASS, expect=30), TOP], budget=60)
        self.assertEqual((r["text"], r["climbs"][-1]["result"]), (None, "skipped"))

    def test_checker_catches_seeded_wrong_answers(self):
        """The cheap checks alone, on plainly broken answers; the judged part is measured live (bench30 --seeded)."""
        bad = ["", "I'm not sure what you're asking.", "Would you like me to explain?", "As an AI I can't answer that."]
        good = ["Canberra.", "Light scatters more at short wavelengths, so the sky looks blue.", "It means the page was not found."]
        self.assertTrue(all(ladder.cheap_check("q", a) for a in bad))
        self.assertTrue(all(ladder.cheap_check("q", a) is None for a in good))



class CutOffTest(unittest.TestCase):
    def test_an_answer_cut_at_the_length_limit_fails_and_goes_up(self):
        def cut():
            raise ladder.CutOff("Paris is the capital of")
        lr = FakeLearner()
        r = Ladder(lr).climb("Capital of France?", "QUICK_ANSWER", 1, [rung("L1", "qwen-9b", "L1", cut, PASS), TOP], start=0, tokens=120)
        self.assertIsNone(r["text"])
        self.assertEqual(r["climbs"][0]["why"], "cut off at the length limit")
        self.assertEqual(lr.seen, [("QUICK_ANSWER", "qwen-9b", False)])

if __name__ == "__main__":
    unittest.main()
