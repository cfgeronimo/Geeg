"""The configuration under test (`docs/HARNESS_PLAN.md`, section 12) and its hash.

A configuration is a plain JSON object: the tunable settings of section 12, each with a default
and bounds, plus the parts that belong to the owner (the power policy for real phones, tool
classes, grants, which actions need approval, the model for each role and the 1.00 USD cap). The
optimizer may propose changes to the tunable settings only, inside their bounds.

Where a setting acts in a simulated run:

- `orchestrator`: sent to `geeg-simhost` in its `config` command, so the real orchestrator uses
  it (heartbeat interval, lease length, the laptop's extra wait, missed heartbeats, tries, first
  wait and longest wait).
- `simulator`: applied by the tester's laptop shim or simulated agent runtime (approval expiry,
  largest fan-out, turn limit, agent runs at once).
- `none`: not used by anything a deterministic run exercises. The orchestrator always doubles
  the wait between tries, picks the least loaded device and has no routing weights; subagents
  are not simulated. A proposal to change one of these cannot show an effect in the simulator.

The hash is SHA-256 over the canonical JSON of the whole configuration (sorted keys, no spaces).
"""

from __future__ import annotations

import copy
import difflib
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Setting:
    name: str
    label: str
    default: Any
    low: Any
    high: Any
    unit: str
    acts_in: str  # "orchestrator", "simulator" or "none"
    note: str = ""


SETTINGS: tuple[Setting, ...] = (
    Setting("heartbeat_ms", "Heartbeat interval", 10_000, 5_000, 60_000, "ms", "orchestrator"),
    Setting(
        "lease_ms", "Lease length", 30_000, 15_000, 300_000, "ms", "orchestrator",
        "and at least three heartbeat intervals",
    ),
    Setting("lease_grace_ms", "Laptop's extra wait on a lease", 2_000, 1_000, 10_000, "ms", "orchestrator"),
    Setting(
        "missed_heartbeats", "Missed heartbeats before a device is offline", 3, 2, 6, "count",
        "orchestrator",
    ),
    Setting("max_tries", "Tries per task", 3, 1, 5, "count", "orchestrator"),
    Setting("retry_wait_ms", "First wait before a retry", 5_000, 1_000, 60_000, "ms", "orchestrator"),
    Setting(
        "retry_multiplier", "Wait multiplier", 2, 1, 3, "factor", "none",
        "the orchestrator always doubles the wait",
    ),
    Setting("retry_wait_max_ms", "Longest wait", 300_000, 60_000, 900_000, "ms", "orchestrator"),
    Setting(
        "routing_weight_load", "Routing weight: load", 1.0, 0.0, 1.0, "weight", "none",
        "the orchestrator picks the least loaded device; there are no weights",
    ),
    Setting(
        "routing_weight_battery", "Routing weight: battery", 0.0, 0.0, 1.0, "weight", "none",
        "not used by the orchestrator",
    ),
    Setting(
        "routing_weight_failures", "Routing weight: recent failures", 0.0, 0.0, 1.0, "weight",
        "none", "not used by the orchestrator",
    ),
    Setting("approval_expiry_ms", "Approval expiry", 900_000, 300_000, 3_600_000, "ms", "simulator"),
    Setting("max_fan_out", "Largest fan-out", 10, 1, 10, "children", "simulator"),
    Setting("agent_turn_limit", "Turn limit of an agent run", 30, 5, 100, "turns", "simulator"),
    Setting(
        "subagent_depth", "Subagent depth", 2, 1, 2, "levels", "none",
        "subagents are not simulated",
    ),
    Setting(
        "agent_runs_at_once", "Agent runs at once", 2, 1, 4, "runs", "simulator",
        "the slots of the laptop's agent runtime device",
    ),
)

SETTING_BY_NAME = {setting.name: setting for setting in SETTINGS}

# Versioned files: a change is proposed as a text diff, never applied here.
PROMPT_TEMPLATES = "prompt_templates"

# What only the owner may change (section 12, last paragraph).
OWNER_ONLY: tuple[str, ...] = (
    "power",
    "tool_classes",
    "grants",
    "approval_required",
    "models",
    "budget_cap_micros",
)

DEFAULT_MODELS: dict[str, dict[str, str]] = {
    "scenario_author": {"model": "claude-sonnet-5-5", "effort": "medium"},
    "simulation": {"model": "claude-haiku-5-5", "effort": "low"},
    "judge_tier3": {"model": "claude-haiku-5-5", "effort": "low"},
    "judge_tier4": {"model": "claude-sonnet-5-5", "effort": "medium"},
    "judge_tier5": {"model": "claude-sonnet-5-5", "effort": "medium"},
    "optimizer": {"model": "claude-fable-5-2", "effort": "high"},
}


