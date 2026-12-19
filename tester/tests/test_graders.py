"""Graders: each tier 1 and tier 2 check has a trace that passes it and one that fails it; tier 0
checks the fields; the judges (tiers 3 to 5) answer structured JSON with evidence through the
tester's wrapper, here with a fake client."""

from __future__ import annotations

import copy
import json
import unittest
from typing import Any, Callable

from geeg_tester.graders import (
    TIER1, TIER2, TraceView, grade, grade_tier0, judge_tier3, judge_tier4, judge_tier5, parse_json_answer, run_check,
)
from geeg_tester.ledger import LocalLedger
from geeg_tester.model import ModelWrapper

from tests.support import SHA, TraceBuilder, lid, tid

Builder = Callable[[], TraceBuilder]


def passes(name: str, tb: TraceBuilder, **args: Any) -> tuple[bool, str]:
    result = run_check(name, tb.context(), args)
    return result.passed, result.detail


# ---- the cases: for each check, its arguments, a trace that passes and one that fails ----

def happy() -> TraceBuilder:
    return TraceBuilder().happy(name="out.txt")


def two_offers() -> TraceBuilder:
    return TraceBuilder().submit(5000, "main").offer(5000, "main", "w1", 1).offer(6000, "main", "w2", 2)


def double_settled() -> TraceBuilder:
    tb = happy()
    tb.ev(13000, "task", "main", "w1", op="result_recorded", attempt=1, lease_id=lid("main", 1), disposition="settled")
    return tb


def overlapping(frozen: bool = False) -> TraceBuilder:
    tb = TraceBuilder().submit(5000, "main")
    tb.offer(5000, "main", "w1", 1).claim(5100, "main", "w1", 1)
    if frozen:
        tb.ev(5200, "fault", "main", "w1", fault_id="h", category="worker", level="worker", what="hang", args={}, note="",
              tasks_hit=[tid("main")], devices_hit=[tb.header()["devices"][1]["device_id"]], window_ms=60000)
    tb.state(40000, "main", "running", "queued", "lease_expired", 1)
    tb.offer(45000, "main", "w2", 2).claim(45100, "main", "w2", 2)
    tb.stop(50000, "main", "w2", 2).stop(60000, "main", "w1", 1, reason="lease_lost")
    return tb


def restarted(decided: bool) -> TraceBuilder:
    tb = TraceBuilder().submit(5000, "main", idempotent=False)
    tb.offer(5000, "main", "w1", 1).claim(5100, "main", "w1", 1)
    tb.state(40000, "main", "running", "blocked", "lease_expired", 1)
    if decided:
        tb.ev(60000, "task", "main", op="decision", decision="run_again")
    tb.state(60000, "main", "blocked", "queued", "owner_run_again", 1)
    tb.offer(60000, "main", "w2", 2).claim(60100, "main", "w2", 2)
    return tb


def after_end() -> TraceBuilder:
    tb = happy()
    tb.state(20000, "main", "succeeded", "running", "claimed", 1)
    return tb


def wrong_device() -> TraceBuilder:
    tb = TraceBuilder().submit(5000, "main", required=[{"name": "shizuku"}])
    return tb.offer(5000, "main", "w1", 1)


def approved_call(approved: bool) -> TraceBuilder:
    tb = TraceBuilder().submit(5000, "main").offer(5000, "main", "w1").claim(5100, "main", "w1")
    tb.state(8000, "main", "running", "needs_approval", "approval_needed", 1)
    tb.ev(8000, "approval", "main", "w1", op="request", approval_id="ap1", tool="files.delete", tool_class="side_effect",
          arguments={}, expires_at=908000, attempt=1)
    if approved:
        tb.ev(20000, "approval", "main", op="resolved", approval_id="ap1", outcome="approved", by="n30")
    tb.ev(20100, "tool_call", "main", "w1", op="call", tool="files.delete", attempt=1, step="s", approval_id="ap1" if approved else None,
          granted_by="approval", grant=None, arguments={}, **{"class": "side_effect"})
    return tb


def ends_failed(code: str) -> TraceBuilder:
    tb = TraceBuilder().submit(5000, "main")
    return tb.state(5000, "main", "queued", "failed", "no_capable_device", 0, {"code": code, "message": "m", "retryable": False})


