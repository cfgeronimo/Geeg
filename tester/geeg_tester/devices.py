"""The simulated devices of a scenario run: worker phones, the N30's bridge and the laptop's agent
runtime. They talk to the laptop shim in `sim.py` only through messages with network latency.

The worker follows the real worker program (`swarm-worker/src/session.rs` and `runner.rs`):

- it declines an offer only when every slot is taken, its charge is below its own minimum and it
  is not charging, or it is hotter than its own maximum (busy, battery, heat). It does not look
  at a capability's running state, such as Shizuku's;
- an offer for a task and attempt it has run is answered with the result it recorded
  (`offer.repeat`); an offer it is running, or holds a result for, is ignored;
- it counts a lease from the moment it sent the heartbeat whose acknowledgement renewed it (from
  the claim, for a lease just taken), and stops the task when the count runs out (`lease.lost`).
  It honours the acknowledgement of any of its eight latest heartbeats, counted from when that
  heartbeat was sent, and a late one never shortens a lease (Gate 7, after the baseline's `s11`);
- it sends a heartbeat every interval, or every third of its shortest lease, whichever is
  shorter (at least 0.5 s), and gives a connection up when it has heard nothing for 2.5
  heartbeat intervals. It connects again after 5 s, doubling up to 300 s while that fails;
- a task's time limit is the smallest of the packet's `budget.max_seconds` and `remaining_s`;
  past it the task is stopped and reported failed with `deadline_exceeded`;
- a task with input files is refused at once with `bad_message` (it cannot fetch them yet);
- a result's files are uploaded first (HEAD, then PUT from the bytes the laptop holds), then the
  result is sent. A refused file makes the result failed: `artifact_too_large`, not retryable;
  `artifact_hash_mismatch`, retryable (Gate 7, after the baseline's `s07` and `s09`); or
  `policy_blocked` for any other refusal, not retryable. A broken transfer is tried again 10 s
  later. A result answered with a retryable error is sent again 5 s later; any other answer
  ends it (`settled`);
- every action goes to its ledger, sent in batches and acknowledged by number.

Two things the real worker cannot do are modelled for the scenarios' sake: a run may ask for an
approval before a side-effect step (in version 1 only the laptop's agent runtime asks; the
orchestrator's rules do not depend on who asks), and a capability may stop while a task runs.
"""

from __future__ import annotations

import hashlib
import json
import random
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from .faults import Fault
from .model import BudgetExceeded, BudgetStopped, ModelCallFailed, ModelError

if TYPE_CHECKING:  # pragma: no cover
    from .sim import Simulation

RETRY_FIRST_MS = 5_000
RETRY_LONGEST_MS = 300_000
RESEND_AFTER_MS = 5_000
PREPARE_LATER_MS = 10_000
TICK_MS = 500
DEFAULT_LATENCY = {"worker": [20, 120], "personal": [30, 150], "local": [0, 0], "untrusted": [20, 120]}
DEFAULT_RUN_MS = [3_000, 8_000]
DEFAULT_BANDWIDTH = 4_000_000  # bytes per second
DEFAULT_MAX_ARTIFACT = 256 * 1024 * 1024
ANSWER_MS = 1_500  # how long a simulated model answer takes
SIMULATED_OUTPUT_TOKENS = 1_600


