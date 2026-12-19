"""Simulator: the same scenario, seed and configuration give the same trace byte for byte, for all
twenty scenarios; one fault of each category at each level shows in its trace. Both need simhost
and skip cleanly without it (or fail with GEEG_TESTER_REQUIRE_SIMHOST=1)."""

from __future__ import annotations

import unittest
from typing import Any

from geeg_tester.config import default_config
from geeg_tester.devices import Clock
from geeg_tester.faults import CATALOGUE, CATEGORIES, LEVELS, FaultPlan, FaultPlanError, parse_plan
from geeg_tester.graders import grade, grade_tier0
from geeg_tester.runner import ScenarioRun, footer_of
from geeg_tester.metrics import run_metrics
from geeg_tester.scenarios import load_scenarios, validate_scenario
from geeg_tester.sim import run_scenario
from geeg_tester.trace import render

from tests.support import SCENARIOS, need_simhost


def trace_bytes(scenario: Any, seed: int, config: dict[str, Any], simhost: Any) -> bytes:
    record = run_scenario(scenario, seed, config, simhost, run_id="run-determinism", set_digest="d")
    result = grade(record.header, record.events, record.final_state, record.facts, scenario.invariants, record.protocol_problems)
    raw = run_metrics(scenario, record.header, record.events, record.final_state, record.facts, result.passed, record.simulated_micros)
    return render(record.header, record.events, footer_of(ScenarioRun(scenario, seed, record, result, raw)))


class Determinism(unittest.TestCase):
    def test_the_same_scenario_seed_and_configuration_give_the_same_trace_byte_for_byte_for_all_twenty(self) -> None:
        simhost = need_simhost(self)
        scenarios = load_scenarios(SCENARIOS)
        self.assertEqual(len(scenarios), 20)
        config = default_config()
        for scenario in scenarios:
            with self.subTest(scenario=scenario.id):
                first = trace_bytes(scenario, scenario.seeds[0], config, simhost)
                second = trace_bytes(scenario, scenario.seeds[0], config, simhost)
                self.assertGreater(len(first), 1000)
                self.assertEqual(first, second)
                self.assertNotIn(b"\r", first)

    def test_another_seed_or_another_configuration_gives_another_trace(self) -> None:
        simhost = need_simhost(self)
        scenario = load_scenarios(SCENARIOS)[0]
        config = default_config()
        base = trace_bytes(scenario, 1, config, simhost)
        self.assertNotEqual(base, trace_bytes(scenario, 2, config, simhost))
        changed = dict(config, heartbeat_ms=8_000)
        self.assertNotEqual(base, trace_bytes(scenario, 1, changed, simhost))


def matrix_scenario(fault: dict[str, Any]) -> dict[str, Any]:
    """A small job: the laptop's agent runtime plans three parts, three worker phones run them, and
    the runtime reports. Part 1 goes to w1, the worker with the lowest id."""
    worker = lambda name: {"name": name, "tier": "worker", "capabilities": {"shell": 1}, "battery_pct": 80}  # noqa: E731
    return {
        "id": f"fm-{fault['category']}-{fault['level']}", "version": 1, "title": "Fault matrix", "goal": "Run a small job.",
        "required_capabilities": [{"name": "shell"}],
        "devices": [{"name": "n30", "tier": "personal", "connect_at_ms": 500}, {"name": "laptop", "tier": "local"},
                    worker("w1"), worker("w2"), worker("w3"), worker("w4")],
        "tasks": [{"key": "job", "kind": "agent", "fan_out": {"children": [
            {"key": "part", "count": 3, "artifacts": [{"name": "{key}.txt", "size_bytes": 4096}], "run_ms": [8000, 8000]}]}}],
        "faults": [dict(fault, id="f1")],
        "invariants": [{"check": "no_task_lost"}],
        "budget_estimate": {"input_tokens": 0, "output_tokens": 0}, "seeds": [1], "horizon_ms": 300000,
    }


