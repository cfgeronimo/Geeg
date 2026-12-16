"""Swarm split: the limit ladder (docs/SWARM_WORKER_DESIGN.md section 6.6). How far each model can go, per area.

cfg (Dec 16 19:55Z): "find the limits of these models until we have to increase the overall brain of the main chat.
This will test how capable the N30 will be as the main phone assistant."

A staircase per (model, area), kept in <root>/ladder.json:

    start at level 2; two passes in a row at a level step up one (at most 5); one fail steps down one (at least 1);
    stop after 6 reversals, or 30 cases, or once 3 tries at level 5 pass 2 of 3, or once level 1 fails 2 of its
    last 3 tries (ceiling 0: the mirror of the level-5 rule).
    ceiling = the highest level whose last 3 tries hold at least 2 passes; 0 when level 1 fails 2 of its last 3;
    None while nothing is known yet.

Everything here is a pure, deterministic function of its inputs except load() and save():

    new_state(model, area) -> state             step(state, level, passed, case=None, batch=None) -> new state
    ceiling(history) -> int | None              finished(state) -> (done, why)
    is_heldout(case, held_ids=()) -> bool       pool(cases, area, level, held_ids=()) -> cases
    pick(state, cases, held_ids=()) -> (case | None, gap text | "")
    load(root) / save(root, d)                  ensure(d, models, areas) -> d
    bank_cases(bank) -> cases (<bank>/worker/ladder.jsonl, selftest_case.v1 lines; bad lines skipped)
    plan_batch(d, models, areas, cases, k, held_ids=()) -> (picks, gaps)
    limits_lines(d, models, areas, needs=None, n30_model=None) -> markdown lines ("## Limits")

Held-out cases are never drawn: split/heldout.py is the one guard (split or set heldout / final, a held_out flag,
an id in <bank>/worker/heldout.ids or final.ids, or in evalloop's frozen heldout.json); autoloop uses it too.
The arm: "B" (the laptop stand-in L1, which is the subject model itself in a subject profile) unless devices are on,
then "A" (the phone); an explicit "arm" setting wins. Arm A of a subject profile is the V1 chain (Groq first), so
without devices it would measure Groq, not the model.
A case is not repeated for the same (model, area) until every case at that level was used once. A level with no
cases is written into the state as a gap ("no cases at level N") and that pair waits; it never crashes.
Standard library only.
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path

from . import heldout

FILE = "ladder.json"
START = 2
LOW, HIGH = 1, 5
UP_AFTER = 2                    # passes in a row at a level before stepping up
MAX_REVERSALS = 6
MAX_CASES = 30
TOP_TRIES, TOP_PASSES = 3, 2    # 3 tries at level 5 with 2 passes: done, ceiling 5
HOLD_TRIES, HOLD_PASSES = 3, 2  # a level "holds" with 2 passes among its last 3 tries
AREAS = ("coding", "complexity", "tasks")
DEFAULTS = {"on": False, "models": [], "areas": list(AREAS), "arm": None}   # None: B without devices, A with
BANK_FILE = ("worker", "ladder.jsonl")
BANK_SPLITS = ("train", "select")


def settings(cfg: dict) -> dict:
    """The "ladder" setting with its defaults filled in (settings.json may give only {"on": true})."""
    raw = cfg.get("ladder") if isinstance(cfg, dict) else None
    raw = raw if isinstance(raw, dict) else ({"on": True} if raw is True else {})   # "ladder": true is a switch too
    out = {**DEFAULTS, **raw}
    out["on"] = bool(out.get("on"))
    out["models"] = [str(m) for m in out.get("models") or [] if m]
    out["areas"] = [str(a) for a in out.get("areas") or [] if a] or list(AREAS)
    arm = str(out.get("arm") or "").strip()[:1].upper()
    out["arm_explicit"] = arm in ("A", "B", "C", "D")
    out["arm"] = arm if out["arm_explicit"] else ("A" if cfg.get("with_devices") else "B")
    return out


def key(model: str, area: str) -> str:
    return f"{model}|{area}"


def new_state(model: str, area: str) -> dict:
    return {"model": model, "area": area, "level": START, "history": [], "reversals": 0, "streak": 0,
            "last_dir": 0, "used": [], "cases": 0, "ceiling": None, "done": False, "why_done": "", "gaps": []}


# ---------- the staircase ----------
def _last(history: list[dict], level: int, n: int) -> list[bool]:
    return [bool(h["pass"]) for h in history if h.get("level") == level][-n:]


def ceiling(history: list[dict]) -> int | None:
    """The highest level with at least 2 passes among its last 3 tries; 0 if level 1 failed 2 of its last 3; None
    while nothing holds yet."""
    held = [lv for lv in range(LOW, HIGH + 1) if sum(_last(history, lv, HOLD_TRIES)) >= HOLD_PASSES]
    if held:
        return max(held)
    low = _last(history, LOW, HOLD_TRIES)
    if len(low) - sum(low) >= HOLD_TRIES - HOLD_PASSES + 1:
        return 0
    return None


def finished(state: dict) -> tuple[bool, str]:
    top = _last(state.get("history") or [], HIGH, TOP_TRIES)
    if len(top) >= TOP_TRIES and sum(top) >= TOP_PASSES:
        return True, f"{TOP_PASSES} of {TOP_TRIES} passed at level {HIGH}"
    low = _last(state.get("history") or [], LOW, HOLD_TRIES)
    if len(low) - sum(low) >= HOLD_TRIES - HOLD_PASSES + 1:
        return True, f"level {LOW} failed {HOLD_TRIES - HOLD_PASSES + 1} of its last {HOLD_TRIES}"
    if int(state.get("reversals") or 0) >= MAX_REVERSALS:
        return True, f"{MAX_REVERSALS} reversals"
    if int(state.get("cases") or 0) >= MAX_CASES:
        return True, f"{MAX_CASES} cases"
    return False, ""


def step(state: dict, level: int, passed: bool, case: str | None = None, batch: str | None = None) -> dict:
    """One graded try at `level` -> the new state (the old one is not changed). A try on a finished pair is
    recorded but moves nothing."""
    s = json.loads(json.dumps(state))
    level = int(level)
    s["history"].append({"level": level, "pass": bool(passed), "case": case, "batch": batch})
    s["cases"] = len(s["history"])
    if case and case not in s["used"]:
        s["used"].append(case)
    if not s.get("done"):
        cur = int(s.get("level") or START)
        move = 0
        if passed:
            s["streak"] = int(s.get("streak") or 0) + 1
            if s["streak"] >= UP_AFTER and cur < HIGH:
                move = 1
        else:
            s["streak"] = 0
            if cur > LOW:
                move = -1
        if move:
            if s.get("last_dir") and move != s["last_dir"]:
                s["reversals"] = int(s.get("reversals") or 0) + 1
            s["last_dir"] = move
            s["level"] = cur + move
            s["streak"] = 0
    s["ceiling"] = ceiling(s["history"])
    done, why = finished(s)
    if done and not s.get("done"):
        s["done"], s["why_done"] = True, why
    return s


# ---------- the cases ----------
def is_heldout(case: dict, held_ids=()) -> bool:
    """split/heldout.py's guard (the same one autoloop's normal batches use)."""
    return heldout.is_heldout(case, {str(i) for i in held_ids or ()})


def frozen_heldout(bank, evalloop_root=None) -> set[str]:
    """Every held-out id the guard knows for this bank: worker/heldout.ids, worker/final.ids, heldout.json."""
    return heldout.held_ids(bank, evalloop_root)


def bank_cases(bank) -> list[dict]:
    """<bank>/worker/ladder.jsonl (selftest_case.v1: id, area, level 1-5, split train|select, prompt), as bank-shaped
    cases ("say" from "prompt", kind "chat", tests from tests_hidden, else expect from answer). Malformed lines are skipped; none -> []."""
    if not bank:
        return []
    try:
        text = Path(bank).joinpath(*BANK_FILE).read_text(encoding="utf-8")
    except OSError:
        return []
    out, seen = [], set()
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            c = json.loads(line)
        except ValueError:
            continue
        if not isinstance(c, dict):
            continue
        cid, area, level = c.get("id"), c.get("area"), c.get("level")
        say = c.get("say") if isinstance(c.get("say"), str) and c.get("say").strip() else c.get("prompt")
        if (not isinstance(cid, str) or not cid.strip() or cid in seen or not isinstance(area, str) or not area
                or isinstance(level, bool) or not isinstance(level, int) or not LOW <= level <= HIGH
                or str(c.get("split") or "").lower() not in BANK_SPLITS or not isinstance(say, str) or not say.strip()):
            continue
        seen.add(cid)
        c = dict(c, say=say)
        c.setdefault("kind", "chat")
        if not c.get("tests") and isinstance(c.get("tests_hidden"), str) and c["tests_hidden"].strip():
            c["tests"] = c["tests_hidden"]
        if not c.get("tests") and not c.get("expect") and c.get("answer") not in (None, ""):
            c["expect"] = {"all": [str(c["answer"])]}     # a plain answer: graded by expect string
        out.append(c)
    return out


def _area_of(case: dict, area: str) -> bool:
    """The case's area; its kind only when it has no area (every bank case has kind "chat", so matching on kind as
    well would pour every area's cases into a "chat" ladder)."""
    return (case.get("area") or case.get("kind")) == area


