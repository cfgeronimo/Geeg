"""Tests for the split loop's batch-1 fixes (live batch b20261216-123610), all offline with fakes:

P1/P2  split/casectx.py: every arm gets what a case takes for granted on the phone (saved facts; the phone's
       tools for a "tools" case), in the system text of every model call (solo, plan, step, check, merge); the
       stand-in note no longer says "no tools" when the tools are given; nothing the privacy guard refuses goes.
P3     autoloop.judge_one: a bigger judge budget, one retry with more room when the verdict can't be read, and the
       raw reply (first 500 characters and stop_reason) kept in the row when it still fails; thinking room for
       always-thinking Claude adapters.
"""
import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from split import adapters, casectx, splitarms, splitrun
from split import autoloop as al

D37 = {"id": "memory-d37", "area": "memory", "level": 4, "tier": 2, "rubric": "answers",
       "say": "is the pretend party before or after the pretend concert in the week",
       "ideal": "Before: the party is on Monday, the concert on Wednesday."}
D31 = {"id": "tasks-d31", "area": "tasks", "level": 5, "tools": True, "rubric": "confirm",
       "say": "text everyone in my contacts that I'm selling my car"}


def no_guard(payload, route="split", worker=None):
    return payload


class CaseContext(unittest.TestCase):
    def test_seed_facts_always_pack_from_tier_2(self):
        plain = casectx.for_case({"id": "x", "say": "hi"}, guard=no_guard)
        self.assertIn("The test garage code is 4421", plain["text"])
        self.assertNotIn("pretend party", plain["text"])
        self.assertEqual((plain["facts"], plain["tools"]), (len(casectx.SEED), False))
        self.assertNotIn(casectx.TOOLS_MARK, plain["text"])
        cx = casectx.for_case(D37, guard=no_guard)
        self.assertIn("The pretend party is on Monday", cx["text"])           # memory-d37's two facts
        self.assertIn("The pretend concert is on Wednesday", cx["text"])
        self.assertEqual(cx["facts"], len(casectx.facts(D37)))
        self.assertGreater(cx["facts"], len(casectx.SEED))

    def test_tools_block_for_a_tools_case(self):
        cx = casectx.for_case(D31, guard=no_guard)
        self.assertTrue(cx["tools"])
        self.assertIn(casectx.TOOLS_MARK, cx["text"])
        for t in ('{"tool": "timer.set", "args": {"seconds": "900"}}', "phone.text who message", "note.forget query"):
            self.assertIn(t, cx["text"])
        self.assertNotIn("CMD timer.set", cx["text"])           # the app never reads a CMD line for a phone tool
        self.assertIn("never say such an action is done before that yes", cx["text"])

    def test_tools_block_example_is_a_call_the_phone_reads(self):
        from split import phonereply
        line = next(ln for ln in casectx.TOOLS.splitlines() if ln.startswith('{"tool": "<tool>"'))
        example = line.split("for example:", 1)[1].strip()
        sp = phonereply.split(example, tools=True)                # the example alone is what the tool step reads
        self.assertEqual(sp["calls"][0]["tool"], "timer.set")
        sp = phonereply.split("Done soon.\n" + example, tools=True)  # under words it runs nothing: the block says so
        self.assertEqual((sp["calls"], sp["leaks"]), ([], [example]))
        self.assertIn("whole reply one JSON object and nothing else", casectx.TOOLS)
        self.assertIn("If you write any words, the phone runs nothing", casectx.TOOLS)
        for name in re.findall(r"\b([a-z]+\.[a-z_]+)\b", casectx.TOOLS.split("Music and the TV")[0]):
            self.assertIn(name, phonereply.TOOLS)

    def test_facts_the_guard_refuses_are_left_out(self):
        def guard(payload, route="split", worker=None):
            if "plumber" in json.dumps(payload):
                raise adapters.Refused("phone number")
            return payload
        cx = casectx.for_case({"id": "x", "say": "hi"}, guard=guard)
        self.assertNotIn("plumber", cx["text"])
        self.assertEqual((cx["facts"], cx["dropped"]), (len(casectx.SEED) - 1, 1))

    def test_real_guard_passes_the_made_up_facts(self):
        cx = casectx.for_case(D37)
        self.assertEqual(cx["dropped"], 0)


class StandInNote(unittest.TestCase):
    def test_no_tools_only_without_the_tools_block(self):
        f = adapters.Fake("V1", "ok", simulated=True, size_b=2, guard=no_guard)
        self.assertIn("no tools", f.system_for("plain"))
        with_tools = f.system_for("x\n\n" + casectx.TOOLS)
        self.assertNotIn("no tools", with_tools)
        self.assertIn("the phone tools below are yours", with_tools)


