"""Scenarios (`docs/HARNESS_PLAN.md`, section 4): one JSON object per line, loaded and checked.

Every scenario has the plan's fields: `id`, `version`, `title`, `goal`, `required_capabilities`,
`devices`, `faults`, `invariants`, `budget_estimate` and `seeds`. A scenario states invariants,
named checks with arguments, never expected output.

Optional fields say what the simulation plays:

- `tasks`: what is submitted (see `TASK_FIELDS`). `count: N` makes N tasks `key-1`..`key-N`. An
  `agent` task with a `fan_out` plans its children in the simulated agent runtime.
- `power`: true turns on the power policy for real phones (the owner's numbers).
- `horizon_ms`: the latest virtual time the run may reach (default 400,000).
- `owner`: what the owner decides for a blocked task: `{"blocked": "run_again"|"cancel"|"none",
  "after_ms": N}`.
- `budget`: `{"prespent_micros": N}`, money the run's simulated ledger has already spent.
- `laptop_restarts`: `[{"at_ms": N, "down_ms": M}]`.

A device's schedule (`crashes`, `hangs`, `offline` windows) becomes worker-level faults, so it
shows in the trace like any other fault.
"""

from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from .faults import FaultPlanError, parse_plan

REQUIRED_FIELDS: tuple[str, ...] = (
    "id", "version", "title", "goal", "required_capabilities", "devices", "faults", "invariants",
    "budget_estimate", "seeds",
)
OPTIONAL_FIELDS: tuple[str, ...] = (
    "tasks", "power", "horizon_ms", "owner", "budget", "laptop_restarts", "notes",
)
TIERS: tuple[str, ...] = ("local", "personal", "worker", "untrusted")
DEVICE_FIELDS: tuple[str, ...] = (
    "name", "tier", "role", "capabilities", "slots", "policy", "latency_ms", "run_ms",
    "bandwidth_bps", "max_artifact_bytes", "connect_at_ms", "offline", "battery_pct", "charging",
    "thermal_level", "storage_free_mb", "running", "clock_skew_ms", "clock_rate_ppm", "crashes",
    "hangs", "behaviour",
)
TASK_FIELDS: tuple[str, ...] = (
    "key", "count", "kind", "sensitivity", "task_class", "goal", "action", "args",
    "required_capabilities", "forbidden_capabilities", "idempotent", "priority", "deadline_s",
    "lease_ms", "retry", "submit_at", "submit_via", "depends_on", "parent", "run_ms", "artifacts",
    "required_names", "max_bytes", "approval", "outcome", "error", "summary", "can_succeed",
    "needs_running", "fan_out", "input_artifacts", "budget_max_seconds",
)
DEFAULT_HORIZON_MS = 400_000
DEFAULT_SUBMIT_AT = 5_000


class ScenarioError(ValueError):
    pass


@dataclass(frozen=True)
class Scenario:
    id: str
    version: int
    title: str
    goal: str
    required_capabilities: list[dict[str, Any]]
    devices: list[dict[str, Any]]
    faults: list[dict[str, Any]]
    invariants: list[dict[str, Any]]
    budget_estimate: dict[str, Any]
    seeds: list[int]
    tasks: list[dict[str, Any]] = field(default_factory=list)
    power: bool = False
    horizon_ms: int = DEFAULT_HORIZON_MS
    owner: dict[str, Any] = field(default_factory=dict)
    budget: dict[str, Any] = field(default_factory=dict)
    laptop_restarts: list[dict[str, Any]] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)

    def device(self, name: str) -> dict[str, Any]:
        for device in self.devices:
            if device["name"] == name:
                return device
        raise KeyError(name)

    def all_faults(self) -> list[dict[str, Any]]:
        """The fault plan plus the faults that the devices' schedules imply."""
        return list(self.faults) + device_schedule_faults(self.devices)


def _fail(scenario_id: str, message: str) -> ScenarioError:
    return ScenarioError(f"scenario '{scenario_id}': {message}")


def _check_range(value: Any) -> bool:
    return (
        isinstance(value, list)
        and len(value) == 2
        and all(isinstance(item, int) and not isinstance(item, bool) and item >= 0 for item in value)
        and value[0] <= value[1]
    )


def _check_capabilities(scenario_id: str, where: str, value: Any) -> None:
    if not isinstance(value, list):
        raise _fail(scenario_id, f"{where} is not a list of requirements")
    for item in value:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not item["name"]:
            raise _fail(scenario_id, f"{where} has a requirement without a name")
        if "min" in item and (isinstance(item["min"], bool) or not isinstance(item["min"], (int, float))):
            raise _fail(scenario_id, f"{where}: the minimum of '{item['name']}' is not a number")


