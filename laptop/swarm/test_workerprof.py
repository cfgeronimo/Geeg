"""Design step 9: worker profile and coding pipeline, phone side (docs/SWARM_WORKER_DESIGN.md). Fake model
server that streams scripted replies; no phone, no network."""
from __future__ import annotations

import importlib
import json
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "worker-agent"))
import agent  # noqa: E402
import workerprof as wp  # noqa: E402

GOOD = "```python\ndef inc(x):\n    return x + 1\n\nassert inc(1) == 2\nassert inc(2) == 3\n```"
WRONG = "```python\ndef inc(x):\n    return x\n\nassert inc(1) == 2\nassert inc(2) == 3\n```"
NAMEERR = "```python\ndef inc(x):\n    return y + 1\n\nassert inc(1) == 2\n```"


class Script(BaseHTTPRequestHandler):
    """Each POST takes the next scripted reply: {"content": str} or {"pieces": [...]} or {"think": [...]}. Streams
    when asked to, one piece per SSE event."""
    replies: list = []
    seen: list = []

    def do_GET(self):  # noqa: N802  /props
        out = json.dumps({"default_generation_settings": {"n_ctx": Script.n_ctx}}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        Script.seen.append(body)
        r = Script.replies.pop(0) if Script.replies else {"content": GOOD}
        pieces = r.get("pieces") or ([r["content"]] if "content" in r else [])
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        try:
            for t in r.get("think") or []:
                self.wfile.write(b"data: " + json.dumps({"choices": [{"delta": {"reasoning_content": t}}]}).encode() + b"\n\n")
            for p in pieces:
                self.wfile.write(b"data: " + json.dumps({"choices": [{"delta": {"content": p}}]}).encode() + b"\n\n")
            tim = {"prompt_n": 100, "predicted_n": 50, "predicted_ms": 1000, "prompt_ms": 500,
                   "prompt_per_second": 25.0, "predicted_per_second": 7.0}
            self.wfile.write(b"data: " + json.dumps({"choices": [{"delta": {}}], "timings": tim}).encode() + b"\n\n")
            self.wfile.write(b"data: [DONE]\n\n")
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, *a):
        pass


Script.n_ctx = 4096