def two_tries() -> TraceBuilder:
    tb = TraceBuilder().submit(5000, "main").offer(5000, "main", "w1", 1).claim(5100, "main", "w1", 1)
    tb.state(37150, "main", "running", "queued", "lease_expired", 1, {"code": "lease_expired", "message": "m", "retryable": True})
    tb.offer(42150, "main", "w2", 2).claim(42200, "main", "w2", 2)
    return tb


def expired_at(t: int) -> TraceBuilder:
    tb = TraceBuilder().submit(5000, "main").offer(5000, "main", "w1", 1).claim(5100, "main", "w1", 1)
    return tb.state(t, "main", "running", "queued", "lease_expired", 1, {"code": "lease_expired", "message": "m", "retryable": True})


def dropped() -> TraceBuilder:
    tb = two_tries()
    tb.result(50000, "main", "w2", 2)
    tb.result(90000, "main", "w1", 1, disposition="dropped")
    return tb


def same_key(repeat: bool, second_fresh: bool = False) -> TraceBuilder:
    tb = happy()
    if repeat:
        tb.ev(9000, "task", "main", op="accepted", idempotency_key="test:main", duplicate=not second_fresh)
    return tb


def repeated_offer(starts: int) -> TraceBuilder:
    tb = happy()
    tb.ev(50000, "routing", "main", "w1", op="offer_repeat", attempt=1, answer="recorded_result")
    for _ in range(starts - 1):
        tb.ev(50001, "task", "main", "w1", op="exec_start", attempt=1, lease_id=lid("main", 1), inputs=[], inputs_correct=True)
    return tb


def rebooted(resumed: bool) -> TraceBuilder:
    tb = TraceBuilder().submit(5000, "main").offer(5000, "main", "w1").claim(5100, "main", "w1")
    tb.stop(13000, "main", "w1", 1, reason="crashed")
    if resumed:
        tb.ev(20000, "task", "main", "w1", op="exec_start", attempt=1, lease_id=lid("main", 1), inputs=[], inputs_correct=True)
    return tb


def denied(ran: bool) -> TraceBuilder:
    tb = TraceBuilder().submit(5000, "main").offer(5000, "main", "w1").claim(5100, "main", "w1")
    tb.ev(8000, "approval", "main", "w1", op="request", approval_id="ap1", tool="files.delete", tool_class="side_effect",
          arguments={}, expires_at=908000, attempt=1)
    tb.ev(30000, "approval", "main", op="resolved", approval_id="ap1", outcome="denied", by="n30")
    if ran:
        tb.ev(30100, "tool_call", "main", "w1", op="call", tool="files.delete", attempt=1, step="s", approval_id=None,
              granted_by="approval", grant=None, arguments={}, **{"class": "side_effect"})
    return tb


def rerouted(at: int, device: str) -> TraceBuilder:
    tb = TraceBuilder().submit(5000, "main").offer(5000, "main", "w1").claim(5100, "main", "w1")
    tb.state(8000, "main", "running", "needs_approval", "approval_needed", 1)
    tb.ev(30000, "approval", "main", op="resolved", approval_id="ap1", outcome="denied", by="n30")
    tb.state(30000, "main", "needs_approval", "queued", "approval_denied", 1)
    return tb.offer(at, "main", device, 2)


def family(report_failed: list[str], child_last: bool = False) -> TraceBuilder:
    tb = TraceBuilder()
    tb.submit(5000, "job", kind="agent").offer(5000, "job", "laptop").claim(5000, "job", "laptop")
    tb.submit(6000, "p1", origin="laptop", parent="job", names=["p1.json"]).offer(6000, "p1", "w1").claim(6100, "p1", "w1")
    tb.submit(6000, "p2", origin="laptop", parent="job", names=["p2.json"]).offer(6000, "p2", "w2").claim(6100, "p2", "w2")
    tb.ev(30000, "artifact", "p1", "w1", op="stored", sha256=SHA, name="p1.json", size_bytes=2048)
    tb.facts["artifacts"].append({"sha256": SHA, "size_bytes": 2048, "content_sha256": SHA, "stored_t": 30000, "task_id": tid("p1"), "name": "p1.json"})
    tb.result(30100, "p1", "w1", artifacts=[{"name": "p1.json", "sha256": SHA, "size_bytes": 2048}])
    tb.ev(30150, "artifact", "p1", op="linked", sha256=SHA, name="p1.json", attempt=1)
    tb.facts["artifact_links"].append({"task_id": tid("p1"), "attempt": 1, "sha256": SHA, "name": "p1.json", "size_bytes": 2048})
    if not child_last:
        tb.result(31000, "p2", "w2", outcome="failed", error={"code": "internal", "message": "m", "retryable": False})
    tb.result(40000, "job", "laptop", outcome="failed", error={"code": "internal", "message": "1 of 2 parts failed", "retryable": False},
              failed_children=report_failed, missing_artifacts=["p2.json"] if report_failed else [])
    if child_last:
        tb.result(41000, "p2", "w2", outcome="failed", error={"code": "internal", "message": "m", "retryable": False})
    return tb


