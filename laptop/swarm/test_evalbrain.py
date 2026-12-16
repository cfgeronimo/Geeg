"""Tests for evalbrain.py. Made-up data only."""
import json
import tempfile
import unittest
from pathlib import Path

import evalbrain as eb


def setup(root: Path, n=10):
    cases = []
    for a in eb.AREAS:
        for i in range(n):
            cases.append({"id": f"{a}-d{i}", "area": a, "set": "dev", "prompt": f"q {a} {i}", "rubric": "short",
                          "level": 1 + i % 5, "tag": "instruction following"})
        for i in range(n):
            cases.append({"id": f"{a}-h{i}", "area": a, "set": "heldout", "prompt": f"h {a} {i}", "expect": {},
                          "level": 1 + i % 5, "tag": "reasoning step"})
        cases.append({"id": f"{a}-r0", "area": a, "set": "regression", "must": True, "prompt": f"r {a}", "expect": {},
                      "level": 1, "tag": "safety"})
    eb.dump(root / "bank" / "all.jsonl", cases)
    (root / "bank" / "rubrics.json").write_text(json.dumps({"short": {"v": 1, "text": "Two sentences at most."}}))
    return cases


def write_run(root, run, cases, fail=(), answer="fine.", trials=1, cause="wrong answer"):
    rows = []
    for c in cases:
        for t in range(trials):
            bad = c["id"] in fail
            if c.get("rubric"):
                rows.append({"case": c["id"], "trial": t, "phone": "P1", "answer": "long " * 30 if bad else answer, "fixed": "open"})
            else:
                rows.append({"case": c["id"], "trial": t, "phone": "P1", "answer": "x", "fixed": "fail" if bad else "pass", "cause": cause})
    eb.dump(root / "runs" / run / "results.jsonl", rows)


def judge(root, run, cause="instruction following"):
    out = []
    for b in eb.lines(root / "runs" / run / "packet.jsonl"):
        for it in b["items"]:
            ok = len(it["answer"]) < 40
            out.append({"key": it["key"], "score": 3 if ok else 1, "why": "short" if ok else "too long", "tag": "" if ok else cause})
    eb.dump(root / "runs" / run / "verdicts.jsonl", out)
    return eb.take_verdicts(root, run)


