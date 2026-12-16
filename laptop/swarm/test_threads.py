"""Each worker as a thread: live text, steering mid-task, the test feed."""
import json
import tempfile
import threading
import time
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import coordinator as c
import laptop_app as a
import threads
from test_laptop_app import WORKERS, FakeFetch, fresh, drain

TOKEN = "tok"


class StepStream:
    """A worker that writes its answer piece by piece and waits for the test between pieces."""

    def __init__(self, turns):
        self.turns, self.bodies, self.go, self.at = turns, [], threading.Semaphore(0), threading.Semaphore(0)

    def __call__(self, url, token, body, on_reason, on_text, stop, timeout=600):
        self.bodies.append(body)
        think, pieces = self.turns[len(self.bodies) - 1]
        if think:
            on_reason(think)
        for p in pieces:
            self.at.release()
            self.go.acquire(timeout=5)
            if stop.is_set():
                return {}
            on_text(p)
        return {"predicted_per_second": 7.0, "finish_reason": "stop"}


class AskTest(unittest.TestCase):
    def test_a_streamed_call_returns_the_plain_shape_and_fills_the_live_entry(self):
        live = threads.Live()
        e = live.start(5, "P1")
        fs = StepStream([("let me think", ["Par", "is."])])
        for _ in range(2):
            fs.go.release()
        res = threads.ask(fs, "http://x", "t", {"messages": [{"role": "user", "content": "capital?"}], "max_tokens": 50}, 30, e)
        self.assertEqual(res["choices"][0]["message"], {"content": "Paris.", "reasoning_content": "let me think"})
        self.assertEqual(res["timings"], {"predicted_per_second": 7.0})
        self.assertEqual(live.view(e)["text"], "Paris.")
        self.assertEqual(live.view(e, after=3)["text"], "is.")

    def test_a_steer_stops_the_answer_and_the_worker_carries_on_with_the_note(self):
        live, notes = threads.Live(), []
        e = live.start(7, "P1")
        fs = StepStream([("", ["A long", " essay"]), ("", ["Short."])])
        out = {}
        th = threading.Thread(target=lambda: out.update(threads.ask(fs, "http://x", None, {"messages": [{"role": "user", "content": "write"}]}, 30, e,
                                                                    note=lambda *a_: notes.append(a_))))
        th.start()
        fs.at.acquire(timeout=5)
        fs.go.release()                       # "A long" is written
        fs.at.acquire(timeout=5)
        self.assertEqual(live.view(live.of_worker("P1"))["text"], "A long")
        self.assertEqual(live.steer("P1", "one word only", 7), ("taken", 7))
        fs.go.release()                       # the first answer sees the stop
        fs.at.acquire(timeout=5)
        fs.go.release()
        th.join(5)
        self.assertEqual(out["choices"][0]["message"]["content"], "Short.")
        self.assertEqual([m["role"] for m in fs.bodies[1]["messages"]], ["user", "assistant", "user"])
        self.assertEqual(fs.bodies[1]["messages"][1]["content"], "A long")
        self.assertIn("one word only", fs.bodies[1]["messages"][2]["content"])
        self.assertIn("complete answer again", fs.bodies[1]["messages"][2]["content"])
        self.assertEqual(notes, [(7, "P1", "one word only", 6, "A long")])
        self.assertEqual(fs.bodies[0]["sse_ping_interval"], 1)
        self.assertEqual(live.view(e)["steers"][0]["text"], "one word only")

    def test_nothing_running_means_no_steer(self):
        live = threads.Live()
        self.assertEqual(live.steer("P1", "hello"), ("idle", None))
        e = live.start(1, "P1")
        live.end(1)
        self.assertEqual(live.steer("P1", "hello"), ("idle", None))
        self.assertEqual(live.steer("P1", "hello", 1), ("ended", 1))
        self.assertFalse(live.view(live.of_worker("P1"))["running"])


