import io
import json
import random
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import coordinator as c
import laptop_app as a
from chat import ChatEngine, ThinkSplitter, short_model
from experiments import Experiments
from learner import Learner
from mind import Mind, categorize, remember_request, words
from testsuite import TestRunner, clean_test
from vault import Vault

TOKEN = "s" * 32
L1_MODEL = "Huihui-Qwen3.5-9B-abliterated.Q4_K_M.gguf"


def fake_stream(script):
    """Like llama-server's stream: reasoning first, then content, then timings."""
    calls = []

    def stream(url, body, token=None, timeout=600):
        calls.append(body)
        for d in script(body):
            yield d
    stream.calls = calls
    return stream


def answer_with_thinking(body):
    yield {"reasoning_content": "cfg asked about "}
    yield {"reasoning_content": "the drive."}
    yield {"content": "The drive is "}
    yield {"content": "the 5 TB one."}
    yield {"_timings": {"predicted_per_second": 21.5, "prompt_per_second": 300}}


class MindTest(unittest.TestCase):
    def setUp(self):
        self.m = Mind(tempfile.mkdtemp())

    def test_categories_and_remember(self):
        self.assertEqual(categorize("my sister is Ana"), "PERSON")
        self.assertEqual(categorize("I prefer short answers"), "PREFERENCE")
        self.assertEqual(categorize("when I say the drive I mean D:"), "LESSON")
        self.assertEqual(categorize("I live in San Diego"), "FACT")
        self.assertEqual(categorize("random thought"), "NOTE")
        self.assertEqual(remember_request("Remember that my sister is Ana."), "my sister is Ana")
        self.assertIsNone(remember_request("do you remember my sister?"))
        self.assertIsNone(remember_request("what's up"))
        self.assertNotIn("the", words("the drive of geeg"))

    def test_search_ranks_by_match_then_importance_and_logs(self):
        a1 = self.m.add("The garage door code is 4512", "NOTE")
        a2 = self.m.add("My sister Ana lives near the garage", "PERSON")
        self.m.add("Buy milk", "NOTE")
        hits = self.m.search("what is the garage door code", chat="c1")
        self.assertEqual(hits[0]["id"], a1["id"])
        self.assertIn(a2["id"], [h["id"] for h in hits])
        self.assertIn("match", hits[0]["why"])
        self.assertEqual(self.m.get(a1["id"])["uses"], 1)
        log = self.m.logs(chat="c1")
        self.assertEqual(log[0]["kind"], "recall")
        self.assertEqual(self.m.search(""), [])

    def test_edit_pin_forget_and_core(self):
        x = self.m.add("I work nights", "FACT")
        self.assertEqual(self.m.add("i work nights")["id"], x["id"])      # no duplicates
        self.m.update(x["id"], text="I work night shifts", pinned=True)
        self.assertEqual(self.m.core()[0]["text"], "I work night shifts")
        self.assertTrue(self.m.search("night shifts")[0]["pinned"])
        self.assertTrue(self.m.forget(x["id"]))
        self.assertEqual(self.m.search("night shifts"), [])
        kinds = [l["kind"] for l in self.m.logs()]
        self.assertIn("forget", kinds)
        self.assertIn("edit", kinds)

    def test_projects_files_and_file_search(self):
        p = self.m.add_project("Garage shelves", "metal shelving along the back wall")
        self.m.add_task(p["id"], "buy brackets")
        self.m.add_decision(p["id"], "use 2x4s")
        body = b"Shelf plan: four brackets, 2x4 studs every 16 inches."
        f = self.m.put_file(p["id"], "plan.md", io.BytesIO(body), len(body))
        self.assertEqual(f["link"], f"geeg://file/{p['id']}/plan.md")
        got = self.m.project(p["id"])
        self.assertEqual((len(got["tasks"]), len(got["decisions"]), got["files"][0]["name"]), (1, 1, "plan.md"))
        hits = self.m.find_files("how many brackets for the shelf")
        self.assertEqual(hits[0]["name"], "plan.md")
        self.assertEqual(self.m.find_projects("garage")[0]["id"], p["id"])
        self.assertTrue(self.m.delete_file(p["id"], "plan.md"))
        self.assertEqual(self.m.find_files("brackets"), [])
        with self.assertRaises(ValueError):
            self.m.put_file(999, "x.txt", io.BytesIO(b"x"), 1)

    def test_lessons_import_once(self):
        self.assertEqual(self.m.import_lessons(["say hi first", "say hi first"]), 1)
        self.assertEqual(self.m.import_lessons(["say hi first"]), 0)
        self.assertEqual(self.m.lessons()[0]["category"], "LESSON")


