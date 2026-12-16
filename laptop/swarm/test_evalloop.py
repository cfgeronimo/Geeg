"""The eval loop's laptop half: fixed checks, the judge, sorting, new tests, training data, the held-out proof."""
import json
import os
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

    def test_an_open_answer_is_decided_only_by_claudes_verdict_on_the_result_line(self):
        c = BY["tone-decline"]
        v = evalloop.judged(c, res("tone-decline", "You missed it, and that's okay."))
        self.assertEqual((v["verdict"], v["by"]), ("open", "checks"))             # no verdict: nobody is asked, it stays open
        v = evalloop.judged(c, res("tone-decline", "You missed it, and that's okay.", verdict={"pass": True, "why": "kind and honest"}))
        self.assertEqual((v["verdict"], v["by"]), ("pass", "claude"))
        v = evalloop.judged(c, res("tone-decline", "Deadlines matter. Plan better.", verdict={"pass": False, "why": "it lectures", "corrected": "You missed it. It happens."}))
        self.assertEqual((v["verdict"], v["cause"], v["corrected"]), ("fail", "tone", "You missed it. It happens."))
        v = evalloop.judged(c, res("tone-decline", "Fine.", verdict={"pass": "unknown"}))
        self.assertEqual(v["verdict"], "open")                                     # "unknown" decides nothing
        v = evalloop.judged(BY["mem-locker"], res("mem-locker", "no idea", verdict={"pass": True, "why": "close enough"}))
        self.assertEqual((v["verdict"], v["by"]), ("fail", "checks"))             # a verdict never overrides a code check
        self.assertFalse(hasattr(evalloop, "http_judge"))                          # the local model judges nothing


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
        self.assertEqual(set(reg), {"mem-locker"})                        # the case itself; variants are Claude's to write
        self.assertEqual(s["new_tests"], 1)
        n = self.loop.add_variants([{"id": "mem-locker~v1", "area": "memory", "prompt": "Remind me, which locker is mine at the gym?", "expect": {"all": ["214"]}},
                                    {"id": "leak", "area": "memory", "prompt": "Which level do I park on?", "expect": {"all": ["3"]}},
                                    {"id": "mem-locker", "area": "memory", "prompt": "again", "expect": {}}])
        self.assertEqual(n, 1)                                            # the held-out question and the duplicate are refused
        s2 = self.loop.run(CASES, results, "r2")                          # the same failure again adds nothing twice
        self.assertEqual((s2["new_tests"], s2["regression_total"], s2["training"]["new"]), (0, 2, 0))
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

    def test_training_takes_code_passes_claude_passes_and_claudes_corrections_only(self):
        results = [res("tone-decline", "You missed it, and that's okay.", verdict={"pass": True, "why": "kind"}),
                   res("res-compare", "- SQLite ... PostgreSQL ...", verdict={"pass": False, "why": "two bullets", "corrected": "- SQLite: one file.\n- PostgreSQL: a server.\n- For one user, SQLite."}),
                   res("chat-hi", "Hey boss."), res("code-slug", "def slugify(s): return re.sub('x', '-', s)")]
        s = self.loop.run(CASES, results, "r1")
        ex = {e["case"]: e for e in self.loop.training()}
        self.assertEqual(set(ex), {"tone-decline", "res-compare", "chat-hi", "code-slug"})
        self.assertEqual(ex["res-compare"]["source"], "eval-corrected")
        self.assertIn("For one user", ex["res-compare"]["messages"][1]["content"])
        open_only = Loop(Path(tempfile.mkdtemp())).run(CASES, [res("tone-decline", "You missed it, and that's okay.")], "r1")
        self.assertEqual((open_only["open"], open_only["training"]["new"]), (1, 0))      # an undecided answer teaches nothing


class TouchedTest(unittest.TestCase):
    def test_only_the_tests_a_change_touches(self):
        t = evalloop.touched(["precompute.py"])
        self.assertIn("test_precompute.py", t)
        self.assertIn("test_laptop_app.py", t)                            # laptop_app imports precompute
        self.assertNotIn("test_media.py", t)
        self.assertEqual(evalloop.touched(["test_heavy.py"]), ["test_heavy.py"])
        self.assertEqual(len(evalloop.touched(["desktop.html"])), len(list(Path(evalloop.HERE).glob("test_*.py"))))
        self.assertIn("test_evalloop.py", evalloop.touched(["screen.py"]))


