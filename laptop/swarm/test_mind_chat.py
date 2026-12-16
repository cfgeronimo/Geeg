import io
import json
import os
import tempfile
import threading
import time
import unittest
from unittest import mock
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import chat
from learner import model_size_b
import coordinator as c
import laptop_app as a
from chat import ChatEngine, web_search
from experiments import Experiments
from mind import Mind, categorize, cosine
from test_laptop_app import PHONE, TOKEN, FakeFetch, drain, fresh
from testsuite import TestRunner
from vault import Vault

HERE = Path(__file__).parent


class MindTest(unittest.TestCase):
    def setUp(self):
        self.m = Mind(tempfile.mkdtemp())

    def test_seed_from_phone_files_once(self):
        # a made-up starter memory in the phone's file format: cfg's own (mind-seed/) is never needed by a test, so
        # this file runs the same on a worker phone, where that folder is never copied
        seed = Path(tempfile.mkdtemp())
        lines = ["# made-up starter memory for tests", "SELF\tI'm Geeg, a test assistant on a test phone.", "not a line"]
        lines += [f"FACT\tMade-up fact number {i}: the test garden has {i} rows." for i in range(24)]
        lines += [f"PREFERENCE\tMade-up preference {i}: likes test tea number {i}." for i in range(6)]
        lines += ["BOGUS\tA category that does not exist is skipped."]
        (seed / "seed_v1.tsv").write_text("\n".join(lines), encoding="utf-8")
        (seed / "seed_v2.tsv").write_text("DOC\tMade-up note: the test manual lives on shelf two.\n", encoding="utf-8")
        n = self.m.seed(seed)
        self.assertEqual(n, 32)
        self.assertGreater(n, 30)
        self.assertEqual(self.m.seed(seed), 0)
        self.assertTrue(self.m.list("SELF"))

    def test_categorize_matches_phone_rules(self):
        self.assertEqual(categorize("my sister is Ana"), "PERSON")
        self.assertEqual(categorize("I work nights at the port"), "FACT")
        self.assertEqual(categorize("Ana is my sister"), "PERSON")
        self.assertEqual(categorize("I prefer short answers"), "PREFERENCE")
        self.assertEqual(categorize("always answer with numbers first"), "LESSON")
        self.assertEqual(categorize("how to reset the router"), "DOC")

    def test_add_search_edit_forget_restore(self):
        a1 = self.m.add(None, "My truck is a 2014 Tacoma")
        self.m.add(None, "I like spicy ramen")
        self.assertEqual(self.m.add(None, "my truck is a 2014 tacoma")["id"], a1["id"])   # no duplicates
        hits = self.m.search("what truck do I drive")
        self.assertEqual(hits[0]["id"], a1["id"])
        self.assertEqual(self.m.get(a1["id"])["uses"], 1)
        self.m.update(a1["id"], text="My truck is a 2016 Tacoma", pinned=True)
        self.assertIn("2016", self.m.search("truck")[0]["text"])
        self.m.update(a1["id"], forgotten=True)
        self.assertEqual(self.m.search("truck"), [])
        self.assertEqual(len(self.m.list(forgotten=True)), 1)
        self.m.update(a1["id"], forgotten=False)
        self.assertTrue(self.m.search("truck"))
        with self.assertRaises(ValueError):
            self.m.update(a1["id"], category="NOPE")

    def test_embeddings_join_the_ranking(self):
        vecs = {"I drive a Tacoma": [1, 0, 0], "Ramen is great": [0, 1, 0], "which car do i own": [0.9, 0.1, 0]}
        m = Mind(tempfile.mkdtemp(), embed=lambda ts: [vecs.get(t, [0, 0, 1]) for t in ts])
        t = m.add("FACT", "I drive a Tacoma")
        m.add("PREFERENCE", "Ramen is great")
        self.assertEqual(m.search("which car do i own")[0]["id"], t["id"])   # no shared keyword, found by meaning
        self.assertAlmostEqual(cosine([1, 0], [1, 0]), 1.0)

    def test_suggestions_need_approval(self):
        s = self.m.suggest("LESSON", "Give prices with tax included", "cfg corrected twice")
        self.assertEqual(self.m.list("LESSON"), [])
        made = self.m.decide(s["id"], True)
        self.assertEqual(made["category"], "LESSON")
        self.assertIsNone(self.m.decide(s["id"], True))

    def test_projects_files_and_search(self):
        p = self.m.add_project("Garage shelves", "Build 3 shelves")
        self.m.add_task(p["id"], "Buy brackets")
        self.m.add_decision(p["id"], "Use 2x10 pine")
        f = self.m.put_file(p["id"], "../../plan.md", b"Shelf depth 16 inches, brackets every 24 inches")
        self.assertEqual(f["name"], "plan.md")
        hit = self.m.search_files("what shelves depth did we pick", p["id"])
        self.assertEqual(hit[0]["file_id"], f["id"])
        meta, data = self.m.file(f["id"])
        self.assertIn(b"16 inches", data)
        self.assertEqual(self.m.project(p["id"])["files"][0]["name"], "plan.md")
        self.assertTrue(self.m.delete_file(f["id"]))
        self.assertEqual(self.m.search_files("shelf"), [])


class FakeStream:
    def __init__(self, reasoning="", text="Hello los"):
        self.reasoning, self.text, self.bodies = reasoning, text, []

    def __call__(self, url, token, body, on_reason, on_text, stop, timeout=600):
        self.bodies.append(body)
        for ch in self.reasoning.split():
            on_reason(ch + " ")
        for ch in self.text.split(" "):
            on_text(ch + " ")
        return {"predicted_per_second": 11.0}


