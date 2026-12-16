"""Tests for split/plan.py (design section 3). Fake planners only; no devices, no models, no network."""
import json
import unittest

from split import contract, intake, plan

W2 = ("Compare a heat pump and a gas furnace for a 1,500 sq ft house in a cold climate: upfront cost, running cost, "
      "lifespan, upkeep.")
W3 = ("Plan my Saturday: dentist at 10, groceries, the gym, and the post office closes at noon. "
      "Text Sam when I'm free.")
CODE_CARD = contract.card("Write a tool that reads, shifts and writes .srt files, with tests.", level=5,
                          kind="CODE_OR_BUILD", route="SPLIT", deliverables=["parser", "shift", "writer", "tests"],
                          width=3, id="j-1")

GOOD = {"facts": ["python stdlib only"], "trap": "timestamps roll over at 60 seconds",
        "steps": [
            {"id": "s1", "kind": "draft", "size": "L", "title": "Name the parser, shift and writer functions with signatures",
             "format": "list"},
            {"id": "s2", "kind": "code", "title": "Write parse_srt(text) -> list of cues", "format": "code", "deps": ["s1"]},
            {"id": "s3", "kind": "code", "title": "Write shift_times(cues, seconds)", "format": "code", "deps": ["s1"]},
            {"id": "s4", "kind": "code", "title": "Write write_srt(cues) for the writer", "format": "code", "deps": ["s1"]},
            {"id": "s5", "kind": "code", "title": "Write 6 unittest tests for s2-s4", "format": "code",
             "deps": ["s2", "s3", "s4"]}]}


def good_plan():
    return plan.parse(json.dumps(GOOD), job="j-1", goal=CODE_CARD["goal"])


class Check(unittest.TestCase):
    def test_good_plan_passes(self):
        self.assertEqual(plan.check(good_plan(), CODE_CARD), [])

    def test_cycle_refused(self):
        p = good_plan()
        p["steps"][0]["deps"] = ["s5"]
        probs = plan.check(p, CODE_CARD)
        self.assertTrue(any("cycle" in x for x in probs), probs)

    def test_missing_dep_refused(self):
        p = good_plan()
        p["steps"][2]["deps"] = ["s9"]
        self.assertTrue(any("missing step s9" in x for x in plan.check(p, CODE_CARD)))

    def test_uncovered_deliverable_refused(self):
        p = good_plan()
        p["steps"] = p["steps"][:4]                     # no tests step
        probs = plan.check(p, CODE_CARD)
        self.assertEqual(probs, ["deliverable not covered by any step: 'tests'"])

    def test_slot_and_secret_refused(self):
        p = good_plan()
        p["steps"][1]["inputs"]["text"] = "files from P_2"
        p["steps"][2]["title"] = "Write shift_times for Zebulon"
        probs = plan.check(p, CODE_CARD, secrets=("zebulon",))
        self.assertTrue(any("s2: carries personal slot" in x for x in probs), probs)
        self.assertTrue(any("s3: carries a personal value" in x for x in probs), probs)

    def test_privacy_screen_is_used(self):
        p = good_plan()
        probs = plan.check(p, CODE_CARD, screen=lambda t: "test word" if "shift_times" in t else None)
        self.assertEqual(probs, ["s3: privacy screen: test word"])

    def test_answer_leak_refused(self):
        p = good_plan()
        p["steps"][0]["title"] += " (the answer is 42.5)"
        self.assertIn("the plan contains the expected answer", plan.check(p, CODE_CARD, expected_answer="42.5"))
        self.assertEqual(plan.check(good_plan(), CODE_CARD, expected_answer="42.5"), [])
        self.assertEqual(plan.check(p, CODE_CARD, expected_answer="4"), [])   # not a whole token
        self.assertEqual(plan.check(p, CODE_CARD, expected_answer="s"), [])   # too short to judge

    def test_answer_leak_at_sentence_end(self):
        p = good_plan()
        p["trap"] = "the answer is Paris."
        self.assertIn("the plan contains the expected answer", plan.check(p, CODE_CARD, expected_answer="Paris"))
        p["trap"] = "the answer is Paris"
        self.assertIn("the plan contains the expected answer", plan.check(p, CODE_CARD, expected_answer="Paris."))

    def test_budget_overflow_refused(self):
        p = good_plan()
        est = {"s1": 60, "s2": 100, "s3": 100, "s4": 150, "s5": 80}
        ok = plan.check(p, CODE_CARD, est_seconds=lambda s: est[s["id"]])   # critical path 60+150+80 = 290
        self.assertEqual(ok, [])
        est["s4"] = 200
        probs = plan.check(p, CODE_CARD, est_seconds=lambda s: est[s["id"]])
        self.assertEqual(probs, ["predicted 340 s is over the 300 s budget"])

    def test_too_many_steps_and_dup_ids(self):
        p = good_plan()
        p["steps"] = p["steps"] + [dict(p["steps"][1])] * 2
        probs = plan.check(p, CODE_CARD)
        self.assertTrue(any("7 steps" in x for x in probs))
        self.assertIn("step ids are not unique", probs)

    def test_bad_step_schema_refused(self):
        p = good_plan()
        p["steps"][1]["kind"] = "poem"
        self.assertTrue(any("kind 'poem' unknown" in x for x in plan.check(p, CODE_CARD)))


