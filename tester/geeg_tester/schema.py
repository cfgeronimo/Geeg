"""Shapes the tester checks without a model: trace lines (tier 0), the protocol messages the
simulated devices send (a `task.result` body) and the judges' verdicts (tiers 3 to 5).

Each function returns a list of problems in plain words; an empty list means the value is good.
"""

from __future__ import annotations

import re
from typing import Any

from .trace import EVENT_FIELDS, KINDS, OPS

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
DEVICE_ID_RE = re.compile(r"^[0-9a-f]{32}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

ERROR_CODES: tuple[str, ...] = (
    "unsupported_version", "not_paired", "bad_message", "no_capable_device", "lease_expired",
    "lease_superseded", "duplicate", "approval_denied", "approval_expired",
    "artifact_hash_mismatch", "artifact_too_large", "budget_exceeded", "deadline_exceeded",
    "dependency_failed", "policy_blocked", "model_unavailable", "canceled", "internal",
)
STATES: tuple[str, ...] = (
    "created", "queued", "assigned", "running", "blocked", "needs_approval", "succeeded",
    "failed", "canceled", "expired",
)
TERMINAL: frozenset[str] = frozenset({"succeeded", "failed", "canceled", "expired"})
CAUSES: tuple[str, ...] = (
    "submitted", "dependencies_met", "dependency_failed", "offered", "claimed", "declined",
    "offer_unclaimed", "lease_expired", "attempt_failed", "result", "no_capable_device",
    "canceled", "parent_ended", "deadline_passed", "approval_needed", "approved",
    "approval_denied", "approval_expired", "owner_run_again", "owner_accepted_late_result",
)
DISPOSITIONS: tuple[str, ...] = ("settled", "attempt_failed", "dropped", "kept_for_owner")
EFFECTS: tuple[str, ...] = (
    "accepted", "refused", "state_changed", "offer", "cancel_sent", "heartbeat_ack",
    "claim_refused", "result_recorded", "device_changed",
)

# Attributes an event of a given kind and op must carry.
REQUIRED_ATTRS: dict[tuple[str, str], tuple[str, ...]] = {
    ("task", "state"): ("from", "to", "attempt", "cause"),
    ("task", "accepted"): ("idempotency_key", "duplicate"),
    ("task", "submit"): ("key", "idempotency_key", "idempotent"),
    ("task", "result_recorded"): ("attempt", "lease_id", "disposition"),
    ("task", "result_sent"): ("attempt", "lease_id", "outcome", "msg_id"),
    ("task", "result_answer"): ("msg_id", "answer"),
    ("task", "exec_start"): ("attempt", "lease_id"),
    ("task", "exec_stop"): ("attempt", "reason"),
    ("task", "origin_notified"): ("state",),
    ("routing", "offer"): ("attempt", "lease_id", "lease_ms"),
    ("lease", "claim"): ("attempt", "lease_id"),
    ("lease", "decline"): ("attempt", "lease_id", "reason"),
    ("heartbeat", "beat"): ("leases", "status"),
    ("heartbeat", "ack"): ("renewed", "abandon"),
    ("heartbeat", "device_changed"): ("online",),
    ("approval", "request"): ("approval_id", "tool"),
    ("approval", "resolved"): ("approval_id", "outcome"),
    ("artifact", "refused"): ("sha256", "code"),
    ("artifact", "stored"): ("sha256", "size_bytes"),
    ("tool_call", "call"): ("tool", "class", "attempt"),
    ("budget", "refused"): ("micros",),
}
MODEL_CALL_ATTRS: tuple[str, ...] = ("role", "model", "outcome", "micros")
FAULT_ATTRS: tuple[str, ...] = ("fault_id", "category", "level", "what")


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def check_event(event: Any, *, expected_seq: int | None = None) -> list[str]:
    """Tier 0 for one trace event."""
    if not isinstance(event, dict):
        return ["an event is not a JSON object"]
    problems: list[str] = []
    fields = set(event)
    missing = [name for name in EVENT_FIELDS if name not in fields]
    extra = sorted(fields - set(EVENT_FIELDS))
    if missing:
        problems.append(f"missing fields: {', '.join(missing)}")
    if extra:
        problems.append(f"unexpected fields: {', '.join(extra)}")
    if missing:
        return problems
    if not _is_int(event["t"]) or event["t"] < 0:
        problems.append("t is not a whole number of milliseconds at or after zero")
    for name in ("run_id", "scenario_id"):
        if not isinstance(event[name], str) or not event[name]:
            problems.append(f"{name} is not a non-empty string")
    if not _is_int(event["seed"]):
        problems.append("seed is not a whole number")
    if not _is_int(event["seq"]) or event["seq"] < 0:
        problems.append("seq is not a whole number at or after zero")
    elif expected_seq is not None and event["seq"] != expected_seq:
        problems.append(f"seq is {event['seq']}, expected {expected_seq}")
    if event["kind"] not in KINDS:
        problems.append(f"kind '{event['kind']}' is not one of {', '.join(KINDS)}")
    task_id = event["task_id"]
    if task_id is not None and (not isinstance(task_id, str) or not UUID_RE.match(task_id)):
        problems.append("task_id is neither null nor a UUID")
    device_id = event["device_id"]
    if device_id is not None and (not isinstance(device_id, str) or not DEVICE_ID_RE.match(device_id)):
        problems.append("device_id is neither null nor 32 lowercase hexadecimal characters")
    attrs = event["attrs"]
    if not isinstance(attrs, dict):
        problems.append("attrs is not an object")
        return problems
    kind = event["kind"]
    if kind == "model_call":
        for name in MODEL_CALL_ATTRS:
            if name not in attrs:
                problems.append(f"a model_call event lacks '{name}'")
    elif kind == "fault":
        for name in FAULT_ATTRS:
            if name not in attrs:
                problems.append(f"a fault event lacks '{name}'")
    elif kind in OPS:
        op = attrs.get("op")
        if op not in OPS[kind]:
            problems.append(f"a {kind} event has op '{op}', not one of {', '.join(OPS[kind])}")
        for name in REQUIRED_ATTRS.get((kind, op), ()):
            if name not in attrs:
                problems.append(f"a {kind}/{op} event lacks '{name}'")
        if (kind, op) == ("task", "state"):
            if attrs.get("to") not in STATES:
                problems.append(f"state '{attrs.get('to')}' is not a task state")
            if attrs.get("from") is not None and attrs.get("from") not in STATES:
                problems.append(f"state '{attrs.get('from')}' is not a task state")
            if attrs.get("cause") not in CAUSES:
                problems.append(f"cause '{attrs.get('cause')}' is not a known cause")
        if (kind, op) == ("task", "result_recorded") and attrs.get("disposition") not in DISPOSITIONS:
            problems.append(f"disposition '{attrs.get('disposition')}' is not known")
    return problems


def check_header(header: Any) -> list[str]:
    if not isinstance(header, dict):
        return ["the header is missing or not an object"]
    problems = []
    for name in (
        "run_id", "scenario_id", "scenario_version", "config_hash", "model_ids", "seeds", "seed",
        "grader_version", "orchestrator_config", "devices",
    ):
        if name not in header:
            problems.append(f"the header lacks '{name}'")
    if "config_hash" in header and not (isinstance(header["config_hash"], str) and SHA256_RE.match(header["config_hash"])):
        problems.append("the configuration hash is not a SHA-256 in hexadecimal")
    return problems


def check_footer(footer: Any) -> list[str]:
    if not isinstance(footer, dict):
        return ["the footer is missing or not an object"]
    problems = []
    for name in ("run_id", "scenario_id", "seed", "events", "cost", "scores"):
        if name not in footer:
            problems.append(f"the footer lacks '{name}'")
    return problems


def check_error(error: Any, where: str = "error") -> list[str]:
    """A protocol error object: code, message, retryable."""
    if not isinstance(error, dict):
        return [f"{where} is not an object"]
    problems = []
    if error.get("code") not in ERROR_CODES:
        problems.append(f"{where}.code '{error.get('code')}' is not an error code")
    if not isinstance(error.get("message"), str) or not error.get("message"):
        problems.append(f"{where}.message is not a non-empty string")
    if not isinstance(error.get("retryable"), bool):
        problems.append(f"{where}.retryable is not true or false")
    return problems


def check_result_report(report: Any) -> list[str]:
    """The body of a `task.result` message, as `TaskResult` in the protocol crate reads it."""
    if not isinstance(report, dict):
        return ["the result is not an object"]
    problems = []
    if not isinstance(report.get("task_id"), str) or not UUID_RE.match(report.get("task_id", "")):
        problems.append("task_id is not a UUID")
    if not _is_int(report.get("attempt")) or report.get("attempt", 0) < 1:
        problems.append("attempt is not a whole number from 1")
    if not isinstance(report.get("lease_id"), str) or not UUID_RE.match(report.get("lease_id", "")):
        problems.append("lease_id is not a UUID")
    outcome = report.get("outcome")
    if outcome not in ("succeeded", "failed"):
        problems.append(f"outcome '{outcome}' is neither succeeded nor failed")
    if not isinstance(report.get("summary"), str):
        problems.append("summary is not a string")
    if not _is_int(report.get("run_ms")) or report.get("run_ms", -1) < 0:
        problems.append("run_ms is not a whole number of milliseconds")
    exit_code = report.get("exit_code")
    if exit_code is not None and not _is_int(exit_code):
        problems.append("exit_code is not a whole number")
    artifacts = report.get("artifacts", [])
    if not isinstance(artifacts, list):
        problems.append("artifacts is not a list")
    else:
        for index, artifact in enumerate(artifacts):
            if not isinstance(artifact, dict):
                problems.append(f"artifact {index} is not an object")
                continue
            if not isinstance(artifact.get("name"), str) or not artifact.get("name"):
                problems.append(f"artifact {index} has no name")
            if not isinstance(artifact.get("sha256"), str) or not SHA256_RE.match(artifact.get("sha256", "")):
                problems.append(f"artifact {index} has no SHA-256")
            if not _is_int(artifact.get("size_bytes")) or artifact.get("size_bytes", -1) < 0:
                problems.append(f"artifact {index} has no size")
    if outcome == "failed":
        if "error" not in report or report.get("error") is None:
            problems.append("a failed result has no error")
        else:
            problems.extend(check_error(report["error"]))
    return problems


def check_effect(effect: Any) -> list[str]:
    """One effect in a `geeg-simhost` output line."""
    if not isinstance(effect, dict):
        return ["an effect is not an object"]
    kind = effect.get("effect")
    if kind not in EFFECTS:
        return [f"effect '{kind}' is not known"]
    needed = {
        "accepted": ("task_id", "idempotency_key", "duplicate"),
        "refused": ("error",),
        "state_changed": ("task_id", "to", "attempt", "cause"),
        "offer": ("device_id", "task_id", "attempt", "lease_id", "lease_ms"),
        "cancel_sent": ("device_id", "task_id"),
        "heartbeat_ack": ("device_id", "renewed", "abandon"),
        "claim_refused": ("device_id", "task_id", "lease_id"),
        "result_recorded": ("task_id", "attempt", "lease_id", "device_id", "disposition"),
        "device_changed": ("device_id", "online"),
    }[kind]
    return [f"a {kind} effect lacks '{name}'" for name in needed if name not in effect]


# ---- the judges' verdicts (tiers 3 to 5) ----

def _check_evidence(evidence: Any, where: str) -> list[str]:
    if not isinstance(evidence, list) or not evidence:
        return [f"{where}.evidence is not a non-empty list"]
    problems = []
    for index, item in enumerate(evidence):
        if not isinstance(item, dict):
            problems.append(f"{where}.evidence[{index}] is not an object")
            continue
        if not _is_int(item.get("seq")):
            problems.append(f"{where}.evidence[{index}].seq is not a trace event number")
        if not isinstance(item.get("quote"), str) or not item.get("quote"):
            problems.append(f"{where}.evidence[{index}].quote is not a non-empty quote")
    return problems


def check_verdict(verdict: Any, tier: int) -> list[str]:
    """A judge's answer. Tier 3: verdict, confidence, evidence, reason. Tier 4 checklist step:
    checklist. Tier 4 grade step and tier 5 judges: items, verdict, confidence. Tier 5 moderator:
    as tier 3."""
    if not isinstance(verdict, dict):
        return ["the verdict is not a JSON object"]
    problems: list[str] = []
    if tier == 40:  # the checklist step of tier 4
        items = verdict.get("checklist")
        if not isinstance(items, list) or not (1 <= len(items) <= 8):
            return ["checklist is not a list of 1 to 8 items"]
        for index, item in enumerate(items):
            if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not isinstance(item.get("criterion"), str):
                problems.append(f"checklist[{index}] needs an id and a criterion")
        return problems
    if verdict.get("verdict") not in ("pass", "fail"):
        problems.append("verdict is neither pass nor fail")
    confidence = verdict.get("confidence")
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)) or not (0 <= confidence <= 1):
        problems.append("confidence is not a number from 0 to 1")
    if tier in (3, 5):
        problems.extend(_check_evidence(verdict.get("evidence"), "verdict"))
        reason = verdict.get("reason")
        if not isinstance(reason, str) or not reason or len(reason) > 600:
            problems.append("reason is not a short non-empty text")
    if tier == 4:
        items = verdict.get("items")
        if not isinstance(items, list) or not items:
            problems.append("items is not a non-empty list")
        else:
            for index, item in enumerate(items):
                if not isinstance(item, dict):
                    problems.append(f"items[{index}] is not an object")
                    continue
                if not isinstance(item.get("id"), str):
                    problems.append(f"items[{index}].id is missing")
                if item.get("verdict") not in ("pass", "fail", "unknown"):
                    problems.append(f"items[{index}].verdict is not pass, fail or unknown")
                if item.get("verdict") in ("pass", "fail"):
                    problems.extend(_check_evidence(item.get("evidence"), f"items[{index}]"))
    return problems
