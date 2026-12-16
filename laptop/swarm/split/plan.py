"""Swarm split, layer 2: the planner and the plan check (docs/SWARM_SPLIT_DESIGN.md section 3).

The job in plain words: turn one task card into a plan.v1, a small graph of 1 to 6 steps, each with one short
answer that code can check. Then check the plan with code before anything runs.

    template_plan(card)  -> a plan made by code for known shapes (compare, scheduling, one hard item), or None
    PLAN_PROMPT          -> the trap-aware prompt for a model planner (prompts/split/plan.trap.v1.txt)
    parse(text, ...)     -> plan.v1 from a model's reply, forgiving about fences and small mistakes
    mark_code_able(p)    -> calc steps holding a pure sum get code_able + code {"op": "calc"}
    check(p, card, ...)  -> list of problems (design 3.3 items 1-9); empty means the plan may run
    make(card, ask, ...) -> (plan or None, log): template first, else ask, check, one replan, else None

The planner never writes code and never answers the job; `ask` is any callable prompt -> reply text, so a
free local model is the default and an outside model is used only when the caller passes one in.
"""
from __future__ import annotations

import ast
import json
import re
import string

from . import contract

VOTES_HARD = {"start": 2, "max": 3, "lead": 2}
TRAVEL_MIN = 10                     # minutes between errands when the card gives none
DEFAULT_ERRAND_MIN = 30             # minutes for an errand whose length the card does not give

# ---------- the prompt ----------
_PLAN_PROMPT_COPY = """\
You plan a job for a group of small models. You do not answer the job. You cut it into steps that small
models (1B to 9B) can each answer in one short, checkable reply. Code checks every reply and a laptop
model joins them at the end.

JOB
Goal: $goal
Kind: $kind   Level: $level   Time budget: $budget_s seconds
Deliverables the final answer must cover: $deliverables
Constraints: $constraints

HOW TO PLAN
1. List the facts and constraints given in the goal, word for word where you can.
2. Name the trap: the thing a quick answer gets wrong (a hidden deadline, a unit mix-up, an order rule,
   a missed case). Write "" if there is none.
3. Cut the job into 1 to $max_steps steps. Each step has ONE short checkable answer: a number, a name,
   an order, yes/no, a small JSON object, or one code function. Never a long essay.
4. Every deliverable above must be named in the title of at least one step.
5. A step may use only the results of earlier steps (deps). No loops.
6. If a step is arithmetic, dates, counting, sorting or scheduling, code can do it: set "code_able": true
   and give "code": {"op": "calc" | "dates" | "sort" | "count" | "schedule", "args": {...}}.
7. For a coding job you write NO code. Name each function, its signature and its tests; one step per
   function, then a step for the tests.
8. Do NOT put the final answer, or a guess at it, anywhere in the plan.
9. Never copy slot tokens such as P_1 or P_2 into a step. They stand for personal words that stay private.

EACH STEP
  "id": "s1", "s2", ... in order
  "kind": one of $kinds
  "size": S, M, L or XL (S = easy lookup or yes/no, XL = hardest reasoning)
  "title": one complete instruction a model can follow without seeing the goal
  "text": the facts the step needs (optional)
  "format": one of $formats
  "schema": a small JSON schema, only when format is json
  "deps": ids of earlier steps whose results it needs
  "code_able": true or false, and "code" when true
  "checks": optional, from hard, format, math, dates, exec, checker, votes

REPLY WITH JSON ONLY, no words before or after:
{"facts": ["..."], "trap": "...", "steps": [{"id": "s1", "kind": "extract", "size": "S", "title": "...",
 "format": "short_text", "deps": [], "code_able": false}]}
"""
PROMPT_FILE = contract.TEMPLATE_DIR / "plan.trap.v1.txt"


def _load_prompt() -> str:
    try:
        return PROMPT_FILE.read_text(encoding="utf-8")
    except OSError:
        return _PLAN_PROMPT_COPY


PLAN_PROMPT = _load_prompt()


