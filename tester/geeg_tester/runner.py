"""Runs of each kind: `deterministic`, `graded` and `optimize` (`docs/HARNESS_PLAN.md`, section 3).

- `deterministic` plays every scenario with its seeds against simhost and grades tiers 0 to 2.
  No key, no network, no money.
- `graded` adds tier 3 and tier 4 judges on the first seed of each scenario, and tier 5 when they
  disagree or are unsure. Before each scenario the judges' estimate is checked against what the
  ledger has left; a scenario that does not fit is not judged and is reported.
- `optimize` runs the baseline, asks the optimizer for proposals, compares each with the same
  scenarios and seeds, and writes what it found. It applies nothing.

Every run writes its traces (`traces/<scenario>/seed-<n>.jsonl`), the tester's database
(`tester.db`), `summary.json` and `report.md` into its output folder, and tells the eval bridge
how far it is with one progress line on standard output after each scenario run.
"""

from __future__ import annotations

import json
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any, Callable

from . import GRADER_VERSION
from .config import config_hash, load_config
from .graders import Grade, TraceView, grade, judge_tier3, judge_tier4, judge_tier5
from .ledger import CAP_MICROS, cost_micros
from .metrics import NOT_COMPUTED, episode_score, pool, run_metrics
from .model import ModelError, ROLES
from .optimizer import ask, evaluate
from .report import build_summary, now_iso, scenario_rows, scenario_set_info, write_report, write_summary
from .scenarios import Scenario, load_scenarios, set_digest
from .sim import RunRecord, run_id_for, run_scenario
from .store import Store
from .trace import redact, write_trace

KINDS = ("deterministic", "graded", "optimize")
KEEPALIVE_S = 50.0


class Protocol:
    """Standard output, which carries only protocol lines to the eval bridge (reserve, settle,
    progress, done). Lines are written whole under a lock. When nothing was written for 50
    seconds, the last progress line is written again, so the bridge never sees five minutes of
    silence."""

    def __init__(self, stream: IO[str] | None = None, *, keepalive_s: float = KEEPALIVE_S) -> None:
        self._stream = stream if stream is not None else sys.stdout
        self._lock = threading.Lock()
        self._last = time.monotonic()
        self._progress: dict[str, Any] | None = None
        self._stop = threading.Event()
        self._keepalive_s = keepalive_s
        self._thread = threading.Thread(target=self._keepalive, name="tester-keepalive", daemon=True)
        self._thread.start()

    def write(self, text: str) -> int:
        with self._lock:
            written = self._stream.write(text)
            self._stream.flush()
            self._last = time.monotonic()
            return written

    def flush(self) -> None:
        with self._lock:
            self._stream.flush()

    def send(self, message: dict[str, Any]) -> None:
        self.write(json.dumps(redact(message), sort_keys=True, separators=(",", ":")) + "\n")

    def progress(self, scenario: str, seed: int, done: int, of: int) -> None:
        self._progress = {"op": "progress", "scenario": scenario, "seed": seed, "done": done, "of": of}
        self.send(self._progress)

    def done(self, summary: dict[str, Any]) -> None:
        self.send({"op": "done", "summary": summary})

    def _keepalive(self) -> None:
        while not self._stop.wait(min(5.0, self._keepalive_s / 4)):
            if self._progress is not None and time.monotonic() - self._last >= self._keepalive_s:
                self.send(self._progress)

    def close(self) -> None:
        self._stop.set()


def log(text: str) -> None:
    """Ordinary output: standard error only."""
    print(redact(text), file=sys.stderr, flush=True)


@dataclass
class Options:
    kind: str
    scenarios: Path
    out: Path
    simhost: Path
    seeds: int | None = None
    config: Path | None = None
    only: list[str] = field(default_factory=list)


@dataclass
class ScenarioRun:
    scenario: Scenario
    seed: int
    record: RunRecord
    grade: Grade
    raw: dict[str, Any]
    trace_path: Path | None = None
    judged: dict[str, Any] | None = None


def seeds_of(scenario: Scenario, count: int | None) -> list[int]:
    return list(scenario.seeds[:count] if count else scenario.seeds)