class DispatcherStreamTest(unittest.TestCase):
    def test_a_task_run_by_the_dispatcher_is_streamed_and_its_thinking_is_kept(self):
        s, l = fresh()
        d = a.LearningDispatcher(s, l, fetch=FakeFetch())
        d.live = threads.Live()
        fs = StepStream([("thinking about it", ["Done", "."])])
        fs.go.release(), fs.go.release()
        d.streamer = fs
        tid = s.add_task({"prompt": "do it", "kind": "chat"}, want_worker="P1")
        drain(d, rounds=3)
        t = s.get(tid)
        self.assertEqual(t["state"], "completed")
        res = json.loads(t["result"])
        self.assertEqual((res["text"], res["reasoning"]), ("Done.", "thinking about it"))
        self.assertTrue(fs.bodies[0]["messages"])
        self.assertFalse(d.live.view(d.live.of_worker("P1"))["running"])
        th = threads.thread(s, "P1", d.live, threads.Feed(s.db, s.lock))
        self.assertEqual((th["tasks"][0]["answer"], th["tasks"][0]["thinking"], th["tasks"][0]["ask"]), ("Done.", "thinking about it", "do it"))

    def test_without_a_streamer_tasks_run_as_before(self):
        s, l = fresh()
        f = FakeFetch()
        d = a.LearningDispatcher(s, l, fetch=f)
        d.live = threads.Live()
        tid = s.add_task({"prompt": "x"}, want_worker="P1")
        drain(d, rounds=3)
        self.assertEqual(json.loads(s.get(tid)["result"])["text"], "answer from P1")


class FeedTest(unittest.TestCase):
    def setUp(self):
        self.s, _ = fresh()
        self.t = [1000.0]
        self.f = threads.Feed(self.s.db, self.s.lock, now=lambda: self.t[0])

    def test_a_run_shows_as_testing_until_it_is_done(self):
        f = self.f
        self.assertIsNone(f.testing("P1"))
        self.assertEqual(f.add("P1", [{"source": "eval", "run": "r1", "kind": "start", "of": 3, "model": "m"},
                                      {"source": "eval", "run": "r1", "kind": "case", "case": "c1", "text": "hi", "n": 1, "of": 3}]), 2)
        self.assertEqual(f.testing("P1")["case"], "c1")
        f.add("P1", {"source": "eval", "run": "r1", "kind": "answer", "case": "c1", "text": "Hey.", "ok": True, "ms": 800, "n": 1})
        f.add("P1", {"source": "eval", "run": "r1", "kind": "answer", "case": "c2", "text": "no", "ok": False, "n": 2})
        t = f.testing("P1")
        self.assertEqual((t["done"], t["of"], t["passed"], t["failed"], t["case"], t["run"]), (2, 3, 1, 1, None, "r1"))
        self.assertIsNone(f.testing("P5"))
        f.add("P1", {"source": "eval", "run": "r1", "kind": "done"})
        self.assertIsNone(f.testing("P1"))

    def test_a_run_that_went_quiet_is_not_shown_as_running(self):
        self.f.add("P1", {"kind": "start", "run": "r"})
        self.t[0] += 400
        self.assertIsNone(self.f.testing("P1"))

    def test_lines_come_back_in_order_and_only_the_new_ones(self):
        self.f.add("P1", [{"kind": "log", "text": "a"}, {"kind": "log", "text": "b"}, {"kind": "nonsense", "text": "c"}, "junk"])
        rows = self.f.since("P1")
        self.assertEqual([r["text"] for r in rows], ["a", "b"])
        self.assertEqual(self.f.since("P1", rows[0]["id"])[0]["text"], "b")
        self.assertEqual(rows[0]["source"], "farm")

    def test_cfg_s_stop_is_taken_once(self):
        self.f.tell("P1", {"stop": True})
        self.assertEqual(self.f.take("P1"), {"stop": True})
        self.assertEqual(self.f.take("P1"), {})