class Pure(unittest.TestCase):
    def test_watchdog_stops_a_loop_and_not_normal_text(self):
        w = wp.Watchdog()
        loop = [f"t{i % 30}" for i in range(200)]
        self.assertTrue(any(w.feed(p) for p in loop))
        w2 = wp.Watchdog()
        self.assertFalse(any(w2.feed(f"w{i}") for i in range(500)))

    def test_planner_refuses_a_second_draw_under_1_3x_draft_1(self):
        now = [0.0]
        b = wp.Budget(19.5, 5.6, clock=lambda: now[0])
        now[0] = 115.0                                    # P3: prompt 39 s + draft 71 s + run 5 s
        self.assertFalse(b.second_ok(71.0))               # 50 s left < 92 s
        now[0] = 83.0                                     # short draft: 39 + 39 + 5
        self.assertTrue(b.second_ok(39.0))                # 82 s left >= 51 s
        self.assertEqual(wp.Budget(19.5, 5.6, k_cap=1).k(3, 750, 400), 1)
        self.assertEqual(wp.Budget(32.2, 8.86, k_cap=2).k(3, 750, 400), 2)

    def test_packets_fit_n_ctx_minus_max_tokens(self):
        for ctx in (2048, 4096):
            task = {"type": "coding", "prompt": "x " * 400}
            lessons = wp.pack_lessons([{"id": f"L{i}", "text": "a" * 190} for i in range(20)], "code")
            self.assertLessEqual(sum(wp.tokens_of(ls["text"]) for ls in lessons), 300)
            msgs = wp.fit_messages(wp.messages(task, lessons), 400, ctx)
            self.assertIsNotNone(msgs)
            self.assertLessEqual(sum(wp.tokens_of(m["content"]) for m in msgs), ctx - 400 - 64)
        big = {"type": "coding", "prompt": "y" * 9000}
        self.assertIsNone(wp.fit_messages(wp.messages(big, []), 400, 2048))

    def test_lessons_are_never_cut_and_long_ones_are_skipped(self):
        out = wp.pack_lessons([{"id": "a", "text": "x" * 250}, {"id": "b", "text": "short"}], "research")
        self.assertEqual([ls["id"] for ls in out], ["b"])

    def test_repair_only_on_name_syntax_or_import_errors(self):
        for err, ok in (("NameError: name 'y' is not defined", True), ("  File x\nSyntaxError: invalid syntax", True),
                        ("ModuleNotFoundError: No module named 'q'", True), ("AssertionError", False),
                        ("ZeroDivisionError: division by zero", False), ("TypeError: bad", False)):
            self.assertEqual(wp.repairable("Traceback (most recent call last):\n" + err), ok, err)

    def test_own_asserts_are_counted_one_by_one(self):
        import subprocess
        code = wp.counted("def f(x):\n    return x\nassert f(1) == 1\nassert f(2) == 3\nassert f(3) == 3\n")
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True).stdout
        self.assertEqual(wp.own_tests(out), (2, 3))

    def test_the_passing_draft_is_chosen(self):
        ds = [{"n": 1, "code": "a", "own": (1, 2), "ruff": "ok"}, {"n": 2, "code": "b", "own": (2, 2), "ruff": "ok"},
              {"n": 3, "code": None, "own": None, "ruff": "none"}]
        self.assertEqual(wp.choose(ds), (2, "own_tests"))
        self.assertEqual(wp.choose(ds[:1]), (1, "single"))

    def test_sampling_presets_and_second_draw(self):
        s = wp.sampling({"type": "coding"})
        self.assertEqual((s["temperature"], s["top_p"], s["top_k"], s["max_tokens"]), (0.6, 0.95, 20, 400))
        self.assertEqual(wp.sampling({"type": "coding"}, second=True)["temperature"], 0.7)
        self.assertEqual(wp.sampling({"type": "reasoning"})["presence_penalty"], 1.5)
        self.assertNotIn("Geeg", " ".join(wp.SYSTEM.values()))