class ChatTest(unittest.TestCase):
    def setUp(self):
        self.s, self.l = fresh()
        self.root = tempfile.mkdtemp()
        self.v = Vault(self.root)
        self.m = Mind(self.root)
        self.fs = FakeStream("let me think", "The shelves are 16 inches deep")
        self.e = ChatEngine(self.m, self.v, self.l, self.s, a.classify, post=FakeFetch(),
                            search=lambda q: [{"title": "T", "url": "https://x.test", "snippet": "s"}], streamer=self.fs)

    def run_turn(self, cid, text, **opts):
        evs = []
        meta = self.e.turn(cid, text, opts, lambda ev, d: evs.append((ev, d)))
        return meta, evs

    def test_turn_uses_memory_project_and_streams_steps(self):
        self.m.add("FACT", "cfg's garage is 20 feet wide")
        p = self.m.add_project("Garage shelves")
        f = self.m.put_file(p["id"], "plan.md", b"Shelf depth 16 inches")
        conv = self.m.new_conversation(project=p["id"])
        meta, evs = self.run_turn(conv["id"], "How deep are the garage shelves? think it through step by step")
        steps = [d["text"] for e, d in evs if e == "step"]
        self.assertEqual(steps[:2], ["Searching memory", "Reading project files"])
        self.assertIn("Thinking", steps)
        self.assertIn("Writing", steps)
        self.assertTrue(any(e == "reasoning" for e, _ in evs))
        body = self.fs.bodies[0]
        keep = body["messages"][1]["content"]
        self.assertIn("garage is 20 feet", keep)
        self.assertIn(f"geeg://file/{f['id']}", keep)
        self.assertTrue(body["chat_template_kwargs"]["enable_thinking"])   # BIG_THINKING
        self.assertEqual(meta["worker"], "L1")
        saved = self.m.conversation(conv["id"])["messages"]
        self.assertEqual([x["role"] for x in saved], ["user", "assistant"])
        self.assertIn("16 inches", saved[1]["content"])
        self.assertEqual(saved[1]["meta"]["reasoning"].strip(), "let me think")

    def test_quick_question_thinks_off_and_web_only_when_asked(self):
        conv = self.m.new_conversation()
        self.run_turn(conv["id"], "what time is it in Tokyo")
        self.assertFalse(self.fs.bodies[-1]["chat_template_kwargs"]["enable_thinking"])
        self.assertNotIn("Web results", json.dumps(self.fs.bodies[-1]))
        _, evs = self.run_turn(conv["id"], "news about llama.cpp", web=True)
        self.assertIn("Web results", json.dumps(self.fs.bodies[-1]))
        self.assertTrue(any(e == "sources" for e, _ in evs))

    def test_remember_and_teach_save_without_the_model(self):
        conv = self.m.new_conversation()
        _, evs = self.run_turn(conv["id"], "remember that my gate code is 4512")
        self.assertEqual(self.fs.bodies, [])
        self.assertTrue(any("4512" in x["text"] for x in self.m.list()))
        self.run_turn(conv["id"], "From now on give me prices with tax")
        self.assertEqual(len(self.m.list("LESSON")), 1)
        # lessons reach every later turn
        self.run_turn(conv["id"], "how much is a 2x10?")
        self.assertIn("prices with tax", self.fs.bodies[-1]["messages"][1]["content"])

    def test_thinking_that_uses_all_the_room_gets_an_answer_only_retry(self):
        calls = []

        def stream(url, token, body, on_reason, on_text, stop, timeout=600):
            calls.append(body["chat_template_kwargs"]["enable_thinking"])
            if calls[-1]:
                on_reason("thinking for ever ")
            else:
                on_text("The answer.")
            return {}
        self.e.streamer = stream
        conv = self.m.new_conversation()
        meta, evs = self.run_turn(conv["id"], "why is the sky blue?", thinking=True)
        self.assertEqual(calls, [True, False])
        self.assertEqual(self.m.conversation(conv["id"])["messages"][-1]["content"], "The answer.")

    def test_no_model_up_reports_plainly(self):
        for w in self.s.workers():
            self.s.mark_seen(w["id"], False, "down")
        conv = self.m.new_conversation()
        meta, evs = self.run_turn(conv["id"], "hi")
        self.assertTrue(any(e == "error" and "No model is up" in d["message"] for e, d in evs))

    def test_web_search_parser(self):
        page = ('<a rel="nofollow" class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fggml.ai%2F&rut=x">'
                'llama<b>.cpp</b></a> ... <a class="result__snippet" href="x">Fast <b>local</b> LLM</a>')
        r = web_search("x", fetch=lambda u: page)
        self.assertEqual(r, [{"title": "llama.cpp", "url": "https://ggml.ai/", "snippet": "Fast local LLM"}])


