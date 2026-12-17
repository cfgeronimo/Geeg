import json
import tempfile
import threading
import time
import unittest
from unittest import mock
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import coordinator as c
import agent_hub

# a real farm run holds the real phones in C:\Geeg\farm\hold.json; these tests must never read it
agent_hub.FARM_HOLD = Path(tempfile.gettempdir()) / "geeg-test-no-hold.json"

TOKEN = "s" * 32
WTOKEN = "w" * 32


class FakeWorker(BaseHTTPRequestHandler):
    fail_next = 0
    seen_auth = []

    def log_message(self, *a):
        pass

    def _send(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        self._send(200, {"status": "ok"})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeWorker.seen_auth.append(self.headers.get("Authorization"))
        if FakeWorker.fail_next > 0:
            FakeWorker.fail_next -= 1
            return self._send(500, {"error": "boom"})
        self._send(200, {"choices": [{"message": {"content": "echo:" + body["messages"][-1]["content"]}}],
                         "usage": {"completion_tokens": 3}})


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "swarm.db"
        self.store = c.Store(self.db)

    def tearDown(self):
        self.store.db.close()
        self.tmp.cleanup()


class StateTest(Base):
    def test_every_state_has_rules_and_final_states_are_dead_ends(self):
        self.assertEqual(set(c.ALLOWED), set(c.STATES))
        self.assertEqual(c.ALLOWED["completed"], set())
        self.assertEqual(c.ALLOWED["cancelled"], set())

    def test_new_task_is_queued_or_awaits_approval(self):
        a = self.store.add_task({"prompt": "x"})
        b = self.store.add_task({"prompt": "y"}, needs_approval=True)
        self.assertEqual(self.store.get(a)["state"], "queued")
        self.assertEqual(self.store.get(b)["state"], "awaiting_approval")
        self.assertEqual([e["to_state"] for e in self.store.events(a)], ["pending", "queued"])

    def test_illegal_transition_refused(self):
        t = self.store.add_task({"prompt": "x"})
        self.assertFalse(self.store.transition(t, "completed"))
        self.assertTrue(self.store.transition(t, "cancelled"))
        self.assertFalse(self.store.transition(t, "queued"))

    def test_restart_requeues_in_flight_work(self):
        t = self.store.add_task({"prompt": "x"})
        self.store.transition(t, "assigned", worker="P2")
        self.store.transition(t, "running")
        self.store.db.close()
        self.store = c.Store(self.db)  # "restart"
        self.assertEqual(self.store.recover(), 1)
        got = self.store.get(t)
        self.assertEqual((got["state"], got["worker"]), ("queued", None))


class DispatchTest(Base):
    def setUp(self):
        super().setUp()
        FakeWorker.fail_next = 0
        FakeWorker.seen_auth = []
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeWorker)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.store.upsert_worker({"id": "P2", "serial": "s", "ip": "127.0.0.1",
                                  "port": self.srv.server_address[1], "token": WTOKEN, "ram_gb": 6})
        self.store.upsert_worker({"id": "P9", "serial": "x", "ip": "127.0.0.2", "port": 9, "token": "t", "ram_gb": 8})
        self.disp = c.Dispatcher(self.store, backoff_s=0)

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        super().tearDown()

    def run_all(self, rounds=5):
        for _ in range(rounds):
            for th in self.disp.tick():
                th.join(10)

    def test_heartbeat_marks_alive_and_dead(self):
        c.heartbeat_once(self.store, fetch=lambda url, tok, **kw: (_ for _ in ()).throw(OSError("down"))
                         if "127.0.0.2" in url else c.http_json(url, tok, **kw))
        ws = {w["id"]: w for w in self.store.workers()}
        self.assertTrue(ws["P2"]["healthy"])
        self.assertIsNotNone(ws["P2"]["last_seen"])
        self.assertFalse(ws["P9"]["healthy"])
        self.assertIn("down", ws["P9"]["last_error"])
        self.assertNotIn("token", ws["P2"])

    def test_task_runs_on_healthy_worker_and_result_is_stored(self):
        self.store.mark_seen("P2", True)
        t = self.store.add_task({"prompt": "hello"})
        self.run_all()
        got = self.store.get(t)
        self.assertEqual(got["state"], "completed")
        self.assertEqual(json.loads(got["result"])["text"], "echo:hello")
        self.assertEqual(got["worker"], "P2")
        self.assertEqual(FakeWorker.seen_auth, [f"Bearer {WTOKEN}"])

    def test_thinking_off_by_default(self):
        self.assertEqual(c.build_chat_request({"prompt": "x"})["chat_template_kwargs"], {"enable_thinking": False})
        self.assertTrue(c.build_chat_request({"prompt": "x", "thinking": True})["chat_template_kwargs"]["enable_thinking"])

    def test_no_healthy_worker_keeps_task_queued(self):
        t = self.store.add_task({"prompt": "hello"})
        self.run_all()
        self.assertEqual(self.store.get(t)["state"], "queued")

    def test_stale_worker_not_used(self):
        self.store.mark_seen("P2", True, now=time.time() - c.STALE_S - 1)
        t = self.store.add_task({"prompt": "hello"})
        self.run_all()
        self.assertEqual(self.store.get(t)["state"], "queued")

    def test_retry_then_success(self):
        self.store.mark_seen("P2", True)
        FakeWorker.fail_next = 1
        t = self.store.add_task({"prompt": "hi"}, max_attempts=3)
        self.run_all()
        got = self.store.get(t)
        self.assertEqual((got["state"], got["attempts"]), ("completed", 2))

    def test_gives_up_after_max_attempts(self):
        self.store.mark_seen("P2", True)
        FakeWorker.fail_next = 10
        t = self.store.add_task({"prompt": "hi"}, max_attempts=2)
        self.run_all()
        got = self.store.get(t)
        self.assertEqual((got["state"], got["attempts"]), ("failed", 2))
        self.assertIn("500", got["error"])

    def test_verify_flag_waits_for_verification(self):
        self.store.mark_seen("P2", True)
        t = self.store.add_task({"prompt": "hi"}, verify=True)
        self.run_all()
        self.assertEqual(self.store.get(t)["state"], "awaiting_verification")

    def test_pinned_worker_only(self):
        self.store.mark_seen("P2", True)
        t = self.store.add_task({"prompt": "hi"}, want_worker="P9")
        self.run_all()
        self.assertEqual(self.store.get(t)["state"], "queued")


class ApiTest(Base):
    def setUp(self):
        super().setUp()
        self.store.upsert_worker({"id": "P2", "ip": "127.0.0.1", "token": WTOKEN, "ram_gb": 6})
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), c.make_handler(self.store, TOKEN))
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        super().tearDown()

    def call(self, path, body=None, token=TOKEN):
        req = urllib.request.Request(self.url + path, data=json.dumps(body).encode() if body is not None else None,
                                     method="POST" if body is not None else "GET")
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_health_open_everything_else_needs_token(self):
        self.assertEqual(self.call("/health", token=None), (200, {"service": "geeg-swarm"}))
        self.assertEqual(self.call("/workers", token=None)[0], 401)
        self.assertEqual(self.call("/tasks", {"prompt": "x"}, token="wrong")[0], 401)

    def test_workers_hide_tokens(self):
        code, ws = self.call("/workers")
        self.assertEqual(code, 200)
        self.assertNotIn("token", ws[0])
        self.assertFalse(ws[0]["available"])

    def test_create_approve_cancel_flow(self):
        code, t = self.call("/tasks", {"prompt": "x", "needs_approval": True, "worker": "P2"})
        self.assertEqual((code, t["state"]), (201, "awaiting_approval"))
        code, t = self.call(f"/tasks/{t['id']}/approve", {})
        self.assertEqual((code, t["state"]), (200, "queued"))
        self.assertEqual(self.call(f"/tasks/{t['id']}/verify", {})[0], 409)
        code, t = self.call(f"/tasks/{t['id']}/cancel", {})
        self.assertEqual(t["state"], "cancelled")
        code, got = self.call(f"/tasks/{t['id']}")
        self.assertEqual([e["to_state"] for e in got["events"]], ["pending", "awaiting_approval", "queued", "cancelled"])

    def test_bad_requests(self):
        self.assertEqual(self.call("/tasks", {"nope": 1})[0], 400)
        self.assertEqual(self.call("/tasks", {"prompt": "x", "worker": "P99"})[0], 400)
        self.assertEqual(self.call("/tasks?state=bogus")[0], 400)
        self.assertEqual(self.call("/tasks/999")[0], 404)



