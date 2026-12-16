"""Tests for the split pipeline fixes from the first live run (F1-F5, F7, F9): fake models only, no network,
every job folder in a temp dir."""
import json
import tempfile
import unittest
from pathlib import Path

from split import adapters, codeops, contract, merge, plan, splitarms, splitlog, splitrun, verify
from split.adapters import Fake

PASS = '{"verdict": "pass", "reason": "does what it asks"}'
CODE_CARD = contract.card("Write a small Python tool with add and mul functions, with tests.", level=4,
                          kind="CODE_OR_BUILD", route="SPLIT", deliverables=["add", "mul"], width=2, id="j-f")


def code_plan(tests=True, extra=None, op=None):
    s1 = {"id": "s1", "kind": "code", "size": "M", "format": "code", "lang": "python",
          "title": "Write add(a, b) that returns the sum"}
    s2 = {"id": "s2", "kind": "code", "size": "M", "format": "code", "lang": "python",
          "title": "Write mul(a, b) that returns the product"}
    if tests:
        s1["tests"] = ["assert add(2, 3) == 5"]
        s2["tests"] = "assert mul(2, 3) == 6"
    steps = [s1, s2] + list(extra or [])
    if op:
        steps.append({"id": f"s{len(steps) + 1}", "kind": "calc", "size": "S", "format": "number",
                      "title": "Count the functions in add and mul", "code_able": True,
                      "code": {"op": op, "args": {"items": ["add", "mul"]}}})
    return {"trap": "", "accept": ["the code runs"], "steps": steps}


# ---------- F1: per-step tests on code steps ----------
class F1Tests(unittest.TestCase):
    def test_prompt_asks_for_tests_on_code_steps(self):
        text = plan.fill_prompt(CODE_CARD)
        self.assertIn('Every code step MUST carry "tests"', text)
        self.assertIn('"tests"', text)
        self.assertNotIn("$", text)

    def test_tests_given_land_in_vars_and_exec_runs_them(self):
        p = plan.parse(json.dumps(code_plan()), job="j", goal="g")
        s1, s2 = p["steps"]
        self.assertEqual(s1["vars"]["tests"], "assert add(2, 3) == 5")
        self.assertIn("exec", s1["checks"])
        self.assertNotIn("untested", p)
        self.assertEqual(plan.check(p, CODE_CARD), [])
        v = verify.verify_step(s2, "```python\ndef mul(a, b):\n    return a * b\n```")
        self.assertTrue(v["ok"] and v["code_verified"])
        v = verify.verify_step(s2, "```python\ndef mul(a, b):\n    return a + b\n```")
        self.assertFalse(v["ok"])
        self.assertIn("tests fail", v["why"])

    def test_exec_without_tests_downgraded_to_checker(self):
        p = plan.parse(json.dumps(code_plan(tests=False)), job="j", goal="g")
        for s in p["steps"]:
            self.assertNotIn("exec", s["checks"])
            self.assertIn("checker", s["checks"])
        self.assertEqual(p["untested"], ["s1", "s2"])

    def test_check_rejects_exec_with_no_tests(self):
        p = plan.parse(json.dumps(code_plan()), job="j", goal="g")
        p["steps"][0]["vars"] = {}
        self.assertTrue(any("exec check but no tests" in x for x in plan.check(p, CODE_CARD)))

    def test_make_asks_once_for_tests_then_takes_them(self):
        prompts = []

        def ask(prompt):
            prompts.append(prompt)
            return json.dumps(code_plan(tests=len(prompts) > 1))

        p, log = plan.make(CODE_CARD, ask)
        self.assertEqual(len(prompts), 2)
        self.assertIn("s1: code step has no tests", prompts[1])
        self.assertEqual(p["steps"][0]["vars"]["tests"], "assert add(2, 3) == 5")
        self.assertNotIn("untested", p)

    def test_untested_plan_salvaged_when_the_replan_is_junk(self):
        replies = iter([json.dumps(code_plan(tests=False)), "no plan"])
        p, log = plan.make(CODE_CARD, lambda _: next(replies))
        self.assertIsNotNone(p)
        self.assertEqual(log[-1]["event"], "salvaged")
        self.assertEqual(p["steps"][0]["checks"], ["hard", "format", "checker"])

    def test_a_write_the_tests_step_is_not_nagged(self):
        extra = [{"id": "s3", "kind": "code", "format": "code", "title": "Write the tests for add and mul",
                  "deps": ["s1", "s2"]}]
        p = plan.parse(json.dumps(code_plan(extra=extra)), job="j", goal="g")
        self.assertNotIn("untested", p)
        self.assertIn("checker", p["steps"][2]["checks"])

    def test_single_code_template_has_no_untested_exec(self):
        card = contract.card("Write a Python function that parses ISO weeks.", level=5, kind="CODE_OR_BUILD",
                             route="SPLIT", width=1)
        p = plan.template_plan(card)
        self.assertNotIn("exec", p["steps"][0]["checks"])
        self.assertEqual(plan.check(p, card), [])