class HttpTest(unittest.TestCase):
    def setUp(self):
        self.s, self.l = fresh()
        root = tempfile.mkdtemp()
        self.v, self.m = Vault(root), Mind(root)
        self.e = Experiments(self.s.db, self.s.lock, self.l)
        self.t = TestRunner(self.s, self.l, self.e, self.m)
        self.eng = ChatEngine(self.m, self.v, self.l, self.s, a.classify, streamer=FakeStream("", "hi los"))
        self.d = a.LearningDispatcher(self.s, self.l, fetch=FakeFetch())
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), a.make_app_handler(
            self.s, self.l, a.Jobs(self.s, self.l), TOKEN, PHONE, self.v, self.e, self.t, self.m, self.eng))
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()

    def call(self, path, body=None, tok=TOKEN, raw=None, text=False):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        req = urllib.request.Request(self.base + path, data=data, method="POST" if data is not None else "GET")
        req.add_header("Authorization", "Bearer " + tok)
        try:
            with urllib.request.urlopen(req, timeout=90) as r:
                out = r.read()
                return r.status, (out.decode() if text else json.loads(out))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def test_phone_syncs_memory_and_the_laptop_only_suggests(self):
        from memsync import Sync
        self.eng.sync = Sync(self.m)
        self.srv.shutdown(); self.srv.server_close()
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), a.make_app_handler(
            self.s, self.l, a.Jobs(self.s, self.l), TOKEN, PHONE, self.v, self.e, self.t, self.m, self.eng))
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.assertEqual(self.call("/mind/sync", {"format": 1, "device": "n30", "since": 0, "changes": []}, tok="wrong")[0], 401)
        code, r = self.call("/mind/sync", {"format": 1, "device": "n30", "since": 0, "full": True, "changes": [
            {"seq": 3, "op": "put", "id": "1", "v": 1, "category": "FACT", "text": "Parks on level 3"}]}, tok=PHONE)
        self.assertEqual((code, r["ack"], r["items"]), (200, 3, 1))
        mid = self.m.list()[0]["id"]
        self.assertEqual(self.call(f"/mind/memory/{mid}", {"forgotten": True})[0], 409)       # the phone's item: change it there
        code, r = self.call("/mind/memory", {"text": "My dentist is Dr. Okafor"})
        self.assertEqual(code, 202)
        self.assertEqual(len(self.m.list()), 1)
        code, conv = self.call("/chat/conversations", {"title": ""})
        code, sse = self.call(f"/chat/conversations/{conv['id']}/send", {"text": "remember that the gate code is 4411"}, text=True)
        self.assertIn("sent that to your phone", sse)
        code, r = self.call("/mind/sync", {"format": 1, "device": "n30", "since": 3, "changes": []}, tok=PHONE)
        self.assertEqual([(x["text"], x["explicit"]) for x in r["suggestions"]],
                         [("My dentist is Dr. Okafor", True), ("the gate code is 4411", True)])
        self.assertEqual(self.call("/mind/sync")[1]["devices"][0]["ack"], 3)

    def test_background_helpers_borrow_claude_under_a_cap(self):
        self.assertEqual(self.call("/helm/complete", {"caller": "teacher", "messages": [{"role": "user", "content": "x"}]})[0], 503)

        class H:
            plan = {"used": 0.2}
            def ready(self): return True
            def status(self): return {}
            def complete(self, msgs, max_tokens, where, effort): return {"text": "lesson", "model": "m"}
        self.eng.helm = H()
        self.srv.shutdown(); self.srv.server_close()
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), a.make_app_handler(
            self.s, self.l, a.Jobs(self.s, self.l), TOKEN, PHONE, self.v, self.e, self.t, self.m, self.eng))
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        body = {"caller": "teacher", "daily_cap": 2, "messages": [{"role": "user", "content": "x"}]}
        self.assertEqual(self.call("/helm/complete", body, tok=PHONE)[0], 401)
        self.assertEqual(self.call("/helm/complete", body)[1]["text"], "lesson")
        self.assertEqual(self.call("/helm/complete", body)[1]["calls_today"], 2)
        self.assertEqual(self.call("/helm/complete", body)[0], 429)
        H.plan = {"used": 0.7}
        self.assertEqual(self.call("/helm/complete", dict(body, caller="other"))[0], 429)

    def test_chat_stream_round_trip_from_phone(self):
        code, conv = self.call("/chat/conversations", {"title": ""}, tok=PHONE)
        self.assertEqual(code, 201)
        code, sse = self.call(f"/chat/conversations/{conv['id']}/send", {"text": "hello"}, tok=PHONE, text=True)
        self.assertIn("event: step", sse)
        self.assertIn('"text": "hi "', sse)
        self.assertIn("event: done", sse)
        code, full = self.call(f"/chat/conversations/{conv['id']}")
        self.assertEqual(full["title"], "hello")
        mid = full["messages"][1]["id"]
        code, r = self.call(f"/chat/messages/{mid}/feedback", {"good": False, "lesson": "Say hi back first"})
        self.assertEqual((r["lesson"]["saved"], "memory" in r), ("evidence", False))      # once is evidence, not yet a rule
        code, r = self.call(f"/chat/messages/{mid}/feedback", {"good": False, "lesson": "say hi back first, please"})
        self.assertEqual(r["memory"]["category"], "LESSON")                                # seen twice: a lesson, on trial
        code, r = self.call(f"/chat/messages/{mid}/feedback", {"good": False, "lesson": "no, thanks"})
        self.assertIsNone(r["lesson"]["saved"])
        self.assertEqual(self.l.quality("QUICK_ANSWER", full["messages"][1]["meta"]["model"])[1], 6.0)

    def test_learning_knobs_are_saved_within_limits(self):
        code, r = self.call("/knobs", {"baseline_rate": 5, "pool_cap": 2, "decay_per_day": 0.9, "swarm_off": ["LONG_RESEARCH"]})
        k = r["knobs"]
        self.assertEqual((k["baseline_rate"], k["pool_cap"], k["decay_per_day"], k["swarm_off"]), (1.0, 2.0, 0.9, ["LONG_RESEARCH"]))
        self.assertEqual(r["defaults"]["baseline_rate"], 0.1)

    def test_laptop_model_routes_need_the_full_token_to_start_or_stop(self):
        import web_mind
        fake = mock.Mock(status=lambda: {"up": True, "model": "9B", "can_start": True},
                         stop=mock.Mock(return_value={"stopped": True}), start=mock.Mock(return_value={"started": True}))
        with mock.patch.object(web_mind, "l1ctl", fake):
            self.assertEqual(self.call("/laptop/model", tok=PHONE)[1]["model"], "9B")
            self.assertEqual(self.call("/laptop/model/stop", {}, tok=PHONE)[0], 401)
            fake.stop.assert_not_called()
            self.assertEqual(self.call("/laptop/model/stop", {})[1], {"stopped": True})
            self.assertEqual(self.call("/laptop/model/start", {})[1], {"started": True})

    def test_devices_status_hold_steer_log_and_direct_chat(self):
        code, ds = self.call("/devices")
        self.assertEqual(code, 200)
        wid = ds[0]["id"]
        self.assertIn(ds[0]["status"], ("idle", "off"))
        # hold: no automatic work, but a task sent by name still runs there
        self.assertEqual(self.call(f"/devices/{wid}/hold", {"on": True})[1], {"id": wid, "held": True})
        self.assertIn(wid, self.l.held)
        d = a.LearningDispatcher(self.s, self.l, fetch=lambda url, tok, body=None, timeout=5:
                                 {"choices": [{"message": {"content": "done"}}], "timings": {}})
        auto = self.s.add_task({"prompt": "anything", "kind": "chat"})
        code, r = self.call(f"/devices/{wid}/task", {"prompt": "do this one"})
        self.assertEqual(code, 201)
        for th in d.tick():
            th.join()
        self.assertEqual(self.s.get(r["task"])["worker"], wid)
        self.assertNotEqual(self.s.get(auto)["worker"], wid)
        code, log = self.call(f"/devices/{wid}/log")
        self.assertTrue(any(e["task"] == r["task"] and e["to"] == "completed" for e in log))
        self.assertEqual(self.call(f"/devices/{wid}/log?after={log[-1]['at']}")[1], [])
        # stop cancels what waits for it
        code, r2 = self.call(f"/devices/{wid}/task", {"prompt": "never mind"})
        self.assertEqual(self.call(f"/devices/{wid}/stop", {})[1], {"cancelled": [r2["task"]]})
        self.assertEqual(self.call(f"/devices/{wid}/hold", {"on": False})[1]["held"], False)
        # its own chat: one kept conversation, sent raw (no persona, no memory)
        code, conv = self.call(f"/devices/{wid}/chat", {})
        self.assertEqual(self.call(f"/devices/{wid}/chat", {})[1]["id"], conv["id"])
        self.m.add("FACT", "cfg likes ramen")
        fs = self.eng.streamer
        code, sse = self.call(f"/chat/conversations/{conv['id']}/send", {"text": "hello device", "model": wid, "raw": True}, text=True)
        self.assertIn("event: done", sse)
        self.assertEqual([m["role"] for m in fs.bodies[-1]["messages"]], ["user"])
        self.assertEqual(self.call("/devices/NOPE/hold", {})[0], 404)
        self.assertEqual(self.call("/devices", tok=PHONE)[0], 200)

    def test_memory_projects_files_knobs_tests(self):
        code, m = self.call("/mind/memory", {"text": "I live in San Diego"})
        self.assertEqual((code, m["category"]), (201, "FACT"))
        self.assertEqual(self.call(f"/mind/memory/{m['id']}", {"pinned": True})[1]["pinned"], 1)
        self.assertEqual(self.call("/mind/memory?q=San+Diego")[1][0]["id"], m["id"])
        code, p = self.call("/mind/projects", {"name": "Shelves", "goal": "3 shelves"})
        code, f = self.call(f"/mind/projects/{p['id']}/files?name=notes.md", raw=b"depth 16 in")
        self.assertEqual(code, 201)
        req = urllib.request.Request(self.base + f"/mind/files/{f['id']}", headers={"Authorization": "Bearer " + TOKEN})
        self.assertEqual(urllib.request.urlopen(req).read(), b"depth 16 in")
        code, k = self.call("/knobs", {"time_weight": 5, "min_model_b": {"chat": 2, "bogus": 1}, "hot_c": 85})
        self.assertEqual(k["knobs"], {"time_weight": 2.0, "min_model_b": {"chat": 2.0}, "hot_c": 85.0})
        self.assertEqual(self.l.knob("hot_c", 90), 85.0)
        self.assertEqual(self.m.setting("knobs")["hot_c"], 85.0)
        code, t = self.call("/tests/custom", {"kind": "QUICK_ANSWER", "prompt": "2+2? number only", "checks": {"re": r"\b4\b"}})
        self.assertEqual(code, 201)
        self.assertEqual(self.t.suite("QUICK_ANSWER")[-1]["re"], r"\b4\b")
        self.assertEqual(self.call("/tests/custom", {"kind": "x", "prompt": "p", "checks": {}})[0], 400)
        code, ms = self.call("/models")
        self.assertIn("L1", [w["id"] for w in ms["workers"]])

    def test_arena_and_verdict(self):
        code, ar = self.call("/arena", {"prompt": "name a color", "kind": "chat", "workers": ["P1", "P5"]})
        self.assertEqual(code, 201)
        for _ in range(5):
            drain(self.d, None, 1)
        tids = ar["tasks"]
        code, v = self.call("/arena/verdict", {"kind": "chat", "winner": tids["P5"], "others": [tids["P1"]]})
        self.assertEqual(len(v["recorded"]), 2)
        self.assertEqual(self.l.quality("chat", "Huihui-Qwen3.5-2B-abliterated.Q4_K_M")[0], 2.0)


