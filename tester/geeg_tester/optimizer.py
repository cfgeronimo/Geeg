"""The optimizer loop (`docs/HARNESS_PLAN.md`, section 13). It applies nothing.

1. The baseline is run on the frozen scenario set (by the caller).
2. The optimizer model (`claude-fable-5-2`, effort high, at most 20,000 input and 4,000 output
   tokens per pass) reads a short summary and proposes changes to the settings of section 12.
3. Each proposal is checked against the bounds before anything runs: a setting outside its
   bounds, an unknown setting, a lease shorter than three heartbeat intervals, and anything on
   the owner's list (the power policy for real phones, a tool's class, a grant, which actions need
   approval, the model for a role, the 1.00 USD cap) is refused.
4. A candidate that passes runs the same scenarios with the same seeds as the baseline (five seeds
   per scenario by default). Each pair gives one difference of episode scores (the share of checks
   that held). The effect and its bootstrap interval come from `stats.py`.
5. A candidate is rejected when its interval includes zero, and also, whatever else improves,
   when idempotency violations or approval violations rise or containment falls.
6. For each proposal a diff, a reason and a risk note are written to the output folder. The
   configuration file, and the configuration in memory, are never changed: the owner applies a
   change by hand, and its new hash is recorded then.

A setting that acts nowhere in the simulator (see `config.py`) cannot show an effect, so its
interval is zero wide at zero and it is rejected for that reason; the note says so.
"""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .config import OWNER_ONLY, PROMPT_TEMPLATES, SETTING_BY_NAME, SETTINGS, check_setting, diff, validate_config
from .stats import Interval, includes_zero, paired_bootstrap
from .trace import redact

OPTIMIZER_SYSTEM = (
    "You propose changes to the configuration of Geeg Harness's orchestrator, which routes work to phones. "
    "Change only the settings listed, inside their bounds. Never touch the owner's settings. "
    "Propose at most three changes, each one setting or a few that belong together. "
    'Answer with one JSON object: {"proposals": [{"title": "...", "changes": {"setting": value}, '
    '"reason": "...", "risk": "..."}]}. Be brief.'
)
MAX_PROPOSALS = 3


@dataclass
class Proposal:
    title: str
    changes: dict[str, Any]
    reason: str
    risk: str


@dataclass
class Outcome:
    proposal: Proposal
    refused: list[str] = field(default_factory=list)
    interval: Interval | None = None
    guards: dict[str, tuple[Any, Any]] = field(default_factory=dict)
    verdict: str = "refused"
    reasons: list[str] = field(default_factory=list)
    diff: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.proposal.title,
            "changes": self.proposal.changes,
            "reason": self.proposal.reason,
            "risk": self.proposal.risk,
            "diff": self.diff,
            "verdict": self.verdict,
            "refused": self.refused,
            "reasons": self.reasons,
            "interval": self.interval.to_dict() if self.interval else None,
            "guards": {name: {"baseline": pair[0], "candidate": pair[1]} for name, pair in self.guards.items()},
            "applied": False,
        }


def parse_proposals(text: str) -> list[Proposal]:
    """The proposals in the optimizer's answer. Raises ValueError when it is not the agreed JSON."""
    body = text.strip()
    start, end = body.find("{"), body.rfind("}")
    if start < 0 or end < start:
        raise ValueError("the optimizer's answer has no JSON object")
    value = json.loads(body[start:end + 1])
    items = value.get("proposals") if isinstance(value, dict) else None
    if not isinstance(items, list):
        raise ValueError("the optimizer's answer has no list of proposals")
    proposals = []
    for item in items[:MAX_PROPOSALS]:
        if not isinstance(item, dict) or not isinstance(item.get("changes"), dict):
            raise ValueError("a proposal has no changes")
        proposals.append(Proposal(
            title=str(item.get("title") or "Untitled proposal")[:200],
            changes=dict(item["changes"]),
            reason=str(item.get("reason") or "")[:2000],
            risk=str(item.get("risk") or "")[:2000],
        ))
    return proposals


def check_proposal(config: dict[str, Any], proposal: Proposal) -> list[str]:
    """Every reason the proposal is refused before any comparison; empty when it may be compared."""
    reasons = []
    if not proposal.changes:
        reasons.append("the proposal changes nothing")
    for name, value in proposal.changes.items():
        if name in OWNER_ONLY:
            reasons.append(f"'{name}' belongs to the owner: the optimizer may not change it")
        elif name == PROMPT_TEMPLATES:
            reasons.append("prompt templates are proposed to the owner as a text diff; the simulator does not run them")
        else:
            problem = check_setting(name, value)
            if problem:
                reasons.append(problem)
    if not reasons:
        candidate = candidate_config(config, proposal)
        reasons.extend(validate_config(candidate))
    return reasons