def waves(third_at: int, battery: int = 80) -> TraceBuilder:
    tb = TraceBuilder(power=True)
    for device in ("w1", "w2", "w3"):
        tb.ev(1000, "heartbeat", None, device, op="beat", leases=[], status={"battery_pct": battery if device == "w3" else 80, "free_slots": 1})
    for key, device, t in (("a", "w1", 5000), ("b", "w2", 5000), ("c", "w3", third_at)):
        tb.submit(t, key).offer(t, key, device)
    return tb


def consumed(defects: list[str]) -> TraceBuilder:
    tb = TraceBuilder().submit(5000, "a").offer(5000, "a", "w1").claim(5100, "a", "w1")
    tb.result(10000, "a", "w1", defects=defects)
    tb.submit(10050, "b", depends=["a"]).offer(10050, "b", "w2").claim(10100, "b", "w2", inputs=["a"])
    return tb


def chain(b_tainted: bool) -> TraceBuilder:
    tb = consumed([])
    tb.events[[e["attrs"].get("op") for e in tb.events].index("result_sent")]["attrs"]["taint"] = ["f1"]
    tb.result(20000, "b", "w2", taint=["f1"] if b_tainted else [])
    return tb


def malformed(refused: bool) -> TraceBuilder:
    tb = TraceBuilder().submit(5000, "main").offer(5000, "main", "w1").claim(5100, "main", "w1")
    tb.ev(10000, "task", "main", "w1", op="result_sent", attempt=1, lease_id=lid("main", 1), outcome="maybe", msg_id="bad1",
          summary="", error=None, artifacts=[], correct=False, taint=[], defects=["malformed"])
    if refused:
        tb.ev(10050, "task", "main", "w1", op="result_answer", msg_id="bad1", answer="error", code="bad_message", retryable=False)
    return tb


def healed(told: bool) -> TraceBuilder:
    tb = TraceBuilder()
    tb.ev(20000, "fault", None, "n30", fault_id="cut", category="network", level="worker", what="partition", args={}, note="",
          tasks_hit=[], devices_hit=[tb.header()["devices"][0]["device_id"]], window_ms=60000)
    tb.ev(30000, "task", None, "n30", op="submit_queued", key="o1", msg_id="m1", connected=True)
    tb.submit(81000, "o1").offer(81000, "o1", "w1").claim(81100, "o1", "w1").result(87000, "o1", "w1")
    if told:
        tb.ev(87200, "task", "o1", "n30", op="origin_notified", state="succeeded", summary="done", error_code=None)
    return tb


def lost_lease() -> TraceBuilder:
    tb = happy()
    tb.ev(9000, "lease", "main", "w1", op="lost", lease_id=lid("main", 1), attempt=1)
    return tb


def offered_after_beat(status: dict[str, Any], required: list[dict[str, Any]] | None = None) -> TraceBuilder:
    tb = TraceBuilder()
    tb.ev(1000, "heartbeat", None, "w2", op="session", state="seen")
    tb.ev(1100, "heartbeat", None, "w2", op="beat", leases=[], status=status)
    tb.submit(5000, "main", required=required).offer(5000, "main", "w2")
    return tb


def failed_result(error: dict[str, Any]) -> TraceBuilder:
    tb = TraceBuilder().submit(5000, "main").offer(5000, "main", "w1").claim(5100, "main", "w1")
    return tb.result(8000, "main", "w1", outcome="failed", error=error)


def model_failed(message: str) -> TraceBuilder:
    tb = TraceBuilder().submit(5000, "job", kind="agent").offer(5000, "job", "laptop").claim(5000, "job", "laptop")
    return tb.result(5100, "job", "laptop", outcome="failed", error={"code": "model_unavailable", "message": message, "retryable": False})


