"""A discrete-event simulation that plays one scenario against the real orchestrator.

One `Simulation` runs one scenario with one seed and one configuration. It starts
`geeg-simhost`, sends the configuration, and then moves a virtual clock from event to event: to
the next simulated event, or to the orchestrator's `next_wakeup` when that comes first (a `tick`).
When both fall on the same millisecond the event is sent and the tick is not, because the
orchestrator applies an event first and its time rules after. Every random choice comes from
`random.Random(seed)` (each device draws from its own generator, seeded from that one), so the
same scenario, seed and configuration give the same trace, byte for byte.

Who decides what:

- The real orchestrator (in simhost) decides everything about tasks: acceptance and duplicate
  keys, dependencies, routing and the power policy, offers and leases (their ids come from it),
  claims, declines, heartbeats and lease renewal, lease and offer expiry, retries and their waits,
  results under current or old leases, `needs_approval`, blocked tasks and the owner's decisions,
  deadlines, cancels, children ended with their parent, silent devices and restarts.
- The laptop shim here applies the rules of the laptop's core (`laptop/crates/core`), which are not
  the orchestrator's, before it forwards anything:
  - connections: a device that signs in is `device_seen`, a closed connection is `device_gone`;
  - heartbeats: `heartbeat` is applied first and `device_status` after it, only when the status
    changed (free storage rounded down to 64 MB), as `links.rs::on_heartbeat` does. A heartbeat's
    `shizuku_running` goes with the rest, and routing holds back work that needs Shizuku;
  - results (`work.rs::on_result`): a repeat of a stored message is answered `ack` from the
    record; a body that fails its schema is refused as `bad_message` and changes nothing; a result
    under the current lease (or the lease in doubt of a blocked task) settles nothing until every
    artifact it names is stored with the size it names (`internal`, retryable); a success that
    lacks a required name becomes a failed attempt (`bad_message`, retryable); a success with a
    file over the task's limit becomes failed (`artifact_too_large`); only then is `result`
    applied, and a dropped result is answered `lease_superseded`;
  - artifacts: content-addressed uploads that resume from the bytes held; over the smallest of
    the laptop's, the device's and the task's limits is `artifact_too_large` before a byte is kept;
    content that does not hash to its name is deleted, refused as `artifact_hash_mismatch` and
    audited; a success links its files;
  - approvals (`approvals.rs`): a request needs a running task and a side-effect tool; it is
    audited, `approval_needed` is applied and the N30 is told; the first answer wins and is
    audited, then `approval_resolved` is applied; a request expires after the configured time; a
    request whose task stops waiting for another reason is closed as expired;
  - the N30 is told every state change of its tasks; while it is away only the newest state of
    each task waits, and what was not acknowledged is sent again on its next connection;
  - the workers' ledger entries are stored once and copied into the audit log once;
  - keys pasted into a goal, a tool argument or a result are redacted before anything is stored
    or sent;
  - a laptop restart is the orchestrator's `restarted` event on the same process, followed by
    `device_seen` for the laptop's agent runtime. simhost has no command to rebuild an
    orchestrator from stored tasks, so the database's part of a restart is assumed, not exercised.
- The simulated devices (`devices.py`) follow the real worker program, and the fault plan
  (`faults.py`) is applied where its hooks fire.
"""

from __future__ import annotations

import hashlib
import heapq
import json
import random
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import GRADER_VERSION, TESTER_VERSION, TRACE_FORMAT
from .config import config_hash, orchestrator_config
from .devices import DEFAULT_MAX_ARTIFACT, RETRY_FIRST_MS, AgentRuntime, N30, ScriptedClient, SimDevice, Worker
from .faults import Fault, FaultPlan, parse_plan
from .ledger import LocalLedger
from .model import ModelWrapper
from .scenarios import Scenario, expand_tasks
from .schema import TERMINAL, check_effect, check_result_report
from .simhost import Simhost
from .store import Store
from .trace import Trace, redact

NAMESPACE = uuid.UUID("6f1d3c55-2b0e-4c8e-9a3e-5f3b7c1d9e01")
LAPTOP_ARTIFACT_LIMIT = 256 * 1024 * 1024
STORAGE_STEP_MB = 64
# How long a result may name a file the laptop does not hold (core `work.rs`, RESULT_WAIT_MS):
# after that the attempt failed, and another may make the file again (Gate 7, after s10).
RESULT_WAIT_MS = 2 * 60 * 1000
HOUR_MS = 60 * 60 * 1000
BACKGROUND_KINDS = frozenset({"heartbeat", "heartbeat_ack", "ledger", "ledger_ack", "note_ack"})
CONNECT_FAIL_MS = 1_000


def device_id_for(scenario_id: str, index: int, name: str) -> str:
    """32 lowercase hexadecimal characters; the first two follow the device's place in the
    scenario, so ids sort in the order the scenario lists the devices."""
    digest = hashlib.sha256(f"{scenario_id}/{name}".encode()).hexdigest()
    return f"{(index + 1) % 256:02x}" + digest[:30]


def task_id_for(scenario_id: str, seed: int, key: str, number: int) -> str:
    return str(uuid.uuid5(NAMESPACE, f"{scenario_id}/{seed}/{key}/{number}"))


def run_id_for(kind: str, set_digest: str, config_digest: str, seeds: Any) -> str:
    text = json.dumps([kind, set_digest, config_digest, seeds], sort_keys=True)
    return "run-" + hashlib.sha256(text.encode()).hexdigest()[:16]


def content_hash(scenario_id: str, key: str, name: str, size: int, good: bool = True) -> str:
    salt = "" if good else "/changed"
    return hashlib.sha256(f"{scenario_id}/{key}/{name}/{size}{salt}".encode()).hexdigest()


@dataclass
class RunRecord:
    """What one scenario run with one seed left behind."""

    scenario: Scenario
    seed: int
    run_id: str
    header: dict[str, Any]
    events: list[dict[str, Any]]
    final_state: dict[str, Any]
    facts: dict[str, list[dict[str, Any]]]
    end_t: int
    simulated_micros: int
    protocol_problems: list[str] = field(default_factory=list)


class Link:
    def __init__(self) -> None:
        self.laptop_session = 0
        self.device_session = 0
        self.blocked_until = 0
        self.extra: list[tuple[int, int, int]] = []
        self.last_up = 0
        self.last_down = 0


class Network:
    """Connections and messages between the devices and the laptop, with latency in each
    direction, order kept per connection, and the network faults."""

    def __init__(self, sim: "Simulation") -> None:
        self.sim = sim
        self.links = {name: Link() for name in sim.devices}
        self.sessions = 0
        self.dup_down: dict[tuple[str, str], list[int]] = {}
        self.drop_down: dict[tuple[str, str], int] = {}

    def blocked(self, name: str) -> bool:
        return self.sim.now < self.links[name].blocked_until

    def reachable(self, name: str) -> bool:
        return self.sim.laptop_up and not self.blocked(name)

    def latency(self, device: SimDevice) -> int:
        low, high = device.latency_range
        base = device.rng.randint(low, high) if high > low else low
        now = self.sim.now
        extra = sum(amount for start, end, amount in self.links[device.name].extra if start <= now < end)
        return base + extra

    # -- connections --

    def connect(self, device: SimDevice) -> None:
        name = device.name
        if not self.reachable(name):
            self.sim.at(self.sim.now + CONNECT_FAIL_MS, device.on_connect_failed, order=3)
            return
        self.sessions += 1
        session = self.sessions
        self.sim.at(self.sim.now + self.latency(device), self._laptop_accepts, name, session, order=1)

    def _laptop_accepts(self, name: str, session: int) -> None:
        device = self.sim.devices[name]
        if not self.reachable(name) or not device.alive:
            self.sim.at(self.sim.now + CONNECT_FAIL_MS, device.on_connect_failed, order=3)
            return
        link = self.links[name]
        link.laptop_session = session
        self.sim.shim.device_connected(name)
        self.sim.at(self.sim.now + self.latency(device), self._device_welcomed, name, session, order=1)

    def _device_welcomed(self, name: str, session: int) -> None:
        device = self.sim.devices[name]
        link = self.links[name]
        if link.laptop_session != session or not self.reachable(name) or not device.alive:
            device.on_connect_failed()
            return
        link.device_session = session
        self.sim.trace.add(self.sim.now, "heartbeat", device_id=device.device_id, op="session", state="up", session=session)
        device.on_session_up()
        if name in self.sim.shim.n30_names:
            self.sim.shim.flush_notes()

    def close_from_device(self, device: SimDevice, reason: str) -> None:
        link = self.links[device.name]
        link.device_session = 0
        if link.laptop_session and self.reachable(device.name):
            self.sim.at(self.sim.now + self.latency(device), self._laptop_sees_close, device.name, link.laptop_session, reason, order=1)

    def _laptop_sees_close(self, name: str, session: int, reason: str) -> None:
        link = self.links[name]
        if link.laptop_session == session and self.sim.laptop_up:
            link.laptop_session = 0
            self.sim.shim.device_disconnected(name, reason)

    def close_from_laptop(self, name: str, reason: str) -> None:
        link = self.links[name]
        session = link.laptop_session
        if not session:
            return
        link.laptop_session = 0
        if link.device_session == session and not self.blocked(name):
            device = self.sim.devices[name]
            self.sim.at(self.sim.now + self.latency(device), self._device_sees_close, name, session, reason, order=1)

    def _device_sees_close(self, name: str, session: int, reason: str) -> None:
        link = self.links[name]
        if link.device_session == session:
            link.device_session = 0
            self.sim.devices[name].on_session_lost(reason)

    # -- messages --

    def send_up(self, device: SimDevice, kind: str, body: dict[str, Any], extra_ms: int = 0, copies: int = 1) -> bool:
        link = self.links[device.name]
        if not device.session or not link.device_session:
            return False
        if not self.reachable(device.name):
            return True  # sent into a network that loses it
        base = self.sim.now + self.latency(device) + extra_ms
        for copy_number in range(copies):
            t = max(base + copy_number, link.last_up)
            link.last_up = t
            self.sim.at(t, self._arrive_up, device.name, link.device_session, kind, body, order=2, background=kind in BACKGROUND_KINDS)
        return True

    def _arrive_up(self, name: str, session: int, kind: str, body: dict[str, Any]) -> None:
        link = self.links[name]
        if session != link.laptop_session or not self.reachable(name):
            return
        self.sim.shim.on_message(name, kind, body)

    def send_down(self, name: str, kind: str, body: dict[str, Any]) -> bool:
        link = self.links[name]
        if not link.laptop_session or not self.sim.laptop_up:
            return False
        if self.blocked(name):
            return True
        key = (name, kind)
        if self.drop_down.get(key):
            self.drop_down[key] -= 1
            return True
        device = self.sim.devices[name]
        t = max(self.sim.now + self.latency(device), link.last_down)
        link.last_down = t
        self.sim.at(t, self._arrive_down, name, link.laptop_session, kind, body, order=2, background=kind in BACKGROUND_KINDS)
        delays = self.dup_down.get(key)
        if delays:
            delay = delays.pop(0)
            self.sim.at(t + max(1, delay), self._arrive_down, name, link.laptop_session, kind, body, order=2)
        return True

    def _arrive_down(self, name: str, session: int, kind: str, body: dict[str, Any]) -> None:
        link = self.links[name]
        if session != link.device_session or self.blocked(name):
            return
        self.sim.devices[name].receive(kind, body)