class Pipeline(unittest.TestCase):
    def setUp(self):
        importlib.reload(agent)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        t = Path(self.tmp.name)
        agent.WORK, agent.DB, agent.WM_PATH, agent.SPEEDS = t / "work", t / "log.db", t / "wm.db", t / "speeds.json"
        agent.MODELS = t / "models.json"
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), Script)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (self.srv.shutdown(), self.srv.server_close()))
        agent.CONF.clear()
        agent.CONF.update({"llm": f"http://127.0.0.1:{self.srv.server_address[1]}", "token": "t", "id": "P5"})
        Script.replies, Script.seen, Script.n_ctx = [], [], 4096

    def job(self, typ="coding", **kw):
        sw = {"worker_profile": True, **kw.pop("sw", {})}
        return dict({"task": 9, "type": typ, "template": "code.single.v1", "prompt": "Write inc(x).",
                     "switches": sw}, **kw)

    def test_profile_code_job_one_draft_no_memory(self):
        out = agent.work(self.job())
        self.assertEqual(out["status"], "done")
        self.assertEqual((out["chosen"], out["rule"], out["self_check"]), (1, "single", "pass"))
        self.assertEqual(out["drafts"][0]["own_tests"], "2/2")
        self.assertEqual(out["memory"], [])
        self.assertFalse(agent.WM_PATH.exists())
        body = Script.seen[0]
        self.assertEqual((body["temperature"], body["top_k"], body["max_tokens"]), (0.6, 20, 400))
        self.assertNotIn("Geeg", body["messages"][0]["content"])

    def test_coder_phone_asks_its_router_for_the_code_model(self):
        agent.work(self.job())
        self.assertNotIn("model", Script.seen[-1])         # no models.json: the server's one model
        agent.MODELS.write_text(json.dumps({"code": "coder-1.5b"}), encoding="utf-8")
        agent.work(self.job())
        self.assertEqual(Script.seen[-1]["model"], "coder-1.5b")
        agent.MODELS.write_text("{not json", encoding="utf-8")
        self.assertIsNone(agent.kind_model("code"))

    def test_codepipe_redraws_a_wrong_draft_and_picks_the_passing_one(self):
        Script.replies = [{"content": WRONG}, {"content": GOOD}]
        out = agent.work(self.job(sw={"worker_codepipe": True}))
        self.assertEqual(len(out["drafts"]), 2)
        self.assertEqual((out["chosen"], out["rule"]), (2, "own_tests"))
        self.assertEqual(Script.seen[1]["temperature"], 0.7)
        self.assertEqual(out["repairs"], [])               # AssertionError: redraw, not repair

    def test_codepipe_repairs_a_name_error_with_code_only(self):
        Script.replies = [{"content": NAMEERR}, {"content": GOOD}]
        out = agent.work(self.job(sw={"worker_codepipe": True}))
        self.assertEqual(out["repairs"][0]["error"], "NameError")
        self.assertEqual((out["chosen"], out["rule"]), (2, "repair"))
        last = Script.seen[1]["messages"][-1]["content"]
        self.assertIn("Fix the code only", last)

    def test_no_second_draw_without_codepipe_or_time(self):
        Script.replies = [{"content": WRONG}]
        out = agent.work(self.job())
        self.assertEqual(len(out["drafts"]), 1)
        Script.replies = [{"content": WRONG}]
        out = agent.work(self.job(sw={"worker_codepipe": True}, budget={"wall_s": 15, "reserve_s": 15}))
        self.assertEqual(len(out["drafts"]), 1)            # no time left: under 1.3 x draft 1

    def test_watchdog_stops_a_looping_stream(self):
        Script.replies = [{"pieces": [f"t{i % 30} " for i in range(400)]}]
        out = agent.work(self.job())
        self.assertTrue(out["drafts"][0]["watchdog"])
        self.assertEqual(out["status"], "format_fail")

    def test_thinking_cut_sends_a_second_request_with_answer(self):
        Script.replies = [{"think": [f"step{i} " for i in range(300)]}, {"content": " 42"}]
        t = self.job(typ="reasoning", level=3, model="qwen3.5-2b-q8", prompt="6 x 7?",
                     sw={"worker_think": True}, sampling={"think": True})
        out = agent.work(t)
        self.assertTrue(out["thinking_cut"])
        self.assertEqual(out["answer"], "42")
        second = Script.seen[1]["messages"][-1]
        self.assertEqual(second["role"], "assistant")
        self.assertTrue(second["content"].endswith("ANSWER:"))
        self.assertIn("</think>", second["content"])
        self.assertTrue(Script.seen[0]["chat_template_kwargs"]["enable_thinking"])
        self.assertFalse(Script.seen[1]["chat_template_kwargs"]["enable_thinking"])

    def test_thinking_stays_off_below_level_3_or_without_the_switch(self):
        for t in (self.job(typ="reasoning", level=2, sw={"worker_think": True}, sampling={"think": True}),
                  self.job(typ="reasoning", level=4, sampling={"think": True})):
            Script.replies, Script.seen = [{"content": "so\nANSWER: 5"}], []
            out = agent.work(t)
            self.assertEqual(out["answer"], "5")
            self.assertFalse(Script.seen[0]["chat_template_kwargs"]["enable_thinking"])

    def test_n_ctx_comes_from_props_and_a_too_big_prompt_is_refused(self):
        Script.n_ctx = 2048
        out = agent.work(self.job(prompt="z" * 8000))
        self.assertEqual(out["status"], "refused")
        self.assertEqual(Script.seen, [])

    def test_profile_off_keeps_the_old_path(self):
        out = agent.work(dict(self.job(), switches={}))
        self.assertNotIn("drafts", out)


if __name__ == "__main__":
    unittest.main()


