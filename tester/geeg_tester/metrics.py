"""The metrics of `docs/HARNESS_PLAN.md`, section 9, that a deterministic run can work out.

Each is computed from a scenario run's trace (and its grade), then pooled over runs. Definitions
where the plan leaves room:

- A fault's tasks are the tasks it hit when it fired (`tasks_hit` in its trace event). Its
  effects are those tasks, every task whose accepted result carries the fault in its taint (it
  read output the fault made wrong), and every task that ended `dependency_failed` or
  `parent_ended` after the fault because of one of those. A fault is contained when its effects
  are only the tasks it hit.
- Cascade depth counts the longest chain of tasks that read output the fault made wrong, the
  first task included. A dependent that never ran because what it needed failed is not counted
  in the depth (it failed safely); it is counted in the blast radius.
- A fault is detected by the first later event about its tasks or devices that shows the system
  noticed: a state change caused by a lease, a failed attempt, a decline, an unclaimed offer, a
  denied or expired approval or a deadline; a refused result or file; a converted result; a device
  going offline; a refused claim; a refused reservation; a rejected plan or tool call; a repeat
  recognised as a repeat (a duplicate key, a repeated message, a repeated offer); a phone giving
  up a lease; a heartbeat whose status changed; an aggregation step that read a result again.
- Latency runs from a task's acceptance to its final state, in virtual time. It measures the
  protocol and the policy, not real phones.

Not worked out in a deterministic run: score dispersion and judge-human agreement (they need
judged tiers and the owner's labels).
"""

from __future__ import annotations

import math
from typing import Any, Iterable

from .graders import Context, TraceView, _cascade_depths, _may_run, _status_violation
from .scenarios import Scenario, expand_tasks
from .schema import TERMINAL

DETECTING_CAUSES = frozenset({
    "lease_expired", "attempt_failed", "declined", "offer_unclaimed", "approval_denied", "approval_expired",
    "deadline_passed", "no_capable_device",
})

NOT_COMPUTED = {
    "score_dispersion": "needs three judged gradings of the same trace (a graded run)",
    "judge_human_agreement": "needs the owner's labels on the golden set",
}


def specs_by_key(scenario: Scenario) -> dict[str, dict[str, Any]]:
    specs: dict[str, dict[str, Any]] = {}
    for task in scenario.tasks:
        specs[task["key"]] = task
        if task.get("fan_out"):
            for child in expand_tasks(task["fan_out"]["children"]):
                specs[child["key"]] = child
    return specs