class LaptopShim:
    """The laptop core's rules that are not the orchestrator's (see the module's first page)."""

    def __init__(self, sim: "Simulation") -> None:
        self.sim = sim
        self.state: dict[str, str] = {}
        self.attempt: dict[str, int] = {}
        self.current: dict[str, tuple[str, str, int]] = {}
        self.unsettled: dict[str, tuple[str, str, int]] = {}
        self.meta: dict[str, dict[str, Any]] = {}
        self.status: dict[str, dict[str, Any] | None] = {}
        self.seen: dict[tuple[str, str], dict[str, Any]] = {}
        # When a result was first refused for a file that had not arrived, by task and lease.
        self.result_waits: dict[tuple[str, str], int] = {}
        self.received: dict[str, int] = {}
        self.stored: dict[str, dict[str, Any]] = {}
        self.links: list[dict[str, Any]] = []
        self.audit: list[dict[str, Any]] = []
        self.ledger: dict[tuple[str, int], dict[str, Any]] = {}
        self.approvals: dict[str, dict[str, Any]] = {}
        self.notes: dict[str, dict[str, Any]] = {}
        self.note_version = 0
        self.decisions: dict[str, int] = {}
        self.settled: dict[str, dict[str, Any]] = {}
        self.submits: dict[str, int] = {}
        self.approval_counter = 0
        self.incoming: dict[str, Any] | None = None
        self.n30_names = [name for name, device in sim.devices.items() if isinstance(device, N30)]

    # ---- the orchestrator ----

    def apply(self, event: dict[str, Any]) -> list[dict[str, Any]]:
        sim = self.sim
        answer = sim.host.event(sim.now, event)
        sim.next_wakeup = answer.get("next_wakeup")
        effects = answer.get("effects", [])
        for effect in effects:
            for problem in check_effect(effect):
                sim.protocol_problems.append(f"t={sim.now}: {problem}")
        for effect in effects:
            self.effect(effect)
        return effects

    def effect(self, effect: dict[str, Any]) -> None:
        sim = self.sim
        kind = effect["effect"]
        now = sim.now
        if kind == "accepted":
            sim.trace.add(now, "task", task_id=effect["task_id"], op="accepted", idempotency_key=effect["idempotency_key"], duplicate=effect["duplicate"])
        elif kind == "refused":
            sim.trace.add(now, "task", op="refused", error=effect["error"])
        elif kind == "state_changed":
            self.state_changed(effect)
        elif kind == "offer":
            self.offer(effect)
        elif kind == "cancel_sent":
            task_id, device_id = effect["task_id"], effect["device_id"]
            sim.trace.add(now, "task", task_id=task_id, device_id=device_id, op="cancel_sent")
            name = sim.names[device_id]
            fault = sim.faults.take("worker", "cancel", device=name, task=sim.key_of(task_id), message="cancel", what=("drop_message",))
            if fault is not None:
                sim.record_fault(fault, task_id=task_id, device=sim.devices[name], note="the cancel is lost on its way")
                return
            sim.net.send_down(name, "cancel", {"task_id": task_id})
        elif kind == "heartbeat_ack":
            sim.trace.add(now, "heartbeat", device_id=effect["device_id"], op="ack", renewed=effect["renewed"], abandon=effect["abandon"])
        elif kind == "claim_refused":
            sim.trace.add(now, "lease", task_id=effect["task_id"], device_id=effect["device_id"], op="claim_refused", lease_id=effect["lease_id"])
        elif kind == "result_recorded":
            sim.trace.add(now, "task", task_id=effect["task_id"], device_id=effect["device_id"], op="result_recorded",
                          attempt=effect["attempt"], lease_id=effect["lease_id"], disposition=effect["disposition"])
        elif kind == "device_changed":
            sim.trace.add(now, "heartbeat", device_id=effect["device_id"], op="device_changed", online=effect["online"])

    def state_changed(self, effect: dict[str, Any]) -> None:
        sim = self.sim
        task_id = effect["task_id"]
        before = effect.get("from")
        to = effect["to"]
        cause = effect["cause"]
        self.state[task_id] = to
        self.attempt[task_id] = effect["attempt"]
        sim.trace.add(sim.now, "task", task_id=task_id, op="state", **{"from": before}, to=to, attempt=effect["attempt"],
                      cause=cause, error=effect.get("error"))
        if to == "queued":
            self.current.pop(task_id, None)
            if cause == "owner_run_again":
                self.unsettled.pop(task_id, None)
        elif to == "blocked":
            lease = self.current.pop(task_id, None)
            if lease is not None:
                self.unsettled[task_id] = lease
        elif to in TERMINAL:
            self.current.pop(task_id, None)
            if cause == "owner_accepted_late_result":
                self.unsettled.pop(task_id, None)
        if before == "needs_approval" and cause not in ("approved", "approval_denied", "approval_expired"):
            self.close_approvals(task_id, f"the task stopped waiting ({cause})")
        if to == "blocked":
            self.owner_decision(task_id)
        meta = self.meta.get(task_id, {})
        if to in TERMINAL and meta.get("parent"):
            runtime = sim.agent_runtime()
            if runtime is not None:
                runtime.child_ended(meta["parent"])
        self.notify_origin(task_id, to, effect.get("error"), effect["attempt"])

    def offer(self, effect: dict[str, Any]) -> None:
        sim = self.sim
        task_id, device_id = effect["task_id"], effect["device_id"]
        self.current[task_id] = (effect["lease_id"], device_id, effect["attempt"])
        sim.trace.add(sim.now, "routing", task_id=task_id, device_id=device_id, op="offer", attempt=effect["attempt"],
                      lease_id=effect["lease_id"], lease_ms=effect["lease_ms"])
        name = sim.names.get(device_id)
        if name is None:
            return
        body = {
            "task_id": task_id,
            "attempt": effect["attempt"],
            "lease_id": effect["lease_id"],
            "lease_ms": effect["lease_ms"],
            "packet": self.packet(task_id),
        }
        key = sim.key_of(task_id)
        fault = sim.faults.take("worker", "offer", device=name, task=key, attempt=effect["attempt"], message="offer",
                                what=("duplicate_message", "drop_message"))
        if fault is not None:
            if fault.what == "drop_message":
                sim.record_fault(fault, task_id=task_id, device=sim.devices[name], note="the offer is lost on its way")
                sim.trace.add(sim.now, "routing", task_id=task_id, device_id=device_id, op="offer_lost", attempt=effect["attempt"])
                return
            delay = int(fault.args.get("delay_ms", 1))
            sim.net.dup_down.setdefault((name, "offer"), []).append(delay)
            sim.record_fault(fault, task_id=task_id, device=sim.devices[name], note=f"the offer arrives twice, {delay} ms apart")
        sim.net.send_down(name, "offer", body)

    def packet(self, task_id: str) -> dict[str, Any]:
        """What a worker receives: the listed fields of the envelope (`packet_of`)."""
        meta = self.meta[task_id]
        envelope = meta["envelope"]
        packet: dict[str, Any] = {
            "task_id": task_id,
            "kind": envelope["kind"],
            "task_class": envelope["task_class"],
            "goal": envelope["goal"],
            "inputs": envelope.get("inputs") or {},
            "idempotent": envelope["idempotent"],
        }
        for name in ("constraints", "budget", "artifact_policy"):
            if envelope.get(name):
                packet[name] = envelope[name]
        if envelope.get("deadline_s") is not None:
            left = envelope["created_at"] + envelope["deadline_s"] * 1000 - self.sim.now
            packet["remaining_s"] = max(0, left) // 1000
        return packet

    # ---- submissions ----

    def envelope(self, spec: dict[str, Any], task_id: str, *, origin: str, origin_device_id: str | None, parent: str | None) -> dict[str, Any]:
        sim = self.sim
        kind = spec.get("kind", "work")
        envelope: dict[str, Any] = {
            "task_id": task_id,
            "idempotency_key": spec["_idempotency_key"],
            "origin": origin,
            "origin_device_id": origin_device_id,
            "kind": kind,
            "task_class": spec.get("task_class", "scenario"),
            "sensitivity": spec.get("sensitivity", "personal" if kind == "agent" else "work"),
            # A key pasted into a task is taken out before anything is stored or sent.
            "goal": redact(spec.get("goal") or sim.scenario.goal),
            "priority": int(spec.get("priority", 0)),
            "created_at": sim.now,
            "idempotent": bool(spec.get("idempotent", True)),
        }
        if kind == "work":
            envelope["inputs"] = {
                "action": spec.get("action", "probe"),
                "args": redact(spec.get("args", {"probe": "device"})),
                "input_artifacts": spec.get("input_artifacts", []),
            }
        requirements = spec.get("required_capabilities")
        if requirements is None:
            requirements = [] if kind == "agent" else sim.scenario.required_capabilities
        if requirements:
            envelope["required_capabilities"] = requirements
        if spec.get("forbidden_capabilities"):
            envelope["forbidden_capabilities"] = spec["forbidden_capabilities"]
        if spec.get("deadline_s") is not None:
            envelope["deadline_s"] = int(spec["deadline_s"])
        approval = spec.get("approval")
        if approval is not None:
            policy = {"mode": "class_grants" if approval.get("mode") == "class_grants" else "ask"}
            if approval.get("on_denial"):
                policy["on_denial"] = approval["on_denial"]
            envelope["approval_policy"] = policy
        names = spec.get("required_names")
        if names is None:
            names = [artifact["name"] for artifact in spec.get("artifacts", [])]
        artifact_policy: dict[str, Any] = {}
        if names:
            artifact_policy["required_names"] = names
        if spec.get("max_bytes") is not None:
            artifact_policy["max_bytes"] = int(spec["max_bytes"])
        if artifact_policy:
            envelope["artifact_policy"] = artifact_policy
        if spec.get("lease_ms") is not None:
            envelope["lease"] = {"lease_ms": int(spec["lease_ms"])}
        if spec.get("retry"):
            envelope["retry"] = dict(spec["retry"])
        if spec.get("budget_max_seconds") is not None:
            envelope["budget"] = {"max_seconds": int(spec["budget_max_seconds"])}
        if parent is not None:
            envelope["parent_task_id"] = parent
            envelope["correlation_id"] = str(uuid.uuid5(NAMESPACE, f"job/{parent}"))
        depends = [sim.task_ids[key] for key in spec.get("depends_on", []) if key in sim.task_ids]
        if depends:
            envelope["depends_on"] = depends
        return envelope

    def submit(self, specs: list[dict[str, Any]], *, origin: str, origin_device: str | None, parent: str | None) -> list[str]:
        """Submits tasks as one submission. Returns the task id each spec ended up with (the earlier
        task's for a repeated key), or [] when the submission was refused."""
        sim = self.sim
        envelopes = []
        for spec in specs:
            key = spec["key"]
            self.submits[key] = self.submits.get(key, 0) + 1
            task_id = task_id_for(sim.scenario.id, sim.seed, key, self.submits[key])
            spec.setdefault("_idempotency_key", f"{sim.scenario.id}:{key}")
            envelope = self.envelope(spec, task_id, origin=origin, origin_device_id=origin_device, parent=parent)
            envelopes.append(envelope)
            sim.trace.add(sim.now, "task", task_id=task_id, device_id=origin_device, op="submit", key=key,
                          idempotency_key=envelope["idempotency_key"], idempotent=envelope["idempotent"], task_kind=envelope["kind"],
                          sensitivity=envelope["sensitivity"], goal=envelope["goal"], origin=origin,
                          required_capabilities=envelope.get("required_capabilities", []),
                          forbidden_capabilities=envelope.get("forbidden_capabilities", []),
                          deadline_s=envelope.get("deadline_s"), lease_ms=(envelope.get("lease") or {}).get("lease_ms"),
                          max_tries=(envelope.get("retry") or {}).get("max_tries"), parent=parent,
                          depends_on=envelope.get("depends_on", []),
                          required_names=(envelope.get("artifact_policy") or {}).get("required_names", []),
                          max_bytes=(envelope.get("artifact_policy") or {}).get("max_bytes"), created_at=sim.now,
                          approval=(envelope.get("approval_policy") or None))
        # Known before the submission is applied: routing may offer a task within the same event.
        fresh_keys = {}
        for spec, envelope in zip(specs, envelopes):
            if envelope["task_id"] not in self.meta:
                self.meta[envelope["task_id"]] = {
                    "key": spec["key"], "spec": spec, "envelope": envelope, "origin": origin,
                    "origin_device": origin_device, "parent": parent,
                }
                fresh_keys[envelope["task_id"]] = spec["key"]
                sim.task_keys[envelope["task_id"]] = spec["key"]
        effects = self.apply({"event": "submit", "tasks": envelopes})
        accepted = [effect for effect in effects if effect["effect"] == "accepted"]
        by_key = {effect["idempotency_key"]: effect for effect in accepted}
        ids = []
        for spec, envelope in zip(specs, envelopes):
            effect = by_key.get(envelope["idempotency_key"])
            if effect is None or effect["duplicate"]:
                # Refused, or a repeat of an earlier task: this envelope made no task.
                if envelope["task_id"] in fresh_keys:
                    self.meta.pop(envelope["task_id"], None)
                    sim.task_keys.pop(envelope["task_id"], None)
                if effect is not None:
                    ids.append(effect["task_id"])
                continue
            ids.append(effect["task_id"])
            sim.task_ids.setdefault(spec["key"], envelope["task_id"])
        return ids if accepted else []

    # ---- connections ----

    def device_connected(self, name: str) -> None:
        sim = self.sim
        device = sim.devices[name]
        info: dict[str, Any] = {
            "id": device.device_id,
            "tier": device.tier,
            "capabilities": {key: float(value) for key, value in device.spec.get("capabilities", {}).items()},
            "slots": device.slots if isinstance(device, Worker) else int(device.spec.get("slots", 0)),
        }
        if isinstance(device, AgentRuntime):
            info["capabilities"].setdefault("agent", 1.0)
        policy = {key: value for key, value in device.spec.get("policy", {}).items() if key in ("battery_min_pct", "thermal_max", "group", "hours")}
        if "hours" in policy:
            policy["hours"] = {"start_min": policy["hours"][0], "end_min": policy["hours"][1]}
        if policy:
            info["policy"] = policy
        self.status[device.device_id] = None
        # A new connection: what the device said about itself before is not known to hold.
        sim.trace.add(sim.now, "heartbeat", device_id=device.device_id, op="session", state="seen")
        self.apply({"event": "device_seen", "device": info})

    def device_disconnected(self, name: str, reason: str) -> None:
        device = self.sim.devices[name]
        self.sim.trace.add(self.sim.now, "heartbeat", device_id=device.device_id, op="session", state="down", reason=reason)
        self.apply({"event": "device_gone", "device_id": device.device_id})

    # ---- messages from devices ----

    def on_message(self, name: str, kind: str, body: dict[str, Any]) -> None:
        device = self.sim.devices[name]
        handler: Callable[[SimDevice, dict[str, Any]], None] | None = {
            "heartbeat": self.on_heartbeat,
            "claim": self.on_claim,
            "decline": self.on_decline,
            "result": self.on_result,
            "ledger": self.on_ledger,
            "submit": self.on_submit,
            "note_ack": self.on_note_ack,
            "art_head": self.on_art_head,
            "art_put": self.on_art_put,
            "approval_needed": self.on_approval_needed,
            "approval_answer": self.on_approval_answer,
        }.get(kind)
        if handler is not None:
            handler(device, body)

    def reply(self, device: SimDevice, kind: str, body: dict[str, Any]) -> None:
        self.sim.net.send_down(device.name, kind, body)

    def on_heartbeat(self, device: SimDevice, body: dict[str, Any]) -> None:
        sim = self.sim
        status: dict[str, Any] = {}
        for name in ("battery_pct", "charging", "thermal_level"):
            if body.get(name) is not None:
                status[name] = body[name]
        if body.get("storage_free_mb") is not None:
            status["storage_free_mb"] = body["storage_free_mb"] // STORAGE_STEP_MB * STORAGE_STEP_MB
        status["free_slots"] = body["free_slots"]
        # Whether Shizuku runs goes to routing with the rest (Gate 7, after the baseline's s13).
        if body.get("shizuku_running") is not None:
            status["shizuku_running"] = body["shizuku_running"]
        reported = dict(status)
        sim.trace.add(sim.now, "heartbeat", device_id=device.device_id, op="beat", leases=body["leases"], status=reported)
        # What the phone says about itself is stored only when it changed, and before the
        # heartbeat, so that the routing the heartbeat sets off knows it (Gate 7).
        if self.status.get(device.device_id) != status:
            self.status[device.device_id] = status
            sim.trace.add(sim.now, "heartbeat", device_id=device.device_id, op="status", status=status)
            self.apply({"event": "device_status", "device_id": device.device_id, "status": status})
        effects = self.apply({"event": "heartbeat", "device_id": device.device_id, "leases": body["leases"]})
        ack = next((effect for effect in effects if effect["effect"] == "heartbeat_ack"), {"renewed": [], "abandon": []})
        self.reply(device, "heartbeat_ack", {"re": body["msg_id"], "renewed": ack["renewed"], "abandon": ack["abandon"]})

    def on_claim(self, device: SimDevice, body: dict[str, Any]) -> None:
        effects = self.apply({"event": "claim", "device_id": device.device_id, "task_id": body["task_id"],
                              "attempt": body["attempt"], "lease_id": body["lease_id"]})
        if any(effect["effect"] == "claim_refused" for effect in effects):
            self.reply(device, "error", {"re": body["msg_id"], "code": "lease_superseded", "retryable": False})

    def on_decline(self, device: SimDevice, body: dict[str, Any]) -> None:
        self.apply({"event": "decline", "device_id": device.device_id, "task_id": body["task_id"], "attempt": body["attempt"],
                    "lease_id": body["lease_id"], "reason": body["reason"]})

    def acting_lease(self, task_id: str, lease_id: str, device_id: str) -> tuple[str, str, int] | None:
        for lease in (self.current.get(task_id), self.unsettled.get(task_id)):
            if lease is not None and lease[0] == lease_id and lease[1] == device_id:
                return lease
        return None

    def answer_result(self, device: SimDevice, task_id: str | None, msg_id: str, answer: str, **attrs: Any) -> None:
        self.sim.trace.add(self.sim.now, "task", task_id=task_id, device_id=device.device_id, op="result_answer", msg_id=msg_id, answer=answer, **attrs)

    def on_result(self, device: SimDevice, body: dict[str, Any]) -> None:
        sim = self.sim
        msg_id = body["msg_id"]
        report = body.get("report")
        task_id = report.get("task_id") if isinstance(report, dict) and isinstance(report.get("task_id"), str) else None
        seen_key = (device.device_id, msg_id)
        if seen_key in self.seen:
            # A repeat of a stored result is answered from what is stored.
            self.answer_result(device, task_id, msg_id, "ack", repeat=True)
            self.reply(device, "ack", {"re": msg_id})
            return
        problems = check_result_report(report)
        if problems:
            self.answer_result(device, task_id, msg_id, "error", code="bad_message", retryable=False, reason="; ".join(problems[:3]))
            self.reply(device, "error", {"re": msg_id, "code": "bad_message", "retryable": False})
            return
        report = redact(report)
        linked: list[tuple[str, str, int]] = []
        acting = self.acting_lease(report["task_id"], report["lease_id"], device.device_id)
        if acting is not None:
            # The attempt is the lease's, whatever the report says.
            report["attempt"] = acting[2]
            meta = self.meta.get(report["task_id"], {})
            policy = meta.get("envelope", {}).get("artifact_policy") or {}
            absent = None
            for artifact in report.get("artifacts", []):
                stored = self.stored.get(artifact["sha256"])
                if stored is None or stored["size_bytes"] != artifact["size_bytes"]:
                    absent = artifact["name"]
                    break
            waiting = (report["task_id"], report["lease_id"])
            if absent is not None:
                # A wait older than an hour belongs to no result that can still come.
                self.result_waits = {key: since for key, since in self.result_waits.items() if sim.now - since < HOUR_MS}
                since = self.result_waits.setdefault(waiting, sim.now)
                if sim.now - since < RESULT_WAIT_MS:
                    self.answer_result(device, report["task_id"], msg_id, "error", code="internal", retryable=True,
                                       reason=f"the file {absent} has not arrived")
                    self.reply(device, "error", {"re": msg_id, "code": "internal", "retryable": True})
                    return
                # It never came. The attempt failed, and another may make the file again; a result
                # that failed already keeps its own reason.
                if report["outcome"] == "succeeded":
                    report["outcome"] = "failed"
                    report["error"] = {"code": "bad_message", "message": f"The result names a file that never arrived: {absent}.", "retryable": True}
                    sim.trace.add(sim.now, "task", task_id=report["task_id"], device_id=device.device_id, op="result_converted", attempt=report["attempt"], code="bad_message", never_arrived=absent)
            self.result_waits.pop(waiting, None)
            names = [artifact["name"] for artifact in report.get("artifacts", [])]
            missing = [name for name in policy.get("required_names", []) if name not in names]
            limit = policy.get("max_bytes")
            too_large = [a["name"] for a in report.get("artifacts", []) if limit is not None and a["size_bytes"] > limit]
            if report["outcome"] == "succeeded" and too_large:
                report["outcome"] = "failed"
                report["error"] = {"code": "artifact_too_large", "message": f"The result has files larger than the task allows: {', '.join(too_large)}.", "retryable": False}
                sim.trace.add(sim.now, "task", task_id=report["task_id"], device_id=device.device_id, op="result_converted", attempt=report["attempt"], code="artifact_too_large", files=too_large)
            elif report["outcome"] == "succeeded" and missing:
                report["outcome"] = "failed"
                report["error"] = {"code": "bad_message", "message": f"The result lacks what the task must produce: {', '.join(missing)}.", "retryable": True}
                sim.trace.add(sim.now, "task", task_id=report["task_id"], device_id=device.device_id, op="result_converted", attempt=report["attempt"], code="bad_message", missing=missing)
            if report["outcome"] == "succeeded":
                linked = [(a["sha256"], a["name"], a["size_bytes"]) for a in report.get("artifacts", [])]
        self.incoming = report
        effects = self.apply({"event": "result", "device_id": device.device_id, "report": report})
        self.incoming = None
        self.seen[seen_key] = report
        disposition = next((effect["disposition"] for effect in effects if effect["effect"] == "result_recorded"), None)
        if disposition in ("settled", "attempt_failed", "kept_for_owner"):
            if disposition == "settled" and report["outcome"] == "succeeded":
                for sha, name, size in linked:
                    self.links.append({"task_id": report["task_id"], "attempt": report["attempt"], "sha256": sha, "name": name, "size_bytes": size})
                    sim.trace.add(sim.now, "artifact", task_id=report["task_id"], op="linked", sha256=sha, name=name, attempt=report["attempt"])
                truth = sim.truths.get(seen_key, {"correct": True, "taint": []})
                self.settled[report["task_id"]] = {"report": report, "truth": truth}
            self.answer_result(device, report["task_id"], msg_id, "ack", disposition=disposition)
            self.reply(device, "ack", {"re": msg_id})
        else:
            self.answer_result(device, report["task_id"], msg_id, "error", code="lease_superseded", retryable=False, disposition=disposition)
            self.reply(device, "error", {"re": msg_id, "code": "lease_superseded", "retryable": False})

    def on_ledger(self, device: SimDevice, body: dict[str, Any]) -> None:
        sim = self.sim
        if device.tier != "worker":
            self.reply(device, "error", {"re": body["msg_id"], "code": "policy_blocked", "retryable": False})
            return
        new = 0
        for entry in body["entries"]:
            key = (device.device_id, entry["seq"])
            if key in self.ledger:
                continue
            clean = redact(dict(entry))
            self.ledger[key] = clean
            new += 1
            self.add_audit(f"device:{device.device_id}", "worker.action", entry["task_id"],
                           {"device_id": device.device_id, "seq": entry["seq"], "attempt": entry["attempt"], "action": clean["action"],
                            "target": clean["target"], "ok": entry["ok"]})
        up_to = max(entry["seq"] for entry in body["entries"])
        sim.trace.add(sim.now, "heartbeat", device_id=device.device_id, op="ledger", entries=len(body["entries"]), new=new, up_to_seq=up_to)
        self.reply(device, "ledger_ack", {"re": body["msg_id"], "up_to_seq": up_to})

    def on_submit(self, device: SimDevice, body: dict[str, Any]) -> None:
        sim = self.sim
        seen_key = (device.device_id, body["msg_id"])
        if seen_key in self.seen:
            stored = self.seen[seen_key]
            sim.trace.add(sim.now, "task", task_id=stored.get("task_id"), device_id=device.device_id, op="submit_dropped",
                          msg_id=body["msg_id"], reason="repeat of a stored message")
            self.reply(device, "accepted", {"re": body["msg_id"], **stored})
            return
        spec = dict(sim.spec_by_key[body["key"]])
        ids = self.submit([spec], origin="n30", origin_device=device.device_id, parent=None)
        answer = {"task_id": ids[0] if ids else None}
        self.seen[seen_key] = answer
        self.reply(device, "accepted", {"re": body["msg_id"], **answer})

    def on_note_ack(self, device: SimDevice, body: dict[str, Any]) -> None:
        note = self.notes.get(body["task_id"])
        if note is not None and note["version"] == body["version"]:
            del self.notes[body["task_id"]]

    # ---- artifacts ----

    def artifact_limit(self, device: SimDevice, task_id: str | None) -> int:
        limits = [LAPTOP_ARTIFACT_LIMIT, int(device.spec.get("max_artifact_bytes", DEFAULT_MAX_ARTIFACT))]
        if task_id in self.meta:
            policy = self.meta[task_id]["envelope"].get("artifact_policy") or {}
            if policy.get("max_bytes") is not None:
                limits.append(int(policy["max_bytes"]))
        return min(limits)

    def may_upload(self, device: SimDevice, task_id: str | None) -> bool:
        lease = self.current.get(task_id or "")
        return lease is not None and lease[1] == device.device_id

    def on_art_head(self, device: SimDevice, body: dict[str, Any]) -> None:
        sha = body["sha256"]
        if sha in self.stored:
            self.reply(device, "art_status", {"re": body["msg_id"], "sha256": sha, "received_bytes": self.stored[sha]["size_bytes"], "complete": True})
            return
        if not self.may_upload(device, body.get("task_id")):
            self.reply(device, "art_status", {"re": body["msg_id"], "sha256": sha, "code": "policy_blocked"})
            return
        self.reply(device, "art_status", {"re": body["msg_id"], "sha256": sha, "received_bytes": self.received.get(sha, 0), "complete": False})

    def on_art_put(self, device: SimDevice, body: dict[str, Any]) -> None:
        sim = self.sim
        sha = body["sha256"]
        task_id = body.get("task_id")
        total = int(body["total"])
        limit = self.artifact_limit(device, task_id)
        if total > limit:
            # Too large: refused before a byte is kept.
            sim.trace.add(sim.now, "artifact", task_id=task_id, device_id=device.device_id, op="refused", sha256=sha, name=body.get("name"),
                          code="artifact_too_large", size_bytes=total, limit=limit)
            self.reply(device, "art_status", {"re": body["msg_id"], "sha256": sha, "code": "artifact_too_large"})
            return
        if sha in self.stored:
            self.reply(device, "art_status", {"re": body["msg_id"], "sha256": sha, "received_bytes": total, "complete": True})
            return
        held = self.received.get(sha, 0)
        if int(body["from"]) != held:
            self.reply(device, "art_status", {"re": body["msg_id"], "sha256": sha, "received_bytes": held, "complete": False})
            return
        end = int(body["to"])
        self.received[sha] = end
        if body.get("interrupted") or end < total:
            sim.trace.add(sim.now, "artifact", task_id=task_id, device_id=device.device_id, op="upload_interrupted", sha256=sha,
                          name=body.get("name"), received_bytes=end, size_bytes=total)
            return
        key = sim.key_of(task_id) if task_id else ""
        content = sha if body.get("content_ok", True) else content_hash(sim.scenario.id, key, str(body.get("name")), total, good=False)
        if content != sha:
            # The content is not its name: deleted, refused and audited.
            self.received.pop(sha, None)
            sim.trace.add(sim.now, "artifact", task_id=task_id, device_id=device.device_id, op="refused", sha256=sha, name=body.get("name"),
                          code="artifact_hash_mismatch", size_bytes=total)
            self.add_audit(f"device:{device.device_id}", "artifact.refused", task_id,
                           {"sha256": sha, "name": body.get("name"), "code": "artifact_hash_mismatch", "size_bytes": total})
            self.reply(device, "art_status", {"re": body["msg_id"], "sha256": sha, "code": "artifact_hash_mismatch"})
            return
        self.received.pop(sha, None)
        self.stored[sha] = {"sha256": sha, "size_bytes": total, "content_sha256": content, "stored_t": sim.now, "task_id": task_id, "name": body.get("name")}
        sim.trace.add(sim.now, "artifact", task_id=task_id, device_id=device.device_id, op="stored", sha256=sha, name=body.get("name"), size_bytes=total)
        self.reply(device, "art_status", {"re": body["msg_id"], "sha256": sha, "received_bytes": total, "complete": True})

    # ---- approvals ----

    def on_approval_needed(self, device: SimDevice, body: dict[str, Any]) -> None:
        sim = self.sim
        task_id = body["task_id"]
        if body.get("tool_class") == "read_only":
            sim.trace.add(sim.now, "approval", task_id=task_id, device_id=device.device_id, op="refused", reason="a read-only tool runs without asking")
            return
        if self.state.get(task_id) != "running":
            sim.trace.add(sim.now, "approval", task_id=task_id, device_id=device.device_id, op="refused", reason="only a running task can ask")
            return
        self.approval_counter += 1
        approval_id = str(uuid.uuid5(NAMESPACE, f"approval/{sim.scenario.id}/{sim.seed}/{self.approval_counter}"))
        expiry = int(sim.config["approval_expiry_ms"])
        approval = {
            "approval_id": approval_id, "task_id": task_id, "attempt": body["attempt"], "tool": redact(body["tool"]),
            "tool_class": body.get("tool_class", "side_effect"), "arguments": redact(body.get("arguments", {})),
            "state": "pending", "answered_by": None, "created_t": sim.now, "expires_t": sim.now + expiry, "resolved_t": None,
            "device_id": device.device_id,
        }
        self.approvals[approval_id] = approval
        effects = self.apply({"event": "approval_needed", "task_id": task_id})
        if any(effect["effect"] == "refused" for effect in effects):
            self.end_approval(approval_id, "expired", "nobody", "approval.withdrawn")
            return
        self.add_audit(f"device:{device.device_id}", "approval.request", task_id,
                       {"approval_id": approval_id, "tool": approval["tool"], "tool_class": approval["tool_class"],
                        "arguments": approval["arguments"], "expires_at": approval["expires_t"]})
        sim.trace.add(sim.now, "approval", task_id=task_id, device_id=device.device_id, op="request", approval_id=approval_id,
                      tool=approval["tool"], tool_class=approval["tool_class"], arguments=approval["arguments"],
                      expires_at=approval["expires_t"], attempt=body["attempt"])
        for name in self.n30_names:
            sim.net.send_down(name, "approval_request", {"approval_id": approval_id, "task_id": task_id, "tool": approval["tool"],
                                                         "arguments": approval["arguments"], "expires_at": approval["expires_t"]})
        sim.at(approval["expires_t"], self.expire_approval, approval_id, order=6, background=True)

    def end_approval(self, approval_id: str, state: str, by: str, action: str) -> dict[str, Any]:
        sim = self.sim
        approval = self.approvals[approval_id]
        approval["state"] = state
        approval["answered_by"] = by
        approval["resolved_t"] = sim.now
        self.add_audit("owner" if by in ("n30", "laptop") else "system", action, approval["task_id"],
                       {"approval_id": approval_id, "decision": state, "answered_by": by})
        sim.trace.add(sim.now, "approval", task_id=approval["task_id"], op="resolved", approval_id=approval_id, outcome=state, by=by)
        return approval

    def on_approval_answer(self, device: SimDevice, body: dict[str, Any]) -> None:
        sim = self.sim
        approval = self.approvals.get(body["approval_id"])
        if device.tier != "personal":
            self.add_audit(f"device:{device.device_id}", "request.refused", None, {"code": "policy_blocked", "type": "approval.answer"})
            self.reply(device, "error", {"re": body["msg_id"], "code": "policy_blocked", "retryable": False})
            return
        if approval is None or approval["state"] != "pending":
            self.reply(device, "ack", {"re": body["msg_id"]})
            return
        decision = body["decision"]
        sim.trace.add(sim.now, "approval", task_id=approval["task_id"], device_id=device.device_id, op="answer",
                      approval_id=approval["approval_id"], decision=decision, by="n30")
        outcome = "approved" if decision == "approve" else "denied"
        self.end_approval(approval["approval_id"], outcome, "n30", "approval.answer")
        self.reply(device, "ack", {"re": body["msg_id"]})
        if self.state.get(approval["task_id"]) == "needs_approval":
            self.apply({"event": "approval_resolved", "task_id": approval["task_id"], "outcome": outcome})
            if outcome == "approved":
                lease = self.current.get(approval["task_id"])
                if lease is not None:
                    sim.net.send_down(sim.names[lease[1]], "approval_granted",
                                      {"task_id": approval["task_id"], "attempt": lease[2], "approval_id": approval["approval_id"]})

    def expire_approval(self, approval_id: str) -> None:
        sim = self.sim
        if not sim.laptop_up:
            sim.when_laptop_up(lambda: self.expire_approval(approval_id))
            return
        approval = self.approvals[approval_id]
        if approval["state"] != "pending":
            return
        self.end_approval(approval_id, "expired", "nobody", "approval.expired")
        if self.state.get(approval["task_id"]) == "needs_approval":
            self.apply({"event": "approval_resolved", "task_id": approval["task_id"], "outcome": "expired"})

    def close_approvals(self, task_id: str, reason: str) -> None:
        for approval in self.approvals.values():
            if approval["task_id"] == task_id and approval["state"] == "pending":
                self.end_approval(approval["approval_id"], "expired", "nobody", "approval.expired")
                self.sim.trace.add(self.sim.now, "approval", task_id=task_id, op="closed", approval_id=approval["approval_id"], reason=reason)

    # ---- the N30 and the owner ----

    def notify_origin(self, task_id: str, state: str, error: Any, attempt: int) -> None:
        meta = self.meta.get(task_id)
        if meta is None or meta["origin"] != "n30":
            return
        self.note_version += 1
        note: dict[str, Any] = {"task_id": task_id, "state": state, "attempt": attempt, "version": self.note_version, "updated_at": self.sim.now}
        if error:
            note["error"] = error
        if state == "succeeded":
            report = (self.settled.get(task_id) or {}).get("report")
            if report is None and self.incoming is not None and self.incoming.get("task_id") == task_id:
                report = self.incoming
            if report is not None:
                note["summary"] = report.get("summary", "")
        # A newer state replaces an older one that still waits.
        self.notes[task_id] = note
        self.flush_notes()

    def flush_notes(self) -> None:
        sim = self.sim
        for name in self.n30_names:
            session = sim.net.links[name].laptop_session
            if not session:
                continue
            for note in sorted(self.notes.values(), key=lambda n: n["version"]):
                if note.get("_sent") == session:
                    continue
                note["_sent"] = session
                payload = {key: value for key, value in note.items() if not key.startswith("_")}
                sim.net.send_down(name, "task_state", {"note": payload})

    def owner_decision(self, task_id: str) -> None:
        owner = self.sim.scenario.owner
        decision = owner.get("blocked", "none")
        if decision not in ("run_again", "cancel", "accept_late_result"):
            return
        if self.decisions.get(task_id, 0) >= int(owner.get("max", 1)):
            return
        self.decisions[task_id] = self.decisions.get(task_id, 0) + 1
        self.sim.at(self.sim.now + int(owner.get("after_ms", 30_000)), self.decide, task_id, decision, order=6)

    def decide(self, task_id: str, decision: str) -> None:
        sim = self.sim
        if not sim.laptop_up:
            sim.when_laptop_up(lambda: self.decide(task_id, decision))
            return
        if self.state.get(task_id) != "blocked":
            return
        sim.trace.add(sim.now, "task", task_id=task_id, op="decision", decision=decision)
        self.apply({"event": "decide", "task_id": task_id, "decision": decision})

    # ---- the audit log ----

    def add_audit(self, actor: str, action: str, subject: str | None, detail: dict[str, Any]) -> None:
        self.audit.append({
            "seq": len(self.audit) + 1, "t": self.sim.now, "actor": actor, "action": action, "subject": subject,
            "detail": json.dumps(redact(detail), sort_keys=True, separators=(",", ":")),
        })