class ThinkTest(unittest.TestCase):
    def test_split_inline_think_tags_across_chunks(self):
        s, out = ThinkSplitter(), []
        for piece in ["<thi", "nk>hmm, ", "ok</th", "ink>Hello", " there"]:
            out += s.feed(piece)
        think = "".join(p for k, p in out if k == "think")
        text = "".join(p for k, p in out if k == "text")
        self.assertEqual((think, text), ("hmm, ok", "Hello there"))

    def test_short_model(self):
        self.assertEqual(short_model(L1_MODEL), "Qwen3.5 9B.Q4_K_M")


class EngineTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.mkdtemp()
        self.v = Vault(Path(d) / "store")
        self.m = Mind(self.v.root)
        self.store = c.Store(Path(d) / "swarm.db")
        self.learner = Learner(self.store.db, self.store.lock, random.Random(1))
        self.stream = fake_stream(answer_with_thinking)
        self.e = ChatEngine(self.m, self.v, self.store, None, self.learner, stream=self.stream,
                            laptop_health=lambda: {"up": True, "model": L1_MODEL}, classify=a.classify)

    def test_turn_streams_steps_thinking_text_and_saves(self):
        self.m.add("the drive means the 5 TB drive", "LESSON")
        self.m.add("My media lives on the big drive", "FACT")
        p = self.m.add_project("Media server")
        evs = list(self.e.run(None, "which drive should the media go on?"))
        kinds = [next(iter(e)) for e in evs]
        self.assertEqual(kinds[:3], ["chat", "user", "step"])
        self.assertIn("recall", kinds)
        steps = [e["step"] for e in evs if "step" in e]
        self.assertTrue(steps[1].startswith("Answering on the laptop") or steps[1].startswith("Thinking on the laptop"))
        self.assertEqual(steps[-1], "Writing")
        done = evs[-1]["done"]
        self.assertEqual(done["content"], "The drive is the 5 TB one.")
        self.assertEqual(done["thinking"], "cfg asked about the drive.")
        self.assertEqual((done["meta"]["by"], done["meta"]["tps"]), ("L1", 21.5))
        system = self.stream.calls[0]["messages"][0]["content"]
        self.assertIn("the drive means the 5 TB drive", system)        # lesson always goes in
        self.assertIn(f"geeg://project/{p['id']}", system)              # projects are linkable
        self.assertEqual(self.learner.speed("L1", L1_MODEL)["tg_tps"], 21.5)
        cid = evs[0]["chat"]
        self.assertEqual([m["role"] for m in self.m.messages(cid)], ["user", "assistant"])
        self.assertIsNotNone(self.v.get_chat(cid))                      # archived on the drive

    def test_remember_saves_and_retry_replaces_answer(self):
        evs = list(self.e.run(None, "remember that my sister is Ana"))
        saved = next(e["saved"] for e in evs if "saved" in e)
        self.assertEqual((saved["category"], saved["text"]), ("PERSON", "my sister is Ana"))
        cid = evs[0]["chat"]
        evs2 = list(self.e.run(cid, "", regenerate=True))
        self.assertIn("done", evs2[-1])
        self.assertEqual([m["role"] for m in self.m.messages(cid)], ["user", "assistant"])

    def test_stop_keeps_partial_answer(self):
        g = self.e.run(None, "tell me about the drive")
        for ev in g:
            if ev.get("text"):
                break
        g.close()
        cid = self.m.chats()[0]["id"]
        last = self.m.messages(cid)[-1]
        self.assertEqual((last["role"], last["meta"]["stopped"]), ("assistant", True))
        self.assertTrue(last["content"].startswith("The drive"))

    def test_feedback_teaches_and_learns(self):
        done = list(self.e.run(None, "hi"))[-1]["done"]
        r = self.e.feedback(done["id"], False, "Don't call me sir")
        self.assertEqual(r["lesson"]["category"], "LESSON")
        ok, bad = self.learner.quality(done["meta"]["kind"], L1_MODEL)
        self.assertEqual((ok, bad), (0, 2.0))

    def test_laptop_down_goes_to_a_phone(self):
        self.e.laptop_health = lambda: {"up": False, "model": None}
        self.store.upsert_worker({"id": "P5", "serial": "s", "ip": "10.0.0.5", "port": 8092, "token": "t",
                                  "ram_gb": 4, "model": "Huihui-Qwen3.5-2B-abliterated.Q4_K_M.gguf"})
        self.store.mark_seen("P5", True, now=time.time())

        def fetch(url, token, body=None, timeout=5):
            return {"choices": [{"message": {"content": "<think>short</think>Hi from P5", "reasoning_content": None}}],
                    "timings": {"predicted_per_second": 8.0}}
        disp = a.LearningDispatcher(self.store, self.learner, fetch)
        stop = threading.Event()

        def loop():
            while not stop.is_set():
                for th in disp.tick():
                    th.join()
                time.sleep(0.05)
        threading.Thread(target=loop, daemon=True).start()
        try:
            evs = list(self.e.run(None, "hello"))
        finally:
            stop.set()
        steps = [e["step"] for e in evs if "step" in e]
        self.assertIn("Waiting for a free phone", steps)
        self.assertTrue(any(s.startswith("Thinking on P5") for s in steps))
        self.assertEqual(evs[-1]["done"]["content"], "Hi from P5")
        self.assertEqual(evs[-1]["done"]["thinking"], "short")

    def test_laptop_only_when_down_gives_plain_error(self):
        def broken(url, body, token=None, timeout=600):
            raise OSError("[WinError 10061] refused")
            yield
        self.e.stream = broken
        evs = list(self.e.run(None, "hi", model="laptop"))
        self.assertIn("Start the laptop model", evs[-1]["error"])


