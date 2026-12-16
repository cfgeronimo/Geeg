"""Tests for split/contract.py (build order step 1): bad schema refused, template vars filled, no model name in
the rendered prompt, plan order and the result shape."""
import re
import unittest

from split import contract


class StepSchema(unittest.TestCase):
    def test_good_step_passes(self):
        self.assertEqual(contract.check_step(contract.step("s1", "draft", "write a line")), [])

    def test_bad_schema_refused(self):
        s = contract.step("s1", "draft", "x")
        cases = {
            "id must look like s1": dict(s, id="step-one"),
            "kind": dict(s, kind="poem"),
            "size": dict(s, size="XXL"),
            "output format": dict(s, output=dict(s["output"], format="essay")),
            "json output needs a schema": dict(s, output=dict(s["output"], format="json", schema=None)),
            "max_tokens": dict(s, output=dict(s["output"], max_tokens=0)),
            "no checks": dict(s, checks=[]),
            "unknown check": dict(s, checks=["vibes"]),
            "votes": dict(s, votes={"start": 3, "max": 2, "lead": 1}),
            "timeout_s": dict(s, timeout_s=1),
            "code_able step needs code.op": dict(s, code_able=True, code=None),
            "empty title": dict(s, title="  "),
        }
        for want, bad in cases.items():
            with self.subTest(want=want):
                problems = contract.check_step(bad)
                self.assertTrue(any(want in p for p in problems), problems)

    def test_exec_checks_with_a_target_are_known(self):
        s = contract.step("s1", "code", "f", format="code", checks=["hard", "format", "exec:tests/s5"])
        self.assertEqual(contract.check_step(s), [])

    def test_bad_card_refused(self):
        with self.assertRaises(contract.ContractError) as e:
            contract.card("", level=7, kind="CHAT", route="NOWHERE")
        for want in ("level", "route", "empty goal"):
            self.assertIn(want, str(e.exception))

    def test_card_keeps_slot_names_not_values(self):
        c = contract.card("text P_1", level=3, kind="CHAT", route="SOLO_LAPTOP", slots={"P_1": "Sam"})
        self.assertEqual(c["personal_slots"], ["P_1"])
        self.assertNotIn("Sam", repr(c))


class Render(unittest.TestCase):
    def test_vars_and_deps_filled(self):
        s = contract.step("s2", "extract", "Give the price", deps=["s1"], text="Context here.", format="json",
                          schema={"type": "object"}, template="t.v1", vars={"what": "price", "name": "a heat pump"})
        real = contract.load_template
        contract.load_template = lambda name: "{title}: the {what} of {name}.\n\n{inputs}{format_rule}"
        try:
            out = contract.render(s, {"s1": "4000 USD"})
        finally:
            contract.load_template = real
        self.assertIn("Give the price: the price of a heat pump.", out)
        self.assertIn("Context here.", out)
        self.assertIn("Result of s1:\n4000 USD", out)
        self.assertIn('{"type": "object"}', out)       # the format rule's {schema} was filled
        self.assertNotRegex(out, r"\{[a-z_]+\}")        # no unfilled {var} left

    def test_format_rules_filled_for_every_format(self):
        for fmt in contract.FORMATS:
            with self.subTest(fmt=fmt):
                s = contract.step("s1", "draft", "Do it", format=fmt, schema={"type": "object"}, lang="python")
                out = contract.render(s)
                self.assertNotRegex(out, r"\{(schema|lang|max_tokens)\}")

    def test_no_model_name_in_output(self):
        names = re.compile(r"(?i)\b(qwen|gemma|llama|claude|opus|haiku|sonnet|gpt|groq|deepseek|mistral|phi)\b")
        for fmt in contract.FORMATS:
            s = contract.step("s1", "draft", "Sum the costs", text="two numbers", format=fmt,
                              schema={"type": "object"}, lang="python")
            self.assertIsNone(names.search(contract.render(s, {"s0": "x"})), fmt)

    def test_missing_template_falls_back_to_generic(self):
        s = contract.step("s1", "draft", "Say hi", template="does.not.exist.v9")
        self.assertTrue(contract.render(s).startswith("Say hi"))


class PlanOrder(unittest.TestCase):
    def test_order_and_cycle(self):
        a = contract.step("s1", "draft", "a")
        b = contract.step("s2", "draft", "b", deps=["s1"])
        p = contract.plan("j", "g", [b, a])
        self.assertEqual(contract.order(p), ["s1", "s2"])
        a["deps"] = ["s2"]
        with self.assertRaises(contract.ContractError):
            contract.order(p)

    def test_missing_dep(self):
        p = contract.plan("j", "g", [contract.step("s1", "draft", "a", deps=["s9"])])
        with self.assertRaisesRegex(contract.ContractError, "missing step s9"):
            contract.order(p)


class ResultShape(unittest.TestCase):
    def test_result_fields(self):
        r = contract.result(None, by="P3", tokens_in="5", seconds=1.234)
        self.assertEqual(set(r), {"result", "text", "by", "model", "finish", "tokens_in", "tokens_out", "seconds",
                                  "simulated", "cost", "error"})
        self.assertEqual((r["text"], r["tokens_in"], r["seconds"]), ("", 5, 1.23))


if __name__ == "__main__":
    unittest.main()
