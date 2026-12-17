"""Prompt builder: one spec, shaped per model family. Run: python test_prompts.py"""
import json
import unittest

import laptop_app as a
import prompts
from test_laptop_app import FakeFetch, drain, fresh

SPEC = {"kind": "research", "goal": "Compare the cost of A and B.",
        "context": [{"title": "Earlier part", "text": "A costs 10. " * 40}, {"title": "Whole job", "text": "z" * 30000}],
        "constraints": ["Facts and numbers only."], "output": {"words": 150}, "check": "A checker reads it.",
        "example": {"input": "Compare X and Y", "output": "X is 5, Y is 7."}}


class PromptTest(unittest.TestCase):
    def test_families(self):
        for name, fam in (("claude-opus-5-5", "claude"), ("Huihui-Qwen3.5-9B-abliterated.Q4_K_M", "qwen"),
                          ("gemma-4-E2B-it.i1-Q4_0", "gemma"), ("openai/gpt-oss-120b", "cloud"), (None, "generic")):
            self.assertEqual(prompts.family(name), fam)

    def test_claude_gets_xml_and_all_the_context_without_an_example(self):
        b = prompts.build(SPEC, "claude-opus-5-5")
        sys_, user = b["messages"][0]["content"], b["messages"][1]["content"]
        self.assertIn("<rules>", sys_)
        self.assertIn("<how_this_will_be_checked>", sys_)
        self.assertTrue(user.startswith("Compare the cost of A and B."))
        self.assertIn("<earlier_part>", user)
        self.assertEqual(b["dropped"], 0)
        self.assertNotIn("Example", user)
        self.assertIn("say what is missing", sys_)

    def test_a_small_qwen_gets_plain_labels_an_example_and_only_what_fits(self):
        b = prompts.build(SPEC, "Huihui-Qwen3.5-2B-abliterated.Q8_0", n_ctx=2048, max_tokens=300)
        user = b["messages"][1]["content"]
        self.assertIn("Earlier part:\n", user)                       # the most useful context is whole
        self.assertIn("Example:\nInput: Compare X and Y", user)
        self.assertLess(sum(prompts.tokens(m["content"]) for m in b["messages"]) + 300, 2048)
        self.assertIn(" …", user)                                    # the long one was cut to what was left
        self.assertNotIn("<rules>", b["messages"][0]["content"])
        self.assertFalse(b["thinking"])
        self.assertTrue(prompts.build({**SPEC, "kind": "BIG_THINKING"}, "Qwen3.5-9B")["thinking"])

    def test_gemma_has_no_system_turn(self):
        b = prompts.build(SPEC, "gemma-4-E2B-it", n_ctx=2048)
        self.assertEqual([m["role"] for m in b["messages"]], ["user"])
        self.assertTrue(b["messages"][0]["content"].startswith("You are a careful researcher."))

    def test_json_output_carries_its_schema(self):
        spec = {"kind": "classify", "goal": "Label it.", "output": {"format": "json", "schema": {"type": "object"}}}
        self.assertIn('{"type": "object"}', prompts.build(spec, "Qwen3.5-2B")["messages"][0]["content"])
        self.assertIn("<output_schema>", prompts.build(spec, "claude")["messages"][1]["content"])

    def test_job_parts_reach_each_worker_in_its_own_shape(self):
        s, l = fresh()
        l.knobs = {"baseline_rate": 0}
        seen = {}

        def l1(body):
            p = body["messages"][-1]["content"]
            seen.setdefault("l1", []).append(body["messages"])
            if p.startswith("Split this job"):
                return json.dumps([{"instruction": "cost of A", "kind": "research", "depends_on": []},
                                   {"instruction": "cost of B", "kind": "research", "depends_on": []}])
            if p.startswith("Combine"):
                return "A costs less than B."
            return json.dumps({"verdict": "pass", "reason": "ok"}) if p.startswith("You check") else "A part answer, long enough to pass."

        def phone(body):
            seen.setdefault("phone", []).append(body["messages"])
            p = body["messages"][-1]["content"]
            return json.dumps({"verdict": "pass", "reason": "ok"}) if p.startswith("You check") else "A part answer, long enough to pass."
        d, jobs = a.LearningDispatcher(s, l, fetch=FakeFetch({"L1": l1, "P1": phone, "P5": phone, "P9": phone})), a.Jobs(s, l)
        jid = jobs.add("compare the cost of A and B", None, "research")
        drain(d, jobs, 40)
        self.assertEqual(jobs.get(jid)["result"], "A costs less than B.")
        plan = seen["l1"][0]
        self.assertEqual(plan[0]["role"], "system")
        self.assertIn("You plan work for a team", plan[0]["content"])
        parts = [m for m in seen.get("phone", []) + seen["l1"] if m[-1]["content"].startswith("cost of ")]
        self.assertTrue(parts)
        self.assertIn("careful researcher", parts[0][0]["content"])
        self.assertIn("At most 150 words.", parts[0][0]["content"])
        self.assertIn("The whole job this part belongs to", parts[0][-1]["content"])
        merge = next(m for m in seen["l1"] if m[-1]["content"].startswith("Combine"))
        self.assertIn("never an outline", merge[0]["content"])