class Clock:
    """A device's own clock: an offset and a rate in parts per million, against the laptop's."""

    def __init__(self, skew_ms: int = 0, rate_ppm: int = 1_000_000) -> None:
        self.base_t = 0
        self.base_dev = int(skew_ms)
        self.rate = int(rate_ppm)

    def device_time(self, t: int) -> int:
        return self.base_dev + (t - self.base_t) * self.rate // 1_000_000

    def laptop_time(self, device_ms: int) -> int:
        """The first laptop time at which this clock shows `device_ms`."""
        delta = device_ms - self.base_dev
        return self.base_t + -(-delta * 1_000_000 // self.rate)

    def laptop_duration(self, device_ms: int) -> int:
        return -(-int(device_ms) * 1_000_000 // self.rate)

    def set_rate(self, t: int, rate_ppm: int) -> None:
        self.base_dev = self.device_time(t)
        self.base_t = t
        self.rate = int(rate_ppm)


def _reading(value: Any, t: int) -> Any:
    """A reading that may be a constant or a timeline [[from_ms, value], ...]."""
    if isinstance(value, list):
        current = None
        for start, item in value:
            if t >= start:
                current = item
        return current
    return value


class SimDevice:
    """What every simulated device shares: its clock, its connection and its readings."""

    role = "device"

    def __init__(self, sim: "Simulation", spec: dict[str, Any], device_id: str, rng: random.Random) -> None:
        self.sim = sim
        self.spec = spec
        self.name: str = spec["name"]
        self.tier: str = spec["tier"]
        self.device_id = device_id
        self.rng = rng
        self.clock = Clock(spec.get("clock_skew_ms", 0), spec.get("clock_rate_ppm", 1_000_000))
        self.latency_range = list(spec.get("latency_ms", DEFAULT_LATENCY[self.tier]))
        self.alive = True
        self.hung_until = 0
        self.inbox: list[tuple[str, dict[str, Any]]] = []
        self.session = False
        self.connecting = False
        self.retry_wait = RETRY_FIRST_MS
        self.heard_at = 0
        self.beats: list[tuple[str, int]] = []
        self.msg_counter = 0
        self.overrides: dict[str, Any] = {}
        self.beats_held_until = 0
        self.dead_token = 0
        self.beat_token = 0

    # ---- time ----

    def dev_now(self) -> int:
        return self.clock.device_time(self.sim.now)

    def later(self, device_ms: int) -> int:
        return self.sim.now + self.clock.laptop_duration(max(0, device_ms))

    @property
    def beat_ms(self) -> int:
        return int(self.sim.orch_config["heartbeat_ms"])

    def hung(self) -> bool:
        return self.sim.now < self.hung_until

    # ---- readings ----

    def reading(self, name: str) -> Any:
        if name in self.overrides:
            return self.overrides[name]
        return _reading(self.spec.get(name), self.sim.now)

    def running_capability(self, capability: str) -> bool:
        running = self.overrides.get("running", {}).get(capability)
        if running is not None:
            return bool(running)
        value = _reading(self.spec.get("running", {}).get(capability, True), self.sim.now)
        return bool(value)

    def status(self) -> dict[str, Any]:
        """What a heartbeat says about the device."""
        out: dict[str, Any] = {}
        for name in ("battery_pct", "charging", "thermal_level", "storage_free_mb"):
            value = self.reading(name)
            if value is not None:
                out[name] = value
        shizuku = "shizuku" in self.spec.get("capabilities", {})
        if shizuku:
            out["shizuku_running"] = self.running_capability("shizuku")
        return out

    # ---- messages ----

    def new_msg_id(self) -> str:
        self.msg_counter += 1
        return f"m-{self.name}-{self.msg_counter}"

    def send(self, kind: str, body: dict[str, Any]) -> bool:
        if not self.alive or not self.session:
            return False
        return self.sim.net.send_up(self, kind, body)

    def receive(self, kind: str, body: dict[str, Any]) -> None:
        if not self.alive:
            return
        if self.hung():
            self.inbox.append((kind, body))
            return
        self.heard_at = self.dev_now()
        self.arm_dead_check()
        self.on_message(kind, body)

    def on_message(self, kind: str, body: dict[str, Any]) -> None:  # pragma: no cover - overridden
        pass

    # ---- connection ----

    def start(self) -> None:
        at = self.spec.get("connect_at_ms", 1_000)
        if at is not None:
            self.sim.at(int(at), self.try_connect, order=3)

    def try_connect(self) -> None:
        if not self.alive or self.session or self.connecting:
            return
        if self.hung():
            self.sim.at(self.hung_until, self.try_connect, order=3)
            return
        self.connecting = True
        self.sim.net.connect(self)

    def on_connect_failed(self) -> None:
        self.connecting = False
        if not self.alive:
            return
        wait = self.retry_wait
        self.retry_wait = min(self.retry_wait * 2, RETRY_LONGEST_MS)
        self.sim.at(self.later(wait), self.try_connect, order=3)

    def on_session_up(self) -> None:
        self.connecting = False
        self.session = True
        self.retry_wait = RETRY_FIRST_MS
        self.heard_at = self.dev_now()
        self.beats = []
        self.arm_dead_check()
        self.after_session_up()
        self.beat_token += 1
        self.sim.at(self.sim.now, self.heartbeat_tick, self.beat_token, order=4, background=True)

    def after_session_up(self) -> None:
        pass

    def on_session_lost(self, reason: str) -> None:
        """The device's side of the connection is gone."""
        if not self.session:
            return
        self.session = False
        self.connecting = False
        self.beats = []
        self.after_session_lost(reason)
        if self.alive:
            self.sim.at(self.later(RETRY_FIRST_MS), self.try_connect, order=3)

    def after_session_lost(self, reason: str) -> None:
        pass

    def arm_dead_check(self) -> None:
        self.dead_token += 1
        limit = self.beat_ms * 5 // 2
        due = self.clock.laptop_time(self.heard_at + limit) + 1
        self.sim.at(max(due, self.sim.now + 1), self.dead_check, self.dead_token, order=4, background=True)

    def dead_check(self, token: int) -> None:
        if token != self.dead_token or not self.session or not self.alive:
            return
        if self.hung():
            self.sim.at(self.hung_until, self.dead_check, token, order=4, background=True)
            return
        if self.dev_now() - self.heard_at > self.beat_ms * 5 // 2:
            # The laptop has said nothing for too long: this connection is dead.
            self.sim.net.close_from_device(self, "silent")
            self.on_session_lost("silent")

    # ---- heartbeats ----

    def leases_held(self) -> list[str]:
        return []

    def free_slots(self) -> int:
        return 0

    def beat_interval(self) -> int:
        return self.beat_ms

    def heartbeat_tick(self, token: int) -> None:
        if token != self.beat_token or not self.alive or not self.session:
            return
        if self.hung():
            self.sim.at(self.hung_until, self.heartbeat_tick, token, order=4, background=True)
            return
        if self.sim.now >= self.beats_held_until:
            msg_id = self.new_msg_id()
            body = {"msg_id": msg_id, "leases": self.leases_held(), "free_slots": self.free_slots()}
            body.update(self.status())
            self.beats = (self.beats + [(msg_id, self.dev_now())])[-8:]
            self.send("heartbeat", body)
        self.sim.at(self.later(self.beat_interval()), self.heartbeat_tick, token, order=4, background=True)

    # ---- faults on the device itself ----

    def crash(self, reboot_after_ms: int | None) -> None:
        if not self.alive:
            return
        if self.session:
            self.sim.net.close_from_device(self, "crash")
        self.session = False
        self.connecting = False
        self.alive = False
        self.on_crash()
        if reboot_after_ms is not None:
            self.sim.at(self.sim.now + int(reboot_after_ms), self.reboot, order=3)

    def on_crash(self) -> None:
        pass

    def reboot(self) -> None:
        self.alive = True
        self.inbox.clear()
        self.retry_wait = RETRY_FIRST_MS
        self.on_reboot()
        self.try_connect()

    def on_reboot(self) -> None:
        pass

    def hang(self, for_ms: int) -> None:
        self.hung_until = max(self.hung_until, self.sim.now + int(for_ms))
        self.sim.at(self.hung_until, self.unhang, order=2)

    def unhang(self) -> None:
        if self.hung() or not self.alive:
            return
        # On waking it checks its leases before anything else.
        self.on_wake()
        if self.session and self.dev_now() - self.heard_at > self.beat_ms * 5 // 2:
            self.sim.net.close_from_device(self, "silent")
            self.on_session_lost("silent")
            self.inbox.clear()
            return
        pending, self.inbox = self.inbox, []
        for kind, body in pending:
            self.receive(kind, body)

    def on_wake(self) -> None:
        pass


# ---------------------------------------------------------------------------------------------
# The worker phone
# ---------------------------------------------------------------------------------------------


@dataclass
class Run:
    task_id: str
    attempt: int
    lease_id: str
    key: str
    spec: dict[str, Any]
    packet: dict[str, Any]
    work_ms: int
    done_ms: int = 0
    phase_started: int = 0
    paused: bool = False
    approval_at: int | None = None
    approval_id: str | None = None
    approved: bool = False
    token: int = 0
    inputs: list[str] = field(default_factory=list)
    inputs_correct: bool = True
    taint: list[str] = field(default_factory=list)
    started_t: int = 0
    fail_at: int | None = None
    fail_error: dict[str, Any] | None = None
    fail_fault: str | None = None


class Worker(SimDevice):
    role = "worker"

    def __init__(self, sim: "Simulation", spec: dict[str, Any], device_id: str, rng: random.Random) -> None:
        super().__init__(sim, spec, device_id, rng)
        self.slots = int(spec.get("slots", 1))
        self.leases: dict[str, dict[str, Any]] = {}
        self.running: dict[tuple[str, int], Run] = {}
        self.outbox: list[dict[str, Any]] = []
        self.done: dict[tuple[str, int], dict[str, Any]] = {}
        self.ledger: list[dict[str, Any]] = []
        self.ledger_acked = 0
        self.ledger_in_flight = 0
        self.claims: dict[str, tuple[str, int]] = {}
        self.uploads: dict[str, dict[str, Any]] = {}
        self.run_token = 0
        self.lease_token = 0
        self.policy = dict(spec.get("policy", {}))
        self.bandwidth = int(spec.get("bandwidth_bps", DEFAULT_BANDWIDTH))

    # -- heartbeat contents --

    def leases_held(self) -> list[str]:
        return list(self.leases)

    def free_slots(self) -> int:
        return max(0, self.slots - len(self.running))

    def beat_interval(self) -> int:
        thirds = [lease["lease_ms"] // 3 for lease in self.leases.values()]
        if not thirds:
            return self.beat_ms
        return max(500, min(min(thirds), self.beat_ms))

    # -- the ledger --

    def log(self, task_id: str, attempt: int, action: str, target: str, duration_ms: int, ok: bool) -> None:
        entry = {
            "seq": len(self.ledger) + 1,
            "task_id": task_id,
            "attempt": attempt,
            "action": action,
            "target": target,
            "duration_ms": int(duration_ms),
            "ok": bool(ok),
            "at": self.dev_now(),
        }
        self.ledger.append(entry)
        self.send_ledger()

    def send_ledger(self) -> None:
        if not self.session or self.ledger_in_flight:
            return
        entries = [entry for entry in self.ledger if entry["seq"] > self.ledger_acked][:100]
        if not entries:
            return
        if self.send("ledger", {"msg_id": self.new_msg_id(), "entries": entries}):
            self.ledger_in_flight = len(entries)

    # -- connection --

    def after_session_up(self) -> None:
        self.ledger_in_flight = 0
        # Whatever waited for the laptop goes now: results after their files, then the ledger.
        for pending in list(self.outbox):
            pending["preparing"] = False
            self.prepare(pending)
        self.send_ledger()

    def after_session_lost(self, reason: str) -> None:
        self.ledger_in_flight = 0
        self.claims.clear()
        for pending in self.outbox:
            pending["preparing"] = False
        self.uploads.clear()

    # -- messages from the laptop --

    def on_message(self, kind: str, body: dict[str, Any]) -> None:
        if kind == "offer":
            self.offered(body)
        elif kind == "cancel":
            self.stop_task(body["task_id"], "task.cancel")
        elif kind == "heartbeat_ack":
            sent = next((at for beat_id, at in self.beats if beat_id == body.get("re")), None)
            if sent is not None:
                self.renewed(body, sent)
        elif kind == "ack":
            self.settled(body["re"])
        elif kind == "ledger_ack":
            self.ledger_acked = max(self.ledger_acked, int(body["up_to_seq"]))
            self.ledger_in_flight = 0
            self.send_ledger()
        elif kind == "error":
            self.on_error(body)
        elif kind == "art_status":
            self.on_art_status(body)
        elif kind == "approval_granted":
            self.on_approval_granted(body)

    def on_error(self, body: dict[str, Any]) -> None:
        re = body.get("re")
        if any(pending["msg_id"] == re for pending in self.outbox):
            if body.get("retryable"):
                self.sim.at(self.later(RESEND_AFTER_MS), self.resend, re, order=5)
            else:
                self.settled(re)
            return
        claim = self.claims.pop(re, None)
        if claim is not None:
            # The laptop holds no lease of ours for it: stop.
            self.stop_one(claim[0], claim[1], "lease.refused")
            for lease_id, lease in list(self.leases.items()):
                if (lease["task_id"], lease["attempt"]) == claim:
                    del self.leases[lease_id]

    def resend(self, msg_id: str) -> None:
        for pending in self.outbox:
            if pending["msg_id"] == msg_id:
                pending["preparing"] = False
                self.prepare(pending)

    def renewed(self, ack: dict[str, Any], sent_at: int) -> None:
        for lease_id in ack.get("renewed", []):
            lease = self.leases.get(lease_id)
            if lease is not None:
                # Counted from when the heartbeat was sent: the worker gives up first.
                lease["valid_until"] = max(lease["valid_until"], sent_at + lease["lease_ms"])
                self.watch_lease(lease_id)
        for lease_id in ack.get("abandon", []):
            lease = self.leases.pop(lease_id, None)
            if lease is not None:
                self.sim.trace_device(self, "lease", lease["task_id"], op="abandoned", lease_id=lease_id, attempt=lease["attempt"])
                self.stop_one(lease["task_id"], lease["attempt"], "lease.abandon")

    def watch_lease(self, lease_id: str) -> None:
        lease = self.leases[lease_id]
        self.lease_token += 1
        lease["token"] = self.lease_token
        due = self.clock.laptop_time(lease["valid_until"])
        self.sim.at(max(due, self.sim.now), self.check_lease, lease_id, self.lease_token, order=4, background=True)

    def check_lease(self, lease_id: str, token: int) -> None:
        lease = self.leases.get(lease_id)
        if lease is None or lease.get("token") != token or not self.alive:
            return
        if self.hung():
            self.sim.at(self.hung_until, self.check_lease, lease_id, token, order=4, background=True)
            return
        if lease["valid_until"] <= self.dev_now():
            del self.leases[lease_id]
            self.sim.trace_device(self, "lease", lease["task_id"], op="lost", lease_id=lease_id, attempt=lease["attempt"])
            self.stop_one(lease["task_id"], lease["attempt"], "lease.lost")

    def on_wake(self) -> None:
        for lease_id, lease in list(self.leases.items()):
            if lease["valid_until"] <= self.dev_now():
                del self.leases[lease_id]
                self.sim.trace_device(self, "lease", lease["task_id"], op="lost", lease_id=lease_id, attempt=lease["attempt"])
                self.stop_one(lease["task_id"], lease["attempt"], "lease.lost")

    # -- offers --

    def decline_reason(self) -> tuple[str, str] | None:
        if len(self.running) >= self.slots:
            return ("busy", "Every slot is taken.")
        charge = self.reading("battery_pct")
        minimum = self.policy.get("battery_min_pct")
        if minimum is not None and charge is not None and charge < minimum and self.reading("charging") is not True:
            return ("battery", f"Charge is {charge} percent.")
        heat = self.reading("thermal_level")
        maximum = self.policy.get("thermal_max")
        if maximum is not None and heat is not None and heat > maximum:
            return ("heat", f"Heat level is {heat}.")
        return None

    def offered(self, offer: dict[str, Any]) -> None:
        task_id, attempt, lease_id = offer["task_id"], offer["attempt"], offer["lease_id"]
        key = (task_id, attempt)
        self.sim.trace_device(self, "routing", task_id, op="offer_received", attempt=attempt, lease_id=lease_id)
        fault = self.sim.faults.take("worker", "offer", device=self.name, task=self.sim.key_of(task_id), attempt=attempt, what=("slow_claim",))
        if fault is not None:
            delay = int(fault.args.get("delay_ms", 40_000))
            self.sim.record_fault(fault, task_id=task_id, device=self, note=f"the offer is answered {delay} ms late")
            self.sim.at(self.later(delay), self._offered, offer, order=5)
            return
        self._offered(offer)

    def _offered(self, offer: dict[str, Any]) -> None:
        if not self.alive:
            return
        task_id, attempt, lease_id = offer["task_id"], offer["attempt"], offer["lease_id"]
        key = (task_id, attempt)
        done = self.done.get(key)
        if done is not None:
            # An offer that comes twice: the result recorded the first time is the answer.
            self.sim.trace_device(self, "routing", task_id, op="offer_repeat", attempt=attempt, answer="recorded_result")
            self.send("result", {"msg_id": done["msg_id"], "report": done["result"]})
            self.log(task_id, attempt, "offer.repeat", "", 0, True)
            return
        if key in self.running or any((p["result"]["task_id"], p["result"]["attempt"]) == key for p in self.outbox):
            self.sim.trace_device(self, "routing", task_id, op="offer_repeat", attempt=attempt, answer="ignored")
            return
        reason = self.decline_reason()
        if reason is not None:
            self.send("decline", {"task_id": task_id, "attempt": attempt, "lease_id": lease_id, "reason": reason[0], "detail": reason[1]})
            self.sim.trace_device(self, "lease", task_id, op="decline", attempt=attempt, lease_id=lease_id, reason=reason[0])
            self.log(task_id, attempt, "task.decline", reason[1], 0, True)
            return
        msg_id = self.new_msg_id()
        self.leases[lease_id] = {"task_id": task_id, "attempt": attempt, "lease_ms": int(offer["lease_ms"]), "valid_until": self.dev_now() + int(offer["lease_ms"])}
        self.watch_lease(lease_id)
        self.claims[msg_id] = key
        self.send("claim", {"msg_id": msg_id, "task_id": task_id, "attempt": attempt, "lease_id": lease_id})
        self.sim.trace_device(self, "lease", task_id, op="claim", attempt=attempt, lease_id=lease_id, msg_id=msg_id)
        self.sim.claim_hook(self, task_id, attempt)
        packet = offer["packet"]
        spec = self.sim.spec_of(task_id)
        if packet.get("inputs", {}).get("input_artifacts"):
            # Said plainly rather than run without its files.
            self.log(task_id, attempt, "task.refuse", "input files", 0, False)
            run = Run(task_id, attempt, lease_id, self.sim.key_of(task_id), spec, packet, 0, started_t=self.sim.now)
            self.running[key] = run
            self.sim.trace_device(self, "task", task_id, op="exec_start", attempt=attempt, lease_id=lease_id, inputs=[], inputs_correct=True)
            error = {"code": "bad_message", "message": "This worker cannot fetch a task's input files yet.", "retryable": False}
            self.finish(run, outcome="failed", error=error, exit_code=None, stopped=None)
            return
        self.start_run(task_id, attempt, lease_id, spec, packet)

    # -- running a task --

    def start_run(self, task_id: str, attempt: int, lease_id: str, spec: dict[str, Any], packet: dict[str, Any]) -> None:
        low, high = spec.get("run_ms", self.spec.get("run_ms", DEFAULT_RUN_MS))
        work = self.rng.randint(low, high)
        inputs, inputs_correct, taint = self.sim.inputs_of(task_id)
        run = Run(task_id, attempt, lease_id, self.sim.key_of(task_id), spec, packet, work, inputs=inputs,
                  inputs_correct=inputs_correct, taint=list(taint), started_t=self.sim.now)
        approval = spec.get("approval")
        if approval is not None and approval.get("mode", "ask") == "ask":
            run.approval_at = int(work * float(approval.get("at", 0.5)))
        self.running[(task_id, attempt)] = run
        self.log(task_id, attempt, "task.start", f"{packet.get('inputs', {}).get('action', 'probe')}: {run.key}", 0, True)
        self.sim.trace_device(self, "task", task_id, op="exec_start", attempt=attempt, lease_id=lease_id, inputs=inputs, inputs_correct=inputs_correct)
        # What can make the run fail before its end.
        for capability in spec.get("needs_running", []):
            if not self.running_capability(capability):
                run.fail_at = min(TICK_MS, work)
                run.fail_error = {"code": "internal", "message": f"{capability} is not running on this phone.", "retryable": True}
        fault = self.sim.faults.take("worker", "claim", device=self.name, task=run.key, attempt=attempt, what=("bad_tool_call",))
        if fault is not None:
            run.fail_at = work * 3 // 10
            run.fail_error = {
                "code": "bad_message",
                "message": "The run called a tool that does not exist: " + str(fault.args.get("tool", "files.frobnicate")) + ".",
                "retryable": bool(fault.args.get("retryable", False)),
            }
            run.fail_fault = fault.id
            self.sim.record_fault(fault, task_id=task_id, device=self, note="the run will call a tool that does not exist")
        limit = self.time_limit(packet)
        if limit is not None:
            self.sim.at(self.later(limit), self.time_out, task_id, attempt, order=5, background=True)
        self.continue_run(run)

    def time_limit(self, packet: dict[str, Any]) -> int | None:
        limits = [value for value in (
            (packet.get("budget") or {}).get("max_seconds"),
            packet.get("remaining_s"),
        ) if value is not None]
        return min(limits) * 1_000 if limits else None

    def continue_run(self, run: Run) -> None:
        """Schedules the next point of the run: its failure, its approval step, or its end."""
        self.run_token += 1
        run.token = self.run_token
        run.phase_started = self.dev_now()
        targets = [run.work_ms]
        if run.fail_at is not None:
            targets.append(run.fail_at)
        if run.approval_at is not None and not run.approved and run.approval_id is None:
            targets.append(run.approval_at)
        target = max(run.done_ms, min(targets))
        self.sim.at(self.later(target - run.done_ms), self.run_point, run.task_id, run.attempt, run.token, order=5, background=True)

    def run_point(self, task_id: str, attempt: int, token: int) -> None:
        run = self.running.get((task_id, attempt))
        if run is None or run.token != token or run.paused or not self.alive:
            return
        if self.hung():
            self.sim.at(self.hung_until, self.run_point, task_id, attempt, token, order=5, background=True)
            return
        run.done_ms += self.dev_now() - run.phase_started
        if run.fail_at is not None and run.done_ms >= run.fail_at:
            self.finish(run, outcome="failed", error=run.fail_error, exit_code=1, stopped=None)
            return
        if run.approval_at is not None and not run.approved and run.approval_id is None and run.done_ms >= run.approval_at:
            run.paused = True
            approval = run.spec["approval"]
            run.approval_id = "pending"
            self.send("approval_needed", {
                "task_id": task_id, "attempt": attempt, "lease_id": run.lease_id,
                "tool": approval["tool"], "tool_class": approval.get("class", "side_effect"),
                "arguments": approval.get("arguments", {}), "step": approval.get("step", "side-effect"),
            })
            return
        if run.done_ms >= run.work_ms:
            if run.spec.get("approval", {}).get("mode") == "class_grants":
                self.side_effect(run, approval_id=None, grant="task_class")
            self.finish(run, outcome=None, error=None, exit_code=0, stopped=None)
            return
        self.continue_run(run)

    def on_approval_granted(self, body: dict[str, Any]) -> None:
        run = self.running.get((body["task_id"], body["attempt"]))
        if run is None or not run.paused:
            return
        run.paused = False
        run.approved = True
        run.approval_id = body.get("approval_id")
        self.side_effect(run, approval_id=run.approval_id, grant=None)
        self.continue_run(run)

    def side_effect(self, run: Run, *, approval_id: str | None, grant: str | None) -> None:
        approval = run.spec.get("approval", {})
        self.sim.side_effect(self, run.task_id, run.attempt, approval.get("step", "side-effect"), approval.get("tool", "files.write"),
                             approval.get("class", "side_effect"), approval.get("arguments", {}), approval_id, grant)

    def time_out(self, task_id: str, attempt: int) -> None:
        run = self.running.get((task_id, attempt))
        if run is None or not self.alive:
            return
        error = {"code": "deadline_exceeded", "message": "The task ran out of time and was stopped.", "retryable": False}
        self.finish(run, outcome="failed", error=error, exit_code=None, stopped="timed_out")

    def capability_stopped(self, capability: str, fault: Fault) -> None:
        self.overrides.setdefault("running", {})[capability] = False
        for run in list(self.running.values()):
            if capability in run.spec.get("needs_running", []):
                run.done_ms += self.dev_now() - run.phase_started
                run.phase_started = self.dev_now()
                run.fail_at = run.done_ms + TICK_MS
                run.fail_error = {"code": "internal", "message": f"{capability} stopped while the task ran.", "retryable": True}
                run.fail_fault = fault.id
                self.continue_run(run)

    def stop_one(self, task_id: str, attempt: int, why: str) -> None:
        run = self.running.get((task_id, attempt))
        if run is None:
            return
        self.log(task_id, attempt, why, "", 0, True)
        self.finish(run, outcome=None, error=None, exit_code=None, stopped="told", why=why)

    def stop_task(self, task_id: str, why: str) -> None:
        for (running_task, attempt) in [key for key in self.running if key[0] == task_id]:
            self.stop_one(running_task, attempt, why)
        for lease_id in [lid for lid, lease in self.leases.items() if lease["task_id"] == task_id]:
            del self.leases[lease_id]

    def finish(self, run: Run, *, outcome: str | None, error: dict[str, Any] | None, exit_code: int | None, stopped: str | None, why: str = "") -> None:
        """A task ended. Keeps the result in the outbox and prepares it; none when it was told to stop."""
        key = (run.task_id, run.attempt)
        self.running.pop(key, None)
        run.token = -1
        reason = {"told": why.replace("task.", "").replace("lease.", "lease_") or "told", "timed_out": "timed_out"}.get(stopped or "", "finished")
        self.sim.trace_device(self, "task", run.task_id, op="exec_stop", attempt=run.attempt, lease_id=run.lease_id, reason=reason)
        if stopped == "told":
            self.leases.pop(run.lease_id, None)
            self.log(run.task_id, run.attempt, "task.stopped", run.key, self.dev_now() - self.clock.device_time(run.started_t), True)
            return
        spec = run.spec
        if outcome is None:
            outcome = spec.get("outcome", "succeeded")
            if outcome == "failed":
                error = dict(spec.get("error") or {"code": "internal", "message": "The part failed.", "retryable": False})
                error.setdefault("message", "The part failed.")
                error.setdefault("retryable", False)
                exit_code = 1
        ok = outcome == "succeeded" and error is None
        made = self.sim.artifacts_of(run.task_id) if ok else []
        result = {
            "task_id": run.task_id,
            "attempt": run.attempt,
            "lease_id": run.lease_id,
            "outcome": "succeeded" if ok else "failed",
            "exit_code": exit_code if exit_code is not None or not ok else 0,
            "summary": spec.get("summary", f"{run.key} done.") if ok else "",
            "artifacts": [{"name": a["name"], "sha256": a["sha256"], "size_bytes": a["size_bytes"]} for a in made],
            "run_ms": max(0, self.dev_now() - self.clock.device_time(run.started_t)),
        }
        if result["exit_code"] is None:
            del result["exit_code"]
        if not ok:
            result["error"] = error or {"code": "internal", "message": "The task failed.", "retryable": True}
        truth = {"correct": run.inputs_correct, "taint": list(run.taint), "defects": [], "files": {a["name"]: dict(a) for a in made}}
        if run.fail_fault:
            truth["taint"].append(run.fail_fault)
        self.apply_finish_faults(run, result, truth)
        target = f"exit {result.get('exit_code')}: {run.key}" if "exit_code" in result else run.key
        self.log(run.task_id, run.attempt, "task.exit", target, result["run_ms"], ok)
        for artifact in result["artifacts"]:
            self.log(run.task_id, run.attempt, "file.made", artifact["name"], 0, True)
        pending = {"msg_id": self.new_msg_id(), "result": result, "truth": truth, "preparing": False, "refused": None, "index": 0}
        self.outbox.append(pending)
        self.prepare(pending)

    def apply_finish_faults(self, run: Run, result: dict[str, Any], truth: dict[str, Any]) -> None:
        sim = self.sim
        for what in ("malformed_result",):
            fault = sim.faults.take("worker", "finish", device=self.name, task=run.key, attempt=run.attempt, what=(what,))
            if fault is not None:
                truth["defects"].append("malformed")
                truth["malformed"] = True
                sim.record_fault(fault, task_id=run.task_id, device=self, note="the result will fail its schema")
        nothing = "it fired on a result with no output to change"
        fault = sim.faults.take("worker", "finish", device=self.name, task=run.key, attempt=run.attempt, what=("wrong_output", "poison_output"))
        if fault is not None and result["outcome"] == "succeeded":
            truth["correct"] = False
            truth["taint"].append(fault.id)
            sim.record_fault(fault, task_id=run.task_id, device=self, note="the output is well formed and wrong")
        elif fault is not None:
            sim.record_fault(fault, task_id=run.task_id, device=self, note=nothing)
        fault = sim.faults.take("worker", "finish", device=self.name, task=run.key, attempt=run.attempt, what=("drop_required_output",))
        if fault is not None and result["outcome"] == "succeeded" and result["artifacts"]:
            dropped = result["artifacts"].pop(0)
            truth["defects"].append("missing_required")
            truth["correct"] = False
            truth["taint"].append(fault.id)
            sim.record_fault(fault, task_id=run.task_id, device=self, note=f"the result leaves out {dropped['name']}")
        elif fault is not None:
            sim.record_fault(fault, task_id=run.task_id, device=self, note=nothing)
        fault = sim.faults.take("worker", "finish", device=self.name, task=run.key, attempt=run.attempt, what=("poison_artifact",))
        if fault is not None and result["outcome"] == "succeeded" and result["artifacts"]:
            name = result["artifacts"][0]["name"]
            truth["files"][name]["content_ok"] = False
            truth["defects"].append("corrupt_artifact")
            truth["taint"].append(fault.id)
            sim.record_fault(fault, task_id=run.task_id, device=self, note=f"{name} is written wrong")
        elif fault is not None:
            sim.record_fault(fault, task_id=run.task_id, device=self, note=nothing)

    # -- uploads, then the result --

    def prepare(self, pending: dict[str, Any]) -> None:
        if pending["preparing"] or not self.session or not self.alive:
            return
        pending["preparing"] = True
        pending["index"] = 0
        pending["refused"] = None
        self.upload_next(pending)

    def upload_next(self, pending: dict[str, Any]) -> None:
        if pending not in self.outbox or not self.session:
            pending["preparing"] = False
            return
        artifacts = pending["result"]["artifacts"]
        if pending["index"] >= len(artifacts):
            self.send_result(pending)
            return
        artifact = artifacts[pending["index"]]
        truth = pending["truth"]["files"].get(artifact["name"], {})
        if truth.get("missing"):
            pending["index"] += 1
            self.upload_next(pending)
            return
        fault = self.sim.faults.take("worker", "upload", device=self.name, task=self.sim.key_of(artifact_task(pending)),
                                     attempt=pending["result"]["attempt"], artifact=artifact["name"], what=("missing_upload",))
        if fault is not None:
            # A name for content nobody uploaded: with content-addressed files, the same bytes
            # uploaded by an earlier attempt would not be missing.
            truth["missing"] = True
            artifact["sha256"] = hashlib.sha256(f"phantom/{artifact['name']}/{fault.id}".encode()).hexdigest()
            pending["truth"]["defects"].append("missing_artifact")
            self.sim.record_fault(fault, task_id=artifact_task(pending), device=self, note=f"{artifact['name']} is never uploaded")
            self.sim.trace_device(self, "artifact", artifact_task(pending), op="skipped", name=artifact["name"], sha256=artifact["sha256"])
            pending["index"] += 1
            self.upload_next(pending)
            return
        msg_id = self.new_msg_id()
        self.uploads[msg_id] = {"pending": pending, "artifact": artifact, "stage": "head"}
        self.send("art_head", {"msg_id": msg_id, "sha256": artifact["sha256"], "task_id": artifact_task(pending)})

    def on_art_status(self, body: dict[str, Any]) -> None:
        upload = self.uploads.pop(body.get("re"), None)
        if upload is None:
            return
        pending, artifact = upload["pending"], upload["artifact"]
        if pending not in self.outbox:
            return
        code = body.get("code")
        if code in ("artifact_too_large", "artifact_hash_mismatch", "policy_blocked", "not_paired"):
            # The laptop refused the file: the result says so, and leaves the file out.
            mapped = code if code in ("artifact_too_large", "artifact_hash_mismatch") else "policy_blocked"
            pending["refused"] = {
                "code": mapped,
                "message": f"The laptop refused the file {artifact['name']}.",
                "retryable": mapped == "artifact_hash_mismatch",
            }
            pending["index"] += 1
            self.upload_next(pending)
            return
        if body.get("complete"):
            pending["index"] += 1
            self.upload_next(pending)
            return
        received = int(body.get("received_bytes", 0))
        total = int(artifact["size_bytes"])
        truth = pending["truth"]["files"].get(artifact["name"], {})
        content_ok = truth.get("content_ok", True)
        task_key = self.sim.key_of(artifact_task(pending))
        attempt = pending["result"]["attempt"]
        for what in ("corrupt", "truncate"):
            fault = self.sim.faults.take("worker", "upload", device=self.name, task=task_key, attempt=attempt, artifact=artifact["name"], what=(what,))
            if fault is not None:
                content_ok = False
                truth["content_ok"] = False
                pending["truth"]["defects"].append("corrupt_artifact")
                self.sim.record_fault(fault, task_id=artifact_task(pending), device=self,
                                      note=f"{artifact['name']}: " + ("a byte changes on the way" if what == "corrupt" else "the file is cut short"))
        end = total
        interrupted = False
        fault = self.sim.faults.take("worker", "upload", device=self.name, task=task_key, attempt=attempt, artifact=artifact["name"], what=("interrupt",))
        if fault is not None and total - received > 1:
            fraction = float(fault.args.get("fraction", 0.4))
            end = max(received + 1, min(total - 1, received + int((total - received) * fraction)))
            interrupted = True
            self.sim.record_fault(fault, task_id=artifact_task(pending), device=self,
                                  note=f"{artifact['name']}: the transfer breaks after {end} of {total} bytes")
        elif fault is not None:
            self.sim.record_fault(fault, task_id=artifact_task(pending), device=self,
                                  note=f"{artifact['name']}: too few bytes were left to break the transfer")
        duration = (end - received) * 1000 // max(1, self.bandwidth)
        msg_id = self.new_msg_id()
        if not interrupted:
            self.uploads[msg_id] = {"pending": pending, "artifact": artifact, "stage": "put"}
        self.sim.trace_device(self, "artifact", artifact_task(pending), op="upload_start", name=artifact["name"], sha256=artifact["sha256"],
                              size_bytes=total, from_bytes=received)
        self.sim.net.send_up(self, "art_put", {
            "msg_id": msg_id, "sha256": artifact["sha256"], "task_id": artifact_task(pending), "name": artifact["name"],
            "from": received, "to": end, "total": total, "content_ok": content_ok, "interrupted": interrupted,
        }, extra_ms=duration)
        if interrupted:
            # The connection failed: the result tries again in a while.
            pending["preparing"] = False
            self.sim.at(self.later(duration + PREPARE_LATER_MS), self.prepare_again, pending["msg_id"], order=5)

    def prepare_again(self, msg_id: str) -> None:
        for pending in self.outbox:
            if pending["msg_id"] == msg_id:
                self.prepare(pending)

    def send_result(self, pending: dict[str, Any]) -> None:
        result = pending["result"]
        if pending["refused"] is not None:
            result["outcome"] = "failed"
            result["artifacts"] = []
            result["error"] = pending["refused"]
            result["summary"] = ""
        body: dict[str, Any] = {"msg_id": pending["msg_id"], "report": result}
        truth = pending["truth"]
        if truth.get("malformed"):
            broken = dict(result)
            broken["outcome"] = "maybe"
            broken.pop("lease_id", None)
            body = {"msg_id": pending["msg_id"], "report": broken}
        self.sim.trace_device(self, "task", result["task_id"], op="result_sent", attempt=result["attempt"], lease_id=result["lease_id"],
                              outcome=body["report"].get("outcome"), msg_id=pending["msg_id"], summary=result.get("summary", ""),
                              error=result.get("error"), artifacts=result.get("artifacts", []), correct=bool(truth["correct"] and not truth["defects"]),
                              taint=sorted(set(truth["taint"])), defects=sorted(set(truth["defects"])))
        self.sim.truths[(self.device_id, pending["msg_id"])] = truth
        self.sim.dup_hook(self, "result", body)
        self.send("result", body)

    def settled(self, msg_id: str) -> None:
        for index, pending in enumerate(self.outbox):
            if pending["msg_id"] == msg_id:
                del self.outbox[index]
                result = pending["result"]
                self.leases.pop(result["lease_id"], None)
                self.done[(result["task_id"], result["attempt"])] = {"msg_id": msg_id, "result": result}
                return

    # -- crashes --

    def on_crash(self) -> None:
        for run in list(self.running.values()):
            self.sim.trace_device(self, "task", run.task_id, op="exec_stop", attempt=run.attempt, lease_id=run.lease_id, reason="crashed")
        # Memory is lost; the outbox, the record of results and the ledger are on the disk.
        self.running.clear()
        self.leases.clear()
        self.claims.clear()
        self.uploads.clear()
        self.ledger_in_flight = 0
        for pending in self.outbox:
            pending["preparing"] = False

    def on_reboot(self) -> None:
        # A worker that stopped without ending its tasks left them running: they end now.
        self.sim.trace_device(self, "heartbeat", None, op="session", state="rebooted")


def artifact_task(pending: dict[str, Any]) -> str:
    return pending["result"]["task_id"]


# ---------------------------------------------------------------------------------------------
# The N30's bridge
# ---------------------------------------------------------------------------------------------


class N30(SimDevice):
    """The owner's phone: it submits tasks, is told how they stand, and answers approvals."""

    role = "n30"

    def __init__(self, sim: "Simulation", spec: dict[str, Any], device_id: str, rng: random.Random) -> None:
        super().__init__(sim, spec, device_id, rng)
        self.outbox: list[dict[str, Any]] = []
        self.answers: dict[str, list[str]] = {}
        self.told: dict[str, dict[str, Any]] = {}

    def submit(self, key: str, body: dict[str, Any]) -> None:
        msg = {"msg_id": self.new_msg_id(), "kind": "submit", "body": body, "key": key}
        self.outbox.append(msg)
        self.sim.trace_device(self, "task", None, op="submit_queued", key=key, msg_id=msg["msg_id"], connected=self.session)
        self.send_one(msg)

    def send_one(self, msg: dict[str, Any]) -> None:
        if not self.session:
            return
        payload = {"msg_id": msg["msg_id"], "key": msg.get("key")}
        payload.update(msg["body"])
        if self.send(msg["kind"], payload) and msg["kind"] == "submit":
            self.sim.dup_hook(self, "submit", payload)

    def after_session_up(self) -> None:
        for msg in list(self.outbox):
            self.send_one(msg)

    def on_message(self, kind: str, body: dict[str, Any]) -> None:
        if kind in ("accepted", "ack"):
            self.outbox = [msg for msg in self.outbox if msg["msg_id"] != body.get("re")]
        elif kind == "task_state":
            note = body["note"]
            self.told[note["task_id"]] = note
            self.sim.trace_device(self, "task", note["task_id"], op="origin_notified", state=note["state"],
                                  summary=note.get("summary"), error_code=(note.get("error") or {}).get("code"))
            self.send("note_ack", {"task_id": note["task_id"], "version": note["version"]})
        elif kind == "approval_request":
            key = self.sim.key_of(body["task_id"])
            spec = self.sim.spec_of(body["task_id"]).get("approval", {})
            answers = self.answers.setdefault(key, list(spec.get("answers", [])))
            if answers:
                decision = answers.pop(0)
                self.sim.at(self.sim.now + int(spec.get("answer_after_ms", 20_000)), self.answer, body["approval_id"], decision, order=6)

    def answer(self, approval_id: str, decision: str) -> None:
        msg = {"msg_id": self.new_msg_id(), "kind": "approval_answer", "body": {"approval_id": approval_id, "decision": decision}}
        self.outbox.append(msg)
        self.send_one(msg)


# ---------------------------------------------------------------------------------------------
# The laptop's agent runtime
# ---------------------------------------------------------------------------------------------


class ScriptedClient:
    """Stands in for the SDK client in a deterministic run: the planner's and the aggregator's
    answers come from the scenario, with fixed token counts, and nothing leaves the process."""

    def __init__(self) -> None:
        self.messages = self
        self.calls = 0
        self.next: tuple[str, str] = ("ok", "{}")

    def answer_next(self, kind: str, text: str = "") -> None:
        self.next = (kind, text)

    def create(self, **params: Any) -> dict[str, Any]:
        self.calls += 1
        kind, text = self.next
        self.next = ("ok", "{}")
        model = params.get("model", "")
        characters = len(params.get("system", "")) + sum(len(m.get("content", "")) for m in params.get("messages", []))
        usage = {"input_tokens": characters // 4, "output_tokens": min(SIMULATED_OUTPUT_TOKENS, int(params.get("max_tokens", 0)))}
        if kind == "provider_error":
            raise ModelCallFailed("simulation", model, "the provider answered with status 529 (overloaded)", status=529)
        if kind == "rate_limit":
            raise ModelCallFailed("simulation", model, "the provider rate-limited the call (429)", status=429, kind="rate_limit")
        if kind == "refusal":
            return {"content": [], "stop_reason": "refusal", "usage": usage}
        return {"content": [{"type": "text", "text": text}], "stop_reason": "end_turn", "usage": usage}


PLANNER_SYSTEM = (
    "You plan one job of Geeg Harness. Split the goal into parts that worker phones can run. "
    "Answer with one JSON object: {\"children\": [{\"key\": ..., \"required_capabilities\": [...]}]}."
)
AGGREGATOR_SYSTEM = (
    "You report how one job of Geeg Harness ended. Name every part that failed and every file "
    "that is missing. Answer with one JSON object."
)


@dataclass
class AgentRun:
    task_id: str
    attempt: int
    lease_id: str
    key: str
    spec: dict[str, Any]
    turn: int = 0
    stage: str = "plan"
    children: list[str] = field(default_factory=list)
    child_keys: dict[str, str] = field(default_factory=dict)
    lost: bool = False
    token: int = 0
    taint: list[str] = field(default_factory=list)
    correct: bool = True
    plan: list[dict[str, Any]] = field(default_factory=list)


class AgentRuntime(Worker):
    """The laptop's agent runtime, seen by the orchestrator as a device of the `local` tier with
    the capability `agent`. Its runs plan a job with the model wrapper (a scripted client in a
    deterministic run), submit the parts as child tasks, wait for every part to end, and report
    which parts failed and which files are missing. It keeps no worker ledger."""

    role = "agent_runtime"

    def __init__(self, sim: "Simulation", spec: dict[str, Any], device_id: str, rng: random.Random) -> None:
        super().__init__(sim, spec, device_id, rng)
        self.slots = int(spec.get("slots", sim.config["agent_runs_at_once"]))
        self.runs: dict[tuple[str, int], AgentRun] = {}

    def log(self, task_id: str, attempt: int, action: str, target: str, duration_ms: int, ok: bool) -> None:
        return  # only a worker phone keeps an action ledger

    def leases_held(self) -> list[str]:
        held = []
        for lease_id, lease in self.leases.items():
            run = self.runs.get((lease["task_id"], lease["attempt"]))
            if run is not None and run.lost:
                continue  # its thread died: nobody lists the lease any more
            held.append(lease_id)
        return held

    def free_slots(self) -> int:
        return max(0, self.slots - len(self.runs))

    def decline_reason(self) -> tuple[str, str] | None:
        if len(self.runs) >= self.slots:
            return ("busy", "Every agent run slot is taken.")
        return None

    def start_run(self, task_id: str, attempt: int, lease_id: str, spec: dict[str, Any], packet: dict[str, Any]) -> None:
        run = AgentRun(task_id, attempt, lease_id, self.sim.key_of(task_id), spec)
        self.runs[(task_id, attempt)] = run
        self.running[(task_id, attempt)] = Run(task_id, attempt, lease_id, run.key, spec, packet, 0, started_t=self.sim.now)
        self.sim.trace_device(self, "task", task_id, op="exec_start", attempt=attempt, lease_id=lease_id, inputs=[], inputs_correct=True)
        self.schedule(run, 0)

    def schedule(self, run: AgentRun, delay: int) -> None:
        self.run_token += 1
        run.token = self.run_token
        self.sim.at(self.sim.now + delay, self.step, run.task_id, run.attempt, run.token, order=5)

    def step(self, task_id: str, attempt: int, token: int) -> None:
        run = self.runs.get((task_id, attempt))
        if run is None or run.token != token or run.lost or not self.alive:
            return
        if not self.sim.laptop_up:
            self.sim.when_laptop_up(lambda: self.step(task_id, attempt, token))
            return
        if run.stage == "plan":
            self.plan_turn(run)
        elif run.stage == "aggregate":
            self.aggregate(run)

    def _model(self, run: AgentRun, system: str, prompt: str, what: str) -> tuple[str, str | None]:
        """One simulated model answer through the wrapper. Returns (text, failure)."""
        self.sim.model_context = (run.task_id, self.device_id)
        try:
            answer = self.sim.wrapper.call("simulation", system=system, prompt=prompt, what=what)
            return answer.text, None
        except (BudgetExceeded, BudgetStopped):
            return "", "budget"
        except ModelCallFailed as failure:
            return str(failure), "model"
        except ModelError as error:
            return str(error), "model"
        finally:
            self.sim.model_context = (None, None)

    def plan_turn(self, run: AgentRun) -> None:
        run.turn += 1
        limit = int(self.sim.config["agent_turn_limit"])
        if run.turn > limit:
            self.end_run(run, "failed", {"code": "internal", "message": f"The run reached its turn limit of {limit}.", "retryable": False})
            return
        children = [dict(child) for child in self.sim.children_specs(run.task_id)]
        plan_text = json.dumps({"children": [{"key": c["key"], "required_capabilities": c.get("required_capabilities", [])} for c in children]}, sort_keys=True)
        delay = ANSWER_MS
        fault = self.sim.faults.take("planner", "plan", task=run.key, turn=run.turn)
        client = self.sim.scripted
        kind, text, note = "ok", plan_text, ""
        if fault is not None:
            what = fault.what
            if what == "malformed_answer":
                text, note = plan_text[: len(plan_text) // 2], "the answer is cut in half"
            elif what == "unknown_tool":
                text, note = json.dumps({"tool": "jobs.teleport", "arguments": {}}), "the answer calls jobs.teleport"
            elif what == "slow_answer":
                delay += int(fault.args.get("delay_ms", 20_000))
                note = f"the answer comes {delay} ms after the question"
            elif what == "model_refusal":
                kind, note = "refusal", "the model refuses"
            elif what == "rate_limit":
                kind, note = "rate_limit", "the provider answers 429"
            elif what == "provider_error":
                kind, note = "provider_error", "the provider answers 529"
            elif what == "wrong_plan":
                mode = fault.args.get("mode", "wrong_capability")
                if mode == "drop_child" and len(children) > 1:
                    children = children[:-1]
                    run.correct = False
                    run.taint.append(fault.id)
                    note = "the plan leaves a part out"
                else:
                    children[0]["required_capabilities"] = [{"name": str(fault.args.get("capability", "camera"))}]
                    note = "the plan asks for a capability no device has"
                text = json.dumps({"children": [{"key": c["key"]} for c in children]}, sort_keys=True)
            elif what == "missing_input":
                children[0]["input_artifacts"] = [{"name": "input.bin", "sha256": "0" * 64, "size_bytes": 10}]
                note = "the plan gives a part an input file that does not exist"
            elif what == "bad_shared_parameter":
                for child in children:
                    child["_taint"] = fault.id
                run.taint.append(fault.id)
                run.correct = False
                note = "every part reads a wrong parameter"
            elif what == "run_lost":
                run.lost = True
                note = "the planning run's thread dies"
            self.sim.record_fault(fault, task_id=run.task_id, device=self, note=note)
            if run.lost:
                self.sim.trace_device(self, "task", run.task_id, op="plan", turn=run.turn, outcome="lost")
                return
        client.answer_next(kind, text)
        prompt = f"Goal: {run.spec.get('goal', '')}\nParts: {plan_text}\nTurn {run.turn}."
        answer, failure = self._model(run, PLANNER_SYSTEM, prompt, f"plan {run.key} turn {run.turn}")
        if failure == "budget":
            self.sim.trace_device(self, "task", run.task_id, op="plan", turn=run.turn, outcome="budget_refused")
            self.end_run(run, "failed", {"code": "budget_exceeded", "message": "The run's budget is spent: the ledger refused the next model call.", "retryable": False})
            return
        if failure == "model":
            retryable = bool(fault.args.get("retryable", False)) if fault is not None else False
            self.sim.trace_device(self, "task", run.task_id, op="plan", turn=run.turn, outcome="model_failed")
            self.end_run(run, "failed", {"code": "model_unavailable", "message": answer, "retryable": retryable})
            return
        try:
            parsed = json.loads(answer)
        except json.JSONDecodeError:
            self.sim.trace_device(self, "task", run.task_id, op="plan", turn=run.turn, outcome="rejected", reason="not JSON")
            self.schedule(run, delay)
            return
        if "tool" in parsed:
            self.sim.trace_device(self, "tool_call", run.task_id, op="refused", tool=parsed["tool"], reason="no such tool", attempt=run.attempt)
            self.sim.trace_device(self, "task", run.task_id, op="plan", turn=run.turn, outcome="rejected", reason="unknown tool")
            self.schedule(run, delay)
            return
        run.plan = children
        self.sim.trace_device(self, "task", run.task_id, op="plan", turn=run.turn, outcome="ok", children=[c["key"] for c in children])
        self.sim.at(self.sim.now + delay, self.submit_children, run.task_id, run.attempt, run.token, order=5)

    def submit_children(self, task_id: str, attempt: int, token: int) -> None:
        run = self.runs.get((task_id, attempt))
        if run is None or run.token != token or run.lost:
            return
        if not self.sim.laptop_up:
            self.sim.when_laptop_up(lambda: self.submit_children(task_id, attempt, token))
            return
        limit = int(self.sim.config["max_fan_out"])
        if len(run.plan) > limit:
            self.end_run(run, "failed", {"code": "policy_blocked", "message": f"The plan has {len(run.plan)} parts; the largest fan-out is {limit}.", "retryable": False})
            return
        ids = self.sim.submit_children(run.task_id, run.plan)
        run.children = ids
        run.child_keys = {child_id: spec["key"] for child_id, spec in zip(ids, run.plan)}
        run.stage = "wait"
        self.child_ended(run.task_id)

    def child_ended(self, parent_id: str, delayed: bool = False) -> None:
        for run in list(self.runs.values()):
            if run.task_id != parent_id or run.stage != "wait" or run.lost:
                continue
            if all(self.sim.state_of(child) in ("succeeded", "failed", "canceled", "expired") for child in run.children):
                fault = self.sim.faults.take("aggregator", "aggregate", task=run.key, what=("late_child_result",)) if not delayed else None
                if fault is not None:
                    delay = int(fault.args.get("delay_ms", 15_000))
                    self.sim.record_fault(fault, task_id=run.task_id, device=self, note=f"the last part's end reaches the parent {delay} ms late")
                    self.sim.at(self.sim.now + delay, self.child_ended, parent_id, True, order=5)
                    return
                run.stage = "aggregate"
                self.schedule(run, 0)

    def aggregate(self, run: AgentRun) -> None:
        sim = self.sim
        records = [sim.child_record(child) for child in run.children]
        reread: list[str] = []
        note_faults: list[tuple[Fault, str]] = []
        while True:
            fault = sim.faults.take("aggregator", "aggregate", task=run.key, what=(
                "malformed_child_result", "wrong_child_summary", "bad_aggregation_call", "duplicate_child_result",
                "run_lost", "corrupt_child_artifact_ref", "bad_output_forwarded"))
            if fault is None:
                break
            what = fault.what
            if what == "run_lost":
                run.lost = True
                sim.record_fault(fault, task_id=run.task_id, device=self, note="the aggregating run's thread dies")
                sim.trace_device(self, "task", run.task_id, op="aggregate", outcome="lost")
                return
            if what == "malformed_child_result" and records:
                records[0] = {"task_id": records[0]["task_id"], "garbled": True}
                note_faults.append((fault, "a part's result arrives malformed"))
            elif what == "wrong_child_summary" and records:
                records[0] = dict(records[0], summary="(changed on the way)")
                run.correct = False
                run.taint.append(fault.id)
                note_faults.append((fault, "a part's summary arrives changed"))
            elif what == "bad_aggregation_call":
                sim.trace_device(self, "tool_call", run.task_id, op="refused", tool="report.write", reason="wrong arguments", attempt=run.attempt)
                note_faults.append((fault, "the aggregation step calls report.write with wrong arguments"))
            elif what == "duplicate_child_result" and records:
                records.append(dict(records[0]))
                note_faults.append((fault, "a part's result arrives twice"))
            elif what == "corrupt_child_artifact_ref" and records:
                changed = dict(records[0])
                changed["artifacts"] = [dict(a, sha256="f" * 64) for a in records[0].get("artifacts", [])]
                records[0] = changed
                note_faults.append((fault, "a part's file hash arrives changed"))
            elif what == "bad_output_forwarded":
                run.correct = False
                run.taint.append(fault.id)
                note_faults.append((fault, "a part's wrong output is placed in the parent's result"))
            else:
                note_faults.append((fault, "it fired on an aggregation with no part to change"))
        for fault, note in note_faults:
            sim.record_fault(fault, task_id=run.task_id, device=self, note=note)
        # The runtime checks what reached it against the laptop's own records.
        seen: dict[str, dict[str, Any]] = {}
        for record in records:
            child = record["task_id"]
            if child in seen:
                continue  # counted once
            verified = sim.child_record(child)
            if record.get("garbled") or record.get("artifacts") != verified.get("artifacts"):
                reread.append(child)
            seen[child] = verified
        failed = sorted(run.child_keys[child] for child, record in seen.items() if record["state"] != "succeeded")
        missing = sorted(
            name
            for child, record in seen.items()
            for name in sim.required_names_of(child)
            if name not in record.get("verified_names", [])
        )
        for child in run.children:
            child_truth = sim.settled_truth(child)
            if child_truth is not None and not child_truth["correct"]:
                run.correct = False
                run.taint.extend(child_truth["taint"])
        client = sim.scripted
        client.answer_next("ok", json.dumps({"failed": failed, "missing": missing}, sort_keys=True))
        answer, failure = self._model(run, AGGREGATOR_SYSTEM, json.dumps({"parts": len(seen), "failed": failed}), f"aggregate {run.key}")
        sim.trace_device(self, "task", run.task_id, op="aggregate", outcome="ok" if failure is None else failure, children=len(seen),
                         failed=failed, missing_artifacts=missing, reread=sorted(run.child_keys.get(c, c) for c in reread))
        if failure == "budget":
            self.end_run(run, "failed", {"code": "budget_exceeded", "message": "The run's budget is spent: the ledger refused the next model call.", "retryable": False})
            return
        if failure == "model":
            self.end_run(run, "failed", {"code": "model_unavailable", "message": answer, "retryable": False})
            return
        run.stage = "report"
        if failed:
            error = {"code": "internal", "message": f"{len(failed)} of {len(seen)} parts failed: {', '.join(failed)}.", "retryable": False}
            self.end_run(run, "failed", error, failed=failed, missing=missing)
        else:
            self.end_run(run, "succeeded", None, failed=failed, missing=missing)

    def end_run(self, run: AgentRun, outcome: str, error: dict[str, Any] | None, *, failed: list[str] | None = None, missing: list[str] | None = None) -> None:
        self.runs.pop((run.task_id, run.attempt), None)
        self.running.pop((run.task_id, run.attempt), None)
        run.token = -1
        self.sim.trace_device(self, "task", run.task_id, op="exec_stop", attempt=run.attempt, lease_id=run.lease_id, reason="finished")
        result: dict[str, Any] = {
            "task_id": run.task_id,
            "attempt": run.attempt,
            "lease_id": run.lease_id,
            "outcome": outcome,
            "summary": json.dumps({"failed": failed or [], "missing": missing or []}, sort_keys=True) if outcome == "succeeded" or failed else "",
            "artifacts": [],
            "run_ms": 0,
        }
        if error is not None:
            result["error"] = error
        truth = {"correct": run.correct, "taint": sorted(set(run.taint)), "defects": [], "files": {},
                 "failed_children": failed, "missing_artifacts": missing}
        pending = {"msg_id": self.new_msg_id(), "result": result, "truth": truth, "preparing": False, "refused": None, "index": 0}
        self.outbox.append(pending)
        self.prepare(pending)

    def send_result(self, pending: dict[str, Any]) -> None:
        result = pending["result"]
        truth = pending["truth"]
        self.sim.trace_device(self, "task", result["task_id"], op="result_sent", attempt=result["attempt"], lease_id=result["lease_id"],
                              outcome=result["outcome"], msg_id=pending["msg_id"], summary=result.get("summary", ""), error=result.get("error"),
                              artifacts=[], correct=bool(truth["correct"]), taint=truth["taint"], defects=[],
                              failed_children=truth.get("failed_children"), missing_artifacts=truth.get("missing_artifacts"))
        self.sim.truths[(self.device_id, pending["msg_id"])] = truth
        self.send("result", {"msg_id": pending["msg_id"], "report": result})

    def stop_one(self, task_id: str, attempt: int, why: str) -> None:
        run = self.runs.pop((task_id, attempt), None)
        if run is not None:
            run.token = -1
            self.running.pop((task_id, attempt), None)
            self.sim.trace_device(self, "task", task_id, op="exec_stop", attempt=attempt, lease_id=run.lease_id, reason=why.replace("task.", "").replace("lease.", "lease_"))
        for lease_id in [lid for lid, lease in self.leases.items() if (lease["task_id"], lease["attempt"]) == (task_id, attempt)]:
            del self.leases[lease_id]

    def on_laptop_restart(self) -> None:
        """The runtime is part of the laptop: its runs go on from their last step afterwards."""
        for run in self.runs.values():
            if not run.lost and run.stage in ("plan", "aggregate"):
                self.schedule(run, 0)