class AgentHubTest(unittest.TestCase):
    def setUp(self):
        import sqlite3
        import agent_hub as ah
        self.ah = ah
        db = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        db.row_factory = sqlite3.Row
        self.w = {"id": "P2", "token": "tok", "model": "m"}
        self.hub = ah.AgentHub(db, threading.RLock(), lambda: [self.w], archive=None, rng=lambda: 0.99)

    def test_auth_submit_claim_result_and_scorecard(self):
        self.assertIsNone(self.hub.worker_for("P2", "Bearer nope"))
        self.assertEqual(self.hub.worker_for("P2", "Bearer tok")["id"], "P2")
        tid = self.hub.submit({"type": "coding", "prompt": "add two numbers"})["id"]
        t = self.hub.next_for(self.w)
        self.assertEqual((t["task"], t["template"]), (tid, "write-test-fix"))  # untried first
        self.assertEqual(self.hub.next_for(self.w), {})
        self.hub.result(self.w, {"task": tid, "ok": True, "verified": True, "seconds": 9, "result": "done"})
        self.assertEqual(self.hub.task(tid)["state"], "done")
        self.assertEqual(self.hub.scorecard()[0]["verified_rate"], 1.0)
        with self.assertRaises(ValueError):
            self.hub.submit({"type": "nope", "prompt": "x"})

    def test_prefers_verified_then_explores(self):
        for tpl, v in (("write-test-fix", 0), ("write-run", 1)):
            tid = self.hub.submit({"type": "coding", "prompt": "x"})["id"]
            self.hub.db.execute("UPDATE agent_tasks SET state='running', worker='P2', model='m', template=? "
                                "WHERE id=?", (tpl, tid))
            self.hub.result(self.w, {"task": tid, "ok": True, "verified": v, "seconds": 5})
        self.assertEqual(self.hub.choose_template("P2", "coding", "m"), "write-run")
        self.hub.rng = lambda: 0.05  # the 1-in-10 try
        self.assertEqual(self.hub.choose_template("P2", "coding", "m"), "write-test-fix")


class ForwardTest(unittest.TestCase):
    def test_relinks_only_missing_usb_workers(self):
        calls = []

        class R:
            stdout = "AAA tcp:18091 tcp:8092\n"

        def run(args, **kw):
            calls.append(args)
            return R()
        ws = [{"id": "P1", "serial": "AAA", "ip": "127.0.0.1", "port": 18091},
              {"id": "P2", "serial": "BBB", "ip": "127.0.0.1", "port": 18092},
              {"id": "P3", "serial": "CCC", "ip": "192.168.1.9", "port": 8092}]
        self.assertEqual(c.ensure_forwards(ws, run=run), ["P2"])
        fwd = [a for a in calls if "forward" in a and "--list" not in a]
        self.assertEqual(fwd, [[c.ADB, "-s", "BBB", "forward", "tcp:18092", "tcp:8092"]])
        rev = [a for a in calls if a[3:4] == ["reverse"] and "--list" not in a]
        self.assertEqual(len(rev), 2)  # both USB phones get the phone -> coordinator link

    def test_no_usb_workers_runs_nothing(self):
        self.assertEqual(c.ensure_forwards([{"id": "P3", "ip": "10.0.0.2", "port": 8092}],
                                           run=lambda *a, **k: 1 / 0), [])


class HeatTest(Base):
    def test_parse_vitals_units(self):
        self.assertEqual(c.parse_vitals("c=45300 b=312 m=812000\n"), {"cpu_c": 45.3, "batt_c": 31.2, "mem_mb": 792})
        self.assertEqual(c.parse_vitals("c=452 b=300 m=100")["cpu_c"], 45.2)  # tenths
        self.assertEqual(c.parse_vitals("c=0 b= m=4674308"), {"mem_mb": 4564})  # unreadable values left out
        self.assertEqual(c.parse_vitals(""), {})

    def test_cooling_has_hysteresis(self):
        self.assertTrue(c.is_cooling({"cpu_c": 85}, False))
        self.assertFalse(c.is_cooling({"cpu_c": 80}, False))
        self.assertTrue(c.is_cooling({"cpu_c": 80}, True))      # stays cooling until under 70
        self.assertFalse(c.is_cooling({"cpu_c": 69, "batt_c": 39}, True))
        self.assertTrue(c.is_cooling({"cpu_c": 60, "batt_c": 41}, True))   # battery must be under 40
        self.assertTrue(c.is_cooling({"batt_c": 45}, False))
        self.assertFalse(c.is_cooling({"batt_c": 44}, False))
        self.assertTrue(c.is_cooling({"cpu_c": 40, "mem_mb": 200}, False))

    def test_dispatch_skips_hot_and_prefers_coolest(self):
        now = time.time()
        for wid, cpu in (("P1", 90.0), ("P2", 60.0), ("P3", 50.0)):
            self.store.upsert_worker({"id": wid, "serial": wid, "ip": "127.0.0.1", "token": "t", "ram_gb": 6})
            self.store.mark_seen(wid, True, now=now)
            self.store.set_vitals(wid, {"cpu_c": cpu, "batt_c": 30.0, "mem_mb": 2000}, now=now)
        self.assertEqual(c.vitals_once(self.store, read=lambda s: {"cpu_c": 90.0 if s == "P1" else 50.0}),
                         {"P1": True, "P2": False, "P3": False})
        self.store.set_vitals("P2", {"cpu_c": 60.0, "mem_mb": 2000}, now=now)
        d = c.Dispatcher(self.store, fetch=lambda *a, **k: (_ for _ in ()).throw(OSError("no")))
        d.run = lambda t, w: None
        tid = self.store.add_task({"prompt": "x"})
        d.tick(now)
        self.assertEqual(self.store.get(tid)["worker"], "P3")
        tid2 = self.store.add_task({"prompt": "y"})
        d.tick(now)
        self.assertEqual(self.store.get(tid2)["worker"], "P2")  # P1 is hot, P3 busy
        tid3 = self.store.add_task({"prompt": "z"})
        d.tick(now)
        self.assertEqual(self.store.get(tid3)["state"], "queued")


class GuardsTest(unittest.TestCase):
    """Busy cap, cool-down, task-only packets, and the worker deleting a job's files."""

    def setUp(self):
        import sqlite3
        import agent_hub as ah
        self.ah = ah
        self.db = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.ws = [{"id": f"P{i}", "token": "t", "model": "m"} for i in range(1, 9)]
        self.hub = ah.AgentHub(self.db, threading.RLock(), lambda: self.ws, archive=None, rng=lambda: 0.99,
                               max_busy=5, rest_s=60)

    def test_at_most_five_busy_and_rotation(self):
        for _ in range(8):
            self.hub.submit({"type": "shell", "prompt": "true"})
        got = [w["id"] for w in self.ws if self.hub.next_for(w)]
        self.assertEqual(got, ["P1", "P2", "P3", "P4", "P5"])      # P6-P8 wait
        self.hub.result(self.ws[0], {"task": 1, "ok": True, "verified": True})
        self.assertEqual(self.hub.next_for(self.ws[0]), {})        # P1 just finished: rests
        self.assertTrue(self.hub.next_for(self.ws[5]))             # P6 gets the free slot

    def test_cooling_worker_gets_nothing(self):
        self.hub.submit({"type": "shell", "prompt": "true"})
        self.assertEqual(self.hub.next_for(dict(self.ws[0], cooling=1)), {})
        self.assertTrue(self.hub.next_for(self.ws[0]))

    def test_packet_has_no_personal_items(self):
        # personal items inside a job now refuse the whole job at the door (7.10); the packet allow-list still holds
        with self.assertRaises(ValueError):
            self.hub.submit({"type": "coding", "prompt": "sum a list", "extra": {"memory": [
                {"text": "cfg's mother's number", "tags": ["personal"]}]}})
        self.hub.submit({"type": "coding", "prompt": "sum a list", "extra": {
            "hidden_tests": "assert 1",
            "contacts": ["someone"], "n30_key": "abc",
            "files": [{"name": "data.csv", "text": "1,2"}]}})
        p = self.hub.next_for(self.ws[0])
        dump = json.dumps(p)
        for bad in ("mother", "someone", "abc", "diary", "private plan", "contacts", "n30_key"):
            self.assertNotIn(bad, dump)
        self.assertEqual(p["extra"].get("memory", []), [])
        self.assertEqual(p["extra"]["files"], [{"name": "data.csv", "text": "1,2"}])
        with self.assertRaises(ValueError):
            self.hub.submit({"type": "research", "prompt": "x", "tags": ["personal"]})

    def test_dispatcher_respects_cap(self):
        tmp = tempfile.TemporaryDirectory()
        store = c.Store(Path(tmp.name) / "s.db")
        now = time.time()
        for i in range(1, 9):
            store.upsert_worker({"id": f"P{i}", "serial": f"P{i}", "ip": "127.0.0.1", "token": "t", "ram_gb": 6})
            store.mark_seen(f"P{i}", True, now=now)
        d = c.Dispatcher(store, max_busy=5, other_busy=lambda: {"P1"})
        self.assertEqual(d.max_busy, 3)                 # GEEG_MAX_BUSY above 3 is capped at the gate's 3
        d.run = lambda t, w: None
        ids = [store.add_task({"prompt": str(i)}) for i in range(4)]
        d.tick(now)
        states = [store.get(i)["state"] for i in ids]
        self.assertEqual(states.count("assigned"), 2)   # 1 busy with an agent job + 2 = 3
        store.db.close()
        tmp.cleanup()

    def test_dispatcher_takes_a_shared_gate_lease(self):
        import waves
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = c.Store(Path(tmp.name) / "s.db")
        self.addCleanup(store.db.close)
        now, t = time.time(), [1000.0]
        for i in range(1, 9):
            store.upsert_worker({"id": f"P{i}", "serial": f"P{i}", "ip": "127.0.0.1", "token": "t", "ram_gb": 6})
            store.mark_seen(f"P{i}", True, now=now)
        g = waves.SharedGate(Path(tmp.name) / "gate", clock=lambda: t[0], heavy=lambda: False)
        for i, ph in enumerate(("P5", "P6", "P7")):     # another process (workerbake, say) holds 3 leases
            t[0] += 30
            self.assertIsNotNone(g.try_acquire(ph, "workerbake", i)[0])
        t[0] += 30
        d = c.Dispatcher(store, gate=g, fetch=lambda *a, **k: {"choices": [{"message": {"content": "ok"}}]})
        tid = store.add_task({"prompt": "x"})
        self.assertEqual(d.tick(now), [])               # in-process nothing is busy, but the gate says busy3
        self.assertEqual(store.get(tid)["state"], "queued")
        g.release("P7", "workerbake", 2)
        for th in d.tick(now):
            th.join(10)
        self.assertEqual(store.get(tid)["state"], "completed")
        held = g.leases()
        self.assertEqual(sorted(held), ["P5", "P6"])    # the dispatcher's lease went back after the answer
        log = [json.loads(x) for x in (Path(tmp.name) / "gate" / "gate.log").read_text().splitlines()]
        self.assertEqual(log[-1]["holder"], "dispatcher")

    def test_worker_deletes_job_files(self):
        import os, sys
        sys.path.insert(0, str(Path(__file__).parent / "worker-agent"))
        import agent
        tmp = tempfile.TemporaryDirectory()
        agent.WORK, agent.DB = Path(tmp.name) / "work", Path(tmp.name) / "log.db"
        agent.shell_task = lambda run, task, cwd: {"ok": True, "verified": True, "result": os.listdir(cwd)}
        task = {"task": 7, "type": "shell", "prompt": "ls", "template": "direct",
                "extra": {"files": [{"name": "in.txt", "text": "x"}]}}
        out = agent.work(task)
        self.assertNotIn("packet.json", out["result"])   # the packet stays in memory, out of the job folder
        self.assertIn("in.txt", out["result"])
        agent.finish(task, agent.WORK / "7")
        self.assertFalse((agent.WORK / "7").exists())
        db = agent.log_db()
        self.assertEqual(db.execute("SELECT COUNT(*) FROM log WHERE task=7").fetchone()[0], 1)  # the log row stays
        # ...without the job's text (H4): no prompt, no result, tool names only
        self.assertEqual(db.execute("SELECT prompt, result FROM log WHERE task=7").fetchone(), (None, None))
        db.execute("INSERT INTO log (task, prompt, result) VALUES (8, 'old text', 'old answer')")
        db.commit()
        db.close()
        db = agent.log_db()  # older rows are cleaned when the agent opens its log
        self.assertEqual(db.execute("SELECT prompt, result FROM log WHERE task=8").fetchone(), (None, None))
        db.close()
        tmp.cleanup()


