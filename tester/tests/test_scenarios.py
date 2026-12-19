"""Scenarios: the twenty of section 4, with the plan's fields, loaded and checked; and the
configuration under test with its hash."""

from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path

from geeg_tester.config import (
    OWNER_ONLY, SETTINGS, config_hash, default_config, diff, load_config, orchestrator_config, validate_config,
)
from geeg_tester.graders import known_checks
from geeg_tester.scenarios import REQUIRED_FIELDS, ScenarioError, load_scenarios, parse_scenarios, set_digest

from tests.support import SCENARIOS

PLAN = [
    "Happy path", "Capability mismatch", "Offline worker, lease expiry, reclaim", "Duplicate delivery", "Worker crash, hang or reboot",
    "Approval denied", "Artifact corrupted or cut short", "Partial failure: 2 of 8", "Cascade", "Adversarial worker",
    "Network partition, DNS failure, high latency", "Battery or heat limit", "Shizuku unavailable", "Model refusal, provider error, rate limit",
    "Budget exceeded mid-run", "Clock skew", "Large artifact near the limit", "Long-running task times out",
    "Fan-out to 8 workers with mixed capabilities", "Laptop restarts mid-run",
]


class TheSet(unittest.TestCase):
    def test_the_set_has_the_twenty_scenarios_of_section_4_in_order(self) -> None:
        scenarios = load_scenarios(SCENARIOS)
        self.assertEqual(len(scenarios), 20)
        for scenario, title in zip(scenarios, PLAN):
            self.assertTrue(scenario.title.startswith(title), (scenario.title, title))
        self.assertEqual(len({s.id for s in scenarios}), 20)

    def test_each_line_has_the_plans_fields_and_five_seeds(self) -> None:
        for line in SCENARIOS.read_text(encoding="utf-8").splitlines():
            raw = json.loads(line)
            with self.subTest(scenario=raw["id"]):
                for name in REQUIRED_FIELDS:
                    self.assertIn(name, raw)
                self.assertEqual(raw["seeds"], [1, 2, 3, 4, 5])
                self.assertTrue(raw["invariants"])

    def test_invariants_are_named_checks_with_arguments_never_expected_output(self) -> None:
        checks = known_checks()
        for scenario in load_scenarios(SCENARIOS):
            for invariant in scenario.invariants:
                self.assertEqual(set(invariant) - {"check", "args"}, set(), invariant)
                self.assertIn(invariant["check"], checks)

    def test_the_digest_ignores_line_ends(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            crlf = Path(folder) / "v9.jsonl"
            # From the text as written (git may have given the file either line end).
            lf = SCENARIOS.read_bytes().replace(b"\r\n", b"\n")
            crlf.write_bytes(lf.replace(b"\n", b"\r\n"))
            self.assertEqual(set_digest(crlf), set_digest(SCENARIOS))


class Checking(unittest.TestCase):
    def base(self) -> dict:
        return json.loads(SCENARIOS.read_text(encoding="utf-8").splitlines()[0])

    def refused(self, raw: dict) -> str:
        with self.assertRaises(ScenarioError) as caught:
            parse_scenarios(json.dumps(raw))
        return str(caught.exception)

    def test_a_missing_field_an_unknown_field_and_an_unknown_check_are_refused(self) -> None:
        raw = self.base()
        del raw["seeds"]
        self.assertIn("seeds", self.refused(raw))
        self.assertIn("unknown", self.refused(dict(self.base(), colour="blue")))
        raw = self.base()
        raw["invariants"] = [{"check": "everything_is_fine"}]
        self.assertIn("everything_is_fine", self.refused(raw))

    def test_an_invariant_with_expected_output_is_refused(self) -> None:
        raw = self.base()
        raw["invariants"] = [{"check": "origin_told", "args": {"task": "main"}, "expected": "Linux 4.4.302"}]
        self.assertIn("never expected output", self.refused(raw))

    def test_bad_devices_tasks_and_faults_are_refused(self) -> None:
        raw = self.base()
        raw["devices"][1]["tier"] = "boss"
        self.refused(raw)
        raw = self.base()
        raw["tasks"][0]["depends_on"] = ["ghost"]
        self.refused(raw)
        raw = self.base()
        raw["faults"] = [{"category": "network", "level": "worker", "what": "partition", "where": {"device": "w9"}, "when": {"at_ms": 1, "for_ms": 2}}]
        self.assertIn("w9", self.refused(raw))
        raw = self.base()
        raw["seeds"] = [1, 1]
        self.refused(raw)

    def test_a_count_makes_numbered_tasks_with_files_of_their_own(self) -> None:
        raw = self.base()
        raw["tasks"] = [{"key": "part", "count": 3, "artifacts": [{"name": "{key}.txt", "size_bytes": 10}]}]
        scenario = parse_scenarios(json.dumps(raw))[0]
        self.assertEqual([t["key"] for t in scenario.tasks], ["part-1", "part-2", "part-3"])
        self.assertEqual(scenario.tasks[2]["artifacts"][0]["name"], "part-3.txt")

    def test_a_devices_schedule_becomes_faults(self) -> None:
        raw = self.base()
        raw["devices"][1]["crashes"] = [{"at_ms": 9000, "reboot_after_ms": 1000}]
        raw["devices"][1]["offline"] = [[20000, 30000]]
        scenario = parse_scenarios(json.dumps(raw))[0]
        whats = [fault["what"] for fault in scenario.all_faults()]
        self.assertEqual(whats, ["partition", "crash"])


class Configuration(unittest.TestCase):
    def test_the_defaults_are_section_12s_and_valid(self) -> None:
        config = default_config()
        self.assertEqual(validate_config(config), [])
        self.assertEqual({s.name: s.default for s in SETTINGS}["lease_ms"], 30_000)
        self.assertEqual(config["budget_cap_micros"], 1_000_000)
        for name in OWNER_ONLY:
            self.assertIn(name, config)

    def test_the_hash_is_stable_and_follows_every_change(self) -> None:
        self.assertEqual(config_hash(default_config()), config_hash(default_config()))
        changed = default_config()
        changed["max_tries"] = 4
        self.assertNotEqual(config_hash(changed), config_hash(default_config()))
        self.assertRegex(config_hash(changed), r"^[0-9a-f]{64}$")

    def test_a_configuration_file_may_name_some_settings(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "c.json"
            path.write_text(json.dumps({"max_tries": 5}), encoding="utf-8")
            self.assertEqual(load_config(path)["max_tries"], 5)
            path.write_text(json.dumps({"max_tries": 9}), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_config(path)

    def test_simhost_receives_the_orchestrators_settings_and_the_power_policy_only_when_asked(self) -> None:
        config = default_config()
        self.assertNotIn("power", orchestrator_config(config, power=False))
        self.assertEqual(orchestrator_config(config, power=True)["power"], {"wave_size": 3, "wave_gap_ms": 20000, "battery_floor_pct": 40})
        self.assertEqual(set(orchestrator_config(config, power=False)),
                         {"lease_ms", "heartbeat_ms", "lease_grace_ms", "missed_heartbeats", "max_tries", "retry_wait_ms", "retry_wait_max_ms"})

    def test_diff_shows_the_change(self) -> None:
        after = copy.deepcopy(default_config())
        after["heartbeat_ms"] = 8000
        text = diff(default_config(), after)
        self.assertIn('-  "heartbeat_ms": 10000,', text)
        self.assertIn('+  "heartbeat_ms": 8000,', text)


if __name__ == "__main__":
    unittest.main()