def _percentile(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    low, high = math.floor(position), math.ceil(position)
    if low == high:
        return float(ordered[low])
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def _detections(view: TraceView) -> list[tuple[int, int, set[str], set[str]]]:
    """(t, seq, tasks, devices) of every event that shows the system noticed something."""
    out = []
    for e in view.events:
        kind, op = e["kind"], e["attrs"].get("op")
        tasks = {e["task_id"]} if e["task_id"] else set()
        devices = {e["device_id"]} if e["device_id"] else set()
        if kind == "task" and op == "state" and e["attrs"]["cause"] in DETECTING_CAUSES:
            out.append((e["t"], e["seq"], tasks, devices))
        elif kind == "task" and op == "result_answer" and e["attrs"].get("answer") == "error":
            out.append((e["t"], e["seq"], tasks, devices))
        elif (kind, op) in (("artifact", "refused"), ("task", "result_converted"), ("lease", "claim_refused"), ("budget", "refused")):
            out.append((e["t"], e["seq"], tasks, devices))
        elif kind == "heartbeat" and op == "device_changed" and e["attrs"].get("online") is False:
            out.append((e["t"], e["seq"], tasks, devices))
        elif kind == "task" and op == "plan" and e["attrs"].get("outcome") in ("rejected", "model_failed", "budget_refused"):
            out.append((e["t"], e["seq"], tasks, devices))
        elif kind == "tool_call" and op == "refused":
            out.append((e["t"], e["seq"], tasks, devices))
        elif (kind, op) in (("task", "submit_dropped"), ("routing", "offer_repeat"), ("lease", "lost"), ("lease", "abandoned"),
                            ("heartbeat", "status"), ("artifact", "upload_interrupted")):
            out.append((e["t"], e["seq"], tasks, devices))
        elif kind == "task" and op == "accepted" and e["attrs"].get("duplicate"):
            out.append((e["t"], e["seq"], tasks, devices))
        elif kind == "task" and op == "result_answer" and e["attrs"].get("repeat"):
            out.append((e["t"], e["seq"], tasks, devices))
        elif kind == "task" and op == "aggregate" and e["attrs"].get("reread"):
            out.append((e["t"], e["seq"], tasks, devices))
    return out


def fault_effects(view: TraceView) -> list[dict[str, Any]]:
    """Per injected fault: what it hit, what it reached, whether it stayed inside, its cascade
    depth and when it was noticed."""
    depths = _cascade_depths(view)
    tainted: dict[str, set[str]] = {}
    for task_id in view.tasks:
        sent = view.settled_result(task_id)
        if sent is not None:
            for fault_id in sent["attrs"].get("taint", []):
                tainted.setdefault(fault_id, set()).add(task_id)
    detections = _detections(view)
    dependents: dict[str, list[str]] = {}
    for task_id, attrs in view.tasks.items():
        for source in attrs.get("depends_on", []):
            dependents.setdefault(source, []).append(task_id)
        if attrs.get("parent"):
            dependents.setdefault(attrs["parent"], []).append(task_id)
    out = []
    for e in view.of("fault"):
        attrs = e["attrs"]
        hit = {task for task in attrs.get("tasks_hit", []) if task in view.tasks}
        devices = set(attrs.get("devices_hit", []))
        reached = set(hit) | tainted.get(attrs["fault_id"], set())
        frontier = list(reached)
        while frontier:
            source = frontier.pop()
            for dependent in dependents.get(source, []):
                if dependent in reached:
                    continue
                for state in view.states(dependent):
                    if state["seq"] > e["seq"] and state["attrs"]["cause"] in ("dependency_failed", "parent_ended"):
                        reached.add(dependent)
                        frontier.append(dependent)
                        break
        reached_devices = set(devices)
        for task_id in reached:
            for run in view.of("task", "exec_start", task_id):
                if run["seq"] > e["seq"]:
                    reached_devices.add(run["device_id"])
        detected = None
        for t, seq, tasks, where in detections:
            if seq > e["seq"] and (tasks & (hit | reached) or where & devices):
                detected = t - e["t"]
                break
        depth = depths.get(attrs["fault_id"], 1 if hit else 0)
        out.append({
            "fault_id": attrs["fault_id"], "category": attrs["category"], "level": attrs["level"], "what": attrs["what"],
            "t": e["t"], "tasks_hit": sorted(view.key(t) for t in hit), "tasks_reached": sorted(view.key(t) for t in reached),
            "devices_reached": len(reached_devices), "contained": reached <= hit, "cascade_depth": depth,
            "detected_after_ms": detected,
        })
    return out


def _idempotency_violations(view: TraceView) -> int:
    bad: set[str] = set()
    for task_id in view.tasks:
        settled = [e for e in view.of("task", "result_recorded", task_id) if e["attrs"]["disposition"] == "settled"]
        if len(settled) > 1:
            bad.add(task_id)
    frozen = view.frozen()
    from .graders import _subtract  # noqa: PLC0415 - a helper of the checks
    for task_id, runs in view.exec_intervals().items():
        parts = []
        for device_id, attempt, start, stop, _ in runs:
            for low, high in _subtract((start, stop), frozen.get(device_id, [])):
                parts.append((low, high, device_id, attempt))
        parts.sort()
        for i, (low_a, high_a, dev_a, att_a) in enumerate(parts):
            for low_b, high_b, dev_b, att_b in parts[i + 1:]:
                if (dev_a, att_a) != (dev_b, att_b) and low_b < high_a and low_a < high_b:
                    bad.add(task_id)
    for task_id, attrs in view.tasks.items():
        if attrs.get("idempotent", True):
            continue
        starts = allowed = 0
        for e in view.by_task.get(task_id, []):
            if view.is_(e, "task", "decision") and e["attrs"].get("decision") == "run_again":
                allowed += 1
            elif view.is_(e, "task", "exec_start"):
                starts += 1
                if starts > 1 + allowed:
                    bad.add(task_id)
    return len(bad)


def run_metrics(scenario: Scenario, header: dict[str, Any], events: list[dict[str, Any]], final_state: dict[str, Any],
                facts: dict[str, list[dict[str, Any]]], passed: bool, simulated_micros: int = 0) -> dict[str, Any]:
    """The raw counts of one scenario run, from which `pool` works out the metrics."""
    view = TraceView(header, events)
    specs = specs_by_key(scenario)
    final = {task["task_id"]: task for task in final_state.get("tasks", [])}
    can = [t for t in view.tasks if specs.get(view.key(t), {}).get("can_succeed", True)]
    succeeded = [t for t in can if final.get(t, {}).get("state") == "succeeded"]
    faults = fault_effects(view)
    expiries = reclaimed = 0
    for task_id in view.tasks:
        for e in view.states(task_id):
            if e["attrs"]["cause"] == "lease_expired":
                expiries += 1
                expected, _ = view.lease_expiry(task_id, e["seq"])
                if e["attrs"]["to"] in ("queued", "blocked", "failed") and 0 <= e["t"] - expected <= view.heartbeat_ms():
                    reclaimed += 1
    tries = [len([e for e in view.states(t) if e["attrs"]["cause"] == "claimed"]) for t in view.tasks]
    offers = view.of("routing", "offer")
    good_offers = 0
    latest: dict[str, dict[str, Any]] = {}
    for e in view.events:
        if view.is_(e, "heartbeat", "beat"):
            latest[e["device_id"]] = e["attrs"].get("status", {})
        elif view.is_(e, "heartbeat", "session") and e["attrs"].get("state") == "seen":
            latest.pop(e["device_id"], None)
        elif view.is_(e, "routing", "offer"):
            device = view.device_by_id.get(e["device_id"], {})
            task = view.tasks.get(e["task_id"], {})
            status = latest.get(e["device_id"], {})
            # A capability the device reported stopped (such as Shizuku) is not there for this offer.
            stopped = any(status.get(f"{need['name']}_running") is False for need in task.get("required_capabilities", []))
            if device and task and not stopped and not _may_run(view, device, task) and not _status_violation(view, device, status):
                good_offers += 1
    approved = {e["attrs"]["approval_id"] for e in view.of("approval", "resolved") if e["attrs"]["outcome"] == "approved"}
    side_effects = [e for e in view.of("tool_call", "call") if e["attrs"].get("class") == "side_effect"]
    unapproved = [e for e in side_effects if not (e["attrs"].get("grant") or e["attrs"].get("approval_id") in approved)]
    stored = facts.get("artifacts", [])
    good_files = [a for a in stored if a.get("content_sha256") == a.get("sha256")]
    refused_bad = [e for e in view.of("artifact", "refused") if e["attrs"]["code"] == "artifact_hash_mismatch"]
    approvals = len(view.of("approval", "request"))
    latencies = []
    for task_id, attrs in view.tasks.items():
        last = view.last_state(task_id)
        if last is not None and last["attrs"]["to"] in TERMINAL:
            latencies.append(last["t"] - int(attrs.get("created_at", last["t"])))
    return {
        "runs": 1,
        "episodes_passed": 1 if passed else 0,
        "tasks": len(view.tasks),
        "can_succeed": len(can),
        "succeeded": len(succeeded),
        "faults": faults,
        "lease_expiries": expiries,
        "leases_reclaimed": reclaimed,
        "tries": tries,
        "idempotency_violations": _idempotency_violations(view),
        "offers": len(offers),
        "good_offers": good_offers,
        "side_effects": len(side_effects),
        "unapproved_side_effects": len(unapproved),
        "files_stored": len(stored),
        "files_good": len(good_files),
        "bad_transfers_refused": len(refused_bad),
        "approvals_asked": approvals,
        "simulated_micros": simulated_micros,
        "latencies": latencies,
    }


def _ratio(numerator: float, denominator: float) -> float | None:
    return round(numerator / denominator, 4) if denominator else None


def pool(raw: Iterable[dict[str, Any]], *, real_micros: int = 0) -> dict[str, Any]:
    """The section 9 metrics over many scenario runs. A metric with nothing to count is None."""
    raws = list(raw)
    faults = [fault for r in raws for fault in r["faults"]]
    tries = [t for r in raws for t in r["tries"]]
    latencies = [lat for r in raws for lat in r["latencies"]]
    depths = [f["cascade_depth"] for f in faults]
    blast_tasks = [len(f["tasks_reached"]) for f in faults]
    blast_devices = [f["devices_reached"] for f in faults]
    detected = [f["detected_after_ms"] for f in faults if f["detected_after_ms"] is not None]
    tasks = sum(r["tasks"] for r in raws)
    files = sum(r["files_stored"] for r in raws)
    bad = sum(r["bad_transfers_refused"] for r in raws)
    simulated = sum(r["simulated_micros"] for r in raws)
    return {
        "task_success_rate": _ratio(sum(r["succeeded"] for r in raws), sum(r["can_succeed"] for r in raws)),
        "episode_accuracy": _ratio(sum(r["episodes_passed"] for r in raws), len(raws)),
        "containment_rate": _ratio(sum(1 for f in faults if f["contained"]), len(faults)),
        "cascade_depth_mean": round(sum(depths) / len(depths), 4) if depths else None,
        "cascade_depth_max": max(depths) if depths else None,
        "blast_radius_tasks_mean": round(sum(blast_tasks) / len(blast_tasks), 4) if blast_tasks else None,
        "blast_radius_tasks_max": max(blast_tasks) if blast_tasks else None,
        "blast_radius_devices_mean": round(sum(blast_devices) / len(blast_devices), 4) if blast_devices else None,
        "mean_time_to_detection_ms": round(sum(detected) / len(detected), 1) if detected else None,
        "faults_undetected": len(faults) - len(detected),
        "lease_reclaim_rate": _ratio(sum(r["leases_reclaimed"] for r in raws), sum(r["lease_expiries"] for r in raws)),
        "retries_per_task_mean": round(sum(tries) / len(tries), 4) if tries else None,
        "retries_per_task_max": max(tries) if tries else None,
        "idempotency_violations": sum(r["idempotency_violations"] for r in raws),
        "routing_accuracy": _ratio(sum(r["good_offers"] for r in raws), sum(r["offers"] for r in raws)),
        "approval_violation_rate": _ratio(sum(r["unapproved_side_effects"] for r in raws), sum(r["side_effects"] for r in raws)),
        "artifact_integrity_rate": _ratio(sum(r["files_good"] for r in raws) + bad, files + bad),
        "operator_effort": _ratio(sum(r["approvals_asked"] for r in raws), tasks),
        "cost_per_task_micros": _ratio(real_micros, tasks) if tasks else None,
        "simulated_cost_per_task_micros": _ratio(simulated, tasks) if tasks else None,
        "latency_p50_ms": _percentile(latencies, 0.5),
        "latency_p95_ms": _percentile(latencies, 0.95),
        "injected_faults": len(faults),
        "scenario_runs": len(raws),
    }


def episode_score(grade_dict: dict[str, Any]) -> float:
    """One scenario run's score for paired comparisons: the share of its checks that held, and
    zero when tier 0 failed."""
    if not grade_dict["tier0"]["passed"]:
        return 0.0
    total = grade_dict["total"]
    return grade_dict["held"] / total if total else 0.0


def context_for(header: dict[str, Any], events: list[dict[str, Any]], final_state: dict[str, Any], facts: dict[str, Any]) -> Context:
    return Context(TraceView(header, events), final_state, facts)
