"""Swarm split, layer 5: the scheduler (docs/SWARM_SPLIT_DESIGN.md section 6).

It runs one plan.v1: hands each step to the best free device, in an order that respects the deps, and never
breaks the power rules. In plain words:

  - Ready queue: a step is ready when all its deps are done. Ready steps go longest-chain-first (the number of
    steps that wait on it, end to end), then higher priority. A failed or skipped dep skips its dependents.
  - Code-able steps run at once through execute(step, "code", 0): no device, no gate slot.
  - Device choice: registry.candidates(kind, size); score = expected wait + expected seconds
    * (1 + 0.5 * (1 - pass rate)) - a small bonus when the device's last step used the same template (its prompt
    cache is warm). Lowest score wins. A step never uses the same device twice.
  - Power: every device call goes through gate.slot(device) (waves.Gate: at most 3 phones, 20 s gaps, one of
    P1/P2/P4, nothing while heavy.lock holds the GPU). Copies run in threads; the device is leased while it runs.
  - Votes: step["votes"] = {start, max, lead}. 'start' copies on different devices, then one more at a time until
    one vote_key leads every other by 'lead' among the ok answers, or 'max' copies are spent ("no leader").
  - Failures: a retryable failure moves the copy to another device (retries.other times), then to the
    retries.up device. An exception counts as a retryable failure; ConnectionError/TimeoutError (also inside a
    urllib URLError) holds the device for 10 minutes, set before its lease is released.
  - Stragglers: a copy past straggler_factor x its expected time, while another device is free, gets one
    backup copy; the first ok answer wins.
  - Budget: no new copies after budget_s; what is unfinished then is skipped ("budget").

The scheduler never judges an answer: execute() says ok or not (the verifier sits inside it).
Standard library only.
"""
from __future__ import annotations

import collections
import importlib.util
import queue
import threading
import time
from pathlib import Path

AFFINITY_S = 2.0              # seconds of score a warm prompt cache is worth
TICK_S = 0.02                 # how often the main loop looks around while copies run
DEAD = (ConnectionError, TimeoutError)
HOLD_DEAD_S = 600


def default_gate(log=None):
    """waves.default_gate(): the real power gate. Never silently skipped: if laptop/swarm is not on sys.path,
    waves.py is loaded from its file next to split/; if it can't be found at all, this raises."""
    try:
        import waves                     # laptop/swarm/waves.py, on sys.path when the laptop app runs
    except ImportError:
        f = Path(__file__).resolve().parent.parent / "waves.py"
        spec = importlib.util.spec_from_file_location("waves", f)
        if spec is None or spec.loader is None or not f.exists():
            raise RuntimeError(f"split scheduler: waves.py not found at {f}; refusing to run without the power gate")
        waves = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(waves)
    return waves.default_gate(log=log)


def _num(x, default=0.0) -> float:
    """A number from execute()'s dict, or the default when it is missing or junk."""
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def _dead(e: BaseException) -> bool:
    """The device's link is gone: ConnectionError/TimeoutError, also when wrapped by urllib (URLError.reason)."""
    return isinstance(e, DEAD) or isinstance(getattr(e, "reason", None), DEAD)


def chain_lengths(steps: dict[str, dict]) -> dict[str, int]:
    """Per step: how many steps lie on the longest path from it to the end, itself included."""
    users = collections.defaultdict(list)
    for sid, s in steps.items():
        for d in s.get("deps") or []:
            users[d].append(sid)
    memo: dict[str, int] = {}

    def length(sid: str) -> int:
        if sid not in memo:
            memo[sid] = 1                            # placeholder: a dep cycle ends here instead of recursing forever
            memo[sid] = 1 + max((length(u) for u in users[sid]), default=0)
        return memo[sid]

    return {sid: length(sid) for sid in steps}


class Attempt:
    """One call of execute() on one device for one vote slot of a step."""

    def __init__(self, sid: str, slot: "Slot", device: str, index: int, expected: float, backup: bool = False):
        self.sid, self.slot, self.device, self.index = sid, slot, device, index
        self.expected, self.backup = expected, backup
        self.started: float | None = None        # set when the gate slot is acquired
        self.result: dict | None = None


class Slot:
    """One vote copy of a step. It ends with an ok answer, or a failure that can't be retried."""

    def __init__(self, index: int, other: int):
        self.index, self.other_left = index, other
        self.attempts: list[Attempt] = []
        self.mode = "first"                       # first | other | up: where the next attempt goes
        self.need = True                          # an attempt should be started
        self.done = False
        self.ok: dict | None = None
        self.why = ""
        self.retried = False

    def running(self) -> list[Attempt]:
        return [a for a in self.attempts if a.result is None]