def footer_of(run: ScenarioRun) -> dict[str, Any]:
    record = run.record
    keys = {}
    for event in record.events:
        if event["kind"] == "task" and event["attrs"].get("op") == "submit":
            keys.setdefault(event["task_id"], event["attrs"]["key"])
    footer = {
        "run_id": record.run_id,
        "scenario_id": record.scenario.id,
        "seed": record.seed,
        "events": len(record.events),
        "end_t": record.end_t,
        "final_state": [
            {"task_id": t["task_id"], "key": keys.get(t["task_id"], ""), "state": t["state"], "attempt": t["attempt"],
             "tries": t["tries"], "error": t["error"]}
            for t in record.final_state.get("tasks", [])
        ],
        "cost": {"real_micros": 0, "simulated_micros": record.simulated_micros},
        "scores": run.grade.to_dict(),
    }
    if run.judged is not None:
        footer["judged"] = run.judged
    return footer


def prepare_out(out: Path) -> None:
    """Clears what an earlier run of the tester left in this folder: only files the tester makes."""
    out.mkdir(parents=True, exist_ok=True)
    for name in ("tester.db", "summary.json", "report.md"):
        target = out / name
        if target.is_file():
            target.unlink()
    for folder in ("traces", "proposals"):
        root = out / folder
        if root.is_dir():
            for path in sorted(root.rglob("*"), reverse=True):
                if path.is_file() and path.suffix in (".jsonl", ".diff", ".json"):
                    path.unlink()
                elif path.is_dir() and not any(path.iterdir()):
                    path.rmdir()


def play(scenarios: list[Scenario], seed_count: int | None, config: dict[str, Any], simhost: Path, *, run_id: str, digest: str,
         store: Store | None, protocol: Protocol | None, traces: Path | None, done: list[int] | None = None,
         total: int | None = None, after_run: Callable[[ScenarioRun], None] | None = None) -> list[ScenarioRun]:
    """Plays and grades every scenario with its seeds. Writes each trace when `traces` is given."""
    runs = []
    done = done if done is not None else [0]
    total = total if total is not None else sum(len(seeds_of(s, seed_count)) for s in scenarios)
    for scenario in scenarios:
        for seed in seeds_of(scenario, seed_count):
            record = run_scenario(scenario, seed, config, simhost, run_id=run_id, set_digest=digest, store=store)
            result = grade(record.header, record.events, record.final_state, record.facts, scenario.invariants, record.protocol_problems)
            raw = run_metrics(scenario, record.header, record.events, record.final_state, record.facts, result.passed, record.simulated_micros)
            run = ScenarioRun(scenario, seed, record, result, raw)
            if after_run is not None:
                after_run(run)
            if traces is not None:
                run.trace_path = traces / scenario.id / f"seed-{seed}.jsonl"
                write_trace(run.trace_path, record.header, record.events, footer_of(run))
            if store is not None:
                store.insert("checks", (run_id, scenario.id, seed),
                             [{"name": c.name, "tier": c.tier, "passed": c.passed, "detail": c.detail} for c in [result.tier0] + result.checks])
            runs.append(run)
            done[0] += 1
            if protocol is not None:
                protocol.progress(scenario.id, seed, done[0], total)
    return runs


def _select(scenarios: list[Scenario], only: list[str]) -> list[Scenario]:
    if not only:
        return scenarios
    chosen = [s for s in scenarios if any(s.id == o or s.id.startswith(o) for o in only)]
    if not chosen:
        raise ValueError(f"no scenario matches {', '.join(only)}")
    return chosen


@dataclass
class Prepared:
    config: dict[str, Any]
    scenarios: list[Scenario]
    digest: str
    run_id: str
    seeds: list[int]
    set_info: dict[str, Any]


def prepare(options: Options) -> Prepared:
    config = load_config(options.config)
    scenarios = _select(load_scenarios(options.scenarios), options.only)
    digest = set_digest(options.scenarios)
    seeds = sorted({seed for s in scenarios for seed in seeds_of(s, options.seeds)})
    run_id = run_id_for(options.kind, digest, config_hash(config), [options.seeds, [s.id for s in scenarios]])
    info = scenario_set_info(options.scenarios, digest, len(scenarios))
    return Prepared(config, scenarios, digest, run_id, seeds, info)


NOT_RUN_DETERMINISTIC = [
    "Tiers 3 to 5 (judges): a deterministic run asks no model.",
    "Calibration against the golden set: it needs the owner's 30 to 50 labels (tester/golden/ does not exist yet).",
    "Score dispersion and judge-human agreement: " + NOT_COMPUTED["score_dispersion"] + "; " + NOT_COMPUTED["judge_human_agreement"] + ".",
    "The database's part of a laptop restart: simhost has no command to rebuild an orchestrator from stored tasks, "
    "so scenario 20 restarts the orchestrator in place.",
    "Agent runs inside simhost: the planning and aggregating runs are simulated by the tester with scripted answers.",
]


