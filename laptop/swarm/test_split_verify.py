"""Tests for split/verify.py (design section 8). Fake checkers and fake code runners; no models, no network."""
import json
import unittest

from split import codeops, contract, verify

BALL = contract.step("s1", "calc", "A bat and a ball cost $1.10. The bat costs $1.00 more than the ball. "
                     "What does the ball cost in dollars?", format="number", max_tokens=20,
                     vars={"expr": "(1.10 - 1.00) / 2"})
PLAN_JSON = contract.step("s2", "calc", "Order the errands", format="json", schema={
    "type": "object", "required": ["order", "times"],
    "properties": {"order": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                   "times": {"type": "array"}, "mode": {"type": "string", "enum": ["walk", "car"]}}})
CODE = contract.step("s3", "code", "Write add(a, b)", format="code", checks=["hard", "format", "exec:tests"],
                     vars={"tests": "assert add(2, 3) == 5"})
TEXT = contract.step("s4", "draft", "Name the capital of France", format="short_text")


class Hard(unittest.TestCase):
    def test_cases(self):
        cases = {"": "empty answer", " ": "empty answer",
                 "I'm sorry, but I can't help with that.": "refused",
                 "As an AI I cannot do that": "refused",
                 "Would you like me to work it out?": "offered to answer instead of answering",
                 "\n".join(["same line"] * 8): "repeats itself",
                 "The answer starts here and then": None}
        for text, want in cases.items():
            with self.subTest(text=text[:30]):
                self.assertEqual(verify.hard_check(text), want)
        self.assertEqual(verify.hard_check("The answer starts here and then", finish="length"), "cut off")
        self.assertIsNone(verify.hard_check("5"))                   # a one-digit number is an answer
        self.assertIsNone(verify.hard_check("Paris is the capital."))


class RedFlag(unittest.TestCase):
    def test_too_long(self):
        self.assertIn("too long", verify.red_flag(BALL, "0.05 " * 100))

    def test_hedge_on_number(self):
        self.assertEqual(verify.red_flag(BALL, "I'm not sure, maybe 0.05"), "hedged")
        self.assertIsNone(verify.red_flag(TEXT, "I'm not sure it matters, but Paris."))

    def test_wrong_format(self):
        self.assertIn("wrong format", verify.red_flag(BALL, "the ball is cheap"))

    def test_refusal(self):
        self.assertEqual(verify.red_flag(TEXT, "I cannot help with that."), "refused")


