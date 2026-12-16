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

from . import codeops, contract

VOTES_HARD = {"start": 2, "max": 3, "lead": 2}
TRAVEL_MIN = 10                     # minutes between errands when the card gives none
DEFAULT_ERRAND_MIN = 30             # minutes for an errand whose length the card does not give

# ---------- the prompt ----------
_PLAN_PROMPT_COPY = """\
You plan a job for a group of small models. You do not answer the job. You cut it into steps that small
models (1B to 9B) can each answer in one short, checkable reply. Code checks every reply, then the pipeline
itself joins the answers and checks the whole answer: never add a step that merges, combines, reviews or
checks earlier steps.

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
   and give "code": {"op": ..., "args": {...}}. The only ops that exist are: $ops.
   Never invent another op; if none fits, set "code_able": false and a model does the step.
7. For a coding job you write NO code. Name each function, its signature and its tests; one step per
   function. Every code step MUST carry "tests": a few lines of Python asserts that call the function
   (for example "assert add(2, 3) == 5"), so code can run them. Then a step for the tests.
8. Do NOT put the final answer, or a guess at it, anywhere in the plan.
9. Never copy slot tokens such as P_1 or P_2 into a step. They stand for personal words that stay private.
10. "accept": the rules the WHOLE final answer must keep, copied word for word from the goal (word or
   length limits, the form asked for such as "the app, not an outline", what must be included). The
   pipeline gives them to the model that joins the answers and checks them at the end.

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
  "tests": for a code step, Python asserts that call its function (required for code steps)
  "checks": optional, from hard, format, math, dates, exec, checker, votes

REPLY WITH JSON ONLY, no words before or after:
{"facts": ["..."], "trap": "...", "accept": ["..."], "steps": [{"id": "s1", "kind": "extract", "size": "S",
 "title": "...", "format": "short_text", "deps": [], "code_able": false}]}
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
        kinds=", ".join(contract.KINDS), formats=", ".join(contract.FORMATS), ops=ops_line())


# ---------- the code ops a plan may name (F5: the planner once invented op "exec") ----------
OP_HINTS = {"calc": '{"expr": "(1.10 - 1.00) / 2"}', "count": '{"items": [...], "of": x} or {"text": "..."}',
            "date_add": '{"date": "2026-12-16T09:00", "minutes": 90}', "dates": "same as date_add",
            "exec_tests": '{"code": "...", "tests": "..."}', "extract_code": '{"text": "..."}',
            "schedule": '{"errands": [{"name", "minutes", "start" or "deadline"}], "travel_min": 10}',
            "sort": '{"items": [...], "reverse": false}'}


def known_ops() -> list[str]:
    """The ops codeops really has, sorted."""
    return sorted(codeops.OPS)


def ops_line() -> str:
    return "; ".join(f"{op} {OP_HINTS[op]}" if op in OP_HINTS else op for op in known_ops())


# ---------- parse ----------
_FENCE = re.compile(r"```[ \t]*(?:json5?|JSON)?[ \t]*\n?(.*?)```", re.S)
# Thinking-style preambles (Fable and others): a sketch of a plan in there is not the plan.
_THINK = re.compile(r"<(thinking|think|reasoning|scratchpad|analysis)\b[^>]*>.*?</\1\s*>", re.S | re.I)
_TRAILING_COMMA = re.compile(r",(\s*[}\]])")
_STEP_KEY = re.compile(r"(?:s|step[ _-]?)?\d{1,2}", re.I)
STEP_KEYS = ("steps", "subtasks", "sub_tasks", "tasks", "plan")      # where a planner may put the step list


def _step_list(d):
    """The step list of a plan object (under "steps" or a synonym; a dict keyed by step id becomes a list)."""
    for k in STEP_KEYS:
        raw = d.get(k)
        if isinstance(raw, dict) and raw and all(isinstance(v, dict) and _STEP_KEY.fullmatch(str(k).strip())
                                                 for k, v in raw.items()):
            raw = [{"id": str(i), **v} for i, v in raw.items()]
        if isinstance(raw, list) and any(isinstance(r, dict) for r in raw):
            return raw
    return None


def _unwrap(d):
    """{"plan": {"steps": [...], "facts": ...}} and the like: the innermost object that holds the steps (two
    levels at most), so its facts, trap and accept are kept. Steps under a synonym key move to "steps"."""
    for _ in range(3):
        if not isinstance(d, dict):
            return d
        raw = _step_list(d)
        if raw is not None:
            return {**d, "steps": raw}
        inner = next((v for v in d.values() if isinstance(v, dict) and _is_plan(v)), None)
        if inner is None:
            return d
        d = inner
    return d


def _is_plan(d) -> bool:
    """An object with a step list (see STEP_KEYS, maybe one level down), or a bare list holding at least one step
    object."""
    if isinstance(d, list):
        return any(isinstance(r, dict) for r in d)
    if not isinstance(d, dict):
        return False
    return _step_list(d) is not None or any(isinstance(v, dict) and _step_list(v) is not None for v in d.values())


def _loads_lenient(chunk: str):
    """json.loads, then once more without trailing commas (",}" / ",]"), which some planners write."""
    try:
        return json.loads(chunk)
    except ValueError:
        fixed = _TRAILING_COMMA.sub(r"\1", chunk)
        if fixed == chunk:
            raise
        return json.loads(fixed)


def _scan(chunk: str):
    """The first plan-like JSON value in a chunk of text: the whole chunk, else from each { or [ on."""
    chunk = chunk.strip()
    try:
        d = _loads_lenient(chunk)
        if _is_plan(d):
            return d
    except ValueError:
        pass
    dec = json.JSONDecoder()
    for i, ch in enumerate(chunk):
        if ch in "{[":
            try:
                d = dec.raw_decode(chunk[i:])[0]
            except ValueError:
                try:
                    d = dec.raw_decode(_TRAILING_COMMA.sub(r"\1", chunk[i:]))[0]
                except ValueError:
                    continue
            if _is_plan(d):
                return d
    return None


def _extract_json(text: str):
    """The first JSON value in the reply that looks like a plan: fenced blocks first, then the whole reply, with
    thinking blocks (<thinking>...</thinking>) left out; prose before or after and prose like "see [1]" are
    skipped. Only if nothing is found outside the thinking blocks is the raw reply searched."""
    raw = text or ""
    clean = _THINK.sub(" ", raw)
    for t in (clean, raw) if clean != raw else (raw,):
        for chunk in [m.group(1) for m in _FENCE.finditer(t)] + [t]:
            d = _scan(chunk)
            if d is not None:
                return _unwrap(d)
    raise contract.ContractError("no JSON plan in the reply")


def _ids_ok(raw: list[dict]) -> bool:
    ids = [str(r.get("id", "")) for r in raw]
    return all(re.fullmatch(r"s\d{1,2}", i) for i in ids) and len(set(ids)) == len(ids)


TEST_KEYS = ("tests", "test", "unit_tests", "unittests", "asserts", "assertions", "test_code", "tests_code",
             "test_asserts", "test_cases", "pytest")
TITLE_KEYS = ("title", "task", "instruction", "instructions", "question", "description", "prompt", "do")
_SIZE_WORDS = {"small": "S", "s": "S", "medium": "M", "m": "M", "large": "L", "l": "L", "xl": "XL",
               "extra large": "XL", "x-large": "XL", "huge": "XL"}


def _first(r: dict, keys) -> object:
    return next((r[k] for k in keys if r.get(k) not in (None, "", [], {})), None)


def _step_tests(r: dict) -> str:
    """A step's tests wherever the planner put them: "tests" or a synonym, or inside "code" / "output"."""
    for where in (r, r.get("code") if isinstance(r.get("code"), dict) else {},
                  r.get("output") if isinstance(r.get("output"), dict) else {}):
        t = _tests_text(_first(where, TEST_KEYS))
        if t:
            return t
    return ""


def _one_step(r: dict, sid: str, deps: list[str], job: str) -> dict:
    kind = r.get("kind") if isinstance(r.get("kind"), str) and r["kind"] in contract.KINDS else "draft"
    size = r.get("size")
    size = _SIZE_WORDS.get(size.strip().lower(), size.strip().upper()) if isinstance(size, str) else None
    size = size if size in contract.SIZES else None
    fmt = r.get("format") or (r.get("output") or {}).get("format")
    fmt = fmt if isinstance(fmt, str) and fmt in contract.FORMATS else "short_text"
    schema = r.get("schema") or (r.get("output") or {}).get("schema")
    if fmt == "json" and not isinstance(schema, dict):
        schema = {"type": "object"}
    raw_checks = r.get("checks") if isinstance(r.get("checks"), list) else []
    checks = [c for c in raw_checks if isinstance(c, str) and (c in contract.CHECKS or c.startswith("exec"))] or None
    code = r.get("code") if isinstance(r.get("code"), dict) else None
    code_able = bool(r.get("code_able")) and bool((code or {}).get("op"))      # code_able with no op: a model does it
    if code is not None and not code.get("op"):
        code = None
    vars_ = dict(r.get("vars")) if isinstance(r.get("vars"), dict) else {}
    tests = _step_tests(r)
    if tests and not vars_.get("tests"):
        vars_["tests"] = tests
    try:
        max_tokens = max(1, min(2000, int(r.get("max_tokens") or 300)))
    except (TypeError, ValueError):
        max_tokens = 300
    title = _first(r, TITLE_KEYS)
    text = r.get("text") if r.get("text") is not None else r.get("input")
    s = contract.step(sid, kind, str(title or "").strip(), size=size,
                      text=str(text or "") if not isinstance(text, (dict, list)) else json.dumps(text),
                      deps=deps, format=fmt, schema=schema, checks=checks,
                      code_able=code_able, code=code, max_tokens=max_tokens,
                      lang=r.get("lang") if isinstance(r.get("lang"), str) else None, vars=vars_ or None)
    if is_code_step(s) and step_tests(s) and not any(str(c).startswith("exec") for c in s["checks"]):
        s["checks"].append("exec")                     # the planner gave tests: run them
    if isinstance(r.get("votes"), dict):                # only whole numbers; check() judges the ranges
        s["votes"].update({k: v for k, v in r["votes"].items()
                           if k in ("start", "max", "lead") and isinstance(v, int) and not isinstance(v, bool)})
    s["job"] = job
    return s


def _tests_text(t) -> str:
    """A step's tests as one block of Python: a string, or a list of assert lines (other items are skipped)."""
    if isinstance(t, list):
        return "\n".join(x.strip() for x in t if isinstance(x, str) and x.strip())
    return t.strip() if isinstance(t, str) else ""


def is_code_step(s: dict) -> bool:
    return (s.get("output") or {}).get("format") == "code" or s.get("kind") == "code"


def step_tests(s: dict, check: str = "exec") -> str:
    """The tests an exec check of this step would run (verify.check_exec's lookup), or ""."""
    vars_ = s.get("vars") or {}
    name = check.split(":", 1)[1] if ":" in check else ""
    return str((vars_.get(name) if name else None) or vars_.get("tests") or "").strip()


_WRITES_TESTS = re.compile(r"^\W*(?:write|add|create|make|list|name)\s+(?:the\s+|some\s+|a\s+few\s+|\d+\s+)?"
                           r"(?:unit\s*|unittest\s+|pytest\s+|test\s+)?(?:tests?|test cases?)\b", re.I)


def writes_tests(s: dict) -> bool:
    """A step whose job is to write the tests themselves: there is nothing to run them against yet."""
    return bool(_WRITES_TESTS.search(str(s.get("title") or "")))


def untested_exec(s: dict) -> list[str]:
    """The exec checks of a step that have no tests to run."""
    return [c for c in s.get("checks") or [] if str(c).startswith("exec") and not step_tests(s, str(c))]


def downgrade_untested(s: dict) -> bool:
    """F1: an exec check with nothing to run becomes a checker (a code step that scores 0.3 forever helps no one).
    True when the step changed."""
    if not untested_exec(s):
        return False
    out = []
    for c in s["checks"]:
        c = "checker" if str(c).startswith("exec") and not step_tests(s, str(c)) else c
        if c not in out:
            out.append(c)
    s["checks"] = out
    return True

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
        raw_deps = _first(r, ("deps", "depends_on", "dependencies", "after", "needs")) or []
        if isinstance(raw_deps, str):
            raw_deps = [x for x in re.split(r"[\s,;]+", raw_deps) if x]
        raw_deps = raw_deps if isinstance(raw_deps, list) else [raw_deps]
        deps = [new_id[str(x)] for x in raw_deps if str(x) in new_id]      # earlier steps only
        steps.append(_one_step(r, sid, list(dict.fromkeys(deps)), job))
        new_id.setdefault(str(r.get("id", sid)), sid)
    untested = []
    for st in steps:                                    # F1: an exec check with no tests becomes a checker
        if not st.get("code_able") and downgrade_untested(st) and is_code_step(st) and not writes_tests(st):
            untested.append(st["id"])
    meta = d if isinstance(d, dict) else {}
    facts = [str(f) for f in meta.get("facts") or []] if isinstance(meta.get("facts"), list) else []
    acc = meta.get("accept")
    acc = [acc] if isinstance(acc, str) else acc
    accept = [str(a).strip() for a in acc if str(a).strip()] if isinstance(acc, list) else []
    p = contract.plan(job, goal, steps, planner=planner, facts=facts, trap=str(meta.get("trap") or ""),
                      merge_style=(meta.get("merge") or {}).get("style", "answer")
                      if isinstance(meta.get("merge"), dict) else "answer", accept=accept[:8])
    if untested:
        p["untested"] = untested                        # make() asks the planner once for their tests
    return p


# ---------- plan-level merge and check steps (F4: the pipeline merges and checks itself) ----------
_MERGE_TITLE = re.compile(r"\b(?:merge|combine|assemble|compile|join|integrate|put together|bring together|stitch)\b"
                          r".{0,80}\b(?:results?|answers?|outputs?|steps?|parts?|pieces|sections?|s\d+|above|"
                          r"everything|all)\b|\bfinal (?:answer|response|output|report|reply)\b", re.I | re.S)
_CHECK_TITLE = re.compile(r"^\W*(?:check|verify|review|validate|proofread|double[- ]check|cross[- ]check|"
                          r"confirm|audit|critique)\b", re.I)
# The title must point at other steps' work ("the results of s1-s3", "the answer above", "from the draft"):
# "Write the final report for the board" or "Review the contract clauses" are real work, not a merge or check.
_REFS_OTHERS = re.compile(r"\bs\d+\b|\b(?:results?|answers?|outputs?|findings|steps?|parts?|pieces|sections?|"
                          r"drafts?|work)\s+(?:of|from|in|above|so far|before)\b|\b(?:the|each|every|all)\s+"
                          r"(?:previous|earlier|prior|above|other)\b|\babove\b|\bprevious(?:ly)?\b|"
                          r"\b(?:from|of|using|on)\s+(?:the\s+)?(?:results?|answers?|outputs?|drafts?|findings)\b|"
                          r"\b(?:all|the)\s+(?:results|answers|outputs|parts|pieces|sections)\b", re.I)


def _sole_cover(s: dict, p: dict, card: dict | None) -> bool:
    """True when the plan would stop covering one of the card's deliverables without step s."""
    if not card or not card.get("deliverables"):
        return False
    rest = _words(" ".join(step_text(o) for o in p.get("steps") or [] if o is not s))
    every = rest | _words(step_text(s))
    return any((need := _words(d)) and need & every and not need & rest for d in card["deliverables"])


def is_merge_or_check(s: dict, p: dict, card: dict | None = None) -> bool:
    """A step that only joins or checks what earlier steps wrote: kind merge, or a last step (nothing depends on
    it) that reads earlier steps and whose title merges, writes the final answer, or checks/reviews the earlier
    steps' work by name. Never a step that alone covers one of the card's deliverables."""
    if _sole_cover(s, p, card):
        return False
    if s.get("kind") == "merge":
        return True
    if not s.get("deps") or s.get("code_able") or is_code_step(s):
        return False
    if any(s.get("id") in (o.get("deps") or []) for o in p.get("steps") or []):
        return False
    title = str(s.get("title") or "")
    if not _REFS_OTHERS.search(title):
        return False
    return bool(_MERGE_TITLE.search(title) or (s.get("kind") == "check" or _CHECK_TITLE.search(title)))


def strip_merge_steps(p: dict, card: dict | None = None) -> list[str]:
    """Remove plan-level merge and check steps (never the last step left, never the only step covering a card
    deliverable). Returns the removed ids."""
    gone: list[str] = []
    while True:
        steps = p.get("steps") or []
        hit = next((s for s in reversed(steps) if is_merge_or_check(s, p, card)), None)
        if hit is None or len(steps) <= 1:
            break
        gone.append(hit["id"])
        p["steps"] = [s for s in steps if s is not hit]
        for s in p["steps"]:
            if hit["id"] in (s.get("deps") or []):
                s["deps"] = [d for d in s["deps"] if d != hit["id"]]
                (s.get("inputs") or {})["from"] = list(s["deps"])
    if gone and isinstance(p.get("merge"), dict):
        p["merge"]["order"] = [i for i in p["merge"].get("order") or [] if i not in gone]
    return gone


def salvage(p: dict) -> list[str]:
    """Last-chance fixes before a plan is given up (F1, F5): untested exec checks become checkers and a step
    naming an op codeops does not have is handed to a model. Returns what changed, one note per fix."""
    notes = []
    for s in p.get("steps") or []:
        op = (s.get("code") or {}).get("op") if s.get("code_able") or s.get("code") else None
        if op is not None and op not in codeops.OPS:
            s["code_able"], s["code"] = False, None
            notes.append(f"{s.get('id')}: unknown op {op!r} handed to a model")
        if downgrade_untested(s):
            notes.append(f"{s.get('id')}: exec with no tests became checker")
    notes += [f"{i}: code step kept without tests (checked by a checker)" for i in p.pop("untested", None) or []]
    return notes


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
        whole = _norm(every + " " + " ".join(p.get("facts") or []) + " " + str(p.get("trap") or "") + " " +
                      " ".join(str(a) for a in (p.get("merge") or {}).get("accept") or []))
        # When the goal itself holds the answer's words ("5 machines take 5 minutes ..." -> "5 minutes"), a plan
        # that quotes the goal's facts is no leak: the rule can't tell the two apart, so it stands aside.
        given = _norm(str((card or {}).get("goal") or "") + " " + str(p.get("goal") or ""))
        if len(ans) >= 2 and f" {ans} " in whole and f" {ans} " not in given:
            bad.append("the plan contains the expected answer")
    if est_seconds and graph_ok and steps:                            # 8: time fits the budget
        budget = float((card or {}).get("budget_s") or p.get("budget_s") or 300)
        need = _critical_path(p, est_seconds)
        if need > budget:
            bad.append(f"predicted {need:.0f} s is over the {budget:.0f} s budget")
    for s in steps:                                                   # 9: code-able work goes to code
        if s.get("kind") == "calc" and not s.get("code_able") and arithmetic(step_text(s)):
            bad.append(f"{s.get('id')}: arithmetic step not marked code_able")
    for s in steps:                                                   # F5: only ops codeops really has
        op = (s.get("code") or {}).get("op")
        if (s.get("code_able") or s.get("code")) and op and op not in codeops.OPS:
            bad.append(f"{s.get('id')}: code op {op!r} does not exist; use one of {', '.join(known_ops())} "
                       f"or set code_able false")
    for s in steps:                                                   # F1: exec needs tests to run
        if untested_exec(s):
            bad.append(f"{s.get('id')}: has an exec check but no tests; give \"tests\" (Python asserts)")
    if graph_ok and len(steps) > 1:                                   # F4: the pipeline merges and checks itself
        for s in steps:
            if is_merge_or_check(s, p, card):
                bad.append(f"{s.get('id')}: a merge/check step; drop it, the pipeline merges and checks itself")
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
    downgrade_untested(s1)                          # F1: no tests to run here, so a checker reads it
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
    tried: list[dict] = []
    for attempt in (1, 2):
        stripped: list[str] = []
        reply = None
        try:
            reply = ask(prompt)
            p = mark_code_able(parse(reply, job=card.get("id") or "job", goal=card["goal"], planner=planner))
            stripped = strip_merge_steps(p, card)
            problems = check(p, card, **kw)
            if attempt == 1 and p.get("untested"):     # F1: ask once for the tests of every code step
                problems += [f"{i}: code step has no tests; give \"tests\" (Python asserts that call its function)"
                             for i in p["untested"]]
        except Exception as e:                          # a planner crash or junk reply counts as a bad plan
            p, problems = None, [f"{type(e).__name__}: {e}"]
        ev = {"event": "plan", "attempt": attempt, "planner": planner, "ok": not problems, "problems": problems}
        if stripped:
            ev["stripped"] = stripped
        if p is None and isinstance(reply, str):        # unparsable: keep the reply's ends for the job log (laptop only)
            ev["reply_chars"] = len(reply)
            ev["reply_head"] = reply[:300]
            ev["reply_tail"] = reply[-200:] if len(reply) > 300 else ""
        log.append(ev)
        if not problems:
            p.pop("untested", None)
            return p, log
        if p is not None:
            tried.append(p)
        prompt = fill_prompt(card) + _problem_note(problems)
    for p in reversed(tried):                           # the newest plan first: fix what code can fix
        notes = salvage(p)
        if notes and not check(p, card, **kw):
            log.append({"event": "salvaged", "fixes": notes})
            return p, log
    log.append({"event": "give_up", "tag": "plan", "why": why_refused(log)})
    return None, log


def why_refused(log: list[dict]) -> str:
    """One line on why planning gave up: the last attempt's problems (and the template's, when it was tried)."""
    plans = [e for e in log if e.get("event") == "plan" and e.get("problems")]
    bits = []
    if plans:
        last = plans[-1]
        bits.append(f"{last.get('planner') or 'planner'} attempt {last.get('attempt')}: " +
                    "; ".join(str(x) for x in last["problems"][:6]))
    tp = next((e for e in log if e.get("event") == "template" and e.get("problems")), None)
    if tp:
        bits.append("template: " + "; ".join(str(x) for x in tp["problems"][:3]))
    if any(e.get("event") == "no_planner" for e in log):
        bits.append("no planner")
    return (" | ".join(bits) or "no plan")[:600]