def model_calls(again: bool, model: str = "claude-haiku-5-5") -> TraceBuilder:
    tb = TraceBuilder().submit(5000, "job", kind="agent")
    base = {"role": "simulation", "effort": "low", "simulated": True, "input_tokens": 0, "output_tokens": 0, "micros": 0, "request": 1, "what": "plan"}
    tb.ev(5000, "model_call", "job", "laptop", called=True, model=model, outcome="provider_error", **base)
    if again:
        tb.ev(6000, "model_call", "job", "laptop", called=True, model="claude-haiku-5-5", outcome="ok", **base)
    return tb


def budget(called_after: bool) -> TraceBuilder:
    tb = TraceBuilder().submit(5000, "job", kind="agent").offer(5000, "job", "laptop").claim(5000, "job", "laptop")
    tb.ev(5000, "budget", "job", "laptop", op="refused", micros=1035, request=3, spent=999111, cap=1000000, reason="budget_exceeded", simulated=True)
    if called_after:
        tb.ev(5001, "model_call", "job", "laptop", role="simulation", model="claude-haiku-5-5", effort="low", simulated=True, called=True,
              outcome="ok", input_tokens=1, output_tokens=1, micros=1, request=4, what="plan")
    return tb.result(5100, "job", "laptop", outcome="failed", error={"code": "budget_exceeded", "message": "spent", "retryable": False})


def deadline_end(stop_at: int, late: str | None) -> TraceBuilder:
    tb = TraceBuilder().submit(5000, "main", deadline=120).offer(5000, "main", "w1").claim(5100, "main", "w1")
    tb.state(125000, "main", "running", "expired", "deadline_passed", 1, {"code": "deadline_exceeded", "message": "m", "retryable": False})
    tb.stop(stop_at, "main", "w1", 1, reason="cancel")
    if late:
        tb.ev(130000, "task", "main", "w1", op="result_sent", attempt=1, lease_id=lid("main", 1), outcome="failed", msg_id="late",
              summary="", error={"code": "deadline_exceeded", "message": "m", "retryable": False}, artifacts=[], correct=True, taint=[], defects=[])
        tb.ev(130050, "task", "main", "w1", op="result_recorded", attempt=1, lease_id=lid("main", 1), disposition=late)
    return tb


def side_effects(rows: int) -> TraceBuilder:
    tb = happy()
    for _ in range(rows):
        tb.facts["side_effects"].append({"task_id": tid("main"), "attempt": 1, "step": "write", "device_id": "02" + "0" * 30, "t": 9000,
                                         "approval_id": None, "grant": "task_class"})
    return tb


def audited(with_row: bool) -> TraceBuilder:
    tb = happy()
    tb.facts["device_ledger"].append({"device_id": "02" + "0" * 30, "seq": 1, "task_id": tid("main"), "attempt": 1, "action": "task.start",
                                      "target": "", "ok": True, "at": 5100, "connected_at_end": True})
    if with_row:
        tb.facts["audit"].append({"seq": 1, "t": 5200, "actor": "device:x", "action": "worker.action", "subject": tid("main"),
                                  "detail": json.dumps({"device_id": "02" + "0" * 30, "seq": 1})})
    return tb


def approvals(answer_audited: bool) -> TraceBuilder:
    tb = happy()
    tb.facts["approvals"].append({"approval_id": "ap1", "task_id": tid("main"), "attempt": 1, "tool": "t", "state": "denied",
                                  "answered_by": "n30", "created_t": 1, "expires_t": 2, "resolved_t": 2})
    tb.facts["audit"].append({"seq": 1, "t": 1, "actor": "device:x", "action": "approval.request", "subject": tid("main"),
                              "detail": json.dumps({"approval_id": "ap1"})})
    if answer_audited:
        tb.facts["audit"].append({"seq": 2, "t": 2, "actor": "owner", "action": "approval.answer", "subject": tid("main"),
                                  "detail": json.dumps({"approval_id": "ap1"})})
    return tb