# ---------- F4: no plan-level merge or check steps ----------
class F4MergeSteps(unittest.TestCase):
    def steps(self):
        return code_plan(extra=[
            {"id": "s3", "kind": "draft", "format": "text", "deps": ["s1", "s2"],
             "title": "Combine the results of s1 and s2 into the final answer"},
            {"id": "s4", "kind": "check", "format": "verdict", "deps": ["s3"],
             "title": "Check that the answer from s3 is right"}])

    def test_check_flags_them(self):
        p = plan.parse(json.dumps(self.steps()), job="j", goal="g")
        probs = plan.check(p, CODE_CARD)
        self.assertTrue(any(x.startswith("s4: a merge/check step") for x in probs), probs)

    def test_make_strips_them(self):
        p, log = plan.make(CODE_CARD, lambda _: json.dumps(self.steps()))
        self.assertEqual([s["id"] for s in p["steps"]], ["s1", "s2"])
        self.assertEqual(p["merge"]["order"], ["s1", "s2"])
        self.assertEqual(log[-1]["stripped"], ["s4", "s3"])

    def test_kind_merge_and_dry_final_answer_step(self):
        p = plan.parse(json.dumps({"steps": [
            {"id": "s1", "kind": "reason", "title": "Work out the facts"},
            {"id": "s2", "kind": "draft", "deps": ["s1"], "title": "Write a short final answer from the result of s1."}]}),
            job="j", goal="g")
        self.assertEqual(plan.strip_merge_steps(p), ["s2"])
        self.assertEqual(len(p["steps"]), 1)

    def test_real_deliverable_steps_kept(self):
        card = contract.card("Write a sales report for the board.", level=3, kind="WRITE", route="SPLIT",
                             deliverables=["report"], width=2, id="j-r")
        p = plan.parse(json.dumps({"steps": [
            {"id": "s1", "kind": "extract", "title": "List the sales numbers per region"},
            {"id": "s2", "kind": "reason", "deps": ["s1"], "title": "Find the weakest region"},
            {"id": "s3", "kind": "draft", "deps": ["s1", "s2"], "title": "Write the final report for the board"}]}),
            job="j", goal=card["goal"])
        self.assertEqual(plan.strip_merge_steps(p, card), [])
        self.assertEqual(plan.check(p, card), [])
        q = plan.parse(json.dumps({"steps": [
            {"id": "s1", "kind": "extract", "title": "Extract the contract clauses"},
            {"id": "s2", "kind": "reason", "deps": ["s1"], "title": "Review the contract clauses for risk"}]}),
            job="j", goal="g")
        self.assertEqual(plan.strip_merge_steps(q), [])
        r = plan.parse(json.dumps({"steps": [                 # a merge step that alone names a deliverable stays
            {"id": "s1", "kind": "extract", "title": "Extract the facts"},
            {"id": "s2", "kind": "draft", "deps": ["s1"], "title": "Combine the results into the final report"}]}),
            job="j", goal="g")
        self.assertEqual(plan.strip_merge_steps(r, card), [])

    def test_real_steps_kept(self):
        p = plan.parse(json.dumps({"steps": [
            {"id": "s1", "kind": "extract", "title": "Check whether 2028 is a leap year"},
            {"id": "s2", "kind": "draft", "deps": ["s1"], "title": "Write the day's plan as one short line"},
            {"id": "s3", "kind": "merge", "title": "Only step"}]}), job="j", goal="g")
        self.assertEqual(plan.strip_merge_steps(p), ["s3"])
        self.assertEqual([s["id"] for s in p["steps"]], ["s1", "s2"])
        one = plan.parse(json.dumps({"steps": [{"id": "s1", "kind": "merge", "title": "All of it"}]}), job="j", goal="g")
        self.assertEqual(plan.strip_merge_steps(one), [])          # never the last step left