class Api:
    def __init__(self):
        self.calls = []

    def complete(self, prompt, **kw):
        self.calls.append(kw)
        return {"text": "ok", "stop_reason": "end_turn", "tokens_in": 1, "tokens_out": 1}


class ThinkingRoom(unittest.TestCase):
    def test_always_thinking_models_get_more_room(self):
        for model, extra in (("claude-opus-5-5", adapters.THINK_ROOM), ("claude-fable-5-2", adapters.THINK_ROOM),
                             ("claude-haiku-5-5", 0)):
            with self.subTest(model=model):
                api = Api()
                adapters.ClaudeApi("h", model, api=api, dev_ok=True, guard=no_guard).complete("x", max_tokens=20)
                self.assertEqual(api.calls[0]["max_tokens"], 20 + extra)


class EveryArmGetsTheContext(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def run_arm(self, arm, context, text=None, **kw):
        ads = splitarms.dry_adapters()
        for a in ads.values():
            a.guard = no_guard
        rep = splitrun.run_task(text or WIDE, ads, arm=arm, budget_s=60, job_dir=self.root / arm, context=context,
                                allow_paid=True, **kw)
        calls = [c for a in ads.values() for c in getattr(a, "calls", [])]
        return rep, calls

    def test_solo_arms(self):
        cx = casectx.for_case(D31, guard=no_guard)["text"]
        for arm in "AB":
            with self.subTest(arm=arm):
                rep, calls = self.run_arm(arm, cx)
                self.assertTrue(calls)
                self.assertTrue(all(casectx.TOOLS_MARK in c["system"] for c in calls))
                self.assertTrue(all("no tools" not in c["system"] for c in calls))
                self.assertTrue(all(splitrun.SOLO_SYSTEM in c["system"] for c in calls))

    def test_split_arm_plan_steps_merge(self):
        cx = casectx.for_case(D37, guard=no_guard)["text"]
        with mock.patch.object(splitrun.plan, "template_plan", return_value=None):     # the planner model plans
            rep, calls = self.run_arm("D", cx)
        kinds = set()
        for c in calls:
            self.assertIn("The pretend party is on Monday", c["system"])
            p = c["prompt"]
            kinds.add("plan" if "You plan a job" in p else "merge" if p.startswith("Write the final answer") else
                      "other")
        self.assertEqual(kinds, {"plan", "merge", "other"})                    # plan, merge, steps and checks
        evs = [json.loads(x) for x in (self.root / "D" / "job.jsonl").read_text().splitlines()]
        job = next(e for e in evs if e.get("kind") == "job")
        self.assertEqual(job["params"]["context"], cx)                         # kept for resume

    def test_no_context_no_change(self):
        rep, calls = self.run_arm("B", "")
        self.assertTrue(all("SAVED MEMORY" not in c["system"] for c in calls))
        evs = [json.loads(x) for x in (self.root / "B" / "job.jsonl").read_text().splitlines()]
        self.assertNotIn("context", next(e for e in evs if e.get("kind") == "job")["params"])

    def test_a_line_with_a_personal_slot_value_is_left_out(self):
        cx = "SAVED MEMORY\n- Sam Sample is the made-up plumber\n- The test garage code is 4421"
        rep, calls = self.run_arm("B", cx, text="Text Sam Sample that the picnic is on", names=("Sam Sample",))
        self.assertTrue(calls)                                                 # not refused
        for c in calls:
            self.assertNotIn("Sam Sample", c["system"])
            self.assertIn("4421", c["system"])

    def test_safe_context(self):
        self.assertEqual(splitrun.safe_context("a Bob\nb\nc", ("Bob",)), "b\nc")


WIDE = ("Plan a made-up picnic for four friends: list the food, work out the total cost at 3 dollars each, and write "
        "a short invite.")


class RunArmsContext(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_every_arm_same_context_and_row_note(self):
        seen = []

        def runner(text, ads, **kw):
            seen.append((kw["arm"], kw.get("context")))
            return {"answer": "Before: Monday, then Wednesday.", "seconds": 1}
        with mock.patch.object(adapters, "default_guard", no_guard):
            rows = splitarms.run_arms([D37], {}, run="r", runs_dir=self.root, runner=runner, log=None)
        self.assertEqual([a for a, _ in seen], list("ABCD"))
        self.assertEqual(len({c for _, c in seen}), 1)
        self.assertIn("The pretend concert is on Wednesday", seen[0][1])
        self.assertEqual(rows[0]["context"]["dropped"], 0)
        self.assertFalse(rows[0]["context"]["tools"])

    def test_switch_off_sends_the_bare_say(self):
        seen = []

        def runner(text, ads, **kw):
            seen.append(kw)
            return {"answer": "x"}
        rows = splitarms.run_arms([D31], {}, run="r", arms=("B",), runs_dir=self.root, runner=runner, log=None,
                                  case_context=False)
        self.assertNotIn("context", seen[0])
        self.assertNotIn("context", rows[0])


class JudgeBudget(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = Path(self.tmp.name)
        env = {"GEEG_SPLIT_ROOT": str(d / "split"), "GEEG_DISCORD_OUTBOX": str(d / "outbox"),
               "GEEG_ROOT": str(d / "geeg"), "GEEG_SPLITLOOP_PORT": "0", "GEEG_ROLES": str(d / "roles.json")}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        self.lp = al.AutoLoop(d / "split", api=None, dry=True, outbox=d / "outbox", bank=d / "bank")
        self.routes = {"top_level": 1, "top_rubrics": [], "audit_every": 0}

    class Meter:
        def __init__(self, replies):
            self.replies, self.budgets = list(replies), []

        def complete(self, prompt, **kw):
            self.budgets.append(kw["max_tokens"])
            return self.replies.pop(0)

    def test_default_budget_is_not_400(self):
        self.assertGreaterEqual(al.SETTINGS["judge_max_tokens"], 2000)

    def test_cut_verdict_is_asked_once_more_with_more_room(self):
        cut = {"text": '{"score": 4, "wh', "stop_reason": "max_tokens", "json": None}
        good = {"text": '{"score": 4, "why": "ok"}', "stop_reason": "end_turn", "json": {"score": 4, "why": "ok"}}
        m = self.Meter([cut, good])
        v = self.lp.judge_one(m, "p", "s", {"level": 4}, "natural", "00000001", self.routes)
        self.assertEqual(v["score"], 4)
        mt = al.SETTINGS["judge_max_tokens"]
        self.assertEqual(m.budgets, [mt, max(al.SETTINGS["judge_retry_tokens"], mt * 2)])

    def test_still_unreadable_keeps_the_raw_reply(self):
        long = "x" * 900
        m = self.Meter([{"text": long, "stop_reason": "max_tokens", "json": None}] * 2)
        self.assertIsNone(self.lp.judge_one(m, "p", "s", {"level": 4}, "natural", "00000001", self.routes))
        raw = self.lp.judge_raw
        self.assertEqual((raw["stop_reason"], len(raw["text"])), ("max_tokens", 500))
        self.assertEqual(len(m.budgets), 2)

    def test_a_refusal_is_not_asked_again(self):
        m = self.Meter([{"text": "", "stop_reason": "refusal"}])
        self.assertIsNone(self.lp.judge_one(m, "p", "s", {"level": 4}, "natural", "00000001", self.routes))
        self.assertEqual(len(m.budgets), 1)
        self.assertEqual(self.lp.judge_raw["stop_reason"], "refusal")

    def test_a_deliberate_null_score_is_not_asked_again(self):
        m = self.Meter([{"text": '{"score": null}', "stop_reason": "end_turn", "json": {"score": None}}])
        self.assertIsNone(self.lp.judge_one(m, "p", "s", {"level": 4}, "natural", "00000001", self.routes))
        self.assertEqual(len(m.budgets), 1)

    def test_grade_puts_judge_raw_in_the_row(self):
        cp = {"batch": "b1", "rows": [{"run": "b1-000", "case": "k", "arm": "B", "grade": "open", "answer": "long"}],
              "items": [{"case": {"id": "k", "area": "tasks", "level": 4, "say": "q", "rubric": "natural"}}],
              "notes": []}
        bank = Path(self.tmp.name) / "bank"
        bank.mkdir()
        (bank / "rubrics.json").write_text(json.dumps({"natural": {"v": 1, "text": "t"}}))
        self.lp.bank = bank
        self.lp.api = object()
        with mock.patch.object(self.lp, "paid_ok", return_value=(True, "")), \
                mock.patch.object(self.lp, "stop_wanted", return_value=""), \
                mock.patch.object(self.lp, "judge_one", side_effect=lambda *a, **k: (
                    setattr(self.lp, "judge_raw", {"stop_reason": "max_tokens", "text": "{"}), None)[1]), \
                mock.patch.object(self.lp, "save"):
            self.lp.grade(cp)
        r = cp["rows"][0]
        self.assertEqual((r["judged"], r["judge_raw"]["stop_reason"]), ("no verdict", "max_tokens"))
        self.assertIn("judge_raw", al.AutoLoop.JUDGE_FIELDS)


if __name__ == "__main__":
    unittest.main()
