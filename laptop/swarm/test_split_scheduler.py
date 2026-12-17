import contextlib
import sys
import threading
import time
import unittest
import urllib.error

from split import contract, registry, scheduler

PHONES = ["P1", "P2", "P3", "P4", "P5", "P6", "P7"]
HIGH = {"P1", "P2", "P4"}


class FakeGate:
    """waves.Gate's rules without the waiting gap: max_active at once, one high-draw phone at a time."""

    def __init__(self, max_active=3):
        self.max_active, self.active, self.peak, self.calls = max_active, set(), 0, []
        self.cv = threading.Condition()
        self.violations = []

    @contextlib.contextmanager
    def slot(self, pid):
        with self.cv:
            while len(self.active) >= self.max_active or (pid in HIGH and self.active & HIGH):
                self.cv.wait(0.05)
            self.active.add(pid)
            self.calls.append(pid)
            self.peak = max(self.peak, len(self.active))
            if len(self.active & HIGH) > 1:
                self.violations.append(set(self.active))
        try:
            yield
        finally:
            with self.cv:
                self.active.discard(pid)
                self.cv.notify_all()


def make_registry(phones=PHONES, up=True):
    devs = [registry.device(p, size_b=4) for p in phones]
    if up:
        devs.append(registry.device("L1", size_b=9, virtual=True))
    reg = registry.Registry(devices=devs)
    for p in phones:
        reg.observe_model(p, "m" + p, "sha" + p)
        reg.set_state(p, "active")
        reg.db.execute("INSERT INTO kinds_ok VALUES(?,?,?)", (p, "m" + p, registry.ALL_KINDS))
    if up:
        reg.activate("L1")
    return reg


def ok(answer, key=None, seconds=0.01):
    return {"ok": True, "answer": answer, "vote_key": key, "retryable": False, "why": "", "seconds": seconds}


def bad(why="wrong", retryable=True):
    return {"ok": False, "answer": "", "vote_key": None, "retryable": retryable, "why": why, "seconds": 0.01}


class Exec:
    """Fake execute: answers from `script(step, device, copy, n)`; records calls; sleeps a little."""

    def __init__(self, script=None, delay=0.01):
        self.script = script or (lambda s, d, c, n: ok("A"))
        self.delay, self.calls, self.lock = delay, [], threading.Lock()

    def __call__(self, s, device, copy):
        with self.lock:
            n = sum(1 for c in self.calls if c[0] == s["id"])
            self.calls.append((s["id"], device, copy, time.monotonic()))
        d = self.delay(s, device) if callable(self.delay) else self.delay
        time.sleep(d)
        return self.script(s, device, copy, n)

    def devices(self, sid):
        return [c[1] for c in self.calls if c[0] == sid]


def plan(*steps):
    return contract.plan("j1", "goal", list(steps))


def st(i, kind="extract", **kw):
    kw.setdefault("est_out", 6)               # about 3 s expected at 6 tok/s: no stragglers in normal tests
    return contract.step(i, kind, "do " + i, **kw)