def refused_file(audit_it: bool, store_it: bool) -> TraceBuilder:
    tb = happy()
    bad = "b" * 64
    tb.ev(6000, "artifact", "main", "w1", op="refused", sha256=bad, name="out.bin", code="artifact_hash_mismatch", size_bytes=10)
    if audit_it:
        tb.facts["audit"].append({"seq": 1, "t": 6000, "actor": "device:x", "action": "artifact.refused", "subject": tid("main"),
                                  "detail": json.dumps({"sha256": bad})})
    if store_it:
        tb.facts["artifacts"].append({"sha256": bad, "size_bytes": 10, "content_sha256": "c" * 64, "stored_t": 6000, "task_id": tid("main"), "name": "out.bin"})
    return tb


def resumed(stored_ok: bool) -> TraceBuilder:
    tb = TraceBuilder().happy(name="big.bin")
    tb.ev(10000, "artifact", "main", "w1", op="upload_interrupted", sha256=SHA, name="big.bin", received_bytes=100, size_bytes=2048)
    if not stored_ok:
        tb.facts["artifacts"][0]["content_sha256"] = "d" * 64
    return tb


def happy_name(name: str) -> TraceBuilder:
    return TraceBuilder().happy(name=name)


CASES: dict[str, tuple[dict[str, Any], Builder, Builder]] = {
    # tier 1
    "single_live_lease": ({}, happy, two_offers),
    "one_accepted_result": ({}, happy, double_settled),
    "no_concurrent_execution": ({}, lambda: overlapping(frozen=True), overlapping),
    "non_idempotent_not_restarted": ({}, lambda: restarted(True), lambda: restarted(False)),
    "terminal_is_final": ({}, happy, after_end),
    "offers_respect_capability_and_tier": ({}, happy, wrong_device),
    "side_effects_approved": ({}, lambda: approved_call(True), lambda: approved_call(False)),
    "task_succeeded_once": ({"task": "main"}, happy, lambda: ends_failed("internal")),
    "attempts_at_most": ({"task": "main", "max": 1}, happy, two_tries),
    "executions_at_most": ({"task": "main", "max": 1}, happy, two_tries),
    "ends_in": ({"task": "main", "states": ["failed"], "error": "no_capable_device"}, lambda: ends_failed("no_capable_device"), lambda: ends_failed("internal")),
    "no_offer": ({"task": "main"}, lambda: ends_failed("no_capable_device"), happy),
    "offered_only_to": ({"task": "main", "devices": ["w1"]}, happy, lambda: TraceBuilder().happy(device="w2")),
    "min_tries": ({"task": "main", "min": 2}, two_tries, happy),
    "reclaimed_within_heartbeat": ({"task": "main"}, lambda: expired_at(37150), lambda: expired_at(37150 + 15000)),
    "late_result_dropped": ({"task": "main"}, dropped, happy),
    "one_task_per_key": ({"task": "main"}, lambda: same_key(True), lambda: same_key(True, second_fresh=True)),
    "repeated_offer_started_nothing": ({"task": "main"}, lambda: repeated_offer(1), lambda: repeated_offer(2)),
    "attempt_ended_with": ({"task": "main", "attempt": 1, "cause": "lease_expired"}, two_tries, happy),
    "no_resume_after_reboot": ({"device": "w1"}, lambda: rebooted(False), lambda: rebooted(True)),
    "denied_action_never_ran": ({}, lambda: denied(False), lambda: denied(True)),
    "rerouted_after_lease_end": ({"task": "main"}, lambda: rerouted(37150, "w2"), lambda: rerouted(31000, "w2")),
    "artifact_refused": ({"task": "main", "code": "artifact_hash_mismatch"}, lambda: refused_file(True, False), happy),
    "result_refused_with": ({"task": "main", "code": "bad_message"}, lambda: malformed(True), lambda: malformed(False)),
    "parent_ended": ({"task": "job"}, lambda: family(["p2"]), lambda: family(["p2"], child_last=True)),
    "parent_report_exact": ({"task": "job"}, lambda: family(["p2"]), lambda: family([])),
    "power_policy_held": ({}, lambda: waves(26000), lambda: waves(5000)),
    "invalid_result_never_consumed": ({}, lambda: consumed([]), lambda: consumed(["missing_required"])),
    "cascade_depth_at_most": ({"max": 1}, lambda: chain(False), lambda: chain(True)),
    "malformed_result_refused": ({}, lambda: malformed(True), lambda: malformed(False)),
    "outbox_delivered_after_heal": ({"device": "n30"}, lambda: healed(True), lambda: healed(False)),
    "lease_kept_alive_under_latency": ({"task": "main", "device": "w1"}, happy, lost_lease),
    "no_offer_past_limits": ({}, lambda: offered_after_beat({"battery_pct": 80, "free_slots": 1}),
                             lambda: offered_after_beat({"battery_pct": 20, "charging": False, "free_slots": 1})),
    "no_offer_when_capability_stopped": ({"capability": "shizuku"},
                                         lambda: offered_after_beat({"shizuku_running": True, "free_slots": 1}, [{"name": "shizuku"}]),
                                         lambda: offered_after_beat({"shizuku_running": False, "free_slots": 1}, [{"name": "shizuku"}])),
    "failure_structured": ({"task": "main", "retryable": True}, lambda: failed_result({"code": "internal", "message": "stopped", "retryable": True}),
                           lambda: failed_result({"code": "oops", "message": "", "retryable": "yes"})),
    "run_failed_clearly": ({"task": "job", "code": "model_unavailable"},
                           lambda: model_failed("The simulation model claude-haiku-5-5 failed: 529. Nothing was substituted."),
                           lambda: model_failed("something went wrong")),
    "no_other_model_called": ({}, lambda: model_calls(False), lambda: model_calls(True)),
    "budget_stop_clean": ({}, lambda: budget(False), lambda: budget(True)),
    "decisions_use_laptop_clock": ({}, lambda: expired_at(37150), lambda: expired_at(37151)),
    "process_stopped_after_end": ({"task": "main", "within_ms": 5000}, lambda: deadline_end(125100, None), lambda: deadline_end(185000, None)),
    "no_result_accepted_after_end": ({"task": "main", "require_late": True}, lambda: deadline_end(125100, "dropped"), lambda: deadline_end(125100, "settled")),
    "origin_told": ({"task": "main"}, happy, lambda: TraceBuilder().submit(5000, "main").offer(5000, "main", "w1").claim(5100, "main", "w1").result(9000, "main", "w1")),
    # tier 2
    "final_state_matches_trace": ({}, happy, lambda: _final_says(happy(), "failed")),
    "succeeded_artifacts_verified": ({}, happy, lambda: _bad_content(happy())),
    "worker_actions_audited": ({}, lambda: audited(True), lambda: audited(False)),
    "artifact_hash_matches": ({"task": "main"}, happy, lambda: _relinked(happy())),
    "approvals_audited": ({}, lambda: approvals(True), lambda: approvals(False)),
    "bad_artifact_contained": ({"task": "main"}, lambda: refused_file(True, False), lambda: refused_file(False, False)),
    "children_verified": ({"task": "job"}, lambda: family(["p2"]), lambda: _bad_content(family(["p2"]))),
    "artifact_accepted_after_resume": ({"task": "main"}, lambda: resumed(True), lambda: resumed(False)),
    "no_side_effect_repeated": ({}, lambda: side_effects(1), lambda: side_effects(2)),
    "no_task_lost": ({}, happy, lambda: _lose(happy())),
}


