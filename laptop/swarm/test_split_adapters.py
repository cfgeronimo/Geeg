"""Tests for split/adapters.py: all offline, fake opener and runner, no real model or device."""
import io
import json
import os
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from split import adapters as ad


class FakeResp(io.BytesIO):
    def __init__(self, body: dict, headers=None, status=200):
        super().__init__(json.dumps(body).encode())
        self.headers, self.status = headers or {}, status


def reply(text="42", pt=11, ct=3):
    return {"model": "m", "choices": [{"message": {"content": text}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": pt, "completion_tokens": ct}}


class Opener:
    def __init__(self, *answers):
        self.answers, self.calls = list(answers), []

    def __call__(self, req, timeout=None):
        self.calls.append(req)
        a = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(a, Exception):
            raise a
        return FakeResp(*a) if isinstance(a, tuple) else a


def http429(retry="60"):
    return urllib.error.HTTPError("u", 429, "Too Many", {"retry-after": retry}, io.BytesIO(b"{}"))


def no_guard(payload, route="split", worker=None):
    return payload


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.env = mock.patch.dict(os.environ, {"GEEG_ROOT": str(self.dir), "GEEG_KEYS": str(self.dir / "keys.json")})
        self.env.start()
        os.environ.pop("GEEG_L1_OFF", None)
        (self.dir / "keys.json").write_text(json.dumps({"groq": "gsk_test"}))

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def groq(self, opener, **kw):
        kw.setdefault("daily_cap", 95)
        return ad.OpenAICompat("G", "https://api.groq.com/openai/v1", "openai/gpt-oss-20b", key_name="groq",
                               family="gpt-oss", cost="free_cloud", leaves_home=True,
                               usage_path=self.dir / "groq-usage.json", opener=opener, guard=no_guard, **kw)


class OpenAICompatTest(Base):
    def test_body_and_headers(self):
        op = Opener(FakeResp(reply("hi"), {"x-ratelimit-remaining-requests": "80"}))
        r = self.groq(op).complete("Add 2 and 3.", max_tokens=50, system="Be brief.")
        req = op.calls[0]
        self.assertEqual(req.full_url, "https://api.groq.com/openai/v1/chat/completions")
        self.assertEqual(req.get_header("Authorization"), "Bearer gsk_test")
        self.assertEqual(req.get_header("Content-type"), "application/json")
        b = json.loads(req.data)
        self.assertEqual(b["messages"], [{"role": "system", "content": "Be brief."}, {"role": "user", "content": "Add 2 and 3."}])
        self.assertEqual((b["model"], b["max_tokens"], b["temperature"]), ("openai/gpt-oss-20b", 50, 0.2))
        self.assertNotIn("response_format", b)
        self.assertEqual((r["text"], r["by"], r["tokens_in"], r["tokens_out"], r["cost"]), ("hi", "G", 11, 3, "free_cloud"))
        self.assertEqual(r["result"], "result.v1")
        self.assertEqual(self.groq(op).left(), 80)      # the provider's own count wins

    def test_json_schema_passthrough(self):
        op = Opener((reply('{"a": 1}'),))
        schema = {"type": "object", "properties": {"a": {"type": "integer"}}}
        self.groq(op).complete("x", json_schema=schema)
        rf = json.loads(op.calls[0].data)["response_format"]
        self.assertEqual(rf["type"], "json_schema")
        self.assertEqual(rf["json_schema"]["schema"], schema)
        no = self.groq(op, caps={"json_schema": False})
        no.complete("x", json_schema=schema)
        self.assertNotIn("response_format", json.loads(op.calls[1].data))

    def test_phone_no_key_strips_think(self):
        op = Opener(FakeResp(reply("<think>hmm</think> 7")))
        p = ad.OpenAICompat("P1", "http://127.0.0.1:18091/v1", "local", family="qwen", opener=op, phone=True, guard=no_guard)
        self.assertEqual(p.complete("x")["text"], "7")
        self.assertIsNone(op.calls[0].get_header("Authorization"))

    def test_phone_lean_switch(self):
        """Speed research Part 2 items 1 and 8: GEEG_SPLIT_PHONE_LEAN=1 sends thinking off and cache_prompt."""
        op = Opener(*[FakeResp(reply("7")) for _ in range(5)])
        p = ad.OpenAICompat("P1", "http://127.0.0.1:18091/v1", "local", family="qwen", opener=op, phone=True, guard=no_guard)
        with mock.patch.dict(os.environ, {"GEEG_SPLIT_PHONE_LEAN": ""}):
            p.complete("x")
        self.assertNotIn("chat_template_kwargs", json.loads(op.calls[0].data))
        with mock.patch.dict(os.environ, {"GEEG_SPLIT_PHONE_LEAN": "1"}):
            p.complete("x")
        b = json.loads(op.calls[1].data)
        self.assertEqual(b["chat_template_kwargs"], {"enable_thinking": False})
        self.assertTrue(b["cache_prompt"])
        schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}}
        with mock.patch.dict(os.environ, {"GEEG_SPLIT_PHONE_LEAN": "1"}):
            p.complete("x", json_schema=schema)
        self.assertEqual(json.loads(op.calls[2].data)["response_format"]["json_schema"]["schema"], schema)

    def test_daily_cap(self):
        op = Opener((reply(),))
        g = self.groq(op, daily_cap=2)
        g.complete("a")
        g.complete("b")
        with self.assertRaises(ad.Exhausted):
            g.complete("c")
        self.assertEqual(len(op.calls), 2)
        self.assertEqual(json.loads((self.dir / "groq-usage.json").read_text())["models"]["api.groq.com:openai/gpt-oss-20b"]["n"], 2)
        with self.assertRaises(ad.Exhausted):     # a second adapter on the same model shares the count
            self.groq(op, daily_cap=2).complete("d")

    def test_daily_cap_holds_under_threads(self):
        import threading
        op = Opener((reply(),))
        g = self.groq(op, daily_cap=3)
        real_key = g.key
        g.key = lambda: (time.sleep(0.05), real_key())[1]      # widen the gap between the cap check and the send
        errs = []

        def go():
            try:
                g.complete("a")
            except ad.Exhausted as e:
                errs.append(e)
        ts = [threading.Thread(target=go) for _ in range(8)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual((len(op.calls), len(errs)), (3, 5))

    def test_junk_replies_never_crash(self):
        for junk in ([], None, "text", {"choices": []}, {"choices": [{"message": None}]}):
            with self.assertRaises(ad.AdapterError):
                self.groq(Opener((junk,))).complete("a")
        odd = {"choices": [{"message": {"content": "ok"}}], "usage": {"prompt_tokens": "lots", "completion_tokens": None}}
        r = self.groq(Opener((odd,))).complete("a")
        self.assertEqual((r["text"], r["tokens_in"], r["tokens_out"]), ("ok", 0, 0))
        r = self.groq(Opener(({"choices": [{"message": {"content": "ok"}}], "usage": "n/a"},))).complete("a")
        self.assertEqual(r["text"], "ok")

    def test_429_pauses(self):
        op = Opener(http429("120"), FakeResp(reply()))
        g = self.groq(op)
        with self.assertRaises(ad.Exhausted) as cm:
            g.complete("a")
        self.assertGreater(cm.exception.until, time.time() + 100)
        with self.assertRaises(ad.Exhausted):
            g.complete("b")
        self.assertEqual(len(op.calls), 1)            # paused: not sent again

    def test_missing_key(self):
        (self.dir / "keys.json").write_text("{}")
        with self.assertRaises(ad.AdapterError):
            self.groq(Opener(FakeResp(reply()))).complete("a")

    def test_relay_providers_key(self):
        (self.dir / "keys.json").write_text(json.dumps({"providers": [{"id": "c1", "label": "Groq", "key": "k2"}]}))
        self.assertEqual(ad.read_key(None, "groq"), "k2")


class PrivacyTest(Base):
    def test_email_refused_before_send(self):
        op = Opener(FakeResp(reply()))
        g = ad.OpenAICompat("G", "https://x/v1", "m", leaves_home=True, cost="free_cloud", opener=op)
        with self.assertRaises(ad.Refused):
            g.complete("Write to bob@example.com about the meeting")
        self.assertEqual(op.calls, [])

    def test_fallback_guard(self):
        with self.assertRaises(ad.Refused):
            ad.fallback_guard({"prompt": "call +1 555 123 4567"})
        self.assertEqual(ad.fallback_guard({"prompt": "add 2 and 3"}), {"prompt": "add 2 and 3"})

    def test_phone_guarded_local_code_not(self):
        p = ad.OpenAICompat("P1", "http://127.0.0.1:18091/v1", "local", phone=True, opener=Opener(FakeResp(reply())))
        with self.assertRaises(ad.Refused):
            p.complete("mail a@b.co")
        self.assertFalse(ad.Code(run=lambda op, a: "x").guarded)

    def test_chain_does_not_retry_refused(self):
        a = ad.Fake("a", ["x"], leaves_home=True)
        b = ad.Fake("b", ["y"], leaves_home=True)
        with self.assertRaises(ad.Refused):
            ad.Chain("C", [a, b]).complete("me@home.org")
        self.assertEqual((a.calls, b.calls), ([], []))


class Proc:
    def __init__(self, out="", err="", rc=0):
        self.stdout, self.stderr, self.returncode = out, err, rc


class Runner:
    def __init__(self, *outs, auth="claude.ai"):
        self.outs, self.calls, self.auth = list(outs), [], auth

    def __call__(self, argv, **kw):
        self.calls.append((argv, kw))
        if argv[1:3] == ["auth", "status"]:
            return Proc(json.dumps({"loggedIn": True, "authMethod": self.auth}))
        kw["sysfile_text"] = Path(argv[-1]).read_text(encoding="utf-8") if "--system-prompt-file" in argv else ""
        self.calls[-1] = (argv, kw)
        return self.outs.pop(0) if len(self.outs) > 1 else self.outs[0]


def claude_ok(text="Paris", usage=None):
    return Proc(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": text,
                            "usage": usage or {"input_tokens": 20, "cache_read_input_tokens": 5, "output_tokens": 4}}))