# ---------- F5: only real code ops ----------
class F5Ops(unittest.TestCase):
    def test_prompt_lists_every_known_op(self):
        text = plan.fill_prompt(CODE_CARD)
        for op in codeops.OPS:
            self.assertIn(op, text)
        self.assertEqual(plan.known_ops(), sorted(codeops.OPS))

    def test_unknown_op_rejected_known_op_fine(self):
        bad = plan.parse(json.dumps(code_plan(op="exec")), job="j", goal="g")
        self.assertTrue(any("code op 'exec' does not exist" in x for x in plan.check(bad, CODE_CARD)))
        good = plan.parse(json.dumps(code_plan(op="count")), job="j", goal="g")
        self.assertEqual(plan.check(good, CODE_CARD), [])

    def test_unknown_op_salvaged_to_a_model_step(self):
        p, log = plan.make(CODE_CARD, lambda _: json.dumps(code_plan(op="exec")))
        self.assertEqual(log[-1]["event"], "salvaged")
        self.assertFalse(p["steps"][2]["code_able"])
        self.assertIsNone(p["steps"][2]["code"])


# ---------- F7: trivia is "not sure", not a fail ----------
class F7Checker(unittest.TestCase):
    STEP = {"id": "s1", "kind": "draft", "title": "Say hello", "output": {"format": "short_text", "max_tokens": 50},
            "checks": ["hard", "format", "checker"]}

    def test_trivial_reasons(self):
        for why in ("omits the space character", "Capitalization is inconsistent", "missing a trailing period",
                    "uses markdown formatting", "minor wording issue"):
            self.assertTrue(verify.trivial_reason(why), why)
        for why in ("wrong city", "the sum is incorrect", "missing the function parse", "does not answer the question",
                    "the deadline is missed"):
            self.assertFalse(verify.trivial_reason(why), why)

    def test_real_fails_are_not_trivia(self):
        for why in ("Minor arithmetic slip: 12*3 is 36, not 38",
                    "The total is 45 but should be 54; minor typo in the sum",
                    "The answer is missing the second bullet point the job asked for",
                    "Lists only 2 of the 3 bullets required",
                    "Does not include the requested headings for each day",
                    "The code is missing the trailing return statement"):
            self.assertFalse(verify.trivial_reason(why), why)
            self.assertIs(verify.combine_checks([(False, why)])[0], False, why)

    def test_combine(self):
        self.assertEqual(verify.combine_checks([(False, "omits the space character")] * 3)[0], None)
        self.assertIs(verify.combine_checks([(False, "spacing"), (False, "wrong answer")])[0], False)
        self.assertIs(verify.combine_checks([(False, "spacing"), (True, "fine")])[0], True)
        self.assertIsNone(verify.combine_checks([])[0])

    def test_checker_and_step_resolve_unsure(self):
        ask = lambda p: '{"verdict": "fail", "reason": "omits the space character"}'      # noqa: E731
        ok, why = verify.checker(self.STEP, "hello", ask)
        self.assertIsNone(ok)
        self.assertIn("trivial", why)
        v = verify.verify_step(self.STEP, "Hello there.", ask_checker=ask)
        self.assertTrue(v["ok"])
        self.assertIsNone(v["checker"])
        v = verify.verify_step(self.STEP, "Bye.", ask_checker=lambda p: '{"verdict": "fail", "reason": "wrong reply"}')
        self.assertFalse(v["ok"])