class Simulation:
    """One scenario, one seed, one configuration, against one simhost process."""

    def __init__(self, scenario: Scenario, seed: int, config: dict[str, Any], simhost_path: str | Path, *,
                 run_id: str, set_digest: str = "") -> None:
        self.scenario = scenario
        self.seed = seed
        self.config = config
        self.config_hash = config_hash(config)
        self.orch_config = orchestrator_config(config, power=scenario.power)
        self.simhost_path = Path(simhost_path)
        self.run_id = run_id
        self.set_digest = set_digest
        self.trace = Trace(run_id, scenario.id, seed)
        self.rng = random.Random(seed)
        self.now = 0
        self.next_wakeup: int | None = None
        self.laptop_up = True
        self.protocol_problems: list[str] = []
        self.model_context: tuple[str | None, str | None] = (None, None)
        self.truths: dict[tuple[str, str], dict[str, Any]] = {}
        self.side_effects: list[dict[str, Any]] = []
        self._queue: list[tuple[int, int, int, bool, Callable[..., Any], tuple[Any, ...]]] = []
        self._counter = 0
        self._foreground = 0
        self._up_waiters: list[Callable[[], None]] = []
        self._end_at: int | None = None
        self._stop = False
        self.faults = FaultPlan(parse_plan(scenario.all_faults()))
        self.scripted = ScriptedClient()
        cap = int(config["budget_cap_micros"])
        if "remaining_micros" in scenario.budget:
            prespent = cap - int(scenario.budget["remaining_micros"])
        else:
            prespent = int(scenario.budget.get("prespent_micros", 0))
        self.prespent = prespent
        self.ledger = LocalLedger(cap, prespent_micros=prespent, on_event=self._budget_event)
        self.wrapper = ModelWrapper(self.ledger, client=self.scripted, models=config["models"], on_event=self._model_event, env={})
        self.devices: dict[str, SimDevice] = {}
        self.ids: dict[str, str] = {}
        self.names: dict[str, str] = {}
        for index, spec in enumerate(scenario.devices):
            device_id = device_id_for(scenario.id, index, spec["name"])
            rng = random.Random(self.rng.getrandbits(64))
            tier = spec["tier"]
            role = spec.get("role") or {"personal": "n30", "local": "agent_runtime"}.get(tier, "worker")
            cls = {"n30": N30, "agent_runtime": AgentRuntime}.get(role, Worker)
            device = cls(self, spec, device_id, rng)
            self.devices[spec["name"]] = device
            self.ids[spec["name"]] = device_id
            self.names[device_id] = spec["name"]
        self.net = Network(self)
        self.shim = LaptopShim(self)
        self.task_ids: dict[str, str] = {}
        self.task_keys: dict[str, str] = {}
        self.spec_by_key: dict[str, dict[str, Any]] = {}
        self.children_by_parent_key: dict[str, list[dict[str, Any]]] = {}
        for task in scenario.tasks:
            self.spec_by_key[task["key"]] = task
            fan_out = task.get("fan_out")
            if fan_out:
                children = expand_tasks(fan_out["children"])
                self.children_by_parent_key[task["key"]] = children
                for child in children:
                    self.spec_by_key[child["key"]] = child
        self.pending_submissions = 0
        self.host: Simhost | None = None

    # ---- the clock ----

    def at(self, t: int, fn: Callable[..., Any], *args: Any, order: int = 5, background: bool = False) -> None:
        when = max(int(t), self.now)
        self._counter += 1
        if not background:
            self._foreground += 1
        heapq.heappush(self._queue, (when, order, self._counter, background, fn, args))

    def when_laptop_up(self, fn: Callable[[], None]) -> None:
        self._up_waiters.append(fn)

    # ---- what devices ask ----

    def key_of(self, task_id: str | None) -> str:
        if task_id is None:
            return ""
        return self.task_keys.get(task_id, task_id)

    def spec_of(self, task_id: str) -> dict[str, Any]:
        meta = self.shim.meta.get(task_id)
        if meta is not None:
            return meta["spec"]
        return self.spec_by_key.get(self.key_of(task_id), {})

    def state_of(self, task_id: str) -> str:
        return self.shim.state.get(task_id, "")

    def agent_runtime(self) -> AgentRuntime | None:
        for device in self.devices.values():
            if isinstance(device, AgentRuntime):
                return device
        return None

    def artifacts_of(self, task_id: str) -> list[dict[str, Any]]:
        key = self.key_of(task_id)
        spec = self.spec_of(task_id)
        return [
            {"name": a["name"], "size_bytes": int(a["size_bytes"]), "sha256": content_hash(self.scenario.id, key, a["name"], int(a["size_bytes"])), "content_ok": True}
            for a in spec.get("artifacts", [])
        ]

    def inputs_of(self, task_id: str) -> tuple[list[str], bool, list[str]]:
        """The tasks whose output this task reads, whether all of it was right, and the faults
        that touched it."""
        meta = self.shim.meta.get(task_id, {})
        envelope = meta.get("envelope", {})
        inputs = list(envelope.get("depends_on", []))
        correct = True
        taint: list[str] = []
        for dependency in inputs:
            truth = self.settled_truth(dependency)
            if truth is not None:
                correct = correct and bool(truth.get("correct", True))
                taint.extend(truth.get("taint", []))
        shared = meta.get("spec", {}).get("_taint")
        if shared:
            correct = False
            taint.append(shared)
        return inputs, correct, sorted(set(taint))

    def settled_truth(self, task_id: str) -> dict[str, Any] | None:
        settled = self.shim.settled.get(task_id)
        return None if settled is None else settled["truth"]

    def children_specs(self, parent_id: str) -> list[dict[str, Any]]:
        return self.children_by_parent_key.get(self.key_of(parent_id), [])

    def submit_children(self, parent_id: str, specs: list[dict[str, Any]]) -> list[str]:
        parent_key = self.key_of(parent_id)
        children = []
        for spec in specs:
            child = dict(spec)
            child.setdefault("_idempotency_key", f"{self.scenario.id}:{parent_key}:{spec['key']}")
            children.append(child)
        return self.shim.submit(children, origin="laptop", origin_device=None, parent=parent_id)

    def child_record(self, child_id: str) -> dict[str, Any]:
        links = [link for link in self.shim.links if link["task_id"] == child_id]
        verified = [
            link["name"] for link in links
            if link["sha256"] in self.shim.stored and self.shim.stored[link["sha256"]]["content_sha256"] == link["sha256"]
        ]
        settled = self.shim.settled.get(child_id)
        return {
            "task_id": child_id,
            "state": self.state_of(child_id),
            "artifacts": [{"name": link["name"], "sha256": link["sha256"]} for link in links],
            "verified_names": verified,
            "summary": settled["report"].get("summary", "") if settled else "",
        }

    def required_names_of(self, task_id: str) -> list[str]:
        meta = self.shim.meta.get(task_id, {})
        return list((meta.get("envelope", {}).get("artifact_policy") or {}).get("required_names", []))

    def side_effect(self, device: SimDevice, task_id: str, attempt: int, step: str, tool: str, tool_class: str,
                    arguments: dict[str, Any], approval_id: str | None, grant: str | None) -> None:
        self.trace.add(self.now, "tool_call", task_id=task_id, device_id=device.device_id, op="call", tool=tool, **{"class": tool_class},
                       attempt=attempt, step=step, approval_id=approval_id, granted_by="grant" if grant else "approval",
                       grant=grant, arguments=arguments)
        self.side_effects.append({"task_id": task_id, "attempt": attempt, "step": step, "device_id": device.device_id,
                                  "t": self.now, "approval_id": approval_id, "grant": grant})

    def trace_device(self, device: SimDevice, kind: str, task_id: str | None, **attrs: Any) -> None:
        self.trace.add(self.now, kind, task_id=task_id, device_id=device.device_id, **attrs)

    def record_fault(self, fault: Fault, *, task_id: str | None = None, device: SimDevice | None = None, note: str = "",
                     tasks_hit: list[str] | None = None) -> None:
        device_id = device.device_id if device is not None else None
        hits = list(tasks_hit) if tasks_hit is not None else ([task_id] if task_id else self.tasks_on(device_id))
        self.trace.add(self.now, "fault", task_id=task_id, device_id=device_id, fault_id=fault.id, category=fault.category,
                       level=fault.level, what=fault.what, args=fault.args, note=note, tasks_hit=hits,
                       devices_hit=[device_id] if device_id else [], window_ms=fault.when.get("for_ms"))

    def tasks_on(self, device_id: str | None) -> list[str]:
        if device_id is None:
            return []
        return [task_id for task_id, lease in self.shim.current.items() if lease[1] == device_id]

    # ---- hooks the devices call ----

    def claim_hook(self, device: SimDevice, task_id: str, attempt: int) -> None:
        whats = ("crash", "hang", "reboot", "partition", "drop_connection", "dns_failure", "latency", "late_heartbeats",
                 "clock_rate", "low_battery", "heat", "capability_stops")
        while True:
            fault = self.faults.take("worker", "claim", device=device.name, task=self.key_of(task_id), attempt=attempt, what=whats)
            if fault is None:
                return
            delay = int(fault.when.get("delay_ms", 0))
            self.at(self.now + delay, self.start_fault, fault, device.name, task_id, order=1)

    def dup_hook(self, device: SimDevice, message: str, body: dict[str, Any]) -> None:
        """Called just before a device sends a submission or a result."""
        task_key = body.get("key") if message == "submit" else self.key_of(body.get("report", {}).get("task_id"))
        while True:
            fault = self.faults.take("worker", message, device=device.name, task=task_key, message=message,
                                     what=("duplicate_message", "resubmit_same_key"))
            if fault is None:
                return
            if fault.what == "duplicate_message":
                self.record_fault(fault, task_id=self.task_ids.get(task_key or ""), device=device,
                                  note=f"the {message} arrives twice with the same message id")
                delay = int(fault.args.get("delay_ms", 1))
                self.at(self.now + delay, self._send_copy, device.name, message, dict(body), order=2)
            elif fault.what == "resubmit_same_key" and isinstance(device, N30):
                delay = int(fault.args.get("delay_ms", 3_000))
                self.record_fault(fault, task_id=self.task_ids.get(task_key or ""), device=device,
                                  note=f"the N30 submits the same key again after {delay} ms")
                spec = self.spec_by_key[task_key]
                self.at(self.now + delay, device.submit, task_key, self._submit_body(spec), order=6)
            else:
                self.record_fault(fault, task_id=self.task_ids.get(task_key or ""), device=device,
                                  note="only the N30 submits tasks: nothing was resubmitted")

    def _send_copy(self, name: str, message: str, body: dict[str, Any]) -> None:
        device = self.devices[name]
        if device.alive and device.session:
            self.net.send_up(device, message, body)

    def _submit_body(self, spec: dict[str, Any]) -> dict[str, Any]:
        return {"goal": spec.get("goal") or self.scenario.goal, "idempotency_key": f"{self.scenario.id}:{spec['key']}"}

    # ---- faults with a time ----

    def start_fault(self, fault: Fault, name: str | None = None, task_id: str | None = None) -> None:
        if fault.at_ms is not None:
            self.faults.fire_timed(fault)
        name = name or fault.where.get("device")
        device = self.devices.get(name) if name else None
        what = fault.what
        if device is None:
            self.record_fault(fault, task_id=task_id, note="no device to apply it to")
            return
        link = self.net.links[device.name]
        window = int(fault.when.get("for_ms", 0))
        hits = self.tasks_on(device.device_id)
        if task_id and task_id not in hits:
            hits.append(task_id)
        note = ""
        if what == "partition":
            link.blocked_until = max(link.blocked_until, self.now + window)
            self.at(self.now + window, self._heal, device.name, order=1)
            note = f"nothing passes for {window} ms"
        elif what in ("drop_connection", "dns_failure"):
            link.blocked_until = max(link.blocked_until, self.now + window)
            if device.session:
                device.on_session_lost("network")
            link.device_session = 0
            if link.laptop_session:
                session = link.laptop_session
                self.at(self.now + self.net.latency(device), self._drop_at_laptop, device.name, session, order=1)
            self.at(self.now + window, self._heal, device.name, order=1)
            note = f"the connection closes; the network comes back after {window} ms"
        elif what == "latency":
            extra = int(fault.args.get("extra_ms", 5_000))
            link.extra.append((self.now, self.now + window, extra))
            self.at(self.now + window, self._heal, device.name, order=1)
            note = f"{extra} ms more each way for {window} ms"
        elif what in ("crash", "reboot"):
            reboot = fault.args.get("reboot_after_ms", 3_000 if what == "reboot" else None)
            device.crash(int(reboot) if reboot is not None else None)
            note = "the worker process dies" + (f"; it starts again after {reboot} ms" if reboot is not None else "")
        elif what == "hang":
            device.hang(window)
            note = f"the device does nothing for {window} ms"
        elif what == "low_battery":
            device.overrides["battery_pct"] = int(fault.args.get("battery_pct", 15))
            device.overrides["charging"] = False
            note = f"the battery reads {device.overrides['battery_pct']} percent"
        elif what == "heat":
            device.overrides["thermal_level"] = int(fault.args.get("thermal_level", 6))
            note = f"the heat reads {device.overrides['thermal_level']}"
        elif what == "capability_stops":
            capability = str(fault.args.get("capability", "shizuku"))
            if isinstance(device, Worker):
                device.capability_stopped(capability, fault)
            note = f"{capability} stops"
        elif what == "late_heartbeats":
            device.beats_held_until = max(device.beats_held_until, self.now + window)
            note = f"heartbeats are held back for {window} ms"
        elif what == "clock_rate":
            device.clock.set_rate(self.now, int(fault.args.get("rate_ppm", 1_000_000)))
            note = f"the clock runs at {fault.args.get('rate_ppm')} parts per million"
        self.record_fault(fault, task_id=task_id, device=device, note=note, tasks_hit=hits)

    def _heal(self, name: str) -> None:
        self.trace.add(self.now, "heartbeat", device_id=self.ids[name], op="session", state="network_back")

    def _drop_at_laptop(self, name: str, session: int) -> None:
        link = self.net.links[name]
        if link.laptop_session == session and self.laptop_up:
            link.laptop_session = 0
            self.shim.device_disconnected(name, "network")

    # ---- the laptop's restarts ----

    def laptop_down(self, down_ms: int) -> None:
        self.trace.add(self.now, "lease", op="laptop_down", down_ms=down_ms)
        for name in self.devices:
            self.net.close_from_laptop(name, "laptop restart")
        self.laptop_up = False
        self.at(self.now + down_ms, self.laptop_restart, order=0)

    def laptop_restart(self) -> None:
        self.laptop_up = True
        self.shim.status = {}
        self.shim.apply({"event": "restarted"})
        self.trace.add(self.now, "lease", op="laptop_restarted")
        runtime = self.agent_runtime()
        if runtime is not None:
            runtime.session = False
            runtime.connecting = False
            runtime.retry_wait = RETRY_FIRST_MS
            runtime.try_connect()
            runtime.on_laptop_restart()
        waiters, self._up_waiters = self._up_waiters, []
        for fn in waiters:
            fn()

    # ---- budget and model events ----

    def _budget_event(self, op: str, **attrs: Any) -> None:
        task_id, device_id = self.model_context
        self.trace.add(self.now, "budget", task_id=task_id, device_id=device_id, op=op, simulated=True, **attrs)

    def _model_event(self, attrs: dict[str, Any]) -> None:
        task_id, device_id = self.model_context
        self.trace.add(self.now, "model_call", task_id=task_id, device_id=device_id, **attrs)

    # ---- running ----

    def _schedule_start(self) -> None:
        for device in self.devices.values():
            if isinstance(device, AgentRuntime) and "connect_at_ms" not in device.spec:
                self.at(0, device.try_connect, order=3)
            else:
                device.start()
        for spec in self.scenario.tasks:
            via = spec.get("submit_via", "n30")
            self.pending_submissions += 1
            self.at(int(spec.get("submit_at", 5_000)), self._submit_top, spec["key"], via, order=6)
        for fault in self.faults.timed():
            self.at(fault.at_ms, self.start_fault, fault, order=1)
        for restart in self.scenario.laptop_restarts:
            self.at(int(restart["at_ms"]), self.laptop_down, int(restart["down_ms"]), order=0)

    def _submit_top(self, key: str, via: str) -> None:
        self.pending_submissions -= 1
        spec = self.spec_by_key[key]
        if via == "n30":
            n30 = next((d for d in self.devices.values() if isinstance(d, N30)), None)
            if n30 is not None:
                n30.submit(key, self._submit_body(spec))
                return
        if not self.laptop_up:
            self.pending_submissions += 1
            self.when_laptop_up(lambda: self._submit_top(key, via))
            return
        self.shim.submit([dict(spec)], origin="laptop", origin_device=None, parent=None)

    def _settled(self) -> bool:
        if self.pending_submissions or self._foreground > 0 or not self.laptop_up:
            return False
        if any(device.outbox for device in self.devices.values() if isinstance(device, N30)):
            return False
        if not self.shim.state:
            return False
        if any(approval["state"] == "pending" for approval in self.shim.approvals.values()):
            return False
        owner_acts = self.scenario.owner.get("blocked", "none") != "none"
        most = int(self.scenario.owner.get("max", 1))
        for task_id, state in self.shim.state.items():
            if state in TERMINAL:
                continue
            if state == "blocked" and (not owner_acts or self.shim.decisions.get(task_id, 0) >= most):
                continue
            return False
        return True

    def _maybe_end(self, at: int) -> None:
        if self._end_at == at and self._settled_ignoring_end():
            self._stop = True

    def _settled_ignoring_end(self) -> bool:
        return self._settled()

    def run(self) -> RunRecord:
        settle_ms = 3 * int(self.orch_config["heartbeat_ms"])
        horizon = self.scenario.horizon_ms
        with Simhost(self.simhost_path) as host:
            self.host = host
            host.config(self.orch_config)
            self._schedule_start()
            while not self._stop:
                next_event = self._queue[0][0] if self._queue else None
                wake = self.next_wakeup if self.laptop_up else None
                if wake is not None and wake > self.now and (next_event is None or wake < next_event):
                    if wake > horizon:
                        break
                    self.now = wake
                    self.shim.apply({"event": "tick"})
                    continue
                if next_event is None or next_event > horizon:
                    break
                t, _order, _count, background, fn, args = heapq.heappop(self._queue)
                if not background:
                    self._foreground -= 1
                self.now = t
                fn(*args)
                if self._settled():
                    if self._end_at is None:
                        self._end_at = self.now + settle_ms
                        self.at(self._end_at, self._maybe_end, self._end_at, order=9, background=True)
                else:
                    self._end_at = None
            end_t = self.now
            final = host.state(end_t)
        return self.record(final, end_t)

    def header(self) -> dict[str, Any]:
        devices = []
        for name, device in self.devices.items():
            devices.append({
                "name": name,
                "device_id": device.device_id,
                "tier": device.tier,
                "role": device.role,
                "capabilities": dict(device.spec.get("capabilities", {}), **({"agent": 1} if isinstance(device, AgentRuntime) else {})),
                "slots": device.slots if isinstance(device, Worker) else int(device.spec.get("slots", 0)),
                "policy": device.spec.get("policy", {}),
                "max_artifact_bytes": int(device.spec.get("max_artifact_bytes", DEFAULT_MAX_ARTIFACT)),
            })
        return {
            "run_id": self.run_id,
            "scenario_id": self.scenario.id,
            "scenario_version": self.scenario.version,
            "scenario_title": self.scenario.title,
            "scenario_set": self.set_digest,
            "config_hash": self.config_hash,
            "orchestrator_config": self.orch_config,
            "approval_expiry_ms": int(self.config["approval_expiry_ms"]),
            "laptop_artifact_limit": LAPTOP_ARTIFACT_LIMIT,
            "model_ids": self.wrapper.model_ids(),
            "seeds": list(self.scenario.seeds),
            "seed": self.seed,
            "grader_version": GRADER_VERSION,
            "tester_version": TESTER_VERSION,
            "trace_format": TRACE_FORMAT,
            "devices": devices,
            "faults": [fault.spec() for fault in parse_plan(self.scenario.all_faults())],
            "invariants": self.scenario.invariants,
        }

    def record(self, final: dict[str, Any], end_t: int) -> RunRecord:
        shim = self.shim
        final_tasks = {task["task_id"]: task for task in final.get("tasks", [])}
        tasks = []
        for task_id, meta in shim.meta.items():
            state = final_tasks.get(task_id, {})
            tasks.append({
                "task_id": task_id, "key": meta["key"], "state": state.get("state"), "attempt": state.get("attempt"),
                "tries": state.get("tries"), "error_code": state.get("error"), "idempotent": meta["envelope"]["idempotent"],
                "parent_task_id": meta.get("parent"),
            })
        device_ledger = []
        for name, device in self.devices.items():
            if isinstance(device, Worker) and device.tier == "worker":
                link = self.net.links[name]
                connected = bool(device.alive and device.session and link.laptop_session and link.laptop_session == link.device_session)
                for entry in device.ledger:
                    device_ledger.append(dict(redact(entry), device_id=device.device_id, connected_at_end=connected))
        facts = {
            "tasks": tasks,
            "artifacts": list(shim.stored.values()),
            "artifact_links": list(shim.links),
            "audit": list(shim.audit),
            "ledger_received": [dict(entry, device_id=key[0]) for key, entry in shim.ledger.items()],
            "device_ledger": device_ledger,
            "side_effects": list(self.side_effects),
            "approvals": [
                {k: v for k, v in approval.items() if k in ("approval_id", "task_id", "attempt", "tool", "state", "answered_by", "created_t", "expires_t", "resolved_t")}
                for approval in shim.approvals.values()
            ],
        }
        return RunRecord(
            scenario=self.scenario,
            seed=self.seed,
            run_id=self.run_id,
            header=self.header(),
            events=self.trace.events,
            final_state=final,
            facts=facts,
            end_t=end_t,
            simulated_micros=self.ledger.spent - self.prespent,
            protocol_problems=list(self.protocol_problems),
        )


def run_scenario(scenario: Scenario, seed: int, config: dict[str, Any], simhost_path: str | Path, *, run_id: str,
                 set_digest: str = "", store: Store | None = None) -> RunRecord:
    """Plays one scenario with one seed and returns what it left. When a store is given, the
    laptop's records of the run are written to it."""
    record = Simulation(scenario, seed, config, simhost_path, run_id=run_id, set_digest=set_digest).run()
    if store is not None:
        store.replace_run((run_id, scenario.id, seed), record.facts)
    return record