def fill_prompt(card: dict, prompt: str | None = None) -> str:
    """PLAN_PROMPT with the card's fields put in ($names, so JSON braces in the prompt stay as they are)."""
    return string.Template(prompt or PLAN_PROMPT).safe_substitute(
        goal=card.get("goal", ""), kind=card.get("kind", ""), level=card.get("level", ""),
        budget_s=card.get("budget_s", 300), deliverables="; ".join(card.get("deliverables") or []) or "(none named)",
        constraints="; ".join(card.get("constraints") or []) or "(none)", max_steps=contract.MAX_STEPS,
        kinds=", ".join(contract.KINDS), formats=", ".join(contract.FORMATS))


# ---------- parse ----------
_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.S)


def _is_plan(d) -> bool:
    """An object with a "steps" list, or a bare list holding at least one step object."""
    raw = d.get("steps") if isinstance(d, dict) else d
    return isinstance(raw, list) and any(isinstance(r, dict) for r in raw)


def _extract_json(text: str):
    """The first JSON value in the reply that looks like a plan (prose like "see [1]" is skipped)."""
    t = text or ""
    for chunk in [m.group(1) for m in _FENCE.finditer(t)] + [t]:
        chunk = chunk.strip()
        try:
            d = json.loads(chunk)
            if _is_plan(d):
                return d
        except ValueError:
            pass
        for i, ch in enumerate(chunk):
            if ch in "{[":
                try:
                    d = json.JSONDecoder().raw_decode(chunk[i:])[0]
                except ValueError:
                    continue
                if _is_plan(d):
                    return d
    raise contract.ContractError("no JSON plan in the reply")


def _ids_ok(raw: list[dict]) -> bool:
    ids = [str(r.get("id", "")) for r in raw]
    return all(re.fullmatch(r"s\d{1,2}", i) for i in ids) and len(set(ids)) == len(ids)


def _one_step(r: dict, sid: str, deps: list[str], job: str) -> dict:
    kind = r.get("kind") if isinstance(r.get("kind"), str) and r["kind"] in contract.KINDS else "draft"
    size = r.get("size") if isinstance(r.get("size"), str) and r["size"] in contract.SIZES else None
    fmt = r.get("format") or (r.get("output") or {}).get("format")
    fmt = fmt if isinstance(fmt, str) and fmt in contract.FORMATS else "short_text"
    schema = r.get("schema") or (r.get("output") or {}).get("schema")
    if fmt == "json" and not isinstance(schema, dict):
        schema = {"type": "object"}
    raw_checks = r.get("checks") if isinstance(r.get("checks"), list) else []
    checks = [c for c in raw_checks if isinstance(c, str) and (c in contract.CHECKS or c.startswith("exec"))] or None
    code = r.get("code") if isinstance(r.get("code"), dict) else None
    try:
        max_tokens = max(1, min(2000, int(r.get("max_tokens") or 300)))
    except (TypeError, ValueError):
        max_tokens = 300
    s = contract.step(sid, kind, str(r.get("title") or r.get("task") or "").strip(), size=size,
                      text=str(r.get("text") or ""), deps=deps, format=fmt, schema=schema, checks=checks,
                      code_able=bool(r.get("code_able")), code=code, max_tokens=max_tokens,
                      lang=r.get("lang") if isinstance(r.get("lang"), str) else None, vars=r.get("vars") if isinstance(r.get("vars"), dict) else None)
    if isinstance(r.get("votes"), dict):                # only whole numbers; check() judges the ranges
        s["votes"].update({k: v for k, v in r["votes"].items()
                           if k in ("start", "max", "lead") and isinstance(v, int) and not isinstance(v, bool)})
    s["job"] = job
    return s