# ---------- F2 and F3: merge rules, repair pass, no fallback on score alone ----------
class F2Merge(unittest.TestCase):
    GOAL = "Write a welcome note for new club members in under 12 words. Give the note itself, not an outline."

    def p(self, **kw):
        s = contract.step("s1", "draft", "List what a welcome note should say")
        p = contract.plan("j", self.GOAL, [s], accept=["names the club"], **kw)
        p["constraints"] = ["friendly tone"]
        return p

    def test_prompt_carries_goal_constraints_and_accept_verbatim(self):
        text = merge.merge_prompt(self.p(), {"s1": {"answer": "hi and rules", "checker": True}})
        self.assertTrue(text.startswith("Write the final answer"))
        self.assertIn("Job: " + self.GOAL, text)
        self.assertIn("- Write a welcome note for new club members in under 12 words.", text)
        self.assertIn("- Give the note itself, not an outline.", text)
        self.assertIn("- friendly tone", text)
        self.assertIn("The answer is accepted only if:\n- names the club", text)
        self.assertIn("not an outline", text)

    def test_word_limit(self):
        self.assertEqual(merge.word_limit(self.p()), 12)
        self.assertEqual(merge.word_limit("Explain it in at most 150 words, or in 200 words"), 150)
        self.assertIsNone(merge.word_limit("Explain it well."))
        self.assertEqual(merge.prose_words("one two ```python\nx = 1 2 3 4\n``` three"), 3)

    def test_per_part_limits_are_not_whole_answer_limits(self):
        for goal in ("Write three product blurbs for the shop, each under 50 words.",
                     "Give 5 slogans in 10 words or less each, then a 200-word launch plan.",
                     "Write a 500-word essay; the title must be at most 8 words."):
            self.assertIsNone(merge.word_limit(goal), goal)
        self.assertEqual(merge.word_limit("Summarise the article in under 100 words."), 100)

    def test_acceptance_tests_and_repair_prompt(self):
        p = plan.parse(json.dumps(code_plan()), job="j", goal="g")
        self.assertEqual(merge.acceptance_tests(p), "assert add(2, 3) == 5\n\nassert mul(2, 3) == 6")
        rp = merge.repair_prompt(self.p(), "Too long an answer here", "15 words; the job allows at most 12")
        self.assertTrue(rp.startswith("Fix the final answer"))
        self.assertIn("15 words; the job allows at most 12", rp)
        self.assertIn("Too long an answer here", rp)
        self.assertIn("Job: " + self.GOAL, rp)

    def test_f3_fallback_rule(self):
        self.assertFalse(merge.should_fallback(0.3, True, 50))
        self.assertTrue(merge.should_fallback(0.3, None, 50))
        self.assertTrue(merge.should_fallback(0.9, False, 50))


# ---------- end to end through splitrun ----------
LONG = "Welcome to the chess club, new members: we meet every Tuesday evening and bring boards and good snacks for all."
SHORT = "Welcome to the chess club! We meet every Tuesday."


class CutFake(Fake):
    """Says the reply was cut off (finish "length") whenever it gets less than `need` tokens of room."""

    def __init__(self, *a, need=600, **kw):
        super().__init__(*a, **kw)
        self.need = need

    def _complete(self, prompt, *, max_tokens, json_schema, timeout_s, system):
        r = super()._complete(prompt, max_tokens=max_tokens, json_schema=json_schema, timeout_s=timeout_s,
                              system=system)
        if max_tokens < self.need:
            r.update(text=r["text"].rstrip(".") + " and then the", finish="length")
        return r


def make_ads(laptop, worker=None, checker=None, extra=()):
    ws = [Fake(f"V{i}", worker or (lambda p: "Facts: meets Tuesdays."), family="small", size_b=2,
               roles=("step", "check")) for i in (1, 2, 3)]
    ads = {a.id: a for a in ws}
    ads["L1"] = Fake("L1", laptop, family="small", size_b=9, roles=("step", "plan", "merge", "check"))
    ads["X1"] = Fake("X1", checker or (lambda p: PASS), family="other", size_b=4, roles=("check",))
    ads["code"] = adapters.Code("code")
    for a in extra:
        ads[a.id] = a
    return ads