class ClaudeCliTest(Base):
    def test_argv_env_usage(self):
        run = Runner(claude_ok())
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-secret", "ANTHROPIC_BASE_URL": "http://x"}):
            c = ad.ClaudeCli("H", runner=run, exe="claude", guard=no_guard)
            r = c.complete("Capital of France?", system="Short.", max_tokens=40)
        self.assertEqual(run.calls[0][0][1:3], ["auth", "status"])
        argv, kw = run.calls[1]
        self.assertEqual(argv[:4], ["claude", "-p", "--model", "haiku"])
        for flag in ("--strict-mcp-config", "--no-session-persistence", "--disable-slash-commands"):
            self.assertIn(flag, argv)
        self.assertEqual(argv[argv.index("--tools") + 1], "")
        self.assertEqual(argv[argv.index("--disallowedTools") + 1], "mcp__*")
        self.assertEqual(argv[argv.index("--output-format") + 1], "json")
        self.assertNotIn("Capital of France?", " ".join(argv))       # the prompt goes on stdin
        self.assertEqual(kw["input"], "Capital of France?")
        self.assertIn("Short.", kw["sysfile_text"])
        self.assertNotIn("ANTHROPIC_API_KEY", kw["env"])
        self.assertNotIn("ANTHROPIC_BASE_URL", kw["env"])
        self.assertEqual(kw["creationflags"], ad.NO_WINDOW)
        self.assertFalse(os.path.exists(kw["cwd"]))                   # the empty temp folder is gone
        self.assertFalse(os.path.exists(argv[-1]))                    # so is the system file
        self.assertEqual((r["text"], r["tokens_in"], r["tokens_out"], r["cost"]), ("Paris", 25, 4, "plan_capped"))
        self.assertTrue(c.leaves_home)

    def test_usage_limit_is_exhausted(self):
        lim = Proc(json.dumps({"type": "result", "is_error": True, "result": "Claude AI usage limit reached|1765900000"}), rc=1)
        with self.assertRaises(ad.Exhausted):
            ad.ClaudeCli("H", runner=Runner(lim), exe="claude", guard=no_guard).complete("x")
        with self.assertRaises(ad.Exhausted):
            ad.ClaudeCli("H", runner=Runner(Proc("", "Error: rate limit exceeded", 1)), exe="claude", guard=no_guard).complete("x")
        with self.assertRaises(ad.AdapterError) as cm:
            ad.ClaudeCli("H", runner=Runner(Proc("", "boom", 1)), exe="claude", guard=no_guard).complete("x")
        self.assertNotIsInstance(cm.exception, ad.Exhausted)

    def test_overloaded_is_not_a_quota(self):
        busy = Proc(json.dumps({"type": "result", "is_error": True, "result": "API Error: 529 Overloaded"}), rc=1)
        with self.assertRaises(ad.AdapterError) as cm:
            ad.ClaudeCli("H", runner=Runner(busy), exe="claude", guard=no_guard).complete("x")
        self.assertNotIsInstance(cm.exception, ad.Exhausted)     # else Haiku would be skipped for the whole day

    def test_junk_usage(self):
        odd = Proc(json.dumps({"type": "result", "is_error": False, "result": "ok",
                               "usage": {"input_tokens": "x", "output_tokens": [1]}}))
        r = ad.ClaudeCli("H", runner=Runner(odd), exe="claude", guard=no_guard).complete("x")
        self.assertEqual((r["text"], r["tokens_in"], r["tokens_out"]), ("ok", 0, 0))
        with self.assertRaises(ad.AdapterError):
            ad.ClaudeCli("H", runner=Runner(Proc("Here you go: {not json", "", 0)), exe="claude", guard=no_guard).complete("x")

    def test_not_plan_sign_in_stops(self):
        run = Runner(claude_ok(), auth="api_key")
        with self.assertRaises(ad.AdapterError):
            ad.ClaudeCli("H", runner=run, exe="claude", guard=no_guard).complete("x")
        self.assertEqual(len(run.calls), 1)

    def test_stand_in_note_and_schema(self):
        run = Runner(claude_ok('{"a": 1}'))
        c = ad.ClaudeCli("H", runner=run, exe="claude", guard=no_guard, simulated=True, size_b=2)
        c.complete("x", json_schema={"type": "object"})
        txt = run.calls[1][1]["sysfile_text"]
        self.assertIn("standing in for a small local 2-billion", txt)
        self.assertIn('{"type": "object"}', txt)
        self.assertTrue(c.simulated)

    def test_refuses_cmd_shim(self):
        with mock.patch.dict(os.environ, {"GEEG_HELM_CMD": r"C:\x\claude.cmd"}):
            self.assertIsNone(ad.find_claude())


