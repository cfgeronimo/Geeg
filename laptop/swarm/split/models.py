"""Claude models for Geeg's test loop and dev tasks: one table of ids, prices and request rules, our role picks,
and the test subjects the loop rotates (cfg's order of Dec 16). Standard library only.

    MODELS[id] -> {"short", "family", "in", "out", "efforts", "default_effort", "thinking", "note"}
    price(model) -> (USD in, USD out) per 1M tokens         cost_usd(model, tokens_in, tokens_out, batch=False)
    effort_for(model, effort) -> the effort to send, or None when the model takes no effort setting
    role(name, path=None) -> {"model", "effort"}           roles(path=None) -> every role, overrides applied
    SUBJECTS: the eight models rotated as test subjects (the laptop stand-in and the helm; the phone stand-ins once
              free Groq runs out)

Request rules every caller keeps (claudeapi sends these as given):
- No temperature / top_p / top_k on any model (API version 2026-10-21 refuses them).
- Fable 5.2: thinking is always on; depth is set with effort only.
- Opus 5.5: thinking can't be turned off; its default effort is medium, so we always send it.
- Haiku 4.5 takes no effort setting (effort_for returns None there).

Role overrides: C:\\Geeg\\split\\roles.json (GEEG_ROLES, or GEEG_ROOT\\split\\roles.json; or pass path), e.g.
    {"top_judge": {"model": "claude-fable-5-2", "effort": "low"}, "log_triage": "claude-haiku-4-5"}
A broken file or an unknown model is ignored for that role (the built-in pick stays).
"""
from __future__ import annotations

import json
import os
from pathlib import Path

EFFORTS = ("low", "medium", "high", "xhigh", "max")

# USD per 1M tokens (input, output). Batches are half price; cache reads about 0.1x input.
MODELS: dict[str, dict] = {
    "claude-fable-5-2": {"short": "fable_5_2", "family": "claude-fable", "in": 8.0, "out": 40.0,
                         "efforts": EFFORTS, "default_effort": "high", "thinking": "always",
                         "note": "most capable; thinking always on, set depth with effort"},
    "claude-opus-5-5": {"short": "opus_5_5", "family": "claude-opus", "in": 4.0, "out": 20.0,
                        "efforts": EFFORTS, "default_effort": "medium", "thinking": "always",
                        "note": "current Opus; thinking can't be disabled; default effort medium"},
    "claude-opus-4-8": {"short": "opus_4_8", "family": "claude-opus", "in": 5.0, "out": 25.0,
                        "efforts": EFFORTS, "default_effort": "high", "thinking": "off_unless_asked",
                        "note": "previous Opus"},
    "claude-sonnet-5-5": {"short": "sonnet_5_5", "family": "claude-sonnet", "in": 2.0, "out": 10.0,
                          "efforts": EFFORTS, "default_effort": "high", "thinking": "adaptive",
                          "note": "current Sonnet"},
    "claude-sonnet-5": {"short": "sonnet_5", "family": "claude-sonnet", "in": 2.0, "out": 10.0,
                        "efforts": EFFORTS, "default_effort": "high", "thinking": "adaptive",
                        "note": "previous Sonnet"},
    "claude-sonnet-4-6": {"short": "sonnet_4_6", "family": "claude-sonnet", "in": 3.0, "out": 15.0,
                          "efforts": ("low", "medium", "high", "max"), "default_effort": "high",
                          "thinking": "off_unless_asked", "note": "older Sonnet"},
    "claude-haiku-5-5": {"short": "haiku_5_5", "family": "claude-haiku", "in": 0.10, "out": 0.50,
                         "efforts": EFFORTS, "default_effort": "medium", "thinking": "adaptive",
                         "note": "current Haiku"},
    "claude-haiku-4-5": {"short": "haiku_4_5", "family": "claude-haiku", "in": 1.0, "out": 5.0,
                         "efforts": (), "default_effort": None, "thinking": "off_unless_asked",
                         "note": "older Haiku; takes no effort setting"},
}
UNKNOWN_PRICE = (10.0, 50.0)       # a model not in the table is priced as the dearest, so estimates stay on the safe side