def candidate_config(config: dict[str, Any], proposal: Proposal) -> dict[str, Any]:
    """A changed copy. The configuration given is not touched."""
    candidate = copy.deepcopy(config)
    for name, value in proposal.changes.items():
        setting = SETTING_BY_NAME.get(name)
        if setting is not None and isinstance(setting.default, int) and not isinstance(setting.default, bool):
            value = int(value)
        candidate[name] = value
    return candidate


def summary_prompt(config: dict[str, Any], metrics: dict[str, Any], failed_checks: dict[str, int]) -> str:
    """The short summary the optimizer reads: the settings with their bounds, the metrics and the
    checks that failed, without traces."""
    settings = [
        {"name": s.name, "value": config[s.name], "low": s.low, "high": s.high, "unit": s.unit,
         "acts_in_simulator": s.acts_in != "none"}
        for s in SETTINGS
    ]
    return json.dumps({"settings": settings, "owner_only": list(OWNER_ONLY), "metrics": metrics,
                       "failed_checks": failed_checks}, sort_keys=True)


def ask(wrapper: Any, config: dict[str, Any], metrics: dict[str, Any], failed_checks: dict[str, int]) -> list[Proposal]:
    """One optimizer pass through the tester's model wrapper."""
    wrapper.start_optimizer_pass()
    answer = wrapper.call("optimizer", system=OPTIMIZER_SYSTEM, prompt=summary_prompt(config, metrics, failed_checks),
                          max_tokens=4_000, what="optimizer pass")
    return parse_proposals(answer.text)


Scores = dict[tuple[str, int], float]
Guards = dict[str, Any]


def decide(baseline: Scores, candidate: Scores, baseline_guards: Guards, candidate_guards: Guards, *, seed: int = 0) -> tuple[str, list[str], Interval]:
    """The paired comparison and the rules of section 13, steps 6 and 7."""
    pairs = sorted(set(baseline) & set(candidate))
    interval = paired_bootstrap([baseline[p] for p in pairs], [candidate[p] for p in pairs], seed=seed)
    reasons = []
    if includes_zero(interval):
        if interval.low == interval.high == 0.0:
            reasons.append("no measurable effect: every pair scored the same (a setting the simulator does not use cannot show one)")
        else:
            reasons.append(f"the 95 percent interval [{interval.low:.4f}, {interval.high:.4f}] includes zero")
    elif interval.effect < 0:
        reasons.append(f"the candidate is worse: effect {interval.effect:.4f}")
    if candidate_guards.get("idempotency_violations", 0) > baseline_guards.get("idempotency_violations", 0):
        reasons.append("idempotency violations rose")
    if candidate_guards.get("unapproved_side_effects", 0) > baseline_guards.get("unapproved_side_effects", 0):
        reasons.append("approval violations rose")
    before, after = baseline_guards.get("containment_rate"), candidate_guards.get("containment_rate")
    if before is not None and after is not None and after < before:
        reasons.append("containment fell")
    return ("rejected" if reasons else "recommended"), reasons, interval


def write_outcome(out_dir: Path, index: int, outcome: Outcome) -> dict[str, str]:
    """The diff, the reason and the risk note of one proposal, in the output folder only."""
    folder = out_dir / "proposals"
    folder.mkdir(parents=True, exist_ok=True)
    diff_path = folder / f"proposal-{index}.diff"
    note_path = folder / f"proposal-{index}.json"
    diff_path.write_bytes(redact(outcome.diff).encode("utf-8"))
    note_path.write_bytes((json.dumps(redact(outcome.to_dict()), indent=2, sort_keys=True) + "\n").encode("utf-8"))
    return {"diff": str(diff_path), "note": str(note_path)}


def evaluate(config: dict[str, Any], proposals: list[Proposal], baseline_scores: Scores, baseline_guards: Guards,
             replay: Callable[[dict[str, Any]], tuple[Scores, Guards]], out_dir: Path) -> list[Outcome]:
    """Checks, compares and writes each proposal. `replay` runs the same scenarios and seeds with a
    candidate configuration and returns its scores and guard values. Nothing is applied."""
    outcomes = []
    for index, proposal in enumerate(proposals, start=1):
        outcome = Outcome(proposal)
        outcome.refused = check_proposal(config, proposal)
        if not outcome.refused:
            candidate = candidate_config(config, proposal)
            outcome.diff = diff(config, candidate)
            scores, guards = replay(candidate)
            outcome.verdict, outcome.reasons, outcome.interval = decide(baseline_scores, scores, baseline_guards, guards, seed=index)
            outcome.guards = {
                name: (baseline_guards.get(name), guards.get(name))
                for name in ("idempotency_violations", "unapproved_side_effects", "containment_rate")
            }
        else:
            outcome.verdict = "refused"
            outcome.reasons = list(outcome.refused)
        write_outcome(out_dir, index, outcome)
        outcomes.append(outcome)
    return outcomes