class HttpTest(unittest.TestCase):
    def setUp(self):
        from chat import ChatEngine
        from mind import Mind
        from vault import Vault
        root = tempfile.mkdtemp()
        self.s, self.l = fresh()
        m = Mind(root)
        eng = ChatEngine(m, Vault(root), self.l, self.s, a.classify, streamer=lambda *x, **k: {})
        self.s.live = threads.Live()
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), a.make_app_handler(self.s, self.l, a.Jobs(self.s, self.l), TOKEN, "phone", mind=m, engine=eng))
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()

    def call(self, path, body=None, token=TOKEN):
        req = urllib.request.Request(self.url + path, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read())

    def test_feed_thread_live_and_steer_over_http(self):
        self.assertEqual(self.call("/devices/P1/feed", {"lines": [{"source": "farm", "run": "r9", "kind": "start", "of": 2},
                                                                  {"source": "farm", "run": "r9", "kind": "case", "case": "k1", "text": "q"}]}), {"added": 2})
        dev = next(d for d in self.call("/devices") if d["id"] == "P1")
        self.assertEqual(dev["testing"]["run"], "r9")
        self.assertEqual(self.call("/devices/P1/tests", {"skip": "k1"}), {"told": {"skip": "k1"}})
        self.assertEqual(self.call("/devices/P1/feed/ask?run=r9"), {"skip": "k1"})
        self.assertEqual(self.call("/devices/P1/feed/ask?run=r9"), {})
        # nothing is being written: the steer box sends a task to this device only
        r = self.call("/devices/P1/steer", {"text": "say hi"})
        self.assertIn("task", r)
        self.assertEqual(self.s.get(r["task"])["want_worker"], "P1")
        # something is being written: the note goes to that task
        e = self.s.live.start(r["task"], "P1")
        e["text"], e["thinking"] = "Hello there", "hmm"
        self.assertEqual(self.call("/devices/P1/steer", {"text": "shorter", "task": r["task"]}), {"steered": r["task"]})
        lv = self.call(f"/devices/P1/live?task={r['task']}&text=6&thinking=0")
        self.assertEqual((lv["live"]["text"], lv["live"]["thinking"], lv["live"]["waiting"]), ("there", "hmm", 1))
        self.assertEqual([f["kind"] for f in lv["feed"]], ["start", "case", "log"])
        th = self.call("/devices/P1/thread")
        self.assertEqual(th["tasks"][-1]["ask"], "say hi")
        self.assertEqual(th["tasks"][-1]["from"], "manual")

    def test_the_phone_token_cannot_post_to_the_feed(self):
        with self.assertRaises(urllib.error.HTTPError) as cm:
            self.call("/devices/P1/feed", {"kind": "log", "text": "x"}, token="phone")
        self.assertIn(cm.exception.code, (401, 403))