class CodeAble(unittest.TestCase):
    def test_marks_pure_sum(self):
        p = contract.plan("j", "g", [contract.step("s1", "calc", "Work out 12000 + 15 * 900 in dollars"),
                                     contract.step("s2", "calc", "Count the words in s1", deps=["s1"])])
        self.assertTrue(any("not marked code_able" in x for x in plan.check(p)))
        plan.mark_code_able(p)
        self.assertEqual(p["steps"][0]["code"], {"op": "calc", "args": {"expr": "12000 + 15 * 900"}})
        self.assertTrue(p["steps"][0]["code_able"])
        self.assertFalse(p["steps"][1]["code_able"])
        self.assertEqual(plan.check(p), [])

    def test_dates_are_not_sums(self):
        self.assertIsNone(plan.arithmetic("How many days from 2026-12-16 to 2027-01-05?"))
        self.assertIsNone(plan.arithmetic("Days between 12/16/2026 and 1/5/2027"))
        p = contract.plan("j", "g", [contract.step("s1", "calc", "Days from 2026-12-16 to 2027-01-05")])
        self.assertFalse(plan.mark_code_able(p)["steps"][0]["code_able"])

    def test_no_code_for_words_or_plain_numbers(self):
        self.assertIsNone(plan.arithmetic("the year 2026 and 15 apples"))
        self.assertEqual(plan.arithmetic("(3 + 4)^2"), "(3 + 4)**2")


class Parse(unittest.TestCase):
    def test_fenced_json(self):
        p = plan.parse("Here you go:\n```json\n" + json.dumps(GOOD) + "\n```\nDone.", job="j-1", goal="g")
        self.assertEqual([s["id"] for s in p["steps"]], ["s1", "s2", "s3", "s4", "s5"])
        self.assertEqual(p["trap"], GOOD["trap"])
        self.assertEqual(p["steps"][4]["deps"], ["s2", "s3", "s4"])
        self.assertEqual(p["planner"], "L1")

    def test_bare_list_renumbered_and_coerced(self):
        raw = [{"kind": "ponder", "title": "Find the totals"},
               {"id": "x", "kind": "calc", "title": "Add them", "deps": [None, "x", "later"], "format": "weird"},
               {"title": "Say it", "deps": ["x"]}]
        p = plan.parse("noise " + json.dumps(raw) + " tail", job="j", goal="g", planner="fake")
        self.assertEqual([s["id"] for s in p["steps"]], ["s1", "s2", "s3"])
        self.assertEqual(p["steps"][0]["kind"], "draft")
        self.assertEqual(p["steps"][1]["output"]["format"], "short_text")
        self.assertEqual(p["steps"][1]["deps"], [])           # self and unknown deps dropped
        self.assertEqual(p["steps"][2]["deps"], ["s2"])       # old id "x" mapped to s2
        self.assertEqual(plan.check(p), [])

    def test_capped_and_forward_deps_dropped(self):
        raw = {"steps": [{"id": f"s{i}", "kind": "extract", "title": f"t{i}", "deps": [f"s{i + 1}"]}
                         for i in range(1, 10)]}
        p = plan.parse(json.dumps(raw), job="j", goal="g")
        self.assertEqual(len(p["steps"]), contract.MAX_STEPS)
        self.assertTrue(all(s["deps"] == [] for s in p["steps"]))

    def test_json_without_schema_gets_one(self):
        p = plan.parse('[{"kind": "extract", "title": "t", "format": "json"}]', job="j", goal="g")
        self.assertEqual(plan.check(p), [])

    def test_prose_brackets_before_the_plan(self):
        p = plan.parse("See note [1] first. " + json.dumps(GOOD), job="j", goal="g")
        self.assertEqual(len(p["steps"]), 5)

    def test_wrong_types_do_not_crash(self):
        junk = [{"kind": ["x"], "size": {}, "format": ["json"], "title": "t", "checks": 5, "lang": 3,
                 "votes": {"start": "two", "max": True}}]
        p = plan.parse(json.dumps(junk), job="j", goal="g")
        self.assertEqual((p["steps"][0]["kind"], p["steps"][0]["size"]), ("draft", "M"))
        self.assertEqual(plan.check(p), [])
        with self.assertRaises(contract.ContractError):
            plan.parse("[1, 2, 3]", job="j", goal="g")

    def test_no_json(self):
        with self.assertRaises(contract.ContractError):
            plan.parse("I think you should just do it.", job="j", goal="g")