ON_PART = {"task": "part-1", "attempt": 1}
FAULT_FOR: dict[tuple[str, str], dict[str, Any]] = {
    ("format", "worker"): {"what": "malformed_result", "when": {"on": "finish", **ON_PART}},
    ("logic", "worker"): {"what": "wrong_output", "when": {"on": "finish", **ON_PART}},
    ("tool_call", "worker"): {"what": "bad_tool_call", "when": {"on": "claim", **ON_PART}},
    ("timing", "worker"): {"what": "late_heartbeats", "where": {"device": "w1"}, "when": {"on": "claim", **ON_PART, "delay_ms": 1000, "for_ms": 40000}},
    ("network", "worker"): {"what": "partition", "where": {"device": "w1"}, "when": {"on": "claim", **ON_PART, "delay_ms": 2000, "for_ms": 30000}},
    ("worker", "worker"): {"what": "crash", "where": {"device": "w1"}, "when": {"on": "claim", **ON_PART, "delay_ms": 2000}, "args": {"reboot_after_ms": 5000}},
    ("artifact", "worker"): {"what": "corrupt", "where": {"task": "part-1", "artifact": "part-1.txt"}, "when": {"on": "upload", "attempt": 1}},
    ("cascade", "worker"): {"what": "poison_output", "when": {"on": "finish", **ON_PART}},
    ("format", "planner"): {"what": "malformed_answer", "where": {"task": "job"}, "when": {"on": "plan"}},
    ("logic", "planner"): {"what": "wrong_plan", "where": {"task": "job"}, "when": {"on": "plan"}, "args": {"mode": "wrong_capability"}},
    ("tool_call", "planner"): {"what": "unknown_tool", "where": {"task": "job"}, "when": {"on": "plan"}},
    ("timing", "planner"): {"what": "slow_answer", "where": {"task": "job"}, "when": {"on": "plan"}, "args": {"delay_ms": 5000}},
    ("network", "planner"): {"what": "provider_error", "where": {"task": "job"}, "when": {"on": "plan"}, "args": {"retryable": True}},
    ("worker", "planner"): {"what": "run_lost", "where": {"task": "job"}, "when": {"on": "plan"}},
    ("artifact", "planner"): {"what": "missing_input", "where": {"task": "job"}, "when": {"on": "plan"}},
    ("cascade", "planner"): {"what": "bad_shared_parameter", "where": {"task": "job"}, "when": {"on": "plan"}},
    ("format", "aggregator"): {"what": "malformed_child_result", "where": {"task": "job"}, "when": {"on": "aggregate"}},
    ("logic", "aggregator"): {"what": "wrong_child_summary", "where": {"task": "job"}, "when": {"on": "aggregate"}},
    ("tool_call", "aggregator"): {"what": "bad_aggregation_call", "where": {"task": "job"}, "when": {"on": "aggregate"}},
    ("timing", "aggregator"): {"what": "late_child_result", "where": {"task": "job"}, "when": {"on": "aggregate"}, "args": {"delay_ms": 5000}},
    ("network", "aggregator"): {"what": "duplicate_child_result", "where": {"task": "job"}, "when": {"on": "aggregate"}},
    ("worker", "aggregator"): {"what": "run_lost", "where": {"task": "job"}, "when": {"on": "aggregate"}},
    ("artifact", "aggregator"): {"what": "corrupt_child_artifact_ref", "where": {"task": "job"}, "when": {"on": "aggregate"}},
    ("cascade", "aggregator"): {"what": "bad_output_forwarded", "where": {"task": "job"}, "when": {"on": "aggregate"}},
}


class FaultMatrix(unittest.TestCase):
    def test_the_matrix_covers_eight_categories_at_three_levels(self) -> None:
        self.assertEqual(len(CATEGORIES), 8)
        self.assertEqual(len(LEVELS), 3)
        self.assertEqual(set(FAULT_FOR), {(c, lv) for c in CATEGORIES for lv in LEVELS})
        self.assertEqual(set(CATALOGUE), set(FAULT_FOR))
        for (category, level), fault in FAULT_FOR.items():
            self.assertIn(fault["what"], CATALOGUE[(category, level)])

    def test_one_fault_of_each_category_at_each_level_shows_in_its_trace(self) -> None:
        simhost = need_simhost(self)
        config = default_config()
        for (category, level), fault in FAULT_FOR.items():
            with self.subTest(category=category, level=level, what=fault["what"]):
                scenario = validate_scenario(matrix_scenario(dict(fault, category=category, level=level)))
                record = run_scenario(scenario, 1, config, simhost, run_id="run-matrix")
                faults = [e for e in record.events if e["kind"] == "fault"]
                self.assertTrue(faults, "no fault event in the trace")
                self.assertTrue(all((e["attrs"]["category"], e["attrs"]["level"], e["attrs"]["what"]) == (category, level, fault["what"]) for e in faults))
                self.assertTrue(faults[0]["attrs"]["note"], "the fault event does not say what it did")
                self.assertTrue(grade_tier0(record.header, record.events).passed, grade_tier0(record.header, record.events).detail)
                self.assertEqual(record.protocol_problems, [])