def pool(cases: list[dict], area: str, level: int, held_ids=()) -> list[dict]:
    """The usable cases of an area at a level, sorted by id: never held-out, never a trial case, a single 'say'."""
    out = [c for c in cases if isinstance(c, dict) and c.get("id") and _area_of(c, area) and c.get("level") == level
           and str(c.get("say") or "").strip() and not is_heldout(c, held_ids) and not c.get("trial")]
    return sorted(out, key=lambda c: str(c["id"]))


def pick(state: dict, cases: list[dict], held_ids=()) -> tuple[dict | None, str]:
    """The next case for this pair at its current level: the first (by id) not used yet for this pair; once all are
    used, the one used least often (then the earliest used). (None, "no cases at level N") when the level is empty."""
    level = int(state.get("level") or START)
    p = pool(cases, state.get("area"), level, held_ids)
    if not p:
        return None, f"no cases at level {level}"
    used = state.get("used") or []
    fresh = [c for c in p if c["id"] not in used]
    if fresh:
        return fresh[0], ""
    counts = {c["id"]: sum(1 for h in state.get("history") or [] if h.get("case") == c["id"]) for c in p}
    last = {c["id"]: max((i for i, h in enumerate(state.get("history") or []) if h.get("case") == c["id"]),
                         default=-1) for c in p}
    return min(p, key=lambda c: (counts[c["id"]], last[c["id"]], str(c["id"]))), ""


