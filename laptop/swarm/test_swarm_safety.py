"""Step 1 of docs/SWARM_WORKER_DESIGN.md (section 8): the safety core.

Held-out and select guards 1 to 6 (3.8), the privacy gate on the teacher's Claude path, waves.SharedGate with leases
(3.12) across two processes plus the hub on a fake clock, MAX_BUSY 3, practice off, the admin token on
/agent/settings, the switch registry and its COMMANDS.md section, autoloop YES_KINDS. No network (local loopback only
for the coordinator's handler), temp folders only.
"""
import json
import os
import random
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "worker-agent"))

import agent_hub as ah  # noqa: E402
import switches  # noqa: E402
import teacher  # noqa: E402
import waves  # noqa: E402
from split import heldout  # noqa: E402

HELD_PROMPT = "Return the sum of the squares of the odd numbers in the list xs, in one pass."
SELECT_PROMPT = "Count the vowels in the word s and return the count as an integer value."
TRAIN_PROMPT = "Write add(a, b) that returns a plus b."


def make_bank(root: Path) -> Path:
    bank = root / "bank"
    (bank / "worker").mkdir(parents=True)
    (bank / "worker" / "heldout.ids").write_text("w-held-1\n", encoding="utf-8")
    (bank / "worker" / "select.ids").write_text("w-sel-1\n", encoding="utf-8")
    cases = [{"id": "w-held-1", "split": "train", "prompt": HELD_PROMPT},      # the body lies: the ids file wins
             {"id": "w-sel-1", "prompt": SELECT_PROMPT},
             {"id": "w-train-1", "split": "train", "prompt": TRAIN_PROMPT}]
    (bank / "worker" / "code.jsonl").write_text("".join(json.dumps(c) + "\n" for c in cases), encoding="utf-8")
    return bank


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="geeg-step1-"))
        self.bank = make_bank(self.tmp)
        self.guard = heldout.Guard(self.bank, evalloop_root=self.tmp / "nowhere")
        self.db = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        self.ws = [{"id": f"P{i}", "token": f"tok-P{i}-" + "x" * 20, "model": "qwen-2b"} for i in range(1, 9)]
        self.hub = ah.AgentHub(self.db, self.lock, lambda: self.ws, archive=None, rng=lambda: 0.99,
                               workmem_path=self.tmp / "pool.db", guard=self.guard, rest_s=0)

    def tearDown(self):
        if self.hub.wm:
            self.hub.wm.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def job(self, case, prompt, worker="P3", lane="real", **extra):
        tid = self.hub.submit({"type": "coding", "prompt": prompt, "worker": worker, "lane": lane,
                               "extra": dict({"case": case, "hidden_tests": "assert True"}, **extra)})["id"]
        w = next(x for x in self.ws if x["id"] == worker)
        p = self.hub.next_for(w)
        self.assertEqual(p.get("task"), tid)
        return w, p