class LaptopGateTest(Base):
    def test_simulated_from_l1_off(self):
        op = Opener(FakeResp(reply("ok")))
        with mock.patch.dict(os.environ, {"GEEG_SWARM_TOKEN": "tok"}):
            g = ad.LaptopGate(opener=op)
            self.assertFalse(g.simulated)
            (self.dir / "l1.off").write_text("")
            self.assertTrue(g.simulated)
            r = g.complete("Sort these words: b a")
        self.assertTrue(r["simulated"])
        self.assertEqual(op.calls[0].full_url, "http://127.0.0.1:8770/v1/chat/completions")
        self.assertEqual(op.calls[0].get_header("Authorization"), "Bearer tok")
        with mock.patch.dict(os.environ, {"GEEG_L1_OFF": "0"}):
            self.assertFalse(g.simulated)

    def test_never_8091(self):
        with self.assertRaises(ValueError):
            ad.LaptopGate(url="http://127.0.0.1:8091")

    def test_no_adapter_type_may_call_the_laptop_model_port(self):
        url = f"http://127.0.0.1:{ad.LAPTOP_MODEL_PORT}/v1"
        for t in ("phone_llama", "relay", "openai", "groq"):
            with self.subTest(t=t), self.assertRaises(ValueError):
                ad.build({"id": "X", "type": t, "url": url})