class Templates(unittest.TestCase):
    def test_compare_walkthrough(self):
        c = intake.make_card(W2)
        p = plan.template_plan(c)
        self.assertEqual(p["planner"], "template")
        self.assertEqual(len(p["steps"]), 4)
        for s, angle in zip(p["steps"], ["upfront cost", "running cost", "lifespan", "upkeep"]):
            self.assertIn(angle, s["title"])
            self.assertEqual(s["output"]["format"], "json")
            self.assertEqual(set(s["output"]["schema"]), {"heat_pump", "gas_furnace", "source"})
            self.assertEqual(s["votes"], {"start": 2, "max": 3, "lead": 2})
        self.assertEqual(plan.check(p, c), [])

    def test_schedule_walkthrough(self):
        c = intake.make_card(W3, names=("Sam",))
        p = plan.template_plan(c)
        s1, s2 = p["steps"]
        self.assertTrue(s1["code_able"])
        self.assertEqual(s1["code"]["op"], "schedule")
        es = {e["name"]: e for e in s1["code"]["args"]["errands"]}
        self.assertEqual(set(es), {"dentist", "groceries", "gym", "post office"})
        self.assertEqual(es["dentist"]["start"], "10:00")
        self.assertEqual(es["post office"]["deadline"], "12:00")
        self.assertEqual((s2["kind"], s2["deps"]), ("draft", ["s1"]))
        self.assertEqual(plan.check(p, c, secrets=("Sam",)), [])
        self.assertNotIn("P_1", json.dumps(p["steps"]))

    def test_errand_minutes_and_clock(self):
        es = plan.errands(["gym for 1 hour", "pharmacy 15 min before 5pm", "lunch at 12:30"])
        self.assertEqual(es[0], {"name": "gym", "minutes": 60})
        self.assertEqual(es[1], {"name": "pharmacy", "deadline": "17:00", "minutes": 15})
        self.assertEqual(es[2]["start"], "12:30")

    def test_single_hard_item(self):
        c = contract.card("Design a cache eviction algorithm for a phone with 2 GB RAM", level=4, kind="BIG_THINKING",
                          route="SOLO_LAPTOP", width=1)
        p = plan.template_plan(c)
        self.assertEqual(len(p["steps"]), 1)
        self.assertEqual(p["steps"][0]["votes"], {"start": 2, "max": 3, "lead": 2})
        self.assertEqual(plan.check(p, c), [])

    def test_no_shape(self):
        self.assertIsNone(plan.template_plan(CODE_CARD))
        timed = contract.card("Write code for a backup job at 3am, a logger, and a mailer", level=5,
                              kind="CODE_OR_BUILD", route="SPLIT", deliverables=["a backup job at 3am", "a logger",
                                                                                 "a mailer"], width=3)
        self.assertIsNone(plan.template_plan(timed))      # a time in a coding job is not an errand list
        self.assertIsNone(plan.template_plan(intake.make_card("hi")))