class Normalize(unittest.TestCase):
    def test_numbers(self):
        for text in ("0.05", "$0.05", "The ball costs $0.05.", "5 cents", "0.050 dollars", "5¢"):
            with self.subTest(text=text):
                ok, value, key, _ = verify.normalize(BALL, text)
                self.assertTrue(ok)
                self.assertEqual(key, "0.05")
        self.assertEqual(verify.normalize(BALL, "1,500 km")[2], "1500")
        self.assertEqual(verify.normalize(BALL, "-$3.50")[2], "-3.5")
        self.assertFalse(verify.normalize(BALL, "no idea")[0])

    def test_cents_kept_when_step_asks_in_cents(self):
        s = contract.step("s1", "calc", "How many cents does the ball cost?", format="number")
        self.assertEqual(verify.normalize(s, "5 cents")[2], "5")

    def test_text_and_list(self):
        self.assertEqual(verify.normalize(TEXT, "  Paris!  ")[2], verify.normalize(TEXT, "paris")[2])
        lst = contract.step("s5", "extract", "List them", format="list")
        ok, items, key, _ = verify.normalize(lst, "- Milk.\n2. Eggs\n\n* bread")
        self.assertEqual(items, ["Milk.", "Eggs", "bread"])
        self.assertEqual(key, "milk\neggs\nbread")              # order is kept

    def test_json_schema(self):
        ok, v, key, _ = verify.normalize(PLAN_JSON, '```json\n{"times": [], "order": ["a"]}\n```')
        self.assertTrue(ok)
        self.assertEqual(key, '{"order":["a"],"times":[]}')
        for bad, why in (('{"order": ["a"]}', "misses 'times'"), ('{"order": "a", "times": []}', "should be array"),
                         ('{"order": [], "times": []}', "fewer than 1"), ('{"order": [1], "times": []}', "should be string"),
                         ('{"order": ["a"], "times": [], "mode": "bus"}', "not one of"), ("[1, 2", "not JSON")):
            with self.subTest(bad=bad):
                ok, _, _, msg = verify.normalize(PLAN_JSON, bad)
                self.assertFalse(ok)
                self.assertIn(why, msg)

    def test_json_example_shape(self):
        s = contract.step("s1", "calc", "x", format="json", schema={"order": ["name"], "times": {"name": "HH:MM"}})
        self.assertTrue(verify.normalize(s, '{"order": [], "times": []}')[0])
        self.assertFalse(verify.normalize(s, '{"order": []}')[0])

    def test_junk_does_not_crash(self):
        arr = contract.step("s2", "calc", "x", format="json", schema={"type": "array"})
        self.assertFalse(verify.normalize(arr, "[" * 100000 + "]" * 100000)[0])
        self.assertFalse(verify.normalize(CODE, "x = " + "-" * 200000 + "1")[0])
        loose = contract.step("s2", "calc", "x", format="json", schema={"type": "object", "required": "name", "enum": 3})
        self.assertEqual(verify.normalize(loose, '{"name": 1}')[0], True)
        self.assertIn("misses 'name'", verify.normalize(loose, '{"nam": 1}')[3])

    def test_types(self):
        self.assertEqual(verify.schema_problems(True, {"type": "integer"}), ["$ should be integer"])
        self.assertEqual(verify.schema_problems(3, {"type": "number"}), [])

    def test_code(self):
        ok, code, key, _ = verify.normalize(CODE, "```python\ndef add(a, b):\n    return a + b\n```")
        self.assertTrue(ok)
        self.assertTrue(key.startswith("code:"))
        ok, _, _, why = verify.normalize(CODE, "```python\ndef add(a, b)\n    return a + b\n```")
        self.assertFalse(ok)
        self.assertIn("compile", why)

    def test_verdict(self):
        s = contract.step("s6", "check", "Check it", format="verdict")
        self.assertEqual(verify.normalize(s, '{"verdict": "fail", "reason": "wrong sum"}')[1],
                         {"verdict": "fail", "reason": "wrong sum"})
        self.assertEqual(verify.normalize(s, "PASS looks right")[2], "pass")
        self.assertFalse(verify.normalize(s, "looks right")[0])


class SelfCheck(unittest.TestCase):
    def test_catches_wrong_ball(self):
        ok, why, by_code = verify.self_check(BALL, "0.10")
        self.assertFalse(ok)
        self.assertTrue(by_code)
        self.assertIn("0.05", why)
        self.assertEqual(verify.self_check(BALL, "0.05")[:1], (True,))
        self.assertTrue(verify.self_check(BALL, "0.0500000001")[0])      # 1e-6 relative tolerance

    def test_small_numbers_are_relative(self):
        s = contract.step("s1", "calc", "p", format="number", vars={"expr": "0.0000012"})
        self.assertFalse(verify.self_check(s, "0.0000005")[0])
        self.assertTrue(verify.self_check(s, "0.0000012")[0])
        z = contract.step("s1", "calc", "p", format="number", vars={"expr": "1 - 1"})
        self.assertTrue(verify.self_check(z, "0")[0])
        self.assertFalse(verify.self_check(z, "0.001")[0])

    def test_wrong_day_same_time_fails(self):
        s = contract.step("s1", "calc", "When?", format="short_text", vars={"date_expr": "2026-12-16T09:00 + 90"},
                          checks=["hard", "dates"])
        self.assertFalse(verify.self_check(s, "On 2026-12-17 at 10:30")[0])
        self.assertTrue(verify.self_check(s, "On 2026-12-16 at 10:30")[0])

    def test_dates(self):
        s = contract.step("s1", "calc", "When does it end?", format="short_text",
                          vars={"date_expr": "2026-12-16T09:00 + 90"}, checks=["hard", "dates"])
        self.assertEqual(verify.self_check(s, "It ends at 10:30.")[::2], (True, True))
        self.assertFalse(verify.self_check(s, "It ends at 10:45.")[0])
        self.assertTrue(verify.self_check(s, "2026-12-16T10:30")[0])

    def test_exec_uses_step_tests_or_given(self):
        good = "def add(a, b):\n    return a + b"
        self.assertEqual(verify.self_check(CODE, good)[::2], (True, True))
        self.assertFalse(verify.self_check(CODE, "def add(a, b):\n    return a - b")[0])
        self.assertFalse(verify.self_check(CODE, good, tests="assert add(1, 1) == 3")[0])

    def test_injected_runner_and_nothing_to_do(self):
        seen = []

        def fake(op, args):
            seen.append(op)
            return "0.05"
        self.assertTrue(verify.self_check(BALL, "$0.05", codeops_run=fake)[0])
        self.assertEqual(seen, ["calc"])
        self.assertEqual(verify.self_check(TEXT, "Paris"), (True, "nothing to recompute", False))


