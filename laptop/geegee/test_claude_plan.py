"""Tests for claude_plan.py. No Claude Code is started and nothing leaves this process:
`python -m unittest test_claude_plan` in this folder."""
from __future__ import annotations

import io
import json
import os
import secrets
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

import claude_plan as cp

TOKEN = "t" * 43


class Stdin:
    def __init__(self):
        self.text, self.closed = "", False

    def write(self, s):
        self.text += s

    def close(self):
        self.closed = True


class Proc:
    def __init__(self, lines=(), stderr="", code=0):
        self.stdin = Stdin()
        self.stdout = io.StringIO("".join(line + "\n" for line in lines))
        self.stderr = io.StringIO(stderr)
        self.returncode = code
        self.killed = False

    def wait(self, timeout=None):
        return self.returncode

    def kill(self):
        self.killed = True


def delta(text):
    return json.dumps({"type": "stream_event", "event": {"delta": {"type": "text_delta", "text": text}}})


def result(text="", error=False, model="claude-sonnet-5-5", tokens=(100, 20)):
    return json.dumps({"type": "result", "is_error": error, "result": text, "model": model,
                       "usage": {"input_tokens": tokens[0], "output_tokens": tokens[1]}})


def limits(used, status="allowed", resets=None):
    return json.dumps({"type": "rate_limit_event", "rate_limit_info": {
        "status": status, "resetsAt": resets, "unifiedWindows": {"five_hour": {"utilization": used / 2}, "seven_day": {"utilization": used}}}})


class Runs:
    """Stands in for subprocess.Popen: answers `auth status`, then hands out the prepared runs in order."""

    def __init__(self, *runs, method="claude.ai", logged_in=True):
        self.runs, self.calls, self.method, self.logged_in = list(runs), [], method, logged_in

    def __call__(self, argv, **kw):
        self.calls.append((argv, kw))
        if argv[1:3] == ["auth", "status"]:
            return Proc([json.dumps({"loggedIn": self.logged_in, "authMethod": self.method})])
        return self.runs.pop(0)

    @property
    def asks(self):
        return [c for c in self.calls if c[0][1:3] != ["auth", "status"]]


def plan(runs, conf=None, now=time.time):
    return cp.Plan(lambda: conf or {}, popen=runs, which=lambda name: r"C:\fake\claude.exe", now=now)


MSGS = [{"role": "system", "content": "Be brief."}, {"role": "user", "content": "What is two plus two?"}]


class RenderTest(unittest.TestCase):
    def test_one_question_goes_as_it_is(self):
        self.assertEqual(cp.render(MSGS), ("Be brief.", "What is two plus two?"))

    def test_earlier_turns_become_a_transcript(self):
        system, prompt = cp.render([{"role": "user", "content": "Hi"}, {"role": "assistant", "content": "Hello"},
                                    {"role": "user", "content": [{"type": "text", "text": "And now?"}]}])
        self.assertEqual(system, "")
        self.assertIn("User: Hi", prompt)
        self.assertIn("You: Hello", prompt)
        self.assertTrue(prompt.endswith("And now?"))

    def test_nothing_to_ask(self):
        self.assertEqual(cp.render([{"role": "system", "content": "x"}]), ("x", ""))


class EnvTest(unittest.TestCase):
    def test_no_key_and_nothing_of_another_session_reaches_the_child(self):
        env = cp.child_env({"PATH": "p", "ANTHROPIC_API_KEY": "k", "ANTHROPIC_BASE_URL": "u", "CLAUDE_CODE_USE_BEDROCK": "1",
                            "CLAUDECODE": "1", "claude_code_oauth_token": "o", "USERPROFILE": "h"})
        self.assertEqual(env, {"PATH": "p", "USERPROFILE": "h"})

    def test_this_file_reads_no_api_key(self):
        text = Path(cp.__file__).read_text(encoding="utf-8")
        for word in ("key.dat", "paid_keys", "keys.json", 'environ["ANTHROPIC', "environ.get(\"ANTHROPIC"):
            self.assertNotIn(word, text)