NOTE_PLAN = {"trap": "", "accept": ["names the club"], "steps": [
    {"id": "s1", "kind": "extract", "size": "S", "format": "short_text", "checks": ["hard", "format"],
     "title": "List when the chess club meets"},
    {"id": "s2", "kind": "draft", "size": "M", "format": "short_text", "checks": ["hard", "format"], "deps": ["s1"],
     "title": "Write the welcome note for new members using s1"}]}


class EndToEnd(unittest.TestCase):
    GOAL = "Write a welcome note for new chess club members in under 12 words."

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def card(self, goal=None):
        return contract.card(goal or self.GOAL, level=4, kind="BIG_THINKING", route="SPLIT",
                             deliverables=["welcome note"], width=2, id="j-e2e")

    def run_job(self, ads, card=None, **kw):
        kw.setdefault("job_dir", self.dir / "job")
        return splitrun.run_task(card or self.card(), ads, budget_s=120, **kw)

    def laptop(self, merged=LONG, repaired=SHORT):
        def answer(prompt):
            if "You plan a job" in prompt:
                return json.dumps(NOTE_PLAN)
            if prompt.startswith("Write the final answer"):
                return merged
            if prompt.startswith("Fix the final answer"):
                return repaired
            return "Solo answer from the laptop."
        return answer

    def test_f2_word_limit_fails_then_one_repair_passes(self):
        ads = make_ads(self.laptop())
        rep = self.run_job(ads)
        self.assertFalse(rep["fallback"], rep["tags"])
        self.assertEqual(rep["answer"], SHORT)
        merges = [c["prompt"] for c in ads["L1"].calls if c["prompt"].startswith("Write the final answer")]
        self.assertIn("in under 12 words", merges[0].split("Constraints", 1)[1])
        self.assertIn("names the club", merges[0])
        fixes = [c["prompt"] for c in ads["L1"].calls if c["prompt"].startswith("Fix the final answer")]
        self.assertEqual(len(fixes), 1)
        self.assertIn("the job allows at most 12", fixes[0])
        evs = splitlog.load(self.dir / "job")
        self.assertEqual([e["status"] for e in evs if e["kind"] == "check"], ["fail", "pass"])
        checks = [c["prompt"] for c in ads["X1"].calls if "You check another model" in c["prompt"]]
        self.assertIn("The whole answer must keep", checks[-1])

    def test_f2_failed_repair_falls_back_once(self):
        ads = make_ads(self.laptop(repaired=LONG))
        rep = self.run_job(ads)
        self.assertTrue(rep["fallback"])
        self.assertIn("check", rep["tags"])
        self.assertEqual(rep["answer"], "Solo answer from the laptop.")
        self.assertEqual(sum(c["prompt"].startswith("Fix the final answer") for c in ads["L1"].calls), 1)

    def test_f3_low_score_kept_when_final_check_passes(self):
        ads = make_ads(self.laptop(merged=SHORT))
        rep = self.run_job(ads)
        self.assertLess(rep["score"], 0.5)                 # steps were only hard/format checked
        self.assertFalse(rep["fallback"])
        self.assertEqual(rep["answer"], SHORT)

    def test_f7_trivial_step_checker_fail_does_not_kill_the_step(self):
        p = json.loads(json.dumps(NOTE_PLAN))
        for s in p["steps"]:
            s["checks"] = ["hard", "format", "checker"]

        def laptop(prompt):
            return json.dumps(p) if "You plan a job" in prompt else self.laptop(merged=SHORT)(prompt)

        def checker(prompt):
            if "Constraints" in prompt or "whole answer" in prompt:
                return PASS
            return '{"verdict": "fail", "reason": "omits the space character"}'
        ads = make_ads(laptop, checker=checker)
        rep = self.run_job(ads)
        self.assertEqual(rep["steps"]["s1"]["status"], "done")
        self.assertEqual(rep["steps"]["s2"]["status"], "done")
        self.assertFalse(rep["fallback"])

    def test_f9_cut_off_step_retried_once_with_more_room(self):
        cut = [CutFake(f"V{i}", lambda p: "Facts: meets Tuesdays.", family="small", size_b=2, roles=("step",))
               for i in (1, 2, 3)]
        ads = make_ads(self.laptop(merged=SHORT), extra=cut)
        rep = self.run_job(ads)
        self.assertEqual(rep["steps"]["s1"]["status"], "done")
        self.assertEqual(rep["steps"]["s1"]["answer"], "Facts: meets Tuesdays.")
        evs = splitlog.load(self.dir / "job")
        retries = [e for e in evs if e["kind"] == "retry_cut" and e.get("step") == "s1"]
        self.assertEqual(len(retries), 1)
        self.assertEqual(retries[0]["max_tokens"], 600)
        sizes = [c["max_tokens"] for a in cut for c in a.calls if "chess club meets" in c["prompt"]]
        self.assertEqual(sorted(sizes), [300, 600])

    def test_f9_solo_retried_once_and_never_more(self):
        v1 = CutFake("V1", lambda p: "Four.", family="small", size_b=1, roles=("step",), need=10 ** 6)
        ads = make_ads(self.laptop(), extra=[v1])
        rep = splitrun.run_task("What is 2+2?", ads, arm="A", job_dir=self.dir / "a")
        self.assertEqual([c["max_tokens"] for c in v1.calls], [1000, 2000])
        self.assertTrue(rep["answer"].startswith("Four"))

    def test_f2_code_merge_runs_the_steps_tests(self):
        p = plan.parse(json.dumps(code_plan()), job="j", goal="g")
        p["merge"]["style"] = "code"
        job = splitrun.Job(make_ads(self.laptop()), job_dir=self.dir / "c", budget_s=60)
        ok, why = job.check_answer("g", "```python\ndef add(a, b):\n    return a + b\n\n\ndef mul(a, b):\n"
                                        "    return a + b\n```", p)
        self.assertFalse(ok)
        self.assertIn("the steps' tests fail", why)
        ok, _ = job.check_answer("g", "```python\ndef add(a, b):\n    return a + b\n\n\ndef mul(a, b):\n"
                                      "    return a * b\n```", p)
        self.assertTrue(ok)

    def test_card_constraints_reach_the_merge(self):
        card = self.card("Write a welcome note for new chess club members.")
        card["constraints"] = ["mention the Tuesday meeting"]
        ads = make_ads(self.laptop(merged=SHORT))
        rep = self.run_job(ads, card=card)
        self.assertEqual(rep["plan"]["constraints"], ["mention the Tuesday meeting"])
        merges = [c["prompt"] for c in ads["L1"].calls if c["prompt"].startswith("Write the final answer")]
        self.assertIn("- mention the Tuesday meeting", merges[0])