class HeldoutGuardTest(Base):
    def test_ids_files_win_and_select_is_protected(self):
        g = self.guard
        self.assertEqual(g.split({"id": "w-held-1", "split": "train"}), "heldout")
        self.assertEqual(g.split({"case": "w-sel-1", "split": "train"}), "select")
        self.assertEqual(g.split({"case": "w-train-1"}), "train")
        self.assertEqual(g.split({"case": "x", "split": "select"}), "select")       # a body may only add protection
        self.assertTrue(g.leaks("blah " + HELD_PROMPT[5:40] + " blah"))
        self.assertFalse(g.leaks(TRAIN_PROMPT))
        self.assertEqual(g.scrub_lines("ok w-held-1 failed\nfine\n" + SELECT_PROMPT), "fine")

    def test_every_heldout_and_select_id_gives_zero_teacher_packets(self):
        rows = []
        for case, prompt in (("w-held-1", HELD_PROMPT), ("w-sel-1", SELECT_PROMPT), ("w-train-1", TRAIN_PROMPT)):
            w, p = self.job(case, prompt)
            # the phone's result claims train: ignored, the hub's own record decides
            self.hub.result(w, {"task": p["task"], "ok": True, "verified": False, "result": "AssertionError",
                                "split": "train"})
            rows.append(p["task"])
        t = teacher.Teacher(self.db, self.lock, mode="claude", post=lambda *a, **k: (500, {}), guard=self.guard)
        waiting = [x["id"] for x in t.waiting(limit=10)]
        self.assertEqual(waiting, [rows[2]])                                       # train only
        for tid in rows[:2]:
            row = dict(self.db.execute("SELECT * FROM agent_tasks WHERE id=?", (tid,)).fetchone())
            with self.assertRaises(teacher.Refused):
                t.packet(dict(row, seconds=1))
        # an id listed in heldout.ids after the job ran is still refused (looked up again at use)
        w, p = self.job("w-late", "Write mul(a, b) that returns a times b.")
        self.hub.result(w, {"task": p["task"], "ok": True, "verified": False, "result": "x"})
        (self.bank / "worker" / "heldout.ids").write_text("w-held-1\nw-late\n", encoding="utf-8")
        self.guard.refresh()
        self.assertNotIn(p["task"], [x["id"] for x in t.waiting(limit=10)])

    def test_split_checks_every_id_key(self):
        g = heldout.Guard(held={"H1"}, select={"S1"}, texts=[])
        self.assertEqual(g.split({"id": "job-7", "case": "H1"}), "heldout")      # an unrelated id hides nothing
        self.assertEqual(g.split({"case": "x", "case_id": "H1"}), "heldout")
        self.assertEqual(g.split({"id": "S1", "suite": "H1"}), "heldout")         # the strongest wins
        self.assertEqual(g.split({"id": "job-7", "suite": "S1"}), "select")
        self.assertEqual(g.split({"id": "job-7", "case": "x"}), "train")

    def test_heldout_ids_written_after_the_hub_started(self):
        # the hub's own (lazily built, cached) guard, no refresh() anywhere: the file change is seen at use
        tid = self.hub.submit({"type": "coding", "prompt": "Write mul(a, b).", "worker": "P3",
                               "extra": {"case": "code.func-0001", "hidden_tests": "assert True"}})["id"]
        row = dict(self.db.execute("SELECT * FROM agent_tasks WHERE id=?", (tid,)).fetchone())
        self.assertEqual((self.hub.split_of(row), self.hub.no_memory(row)), ("train", None))
        t = teacher.Teacher(self.db, self.lock, mode="claude", post=lambda *a, **k: (500, {}), guard=self.guard)
        w = self.ws[2]
        p = self.hub.next_for(w)
        self.hub.result(w, {"task": p["task"], "ok": True, "verified": False, "result": "x"})
        self.assertIn(tid, [x["id"] for x in t.waiting(limit=10)])
        (self.bank / "worker" / "heldout.ids").write_text("w-held-1\ncode.func-0001\n", encoding="utf-8")
        row = dict(self.db.execute("SELECT * FROM agent_tasks WHERE id=?", (tid,)).fetchone())
        self.assertEqual((self.hub.split_of(row), self.hub.no_memory(row)), ("heldout", "heldout"))
        self.assertNotIn(tid, [x["id"] for x in t.waiting(limit=10)])          # teacher v1 sees it too
        self.assertEqual(sum(r["runs"] for r in self.hub.scorecard()), 0)       # train_task_sql: stored split synced
        self.assertEqual(self.db.execute("SELECT split FROM agent_tasks WHERE id=?", (tid,)).fetchone()[0], "heldout")
        new = self.hub.submit({"type": "coding", "prompt": "Write mul(a, b).", "worker": "P3",
                               "extra": {"case": "code.func-0001"}})["id"]
        self.assertEqual(self.db.execute("SELECT split FROM agent_tasks WHERE id=?", (new,)).fetchone()[0], "heldout")
        # select.ids written later: same
        (self.bank / "worker" / "select.ids").write_text("w-sel-1\ncode.func-0002\n", encoding="utf-8")
        self.assertEqual(self.hub.split_of({"extra": json.dumps({"case": "code.func-0002"})}), "select")

    def test_packet_with_a_run_of_a_heldout_prompt_is_refused(self):
        w, p = self.job("w-train-1", TRAIN_PROMPT)
        self.hub.result(w, {"task": p["task"], "ok": True, "verified": False,
                            "result": "I recalled: " + HELD_PROMPT})
        t = teacher.Teacher(self.db, self.lock, mode="claude", post=lambda *a, **k: (500, {}), guard=self.guard)
        sent = []
        t.post = lambda url, body, tok, timeout=180: (sent.append(body), (200, {"text": "{}"}))[1]
        old = teacher._helm_token
        teacher._helm_token = lambda: "x" * 30
        try:
            out = t.run_once(self.hub.wm)
        finally:
            teacher._helm_token = old
        self.assertIn("refused", out[0])
        self.assertEqual(sent, [])

    def test_heldout_result_with_memory_leaves_pool_unchanged(self):
        for lane, case, prompt in (("real", "w-held-1", HELD_PROMPT), ("real", "w-sel-1", SELECT_PROMPT),
                                   ("practice", "w-train-1", TRAIN_PROMPT)):
            before = (self.hub.wm.count(), json.dumps(self.hub.wm.items(), sort_keys=True))
            w, p = self.job(case, prompt, lane=lane)
            self.assertTrue(p["extra"].get("memory_off"), (lane, case))           # the packet says memory_off
            self.assertNotIn("memory", p["extra"])
            self.hub.result(w, {"task": p["task"], "ok": True, "verified": True, "split": "train",
                                "memory": [{"kind": "failed", "text": HELD_PROMPT},
                                           {"kind": "fix", "text": "square only odd numbers"}],
                                "used": ["h-1"]})
            self.assertEqual((self.hub.wm.count(), json.dumps(self.hub.wm.items(), sort_keys=True)), before)
        # autoloop and tainted jobs too
        for extra in ({"source": "autoloop"}, {"tainted": True}):
            w, p = self.job("w-train-1", TRAIN_PROMPT, **extra)
            self.assertTrue(p["extra"]["memory_off"])
            self.hub.result(w, {"task": p["task"], "ok": True, "verified": True,
                                "memory": [{"kind": "fix", "text": "add the two numbers"}]})
        self.assertEqual(self.hub.wm.count(), 0)
        # a train job still adds its evidence
        w, p = self.job("w-train-1", TRAIN_PROMPT)
        self.hub.result(w, {"task": p["task"], "ok": True, "verified": True,
                            "memory": [{"kind": "fix", "text": "add the two numbers"}]})
        self.assertEqual(self.hub.wm.count(), 1)

    def test_scorecard_views_count_train_runs_only(self):
        for case, prompt in (("w-held-1", HELD_PROMPT), ("w-train-1", TRAIN_PROMPT)):
            w, p = self.job(case, prompt)
            self.hub.result(w, {"task": p["task"], "ok": True, "verified": True, "seconds": 5})
        self.assertEqual(sum(r["runs"] for r in self.hub.scorecard()), 1)
        self.assertEqual(sum(r["runs"] for r in self.hub.proven()), 1)

    def test_practice_never_copies_hidden_tests_and_is_off(self):
        suite = {"coding": [{"name": "c1", "prompt": "write f", "hidden": "assert f() == 1"}],
                 "reasoning": [{"name": "w-held-1", "prompt": "6 x 7", "answer": 42},
                               {"name": "r2", "prompt": "6 x 8", "answer": 48}]}
        ok = lambda w, now: True  # noqa: E731
        self.assertEqual(self.hub.practice_once(self.ws[:2], suite, available=ok), [])   # off by default
        self.hub.settings({"practice": "on"})
        ids = self.hub.practice_once(self.ws[:2], suite, available=ok)
        self.assertTrue(ids)
        for tid in ids:
            ex = json.loads(self.db.execute("SELECT extra FROM agent_tasks WHERE id=?", (tid,)).fetchone()[0])
            self.assertNotIn("hidden_tests", ex)
            self.assertEqual(ex["suite"], "r2")                                    # held-out suite case never drawn


