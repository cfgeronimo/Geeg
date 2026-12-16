"""Front-door triage: direct unless the job really splits. Run: python test_triage.py"""
import json
import sqlite3
import threading
import unittest

import laptop_app as a
from learner import MIN_MODEL_B
from triage import Triage

KINDS = [k for k in MIN_MODEL_B if k.isupper()]
# (prompt, kind, mode): the labelled set the brief asks for
LABELLED = [
    ("what time is it in Tokyo", "QUICK_ANSWER", "direct"),
    ("how many ounces in a pound", "QUICK_ANSWER", "direct"),
    ("tell me a joke", "QUICK_ANSWER", "direct"),
    ("who wrote Dune", "QUICK_ANSWER", "direct"),
    ("what's 17 times 23", "QUICK_ANSWER", "direct"),
    ("play the next episode on jellyfin", "MEDIA_SERVER", "direct"),
    ("is the media server up", "MEDIA_SERVER", "direct"),
    ("write a termux script that pings my router", "SMALL_SCRIPT", "direct"),
    ("debug this function for me", "CODE_OR_BUILD", "direct"),
    ("refactor the settings screen", "CODE_OR_BUILD", "direct"),
    ("think through my budget step by step", "BIG_THINKING", "direct"),
    ("give me a plan for the weekend", "BIG_THINKING", "direct"),
    ("analyze why my sleep is off", "BIG_THINKING", "direct"),
    ("research the history of the OnePlus 5T", "LONG_RESEARCH", "direct"),
    ("look into how heat pumps work", "LONG_RESEARCH", "direct"),
    ("research and compare the Pixel 4a, the OnePlus 5T and the Moto G 5G as small model workers, with battery, heat and speed for each of them",
     "LONG_RESEARCH", "swarm"),
    ("do a deep dive and compare three note-taking apps versus plain text files, for each of search, sync and privacy",
     "LONG_RESEARCH", "swarm"),
    ("report on these articles: summarize each of the five and then say where they disagree with one another",
     "LONG_RESEARCH", "swarm"),
    ("compare tea and coffee", "LONG_RESEARCH", "direct"),          # a comparison, but small: one model does it
    ("delete my old photos", "QUICK_ANSWER", "direct"),
]