def parse(text: str, *, job: str, goal: str, planner: str = "L1") -> dict:
    """plan.v1 from a planner's reply: JSON in or out of a code fence, an object with "steps" or a bare list.
    Unknown kinds become "draft"; more than MAX_STEPS steps are cut; bad or repeated ids are renumbered s1..;
    deps are kept only when they point to an earlier step. Raises ContractError when there is no plan at all."""
    d = _extract_json(text)
    raw = d.get("steps") if isinstance(d, dict) else d
    if not isinstance(raw, list) or not raw:
        raise contract.ContractError("the reply has no steps")
    raw = [r for r in raw if isinstance(r, dict)][:contract.MAX_STEPS]
    if not raw:
        raise contract.ContractError("the reply has no step objects")
    keep_ids = _ids_ok(raw)
    new_id, steps = {}, []
    for n, r in enumerate(raw, 1):
        sid = str(r.get("id")) if keep_ids else f"s{n}"
        raw_deps = r.get("deps") or r.get("depends_on") or []
        raw_deps = raw_deps if isinstance(raw_deps, list) else [raw_deps]
        deps = [new_id[str(x)] for x in raw_deps if str(x) in new_id]      # earlier steps only
        steps.append(_one_step(r, sid, list(dict.fromkeys(deps)), job))
        new_id.setdefault(str(r.get("id", sid)), sid)
    meta = d if isinstance(d, dict) else {}
    facts = [str(f) for f in meta.get("facts") or []] if isinstance(meta.get("facts"), list) else []
    return contract.plan(job, goal, steps, planner=planner, facts=facts, trap=str(meta.get("trap") or ""),
                         merge_style=(meta.get("merge") or {}).get("style", "answer")
                         if isinstance(meta.get("merge"), dict) else "answer")


# ---------- code-able steps ----------
_ARITH = re.compile(r"[\d(][\d\s.+\-*/()%^]*[\d)]")
_OK_NODES = (ast.Expression, ast.BinOp, ast.UnaryOp, ast.Constant, ast.Add, ast.Sub, ast.Mult, ast.Div,
             ast.FloorDiv, ast.Mod, ast.Pow, ast.USub, ast.UAdd)


_DATE = re.compile(r"\d{4}-\d{1,2}-\d{1,2}|\d{1,2}[/-]\d{1,2}[/-]\d{2,4}")


def arithmetic(text: str) -> str | None:
    """The longest pure arithmetic expression in text (at least one operator), or None.
    Dates like 2026-12-16 or 12/16/2026 are not sums (they belong to the dates op, not calc)."""
    best = None
    for m in _ARITH.finditer(_DATE.sub(" date ", text or "")):
        expr = " ".join(m.group(0).replace("^", "**").split())
        if not re.search(r"\d\s*(\*\*|[+\-*/%])\s*[\d(]", expr):
            continue
        try:
            tree = ast.parse(expr, mode="eval")
        except SyntaxError:
            continue
        if all(isinstance(n, _OK_NODES) for n in ast.walk(tree)) and (best is None or len(expr) > len(best)):
            best = expr
    return best


def mark_code_able(p: dict) -> dict:
    """A calc step whose title or text holds a pure sum is done by code, not by a model."""
    for s in p.get("steps") or []:
        if s.get("kind") != "calc" or s.get("code_able"):
            continue
        expr = arithmetic(s.get("title", "")) or arithmetic((s.get("inputs") or {}).get("text", ""))
        if expr:
            s["code_able"] = True
            s["code"] = {"op": "calc", "args": {"expr": expr}}
    return p


# ---------- check (design 3.3) ----------
_STOP = {"that", "this", "with", "from", "have", "your", "what", "when", "will", "into", "they", "them", "then",
         "their", "there", "about", "which", "would", "could", "should", "some", "each", "also", "make", "give"}


def _stem(w: str) -> str:
    for suf in ("ings", "ing", "ies", "ed", "es", "s"):
        if w.endswith(suf) and len(w) - len(suf) >= 3:
            return w[:-len(suf)] + ("y" if suf == "ies" else "")
    return w


def _words(text: str) -> set[str]:
    return {_stem(w) for w in re.findall(r"[a-z]+", (text or "").lower()) if len(w) >= 4 and w not in _STOP}


