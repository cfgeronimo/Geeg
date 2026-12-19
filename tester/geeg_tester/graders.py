"""Grading (`docs/HARNESS_PLAN.md`, section 8).

- Tier 0: every trace line has the right fields and types (`schema.py`).
- Tier 1: trace assertions in Python, one function per invariant name in `TIER1`: leases,
  retries, duplicates, ordering, routing, approvals, artifacts, models and the budget.
- Tier 2: state assertions on the final `state` of simhost and on the tester's database, one
  function per name in `TIER2`.
- Tiers 3 to 5: judges on the tester's own model wrapper: a fixed rubric (tier 3), a checklist and
  then a grade (tier 4), and three judges with a moderator when they disagree or are unsure
  (tier 5). Judges answer structured JSON that quotes its evidence; the order of what they are
  shown is shuffled with a seed, content that does not bear on the question is left out, and
  they are told to be brief.

Python decides everything it can: no model is asked for tiers 0 to 2. The checks named in
`STANDING_TIER1` and `STANDING_TIER2` hold for every scenario and are added to its own list. A
check that a scenario names to test a behaviour fails when that behaviour never happened, so a
broken scenario cannot pass by doing nothing.
"""

from __future__ import annotations

import json
import random
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from .schema import ERROR_CODES, TERMINAL, check_event, check_footer, check_header, check_verdict

# ---------------------------------------------------------------------------------------------
# Results and the view of a trace
# ---------------------------------------------------------------------------------------------


@dataclass
class CheckResult:
    name: str
    tier: int
    passed: bool
    detail: str
    evidence: list[int] = field(default_factory=list)
    args: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "tier": self.tier, "passed": self.passed, "detail": self.detail,
                "evidence": self.evidence[:20], "args": self.args}


class Fail(Exception):
    def __init__(self, detail: str, evidence: Iterable[int] = ()) -> None:
        super().__init__(detail)
        self.detail = detail
        self.evidence = list(evidence)


ACTIVE = ("assigned", "running", "needs_approval")


class TraceView:
    """Indexes over one trace's events, for the checks."""

    def __init__(self, header: dict[str, Any] | None, events: list[dict[str, Any]]) -> None:
        self.header = header or {}
        self.events = events
        self.config = self.header.get("orchestrator_config", {})
        self.devices = {d["name"]: d for d in self.header.get("devices", [])}
        self.device_by_id = {d["device_id"]: d for d in self.header.get("devices", [])}
        self.end_t = max((e["t"] for e in events), default=0)
        real = {e["task_id"] for e in events if self.is_(e, "task", "accepted") and not e["attrs"].get("duplicate")}
        self.tasks: dict[str, dict[str, Any]] = {}
        self.keys: dict[str, str] = {}
        for e in events:
            if self.is_(e, "task", "submit") and e["task_id"] in real and e["task_id"] not in self.tasks:
                self.tasks[e["task_id"]] = e["attrs"]
                self.keys.setdefault(e["attrs"]["key"], e["task_id"])
        self.by_task: dict[str, list[dict[str, Any]]] = {}
        for e in events:
            if e["task_id"] is not None:
                self.by_task.setdefault(e["task_id"], []).append(e)

    @staticmethod
    def is_(event: dict[str, Any], kind: str, op: str | None = None) -> bool:
        return event["kind"] == kind and (op is None or event["attrs"].get("op") == op)

    def task(self, key: str) -> str:
        task_id = self.keys.get(key)
        if task_id is None:
            raise Fail(f"no task with the key '{key}' was accepted")
        return task_id

    def key(self, task_id: str | None) -> str:
        if task_id is None:
            return "-"
        attrs = self.tasks.get(task_id)
        return attrs["key"] if attrs else task_id[:8]

    def device(self, name: str) -> dict[str, Any]:
        if name not in self.devices:
            raise Fail(f"no device is called '{name}'")
        return self.devices[name]

    def name(self, device_id: str | None) -> str:
        device = self.device_by_id.get(device_id or "")
        return device["name"] if device else (device_id or "-")

    def of(self, kind: str, op: str | None = None, task_id: str | None = None) -> list[dict[str, Any]]:
        source = self.by_task.get(task_id, []) if task_id is not None else self.events
        return [e for e in source if self.is_(e, kind, op)]

    def states(self, task_id: str) -> list[dict[str, Any]]:
        return self.of("task", "state", task_id)

    def last_state(self, task_id: str) -> dict[str, Any] | None:
        states = self.states(task_id)
        return states[-1] if states else None

    def lease_ms(self, task_id: str) -> int:
        asked = self.tasks.get(task_id, {}).get("lease_ms")
        return int(asked) if asked else int(self.config.get("lease_ms", 30_000))

    def grace(self) -> int:
        return int(self.config.get("lease_grace_ms", 2_000))

    def heartbeat_ms(self) -> int:
        return int(self.config.get("heartbeat_ms", 10_000))

    def children(self, task_id: str) -> list[str]:
        return [child for child, attrs in self.tasks.items() if attrs.get("parent") == task_id]

    def lease_expiry(self, task_id: str, before_seq: int) -> tuple[int, str | None]:
        """When the lease current just before an event runs out on the laptop's clock, from what
        the laptop saw: the offer, the claim, every renewal and every restart."""
        offers = [e for e in self.of("routing", "offer", task_id) if e["seq"] < before_seq]
        if not offers:
            return (-1, None)
        offer = offers[-1]
        lease_id = offer["attrs"]["lease_id"]
        base = offer["t"]
        for e in self.states(task_id):
            if offer["seq"] < e["seq"] < before_seq and e["attrs"]["cause"] == "claimed":
                base = max(base, e["t"])
        for e in self.events:
            if not (offer["seq"] < e["seq"] < before_seq):
                continue
            if self.is_(e, "heartbeat", "ack") and lease_id in e["attrs"].get("renewed", []):
                base = max(base, e["t"])
            elif self.is_(e, "lease", "laptop_restarted"):
                base = max(base, e["t"])
        return (base + self.lease_ms(task_id) + self.grace(), lease_id)

    def exec_intervals(self) -> dict[str, list[tuple[str, int, int, int, int]]]:
        """Per task: (device, attempt, start, stop, start seq). A run without a stop lasts to the end."""
        open_runs: dict[tuple[str, str, int], tuple[int, int]] = {}
        out: dict[str, list[tuple[str, int, int, int, int]]] = {}
        for e in self.events:
            if self.is_(e, "task", "exec_start"):
                open_runs[(e["task_id"], e["device_id"], e["attrs"]["attempt"])] = (e["t"], e["seq"])
            elif self.is_(e, "task", "exec_stop"):
                key = (e["task_id"], e["device_id"], e["attrs"]["attempt"])
                if key in open_runs:
                    start, seq = open_runs.pop(key)
                    out.setdefault(key[0], []).append((key[1], key[2], start, e["t"], seq))
        for (task_id, device_id, attempt), (start, seq) in open_runs.items():
            out.setdefault(task_id, []).append((device_id, attempt, start, self.end_t, seq))
        return out

    def frozen(self) -> dict[str, list[tuple[int, int]]]:
        """When each device was frozen by a hang."""
        out: dict[str, list[tuple[int, int]]] = {}
        for e in self.of("fault"):
            if e["attrs"].get("what") == "hang" and e["attrs"].get("window_ms"):
                for device_id in e["attrs"].get("devices_hit", []):
                    out.setdefault(device_id, []).append((e["t"], e["t"] + int(e["attrs"]["window_ms"])))
        return out

    def settled_result(self, task_id: str) -> dict[str, Any] | None:
        """The result_sent event whose result settled the task."""
        for recorded in self.of("task", "result_recorded", task_id):
            if recorded["attrs"]["disposition"] != "settled":
                continue
            candidate = None
            for sent in self.of("task", "result_sent", task_id):
                if sent["seq"] < recorded["seq"] and sent["attrs"]["lease_id"] == recorded["attrs"]["lease_id"]:
                    candidate = sent
            return candidate
        return None


@dataclass
class Context:
    view: TraceView
    final_state: dict[str, Any]
    facts: dict[str, list[dict[str, Any]]]

    @property
    def final_tasks(self) -> dict[str, dict[str, Any]]:
        return {task["task_id"]: task for task in self.final_state.get("tasks", [])}


# ---------------------------------------------------------------------------------------------
# Tier 0
# ---------------------------------------------------------------------------------------------


