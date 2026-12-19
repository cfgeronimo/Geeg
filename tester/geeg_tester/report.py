"""The reporter: a run's `summary.json` and its Markdown report, in the run's output folder.

`summary.json` is plain JSON for the laptop app's tester dashboard, and the same object is the
`done` message to the eval bridge. Its keys (format `geeg-tester-summary`, version 1):

    format, version, run_id, kind, started_at, ended_at (ISO 8601, UTC),
    scenario_set {name, version, digest, path, scenarios},
    config_hash, seeds,
    spent_micros (real money, from the ledger), cap_micros, refused (the ledger refused),
    simulated_micros (simulated model calls of the run: no money),
    metrics {name: value},
    scenarios [{id, title, version, runs, passed, failed_checks [names], failures [...],
                faults {category/level: count}, unsucceeded [{task, state, error, seeds}]}],
    baseline {metric: value} or null, proposals [{title, diff, reason, risk, verdict, ...}],
    findings [...], not_run [...], judged {...} or null, traces (folder), tester_version,
    grader_version.

Everything written passes the trace redaction first, so no key reaches a report.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import GRADER_VERSION, TESTER_VERSION
from .trace import redact

FORMAT = "geeg-tester-summary"
FORMAT_VERSION = 1

# The tester's reading of a check that failed: where to look first. A failed check is still the
# evidence; this text only points at the likely cause.
CHECK_NOTES: dict[str, str] = {
    "lease_kept_alive_under_latency": (
        "The simulated worker follows swarm-worker/src/session.rs: it applies a heartbeat acknowledgement only when "
        "the acknowledgement answers its latest heartbeat (`frame.re == Some(id)`). When one round trip takes longer "
        "than the heartbeat interval, every acknowledgement arrives after the next heartbeat was sent, no renewal is "
        "ever applied on the phone, and the phone stops the task when its own count runs out, although the laptop "
        "renewed the lease each time. The laptop then holds a lease nobody works under until it runs out."
    ),
    "no_offer_when_capability_stopped": (
        "The heartbeat's `shizuku_running` is stored for the view only (core links.rs); the orchestrator's device "
        "status has no such field, so routing judges Shizuku by the manifest's `installed`. A task that needs Shizuku "
        "is offered to a phone that just said it is stopped, fails there with a retryable error, and its retry goes "
        "back to the least loaded phone with the lowest id, often the same one: the orchestrator has no weight for "
        "recent failures (the setting exists only in the configuration under test)."
    ),
    "worker_actions_audited": "A worker's ledger entry did not reach the audit log before the run ended.",
}


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def scenario_set_info(path: str | Path, digest: str, count: int) -> dict[str, Any]:
    stem = Path(path).stem
    match = re.fullmatch(r"v(\d+)", stem)
    return {"name": stem, "version": int(match.group(1)) if match else stem, "digest": digest, "path": str(path), "scenarios": count}


def _unsucceeded(run: Any) -> list[tuple[str, str, Any]]:
    """Tasks the scenario says can succeed that ended otherwise: (key, state, error code)."""
    from .metrics import specs_by_key  # noqa: PLC0415 - metrics imports the graders

    specs = specs_by_key(run.scenario)
    keys = {}
    for event in run.record.events:
        if event["kind"] == "task" and event["attrs"].get("op") == "submit":
            keys.setdefault(event["task_id"], event["attrs"]["key"])
    out = []
    for task in run.record.final_state.get("tasks", []):
        key = keys.get(task["task_id"], "")
        if task["state"] != "succeeded" and specs.get(key, {}).get("can_succeed", True):
            out.append((key, task["state"], task["error"]))
    return out


def scenario_rows(runs: list[Any]) -> list[dict[str, Any]]:
    rows: dict[str, dict[str, Any]] = {}
    for run in runs:
        scenario = run.scenario
        row = rows.setdefault(scenario.id, {
            "id": scenario.id, "title": scenario.title, "version": scenario.version, "runs": 0, "passed": 0,
            "failed_checks": [], "failures": [], "faults": {}, "unsucceeded": [],
        })
        for key, state, error in _unsucceeded(run):
            entry = next((u for u in row["unsucceeded"] if (u["task"], u["state"], u["error"]) == (key, state, error)), None)
            if entry is None:
                entry = {"task": key, "state": state, "error": error, "seeds": []}
                row["unsucceeded"].append(entry)
            entry["seeds"].append(run.seed)
        row["runs"] += 1
        if run.grade.passed:
            row["passed"] += 1
        for check in run.grade.failed():
            if check.name not in row["failed_checks"]:
                row["failed_checks"].append(check.name)
            row["failures"].append({"seed": run.seed, "check": check.name, "args": check.args, "detail": check.detail})
        for event in run.record.events:
            if event["kind"] == "fault":
                label = f"{event['attrs']['category']}/{event['attrs']['level']}"
                row["faults"][label] = row["faults"].get(label, 0) + 1
    return list(rows.values())


def findings(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One entry per scenario and failed check: on which seeds, the first detail, and the note."""
    out = []
    for row in rows:
        seen: dict[tuple[str, str], dict[str, Any]] = {}
        for failure in row["failures"]:
            key = (failure["check"], json.dumps(failure["args"], sort_keys=True))
            entry = seen.setdefault(key, {"scenario": row["id"], "check": failure["check"], "args": failure["args"], "seeds": [],
                                          "detail": failure["detail"], "note": CHECK_NOTES.get(failure["check"], "")})
            entry["seeds"].append(failure["seed"])
        out.extend(seen.values())
    return out