class Make(unittest.TestCase):
    def test_prompt_file_and_copy(self):
        self.assertEqual(plan.PLAN_PROMPT, plan._PLAN_PROMPT_COPY)
        text = plan.fill_prompt(CODE_CARD)
        for must in ("trap", "JSON only", "NO code", "parser; shift; writer; tests", "Do NOT put the final answer"):
            self.assertIn(must.lower(), text.lower())
        self.assertNotIn("$", text)

    def test_template_needs_no_planner(self):
        p, log = plan.make(intake.make_card(W2))
        self.assertEqual(p["planner"], "template")
        self.assertEqual(log[0]["event"], "template")

    def test_replan_after_one_bad_plan(self):
        prompts = []
        bad = dict(GOOD, steps=GOOD["steps"][:4])

        def ask(prompt):
            prompts.append(prompt)
            return json.dumps(bad if len(prompts) == 1 else GOOD)

        p, log = plan.make(CODE_CARD, ask, planner="L1")
        self.assertIsNotNone(p)
        self.assertEqual(len(prompts), 2)
        self.assertIn("'tests'", prompts[1])                 # the problem list went back to the planner
        self.assertEqual([e["ok"] for e in log], [False, True])

    def test_none_after_two_bad_plans(self):
        replies = iter(["no plan here", json.dumps([{"id": "s1", "kind": "draft", "title": "Use P_1"}])])
        p, log = plan.make(CODE_CARD, lambda _: next(replies))
        self.assertIsNone(p)
        self.assertEqual({k: log[-1][k] for k in ("event", "tag")}, {"event": "give_up", "tag": "plan"})
        self.assertIn("L1 attempt 2: ", log[-1]["why"])               # N6: why it gave up, for the job log
        self.assertIn("carries personal slot", log[-1]["why"])
        self.assertEqual(sum(1 for e in log if e["event"] == "plan"), 2)
        self.assertEqual(log[0]["reply_head"], "no plan here")       # an unparsable reply is kept for the log

    def test_no_ask_and_no_template(self):
        p, log = plan.make(CODE_CARD)
        self.assertIsNone(p)
        self.assertEqual(log, [{"event": "no_planner"}])


# N6: complexity-d02 fell back in arms C and D ("no valid plan") with claude-fable-5-2 planning, while A and B passed.
RIDDLE = "If it takes 5 machines 5 minutes to make 5 parts, how long do 100 machines take to make 100 parts?"
FABLE_STEPS = [{"id": "s1", "kind": "reason", "size": "M", "format": "short_text", "deps": [],
                "title": "Work out how long one machine takes to make one part when 5 machines make 5 parts in "
                         "5 minutes"},
               {"id": "s2", "kind": "reason", "size": "M", "format": "short_text", "deps": ["s1"],
                "title": "Using the rate from s1, work out how long 100 machines take to make 100 parts"}]
FABLE_PLAN = {"facts": ["5 machines make 5 parts in 5 minutes"], "trap": "answering 100 minutes", "accept": [],
              "steps": FABLE_STEPS}


def riddle_card():
    return intake.make_card(RIDDLE, id="j-d02", budget_s=300, test_arm="C")