class ChatPolishTest(unittest.TestCase):
    def setUp(self):
        self.s, self.l = fresh()
        self.root = tempfile.mkdtemp()
        self.m = Mind(self.root)
        self.fs = FakeStream("hmm", "first answer")
        self.e = ChatEngine(self.m, Vault(self.root), self.l, self.s, a.classify, post=FakeFetch(), streamer=self.fs)
        self.cid = self.m.new_conversation()["id"]

    def roles(self):
        return [(m["role"], m["content"]) for m in self.m.conversation(self.cid)["messages"]]

    def test_regenerate_and_edit_replace_instead_of_piling_up(self):
        meta = self.e.turn(self.cid, "how deep are the shelves?", {"thinking": True}, lambda ev, d: None)
        self.assertEqual(self.roles(), [("user", "how deep are the shelves?"), ("assistant", "first answer")])
        self.assertTrue(meta["steps"] and "think_s" in meta)            # steps and thinking time stay with the answer
        self.fs.text = "second answer"
        self.e.turn(self.cid, "", {"regenerate": True}, lambda ev, d: None)
        self.assertEqual(self.roles(), [("user", "how deep are the shelves?"), ("assistant", "second answer")])
        self.e.turn(self.cid, "and how tall?", {}, lambda ev, d: None)
        first = self.m.conversation(self.cid)["messages"][0]["id"]
        self.fs.text = "edited answer"
        self.e.turn(self.cid, "how wide are the shelves?", {"edit_of": first}, lambda ev, d: None)
        self.assertEqual(self.roles(), [("user", "how wide are the shelves?"), ("assistant", "edited answer")])
        evs = []
        empty = self.m.new_conversation()["id"]
        self.e.turn(empty, "", {"regenerate": True}, lambda ev, d: evs.append(ev))
        self.assertEqual(evs, ["error"])

    def test_chat_search_finds_titles_and_message_text(self):
        self.e.turn(self.cid, "how deep are the shelves?", {}, lambda ev, d: None)
        other = self.m.new_conversation()["id"]
        self.e.turn(other, "plan a beach day", {}, lambda ev, d: None)
        self.assertEqual([x["id"] for x in self.m.conversations(query="beach")], [other])
        self.assertEqual({x["id"] for x in self.m.conversations(query="answer")}, {self.cid, other})    # in the replies
        self.assertEqual(len(self.m.conversations()), 2)

    def test_a_swarm_job_runs_inside_the_chat_turn(self):
        def l1(body):
            p = body["messages"][-1]["content"]
            if p.startswith("Split this job"):
                return json.dumps([{"instruction": "cost of A", "kind": "research", "depends_on": []},
                                   {"instruction": "cost of B", "kind": "research", "depends_on": []}])
            if p.startswith("Combine"):
                return "A costs less than B."
            return json.dumps({"verdict": "pass", "reason": "ok"}) if p.startswith("You check") else "A part answer, long enough to pass."

        def phone(body):
            p = body["messages"][-1]["content"]
            return json.dumps({"verdict": "pass", "reason": "ok"}) if p.startswith("You check") else "A part answer, long enough to pass."
        self.l.knobs = {"baseline_rate": 0}
        d = a.LearningDispatcher(self.s, self.l, fetch=FakeFetch({"L1": l1, "P1": phone, "P5": phone, "P9": phone}))
        self.e.jobs = a.Jobs(self.s, self.l)
        self.e.sleep = lambda s: drain(d, self.e.jobs, 1)                # the service's own loop, by hand
        evs = []
        meta = self.e.turn(self.cid, "compare the cost of A and B", {"model": "swarm"}, lambda ev, d: evs.append((ev, d)))
        self.assertEqual((meta["worker"], self.roles()[-1]), ("Swarm", ("assistant", "A costs less than B.")))
        views = [d for ev, d in evs if ev == "job"]
        self.assertEqual(views[-1]["state"], "done")
        self.assertEqual([p["state"] for p in views[-1]["parts"]], ["checked", "checked"])
        self.assertEqual(len(meta["job"]["parts"]), 2)                   # the card is kept with the answer
        self.assertTrue(any("Putting the parts together" in d.get("text", "") for ev, d in evs if ev == "step"))
        # Stop cancels the job
        stop = threading.Event()
        self.e.sleep = lambda s: stop.set()
        meta = self.e.turn(self.cid, "compare the cost of C and D", {"model": "swarm"}, lambda ev, d: None, stop)
        self.assertTrue(meta["stopped"])
        self.assertEqual(self.e.jobs.list(1)[0]["state"], "cancelled")
        # Auto asks the triage only when Claude is not at the helm; here it says swarm
        self.e.triage = mock.Mock(decide=lambda t: {"mode": "swarm"})
        self.e.sleep = lambda s: drain(d, self.e.jobs, 2)
        self.assertEqual(self.e.turn(self.cid, "compare the cost of E and F", {}, lambda ev, d: None)["worker"], "Swarm")
        self.e.triage = mock.Mock(decide=lambda t: {"mode": "direct"})
        self.assertNotEqual(self.e.turn(self.cid, "hello", {}, lambda ev, d: None)["worker"], "Swarm")