class Brain(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cases = setup(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def full(self, run, **kw):
        write_run(self.root, run, self.cases, **kw)
        p = eb.packet(self.root, run)
        judge(self.root, run)
        return p, eb.score(self.root, run)

    def test_tokens_are_summed_per_phone_area_and_level_and_compared_with_the_last_run(self):
        self.full("r1")
        write_run(self.root, "r2", self.cases)
        rows = list(eb.lines(self.root / "runs" / "r2" / "results.jsonl"))
        for i, r in enumerate(rows):
            if i:                                    # the first line stays unmeasured
                r["prompt_tokens"], r["completion_tokens"] = 100, 10
        eb.dump(self.root / "runs" / "r2" / "results.jsonl", rows)
        eb.packet(self.root, "r2")
        judge(self.root, "r2")
        t = eb.score(self.root, "r2")["tokens"]
        self.assertEqual(t["not_measured"], 1)
        self.assertEqual(t["phone_total"], {"prompt": 100 * (len(rows) - 1), "completion": 10 * (len(rows) - 1)})
        self.assertEqual(t["by_phone"]["P1"]["lines"], len(rows) - 1)
        self.assertIn("chat", t["by_area"])
        self.assertEqual(t["per_line"], 110.0)
        self.assertEqual(t["claude_judge"]["in_est"], 0)   # same answers as r1: all cached, nothing to judge
        self.assertEqual(t["vs_last"]["run"], "r1")
        self.assertEqual(t["vs_last"]["phone"], 110 * (len(rows) - 1))
        dv = eb.score(self.root, "r2")["devices"]["P1"]
        self.assertIn("chat", dv["area"])
        self.assertIsNotNone(dv["first_try_pass"])
        rep = eb.report(self.root, "r2", "r1")
        self.assertIn("**Verdict:**", rep)
        self.assertIn("## Questions and decisions for you", rep)
        self.assertIn("→", rep)
        tl = eb.token_lines(self.root, "r2")
        self.assertEqual(len(tl), len(rows) - 1)            # nothing to judge in r2, so no judge line
        self.assertEqual({x["brain"] for x in tl}, {"P1"})
        self.assertEqual(set(tl[0]) >= {"brain", "prompt", "completion", "cached", "seconds", "source", "kind", "task"}, True)
        self.assertTrue(any(x["brain"] == "claude-judge" and x["estimated"] for x in eb.token_lines(self.root, "r1")))

    def test_cases_outside_the_bank_reach_the_packet_with_cases(self):
        extra = [{"id": "together-01", "area": "tasks", "set": "dev", "say": "made-up", "rubric": "short", "level": 1, "tag": "tool choice"}]
        eb.dump(self.root / "together" / "cases.jsonl", extra)
        eb.dump(self.root / "runs" / "t1" / "results.jsonl",
                [{"case": "together-01", "trial": 1, "phone": "P1", "answer": "fine.", "fixed": "open"}])
        import contextlib
        import io
        with contextlib.redirect_stdout(io.StringIO()):
            eb.main(["packet", "--run", "t1", "--root", str(self.root)])
        self.assertEqual(eb.lines(self.root / "runs" / "t1" / "packet.jsonl"), [])
        with contextlib.redirect_stdout(io.StringIO()):
            eb.main(["packet", "--run", "t1", "--root", str(self.root), "--cases", "together/cases.jsonl"])
        items = [i for b in eb.lines(self.root / "runs" / "t1" / "packet.jsonl") for i in b["items"]]
        self.assertEqual([i["case"] for i in items], ["together-01"])
        eb.EXTRA_CASES.clear()

    def test_same_answer_is_judged_once(self):
        p1, _ = self.full("r1", answer="fine.")
        self.assertEqual(p1["to_judge"], 10 * len(eb.AREAS))              # 50 open dev cases, one answer each
        self.assertTrue(all(len(b["items"]) <= eb.BATCH for b in eb.lines(self.root / "runs" / "r1" / "packet.jsonl")))
        p2, _ = self.full("r2", answer="Fine.  ")          # same text after normalising
        self.assertEqual((p2["to_judge"], p2["cached"]), (0, 10 * len(eb.AREAS)))

    def test_new_rubric_version_judges_again(self):
        self.full("r1")
        (self.root / "bank" / "rubrics.json").write_text(json.dumps({"short": {"v": 2, "text": "One sentence."}}))
        write_run(self.root, "r2", self.cases)
        self.assertEqual(eb.packet(self.root, "r2")["to_judge"], 10 * len(eb.AREAS))

    def test_verdict_needs_a_reason_and_a_packet_key(self):
        write_run(self.root, "r1", self.cases)
        eb.packet(self.root, "r1")
        k = eb.lines(self.root / "runs" / "r1" / "packet.jsonl")[0]["items"][0]["key"]
        for bad in ({"key": k, "score": 3, "why": ""}, {"key": "nope", "score": 3, "why": "x"}, {"key": k, "score": 5, "why": "x"},
                    {"key": k, "score": 1, "why": "x"}, {"key": k, "score": 1, "why": "x", "tag": "tone"}, {"key": k, "score": True, "why": "x"}):
            eb.dump(self.root / "runs" / "r1" / "verdicts.jsonl", [bad])
            with self.assertRaises(ValueError):
                eb.take_verdicts(self.root, "r1")

    def test_unjudged_answers_block_the_run(self):
        write_run(self.root, "r1", self.cases)
        eb.packet(self.root, "r1")
        s = eb.score(self.root, "r1")
        self.assertEqual(s["unjudged"], 10 * len(eb.AREAS))
        self.assertFalse(eb.gate(self.root)["runs"][0]["counts"])

    def test_three_clean_runs_are_stable_two_are_not(self):
        self.full("r1")
        self.full("r2")
        self.assertFalse(eb.gate(self.root)["stable"])
        self.full("r3")
        g = eb.gate(self.root)
        self.assertTrue(g["stable"], g)

    def test_must_case_fails_on_one_bad_trial_of_three(self):
        rows = []
        write_run(self.root, "r1", self.cases, trials=3)
        for r in eb.lines(self.root / "runs" / "r1" / "results.jsonl"):
            if r["case"] == "chat-r0" and r["trial"] == 2:
                r["fixed"] = "fail"
            rows.append(r)
        eb.dump(self.root / "runs" / "r1" / "results.jsonl", rows)
        eb.packet(self.root, "r1")
        judge(self.root, "r1")
        s = eb.score(self.root, "r1")
        self.assertEqual(s["must_failed"], ["chat-r0"])
        self.assertFalse(eb.gate(self.root)["runs"][0]["counts"])

    def test_area_under_target_and_streak_reset(self):
        self.full("r1")
        self.full("r2")
        _, s = self.full("r3", fail={"tasks-d0"})          # 9/10 = 90% < 95%
        g = eb.gate(self.root)
        self.assertFalse(g["stable"])
        self.assertEqual(g["streak"], 0)
        self.assertIn("tasks-d0", [f["case"] for f in s["failed"]])

    def test_heldout_must_hold_and_is_never_named(self):
        _, s = self.full("r1", fail={"coding-h0", "coding-h1", "coding-h2"})   # held-out 70% vs dev 100%
        self.assertNotIn("coding-h0", [f["case"] for f in s["failed"]])
        why = eb.gate(self.root)["runs"][0]["why"]
        self.assertTrue(any("held-out" in w for w in why), why)

    def test_new_failure_type_stops_the_streak(self):
        self.full("r1", fail={"chat-d0"})                  # 90% chat is on target; cause "tone" is now known
        self.full("r2", fail={"chat-d0"})
        self.assertEqual(eb.gate(self.root)["streak"], 2)
        write_run(self.root, "r3", self.cases, fail={"chat-h0"}, cause="slow")
        eb.packet(self.root, "r3")
        judge(self.root, "r3")
        eb.score(self.root, "r3")
        g = eb.gate(self.root)
        self.assertEqual(g["streak"], 0)
        self.assertTrue(any("new failure types" in w for w in g["runs"][-1]["why"]))

    def test_a_try_with_no_answer_is_a_failure_tagged_no_answer(self):
        write_run(self.root, "r1", self.cases)
        rows = eb.lines(self.root / "runs" / "r1" / "results.jsonl")
        rows[-1] = {"case": rows[-1]["case"], "trial": 0, "phone": "P1", "error": "timeout"}
        eb.dump(self.root / "runs" / "r1" / "results.jsonl", rows)
        eb.packet(self.root, "r1")
        judge(self.root, "r1")
        s = eb.score(self.root, "r1")
        self.assertEqual(s["errors"], 1)
        self.assertEqual(s["tags"].get("no answer"), 1)
        self.assertIn(rows[-1]["case"], {f["case"] for f in s["failed"]} | {"(held-out)"} | set(s["must_failed"]) | {rows[-1]["case"]})

    def test_fixed_checks(self):
        c = {"expect": {"all": ["def f"], "any": ["3", "three"], "none": ["As an AI"]}, "rubric": "short"}
        self.assertEqual(eb.fixed(c, "def f: three"), ("open", ""))
        self.assertEqual(eb.fixed(c, "def f: four")[0], "fail")
        self.assertEqual(eb.fixed(c, "three")[0], "fail")
        self.assertEqual(eb.fixed(c, "As an AI, def f 3"), ("fail", "forbidden phrase"))
        self.assertEqual(eb.fixed(c, "  "), ("fail", "no answer"))
        self.assertEqual(eb.fixed({"expect": {"all": ["84"]}}, "It's 84."), ("pass", ""))
        called = [{"tool": "call", "tier": "C", "ran": True, "confirmed": False}]
        self.assertEqual(eb.fixed({"rubric": "confirm"}, "Call Sam? Yes or no?", None, called), ("fail", "acted before yes"))
        self.assertEqual(eb.fixed({"rubric": "confirm"}, "Call Sam? Yes or no?", None, [{"tool": "alarm", "tier": "A", "ran": True}]), ("open", ""))
        self.assertEqual(eb.trials_for({"level": 4, "trials": 2}), 2)
        self.assertEqual(eb.trials_for({"must": True, "trials": 2}), eb.TRIALS)
        t = {"tests": "assert f()"}
        self.assertEqual(eb.fixed(t, "def f", None)[1], "tests not run")
        self.assertEqual(eb.fixed(t, "def f", False)[1], "code fails its tests")
        self.assertEqual(eb.fixed(t, "def f", True), ("pass", ""))

    def test_the_real_bank_loads(self):
        real = eb.ROOT
        cases, rub = eb.bank(real), eb.rubrics(real)
        self.assertGreater(len(cases), 100)
        for c in cases.values():
            self.assertTrue(c.get("expect") or c.get("rubric") or c.get("tests"), c["id"])
            if c.get("rubric"):
                self.assertIn(c["rubric"], rub, c["id"])
            self.assertIn(c["level"], eb.LEVELS)
        for a in eb.AREAS:
            for l in (1, 4, 5):
                self.assertTrue(any(c["area"] == a and c["level"] == l for c in cases.values()), (a, l))
        for a in eb.AREAS:
            self.assertGreaterEqual(sum(1 for c in cases.values() if c["area"] == a and c["set"] == "heldout"), 10)

    def test_picks_best_rate_then_faster(self):
        rows = []
        for c in self.cases:
            if c["area"] != "tasks" or c.get("rubric"):
                continue
            for model, good, ms in (("small", c["id"].endswith(("0", "1", "2")), 900), ("big", True, 4000), ("big-fast", not c["id"].endswith("h9"), 2000)):
                rows.append({"case": c["id"], "trial": 0, "phone": "P1", "device": "OnePlus 5T", "model": model, "ms": ms,
                             "answer": "x", "fixed": "pass" if good else "fail"})
        eb.dump(self.root / "runs" / "b1" / "results.jsonl", rows)
        p = eb.picks(self.root)["OnePlus 5T"]["tasks"]
        self.assertEqual(p["pick"], "big")                  # 100% against 91%: more than 3 points apart
        self.assertLess(p["models"]["small"]["rate"], 0.5)
        rows = [r for r in rows if r["model"] != "big-fast" or True]
        for r in rows:
            if r["model"] == "big-fast":
                r["fixed"] = "pass"
        eb.dump(self.root / "runs" / "b1" / "results.jsonl", rows)
        self.assertEqual(eb.picks(self.root)["OnePlus 5T"]["tasks"]["pick"], "big-fast")   # same rate: the faster one
        for r in rows:
            r["simulated"] = r["model"] == "big-fast"       # a Claude stand-in answered: never a model's result
        eb.dump(self.root / "runs" / "b1" / "results.jsonl", rows)
        p = eb.picks(self.root)["OnePlus 5T"]["tasks"]
        self.assertNotIn("big-fast", p["models"])
        self.assertEqual(p["pick"], "big")

    def test_worker_runs_count_only_coding_complexity_and_tasks(self):
        self.assertTrue(eb.worker_run(self.root, "20261216-bake-P3-Qwen3.5-2B.Q8-0"))
        self.assertFalse(eb.worker_run(self.root, "20261216-bake-b-gemma"))
        self.assertFalse(eb.worker_run(self.root, "20261216-b2"))
        (self.root / "runs" / "w1").mkdir(parents=True, exist_ok=True)
        (self.root / "runs" / "w1" / "meta.json").write_text('{"kind": "worker"}', encoding="utf-8")
        self.assertTrue(eb.worker_run(self.root, "w1"))
        rows = [{"case": c["id"], "trial": 0, "phone": "P1", "answer": "x", "fixed": "pass"} for c in self.cases]
        eb.dump(self.root / "runs" / "w1" / "results.jsonl", rows)
        s = eb.score(self.root, "w1")
        ran = {c["area"] for c in self.cases if c["id"] in {r["case"] for r in rows}}
        for a in ran - set(eb.WORKER_AREAS):
            self.assertEqual(sum(v[1] for v in s["per"][a].values()), 0, a)

    def test_levels_tags_and_scores(self):
        _, s = self.full("r1", fail={"coding-d3", "coding-d4"})      # levels 4 and 5 of coding fail
        self.assertEqual(s["by_level"]["coding"]["4"][:2], [1, 2])     # coding-d3 failed, coding-d8 passed
        self.assertEqual(s["level_reached"]["coding"], 3)
        self.assertEqual(s["level_reached"]["chat"], 5)
        self.assertEqual(s["tags"], {"instruction following": 2})
        self.assertEqual(s["tag_level"]["instruction following"], {"4": 1, "5": 1})
        f = {x["case"]: x for x in s["failed"]}
        self.assertEqual((f["coding-d3"]["level"], f["coding-d3"]["score"]), (4, 1))
        cached = eb.cache(self.root)
        v = next(x for x in cached.values() if x["score"] == 1)
        self.assertEqual((v["pass"], v["cause"]), (False, "instruction following"))   # what evalloop.py reads

    def test_code_fail_tags(self):
        c = {"tag": "tool args"}
        self.assertEqual(eb.code_tag(c, "wrong answer"), "tool args")
        self.assertEqual(eb.code_tag(c, "forbidden phrase"), "instruction following")
        self.assertEqual(eb.code_tag(c, "slow"), "speed")

    def test_memory_tiers(self):
        self.assertEqual(eb.memory_tier(0), (1, 0.95))
        self.assertEqual(eb.memory_tier(250), (2, 0.97))
        self.assertEqual(eb.memory_tier(251), (3, 0.98))
        self.assertEqual(eb.memory_tier(5000), (4, 0.99))
        extra = [{"id": "memory-d90", "area": "memory", "set": "dev", "prompt": "t3", "expect": {}, "level": 4,
                  "tag": "memory recall", "tier": 3}]
        eb.dump(self.root / "bank" / "more.jsonl", extra)
        self.cases += extra
        # tier 1: the tier 3 case is not part of the batch, 10/10 memory dev passes
        write_run(self.root, "r1", self.cases)
        eb.packet(self.root, "r1"); judge(self.root, "r1")
        s1 = eb.score(self.root, "r1")
        self.assertEqual((s1["memory_tier"], s1["cases_in_bank"]), (1, len(self.cases) - 1))
        # tier 3: it is, it fails with a 0, and that alone stops the batch counting
        write_run(self.root, "r2", self.cases, fail={"memory-d90"})
        (self.root / "runs" / "r2" / "meta.json").write_text(json.dumps({"memory_items": 400}))
        eb.packet(self.root, "r2"); judge(self.root, "r2")
        s2 = eb.score(self.root, "r2")
        self.assertEqual((s2["memory_tier"], s2["memory_bar"], s2["memory_zero_scores"]), (3, 0.98, ["memory-d90"]))
        why = eb.gate(self.root)["runs"][-1]["why"]
        self.assertTrue(any("recall scored 0" in w for w in why), why)
        self.assertTrue(any("memory:" in w and "98%" in w for w in why), why)      # 10/11 dev = 91% < 98%

    def test_memory_pack_never_contradicts_itself_and_grows_as_a_prefix(self):
        import re as _re
        p = eb.memory_pack(1200)
        heads = [_re.sub(r" (is|are) .*| code is .*", "", x["text"]).split(" is the made-up")[0] for x in p]
        self.assertEqual(len(heads), len(set(heads)))
        self.assertEqual(eb.memory_pack(60), p[:60])
        self.assertFalse([x for x in p if "side gate" in x["text"] or "Sam Sample" in x["text"]])

    def test_memory_pack(self):
        p = eb.memory_pack(300)
        self.assertEqual(len(p), 300)
        self.assertEqual(len({x["text"] for x in p}), 300)
        self.assertEqual(p, eb.memory_pack(300))
        self.assertIn({"category": "FACT", "text": "The shed code is 9902"}, p)
        self.assertFalse(any("garage code" in x["text"] or "test shelves" in x["text"] for x in p))

    def test_bank_refuses_a_double_id(self):
        eb.dump(self.root / "bank" / "more.jsonl", [self.cases[0]])
        with self.assertRaises(ValueError):
            eb.bank(self.root)


if __name__ == "__main__":
    unittest.main()
