"""7.10 "nothing personal to workers": the hard gate. deploy.py refuses to push to phones unless this passes:

    py -m unittest test_privacy_gate

Made-up facts only (seeded here, gone with the temp folder): the test word "plum-tango", the person "Zebulon
Quarry", zq.test@example.test and 555 201 3344.
"""
import json
import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "worker-agent"))

import agent  # noqa: E402
import agent_hub as ah  # noqa: E402
import coordinator as c  # noqa: E402
import ctxjobs  # noqa: E402
import privacy  # noqa: E402

SECRET = "the test word is plum-tango"
NAME, EMAIL, PHONE = "Zebulon Quarry", "zq.test@example.test", "555 201 3344"


def blob(x) -> str:
    return json.dumps(x, default=str).lower()


class Gate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self._deny, self._models = privacy.DENY_FILE, privacy.PERSONAL_MODELS
        privacy.DENY_FILE, privacy.PERSONAL_MODELS = t / "deny_names.txt", t / "personal_models.txt"
        privacy.DENY_FILE.write_text(NAME + "\n", encoding="utf-8")
        privacy.RECORDER = self.sent = []
        db = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        db.row_factory = sqlite3.Row
        self.ws = [{"id": f"P{i}", "token": "t", "model": "Huihui-Qwen3.5-2B.gguf"} for i in (1, 2)]
        self.hub = ah.AgentHub(db, threading.RLock(), lambda: self.ws, archive=None, rng=lambda: 0.99,
                               workmem_path=t / "pool.db")
        agent.WORK, agent.DB, agent.CTX_CACHE = t / "work", t / "log.db", t / "ctx.db"
        agent.CONF = {"llm": "x", "token": "t", "coordinator": "x", "id": "P1"}
        agent.llm_post = lambda body, **k: {"choices": [{"message": {"content": "ok"}}],
                                            "timings": {"cache_n": 0, "prompt_n": 10}}

    def tearDown(self):
        privacy.DENY_FILE, privacy.PERSONAL_MODELS = self._deny, self._models
        privacy.RECORDER = None
        self.hub.wm.close()
        self.tmp.cleanup()

    def drain(self):
        """Every packet the phones would get now, and the pool sync for each."""
        for _ in range(20):
            got = False
            for w in self.ws:
                p = self.hub.next_for(w)
                if p:
                    got = True
                    self.hub.result(w, {"task": p["task"], "ok": True, "result": "done"})
            if not got:
                break
        for w in self.ws:
            self.hub.memory_since(w, 0)

    # (1) a made-up fact tagged personal never reaches a phone, on any route
    def test_1_seeded_personal_fact_is_never_sent(self):
        tag = {"tags": ["personal"]}
        self.hub.wm.add([{"kind": "fix", "ttype": "coding", "topic": "csv", "text": SECRET, "evidence": "t", **tag}], "P1")
        self.hub.wm.add([{"kind": "lesson", "ttype": "coding", "topic": "csv", "text": SECRET, "evidence": "t",
                          "source": "cfg"}], "laptop")
        for route in (lambda: self.hub.submit({"type": "coding", "prompt": "write add(a, b)",
                                               "extra": {"files": [{"name": "notes.txt", "text": SECRET, **tag}]}}),
                      lambda: self.hub.submit({"type": "coding", "prompt": SECRET, **tag}),
                      lambda: self.hub.submit({"type": "reasoning", "prompt": "2+2", "extra": {"memory": [
                          {"kind": "fix", "text": SECRET, **tag}]}}),
                      lambda: self.hub.job({"kind": "chat", "text": "hi", "context": [
                          {"h": ctxjobs.fingerprint(SECRET), "kind": "file", "text": SECRET, **tag}]}, wait=False),
                      lambda: self.hub.submit({"type": "check", "prompt": "check it", "lane": "practice",
                                               "extra": {"check": {"answer": SECRET}}, **tag})):
            try:
                route()
            except (ValueError, ctxjobs.Reject):
                pass
        self.hub.job({"kind": "chat", "text": "csv rows", "context": []}, wait=False)
        self.drain()
        self.assertTrue(self.sent, "the recorder saw no traffic at all")
        self.assertNotIn("plum-tango", blob(self.sent))

    # (2) a job naming a person on the deny list, with an email and a phone number, is refused on every route
    def test_2_deny_list_person_refused_everywhere(self):
        for text in (f"Write a birthday note to {NAME}", f"mail {EMAIL}", f"call {PHONE} later"):
            for lane in ("real", "practice", "overnight"):
                with self.assertRaises(ValueError, msg=(text, lane)):
                    self.hub.submit({"type": "coding", "prompt": text, "lane": lane})
            with self.assertRaises(ValueError):
                self.hub.submit({"type": "shadow", "kind": "coding", "prompt": text})
            with self.assertRaises(ValueError):  # /check carries the answer to check
                self.hub.submit({"type": "check", "prompt": "check", "extra": {"check": {"answer": text}}})
            with self.assertRaises(ctxjobs.Reject) as e:  # a job part's own text
                self.hub.job({"kind": "chat", "text": text}, wait=False)
            self.assertEqual(e.exception.code, 422)
            with self.assertRaises(ctxjobs.Reject) as e:  # a context block
                self.hub.job({"kind": "chat", "text": "summarise", "context": [
                    {"h": ctxjobs.fingerprint(text), "kind": "file", "text": text}]}, wait=False)
            self.assertEqual(e.exception.code, 422)
            with self.assertRaises(privacy.Refused):  # the old /tasks route, right before it calls the phone
                privacy.gate(c.build_chat_request({"prompt": text}), "tasks", "P1")
        # even if something got into the queue around the door, the packet gate fails it and sends nothing
        self.hub.db.execute("INSERT INTO agent_tasks (type, prompt, state, extra, created, updated) "
                            "VALUES ('coding', ?, 'pending', '{}', 0, 0)", (f"note for {NAME}",))
        self.assertEqual(self.hub.next_for(self.ws[0]), {})
        self.assertNotIn("zebulon", blob(self.sent))
        self.assertNotIn(NAME.lower(), blob(privacy.gate({"ok": 1}, "probe")))  # the list itself is never sent

    def test_2b_old_tasks_route_never_calls_the_phone(self):
        tmp = Path(self.tmp.name)
        store = c.Store(tmp / "swarm.db")
        calls = []
        store.upsert_worker({"id": "P1", "serial": "s", "ip": "127.0.0.1", "port": 1, "token": "w", "ram_gb": 6})
        store.mark_seen("P1", True)
        tid = store.add_task({"prompt": f"write to {EMAIL}"})
        d = c.Dispatcher(store, fetch=lambda *a, **k: calls.append(a) or {"choices": [{"message": {"content": "x"}}]},
                         backoff_s=0)
        for th in d.tick():
            th.join(10)
        self.assertEqual(calls, [])
        self.assertEqual(store.get(tid)["state"], "failed")
        store.db.close()

    # (3) after a job ends the phone holds no job text, and its context cache holds work items only
    def test_3_phone_keeps_no_job_text(self):
        task = {"task": 41, "type": "coding_part" if False else "chat_part", "prompt": "summarise the rows",
                "template": "direct", "extra": {"context": [
                    {"h": ctxjobs.fingerprint("Playbook: be short."), "kind": "playbook", "text": "Playbook: be short."},
                    {"h": ctxjobs.fingerprint("Task: CSV merger."), "kind": "task", "text": "Task: CSV merger."},
                    {"h": ctxjobs.fingerprint("[fix] sort first"), "kind": "work_item", "text": "[fix] sort first"}]}}
        out = agent.work(task)
        agent.finish(task, agent.WORK / "41")
        self.assertTrue(out["ok"])
        self.assertFalse((agent.WORK / "41").exists())
        db = agent.log_db()
        self.assertEqual(db.execute("SELECT prompt, result FROM log WHERE task=41").fetchone(), (None, None))
        db.close()
        cache = ctxjobs.BlockCache(agent.CTX_CACHE)
        self.assertEqual(cache.hashes(), [ctxjobs.fingerprint("[fix] sort first")])
        cache.close()

    # (4) pool items marked personal or from cfg's words never go to a worker; nor does a personal model
    def test_4_personal_pool_items_and_models_never_offered(self):
        n = self.hub.wm.add([{"kind": "lesson", "ttype": "coding", "topic": "csv", "text": "Merge CSV rows by key.",
                              "evidence": "t", "personal": True},
                             {"kind": "lesson", "ttype": "coding", "topic": "csv", "text": "Sort CSV rows first.",
                              "evidence": "t", "source": "cfg:voice"}], "laptop")
        self.assertEqual(n, 0)
        r = self.hub.pool_push([{"kind": "lesson", "ttype": "coding", "text": "Keep CSV merge stable.",
                                 "personal": True, "state": "proven"}])
        self.assertEqual((r["added"], len(r["refused"])), (0, 1))
        self.hub.submit({"type": "coding", "prompt": "merge the CSV rows by key"})
        self.drain()
        sent = blob(self.sent)
        for t in ("merge csv rows by key.", "sort csv rows first.", "keep csv merge stable."):
            self.assertNotIn(t, sent)
        privacy.PERSONAL_MODELS.write_text("Qwen-cfg-tuned.gguf\n", encoding="utf-8")
        self.assertFalse(privacy.model_ok(r"C:\Models\library\Qwen-cfg-tuned.gguf"))
        self.assertFalse(privacy.model_ok("geeg-personal-lora.gguf"))
        self.assertTrue(privacy.model_ok("Huihui-Qwen3.5-2B-abliterated.Q4_K_M.gguf"))


if __name__ == "__main__":
    unittest.main()