def default_config() -> dict[str, Any]:
    """The defaults of section 12 and the owner's parts, as one JSON object."""
    config: dict[str, Any] = {setting.name: setting.default for setting in SETTINGS}
    config[PROMPT_TEMPLATES] = {"version": "v1"}
    config["power"] = {"wave_size": 3, "wave_gap_ms": 20_000, "battery_floor_pct": 40}
    config["tool_classes"] = {
        "files.delete": "side_effect",
        "files.write": "side_effect",
        "settings.write": "side_effect",
        "shell.run": "side_effect",
        "files.read": "read_only",
    }
    config["grants"] = []
    config["approval_required"] = ["side_effect"]
    config["models"] = copy.deepcopy(DEFAULT_MODELS)
    config["budget_cap_micros"] = 1_000_000
    return config


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def config_hash(config: dict[str, Any]) -> str:
    return hashlib.sha256(canonical_json(config).encode("ascii")).hexdigest()


def check_setting(name: str, value: Any) -> str | None:
    """Why this value is refused for this tunable setting, or None when it is inside its bounds."""
    setting = SETTING_BY_NAME.get(name)
    if setting is None:
        return f"'{name}' is not a setting of the configuration under test"
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return f"{setting.label} must be a number"
    if isinstance(setting.default, int) and not isinstance(setting.default, bool):
        if not isinstance(value, int) and not float(value).is_integer():
            return f"{setting.label} must be a whole number"
    if value < setting.low or value > setting.high:
        return f"{setting.label} must be from {setting.low} to {setting.high} {setting.unit}, not {value}"
    return None


def validate_config(config: dict[str, Any]) -> list[str]:
    """Every reason the configuration is not valid; empty when it is."""
    problems: list[str] = []
    for setting in SETTINGS:
        if setting.name not in config:
            problems.append(f"{setting.label} ('{setting.name}') is missing")
            continue
        problem = check_setting(setting.name, config[setting.name])
        if problem:
            problems.append(problem)
    if not problems and config["lease_ms"] < 3 * config["heartbeat_ms"]:
        problems.append(
            f"Lease length must be at least three heartbeat intervals: {config['lease_ms']} ms < "
            f"3 x {config['heartbeat_ms']} ms"
        )
    for name in OWNER_ONLY:
        if name not in config:
            problems.append(f"the owner's setting '{name}' is missing")
    known = {setting.name for setting in SETTINGS} | set(OWNER_ONLY) | {PROMPT_TEMPLATES}
    for name in sorted(config):
        if name not in known:
            problems.append(f"'{name}' is not part of the configuration")
    return problems


def load_config(path: str | Path | None) -> dict[str, Any]:
    """The configuration in a JSON file, or the defaults when no path is given. A file may name
    only some settings; the rest keep their defaults. Raises ValueError when it is not valid."""
    config = default_config()
    if path is not None:
        raw = Path(path).read_text(encoding="utf-8")
        given = json.loads(raw)
        if not isinstance(given, dict):
            raise ValueError("a configuration file holds one JSON object")
        config.update(given)
    problems = validate_config(config)
    if problems:
        raise ValueError("; ".join(problems))
    return config


def orchestrator_config(config: dict[str, Any], *, power: bool) -> dict[str, Any]:
    """The settings `geeg-simhost` takes in its `config` command (the orchestrator's `Config`).
    The power policy for real phones is the owner's; a scenario turns it on or off."""
    out: dict[str, Any] = {
        "lease_ms": int(config["lease_ms"]),
        "heartbeat_ms": int(config["heartbeat_ms"]),
        "lease_grace_ms": int(config["lease_grace_ms"]),
        "missed_heartbeats": int(config["missed_heartbeats"]),
        "max_tries": int(config["max_tries"]),
        "retry_wait_ms": int(config["retry_wait_ms"]),
        "retry_wait_max_ms": int(config["retry_wait_max_ms"]),
    }
    if power:
        policy = config["power"]
        out["power"] = {
            "wave_size": int(policy["wave_size"]),
            "wave_gap_ms": int(policy["wave_gap_ms"]),
            "battery_floor_pct": int(policy["battery_floor_pct"]),
        }
    return out


def pretty(config: dict[str, Any]) -> str:
    return json.dumps(config, sort_keys=True, indent=2, ensure_ascii=True) + "\n"


def diff(before: dict[str, Any], after: dict[str, Any], name: str = "config.json") -> str:
    """A unified diff of two configurations, as text."""
    lines = difflib.unified_diff(
        pretty(before).splitlines(keepends=True),
        pretty(after).splitlines(keepends=True),
        fromfile=f"a/{name}",
        tofile=f"b/{name}",
    )
    return "".join(lines)