def step_text(s: dict) -> str:
    """Everything a model or a code tool would see for one step, as one string."""
    return " ".join([str(s.get("title") or ""), str((s.get("inputs") or {}).get("text") or ""),
                     json.dumps(s.get("vars") or {}), json.dumps(s.get("code") or {}),
                     json.dumps((s.get("output") or {}).get("schema") or {})])


def _norm(t: str) -> str:
    """Lower case words and numbers between single spaces; a dot only stays inside a number (42.5)."""
    words = (w.strip(".") for w in re.sub(r"[^0-9a-z.]+", " ", (t or "").lower()).split())
    return " " + " ".join(w for w in words if w) + " "


def _critical_path(p: dict, est) -> float:
    finish: dict[str, float] = {}
    by_id = {s["id"]: s for s in p["steps"]}
    for i in contract.order(p):
        s = by_id[i]
        finish[i] = float(est(s)) + max((finish[d] for d in s.get("deps") or []), default=0.0)
    return max(finish.values(), default=0.0)


def check(p: dict, card: dict | None = None, *, secrets=(), expected_answer=None, est_seconds=None,
          screen=None) -> list[str]:
    """Problems with a plan (empty list: it may run). Items follow design 3.3."""
    bad: list[str] = []
    steps = p.get("steps") if isinstance(p, dict) else None
    if not isinstance(steps, list) or p.get("plan") != "plan.v1":
        return ["not a plan.v1 with a steps list"]
    if not 1 <= len(steps) <= contract.MAX_STEPS:
        bad.append(f"{len(steps)} steps, must be 1-{contract.MAX_STEPS}")
    for s in steps:                                                   # 1, 4, 5: schema, format, checks, kinds
        bad += contract.check_step(s)
    ids = [s.get("id") for s in steps]
    if len(set(ids)) != len(ids):
        bad.append("step ids are not unique")
    graph_ok = True
    try:                                                              # 2: no cycle, no missing dep
        contract.order(p)
    except contract.ContractError as e:
        bad.append(str(e))
        graph_ok = False
    seen: set[str] = set()
    for s in steps:                                                   # 2: deps only to earlier steps
        later = [d for d in s.get("deps") or [] if d not in seen and d in ids]
        if later:
            bad.append(f"{s.get('id')}: depends on a later step {later}")
        seen.add(s.get("id"))
    texts = {s.get("id"): step_text(s) for s in steps}
    every = " ".join(texts.values())
    if card:                                                          # 3: deliverables covered
        have = _words(every)
        for d in card.get("deliverables") or []:
            need = _words(d)
            if need and not need & have:
                bad.append(f"deliverable not covered by any step: {d!r}")
    for sid, t in texts.items():                                      # 6: nothing personal in a step
        if contract.slots_in(t):
            bad.append(f"{sid}: carries personal slot {contract.slots_in(t)}")
        for v in secrets or ():
            if v and len(str(v)) >= 2 and str(v).lower() in t.lower():
                bad.append(f"{sid}: carries a personal value")
                break
        why = screen(t) if screen else None
        if why:
            bad.append(f"{sid}: privacy screen: {why}")
    if expected_answer is not None:                                   # 7: no answer in the plan (tests)
        ans = _norm(str(expected_answer)).strip()
        whole = _norm(every + " " + " ".join(p.get("facts") or []) + " " + str(p.get("trap") or ""))
        if len(ans) >= 2 and f" {ans} " in whole:
            bad.append("the plan contains the expected answer")
    if est_seconds and graph_ok and steps:                            # 8: time fits the budget
        budget = float((card or {}).get("budget_s") or p.get("budget_s") or 300)
        need = _critical_path(p, est_seconds)
        if need > budget:
            bad.append(f"predicted {need:.0f} s is over the {budget:.0f} s budget")
    for s in steps:                                                   # 9: code-able work goes to code
        if s.get("kind") == "calc" and not s.get("code_able") and arithmetic(step_text(s)):
            bad.append(f"{s.get('id')}: arithmetic step not marked code_able")
    return bad