class DiagnoseAndTuneGuardTest(unittest.TestCase):
    """Guards 2 and 6: diagnose_failures, the prompt tuner and log_triage see train rows only."""

    def setUp(self):
        import test_split_devtasks as tsd
        self.tsd = tsd
        self.b = tsd.Base("run")
        self.b.setUp()
        w = self.b.ev / "bank" / "worker"
        w.mkdir()
        (w / "heldout.ids").write_text("tasks-d02\n", encoding="utf-8")
        (w / "select.ids").write_text("coding-d05\n", encoding="utf-8")

    def tearDown(self):
        self.b.tearDown()

    def test_heldout_and_select_rows_give_zero_packets(self):
        row = self.tsd.row
        self.b.results([row("tasks-d02", "D", "paint first", grade="expect", ok=False, split="train"),
                        row("coding-d05", "A", "x", grade="code", ok=False),
                        row("chat-d04", "B", "hello yourself", ok=False)])            # set heldout in its body
        fake = self.tsd.FakeClaudeApi(lambda req: json.dumps({"root_causes": [], "regression_cases": [],
                                                              "plan_fixes": []}))
        s = self.b.run_task("diagnose_failures", fake, run="r1", evalloop=self.b.ev)
        self.assertEqual(fake.calls, [])
        self.assertEqual(s["result"]["clusters"], 0)

    def test_tuner_never_scores_heldout_cases(self):
        from split import devtasks as dt
        cases = [dict(c, id=f"x{i}") for i, c in enumerate(self.tsd.CASES * 4)]
        cases.append({"id": "tasks-d02", "say": "plan", "level": 5})
        self.assertFalse(any(c["id"] == "tasks-d02" or c.get("set") == "heldout"
                             for part in dt.slices(heldout.Guard(self.b.ev / "bank").train(cases), 50, 50)
                             for c in part))