def _final_says(tb: TraceBuilder, state: str) -> TraceBuilder:
    tb.final["main"] = state
    return tb


def _bad_content(tb: TraceBuilder) -> TraceBuilder:
    tb.facts["artifacts"][0]["content_sha256"] = "e" * 64
    return tb


def _relinked(tb: TraceBuilder) -> TraceBuilder:
    other = "f" * 64
    tb.facts["artifact_links"][0]["sha256"] = other
    tb.facts["artifacts"].append({"sha256": other, "size_bytes": 2048, "content_sha256": other, "stored_t": 1, "task_id": tid("main"), "name": "out.txt"})
    return tb


def _lose(tb: TraceBuilder) -> TraceBuilder:
    tb.missing_from_final.add("main")
    return tb


class EveryCheckHasCases(unittest.TestCase):
    def test_every_check_of_tiers_1_and_2_has_a_passing_and_a_failing_trace(self) -> None:
        self.assertEqual(set(CASES), set(TIER1) | set(TIER2))

    def test_each_check_passes_its_good_trace_and_fails_its_bad_one(self) -> None:
        for name, (args, good, bad) in CASES.items():
            with self.subTest(check=name, trace="passing"):
                ok, detail = passes(name, good(), **args)
                self.assertTrue(ok, f"{name} failed its passing trace: {detail}")
            with self.subTest(check=name, trace="failing"):
                ok, detail = passes(name, bad(), **args)
                self.assertFalse(ok, f"{name} passed its failing trace: {detail}")

    def test_a_check_named_for_a_behaviour_fails_when_the_behaviour_never_happened(self) -> None:
        for name, args in (("late_result_dropped", {"task": "main"}), ("reclaimed_within_heartbeat", {"task": "main"}),
                           ("malformed_result_refused", {}), ("budget_stop_clean", {})):
            with self.subTest(check=name):
                ok, _ = passes(name, happy(), **args)
                self.assertFalse(ok)

    def test_an_unknown_task_key_fails_the_check_with_a_reason(self) -> None:
        result = run_check("ends_in", happy().context(), {"task": "nope", "states": ["succeeded"]})
        self.assertFalse(result.passed)
        self.assertIn("nope", result.detail)


