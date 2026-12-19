"""The optimizer applies nothing, refuses proposals out of bounds or on the owner's list, and
rejects a candidate whose interval includes zero or whose guards get worse."""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from geeg_tester import runner
from geeg_tester.config import config_hash, default_config, load_config, pretty
from geeg_tester.ledger import LocalLedger
from geeg_tester.model import ModelWrapper
from geeg_tester.optimizer import Proposal, candidate_config, check_proposal, decide, evaluate, parse_proposals

from tests.support import SCENARIOS, need_simhost


def proposal(**changes: Any) -> Proposal:
    return Proposal("p", changes, "because", "a risk")


class Bounds(unittest.TestCase):
    def test_a_change_inside_the_bounds_may_be_compared(self) -> None:
        self.assertEqual(check_proposal(default_config(), proposal(heartbeat_ms=8_000)), [])
        self.assertEqual(check_proposal(default_config(), proposal(max_tries=5, retry_wait_ms=1_000)), [])

    def test_a_change_outside_the_bounds_is_refused(self) -> None:
        for changes in ({"heartbeat_ms": 4_999}, {"heartbeat_ms": 60_001}, {"lease_ms": 400_000}, {"max_tries": 0},
                        {"retry_multiplier": 4}, {"routing_weight_battery": 1.5}, {"approval_expiry_ms": 60_000},
                        {"max_fan_out": 11}, {"subagent_depth": 3}, {"agent_runs_at_once": 5}, {"missed_heartbeats": 1},
                        {"heartbeat_ms": "fast"}, {"max_tries": 2.5}):
            with self.subTest(changes=changes):
                self.assertTrue(check_proposal(default_config(), proposal(**changes)))

    def test_a_lease_shorter_than_three_heartbeats_is_refused(self) -> None:
        reasons = check_proposal(default_config(), proposal(lease_ms=20_000))
        self.assertTrue(any("three heartbeat" in reason for reason in reasons), reasons)
        self.assertEqual(check_proposal(default_config(), proposal(lease_ms=20_000, heartbeat_ms=6_000)), [])

    def test_the_owners_settings_are_refused(self) -> None:
        for name, value in (("power", {"wave_size": 8}), ("models", {"optimizer": {"model": "claude-opus-5-5"}}), ("budget_cap_micros", 2_000_000),
                            ("grants", ["shell.run"]), ("tool_classes", {"shell.run": "read_only"}), ("approval_required", [])):
            with self.subTest(setting=name):
                reasons = check_proposal(default_config(), proposal(**{name: value}))
                self.assertTrue(any("owner" in reason for reason in reasons), reasons)

    def test_an_unknown_setting_and_an_empty_proposal_are_refused(self) -> None:
        self.assertTrue(check_proposal(default_config(), proposal(turbo=True)))
        self.assertTrue(check_proposal(default_config(), proposal()))

    def test_a_candidate_is_a_copy(self) -> None:
        config = default_config()
        before = config_hash(config)
        candidate = candidate_config(config, proposal(heartbeat_ms=8_000))
        self.assertEqual(candidate["heartbeat_ms"], 8_000)
        self.assertEqual(config_hash(config), before)

    def test_the_answer_is_read_as_at_most_three_proposals(self) -> None:
        text = json.dumps({"proposals": [{"title": f"t{i}", "changes": {"max_tries": 4}, "reason": "r", "risk": "k"} for i in range(5)]})
        self.assertEqual(len(parse_proposals(text)), 3)
        with self.assertRaises(ValueError):
            parse_proposals("no json here")


class Decisions(unittest.TestCase):
    pairs = [(f"s{i}", seed) for i in range(4) for seed in (1, 2, 3, 4, 5)]
    guards = {"idempotency_violations": 0, "unapproved_side_effects": 0, "containment_rate": 0.9}

    def test_a_clear_improvement_is_recommended(self) -> None:
        baseline = {pair: 0.8 for pair in self.pairs}
        candidate = {pair: 0.9 for pair in self.pairs}
        verdict, reasons, interval = decide(baseline, candidate, self.guards, self.guards)
        self.assertEqual(verdict, "recommended", reasons)
        self.assertAlmostEqual(interval.effect, 0.1)

    def test_an_interval_that_includes_zero_is_rejected(self) -> None:
        baseline = {pair: 0.8 for pair in self.pairs}
        verdict, reasons, _ = decide(baseline, dict(baseline), self.guards, self.guards)
        self.assertEqual(verdict, "rejected")
        self.assertIn("no measurable effect", reasons[0])
        noisy = {pair: 0.8 + (0.1 if index % 2 else -0.1) for index, pair in enumerate(self.pairs)}
        verdict, reasons, _ = decide(baseline, noisy, self.guards, self.guards)
        self.assertEqual(verdict, "rejected")

    def test_worse_guards_reject_a_candidate_whatever_else_improves(self) -> None:
        baseline = {pair: 0.5 for pair in self.pairs}
        candidate = {pair: 1.0 for pair in self.pairs}
        for name, value in (("idempotency_violations", 1), ("unapproved_side_effects", 2), ("containment_rate", 0.8)):
            with self.subTest(guard=name):
                verdict, reasons, _ = decide(baseline, candidate, self.guards, dict(self.guards, **{name: value}))
                self.assertEqual(verdict, "rejected", reasons)


