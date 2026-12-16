"""claudeapi: requests, the spend ledger and its caps, retries, batches. No network, no real key."""
import io
import json
import os
import shutil
import tempfile
import threading
import unittest
import urllib.error
from unittest import mock

import claudeapi as ca

KEY = "sk-ant-test-not-real-0000"


def msg(text="ok", stop="end_turn", model="claude-haiku-5-5", **usage):
    u = {"input_tokens": 100, "output_tokens": 20, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
    u.update(usage)
    return {"id": "msg_1", "model": model, "stop_reason": stop, "content": [{"type": "text", "text": text}], "usage": u}


def http_error(code, retry_after="0"):
    return urllib.error.HTTPError("u", code, "x", {"retry-after": retry_after},
                                  io.BytesIO(json.dumps({"error": {"message": f"err {code}"}}).encode()))


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.env = mock.patch.dict(os.environ, {"GEEG_CLAUDE_SPEND": self.dir, "GEEG_TOKEN_LOG": self.dir})
        self.env.start()
        self.key = mock.patch.object(ca.cloud, "_from_keydat", lambda n: KEY)
        self.key.start()
        self.sleep = mock.patch.object(ca.time, "sleep", lambda s: None)
        self.sleep.start()
        self.calls = []

    def tearDown(self):
        self.sleep.stop()
        self.key.stop()
        self.env.stop()
        shutil.rmtree(self.dir, ignore_errors=True)

    def caps(self, **caps):
        d = ca._load()
        d["caps"] = caps
        ca._save(d)

    def fake(self, *answers):
        answers = list(answers)

        def http(method, url, body, timeout, beta=""):
            self.calls.append({"method": method, "url": url, "body": body, "beta": beta})
            a = answers.pop(0)
            if isinstance(a, Exception):
                raise a
            return a if isinstance(a, tuple) else (a, {"request-id": "req_1"})
        return http


class Complete(Base):
    def test_shape_cost_and_ledger(self):
        r = ca.complete("hi", model="claude-haiku-5-5", system="rules", max_tokens=64, tag="split-loop",
                        http=self.fake(msg(cache_read_input_tokens=1000, cache_creation_input_tokens=200)))
        self.assertEqual(set(r) >= {"text", "stop_reason", "tokens_in", "tokens_out", "cache_read", "cache_write",
                                    "cost_usd", "request_id", "model"}, True)
        self.assertEqual((r["text"], r["request_id"], r["cache_read"], r["cache_write"]), ("ok", "req_1", 1000, 200))
        want = (100 * 0.10 + 20 * 0.50 + 1000 * 0.01 + 200 * 0.10 * 1.25) / 1e6
        self.assertAlmostEqual(r["cost_usd"], want, places=9)
        self.assertAlmostEqual(ca.spent(), want, places=6)
        self.assertAlmostEqual(ca.spent("split-loop"), want, places=6)
        self.assertEqual(ca.spent("other"), 0)
        self.assertEqual(ca._load()["pending"], {})
        body = self.calls[0]["body"]
        self.assertEqual(body["system"][0]["cache_control"], {"type": "ephemeral"})
        self.assertEqual(body["output_config"], {"effort": "low"})
        self.assertNotIn("thinking", body)
        self.assertNotIn("fallbacks", body)        # Haiku has no server-side fallback

    def test_opus_gets_refusal_fallback_and_json_schema(self):
        schema = {"type": "object", "properties": {"a": {"type": "integer"}}, "required": ["a"], "additionalProperties": False}
        r = ca.complete("x", model="claude-opus-5-5", max_tokens=32, json_schema=schema, cache_system=False,
                        http=self.fake(msg('{"a": 3}', model="claude-opus-5-5")))
        self.assertEqual(r["json"], {"a": 3})
        body = self.calls[0]["body"]
        self.assertEqual(body["fallbacks"], "default")
        self.assertEqual(self.calls[0]["beta"], ca.FALLBACK_BETA)
        self.assertEqual(body["output_config"]["format"], {"type": "json_schema", "schema": schema})
        self.assertNotIn("system", body)

    def test_refusal_is_returned_not_parsed(self):
        r = ca.complete("x", model="claude-sonnet-5-5", json_schema={"type": "object"},
                        http=self.fake(msg("", stop="refusal", model="claude-sonnet-5-5")))
        self.assertEqual(r["stop_reason"], "refusal")
        self.assertNotIn("json", r)

    def test_caps_block_before_sending(self):
        self.caps(total_usd=1.0, day_usd=0.001, tags={})
        with self.assertRaises(ca.BudgetExhausted):
            ca.complete("x", model="claude-opus-5-5", max_tokens=1000, http=self.fake())
        self.assertEqual(self.calls, [])
        self.caps(total_usd=None, day_usd=None, tags={"split-loop": {"day_usd": 0.0001}})
        with self.assertRaises(ca.BudgetExhausted):
            ca.complete("x", model="claude-opus-5-5", max_tokens=1000, tag="split-loop", http=self.fake())
        ca.complete("x", model="claude-haiku-5-5", max_tokens=10, tag="other", http=self.fake(msg()))   # other tags unaffected
        self.assertEqual(len(self.calls), 1)

    def test_remaining_counts_spend_and_reservations(self):
        self.caps(total_usd=10.0, day_usd=2.0, tags={"split-loop": {"day_usd": 1.0, "total_usd": 5.0}})
        ca.complete("x", model="claude-haiku-5-5", tag="split-loop", http=self.fake(msg(output_tokens=2_000_000)))
        left = ca.remaining("split-loop")
        self.assertAlmostEqual(left["total"], 10 - 1.00001, places=4)
        self.assertAlmostEqual(left["today"], 2 - 1.00001, places=4)
        self.assertAlmostEqual(left["tag_today"], 0.0, places=3)
        self.assertEqual(set(ca.remaining()), {"total", "today"})

    def test_unknown_model_is_charged_high(self):
        r = ca.complete("x", model="claude-new-thing", http=self.fake(msg(model="claude-new-thing")))
        self.assertAlmostEqual(r["cost_usd"], (100 * 10 + 20 * 50) / 1e6)

    def test_listed_prices_and_long_haiku(self):
        u = {"input_tokens": 1_000_000, "output_tokens": 1_000_000}
        for m, want in (("claude-fable-5-2", 48), ("claude-opus-4-8", 30), ("claude-sonnet-5", 12),
                        ("claude-sonnet-4-6", 18), ("claude-haiku-4-5", 6), ("claude-opus-5-5", 24)):
            self.assertAlmostEqual(ca.cost(m, u), want, msg=m)
        self.assertAlmostEqual(ca.cost("claude-haiku-5-5", {"input_tokens": 50_000, "output_tokens": 0}), 0.005)
        self.assertAlmostEqual(ca.cost("claude-haiku-5-5", {"input_tokens": 200_000, "output_tokens": 0}), 0.1)

    def test_retries_then_rate_limited(self):
        with self.assertRaises(ca.RateLimited):
            ca.complete("x", model="claude-haiku-5-5", http=self.fake(*[http_error(429)] * (ca.RETRIES + 1)))
        self.assertEqual(len(self.calls), ca.RETRIES + 1)
        self.assertEqual(ca._load()["pending"], {})       # the reservation is released
        self.assertEqual(ca.spent(), 0)

    def test_retry_recovers(self):
        r = ca.complete("x", model="claude-haiku-5-5", http=self.fake(http_error(529), http_error(500), msg("fine")))
        self.assertEqual(r["text"], "fine")

    def test_errors_never_carry_the_key(self):
        with self.assertRaises(ca.ClaudeAPIError) as e:
            ca.complete("x", model="claude-haiku-5-5", http=self.fake(http_error(401)))
        self.assertIn("refused", str(e.exception))
        self.assertNotIn(KEY, str(e.exception))
        self.assertNotIn(KEY, (open(os.path.join(self.dir, "spend.json"), encoding="utf-8").read()))

    def test_no_key(self):
        with mock.patch.object(ca.cloud, "_from_keydat", lambda n: None):
            with self.assertRaises(ca.ClaudeAPIError) as e:
                ca.complete("x", model="claude-haiku-5-5")
        self.assertIn("key.dat", str(e.exception))

    def test_parallel_writers_keep_the_total(self):
        def one():
            ca.complete("x", model="claude-haiku-5-5", tag="t", http=lambda *a, **k: (msg(), {}))
        ts = [threading.Thread(target=one) for _ in range(8)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertAlmostEqual(ca.spent("t"), 8 * (100 * 0.10 + 20 * 0.50) / 1e6, places=9)


class Batches(Base):
    def test_submit_poll_settle_once(self):
        reqs = [{"custom_id": "a", "prompt": "1", "model": "claude-haiku-5-5", "max_tokens": 50},
                {"custom_id": "b", "prompt": "2", "model": "claude-haiku-5-5", "max_tokens": 50}]
        bid = ca.batch_submit(reqs, tag="split-loop", http=self.fake({"id": "msgbatch_1"}))
        self.assertEqual(bid, "msgbatch_1")
        sent = self.calls[0]["body"]["requests"]
        self.assertEqual([r["custom_id"] for r in sent], ["a", "b"])
        self.assertNotIn("fallbacks", sent[0]["params"])      # Batches reject it
        self.assertEqual(len(ca._load()["pending"]), 1)

        running = ca.batch_results(bid, http=self.fake({"processing_status": "in_progress", "request_counts": {"processing": 2}}))
        self.assertIsNone(running["results"])

        lines = "\n".join([
            json.dumps({"custom_id": "b", "result": {"type": "succeeded", "message": msg("two")}}),
            json.dumps({"custom_id": "a", "result": {"type": "errored", "error": {"type": "error",
                                                                                   "error": {"message": "bad"}}}})])
        ended = {"processing_status": "ended", "request_counts": {"succeeded": 1, "errored": 1}, "results_url": "https://r"}
        done = ca.batch_results(bid, http=self.fake(ended, (lines, {})))
        self.assertEqual(done["results"]["b"]["text"], "two")
        self.assertEqual(done["results"]["a"], {"error": "bad"})
        half = (100 * 0.10 + 20 * 0.50) / 1e6 / 2
        self.assertAlmostEqual(ca.spent("split-loop"), half, places=9)
        self.assertEqual(ca._load()["pending"], {})
        ca.batch_results(bid, http=self.fake(ended, (lines, {})))          # read again: not charged twice
        self.assertAlmostEqual(ca.spent("split-loop"), half, places=9)

    def test_batch_respects_caps_and_duplicate_ids(self):
        self.caps(total_usd=0.00001, day_usd=None, tags={})
        with self.assertRaises(ca.BudgetExhausted):
            ca.batch_submit([{"custom_id": "a", "prompt": "x", "max_tokens": 1000}], http=self.fake())
        with self.assertRaises(ca.ClaudeAPIError):
            ca.batch_submit([{"custom_id": "a", "prompt": "x"}, {"custom_id": "a", "prompt": "y"}], http=self.fake())
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