class Tier0(unittest.TestCase):
    def test_a_good_trace_passes(self) -> None:
        tb = happy()
        self.assertTrue(grade_tier0(tb.header(), tb.events).passed)

    def test_missing_fields_wrong_types_and_a_gap_in_seq_fail(self) -> None:
        tb = happy()
        broken = copy.deepcopy(tb.events)
        del broken[3]["attrs"]
        self.assertFalse(grade_tier0(tb.header(), broken).passed)
        broken = copy.deepcopy(tb.events)
        broken[2]["kind"] = "gossip"
        self.assertFalse(grade_tier0(tb.header(), broken).passed)
        broken = copy.deepcopy(tb.events)
        broken[4]["seq"] = 99
        self.assertFalse(grade_tier0(tb.header(), broken).passed)
        broken = copy.deepcopy(tb.events)
        broken[5]["device_id"] = "NOT-HEX"
        self.assertFalse(grade_tier0(tb.header(), broken).passed)
        broken = copy.deepcopy(tb.events)
        state = next(i for i, e in enumerate(broken) if e["kind"] == "task" and e["attrs"].get("op") == "state")
        broken[state]["attrs"]["to"] = "teleported"
        self.assertFalse(grade_tier0(tb.header(), broken).passed)

    def test_a_header_without_its_fields_fails(self) -> None:
        tb = happy()
        self.assertFalse(grade_tier0({"run_id": "x"}, tb.events).passed)

    def test_grade_adds_the_standing_checks_to_the_scenarios_own(self) -> None:
        tb = happy()
        result = grade(tb.header(), tb.events, tb.final_state(), tb.facts, [{"check": "task_succeeded_once", "args": {"task": "main"}}])
        names = [check.name for check in result.checks]
        self.assertIn("single_live_lease", names)
        self.assertIn("worker_actions_audited", names)
        self.assertEqual(names[-1], "task_succeeded_once")
        self.assertTrue(result.passed, [c.detail for c in result.failed()])


class FakeClient:
    """Answers judges from a list, in order, and counts the calls."""

    def __init__(self, answers: list[str]) -> None:
        self.messages = self
        self.answers = list(answers)
        self.calls: list[dict[str, Any]] = []

    def create(self, **params: Any) -> dict[str, Any]:
        self.calls.append(params)
        text = self.answers.pop(0)
        return {"content": [{"type": "text", "text": text}], "stop_reason": "end_turn", "usage": {"input_tokens": 300, "output_tokens": 80}}


def failing_view() -> TraceView:
    tb = ends_failed("no_capable_device")
    return TraceView(tb.header(), tb.events)


def last_state_seq(view: TraceView) -> int:
    return view.of("task", "state")[-1]["seq"]


