"""The two check groups that gate v1: nothing personal reaches a worker phone or a hosted model, and forgetting holds.

Every sender is tried with a made-up fact ("plum-tango"), a made-up person saved a moment before, an email address and
a phone number. Each request that leaves for a phone is recorded and searched.
"""
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path

import laptop_app as a
import recall
import screen
import tunedata
from chat import ChatEngine
from ladder import Ladder
from mind import Mind
from vault import Vault
from test_laptop_app import FakeFetch, drain, fresh
from test_mind_chat import PracticeTest
from test_tunedata import claude

SEEDS = ("plum-tango", "Zorander", "zed@example.org", "415-555-0199")


class Names(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        os.environ["GEEG_DENY_NAMES"] = str(Path(self.tmp) / "deny_names.txt")
        os.environ["GEEG_HEAVY_LOCK"] = str(Path(self.tmp) / "heavy.lock")
        self.mind = Mind(self.tmp)
        self.mind.add("PERSON", "Zorander is cfg's landlord and lives on the next street")
        screen.write_names(self.mind)

    def tearDown(self):
        os.environ.pop("GEEG_DENY_NAMES", None)
        os.environ.pop("GEEG_HEAVY_LOCK", None)
        self.mind.db.close()


class NothingPersonalToWorkers(Names):
    def test_the_screen_and_the_name_list(self):
        self.assertEqual(screen.names(), ["Zorander"])                       # not "cfg", not sentence words
        self.assertEqual(screen.looks_personal("ask zorander about the rent"), "a name from your memory")
        self.assertEqual(screen.looks_personal("write to zed@example.org"), "an email address")
        self.assertEqual(screen.looks_personal("call 415-555-0199 today"), "a phone number")
        self.assertEqual(screen.looks_personal("it is at 12 Oak Tree Road"), "a street address")
        for plain in ("What is 17 times 23?", "Summarise chapter 12 in 300 words", "The year 2026 had 365 days and 12 months",
                      "Sort 3, 1, 2 and return [1, 2, 3]"):
            self.assertIsNone(screen.looks_personal(plain), plain)
        self.assertIsNone(screen.check_messages([{"role": "system", "content": "You are Geeg, cfg's assistant. zed@example.org"},
                                                 {"role": "user", "content": "hello"}]))      # the app's own wording is not screened

    def test_names_and_places_in_self_and_fact_items_are_listed_too(self):
        self.mind.add("SELF", "My name is Carlosando and I live in Quimbytown near the river")
        self.mind.add("FACT", "My dentist Dr Velmora is open on Fridays; the Dune book is on the top shelf")
        screen.write_names(self.mind)
        got = screen.names()
        for n in ("Carlosando", "Quimbytown", "Velmora", "Zorander"):
            self.assertIn(n, got)
        for n in ("Dune", "Fridays", "cfg", "los"):
            self.assertNotIn(n, got)

    def test_a_memory_sync_rebuilds_the_name_list(self):
        from memsync import Sync
        s = Sync(self.mind)
        code, _ = s.apply({"format": 1, "device": "n30", "since": 0, "full": True, "head": 1,
                           "changes": [{"op": "put", "id": "9", "v": 1, "text": "Quillon fixes the car", "category": "PERSON"}]})
        self.assertEqual(code, 200)
        self.assertIn("Quillon", screen.names())

    def engine(self, phone_says="Canberra.", judge_says='{"pass": true, "why": ""}'):
        e, l, calls = PracticeTest().make(phone_says, judge_says)
        return e, [(u, json.dumps(b)) for u, b in calls], calls

    def to_phones(self, calls):
        return [json.dumps(b) for u, b in calls if ":8091" not in u]

    def test_chat_check_and_practice_keep_it_on_the_laptop(self):
        e, _, calls = self.engine()
        p1 = e.target("P1")
        for text in ("what does Zorander want", "mail zed@example.org for me", "text 415-555-0199 that I am late"):
            with self.assertRaises(screen.Kept):
                e.worker_ask(p1, threading.Event())([{"role": "user", "content": text}], 100)
            self.assertEqual(e.practice(text, "QUICK_ANSWER", [{"role": "user", "content": text}])["result"], "skipped")
            self.assertIsNone(e.check("what is the test word?", "It is plum-tango, Zorander said.", by="P1")["pass"])
        e.hub = None
        cid = e.mind.new_conversation()["id"]
        e.mind.add_message(cid, "user", "ask Zorander about the rent")
        evs = []                                                              # cfg picked a phone by name: refused in plain words
        e.turn(cid, "ask Zorander about the rent", {"model": "P1"}, lambda ev, d: evs.append((ev, d)))
        self.assertTrue(any(ev == "error" and "stays on the laptop" in json.dumps(d) for ev, d in evs), evs)
        self.assertEqual(self.to_phones(calls), [])
        e.worker_ask(e.target("L1"), threading.Event())([{"role": "user", "content": "what does Zorander want"}], 100)      # the laptop model may
        self.assertEqual(len(calls), 1)

    def test_a_plain_question_still_reaches_a_phone_without_earlier_personal_turns(self):
        e, _, calls = self.engine()
        e.hub = None
        cid = e.mind.new_conversation()["id"]
        e.mind.add_message(cid, "user", "what is the test word?")
        e.mind.add_message(cid, "assistant", "The test word is plum-tango.", {"worker": "L1", "memories": [1], "files": []})
        e.mind.add_message(cid, "user", "capital of Australia?")
        e.turn(cid, "capital of Australia?", {"model": "P1"}, lambda ev, d: None)
        sent = self.to_phones(calls)
        self.assertEqual(len(sent), 1)
        self.assertIn("capital of Australia", sent[0])
        for seed in SEEDS + ("test word",):
            self.assertNotIn(seed, sent[0])

    def test_a_personal_job_part_goes_to_the_laptop_model_only(self):
        s, l = fresh()
        f = FakeFetch()
        d = a.LearningDispatcher(s, l, fetch=f)
        plain = s.add_task({"prompt": "List three uses of a brick.", "kind": "QUICK_ANSWER", "max_tokens": 64, "job": 1})
        hot = [s.add_task({"prompt": "Draft a note to Zorander about the rent.", "kind": "QUICK_ANSWER", "max_tokens": 64, "job": 1}),
               s.add_task({"kind": "QUICK_ANSWER", "max_tokens": 64, "job": 1, "spec": {"kind": "QUICK_ANSWER", "goal": "Tidy this list.",
                           "context": [{"title": "Notes", "text": "reach me on 415-555-0199 or zed@example.org"}]}}),
               s.add_task({"prompt": "What should I tell Zorander?", "kind": "QUICK_ANSWER", "max_tokens": 64}, want_worker="P1")]
        drain(d, None, 30)
        for tid in hot:
            self.assertEqual(s.get(tid)["worker"], "L1", s.get(tid))
        self.assertEqual(s.get(plain)["state"], "completed")
        for wid, body in f.calls:
            if wid != "L1":
                for seed in SEEDS:
                    self.assertNotIn(seed, json.dumps(body))


class Forget(Names):
    def test_clearing_the_phones_history_clears_the_laptops_copy(self):
        r = recall.Recall(self.mind, None)
        line = lambda i, role, text: {"id": i, "c": 1, "role": role, "text": text, "at": 1_700_000_000_000 + i}      # noqa: E731
        r.take_lines([line(1, "USER", "the test word is plum-tango"), line(2, "ASSISTANT", "Noted.")], history=111)
        self.assertTrue(any("plum-tango" in h["text"] for h in r.search("what is the test word", 3, ("n30",))))
        r.take_lines([line(1, "USER", "which shelf for the paint"), line(2, "ASSISTANT", "The top one.")], history=111)      # same history: kept
        self.assertEqual(r.have_lines(), 2)
        r.take_lines([line(3, "USER", "the test word is plum-tango")], history=111)
        self.assertEqual(r.take_lines([line(1, "USER", "a new first line after the clear")], history=222), 1)
        self.assertFalse(any("plum-tango" in h["text"] for h in r.search("what is the test word plum-tango", 5, ("n30",))))
        self.assertEqual(r.take_lines([], history=0), 0)                      # cleared and still empty

    def test_a_forgotten_memory_leaves_the_index(self):
        r = recall.Recall(self.mind, None)
        m = self.mind.add("FACT", "The test word is plum-tango")
        r.sync_memory()
        self.assertTrue(any("plum-tango" in h["text"] for h in r.search("test word", 3, ("memory",))))
        self.mind.update(m["id"], forgotten=1)
        r.sync_memory()
        self.assertFalse(any("plum-tango" in h["text"] for h in r.search("test word plum-tango", 3, ("memory",))))

    def test_a_training_set_holds_no_forgotten_fact_and_no_listed_name(self):
        imp = Path(self.tmp) / "imports" / "claude"
        imp.mkdir(parents=True)
        convs = [(f"c{i}", [("human", f"How do I plan shelf number {i} for the garage?"),
                            ("assistant", f"Measure the wall first, then cut board {i} to length and fix it level.")]) for i in range(6)]
        convs.append(("word", [("human", "Remind me what the test word for the lock was, please"),
                               ("assistant", "The test word for the lock is plum-tango, as you set it last week.")]))
        convs.append(("who", [("human", "Write two lines to Zorander about the late rent this month"),
                              ("assistant", "Hi Zorander, the rent will reach you on Friday. Sorry for the delay.")]))
        (imp / "conversations.json").write_text(claude(convs))
        rep = tunedata.build(Path(self.tmp) / "imports", Path(self.tmp) / "tuning", "run1",
                             forgotten=["The test word for the lock is plum-tango"], names=screen.names())
        out = "".join((Path(self.tmp) / "tuning" / "run1" / n).read_text() for n in ("train.jsonl", "val.jsonl"))
        self.assertNotIn("plum-tango", out)
        self.assertNotIn("Zorander", out)
        self.assertIn("[name]", out)
        self.assertEqual((rep["left_out"]["forgotten"], rep["kept"], rep["personal"]), (1, 7, True))


if __name__ == "__main__":
    unittest.main()