class AppliesNothing(unittest.TestCase):
    def test_evaluate_writes_a_diff_a_reason_and_a_risk_and_changes_no_configuration(self) -> None:
        config = default_config()
        before = config_hash(config)
        replayed: list[dict[str, Any]] = []

        def replay(candidate: dict[str, Any]) -> tuple[dict[tuple[str, int], float], dict[str, Any]]:
            replayed.append(candidate)
            return {("s1", 1): 1.0, ("s1", 2): 1.0}, {"idempotency_violations": 0, "unapproved_side_effects": 0, "containment_rate": 1.0}

        proposals = [proposal(heartbeat_ms=8_000), proposal(heartbeat_ms=1), proposal(power={"wave_size": 9})]
        with tempfile.TemporaryDirectory() as folder:
            outcomes = evaluate(config, proposals, {("s1", 1): 0.5, ("s1", 2): 0.5},
                                {"idempotency_violations": 0, "unapproved_side_effects": 0, "containment_rate": 1.0}, replay, Path(folder))
            self.assertEqual(len(replayed), 1, "a refused proposal was compared")
            self.assertEqual([o.verdict for o in outcomes], ["recommended", "refused", "refused"])
            self.assertIn("heartbeat_ms", outcomes[0].diff)
            note = json.loads((Path(folder) / "proposals" / "proposal-1.json").read_text(encoding="utf-8"))
            self.assertEqual((note["reason"], note["risk"], note["applied"]), ("because", "a risk", False))
            self.assertTrue((Path(folder) / "proposals" / "proposal-1.diff").read_text(encoding="utf-8").startswith("--- a/config.json"))
        self.assertEqual(config_hash(config), before)

    def test_an_optimize_run_leaves_the_configuration_file_and_its_hash_unchanged(self) -> None:
        simhost = need_simhost(self)
        answer = json.dumps({"proposals": [
            {"title": "Faster heartbeats", "changes": {"heartbeat_ms": 8000}, "reason": "Reclaim sooner.", "risk": "More traffic."},
            {"title": "Too fast", "changes": {"heartbeat_ms": 1000}, "reason": "r", "risk": "k"},
            {"title": "Bigger waves", "changes": {"power": {"wave_size": 8}}, "reason": "r", "risk": "k"},
        ]})

        class Optimizer:
            def __init__(self) -> None:
                self.messages = self
                self.calls: list[dict[str, Any]] = []

            def create(self, **params: Any) -> dict[str, Any]:
                self.calls.append(params)
                return {"content": [{"type": "text", "text": answer}], "stop_reason": "end_turn", "usage": {"input_tokens": 2000, "output_tokens": 300}}

        with tempfile.TemporaryDirectory() as folder:
            config_path = Path(folder) / "config.json"
            config_path.write_text(pretty(default_config()), encoding="utf-8")
            file_before = hashlib.sha256(config_path.read_bytes()).hexdigest()
            hash_before = config_hash(load_config(config_path))
            client = Optimizer()
            ledger = LocalLedger()
            wrapper = ModelWrapper(ledger, client=client, env={})
            options = runner.Options(kind="optimize", scenarios=SCENARIOS, out=Path(folder) / "out", simhost=simhost, seeds=2,
                                     config=config_path, only=["s01", "s03", "s12"])
            summary = runner.run_optimize(options, None, wrapper, ledger)
            self.assertEqual(hashlib.sha256(config_path.read_bytes()).hexdigest(), file_before)
            self.assertEqual(config_hash(load_config(config_path)), hash_before)
            self.assertEqual(summary["config_hash"], hash_before)
            self.assertEqual(len(client.calls), 1)
            self.assertEqual(client.calls[0]["model"], "claude-fable-5-2")
            self.assertEqual(client.calls[0]["output_config"], {"effort": "high"})
            self.assertIsNotNone(summary["baseline"])
            verdicts = [p["verdict"] for p in summary["proposals"]]
            self.assertEqual(verdicts[1:], ["refused", "refused"])
            self.assertIn(verdicts[0], ("recommended", "rejected"))
            self.assertTrue(all(p["applied"] is False for p in summary["proposals"]))
            self.assertIsNotNone(summary["proposals"][0]["interval"])
            self.assertEqual(summary["proposals"][0]["interval"]["pairs"], 6)
            self.assertTrue((Path(folder) / "out" / "proposals" / "proposal-1.diff").is_file())
            self.assertTrue((Path(folder) / "out" / "summary.json").is_file())


if __name__ == "__main__":
    unittest.main()