class L1ControlTest(unittest.TestCase):
    NETSTAT = ("  TCP    0.0.0.0:8096     0.0.0.0:0   LISTENING   4100\n"
               "  TCP    127.0.0.1:8091   0.0.0.0:0   LISTENING   7312\n"
               "  TCP    127.0.0.1:18091  0.0.0.0:0   LISTENING   900\n")

    def runner(self, image):
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            out = self.NETSTAT if cmd[0] == "netstat" else image if cmd[0] == "tasklist" else ""
            return mock.Mock(stdout=out)
        return run, calls

    def test_stop_ends_only_llama_server_on_the_models_port(self):
        import l1ctl
        self.assertEqual(l1ctl.listener_pid(self.NETSTAT), 7312)
        run, calls = self.runner('"llama-server.exe","7312","Console","1","5,400,000 K"')
        self.assertEqual(l1ctl.stop(run), {"stopped": True})
        self.assertEqual(calls[-1][:3], ["taskkill", "/PID", "7312"])
        run, calls = self.runner('"qbittorrent.exe","7312","Console","1","90,000 K"')
        self.assertFalse(l1ctl.stop(run)["stopped"])                 # something else holds the port: left alone
        self.assertNotIn("taskkill", [c[0] for c in calls])
        self.assertFalse(l1ctl.stop(lambda cmd, **kw: mock.Mock(stdout=""))["stopped"])

    def test_start_runs_the_launcher_once(self):
        import l1ctl

        def down(url, timeout=0):
            raise OSError("refused")
        launcher = Path(tempfile.mkdtemp()) / "l1.pyw"
        self.assertFalse(l1ctl.start(launcher, popen=None, opener=down)["started"])      # no launcher: nothing to run
        launcher.write_text("pass")
        ran = []
        self.assertTrue(l1ctl.start(launcher, popen=lambda cmd, **kw: ran.append(cmd), opener=down)["started"])
        self.assertEqual(ran[0][1], str(launcher))
        up = lambda url, timeout=0: io.BytesIO(json.dumps({"data": [{"id": "C:\\Models\\Qwen3.5-9B.Q4_K_M.gguf"}]}).encode())
        self.assertEqual(l1ctl.status(launcher, opener=up), {"up": True, "model": "Qwen3.5-9B.Q4_K_M.gguf", "can_start": True})
        self.assertFalse(l1ctl.start(launcher, popen=lambda *x, **k: 1 / 0, opener=up)["started"])   # already running


class FakeClaude:
    """Stands in for `claude -p`: prints stream-json lines like the real command."""

    def __init__(self, lines, code=0):
        self.lines, self.code, self.calls = lines, code, []
        self.auth = {"loggedIn": True, "authMethod": "claude.ai"}

    def __call__(self, cmd, **kw):
        import io
        self.calls.append(cmd)
        self.env = kw.get("env")
        outer = self
        if "--system-prompt-file" in cmd:       # the file is gone once the call ends
            self.system = open(cmd[cmd.index("--system-prompt-file") + 1], encoding="utf-8").read()
            self.sysfile = cmd[cmd.index("--system-prompt-file") + 1]
        if cmd[1:3] == ["auth", "status"]:
            class A:
                stdout = io.StringIO(json.dumps(outer.auth))
                stderr = io.StringIO("")

                def kill(self):
                    pass
            return A()

        class P:
            stdin = io.StringIO()
            stdout = io.StringIO("\n".join(json.dumps(x) for x in outer.lines) + "\n")
            stderr = io.StringIO("")
            returncode = outer.code

            def wait(self, timeout=None):
                return outer.code

            def kill(self):
                pass
        P.stdin.close = lambda: None
        self.proc = P()
        return self.proc


def delta(t):
    return {"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": t}}}


class HelmTest(unittest.TestCase):
    def make(self, fake, on=True):
        from helm import Helm
        box = {"on": on}
        return Helm(lambda: box, box.update, popen=fake, which=lambda n: "/usr/bin/claude"), box

    def test_streams_an_answer_and_sends_persona_as_system_prompt(self):
        fake = FakeClaude([delta("Hi "), delta("los"), {"type": "result", "is_error": False, "result": "Hi los"}])
        h, _ = self.make(fake)
        got = []
        with mock.patch.dict("os.environ", {"ANTHROPIC_API_KEY": "sk-should-not-pass"}):
            r = h.stream([{"role": "system", "content": "You are Geeg."}, {"role": "user", "content": "a"},
                      {"role": "assistant", "content": "b"}, {"role": "user", "content": "hello"}], got.append)
        self.assertEqual((r["text"], "".join(got), r["model"]), ("Hi los", "Hi los", "claude-opus-5-5"))
        cmd = fake.calls[-1]
        self.assertEqual(fake.calls[0][1:], ["auth", "status", "--json"])     # the plan sign-in is checked first
        self.assertEqual(cmd[cmd.index("--model") + 1], "claude-opus-5-5")
        self.assertNotIn("--system-prompt", cmd)                    # never on the command line
        self.assertTrue(fake.system.startswith("You are Geeg."))
        self.assertIn("running on cfg's laptop", fake.system)       # it knows where it is and what it can't do there
        self.assertFalse(os.path.exists(fake.sysfile))
        self.assertEqual(cmd[cmd.index("--tools") + 1], "")          # a brain only: no tools
        self.assertEqual(cmd[cmd.index("--disallowedTools") + 1], "mcp__*")     # no connectors either
        for flag in ("--strict-mcp-config", "--no-session-persistence", "--disable-slash-commands"):
            self.assertIn(flag, cmd)
        self.assertEqual(cmd[cmd.index("--effort") + 1], "medium")
        self.assertNotIn("ANTHROPIC_API_KEY", fake.env)             # the plan sign-in only, never an API key
        self.assertIn("cfg: a", fake.proc.stdin.getvalue())
        self.assertTrue(fake.proc.stdin.getvalue().endswith("hello"))

    def test_handoff_note_usage_and_what_loaded(self):
        fake = FakeClaude([{"type": "system", "subtype": "init", "tools": [], "mcp_servers": [], "plugins": []},
                           delta("42"), {"type": "result", "is_error": False, "result": "42",
                                         "usage": {"input_tokens": 30, "cache_read_input_tokens": 70, "output_tokens": 5}}])
        h, _ = self.make(fake)
        r = h.complete([{"role": "system", "content": "You can set alarms."}, {"role": "user", "content": "6*7?"}])
        self.assertIn("handed this request to the laptop", fake.system)
        self.assertEqual(fake.calls[-1][fake.calls[-1].index("--effort") + 1], "low")
        self.assertEqual(r["usage"], {"input": 100, "output": 5})
        st = h.status()
        self.assertEqual((st["used"]["turns"], st["used"]["input"], st["loaded"]["tools"], st["sign_in"]),
                         (1, 100, 0, "claude.ai"))
        h.complete([{"role": "user", "content": "again"}])
        self.assertEqual(len([c for c in fake.calls if c[1:3] == ["auth", "status"]]), 1)    # not on every turn

    def test_the_helm_steps_back_when_the_plan_is_nearly_used_up(self):
        def lines(share):
            return [delta("ok"), {"type": "rate_limit_event", "rate_limit_info": {"status": "allowed", "resetsAt": 1797606000,
                    "unifiedWindows": {"seven_day": {"utilization": share, "resetsAt": 1797606000, "status": "allowed"}},
                    "usageScopes": {"others": {"x": {"utilization": 0.2}}}}}, {"type": "result", "is_error": False, "result": "ok"}]
        h, _ = self.make(FakeClaude(lines(0.36)))
        h.complete([{"role": "user", "content": "hi"}])
        self.assertTrue(h.ready())
        self.assertEqual(h.status()["plan"]["used"], 0.36)
        h.popen = FakeClaude(lines(0.9))
        self.assertEqual(h.complete([{"role": "user", "content": "hi"}])["text"], "ok")     # this answer still stands
        self.assertFalse(h.ready())                                                          # the next go to the laptop model
        self.assertIn("90%", h.status()["last_error"])
        self.assertEqual(h.set(handover_at=0.95)["handover_at"], 0.95)

    def test_a_sign_in_that_is_not_the_plan_stops_the_helm(self):
        from helm import Helm, HelmError
        fake = FakeClaude([delta("x"), {"type": "result", "is_error": False, "result": "x"}])
        fake.auth = {"loggedIn": True, "authMethod": "api_key"}
        h, _ = self.make(fake)
        with self.assertRaises(HelmError) as e:
            h.complete([{"role": "user", "content": "hi"}])
        self.assertIn("not signed in with the plan", str(e.exception))
        self.assertEqual(len(fake.calls), 1)                         # Claude itself was never run
        box = {"on": True}
        shim = Helm(lambda: box, box.update, popen=fake, which=lambda n: "C:/npm/claude.cmd")
        self.assertFalse(shim.status()["installed"])                # a .cmd shim is refused

    def test_an_error_rests_the_helm_so_local_models_answer(self):
        from helm import HelmError
        h, _ = self.make(FakeClaude([{"type": "result", "is_error": True, "result": "Usage limit reached"}], 1))
        with self.assertRaises(HelmError):
            h.complete([{"role": "user", "content": "x"}])
        self.assertFalse(h.ready())
        self.assertIn("Usage limit", h.status()["last_error"])
        self.assertEqual(h.set(on=True)["ready"], True)      # switching it on again tries straight away
        off, _ = self.make(FakeClaude([]), on=False)
        self.assertFalse(off.ready())

    def test_chat_uses_the_helm_for_auto_and_falls_back(self):
        s, l = fresh()
        root = tempfile.mkdtemp()
        m = Mind(root)
        fs = FakeStream("", "local answer")
        h, _ = self.make(FakeClaude([delta("from Claude"), {"type": "result", "is_error": False, "result": "from Claude"}]))
        e = ChatEngine(m, Vault(root), l, s, a.classify, post=FakeFetch(), streamer=fs, helm=h)
        cid = m.new_conversation()["id"]
        meta = e.turn(cid, "what is 2+2?", {}, lambda ev, d: None)
        self.assertEqual((meta["worker"], meta["model"]), ("Claude", "claude-opus-5-5"))
        self.assertEqual(m.conversation(cid)["messages"][-1]["content"], "from Claude")
        self.assertEqual(fs.bodies, [])
        meta = e.turn(cid, "and on a phone?", {"model": "P5"}, lambda ev, d: None)      # a named device skips the helm
        self.assertEqual(meta["worker"], "P5")
        h.popen = FakeClaude([{"type": "result", "is_error": True, "result": "limit"}], 1)
        evs = []
        meta = e.turn(cid, "again?", {}, lambda ev, d: evs.append((ev, d)))
        self.assertNotEqual(meta["worker"], "Claude")
        self.assertIn("limit", meta["helm_error"])
        self.assertEqual(m.conversation(cid)["messages"][-1]["content"], "local answer")
        h.set(on=True)
        h.popen = FakeClaude([delta("picked by name"), {"type": "result", "is_error": False, "result": "picked by name"}])
        self.assertEqual(e.turn(cid, "you there?", {"model": "helm"}, lambda ev, d: None)["worker"], "Claude")
        h.set(on=False)
        self.assertIn("switch it on", e.turn(cid, "still?", {"model": "helm"}, lambda ev, d: None)["error"])