# ---------- the arms loop pauses when the Claude budget is spent ----------
class BudgetPause(unittest.TestCase):
    def test_credit_out_pauses_and_keeps_rows(self):
        class BudgetExhausted(Exception):
            pass

        calls = []

        def runner(text, ads, **kw):
            calls.append(kw["arm"])
            if len(calls) == 2:
                try:
                    raise BudgetExhausted("ledger cap")
                except BudgetExhausted as e:
                    raise adapters.Exhausted("credit_out", reason="credit_out") from e
            return {"answer": "x", "seconds": 0.1}

        cases = [{"id": f"c{i}", "say": "hi", "level": 4, "area": "a"} for i in range(3)]
        logs = []
        with tempfile.TemporaryDirectory() as d:
            rows = splitarms.run_arms(cases, {}, run="r", arms=("A", "B"), runs_dir=d, runner=runner, log=logs.append)
            saved = (Path(d) / "r" / splitarms.RESULTS).read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(rows), 2)
        self.assertEqual(len(saved), 2)
        self.assertIn("credit_out", rows[1]["error"])
        self.assertTrue(any("paused" in x for x in logs))
        self.assertTrue(splitarms.credit_out(BudgetExhausted("x")))
        self.assertFalse(splitarms.credit_out(ValueError("x")))


if __name__ == "__main__":
    unittest.main()
