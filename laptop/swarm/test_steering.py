"""Steering like Claude's: a note waits for the next step (or restarts the answer being written), a stop ends at once."""
import importlib
import json
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "worker-agent"))
import agent  # noqa: E402
import agent_hub as ah  # noqa: E402


class HubSteerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        old_hold = ah.FARM_HOLD
        ah.FARM_HOLD = Path(self.tmp.name) / "hold.json"     # never the real farm hold
        self.addCleanup(lambda: setattr(ah, "FARM_HOLD", old_hold))
        db = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        db.row_factory = sqlite3.Row
        self.ws = [{"id": "P1", "token": "t", "model": "m"}]
        self.hub = ah.AgentHub(db, threading.RLock(), lambda: self.ws, archive=None, rng=lambda: 0.99,
                               workmem_path=Path(self.tmp.name) / "pool.db")
        self.db = db

    def add(self):
        return self.hub.submit({"type": "research", "prompt": "find three made-up facts", "worker": "P1"})["id"]

    def test_a_note_before_the_start_rides_in_the_packet(self):
        tid = self.add()
        self.assertEqual(self.hub.steer({"task": tid, "notes": ["keep it short"]})["state"], "pending")
        p = self.hub.next_for(self.ws[0])
        self.assertEqual(p["extra"]["notes"], ["keep it short"])

    def test_notes_for_a_running_task_are_handed_over_once_and_two_notes_both_arrive(self):
        tid = self.add()
        self.hub.next_for(self.ws[0])
        self.hub.steer({"task": tid, "notes": ["use metric"]})
        self.hub.steer({"task": tid, "notes": ["add a table"]})
        self.assertEqual(self.hub.still(self.ws[0], tid), {"go": True, "note": ["use metric", "add a table"]})
        self.assertEqual(self.hub.still(self.ws[0], tid), {"go": True, "note": []})

    def test_cancel_stops_a_running_task_and_its_late_result_stays_cancelled(self):
        tid = self.add()
        self.hub.next_for(self.ws[0])
        self.assertEqual(self.hub.steer({"task": tid, "cancel": True})["state"], "cancelled")
        self.assertEqual(self.hub.still(self.ws[0], tid)["go"], False)
        self.hub.result(self.ws[0], {"task": tid, "ok": True, "result": "late"})
        self.assertEqual(self.hub.task(tid)["state"], "cancelled")

    def test_personal_notes_are_refused_and_unknown_tasks_404(self):
        tid = self.add()
        import privacy
        old = privacy.screen
        privacy.screen = lambda t, names=None: "deny" if "Zebulon" in str(t) else None
        try:
            with self.assertRaises(ValueError):
                self.hub.steer({"task": tid, "notes": ["mail Zebulon"]})
        finally:
            privacy.screen = old
        with self.assertRaises(LookupError):
            self.hub.steer({"task": 999, "notes": ["x"]})

    def test_a_job_that_times_out_is_cancelled_not_left_pending(self):
        import ctxjobs
        self.hub.ctx = getattr(self.hub, "ctx", None)
        out = self.hub.job({"kind": next(iter(ctxjobs.KINDS)), "text": "a made-up part"}, timeout=0.2, poll=0.05)
        self.assertEqual(out["state"], "cancelled")
        self.assertEqual(self.hub.task(out["job"])["state"], "cancelled")


class SlowSSE(BaseHTTPRequestHandler):
    """A made-up model server: one token every 0.3 s, 20 tokens; counts requests and closed streams."""
    log: list = []

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n))
        SlowSSE.log.append(body)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        try:
            for i in range(20):
                d = {"choices": [{"delta": {"content": f"w{i} "}}]}
                self.wfile.write(f"data: {json.dumps(d)}\n\n".encode())
                self.wfile.flush()
                time.sleep(0.3)
            d = {"choices": [{"delta": {}}], "timings": {"cache_n": 50, "prompt_n": 7}}
            self.wfile.write(f"data: {json.dumps(d)}\n\ndata: [DONE]\n\n".encode())
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            SlowSSE.log.append("closed")

    def log_message(self, *a):
        pass


class AgentSteerTest(unittest.TestCase):
    def setUp(self):
        importlib.reload(agent)   # other test files patch agent's functions in place (llm_post, CONF...); start from the real code
        SlowSSE.log = []
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), SlowSSE)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.shutdown)
        self.old = dict(agent.CONF)
        agent.CONF.update({"llm": f"http://127.0.0.1:{self.srv.server_address[1]}", "token": "t",
                           "coordinator": "http://x", "id": "P1"})
        self.addCleanup(lambda: (agent.CONF.clear(), agent.CONF.update(self.old)))
        self.answers = []
        self.old_still = agent.still
        agent.still = lambda task: self.answers.pop(0) if self.answers else {"go": True, "note": []}
        self.addCleanup(lambda: setattr(agent, "still", self.old_still))

    def run_(self):
        r = agent.Run()
        r.task = {"task": 5, "lane": "real"}
        return r

    def test_a_note_mid_answer_closes_the_stream_and_rewrites_with_one_more_turn(self):
        self.answers = [{"go": True, "note": []}, {"go": True, "note": ["in French"]}]
        run = self.run_()
        out = run.llm([{"role": "system", "content": "fixed"}, {"role": "user", "content": "part"}], max_tokens=30)
        self.assertTrue(out.startswith("w0"))
        bodies = [b for b in SlowSSE.log if isinstance(b, dict)]
        self.assertEqual(len(bodies), 2)
        self.assertEqual(bodies[1]["messages"][:2], bodies[0]["messages"][:2])      # the prefix is unchanged
        self.assertIn("A change from cfg while you were writing: in French", bodies[1]["messages"][-1]["content"])
        self.assertEqual(run.calls[-1]["cache_n"], 50)
        time.sleep(0.5)
        self.assertIn("closed", SlowSSE.log)                                          # the first stream was dropped

    def test_a_stop_ends_the_job_at_once(self):
        self.answers = [{"go": True, "note": []}, {"go": False, "note": []}]
        run = self.run_()
        t = time.time()
        with self.assertRaises(agent.Preempted):
            run.llm([{"role": "user", "content": "part"}])
        self.assertLess(time.time() - t, 5)

    def test_a_note_between_steps_goes_into_the_next_call(self):
        run = self.run_()
        self.answers = [{"go": True, "note": ["skip the intro"]}]
        run.tool("web_search", "q")
        self.assertEqual(run.pending, ["skip the intro"])
        self.answers = [{"go": True, "note": []}] * 10
        run.llm([{"role": "user", "content": "part"}])
        first = [b for b in SlowSSE.log if isinstance(b, dict)][0]
        self.assertIn("skip the intro", first["messages"][-1]["content"])

    def test_a_stop_before_a_tool_step(self):
        run = self.run_()
        self.answers = [{"go": False, "note": []}]
        with self.assertRaises(agent.Preempted):
            run.tool("shell", "ls")


if __name__ == "__main__":
    unittest.main()
