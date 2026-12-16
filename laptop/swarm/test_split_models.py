"""Tests for split/models.py and split/fakeclaude.py: the Claude model table, roles with overrides, and the fake
provider's mirror of claudeapi (offline; temp folders only)."""
import inspect
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from split import fakeclaude as fc
from split import models as M


class ModelsTest(unittest.TestCase):
    def test_table_and_prices(self):
        want = {"claude-fable-5-2": (8, 40), "claude-opus-5-5": (4, 20), "claude-opus-4-8": (5, 25),
                "claude-sonnet-5-5": (2, 10), "claude-sonnet-5": (2, 10), "claude-sonnet-4-6": (3, 15),
                "claude-haiku-5-5": (0.10, 0.50), "claude-haiku-4-5": (1, 5)}
        self.assertEqual({m: M.price(m) for m in M.MODELS}, want)
        self.assertEqual(set(M.SUBJECTS), set(want))
        self.assertEqual(M.price("claude-unknown"), M.UNKNOWN_PRICE)
        self.assertAlmostEqual(M.cost_usd("claude-opus-5-5", 1_000_000, 1_000_000), 24.0)
        self.assertAlmostEqual(M.cost_usd("claude-opus-5-5", 1_000_000, 0, batch=True), 2.0)
        self.assertEqual(M.cost_usd(None, 5, 5), 0.0)
        self.assertEqual(M.MODELS["claude-opus-5-5"]["default_effort"], "medium")
        self.assertEqual(M.MODELS["claude-fable-5-2"]["thinking"], "always")
        self.assertEqual(M.by_short("opus_5_5"), "claude-opus-5-5")
        self.assertEqual(M.subject_profile("claude-haiku-4-5"), "subject_haiku_4_5")

    def test_effort_for(self):
        self.assertIsNone(M.effort_for("claude-haiku-4-5", "low"))
        self.assertEqual(M.effort_for("claude-sonnet-4-6", "xhigh"), "high")
        self.assertEqual(M.effort_for("claude-fable-5-2", "medium"), "medium")
        self.assertIsNone(M.effort_for("claude-opus-5-5", None))

    def test_roles_and_overrides(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "roles.json"
            # cfg Dec 16 19:58Z: grading and test development on the top models, the subjects cheap. (The one place
            # the built-in picks are spelled out; every other test reads them from M.ROLES / M.role.)
            for r in ("next_batch_planner", "case_writer", "prompt_tuner", "top_judge", "safety_judge"):
                self.assertEqual(M.role(r, p), {"model": "claude-fable-5-2", "effort": "medium"})
            for r in ("helm_planner", "cheap_judge"):
                self.assertEqual(M.role(r, p), {"model": "claude-opus-5-5", "effort": "low"})
            for r in ("l1_standin", "log_triage"):
                self.assertEqual(M.role(r, p), {"model": "claude-haiku-5-5", "effort": None})
            self.assertEqual(M.roles(p), M.ROLES)                                        # no roles.json: built-ins
            p.write_text(json.dumps({"top_judge": {"model": "claude-sonnet-4-6", "effort": "xhigh"},
                                     "case_writer": "claude-haiku-4-5", "cheap_judge": {"model": "gpt-x"}}))
            self.assertEqual(M.role("top_judge", p), {"model": "claude-sonnet-4-6", "effort": "high"})  # stepped down
            self.assertEqual(M.role("case_writer", p), {"model": "claude-haiku-4-5", "effort": None})
            self.assertEqual(M.role("cheap_judge", p), M.ROLES["cheap_judge"])           # unknown model ignored
            with mock.patch.dict(os.environ, {"GEEG_ROLES": str(p)}):
                self.assertEqual(M.roles()["top_judge"]["model"], "claude-sonnet-4-6")
            with mock.patch.dict(os.environ, {"GEEG_ROOT": tmp}):
                os.environ.pop("GEEG_ROLES", None)
                self.assertEqual(M.roles_path(), Path(tmp) / "split" / "roles.json")
            p.write_text("not json")
            self.assertEqual(M.role("top_judge", p), M.ROLES["top_judge"])             # broken file: built-in pick
        with self.assertRaises(KeyError):
            M.role("nope")

    def test_rotation(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "roles.json"
            self.assertEqual(M.ROTATION, ("claude-haiku-5-5",))
            self.assertEqual(M.rotation(p), ("claude-haiku-5-5",))            # no roles.json: cheapest only
            self.assertTrue(set(M.rotation(p)) <= set(M.SUBJECTS))
            p.write_text(json.dumps({"rotation": ["claude-sonnet-5-5", "gpt-x", "claude-haiku-4-5"]}))
            self.assertEqual(M.rotation(p), ("claude-sonnet-5-5", "claude-haiku-4-5"))   # unknown model dropped
            self.assertEqual(M.roles(p), M.ROLES)                                    # rotation key is not a role
            for bad in ({"rotation": []}, {"rotation": ["gpt-x"]}, {"rotation": "claude-opus-5-5"}):
                p.write_text(json.dumps(bad))
                self.assertEqual(M.rotation(p), M.ROTATION)
            p.write_text("not json")
            self.assertEqual(M.rotation(p), M.ROTATION)


class FakeClaudeTest(unittest.TestCase):
    def test_mirrors_claudeapi(self):
        import claudeapi
        for name in ("complete", "batch_submit", "batch_results", "spent", "remaining"):
            self.assertEqual(inspect.signature(getattr(fc, name)), inspect.signature(getattr(claudeapi, name)), name)
        for name in ("ClaudeAPIError", "BudgetExhausted", "RateLimited"):
            self.assertTrue(issubclass(getattr(fc, name), Exception))
        self.assertTrue(issubclass(fc.BudgetExhausted, fc.ClaudeAPIError))
        self.assertTrue(issubclass(fc.RateLimited, fc.ClaudeAPIError))
        self.assertEqual(set(claudeapi.PRICES) - set(fc.PRICES), set())

    def test_complete_json_refusal_and_money(self):
        api = fc.FakeClaudeApi(lambda req: {"stop_reason": "refusal"} if "bad" in req["prompt"] else '{"a": 1}',
                               budget_usd=1.0, day_usd=0.5)
        r = api.complete("good", model="claude-haiku-5-5", json_schema={"type": "object"}, tag="t")
        self.assertEqual((r["json"], r["stop_reason"]), ({"a": 1}, "end_turn"))
        for k in ("text", "stop_reason", "tokens_in", "tokens_out", "cache_read", "cache_write", "cost_usd",
                  "request_id", "model"):
            self.assertIn(k, r)
        r = api.complete("bad", model="claude-haiku-5-5", json_schema={"type": "object"})
        self.assertEqual(r["stop_reason"], "refusal")
        self.assertNotIn("json", r)
        self.assertEqual(set(api.remaining()), {"total", "today"})
        self.assertGreater(api.spent("t"), 0)
        with self.assertRaises(fc.ClaudeAPIError):
            api.complete("")
        with self.assertRaises(fc.BudgetExhausted):
            api.complete("x", model="claude-fable-5-2", max_tokens=100_000)

    def test_batches(self):
        api = fc.FakeClaudeApi(batch_status="in_progress")
        bid = api.batch_submit([{"custom_id": "a", "prompt": "hi", "model": "claude-haiku-5-5"}], tag="dev")
        self.assertIsNone(api.batch_results(bid)["results"])
        api.batch_status = "ended"
        got = api.batch_results(bid)
        self.assertEqual((got["status"], got["results"]["a"]["text"]), ("ended", "ok"))
        self.assertAlmostEqual(api.spent("dev"), got["results"]["a"]["cost_usd"])
        with self.assertRaises(fc.ClaudeAPIError):
            api.batch_submit([{"custom_id": "x", "prompt": "a"}, {"custom_id": "x", "prompt": "b"}])

    def test_module_level(self):
        fc.reset(lambda req: "hello")
        self.assertEqual(fc.complete("q", model="claude-haiku-5-5")["text"], "hello")
        self.assertIn("total", fc.remaining())
        fc.reset()


if __name__ == "__main__":
    unittest.main()
