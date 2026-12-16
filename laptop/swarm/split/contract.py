"""Swarm split: the shared contract every split module and every model follows (docs/SWARM_SPLIT_DESIGN.md).

Standard library only. Plain dicts on the wire (JSON), small helpers here to build and validate them, so any
model, device or later module can follow the same shapes:

    task.v1     what leaves the N30 (scrubbed, personal words replaced by slots P_1, P_2 ...)
    plan.v1     the planner's DAG of steps (1 to MAX_STEPS)
    subtask.v1  one step: kind, size class, inputs, template, output format, checks, votes, limits, retries
    result.v1   what an adapter returns for one call
    step state  what the orchestrator records per step (answers, votes, checks, verdict)

Nothing in this file talks to a model or a device.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

MAX_STEPS = 6                                   # MAX_PARTS in the laptop app's Jobs
LEVELS = (1, 2, 3, 4, 5)
ROUTES = ("SOLO_N30", "SOLO_LAPTOP", "SPLIT", "OUTSIDE")
SIZES = {"S": 1.0, "M": 2.0, "L": 4.0, "XL": 9.0}           # size class -> smallest model in billions
FORMATS = ("number", "short_text", "list", "json", "code", "verdict", "text")
KINDS = {                                        # kind -> smallest size class (learner.MIN_MODEL_B in spirit)
    "extract": "S", "classify": "S", "check": "S", "calc": "S", "summarize": "M", "research": "M",
    "draft": "M", "code": "M", "reason": "L", "plan": "L", "merge": "L",
}
CHECKS = ("hard", "format", "math", "dates", "exec", "checker", "votes")
PLANNERS = ("template", "L1", "helm", "outside", "fake")
SLOT = re.compile(r"\bP_\d+\b")
TEMPLATE_DIR = Path(__file__).resolve().parent.parent / "prompts" / "split"


class ContractError(ValueError):
    """A card, plan or step that breaks the contract. The message lists every problem found, joined by '; '."""


# ---------- task.v1 ----------
def card(goal: str, *, level: int, kind: str, route: str, deliverables: list[str] | None = None,
         input_types: list[str] | None = None, constraints: list[str] | None = None, needs_yes: list[str] | None = None,
         slots: dict | None = None, spoken: bool = False, budget_s: float = 300, outside_ok: bool = False,
         id: str = "", score: int = 0, width: int = 1) -> dict:
    c = {"card": "task.v1", "id": id, "level": level, "kind": kind, "route": route, "goal": goal,
         "deliverables": list(deliverables or []), "input_types": list(input_types or ["text"]),
         "constraints": list(constraints or []), "needs_yes": list(needs_yes or []),
         "personal_slots": sorted((slots or {}).keys()), "spoken": spoken, "budget_s": budget_s,
         "outside_ok": outside_ok, "score": score, "width": width}
    check_card(c)
    return c


def check_card(c: dict) -> None:
    bad = []
    if c.get("card") != "task.v1":
        bad.append("not a task.v1 card")
    if c.get("level") not in LEVELS:
        bad.append(f"level {c.get('level')!r} not 1-5")
    if c.get("route") not in ROUTES:
        bad.append(f"route {c.get('route')!r} unknown")
    if not str(c.get("goal") or "").strip():
        bad.append("empty goal")
    if bad:
        raise ContractError("; ".join(bad))


# ---------- subtask.v1 ----------
def step(id: str, kind: str, title: str, *, size: str | None = None, text: str = "", deps: list[str] | None = None,
         template: str = "generic.v1", vars: dict | None = None, format: str = "short_text", max_tokens: int = 300,
         schema: dict | None = None, lang: str | None = None, checks: list[str] | None = None,
         votes: dict | None = None, timeout_s: float = 90, retries: dict | None = None, code_able: bool = False,
         code: dict | None = None, priority: int = 1, est_out: int | None = None, ctx_tokens: int = 2048) -> dict:
    """A subtask.v1. `code` is for code_able steps: {"op": name of a codetools op, "args": {...}}."""
    s = {"id": id, "kind": kind, "size": size or KINDS.get(kind, "M"), "title": title,
         "inputs": {"text": text, "from": list(deps or [])},
         "template": template, "vars": dict(vars or {}),
         "output": {"format": format, "max_tokens": max_tokens, "schema": schema, "lang": lang},
         "checks": list(checks if checks is not None else default_checks(format)),
         "votes": dict(votes or {"start": 1, "max": 1, "lead": 1}),
         "limits": {"ctx_tokens": ctx_tokens, "thinking": False, "temperature": 0.2},
         "timeout_s": timeout_s, "retries": dict(retries or {"same": 0, "other": 1, "up": "L1"}),
         "deps": list(deps or []), "code_able": code_able, "code": code, "privacy": "work-only",
         "priority": priority, "est_tokens": {"out": est_out or max_tokens}}
    return s


def default_checks(fmt: str) -> list[str]:
    return {"number": ["hard", "format", "math"], "code": ["hard", "format", "exec"], "json": ["hard", "format"],
            "verdict": ["hard", "format"]}.get(fmt, ["hard", "format", "checker"])


def check_step(s: dict) -> list[str]:
    """Problems with one step (empty list: fine)."""
    bad = []
    sid = s.get("id") or "?"
    if not re.fullmatch(r"s\d{1,2}", str(s.get("id", ""))):
        bad.append(f"{sid}: id must look like s1")
    if s.get("kind") not in KINDS:
        bad.append(f"{sid}: kind {s.get('kind')!r} unknown")
    if s.get("size") not in SIZES:
        bad.append(f"{sid}: size {s.get('size')!r} not S/M/L/XL")
    out = s.get("output") or {}
    if out.get("format") not in FORMATS:
        bad.append(f"{sid}: output format {out.get('format')!r} unknown")
    if out.get("format") == "json" and not isinstance(out.get("schema"), dict):
        bad.append(f"{sid}: json output needs a schema")
    if not isinstance(out.get("max_tokens"), int) or not 1 <= out["max_tokens"] <= 2000:
        bad.append(f"{sid}: max_tokens must be 1-2000")
    if not s.get("checks"):
        bad.append(f"{sid}: no checks")
    elif any(c not in CHECKS and not str(c).startswith("exec") for c in s["checks"]):
        bad.append(f"{sid}: unknown check in {s['checks']}")
    v = s.get("votes") or {}
    if not (1 <= int(v.get("start", 1)) <= int(v.get("max", 1)) <= 5 and 1 <= int(v.get("lead", 1)) <= 3):
        bad.append(f"{sid}: votes must have 1 <= start <= max <= 5 and lead 1-3")
    if not 5 <= float(s.get("timeout_s") or 0) <= 900:
        bad.append(f"{sid}: timeout_s must be 5-900")
    if s.get("code_able") and not (s.get("code") or {}).get("op"):
        bad.append(f"{sid}: code_able step needs code.op")
    if not s.get("code_able") and not str(s.get("title") or "").strip():
        bad.append(f"{sid}: empty title")
    return bad


# ---------- plan.v1 ----------
def plan(job: str, goal: str, steps: list[dict], *, planner: str = "template", facts: list[str] | None = None,
         trap: str = "", merge_style: str = "answer", merge_tokens: int = 400, accept: list[str] | None = None,
         budget_s: float = 300) -> dict:
    return {"plan": "plan.v1", "job": job, "planner": planner, "goal": goal, "facts": list(facts or []),
            "trap": trap, "steps": steps,
            "merge": {"style": merge_style, "order": [s["id"] for s in steps], "max_tokens": merge_tokens,
                      "accept": list(accept or [])},
            "budget_s": budget_s}


def order(p: dict) -> list[str]:
    """Step ids in an order where every step comes after its deps. Raises ContractError on a cycle or a missing dep."""
    steps = {s["id"]: s for s in p.get("steps") or []}
    done, out, visiting = set(), [], set()

    def visit(i, path):
        if i in done:
            return
        if i in visiting:
            raise ContractError(f"cycle: {' -> '.join(path + [i])}")
        if i not in steps:
            raise ContractError(f"{path[-1] if path else '?'} depends on missing step {i}")
        visiting.add(i)
        for d in steps[i].get("deps") or []:
            visit(d, path + [i])
        visiting.discard(i)
        done.add(i)
        out.append(i)

    for i in steps:
        visit(i, [])
    return out


# ---------- result.v1 (what every adapter returns) ----------
def result(text: str, *, by: str, model: str = "", finish: str = "stop", tokens_in: int = 0, tokens_out: int = 0,
           seconds: float = 0.0, simulated: bool = False, cost: str = "free_local", error: str = "") -> dict:
    return {"result": "result.v1", "text": text or "", "by": by, "model": model, "finish": finish,
            "tokens_in": int(tokens_in), "tokens_out": int(tokens_out), "seconds": round(float(seconds), 2),
            "simulated": bool(simulated), "cost": cost, "error": error}


# ---------- prompt templates ----------
GENERIC = ("{title}\n\n{inputs}{format_rule}")
FORMAT_RULES = {
    "number": "Reply with only the number (digits, optional unit). No words before it.",
    "short_text": "Reply in at most two short sentences. No preamble.",
    "list": "Reply with one item per line, nothing else.",
    "json": "Reply with only JSON matching this schema: {schema}",
    "code": "Reply with only one {lang} code block. No explanation.",
    "verdict": 'Reply with only JSON: {{"verdict": "pass" or "fail", "reason": "one short reason"}}',
    "text": "Reply plainly. Keep it under {max_tokens} tokens.",
}


def load_template(name: str) -> str:
    f = TEMPLATE_DIR / f"{name}.txt"
    return f.read_text(encoding="utf-8") if f.exists() else GENERIC


def render(s: dict, dep_answers: dict[str, str] | None = None) -> str:
    """The step's prompt as plain text, the same for every model (adapters wrap it for their family).
    dep_answers: verified answers of the steps it depends on, by id."""
    out = s["output"]
    inputs = (s["inputs"].get("text") or "").strip()
    for d in s.get("deps") or []:
        a = (dep_answers or {}).get(d)
        if a is not None:
            inputs += f"\n\nResult of {d}:\n{a.strip()}"
    inputs = (inputs.strip() + "\n\n") if inputs.strip() else ""
    rule = FORMAT_RULES.get(out["format"], "").format(schema=json.dumps(out.get("schema")), lang=out.get("lang") or "python",
                                                      max_tokens=out.get("max_tokens"))
    vars = {"title": s["title"], "inputs": inputs, "format_rule": rule, **{k: v for k, v in (s.get("vars") or {}).items()}}
    try:
        return load_template(s.get("template") or "generic.v1").format(**vars).strip()
    except (KeyError, IndexError):
        return GENERIC.format(**vars).strip()


def slots_in(text: str) -> list[str]:
    return sorted(set(SLOT.findall(text or "")))