class AskTest(unittest.TestCase):
    def test_an_answer_with_the_plan_only_flags(self):
        runs = Runs(Proc([delta("Fo"), delta("ur."), limits(0.2), result("Four.")]))
        p = plan(runs)
        r = p.ask(MSGS, "claude-sonnet-5-5", "low")
        self.assertEqual(r["text"], "Four.")
        self.assertEqual(r["model"], "claude-sonnet-5-5")
        self.assertEqual(r["plan_used"], 0.2)
        self.assertEqual(r["usage"], {"input": 100, "output": 20})
        argv, kw = runs.asks[0]
        self.assertEqual(argv[:4], [r"C:\fake\claude.exe", "-p", "--model", "claude-sonnet-5-5"])
        self.assertEqual(argv[argv.index("--tools") + 1], "")
        self.assertEqual(argv[argv.index("--max-turns") + 1], "1")
        self.assertEqual(argv[argv.index("--effort") + 1], "low")
        for flag in ("--strict-mcp-config", "--disable-slash-commands", "--no-session-persistence"):
            self.assertIn(flag, argv)
        # neither the question nor the system text is on the command line
        self.assertNotIn("two plus two", " ".join(argv))
        self.assertNotIn("Be brief.", " ".join(argv))
        self.assertFalse(os.path.exists(argv[argv.index("--system-prompt-file") + 1]))      # removed afterwards
        self.assertFalse(any(k.upper().startswith(("ANTHROPIC_", "CLAUDE")) for k in kw["env"]))
        self.assertEqual(p.used["turns"], 1)

    def test_a_question_without_instructions_still_brings_a_short_system_text(self):
        # Otherwise Claude Code answers under its own long coding-assistant instructions.
        seen = {}

        class Keep(Runs):
            def __call__(self, argv, **kw):
                if "--system-prompt-file" in argv:
                    seen["text"] = Path(argv[argv.index("--system-prompt-file") + 1]).read_text(encoding="utf-8")
                return super().__call__(argv, **kw)
        plan(Keep(Proc([result("ok")]))).ask([{"role": "user", "content": "Reply with the single word: ok"}], "claude-haiku-5-5", "low")
        self.assertEqual(seen["text"], cp.PLAIN_SYSTEM)

    def test_the_question_goes_in_on_standard_input(self):
        proc = Proc([result("ok")])
        plan(Runs(proc)).ask(MSGS, "claude-haiku-5-5")
        self.assertEqual(proc.stdin.text, "What is two plus two?")
        self.assertTrue(proc.stdin.closed)

    def test_a_sign_in_that_is_not_the_plan_stops_it_before_anything_is_asked(self):
        runs = Runs(Proc([result("never")]), method="api_key")
        p = plan(runs)
        with self.assertRaises(cp.PlanError) as e:
            p.ask(MSGS, "claude-sonnet-5-5")
        self.assertEqual(e.exception.status, 503)
        self.assertIn("not signed in with your plan", str(e.exception))
        self.assertEqual(runs.asks, [])
        self.assertFalse(p.status()["ready"])

    def test_signed_out_is_looked_at_again_after_a_minute(self):
        clock = [1000.0]
        runs = Runs(Proc([result("yes")]), logged_in=False)
        p = plan(runs, now=lambda: clock[0])
        with self.assertRaises(cp.PlanError):
            p.ask(MSGS, "claude-sonnet-5-5")
        runs.logged_in = True
        clock[0] += 10
        with self.assertRaises(cp.PlanError):      # not looked at again yet
            p.ask(MSGS, "claude-sonnet-5-5")
        clock[0] += cp.AUTH_RETRY_S
        self.assertEqual(p.ask(MSGS, "claude-sonnet-5-5")["text"], "yes")

    def test_at_its_share_the_answer_stands_and_the_next_ones_wait(self):
        clock = [5000.0]
        runs = Runs(Proc([limits(0.86), result("Last one.")]), Proc([result("never")]))
        p = plan(runs, now=lambda: clock[0])
        self.assertEqual(p.ask(MSGS, "claude-sonnet-5-5")["text"], "Last one.")
        with self.assertRaises(cp.PlanError) as e:
            p.ask(MSGS, "claude-sonnet-5-5")
        self.assertEqual(e.exception.status, 429)
        self.assertEqual(e.exception.retry_s, cp.HANDOVER_REST_S)
        self.assertIn("86%", str(e.exception))
        self.assertEqual(len(runs.asks), 1)
        clock[0] += cp.HANDOVER_REST_S + 1      # looked at again after the rest
        self.assertEqual(p.resting_s(), 0)

    def test_another_models_limit_does_not_count(self):
        # What the plan really sent on Dec 18 with a Sonnet answer: the week at 58%, and Fable's own limit at 85% under "others".
        sonnet = json.dumps({"type": "rate_limit_event", "rate_limit_info": {
            "status": "allowed", "resetsAt": 1798210800, "rateLimitType": "seven_day",
            "unifiedWindows": {"seven_day": {"utilization": 0.58, "resetsAt": 1798210800, "status": "allowed"}},
            "usageScopes": {"others": {"264d05e766ec": {"utilization": 0.85, "resets_at": 1798210800, "at_limit": False}}}}})
        runs = Runs(Proc([sonnet, result("one")]), Proc([sonnet, result("two")]))
        p = plan(runs)
        self.assertEqual(p.ask(MSGS, "claude-sonnet-5-5")["plan_used"], 0.58)
        self.assertEqual(p.ask(MSGS, "claude-sonnet-5-5")["text"], "two")
        self.assertEqual(p.resting_s("claude-sonnet-5-5"), 0)
        self.assertIn("58%", p.status()["line"])

    def test_a_models_own_limit_rests_that_model_only(self):
        # And with a Fable answer: the same week, and the limit it counts against at 85% with a warning.
        fable = json.dumps({"type": "rate_limit_event", "rate_limit_info": {
            "status": "allowed_warning", "resetsAt": 1798210800, "rateLimitType": "seven_day_overage_included", "utilization": 0.85,
            "unifiedWindows": {"seven_day": {"utilization": 0.58, "status": "allowed"},
                               "seven_day_overage_included": {"utilization": 0.85, "status": "allowed_warning"}},
            "usageScopes": {"claimed": {"usage_scope": "264d05e766ec", "utilization": 0.85, "at_limit": False}, "others": {}}}})
        runs = Runs(Proc([fable, result("ok", model="claude-fable-5-2")]), Proc([result("still here")]))
        p = plan(runs)
        self.assertEqual(p.ask(MSGS, "claude-fable-5-2")["text"], "ok")
        with self.assertRaises(cp.PlanError) as e:
            p.ask(MSGS, "claude-fable-5-2")
        self.assertEqual(e.exception.status, 429)
        self.assertIn("Fable 5.2's own limit on your plan is at 85%", str(e.exception))
        self.assertEqual(p.ask(MSGS, "claude-sonnet-5-5")["text"], "still here")
        st = p.status()
        self.assertTrue(st["ready"])
        self.assertIn("claude-fable-5-2", st["models_resting"])
        self.assertIn("58%", st["line"])
        self.assertIn("Fable 5.2", st["line"])

    def test_the_share_can_be_set(self):
        runs = Runs(Proc([limits(0.6), result("a")]))
        p = plan(runs, conf={"handover_at": 0.5})
        p.ask(MSGS, "claude-sonnet-5-5")
        self.assertGreater(p.resting_s(), 0)

    def test_the_plans_own_limit_rests_it(self):
        runs = Runs(Proc([result("You've hit your limit until 3pm", error=True)]))
        p = plan(runs)
        with self.assertRaises(cp.PlanError) as e:
            p.ask(MSGS, "claude-opus-5-5")
        self.assertEqual(e.exception.status, 429)
        self.assertGreater(p.resting_s("claude-opus-5-5"), 0)
        self.assertEqual(p.resting_s("claude-sonnet-5-5"), 0)      # the other models are still asked

    def test_another_failure_is_that_questions_alone(self):
        runs = Runs(Proc([], stderr="model not available", code=1), Proc([result("fine")]))
        p = plan(runs)
        with self.assertRaises(cp.PlanError) as e:
            p.ask(MSGS, "claude-fable-5-2")
        self.assertEqual(e.exception.status, 502)
        self.assertEqual(p.resting_s(), 0)
        self.assertEqual(p.ask(MSGS, "claude-sonnet-5-5")["text"], "fine")

    def test_only_its_own_models(self):
        runs = Runs()
        with self.assertRaises(cp.PlanError) as e:
            plan(runs).ask(MSGS, "gpt-9; rm -rf")
        self.assertEqual(e.exception.status, 404)
        self.assertEqual(runs.calls, [])

    def test_not_installed(self):
        p = cp.Plan(lambda: {}, popen=Runs(), which=lambda name: None)
        with self.assertRaises(cp.PlanError) as e:
            p.ask(MSGS, "claude-sonnet-5-5")
        self.assertEqual(e.exception.status, 503)
        self.assertIn("not installed", p.status()["line"])

    def test_a_cmd_shim_is_never_run(self):
        p = cp.Plan(lambda: {}, popen=Runs(), which=lambda name: r"C:\x\claude.cmd")
        self.assertIsNone(p.exe())