# Our picks (cfg's order of Dec 16). effort None: the model's own default (or none).
# cfg Dec 16 19:52Z: test as cheap as possible, then 19:58Z: "Grading should be the most expensive along side
# testing development." So the models under test stay cheap (Groq first, then Haiku: see ROTATION and the subject
# profiles), while grading and test development (planning batches, writing cases, tuning prompts) use the top
# models. Every role can be changed in roles.json.
ROLES: dict[str, dict] = {
    "next_batch_planner": {"model": "claude-fable-5-2", "effort": "medium"},
    "case_writer": {"model": "claude-fable-5-2", "effort": "medium"},
    "prompt_tuner": {"model": "claude-fable-5-2", "effort": "medium"},
    "helm_planner": {"model": "claude-opus-5-5", "effort": "low"},        # arm C's planner (part of what is tested)
    "top_judge": {"model": "claude-fable-5-2", "effort": "medium"},       # levels 4-5, escalations, the 1-in-10 audit
    "safety_judge": {"model": "claude-fable-5-2", "effort": "medium"},    # must-pass and safety answers
    "cheap_judge": {"model": "claude-opus-5-5", "effort": "low"},         # the routine answers
    "l1_standin": {"model": "claude-haiku-5-5", "effort": None},           # the laptop 9B while l1.off is there
    "log_triage": {"model": "claude-haiku-5-5", "effort": None},
    "test_agent": {"model": "claude-opus-5-5", "effort": "medium"},        # the built-in testing agent's chat
    "test_agent_planner": {"model": "claude-fable-5-2", "effort": "medium"},   # its "plan the next batches" asks
    # the rotating pool's reassess after each pool batch (split/taskpool.py): one short JSON call on a compact
    # summary (ids and counts only), so the cheapest model at low effort (cfg 22:06Z: tokens as low as possible)
    "pool_reassess": {"model": "claude-haiku-5-5", "effort": "low"},
}

SUBJECTS: tuple[str, ...] = tuple(MODELS)       # all eight have a subject profile
# The models the always-on loop rotates through as subjects. Cheapest only by default (cfg 19:52Z); roles.json
# {"rotation": [...]} widens it again.
ROTATION: tuple[str, ...] = ("claude-haiku-5-5",)


def rotation(path=None) -> tuple:
    r = _overrides(path).get("rotation")
    if isinstance(r, list):
        ok = tuple(m for m in r if m in MODELS)
        if ok:
            return ok
    return ROTATION


def short(model: str) -> str:
    return MODELS[model]["short"]


def by_short(name: str) -> str:
    """'opus_5_5' -> 'claude-opus-5-5'."""
    for k, m in MODELS.items():
        if m["short"] == name:
            return k
    raise KeyError(f"no model with short name {name!r}")


def subject_profile(model: str) -> str:
    """The adapters.json profile of this test subject: subject_<short>. The laptop model (L1) and the helm are the
    subject; the worker phones (V1-V3) and the X1 checker are chains, free Groq first and Claude after (cfg's rule:
    test with Groq until it runs out, then Claude)."""
    return f"subject_{short(model)}"


def price(model: str | None) -> tuple[float, float]:
    m = MODELS.get(model or "")
    return (m["in"], m["out"]) if m else UNKNOWN_PRICE


def cost_usd(model: str | None, tokens_in: float, tokens_out: float, batch: bool = False) -> float:
    if not model:
        return 0.0
    pin, pout = price(model)
    return (tokens_in * pin + tokens_out * pout) / 1e6 * (0.5 if batch else 1.0)


def effort_for(model: str, effort: str | None) -> str | None:
    """The effort to send to this model: None when it takes none (Haiku 4.5) or none was asked; an effort the
    model lacks (xhigh on Sonnet 4.6) steps down to the nearest it has."""
    m = MODELS.get(model)
    if not effort:
        return None
    if m is None:
        return effort if effort in EFFORTS else None
    if not m["efforts"]:
        return None
    if effort in m["efforts"]:
        return effort
    i = EFFORTS.index(effort) if effort in EFFORTS else 0
    lower = [e for e in m["efforts"] if EFFORTS.index(e) <= i]
    return lower[-1] if lower else m["efforts"][0]


def roles_path(path=None) -> Path:
    if path:
        return Path(path)
    if os.environ.get("GEEG_ROLES"):
        return Path(os.environ["GEEG_ROLES"])
    return Path(os.environ.get("GEEG_ROOT", r"C:\Geeg")) / "split" / "roles.json"


def _overrides(path=None) -> dict:
    try:
        d = json.loads(roles_path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def _apply(base: dict, o) -> dict:
    if isinstance(o, str):
        o = {"model": o}
    if not isinstance(o, dict):
        return dict(base)
    out = dict(base)
    if o.get("model") in MODELS:
        out["model"] = o["model"]
        if "effort" not in o:
            out["effort"] = effort_for(out["model"], base.get("effort"))
    if "effort" in o and (o["effort"] is None or o["effort"] in EFFORTS):
        out["effort"] = o["effort"]
    out["effort"] = effort_for(out["model"], out.get("effort"))
    return out


def role(name: str, path=None) -> dict:
    """{"model", "effort"} for one role, with roles.json applied. Unknown role: KeyError."""
    if name not in ROLES:
        raise KeyError(f"unknown role {name!r}; one of {sorted(ROLES)}")
    return _apply(ROLES[name], _overrides(path).get(name))


def roles(path=None) -> dict:
    o = _overrides(path)
    return {k: _apply(v, o.get(k)) for k, v in ROLES.items()}