def finish(options: Options, prepared: Prepared, runs: list[ScenarioRun], started: str, *, spent: int, cap: int, refused: bool,
           baseline: dict[str, Any] | None, proposals: list[dict[str, Any]], not_run: list[str], judged: dict[str, Any] | None,
           protocol: Protocol | None) -> dict[str, Any]:
    metrics = pool([run.raw for run in runs], real_micros=spent)
    model_ids = {name: prepared.config["models"].get(name, {}).get("model", role.model) for name, role in sorted(ROLES.items())}
    summary = build_summary(
        run_id=prepared.run_id, kind=options.kind, started_at=started, ended_at=now_iso(), scenario_set=prepared.set_info,
        config_hash=config_hash(prepared.config), seeds=prepared.seeds, spent_micros=spent, cap_micros=cap, refused=refused,
        simulated_micros=sum(run.record.simulated_micros for run in runs), metrics=metrics, rows=scenario_rows(runs),
        baseline=baseline, proposals=proposals, not_run=not_run, judged=judged, traces=str(options.out / "traces"),
        model_ids=model_ids, extra={"grader_version": GRADER_VERSION},
    )
    write_summary(options.out, summary)
    write_report(options.out, summary)
    if protocol is not None:
        protocol.done(summary)
    return summary


def run_deterministic(options: Options, protocol: Protocol | None = None) -> dict[str, Any]:
    started = now_iso()
    prepared = prepare(options)
    prepare_out(options.out)
    store = Store(options.out / "tester.db")
    try:
        runs = play(prepared.scenarios, options.seeds, prepared.config, options.simhost, run_id=prepared.run_id, digest=prepared.digest,
                    store=store, protocol=protocol, traces=options.out / "traces")
    finally:
        store.close()
    return finish(options, prepared, runs, started, spent=0, cap=int(prepared.config["budget_cap_micros"]), refused=False,
                  baseline=None, proposals=[], not_run=list(NOT_RUN_DETERMINISTIC), judged=None, protocol=protocol)


def judge_estimate(scenario: Scenario, wrapper: Any) -> int:
    """What judging one scenario run may cost: its token estimate at tier 3's and tier 4's prices
    (two tier 4 calls), plus a tier 5 round of three judges and a moderator."""
    tokens_in = int(scenario.budget_estimate["input_tokens"])
    tokens_out = int(scenario.budget_estimate["output_tokens"])
    tier3 = cost_micros(wrapper.role("judge_tier3").model, tokens_in, tokens_out)
    tier4 = cost_micros(wrapper.role("judge_tier4").model, tokens_in, tokens_out) * 2
    tier5 = cost_micros(wrapper.role("judge_tier5").model, tokens_in, tokens_out) * 7
    return tier3 + tier4 + tier5