class SchedulerTest(unittest.TestCase):
    def run_plan(self, p, ex, reg=None, budget_s=10, gate=None, **kw):
        self.reg = reg or make_registry()
        self.gate = gate or FakeGate()
        sch = scheduler.Scheduler(self.reg, gate=self.gate, **kw)
        return sch.run(p, ex, budget_s=budget_s)

    def test_power_rules_and_deps(self):
        steps = [st(f"s{i}") for i in range(1, 9)] + [st("s9", deps=["s1", "s2", "s3"])]
        gate = FakeGate()
        running, peaks, outside = set(), [], []
        lock = threading.Lock()

        def delay(s, d):                     # measured on the execute side, so the claim is not the gate's own
            with lock:
                if d not in gate.active:
                    outside.append(d)
                running.add(d)
                peaks.append((len(running), len(running & HIGH)))
            time.sleep(0.03)
            with lock:
                running.discard(d)
            return 0

        ex = Exec(delay=delay)
        out = self.run_plan(plan(*steps), ex, gate=gate)
        self.assertTrue(all(v["status"] == "done" for v in out["steps"].values()), out)
        self.assertEqual(outside, [])                                    # every call inside its own gate slot
        self.assertLessEqual(max(p[0] for p in peaks), 3)
        self.assertLessEqual(max(p[1] for p in peaks), 1)
        self.assertLessEqual(self.gate.peak, 3)
        self.assertEqual(self.gate.violations, [])
        events = [(e["event"], e["step"]) for e in out["timeline"]]
        for d in ("s1", "s2", "s3"):
            self.assertLess(events.index(("done", d)), events.index(("start", "s9")))
        order = [e["step"] for e in out["timeline"] if e["event"] == "start"]
        self.assertGreater(order.index("s9"), max(order.index(d) for d in ("s1", "s2", "s3")))
        self.assertEqual(order[0], "s1")             # longest chain first

    def test_real_wave_gate_keeps_the_gap_between_phone_starts(self):
        import waves
        gap = 0.08
        gate = waves.Gate(max_active=3, gap_s=gap, gpu=lambda: False)
        starts, lock = [], threading.Lock()

        def delay(s, d):
            with lock:
                starts.append(time.monotonic())
            return 0.01

        out = self.run_plan(plan(*[st(f"s{i}") for i in range(1, 5)]), Exec(delay=delay), gate=gate)
        self.assertTrue(all(v["status"] == "done" for v in out["steps"].values()), out)
        starts.sort()
        self.assertEqual(len(starts), 4)
        self.assertTrue(all(b - a >= gap * 0.9 for a, b in zip(starts, starts[1:])), starts)
        self.assertEqual(len(gate.started), 4)                          # every phone call went through the gate

    def test_votes_stop_at_lead_two(self):
        s = st("s1", votes={"start": 2, "max": 5, "lead": 2})
        out = self.run_plan(plan(s), Exec())
        self.assertEqual(out["steps"]["s1"]["status"], "done")
        self.assertEqual(out["steps"]["s1"]["copies"], 2)

    def test_votes_a_b_a_a(self):
        answers = ["A", "B", "A", "A", "A"]
        ex = Exec(script=lambda s, d, c, n: ok(answers[c], answers[c]), delay=lambda s, d: 0.01)
        s = st("s1", votes={"start": 2, "max": 5, "lead": 2})
        out = self.run_plan(plan(s), ex)
        self.assertEqual(out["steps"]["s1"]["status"], "done")
        self.assertEqual(out["steps"]["s1"]["answer"], "A")
        self.assertEqual(out["steps"]["s1"]["copies"], 4)
        self.assertEqual(len(set(ex.devices("s1"))), 4)          # every copy on its own device

    def test_no_leader_fails(self):
        ex = Exec(script=lambda s, d, c, n: ok("x" + str(c)))
        s = st("s1", votes={"start": 2, "max": 3, "lead": 2})
        out = self.run_plan(plan(s, st("s2", deps=["s1"])), ex)
        self.assertEqual(out["steps"]["s1"]["status"], "failed")
        self.assertEqual(out["steps"]["s1"]["why"], "no leader")
        self.assertEqual(out["steps"]["s1"]["copies"], 3)
        self.assertEqual(out["steps"]["s2"]["status"], "skipped")

    def test_retry_moves_to_another_device(self):
        ex = Exec(script=lambda s, d, c, n: bad() if n == 0 else ok("A"))
        out = self.run_plan(plan(st("s1")), ex)
        self.assertEqual(out["steps"]["s1"]["status"], "done")
        devs = ex.devices("s1")
        self.assertEqual(len(devs), 2)
        self.assertNotEqual(devs[0], devs[1])
        self.assertNotEqual(devs[1], "L1")

    def test_up_tier_after_others_fail(self):
        ex = Exec(script=lambda s, d, c, n: ok("big") if d == "L1" else bad())
        out = self.run_plan(plan(st("s1", retries={"same": 0, "other": 2, "up": "L1"})), ex)
        self.assertEqual(out["steps"]["s1"]["status"], "done")
        self.assertEqual(out["steps"]["s1"]["by"], "L1")
        self.assertEqual(len(ex.devices("s1")), 4)               # first + 2 others + up
        self.assertEqual(ex.devices("s1")[-1], "L1")

    def test_up_tier_fails_too(self):
        ex = Exec(script=lambda s, d, c, n: bad("nope"))
        out = self.run_plan(plan(st("s1", retries={"other": 1, "up": "L1"})), ex)
        self.assertEqual(out["steps"]["s1"]["status"], "failed")
        self.assertEqual(ex.devices("s1")[-1], "L1")
        self.assertEqual(len(ex.devices("s1")), 3)

    def test_not_retryable_fails_at_once(self):
        ex = Exec(script=lambda s, d, c, n: bad("refused", retryable=False))
        out = self.run_plan(plan(st("s1")), ex)
        self.assertEqual(out["steps"]["s1"]["status"], "failed")
        self.assertEqual(out["steps"]["s1"]["why"], "refused")
        self.assertEqual(len(ex.calls), 1)

    def test_dead_device_held_and_rerouted(self):
        first = []

        def script(s, d, c, n):
            if n == 0:
                first.append(d)
                raise ConnectionError("phone gone")
            return ok("A")

        out = self.run_plan(plan(st("s1")), Exec(script=script))
        self.assertEqual(out["steps"]["s1"]["status"], "done")
        self.assertIn(first[0], self.reg.held())
        self.assertNotIn(first[0], self.reg.candidates("extract", "S"))
        self.assertNotEqual(out["steps"]["s1"]["by"], first[0])

    def test_dead_device_held_before_its_lease_is_released(self):
        reg = make_registry()
        order = []
        hold, release = reg.hold, reg.release
        reg.hold = lambda d, sec, why="": (order.append(("hold", d)), hold(d, sec, why))[1]
        reg.release = lambda d: (order.append(("release", d)), release(d))[1]

        def script(s, d, c, n):
            if n == 0:
                raise urllib.error.URLError(ConnectionRefusedError("refused"))   # how urllib reports a gone phone
            return ok("A")

        out = self.run_plan(plan(st("s1")), Exec(script=script), reg=reg)
        self.assertEqual(out["steps"]["s1"]["status"], "done")
        dead = order[0][1]
        self.assertIn(dead, reg.held())
        self.assertLess(order.index(("hold", dead)), order.index(("release", dead)))

    def test_broken_gate_reroutes_instead_of_hanging(self):
        class Broken(FakeGate):
            def slot(self, pid):
                if not self.calls:
                    self.calls.append(pid)
                    raise RuntimeError("gate broke")
                return super().slot(pid)

        gate = Broken()
        out = self.run_plan(plan(st("s1")), Exec(), gate=gate, budget_s=3)
        self.assertEqual(out["steps"]["s1"]["status"], "done")
        self.assertLess(out["seconds"], 1.0)

    def test_junk_numbers_from_execute_do_not_crash(self):
        ex = Exec(script=lambda s, d, c, n: dict(ok("A"), seconds="slow", tokens_out=None))
        out = self.run_plan(plan(st("s1", priority="high")), ex)
        self.assertEqual(out["steps"]["s1"]["status"], "done")

    def test_dep_cycle_does_not_crash(self):
        p = plan(st("s1", deps=["s2"]), st("s2", deps=["s1"]), st("s3"))
        self.assertEqual(scheduler.chain_lengths({s["id"]: s for s in p["steps"]})["s3"], 1)
        out = self.run_plan(p, Exec())
        self.assertEqual(out["steps"]["s3"]["status"], "done")
        self.assertEqual(out["steps"]["s1"]["status"], "failed")
        self.assertEqual(out["steps"]["s1"]["why"], "deps never done")

    def test_default_gate_is_waves_even_off_sys_path(self):
        saved = sys.modules.get("waves")
        sys.modules["waves"] = None                      # makes 'import waves' raise ImportError
        try:
            g = scheduler.default_gate()
        finally:
            if saved is None:
                sys.modules.pop("waves", None)
            else:
                sys.modules["waves"] = saved
        self.assertEqual(type(g).__module__, "waves")    # never a silent no-op gate of our own

    def test_other_exception_is_retryable_not_held(self):
        ex = Exec(script=lambda s, d, c, n: (_ for _ in ()).throw(ValueError("bad json")) if n == 0 else ok("A"))
        out = self.run_plan(plan(st("s1")), ex)
        self.assertEqual(out["steps"]["s1"]["status"], "done")
        self.assertEqual(self.reg.held(), {})
        res = [e for e in out["timeline"] if e["event"] == "result"][0]
        self.assertIn("bad json", res["why"])

    def test_budget_stop(self):
        steps = [st("s1"), st("s2", deps=["s1"]), st("s3", deps=["s2"])]
        out = self.run_plan(plan(*steps), Exec(delay=0.15), budget_s=0.25)
        self.assertEqual(out["steps"]["s1"]["status"], "done")
        self.assertEqual(out["steps"]["s3"]["status"], "skipped")
        self.assertEqual(out["steps"]["s3"]["why"], "budget")
        self.assertLess(out["seconds"], 0.6)

    def test_code_step_bypasses_gate(self):
        class NoSlots(FakeGate):
            def slot(self, pid):
                raise AssertionError("code step asked for a slot")

        ex = Exec(script=lambda s, d, c, n: ok("42"))
        cs = contract.step("s1", "calc", "", code_able=True, code={"op": "eval", "args": {}})
        out = self.run_plan(plan(cs), ex, gate=NoSlots())
        self.assertEqual(out["steps"]["s1"], {"status": "done", "answer": "42", "by": "code", "copies": 1, "why": ""})
        self.assertEqual(ex.calls[0][1:3], ("code", 0))

    def test_straggler_gets_backup(self):
        slow = []

        def delay(s, d):
            if not slow:
                slow.append(d)
                return 0.5
            return 0.01

        ex = Exec(script=lambda s, d, c, n: ok("A"), delay=delay)
        reg = make_registry()
        out = self.run_plan(plan(st("s1", est_out=1)), ex, reg=reg, straggler_factor=0.0001)
        self.assertEqual(out["steps"]["s1"]["status"], "done")
        self.assertEqual(out["steps"]["s1"]["copies"], 2)
        self.assertNotEqual(out["steps"]["s1"]["by"], slow[0])
        self.assertLess(out["seconds"], 0.45)

    def test_records_every_copy(self):
        ex = Exec(script=lambda s, d, c, n: bad() if n == 0 else ok("A"))
        out = self.run_plan(plan(st("s1")), ex)
        devs = ex.devices("s1")
        a, b = self.reg.skill(devs[0], "extract"), self.reg.skill(devs[1], "extract")
        self.assertEqual((a["bad"], a["n"]), (1, 1))
        self.assertEqual((b["ok"], b["first_ok"]), (1, 0))       # a retry is not a first try
        self.assertEqual(out["steps"]["s1"]["status"], "done")

    def test_excluded_devices_never_used(self):
        reg = make_registry()
        reg.update_live("P1", cpu_c=90)
        reg.update_live("P2", batt_pct=10, charging=False)
        reg.hold("P3", 600, "cfg")
        reg.lease("P4", "other-job", 600)
        steps = [st(f"s{i}") for i in range(1, 7)]
        ex = Exec()
        out = self.run_plan(plan(*steps), ex, reg=reg)
        self.assertTrue(all(v["status"] == "done" for v in out["steps"].values()))
        used = {c[1] for c in ex.calls}
        self.assertFalse(used & {"P1", "P2", "P3", "P4"})

    def test_waits_for_busy_device(self):
        reg = make_registry(phones=["P5"], up=False)
        steps = [st("s1"), st("s2")]
        out = self.run_plan(plan(*steps), Exec(delay=0.02), reg=reg)
        self.assertEqual([v["status"] for v in out["steps"].values()], ["done", "done"])

    def test_no_device_at_all_fails(self):
        reg = make_registry(phones=["P5"], up=False)
        out = self.run_plan(plan(st("s1", kind="reason", size="XL")), Exec(), reg=reg)
        self.assertEqual(out["steps"]["s1"]["status"], "failed")
        self.assertEqual(out["steps"]["s1"]["why"], "no device")

    def test_cache_affinity_prefers_same_template(self):
        reg = make_registry(phones=["P5", "P6"], up=False)
        sch = scheduler.Scheduler(reg, gate=FakeGate())
        sch.runs = {}
        sch.last_template = {"P6": "extract.json.v1"}
        r = scheduler.StepRun(st("s1", template="extract.json.v1"))
        self.assertLess(sch.score("P6", r), sch.score("P5", r))

    def test_chain_lengths(self):
        p = plan(st("s1"), st("s2", deps=["s1"]), st("s3", deps=["s2"]), st("s4"))
        steps = {s["id"]: s for s in p["steps"]}
        self.assertEqual(scheduler.chain_lengths(steps), {"s1": 3, "s2": 2, "s3": 1, "s4": 1})


if __name__ == "__main__":
    unittest.main()
