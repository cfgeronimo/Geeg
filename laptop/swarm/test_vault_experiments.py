import hashlib
import io
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

import cloud
import laptop_app as a
from experiments import Experiments
from test_laptop_app import PHONE, TOKEN, WORKERS, FakeFetch, drain, fresh
from vault import Vault


class VaultTest(unittest.TestCase):
    def setUp(self):
        self.v = Vault(tempfile.mkdtemp())

    def test_chat_archive_round_trip_and_search(self):
        self.v.put_chat({"id": "c1", "device": "n30", "title": "Home batteries",
                         "messages": [{"role": "user", "content": "compare lithium and lead acid"}]})
        self.v.put_chat({"id": "c2", "title": "Movie night", "summary": "picked a film",
                         "messages": [{"role": "user", "content": "play something"}]})
        self.assertEqual(self.v.get_chat("c1")["messages"][0]["content"], "compare lithium and lead acid")
        self.assertEqual([c["id"] for c in self.v.find_chats("lithium")], ["c1"])
        self.assertEqual([c["id"] for c in self.v.find_chats("film")], ["c2"])
        self.assertEqual(len(self.v.find_chats()), 2)
        # re-sending replaces, never duplicates
        self.v.put_chat({"id": "c1", "title": "Home batteries v2", "messages": []})
        self.assertEqual(len(self.v.find_chats("lithium")), 0)
        self.assertEqual(self.v.get_chat("c1")["title"], "Home batteries v2")

    def test_names_cannot_escape_the_root(self):
        r = self.v.put_chat({"id": "../../evil", "device": "..\\x", "messages": []})
        self.assertNotIn("..", r["path"])
        with self.assertRaises(ValueError):
            self.v.put_chat({"id": "...", "messages": []})

    def test_backup_checks_hash_and_keeps_last_seven(self):
        data = b"x" * 3000
        good = hashlib.sha256(data).hexdigest()
        with self.assertRaises(ValueError):
            self.v.put_backup("n30", "memory", io.BytesIO(data), len(data), "0" * 64)
        with self.assertRaises(ValueError):
            self.v.put_backup("n30", "memory", io.BytesIO(data[:10]), len(data))
        with mock.patch("vault.time.strftime", side_effect=[f"2026{i:04d}" for i in range(10)]):
            for _ in range(10):
                self.v.put_backup("n30", "memory", io.BytesIO(data), len(data), good)
        b = self.v.backups()
        self.assertEqual(len(b), 7)
        self.assertEqual(len(list((self.v.root / "backups" / "n30" / "memory").glob("*.bin"))), 7)
        self.assertFalse(list(self.v.root.rglob("*.part")))

    def test_persona_edit_and_teach(self):
        self.assertIn("cfg, los, boss", self.v.system_prompt())
        self.v.set_persona({"teach": "the drive means the 5 TB drive"})
        self.v.set_persona({"teach": "keep answers under three sentences"})
        p = self.v.persona()
        self.assertEqual(len(p["lessons"]), 2)
        self.assertIn("- keep answers under three sentences", self.v.system_prompt())
        self.v.set_persona({"style": "Be brief."})
        self.assertTrue(self.v.system_prompt().startswith("Be brief."))


class ExperimentsTest(unittest.TestCase):
    def test_promote_and_retire(self):
        s, l = fresh()
        e = Experiments(s.db, s.lock, l)
        m1, m2, m3 = "A-2B.Q8_0", "B-2B.Q4_K_M", "C-0.8B.Q8_0"
        for m in (m1, m2, m3):
            e.add("extract", m)
        for _ in range(25):
            l.record_quality("extract", m1, True)
            l.record_quality("extract", m2, True)
            l.record_quality("extract", m3, False)
        l.record_quality("extract", m2, False, 3)
        r = e.evaluate("extract")
        self.assertEqual((r["best"], r["retired"]), (m1, [m3]))
        states = {x["model"]: x["state"] for x in e.list("extract")}
        self.assertEqual(states, {m1: "promoted", m2: "trial", m3: "retired"})
        # retired model is never picked for that kind, still fine for others
        w = {"id": "P9", "model": m3 + ".gguf"}
        self.assertIsNone(l.pick({"request": {"kind": "extract", "prompt": "x"}}, [w]))
        self.assertIsNotNone(l.pick({"request": {"kind": "check", "prompt": "x"}}, [w]))
        self.assertEqual(l.policy("extract", {"id": "P1", "model": m1})[1], 0.1)

    def test_seed_once(self):
        s, l = fresh()
        e = Experiments(s.db, s.lock, l)
        from pathlib import Path
        seed = Path(__file__).parent / "experiments-seed.json"
        n = e.seed(seed)
        self.assertGreater(n, 5)
        self.assertEqual(e.seed(seed), 0)
        self.assertEqual(len(e.list()), n)

    def test_not_enough_results(self):
        s, l = fresh()
        e = Experiments(s.db, s.lock, l)
        e.add("draft", "A-2B")
        self.assertFalse(e.evaluate("draft")["decided"])

    def test_next_swaps(self):
        s, l = fresh()
        e = Experiments(s.db, s.lock, l)
        e.add("research", "Huihui-Qwen3.5-4B-abliterated.IQ4_XS", worker="P1")
        e.add("draft", "Huihui-Qwen3.5-2B-abliterated.Q4_K_M")   # what P5 already runs
        sw = {x["worker"]: x["load"] for x in e.next_swaps(s.workers())}
        self.assertEqual(sw["P1"], "Huihui-Qwen3.5-4B-abliterated.IQ4_XS")
        self.assertNotIn("P5", sw)
        self.assertEqual(sw["P9"], "Huihui-Qwen3.5-2B-abliterated.Q4_K_M")
        e.add("CODE_OR_BUILD", "Huihui-Qwen3.5-27B-abliterated.Q3_K_M")
        sw = e.next_swaps(s.workers())
        self.assertFalse([x for x in sw if x["load"].startswith("Huihui-Qwen3.5-27B") and x["worker"] != "L1"])
        from experiments import fits_ram
        self.assertTrue(fits_ram("Huihui-Qwen3.5-27B-abliterated.Q3_K_M", {"id": "L1"}))
        self.assertFalse(fits_ram("Huihui-Qwen3.5-4B-abliterated.Q4_K_M", {"id": "P5", "ram_gb": 4}))
        self.assertTrue(fits_ram("Huihui-Qwen3.5-4B-abliterated.Q4_K_M", {"id": "P1", "ram_gb": 8}))