class ResultShapeTest(Base):
    def test_every_adapter_returns_the_same_shape(self):
        keys = set(ad.contract.result("", by="x"))
        with mock.patch.dict(os.environ, {"GEEG_SWARM_TOKEN": "tok"}):
            made = [ad.OpenAICompat("P1", "http://127.0.0.1:18091/v1", "local", opener=Opener(FakeResp(reply("hi"))),
                                    guard=no_guard, phone=True),
                    ad.LaptopGate(opener=Opener(FakeResp(reply("hi"))), guard=no_guard),
                    ad.ClaudeCli("H", runner=Runner(claude_ok("hi")), exe="claude", guard=no_guard),
                    ad.Fake("F", ["hi"]),
                    ad.Chain("C", [ad.Fake("C/a", [ad.Exhausted("out")]), ad.Fake("C/b", ["hi"])],
                             state_path=self.dir / "chain.json")]
            for a in made:
                with self.subTest(a=a.id):
                    r = a.complete("say hi")
                    self.assertEqual(set(r), keys)
                    self.assertEqual((r["result"], r["text"]), ("result.v1", "hi"))
            r = ad.Code(run=lambda op, args: "5").complete(json.dumps({"op": "calc", "args": {}}))
            self.assertEqual(set(r), keys)


class CodeFakeTest(Base):
    def test_code(self):
        c = ad.Code(run=lambda op, args: str(args["a"] + args["b"]) if op == "add" else 1 / 0)
        r = c.complete(json.dumps({"op": "add", "args": {"a": 2, "b": 3}}))
        self.assertEqual((r["text"], r["by"], r["cost"]), ("5", "code", "free_local"))
        with self.assertRaises(ad.AdapterError):
            c.complete(json.dumps({"op": "other"}))
        with self.assertRaises(ad.AdapterError):
            c.complete("not json")

    def test_code_without_codeops(self):
        with mock.patch("importlib.import_module", side_effect=ImportError):
            with self.assertRaises(ad.AdapterError):
                ad.Code().run("x", {})

    def test_fake_records(self):
        f = ad.Fake("F", ["a", "b"])
        self.assertEqual([f.complete(p)["text"] for p in ("1", "2", "3")], ["a", "b", "b"])
        self.assertEqual([c["prompt"] for c in f.calls], ["1", "2", "3"])
        self.assertEqual(ad.Fake("G", lambda p: p.upper()).complete("hi")["text"], "HI")