class SteerLikeClaudeTest(unittest.TestCase):
    """The steering research's findings (Dec 16): a note is tied to its task, never lost, never sent somewhere else."""

    def test_a_note_after_the_last_word_is_refused_not_dropped(self):
        live = threads.Live()
        e = live.start(3, "P1")
        fs = StepStream([("", ["Done."])])
        fs.go.release()
        threads.ask(fs, "http://x", None, {"messages": [{"role": "user", "content": "q"}]}, 30, e)
        self.assertEqual(live.steer("P1", "late", 3), ("ended", 3))      # before Live.end runs
        self.assertEqual(e["waiting"], [])

    def test_a_note_for_another_task_is_not_given_to_the_one_running(self):
        live = threads.Live()
        live.start(50, "P1")
        live.end(50)
        live.start(51, "P1")
        self.assertEqual(live.steer("P1", "shorter", 50), ("ended", 50))
        self.assertEqual(live.steer("P1", "shorter", 49), ("other", 51))
        self.assertEqual(live.tasks[51]["waiting"], [])

    def test_two_notes_go_in_together_and_the_fifth_is_refused(self):
        live = threads.Live()
        e = live.start(9, "P1")
        fs = StepStream([("", ["a", "b"]), ("", ["Final."])])
        out = {}
        th = threading.Thread(target=lambda: out.update(threads.ask(fs, "http://x", None, {"messages": [{"role": "user", "content": "q"}]}, 30, e)))
        th.start()
        fs.at.acquire(timeout=5)
        fs.go.release()
        fs.at.acquire(timeout=5)
        self.assertEqual(live.steer("P1", "one", 9)[0], "taken")
        self.assertEqual(live.steer("P1", "two", 9)[0], "taken")
        fs.go.release()
        fs.at.acquire(timeout=5)
        fs.go.release()
        th.join(5)
        self.assertEqual(len(fs.bodies), 2)                                 # one more call, not one per note
        last = fs.bodies[1]["messages"][-1]["content"]
        self.assertIn("- one", last), self.assertIn("- two", last)
        self.assertEqual(out["choices"][0]["message"]["content"], "Final.")
        e2 = live.start(10, "P1")
        e2["steers"] = [{"text": str(i)} for i in range(threads.STEER_MAX)]
        self.assertEqual(live.steer("P1", "five", 10), ("full", 10))

    def test_a_note_before_the_first_word_joins_the_task_turn(self):
        msgs = threads._turns([{"role": "system", "content": "s"}, {"role": "user", "content": "list fruit"}], "", ["only red ones"])
        self.assertEqual([m["role"] for m in msgs], ["system", "user"])
        self.assertIn("list fruit", msgs[1]["content"]), self.assertIn("only red ones", msgs[1]["content"])

    def test_a_small_window_keeps_the_task_and_the_note(self):
        def fit(ms):          # a window that holds only about 300 characters: drops oldest turns after the system one
            out = list(ms)
            while sum(len(m["content"]) for m in out) > 300 and len(out) > 2:
                out.pop(1)
            return out
        msgs = threads._turns([{"role": "system", "content": "s"}, {"role": "user", "content": "THE TASK"}], "x" * 1400, ["shorter"])
        got = threads._fitted(msgs, fit, "THE TASK")
        self.assertTrue(any("THE TASK" in m["content"] for m in got))
        self.assertIn("shorter", got[-1]["content"])

    def test_a_retry_sends_the_notes_already_taken(self):
        live = threads.Live()
        e = live.start(4, "P1")
        e["steers"].append({"at": 0, "text": "in French", "after_chars": 3})
        live.end(4)
        e2 = live.start(4, "P1")          # the dispatcher's next attempt at the same task
        fs = StepStream([("", ["Bonjour."])])
        fs.go.release()
        threads.ask(fs, "http://x", None, {"messages": [{"role": "user", "content": "say hello"}]}, 30, e2)
        self.assertIn("in French", fs.bodies[0]["messages"][-1]["content"])
        self.assertIn("say hello", fs.bodies[0]["messages"][-1]["content"])

    def test_stop_closes_the_stream_and_the_task_ends_cancelled(self):
        s, l = fresh()
        live = threads.Live()
        threads.watch_cancels(s, live)
        d = a.LearningDispatcher(s, l, fetch=FakeFetch())
        d.live, d.streamer = live, StepStream([("", ["one", "two", "three"])])
        tid = s.add_task({"prompt": "count"}, want_worker="P1")
        ths = d.tick()
        d.streamer.at.acquire(timeout=5)
        d.streamer.go.release()
        d.streamer.at.acquire(timeout=5)
        self.assertTrue(s.transition(tid, "cancelled", "stopped by cfg", expect={"running"}))
        d.streamer.go.release()
        for th in ths:
            th.join(5)
        self.assertEqual(s.get(tid)["state"], "cancelled")
        self.assertEqual(live.tasks[tid]["text"], "one")                    # it stopped writing
        self.assertEqual(len(d.streamer.bodies), 1)