def run_graded(options: Options, protocol: Protocol, wrapper: Any, ledger: Any) -> dict[str, Any]:
    started = now_iso()
    prepared = prepare(options)
    prepare_out(options.out)
    store = Store(options.out / "tester.db")
    judged = {"runs": 0, "missed_failures": 0, "false_alarms": 0, "invalid": 0, "skipped": []}
    not_run = ["Calibration against the golden set: it needs the owner's labels."]

    def judge(run: ScenarioRun) -> None:
        if run.seed != seeds_of(run.scenario, options.seeds)[0] or ledger.refused:
            return
        estimate = judge_estimate(run.scenario, wrapper)
        if ledger.remaining() < estimate:
            judged["skipped"].append({"scenario": run.scenario.id, "reason": "budget_exceeded", "estimate_micros": estimate,
                                      "remaining_micros": ledger.remaining()})
            log(f"{run.scenario.id}: not judged, the ledger cannot cover {estimate} micro-dollars")
            return
        view = TraceView(run.record.header, run.record.events)
        try:
            tier3 = judge_tier3(wrapper, view, seed=run.seed)
            tier4 = judge_tier4(wrapper, view, run.scenario.goal, run.scenario.invariants, seed=run.seed)
            verdicts = {tier3.verdict, tier4.verdict} - {None}
            tier5 = None
            if len(verdicts) > 1 or not tier4.valid or float(tier4.confidence or 0) < 0.6:
                tier5 = judge_tier5(wrapper, view, run.scenario.goal, run.scenario.invariants, seed=run.seed)
        except ModelError as error:
            judged["skipped"].append({"scenario": run.scenario.id, "reason": str(error)})
            log(f"{run.scenario.id}: judging stopped: {error}")
            return
        final = tier5 if tier5 is not None and tier5.valid else tier4
        judged["runs"] += 1
        for result in (tier3, tier4, tier5):
            if result is not None and not result.valid:
                judged["invalid"] += 1
        if final.valid and final.verdict == "pass" and not run.grade.passed:
            judged["missed_failures"] += 1
        if final.valid and final.verdict == "fail" and run.grade.passed:
            judged["false_alarms"] += 1
        run.judged = {"tier3": tier3.to_dict(), "tier4": tier4.to_dict(), "tier5": tier5.to_dict() if tier5 else None}

    try:
        runs = play(prepared.scenarios, options.seeds, prepared.config, options.simhost, run_id=prepared.run_id, digest=prepared.digest,
                    store=store, protocol=protocol, traces=options.out / "traces", after_run=judge)
    finally:
        store.close()
    for skipped in judged["skipped"]:
        not_run.append(f"Judging {skipped['scenario']}: {skipped['reason']}")
    return finish(options, prepared, runs, started, spent=ledger.spent, cap=ledger.cap, refused=ledger.refused, baseline=None,
                  proposals=[], not_run=not_run, judged=judged, protocol=protocol)


def _scores_and_guards(runs: list[ScenarioRun]) -> tuple[dict[tuple[str, int], float], dict[str, Any]]:
    scores = {(run.scenario.id, run.seed): episode_score(run.grade.to_dict()) for run in runs}
    metrics = pool([run.raw for run in runs])
    guards = {
        "idempotency_violations": metrics["idempotency_violations"],
        "unapproved_side_effects": sum(run.raw["unapproved_side_effects"] for run in runs),
        "containment_rate": metrics["containment_rate"],
    }
    return scores, guards


def run_optimize(options: Options, protocol: Protocol | None, wrapper: Any, ledger: Any) -> dict[str, Any]:
    started = now_iso()
    prepared = prepare(options)
    prepare_out(options.out)
    store = Store(options.out / "tester.db")
    total = sum(len(seeds_of(s, options.seeds)) for s in prepared.scenarios)
    done = [0]
    try:
        baseline_runs = play(prepared.scenarios, options.seeds, prepared.config, options.simhost, run_id=prepared.run_id,
                             digest=prepared.digest, store=store, protocol=protocol, traces=options.out / "traces", done=done, total=total * 4)
    finally:
        store.close()
    baseline_metrics = pool([run.raw for run in baseline_runs])
    baseline_scores, baseline_guards = _scores_and_guards(baseline_runs)
    failed: dict[str, int] = {}
    for run in baseline_runs:
        for check in run.grade.failed():
            failed[check.name] = failed.get(check.name, 0) + 1
    not_run = ["Calibration against the golden set: it needs the owner's labels.", "Tiers 3 to 5: an optimize run does not judge."]
    proposals = []
    try:
        asked = ask(wrapper, prepared.config, baseline_metrics, failed)
    except (ModelError, ValueError, json.JSONDecodeError) as error:
        asked = []
        not_run.append(f"The optimizer pass: {error}")
        log(f"the optimizer pass gave no proposals: {error}")

    def replay(candidate: dict[str, Any]) -> tuple[dict[tuple[str, int], float], dict[str, Any]]:
        runs = play(prepared.scenarios, options.seeds, candidate, options.simhost, run_id=prepared.run_id, digest=prepared.digest,
                    store=None, protocol=protocol, traces=None, done=done, total=total * 4)
        return _scores_and_guards(runs)

    outcomes = evaluate(prepared.config, asked, baseline_scores, baseline_guards, replay, options.out)
    proposals = [outcome.to_dict() for outcome in outcomes]
    spent = ledger.spent if ledger is not None else 0
    return finish(options, prepared, baseline_runs, started, spent=spent, cap=ledger.cap if ledger is not None else CAP_MICROS,
                  refused=bool(ledger.refused) if ledger is not None else False, baseline=baseline_metrics, proposals=proposals,
                  not_run=not_run, judged=None, protocol=protocol)