class ChainTest(Base):
    def test_falls_through_and_stays(self):
        a = ad.Fake("V1/groq", [ad.Exhausted("cap"), "never"], family="gpt-oss", simulated=True)
        b = ad.Fake("V1/haiku", ["h1", "h2"], family="claude")
        ch = ad.Chain("V1", [a, b], state_path=self.dir / "state.json", size_b=2)
        self.assertEqual(ch.family_now, "gpt-oss")
        r = ch.complete("q1")
        self.assertEqual((r["text"], r["by"], r["simulated"]), ("h1", "V1/haiku", True))
        r2 = ch.complete("q2")
        self.assertEqual(r2["by"], "V1/haiku")
        self.assertEqual(len(a.calls), 1)                 # stayed on Haiku
        self.assertEqual(ch.family_now, "claude")
        # the state file remembers it: a fresh chain on the same file skips the exhausted member too
        a2 = ad.Fake("V1/groq", ["fresh"])
        self.assertEqual(ad.Chain("V1", [a2, b], state_path=self.dir / "state.json").complete("q3")["by"], "V1/haiku")
        self.assertEqual(a2.calls, [])
        self.assertEqual(ch.health()["exhausted"], ["V1/groq"])

    def test_other_error_only_skips_once(self):
        a = ad.Fake("a", [ad.AdapterError("down"), "back"])
        b = ad.Fake("b", ["b"])
        ch = ad.Chain("C", [a, b])
        self.assertEqual(ch.complete("1")["by"], "b")
        self.assertEqual(ch.complete("2")["by"], "a")

    def test_all_exhausted(self):
        ch = ad.Chain("C", [ad.Fake("a", [ad.Exhausted("x")]), ad.Fake("b", [ad.Exhausted("y")])])
        with self.assertRaises(ad.Exhausted):
            ch.complete("q")

    def test_groq_then_haiku_end_to_end(self):
        op = Opener(http429("86400"))
        run = Runner(claude_ok("from haiku"))
        g = self.groq(op)
        h = ad.ClaudeCli("V1/haiku", runner=run, exe="claude", guard=no_guard)
        r = ad.Chain("V1", [g, h], simulated=True).complete("q")
        self.assertEqual((r["by"], r["text"], r["simulated"], r["cost"]), ("V1/haiku", "from haiku", True, "plan_capped"))


class LoadTest(Base):
    def test_live(self):
        d = ad.load(profile="live")
        self.assertEqual([f"P{i}" for i in range(1, 9)], [k for k in d if k.startswith("P")])
        self.assertEqual(d["P1"].url, "http://127.0.0.1:18091/v1")
        self.assertEqual(d["P8"].url, "http://127.0.0.1:18098/v1")
        self.assertEqual((d["P7"].size_b, d["P3"].size_b, d["P1"].family, d["P1"].cost), (4, 2, "qwen", "free_local"))
        self.assertTrue(d["P1"].guarded)
        self.assertIsInstance(d["L1"], ad.LaptopGate)
        self.assertEqual((d["L1"].size_b, d["L1"].roles), (9, {"step", "plan", "merge", "check"}))
        self.assertIsInstance(d["helm"], ad.ClaudeCli)
        self.assertEqual((d["helm"].model, d["helm"].roles), ("opus", {"plan"}))
        self.assertIsInstance(d["code"], ad.Code)
        self.assertFalse(any(a.simulated for a in d.values()))

    def test_groq_haiku(self):
        d = ad.load(profile="groq_haiku")
        self.assertEqual(set(d), {"V1", "V2", "V3", "L1", "X1", "helm", "code"})
        for k in ("V1", "V2", "V3", "L1", "X1", "helm"):
            ch = d[k]
            self.assertIsInstance(ch, ad.Chain)
            self.assertTrue(ch.simulated)
            self.assertTrue(all(m.simulated for m in ch.members))
            g, h = ch.members
            self.assertEqual((g.url, g.key_name, g.daily_cap), ("https://api.groq.com/openai/v1", "groq", 95))
            self.assertEqual(Path(g.usage.path), self.dir / "split" / "groq-usage.json")
            self.assertIsInstance(h, ad.ClaudeCli)
            self.assertEqual(h.model, "haiku")
        self.assertEqual(d["V1"].members[0].model, "openai/gpt-oss-20b")
        self.assertEqual((d["V1"].size_b, d["L1"].size_b), (2, 9))
        self.assertEqual(d["L1"].members[0].model, "openai/gpt-oss-120b")
        self.assertEqual((d["X1"].members[0].model, d["X1"].family), ("qwen/qwen3.8-27b", "qwen"))
        self.assertFalse(d["X1"].members[0].caps()["json_schema"])     # Groq's structured outputs are gpt-oss only
        self.assertTrue(d["V1"].members[0].caps()["json_schema"])
        self.assertNotEqual(d["X1"].family, d["V1"].family)
        self.assertEqual((d["helm"].roles, d["helm"].stand_in_for), ({"plan"}, "opus"))
        self.assertEqual(d["helm"].members[0].model, "openai/gpt-oss-120b")

    def test_groq_haiku_runs_offline(self):
        op = Opener((reply("4"),))
        d = ad.load(profile="groq_haiku", opener=op, runner=Runner(claude_ok()))
        r = d["V2"].complete("What is 2 + 2?")
        self.assertEqual((r["by"], r["text"], r["simulated"]), ("V2/groq", "4", True))
        sent = json.loads(op.calls[0].data)
        self.assertIn("standing in for a small local 2-billion", sent["messages"][0]["content"])
        self.assertEqual(sent["reasoning_effort"], "low")