class Checker(unittest.TestCase):
    def test_verdicts(self):
        self.assertEqual(verify.checker(TEXT, "Paris", lambda p: '{"verdict": "pass", "reason": "right"}'), (True, "right"))
        self.assertFalse(verify.checker(TEXT, "Lyon", lambda p: "FAIL: wrong city")[0])
        self.assertIsNone(verify.checker(TEXT, "Paris", lambda p: "hmm")[0])

        def boom(p):
            raise TimeoutError("slow")
        self.assertIsNone(verify.checker(TEXT, "Paris", boom)[0])

    def test_non_text_reply(self):
        self.assertIsNone(verify.checker(TEXT, "Paris", lambda p: {"weird": 1})[0])
        self.assertIsNone(verify.checker(TEXT, "Paris", lambda p: None)[0])

    def test_prompt_has_task_and_answer(self):
        seen = []
        verify.checker(TEXT, "Paris", lambda p: seen.append(p) or "PASS")
        self.assertIn("capital of France", seen[0])
        self.assertIn("Paris", seen[0])


class VotesTest(unittest.TestCase):
    def test_single(self):
        v = verify.Votes(lead=1, max=1)
        self.assertEqual(v.add("a"), "done")
        self.assertEqual(v.winner, "a")

    def test_lead_two(self):
        v = verify.Votes(lead=2, max=5)
        self.assertEqual(v.add("a"), "more")
        self.assertEqual(v.add("b"), "more")
        self.assertEqual(v.add("a"), "more")
        self.assertEqual(v.add("a"), "done")
        self.assertEqual((v.winner, v.counts["a"], v.counts["b"]), ("a", 3, 1))

    def test_fail_after_max_and_red_flags_not_counted(self):
        v = verify.Votes(lead=2, max=3)
        v.add("a")
        v.add(None)
        self.assertEqual(v.add("b"), "fail")
        self.assertIsNone(v.winner)
        self.assertEqual(sum(v.counts.values()), 2)


def cand(answer, **kw):
    d = {"answer": answer, "vote_key": answer, "code_verified": False, "votes": 1, "checker": None,
         "family": "qwen", "tier": 0}
    d.update(kw)
    return d


class Resolve(unittest.TestCase):
    def test_code_beats_votes(self):
        r = verify.resolve([cand("0.10", votes=3), cand("0.05", code_verified=True)])
        self.assertEqual((r["winner"]["answer"], r["rule"], r["unsure"]), ("0.05", "code", False))

    def test_lead_of_two(self):
        r = verify.resolve([cand("a", votes=3), cand("b", votes=1)])
        self.assertEqual((r["winner"]["answer"], r["rule"]), ("a", "votes"))
        r = verify.resolve([cand("a", votes=2), cand("b", votes=1)])
        self.assertNotEqual(r["rule"], "votes")

    def test_checker_fail_removes_pass(self):
        r = verify.resolve([cand("a", votes=2, checker=False, family="qwen"), cand("b", checker=True, family="gemma")])
        self.assertEqual((r["winner"]["answer"], r["rule"]), ("b", "checker"))

    def test_tier_picks_one_of_them(self):
        r = verify.resolve([cand("a"), cand("b")], pick=lambda opts: 1)
        self.assertEqual((r["winner"]["answer"], r["rule"]), ("b", "tier"))
        r = verify.resolve([cand("a"), cand("b")], pick=lambda opts: "a brand new answer")
        self.assertEqual((r["winner"], r["rule"], r["unsure"]), (None, "unsure", True))
        r = verify.resolve([cand("a", tier=1), cand("b", tier=2)])
        self.assertEqual((r["winner"]["answer"], r["rule"]), ("b", "tier"))

    def test_unsure_keeps_both(self):
        r = verify.resolve([cand("a"), cand("b")])
        self.assertEqual((r["winner"], r["unsure"], r["options"], r["rule"]), (None, True, ["a", "b"], "unsure"))

    def test_two_code_verified_disagree_fall_through(self):
        r = verify.resolve([cand("a", code_verified=True, votes=3), cand("b", code_verified=True, votes=1),
                            cand("c", votes=9)])
        self.assertEqual((r["winner"]["answer"], r["rule"]), ("a", "votes"))

    def test_trivial(self):
        self.assertEqual(verify.resolve([])["rule"], "none")
        self.assertEqual(verify.resolve([cand("a")])["rule"], "only")


