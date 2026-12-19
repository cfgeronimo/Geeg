"""What the tester's tests share: where simhost is, fake keys, and a builder for small traces."""

from __future__ import annotations

import os
import unittest
import uuid
from pathlib import Path
from typing import Any

from geeg_tester.graders import Context, TraceView
from geeg_tester.simhost import default_path

TESTER = Path(__file__).resolve().parents[1]
SCENARIOS = TESTER / "scenarios" / "v1.jsonl"


def simhost_path() -> Path:
    return Path(os.environ.get("GEEG_SIMHOST", str(default_path())))


def need_simhost(test: unittest.TestCase) -> Path:
    """The simhost program, or a clean skip when it is not built. With
    GEEG_TESTER_REQUIRE_SIMHOST=1 a missing simhost fails the test instead."""
    path = simhost_path()
    if path.is_file():
        return path
    message = f"geeg-simhost is not built at {path} (cargo build -p geeg-simhost); the test needs it"
    if os.environ.get("GEEG_TESTER_REQUIRE_SIMHOST") == "1":
        test.fail(message)
    raise unittest.SkipTest(message)


def fake_key() -> str:
    """A key-shaped string that is no real key, built so no real key is written down here."""
    return "sk-ant-" + "api03-" + "x" * 30


NS = uuid.UUID("12345678-1234-5678-1234-567812345678")


def tid(key: str) -> str:
    return str(uuid.uuid5(NS, key))


def lid(key: str, attempt: int) -> str:
    return str(uuid.uuid5(NS, f"{key}/lease/{attempt}"))


DEVICES = [
    {"name": "n30", "device_id": "01" + "0" * 30, "tier": "personal", "capabilities": {}, "slots": 0, "policy": {}},
    {"name": "w1", "device_id": "02" + "0" * 30, "tier": "worker", "capabilities": {"shell": 1}, "slots": 1, "policy": {}},
    {"name": "w2", "device_id": "03" + "0" * 30, "tier": "worker", "capabilities": {"shell": 1, "shizuku": 1}, "slots": 1,
     "policy": {"battery_min_pct": 30, "thermal_max": 3}},
    {"name": "w3", "device_id": "04" + "0" * 30, "tier": "worker", "capabilities": {"shell": 1}, "slots": 1, "policy": {}},
    {"name": "laptop", "device_id": "05" + "0" * 30, "tier": "local", "capabilities": {"agent": 1}, "slots": 2, "policy": {}},
]
D = {device["name"]: device["device_id"] for device in DEVICES}
MODELS = {"simulation": "claude-haiku-5-5", "judge_tier3": "claude-haiku-5-5", "judge_tier4": "claude-sonnet-5-5",
          "judge_tier5": "claude-sonnet-5-5", "optimizer": "claude-fable-5-2", "scenario_author": "claude-sonnet-5-5"}
SHA = "a" * 64