class StepRun:
    def __init__(self, s: dict):
        self.step = s
        v = s.get("votes") or {}
        self.start, self.max, self.lead = int(v.get("start", 1)), int(v.get("max", 1)), int(v.get("lead", 1))
        self.retries = s.get("retries") or {}
        self.slots: list[Slot] = []
        self.used: set[str] = set()
        self.status = "pending"                   # pending | running | done | failed | skipped
        self.answer, self.by, self.why = None, None, ""

    def open_slot(self) -> None:
        self.slots.append(Slot(len(self.slots), int(self.retries.get("other", 1))))

    def tally(self) -> collections.Counter:
        c = collections.Counter()
        for sl in self.slots:
            if sl.ok:
                c[_key(sl.ok)] += 1
        return c

    def leader(self) -> Slot | None:
        """The slot whose answer leads every other answer by 'lead', or None."""
        c = self.tally().most_common()
        if not c:
            return None
        top, n = c[0]
        second = c[1][1] if len(c) > 1 else 0
        open_ = sum(1 for sl in self.slots if not sl.done)      # copies still out could all go to the runner-up
        if n - second - open_ >= self.lead or (self.start == self.max == 1):
            return next(sl for sl in self.slots if sl.ok and _key(sl.ok) == top)
        return None


def _key(r: dict) -> str:
    k = r.get("vote_key")
    return k if k is not None else str(r.get("answer", ""))


