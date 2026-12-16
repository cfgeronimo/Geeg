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
        self.assertEqual(live.steer("P1", "one word only"), 7)
        fs.go.release()                       # the first answer sees the stop
        fs.at.acquire(timeout=5)
        fs.go.release()
        th.join(5)
        self.assertEqual(out["choices"][0]["message"]["content"], "Short.")
        self.assertEqual([m["role"] for m in fs.bodies[1]["messages"]], ["user", "assistant", "user"])
        self.assertEqual(fs.bodies[1]["messages"][1]["content"], "A long")
        self.assertEqual(fs.bodies[1]["messages"][2]["content"], "one word only")
        self.assertEqual(notes, [(7, "P1", "one word only", 6)])
        self.assertEqual(live.view(e)["steers"][0]["text"], "one word only")

    def test_nothing_running_means_no_steer(self):
        live = threads.Live()
        self.assertIsNone(live.steer("P1", "hello"))
        e = live.start(1, "P1")
        live.end(1)
        self.assertIsNone(live.steer("P1", "hello"))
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
        self.assertEqual(self.call("/devices/P1/steer", {"text": "shorter"}), {"steered": r["task"]})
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


if __name__ == "__main__":
    unittest.main()
