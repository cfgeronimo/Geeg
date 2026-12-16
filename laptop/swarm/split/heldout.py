"""Swarm split: the one held-out guard (docs/SWARM_WORKER_DESIGN.md section 3.8), shared by the limit ladder and
the normal autoloop batches (case selection, planner rerun ids, steered reruns and trials).

A case is held out, and never drawn, when any of these holds:
  - its id is listed in <bank>/worker/heldout.ids or <bank>/worker/final.ids (one id per line; the ids files win
    over the case body: a body claiming split "train" for a listed id is still held out);
  - its id is in evalloop's frozen heldout.json ({fingerprint: id}), read from evalloop's own folder (the testfarm
    data folder: GEEG_SANDBOX_ROOT when set, else D:\\Geeg\\testfarm on the laptop or <temp>/geeg-testfarm, or the
    "evalloop_root" setting) and from next to the bank (<bank>/../heldout.json);
  - its split or set field is heldout, held-out, held_out or final (any case);
  - a truthy held_out (or heldout) flag;
  - origin starting "generator:" with split heldout or final.

    held_ids(bank, evalloop_root=None) -> set[str]      is_heldout(case, held=()) -> bool
    blocked_ids(cases, held=()) -> set[str]             drop(cases, held=()) -> cases
Reads only; standard library only.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

HELD_SPLITS = ("heldout", "final")              # after dropping "-", "_" and case
IDS_FILES = ("heldout.ids", "final.ids")
FROZEN = "heldout.json"


def _norm(v) -> str:
    return str(v or "").replace("-", "").replace("_", "").replace(" ", "").strip().lower()


def is_heldout(case: dict, held=()) -> bool:
    if not isinstance(case, dict):
        return False
    if case.get("id") is not None and str(case.get("id")) in held:     # the ids files win over the body
        return True
    split, st = _norm(case.get("split")), _norm(case.get("set"))
    if split in HELD_SPLITS or st in HELD_SPLITS:
        return True
    if bool(case.get("held_out")) or bool(case.get("heldout")):
        return True
    origin = str(case.get("origin") or "")
    return origin.startswith("generator:") and (split in HELD_SPLITS or st in HELD_SPLITS)


def blocked_ids(cases, held=()) -> set[str]:
    """Every id that must never be drawn: the held set plus the ids of cases whose body says held out."""
    held = {str(i) for i in held or ()}
    return held | {str(c.get("id")) for c in cases or () if isinstance(c, dict) and is_heldout(c, held)}


def drop(cases, held=()) -> list[dict]:
    held = {str(i) for i in held or ()}
    return [c for c in cases or () if not is_heldout(c, held)]


def evalloop_roots(override=None) -> list[Path]:
    """Where evalloop writes heldout.json (evalloop.Loop's root: sandbox.default_root(), or --root)."""
    if override:
        return [Path(override)]
    out = []
    env = os.environ.get("GEEG_SANDBOX_ROOT")
    if env:
        out.append(Path(env))
    if sys.platform == "win32" and Path("D:/Geeg").exists():
        out.append(Path(r"D:\Geeg\testfarm"))
    else:
        out.append(Path(tempfile.gettempdir()) / "geeg-testfarm")
    return out


def read_ids(path) -> set[str]:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        return set()
    return {ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("#")}


def read_frozen(path) -> set[str]:
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    return {str(v) for v in d.values() if v is not None} if isinstance(d, dict) else set()


def held_ids(bank=None, evalloop_root=None) -> set[str]:
    out: set[str] = set()
    if bank:
        b = Path(bank)
        for name in IDS_FILES:
            out |= read_ids(b / "worker" / name)
        out |= read_frozen(b.parent / FROZEN)
    for r in evalloop_roots(evalloop_root):
        out |= read_frozen(r / FROZEN)
    return out