class ConfTest(unittest.TestCase):
    def test_the_token_is_made_once_and_kept(self):
        with tempfile.TemporaryDirectory() as d:
            first = cp.load_conf(Path(d))
            self.assertGreaterEqual(len(first["token"]), 32)
            self.assertEqual(cp.load_conf(Path(d))["token"], first["token"])
            self.assertEqual(first["port"], cp.PORT)


class WebTest(unittest.TestCase):
    def setUp(self):
        self.runs = Runs(Proc([delta("Four."), limits(0.3), result("Four.")]))
        self.plan = plan(self.runs)
        self.server = cp.Server(("127.0.0.1", 0), cp.make_handler(TOKEN, self.plan))
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def call(self, method, path, body=None, token=TOKEN, at=None, nonce=None, sign=True):
        data = b"" if body is None else json.dumps(body).encode()
        at = str(int(time.time())) if at is None else at
        nonce = nonce or secrets.token_urlsafe(18)
        headers = {"Content-Type": "application/json"}
        if sign:
            headers.update({"X-Geegee-Time": at, "X-Geegee-Nonce": nonce,
                            "X-Geegee-Sign": cp.request_sign(token, method, path.split("?")[0], at, nonce, data)})
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data if method == "POST" else None, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                raw, status, got = r.read(), r.status, r.headers
        except urllib.error.HTTPError as e:
            with e:
                raw, status, got = e.read(), e.code, e.headers
        return status, json.loads(raw), got, raw, nonce

    def test_hello_proves_the_token_without_sending_it(self):
        n = secrets.token_urlsafe(18)
        status, body, _, raw, _ = self.call("GET", "/v1/hello?n=" + n, sign=False)
        self.assertEqual(status, 200)
        self.assertEqual(body["proof"], cp.hello_proof(TOKEN, n, body["time"]))
        self.assertNotIn(TOKEN.encode(), raw)
        self.assertEqual(self.call("GET", "/v1/hello?n=short", sign=False)[0], 400)

    def test_a_signed_question_is_answered_and_the_answer_is_signed(self):
        status, body, headers, raw, nonce = self.call("POST", "/v1/chat/completions", {"model": "claude-sonnet-5-5", "messages": MSGS})
        self.assertEqual(status, 200)
        self.assertEqual(body["choices"][0]["message"]["content"], "Four.")
        self.assertEqual(body["choices"][0]["finish_reason"], "stop")
        self.assertEqual(body["model"], "claude-sonnet-5-5")
        self.assertEqual(body["geegee"]["plan_used"], 0.3)
        self.assertEqual(headers["X-Geegee-Sign"], cp.reply_sign(TOKEN, nonce, 200, raw))

    def test_unsigned_wrongly_signed_stale_and_repeated_requests_are_refused(self):
        ask = {"model": "claude-sonnet-5-5", "messages": MSGS}
        self.assertEqual(self.call("POST", "/v1/chat/completions", ask, sign=False)[0], 401)
        self.assertEqual(self.call("POST", "/v1/chat/completions", ask, token="x" * 43)[0], 401)
        self.assertEqual(self.call("POST", "/v1/chat/completions", ask, at=str(int(time.time()) - cp.SKEW_S - 60))[0], 401)
        self.assertEqual(self.call("GET", "/v1/status", sign=False)[0], 401)
        self.assertEqual(self.runs.asks, [])
        nonce = secrets.token_urlsafe(18)
        self.assertEqual(self.call("GET", "/v1/status", nonce=nonce)[0], 200)
        self.assertEqual(self.call("GET", "/v1/status", nonce=nonce)[0], 401)

    def test_models_and_status(self):
        status, body, _, _, _ = self.call("GET", "/v1/models")
        self.assertEqual(status, 200)
        self.assertEqual([m["id"] for m in body["data"]], list(cp.MODELS))
        status, body, _, _, _ = self.call("GET", "/v1/status")
        self.assertTrue(body["installed"])
        self.assertIn("line", body)
        # Where the laptop is today, so a phone with an older address can follow it: none, or address:port.
        self.assertIsInstance(body["addresses"], list)
        for a in body["addresses"]:
            self.assertRegex(a, "^[0-9.]+:%d$" % self.port)

    def test_a_refusal_says_why_and_when_to_come_back(self):
        self.plan.rest(cp.EVERY, 900, "Your Claude plan's usage is at 90% this week, so Geegee leaves the rest to your builds for now.")
        status, body, headers, _, _ = self.call("POST", "/v1/chat/completions", {"model": "claude-sonnet-5-5", "messages": MSGS})
        self.assertEqual(status, 429)
        self.assertIn("90%", body["error"]["message"])
        self.assertTrue(890 <= int(headers["Retry-After"]) <= 900)
        self.assertEqual(self.runs.asks, [])

    def test_bad_requests(self):
        self.assertEqual(self.call("POST", "/v1/chat/completions", {"model": "claude-sonnet-5-5"})[0], 400)
        self.assertEqual(self.call("POST", "/v1/other", {})[0], 404)
        self.assertEqual(self.call("POST", "/v1/chat/completions", {"model": "gpt", "messages": MSGS})[0], 404)


class LinkTest(unittest.TestCase):
    def test_the_cable_link_is_set_only_when_missing(self):
        class R:
            def __init__(self, out="", code=0):
                self.stdout, self.returncode = out, code
        calls = []

        def run(argv, **kw):
            calls.append(argv[1:])
            if argv[1] == "devices":
                return R("List of devices attached\nde55e241\tdevice\n")
            if argv[3:5] == ["reverse", "--list"]:
                return R("UsbFfs tcp:8770 tcp:8770\n")
            return R()
        self.assertEqual(cp.ensure_phone_link("de55e241", 8780, run), "linked")
        self.assertEqual(calls[-1], ["-s", "de55e241", "reverse", "tcp:8780", "tcp:8780"])
        self.assertEqual(cp.ensure_phone_link("absent000", 8780, run), "absent")


if __name__ == "__main__":
    unittest.main()