def free_port() -> int:
    import socket
    with socket.socket() as k:      # not the live service's 18201: a port nobody holds
        k.bind(("127.0.0.1", 0))
        return k.getsockname()[1]


class RelayTest(unittest.TestCase):
    """A free cloud model attached as worker C1 through a local relay that looks like llama-server."""

    def setUp(self):
        from relay import Relays
        self.s, self.l = fresh()
        self.sent = []
        self.held = set()

        def opener(req, timeout=0):
            import io
            self.sent.append((req.full_url, dict(req.header_items()), json.loads(req.data)))
            return io.BytesIO(json.dumps({"choices": [{"message": {"content": "ready"}}],
                                          "usage": {"completion_tokens": 5}}).encode())
        self.r = Relays(Path(tempfile.mkdtemp()) / "keys.json", self.s,
                        lambda wid, on: self.held.add(wid) if on else self.held.discard(wid), opener=opener,
                        base_port=free_port())

    def tearDown(self):
        for srv in self.r.servers.values():
            srv.shutdown()
            srv.server_close()

    def test_attach_serves_like_a_worker_counts_the_cap_and_keeps_the_key_private(self):
        with self.assertRaises(ValueError):
            self.r.save({"url": "http://plain.example/v1", "model": "m"})
        p = self.r.save({"label": "Groq", "url": "https://api.groq.com/openai/v1/", "model": "openai/gpt-oss-120b",
                         "daily": 2, "key": "gsk_test_000000000000abcd"})
        self.assertEqual((p["id"], p["key_end"], p["used_today"]), ("C1", "abcd", 0))
        self.assertNotIn("gsk_test", json.dumps(self.r.list()))
        self.assertEqual(self.held, {"C1"})                       # on hold until cfg says "use automatically"
        w = next(w for w in self.s.workers(with_token=True) if w["id"] == "C1")
        self.assertEqual(model_size_b(w["model"]), 120.0)
        base = c.worker_url(w)
        self.assertEqual(c.http_json(base + "/health", w["token"])["status"], "ok")
        out = c.http_json(base + "/v1/chat/completions", w["token"],
                          {"messages": [{"role": "user", "content": "hi"}], "max_tokens": 9,
                           "chat_template_kwargs": {"enable_thinking": False}, "cache_prompt": True})
        self.assertEqual(out["choices"][0]["message"]["content"], "ready")
        self.assertIn("predicted_per_second", out["timings"])
        url, headers, body = self.sent[0]
        self.assertEqual(url, "https://api.groq.com/openai/v1/chat/completions")
        self.assertEqual(headers["Authorization"], "Bearer gsk_test_000000000000abcd")
        self.assertEqual(body, {"messages": [{"role": "user", "content": "hi"}], "max_tokens": 1009, "model": "openai/gpt-oss-120b"})
        with self.assertRaises(urllib.error.HTTPError) as e:      # a stranger on the laptop can't use the key
            c.http_json(base + "/v1/chat/completions", "wrong", {"messages": []})
        self.assertEqual(e.exception.code, 401)
        self.assertTrue(self.r.test("C1")["ok"])
        self.assertEqual(self.r.used("C1"), 2)
        self.assertIn("cap of 2", self.r.test("C1")["error"])     # today's allowance is never overrun
        self.assertEqual(c.http_json(base + "/props", w["token"])["default_generation_settings"]["n_ctx"], 6000)
        with self.assertRaises(urllib.error.HTTPError) as e:      # used up: it reads as off, so the router skips it
            c.http_json(base + "/health", w["token"])
        self.assertEqual(e.exception.code, 503)
        self.assertEqual(len(self.sent), 2)
        self.assertTrue(self.r.remove("C1"))
        self.assertFalse(any(w["id"] == "C1" for w in self.s.workers()))
        self.assertEqual(self.held, set())

    def test_a_provider_429_pauses_it_and_old_groq_caps_are_corrected(self):
        import io
        self.r.save({"label": "Groq", "url": "https://api.groq.com/openai/v1", "model": "openai/gpt-oss-120b",
                     "daily": 900, "key": "gsk_test_000000000000abcd"})
        self.r.migrate()
        self.assertEqual((self.r.get("C1")["daily"], self.r.get("C1")["ctx"]), (95, 6000))

        def limited(req, timeout=0):
            self.sent.append(1)
            raise urllib.error.HTTPError("u", 429, "x", {"retry-after": "120", "x-ratelimit-remaining-requests": "0"},
                                         io.BytesIO(b'{"error": {"message": "Rate limit reached"}}'))
        self.r.opener = limited
        self.assertIn("Rate limit", self.r.test("C1")["error"])
        self.assertFalse(self.r.usable("C1"))
        self.assertIn("limit is reached", self.r.test("C1")["error"])
        self.assertEqual(len(self.sent), 1)                         # the second try never left the laptop