class CloudTest(unittest.TestCase):
    def test_needs_key_and_model(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(cloud.CloudError):
                cloud.complete("claude", [{"role": "user", "content": "hi"}])
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "k"}, clear=True):
            with self.assertRaisesRegex(cloud.CloudError, "model name"):
                cloud.complete("openai", [{"role": "user", "content": "hi"}])
        with self.assertRaises(cloud.CloudError):
            cloud.complete("bard", [])

    def test_claude_shape(self):
        seen = {}
        def post(url, headers, body):
            seen.update(url=url, headers=headers, body=body)
            return {"content": [{"type": "text", "text": "hello los"}]}
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "k"}, clear=True):
            r = cloud.complete("claude", [{"role": "system", "content": "be geeg"},
                                          {"role": "user", "content": "hi"}], 50, post=post)
        self.assertEqual((r["text"], r["label"]), ("hello los", "Claude (paid)"))
        self.assertEqual(seen["body"]["system"], "be geeg")
        self.assertEqual(seen["body"]["messages"], [{"role": "user", "content": "hi"}])
        self.assertEqual(seen["headers"]["x-api-key"], "k")


class HttpTest(unittest.TestCase):
    def setUp(self):
        self.s, self.l = fresh()
        self.v = Vault(tempfile.mkdtemp())
        self.e = Experiments(self.s.db, self.s.lock, self.l)
        self.f = FakeFetch({"L1": lambda b: "sys=" + b["messages"][0]["content"][:9]})
        self.d = a.LearningDispatcher(self.s, self.l, fetch=self.f)
        self.jobs = a.Jobs(self.s, self.l)
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), a.make_app_handler(
            self.s, self.l, self.jobs, TOKEN, PHONE, self.v, self.e))
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.stop = threading.Event()
        def loop():
            while not self.stop.is_set():
                drain(self.d, self.jobs, 1)
                self.stop.wait(0.05)
        threading.Thread(target=loop, daemon=True).start()

    def tearDown(self):
        self.stop.set()
        self.srv.shutdown()
        self.srv.server_close()

    def call(self, path, body=None, tok=TOKEN, raw: bytes | None = None, headers=None):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        req = urllib.request.Request(self.base + path, data=data, method="POST" if data is not None else "GET")
        req.add_header("Authorization", "Bearer " + tok)
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def test_persona_reaches_the_model_and_phone_can_teach(self):
        code, _ = self.call("/persona", {"teach": "say hi first"}, tok=PHONE)
        self.assertEqual(code, 200)
        code, r = self.call("/v1/chat/completions", {"model": "geeg-CODE_OR_BUILD",
                                                     "messages": [{"role": "user", "content": "x"}]}, tok=PHONE)
        self.assertEqual(r["choices"][0]["message"]["content"], "sys=You are G")

    def test_archive_and_backup_from_phone(self):
        self.assertEqual(self.call("/archive/chats", {"id": "a1", "title": "t",
                                                      "messages": [{"role": "user", "content": "tacos"}]}, tok=PHONE)[0], 201)
        code, found = self.call("/archive/chats?q=tacos", tok=PHONE)
        self.assertEqual([c["id"] for c in found], ["a1"])
        self.assertEqual(self.call("/archive/chats/a1", tok=PHONE)[1]["title"], "t")
        data = b"backup-bytes"
        code, r = self.call("/backup/n30/memory", raw=data, tok=PHONE,
                            headers={"X-Sha256": hashlib.sha256(data).hexdigest()})
        self.assertEqual((code, r["bytes"]), (201, len(data)))
        self.assertEqual(self.call("/storage", tok=PHONE)[0], 401)
        self.assertEqual(len(self.call("/storage")[1]["backups"]), 1)

    def test_deepseek_is_an_option_with_a_pasted_key_and_never_gets_personal_text(self):
        import tempfile as tf
        from pathlib import Path
        f = Path(tf.mkdtemp()) / "paid_keys.json"
        with mock.patch.dict(os.environ, {"GEEG_PAID_KEYS": str(f)}):
            os.environ.pop("DEEPSEEK_API_KEY", None)
            self.assertFalse(cloud.available()["deepseek"]["key_set"])
            with self.assertRaisesRegex(cloud.CloudError, "Settings"):
                cloud.complete("deepseek", [{"role": "user", "content": "hi"}])
            with self.assertRaises(cloud.CloudError):
                cloud.set_key("deepseek", "short")
            self.assertTrue(cloud.set_key("deepseek", "sk-test-0123456789"))
            self.assertEqual(cloud.available()["deepseek"], {"key_set": True, "model": "deepseek-flash"})
            seen = {}

            def post(url, headers, body, timeout=120):
                seen.update(url=url, headers=headers, body=body)
                return {"choices": [{"message": {"content": "ready", "reasoning_content": "hidden"}}]}
            r = cloud.complete("deepseek", [{"role": "user", "content": "hi"}], 50, post=post)
            self.assertEqual((r["text"], r["label"], r["model"]), ("ready", "DeepSeek (paid)", "deepseek-flash"))
            self.assertEqual(seen["url"], "https://api.deepseek.com/chat/completions")
            self.assertEqual(seen["headers"]["Authorization"], "Bearer sk-test-0123456789")
            self.assertEqual(seen["body"]["thinking"], {"type": "disabled"})

            def refused(url, headers, body, timeout=120):
                import urllib.error
                raise urllib.error.HTTPError(url, 401, "sk-test-0123456789 is wrong", {}, None)
            with self.assertRaises(cloud.CloudError) as e:
                cloud.complete("deepseek", [{"role": "user", "content": "hi"}], post=refused)
            self.assertIn("the key was refused", str(e.exception))
            self.assertNotIn("sk-test", str(e.exception))
            self.assertFalse(cloud.set_key("deepseek", ""))                    # removed again
            self.assertNotIn("sk-test", f.read_text())
        self.assertIn("deepseek", cloud.NO_PERSONAL)

    def test_cloud_only_when_named(self):
        with mock.patch.object(cloud, "complete", return_value={"text": "paid answer", "label": "Claude (paid)",
                                                                  "provider": "claude", "model": "m"}) as cm:
            code, v = self.call("/handoff", {"text": "hi", "cloud": "claude"}, tok=PHONE)
            self.assertEqual((v["text"], v["label"]), ("paid answer", "Claude (paid)"))
            code, r = self.call("/v1/chat/completions", {"model": "cloud-claude",
                                                         "messages": [{"role": "user", "content": "hi"}]}, tok=PHONE)
            self.assertEqual(r["model"], "cloud-claude via Claude (paid)")
            self.assertEqual(cm.call_count, 2)
            # an ordinary request never goes to the cloud
            self.call("/v1/chat/completions", {"model": "geeg-auto", "messages": [{"role": "user", "content": "hi"}]})
            self.assertEqual(cm.call_count, 2)
            # DeepSeek is asked only when named, and not with cfg's personal text
            code, v = self.call("/handoff", {"text": "email me at los.test@example.com about the trip", "cloud": "deepseek"}, tok=PHONE)
            self.assertEqual(v["state"], "failed")
            self.assertIn("stays on the laptop", v["error"])
            self.assertEqual(cm.call_count, 2)
            code, v = self.call("/handoff", {"text": "what is the capital of France", "cloud": "deepseek"}, tok=PHONE)
            self.assertEqual(cm.call_count, 3)

    def test_a_paid_key_is_pasted_over_the_api_and_never_read_back(self):
        f = os.path.join(tempfile.mkdtemp(), "paid_keys.json")
        with mock.patch.dict(os.environ, {"GEEG_PAID_KEYS": f}):
            code, r = self.call("/cloud", {"provider": "deepseek", "key": "sk-test-0123456789"}, tok=PHONE)
            self.assertEqual(code, 401)                                        # the phone key cannot set it
            code, r = self.call("/cloud", {"provider": "deepseek", "key": "sk-test-0123456789"})
            self.assertEqual((code, r["deepseek"]["key_set"]), (200, True))
            self.assertNotIn("sk-test", json.dumps(r))
            code, r = self.call("/cloud", {"provider": "bard", "key": "sk-test-0123456789"})
            self.assertEqual(code, 400)
            code, r = self.call("/cloud", {"provider": "deepseek", "key": ""})
            self.assertFalse(r["deepseek"]["key_set"])

    def test_experiments_api(self):
        code, e = self.call("/experiments", {"kind": "draft", "model": "X-2B"})
        self.assertEqual(code, 201)
        self.assertEqual(self.call(f"/experiments/{e['id']}/retired", {})[1], {"ok": True})
        self.assertEqual(self.call("/experiments")[1][0]["state"], "retired")
        self.assertEqual(self.call("/experiments", {"kind": "draft"}, tok=PHONE)[0], 401)


if __name__ == "__main__":
    unittest.main()