class BrainTest(unittest.TestCase):
    """Whichever model is chosen plans and merges; the parts go to the phones and the laptop model."""

    def setUp(self):
        from helm import Helm
        from test_mind_chat import FakeClaude, delta
        self.s, self.l = fresh()
        self.l.knobs = {"baseline_rate": 0}
        self.local = []

        def l1(body):
            p = body["messages"][-1]["content"]
            self.local.append(p[:20])
            if p.startswith("Split this job"):
                return json.dumps([{"instruction": "cost of A", "kind": "research", "depends_on": []},
                                   {"instruction": "cost of B", "kind": "research", "depends_on": []}])
            if p.startswith("Combine"):
                return "Local merge."
            return json.dumps({"verdict": "pass", "reason": "ok"}) if p.startswith("You check") else "A part answer, long enough to pass."
        self.d = a.LearningDispatcher(self.s, self.l, fetch=FakeFetch({"L1": l1, "P1": l1, "P5": l1, "P9": l1}))
        self.jobs = a.Jobs(self.s, self.l)
        plan = json.dumps([{"instruction": "cost of A", "kind": "research", "depends_on": []},
                           {"instruction": "cost of B", "kind": "research", "depends_on": []}])

        class Claude(FakeClaude):
            def __call__(inner, cmd, **kw):
                if "--system-prompt-file" in cmd:
                    system = open(cmd[cmd.index("--system-prompt-file") + 1], encoding="utf-8").read()
                    inner.lines = ([delta(plan), {"type": "result", "is_error": False, "result": plan}] if "plan work" in system else
                                   [delta("Claude's merge."), {"type": "result", "is_error": False, "result": "Claude's merge."}])
                    inner.systems = getattr(inner, "systems", []) + [system]
                return super().__call__(cmd, **kw)
        self.fake = Claude([])
        box = {"on": True}
        self.helm = self.d.helm = Helm(lambda: box, box.update, popen=self.fake, which=lambda n: "/usr/bin/claude")

    def test_claude_plans_and_merges_and_the_phones_do_the_parts(self):
        jid = self.jobs.add("compare the cost of A and B", None, "research", brain="helm")
        drain(self.d, self.jobs, 40)
        j = self.jobs.get(jid)
        self.assertEqual((j["state"], j["result"]), ("done", "Claude's merge."))
        self.assertEqual(self.s.get(j["plan_task"])["worker"], "Claude")
        self.assertEqual(self.s.get(j["merge_task"])["worker"], "Claude")
        self.assertTrue(all(self.s.get(p["task_id"])["worker"] != "Claude" for p in j["parts"]))     # no plan usage on the parts
        self.assertFalse(any(x.startswith(("Split this job", "Combine")) for x in self.local))
        self.assertIn("<rules>", self.fake.systems[-1])                 # the merge was shaped for Claude
        self.assertIn("correct anything you know to be wrong", self.fake.systems[-1])
        self.assertNotIn("Where you are", self.fake.systems[0])         # a job piece, not a chat

    def test_without_claude_the_laptop_model_takes_the_same_pieces(self):
        self.fake.auth = {"loggedIn": True, "authMethod": "api_key"}    # not the plan: the helm refuses and rests
        jid = self.jobs.add("compare the cost of A and B", None, "research", brain="helm")
        drain(self.d, self.jobs, 40)
        j = self.jobs.get(jid)
        self.assertEqual((j["state"], j["result"]), ("done", "Local merge."))
        self.assertEqual(self.s.get(j["plan_task"])["worker"], "L1")


if __name__ == "__main__":
    unittest.main()