class FitTest(unittest.TestCase):
    def test_fit_keeps_newest_question_and_drops_oldest_first(self):
        msgs = [{"role": "system", "content": "persona " * 20},
                {"role": "system", "content": "Keep in mind:\n" + "\n".join(f"- memory {i} " + "x" * 200 for i in range(30))},
                *[{"role": r, "content": f"old {i} " + "y" * 300} for i, r in zip(range(6), ["user", "assistant"] * 3)],
                {"role": "user", "content": "what can you do?"}]
        out, cut = chat.fit_messages(msgs, 600)
        self.assertGreater(cut, 0)
        self.assertLessEqual(chat.est_tokens(out), 600)
        self.assertEqual(out[-1]["content"], "what can you do?")
        self.assertTrue(out[0]["content"].startswith("persona"))
        self.assertFalse(any(m["content"].startswith("old 0") for m in out))
        same, none = chat.fit_messages(out, 10_000)
        self.assertEqual((same, none), (out, 0))

    def test_turn_fits_a_small_phone_context(self):
        s, l = fresh()
        root = tempfile.mkdtemp()
        m = Mind(root)
        for i in range(40):
            m.add("LESSON", f"Lesson number {i}: " + "be brief " * 120)
        fs = FakeStream("", "ok")
        e = ChatEngine(m, Vault(root), l, s, a.classify, post=lambda *a, **k: {"default_generation_settings": {"n_ctx": 2048}},
                       streamer=fs)
        cid = m.new_conversation()["id"]
        for i in range(12):                 # a long chat: a phone gets no memory, so the history is what must be cut
            m.add_message(cid, "user" if i % 2 == 0 else "assistant", f"turn {i}: " + "the shelves are deep " * 150,
                          None if i % 2 == 0 else {"worker": "P5", "memories": [], "files": []})      # answered by a phone: may go along
        evs = []
        e.turn(cid, "In one sentence, what can you do?", {"model": "P5", "thinking": False}, lambda ev, d: evs.append((ev, d)))
        body = fs.bodies[0]
        self.assertNotIn("Lesson number", str(body["messages"]))       # nothing personal goes to a worker phone
        self.assertLessEqual(chat.est_tokens(body["messages"]) + body["max_tokens"], 2048)
        self.assertTrue(any(e == "step" and "Shortened" in d["text"] for e, d in evs), evs)


    def test_fit_request_for_swarm_tasks(self):
        req = {"prompt": "x " * 5000, "max_tokens": 1500, "kind": "chat"}
        r = chat.fit_request(req, 2048)
        self.assertLessEqual(chat.est_tokens(r["messages"]) + r["max_tokens"], 2048)
        self.assertEqual(r["kind"], "chat")
        small = {"messages": [{"role": "user", "content": "hi"}], "max_tokens": 64}
        self.assertIs(chat.fit_request(small, 2048), small)
        two = {"messages": [{"role": "system", "content": "a"}, {"role": "system", "content": "b"},
                            {"role": "user", "content": "hi"}], "max_tokens": 64}
        self.assertEqual([m["role"] for m in chat.fit_request(two, 2048)["messages"]], ["system", "user"])



class PracticeTest(unittest.TestCase):
    """An idle phone answers the same request out of sight; the laptop model scores it."""

    class Hub:
        def __init__(self, ids):
            self.ids, self.rows = ids, {}

        def usable(self, kind):
            return [{"id": i} for i in self.ids]

        def log(self, source, text, decision=None, **f):
            self.rows[len(self.rows) + 1] = dict(f, source=source)
            return len(self.rows)

        def finish(self, hid, **f):
            self.rows[hid].update(f)

    def make(self, phone_says, judge_says):
        from ladder import Ladder
        import heavy
        heavy.release(heavy.holder()["who"]) if heavy.holder() else None      # a lock left by another test
        s, l = fresh([{"id": "P1", "ip": "127.0.0.1", "port": 9001, "model": "Qwen3.5-2B.Q4_K_M.gguf"},
                      {"id": "L1", "ip": "127.0.0.1", "port": 8091, "model": "Qwen3.5-9B.Q4_K_M.gguf"}])
        calls = []

        def streamer(url, token, body, on_reason, on_text, stop, timeout=600):
            calls.append((url, body))
            on_text(judge_says if ":8091" in url else phone_says)
            return {}
        root = tempfile.mkdtemp()
        e = ChatEngine(Mind(root), Vault(root), l, s, a.classify, post=FakeFetch(), search=lambda q: [], streamer=streamer)
        e.hub, e.ladder = self.Hub(["P1"]), Ladder(l)
        e.ctx_for = lambda w: 2048
        l.release = lambda wid, linger=0: None      # no linger in tests: the judge is free at once
        return e, l, calls

    BARE = [{"role": "user", "content": "Who wrote Dune?"}]

    def test_a_pass_and_a_fail_are_recorded_for_the_phone(self):
        e, l, calls = self.make("Frank Herbert wrote Dune.", '{"pass": true, "why": ""}')
        r = e.practice("Who wrote Dune?", "QUICK_ANSWER", self.BARE)
        self.assertEqual((r["by"], r["result"]), ("P1", "pass"))
        self.assertEqual(l.quality("QUICK_ANSWER", "Qwen3.5-2B.Q4_K_M.gguf"), (1, 0))
        self.assertEqual(e.hub.rows[1]["source"], "practice")
        self.assertIn("checked by L1", e.hub.rows[1]["note"])
        e, l, _ = self.make("Isaac Asimov wrote Dune.", '{"pass": false, "why": "wrong author"}')
        self.assertEqual(e.practice("Who wrote Dune?", "QUICK_ANSWER", self.BARE)["result"], "fail")
        self.assertEqual(l.quality("QUICK_ANSWER", "Qwen3.5-2B.Q4_K_M.gguf"), (0, 1))

    def test_a_phone_gets_no_earlier_turn_that_used_anything_personal(self):
        e, l, calls = self.make("x", "{}")
        conv = {"messages": [
            {"id": 1, "role": "user", "content": "what is the test word?", "meta": None},
            {"id": 2, "role": "assistant", "content": "The test word is plum-tango.", "meta": {"worker": "L1", "memories": [7], "files": []}},
            {"id": 3, "role": "user", "content": "capital of Australia?", "meta": None},
            {"id": 4, "role": "assistant", "content": "Canberra.", "meta": {"worker": "P1", "memories": [], "files": []}},
            {"id": 5, "role": "user", "content": "what did I say about the shed?", "meta": None},
            {"id": 6, "role": "assistant", "content": "You chose the green one.", "meta": {"worker": "L1", "memories": [], "files": [], "past": 2}},
            {"id": 7, "role": "user", "content": "and of Canada?", "meta": None}]}
        sent = json.dumps(e.messages(conv, "", clean=True)[1:])
        self.assertNotIn("plum-tango", sent)
        self.assertNotIn("test word", sent)              # cfg's own line of that turn stays too
        self.assertNotIn("green one", sent)
        self.assertIn("Canberra", sent)
        self.assertIn("and of Canada?", sent)
        self.assertNotIn("Canberra", json.dumps(e.messages(dict(conv, project=3), "", clean=True)[1:]))      # a project chat: only the request
        self.assertIn("plum-tango", json.dumps(e.messages(conv, "")))                                        # the laptop model keeps it all

    def test_no_practice_on_a_held_phone_or_when_switched_off(self):
        e, l, calls = self.make("x", "{}")
        l.knobs["held"] = ["P1"]
        self.assertEqual(e.practice("Who wrote Dune?", "QUICK_ANSWER", self.BARE)["result"], "skipped")
        l.knobs["held"] = []
        l.knobs["practice"] = 0
        self.assertIsNone(e.practice("Who wrote Dune?", "QUICK_ANSWER", self.BARE))
        self.assertEqual(calls, [])