def _check_device(scenario_id: str, device: Any, names: set[str]) -> None:
    if not isinstance(device, dict):
        raise _fail(scenario_id, "a device is not an object")
    name = device.get("name")
    if not isinstance(name, str) or not name:
        raise _fail(scenario_id, "a device has no name")
    if name in names:
        raise _fail(scenario_id, f"two devices are called '{name}'")
    names.add(name)
    unknown = sorted(set(device) - set(DEVICE_FIELDS))
    if unknown:
        raise _fail(scenario_id, f"device '{name}' has unknown fields: {', '.join(unknown)}")
    if device.get("tier") not in TIERS:
        raise _fail(scenario_id, f"device '{name}' has tier '{device.get('tier')}', not one of {', '.join(TIERS)}")
    capabilities = device.get("capabilities", {})
    if not isinstance(capabilities, dict) or not all(
        isinstance(k, str) and isinstance(v, (int, float)) and not isinstance(v, bool) for k, v in capabilities.items()
    ):
        raise _fail(scenario_id, f"device '{name}': capabilities map names to numbers")
    for key in ("latency_ms", "run_ms"):
        if key in device and not _check_range(device[key]):
            raise _fail(scenario_id, f"device '{name}': {key} is not [low, high] in milliseconds")
    for key in ("slots", "bandwidth_bps", "max_artifact_bytes", "connect_at_ms", "clock_skew_ms", "clock_rate_ppm"):
        if key in device and device[key] is not None and (not isinstance(device[key], int) or isinstance(device[key], bool)):
            raise _fail(scenario_id, f"device '{name}': {key} is not a whole number")
    if "clock_rate_ppm" in device and device["clock_rate_ppm"] <= 0:
        raise _fail(scenario_id, f"device '{name}': clock_rate_ppm must be above zero")
    for window in device.get("offline", []):
        if not _check_range(window):
            raise _fail(scenario_id, f"device '{name}': an offline window is not [from, to]")
    for crash in device.get("crashes", []):
        if not isinstance(crash, dict) or not isinstance(crash.get("at_ms"), int):
            raise _fail(scenario_id, f"device '{name}': a crash needs at_ms")
    for hang in device.get("hangs", []):
        if not isinstance(hang, dict) or not isinstance(hang.get("at_ms"), int) or not isinstance(hang.get("for_ms"), int):
            raise _fail(scenario_id, f"device '{name}': a hang needs at_ms and for_ms")
    policy = device.get("policy", {})
    if not isinstance(policy, dict):
        raise _fail(scenario_id, f"device '{name}': policy is not an object")


def _name_files(task: dict[str, Any]) -> dict[str, Any]:
    """`{key}` in a file name becomes the task's key, so that expanded tasks make files of their own."""
    key = task["key"]
    for artifact in task.get("artifacts", []):
        artifact["name"] = str(artifact["name"]).replace("{key}", key)
    if "required_names" in task:
        task["required_names"] = [str(name).replace("{key}", key) for name in task["required_names"]]
    return task