class CodeStop(unittest.TestCase):
    """Part 2 items 3 and 4 (speed research): stop at the closing fence, keep fenceless drafts (switches)."""
    @staticmethod
    def server_cut(reply: str) -> str:
        """What llama-server returns with stop CODE_STOP: the text before the first stop string."""
        for s in wp.CODE_STOP:
            i = reply.find(s)
            if i >= 0:
                reply = reply[:i]
        return reply

    def test_stop_never_cuts_the_asserts(self):
        for reply in (GOOD, WRONG, NAMEERR, GOOD + "\nThat adds one.\n", "Sure:\n" + GOOD + "\n\nDone.",
                      "```py\nx = 1\nassert x == 1\n```\n"):
            self.assertEqual(wp.code_of(self.server_cut(reply)), wp.code_of(reply), reply)
            self.assertIn("assert", wp.code_of(self.server_cut(reply)))

    def test_opening_fence_never_matches_the_stop(self):
        self.assertEqual(self.server_cut("```python\ndef f():\n    pass"), "```python\ndef f():\n    pass")

    def test_bare_code_only_with_switch(self):
        bare = "def inc(x):\n    return x + 1\n\nassert inc(1) == 2"
        self.assertIsNone(wp.code_of(bare))
        self.assertEqual(wp.code_of(bare, bare=True), bare)
        self.assertIsNone(wp.code_of("I think the answer is to add one.", bare=True))
        self.assertIsNone(wp.code_of("x = 1", bare=True))            # nothing defined or asserted


class CodeStopLive(Pipeline):
    def test_stop_sent_only_with_switch(self):
        agent.work(self.job())
        self.assertNotIn("stop", Script.seen[-1])
        Script.seen.clear()
        Script.replies = [{"content": GOOD[:-3]}]                    # the server dropped the closing fence
        out = agent.work(self.job(sw={"worker_code_stop": True}))
        self.assertEqual(Script.seen[0]["stop"], wp.CODE_STOP)
        self.assertEqual((out["status"], out["drafts"][0]["own_tests"]), ("done", "2/2"))

    def test_bare_opening_fence_asks_again_without_stop(self):
        Script.replies = [{"content": "Here is the code:"}, {"content": GOOD}]
        out = agent.work(self.job(sw={"worker_code_stop": True}))
        self.assertEqual(len(Script.seen), 2)
        self.assertNotIn("stop", Script.seen[1])
        self.assertEqual(out["status"], "done")


class StablePrefix(Pipeline):
    """Part 2 item 1: with worker_stable_prefix the old coding path keeps one system line for every job."""
    def old_job(self, hint: str, stable: bool) -> dict:
        return self.job(template="write-run", extra={"hint": hint},
                        sw={"worker_profile": False, "worker_stable_prefix": stable})

    def test_system_line_is_the_same_across_jobs(self):
        agent.work(self.old_job("use a loop", True))
        agent.work(self.old_job("use recursion", True))
        a, b = Script.seen[0]["messages"], Script.seen[1]["messages"]
        self.assertEqual(a[0]["content"], b[0]["content"])
        self.assertIn("use a loop", a[1]["content"])
        self.assertTrue(a[1]["content"].endswith("Write inc(x)."))
        self.assertTrue(Script.seen[0]["cache_prompt"])

    def test_switch_off_keeps_the_old_prompt(self):
        agent.work(self.old_job("use a loop", False))
        m = Script.seen[0]["messages"]
        self.assertIn("Tip: use a loop", m[0]["content"])
        self.assertEqual(m[1]["content"], "Write inc(x).")


class ParallelDraws(Pipeline):
    """Part 2 item 5: with two server slots and worker_parallel_draws, drafts 1 and 2 go out together."""
    def pjob(self):
        return self.job(sw={"worker_codepipe": True, "worker_parallel_draws": True}, pipeline={"k": 2},
                        budget={"k_cap": 2, "wall_s": 600})

    def test_two_slots_send_both_drafts_at_once(self):
        agent._N_CTX[:], agent._SLOTS[:] = [4096], [2]
        Script.replies = [{"content": GOOD}, {"content": GOOD}]
        out = agent.work(self.pjob())
        self.assertEqual([d["n"] for d in out["drafts"]], [1, 2])
        self.assertEqual(len(Script.seen), 2)
        self.assertEqual(out["self_check"], "pass")

    def test_one_slot_keeps_one_after_another(self):
        agent._N_CTX[:], agent._SLOTS[:] = [4096], [1]
        Script.replies = [{"content": GOOD}]
        out = agent.work(self.pjob())
        self.assertEqual(len(out["drafts"]), 1)                # draft 1 passed: no second draw