class PrivacyTest(Base):
    def test_personal_word_refused_on_both_paths(self):
        import privacy
        old_deny = privacy.DENY_FILE
        privacy.DENY_FILE = self.tmp / "deny_names.txt"
        privacy.DENY_FILE.write_text("Dana\n", encoding="utf-8")
        try:
            # phone path: refused at the door, nothing queued
            for bad in ("Ask Dana for the numbers", "mail sam@example.com the sum"):
                with self.assertRaises(ValueError):
                    self.hub.submit({"type": "coding", "prompt": bad})
            self.assertEqual(self.db.execute("SELECT COUNT(*) FROM agent_tasks").fetchone()[0], 0)
            # teacher's Claude path: the phone's answer names Dana; nothing leaves, the job is marked done
            w, p = self.job("w-train-1", TRAIN_PROMPT)
            self.hub.result(w, {"task": p["task"], "ok": True, "verified": False, "result": "Dana said use +"})
            sent = []
            t = teacher.Teacher(self.db, self.lock, mode="claude", guard=self.guard,
                                post=lambda url, body, tok, timeout=180: (sent.append(url), (200, {"text": "{}"}))[1])
            old = teacher._helm_token
            teacher._helm_token = lambda: "x" * 30
            try:
                out = t.run_once(self.hub.wm)
                self.assertIn("privacy", out[0]["refused"])
                self.assertEqual(sent, [])
                self.assertEqual(t.run_once(self.hub.wm), [])                      # not tried again
                with self.assertRaises(teacher.Unavailable):                       # and the last check in claude()
                    t.claude([{"role": "user", "content": "write to Dana"}])
                self.assertEqual(sent, [])
            finally:
                teacher._helm_token = old
        finally:
            privacy.DENY_FILE = old_deny


CHILD = r'''
import json, os, random, sys, time
sys.path.insert(0, sys.argv[1])
import waves
root, name, seed = sys.argv[2], sys.argv[3], int(sys.argv[4])
clock_f = os.path.join(root, "clock")
def clock():
    while True:
        try:
            return float(open(clock_f).read())
        except (OSError, ValueError):
            time.sleep(0.001)
g = waves.SharedGate(os.path.join(root, "gate"), clock=clock, heavy=lambda: False)
rnd = random.Random(seed)
if name == "abandon":
    lease, why = (None, "x")
    while lease is None:
        lease, why = g.try_acquire("P5", "abandon", 1)
        time.sleep(0.002)
    sys.exit(0)                                   # never released
held, k = {}, 0
while not os.path.exists(os.path.join(root, "stop")):
    now = clock()
    for ph, (job, until) in list(held.items()):
        if now >= until:
            g.release(ph, name, job)
            del held[ph]
    ph = "P%d" % rnd.randint(1, 8)
    k += 1
    lease, why = g.try_acquire(ph, name, k)
    if lease:
        held[ph] = (k, now + rnd.uniform(10, 80))
    time.sleep(rnd.uniform(0.001, 0.004))
for ph, (job, _) in held.items():
    g.release(ph, name, job)
'''


class SharedGateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="geeg-gate-"))
        self.t = [1000.0]
        (self.tmp / "clock").write_text(str(self.t[0]))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def tick(self, s):
        self.t[0] += s
        f = self.tmp / "clock.tmp"
        f.write_text(str(self.t[0]))
        waves.replace_retry(f, self.tmp / "clock")   # a child process may be reading it (Windows)

    def gate(self, **kw):
        kw.setdefault("heavy", lambda: False)
        return waves.SharedGate(self.tmp / "gate", clock=lambda: self.t[0], **kw)

    def test_rules_and_reasons(self):
        g = self.gate()
        self.assertEqual(g.try_acquire("P1", "a", 1)[1], None)
        self.assertEqual(g.try_acquire("P3", "a", 2)[1], "gap")
        self.tick(20)
        self.assertEqual(g.try_acquire("P2", "a", 3)[1], "highdraw")
        self.assertEqual(g.try_acquire("P1", "b", 3)[1], "phone")
        self.assertIsNotNone(g.try_acquire("P3", "a", 2)[0])
        self.tick(20)
        self.assertIsNotNone(g.try_acquire("P5", "a", 4)[0])
        self.tick(20)
        self.assertEqual(g.try_acquire("P6", "a", 5)[1], "busy3")
        self.assertTrue(g.release("P5", "a", 4))
        self.assertIsNotNone(g.try_acquire("P6", "a", 5)[0])
        self.assertEqual(self.gate(heavy=lambda: True).try_acquire("P7", "a", 6)[1], "heavy")
        self.assertEqual(self.gate(heat=lambda p: False).try_acquire("P7", "a", 6)[1], "heat")
        self.assertEqual(self.gate(charge=lambda p: False).try_acquire("P7", "a", 6)[1], "charge")
        self.assertLessEqual(waves.SharedGate(self.tmp / "g2", max_leases=8).max_leases, 3)

    def test_heavy_lock_held_by_another_process_blocks(self):
        import heavylock
        old = heavylock.LOCK
        heavylock.LOCK = self.tmp / "heavy.lock"
        try:
            self.assertFalse(waves.heavy_by_other())
            heavylock.LOCK.write_text(json.dumps({"who": "mutation sweep", "what": "x", "at": int(time.time()),
                                                  **heavylock.me()}))
            self.assertFalse(waves.heavy_by_other())                               # our own hold
            heavylock.LOCK.write_text(json.dumps({"who": "other", "what": "x", "at": int(time.time()),
                                                  "pid": os.getppid()}))
            self.assertTrue(waves.heavy_by_other())
        finally:
            heavylock.LOCK = old

    def test_abandoned_lease_frees_after_240_s(self):
        r = subprocess.run([sys.executable, "-c", CHILD, str(HERE), str(self.tmp), "abandon", "1"], timeout=60)
        self.assertEqual(r.returncode, 0)
        g = self.gate()
        self.assertIn("P5", g.leases())
        self.tick(239)
        self.assertEqual(g.try_acquire("P5", "me", 9)[1], "phone")
        self.tick(2)
        self.assertNotIn("P5", g.leases())
        lost = g.take_lost("abandon")
        self.assertEqual([(x["phone"], x["job"]) for x in lost], [("P5", 1)])
        self.assertEqual(g.take_lost("abandon"), [])
        self.assertIsNotNone(g.try_acquire("P5", "me", 9)[0])

    def test_two_processes_and_the_hub_never_break_the_rules(self):
        db = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        db.row_factory = sqlite3.Row
        ws = [{"id": f"P{i}", "token": "t", "model": "m"} for i in range(1, 9)]
        g = waves.SharedGate(self.tmp / "gate", clock=lambda: self.t[0], heavy=lambda: False)
        hub = ah.AgentHub(db, threading.RLock(), lambda: ws, archive=None, rng=lambda: 0.99, rest_s=0,
                          max_busy=8, gate=g, guard=heldout.Guard(held=(), select=(), texts=()))
        for _ in range(400):
            hub.submit({"type": "shell", "prompt": "true"})
        kids = [subprocess.Popen([sys.executable, "-c", CHILD, str(HERE), str(self.tmp), f"child{i}", str(i)])
                for i in (1, 2)]
        rnd = random.Random(7)
        running = {}
        try:
            end = time.time() + 4
            while time.time() < end:
                self.tick(rnd.choice((1, 3, 5, 7)))
                for wid, (tid, until) in list(running.items()):
                    if self.t[0] >= until:
                        hub.result(next(w for w in ws if w["id"] == wid), {"task": tid, "ok": True})
                        del running[wid]
                w = rnd.choice(ws)
                if w["id"] not in running:
                    p = hub.next_for(w)
                    if p:
                        running[w["id"]] = (p["task"], self.t[0] + rnd.uniform(10, 80))
                time.sleep(0.003)
        finally:
            (self.tmp / "stop").write_text("1")
            for k in kids:
                k.wait(30)
        log = [json.loads(x) for x in (self.tmp / "gate" / "gate.log").read_text().splitlines()]
        holders = {x["holder"] for x in log}
        self.assertTrue({"hub", "child1", "child2"} <= holders, holders)
        self.assertGreater(len(log), 20)
        for x in log:
            self.assertLessEqual(len(x["active"]), 3, x)
            self.assertLessEqual(sum(p in waves.HIGH_DRAW for p in x["active"]), 1, x)
        gaps = [x["gap"] for x in log[1:]]
        self.assertTrue(all(gp is not None and gp >= 20 for gp in gaps), min(gaps))

    def test_hub_takes_no_job_without_a_lease_and_requeues_a_lost_job_once(self):
        db = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        db.row_factory = sqlite3.Row
        ws = [{"id": f"P{i}", "token": "t", "model": "m"} for i in range(1, 9)]
        g = self.gate()
        hub = ah.AgentHub(db, threading.RLock(), lambda: ws, archive=None, rng=lambda: 0.99, rest_s=0,
                          gate=g, guard=heldout.Guard(held=(), select=(), texts=()))
        tid = hub.submit({"type": "shell", "prompt": "true"})["id"]
        hub.submit({"type": "shell", "prompt": "true"})
        p = hub.next_for(ws[2])
        self.assertEqual(p["task"], tid)
        self.assertEqual(hub.next_for(ws[4]), {})                                  # 20 s gap: not waited for
        self.tick(200)
        self.assertTrue(hub.still(ws[2], tid)["go"])                               # renews the lease
        self.tick(200)
        self.assertIn("P3", g.leases())
        self.tick(241)                                                             # the phone went silent
        hub.next_for(ws[6])                                                        # sweeps lost leases
        r = db.execute("SELECT state, worker FROM agent_tasks WHERE id=?", (tid,)).fetchone()
        self.assertIn(r[0], ("pending", "running"))
        st = json.loads(db.execute("SELECT extra FROM agent_tasks WHERE id=?", (tid,)).fetchone()[0])
        self.assertTrue(st["lost_once"])
        # second loss: stays lost
        while db.execute("SELECT state FROM agent_tasks WHERE id=?", (tid,)).fetchone()[0] != "running":
            self.tick(30)
            for w in ws:
                hub.next_for(w)
        self.tick(500)
        hub.next_for(ws[7])
        self.assertEqual(db.execute("SELECT state FROM agent_tasks WHERE id=?", (tid,)).fetchone()[0], "lost")

    def test_coordinator_gate_counts_its_own_heavy_lock(self):
        import heavylock
        old = heavylock.LOCK
        heavylock.LOCK = self.tmp / "heavy.lock"
        try:
            self.assertFalse(waves.heavy_any())
            heavylock.LOCK.write_text(json.dumps({"who": "teacher2", "what": "teacher2 case reference run",
                                                  "at": int(time.time()), **heavylock.me()}))
            self.assertFalse(waves.heavy_by_other())                              # a runner's own hold: phones go
            self.assertTrue(waves.heavy_any())                                    # the coordinator's rule: no
            self.assertEqual(self.gate(heavy=waves.heavy_any).try_acquire("P5", "hub", 1)[1], "heavy")
        finally:
            heavylock.LOCK = old

    def test_charge_and_heat_from_the_coordinator_state(self):
        import coordinator as c
        store = c.Store(self.tmp / "swarm.db")
        for i in (5, 6, 7):
            store.upsert_worker({"id": f"P{i}", "token": "t"})
        store.db.execute("UPDATE workers SET cooling=1 WHERE id='P5'")
        store.db.execute("UPDATE workers SET low_batt=1 WHERE id='P6'")
        st = waves.PhoneState(self.tmp / "swarm.db", every=0)
        g = self.gate(gap_s=0, charge=st.charge, heat=st.heat)
        self.assertEqual(g.try_acquire("P5", "x", 1)[1], "heat")
        self.assertEqual(g.try_acquire("P6", "x", 2)[1], "charge")
        self.assertIsNone(g.try_acquire("P7", "x", 3)[1])
        self.assertIsNone(g.try_acquire("P8", "x", 4)[1])                         # unknown phone: nothing against it
        self.assertTrue(waves.PhoneState(self.tmp / "none.db").heat("P1"))
        store.db.close()

    def test_lock_is_an_os_lock_and_a_busy_gate_is_a_refusal(self):
        g = self.gate()
        with g._locked():
            with self.assertRaises(TimeoutError):                                 # a second handle waits, then gives up
                with g._locked(wait_s=0.05):
                    pass
            old = (self.tmp / "gate" / "leases.lock").stat().st_mtime - 60
            os.utime(self.tmp / "gate" / "leases.lock", (old, old))               # an old file is never "stale"
            with self.assertRaises(TimeoutError):
                with g._locked(wait_s=0.05):
                    pass
        self.assertTrue((self.tmp / "gate" / "leases.lock").exists())            # never deleted
        with g._locked(wait_s=0.05):
            pass
        gate = waves.Gate(gap_s=0, gpu=lambda: None, shared=g)
        with g._locked():
            self.assertFalse(gate._shared_ok("P4", "j"))                           # TimeoutError -> refusal
        self.assertIn("gate file", gate.refused)

    def test_privacy_refusal_and_stale_requeue_release_the_lease(self):
        db = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        db.row_factory = sqlite3.Row
        ws = [{"id": f"P{i}", "token": "t", "model": "m"} for i in range(1, 9)]
        g = self.gate(gap_s=0)
        hub = ah.AgentHub(db, threading.RLock(), lambda: ws, archive=None, rng=lambda: 0.99, rest_s=0,
                          gate=g, guard=heldout.Guard(held=(), select=(), texts=()))
        import privacy
        tid = hub.submit({"type": "shell", "prompt": "true"})["id"]
        old = privacy.gate

        def refuse(p, *a, **k):
            raise privacy.Refused("personal")
        privacy.gate = refuse
        try:
            self.assertEqual(hub.next_for(ws[2]), {})
        finally:
            privacy.gate = old
        self.assertEqual(db.execute("SELECT state FROM agent_tasks WHERE id=?", (tid,)).fetchone()[0], "failed")
        self.assertEqual(g.leases(), {})                                           # the lease went back at once
        tid = hub.submit({"type": "shell", "prompt": "true"})["id"]
        self.assertEqual(hub.next_for(ws[2])["task"], tid)
        self.assertIn("P3", g.leases())
        db.execute("UPDATE agent_tasks SET updated=updated-1000 WHERE id=?", (tid,))
        self.assertEqual(hub.next_for(ws[4]), {})                                  # nothing pending: stale sweep
        self.assertEqual(db.execute("SELECT state FROM agent_tasks WHERE id=?", (tid,)).fetchone()[0], "pending")
        self.assertNotIn("P3", g.leases())

    def test_waves_gate_wraps_the_shared_gate(self):
        g = self.gate(gap_s=0)
        gate = waves.Gate(gap_s=0, gpu=lambda: None, shared=g)
        with gate.slot("P4"):
            self.assertEqual(list(g.leases()), ["P4"])
            self.assertEqual(g.try_acquire("P4", "other", 1)[1], "phone")
        self.assertEqual(g.leases(), {})


