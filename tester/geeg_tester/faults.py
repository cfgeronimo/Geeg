"""The fault plan (`docs/HARNESS_PLAN.md`, section 5): eight categories at three levels.

A fault plan is a list of entries, each saying when, where and what:

    {"id": "f1", "category": "network", "level": "worker", "what": "partition",
     "where": {"device": "w1"}, "when": {"on": "claim", "task": "main", "delay_ms": 5000,
     "for_ms": 60000}, "args": {}, "times": 1}

`when` is either `{"at_ms": N}` (virtual time) or `{"on": HOOK, ...}` with optional filters:
`task` (a task key), `attempt`, `turn` (a planning turn), `delay_ms` (start this long after the
hook) and `for_ms` (how long a window lasts). `where` narrows by `device` (a device name),
`task`, `artifact` (a file name) or `message` (a message type). `times` says how often the fault
may fire (default once).

Levels:

- `planner`: the answers given to the planning run of an agent task (the simulated agent
  runtime on the laptop). Hook: `plan` (each planning turn).
- `worker`: the simulated device. Hooks: `at_ms`, `offer`, `claim`, `finish`, `upload`,
  `result`, `submit`, `connect`, `cancel`.
- `aggregator`: the child results on their way back to the parent task. Hook: `aggregate`.

The simulator applies each fault where its hook fires and writes one `fault` trace event every
time a fault fires, with what it hit. `CATALOGUE` lists every `what` with its effect.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

CATEGORIES: tuple[str, ...] = ("format", "logic", "tool_call", "timing", "network", "worker", "artifact", "cascade")
LEVELS: tuple[str, ...] = ("planner", "worker", "aggregator")

HOOKS: dict[str, tuple[str, ...]] = {
    "planner": ("plan",),
    "worker": ("offer", "claim", "finish", "upload", "result", "submit", "connect", "cancel"),
    "aggregator": ("aggregate",),
}

# (category, level) -> {what: the effect, in words}
CATALOGUE: dict[tuple[str, str], dict[str, str]] = {
    # ---- worker level: the simulated device ----
    ("format", "worker"): {
        "malformed_result": "The device sends a task.result body that fails its schema. The laptop "
        "refuses it as bad_message and it changes nothing.",
    },
    ("logic", "worker"): {
        "wrong_output": "A well-formed result whose output is wrong. Nothing in the system can tell; "
        "it marks the result incorrect in the trace.",
    },
    ("tool_call", "worker"): {
        "bad_tool_call": "The run calls a tool that does not exist, or with wrong arguments. The "
        "attempt fails with a structured bad_message error.",
    },
    ("timing", "worker"): {
        "late_heartbeats": "The device's heartbeats are held back for for_ms.",
        "slow_claim": "The device answers an offer only after args.delay_ms.",
        "clock_rate": "The device's clock runs at args.rate_ppm parts per million from the hook on.",
    },
    ("network", "worker"): {
        "partition": "Nothing passes between the device and the laptop for for_ms. Neither side "
        "sees the connection close.",
        "drop_connection": "The connection closes; the laptop sees it go. The device reconnects "
        "after for_ms.",
        "dns_failure": "The connection closes and the device cannot reach the laptop for for_ms.",
        "latency": "Every message to and from the device takes args.extra_ms longer for for_ms.",
        "duplicate_message": "One message (where.message: submit, offer or result) is delivered "
        "twice with the same message id; args.delay_ms apart (default 1 ms).",
        "drop_message": "One message (where.message: offer or cancel) is lost on its way.",
        "resubmit_same_key": "The N30 submits the task again, as a new message with the same "
        "idempotency key, after args.delay_ms.",
    },
    ("worker", "worker"): {
        "crash": "The device's worker process dies; the laptop sees the connection close. It "
        "starts again after args.reboot_after_ms, if given, keeping only what is on its disk.",
        "hang": "The device stops doing anything for for_ms, with its connection open.",
        "reboot": "As crash, starting again after args.reboot_after_ms (default 3 seconds).",
        "low_battery": "The battery reading becomes args.battery_pct (not charging).",
        "heat": "The heat reading becomes args.thermal_level.",
        "capability_stops": "A running capability (args.capability, such as shizuku) stops; a "
        "task that needs it fails with a structured, retryable error.",
    },
    ("artifact", "worker"): {
        "corrupt": "One byte of the upload changes: the content no longer matches its name.",
        "truncate": "The file is cut short before it is sent: the content no longer matches its name.",
        "interrupt": "The transfer breaks after args.fraction of the bytes and resumes later.",
        "missing_upload": "The result names a file that is never uploaded.",
    },
    ("cascade", "worker"): {
        "drop_required_output": "The result claims success without the file a dependent task "
        "will read.",
        "poison_artifact": "The file a dependent task will read is written wrong: its content "
        "does not match the name in the result.",
        "poison_output": "Wrong but well-formed output that dependent tasks will read.",
    },
    # ---- planner level: the answers given to the planning run ----
    ("format", "planner"): {
        "malformed_answer": "The planning answer is not valid JSON. The runtime rejects it and "
        "asks again.",
    },
    ("logic", "planner"): {
        "wrong_plan": "A well-formed plan that is wrong: args.mode drop_child leaves a part out; "
        "wrong_capability asks for a capability no device has.",
        "model_refusal": "The model refuses (stop_reason refusal). The run fails; no other model "
        "is called.",
    },
    ("tool_call", "planner"): {
        "unknown_tool": "The answer calls a tool that does not exist. The runtime refuses it and "
        "asks again.",
    },
    ("timing", "planner"): {
        "slow_answer": "The answer takes args.delay_ms longer.",
        "rate_limit": "The provider answers 429. The run fails; no other model is called.",
    },
    ("network", "planner"): {
        "provider_error": "The provider answers 529, or the connection fails. The run fails "
        "(retryable when args.retryable); no other model is called.",
    },
    ("worker", "planner"): {
        "run_lost": "The planning run's thread dies: its lease is no longer renewed and runs out.",
    },
    ("artifact", "planner"): {
        "missing_input": "The plan gives a part an input file that does not exist. A worker "
        "refuses a task with input files.",
    },
    ("cascade", "planner"): {
        "bad_shared_parameter": "A wrong parameter in the plan that every part reads: every part's "
        "output is wrong.",
    },
    # ---- aggregator level: child results on their way back to the parent ----
    ("format", "aggregator"): {
        "malformed_child_result": "A child's result reaches the aggregation step malformed. The "
        "runtime reads the stored result again.",
    },
    ("logic", "aggregator"): {
        "wrong_child_summary": "A child's summary reaches the aggregation step changed. The "
        "parent's output is wrong.",
    },
    ("tool_call", "aggregator"): {
        "bad_aggregation_call": "The aggregation step calls a tool with wrong arguments. The "
        "runtime refuses it and asks again.",
    },
    ("timing", "aggregator"): {
        "late_child_result": "A child's final state reaches the parent args.delay_ms late.",
    },
    ("network", "aggregator"): {
        "duplicate_child_result": "A child's result reaches the aggregation step twice.",
    },
    ("worker", "aggregator"): {
        "run_lost": "The aggregating run's thread dies: its lease runs out and the parent is tried "
        "again.",
    },
    ("artifact", "aggregator"): {
        "corrupt_child_artifact_ref": "The hash of a child's file reaches the aggregation step "
        "changed. The runtime checks it against the store.",
    },
    ("cascade", "aggregator"): {
        "bad_output_forwarded": "A child's wrong output is placed where the parent's result "
        "reads it.",
    },
}

# Faults that last a window and need `for_ms`.
WINDOWED: frozenset[str] = frozenset({"late_heartbeats", "partition", "drop_connection", "dns_failure", "latency", "hang"})


class FaultPlanError(ValueError):
    pass


@dataclass
class Fault:
    id: str
    category: str
    level: str
    what: str
    where: dict[str, Any] = field(default_factory=dict)
    when: dict[str, Any] = field(default_factory=dict)
    args: dict[str, Any] = field(default_factory=dict)
    times: int = 1
    fired: int = 0

    @property
    def at_ms(self) -> int | None:
        value = self.when.get("at_ms")
        return int(value) if value is not None else None

    @property
    def hook(self) -> str | None:
        return self.when.get("on")

    def spec(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "category": self.category,
            "level": self.level,
            "what": self.what,
            "where": self.where,
            "when": self.when,
            "args": self.args,
            "times": self.times,
        }


def parse_fault(entry: Any, index: int) -> Fault:
    where = f"fault {index + 1}"
    if not isinstance(entry, dict):
        raise FaultPlanError(f"{where} is not an object")
    category = entry.get("category")
    level = entry.get("level")
    what = entry.get("what")
    if category not in CATEGORIES:
        raise FaultPlanError(f"{where}: category '{category}' is not one of {', '.join(CATEGORIES)}")
    if level not in LEVELS:
        raise FaultPlanError(f"{where}: level '{level}' is not one of {', '.join(LEVELS)}")
    known = CATALOGUE[(category, level)]
    if what not in known:
        raise FaultPlanError(f"{where}: '{what}' is not a {category} fault at the {level} level "
                             f"(known: {', '.join(sorted(known))})")
    when = entry.get("when", {})
    if not isinstance(when, dict):
        raise FaultPlanError(f"{where}: when is not an object")
    has_at = "at_ms" in when
    hook = when.get("on")
    if has_at == (hook is not None):
        raise FaultPlanError(f"{where}: when needs exactly one of at_ms or on")
    if has_at:
        if level != "worker":
            raise FaultPlanError(f"{where}: only worker-level faults may be timed with at_ms")
        if not isinstance(when["at_ms"], int) or when["at_ms"] < 0:
            raise FaultPlanError(f"{where}: at_ms is not a time in milliseconds")
    elif hook not in HOOKS[level]:
        raise FaultPlanError(f"{where}: the hook '{hook}' is not one of the {level} level's "
                             f"({', '.join(HOOKS[level])})")
    if what in WINDOWED and not isinstance(when.get("for_ms"), int):
        raise FaultPlanError(f"{where}: '{what}' lasts a window and needs for_ms")
    place = entry.get("where", {})
    if not isinstance(place, dict):
        raise FaultPlanError(f"{where}: where is not an object")
    args = entry.get("args", {})
    if not isinstance(args, dict):
        raise FaultPlanError(f"{where}: args is not an object")
    times = entry.get("times", 1)
    if not isinstance(times, int) or times < 1:
        raise FaultPlanError(f"{where}: times is not a whole number from 1")
    fault_id = entry.get("id") or f"f{index + 1}"
    if not isinstance(fault_id, str):
        raise FaultPlanError(f"{where}: id is not a string")
    return Fault(fault_id, category, level, what, dict(place), dict(when), dict(args), times)


def parse_plan(entries: Any) -> list[Fault]:
    if entries is None:
        return []
    if not isinstance(entries, list):
        raise FaultPlanError("faults is not a list")
    faults = [parse_fault(entry, index) for index, entry in enumerate(entries)]
    seen: set[str] = set()
    for fault in faults:
        if fault.id in seen:
            raise FaultPlanError(f"two faults have the id '{fault.id}'")
        seen.add(fault.id)
    return faults


class FaultPlan:
    """The faults of one scenario run. The simulator asks it at each hook."""

    def __init__(self, faults: list[Fault]) -> None:
        # Fresh copies: a plan is used up as faults fire.
        self.faults = [Fault(f.id, f.category, f.level, f.what, dict(f.where), dict(f.when), dict(f.args), f.times) for f in faults]

    def timed(self) -> list[Fault]:
        return [fault for fault in self.faults if fault.at_ms is not None]

    def take(
        self,
        level: str,
        hook: str,
        *,
        device: str | None = None,
        task: str | None = None,
        attempt: int | None = None,
        turn: int | None = None,
        artifact: str | None = None,
        message: str | None = None,
        what: tuple[str, ...] | None = None,
    ) -> Fault | None:
        """The first fault that has fires left and matches this hook; it counts as fired."""
        for fault in self.faults:
            if fault.level != level or fault.hook != hook or fault.fired >= fault.times:
                continue
            if what is not None and fault.what not in what:
                continue
            if not _matches(fault.where.get("device"), device):
                continue
            task_filter = fault.where.get("task", fault.when.get("task"))
            if not _matches(task_filter, task):
                continue
            if not _matches(fault.when.get("attempt"), attempt):
                continue
            if not _matches(fault.when.get("turn"), turn):
                continue
            if not _matches(fault.where.get("artifact"), artifact):
                continue
            if not _matches(fault.where.get("message"), message):
                continue
            fault.fired += 1
            return fault
        return None

    def fire_timed(self, fault: Fault) -> None:
        fault.fired += 1


def _matches(wanted: Any, actual: Any) -> bool:
    if wanted is None:
        return True
    if isinstance(wanted, list):
        return actual in wanted
    return wanted == actual


def describe(category: str, level: str, what: str) -> str:
    return CATALOGUE.get((category, level), {}).get(what, "")