class LearnerKnobsTest(unittest.TestCase):
    def test_pin_min_size_and_time_weight(self):
        s = c.Store(Path(tempfile.mkdtemp()) / "x.db")
        l = Learner(s.db, s.lock, random.Random(1))
        ws = [{"id": "L1", "model": L1_MODEL}, {"id": "P1", "model": "Huihui-Qwen3.5-2B-abliterated.Q8_0.gguf"}]
        self.assertEqual(l.pick({"request": {"kind": "CODE_OR_BUILD"}}, ws)["id"], "L1")
        l.set_settings({"pins": {"QUICK_ANSWER": "P1"}})
        self.assertEqual(l.pick({"request": {"kind": "QUICK_ANSWER"}}, ws)["id"], "P1")
        self.assertEqual(l.pick({"request": {"kind": "QUICK_ANSWER", "avoid": ["P1"]}}, ws[:1])["id"], "L1")
        l.set_settings({"min_b": {"QUICK_ANSWER": 5}})
        self.assertFalse(l.fits("QUICK_ANSWER", ws[1]))
        st = l.set_settings({"time_weight": 9, "explore": 0})
        self.assertEqual((st["time_weight"], st["explore"]), (2.0, 0.0))
        l.set_quality("chat", L1_MODEL, 5, 1)
        self.assertEqual(l.quality("chat", L1_MODEL), (5.0, 1.0))
        l.set_quality("chat", L1_MODEL)
        self.assertEqual(l.quality("chat", L1_MODEL), (0.0, 0.0))


class CustomTestsTest(unittest.TestCase):
    def test_custom_tests_join_the_suite_and_quick_test(self):
        s = c.Store(Path(tempfile.mkdtemp()) / "x.db")
        l = Learner(s.db, s.lock, random.Random(1))
        exps = Experiments(s.db, s.lock, l)
        tr = TestRunner(s, l, exps)
        s.upsert_worker({"id": "L1", "serial": None, "ip": "127.0.0.1", "port": 8091, "token": None, "ram_gb": 16,
                         "model": L1_MODEL})
        with self.assertRaises(ValueError):
            clean_test({"p": "hi"})                    # no check
        t = tr.add_custom("my_kind", {"p": "Say the word banana.", "any": "banana, bananas", "t": 20})
        self.assertEqual(t["any"], ["banana", "bananas"])
        self.assertEqual(len(tr.suite("my_kind")), 1)
        self.assertIn("my_kind", tr.suites())
        run = tr.quick("my_kind", "L1")
        self.assertEqual((run["total"], run["model"]), (1, "Huihui-Qwen3.5-9B-abliterated.Q4_K_M"))
        task = s.get(run["tasks"][0])
        self.assertTrue(s.transition(task["id"], "assigned", worker="L1"))
        self.assertTrue(s.transition(task["id"], "running"))
        self.assertTrue(s.transition(task["id"], "completed", result=json.dumps({"text": "Bananas!"})))
        tr.tick()
        done = tr.get(run["id"])
        self.assertEqual((done["state"], done["passed"]), ("done", 1))
        self.assertTrue(tr.delete_custom(t["id"]))
        cmp_ = tr.compare("hello", ["L1", "nope"])
        self.assertEqual([x["worker"] for x in cmp_], ["L1"])


class DeskApiTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.mkdtemp()
        self.s = c.Store(Path(d) / "swarm.db")
        self.l = Learner(self.s.db, self.s.lock, random.Random(1))
        jobs = a.Jobs(self.s, self.l)
        self.v = Vault(Path(d) / "store")
        self.m = Mind(self.v.root)
        exps = Experiments(self.s.db, self.s.lock, self.l)
        tests = TestRunner(self.s, self.l, exps)
        eng = ChatEngine(self.m, self.v, self.s, jobs, self.l, stream=fake_stream(answer_with_thinking),
                         laptop_health=lambda: {"up": True, "model": L1_MODEL}, classify=a.classify)
        H = a.make_app_handler(self.s, self.l, jobs, TOKEN, "", self.v, exps, tests, self.m, eng)
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()

    def call(self, path, body=None, raw=None, tok=TOKEN):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        req = urllib.request.Request(self.base + path, data=data, method="POST" if data is not None else "GET")
        if tok:
            req.add_header("Authorization", "Bearer " + tok)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def test_chat_send_streams_ndjson(self):
        code, body = self.call("/chat/send", {"text": "which drive?"})
        self.assertEqual(code, 200)
        evs = [json.loads(x) for x in body.decode().splitlines()]
        self.assertEqual(evs[-1]["done"]["content"], "The drive is the 5 TB one.")
        cid = evs[0]["chat"]
        code, ch = self.call(f"/chats/{cid}")
        self.assertEqual(len(json.loads(ch)["messages"]), 2)
        mid = evs[-1]["done"]["id"]
        code, r = self.call("/chat/feedback", {"msg": mid, "good": True})
        self.assertEqual(code, 200)

    def test_memory_routes_and_auth(self):
        self.assertEqual(self.call("/mind/memory", tok=None)[0], 401)
        code, item = self.call("/mind/memory", {"text": "I like dark mode"})
        item = json.loads(item)
        self.assertEqual((code, item["category"]), (201, "PREFERENCE"))
        code, _ = self.call(f"/mind/memory/{item['id']}", {"pinned": True, "category": "FACT"})
        code, r = self.call("/mind/memory?q=dark+mode")
        r = json.loads(r)
        self.assertEqual((r["items"][0]["category"], r["items"][0]["pinned"]), ("FACT", 1))
        self.assertEqual(self.call(f"/mind/memory/{item['id']}/forget", {})[0], 200)
        self.assertEqual(json.loads(self.call("/mind/memory")[1])["items"], [])
        self.call("/persona", {"teach": "say hi first"})
        self.assertEqual(self.m.lessons()[0]["text"], "say hi first")

    def test_projects_and_file_round_trip(self):
        code, p = self.call("/projects", {"name": "Trip"})
        pid = json.loads(p)["id"]
        code, f = self.call(f"/files/{pid}/my%20notes.txt", raw=b"bring the tent")
        self.assertEqual(code, 201)
        code, data = self.call(f"/files/{pid}/my%20notes.txt")
        self.assertEqual((code, data), (200, b"bring the tent"))
        code, proj = self.call(f"/projects/{pid}")
        self.assertEqual(json.loads(proj)["files"][0]["name"], "my notes.txt")
        self.assertEqual(self.call(f"/projects/{pid}/tasks", {"text": "book site"})[0], 201)

    def test_learning_and_tests_routes(self):
        code, st = self.call("/learning/settings", {"time_weight": 0.2, "pins": {"chat": "L1"}})
        self.assertEqual(json.loads(st)["pins"], {"chat": "L1"})
        code, t = self.call("/tests/custom", {"kind": "chat", "p": "2+2? number only", "re": r"\b4\b"})
        self.assertEqual(code, 201)
        code, su = self.call("/tests/suites")
        self.assertEqual(len(json.loads(su)["chat"]["custom"]), 1)
        code, err = self.call("/tests/custom", {"kind": "chat", "p": "x"})
        self.assertEqual(code, 400)
        code, lm = self.call("/laptop/model")
        self.assertIn("files", json.loads(lm))


if __name__ == "__main__":
    unittest.main()
