"""The command line: it refuses to start without GEEG_EVAL=1, a graded or optimize run stops without
the bridge or a key, and a deterministic run of all twenty scenarios through `__main__` produces
summary.json, the report and scores with no key in the environment."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from geeg_tester import runner
from geeg_tester.__main__ import main
from geeg_tester.report import FORMAT

from tests.support import SCENARIOS, TESTER, need_simhost

SUMMARY_KEYS = ("format", "version", "run_id", "kind", "started_at", "ended_at", "scenario_set", "config_hash", "seeds",
                "spent_micros", "cap_micros", "refused", "metrics", "scenarios", "baseline", "proposals")


def run_main(args: list[str], env: dict[str, str], stdin: str = "") -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.dict(os.environ, env, clear=False), mock.patch.object(sys, "stdin", io.StringIO(stdin)), \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(args)
    return code, out.getvalue(), err.getvalue()


class Refusals(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = tempfile.TemporaryDirectory()
        self.out = Path(self.folder.name) / "out"

    def tearDown(self) -> None:
        self.folder.cleanup()

    def args(self, kind: str, simhost: str | None = None) -> list[str]:
        return ["run", "--kind", kind, "--scenarios", str(SCENARIOS), "--out", str(self.out), "--simhost", simhost or sys.executable]

    def test_without_geeg_eval_nothing_runs(self) -> None:
        code, out, err = run_main(self.args("deterministic"), {"GEEG_EVAL": "0"})
        self.assertEqual(code, 2)
        self.assertIn("GEEG_EVAL=1", err)
        self.assertEqual(out, "")
        self.assertFalse(self.out.exists())

    def test_graded_and_optimize_runs_need_the_bridge(self) -> None:
        for kind in ("graded", "optimize"):
            with self.subTest(kind=kind):
                code, out, err = run_main(self.args(kind), {"GEEG_EVAL": "1", "GEEG_EVAL_BRIDGE": "0"})
                self.assertEqual(code, 2)
                self.assertIn("eval bridge", err)
                self.assertEqual(out, "")
                self.assertFalse(self.out.exists())

    def test_a_graded_run_with_the_bridge_but_no_key_stops_clearly(self) -> None:
        env = {"GEEG_EVAL": "1", "GEEG_EVAL_BRIDGE": "1", "ANTHROPIC_API_KEY": ""}
        code, out, err = run_main(self.args("graded"), env, stdin="")
        self.assertEqual(code, 2)
        self.assertIn("needs a key", err)
        self.assertEqual(out, "")

    def test_a_missing_simhost_or_a_bad_scenario_file_stops_before_running(self) -> None:
        code, _, err = run_main(self.args("deterministic", simhost=str(Path(self.folder.name) / "nope.exe")), {"GEEG_EVAL": "1"})
        self.assertEqual(code, 3)
        self.assertIn("geeg-simhost", err)
        bad = Path(self.folder.name) / "bad.jsonl"
        bad.write_text("{not json}\n", encoding="utf-8")
        args = self.args("deterministic")
        args[args.index("--scenarios") + 1] = str(bad)
        code, _, err = run_main(args, {"GEEG_EVAL": "1"})
        self.assertEqual(code, 2)
        self.assertIn("Cannot start", err)


class ProgressLines(unittest.TestCase):
    def test_progress_and_done_are_whole_json_lines_and_silence_brings_the_last_progress_again(self) -> None:
        import time

        stream = io.StringIO()
        protocol = runner.Protocol(stream, keepalive_s=0.2)
        try:
            protocol.progress("s01-happy-path", 1, 1, 20)
            time.sleep(0.6)
            protocol.done({"format": FORMAT})
        finally:
            protocol.close()
        lines = [json.loads(line) for line in stream.getvalue().splitlines()]
        self.assertGreaterEqual(len(lines), 3)
        self.assertEqual(lines[0], {"op": "progress", "scenario": "s01-happy-path", "seed": 1, "done": 1, "of": 20})
        self.assertEqual(lines[1], lines[0], "the last progress line was not sent again during the silence")
        self.assertEqual(lines[-1], {"op": "done", "summary": {"format": FORMAT}})


class DeterministicRun(unittest.TestCase):
    def test_all_twenty_scenarios_through_main_give_a_summary_a_report_and_scores_with_no_key(self) -> None:
        simhost = need_simhost(self)
        env = {name: value for name, value in os.environ.items() if not name.startswith("ANTHROPIC")}
        env["GEEG_EVAL"] = "1"
        env.pop("GEEG_EVAL_BRIDGE", None)
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "out"
            command = [sys.executable, "-E", "-s", "-m", "geeg_tester", "run", "--kind", "deterministic", "--scenarios", "scenarios/v1.jsonl",
                       "--out", str(out), "--simhost", str(simhost), "--seeds", "1"]
            done = subprocess.run(command, cwd=TESTER, env=env, capture_output=True, timeout=110,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            stdout, stderr = done.stdout.decode("ascii"), done.stderr.decode("utf-8", "replace")
            self.assertEqual(done.returncode, 0, stderr)
            # Standard output carries protocol lines only, each ending with a bare line feed.
            self.assertNotIn(b"\r", done.stdout)
            lines = [json.loads(line) for line in stdout.splitlines()]
            self.assertEqual([line["op"] for line in lines], ["progress"] * 20 + ["done"])
            self.assertEqual(lines[19], {"op": "progress", "scenario": "s20-laptop-restart", "seed": 1, "done": 20, "of": 20})
            self.assertIn("scenario runs held every check", stderr)
            summary = json.loads((out / "summary.json").read_text(encoding="ascii"))
            self.assertEqual(lines[-1]["summary"], summary)
            for key in SUMMARY_KEYS:
                self.assertIn(key, summary)
            self.assertEqual((summary["format"], summary["version"], summary["kind"]), (FORMAT, 1, "deterministic"))
            self.assertEqual((summary["spent_micros"], summary["cap_micros"], summary["refused"]), (0, 1_000_000, False))
            self.assertEqual(len(summary["scenarios"]), 20)
            self.assertTrue(all(row["runs"] == 1 for row in summary["scenarios"]))
            self.assertIsNone(summary["baseline"])
            self.assertEqual(summary["proposals"], [])
            self.assertIsNotNone(summary["metrics"]["episode_accuracy"])
            report = (out / "report.md").read_text(encoding="utf-8")
            self.assertIn("## Scenario results", report)
            self.assertIn("## Not run", report)
            for row in summary["scenarios"]:
                trace = out / "traces" / row["id"] / "seed-1.jsonl"
                footer = json.loads(trace.read_text(encoding="ascii").splitlines()[-1])["footer"]
                self.assertEqual(footer["scores"]["passed"], row["passed"] == 1)
                self.assertGreater(footer["scores"]["total"], 5)
            # The same traces again in this process (another hash seed): byte for byte.
            options = runner.Options(kind="deterministic", scenarios=TESTER / "scenarios" / "v1.jsonl", out=out, simhost=simhost, seeds=1)
            prepared = runner.prepare(options)
            self.assertEqual(prepared.run_id, summary["run_id"])
            chosen = [s for s in prepared.scenarios if s.id in ("s01-happy-path", "s11-partition-dns-latency", "s19-fan-out-mixed-capabilities")]
            again = Path(folder) / "again"
            runner.play(chosen, 1, prepared.config, simhost, run_id=prepared.run_id, digest=prepared.digest, store=None, protocol=None, traces=again)
            for scenario in chosen:
                with self.subTest(scenario=scenario.id):
                    self.assertEqual((again / scenario.id / "seed-1.jsonl").read_bytes(), (out / "traces" / scenario.id / "seed-1.jsonl").read_bytes())


if __name__ == "__main__":
    unittest.main()