class SharedStoreTest(unittest.TestCase):
    """The one results store: evalbrain.py's layout, read as it is."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store, self.root = Path(self.tmp.name) / "evalloop", Path(self.tmp.name) / "out"
        self.addCleanup(self.tmp.cleanup)          # runs after the loops' own close (cleanups run last in, first out)
        (self.store / "bank").mkdir(parents=True)
        (self.store / "runs" / "r1").mkdir(parents=True)
        cases = [
            {"id": "t1", "area": "tasks", "set": "dev", "say": "what is the garage code", "expect": {"all": ["4421"]}, "must": True},
            {"id": "c1", "area": "chat", "set": "dev", "say": "hi there", "rubric": "natural"},
            {"id": "c2", "area": "chat", "set": "dev", "say": "tell me a joke", "rubric": "natural", "ideal": "A short joke."},
            {"id": "h1", "area": "chat", "set": "heldout", "say": "how deep are the test shelves", "expect": {"all": ["40"]}},
            {"id": "x1", "area": "coding", "set": "regression", "say": "reverse a list", "expect": {"any": ["[::-1]"]}},
        ]
        (self.store / "bank" / "all.jsonl").write_text("# made up\n" + "".join(json.dumps(c) + "\n" for c in cases))
        (self.store / "bank" / "rubrics.json").write_text(json.dumps({"natural": {"v": 2, "text": "sounds natural"}}))
        res = [
            {"case": "t1", "trial": 0, "phone": "P1", "ms": 900, "answer": "4421", "fixed": "pass"},
            {"case": "t1", "trial": 1, "phone": "P1", "ms": 900, "answer": "4421", "fixed": "pass"},
            {"case": "t1", "trial": 2, "phone": "P1", "ms": 900, "answer": "no idea", "fixed": "fail", "cause": "wrong answer"},
            {"case": "c1", "trial": 0, "phone": "P2", "ms": 500, "answer": "Hey.", "fixed": "open"},
            {"case": "c2", "trial": 0, "phone": "P2", "ms": 500, "answer": "As an assistant I cannot joke.", "fixed": "open"},
            {"case": "h1", "trial": 0, "phone": "P3", "ms": 700, "answer": "40 cm", "fixed": "pass"},
            {"case": "x1", "trial": 0, "phone": "P3", "ms": 0, "answer": "", "fixed": "fail", "cause": "no answer", "error": "timeout"},
            {"case": "x1", "trial": 1, "phone": "P4", "ms": 800, "answer": "xs[::-1]", "fixed": "pass"},
        ]
        (self.store / "runs" / "r1" / "results.jsonl").write_text("".join(json.dumps(r) + "\n" for r in res))
        k = evalloop.store_key("c2", "natural", 2, "As an assistant I cannot joke.")
        (self.store / "verdicts.jsonl").write_text(json.dumps({"key": k, "pass": False, "why": "stiff refusal", "cause": "tone",
                                                               "corrected": "Why did the test cross the road? To pass."}) + "\n")

    def run_it(self):
        cases, results = evalloop.from_store(self.store, "r1")
        loop = evalloop.Loop(self.root, now=lambda: 1_800_000_000)
        self.addCleanup(loop.close)
        return loop, loop.run(cases, results, run_id="r1", shared=True)

    def test_the_key_is_the_one_the_brain_side_documents(self):
        import hashlib
        want = hashlib.sha256("c1\nnatural\nv2\nhey there".encode()).hexdigest()[:20]
        self.assertEqual(evalloop.store_key("c1", "natural", 2, "  Hey   THERE "), want)

    def test_verdicts_come_from_the_store_and_must_cases_fail_on_one_bad_trial(self):
        loop, s = self.run_it()
        self.assertEqual(s["areas"]["tasks"], {"pass": 0, "fail": 1, "open": 0, "rate": 0.0})      # 2 of 3 is a fail for "must"
        self.assertEqual(s["areas"]["chat"]["open"], 1)                                             # c1: no verdict yet
        self.assertEqual(s["areas"]["chat"]["fail"], 1)                                             # c2: Claude's cached verdict
        self.assertEqual(s["areas"]["coding"]["pass"], 1)                                           # the dropped phone was a flaky trial
        self.assertEqual(s["flaky_reruns_dropped"], 1)
        self.assertEqual(dict(s["top_causes"]), {"wrong answer": 1, "tone": 1})
        self.assertEqual(s["new_tests"], 0)
        self.assertFalse((self.root / "regression.jsonl").exists())                                 # the bank is the regression set
        self.assertEqual(s["regression_total"], 1)

    def test_training_takes_the_correction_and_never_a_held_out_case(self):
        loop, s = self.run_it()
        tr = {e["case"]: e for e in loop.training()}
        self.assertEqual(tr["c2"]["messages"][1]["content"], "Why did the test cross the road? To pass.")
        self.assertEqual(tr["c2"]["source"], "eval-corrected")
        self.assertIn("x1", tr)
        self.assertNotIn("h1", tr)
        self.assertEqual(s["heldout"], 1)
        self.assertEqual(s["heldout_leaks"], [])

    def test_nothing_is_written_into_the_store_and_a_second_read_replaces_the_run(self):
        before = sorted(str(p.relative_to(self.store)) for p in self.store.rglob("*"))
        loop, _ = self.run_it()
        loop.run(*evalloop.from_store(self.store, "r1"), run_id="r1", shared=True)
        self.assertEqual(sorted(str(p.relative_to(self.store)) for p in self.store.rglob("*")), before)
        self.assertEqual(loop.db.execute("SELECT COUNT(*) FROM result WHERE run = 'r1'").fetchone()[0], 8)

    def test_the_command_line_reads_the_store(self):
        self.assertEqual(evalloop.main(["run", "--store", str(self.store), "--run", "r1", "--root", str(self.root)]), 0)
        self.assertTrue((self.root / "reports" / "r1.md").exists())


if __name__ == "__main__":
    unittest.main()
