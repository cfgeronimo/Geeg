"""A graded run through the tester's wrapper, with a fake client and the local ledger: the judges
are asked through the ledger, their verdicts land in the traces' footers and the summary, and a
scenario the ledger cannot cover is not judged and is reported."""

from __future__ import annotations

import io
import json
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from geeg_tester import runner
from geeg_tester.ledger import CAP_MICROS, LocalLedger
from geeg_tester.model import ModelError, ModelWrapper

from tests.support import SCENARIOS, need_simhost

LINE = re.compile(r"^(\d+): (.{12})", re.MULTILINE)


class QuotingJudge:
    """Answers like a careful judge: it quotes the first line it was shown."""

    def __init__(self) -> None:
        self.messages = self
        self.calls: list[dict[str, Any]] = []

    def create(self, **params: Any) -> dict[str, Any]:
        self.calls.append(params)
        system, prompt = params["system"], params["messages"][0]["content"]
        found = LINE.search(prompt)
        evidence = [{"seq": int(found.group(1)), "quote": found.group(2)}] if found else [{"seq": 0, "quote": "?"}]
        if "checklist of what must hold" in system:
            answer = {"checklist": [{"id": "c1", "criterion": "Every task ends as its policy says."}]}
        elif "grade a trace against a checklist" in system:
            answer = {"items": [{"id": "c1", "verdict": "pass", "evidence": evidence}], "verdict": "pass", "confidence": 0.9}
        else:
            answer = {"verdict": "pass", "confidence": 0.9, "evidence": evidence, "reason": "Clear."}
        return {"content": [{"type": "text", "text": json.dumps(answer)}], "stop_reason": "end_turn",
                "usage": {"input_tokens": len(prompt) // 4, "output_tokens": 120}}


def with_an_impossible_scenario(folder: Path) -> Path:
    """The set's first scenario, and a copy of s08 (two of eight parts fail, by design) held to a
    bound no run can meet: its failed parts give tier 3 something to judge, and it fails a check on
    every seed, whatever the system does."""
    lines = SCENARIOS.read_text(encoding="utf-8").splitlines()
    fan_out = next(json.loads(line) for line in lines if json.loads(line)["id"].startswith("s08"))
    impossible = dict(fan_out, id="s99-impossible", title="Partial failure, held to an impossible bound")
    impossible["invariants"] = [{"check": "attempts_at_most", "args": {"task": "job", "max": 0}}]
    path = folder / "v1-and-one.jsonl"
    path.write_text(lines[0] + "\n" + json.dumps(impossible) + "\n", encoding="utf-8")
    return path


class Graded(unittest.TestCase):
    def run_graded(self, ledger: LocalLedger, only: list[str]) -> tuple[dict[str, Any], QuotingJudge, Path, str]:
        simhost = need_simhost(self)
        client = QuotingJudge()
        wrapper = ModelWrapper(ledger, client=client, env={})
        folder = tempfile.mkdtemp()
        scenarios = with_an_impossible_scenario(Path(folder))
        out = Path(folder) / "out"
        stream = io.StringIO()
        protocol = runner.Protocol(stream)
        try:
            with mock.patch.object(runner, "log"):
                summary = runner.run_graded(runner.Options(kind="graded", scenarios=scenarios, out=out, simhost=simhost, seeds=2, only=only),
                                            protocol, wrapper, ledger)
        finally:
            protocol.close()
        return summary, client, out, stream.getvalue()

    def test_judges_are_asked_through_the_ledger_and_their_verdicts_are_kept(self) -> None:
        ledger = LocalLedger()
        summary, client, out, stdout = self.run_graded(ledger, ["s01", "s99"])
        self.assertEqual(summary["kind"], "graded")
        self.assertEqual(summary["judged"]["runs"], 2, summary["judged"])
        self.assertEqual(summary["judged"]["invalid"], 0)
        # s01 ends with nothing failed, so tier 3 has nothing to judge: 2 tier 4 calls; s99: 1 tier 3 and 2 tier 4.
        self.assertEqual(len(client.calls), 5)
        self.assertEqual([call["model"] for call in client.calls].count("claude-haiku-5-5"), 1)
        self.assertGreater(ledger.spent, 0)
        self.assertEqual(summary["spent_micros"], ledger.spent)
        # s99 fails a check while the judge said pass: a missed failure, counted apart from false alarms.
        self.assertEqual(summary["judged"]["missed_failures"], 1)
        self.assertEqual(summary["judged"]["false_alarms"], 0)
        footer = json.loads((out / "traces" / "s01-happy-path" / "seed-1.jsonl").read_text(encoding="ascii").splitlines()[-1])["footer"]
        self.assertTrue(footer["judged"]["tier3"]["valid"])
        self.assertEqual(footer["judged"]["tier4"]["verdict"], "pass")
        seed2 = json.loads((out / "traces" / "s01-happy-path" / "seed-2.jsonl").read_text(encoding="ascii").splitlines()[-1])["footer"]
        self.assertNotIn("judged", seed2, "only the first seed of a scenario is judged")
        ops = [json.loads(line)["op"] for line in stdout.splitlines()]
        self.assertEqual(ops, ["progress"] * 4 + ["done"])

    def test_a_scenario_the_ledger_cannot_cover_is_not_judged_and_is_reported(self) -> None:
        ledger = LocalLedger(prespent_micros=CAP_MICROS - 100)
        summary, client, _, _ = self.run_graded(ledger, ["s01"])
        self.assertEqual(client.calls, [])
        self.assertEqual(summary["judged"]["runs"], 0)
        self.assertEqual(summary["judged"]["skipped"][0]["reason"], "budget_exceeded")
        self.assertTrue(any("budget_exceeded" in item for item in summary["not_run"]))

    def test_without_the_sdk_a_real_call_is_refused_before_anything_is_reserved(self) -> None:
        import importlib.util

        if importlib.util.find_spec("anthropic") is not None:
            self.skipTest("the Anthropic SDK is installed for this Python")
        from geeg_tester.model import Secret

        ledger = LocalLedger()
        wrapper = ModelWrapper(ledger, key=Secret("sk-ant-" + "api03-" + "x" * 30), env={})
        with self.assertRaises(ModelError) as caught:
            wrapper.call("judge_tier3", system="s", prompt="p")
        self.assertIn("not installed", str(caught.exception))
        self.assertEqual(ledger.spent, 0)
        self.assertEqual(ledger.remaining(), CAP_MICROS)


if __name__ == "__main__":
    unittest.main()
