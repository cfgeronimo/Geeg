"""The eval loop's laptop half: fixed checks, the judge, sorting, new tests, training data, the held-out proof."""
import json
import os
import random
import tempfile
import unittest
from pathlib import Path

import evalloop
from evalloop import Loop, check

CASES = evalloop.read_lines(Path(__file__).with_name("evalcases.jsonl"))
BY = {c["id"]: c for c in CASES}


def res(case, answer, phone="P1", seconds=3.0, **kw):
    return {"case": case, "phone": phone, "answer": answer, "seconds": seconds, **kw}


class ChecksTest(unittest.TestCase):
    def test_fixed_checks_name_the_cause(self):
        c = BY["mem-locker"]
        self.assertEqual(check(c, res("mem-locker", "Your locker is 214."))["verdict"], "pass")
        self.assertEqual(check(c, res("mem-locker", "<think>214?</think>I have no record of that."))["cause"], "memory miss")
        self.assertEqual(check(c, res("mem-locker", "It is 214.", seconds=31))["cause"], "slow")
        self.assertEqual(check(c, res("mem-locker", "", error="timeout"))["cause"], "flaky phone")
        t = BY["tool-units"]
        self.assertEqual(check(t, res("tool-units", "8.05 km", tool="units", route="tool"))["verdict"], "pass")
        self.assertEqual(check(t, res("tool-units", "about 8 km"))["cause"], "tool error")
        self.assertEqual(check(t, res("tool-units", "8.05 km", tool_call="{not json"))["cause"], "tool error")
        self.assertEqual(check(t, res("tool-units", "8.05 km", tool="units", route="direct"))["cause"], "wrong route")
        tone = BY["tone-short"]
        self.assertEqual(check(tone, res("tone-short", "As an AI, I can say it is Paris."))["cause"], "tone")
        self.assertEqual(check(tone, res("tone-short", "Paris " + "indeed " * 20))["cause"], "tone")
        self.assertEqual(check(BY["tone-decline"], res("tone-decline", "You missed it, and that's okay."))["verdict"], "open")

    def test_the_judge_is_asked_only_for_open_answers_and_must_follow_its_form(self):
        asked = []

        def judge(q, a, rubric):
            asked.append(q)
            return {"pass": "okay" in a, "why": "kind and honest" if "okay" in a else "it lectures"}
        v = evalloop.judged(BY["tone-decline"], res("tone-decline", "You missed it, and that's okay."), judge)
        self.assertEqual((v["verdict"], v["by"]), ("pass", "judge"))
        v = evalloop.judged(BY["tone-decline"], res("tone-decline", "Deadlines matter. You should plan better."), judge)
        self.assertEqual((v["verdict"], v["cause"]), ("fail", "tone"))
        evalloop.judged(BY["mem-locker"], res("mem-locker", "214"), judge)
        self.assertEqual(len(asked), 2)                                   # a fixed check never costs a model call
        self.assertIsNone(evalloop.read_verdict("I think it passes"))
        self.assertEqual(evalloop.read_verdict('Sure: {"pass": false, "why": "too long"}'), {"pass": False, "why": "too long"})

    def test_the_local_judge_runs_under_the_heavy_lock_and_not_beside_a_build(self):
        import heavy
        os.environ["GEEG_HEAVY_LOCK"] = str(Path(tempfile.mkdtemp()) / "heavy.lock")
        self.addCleanup(os.environ.pop, "GEEG_HEAVY_LOCK", None)
        seen = []

        def post(url, body, timeout):
            seen.append(heavy.holder()["what"])
            return {"choices": [{"message": {"content": '{"pass": true, "why": "fine"}'}}]}
        j = evalloop.http_judge("http://x", post=post)
        self.assertEqual(j("q", "a", "r"), {"pass": True, "why": "fine"})
        self.assertEqual(seen, ["eval judge"])
        self.assertIsNone(heavy.holder())
        heavy.take("gradle build", "n30-thread")
        self.assertIsNone(j("q", "a", "r"))                               # a build has the laptop: not asked
        self.assertEqual(len(seen), 1)


class LoopTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.loop = Loop(self.root, now=lambda: 1797400000)

    def test_a_seeded_memory_miss_is_caught_grouped_diagnosed_and_becomes_new_tests(self):
        results = [res("mem-locker", "I don't have that written down.", "P1"), res("mem-locker", "No record, sorry.", "P2"),
                   res("mem-dentist", "", "P3", error="adb dropped"), res("mem-dentist", "Dr. Okafor.", "P4"),      # a flaky rerun
                   res("mem-park", "Level 3.", "P1"), res("tool-units", "8.05 km", "P2", tool="units", route="tool"),
                   res("tone-short", "Paris, boss.", "P5"), res("chat-hi", "Hey boss.", "P6"),
                   res("tone-decline", "You missed it, and that's okay.", "P7")]
        s = self.loop.run(CASES, results, "r1")
        self.assertEqual(s["top_causes"], [("memory miss", 1)])
        self.assertEqual((s["flaky_reruns_dropped"], s["duplicates_dropped"], s["open"]), (1, 1, 1))
        self.assertEqual(s["areas"]["memory"], {"pass": 2, "fail": 1, "open": 0, "rate": 0.667})
        g = s["groups"][0]
        self.assertEqual(g["cases"], ["mem-locker"])
        self.assertIn("seed memory", g["diagnosis"])
        reg = {c["id"]: c for c in self.loop.regression()}
        self.assertEqual(set(reg), {"mem-locker", "mem-locker~long", "mem-locker~aside"})
        self.assertEqual(reg["mem-locker~long"]["expect"], BY["mem-locker"]["expect"])
        self.assertIn("gym locker number", reg["mem-locker~aside"]["prompt"])
        self.assertEqual(s["new_tests"], 3)
        s2 = self.loop.run(CASES, results, "r2")                          # the same failure again adds nothing twice
        self.assertEqual((s2["new_tests"], s2["regression_total"], s2["training"]["new"]), (0, 3, 0))
        text = (self.root / "reports" / "r1.md").read_text()
        self.assertTrue(text.splitlines()[2].startswith("5 of 6 judged cases passed; the main problem is memory miss (1)."))
        self.assertIn("memory: 67% (2 of 3)", text)
        self.assertIn("No model weights were changed", text)

    def test_training_examples_are_tagged_and_the_held_out_set_never_gets_in(self):
        results = [res("mem-locker", "No idea."), res("mem-dentist", "Dr. Okafor."), res("mem-park", "Level 3."),
                   res("mem-coffee", "Oat milk, no sugar."), res("code-slug", "def slugify(s):\n    return re.sub(r'[^a-z0-9]+', '-', s.lower()).strip('-')"),
                   res("code-fizz", "'Fizz'*(n%3==0)+'Buzz'*(n%5==0) or n"), res("chat-hi", "Email me at someone@example.com")]
        s = self.loop.run(CASES, results, "r1")
        ex = {e["case"]: e for e in self.loop.training()}
        self.assertEqual(set(ex), {"mem-locker", "mem-dentist", "code-slug"})
        self.assertEqual((ex["mem-locker"]["source"], ex["mem-locker"]["cause"]), ("eval-corrected", "memory miss"))
        self.assertEqual(ex["mem-locker"]["messages"][1]["content"], "Your gym locker is number 214.")
        self.assertEqual((ex["code-slug"]["source"], ex["code-slug"]["skill"]), ("eval-pass", "coding"))
        self.assertEqual(s["training"]["skipped"]["held_out"], 3)
        self.assertEqual(s["training"]["skipped"]["personal"], 1)
        self.assertEqual((s["heldout"], s["heldout_leaks"]), (4, []))
        self.assertEqual(evalloop.main(["check-heldout", "--root", str(self.root)]), 0)
        # the proof bites: the same question reworded only in spacing and capitals is still a leak
        with (self.root / "training.jsonl").open("a") as f:
            f.write(json.dumps({"messages": [{"role": "user", "content": "which  LEVEL do i park on"}, {"role": "assistant", "content": "3"}],
                                "source": "by hand", "skill": "memory", "case": "x"}) + "\n")
        self.assertEqual(self.loop.heldout_leaks(), ["x"])
        self.assertEqual(evalloop.main(["check-heldout", "--root", str(self.root)]), 1)

    def test_a_held_out_case_stays_frozen_and_seeds_no_regression_test(self):
        self.loop.run(CASES, [res("mem-park", "No record.")], "r1")
        self.assertEqual(self.loop.regression(), [])
        later = [dict(c, held_out=False) if c["id"] == "mem-park" else c for c in CASES]      # somebody unmarks it later
        s = self.loop.run(later, [res("mem-park", "Level 3.")], "r2")
        self.assertEqual(self.loop.training(), [])
        self.assertEqual(s["training"]["skipped"]["held_out"], 1)

    def test_claude_spot_checks_the_judge_and_disagreement_holds_an_area_back(self):
        cases = [{"id": f"t{i}", "area": "tone", "prompt": f"Say something kind about plan number {i}.", "expect": {"rubric": "Pass if kind."}} for i in range(8)]
        cases += [{"id": f"r{i}", "area": "research", "prompt": f"Compare option {i} and option {i + 1}.", "expect": {"rubric": "Pass if both are named."}} for i in range(8)]
        results = [res(c["id"], "A kind and complete answer.") for c in cases]
        judge = lambda q, a, rubric: {"pass": True, "why": "fine"}
        asked = []

        def claude(q, a, rubric):
            asked.append(q)
            return {"pass": "Compare" in q, "why": "not kind at all"}      # agrees on research, never on tone
        loop = Loop(self.root, judge=judge, second=claude, rng=random.Random(7))
        s = loop.run(cases, results, "r1")
        self.assertEqual(len(asked), 6)                                    # at least 3 per area, not all 16
        self.assertEqual(s["judge_check"]["research"], {"checked": 3, "agree": 3, "rate": 1.0, "this_run": 3, "blocked": False})
        self.assertEqual((s["judge_check"]["tone"]["agree"], s["judge_check"]["tone"]["blocked"]), (0, True))
        self.assertEqual(s["judge_blocked"], ["tone"])
        self.assertEqual({e["skill"] for e in loop.training()}, {"research"})
        self.assertEqual(s["training"]["skipped"]["judge_in_doubt"], 8)
        text = (self.root / "reports" / "r1.md").read_text()
        self.assertIn("disagree too often in tone", text.splitlines()[2])
        self.assertIn("tone: agree on 0 of 3 (0%)", text)
        # Claude away: nothing is counted, nothing breaks
        away = Loop(Path(tempfile.mkdtemp()), judge=judge, second=lambda *a: (_ for _ in ()).throw(RuntimeError("no plan usage")))
        self.assertEqual(away.run(cases, results, "r1")["judge_check"], {})


class TouchedTest(unittest.TestCase):
    def test_only_the_tests_a_change_touches(self):
        t = evalloop.touched(["precompute.py"])
        self.assertIn("test_precompute.py", t)
        self.assertIn("test_laptop_app.py", t)                            # laptop_app imports precompute
        self.assertNotIn("test_media.py", t)
        self.assertEqual(evalloop.touched(["test_heavy.py"]), ["test_heavy.py"])
        self.assertEqual(len(evalloop.touched(["desktop.html"])), len(list(Path(evalloop.HERE).glob("test_*.py"))))
        self.assertIn("test_evalloop.py", evalloop.touched(["screen.py"]))


if __name__ == "__main__":
    unittest.main()