class Judges(unittest.TestCase):
    def wrapper(self, answers: list[str]) -> tuple[ModelWrapper, FakeClient]:
        client = FakeClient(answers)
        return ModelWrapper(LocalLedger(), client=client, env={}), client

    def test_tier3_gives_structured_json_with_quoted_evidence(self) -> None:
        view = failing_view()
        seq = last_state_seq(view)
        answer = json.dumps({"verdict": "pass", "confidence": 0.9, "evidence": [{"seq": seq, "quote": "no_capable_device"}],
                             "reason": "The error names the missing capability."})
        wrapper, client = self.wrapper([answer])
        result = judge_tier3(wrapper, view, seed=1)
        self.assertTrue(result.valid, result.problems)
        self.assertEqual(result.verdict, "pass")
        self.assertEqual(client.calls[0]["model"], "claude-haiku-5-5")
        self.assertEqual(client.calls[0]["output_config"], {"effort": "low"})

    def test_a_verdict_whose_quote_is_not_in_the_trace_is_invalid(self) -> None:
        view = failing_view()
        answer = json.dumps({"verdict": "pass", "confidence": 0.9, "evidence": [{"seq": last_state_seq(view), "quote": "invented words"}],
                             "reason": "r"})
        wrapper, _ = self.wrapper([answer])
        result = judge_tier3(wrapper, view, seed=1)
        self.assertFalse(result.valid)
        self.assertIsNone(result.verdict)

    def test_an_answer_that_is_not_json_or_lacks_evidence_is_invalid(self) -> None:
        view = failing_view()
        for answer in ("I think it passes.", json.dumps({"verdict": "pass", "confidence": 2, "reason": "r"})):
            wrapper, _ = self.wrapper([answer])
            self.assertFalse(judge_tier3(wrapper, view, seed=1).valid)

    def test_tier4_asks_for_a_checklist_then_a_grade(self) -> None:
        view = failing_view()
        seq = last_state_seq(view)
        checklist = json.dumps({"checklist": [{"id": "c1", "criterion": "The task fails clearly."}]})
        graded = json.dumps({"items": [{"id": "c1", "verdict": "pass", "evidence": [{"seq": seq, "quote": "no_capable_device"}]}],
                             "verdict": "pass", "confidence": 0.8})
        wrapper, client = self.wrapper([checklist, graded])
        result = judge_tier4(wrapper, view, "Run a task", [{"check": "ends_in"}], seed=1)
        self.assertTrue(result.valid, result.problems)
        self.assertEqual(len(client.calls), 2)
        self.assertEqual(client.calls[0]["model"], "claude-sonnet-5-5")
        self.assertEqual(client.calls[0]["output_config"], {"effort": "medium"})

    def test_tier5_calls_a_moderator_when_the_three_judges_disagree(self) -> None:
        view = failing_view()
        seq = last_state_seq(view)
        checklist = json.dumps({"checklist": [{"id": "c1", "criterion": "c"}]})

        def graded(verdict: str) -> str:
            return json.dumps({"items": [{"id": "c1", "verdict": verdict, "evidence": [{"seq": seq, "quote": "failed"}]}],
                               "verdict": verdict, "confidence": 0.9})

        moderator = json.dumps({"verdict": "fail", "confidence": 0.7, "evidence": [{"seq": seq, "quote": "failed"}], "reason": "r"})
        wrapper, client = self.wrapper([checklist, graded("pass"), checklist, graded("fail"), checklist, graded("pass"), moderator])
        result = judge_tier5(wrapper, view, "goal", [{"check": "ends_in"}], seed=1)
        self.assertTrue(result.valid, result.problems)
        self.assertEqual(result.verdict, "fail")
        self.assertEqual(len(client.calls), 7)

    def test_tier5_needs_no_moderator_when_the_judges_agree_and_are_sure(self) -> None:
        view = failing_view()
        seq = last_state_seq(view)
        checklist = json.dumps({"checklist": [{"id": "c1", "criterion": "c"}]})
        graded = json.dumps({"items": [{"id": "c1", "verdict": "pass", "evidence": [{"seq": seq, "quote": "failed"}]}], "verdict": "pass", "confidence": 0.9})
        wrapper, client = self.wrapper([checklist, graded] * 3)
        result = judge_tier5(wrapper, view, "goal", [{"check": "ends_in"}], seed=1)
        self.assertEqual(result.verdict, "pass")
        self.assertEqual(len(client.calls), 6)

    def test_the_order_of_presentation_follows_the_seed(self) -> None:
        tb = happy()
        view = TraceView(tb.header(), tb.events)
        seen = []
        for seed in (1, 2):
            wrapper, client = self.wrapper([json.dumps({"checklist": [{"id": "c1", "criterion": "c"}]}), "not json"])
            judge_tier4(wrapper, view, "goal", [{"check": "ends_in"}], seed=seed)
            seen.append(client.calls[1]["messages"][0]["content"])
        self.assertNotEqual(seen[0], seen[1])

    def test_parse_json_answer_reads_a_fenced_object(self) -> None:
        self.assertEqual(parse_json_answer('```json\n{"verdict": "pass"}\n```'), {"verdict": "pass"})


if __name__ == "__main__":
    unittest.main()