def build_summary(*, run_id: str, kind: str, started_at: str, ended_at: str, scenario_set: dict[str, Any], config_hash: str,
                  seeds: list[int], spent_micros: int, cap_micros: int, refused: bool, simulated_micros: int,
                  metrics: dict[str, Any], rows: list[dict[str, Any]], baseline: dict[str, Any] | None,
                  proposals: list[dict[str, Any]], not_run: list[str], judged: dict[str, Any] | None,
                  traces: str, model_ids: dict[str, str], extra: dict[str, Any] | None = None) -> dict[str, Any]:
    summary: dict[str, Any] = {
        "format": FORMAT,
        "version": FORMAT_VERSION,
        "run_id": run_id,
        "kind": kind,
        "started_at": started_at,
        "ended_at": ended_at,
        "scenario_set": scenario_set,
        "config_hash": config_hash,
        "seeds": seeds,
        "spent_micros": int(spent_micros),
        "cap_micros": int(cap_micros),
        "refused": bool(refused),
        "simulated_micros": int(simulated_micros),
        "metrics": metrics,
        "scenarios": rows,
        "baseline": baseline,
        "proposals": proposals,
        "findings": findings(rows),
        "not_run": not_run,
        "judged": judged,
        "traces": traces,
        "model_ids": model_ids,
        "tester_version": TESTER_VERSION,
        "grader_version": GRADER_VERSION,
    }
    if extra:
        summary.update(extra)
    return redact(summary)


def write_summary(out_dir: str | Path, summary: dict[str, Any]) -> Path:
    path = Path(out_dir) / "summary.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes((json.dumps(redact(summary), indent=2, sort_keys=True, ensure_ascii=True) + "\n").encode("ascii"))
    return path


def _value(value: Any) -> str:
    if value is None:
        return "not counted"
    if isinstance(value, float):
        return f"{value:.4g}"
    return str(value)


