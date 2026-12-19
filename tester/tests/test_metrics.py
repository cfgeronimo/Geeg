"""Metrics of section 9 that a deterministic run can work out, on small hand-written traces."""

from __future__ import annotations

import json
import unittest

from geeg_tester.graders import TraceView
from geeg_tester.metrics import _percentile, episode_score, fault_effects, pool, run_metrics
from geeg_tester.scenarios import parse_scenarios

from tests.support import TraceBuilder, tid


def scenario(tasks: list[dict]) -> object:
    raw = {"id": "m", "version": 1, "title": "t", "goal": "g", "required_capabilities": [], "devices": [{"name": "n30", "tier": "personal"}],
           "tasks": tasks, "faults": [], "invariants": [{"check": "no_task_lost"}], "budget_estimate": {"input_tokens": 0, "output_tokens": 0},
           "seeds": [1]}
    return parse_scenarios(json.dumps(raw))[0]


def fault(tb: TraceBuilder, t: int, key: str, fault_id: str = "f1") -> TraceBuilder:
    return tb.ev(t, "fault", key, "w1", fault_id=fault_id, category="worker", level="worker", what="crash", args={}, note="n",
                 tasks_hit=[tid(key)], devices_hit=["02" + "0" * 30], window_ms=None)


class Metrics(unittest.TestCase):
    def test_a_clean_run_has_full_rates_and_its_latency(self) -> None:
        tb = TraceBuilder().happy(name="out.txt")
        raw = run_metrics(scenario([{"key": "main"}]), tb.header(), tb.events, tb.final_state(), tb.facts, True)
        metrics = pool([raw])
        self.assertEqual(metrics["task_success_rate"], 1.0)
        self.assertEqual(metrics["episode_accuracy"], 1.0)
        self.assertEqual(metrics["routing_accuracy"], 1.0)
        self.assertEqual(metrics["artifact_integrity_rate"], 1.0)
        self.assertEqual(metrics["idempotency_violations"], 0)
        self.assertEqual(metrics["retries_per_task_max"], 1)
        self.assertEqual(metrics["latency_p50_ms"], 7250.0)
        self.assertIsNone(metrics["containment_rate"], "no fault was injected")
        self.assertEqual(metrics["cost_per_task_micros"], 0.0)

    def test_a_task_the_scenario_says_cannot_succeed_is_left_out_of_the_success_rate(self) -> None:
        tb = TraceBuilder().happy(name="out.txt")
        tb.submit(20000, "doomed").state(20000, "doomed", "queued", "failed", "no_capable_device", 0, {"code": "no_capable_device", "message": "m", "retryable": False})
        tasks = [{"key": "main"}, {"key": "doomed", "can_succeed": False}]
        raw = run_metrics(scenario(tasks), tb.header(), tb.events, tb.final_state(), tb.facts, True)
        self.assertEqual(pool([raw])["task_success_rate"], 1.0)
        raw = run_metrics(scenario([{"key": "main"}, {"key": "doomed"}]), tb.header(), tb.events, tb.final_state(), tb.facts, True)
        self.assertEqual(pool([raw])["task_success_rate"], 0.5)

    def test_a_fault_that_stays_inside_its_task_is_contained_and_detected(self) -> None:
        tb = TraceBuilder().submit(5000, "main").offer(5000, "main", "w1").claim(5100, "main", "w1")
        fault(tb, 9000, "main")
        tb.state(37150, "main", "running", "queued", "lease_expired", 1)
        effects = fault_effects(TraceView(tb.header(), tb.events))
        self.assertEqual(len(effects), 1)
        self.assertTrue(effects[0]["contained"])
        self.assertEqual(effects[0]["detected_after_ms"], 37150 - 9000)
        self.assertEqual(effects[0]["cascade_depth"], 1)

    def test_a_fault_whose_task_takes_a_dependent_down_is_not_contained(self) -> None:
        tb = TraceBuilder().submit(5000, "a").offer(5000, "a", "w1").claim(5100, "a", "w1")
        tb.submit(5000, "b", depends=["a"])
        fault(tb, 9000, "a")
        tb.result(10000, "a", "w1", outcome="failed", error={"code": "internal", "message": "m", "retryable": False})
        tb.state(10050, "b", "created", "failed", "dependency_failed", 0)
        effect = fault_effects(TraceView(tb.header(), tb.events))[0]
        self.assertFalse(effect["contained"])
        self.assertEqual(effect["tasks_reached"], ["a", "b"])

    def test_percentiles_and_episode_scores(self) -> None:
        self.assertEqual(_percentile([10, 20, 30, 40], 0.5), 25.0)
        self.assertIsNone(_percentile([], 0.5))
        self.assertEqual(episode_score({"tier0": {"passed": True}, "held": 3, "total": 4}), 0.75)
        self.assertEqual(episode_score({"tier0": {"passed": False}, "held": 4, "total": 4}), 0.0)


if __name__ == "__main__":
    unittest.main()