# ---------- template plans (tier P0) ----------
_COMPARE = re.compile(r"\bcompare\s+(?P<x>.+?)\s+(?:and|vs\.?|versus|with)\s+(?P<y>.+?)"
                      r"(?P<ctx>\s+(?:for|in|on|when)\s+[^:]+)?:\s*(?P<angles>.+)$", re.I | re.S)


def _key(option: str) -> str:
    words = [w for w in re.findall(r"[a-z0-9]+", option.lower()) if w not in ("a", "an", "the")]
    return "_".join(words) or "option"


_CODE_KINDS = ("CODE_OR_BUILD", "SMALL_SCRIPT")      # "compare" or "at 3am" in a coding job is not this shape


def _compare_plan(card: dict) -> dict | None:
    if card.get("kind") in _CODE_KINDS:
        return None
    m = _COMPARE.search(card.get("goal") or "")
    if not m:
        return None
    x, y = m.group("x").strip(), m.group("y").strip()
    ctx = (m.group("ctx") or "").strip()
    angles = card.get("deliverables") or [a.strip(" .") for a in re.split(r",|\band\b", m.group("angles")) if a.strip(" .")]
    if not angles or len(angles) > contract.MAX_STEPS:
        return None
    kx, ky = _key(x), _key(y)
    rng = {"low": "number", "high": "number", "unit": "string"}
    schema = {kx: dict(rng), ky: dict(rng), "source": "string"}
    where = f" ({ctx})" if ctx else ""
    steps = [contract.step(f"s{i}", "research", f"For both {x} and {y}{where}, give the {a} as a low-high range "
                           f"with its unit, and name a source.", format="json", schema=schema, votes=dict(VOTES_HARD),
                           max_tokens=200)
             for i, a in enumerate(angles, 1)]
    return contract.plan(card.get("id") or "job", card["goal"], steps, planner="template",
                         facts=[f"options: {x}; {y}"] + ([ctx] if ctx else []),
                         trap="units and ranges differ between sources; give ranges, not one number",
                         merge_style="report", budget_s=card.get("budget_s", 300))


_TIME = r"(noon|midnight|\d{1,2}(?::\d{2})?\s*(?:am|pm)?)"
_DEADLINE = re.compile(rf"\b(?:closes at|by|before|until)\s+{_TIME}(?!\w)", re.I)
_FIXED = re.compile(rf"\bat\s+{_TIME}(?!\w)", re.I)
_MINUTES = re.compile(r"\b(\d+)\s*(min|mins|minutes|h|hr|hrs|hour|hours)\b", re.I)


def _clock(t: str) -> str:
    t = t.strip().lower()
    if t == "noon":
        return "12:00"
    if t == "midnight":
        return "00:00"
    m = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", t)
    h, mi, ap = int(m.group(1)), int(m.group(2) or 0), m.group(3)
    if ap == "pm" and h < 12:
        h += 12
    elif ap == "am" and h == 12:
        h = 0
    elif not ap and 1 <= h <= 6:                    # "at 3" during the day means 15:00
        h += 12
    return f"{h:02d}:{mi:02d}"


def errands(items: list[str]) -> list[dict]:
    """Errands from deliverable strings: name, minutes, and a fixed start or a deadline when one is given."""
    out = []
    for it in items:
        e: dict = {"name": it}
        d, f, mm = _DEADLINE.search(it), _FIXED.search(it), _MINUTES.search(it)
        if d:
            e["deadline"] = _clock(d.group(1))
        elif f:
            e["start"] = _clock(f.group(1))
        if mm:
            n = int(mm.group(1))
            e["minutes"] = n * 60 if mm.group(2).lower().startswith("h") else n
        else:
            e["minutes"], e["minutes_guessed"] = DEFAULT_ERRAND_MIN, True
        name = it
        for rx in (_DEADLINE, _FIXED, _MINUTES):
            name = rx.sub("", name)
        name = re.sub(r"\b(closes|opens|for|takes)\s*$", "", " ".join(name.split()), flags=re.I).strip(" ,.")
        e["name"] = re.sub(r"^(the|a|an)\s+", "", name, flags=re.I) or it
        out.append(e)
    return out