def render_report(summary: dict[str, Any]) -> str:
    s = summary
    lines = [
        f"# Tester report: {s['kind']} run {s['run_id']}",
        "",
        f"- Started {s['started_at']}, ended {s['ended_at']} (UTC). Times inside the run are virtual.",
        f"- Scenario set {s['scenario_set']['name']} (digest {s['scenario_set']['digest'][:12]}), "
        f"{s['scenario_set']['scenarios']} scenarios, seeds {s['seeds']}.",
        f"- Configuration hash {s['config_hash'][:16]}.",
        f"- Spent {s['spent_micros']} of {s['cap_micros']} micro-dollars"
        + (" (the ledger refused a reservation)" if s["refused"] else "")
        + f"; simulated model calls {s['simulated_micros']} micro-dollars (no money).",
        f"- Tester {s['tester_version']}, graders {s['grader_version']}. Traces: `{s['traces']}`.",
        "",
        "## Scenario results",
        "",
        "| Scenario | Title | Runs | Passed | Failed checks |",
        "|---|---|---|---|---|",
    ]
    for row in s["scenarios"]:
        failed = ", ".join(f"`{name}`" for name in row["failed_checks"]) or "-"
        lines.append(f"| `{row['id']}` | {row['title']} | {row['runs']} | {row['passed']} | {failed} |")
    passed = sum(row["passed"] for row in s["scenarios"])
    total = sum(row["runs"] for row in s["scenarios"])
    lines += ["", f"{passed} of {total} scenario runs held every check.", "", "## Findings", ""]
    if not s["findings"]:
        lines.append("Every check held in every run.")
    for finding in s["findings"]:
        args = ", ".join(f"{k}={v}" for k, v in finding["args"].items())
        lines.append(f"- `{finding['scenario']}`: `{finding['check']}`{' (' + args + ')' if args else ''} failed on seeds "
                     f"{finding['seeds']}. {finding['detail']}")
        if finding["note"]:
            lines.append(f"  - The tester's reading: {finding['note']}")
    lines += ["", "## Tasks that could have succeeded and did not", ""]
    lines.append("Tasks the scenarios allow to succeed that ended otherwise. Not every one breaks an invariant; each is worth a look.")
    lines.append("")
    any_task = False
    for row in s["scenarios"]:
        for entry in row.get("unsucceeded", []):
            any_task = True
            lines.append(f"- `{row['id']}`: `{entry['task']}` ended {entry['state']}" + (f" ({entry['error']})" if entry["error"] else "")
                         + f" on seeds {entry['seeds']}.")
    if not any_task:
        lines.append("- None.")
    lines += ["", "## Metrics", "", "| Metric | Value |", "|---|---|"]
    for name, value in s["metrics"].items():
        lines.append(f"| {name.replace('_', ' ')} | {_value(value)} |")
    if s.get("baseline"):
        lines += ["", "## Baseline", "", "| Metric | Value |", "|---|---|"]
        for name, value in s["baseline"].items():
            lines.append(f"| {name.replace('_', ' ')} | {_value(value)} |")
    faults: dict[str, int] = {}
    for row in s["scenarios"]:
        for label, count in row["faults"].items():
            faults[label] = faults.get(label, 0) + count
    lines += ["", "## Faults injected", ""]
    if faults:
        lines += ["| Category / level | Times |", "|---|---|"]
        lines += [f"| {label} | {count} |" for label, count in sorted(faults.items())]
    else:
        lines.append("None.")
    if s.get("judged"):
        judged = s["judged"]
        lines += ["", "## Judged tiers", "", f"- Judged scenario runs: {judged.get('runs', 0)}; missed failures "
                  f"{judged.get('missed_failures', 0)}, false alarms {judged.get('false_alarms', 0)}, invalid verdicts "
                  f"{judged.get('invalid', 0)}."]
    if s.get("proposals"):
        lines += ["", "## Proposals (nothing was applied)", ""]
        for index, proposal in enumerate(s["proposals"], start=1):
            lines.append(f"### {index}. {proposal['title']} - {proposal.get('verdict', '')}")
            lines.append("")
            lines.append(f"- Changes: `{json.dumps(proposal.get('changes', {}), sort_keys=True)}`")
            lines.append(f"- Reason: {proposal.get('reason', '')}")
            lines.append(f"- Risk: {proposal.get('risk', '')}")
            if proposal.get("reasons"):
                lines.append(f"- Decision: {'; '.join(proposal['reasons'])}")
            if proposal.get("interval"):
                interval = proposal["interval"]
                lines.append(f"- Effect {interval['effect']:.4f}, 95 percent interval [{interval['low']:.4f}, {interval['high']:.4f}] "
                             f"over {interval['pairs']} pairs")
            if proposal.get("diff"):
                lines += ["", "```diff", proposal["diff"].rstrip(), "```"]
            lines.append("")
    lines += ["", "## Not run", ""]
    lines += [f"- {item}" for item in s["not_run"]] or ["- Nothing."]
    lines.append("")
    return "\n".join(lines)


def write_report(out_dir: str | Path, summary: dict[str, Any]) -> Path:
    path = Path(out_dir) / "report.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    text = redact(render_report(summary))
    path.write_bytes(text.encode("utf-8"))
    return path
