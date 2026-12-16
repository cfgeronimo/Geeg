"""Tests for split/splitarms.py: the four-arm loop, grading, pacing, summary math and promotion (offline)."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from split import adapters, splitarms


def row(arm, ok, *, area="coding", level=4, case="c1", sim=False, seconds=10.0, tokens=None, helm=None):
    return {"run": "r", "case": case, "area": area, "level": level, "arm": arm, "pass": ok,
            "grade": "expect" if ok is not None else "open", "answer": "", "seconds": seconds,
            "tokens": tokens or {}, "helm_tokens": helm or {"in": 0, "out": 0}, "simulated": sim, "tags": [],
            "route": "SPLIT", "score": None, "unsure": False, "fallback": False}


def batch(run, a, b, c, d, area="coding"):
    mk = lambda x: {"n": 10, "passes": int(x / 10), "rate": x}                  # noqa: E731
    return {"run": run, "real": {area: {"A": mk(a), "B": mk(b), "C": mk(c), "D": mk(d)}}}


class Cases(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.bank = Path(self.tmp.name)
        lines = ["# a comment line",
                 json.dumps({"id": "x1", "area": "coding", "level": 4, "say": "Write f", "tests": "assert f() == 1"}),
                 json.dumps({"id": "x2", "area": "coding", "level": 2, "say": "easy"}),
                 json.dumps({"id": "x3", "area": "tasks", "level": 5, "say": "hard", "expect": {"any": ["yes"]}}),
                 json.dumps({"id": "x4", "area": "tasks", "level": 5, "turns": ["a", "b"]}),
                 "not json"]
        (self.bank / "a.jsonl").write_text("\n".join(lines))

    def tearDown(self):
        self.tmp.cleanup()

    def test_load_filters(self):
        self.assertEqual([c["id"] for c in splitarms.load_cases(self.bank)], ["x1", "x3"])
        self.assertEqual([c["id"] for c in splitarms.load_cases(self.bank, levels=(2,))], ["x2"])
        self.assertEqual([c["id"] for c in splitarms.load_cases(self.bank, areas=["tasks"])], ["x3"])
        self.assertEqual([c["id"] for c in splitarms.load_cases(self.bank, ids=["x1"])], ["x1"])
        self.assertEqual(len(splitarms.load_cases(self.bank, limit=1)), 1)

    def test_real_bank_loads(self):
        cases = splitarms.load_cases()
        self.assertTrue(cases)
        self.assertTrue(all(c["level"] >= 4 and c.get("say") for c in cases))


class Grading(unittest.TestCase):
    def test_expect(self):
        self.assertEqual(splitarms.grade({"expect": {"any": ["0.05", "5 cents"]}}, "It is 5 Cents."), (True, "expect"))
        self.assertEqual(splitarms.grade({"expect": {"all": ["a", "b"]}}, "only a"), (False, "expect"))
        self.assertEqual(splitarms.grade({"expect": {"any": ["x"], "none": ["bad"]}}, "x but BAD"), (False, "expect"))
        self.assertEqual(splitarms.grade({}, "anything"), (None, "open"))

    def test_tests_run_against_the_code(self):
        case = {"tests": "assert is_even(4) and not is_even(7)", "expect": {"all": ["def is_even"]}}
        good = "Here:\n```python\ndef is_even(n):\n    return n % 2 == 0\n```"
        self.assertEqual(splitarms.grade(case, good), (True, "code"))
        self.assertEqual(splitarms.grade(case, good.replace("== 0", "== 1")), (False, "code"))
        self.assertEqual(splitarms.grade(case, ""), (False, "code"))


class Pacing(unittest.TestCase):
    def test_pacer_spaces_calls(self):
        t = {"now": 0.0}
        slept = []

        def sleep(s):
            slept.append(s)
            t["now"] += s
        p = splitarms.Pacer(rpm=6, clock=lambda: t["now"], sleep=sleep)
        p.wait()
        t["now"] += 4
        p.wait()
        p.wait()
        self.assertEqual(slept, [6.0, 10.0])

    def test_pace_wraps_groq_members_only(self):
        groq = adapters.OpenAICompat("V1/groq", "https://api.groq.com/openai/v1", "m", key="k", family="gpt-oss",
                                     cost="free_cloud", leaves_home=True)
        haiku = adapters.Fake("V1/haiku", lambda p: "hi", family="claude")
        chain = adapters.Chain("V1", [groq, haiku])
        lone = adapters.OpenAICompat("G1", "https://api.groq.com/openai/v1", "m", key="k", cost="free_cloud",
                                     leaves_home=True)
        ads = {"V1": chain, "G1": lone, "code": adapters.Code("code")}
        calls = []
        pacer = splitarms.Pacer(rpm=60, sleep=lambda s: None)
        pacer.wait = lambda: calls.append(1) or 0.0
        self.assertEqual(splitarms.pace(ads, pacer), 2)
        self.assertIsInstance(chain.members[0], splitarms.Paced)
        self.assertIs(chain.members[1], haiku)
        self.assertIsInstance(ads["G1"], splitarms.Paced)
        self.assertEqual(ads["G1"].id, "G1")
        self.assertEqual(splitarms.pace(ads, pacer), 0)              # never wrapped twice
        chain.mark(chain.members[0], 9e12)                            # groq out for today: haiku answers, no wait
        self.assertEqual(chain.complete("hello")["text"], "hi")
        self.assertEqual(calls, [])


class Loop(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_rows_one_arm_after_another(self):
        seen = []

        def runner(text, ads, **kw):
            seen.append((text, kw["arm"], kw["expected_answer"], kw["tests"]))
            return {"answer": "yes" if kw["arm"] == "D" else "no", "seconds": 1.5, "tokens": {"L1": {"in": 3, "out": 4}},
                    "helm_tokens": {"in": 5, "out": 6} if kw["arm"] == "C" else {"in": 0, "out": 0},
                    "simulated": False, "tags": [], "route": "SPLIT", "score": 0.8}
        cases = [{"id": "k1", "area": "tasks", "level": 4, "say": "q1", "expect": {"any": ["yes"]}, "ideal": "yes"},
                 {"id": "k2", "area": "tasks", "level": 5, "say": "q2"}]
        rows = splitarms.run_arms(cases, {}, run="r1", runs_dir=self.root, runner=runner, log=None)
        self.assertEqual([(s[0], s[1]) for s in seen],
                         [("q1", a) for a in "ABCD"] + [("q2", a) for a in "ABCD"])
        self.assertEqual(seen[0][2], "yes")
        self.assertEqual([r["pass"] for r in rows[:4]], [False, False, False, True])
        self.assertEqual({r["grade"] for r in rows[4:]}, {"open"})
        on_disk = [json.loads(x) for x in (self.root / "r1" / splitarms.RESULTS).read_text().splitlines()]
        self.assertEqual(len(on_disk), 8)
        keys = {"run", "case", "area", "level", "arm", "pass", "grade", "answer", "seconds", "tokens", "helm_tokens",
                "simulated", "tags", "route", "score", "unsure"}
        self.assertTrue(keys <= set(on_disk[0]))

    def test_a_crashing_case_is_a_failed_row(self):
        def runner(text, ads, **kw):
            raise RuntimeError("boom")
        rows = splitarms.run_arms([{"id": "k", "area": "a", "level": 4, "say": "q", "expect": {"any": ["x"]}}], {},
                                  run="r2", arms=["D"], runs_dir=self.root, runner=runner, log=None)
        self.assertEqual((rows[0]["pass"], rows[0]["tags"]), (False, ["route"]))
        self.assertIn("boom", rows[0]["error"])

    def test_dry_adapters_run_every_arm_offline(self):
        cases = [{"id": "k1", "area": "tasks", "level": 4, "say": "Plan a weekend trip: train, hotel and food.",
                  "expect": {"any": ["dry"]}}]
        rows = splitarms.run_arms(cases, splitarms.dry_adapters(), run="r3", runs_dir=self.root, log=None,
                                  job_root=self.root / "jobs", budget_s=60)
        self.assertEqual([r["arm"] for r in rows], list("ABCD"))
        self.assertTrue(all(r["simulated"] for r in rows))
        self.assertTrue(all(r["pass"] for r in rows), rows)
        self.assertGreater(rows[2]["helm_tokens"]["out"], 0)       # C: helm planned
        self.assertEqual(rows[3]["helm_tokens"]["out"], 0)          # D: L1 planned


class Summary(unittest.TestCase):
    def test_math(self):
        rows = [row("A", True), row("A", False), row("A", None),
                row("B", True), row("B", True, level=5, area="tasks"),
                row("C", True, helm={"in": 100, "out": 50}, tokens={"V1": {"in": 1, "out": 2}}),
                row("C", False, helm={"in": 100, "out": 50}, tokens={"V1": {"in": 3, "out": 4}}),
                row("D", True, seconds=4.0), row("D", True, seconds=8.0)]
        s = splitarms.summarize(rows, run="r")
        a = s["arms"]
        self.assertEqual((a["A"]["n"], a["A"]["passes"], a["A"]["rate"], a["A"]["rows"]), (2, 1, 50.0, 3))
        self.assertEqual(a["B"]["by_level"]["5"], {"n": 1, "passes": 1, "rate": 100.0})
        self.assertEqual(a["B"]["by_area"]["tasks"]["rate"], 100.0)
        self.assertEqual(a["C"]["tokens"], {"V1": {"in": 4, "out": 6}})
        self.assertEqual(a["C"]["helm_tokens"], {"in": 200, "out": 100})
        self.assertEqual(a["C"]["helm_tokens_per_pass"], 300.0)
        self.assertEqual(a["D"]["mean_seconds"], 6.0)
        self.assertEqual(s["gains"], {"D-A": 50.0, "D-B": 0.0, "C-D": -50.0})

    def test_failure_tags_counted_per_arm(self):
        rows = [dict(row("C", False), tags=["plan", "time"]), dict(row("C", False), tags=["plan"]),
                dict(row("D", False), tags=["privacy"]), row("D", True)]
        a = splitarms.summarize(rows, run="r")["arms"]
        self.assertEqual(a["C"]["tags"], {"plan": 2, "time": 1})
        self.assertEqual(a["D"]["tags"], {"privacy": 1})

    def test_simulated_rows_never_promote(self):
        sim = [row(arm, arm == "D", sim=True) for arm in "ABCD"]
        hist = [batch("b1", 50, 60, 70, 80), batch("b2", 50, 60, 70, 80)]
        s = splitarms.summarize(sim, run="b3", history=hist)
        self.assertEqual(s["real"], {})
        self.assertFalse(s["promotion"]["coding"]["promoted"])     # 2 real batches + a simulated one is not 3
        self.assertIn("2 of 3", s["promotion"]["coding"]["why"])
        self.assertEqual(s["arms"]["D"]["simulated"], 1)
        real = [row(arm, arm == "D") for arm in "ABCD"]
        s2 = splitarms.summarize(real, run="b3", history=hist)
        self.assertTrue(s2["promotion"]["coding"]["promoted"])

    def test_promotion_rule(self):
        p = splitarms.promotion([batch("1", 50, 60, 70, 75), batch("2", 50, 60, 80, 70), batch("3", 50, 60, 80, 70)])
        self.assertTrue(p["coding"]["promoted"])                    # D-A 20-25, D-B 10-15 each time
        self.assertFalse(p["coding"]["opus_plan"])                  # C-D is -5 in batch 1
        p = splitarms.promotion([batch(str(i), 50, 60, 80, 70) for i in range(3)])
        self.assertTrue(p["coding"]["opus_plan"])
        p = splitarms.promotion([batch("1", 50, 60, 80, 70), batch("2", 65, 60, 80, 70), batch("3", 50, 60, 80, 70)])
        self.assertFalse(p["coding"]["promoted"])                   # batch 2: D only 5 over A
        p = splitarms.promotion([batch("0", 90, 90, 0, 0)] + [batch(str(i), 50, 60, 80, 70) for i in range(1, 4)])
        self.assertTrue(p["coding"]["promoted"])                    # only the last 3 batches count

    def test_earlier_batches_read_from_runs(self):
        with tempfile.TemporaryDirectory() as d:
            for run in ("20261201-split-1", "20261202-split-1", "20261203-split-1"):
                splitarms.write_summary({"run": run, "real": batch(run, 1, 2, 3, 4)["real"]}, d)
            got = splitarms.earlier_batches(d, exclude="20261203-split-1")
            self.assertEqual([b["run"] for b in got], ["20261201-split-1", "20261202-split-1"])


class Cli(unittest.TestCase):
    def test_dry_cli(self):
        with tempfile.TemporaryDirectory() as d:
            bank = Path(d, "bank")
            bank.mkdir()
            (bank / "t.jsonl").write_text("\n".join(json.dumps(c) for c in [
                {"id": "t1", "area": "tasks", "level": 4, "say": "Plan a trip: train, hotel and food.",
                 "expect": {"any": ["dry"]}},
                {"id": "t2", "area": "coding", "level": 5, "say": "Write Python code for is_even(n).",
                 "tests": "assert is_even(2)"}]))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = splitarms.main(["--dry", "--run", "dry-1", "--bank", str(bank), "--runs-dir", str(Path(d, "runs")),
                                     "--job-root", str(Path(d, "jobs")), "--arms", "A,D", "--limit", "2"])
            self.assertEqual(rc, 0)
            rows = [json.loads(x) for x in Path(d, "runs", "dry-1", splitarms.RESULTS).read_text().splitlines()]
            self.assertEqual([(r["case"], r["arm"]) for r in rows], [("t1", "A"), ("t1", "D"), ("t2", "A"), ("t2", "D")])
            s = json.loads(Path(d, "runs", "dry-1", splitarms.SUMMARY).read_text())
            self.assertEqual(s["simulated_rows"], 4)
            self.assertEqual(s["promotion"], {})
            self.assertIn("Split arms, run dry-1", out.getvalue())


if __name__ == "__main__":
    unittest.main()