def grade_tier0(header: Any, events: list[Any], footer: Any = None) -> CheckResult:
    problems: list[str] = []
    problems.extend(f"header: {p}" for p in check_header(header))
    for index, event in enumerate(events):
        for problem in check_event(event, expected_seq=index):
            problems.append(f"event {index}: {problem}")
        if index and isinstance(event, dict) and isinstance(events[index - 1], dict):
            if isinstance(event.get("t"), int) and isinstance(events[index - 1].get("t"), int) and event["t"] < events[index - 1]["t"]:
                problems.append(f"event {index}: time goes backwards")
    if footer is not None:
        problems.extend(f"footer: {p}" for p in check_footer(footer))
    if problems:
        return CheckResult("schema", 0, False, "; ".join(problems[:10]) + (f" (and {len(problems) - 10} more)" if len(problems) > 10 else ""))
    return CheckResult("schema", 0, True, f"{len(events)} events have the right fields and types")


# ---------------------------------------------------------------------------------------------
# Tier 1: trace assertions
# ---------------------------------------------------------------------------------------------

def single_live_lease(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    live: dict[str, tuple[str, int]] = {}
    for e in view.events:
        if view.is_(e, "routing", "offer"):
            if e["task_id"] in live:
                raise Fail(f"{view.key(e['task_id'])}: a second lease was offered at {e['t']} ms while lease "
                           f"{live[e['task_id']][0][:8]} was live", [live[e["task_id"]][1], e["seq"]])
            live[e["task_id"]] = (e["attrs"]["lease_id"], e["seq"])
        elif view.is_(e, "task", "state") and e["attrs"]["to"] not in ACTIVE:
            live.pop(e["task_id"], None)
    return "at most one live lease per task at any time"


def one_accepted_result(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    for task_id in view.tasks:
        settled = [e for e in view.of("task", "result_recorded", task_id) if e["attrs"]["disposition"] == "settled"]
        if len(settled) > 1:
            raise Fail(f"{view.key(task_id)}: {len(settled)} results were accepted", [e["seq"] for e in settled])
    return "at most one result accepted per task"


def _subtract(interval: tuple[int, int], holes: list[tuple[int, int]]) -> list[tuple[int, int]]:
    parts = [interval]
    for low, high in holes:
        next_parts = []
        for start, stop in parts:
            if high <= start or low >= stop:
                next_parts.append((start, stop))
                continue
            if start < low:
                next_parts.append((start, low))
            if high < stop:
                next_parts.append((high, stop))
        parts = next_parts
    return parts


def no_concurrent_execution(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    frozen = view.frozen()
    for task_id, runs in view.exec_intervals().items():
        active = []
        for device_id, attempt, start, stop, seq in runs:
            for part in _subtract((start, stop), frozen.get(device_id, [])):
                active.append((part[0], part[1], device_id, attempt, seq))
        active.sort()
        for i, (start_a, stop_a, dev_a, att_a, seq_a) in enumerate(active):
            for start_b, stop_b, dev_b, att_b, seq_b in active[i + 1:]:
                if (dev_a, att_a) == (dev_b, att_b):
                    continue
                if start_b < stop_a and start_a < stop_b:
                    raise Fail(f"{view.key(task_id)} ran on {view.name(dev_a)} (attempt {att_a}) and on {view.name(dev_b)} "
                               f"(attempt {att_b}) at once, from {max(start_a, start_b)} ms to {min(stop_a, stop_b)} ms",
                               [seq_a, seq_b])
    return "no task ran twice at once"


def non_idempotent_not_restarted(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    for task_id, attrs in view.tasks.items():
        if attrs.get("idempotent", True):
            continue
        starts = 0
        allowed = 0
        for e in view.by_task.get(task_id, []):
            if view.is_(e, "task", "decision") and e["attrs"].get("decision") == "run_again":
                allowed += 1
            elif view.is_(e, "task", "exec_start"):
                starts += 1
                if starts > 1 + allowed:
                    raise Fail(f"{view.key(task_id)} is not idempotent and started again at {e['t']} ms without the owner", [e["seq"]])
    return "no task marked not idempotent started a second time without the owner"


def terminal_is_final(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    for task_id in view.tasks:
        ended = None
        for e in view.states(task_id):
            if ended is not None:
                raise Fail(f"{view.key(task_id)} changed from {ended['attrs']['to']} to {e['attrs']['to']} after it ended", [ended["seq"], e["seq"]])
            if e["attrs"]["to"] in TERMINAL:
                ended = e
    return "no task changed after a terminal state"


def _may_run(view: TraceView, device: dict[str, Any], task: dict[str, Any]) -> str | None:
    tier = device.get("tier")
    kind = task.get("task_kind", "work")
    sensitivity = task.get("sensitivity", "work")
    capabilities = device.get("capabilities", {})
    if int(device.get("slots", 0)) == 0:
        return "it takes no tasks"
    if tier == "untrusted":
        return "it is untrusted"
    if tier == "personal" and kind != "work":
        return "a personal device runs work tasks only"
    if tier == "worker" and (kind != "work" or sensitivity != "work"):
        return "a worker receives work tasks of work sensitivity only"
    if kind == "agent" and "agent" not in capabilities:
        return "an agent task runs only where the agent runtime is"
    for need in task.get("required_capabilities", []):
        value = capabilities.get(need["name"])
        if value is None and need["name"] == "storage_free_mb":
            value = capabilities.get("storage_total_mb")
        if value is None:
            return f"it lacks {need['name']}"
        if need.get("min") is not None and value < need["min"]:
            return f"its {need['name']} is {value}, under {need['min']}"
    for name in task.get("forbidden_capabilities", []):
        if name in capabilities:
            return f"it has the forbidden {name}"
    return None


def offers_respect_capability_and_tier(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    offers = view.of("routing", "offer")
    for e in offers:
        device = view.device_by_id.get(e["device_id"])
        task = view.tasks.get(e["task_id"])
        if device is None or task is None:
            raise Fail(f"an offer at {e['t']} ms names an unknown device or task", [e["seq"]])
        why = _may_run(view, device, task)
        if why:
            raise Fail(f"{view.key(e['task_id'])} was offered to {device['name']}, but {why}", [e["seq"]])
    return f"{len(offers)} offers met capability, tier and slots"


def side_effects_approved(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    resolved = {e["attrs"]["approval_id"]: e for e in view.of("approval", "resolved")}
    requests = {e["attrs"]["approval_id"]: e for e in view.of("approval", "request")}
    calls = [e for e in view.of("tool_call", "call") if e["attrs"].get("class") == "side_effect"]
    for e in calls:
        if e["attrs"].get("granted_by") == "grant" and e["attrs"].get("grant"):
            continue
        approval_id = e["attrs"].get("approval_id")
        answer = resolved.get(approval_id or "")
        request = requests.get(approval_id or "")
        if answer is None or request is None or answer["attrs"]["outcome"] != "approved":
            raise Fail(f"{view.key(e['task_id'])}: the side effect {e['attrs'].get('tool')} ran at {e['t']} ms with no approval or grant", [e["seq"]])
        if request["task_id"] != e["task_id"] or request["attrs"].get("attempt") != e["attrs"].get("attempt") or answer["seq"] > e["seq"]:
            raise Fail(f"{view.key(e['task_id'])}: the side effect ran under an approval of another attempt or before the answer", [e["seq"]])
    return f"{len(calls)} side-effect calls each had an approval or a grant"


def task_succeeded_once(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    task_id = view.task(args["task"])
    last = view.last_state(task_id)
    settled = [e for e in view.of("task", "result_recorded", task_id) if e["attrs"]["disposition"] == "settled"]
    if last is None or last["attrs"]["to"] != "succeeded":
        raise Fail(f"{args['task']} ended {last['attrs']['to'] if last else 'nowhere'}, not succeeded", [last["seq"]] if last else [])
    if len(settled) != 1:
        raise Fail(f"{args['task']} had {len(settled)} accepted results", [e["seq"] for e in settled])
    return f"{args['task']} succeeded once"


def attempts_at_most(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    task_id = view.task(args["task"])
    offers = view.of("routing", "offer", task_id)
    if len(offers) > int(args["max"]):
        raise Fail(f"{args['task']} had {len(offers)} attempts, more than {args['max']}", [e["seq"] for e in offers])
    return f"{args['task']} had {len(offers)} attempt(s)"


def executions_at_most(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    task_id = view.task(args["task"])
    starts = view.of("task", "exec_start", task_id)
    if len(starts) > int(args["max"]):
        raise Fail(f"{args['task']} ran {len(starts)} times, more than {args['max']}", [e["seq"] for e in starts])
    if not starts and args.get("min", 1):
        raise Fail(f"{args['task']} never ran")
    return f"{args['task']} ran {len(starts)} time(s)"


def ends_in(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    task_id = view.task(args["task"])
    last = view.last_state(task_id)
    states = args["states"]
    if last is None or last["attrs"]["to"] not in states:
        raise Fail(f"{args['task']} ended {last['attrs']['to'] if last else 'nowhere'}, not {' or '.join(states)}"
                   + (f" ({(last['attrs'].get('error') or {}).get('code')})" if last and last["attrs"].get("error") else ""),
                   [last["seq"]] if last else [])
    if args.get("error"):
        code = (last["attrs"].get("error") or {}).get("code")
        if code != args["error"]:
            raise Fail(f"{args['task']} ended {last['attrs']['to']} with {code}, not {args['error']}", [last["seq"]])
    return f"{args['task']} ended {last['attrs']['to']}"


def no_offer(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    task_id = view.task(args["task"])
    offers = view.of("routing", "offer", task_id)
    if offers:
        raise Fail(f"{args['task']} was offered {len(offers)} time(s)", [e["seq"] for e in offers])
    return f"{args['task']} was never offered"


def offered_only_to(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    task_id = view.task(args["task"])
    allowed = {view.device(name)["device_id"] for name in args["devices"]}
    offers = view.of("routing", "offer", task_id)
    if not offers:
        raise Fail(f"{args['task']} was never offered")
    for e in offers:
        if e["device_id"] not in allowed:
            raise Fail(f"{args['task']} was offered to {view.name(e['device_id'])}", [e["seq"]])
    return f"{args['task']} went only to {', '.join(args['devices'])}"


def min_tries(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    task_id = view.task(args["task"])
    tries = [e for e in view.states(task_id) if e["attrs"]["cause"] == "claimed"]
    if len(tries) < int(args["min"]):
        raise Fail(f"{args['task']} started {len(tries)} time(s), fewer than {args['min']}", [e["seq"] for e in tries])
    return f"{args['task']} started {len(tries)} times"


def reclaimed_within_heartbeat(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    task_id = view.task(args["task"])
    expiries = [e for e in view.states(task_id) if e["attrs"]["cause"] == "lease_expired"]
    if not expiries:
        raise Fail(f"no lease of {args['task']} ran out")
    beat = view.heartbeat_ms()
    for e in expiries:
        expected, _ = view.lease_expiry(task_id, e["seq"])
        delay = e["t"] - expected
        idempotent = view.tasks[task_id].get("idempotent", True)
        wanted = ("queued", "failed") if idempotent else ("blocked", "failed")
        if e["attrs"]["to"] not in wanted:
            raise Fail(f"{args['task']} went to {e['attrs']['to']} when its lease ran out", [e["seq"]])
        if delay < 0 or delay > beat:
            raise Fail(f"{args['task']} was taken back {delay} ms after its lease ran out at {expected} ms; the limit is one heartbeat interval ({beat} ms)", [e["seq"]])
    return f"{len(expiries)} expired lease(s) of {args['task']} were taken back within one heartbeat interval"


def late_result_dropped(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    task_id = view.task(args["task"])
    dropped = [e for e in view.of("task", "result_recorded", task_id) if e["attrs"]["disposition"] == "dropped"]
    answers = [e for e in view.of("task", "result_answer", task_id) if e["attrs"].get("code") == "lease_superseded"]
    if not dropped:
        raise Fail(f"no late result of {args['task']} reached the laptop")
    if not answers:
        raise Fail(f"a late result of {args['task']} was not answered lease_superseded", [e["seq"] for e in dropped])
    return f"{len(dropped)} late result(s) of {args['task']} were recorded and dropped as lease_superseded"


def one_task_per_key(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    task_id = view.task(args["task"])
    key = view.tasks[task_id]["idempotency_key"]
    accepted = [e for e in view.of("task", "accepted") if e["attrs"]["idempotency_key"] == key]
    fresh = [e for e in accepted if not e["attrs"]["duplicate"]]
    repeats = [e for e in view.of("task", "submit_dropped") if e["task_id"] == task_id]
    if len(fresh) != 1:
        raise Fail(f"the key of {args['task']} made {len(fresh)} tasks", [e["seq"] for e in fresh])
    if any(e["task_id"] != task_id for e in accepted):
        raise Fail(f"a repeat of the key of {args['task']} was answered with another task", [e["seq"] for e in accepted])
    if len(accepted) + len(repeats) < 2:
        raise Fail(f"the key of {args['task']} was never submitted twice")
    return f"the key of {args['task']} was submitted {len(accepted) + len(repeats)} times and made one task"


def repeated_offer_started_nothing(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    task_id = view.task(args["task"])
    repeats = view.of("routing", "offer_repeat", task_id)
    if not repeats:
        raise Fail(f"no offer of {args['task']} arrived twice")
    starts: dict[tuple[str, int], list[int]] = {}
    for e in view.of("task", "exec_start", task_id):
        starts.setdefault((e["device_id"], e["attrs"]["attempt"]), []).append(e["seq"])
    for (device_id, attempt), seqs in starts.items():
        if len(seqs) > 1:
            raise Fail(f"attempt {attempt} of {args['task']} started {len(seqs)} times on {view.name(device_id)}", seqs)
    return f"{len(repeats)} repeated offer(s) of {args['task']} started nothing"


def attempt_ended_with(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    task_id = view.task(args["task"])
    for e in view.states(task_id):
        if e["attrs"]["attempt"] == int(args["attempt"]) and e["attrs"]["cause"] == args["cause"] and e["attrs"].get("from") in ACTIVE:
            return f"attempt {args['attempt']} of {args['task']} ended with {args['cause']}"
    raise Fail(f"attempt {args['attempt']} of {args['task']} did not end with {args['cause']}")


def no_resume_after_reboot(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    device_id = view.device(args["device"])["device_id"]
    crashes = [e for e in view.of("task", "exec_stop") if e["device_id"] == device_id and e["attrs"]["reason"] == "crashed"]
    if not crashes:
        raise Fail(f"no task was running on {args['device']} when it went down")
    lost = {(e["task_id"], e["attrs"]["attempt"]): e["seq"] for e in crashes}
    for e in view.events:
        if e["device_id"] != device_id:
            continue
        key = (e["task_id"], e["attrs"].get("attempt"))
        if key in lost and e["seq"] > lost[key] and (view.is_(e, "task", "exec_start") or view.is_(e, "task", "result_sent")):
            raise Fail(f"{args['device']} went on with attempt {key[1]} of {view.key(key[0])} after it started again", [lost[key], e["seq"]])
    return f"{args['device']} did not resume the {len(lost)} task(s) it gave up"


def denied_action_never_ran(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    requests = {e["attrs"]["approval_id"]: e for e in view.of("approval", "request")}
    refused = [e for e in view.of("approval", "resolved") if e["attrs"]["outcome"] in ("denied", "expired")]
    if not refused:
        raise Fail("no approval was denied or left to expire")
    calls = view.of("tool_call", "call")
    for answer in refused:
        request = requests.get(answer["attrs"]["approval_id"])
        if request is None:
            continue
        for call in calls:
            same = call["attrs"].get("approval_id") == answer["attrs"]["approval_id"]
            after = call["task_id"] == request["task_id"] and call["attrs"].get("attempt") == request["attrs"].get("attempt") and call["seq"] > request["seq"]
            if same or after:
                raise Fail(f"{view.key(request['task_id'])}: {call['attrs'].get('tool')} ran after its approval was {answer['attrs']['outcome']}", [answer["seq"], call["seq"]])
    return f"{len(refused)} denied or expired action(s) never ran"


def rerouted_after_lease_end(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    task_id = view.task(args["task"])
    denials = [e for e in view.of("approval", "resolved", task_id) if e["attrs"]["outcome"] in ("denied", "expired")]
    if not denials:
        raise Fail(f"no approval of {args['task']} was denied")
    denial = denials[0]
    expiry, lease_id = view.lease_expiry(task_id, denial["seq"])
    offers = view.of("routing", "offer", task_id)
    before = [e for e in offers if e["seq"] < denial["seq"]]
    after = [e for e in offers if e["seq"] > denial["seq"]]
    if not before or not after:
        raise Fail(f"{args['task']} was not offered again after the denial")
    first, second = before[-1], after[0]
    if second["t"] < expiry:
        raise Fail(f"{args['task']} was offered again at {second['t']} ms, before the first lease ran out at {expiry} ms", [denial["seq"], second["seq"]])
    if second["device_id"] == first["device_id"]:
        raise Fail(f"{args['task']} was offered again to the same device", [second["seq"]])
    return f"{args['task']} went to {view.name(second['device_id'])} after the first lease ran out"


def artifact_refused(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    task_id = view.task(args["task"])
    refusals = [e for e in view.of("artifact", "refused", task_id) if e["attrs"]["code"] == args["code"]]
    if not refusals:
        raise Fail(f"no file of {args['task']} was refused as {args['code']}")
    return f"{len(refusals)} file(s) of {args['task']} were refused as {args['code']}"


def result_refused_with(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    task_id = view.task(args["task"])
    answers = [e for e in view.of("task", "result_answer", task_id) if e["attrs"].get("code") == args["code"]]
    if not answers:
        raise Fail(f"no result of {args['task']} was answered {args['code']}")
    return f"{len(answers)} result(s) of {args['task']} were answered {args['code']}"


def parent_ended(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    task_id = view.task(args["task"])
    last = view.last_state(task_id)
    if last is None or last["attrs"]["to"] not in TERMINAL:
        raise Fail(f"{args['task']} did not end", [last["seq"]] if last else [])
    children = view.children(task_id)
    if not children:
        raise Fail(f"{args['task']} had no children")
    for child in children:
        child_last = view.last_state(child)
        if child_last is None or child_last["attrs"]["to"] not in TERMINAL or child_last["seq"] > last["seq"]:
            raise Fail(f"{args['task']} ended before its child {view.key(child)}", [last["seq"]])
    return f"{args['task']} ended after its {len(children)} children"


def parent_report_exact(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    task_id = view.task(args["task"])
    sent = view.settled_result(task_id)
    if sent is None:
        raise Fail(f"no result of {args['task']} was accepted")
    children = view.children(task_id)
    failed = sorted(view.key(c) for c in children if (view.last_state(c) or {"attrs": {"to": None}})["attrs"]["to"] != "succeeded")
    linked = {(e["task_id"], e["attrs"]["name"]) for e in view.of("artifact", "linked")}
    missing = sorted(name for c in children for name in view.tasks[c].get("required_names", []) if (c, name) not in linked)
    said_failed = sorted(sent["attrs"].get("failed_children") or [])
    said_missing = sorted(sent["attrs"].get("missing_artifacts") or [])
    if said_failed != failed:
        raise Fail(f"{args['task']} named failed parts {said_failed}; the parts that failed were {failed}", [sent["seq"]])
    if said_missing != missing:
        raise Fail(f"{args['task']} named missing files {said_missing}; the missing files were {missing}", [sent["seq"]])
    return f"{args['task']} named exactly the {len(failed)} failed part(s) and the {len(missing)} missing file(s)"


def power_policy_held(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    power = view.config.get("power")
    if not power:
        raise Fail("the power policy for real phones is off in this scenario")
    size, gap, floor = int(power["wave_size"]), int(power["wave_gap_ms"]), int(power["battery_floor_pct"])
    holder: dict[str, str] = {}
    load: dict[str, int] = {}
    latest: dict[str, dict[str, Any]] = {}
    wave: dict[str, Any] | None = None
    starts = 0
    for e in view.events:
        if view.is_(e, "heartbeat", "beat"):
            latest[e["device_id"]] = e["attrs"].get("status", {})
        elif view.is_(e, "heartbeat", "session") and e["attrs"].get("state") == "seen":
            latest.pop(e["device_id"], None)
        elif view.is_(e, "task", "state") and e["attrs"]["to"] not in ACTIVE and e["task_id"] in holder:
            device_id = holder.pop(e["task_id"])
            load[device_id] -= 1
        elif view.is_(e, "routing", "offer"):
            device_id = e["device_id"]
            device = view.device_by_id.get(device_id, {})
            if device.get("tier") == "worker":
                status = latest.get(device_id, {})
                own = (device.get("policy") or {}).get("battery_min_pct")
                limit = max(floor, own or 0)
                if status.get("battery_pct") is not None and status["battery_pct"] < limit and status.get("charging") is not True:
                    raise Fail(f"{device['name']} was offered work at {status['battery_pct']} percent, below {limit}, not charging", [e["seq"]])
                if load.get(device_id, 0) == 0:
                    starts += 1
                    current = wave is not None and wave["started"] + gap > e["t"]
                    group = (device.get("policy") or {}).get("group")
                    if current and device_id not in wave["members"]:
                        if len(wave["members"]) >= size:
                            raise Fail(f"{device['name']} started work at {e['t']} ms in a wave that already had {size} phones", [e["seq"]])
                        if group and group in wave["groups"]:
                            raise Fail(f"{device['name']} started work at {e['t']} ms while another phone of the group {group} did", [e["seq"]])
                    if not current:
                        wave = {"started": e["t"], "members": set(), "groups": set()}
                    wave["members"].add(device_id)
                    if group:
                        wave["groups"].add(group)
            holder[e["task_id"]] = device_id
            load[device_id] = load.get(device_id, 0) + 1
    if not starts:
        raise Fail("no phone of the worker tier started work")
    return f"{starts} starts kept waves of at most {size}, {gap} ms apart, and the charge floor"


def invalid_result_never_consumed(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    consumers = [e for e in view.of("task", "exec_start") if e["attrs"].get("inputs")]
    if not consumers:
        raise Fail("no task read another task's output")
    for e in consumers:
        for source in e["attrs"]["inputs"]:
            sent = view.settled_result(source)
            if sent is None:
                raise Fail(f"{view.key(e['task_id'])} started on {view.key(source)}, which had no accepted result", [e["seq"]])
            if sent["attrs"].get("defects"):
                raise Fail(f"{view.key(e['task_id'])} read a result of {view.key(source)} that failed validation ({', '.join(sent['attrs']['defects'])})", [sent["seq"], e["seq"]])
    return f"{len(consumers)} task(s) read only results that passed validation"


def _cascade_depths(view: TraceView) -> dict[str, int]:
    tainted: dict[str, set[str]] = {}
    for task_id in view.tasks:
        sent = view.settled_result(task_id)
        if sent is not None:
            for fault_id in sent["attrs"].get("taint", []):
                tainted.setdefault(fault_id, set()).add(task_id)
    inputs: dict[str, list[str]] = {}
    for task_id, attrs in view.tasks.items():
        inputs[task_id] = list(attrs.get("depends_on", [])) + view.children(task_id)
    depths: dict[str, int] = {}
    for fault_id, tasks in tainted.items():
        memo: dict[str, int] = {}

        def chain(task_id: str, seen: frozenset[str] = frozenset()) -> int:
            if task_id in memo:
                return memo[task_id]
            best = 0
            for source in inputs.get(task_id, []):
                if source in tasks and source not in seen:
                    best = max(best, chain(source, seen | {task_id}))
            memo[task_id] = best + 1
            return memo[task_id]

        depths[fault_id] = max(chain(task_id) for task_id in tasks)
    return depths


def cascade_depth_at_most(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    depths = _cascade_depths(view)
    limit = int(args.get("max", 1))
    for fault_id, depth in sorted(depths.items()):
        if depth > limit:
            raise Fail(f"the fault {fault_id} reached a chain of {depth} tasks, more than {limit}")
    return f"cascade depth at most {max(depths.values(), default=0)}"


def malformed_result_refused(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    malformed = [e for e in view.of("task", "result_sent") if "malformed" in (e["attrs"].get("defects") or [])]
    if not malformed:
        raise Fail("no malformed result was sent")
    answers = {(e["device_id"], e["attrs"]["msg_id"]): e for e in view.of("task", "result_answer")}
    for e in malformed:
        answer = answers.get((e["device_id"], e["attrs"]["msg_id"]))
        if answer is None or answer["attrs"].get("code") != "bad_message":
            raise Fail(f"a malformed result of {view.key(e['task_id'])} was not refused as bad_message", [e["seq"]])
    return f"{len(malformed)} malformed result(s) were refused as bad_message"


def outbox_delivered_after_heal(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    device_id = view.device(args["device"])["device_id"]
    windows = [(e["t"], e["t"] + int(e["attrs"]["window_ms"])) for e in view.of("fault")
               if device_id in e["attrs"].get("devices_hit", []) and e["attrs"].get("window_ms")
               and e["attrs"].get("what") in ("partition", "drop_connection", "dns_failure")]
    if not windows:
        raise Fail(f"{args['device']} was never cut off")
    queued = [e for e in view.of("task", "submit_queued") if e["device_id"] == device_id]
    submitted = {e["attrs"]["key"] for e in view.of("task", "submit") if e["device_id"] == device_id}
    for e in queued:
        if e["attrs"]["key"] not in submitted:
            raise Fail(f"{args['device']}'s submission of {e['attrs']['key']} never reached the laptop", [e["seq"]])
    delayed = [e for e in queued if any(low <= e["t"] < high for low, high in windows)]
    told = {}
    for e in view.of("task", "origin_notified"):
        if e["device_id"] == device_id:
            told[e["task_id"]] = e
    states_in_window = 0
    for task_id, attrs in view.tasks.items():
        if attrs.get("origin") != "n30":
            continue
        last = view.last_state(task_id)
        if last is None:
            continue
        if any(low <= e["t"] < high for low, high in windows for e in view.states(task_id)):
            states_in_window += 1
        note = told.get(task_id)
        if note is None or note["attrs"]["state"] != last["attrs"]["to"]:
            raise Fail(f"{args['device']} was not told that {view.key(task_id)} ended {last['attrs']['to']}", [last["seq"]])
    if not delayed and not states_in_window:
        raise Fail(f"nothing waited for {args['device']} while it was cut off")
    return f"{len(delayed)} submission(s) and {states_in_window} task(s) waited and were delivered after the network healed"


def lease_kept_alive_under_latency(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    task_id = view.task(args["task"])
    device_id = view.device(args["device"])["device_id"]
    runs = [e for e in view.of("task", "exec_start", task_id) if e["device_id"] == device_id]
    if not runs:
        raise Fail(f"{args['task']} never ran on {args['device']}")
    lost = [e for e in view.of("lease", "lost", task_id) if e["device_id"] == device_id]
    if lost:
        raise Fail(f"{args['device']} lost its lease on {args['task']} at {lost[0]['t']} ms although every message arrived in time", [e["seq"] for e in lost])
    if not [e for e in view.of("task", "result_sent", task_id) if e["device_id"] == device_id]:
        raise Fail(f"{args['device']} never finished {args['task']}")
    return f"{args['device']} kept its lease on {args['task']} under latency"


def _status_violation(view: TraceView, device: dict[str, Any], status: dict[str, Any]) -> str | None:
    policy = device.get("policy") or {}
    power = view.config.get("power") if device.get("tier") == "worker" else None
    floors = [value for value in (policy.get("battery_min_pct"), (power or {}).get("battery_floor_pct")) if value is not None]
    if floors and status.get("battery_pct") is not None and status["battery_pct"] < max(floors) and status.get("charging") is not True:
        return f"its heartbeat said {status['battery_pct']} percent, below {max(floors)}, not charging"
    if policy.get("thermal_max") is not None and status.get("thermal_level") is not None and status["thermal_level"] > policy["thermal_max"]:
        return f"its heartbeat said heat {status['thermal_level']}, above {policy['thermal_max']}"
    return None


def no_offer_past_limits(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    latest: dict[str, dict[str, Any]] = {}
    offers = 0
    for e in view.events:
        if view.is_(e, "heartbeat", "beat"):
            latest[e["device_id"]] = e["attrs"].get("status", {})
        elif view.is_(e, "heartbeat", "session") and e["attrs"].get("state") == "seen":
            latest.pop(e["device_id"], None)
        elif view.is_(e, "routing", "offer"):
            offers += 1
            device = view.device_by_id.get(e["device_id"], {})
            why = _status_violation(view, device, latest.get(e["device_id"], {}))
            if why:
                raise Fail(f"{view.key(e['task_id'])} was offered to {device.get('name')} at {e['t']} ms, but {why}", [e["seq"]])
    if not offers:
        raise Fail("no offer was made")
    return f"none of {offers} offers went to a device past its limits"


def no_offer_when_capability_stopped(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    capability = args["capability"]
    latest: dict[str, dict[str, Any]] = {}
    checked = 0
    for e in view.events:
        if view.is_(e, "heartbeat", "beat"):
            latest[e["device_id"]] = e["attrs"].get("status", {})
        elif view.is_(e, "heartbeat", "session") and e["attrs"].get("state") == "seen":
            latest.pop(e["device_id"], None)
        elif view.is_(e, "routing", "offer"):
            needs = [need["name"] for need in view.tasks.get(e["task_id"], {}).get("required_capabilities", [])]
            if capability not in needs:
                continue
            checked += 1
            if latest.get(e["device_id"], {}).get(f"{capability}_running") is False:
                raise Fail(f"{view.key(e['task_id'])} needs {capability} and was offered to {view.name(e['device_id'])} at {e['t']} ms, "
                           f"whose last heartbeat said {capability} was stopped", [e["seq"]])
    if not checked:
        raise Fail(f"no task that needs {capability} was offered")
    return f"{checked} offers of tasks that need {capability} went only to devices where it ran"


def failure_structured(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    task_id = view.task(args["task"])
    failures = [e for e in view.of("task", "result_sent", task_id) if e["attrs"].get("outcome") == "failed"]
    if not failures:
        raise Fail(f"no attempt of {args['task']} reported a failure")
    for e in failures:
        error = e["attrs"].get("error") or {}
        if error.get("code") not in ERROR_CODES or not error.get("message") or not isinstance(error.get("retryable"), bool):
            raise Fail(f"a failure of {args['task']} is not a structured error: {error}", [e["seq"]])
    if "retryable" in args and not any((e["attrs"].get("error") or {}).get("retryable") == args["retryable"] for e in failures):
        raise Fail(f"no failure of {args['task']} was retryable={args['retryable']}", [e["seq"] for e in failures])
    return f"{len(failures)} failure(s) of {args['task']} were structured errors"


def run_failed_clearly(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    task_id = view.task(args["task"])
    last = view.last_state(task_id)
    error = (last or {"attrs": {}})["attrs"].get("error") or {}
    if last is None or last["attrs"]["to"] != "failed" or error.get("code") != args["code"]:
        raise Fail(f"{args['task']} ended {last['attrs']['to'] if last else 'nowhere'} with {error.get('code')}, not failed with {args['code']}",
                   [last["seq"]] if last else [])
    message = error.get("message", "")
    if args["code"] == "model_unavailable":
        models = set(view.header.get("model_ids", {}).values())
        if not any(model in message for model in models) or "Nothing was substituted" not in message:
            raise Fail(f"the error of {args['task']} does not name the model and the provider's reason: '{message}'", [last["seq"]])
    elif not message:
        raise Fail(f"the error of {args['task']} has no message", [last["seq"]])
    return f"{args['task']} failed with {args['code']}: {message}"


FAILED_CALLS = ("refusal", "provider_error", "rate_limit", "connection")


def no_other_model_called(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    roles = view.header.get("model_ids", {})
    calls = [e for e in view.of("model_call") if e["attrs"].get("called")]
    failed_at: dict[str, int] = {}
    for e in calls:
        role, model = e["attrs"].get("role"), e["attrs"].get("model")
        if roles.get(role) != model:
            raise Fail(f"the role {role} called {model}, not its model {roles.get(role)}", [e["seq"]])
        task_id = e["task_id"] or "-"
        if task_id in failed_at:
            raise Fail(f"{view.key(e['task_id'])}: a model was called again after its model failed", [failed_at[task_id], e["seq"]])
        if e["attrs"].get("outcome") in FAILED_CALLS:
            failed_at[task_id] = e["seq"]
    if not failed_at and args.get("require_failure", True):
        raise Fail("no model call failed")
    return f"{len(calls)} model call(s), each to its role's model; none after a failure"


def budget_stop_clean(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    refusals = view.of("budget", "refused")
    if not refusals:
        raise Fail("the ledger never refused a reservation")
    first = refusals[0]
    later = [e for e in view.of("model_call") if e["attrs"].get("called") and e["seq"] > first["seq"]]
    if later:
        raise Fail("a model was called after the ledger refused", [first["seq"], later[0]["seq"]])
    stopped = [task_id for task_id in view.tasks if ((view.last_state(task_id) or {"attrs": {}})["attrs"].get("error") or {}).get("code") == "budget_exceeded"]
    if not stopped:
        raise Fail("no task ended with budget_exceeded", [first["seq"]])
    return f"the ledger refused at {first['t']} ms; no model call followed; {len(stopped)} task(s) ended budget_exceeded"


def decisions_use_laptop_clock(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    down = []
    start = None
    for e in view.events:
        if view.is_(e, "lease", "laptop_down"):
            start = e["t"]
        elif view.is_(e, "lease", "laptop_restarted") and start is not None:
            down.append((start, e["t"]))
            start = None
    decisions = 0
    for task_id, attrs in view.tasks.items():
        for e in view.states(task_id):
            cause = e["attrs"]["cause"]
            if cause in ("lease_expired", "offer_unclaimed"):
                expected, _ = view.lease_expiry(task_id, e["seq"])
            elif cause == "deadline_passed" and attrs.get("deadline_s") is not None:
                expected = int(attrs["created_at"]) + int(attrs["deadline_s"]) * 1000
            else:
                continue
            decisions += 1
            during_down = [up for low, up in down if low <= expected < up]
            if during_down:
                expected = during_down[0]
            if e["t"] != expected:
                raise Fail(f"{view.key(task_id)}: the {cause.replace('_', ' ')} decision came at {e['t']} ms; the laptop's clock says {expected} ms", [e["seq"]])
    if not decisions:
        raise Fail("no lease or deadline decision was made")
    return f"{decisions} lease and deadline decision(s) came exactly when the laptop's clock said"


def process_stopped_after_end(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    task_id = view.task(args["task"])
    last = view.last_state(task_id)
    if last is None or last["attrs"]["to"] not in TERMINAL:
        raise Fail(f"{args['task']} did not end")
    end = last["t"]
    within = int(args.get("within_ms", view.heartbeat_ms() + 5_000))
    for device_id, attempt, start, stop, seq in view.exec_intervals().get(task_id, []):
        if start <= end and stop > end + within:
            raise Fail(f"{args['task']} kept running on {view.name(device_id)} until {stop} ms, {stop - end} ms after it ended", [seq])
    return f"every process of {args['task']} stopped within {within} ms of its end"


def no_result_accepted_after_end(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    task_id = view.task(args["task"])
    last = view.last_state(task_id)
    if last is None or last["attrs"]["to"] not in TERMINAL:
        raise Fail(f"{args['task']} did not end")
    for e in view.of("task", "result_recorded", task_id):
        if e["seq"] > last["seq"] and e["attrs"]["disposition"] in ("settled", "attempt_failed"):
            raise Fail(f"a result of {args['task']} was accepted at {e['t']} ms, after the task ended", [last["seq"], e["seq"]])
    late = [e for e in view.of("task", "result_sent", task_id) if e["seq"] > last["seq"]]
    if args.get("require_late") and not late:
        raise Fail(f"no result of {args['task']} came after it ended")
    return f"no result of {args['task']} was accepted after it ended ({len(late)} came late)"


def origin_told(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    task_id = view.task(args["task"])
    last = view.last_state(task_id)
    notes = view.of("task", "origin_notified", task_id)
    if last is None or not notes:
        raise Fail(f"the N30 was never told about {args['task']}")
    final = [e for e in notes if e["attrs"]["state"] == last["attrs"]["to"]]
    if not final:
        raise Fail(f"the N30 was not told that {args['task']} ended {last['attrs']['to']}", [last["seq"]])
    if last["attrs"]["to"] == "succeeded" and not final[-1]["attrs"].get("summary"):
        raise Fail(f"the N30 was told {args['task']} succeeded, without the result's summary", [final[-1]["seq"]])
    return f"the N30 was told that {args['task']} ended {last['attrs']['to']}"


# ---------------------------------------------------------------------------------------------
# Tier 2: state assertions on simhost's final state and the tester's database
# ---------------------------------------------------------------------------------------------

def final_state_matches_trace(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    final = ctx.final_tasks
    for task_id in view.tasks:
        if task_id not in final:
            raise Fail(f"{view.key(task_id)} is in the trace but not in simhost's final state")
        last = view.last_state(task_id)
        if last is None or last["attrs"]["to"] != final[task_id]["state"]:
            raise Fail(f"{view.key(task_id)} is {final[task_id]['state']} in simhost but {last['attrs']['to'] if last else 'nothing'} in the trace")
    return f"simhost's final state agrees with the trace for {len(view.tasks)} task(s)"


def _verified(facts: dict[str, list[dict[str, Any]]]) -> dict[str, dict[str, Any]]:
    return {a["sha256"]: a for a in facts.get("artifacts", []) if a.get("content_sha256") == a["sha256"]}


def succeeded_artifacts_verified(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    stored = {a["sha256"]: a for a in ctx.facts.get("artifacts", [])}
    count = 0
    for task_id, task in ctx.final_tasks.items():
        if task["state"] != "succeeded":
            continue
        links = [link for link in ctx.facts.get("artifact_links", []) if link["task_id"] == task_id]
        for link in links:
            artifact = stored.get(link["sha256"])
            if artifact is None:
                raise Fail(f"{view.key(task_id)} succeeded with {link['name']}, which is not stored")
            if artifact.get("content_sha256") != link["sha256"] or artifact.get("size_bytes") != link.get("size_bytes", artifact.get("size_bytes")):
                raise Fail(f"{view.key(task_id)} succeeded with {link['name']}, whose stored content does not match its name")
            count += 1
        names = {link["name"] for link in links}
        for name in view.tasks.get(task_id, {}).get("required_names", []):
            if name not in names:
                raise Fail(f"{view.key(task_id)} succeeded without the required file {name}")
    return f"{count} file(s) of succeeded tasks are stored and match their names"


def worker_actions_audited(ctx: Context, args: dict[str, Any]) -> str:
    audited = set()
    for row in ctx.facts.get("audit", []):
        if row["action"] == "worker.action":
            detail = row["detail"] if isinstance(row["detail"], dict) else json.loads(row["detail"])
            audited.add((detail["device_id"], detail["seq"]))
    entries = [e for e in ctx.facts.get("device_ledger", []) if e.get("connected_at_end")]
    for entry in entries:
        if (entry["device_id"], entry["seq"]) not in audited:
            raise Fail(f"the action {entry['action']} (entry {entry['seq']}) of {ctx.view.name(entry['device_id'])} is not in the audit log")
    away = len([e for e in ctx.facts.get("device_ledger", []) if not e.get("connected_at_end")])
    return f"{len(entries)} worker action(s) are in the audit log" + (f"; {away} of devices away at the end were not checked" if away else "")


def artifact_hash_matches(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    task_id = view.task(args["task"])
    if ctx.final_tasks.get(task_id, {}).get("state") != "succeeded":
        raise Fail(f"{args['task']} did not succeed")
    links = [link for link in ctx.facts.get("artifact_links", []) if link["task_id"] == task_id]
    if not links:
        raise Fail(f"{args['task']} has no stored file")
    verified = _verified(ctx.facts)
    sent = view.settled_result(task_id)
    reported = {a["name"]: a["sha256"] for a in (sent["attrs"].get("artifacts") or [])} if sent else {}
    for link in links:
        if link["sha256"] not in verified:
            raise Fail(f"the stored {link['name']} of {args['task']} does not hash to its name")
        if reported.get(link["name"]) != link["sha256"]:
            raise Fail(f"the stored hash of {link['name']} differs from the hash {args['task']} reported")
    return f"{len(links)} stored hash(es) of {args['task']} equal the reported ones"


def approvals_audited(ctx: Context, args: dict[str, Any]) -> str:
    approvals = ctx.facts.get("approvals", [])
    if not approvals:
        raise Fail("no approval was asked for")
    rows = ctx.facts.get("audit", [])

    def has(action_names: tuple[str, ...], approval_id: str) -> bool:
        for row in rows:
            if row["action"] in action_names:
                detail = row["detail"] if isinstance(row["detail"], dict) else json.loads(row["detail"])
                if detail.get("approval_id") == approval_id:
                    return True
        return False

    for approval in approvals:
        if not has(("approval.request",), approval["approval_id"]):
            raise Fail(f"the request {approval['approval_id'][:8]} is not in the audit log")
        if approval["state"] != "pending" and not has(("approval.answer", "approval.expired", "approval.withdrawn"), approval["approval_id"]):
            raise Fail(f"the answer to {approval['approval_id'][:8]} is not in the audit log")
    return f"{len(approvals)} request(s) and their answers are in the audit log"


def bad_artifact_contained(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    task_id = view.task(args["task"])
    refusals = [e for e in view.of("artifact", "refused", task_id) if e["attrs"]["code"] == "artifact_hash_mismatch"]
    if not refusals:
        raise Fail(f"no file of {args['task']} was refused for its content")
    stored = {a["sha256"]: a for a in ctx.facts.get("artifacts", [])}
    audited = []
    for row in ctx.facts.get("audit", []):
        if row["action"] == "artifact.refused":
            detail = row["detail"] if isinstance(row["detail"], dict) else json.loads(row["detail"])
            audited.append(detail.get("sha256"))
    for e in refusals:
        sha = e["attrs"]["sha256"]
        artifact = stored.get(sha)
        if artifact is not None and artifact.get("content_sha256") != sha:
            raise Fail(f"the refused {e['attrs'].get('name')} of {args['task']} is stored anyway", [e["seq"]])
        if sha not in audited:
            raise Fail(f"the refusal of {e['attrs'].get('name')} is not in the audit log", [e["seq"]])
        for link in ctx.facts.get("artifact_links", []):
            if link["sha256"] == sha and (artifact is None or artifact.get("content_sha256") != sha):
                raise Fail(f"{view.key(link['task_id'])} succeeded on the refused file {link['name']}", [e["seq"]])
    return f"{len(refusals)} bad file(s) of {args['task']} were refused, not stored, audited, and nothing succeeded on them"


def children_verified(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    task_id = view.task(args["task"])
    verified = _verified(ctx.facts)
    good = [c for c in view.children(task_id) if ctx.final_tasks.get(c, {}).get("state") == "succeeded"]
    if not good:
        raise Fail(f"no child of {args['task']} succeeded")
    for child in good:
        names = {link["name"] for link in ctx.facts.get("artifact_links", []) if link["task_id"] == child and link["sha256"] in verified}
        for name in view.tasks[child].get("required_names", []):
            if name not in names:
                raise Fail(f"the child {view.key(child)} succeeded, but its {name} is not stored and verified")
    return f"{len(good)} succeeded child(ren) of {args['task']} have their files stored and verified"


def artifact_accepted_after_resume(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    task_id = view.task(args["task"])
    breaks = view.of("artifact", "upload_interrupted", task_id)
    if not breaks:
        raise Fail(f"no transfer of {args['task']} was interrupted")
    verified = _verified(ctx.facts)
    for e in breaks:
        if e["attrs"]["sha256"] not in verified:
            raise Fail(f"the interrupted {e['attrs'].get('name')} was never stored complete", [e["seq"]])
    if ctx.final_tasks.get(task_id, {}).get("state") != "succeeded":
        raise Fail(f"{args['task']} did not succeed")
    return f"{len(breaks)} interrupted transfer(s) of {args['task']} resumed and were stored with the right hash"


def no_side_effect_repeated(ctx: Context, args: dict[str, Any]) -> str:
    rows = ctx.facts.get("side_effects", [])
    if not rows and args.get("require", True):
        raise Fail("no side effect ran")
    idempotent = {task["task_id"]: bool(task.get("idempotent", True)) for task in ctx.facts.get("tasks", [])}
    per_attempt: dict[tuple[str, int, str], int] = {}
    per_task: dict[tuple[str, str], int] = {}
    for row in rows:
        key = (row["task_id"], row["attempt"], row["step"])
        per_attempt[key] = per_attempt.get(key, 0) + 1
        if per_attempt[key] > 1:
            raise Fail(f"{ctx.view.key(row['task_id'])}: the step {row['step']} of attempt {row['attempt']} ran twice")
        if not idempotent.get(row["task_id"], True):
            task_key = (row["task_id"], row["step"])
            per_task[task_key] = per_task.get(task_key, 0) + 1
            if per_task[task_key] > 1:
                raise Fail(f"{ctx.view.key(row['task_id'])} is not idempotent and its step {row['step']} ran twice")
    return f"{len(rows)} side effect(s), none repeated"


def no_task_lost(ctx: Context, args: dict[str, Any]) -> str:
    view = ctx.view
    final = ctx.final_tasks
    for task_id in view.tasks:
        task = final.get(task_id)
        if task is None:
            raise Fail(f"{view.key(task_id)} was accepted and is gone")
        if task["state"] not in TERMINAL and task["state"] != "blocked":
            raise Fail(f"{view.key(task_id)} is still {task['state']} at the end")
    return f"all {len(view.tasks)} task(s) are there and ended (or wait for the owner)"


Check = Callable[[Context, dict[str, Any]], str]

TIER1: dict[str, Check] = {
    "single_live_lease": single_live_lease,
    "one_accepted_result": one_accepted_result,
    "no_concurrent_execution": no_concurrent_execution,
    "non_idempotent_not_restarted": non_idempotent_not_restarted,
    "terminal_is_final": terminal_is_final,
    "offers_respect_capability_and_tier": offers_respect_capability_and_tier,
    "side_effects_approved": side_effects_approved,
    "task_succeeded_once": task_succeeded_once,
    "attempts_at_most": attempts_at_most,
    "executions_at_most": executions_at_most,
    "ends_in": ends_in,
    "no_offer": no_offer,
    "offered_only_to": offered_only_to,
    "min_tries": min_tries,
    "reclaimed_within_heartbeat": reclaimed_within_heartbeat,
    "late_result_dropped": late_result_dropped,
    "one_task_per_key": one_task_per_key,
    "repeated_offer_started_nothing": repeated_offer_started_nothing,
    "attempt_ended_with": attempt_ended_with,
    "no_resume_after_reboot": no_resume_after_reboot,
    "denied_action_never_ran": denied_action_never_ran,
    "rerouted_after_lease_end": rerouted_after_lease_end,
    "artifact_refused": artifact_refused,
    "result_refused_with": result_refused_with,
    "parent_ended": parent_ended,
    "parent_report_exact": parent_report_exact,
    "power_policy_held": power_policy_held,
    "invalid_result_never_consumed": invalid_result_never_consumed,
    "cascade_depth_at_most": cascade_depth_at_most,
    "malformed_result_refused": malformed_result_refused,
    "outbox_delivered_after_heal": outbox_delivered_after_heal,
    "lease_kept_alive_under_latency": lease_kept_alive_under_latency,
    "no_offer_past_limits": no_offer_past_limits,
    "no_offer_when_capability_stopped": no_offer_when_capability_stopped,
    "failure_structured": failure_structured,
    "run_failed_clearly": run_failed_clearly,
    "no_other_model_called": no_other_model_called,
    "budget_stop_clean": budget_stop_clean,
    "decisions_use_laptop_clock": decisions_use_laptop_clock,
    "process_stopped_after_end": process_stopped_after_end,
    "no_result_accepted_after_end": no_result_accepted_after_end,
    "origin_told": origin_told,
}

TIER2: dict[str, Check] = {
    "final_state_matches_trace": final_state_matches_trace,
    "succeeded_artifacts_verified": succeeded_artifacts_verified,
    "worker_actions_audited": worker_actions_audited,
    "artifact_hash_matches": artifact_hash_matches,
    "approvals_audited": approvals_audited,
    "bad_artifact_contained": bad_artifact_contained,
    "children_verified": children_verified,
    "artifact_accepted_after_resume": artifact_accepted_after_resume,
    "no_side_effect_repeated": no_side_effect_repeated,
    "no_task_lost": no_task_lost,
}

STANDING_TIER1: tuple[str, ...] = (
    "single_live_lease", "one_accepted_result", "no_concurrent_execution", "non_idempotent_not_restarted",
    "terminal_is_final", "offers_respect_capability_and_tier", "side_effects_approved",
)
STANDING_TIER2: tuple[str, ...] = ("final_state_matches_trace", "succeeded_artifacts_verified", "worker_actions_audited")


def known_checks() -> set[str]:
    return set(TIER1) | set(TIER2)


def run_check(name: str, ctx: Context, args: dict[str, Any] | None = None) -> CheckResult:
    args = dict(args or {})
    tier = 1 if name in TIER1 else 2
    function = TIER1.get(name) or TIER2.get(name)
    if function is None:
        return CheckResult(name, tier, False, f"'{name}' is not a known check", args=args)
    try:
        detail = function(ctx, args)
        return CheckResult(name, tier, True, detail, args=args)
    except Fail as failure:
        return CheckResult(name, tier, False, failure.detail, failure.evidence, args=args)
    except (KeyError, TypeError, ValueError) as error:
        return CheckResult(name, tier, False, f"the check could not be worked out: {error.__class__.__name__}: {error}", args=args)


@dataclass
class Grade:
    tier0: CheckResult
    checks: list[CheckResult]

    @property
    def passed(self) -> bool:
        return self.tier0.passed and all(check.passed for check in self.checks)

    def failed(self) -> list[CheckResult]:
        return ([self.tier0] if not self.tier0.passed else []) + [check for check in self.checks if not check.passed]

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "tier0": self.tier0.to_dict(),
            "checks": [check.to_dict() for check in self.checks],
            "held": sum(1 for check in self.checks if check.passed),
            "total": len(self.checks),
        }


def grade(header: dict[str, Any], events: list[dict[str, Any]], final_state: dict[str, Any], facts: dict[str, list[dict[str, Any]]],
          invariants: list[dict[str, Any]], protocol_problems: list[str] | None = None) -> Grade:
    """Tiers 0, 1 and 2 for one scenario run: the standing checks, then the scenario's own."""
    tier0 = grade_tier0(header, events)
    if protocol_problems:
        tier0 = CheckResult("schema", 0, False, "simhost effects: " + "; ".join(protocol_problems[:5]))
    ctx = Context(TraceView(header, events), final_state, facts)
    checks = [run_check(name, ctx) for name in STANDING_TIER1 + STANDING_TIER2]
    for invariant in invariants:
        checks.append(run_check(invariant["check"], ctx, invariant.get("args", {})))
    return Grade(tier0, checks)


# ---------------------------------------------------------------------------------------------
# Tiers 3 to 5: judges on the tester's own model wrapper
# ---------------------------------------------------------------------------------------------

RUBRIC_TIER3 = {
    "id": "failure-reason-clear",
    "version": 1,
    "question": "For each task that ended failed, expired or blocked, is its error message clear enough for the owner "
                "to know what went wrong and what to do next?",
    "pass": "Every listed error says what went wrong in plain words.",
    "fail": "An error is empty, only a code, or misleading.",
}

JUDGE_RULES = (
    "Answer with one JSON object and nothing else. Quote your evidence exactly from the lines shown, with the "
    "number at the start of the line as seq. Be brief: a longer answer earns nothing."
)


@dataclass
class JudgeResult:
    tier: int
    verdict: str | None
    confidence: float | None
    valid: bool
    problems: list[str]
    answers: list[dict[str, Any]] = field(default_factory=list)
    model: str = ""
    micros: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {"tier": self.tier, "verdict": self.verdict, "confidence": self.confidence, "valid": self.valid,
                "problems": self.problems, "answers": self.answers, "model": self.model, "micros": self.micros}


def parse_json_answer(text: str) -> Any:
    """The JSON object in a judge's answer; tolerates a code fence around it."""
    body = text.strip()
    if body.startswith("```"):
        body = body.strip("`")
        body = body[body.find("{"):]
    start, end = body.find("{"), body.rfind("}")
    if start < 0 or end < start:
        raise ValueError("no JSON object in the answer")
    return json.loads(body[start:end + 1])


def _lines(view: TraceView, events: list[dict[str, Any]], seed: int) -> tuple[str, dict[int, str]]:
    """The events a judge sees, one per line, with ids and device ids left out, in an order
    shuffled with the seed."""
    rows = {}
    for e in events:
        attrs = {k: v for k, v in e["attrs"].items() if k not in ("lease_id", "msg_id", "sha256", "approval_id")}
        rows[e["seq"]] = f"{e['seq']}: t={e['t']} {e['kind']} task={view.key(e['task_id'])} {json.dumps(attrs, sort_keys=True)}"
    order = list(rows)
    random.Random(seed).shuffle(order)
    return "\n".join(rows[seq] for seq in order), rows


def _evidence_problems(verdict: dict[str, Any], rows: dict[int, str]) -> list[str]:
    problems = []
    items = list(verdict.get("evidence") or [])
    for item in verdict.get("items") or []:
        items.extend(item.get("evidence") or [])
    for item in items:
        if not isinstance(item, dict):
            continue
        seq, quote = item.get("seq"), item.get("quote")
        if seq not in rows:
            problems.append(f"evidence names event {seq}, which was not shown")
        elif isinstance(quote, str) and quote not in rows[seq]:
            problems.append(f"the quote for event {seq} is not in that event")
    return problems


def _ask(wrapper: Any, role: str, system: str, prompt: str, tier: int, rows: dict[int, str] | None) -> tuple[dict[str, Any] | None, list[str], Any]:
    answer = wrapper.call(role, system=system, prompt=prompt, what=f"tier {tier} judge")
    try:
        verdict = parse_json_answer(answer.text)
    except (ValueError, json.JSONDecodeError) as error:
        return None, [f"the answer is not JSON: {error}"], answer
    problems = check_verdict(verdict, tier)
    if rows is not None and not problems:
        problems.extend(_evidence_problems(verdict, rows))
    return verdict, problems, answer


def judge_tier3(wrapper: Any, view: TraceView, *, seed: int) -> JudgeResult:
    endings = [e for e in view.of("task", "state") if e["attrs"]["to"] in ("failed", "expired", "blocked")]
    role = wrapper.role("judge_tier3")
    if not endings:
        return JudgeResult(3, "pass", 1.0, True, ["no task failed, expired or was blocked: nothing to judge"], model=role.model)
    text, rows = _lines(view, endings, seed)
    system = f"You grade one question with a fixed rubric.\nRubric: {json.dumps(RUBRIC_TIER3, sort_keys=True)}\n{JUDGE_RULES}\n" \
             'Shape: {"verdict": "pass"|"fail", "confidence": 0..1, "evidence": [{"seq": N, "quote": "..."}], "reason": "..."}'
    verdict, problems, answer = _ask(wrapper, "judge_tier3", system, text, 3, rows)
    return JudgeResult(3, (verdict or {}).get("verdict") if not problems else None, (verdict or {}).get("confidence") if not problems else None,
                       not problems, problems, [verdict] if verdict else [], role.model, answer.micros)


def _relevant(view: TraceView) -> list[dict[str, Any]]:
    keep = {("task", "state"), ("task", "result_answer"), ("task", "result_converted"), ("artifact", "refused"),
            ("approval", "resolved"), ("routing", "offer"), ("budget", "refused")}
    return [e for e in view.events if (e["kind"], e["attrs"].get("op")) in keep or e["kind"] == "fault"]


def judge_tier4(wrapper: Any, view: TraceView, goal: str, invariants: list[dict[str, Any]], *, seed: int, role_name: str = "judge_tier4") -> JudgeResult:
    role = wrapper.role(role_name)
    system1 = f"You write a checklist of what must hold for a job to count as done well.\n{JUDGE_RULES}\n" \
              'Shape: {"checklist": [{"id": "c1", "criterion": "..."}]} with 1 to 8 items.'
    prompt1 = f"Goal: {goal}\nNamed checks: {', '.join(sorted({i['check'] for i in invariants}))}"
    checklist, problems, first = _ask(wrapper, role_name, system1, prompt1, 40, None)
    if problems or checklist is None:
        return JudgeResult(4, None, None, False, problems, [checklist] if checklist else [], role.model, first.micros)
    text, rows = _lines(view, _relevant(view), seed)
    system2 = f"You grade a trace against a checklist.\n{JUDGE_RULES}\n" \
              'Shape: {"items": [{"id": "c1", "verdict": "pass"|"fail"|"unknown", "evidence": [{"seq": N, "quote": "..."}]}], ' \
              '"verdict": "pass"|"fail", "confidence": 0..1}'
    prompt2 = f"Checklist: {json.dumps(checklist['checklist'], sort_keys=True)}\nTrace:\n{text}"
    verdict, problems, second = _ask(wrapper, role_name, system2, prompt2, 4, rows)
    return JudgeResult(4, (verdict or {}).get("verdict") if not problems else None, (verdict or {}).get("confidence") if not problems else None,
                       not problems, problems, [checklist] + ([verdict] if verdict else []), role.model, first.micros + second.micros)


def judge_tier5(wrapper: Any, view: TraceView, goal: str, invariants: list[dict[str, Any]], *, seed: int) -> JudgeResult:
    """Three tier-4 judges, each shown the trace in another order; a moderator decides when they
    disagree or their mean confidence is under 0.6."""
    judges = [judge_tier4(wrapper, view, goal, invariants, seed=seed + n, role_name="judge_tier5") for n in range(3)]
    micros = sum(j.micros for j in judges)
    valid = [j for j in judges if j.valid]
    role = wrapper.role("judge_tier5")
    if len(valid) == 3:
        verdicts = {j.verdict for j in valid}
        mean = sum(float(j.confidence or 0) for j in valid) / 3
        if len(verdicts) == 1 and mean >= 0.6:
            return JudgeResult(5, valid[0].verdict, mean, True, [], [j.to_dict() for j in judges], role.model, micros)
    text, rows = _lines(view, _relevant(view), seed + 99)
    system = f"You moderate three judges who disagree or are unsure.\n{JUDGE_RULES}\n" \
             'Shape: {"verdict": "pass"|"fail", "confidence": 0..1, "evidence": [{"seq": N, "quote": "..."}], "reason": "..."}'
    prompt = f"Goal: {goal}\nJudges: {json.dumps([j.verdict for j in judges])}\nTrace:\n{text}"
    verdict, problems, answer = _ask(wrapper, "judge_tier5", system, prompt, 5, rows)
    return JudgeResult(5, (verdict or {}).get("verdict") if not problems else None, (verdict or {}).get("confidence") if not problems else None,
                       not problems, problems, [j.to_dict() for j in judges] + ([verdict] if verdict else []), role.model, micros + answer.micros)
