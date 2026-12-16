import json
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
        n = self.m.seed(HERE / "mind-seed")
        self.assertGreater(n, 30)
        self.assertEqual(self.m.seed(HERE / "mind-seed"), 0)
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
            with urllib.request.urlopen(req, timeout=20) as r:
                out = r.read()
                return r.status, (out.decode() if text else json.loads(out))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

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
        self.assertEqual(r["memory"]["category"], "LESSON")
        self.assertEqual(self.l.quality("QUICK_ANSWER", full["messages"][1]["meta"]["model"])[1], 2.0)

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


class FakeClaude:
    """Stands in for Anthropic's streaming API: yields SSE lines, or raises like a refused request."""

    def __init__(self, texts=(), error=None):
        self.texts, self.error, self.bodies, self.keys = texts, error, [], []

    def __call__(self, key, body, timeout):
        import contextlib
        self.keys.append(key)
        self.bodies.append(body)
        if self.error:
            raise self.error
        lines = [b"event: content_block_delta", *[("data: " + json.dumps(
            {"type": "content_block_delta", "delta": {"type": "text_delta", "text": t}})).encode() for t in self.texts],
            b'data: {"type": "message_stop"}']
        return contextlib.nullcontext(iter(lines))


def refused(code, msg):
    import io
    return urllib.error.HTTPError("u", code, "x", {}, io.BytesIO(json.dumps({"error": {"message": msg}}).encode()))


class HelmTest(unittest.TestCase):
    def make(self, fake, on=True, key="sk-ant-test-0000000000001234"):
        from helm import Helm
        box = {"on": on}
        kf = Path(tempfile.mkdtemp()) / "keys.json"
        h = Helm(lambda: box, box.update, keyfile=kf, opener=fake)
        if key:
            h.set(key=key)
        return h, box

    def test_streams_an_answer_with_persona_as_system(self):
        fake = FakeClaude(["Hi ", "los"])
        h, _ = self.make(fake)
        got = []
        r = h.stream([{"role": "system", "content": "You are Geeg."}, {"role": "system", "content": "Keep in mind: x"},
                      {"role": "assistant", "content": "stray"}, {"role": "user", "content": "a"},
                      {"role": "user", "content": "hello"}], got.append)
        self.assertEqual((r["text"], "".join(got), r["model"]), ("Hi los", "Hi los", "claude-opus-5-5"))
        body = fake.bodies[0]
        self.assertEqual(body["system"], "You are Geeg.\n\nKeep in mind: x")
        self.assertEqual(body["messages"], [{"role": "user", "content": "a\n\nhello"}])
        self.assertTrue(body["stream"])
        st = h.status()
        self.assertEqual((st["key_set"], st["key_end"]), (True, "1234"))
        self.assertNotIn("sk-ant", json.dumps(st))

    def test_a_refusal_or_empty_reply_goes_local_without_resting_claude(self):
        from helm import HelmDeclined, MIN_TOKENS
        import contextlib

        def refusing(key, body, timeout):
            self.assertGreaterEqual(body["max_tokens"], MIN_TOKENS)      # room for its thinking
            return contextlib.nullcontext(iter([b'data: {"type": "message_delta", "delta": {"stop_reason": "refusal"}}']))
        h, _ = self.make(refusing)
        with self.assertRaises(HelmDeclined):
            h.complete([{"role": "user", "content": "x"}], max_tokens=200)
        self.assertTrue(h.ready())

    def test_no_key_or_an_error_leaves_local_models_in_charge(self):
        from helm import HelmError
        nokey, _ = self.make(FakeClaude(["x"]), key=None)
        with mock.patch.dict("os.environ", {"ANTHROPIC_API_KEY": ""}):
            self.assertFalse(nokey.ready())
        h, _ = self.make(FakeClaude(error=refused(429, "credit balance is too low")))
        with self.assertRaises(HelmError):
            h.complete([{"role": "user", "content": "x"}])
        self.assertFalse(h.ready())
        self.assertIn("no API credit", h.status()["last_error"])
        self.assertGreater(h.status()["resting_s"], 3600)
        self.assertTrue(h.set(on=True)["ready"])      # switching it on again tries straight away
        off, _ = self.make(FakeClaude(["x"]), on=False)
        self.assertFalse(off.ready())

    def test_chat_uses_the_helm_for_auto_and_falls_back(self):
        s, l = fresh()
        root = tempfile.mkdtemp()
        m = Mind(root)
        fs = FakeStream("", "local answer")
        h, _ = self.make(FakeClaude(["from ", "Claude"]))
        e = ChatEngine(m, Vault(root), l, s, a.classify, post=FakeFetch(), streamer=fs, helm=h)
        cid = m.new_conversation()["id"]
        meta = e.turn(cid, "what is 2+2?", {}, lambda ev, d: None)
        self.assertEqual((meta["worker"], meta["model"]), ("Claude", "claude-opus-5-5"))
        self.assertEqual(m.conversation(cid)["messages"][-1]["content"], "from Claude")
        self.assertEqual(fs.bodies, [])
        meta = e.turn(cid, "and on a phone?", {"model": "P5"}, lambda ev, d: None)      # a named device skips the helm
        self.assertEqual(meta["worker"], "P5")
        h.opener = FakeClaude(error=refused(429, "limit"))
        evs = []
        meta = e.turn(cid, "again?", {}, lambda ev, d: evs.append((ev, d)))
        self.assertNotEqual(meta["worker"], "Claude")
        self.assertIn("limit", meta["helm_error"])
        self.assertEqual(m.conversation(cid)["messages"][-1]["content"], "local answer")
        h.set(on=True)
        h.opener = FakeClaude(["picked by name"])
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
        evs = []
        e.turn(cid, "In one sentence, what can you do?", {"model": "P5", "thinking": False}, lambda ev, d: evs.append((ev, d)))
        body = fs.bodies[0]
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


if __name__ == "__main__":
    unittest.main()