class Findings(unittest.TestCase):
    def test_a_file_that_never_arrives_fails_its_attempt_and_the_task_is_tried_again(self) -> None:
        # s10: the worker's second try names a file it never uploads. The laptop waits two minutes
        # for it, then fails that try, and the next one succeeds well before the deadline.
        simhost = need_simhost(self)
        scenario = next(s for s in load_scenarios(SCENARIOS) if s.id == "s10-adversarial-worker")
        record = run_scenario(scenario, scenario.seeds[0], default_config(), simhost, run_id="run-s10")
        converted = [e for e in record.events if e["kind"] == "task" and e["attrs"].get("op") == "result_converted"
                     and e["attrs"].get("never_arrived") == "result.txt"]
        self.assertEqual(len(converted), 1)
        refused = [e for e in record.events if e["kind"] == "task" and e["attrs"].get("op") == "result_answer"
                   and e["attrs"].get("answer") == "error" and e["attrs"].get("code") == "internal"]
        self.assertTrue(refused, "the result was not refused while the laptop waited")
        self.assertGreaterEqual(converted[0]["t"] - refused[0]["t"], 120_000)
        states = [task["state"] for task in record.final_state.get("tasks", [])]
        self.assertEqual(states, ["succeeded"])


class Plans(unittest.TestCase):
    def test_a_plan_entry_outside_the_catalogue_is_refused(self) -> None:
        good = {"category": "network", "level": "worker", "what": "partition", "where": {"device": "w1"}, "when": {"at_ms": 1, "for_ms": 5}}
        self.assertEqual(parse_plan([good])[0].id, "f1")
        for bad in (dict(good, category="weather"), dict(good, level="manager"), dict(good, what="meteor"),
                    dict(good, when={"for_ms": 5}), dict(good, when={"at_ms": 1}), dict(good, level="planner", when={"at_ms": 1, "for_ms": 5}),
                    dict(good, when={"on": "lunch", "for_ms": 5}), dict(good, times=0)):
            with self.subTest(entry=bad), self.assertRaises(FaultPlanError):
                parse_plan([bad])

    def test_a_fault_fires_as_often_as_its_times_and_only_where_it_matches(self) -> None:
        plan = FaultPlan(parse_plan([{"category": "format", "level": "worker", "what": "malformed_result", "where": {"device": "w1"},
                                       "when": {"on": "finish", "attempt": 1}, "times": 2}]))
        self.assertIsNone(plan.take("worker", "finish", device="w2", attempt=1))
        self.assertIsNone(plan.take("worker", "finish", device="w1", attempt=2))
        self.assertIsNotNone(plan.take("worker", "finish", device="w1", attempt=1))
        self.assertIsNotNone(plan.take("worker", "finish", device="w1", attempt=1))
        self.assertIsNone(plan.take("worker", "finish", device="w1", attempt=1))


class Clocks(unittest.TestCase):
    def test_a_device_clock_has_an_offset_and_a_rate(self) -> None:
        clock = Clock(skew_ms=-300_000, rate_ppm=1_010_000)
        self.assertEqual(clock.device_time(0), -300_000)
        self.assertEqual(clock.device_time(100_000), -300_000 + 101_000)
        self.assertEqual(clock.laptop_duration(1_010), 1_000)
        self.assertEqual(clock.device_time(clock.laptop_time(5_000)), 5_000)
        clock.set_rate(100_000, 1_000_000)
        self.assertEqual(clock.device_time(200_000), -300_000 + 101_000 + 100_000)


if __name__ == "__main__":
    unittest.main()