# ---------- the file ----------
def path(root) -> Path:
    return Path(root) / FILE


def load(root) -> dict:
    try:
        d = json.loads(path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = {}
    if not isinstance(d, dict):
        d = {}
    d.setdefault("v", 1)
    if not isinstance(d.get("pairs"), dict):
        d["pairs"] = {}
    return d


def save(root, d: dict) -> Path:
    p = path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(d, indent=1, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8",
                   newline="\n")
    os.replace(tmp, p)
    return p


def ensure(d: dict, models, areas) -> dict:
    for m in models:
        for a in areas:
            d["pairs"].setdefault(key(m, a), new_state(m, a))
    return d


def set_gap(state: dict, gap: str) -> dict:
    """Write (or clear, with "") the gap of the pair's current level; other levels' gaps stay as they are."""
    s = dict(state)
    level = int(s.get("level") or START)
    gaps = [g for g in s.get("gaps") or [] if g != f"no cases at level {level}"]
    if gap:
        gaps.append(gap)
    s["gaps"] = sorted(set(gaps))
    return s


def plan_batch(d: dict, models, areas, cases: list[dict], k: int, held_ids=()) -> tuple[list[dict], list[str]]:
    """One case each for the unfinished pairs (fewest cases first, then models x areas order), at most k.
    -> ([{"model", "area", "level", "case"}], ["model area: no cases at level N", ...]). Gaps are written into d."""
    ensure(d, models, areas)
    order = [(m, a) for m in models for a in areas]
    todo = sorted((p for p in order if not d["pairs"][key(*p)].get("done")),
                  key=lambda p: (int(d["pairs"][key(*p)].get("cases") or 0), order.index(p)))
    picks, gaps = [], []
    for m, a in todo:
        st = d["pairs"][key(m, a)]
        c, gap = pick(st, cases, held_ids)
        d["pairs"][key(m, a)] = set_gap(st, gap)
        if c is None:
            gaps.append(f"{m} {a}: {gap}")
            continue
        if len(picks) < k:
            picks.append({"model": m, "area": a, "level": int(st.get("level") or START), "case": c})
    return picks, gaps


def feed(d: dict, model: str, area: str, level: int, passed: bool, case: str, batch: str) -> bool:
    """Record one graded try, once: a (batch, case) already in the pair's history is not counted again (a crash
    resume of the report step). -> True when it was recorded."""
    ensure(d, [model], [area])
    st = d["pairs"][key(model, area)]
    if any(h.get("batch") == batch and h.get("case") == case for h in st.get("history") or []):
        return False
    d["pairs"][key(model, area)] = step(st, level, passed, case=case, batch=batch)
    return True


# ---------- the report ----------
def cell(st: dict) -> str:
    if st.get("done"):
        c = st.get("ceiling")
        return f"ceiling {c if c is not None else '?'}"
    return f"level {int(st.get('level') or START)}, still climbing"


def limits_lines(d: dict, models, areas, needs: dict | None = None, n30_model: str | None = None) -> list[str]:
    L = ["## Limits", "", "| model | area | ceiling | cases used | gaps |", "|---|---|---|---|---|"]
    for m in models:
        for a in areas:
            st = d["pairs"].get(key(m, a)) or new_state(m, a)
            L.append(f"| {m} | {a} | {cell(st)} | {int(st.get('cases') or 0)} | "
                     f"{', '.join(st.get('gaps') or []) or '-'} |")
    if needs and n30_model:
        short = []
        for a, need in sorted(needs.items()):
            st = d["pairs"].get(key(n30_model, a))
            if not st or not st.get("done") or st.get("ceiling") is None:
                continue
            try:
                need = int(need)
            except (TypeError, ValueError):
                continue
            if int(st["ceiling"]) < need:
                short.append(f"The main chat needs a bigger brain for {a}: the N30 model tops out at level "
                             f"{st['ceiling']}, the main chat needs {need}.")
        if short:
            L += [""] + short + ["Options: a bigger model on the N30, routing that area to the laptop, or a split job."]
    return L