def expand_tasks(tasks: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Tasks with `count: N` become N tasks `key-1`..`key-N`."""
    out: list[dict[str, Any]] = []
    for task in tasks:
        count = task.get("count")
        if count is None:
            out.append(_name_files(copy.deepcopy(task)))
            continue
        for number in range(1, int(count) + 1):
            copy_of = copy.deepcopy(task)
            copy_of.pop("count", None)
            copy_of["key"] = f"{task['key']}-{number}"
            out.append(_name_files(copy_of))
    return out


def _check_task(scenario_id: str, task: Any, keys: set[str], devices: set[str], fan_out_child: bool = False) -> None:
    if not isinstance(task, dict):
        raise _fail(scenario_id, "a task is not an object")
    key = task.get("key")
    if not isinstance(key, str) or not key:
        raise _fail(scenario_id, "a task has no key")
    unknown = sorted(set(task) - set(TASK_FIELDS))
    if unknown:
        raise _fail(scenario_id, f"task '{key}' has unknown fields: {', '.join(unknown)}")
    if task.get("kind", "work") not in ("work", "agent"):
        raise _fail(scenario_id, f"task '{key}': kind is work or agent")
    if task.get("sensitivity", "work") not in ("work", "personal"):
        raise _fail(scenario_id, f"task '{key}': sensitivity is work or personal")
    if "required_capabilities" in task:
        _check_capabilities(scenario_id, f"task '{key}' required_capabilities", task["required_capabilities"])
    if task.get("outcome", "succeeded") not in ("succeeded", "failed"):
        raise _fail(scenario_id, f"task '{key}': outcome is succeeded or failed")
    if "run_ms" in task and not _check_range(task["run_ms"]):
        raise _fail(scenario_id, f"task '{key}': run_ms is not [low, high]")
    for artifact in task.get("artifacts", []):
        if not isinstance(artifact, dict) or not isinstance(artifact.get("name"), str) or not isinstance(artifact.get("size_bytes"), int):
            raise _fail(scenario_id, f"task '{key}': an artifact needs a name and size_bytes")
    approval = task.get("approval")
    if approval is not None:
        if not isinstance(approval, dict) or not isinstance(approval.get("tool"), str):
            raise _fail(scenario_id, f"task '{key}': an approval needs a tool")
        if approval.get("on_denial", "fail") not in ("fail", "route_elsewhere"):
            raise _fail(scenario_id, f"task '{key}': on_denial is fail or route_elsewhere")
        for answer in approval.get("answers", []):
            if answer not in ("approve", "deny"):
                raise _fail(scenario_id, f"task '{key}': an approval answer is approve or deny")
    via = task.get("submit_via", "n30")
    if via not in ("n30", "laptop", "parent"):
        raise _fail(scenario_id, f"task '{key}': submit_via is n30 or laptop")
    if via == "n30" and "n30" not in devices and not fan_out_child:
        raise _fail(scenario_id, f"task '{key}' is submitted by the N30, but no device is called n30")
    fan_out = task.get("fan_out")
    if fan_out is not None:
        if task.get("kind") != "agent":
            raise _fail(scenario_id, f"task '{key}': only an agent task plans a fan-out")
        children = fan_out.get("children") if isinstance(fan_out, dict) else None
        if not isinstance(children, list) or not children:
            raise _fail(scenario_id, f"task '{key}': fan_out needs children")
        for child in expand_tasks(children):
            _check_task(scenario_id, child, keys, devices, fan_out_child=True)
    if key in keys:
        raise _fail(scenario_id, f"two tasks have the key '{key}'")
    keys.add(key)


def device_schedule_faults(devices: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The worker-level faults a device's schedule implies, in a stable order."""
    out: list[dict[str, Any]] = []
    for device in devices:
        name = device["name"]
        for index, window in enumerate(device.get("offline", [])):
            out.append({
                "id": f"{name}-offline-{index + 1}", "category": "network", "level": "worker",
                "what": "partition", "where": {"device": name},
                "when": {"at_ms": window[0], "for_ms": window[1] - window[0]}, "args": {},
            })
        for index, crash in enumerate(device.get("crashes", [])):
            args = {}
            if crash.get("reboot_after_ms") is not None:
                args["reboot_after_ms"] = crash["reboot_after_ms"]
            out.append({
                "id": f"{name}-crash-{index + 1}", "category": "worker", "level": "worker",
                "what": "crash", "where": {"device": name}, "when": {"at_ms": crash["at_ms"]}, "args": args,
            })
        for index, hang in enumerate(device.get("hangs", [])):
            out.append({
                "id": f"{name}-hang-{index + 1}", "category": "worker", "level": "worker",
                "what": "hang", "where": {"device": name},
                "when": {"at_ms": hang["at_ms"], "for_ms": hang["for_ms"]}, "args": {},
            })
    return out


def validate_scenario(raw: Any, *, checks: set[str] | None = None) -> Scenario:
    """Checks one scenario and returns it. Raises ScenarioError with the reason."""
    if not isinstance(raw, dict):
        raise ScenarioError("a scenario is not a JSON object")
    scenario_id = raw.get("id")
    if not isinstance(scenario_id, str) or not scenario_id:
        raise ScenarioError("a scenario has no id")
    missing = [name for name in REQUIRED_FIELDS if name not in raw]
    if missing:
        raise _fail(scenario_id, f"missing fields: {', '.join(missing)}")
    unknown = sorted(set(raw) - set(REQUIRED_FIELDS) - set(OPTIONAL_FIELDS))
    if unknown:
        raise _fail(scenario_id, f"unknown fields: {', '.join(unknown)}")
    if not isinstance(raw["version"], int) or isinstance(raw["version"], bool) or raw["version"] < 1:
        raise _fail(scenario_id, "version is not a whole number from 1")
    for name in ("title", "goal"):
        if not isinstance(raw[name], str) or not raw[name].strip():
            raise _fail(scenario_id, f"{name} is not a non-empty string")
    _check_capabilities(scenario_id, "required_capabilities", raw["required_capabilities"])
    if not isinstance(raw["devices"], list) or not raw["devices"]:
        raise _fail(scenario_id, "devices is not a non-empty list")
    names: set[str] = set()
    for device in raw["devices"]:
        _check_device(scenario_id, device, names)
    tasks = expand_tasks(raw.get("tasks", []))
    keys: set[str] = set()
    for task in tasks:
        _check_task(scenario_id, task, keys, names)
    for task in tasks:
        for dependency in task.get("depends_on", []):
            if dependency not in keys:
                raise _fail(scenario_id, f"task '{task['key']}' depends on '{dependency}', which no task is")
    try:
        parse_plan(list(raw["faults"]) + device_schedule_faults(raw["devices"]))
    except FaultPlanError as error:
        raise _fail(scenario_id, str(error)) from None
    for entry in raw["faults"]:
        device = entry.get("where", {}).get("device")
        if device is not None and device not in names:
            raise _fail(scenario_id, f"fault '{entry.get('id')}' names the device '{device}', which is not in the scenario")
    if not isinstance(raw["invariants"], list) or not raw["invariants"]:
        raise _fail(scenario_id, "invariants is not a non-empty list")
    if checks is None:
        from .graders import known_checks  # noqa: PLC0415 - graders imports this module

        checks = known_checks()
    for invariant in raw["invariants"]:
        if not isinstance(invariant, dict) or not isinstance(invariant.get("check"), str):
            raise _fail(scenario_id, "an invariant needs a check name")
        if invariant["check"] not in checks:
            raise _fail(scenario_id, f"the check '{invariant['check']}' is not a known invariant")
        if not isinstance(invariant.get("args", {}), dict):
            raise _fail(scenario_id, f"the arguments of '{invariant['check']}' are not an object")
        if "expected" in invariant or "expected_output" in invariant:
            raise _fail(scenario_id, "an invariant names a check and its arguments, never expected output")
    budget = raw["budget_estimate"]
    if not isinstance(budget, dict) or not all(
        isinstance(budget.get(name), int) and budget.get(name) >= 0 for name in ("input_tokens", "output_tokens")
    ):
        raise _fail(scenario_id, "budget_estimate needs input_tokens and output_tokens")
    seeds = raw["seeds"]
    if not isinstance(seeds, list) or not seeds or not all(isinstance(s, int) and not isinstance(s, bool) for s in seeds):
        raise _fail(scenario_id, "seeds is not a non-empty list of whole numbers")
    if len(set(seeds)) != len(seeds):
        raise _fail(scenario_id, "a seed is listed twice")
    horizon = raw.get("horizon_ms", DEFAULT_HORIZON_MS)
    if not isinstance(horizon, int) or horizon <= 0:
        raise _fail(scenario_id, "horizon_ms is not a positive whole number")
    for restart in raw.get("laptop_restarts", []):
        if not isinstance(restart, dict) or not isinstance(restart.get("at_ms"), int) or not isinstance(restart.get("down_ms"), int):
            raise _fail(scenario_id, "a laptop restart needs at_ms and down_ms")
    return Scenario(
        id=scenario_id,
        version=raw["version"],
        title=raw["title"],
        goal=raw["goal"],
        required_capabilities=copy.deepcopy(raw["required_capabilities"]),
        devices=copy.deepcopy(raw["devices"]),
        faults=copy.deepcopy(raw["faults"]),
        invariants=copy.deepcopy(raw["invariants"]),
        budget_estimate=copy.deepcopy(budget),
        seeds=list(seeds),
        tasks=tasks,
        power=bool(raw.get("power", False)),
        horizon_ms=horizon,
        owner=copy.deepcopy(raw.get("owner", {})),
        budget=copy.deepcopy(raw.get("budget", {})),
        laptop_restarts=copy.deepcopy(raw.get("laptop_restarts", [])),
        raw=copy.deepcopy(raw),
    )


def parse_scenarios(text: str, *, checks: set[str] | None = None) -> list[Scenario]:
    scenarios: list[Scenario] = []
    seen: set[str] = set()
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            raw = json.loads(line)
        except json.JSONDecodeError as error:
            raise ScenarioError(f"line {number} is not JSON: {error}") from None
        scenario = validate_scenario(raw, checks=checks)
        if scenario.id in seen:
            raise ScenarioError(f"line {number}: the scenario id '{scenario.id}' is used twice")
        seen.add(scenario.id)
        scenarios.append(scenario)
    if not scenarios:
        raise ScenarioError("the scenario file has no scenarios")
    return scenarios


def load_scenarios(path: str | Path, *, checks: set[str] | None = None) -> list[Scenario]:
    return parse_scenarios(Path(path).read_text(encoding="utf-8"), checks=checks)


def set_digest(path: str | Path) -> str:
    """The SHA-256 of a scenario file, with line ends made `\\n` first."""
    data = Path(path).read_bytes().replace(b"\r\n", b"\n")
    return hashlib.sha256(data).hexdigest()