class BatteryTest(Base):
    MOTO = "  status: 5\n  health: 2\n  level: 100\n  voltage: 4441\n  temperature: 275\n  Charge counter: 5008858\n  cycle count: 1\n"

    def test_parse_and_problems(self):
        b = c.parse_battery(self.MOTO)
        self.assertEqual((b["health"], b["temp_c"], b["voltage_mv"], b["cycles"]), ("GOOD", 27.5, 4441, 1))
        self.assertIsNone(c.battery_problem(b))
        self.assertEqual(c.battery_problem(dict(b, health="OVERHEAT")), "health OVERHEAT")
        self.assertEqual(c.battery_problem(dict(b, health="OVER_VOLTAGE")), "health OVER_VOLTAGE")
        self.assertIsNone(c.battery_problem(dict(b, health="DEAD")))      # worn: keeps working (cfg)
        self.assertEqual(c.battery_problem(dict(b, temp_c=50.0)), "battery 50.0 C")
        self.assertIsNone(c.battery_problem(dict(b, voltage_mv=3100)))   # low: skipped, not stopped
        self.assertEqual(c.battery_problem(dict(b, voltage_mv=4600)), "voltage 4600 mV")

    def test_low_battery_skipped_until_35_percent(self):
        self.assertTrue(c.is_low_battery({"level": 19}, False))
        self.assertFalse(c.is_low_battery({"level": 25}, False))
        self.assertTrue(c.is_low_battery({"level": 30}, True))
        self.assertFalse(c.is_low_battery({"level": 36, "batt_mv": 3800}, True))
        self.assertTrue(c.is_low_battery({"level": 100, "batt_mv": 3330}, False))   # P1's stuck gauge
        now = time.time()
        self.store.upsert_worker({"id": "P2", "serial": "P2", "ip": "127.0.0.1", "token": "t", "ram_gb": 6})
        self.store.mark_seen("P2", True, now=now)
        self.store.set_vitals("P2", {"cpu_c": 30, "batt_c": 25, "level": 3, "batt_mv": 3700}, now=now)
        w = {x["id"]: x for x in self.store.workers()}
        self.assertFalse(c.is_available(w["P2"], now))
        self.assertEqual(c.parse_vitals("c=37000 b=270 m=1000 l=55 v=3810000"),
                         {"cpu_c": 37.0, "batt_c": 27.0, "mem_mb": 0, "level": 55, "batt_mv": 3810})

    def test_light_duty_flags_battery_warming_while_idle(self):
        self.store.upsert_worker({"id": "P8", "serial": "P8", "ip": "127.0.0.1", "token": "t", "ram_gb": 6,
                                  "duty": "light"})
        stopped = []
        t0 = time.time()
        for i, temp in enumerate((30.0, 30.5, 31.5, 33.2)):
            c.vitals_once(self.store, read=lambda s, t=temp: {"cpu_c": 40, "batt_c": t}, stop=stopped.append,
                          now=t0 + 60 * i)
        self.assertEqual(stopped, ["P8"])
        self.assertIn("warming while idle", self.store.workers()[0]["battery_flag"])

    def test_light_duty_ignores_warmth_left_over_from_work(self):
        self.store.upsert_worker({"id": "P8", "serial": "P8", "ip": "127.0.0.1", "token": "t", "ram_gb": 6,
                                  "duty": "light"})
        stopped = []
        t0 = time.time()
        with mock.patch.object(c, "farm_held", return_value={"P8"}):   # an in-app run holds the phone
            c.vitals_once(self.store, read=lambda s: {"cpu_c": 60, "batt_c": 30.0}, stop=stopped.append, now=t0)
        for i, temp in enumerate((30.5, 31.5, 33.2), 1):               # it cools down and the battery warms
            c.vitals_once(self.store, read=lambda s, t=temp: {"cpu_c": 40, "batt_c": t}, stop=stopped.append,
                          now=t0 + 300 * i)
        self.assertEqual(stopped, [])
        self.assertIsNone(self.store.workers()[0]["battery_flag"])

    def test_failing_battery_stops_and_flags_worker(self):
        now = time.time()
        for wid in ("P1", "P2"):
            self.store.upsert_worker({"id": wid, "serial": wid, "ip": "127.0.0.1", "token": "t", "ram_gb": 6})
            self.store.mark_seen(wid, True, now=now)
        stopped = []
        bad = self.MOTO.replace("health: 2", "health: 3")   # OVERHEAT
        got = c.battery_once(self.store, read=lambda s: c.parse_battery(bad if s == "P2" else self.MOTO),
                             stop=stopped.append, now=now)
        self.assertEqual(got, {"P2": "health OVERHEAT"})
        self.assertEqual(stopped, ["P2"])
        w = {x["id"]: x for x in self.store.workers()}
        self.assertTrue(c.is_available(w["P1"], now))
        self.assertFalse(c.is_available(w["P2"], now))
        self.assertEqual(len(c.battery_report(self.store)), 2)