class LearnerTimesTest(unittest.TestCase):
    def test_answer_length_and_timed_comparisons(self):
        s, l = fresh()
        self.assertEqual(l.answer_len("QUICK_ANSWER", 90), 90)
        for n in (40, 40, 40, 40, 40):
            l.record_answer_len("QUICK_ANSWER", n)
        self.assertEqual(l.answer_len("QUICK_ANSWER", 90), 40)
        for _ in range(21):
            l.record_baseline("research", "same", 99.0, 9.0)
        self.assertEqual(l.baseline_seconds("research")["l1"], 9.0)
        self.assertTrue(l.swarm_loses("research"))          # slower and no better
        for _ in range(40):
            l.record_baseline("code", "swarm", 99.0, 9.0)
        self.assertFalse(l.swarm_loses("code"))             # slower but better: it keeps going to the swarm


class RecallHttpTest(unittest.TestCase):
    """The phone sends its chat lines and searches by meaning with its own token."""

    def setUp(self):
        from recall import Recall
        self.s, self.l = fresh()
        root = tempfile.mkdtemp()
        v, self.m = Vault(root), Mind(root)
        eng = ChatEngine(self.m, v, self.l, self.s, a.classify, streamer=FakeStream("", "hi los"))
        eng.recall = Recall(self.m, None)
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), a.make_app_handler(
            self.s, self.l, a.Jobs(self.s, self.l), TOKEN, PHONE, v, None, None, self.m, eng))
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()

    call = HttpTest.call

    def test_lines_in_then_found(self):
        lines = [{"id": 1, "c": 1, "role": "USER", "text": "the shelves should be 16 inches deep", "via": "CHAT", "at": 1700000000000},
                 {"id": 2, "c": 1, "role": "ASSISTANT", "text": "Noted for the garage.", "via": "CHAT", "at": 1700000001000}]
        self.assertEqual(self.call("/mind/chats", {"v": 1, "lines": lines, "more": False}, tok=PHONE), (200, {"have": 2}))
        self.assertEqual(self.call("/mind/chats", {"lines": lines}, tok=PHONE)[0], 400)
        code, out = self.call("/mind/search", {"q": "how deep are the shelves", "k": 5}, tok=PHONE)
        self.assertEqual(code, 200)
        self.assertEqual((out["hits"][0]["source"], out["hits"][0]["at"]), ("chat", 1700000000000))
        self.assertIn("16 inches", out["hits"][0]["text"])
        self.assertEqual(self.call("/mind/recall", tok=PHONE)[0], 401)          # the index page is the Desktop's
        self.assertEqual(self.call("/mind/recall")[1]["chunks"], {"n30": 1})

class GateHoldTest(unittest.TestCase):
    def test_the_model_takes_no_work_beside_somebody_elses_heavy_job(self):
        import chat, heavy, os, tempfile
        from pathlib import Path
        os.environ["GEEG_HEAVY_LOCK"] = str(Path(tempfile.mkdtemp()) / "heavy.lock")
        self.addCleanup(os.environ.pop, "GEEG_HEAVY_LOCK", None)
        flag = heavy.path().parent / "l1.writing"
        t, held, slept = [0.0], [{"who": "n30-thread", "what": "gradle"}] * 3, []

        def sleep(s):
            slept.append(s)
            t[0] += s
            if held:
                held.pop()
        g = chat.Gate(now=lambda: t[0], sleep=sleep)
        g.hold = lambda: held[0] if held else None
        with g:
            self.assertEqual(slept, [2, 2, 2])
            self.assertTrue(flag.exists())                   # a build can see the model is writing
        self.assertFalse(flag.exists())
        held.extend([{"who": "x", "what": "a long job"}] * 500)      # a job that does not end: the model says it is resting
        with self.assertRaises(chat.Busy):
            g.acquire()
        self.assertFalse(flag.exists())
        held.clear()
        with g:                                              # and the gate is free again afterwards
            pass

    def test_the_routing_question_never_waits_behind_a_heavy_job(self):
        import chat, laptop_app
        asked = []
        w = {"id": "L1", "ip": "127.0.0.1", "port": 8091, "token": None, "model": "9b", "state": "idle", "last_seen": 9e12}

        class S:
            def workers(self, with_token=False):
                return [w]
        g = chat.Gate()
        g.hold = lambda: {"who": "eval loop", "what": "farm"}
        ask = laptop_app.ask_l1(S(), lambda *a, **k: asked.append(a) or {"choices": [{"message": {"content": "{}"}}]}, gate=g)
        orig = laptop_app.c.is_available
        laptop_app.c.is_available = lambda *a: True
        self.addCleanup(setattr, laptop_app.c, "is_available", orig)
        self.assertIsNone(ask("p", {}))                      # the rules decide, at once
        self.assertEqual(asked, [])
        g.hold = lambda: None
        self.assertEqual(ask("p", {}), {})
        self.assertEqual(len(asked), 1)


if __name__ == "__main__":
    unittest.main()