class FableStyle(unittest.TestCase):
    """Fable-style replies: prose or thinking first, fenced json, trailing words, steps nested or keyed by id."""

    def parsed(self, reply):
        return plan.parse(reply, job="j", goal=RIDDLE, planner="helm")

    def assert_plan(self, p, n=2):
        self.assertEqual([s["id"] for s in p["steps"]][:n], [f"s{i}" for i in range(1, n + 1)])
        self.assertEqual(p["steps"][1]["deps"], ["s1"])

    def test_prose_fence_and_trailing_commentary(self):
        reply = ("Let me think about the trap first: a quick answer says 100 minutes {not true}.\n\n```json\n"
                 + json.dumps(FABLE_PLAN, indent=2) + "\n```\n\nThis keeps every step small; [1] see above.")
        p = self.parsed(reply)
        self.assert_plan(p)
        self.assertEqual(p["trap"], "answering 100 minutes")

    def test_upper_case_fence_and_no_fence_with_trailing_text(self):
        self.assert_plan(self.parsed("```JSON\n" + json.dumps(FABLE_PLAN) + "\n```"))
        self.assert_plan(self.parsed("Here it is: " + json.dumps(FABLE_PLAN) + " Hope this helps!"))

    def test_thinking_block_sketch_is_not_the_plan(self):
        sketch = json.dumps([{"id": "s1", "kind": "draft", "title": "just answer it"}])
        reply = f"<thinking>A first idea: {sketch}. No, two steps is better.</thinking>\n" + json.dumps(FABLE_PLAN)
        p = self.parsed(reply)
        self.assertEqual(len(p["steps"]), 2)
        self.assertIn("one machine", p["steps"][0]["title"])

    def test_nested_and_keyed_steps(self):
        self.assert_plan(self.parsed(json.dumps({"plan": FABLE_PLAN})))
        p = self.parsed(json.dumps({"plan": {**FABLE_PLAN, "steps": {s["id"]: {k: v for k, v in s.items() if k != "id"}
                                                                      for s in FABLE_STEPS}}}))
        self.assert_plan(p)
        self.assertEqual(p["facts"], FABLE_PLAN["facts"])               # the inner object's facts are kept
        self.assert_plan(self.parsed(json.dumps({"facts": [], "subtasks": FABLE_STEPS})))

    def test_trailing_commas_and_synonym_keys(self):
        reply = ('{"facts": [], "steps": [{"id": "s1", "instruction": "Find the rate of one machine", "size": "medium",'
                 ' "kind": "reason",}, {"id": "s2", "task": "Use it for 100 machines", "depends_on": "s1",'
                 ' "size": "small",},],}')
        p = self.parsed(reply)
        self.assert_plan(p)
        self.assertEqual([s["size"] for s in p["steps"]], ["M", "S"])
        self.assertEqual(p["steps"][0]["title"], "Find the rate of one machine")

    def test_code_able_without_an_op_goes_to_a_model(self):
        steps = [dict(FABLE_STEPS[0], code_able=True), FABLE_STEPS[1]]
        p = self.parsed(json.dumps({"steps": steps}))
        self.assertFalse(p["steps"][0]["code_able"])
        self.assertEqual(plan.check(p, riddle_card()), [])

    def test_code_step_tests_under_another_key(self):
        for key, where in (("test_cases", None), ("asserts", None), ("unit_tests", None), ("tests", "code")):
            with self.subTest(key=key, where=where):
                st = {"id": "s1", "kind": "code", "format": "code", "title": "Write add(a, b)"}
                tests = ["assert add(2, 3) == 5", {"input": [1, 1], "expected": 2}]
                if where:
                    st[where] = {key: tests}
                else:
                    st[key] = tests
                p = self.parsed(json.dumps({"steps": [st]}))
                self.assertNotIn("untested", p)                          # F1 sees the tests: no replan needed
                self.assertEqual(plan.step_tests(p["steps"][0]), "assert add(2, 3) == 5")
                self.assertIn("exec", p["steps"][0]["checks"])

    def test_one_step_plan_passes(self):
        p = self.parsed(json.dumps({"steps": [{"id": "s1", "kind": "reason", "size": "L", "title": RIDDLE}]}))
        self.assertEqual(plan.check(p, riddle_card(), expected_answer="5 minutes."), [])

    def test_answer_words_in_the_goal_are_no_leak(self):
        """The real cause of complexity-d02: the expected answer "5 minutes" is in the goal itself, so every plan
        quoting the goal's facts was refused as "contains the expected answer", twice, then no valid plan."""
        card = riddle_card()
        asks = []

        def fable(prompt):
            asks.append(prompt)
            return "Here is the plan.\n```json\n" + json.dumps(FABLE_PLAN) + "\n```\nDone."
        p, log = plan.make(card, fable, expected_answer="5 minutes.", est_seconds=lambda s: 10, planner="helm")
        self.assertIsNotNone(p, log)
        self.assertEqual(len(asks), 1)
        # a real leak is still refused: the answer words are not in the goal
        q = plan.parse(json.dumps({"steps": [{"id": "s1", "kind": "reason", "title": "Say 7 hours"}]}), job="j",
                       goal="How long is the trip?")
        self.assertIn("the plan contains the expected answer",
                      plan.check(q, {"goal": "How long is the trip?"}, expected_answer="7 hours"))


if __name__ == "__main__":
    unittest.main()