class SettingsAndSwitchesTest(Base):
    def test_every_switch_reads_off_on_a_fresh_db(self):
        s = self.hub.settings()
        for sw in switches.REGISTRY:
            self.assertEqual(s[sw.name], "enforce" if sw.name == "web_mode" else "off", sw.name)
        if "GEEG_MAX_BUSY" not in os.environ:
            import coordinator as c
            self.assertEqual((ah.MAX_BUSY, self.hub.max_busy, c.Dispatcher(c.Store(":memory:")).max_busy), (3, 3, 3))
        w, p = self.job("w-train-1", TRAIN_PROMPT)
        self.assertNotIn("switches", p)                                            # all off: none sent

    def test_commands_set_switches_and_phone_switches_ride_in_the_packet(self):
        self.hub.settings({"command": "worker.profile on"})
        self.hub.settings({"command": "web.on"})
        self.hub.settings({"web_mode": "report"})
        s = self.hub.settings()
        self.assertEqual((s["worker_profile"], s["worker_web"], s["web_mode"]), ("on", "on", "report"))
        with self.assertRaises(ValueError):
            self.hub.settings({"web_mode": "off"})
        with self.assertRaises(ValueError):
            self.hub.settings({"no_such_switch": "on"})
        w, p = self.job("w-train-1", TRAIN_PROMPT)
        self.assertEqual(p["switches"], {"worker_profile": True})                  # worker_web is laptop-side

    def test_commands_md_has_every_switch(self):
        text = (HERE.parents[1] / "docs" / "COMMANDS.md").read_text(encoding="utf-8")
        sec = text[text.index("## 16. Swarm workers"):]
        for sw in switches.REGISTRY:
            self.assertIn(f"`{sw.name}`", sec, sw.name)
            self.assertIn(sw.command, sec, sw.name)
        for sw in switches.REGISTRY:  # each command parses back to its switch
            first = sw.command.split(",")[0].strip()
            if first.endswith(".on"):
                self.assertEqual(switches.parse_command(first), (sw.name, "on"))
            else:
                self.assertEqual(switches.parse_command(first.split()[0] + " " + sw.values[-1])[0], sw.name)

    def test_admin_token_on_agent_settings(self):
        from http.server import ThreadingHTTPServer
        import coordinator as c
        store = c.Store(self.tmp / "s.db")
        for w in self.ws:
            store.upsert_worker(w)
        swarm, admin = "s" * 32, "a" * 32
        (self.tmp / "admin.token").write_text(admin + "\n", encoding="utf-8")   # C:\Geeg\admin.token
        hub = ah.AgentHub(store.db, store.lock, lambda: store.workers(with_token=True), archive=None,
                          guard=self.guard)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), c.make_handler(store, swarm, hub, root=self.tmp))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        url = f"http://127.0.0.1:{srv.server_address[1]}/agent/settings"

        def call(tok, body=None):
            req = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None,
                                         method="POST" if body is not None else "GET",
                                         headers={"Authorization": f"Bearer {tok}"})
            try:
                with urllib.request.urlopen(req, timeout=10) as r:
                    return r.status, json.loads(r.read())
            except urllib.error.HTTPError as e:
                return e.code, None
        worker = self.ws[0]["token"]
        self.assertEqual(call(worker, {"practice": "on"})[0], 403)
        self.assertEqual(call(worker)[0], 403)
        self.assertEqual(call("nobody-" + "z" * 30, {"practice": "on"})[0], 401)
        self.assertEqual(call(swarm, {"practice": "on"})[0], 403)                 # every laptop client's token
        self.assertEqual(call(swarm)[0], 200)                                      # may read
        self.assertEqual(hub.settings()["practice"], "off")
        self.assertEqual(c.admin_tokens(swarm, self.tmp / "nowhere"), [])          # no file: nobody is admin
        code, got = call(admin, {"command": "worker.profile on"})
        self.assertEqual((code, got["worker_profile"]), (200, "on"))
        self.assertEqual(call(admin)[0], 200)


class YesKindsTest(unittest.TestCase):
    def test_autoloop_yes_kinds(self):
        from split import autoloop
        for k in ("library_add", "fine_tune", "device_root"):
            self.assertIn(k, autoloop.YES_KINDS)
            self.assertIn(k, autoloop.PLAN_SYSTEM if hasattr(autoloop, "PLAN_SYSTEM") else
                          "".join(v for v in vars(autoloop).values() if isinstance(v, str) and "needs_yes" in v))


if __name__ == "__main__":
    unittest.main()
