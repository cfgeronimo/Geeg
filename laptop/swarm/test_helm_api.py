"""The helm moves to cfg's API key when the plan runs low (cfg, 2026-12-16 "Yes, auto-switch"). No real key or network."""
import os
import shutil
import tempfile
import time
import unittest
from unittest import mock

import claudeapi
from helm import Helm, HelmError
from test_mind_chat import FakeClaude, delta

KEY = "sk-ant-test-not-real-1111"


def plan_lines(share, text="ok", reset=None, cost=None):
    info = {"status": "allowed", "unifiedWindows": {"five_hour": {"utilization": share, "resetsAt": reset}}}
    final = {"type": "result", "is_error": False, "result": text}
    if cost is not None:
        final["total_cost_usd"] = cost
    return [delta(text), {"type": "rate_limit_event", "rate_limit_info": info}, final]


class HelmApi(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.env = mock.patch.dict(os.environ, {"GEEG_CLAUDE_SPEND": self.dir, "GEEG_TOKEN_LOG": self.dir})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.dir, ignore_errors=True)

    def make(self, fake, key=KEY, **conf):
        box = {"on": True, **conf}
        return Helm(lambda: box, box.update, popen=fake, which=lambda n: "/usr/bin/claude", api_key=lambda: key), box

    def test_switches_to_the_key_past_the_hand_over_share_and_back_at_reset(self):
        reset = time.time() + 3600
        h, _ = self.make(FakeClaude(plan_lines(0.9, "on plan", reset)))
        r = h.complete([{"role": "user", "content": "hi"}])
        self.assertEqual((r["text"], r["api_key"]), ("on plan", False))      # this answer was on the plan
        self.assertNotIn("ANTHROPIC_API_KEY", h.popen.env)
        self.assertTrue(h.ready())                                              # no rest: it carries on
        st = h.status()
        self.assertTrue(st["on_api_key"])
        self.assertIn("90%", st["api_why"])
        self.assertAlmostEqual(h.api_until, reset, delta=1)

        fake = FakeClaude([delta("on key"), {"type": "result", "is_error": False, "result": "on key", "total_cost_usd": 0.0123}])
        fake.auth = {"loggedIn": True, "authMethod": "api_key"}
        h.popen = fake
        r = h.complete([{"role": "user", "content": "again"}])
        self.assertEqual((r["text"], r["api_key"]), ("on key", True))
        self.assertIn("API key", r["label"])
        self.assertEqual(fake.env.get("ANTHROPIC_API_KEY"), KEY)                # only in the child's environment
        self.assertNotIn("ANTHROPIC_API_KEY", os.environ)
        self.assertEqual([c for c in fake.calls if c[1:3] == ["auth", "status"]], [])    # no plan check on the key
        self.assertAlmostEqual(claudeapi.spent("helm"), 0.0123)
        self.assertEqual(h.status()["api_used"]["turns"], 1)
        self.assertNotIn(KEY, repr(h.status()))

        h.api_until = time.time() - 1                                           # the plan's window has reset
        h.popen = FakeClaude(plan_lines(0.1, "plan again"))
        r = h.complete([{"role": "user", "content": "later"}])
        self.assertEqual((r["text"], r["api_key"]), ("plan again", False))
        self.assertNotIn("ANTHROPIC_API_KEY", h.popen.env)

    def test_a_usage_limit_error_retries_once_on_the_key(self):
        calls = []

        def fake(cmd, **kw):
            calls.append(kw.get("env", {}).get("ANTHROPIC_API_KEY"))
            if len(calls) == 1:
                return FakeClaude([])(["claude", "auth", "status"], **kw)
            if len(calls) == 2:
                return FakeClaude([{"type": "result", "is_error": True, "result": "Claude AI usage limit reached"}], 1)(cmd, **kw)
            return FakeClaude([delta("rescued"), {"type": "result", "is_error": False, "result": "rescued"}])(cmd, **kw)
        h, _ = self.make(fake)
        r = h.complete([{"role": "user", "content": "x"}])
        self.assertEqual((r["text"], r["api_key"]), ("rescued", True))
        self.assertEqual(calls[1:], [None, KEY])
        self.assertIn("usage limit", h.status()["api_why"])

    def test_other_errors_still_rest(self):
        h, _ = self.make(FakeClaude([{"type": "result", "is_error": True, "result": "something broke"}], 1))
        with self.assertRaises(HelmError):
            h.complete([{"role": "user", "content": "x"}])
        self.assertFalse(h.ready())
        self.assertFalse(h.on_api())

    def test_off_switch_and_no_key_keep_the_old_hand_over(self):
        for kw in ({"key": None}, {"api_fallback": False}):
            h, _ = self.make(FakeClaude(plan_lines(0.9)), **kw)
            h.complete([{"role": "user", "content": "hi"}])
            self.assertFalse(h.on_api())
            self.assertFalse(h.ready())                    # rests: the laptop model answers, as before
            self.assertIn("laptop model", h.status()["last_error"])
        h, box = self.make(FakeClaude(plan_lines(0.9)))
        h.complete([{"role": "user", "content": "hi"}])
        self.assertTrue(h.on_api())
        self.assertFalse(h.set(api_fallback=False)["on_api_key"])
        self.assertFalse(box["api_fallback"])

    def test_key_gone_while_on_api(self):
        h, _ = self.make(FakeClaude(plan_lines(0.9)))
        h.complete([{"role": "user", "content": "hi"}])
        h._api_key = lambda: None
        with self.assertRaises(HelmError) as e:
            h.complete([{"role": "user", "content": "x"}])
        self.assertIn("key.dat", str(e.exception))
        self.assertFalse(h.on_api())


if __name__ == "__main__":
    unittest.main()