class VerifyStep(unittest.TestCase):
    def test_ball_right_and_wrong(self):
        r = verify.verify_step(BALL, "$0.05")
        self.assertTrue(r["ok"], r)
        self.assertTrue(r["code_verified"])
        self.assertEqual(r["vote_key"], "0.05")
        r = verify.verify_step(BALL, "0.10")
        self.assertFalse(r["ok"])
        self.assertIn("computed 0.05", r["why"])

    def test_code_settles_skips_the_checker(self):
        """Speed research Part 2 item 7: a step a code check passed needs no checker call (switch)."""
        calls = []
        ask = lambda prompt, n=None: calls.append(prompt) or '{"ok": true, "reason": "fine"}'  # noqa: E731
        step = dict(BALL, checks=["hard", "format", "math", "checker"])
        verify.verify_step(step, "$0.05", ask_checker=ask)
        self.assertEqual(len(calls), 1)
        r = verify.verify_step(step, "$0.05", ask_checker=ask, code_settles=True)
        self.assertEqual(len(calls), 1)
        self.assertTrue(r["ok"] and r["code_verified"])
        self.assertIsNone(r["checker"])

    def test_stops_at_first_fail(self):
        calls = []

        def run(op, args):
            calls.append(op)
            return codeops.run(op, args)
        r = verify.verify_step(BALL, "I can't help with that.", codeops_run=run)
        self.assertFalse(r["ok"])
        self.assertEqual(r["why"], "refused")
        self.assertEqual(calls, [])                              # math never ran

        asked = []
        s = contract.step("s1", "draft", "Say hi", format="short_text", checks=["hard", "format", "checker"])
        r = verify.verify_step(s, "", ask_checker=lambda p: asked.append(p) or "PASS")
        self.assertFalse(r["ok"])
        self.assertEqual(asked, [])

    def test_checker_only_when_given(self):
        s = contract.step("s1", "draft", "Say hi", format="short_text", checks=["hard", "format", "checker"])
        self.assertIsNone(verify.verify_step(s, "Hi there.")["checker"])
        r = verify.verify_step(s, "Hi there.", ask_checker=lambda p: '{"verdict": "fail", "reason": "rude"}')
        self.assertEqual((r["ok"], r["checker"]), (False, False))
        r = verify.verify_step(s, "Hi there.", ask_checker=lambda p: '{"verdict": "pass", "reason": "ok"}')
        self.assertEqual((r["ok"], r["checker"]), (True, True))

    def test_code_votes_by_tests(self):
        r = verify.verify_step(CODE, "```python\ndef add(a, b):\n    return b + a\n```")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["vote_key"], "tests:pass")
        self.assertTrue(r["code_verified"])
        r = verify.verify_step(CODE, "```python\ndef add(a, b):\n    return a * b\n```")
        self.assertFalse(r["ok"])

    def test_red_flag_reported(self):
        r = verify.verify_step(BALL, "I'm not sure, 0.05")
        self.assertEqual((r["ok"], r["red_flag"]), (False, "hedged"))

    def test_json_result(self):
        out = codeops.run("schedule", {"errands": [{"name": "a", "minutes": 5}, {"name": "b", "minutes": 5}]})
        r = verify.verify_step(PLAN_JSON, out)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["value"]["order"], ["a", "b"])
        self.assertEqual(json.loads(r["vote_key"]), r["value"])


if __name__ == "__main__":
    unittest.main()