class TriageTest(unittest.TestCase):
    def make(self, ask=None, l1_only=None):
        db = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        return Triage(db, threading.Lock(), a.classify, KINDS, ask, a._KIND_RULES, l1_only)

    def test_labelled_prompts_by_rule_with_the_laptop_model_down(self):
        t = self.make(ask=lambda p, s: None)          # L1 offline: the rules decide
        for text, kind, mode in LABELLED:
            v = t.decide(text)
            self.assertEqual((v["kind"], v["mode"]), (kind, mode), text)
            self.assertIn(v["by"], ("rule", "fallback"))
        self.assertTrue(t.decide("delete my old photos")["needs_confirm"])
        self.assertTrue(t.decide("what's the latest news on Mars")["needs_web"])
        self.assertFalse(t.decide("who wrote Dune")["needs_confirm"])

    def test_short_sure_messages_never_reach_the_model(self):
        calls = []
        t = self.make(ask=lambda p, s: calls.append(p))
        self.assertEqual(t.decide("who wrote Dune")["by"], "rule")
        self.assertEqual(calls, [])

    def test_model_verdict_is_cached_and_guarded(self):
        calls = []

        def ask(prompt, schema):
            calls.append(prompt)
            return {"kind": "LONG_RESEARCH", "mode": "swarm", "needs_web": True, "needs_confirm": False, "est_parts": 3}
        t = self.make(ask)
        text = "research and compare the three phones as workers and then email the result to my brother, " + "x" * 80
        v = t.decide(text)
        self.assertEqual((v["mode"], v["by"], v["est_parts"]), ("swarm", "model", 3))
        self.assertTrue(v["needs_confirm"])           # the rules win on "ask first", whatever the model said
        again = t.decide("  " + text.upper())
        self.assertEqual((again["by"], again["mode"]), ("cache", "swarm"))
        self.assertEqual(len(calls), 1)               # a cache hit makes no model call

    def test_what_the_laptop_model_really_answered(self):
        """Seen live on the 9B: it counted 3 parts but said direct and called it a script."""
        text = ("research and compare the Pixel 4a, the OnePlus 5T and the Moto G 5G 2024 as small model workers, with battery "
                "life, heat and speed for each of them, and say which one to buy more of")
        t = self.make(lambda p, s: {"kind": "SMALL_SCRIPT", "mode": "direct", "needs_web": False, "needs_confirm": False, "est_parts": 3})
        v = t.decide(text)
        self.assertEqual((v["kind"], v["mode"], v["needs_confirm"]), ("LONG_RESEARCH", "swarm", False))   # "buy" in a question asks for nothing
        calls = []
        t = self.make(lambda p, s: calls.append(p) or {"kind": "BIG_THINKING", "mode": "direct", "needs_web": False,
                                                       "needs_confirm": False, "est_parts": 1})
        v = t.decide("I have three things going on this week and I am not sure which should come first, can you help me decide "
                     "what to do about the car, the dentist and the tax form")
        self.assertEqual((len(calls), v["by"], v["kind"], v["mode"], v["needs_web"]), (1, "model", "BIG_THINKING", "direct", False))
        self.assertTrue(t.decide("write it up and then email it to my brother")["needs_confirm"])
        self.assertTrue(t.decide("Delete my old photos")["needs_confirm"])
        self.assertFalse(t.decide("how do I delete a git branch")["needs_confirm"])

    def test_swarm_needs_two_parts_a_fitting_kind_and_a_kind_that_is_not_l1_only(self):
        long = "compare these options for each of us and " + "y" * 150
        one = self.make(lambda p, s: {"kind": "LONG_RESEARCH", "mode": "swarm", "needs_web": False, "needs_confirm": False, "est_parts": 1})
        self.assertEqual(one.decide(long)["mode"], "direct")
        code = self.make(lambda p, s: {"kind": "CODE_OR_BUILD", "mode": "swarm", "needs_web": False, "needs_confirm": False, "est_parts": 4})
        self.assertEqual(code.decide("debug the repo and " + long)["mode"], "direct")      # code is not a swarm kind
        lost = self.make(lambda p, s: {"kind": "LONG_RESEARCH", "mode": "swarm", "needs_web": False, "needs_confirm": False, "est_parts": 3},
                         l1_only=lambda kind: kind == "LONG_RESEARCH")
        self.assertEqual(lost.decide(long)["mode"], "direct")
        junk = self.make(lambda p, s: {"mode": "maybe"})
        self.assertEqual(junk.decide(long)["by"], "fallback")
        boom = self.make(lambda p, s: 1 / 0)
        self.assertEqual(boom.decide(long)["by"], "fallback")

    def test_ask_l1_sends_a_schema_and_is_none_when_l1_is_missing(self):
        import coordinator as c
        import tempfile
        from pathlib import Path
        s = c.Store(Path(tempfile.mkdtemp()) / "swarm.db")
        self.assertIsNone(a.ask_l1(s, fetch=lambda *x, **k: 1 / 0)("p", {}))
        s.upsert_worker({"id": "L1", "host": "127.0.0.1", "port": 8091, "model": "Qwen3.5-9B", "token": "t" * 24})
        s.db.execute("UPDATE workers SET healthy=1, last_seen=?", (__import__("time").time(),))
        seen = {}

        def fetch(url, token, body=None, timeout=5):
            seen.update(body)
            return {"choices": [{"message": {"content": json.dumps({"mode": "direct"})}}]}
        got = a.ask_l1(s, fetch)("p", {"type": "object"})
        self.assertEqual(got, {"mode": "direct"})
        self.assertEqual(seen["response_format"]["type"], "json_schema")
        self.assertEqual(seen["max_tokens"], 80)


if __name__ == "__main__":
    unittest.main()