def _schedule_plan(card: dict) -> dict | None:
    items = card.get("deliverables") or []
    if len(items) < 2 or card.get("kind") in _CODE_KINDS:
        return None
    es = errands(items)
    if not any("start" in e or "deadline" in e for e in es):
        return None
    names = ", ".join(e["name"] for e in es)
    s1 = contract.step("s1", "calc", f"Order these errands so every fixed time and deadline holds: {names}.",
                       format="json", schema={"order": ["name"], "times": {"name": "HH:MM"}},
                       code_able=True, code={"op": "schedule", "args": {"errands": es, "travel_min": TRAVEL_MIN}},
                       checks=["hard", "format", "dates"])
    s2 = contract.step("s2", "draft", "Write the day's plan as one short line: each errand from s1 in order "
                       "with its start time.", size="S", deps=["s1"], format="short_text", max_tokens=80)
    return contract.plan(card.get("id") or "job", card["goal"], [s1, s2], planner="template",
                         facts=[f"errands: {names}"],
                         trap="an errand with a deadline may have to come before a fixed one",
                         merge_style="answer", budget_s=card.get("budget_s", 300))


_KIND_STEP = {"CODE_OR_BUILD": ("code", "code"), "LONG_RESEARCH": ("research", "text"),
              "BIG_THINKING": ("reason", "text")}


def _single_plan(card: dict) -> dict | None:
    if card.get("width", 1) != 1 or card.get("level", 1) < 4 or contract.slots_in(card.get("goal", "")):
        return None
    kind, fmt = _KIND_STEP.get(card.get("kind"), ("reason", "text"))
    s1 = contract.step("s1", kind, card["goal"], format=fmt, votes=dict(VOTES_HARD), max_tokens=600,
                       lang="python" if fmt == "code" else None)
    return contract.plan(card.get("id") or "job", card["goal"], [s1], planner="template",
                         budget_s=card.get("budget_s", 300))


def template_plan(card: dict) -> dict | None:
    """A plan made by code for a known shape, or None: compare, then scheduling, then one hard item with votes."""
    for maker in (_compare_plan, _schedule_plan, _single_plan):
        p = maker(card)
        if p:
            return mark_code_able(p)
    return None


# ---------- make ----------
def _problem_note(problems: list[str]) -> str:
    return "\n\nYOUR LAST PLAN WAS REFUSED. Fix every problem below and reply with the whole plan again:\n" + \
        "\n".join(f"- {x}" for x in problems)


def make(card: dict, ask=None, *, secrets=(), expected_answer=None, est_seconds=None, screen=None,
         planner: str = "L1") -> tuple[dict | None, list]:
    """Plan a card. Template first; else ask(prompt) -> parse -> check, one replan with the problem list,
    then None (the caller runs the job SOLO_LAPTOP or moves one planner tier up). log: list of event dicts."""
    log: list[dict] = []
    kw = dict(secrets=secrets, expected_answer=expected_answer, est_seconds=est_seconds, screen=screen)
    tp = template_plan(card)
    if tp:
        problems = check(tp, card, **kw)
        log.append({"event": "template", "ok": not problems, "problems": problems})
        if not problems:
            return tp, log
    if ask is None:
        log.append({"event": "no_planner"})
        return None, log
    prompt = fill_prompt(card)
    for attempt in (1, 2):
        try:
            p = mark_code_able(parse(ask(prompt), job=card.get("id") or "job", goal=card["goal"], planner=planner))
            problems = check(p, card, **kw)
        except Exception as e:                          # a planner crash or junk reply counts as a bad plan
            p, problems = None, [f"{type(e).__name__}: {e}"]
        log.append({"event": "plan", "attempt": attempt, "planner": planner, "ok": not problems,
                    "problems": problems})
        if not problems:
            return p, log
        prompt = fill_prompt(card) + _problem_note(problems)
    log.append({"event": "give_up", "tag": "plan"})
    return None, log