class ClaudeApiTest(Base):
    def api(self, responder=None, **kw):
        from split.fakeclaude import FakeClaudeApi
        return FakeClaudeApi(responder, **kw)

    def test_complete_shape_and_cost(self):
        api = self.api(lambda req: "four")
        a = ad.ClaudeApi("V1", "claude-haiku-5-5", effort="low", api=api, dev_ok=True, guard=no_guard, size_b=2,
                         simulated=True)
        r = a.complete("What is 2 + 2?", max_tokens=50, json_schema={"type": "object"})
        self.assertEqual(set(r), set(ad.contract.result("", by="x")) | {"cost_usd"})
        self.assertEqual((r["text"], r["by"], r["cost"], r["model"], r["finish"], r["simulated"]),
                         ("four", "V1", "paid_dev", "claude-haiku-5-5", "stop", True))
        self.assertGreater(r["tokens_in"], 0)
        self.assertEqual(r["cost_usd"], round(api.spent("split-loop"), 6))
        sent = api.calls[0]
        self.assertEqual((sent["model"], sent["effort"], sent["tag"], sent["max_tokens"]),
                         ("claude-haiku-5-5", "low", "split-loop", 50))
        self.assertEqual(sent["json_schema"], {"type": "object"})
        self.assertIn("standing in for a small local 2-billion", sent["system"])
        self.assertTrue(a.leaves_home and a.guarded)
        self.assertEqual(a.family, "claude")

    def test_budget_and_rate_limit_map_to_exhausted(self):
        from split.fakeclaude import BudgetExhausted, RateLimited
        a = ad.ClaudeApi("X", api=self.api(lambda req: BudgetExhausted("cap")), dev_ok=True, guard=no_guard)
        with self.assertRaises(ad.Exhausted) as e:
            a.complete("q")
        self.assertGreater(e.exception.until, time.time() + 60)
        self.assertEqual(e.exception.reason, "credit_out")
        b = ad.ClaudeApi("Y", api=self.api(lambda req: RateLimited("429")), dev_ok=True, guard=no_guard)
        with self.assertRaises(ad.Exhausted) as e2:
            b.complete("q")
        self.assertLess(e2.exception.until, time.time() + 1000)
        self.assertEqual(e2.exception.reason, "rate_limited")
        c = ad.ClaudeApi("Z", api=self.api(lambda req: ValueError("bad")), dev_ok=True, guard=no_guard)
        with self.assertRaises(ad.AdapterError) as e3:
            c.complete("q")
        self.assertNotIsInstance(e3.exception, ad.Exhausted)

    def test_chain_falls_through_on_budget(self):
        from split.fakeclaude import BudgetExhausted
        a = ad.ClaudeApi("V1/api", api=self.api(lambda req: BudgetExhausted("cap")), dev_ok=True, guard=no_guard)
        ch = ad.Chain("V1", [a, ad.Fake("V1/next", ["fallback"])], state_path=self.dir / "chain.json")
        self.assertEqual(ch.complete("q")["by"], "V1/next")
        self.assertEqual(ch.health()["exhausted"], ["V1/api"])

    def test_privacy_guard_before_the_call(self):
        api = self.api()
        a = ad.ClaudeApi("V1", api=api, dev_ok=True)          # the real guard
        with self.assertRaises(ad.Refused):
            a.complete("Mail the list to someone@example.com please")
        self.assertEqual(api.calls, [])

    def test_paid_dev_refused_unless_picked(self):
        api = self.api()
        a = ad.ClaudeApi("V1", api=api, guard=no_guard)
        with self.assertRaises(ad.PaidDevRefused):
            a.complete("q")
        self.assertEqual(api.calls, [])
        with mock.patch.dict(os.environ, {"GEEG_PAID_DEV": "1"}):
            self.assertEqual(a.complete("q")["text"], "ok")
        self.assertIn("paid_dev", ad.COSTS)

    def test_missing_module(self):
        a = ad.ClaudeApi("V1", dev_ok=True, guard=no_guard)
        with mock.patch("importlib.import_module", side_effect=ImportError("no")):
            with self.assertRaises(ad.AdapterError) as e:
                a.complete("q")
        self.assertIn("claudeapi", str(e.exception))

    def test_profiles(self):
        api = self.api()
        for prof in ("claude_haiku_all", "claude_mix"):
            d = ad.load(profile=prof, api=api)
            with self.subTest(prof=prof):
                self.assertEqual(set(d), {"V1", "V2", "V3", "L1", "X1", "helm", "code"})
                for k in ("V1", "V2", "V3", "L1", "X1"):
                    self.assertIsInstance(d[k], ad.ClaudeApi)
                    self.assertTrue(d[k].simulated and d[k].dev_ok)
                    self.assertEqual((d[k].cost, d[k].effort), ("paid_dev", "low"))
                self.assertEqual((d["helm"].model, d["helm"].effort, d["helm"].roles, d["helm"].simulated),
                                 ("claude-opus-5-5", "medium", {"plan"}, False))
                self.assertEqual(d["V1"].model, "claude-haiku-5-5")
                self.assertNotEqual(d["X1"].family, d["V1"].family if prof == "claude_haiku_all" else d["L1"].family)
        self.assertEqual(ad.load(profile="claude_haiku_all")["X1"].model, "claude-sonnet-5-5")
        mix = ad.load(profile="claude_mix")
        self.assertEqual((mix["L1"].model, mix["X1"].model), ("claude-sonnet-5-5", "claude-haiku-5-5"))
        g = ad.load(profile="groq_then_claude", api=api)
        for k, first, last in (("V1", "openai/gpt-oss-20b", "claude-haiku-5-5"),
                               ("L1", "openai/gpt-oss-120b", "claude-haiku-5-5"),
                               ("X1", "qwen/qwen3.8-27b", "claude-haiku-5-5")):
            self.assertEqual((g[k].members[0].model, g[k].members[1].model), (first, last))
            self.assertTrue(g[k].members[1].dev_ok and g[k].members[1].simulated)
        self.assertIsInstance(g["helm"], ad.ClaudeApi)
        live = ad.load(profile="local_live_api_plan")
        self.assertEqual([f"P{i}" for i in range(1, 9)], [k for k in live if k.startswith("P")])
        self.assertIsInstance(live["L1"], ad.LaptopGate)
        self.assertEqual((live["helm"].model, live["helm"].simulated), ("claude-opus-5-5", False))

    def test_api_profile_runs_offline(self):
        api = self.api(lambda req: "4")
        d = ad.load(profile="groq_then_claude", opener=Opener(http429("86400")), api=api)
        r = d["V2"].complete("What is 2 + 2?")
        self.assertEqual((r["by"], r["text"], r["simulated"]), ("V2/haiku-api", "4", True))
        self.assertEqual(api.calls[0]["tag"], "split-loop")

    def test_real_signature_effort_and_refusal(self):
        import inspect
        import claudeapi
        from split import fakeclaude
        for name in ("complete", "batch_submit", "batch_results", "spent", "remaining"):
            real = inspect.signature(getattr(claudeapi, name))
            self.assertEqual(inspect.signature(getattr(fakeclaude, name)), real, name)
            self.assertEqual(inspect.signature(getattr(fakeclaude.FakeClaudeApi(), name)), real, name)
        api = self.api(lambda req: {"stop_reason": "refusal"})
        a = ad.ClaudeApi("V1", "claude-haiku-4-5", effort="low", api=api, dev_ok=True, guard=no_guard)
        r = a.complete("q", json_schema={"type": "object"})
        self.assertEqual((r["text"], r["finish"]), ("", "refusal"))
        self.assertIsNone(api.calls[0]["effort"])         # Haiku 4.5 takes no effort setting
        h = ad.ClaudeApi("V2", api=self.api(budget_usd=10.0), dev_ok=True, guard=no_guard).health()
        self.assertTrue(h["online"])
        self.assertEqual(h["remaining_usd"], {"total": 10.0})
        self.assertFalse(ad.ClaudeApi("V3", api=self.api(budget_usd=0.0), dev_ok=True).health()["online"])

    def test_subject_profiles(self):
        """cfg's rule (N3): free Groq first until it runs out, then Claude. Worker phones V1-V3 and the X1 checker
        are chains (Groq first, Claude after); the laptop model L1 and the helm are the subject itself."""
        from split import models
        api = self.api()
        for m in models.SUBJECTS:
            with self.subTest(model=m):
                d = ad.load(profile=models.subject_profile(m), api=api)
                self.assertEqual(set(d), {"V1", "V2", "V3", "L1", "X1", "helm", "code"})
                for k in ("V1", "V2", "V3"):
                    ch = d[k]
                    self.assertIsInstance(ch, ad.Chain)
                    g, g2, c = ch.members                       # groq_20b, groq_120b, then the subject
                    self.assertEqual((g.url, g.model, g.key_name), ("https://api.groq.com/openai/v1",
                                                                   "openai/gpt-oss-20b", "groq"))
                    self.assertEqual((g2.url, g2.model, g2.key_name), ("https://api.groq.com/openai/v1",
                                                                      "openai/gpt-oss-120b", "groq"))
                    self.assertEqual(Path(g.usage.path), self.dir / "split" / "groq-usage.json")
                    self.assertEqual(Path(g2.usage.path), self.dir / "split" / "groq-usage.json")
                    self.assertTrue(g2.guarded)
                    self.assertIsInstance(c, ad.ClaudeApi)
                    self.assertEqual(c.model, m)
                    self.assertTrue(c.dev_ok and c.simulated and ch.simulated)
                    self.assertTrue(g.guarded and c.guarded)        # both screen before they send
                    self.assertEqual(Path(ch.state.path), self.dir / "split" / "chain-state.json")
                x = d["X1"]
                self.assertIsInstance(x, ad.Chain)
                self.assertEqual(x.members[0].model, "qwen/qwen3.8-27b")
                self.assertIsInstance(x.members[1], ad.ClaudeApi)
                self.assertNotEqual(x.members[1].family, d["L1"].family)   # still another family than the subject
                self.assertNotEqual(x.family, d["V1"].family)
                for k in ("L1", "helm"):
                    self.assertIsInstance(d[k], ad.ClaudeApi)
                    self.assertEqual(d[k].model, m)
                    self.assertTrue(d[k].dev_ok)
                self.assertTrue(d["V1"].simulated and d["L1"].simulated and not d["helm"].simulated)
                self.assertIn("merge", d["L1"].roles)
                self.assertEqual(d["helm"].effort, models.effort_for(m, "medium"))

    def test_subject_profile_uses_groq_then_falls_through_to_the_subject(self):
        from split import models
        m = models.SUBJECTS[0]
        api = self.api(lambda req: "from claude")
        op = Opener((reply("from groq"),))
        d = ad.load(profile=models.subject_profile(m), opener=op, api=api)
        r = d["V1"].complete("What is 2 + 2?")
        self.assertEqual((r["by"], r["text"]), ("V1/groq", "from groq"))
        self.assertEqual(api.calls, [])                      # Groq answered: Claude was not paid
        op2 = Opener(http429("86400"))                       # Groq's day is used up: Exhausted, the chain falls through
        d = ad.load(profile=models.subject_profile(m), opener=op2, api=api)
        r = d["V2"].complete("What is 2 + 2?")
        self.assertEqual(r["text"], "from claude")
        self.assertEqual(api.calls[-1]["model"], m)
        self.assertIn("V2/groq", d["V2"].health()["exhausted"])
        r = d["X1"].complete("Is 4 right?")                 # the checker too: Groq qwen, then its Claude checker
        self.assertEqual(r["text"], "from claude")
        self.assertNotEqual(api.calls[-1]["model"], m)

    def test_subject_profile_never_sends_personal_text_to_groq(self):
        from split import models
        api = self.api(lambda req: "x")
        for m in models.SUBJECTS[:2]:
            op = Opener((reply("x"),))
            d = ad.load(profile=models.subject_profile(m), opener=op, api=api)   # the real privacy gate
            for k in ("V1", "V3", "X1"):
                with self.assertRaises(ad.Refused):
                    d[k].complete("Email the summary to bob@example.com")
            self.assertEqual((op.calls, api.calls), ([], []))   # neither Groq nor Claude got it

    def test_live_profile_keeps_paid_dev_refused(self):
        e = {"id": "C9", "type": "claude_api", "model": "claude-haiku-5-5"}
        a = ad.build(e, api=self.api())
        self.assertFalse(a.allowed())
        self.assertTrue(ad.build(e, api=self.api(), dev_ok=True).allowed())


if __name__ == "__main__":
    unittest.main()