class Scheduler:
    def __init__(self, registry, gate=None, clock=time.monotonic, sleep=time.sleep, log=None,
                 straggler_factor: float = 1.5):
        self.reg = registry
        self.gate = gate if gate is not None else default_gate(log)
        self.clock, self.sleep, self.log = clock, sleep, log or (lambda m: None)
        self.straggler_factor = straggler_factor
        self.last_template: dict[str, str] = {}

    # ---------- the main loop ----------
    def run(self, plan: dict, execute, *, budget_s: float, on_step=None) -> dict:
        self.execute, self.on_step = execute, on_step
        self.runs = {s["id"]: StepRun(s) for s in plan.get("steps") or []}
        self.chain = chain_lengths({sid: r.step for sid, r in self.runs.items()})
        self.events: queue.Queue = queue.Queue()
        self.timeline: list[dict] = []
        self.t0 = self.clock()
        self.budget_s = budget_s
        while any(r.status in ("pending", "running") for r in self.runs.values()):
            if self.over():
                break                                    # copies still out are abandoned; they free their lease
            self.skip_blocked()
            self.dispatch()
            self.stragglers()
            if not self.in_flight() and not self.waiting_for_devices():
                break
            try:
                self.finish(self.events.get(timeout=TICK_S))
                while True:
                    self.finish(self.events.get_nowait())
            except queue.Empty:
                pass
        self.drain()                                     # copies that finished just before the budget still count
        for sid, r in self.runs.items():
            if r.status in ("pending", "running"):
                why = "budget" if self.over() else (r.why or ("no device" if r.status == "running" else "deps never done"))
                self.close(r, "skipped" if why == "budget" else "failed", why)
        return {"steps": {sid: {"status": r.status, "answer": r.answer, "by": r.by,
                                "copies": sum(len(sl.attempts) for sl in r.slots), "why": r.why}
                          for sid, r in self.runs.items()},
                "seconds": round(self.clock() - self.t0, 3), "timeline": self.timeline}

    def drain(self) -> None:
        try:
            while True:
                self.finish(self.events.get_nowait())
        except queue.Empty:
            pass

    def over(self) -> bool:
        return self.clock() - self.t0 >= self.budget_s

    def in_flight(self) -> bool:
        return any(sl.running() for r in self.runs.values() for sl in r.slots)

    def waiting_for_devices(self) -> bool:
        """A copy waits for a device that is only busy (leased elsewhere): keep looping until the budget ends."""
        return any(sl.need and not sl.done for r in self.runs.values() if r.status == "running" for sl in r.slots)

    def note(self, event: str, **kw) -> None:
        self.timeline.append({"t": round(self.clock() - self.t0, 3), "event": event, **kw})

    def close(self, r: StepRun, status: str, why: str = "", slot: Slot | None = None) -> None:
        r.status, r.why = status, why
        if slot and slot.ok:
            r.answer = slot.ok.get("answer")
            r.by = next((a.device for a in slot.attempts if a.result is slot.ok), None)
        self.note(status, step=r.step["id"], why=why)
        self.log(f"split: {r.step['id']} {status} {why}".strip())
        if self.on_step:
            self.on_step(r.step["id"], status, r.answer)

    # ---------- the ready queue ----------
    def skip_blocked(self) -> None:
        changed = True
        while changed:
            changed = False
            for r in self.runs.values():
                if r.status != "pending":
                    continue
                bad = [d for d in r.step.get("deps") or [] if self.runs.get(d) is None
                       or self.runs[d].status in ("failed", "skipped")]
                if bad:
                    self.close(r, "skipped", f"dep {bad[0]} not done")
                    changed = True

    def ready(self) -> list[StepRun]:
        out = [r for r in self.runs.values() if r.status in ("pending", "running")
               and all(self.runs[d].status == "done" for d in r.step.get("deps") or [])]
        return sorted(out, key=lambda r: (-self.chain[r.step["id"]], -_num(r.step.get("priority")), r.step["id"]))

    def dispatch(self) -> None:
        for r in self.ready():
            if r.step.get("code_able"):
                if r.status == "pending":
                    r.status = "running"
                    r.open_slot()
                    r.slots[0].need = False
                    self.start(r, r.slots[0], "code", 0.0)
                continue
            if r.status == "pending":
                r.status = "running"
                for _ in range(r.start):
                    r.open_slot()
            for sl in r.slots:
                if sl.need and not sl.done:
                    self.place(r, sl)

    # ---------- picking a device ----------
    def score(self, dev: str, r: StepRun) -> float:
        s = r.step
        exp = self.reg.expected_seconds(dev, s)
        return (self.expected_wait(dev) + exp * (1 + 0.5 * (1 - self.reg.pass_rate(dev, s["kind"])))
                - (AFFINITY_S if self.last_template.get(dev) == s.get("template") else 0.0))

    def expected_wait(self, dev: str) -> float:
        """A high-draw phone waits for the other high-draw phone that is working now."""
        if not self.reg.devices[dev].get("high_draw"):
            return 0.0
        now, wait = self.clock(), 0.0
        for r in self.runs.values():
            for sl in r.slots:
                for a in sl.running():
                    if a.device in self.reg.devices and self.reg.devices[a.device].get("high_draw"):
                        wait = max(wait, a.expected - (now - (a.started or now)))
        return max(0.0, wait)

    def best(self, r: StepRun, exclude) -> str | None:
        """The lowest-score free device, leaving the step's up-tier device for its last try."""
        exclude = set(exclude) | {r.retries.get("up")}
        c = self.reg.candidates(r.step["kind"], r.step["size"], exclude=exclude)
        return min(c, key=lambda d: (self.score(d, r), d)) if c else None

    def place(self, r: StepRun, sl: Slot) -> None:
        """Start the slot's next attempt where its mode says, wait if the right devices are only busy, or give up."""
        s = r.step
        if self.over():
            return                                       # no new copies after the budget
        if sl.mode in ("first", "other"):
            dev = self.best(r, r.used)
            if dev:
                if sl.mode == "other":
                    sl.other_left -= 1
                self.start(r, sl, dev, self.reg.expected_seconds(dev, s))
                return
            if self.reg.candidates(s["kind"], s["size"], exclude=r.used | {r.retries.get("up")}, include_leased=True):
                return                                   # busy, not gone: wait
            sl.mode = "up"
        up = r.retries.get("up")
        if up and up in self.reg.devices and up not in r.used:
            if up in self.reg.candidates(s["kind"], s["size"]):
                sl.retried = True
                self.start(r, sl, up, self.reg.expected_seconds(up, s))
                return
            if up in self.reg.candidates(s["kind"], s["size"], include_leased=True):
                return
        self.slot_failed(r, sl, sl.why or "no device")

    def start(self, r: StepRun, sl: Slot, dev: str, expected: float, backup: bool = False) -> None:
        s = r.step
        a = Attempt(s["id"], sl, dev, len(sl.attempts), expected, backup)
        sl.attempts.append(a)
        sl.need = False
        if dev != "code":
            r.used.add(dev)
            self.reg.lease(dev, s["id"], float(s.get("timeout_s") or 90) * 3 + 60)
            self.last_template[dev] = s.get("template")
        self.note("start", step=s["id"], device=dev, copy=sl.index, backup=backup)
        threading.Thread(target=self.call, args=(a, s), daemon=True).start()

    def call(self, a: Attempt, s: dict) -> None:
        """Runs in a worker thread: one execute() inside a gate slot (no slot for code). Always posts a result,
        even when the gate itself fails, so the main loop never waits on a copy that is gone."""
        res: dict = {}
        try:
            if a.device == "code":
                a.started = self.clock()
                res = self.run_execute(s, a)
            else:
                with self.gate.slot(a.device):
                    a.started = self.clock()
                    res = self.run_execute(s, a)
        except Exception as e:                           # noqa: BLE001 - e.g. the gate broke
            res = {"ok": False, "answer": "", "vote_key": None, "retryable": True,
                   "why": f"{type(e).__name__}: {e}", "dead": _dead(e)}
        finally:
            if a.device != "code":
                try:
                    if res.get("dead"):                  # hold before release: the dead device is never free in between
                        self.reg.hold(a.device, HOLD_DEAD_S, res.get("why", "dead"))
                finally:
                    self.reg.release(a.device)
        self.events.put((a, res))

    def run_execute(self, s: dict, a: Attempt) -> dict:
        t = self.clock()
        try:
            res = dict(self.execute(s, a.device, a.slot.index) or {})
        except Exception as e:                           # noqa: BLE001 - any failure is a retryable failure
            res = {"ok": False, "answer": "", "vote_key": None, "retryable": True,
                   "why": f"{type(e).__name__}: {e}", "dead": _dead(e)}
        if res.get("seconds") is None:
            res["seconds"] = self.clock() - t
        return res

    # ---------- results ----------
    def finish(self, ev) -> None:
        a, res = ev
        a.result = res
        r, sl = self.runs[a.sid], a.slot
        ok = res.get("ok") is True
        if a.device in self.reg.devices:                 # a dead device was already held in call()
            self.reg.record(a.device, None, r.step["kind"], ok, _num(res.get("seconds")),
                            first_try=(sl.index == 0 and a.index == 0 and not a.backup),
                            tokens_out=int(_num(res.get("tokens_out"))))
        self.note("result", step=a.sid, device=a.device, copy=sl.index, ok=ok, why=res.get("why", ""))
        if r.status != "running" or sl.done:
            return                                       # a backup that lost, or a step already decided
        if r.step.get("code_able"):
            sl.done, sl.ok = True, (res if ok else None)
            self.close(r, "done" if ok else "failed", "" if ok else res.get("why", "code failed"), sl)
            return
        if ok:
            sl.done, sl.ok = True, res
        elif sl.running():
            return                                       # its backup may still win
        elif res.get("retryable"):
            sl.why, sl.retried = res.get("why", ""), True
            if sl.mode == "up":
                return self.slot_failed(r, sl, sl.why)   # the tier above failed too
            sl.mode = "other" if sl.other_left > 0 else "up"
            sl.need = True
            return self.place(r, sl)
        else:
            return self.slot_failed(r, sl, res.get("why", "failed"))
        self.judge(r)

    def slot_failed(self, r: StepRun, sl: Slot, why: str) -> None:
        sl.done, sl.need, sl.why = True, False, why
        self.judge(r)

    def judge(self, r: StepRun) -> None:
        """After a slot ends: a leader -> done; copies left -> one more; else failed."""
        if r.status != "running":
            return
        win = r.leader()
        if win:
            return self.close(r, "done", "", win)
        if any(not sl.done for sl in r.slots):
            return
        if len(r.slots) < r.max:
            r.open_slot()
            return self.place(r, r.slots[-1])
        why = "no leader" if r.tally() else (r.slots[-1].why or "failed")
        self.close(r, "failed", why)

    # ---------- stragglers ----------
    def stragglers(self) -> None:
        if self.over():
            return                                       # no new copies after the budget, backups included
        now = self.clock()
        for r in self.runs.values():
            if r.status != "running" or r.step.get("code_able"):
                continue
            for sl in r.slots:
                run = sl.running()
                if sl.done or len(run) != 1 or any(a.backup for a in sl.attempts):
                    continue
                a = run[0]
                if a.started is None or now - a.started <= self.straggler_factor * max(a.expected, 0.001):
                    continue
                dev = self.best(r, r.used)
                if dev:
                    self.log(f"split: {r.step['id']} copy {sl.index} slow on {a.device}, backup on {dev}")
                    self.start(r, sl, dev, self.reg.expected_seconds(dev, r.step), backup=True)