class SteerRouteTest(HttpTest):
    def test_personal_text_never_goes_to_a_worker_phone(self):
        with self.assertRaises(urllib.error.HTTPError) as cm:
            self.call("/devices/P1/steer", {"text": "mail it to sam@example.com"})
        self.assertEqual(cm.exception.code, 403)
        self.assertIn("stays on the laptop", cm.exception.read().decode())
        self.assertIn("task", self.call("/devices/L1/steer", {"text": "mail it to sam@example.com"}))

    def test_a_late_note_keeps_its_text_and_becomes_a_follow_up_with_the_earlier_turns(self):
        tid = self.call("/devices/P1/steer", {"text": "list three rivers"})["task"]
        self.s.transition(tid, "assigned", worker="P1")
        self.s.transition(tid, "running", expect={"assigned"})
        self.s.transition(tid, "completed", expect={"running"}, result=json.dumps({"text": "Nile, Amazon, Yangtze"}))
        with self.assertRaises(urllib.error.HTTPError) as cm:
            self.call("/devices/P1/steer", {"text": "now in French", "task": tid})
        self.assertEqual(cm.exception.code, 409)
        body = json.loads(cm.exception.read())
        self.assertEqual(body["follow"], tid)
        new = self.call("/devices/P1/steer", {"text": "now in French", "follow": tid})["task"]
        req = self.s.get(new)["request"]
        self.assertEqual([m["content"] for m in req["messages"]][:2], ["list three rivers", "Nile, Amazon, Yangtze"])
        self.assertTrue(req["messages"][2]["content"].endswith("now in French"))
        self.assertIn("same subject", req["messages"][2]["content"])
        self.assertEqual(req["follow"], tid)

    def test_feed_thread_live_and_steer_over_http(self):
        pass                                                                # run once, in HttpTest

    def test_the_phone_token_cannot_post_to_the_feed(self):
        pass



class AgentSteerTest(unittest.TestCase):
    """A job part its own phone agent runs: notes and stops go to the swarm coordinator's /agent routes."""

    def fake(self, rows, answer=(200, {"taken": True})):
        sent = []

        def call(method, path, body=None):
            sent.append((method, path, body))
            return (200, rows) if path == "/agent/tasks" else answer
        import web_mind
        return web_mind.Agent("http://x", "t", call), sent

    def test_a_note_goes_to_the_running_agent_task_of_that_phone(self):
        a, sent = self.fake([{"id": 7, "worker": "P1", "state": "running"}, {"id": 9, "worker": "P2", "state": "running"},
                             {"id": 5, "worker": "P1", "state": "done"}])
        self.assertEqual(a.note("P1", "make it shorter"), ("taken", 7))
        self.assertEqual(sent[-1], ("POST", "/agent/note", {"task": 7, "note": "make it shorter"}))
        self.assertEqual(a.cancel("P1"), 7)
        self.assertEqual(sent[-1], ("POST", "/agent/cancel", {"task": 7}))

    def test_nothing_running_or_ended_or_refused_is_said_so(self):
        a, sent = self.fake([{"id": 5, "worker": "P1", "state": "done"}])
        self.assertEqual(a.note("P1", "x"), ("idle", None))
        self.assertIsNone(a.cancel("P1"))
        self.assertEqual([s for s in sent if s[0] == "POST"], [])
        a, _ = self.fake([{"id": 7, "worker": "P1", "state": "running"}], (200, {"taken": False, "state": "done"}))
        self.assertEqual(a.note("P1", "x"), ("ended", 7))
        a, _ = self.fake([{"id": 7, "worker": "P1", "state": "running"}], (400, {"error": "personal text refused"}))
        self.assertEqual(a.note("P1", "x"), ("personal", 7))

        def down(*_):
            raise OSError("refused")
        import web_mind
        self.assertIsNone(web_mind.Agent("http://x", "t", down).running("P1"))

if __name__ == "__main__":
    unittest.main()