class WorkMemoryTest(unittest.TestCase):
    """Work memory: personal filter, sharing between phones through the laptop, fixes and sources reused."""

    def setUp(self):
        import sqlite3, sys
        sys.path.insert(0, str(Path(__file__).parent / "worker-agent"))
        import agent_hub as ah
        import workmem
        self.ah, self.workmem = ah, workmem
        self.tmp = tempfile.TemporaryDirectory()
        self.db = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.ws = [{"id": f"P{i}", "token": "t", "model": "m"} for i in (1, 2)]
        self.hub = ah.AgentHub(self.db, threading.RLock(), lambda: self.ws, archive=None, rng=lambda: 0.99,
                               workmem_path=Path(self.tmp.name) / "swarm.db")

    def tearDown(self):
        self.hub.wm.close()
        self.tmp.cleanup()

    def test_personal_filter(self):
        wm = self.workmem
        keep = {"kind": "fix", "text": "use sorted() before merging intervals"}
        drop = [{"kind": "note", "text": "mail cfg at someone@example.com"},
                {"kind": "note", "text": "call 555-123-4567 first"},
                {"kind": "note", "text": "lives at 12 Oak Street"},
                {"kind": "note", "text": "ask Dana about it"},
                {"kind": "fix", "text": "fine", "tags": ["personal"]},
                {"kind": "contact", "text": "not a work kind"}]
        self.assertEqual([i["text"] for i in wm.scrub([keep, *drop], deny_names=("Dana",))], [keep["text"]])
        self.hub.wm.deny = ("Dana",)
        self.hub.submit({"type": "coding", "prompt": "merge intervals"})
        self.hub.next_for(self.ws[0])
        self.hub.result(self.ws[0], {"task": 1, "ok": True, "verified": True, "memory": [keep, *drop]})
        self.assertEqual(self.hub.wm.count(), 1)

    def test_fix_learned_on_one_phone_helps_another(self):
        import sys
        import agent
        agent.CONF = {"llm": "x", "token": "t"}
        agent.WM_PATH = Path(self.tmp.name) / "phone.db"
        prompt = "Write a function roman_to_int(s) that converts a Roman numeral to an integer. Test it."
        good = "def roman_to_int(s):\n    v={'I':1,'V':5,'X':10}\n    t=0\n    for a,b in zip(s,s[1:]+' '):\n" \
               "        t += -v[a] if b in v and v[b]>v[a] else v[a]\n    return t\nassert roman_to_int('IV')==4\n"
        bad = "def roman_to_int(s):\n    v={'I':1,'V':5,'X':10}\n    return sum(v[c] for c in s)\nassert roman_to_int('IV')==4\n"
        hidden = "assert roman_to_int('IX') == 9"

        def run_job(phone, fixes_on_retry):
            calls = []

            def fake_llm(self, msgs, max_tokens=700, temperature=0.3):
                calls.append(msgs)
                knows = "-v[a]" in json.dumps(msgs)          # P1's passing code reached the prompt
                retry = len(calls) > 1 and fixes_on_retry
                return "```python\n" + (good if knows or retry else bad) + "```"
            agent.Run.llm = fake_llm
            p = self.hub.next_for(phone)
            cwd = Path(self.tmp.name) / f"w{p['task']}"
            cwd.mkdir()
            out = agent.coding(agent.Run(), p, cwd)
            self.hub.result(phone, {"task": p["task"], "ok": out["ok"], "verified": out["verified"],
                                    "memory": out.get("memory")})
            return out, len(calls)

        # P2 alone, with nothing learned yet, fails this kind of task
        self.hub.submit({"type": "coding", "prompt": prompt, "worker": "P2",
                         "extra": {"hidden_tests": hidden, "template": "write-run"}})
        out, _ = run_job(self.ws[1], fixes_on_retry=False)
        self.assertFalse(out["verified"])
        # P1 fails first, fixes it, and the fix is saved (subtract when a smaller numeral comes first)
        self.hub.submit({"type": "coding", "prompt": prompt, "worker": "P1",
                         "extra": {"hidden_tests": hidden, "template": "write-test-fix"}})
        out, n = run_job(self.ws[0], fixes_on_retry=True)
        self.assertTrue(out["verified"])
        self.assertGreater(n, 1)
        self.assertTrue(any(m["kind"] == "fix" for m in out["memory"]))
        # a practice job reads and writes no pool (design 3.8 guard 4): P2 still fails it, the pool is unchanged
        before = self.hub.wm.count()
        self.hub.submit({"type": "coding", "prompt": prompt, "worker": "P2", "lane": "practice",
                         "extra": {"hidden_tests": hidden, "template": "write-run"}})
        out, n = run_job(self.ws[1], fixes_on_retry=False)
        self.assertFalse(out["verified"])
        self.assertEqual(self.hub.wm.count(), before)
        # once P1's fix is proven for the family (a lesson arm, design steps 15 and 18), P2's real job carries it
        # and passes first time
        hid = next(i["hid"] for i in self.hub.wm.items() if i["kind"] == "fix")
        for _ in range(3):
            self.hub.wm.credit([hid], True, "m")
        self.hub.submit({"type": "coding", "prompt": prompt, "worker": "P2",
                         "extra": {"hidden_tests": hidden, "template": "write-run"}})
        out, n = run_job(self.ws[1], fixes_on_retry=False)
        self.assertTrue(out["verified"])
        self.assertEqual(n, 1)

    def test_research_is_refused_until_webgate(self):
        import agent
        agent.CONF = {"llm": "x", "token": "t"}
        self.hub.submit({"type": "research", "prompt": "When was the Cortex-A73 announced?", "worker": "P1",
                         "extra": {"template": "search-read-cite"}})
        p = self.hub.next_for(self.ws[0])
        out = agent.research(agent.Run(), p)
        self.assertEqual(out["status"], "refused")
        self.assertFalse(out["ok"] or out["verified"] or out["memory"] or out["sources"])


    def test_research_goes_through_a_webgate_lease(self):
        """Design step 14: worker_web on and the webgate up -> the packet carries a lease (job id, nonce only), the
        phone asks /evidence with it and answers citing [n]. web_real off keeps real jobs off the web."""
        import agent
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        leases, asked = [], []

        class Gate(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                leases.append((self.headers.get("Authorization"), json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                self._send({"ok": True})

            def do_GET(self):  # noqa: N802
                asked.append((self.path, self.headers.get("Authorization")))
                self._send({"text": "<<m>>[1] The Cortex-A73 was announced in May 2016.<</m>>", "sources":
                            [{"n": 1, "host": "en.wikipedia.org", "final_url": "https://en.wikipedia.org/wiki/A73"}],
                            "shape": "Answer, then [n]."})

            def _send(self, d):
                b = json.dumps(d).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def log_message(self, *a):
                pass

        srv = ThreadingHTTPServer(("127.0.0.1", 0), Gate)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (srv.shutdown(), srv.server_close()))
        url = f"http://127.0.0.1:{srv.server_address[1]}"
        tokf = Path(self.tmp.name) / "admin.token"
        tokf.write_text("A" * 32, encoding="utf-8")
        with mock.patch.object(self.ah, "WEBGATE", url), mock.patch.object(self.ah, "WEB_ADMIN_TOKEN", tokf), \
                mock.patch.object(agent, "WEBGATE", url), \
                mock.patch.object(agent.Run, "llm", return_value="May 2016 [1]"):
            agent.CONF = {"llm": "x", "token": "phone-token"}
            self.hub.settings({"worker_web": "on", "web_real": "on"})
            self.hub.submit({"type": "research", "prompt": "When was the Cortex-A73 announced?", "worker": "P1",
                             "extra": {"template": "search-read-cite"}})
            p = self.hub.next_for(self.ws[0])
            self.assertEqual(set(p["extra"]["web"]), {"job", "nonce"})
            self.assertGreaterEqual(len(p["extra"]["web"]["nonce"]), 22)
            self.assertEqual(leases[0][0], "Bearer " + "A" * 32)          # the admin token stays on the laptop
            self.assertNotIn("A" * 32, json.dumps(p))
            out = agent.research(agent.Run(), p)
            self.assertEqual((out["status"], out["check"], out["cited"]), ("done", "cited", [1]))
            self.assertEqual(asked[0][1], "Bearer phone-token")
            self.assertIn("nonce=" + p["extra"]["web"]["nonce"], asked[0][0])
            # a real job once web_real is off: no lease, refused on the phone
            self.hub.settings({"web_real": "off"})
            self.hub.submit({"type": "research", "prompt": "Who designed it?", "worker": "P1",
                             "extra": {"template": "search-read-cite"}})
            p2 = self.hub.next_for(self.ws[0])
            self.assertNotIn("web", p2["extra"])
            self.assertEqual(agent.research(agent.Run(), p2)["status"], "refused")
            self.assertEqual(len(leases), 1)


class LightDutyTest(unittest.TestCase):
    def test_light_duty_phone_rests_after_each_job(self):
        import sqlite3
        import agent_hub as ah
        db = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        db.row_factory = sqlite3.Row
        w = {"id": "P8", "token": "t", "model": "m", "duty": "light"}
        hub = ah.AgentHub(db, threading.RLock(), lambda: [w], archive=None, rng=lambda: 0.99)
        for _ in range(2):
            hub.submit({"type": "shell", "prompt": "true"})
        p = hub.next_for(w)
        hub.result(w, {"task": p["task"], "ok": True, "verified": True})
        self.assertEqual(hub.next_for(w), {})                      # resting
        hub.last_done["P8"] -= ah.LIGHT_REST_S + 1
        self.assertTrue(hub.next_for(w))
        self.assertEqual(hub.next_for(dict(w, low_batt=1, duty=None)), {})


class LessonPoolTest(unittest.TestCase):
    """The laptop's work_memory is the shared pool; each phone holds a synced copy."""

    def setUp(self):
        import sqlite3, sys
        sys.path.insert(0, str(Path(__file__).parent / "worker-agent"))
        import agent_hub as ah
        import workmem
        self.wmod = workmem
        self.tmp = tempfile.TemporaryDirectory()
        db = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        db.row_factory = sqlite3.Row
        self.ws = [{"id": f"P{i}", "token": "t", "model": "m"} for i in (1, 2)]
        self.hub = ah.AgentHub(db, threading.RLock(), lambda: self.ws, archive=None, rng=lambda: 0.99,
                               workmem_path=Path(self.tmp.name) / "pool.db")
        self.phone = {p: workmem.WorkMemory(Path(self.tmp.name) / f"{p}.db") for p in ("P1", "P2")}

    def tearDown(self):
        for m in self.phone.values():
            m.close()
        self.hub.wm.close()
        self.tmp.cleanup()

    def sync(self, pid):
        m = self.phone[pid]
        while True:
            ch = self.hub.memory_since(self.ws[int(pid[1]) - 1], m.meta("pool_ver"))
            m.apply(ch)
            if not ch["more"]:
                return

    def job(self, pid, memory=(), used=(), verified=True):
        self.hub.submit({"type": "coding", "prompt": "parse roman numerals", "worker": pid})
        w = self.ws[int(pid[1]) - 1]
        p = self.hub.next_for(w)
        self.hub.result(w, {"task": p["task"], "ok": True, "verified": verified, "memory": list(memory),
                            "used": list(used)})

    def test_lesson_from_one_phone_reaches_the_other(self):
        lesson = {"kind": "fix", "topic": "roman numerals", "text": "subtract when a smaller numeral comes first",
                  "evidence": "hidden tests"}
        self.job("P1", [lesson])
        self.sync("P2")
        got = self.phone["P2"].search("roman numerals to int", ("fix",))
        self.assertEqual([g["text"] for g in got], [lesson["text"]])
        self.assertEqual(self.phone["P2"].items()[0]["origin"], "P1")
        # P2 uses it and passes: one use and one win in the pool, synced back to P1 too
        self.job("P2", used=[got[0]["hid"]])
        self.sync("P1")
        it = self.phone["P1"].items()[0]
        self.assertEqual((int(it["uses"]), int(it["wins"])), (1, 1))

    def test_wiped_phone_is_refilled(self):
        self.job("P1", [{"kind": "pattern", "topic": "roman", "text": "def f(): pass", "evidence": "own tests"}])
        self.sync("P1")
        self.phone["P1"].close()
        (Path(self.tmp.name) / "P1.db").unlink()
        self.phone["P1"] = self.wmod.WorkMemory(Path(self.tmp.name) / "P1.db")
        self.assertEqual(self.phone["P1"].count(), 0)
        self.sync("P1")
        self.assertEqual(self.phone["P1"].count(), 1)

    def test_retired_item_disappears_from_phones(self):
        self.job("P1", [{"kind": "fix", "topic": "roman", "text": "useless advice", "evidence": "task 1"}])
        for p in ("P1", "P2"):
            self.sync(p)
        hid = self.phone["P2"].items()[0]["hid"]
        for _ in range(self.wmod.DROP_AFTER_USES):  # used 5 times, never helped
            self.job("P2", used=[hid], verified=False)
        self.assertEqual(self.hub.wm.state_for(hid, "m"), "retired")
        self.assertEqual(self.hub.wm.count(), 1)      # kept on the laptop for the rule book to read
        for p in ("P1", "P2"):
            self.sync(p)
            self.assertEqual(self.phone[p].count(), 0)

    def test_phones_never_write_rules(self):
        self.job("P1", [{"kind": "lesson", "topic": "roman", "text": "always do X", "evidence": "task 1"}])
        self.assertEqual(self.hub.wm.count(), 0)

    def test_personal_items_never_enter_or_leave_the_pool(self):
        self.job("P1", [{"kind": "note", "text": "ring 555-867-5309 about it"},
                        {"kind": "note", "text": "keep functions short"}])
        self.assertEqual(self.hub.wm.count(), 1)
        self.hub.wm.db.execute("INSERT INTO work_memory (hid, kind, ttype, topic, text, evidence, origin, uses, "
                               "wins, created, used, ver) VALUES ('x','note','','','mail a@b.com','','P9',0,0,0,0,999)")
        self.sync("P2")
        self.assertEqual([i["text"] for i in self.phone["P2"].items()], ["keep functions short"])

    def test_memory_off_packet_carries_nothing(self):
        self.job("P1", [{"kind": "fix", "topic": "roman numerals", "text": "subtract smaller", "evidence": "t"}])
        self.hub.submit({"type": "coding", "prompt": "roman numerals", "worker": "P2", "extra": {"memory_off": True}})
        p = self.hub.next_for(self.ws[1])
        self.assertNotIn("memory", p["extra"])
        self.assertTrue(p["extra"]["memory_off"])

    def test_daily_backup(self):
        self.job("P1", [{"kind": "note", "text": "keep functions short"}])
        out = self.hub.backup_memory(Path(self.tmp.name) / "archive")
        self.assertIn("keep functions short", out.read_text(encoding="utf-8"))


class TeacherTest(unittest.TestCase):
    """Teacher on the laptop: lessons into the pool, tips scored as templates, Claude falls back to local."""

    def setUp(self):
        import sqlite3, sys
        sys.path.insert(0, str(Path(__file__).parent / "worker-agent"))
        import agent_hub as ah
        import teacher
        self.ah, self.teacher = ah, teacher
        self.tmp = tempfile.TemporaryDirectory()
        import heavylock
        heavylock.LOCK = Path(self.tmp.name) / "heavy.lock"  # not the laptop's real lock
        self.db = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        self.w = {"id": "P1", "token": "t", "model": "m"}
        self.hub = ah.AgentHub(self.db, self.lock, lambda: [self.w], archive=None, rng=lambda: 0.99,
                               workmem_path=Path(self.tmp.name) / "pool.db")
        self.calls = []

    def tearDown(self):
        self.hub.wm.close()
        self.tmp.cleanup()

    def fake_post(self, helm_code):
        reply = json.dumps({"lessons": ["Subtract a numeral's value when a larger one follows it.",
                                        "Test IV, IX and XL before submitting."], "hint": "Check subtractive pairs."})

        def post(url, body, token, timeout=180):
            self.calls.append((url, body))
            if "helm" in url:
                return (helm_code, {"text": reply, "model": "opus"}) if helm_code == 200 else (helm_code, {})
            return 200, {"model": r"C:\\Models\\library\\Qwen-9B.gguf", "choices": [{"message": {"content": reply}}]}
        return post

    def failed_job(self):
        self.hub.submit({"type": "coding", "prompt": "Convert Roman numerals to int", "worker": "P1",
                         "extra": {"hidden_tests": "assert roman_to_int('IV') == 4"}})
        p = self.hub.next_for(self.w)
        self.hub.result(self.w, {"task": p["task"], "ok": True, "verified": False, "result": "AssertionError",
                                 "files": [{"name": "main.py", "text": "def roman_to_int(s): return 0"}]})
        return p["task"]

    def test_claude_lessons_go_to_pool_and_tip_becomes_template(self):
        tid = self.failed_job()
        t = self.teacher.Teacher(self.db, self.lock, mode="claude", post=self.fake_post(200))
        t_tok = self.teacher._helm_token
        self.teacher._helm_token = lambda: "x" * 30
        try:
            out = t.run_once(self.hub.wm)
        finally:
            self.teacher._helm_token = t_tok
        self.assertEqual(out, [{"task": tid, "model": "claude:opus", "lessons": 2, "hint": True}])
        self.assertEqual(self.hub.wm.count(origin="teacher:claude:opus", kind="lesson"), 2)
        # the packet the teacher saw is work only
        sent = json.dumps(self.calls[0][1])
        self.assertIn("roman_to_int", sent)
        self.assertEqual(self.calls[0][1]["caller"], "teacher")
        self.assertIn("write-test-fix+hint1", self.hub.hints("coding"))
        self.assertEqual(t.run_once(self.hub.wm), [])  # taught once

    def test_laptop_model_is_never_called_and_lessons_wait(self):
        self.failed_job()
        self.teacher._helm_token, old = (lambda: "x" * 30), self.teacher._helm_token
        try:
            for mode, fb in (("claude", "local"), ("claude", "none"), ("local", "none"), ("local", "local")):
                for code in (429, 503, 502, 404, 599):
                    self.calls.clear()
                    t = self.teacher.Teacher(self.db, self.lock, mode=mode, post=self.fake_post(code), fallback=fb)
                    out = t.run_once(self.hub.wm)
                    self.assertIn("error", out[0], (mode, fb, code))          # not taught: stays queued
                    self.assertFalse([u for u, _ in self.calls if ":8091" in u or "8091" in u], (mode, fb, code))
            self.assertEqual(self.db.execute("SELECT COUNT(*) FROM teacher_done").fetchone()[0], 0)
        finally:
            self.teacher._helm_token = old
        self.assertEqual(self.teacher.FALLBACK, "none")

    def test_daily_cap_and_off(self):
        self.failed_job()
        t = self.teacher.Teacher(self.db, self.lock, mode="claude", post=self.fake_post(200), cap=0, fallback="none")
        self.assertEqual(t.run_once(self.hub.wm)[0]["error"], "daily cap reached")
        self.assertFalse(any("helm" in u for u, _ in self.calls))
        self.assertEqual(self.teacher.Teacher(self.db, self.lock, mode="off").run_once(self.hub.wm), [])

    def handoff_stub(self, mode):
        """A stand-in for the laptop app's /handoff queue: ok | error | slow."""
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        seen = self.seen = []
        reply = json.dumps({"lessons": ["Subtract a numeral's value when a larger one follows it."],
                            "hint": "Check subtractive pairs."})

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, d):
                b = json.dumps(d).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                seen.append(("POST", self.path, body, self.headers.get("Authorization", "")))
                self._send(201, {"id": "t7", "state": "queued", "final": False})

            def do_GET(self):
                seen.append(("GET", self.path, None, ""))
                n = sum(1 for x in seen if x[0] == "GET")
                if mode == "slow" or n < 2:
                    return self._send(200, {"id": "t7", "state": f"working{n}", "final": False})
                if mode == "error":
                    return self._send(200, {"id": "t7", "state": "done", "final": True, "error": "model busy"})
                self._send(200, {"id": "t7", "state": "done", "final": True, "text": reply, "model": "laptop-9B"})
        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        return f"http://127.0.0.1:{srv.server_address[1]}/handoff"

    def test_local_teacher_goes_through_the_gated_queue(self):
        self.failed_job()
        old = self.teacher.HANDOFF_URL, self.teacher._helm_token
        self.teacher._helm_token = lambda: "x" * 30
        try:
            for mode in ("ok", "error", "slow"):
                self.teacher.HANDOFF_URL = self.handoff_stub(mode)
                tick = iter(range(0, 10000, 200))  # each clock read moves 200 s: the slow case hits the limit
                t = self.teacher.Teacher(self.db, self.lock, mode="local", wait_s=600,
                                         clock=(lambda: next(tick)) if mode == "slow" else time.time)
                self.db.execute("DELETE FROM teacher_done")
                out = t.run_once(self.hub.wm)
                post = [x for x in self.seen if x[0] == "POST"]
                self.assertEqual(len(post), 1, mode)                            # one request at a time
                self.assertEqual(post[0][1], "/handoff")
                self.assertEqual((post[0][2]["worker"], post[0][2]["source"]), ("L1", "teacher"))
                self.assertTrue(post[0][3].startswith("Bearer "))
                if mode == "ok":
                    self.assertEqual(out[0]["model"], "local:laptop-9B")
                    self.assertIn("since=working1", [x[1] for x in self.seen if x[0] == "GET"][-1])
                else:
                    self.assertIn("error", out[0], mode)                       # not taught: waits for later
                    self.assertEqual(self.db.execute("SELECT COUNT(*) FROM teacher_done").fetchone()[0], 0)
        finally:
            self.teacher.HANDOFF_URL, self.teacher._helm_token = old
        self.assertTrue(self.teacher.HANDOFF_URL.startswith("http://127.0.0.1:8770/"))

    def test_no_swarm_code_names_the_laptop_model_port(self):
        import re
        import subprocess
        here = Path(__file__).resolve().parent
        files = subprocess.run(["git", "ls-files", "*.py", "*.pyw", "*.sh", "*.json"], cwd=here, capture_output=True,
                               text=True).stdout.split()
        refuses = {"sandbox.py",   # names :8091 only in the list of live ports it refuses to touch
                   "teacher2.py",  # names :8091 only as FORBIDDEN_PORT, the port it refuses
                   "split/adapters.py",   # names it only as the one port every adapter refuses
                   # the laptop app's own gate (laptop line): the only code allowed to reach :8091
                   "chat.py", "l1ctl.py", "laptop_app.py"}
        hits = [f for f in files if not Path(f).name.startswith("test_") and Path(f).name not in refuses
                and f not in refuses
                and re.search(r"(?<![0-9a-fA-F])8091(?![0-9a-fA-F])", (here / f).read_text(encoding="utf-8", errors="replace"))]
        self.assertEqual(hits, [])

    def test_hint_template_reaches_phone_as_base_template_plus_tip(self):
        self.teacher.Teacher(self.db, self.lock, mode="off")
        self.db.execute("INSERT INTO template_hints (ttype, text, model, task, at) VALUES ('coding','Check edge cases','m',1,0)")
        self.hub.submit({"type": "coding", "prompt": "x", "extra": {}})
        self.hub.rng = lambda: 0.0  # explore
        for t in self.ah.TEMPLATES["coding"]:
            self.db.execute("INSERT INTO agent_logs (worker, type, model, template, verified, seconds) "
                            "VALUES ('P1','coding','m',?,1,10)", (t,))
        p = self.hub.next_for(self.w)
        self.assertEqual(p["template"], "write-test-fix")
        self.assertEqual(p["extra"]["hint"], "Check edge cases")

    def test_phones_never_call_claude(self):
        src = (Path(__file__).parent / "worker-agent" / "agent.py").read_text(encoding="utf-8")
        self.assertNotIn("helm", src)
        self.assertNotIn("anthropic", src.lower())


class CheckTest(unittest.TestCase):
    """Phones as checkers: code checks first, then a strict JSON judge; never the producer."""

    def setUp(self):
        import sys
        sys.path.insert(0, str(Path(__file__).parent / "worker-agent"))
        import agent
        agent.CONF = {"llm": "x", "token": "t"}
        self.agent = agent
        self.tmp = tempfile.TemporaryDirectory()
        self.cwd = Path(self.tmp.name)
        self.judged = []

    def tearDown(self):
        self.tmp.cleanup()

    def run_check(self, c, judge_reply='{"pass": true, "reason": "ok"}'):
        def fake(body, timeout=900, wait_s=600):
            self.judged.append(body)
            return {"choices": [{"message": {"content": judge_reply}}]}
        real = self.agent.llm_post
        self.addCleanup(setattr, self.agent, "llm_post", real)   # put it back: later test files use the real one
        self.agent.llm_post = fake
        return self.agent.check(self.agent.Run(), {"prompt": "task", "extra": {"check": c}}, self.cwd)

    def test_wrong_number_caught_without_a_model(self):
        out = self.run_check({"answer": "12 * 17 = 214", "numbers": [{"expr": "12*17", "value": 214}]})
        self.assertIs(out["verdict"], False)
        self.assertEqual(self.judged, [])

    def test_failing_test_caught_without_a_model(self):
        out = self.run_check({"answer": "x", "code": "def add(a, b):\n    return a - b\nassert add(1,1)==0\n",
                              "tests": "assert add(2, 3) == 5"})
        self.assertIs(out["verdict"], False)
        self.assertEqual(out["checks"][0]["name"], "tests")
        self.assertEqual(self.judged, [])

    def test_quote_schema_and_judge(self):
        out = self.run_check({"answer": '{"year": 2016}', "schema": {"type": "object", "required": ["year"],
                              "properties": {"year": {"type": "integer"}}},
                              "quotes": ["announced in  2016"], "source_text": "The core was Announced in 2016 by Arm."})
        self.assertIs(out["verdict"], True)
        self.assertEqual([c["name"] for c in out["checks"]], ["quote", "schema", "judge"])
        body = self.judged[0]
        self.assertEqual(body["max_tokens"], 120)
        self.assertFalse(body["chat_template_kwargs"]["enable_thinking"])
        self.assertIn("schema", body["response_format"])
        self.assertIs(self.run_check({"answer": "[]", "schema": {"type": "object"}})["verdict"], False)

    def test_malformed_judge_is_no_verdict(self):
        for reply in ("PASS", '{"pass": "yes", "reason": "x"}', '{"reason": "x"}', "", '{"pass": true}'):
            out = self.run_check({"answer": "fine"}, judge_reply=reply)
            self.assertIsNone(out["verdict"], reply)
            self.assertFalse(out["verified"])

    def test_checker_is_never_the_producer_and_prefers_another_family(self):
        now = time.time()
        ws = [{"id": f"P{i}", "healthy": 1, "last_seen": now, "model": m, "ram_gb": r}
              for i, m, r in ((1, "Qwen3.5-4B", 8), (2, "Qwen3.5-2B", 6), (3, "gemma-4-E2B", 4))]
        self.assertEqual(c.pick_checker(ws, "P1", "Qwen3.5-4B", now)["id"], "P3")
        self.assertEqual(c.pick_checker(ws, "P3", "gemma-4-E2B", now)["id"], "P1")
        self.assertEqual(c.pick_checker(ws[:1], "P1", None, now), None)
        for _ in range(3):
            self.assertNotEqual(c.pick_checker(ws, "P2", None, now)["id"], "P2")

    def test_hub_check_round_trip(self):
        import sqlite3
        import agent_hub as ah
        db = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        db.row_factory = sqlite3.Row
        w = {"id": "P2", "token": "t", "model": "m"}
        hub = ah.AgentHub(db, threading.RLock(), lambda: [w], archive=None, rng=lambda: 0.99)

        def phone():
            for _ in range(50):
                p = hub.next_for(w)
                if p:
                    self.assertEqual(p["type"], "check")
                    out = self.agent.check(self.agent.Run(), p, self.cwd)
                    hub.result(w, {"task": p["task"], **out})
                    return
                time.sleep(0.05)
        th = threading.Thread(target=phone)
        th.start()
        got = hub.check({"task": "what is 6*7", "answer": "42", "numbers": [{"expr": "6*7", "value": 41}]}, "P2",
                        timeout=10, poll=0.05)
        th.join()
        self.assertEqual((got["pass"], got["checker"]), (False, "P2"))
        with self.assertRaises(ValueError):
            hub.check({"answer": "x"}, "P2")


class TidyCodeTest(unittest.TestCase):
    def test_curly_quotes_and_mid_file_errors_keep_the_code(self):
        import sys
        sys.path.insert(0, str(Path(__file__).parent / "worker-agent"))
        import agent
        code = "def fizzbuzz(n):\n    return [\u2019x\u2019]\nassert fizzbuzz(1)\n"
        self.assertIn("def fizzbuzz", agent.tidy_code(code))
        self.assertIn("'x'", agent.tidy_code(code))
        broken = "def f(:\n    pass\n" + "x = 1\n" * 10
        self.assertEqual(agent.tidy_code(broken), broken)              # not cut down to nothing
        self.assertEqual(agent.tidy_code("def f():\n    return 1\nx = (\n"), "def f():\n    return 1")


class LanesTest(unittest.TestCase):
    """Real jobs first and only to phones that proved the kind; practice when idle; overnight; shadow."""

    def setUp(self):
        import sqlite3
        import agent_hub as ah
        self.ah = ah
        self.db = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.ws = [{"id": f"P{i}", "token": "t", "model": "m"} for i in (1, 2)]
        self.hub = ah.AgentHub(self.db, threading.RLock(), lambda: self.ws, archive=None, rng=lambda: 0.99)

    def log(self, wid, ttype, verified, n):
        for _ in range(n):
            self.db.execute("INSERT INTO agent_logs (worker, type, verified, seconds) VALUES (?,?,?,10)",
                            (wid, ttype, int(verified)))

    def test_real_jobs_go_to_proven_phones_only(self):
        self.log("P1", "coding", True, 3)
        self.log("P2", "coding", False, 3)
        self.assertTrue([p for p in self.hub.proven() if p["worker"] == "P1"][0]["proven"])
        self.hub.submit({"type": "coding", "prompt": "x"})
        self.assertEqual(self.hub.next_for(self.ws[1]), {})          # P2 hasn't proven coding
        self.assertEqual(self.hub.next_for(self.ws[0])["lane"], "real")
        self.hub.submit({"type": "research", "prompt": "y"})         # nobody proven: anyone may take it
        self.assertTrue(self.hub.next_for(self.ws[1]))

    def test_practice_only_when_idle_and_stops_for_real_work(self):
        suite = {"coding": [{"name": "c1", "prompt": "write f", "hidden": "assert 1"}],
                 "reasoning": [{"name": "r1", "prompt": "what is 6 times 7", "answer": 42}]}
        ok = lambda w, now: True  # noqa: E731
        self.assertEqual(self.hub.settings()["practice"], "off")                       # off by default
        self.assertEqual(self.hub.practice_once(self.ws, suite, available=ok), [])
        self.hub.settings({"practice": "on"})
        self.hub.submit({"type": "shell", "prompt": "true"})
        self.assertEqual(self.hub.practice_once(self.ws, suite, available=ok), [])   # real work waiting
        self.hub.next_for(self.ws[0])
        ids = self.hub.practice_once(self.ws, suite, available=ok)
        self.assertEqual(len(ids), 1)                                                  # P1 is busy
        p = self.hub.next_for(self.ws[1])
        self.assertEqual((p["lane"], p["task"]), ("practice", ids[0]))
        self.assertNotIn("hidden_tests", p["extra"])                                   # never copied (guard 3)
        self.assertTrue(p["extra"]["memory_off"])                                      # guard 4
        self.hub.max_busy = 2
        self.hub.submit({"type": "shell", "prompt": "urgent"})       # all slots busy: the practice job stops
        self.assertEqual(self.hub.still(self.ws[1], ids[0]), {"go": False, "note": []})
        self.hub.settings({"practice": "off"})
        self.assertEqual(self.hub.practice_once(self.ws, suite, available=ok), [])
        with self.assertRaises(ValueError):
            self.hub.settings({"quiet_hours": "late"})

    def test_overnight_waits_for_its_window(self):
        self.hub.settings({"overnight_hours": ""})
        self.hub.submit({"type": "shell", "prompt": "long job", "lane": "overnight"})
        self.assertEqual(self.hub.next_for(self.ws[0]), {})
        h = time.localtime().tm_hour
        self.hub.settings({"overnight_hours": f"{h}-{(h + 1) % 24}"})
        self.assertEqual(self.hub.next_for(self.ws[0])["lane"], "overnight")
        self.assertTrue(self.ah.in_window("23-7", time.mktime((2026, 1, 1, 2, 0, 0, 0, 0, -1))))
        self.assertFalse(self.ah.in_window("23-7", time.mktime((2026, 1, 1, 12, 0, 0, 0, 0, -1))))

    def test_shadow_job_with_personal_content_is_refused(self):
        for bad in ({"prompt": "email cfg@example.com the plan"}, {"prompt": "x", "extra": {"tags": ["personal"]}},
                    {"prompt": "call 555-123-4567"}):
            with self.assertRaises(ValueError):
                self.hub.submit({"type": "shadow", "kind": "research", **bad})
        tid = self.hub.submit({"type": "shadow", "kind": "research", "prompt": "When was Cortex-A73 announced?"})["id"]
        p = self.hub.next_for(self.ws[0])
        self.assertEqual((p["task"], p["lane"], p["type"]), (tid, "shadow", "research"))


class ContextJobTest(unittest.TestCase):
    """POST /jobs: context by fingerprint, cached work items, 409 missing, 422 personal."""

    def setUp(self):
        import sqlite3, sys
        sys.path.insert(0, str(Path(__file__).parent / "worker-agent"))
        import agent_hub as ah
        import ctxjobs
        import agent
        self.cj, self.agent = ctxjobs, agent
        self.tmp = tempfile.TemporaryDirectory()
        db = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        db.row_factory = sqlite3.Row
        self.ws = [{"id": f"P{i}", "token": "t", "model": "m"} for i in (1, 2)]
        self.hub = ah.AgentHub(db, threading.RLock(), lambda: self.ws, archive=None, rng=lambda: 0.99,
                               workmem_path=Path(self.tmp.name) / "pool.db")
        agent.CONF = {"llm": "x", "token": "t"}
        self.prompts = []

        def fake(body, timeout=900, wait_s=600):
            self.prompts.append(body)
            return {"choices": [{"message": {"content": "done"}}], "timings": {"cache_n": 300, "prompt_n": 100}}
        self.addCleanup(setattr, agent, "llm_post", agent.llm_post)
        agent.llm_post = fake

    def tearDown(self):
        self.hub.wm.close()
        self.tmp.cleanup()

    def block(self, kind, text):
        return {"h": self.cj.fingerprint(text), "kind": kind, "text": text}

    def run_on(self, pid, body):
        self.agent.CTX_CACHE = Path(self.tmp.name) / f"{pid}-ctx.db"
        tid = self.hub.job(dict(body, worker=pid), wait=False)["job"]
        w = self.ws[int(pid[1]) - 1]
        p = self.hub.next_for(w)
        self.assertEqual(p["task"], tid)
        out = self.agent.part(self.agent.Run(), p)
        self.hub.result(w, {"task": tid, **out})
        with self.hub.lock:
            st = self.hub.db.execute("SELECT bytes_sent, bytes_referenced FROM ctx_stats WHERE task=?", (tid,)).fetchone()
        return p, st

    def test_fingerprint_normalises(self):
        self.assertEqual(self.cj.fingerprint("a  \r\nb\n\n"), self.cj.fingerprint("a\nb"))
        self.assertRegex(self.cj.fingerprint("x"), r"^[0-9a-f]{64}$")

    def test_repeated_job_resends_under_20_percent(self):
        items = [self.block("work_item", f"[fix] lesson {i}: " + "use sorted() before merging. " * 40) for i in range(4)]
        ctx = [self.block("playbook", "Write clean Python."), self.block("task", "Build a CSV merger.")] + \
            sorted(items, key=lambda b: b["h"])
        _, first = self.run_on("P1", {"kind": "code", "text": "part 1: read the files", "context": ctx,
                                       "add_memory": False})
        self.assertEqual(first[1], 0)                              # everything travelled the first time
        again = [{"h": b["h"]} for b in ctx]                       # the sender now sends hashes only
        p, second = self.run_on("P1", {"kind": "code", "text": "part 2: merge rows", "context": again,
                                        "add_memory": False})
        self.assertLess(second[0], 0.2 * (second[0] + second[1]))  # resent share, same definition as ctxsend
        self.assertTrue(all(set(b) == {"h"} for b in p["extra"]["context"] if b.get("kind", "work_item") == "work_item"
                            and "text" not in b))
        # the prompt is the same prefix both times: blocks in order, the fixed separator, the part text last
        u1, u2 = self.prompts[0]["messages"][1]["content"], self.prompts[1]["messages"][1]["content"]
        prefix = self.cj.SEP.join(self.cj.normalise(b["text"]) for b in ctx)
        self.assertTrue(u1.startswith(prefix) and u2.startswith(prefix))
        self.assertTrue(u2.endswith(self.cj.SEP + "part 2: merge rows"))
        self.assertTrue(self.prompts[1]["cache_prompt"])
        self.assertEqual(self.prompts[0]["messages"][0], self.prompts[1]["messages"][0])

    def test_job_id_aliases(self):
        r = self.hub.job({"kind": "chat", "text": "hi", "add_memory": False}, wait=False)
        self.assertEqual(r["job"], r["id"])
        self.assertEqual(r["job"], r["job_id"])
        t = self.hub.task(r["job"])
        self.assertEqual((t["id"], t["job"], t["job_id"]), (r["job"],) * 3)

    def test_unknown_hash_is_409_and_personal_is_422(self):
        with self.assertRaises(self.cj.Reject) as e:
            self.hub.job({"kind": "code", "text": "x", "context": [{"h": "a" * 64}]}, wait=False)
        self.assertEqual((e.exception.code, e.exception.body), (409, {"missing": ["a" * 64]}))
        with self.assertRaises(self.cj.Reject) as e:
            self.hub.job({"kind": "code", "text": "x", "context": [self.block("file", "mail me: cfg@example.com")]},
                         wait=False)
        self.assertEqual(e.exception.code, 422)
        with self.assertRaises(self.cj.Reject) as e:
            self.hub.job({"kind": "code", "text": "x", "context": [{"h": "b" * 64, "text": "not matching"}]}, wait=False)
        self.assertEqual(e.exception.code, 400)
        with self.assertRaises(self.cj.Reject) as e:
            self.hub.job({"kind": "code", "text": "x", "context": [self.block("task", "x"), {"h": "c" * 64}]},
                         wait=False)
        self.assertEqual(e.exception.body["missing"], ["c" * 64])

    def test_phone_reuses_another_phones_fix(self):
        self.hub.wm.add([{"kind": "fix", "ttype": "coding", "topic": "csv merge",
                          "text": "Merging CSV rows: sort by the key column first, then group.", "evidence": "t"}], "P1")
        self.run_on("P2", {"kind": "code", "text": "merge the CSV rows by key", "context": [], "lane": "practice"})
        self.assertIn("sort by the key column first", self.prompts[0]["messages"][1]["content"])
        # still on trial: a real part does not carry it
        self.run_on("P2", {"kind": "code", "text": "merge the CSV rows by key again", "context": []})
        self.assertNotIn("sort by the key column first", self.prompts[1]["messages"][1]["content"])
        # ...and the laptop's rule book reads it as a trial rule
        self.assertEqual([i["state"] for i in self.hub.pool_view()], ["trial"])

    def test_part_credits_pool_items_and_outcome_wins(self):
        self.hub.wm.add([{"kind": "fix", "ttype": "coding", "topic": "csv merge",
                          "text": "Merging CSV rows: sort by the key column first, then group.", "evidence": "t",
                          "state": "proven"}], "laptop:rulebook")
        hid = self.hub.wm.items()[0]["hid"]
        p, _ = self.run_on("P2", {"kind": "code", "text": "merge the CSV rows by key", "context": []})
        it = {i["hid"]: i for i in self.hub.wm.items()}[hid]
        self.assertEqual((int(it["uses"]), int(it["wins"])), (1, 0))   # used on real work (H17)
        self.assertEqual(self.hub.job_outcome(p["task"], True)["credited"], 1)
        self.assertEqual(self.hub.job_outcome(p["task"], True)["credited"], 0)  # once only
        it = {i["hid"]: i for i in self.hub.wm.items()}[hid]
        self.assertEqual(int(it["wins"]), 1)
        st = self.hub.ctx.stats(p["task"])
        self.assertEqual((st["cached_tokens"], st["new_prompt_tokens"], st["cached_share"]), (300, 100, 0.75))

    def test_lost_block_is_resent_in_full(self):
        item = self.block("work_item", "[lesson] keep functions small")
        self.run_on("P1", {"kind": "chat", "text": "hi", "context": [item], "add_memory": False})
        (Path(self.tmp.name) / "P1-ctx.db").unlink()             # phone cache wiped
        tid = self.hub.job({"kind": "chat", "text": "again", "context": [{"h": item["h"]}], "worker": "P1",
                            "add_memory": False}, wait=False)["job"]
        p = self.hub.next_for(self.ws[0])
        out = self.agent.part(self.agent.Run(), p)
        self.assertEqual(out["ctx_missing"], [item["h"]])
        self.hub.result(self.ws[0], {"task": tid, **out})
        p = self.hub.next_for(self.ws[0])
        self.assertEqual(p["extra"]["context"][0]["text"], item["text"])


class PoolStatesTest(unittest.TestCase):
    """7.9: trial -> proven -> retired per model family; real work gets proven items only."""

    def setUp(self):
        import sqlite3
        import agent_hub as ah
        self.ah = ah
        self.tmp = tempfile.TemporaryDirectory()
        db = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        db.row_factory = sqlite3.Row
        self.ws = [{"id": "P1", "token": "t", "model": "Huihui-Qwen3.5-2B.gguf"},
                   {"id": "P2", "token": "t", "model": "gemma-4-E2B.gguf"}]
        self.hub = ah.AgentHub(db, threading.RLock(), lambda: self.ws, archive=None, rng=lambda: 0.99,
                               workmem_path=Path(self.tmp.name) / "pool.db")

    def tearDown(self):
        self.hub.wm.close()
        self.tmp.cleanup()

    def tried(self, w, passed):
        """A trial lesson tried on this phone's family (practice no longer carries the pool, design 3.8 guard 4;
        trial lessons get their uses from lesson arms later): the hub's credit rule, called directly."""
        items = [i["hid"] for i in self.hub.wm.items() if self.hub.wm.state_for(i["hid"], self.ah.model_family(w["model"]))
                 == "trial"]
        self.hub.wm.credit(items, bool(passed), self.ah.model_family(w["model"]))
        return items

    def test_practice_job_carries_no_pool_and_changes_nothing(self):
        self.hub.pool_push([{"kind": "lesson", "ttype": "reasoning", "topic": "pencils dollars",
                             "text": "Divide the money by the price of one pencil.", "evidence": "seed"}])
        hid = self.hub.wm.items()[0]["hid"]
        self.assertEqual(self.graded(self.ws[0], "practice", True), [])
        self.assertEqual(self.hub.wm.families(hid), {})

    def graded(self, w, lane, passed):
        """A graded reasoning job (known answer) on this phone; returns the pool items its packet carried."""
        self.hub.submit({"type": "reasoning", "prompt": "How many pencils for 2.80 dollars at 0.40 each?",
                         "worker": w["id"], "lane": lane, "extra": {"expect": {"answer": 7, "label": "ANSWER"}}})
        p = self.hub.next_for(w)
        used = [m["hid"] for m in p["extra"].get("memory", [])]
        self.hub.result(w, {"task": p["task"], "ok": True, "result": "ANSWER: " + ("7" if passed else "9"),
                            "used": used})
        return used

    def test_bad_lesson_retired_within_5_uses_per_family_and_never_in_real_work(self):
        r = self.hub.pool_push([{"kind": "lesson", "ttype": "reasoning", "topic": "pencils dollars",
                                 "text": "For pencils and dollars always add the two numbers.", "evidence": "seed"}])
        self.assertEqual(r["added"], 1)
        hid = self.hub.wm.items()[0]["hid"]
        for w in self.ws:
            self.assertEqual(self.graded(w, "real", True), [])            # trial: not on real work
            n = 0
            while self.tried(w, False):                                    # a trial use; it hurts
                n += 1
                self.assertLessEqual(n, 5)
            fam = self.ah.model_family(w["model"])
            self.assertEqual(self.hub.wm.state_for(hid, fam), "retired")
            self.assertEqual(self.hub.wm.families(hid)[fam]["hurt"], n)
            self.assertEqual(self.graded(w, "real", True), [])            # and never in later real work
        self.assertEqual(self.hub.wm.overall(hid), "retired")              # retired in every family tried

    def test_helpful_lesson_is_proven_for_its_family_only(self):
        self.hub.pool_push([{"kind": "lesson", "ttype": "reasoning", "topic": "pencils dollars",
                             "text": "Divide the money by the price of one pencil.", "evidence": "seed"}])
        hid = self.hub.wm.items()[0]["hid"]
        qwen, gemma = self.ws
        self.tried(qwen, True)
        self.tried(qwen, True)
        self.assertEqual(self.hub.wm.state_for(hid, "qwen"), "proven")
        self.assertEqual(self.graded(qwen, "real", True), [hid])           # proven: now on real work for qwen
        self.assertEqual(self.graded(gemma, "real", True), [])             # not yet for gemma
        pool = self.hub.pool_view()
        self.assertEqual((pool[0]["state"], pool[0]["family_states"]["qwen"]), ("proven", "proven"))

    def test_part_outcome_counts_hurt(self):
        self.hub.pool_push([{"kind": "fix", "ttype": "coding", "topic": "csv merge", "state": "proven",
                             "text": "Merging CSV rows: sort by the key column first.", "evidence": "seed"}])
        hid = self.hub.wm.items()[0]["hid"]
        tid = self.hub.job({"kind": "code", "text": "merge the CSV rows by key", "worker": "P1"}, wait=False)["job"]
        p = self.hub.next_for(self.ws[0])
        self.hub.result(self.ws[0], {"task": p["task"], "ok": True, "result": "code"})
        self.hub.job_outcome(tid, False)
        self.assertEqual(self.hub.wm.families(hid)["qwen"], {"uses": 1, "helped": 0, "hurt": 1})

    def test_scope_and_rule_book_push(self):
        r = self.hub.pool_push([
            {"kind": "lesson", "ttype": "reasoning", "topic": "pencils", "text": "Pencils: divide money by price.",
             "state": "proven", "scope": "device:P2"},
            {"kind": "lesson", "ttype": "reasoning", "topic": "pencils", "text": "Pencils from my chat.",
             "source": "cfg:chat", "state": "proven"}])
        self.assertEqual((r["added"], len(r["refused"])), (1, 1))
        self.assertEqual(self.graded(self.ws[0], "real", True), [])        # P1 is out of scope
        self.assertEqual(len(self.graded(self.ws[1], "real", True)), 1)    # P2 gets it
        self.assertEqual([i["hid"] for i in self.hub.memory_since(self.ws[0], 0)["items"]], [])


if __name__ == "__main__":
    unittest.main()