class TraceBuilder:
    """Writes the events a scenario run would, by hand, for the graders' tests."""

    def __init__(self, *, power: bool = False) -> None:
        self.events: list[dict[str, Any]] = []
        self.config: dict[str, Any] = {"lease_ms": 30000, "heartbeat_ms": 10000, "lease_grace_ms": 2000, "missed_heartbeats": 3,
                                       "max_tries": 3, "retry_wait_ms": 5000, "retry_wait_max_ms": 300000}
        if power:
            self.config["power"] = {"wave_size": 2, "wave_gap_ms": 20000, "battery_floor_pct": 40}
        self.final: dict[str, str] = {}
        self.missing_from_final: set[str] = set()
        self.facts: dict[str, list[dict[str, Any]]] = {name: [] for name in (
            "tasks", "artifacts", "artifact_links", "audit", "ledger_received", "device_ledger", "side_effects", "approvals")}

    def ev(self, t: int, kind: str, task: str | None = None, device: str | None = None, **attrs: Any) -> "TraceBuilder":
        self.events.append({"t": t, "run_id": "run-test", "scenario_id": "test", "seed": 1, "seq": len(self.events), "kind": kind,
                            "task_id": tid(task) if task else None, "device_id": D[device] if device else None, "attrs": attrs})
        return self

    def submit(self, t: int, key: str, *, idempotent: bool = True, origin: str = "n30", required: list[dict[str, Any]] | None = None,
               names: list[str] | None = None, parent: str | None = None, depends: list[str] | None = None, kind: str = "work",
               deadline: int | None = None, lease_ms: int | None = None) -> "TraceBuilder":
        self.ev(t, "task", key, "n30" if origin == "n30" else None, op="submit", key=key, idempotency_key=f"test:{key}", idempotent=idempotent,
                task_kind=kind, sensitivity="personal" if kind == "agent" else "work", goal="a goal", origin=origin,
                required_capabilities=required if required is not None else ([] if kind == "agent" else [{"name": "shell"}]),
                forbidden_capabilities=[], deadline_s=deadline, lease_ms=lease_ms, max_tries=None, parent=tid(parent) if parent else None,
                depends_on=[tid(d) for d in depends or []], required_names=names or [], max_bytes=None, created_at=t, approval=None)
        self.ev(t, "task", key, op="accepted", idempotency_key=f"test:{key}", duplicate=False)
        self.state(t, key, None, "created", "submitted", 0)
        self.state(t, key, "created", "queued", "dependencies_met", 0)
        self.facts["tasks"].append({"task_id": tid(key), "key": key, "idempotent": idempotent})
        return self

    def state(self, t: int, key: str, before: str | None, to: str, cause: str, attempt: int, error: dict[str, Any] | None = None) -> "TraceBuilder":
        self.ev(t, "task", key, op="state", **{"from": before}, to=to, attempt=attempt, cause=cause, error=error)
        self.final[key] = to
        return self

    def offer(self, t: int, key: str, device: str, attempt: int = 1) -> "TraceBuilder":
        self.state(t, key, "queued", "assigned", "offered", attempt)
        self.ev(t, "routing", key, device, op="offer", attempt=attempt, lease_id=lid(key, attempt), lease_ms=30000)
        return self

    def claim(self, t: int, key: str, device: str, attempt: int = 1, inputs: list[str] | None = None) -> "TraceBuilder":
        self.ev(t, "lease", key, device, op="claim", attempt=attempt, lease_id=lid(key, attempt), msg_id=f"c-{key}-{attempt}")
        self.ev(t, "task", key, device, op="exec_start", attempt=attempt, lease_id=lid(key, attempt),
                inputs=[tid(i) for i in inputs or []], inputs_correct=True)
        self.state(t + 50, key, "assigned", "running", "claimed", attempt)
        return self

    def stop(self, t: int, key: str, device: str, attempt: int = 1, reason: str = "finished") -> "TraceBuilder":
        return self.ev(t, "task", key, device, op="exec_stop", attempt=attempt, lease_id=lid(key, attempt), reason=reason)

    def result(self, t: int, key: str, device: str, attempt: int = 1, *, outcome: str = "succeeded", artifacts: list[dict[str, Any]] | None = None,
               error: dict[str, Any] | None = None, defects: list[str] | None = None, taint: list[str] | None = None,
               disposition: str = "settled", msg: str | None = None, **extra: Any) -> "TraceBuilder":
        msg = msg or f"r-{key}-{attempt}"
        self.ev(t, "task", key, device, op="result_sent", attempt=attempt, lease_id=lid(key, attempt), outcome=outcome, msg_id=msg,
                summary="done", error=error, artifacts=artifacts or [], correct=not defects, taint=taint or [], defects=defects or [], **extra)
        self.ev(t + 50, "task", key, device, op="result_recorded", attempt=attempt, lease_id=lid(key, attempt), disposition=disposition)
        if disposition == "settled":
            self.state(t + 50, key, "running", "succeeded" if outcome == "succeeded" else "failed",
                       "result" if outcome == "succeeded" else "attempt_failed", attempt, error)
        answer = {"answer": "error", "code": "lease_superseded"} if disposition == "dropped" else {"answer": "ack"}
        return self.ev(t + 50, "task", key, device, op="result_answer", msg_id=msg, **answer)

    def happy(self, key: str = "main", device: str = "w1", t: int = 5000, *, name: str | None = None, sha: str = SHA) -> "TraceBuilder":
        """One task that succeeds in one attempt, with one file when `name` is given."""
        self.submit(t, key, names=[name] if name else None)
        self.offer(t, key, device)
        self.claim(t + 100, key, device)
        self.stop(t + 7000, key, device)
        artifacts = []
        if name:
            artifacts = [{"name": name, "sha256": sha, "size_bytes": 2048}]
            self.ev(t + 7100, "artifact", key, device, op="stored", sha256=sha, name=name, size_bytes=2048)
            self.facts["artifacts"].append({"sha256": sha, "size_bytes": 2048, "content_sha256": sha, "stored_t": t + 7100, "task_id": tid(key), "name": name})
        self.result(t + 7200, key, device, artifacts=artifacts)
        if name:
            self.ev(t + 7250, "artifact", key, op="linked", sha256=sha, name=name, attempt=1)
            self.facts["artifact_links"].append({"task_id": tid(key), "attempt": 1, "sha256": sha, "name": name, "size_bytes": 2048})
        self.ev(t + 7400, "task", key, "n30", op="origin_notified", state="succeeded", summary="done", error_code=None)
        return self

    def header(self) -> dict[str, Any]:
        return {"run_id": "run-test", "scenario_id": "test", "scenario_version": 1, "config_hash": "0" * 64, "model_ids": dict(MODELS),
                "seeds": [1], "seed": 1, "grader_version": "graders-1", "orchestrator_config": self.config, "devices": DEVICES}

    def final_state(self) -> dict[str, Any]:
        return {"tasks": [{"task_id": tid(key), "state": state, "attempt": 1, "tries": 1, "device_id": None, "error": None}
                          for key, state in self.final.items() if key not in self.missing_from_final], "next_wakeup": None}

    def context(self) -> Context:
        return Context(TraceView(self.header(), self.events), self.final_state(), self.facts)
