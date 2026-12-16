"""Swarm split: putting the verified step answers back together (design section 9, layer 8).

Only verified answers come in: a dict step id -> {answer, votes, checker, code_verified} (plus optional
"against", "unsure", "options"). Unverified answers are never shown to the merge model.

    code jobs     code joins the code parts (imports on top, one copy of each function); the model only writes
                  a short explanation
    short merges  one call of at most 400 tokens
    long/report   one call per piece (a group of steps, in plan order), each capped, joined by code
                  (the laptop gate keeps its own 60 s rests between calls)

score() rates the merge (1.0 code-verified, 0.8 vote lead + checker pass, 0.6 checker pass or vote lead alone,
0.3 unverified, times coverage of the named deliverables); explain() writes the one plain line for cfg;
should_fallback() says when the laptop should answer solo instead.
"""
from __future__ import annotations

import ast
import math
import re

from . import codeops

ANSWER_CHARS = 1200          # per step in a merge prompt, to keep the prompt compact
EXPLAIN_TOKENS = 120
_NUM_WORDS = {2: "two", 3: "three", 4: "four", 5: "five"}


# ---------- code assembly ----------
def _imports_first(lines: list[str]) -> tuple[list[str], list[str]]:
    """Line-based fallback for a part that does not parse."""
    imps = [x.strip() for x in lines if re.match(r"(import\s|from\s+\S+\s+import\s)", x)]
    rest = [x for x in lines if not re.match(r"(import\s|from\s+\S+\s+import\s)", x)]
    return imps, rest


def _blocks(code: str) -> tuple[list[str], list[tuple[str | None, str]]]:
    """(import lines, [(definition name or None, source)]) for one part."""
    lines = code.splitlines()
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError):      # junk, NUL bytes, deep nesting
        imps, rest = _imports_first(lines)
        return imps, [(None, "\n".join(rest).strip())]
    imps, body = [], []
    for node in tree.body:
        start = min([node.lineno] + [d.lineno for d in getattr(node, "decorator_list", [])])
        src = "\n".join(lines[start - 1:node.end_lineno])
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            imps += [x.strip() for x in src.splitlines() if x.strip()] if isinstance(node, ast.Import) else [src.strip()]
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            body.append((node.name, src))
        else:
            body.append((None, src))
    return imps, body


def assemble_code(parts: list[str]) -> str:
    """Join verified code parts in order: imports moved to the top once each (__future__ first), and a function
    or class defined twice kept only in its last version, at the place of that last version."""
    imports: list[str] = []
    body: list[tuple[str | None, str]] = []
    for part in parts:
        imps, blocks = _blocks(codeops.extract_code(part or ""))
        imports += [i for i in imps if i not in imports]
        body += [b for b in blocks if b[1].strip()]
    last = {name: i for i, (name, _) in enumerate(body) if name}
    kept = [src for i, (name, src) in enumerate(body) if not name or last[name] == i]
    imports.sort(key=lambda x: 0 if x.startswith("from __future__") else 1)
    head = "\n".join(imports)
    return ((head + "\n\n\n") if head else "") + "\n\n\n".join(kept).strip() + "\n"


# ---------- prompts ----------
def _proof(v: dict) -> str:
    if v.get("unsure"):
        return "not sure"
    if v.get("code_verified"):
        return "checked by code"
    bits = []
    if int(v.get("votes") or 0) >= 2:
        bits.append(f"{v['votes']} agree")
    if v.get("checker") is True:
        bits.append("checker pass")
    return ", ".join(bits) or "unchecked"


def _usable(v) -> bool:
    return isinstance(v, dict) and v.get("ok", True) is not False and (
        v.get("answer") not in (None, "") or v.get("options"))


def _steps(plan: dict) -> list[dict]:
    by_id = {s["id"]: s for s in plan.get("steps") or []}
    order = (plan.get("merge") or {}).get("order") or list(by_id)
    return [by_id[i] for i in order if i in by_id]


def merge_prompt(plan: dict, verified: dict, piece: list[str] | None = None, max_tokens: int | None = None) -> str:
    """The merge model's prompt: the job, then each verified step (id, title, how it was checked, answer).
    Steps missing from `verified` (or marked not ok) are left out, never shown raw."""
    n = int(max_tokens or (plan.get("merge") or {}).get("max_tokens") or 400)
    lines = []
    for s in _steps(plan):
        v = verified.get(s["id"])
        if (piece and s["id"] not in piece) or not _usable(v):
            continue
        if v.get("unsure") and v.get("options"):
            ans = " OR ".join(str(o)[:ANSWER_CHARS // 2] for o in v["options"][:2])
        else:
            ans = str(v.get("answer"))[:ANSWER_CHARS]
        lines.append(f"[{s['id']}] {s.get('title', '').strip()} ({_proof(v)}):\n{ans.strip()}")
    head = ("Write the final answer to the job from these checked results. Use only them; add no new facts. "
            "Where a result says 'not sure', give both options and say so. ")
    if piece:
        head += "This is one section of a longer answer: cover only these results. "
    return f"{head}Write at most {n} tokens.\n\nJob: {plan.get('goal', '').strip()}\n\n" + "\n\n".join(lines)


def _pieces(plan: dict, verified: dict, max_tokens: int) -> list[list[str]]:
    """Default pieces: enough calls for the plan's merge length (each <= max_tokens), else two steps a piece."""
    ids = [s["id"] for s in _steps(plan) if _usable(verified.get(s["id"]))]
    if not ids:
        return []
    want = int((plan.get("merge") or {}).get("max_tokens") or max_tokens)
    n = math.ceil(want / max_tokens) if want > max_tokens else math.ceil(len(ids) / 2)
    n = max(1, min(n, len(ids)))
    return [ids[i * len(ids) // n:(i + 1) * len(ids) // n] for i in range(n)]


def merge(plan: dict, verified: dict, ask, *, max_tokens: int = 400, pieces: list[list[str]] | None = None) -> dict:
    """ask(prompt, max_tokens) -> text. -> {"text", "calls", "pieces"}."""
    m = plan.get("merge") or {}
    style = m.get("style") or "answer"
    if style == "code":
        parts = [verified[s["id"]]["answer"] for s in _steps(plan)
                 if _usable(verified.get(s["id"])) and (s.get("output") or {}).get("format") == "code"]
        code = assemble_code(parts)
        note = ask(f"In two or three plain sentences, say what this code does and how to use it. "
                   f"Write at most {EXPLAIN_TOKENS} tokens.\n\nJob: {plan.get('goal', '').strip()}\n\n"
                   f"```python\n{code[:4000]}```", min(max_tokens, EXPLAIN_TOKENS))
        return {"text": f"```python\n{code}```\n\n{(note or '').strip()}".strip(), "calls": 1, "pieces": 1}
    long_ = style == "report" or int(m.get("max_tokens") or max_tokens) > max_tokens or pieces
    if long_:
        groups = [g for g in (pieces or _pieces(plan, verified, max_tokens)) if g]
        texts = [(ask(merge_prompt(plan, verified, g, max_tokens), max_tokens) or "").strip() for g in groups]
        return {"text": "\n\n".join(t for t in texts if t), "calls": len(groups), "pieces": len(groups)}
    text = ask(merge_prompt(plan, verified, None, max_tokens), max_tokens) or ""
    return {"text": text.strip(), "calls": 1, "pieces": 1}


# ---------- score, explain, fallback ----------
def step_score(v: dict | None) -> float:
    if not _usable(v):
        return 0.0
    if v.get("unsure"):
        return 0.3
    if v.get("code_verified"):
        return 1.0
    lead = int(v.get("votes") or 0) - int(v.get("against") or 0) >= 2
    if lead and v.get("checker") is True:
        return 0.8
    if v.get("checker") is True or lead:
        return 0.6
    return 0.3


_STOP = {"the", "and", "for", "with", "that", "this", "from", "into", "your", "a", "an", "of", "to", "in", "on"}


def _present(name: str, hay: str) -> bool:
    words = [w for w in re.findall(r"[a-z0-9]+", name.lower()) if len(w) >= 3 and w not in _STOP]
    if not words:
        return True
    return sum(1 for w in words if w in hay) * 2 >= len(words)


def coverage(plan: dict, verified: dict, deliverables, text: str = "") -> float:
    """deliverables: names (looked for in the merged text, verified answers and their step titles) or a dict
    name -> present (bool). No deliverables named: 1.0."""
    if isinstance(deliverables, dict):
        return (sum(1 for x in deliverables.values() if x) / len(deliverables)) if deliverables else 1.0
    names = list(deliverables or [])
    if not names:
        return 1.0
    titles = {s["id"]: s.get("title", "") for s in plan.get("steps") or []}
    hay = " ".join([text] + [f"{titles.get(i, '')} {v.get('answer', '')}" for i, v in verified.items() if _usable(v)]).lower()
    return sum(1 for n in names if _present(n, hay)) / len(names)


def score(plan: dict, verified: dict, deliverables=None, text: str = "") -> float:
    """Mean step score over the plan's steps (a step with no verified answer scores 0) times coverage."""
    steps = plan.get("steps") or []
    if not steps:
        return 0.0
    mean = sum(step_score(verified.get(s["id"])) for s in steps) / len(steps)
    return round(mean * coverage(plan, verified, deliverables, text), 3)


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def explain(plan: dict, verified: dict, devices_used, seconds: float) -> str:
    """One plain line: "Split into 4 parts on 3 phones; 3 checked by running the code, 1 by two phones agreeing; 41 s."""
    steps = plan.get("steps") or []
    devs = list(devices_used) if not isinstance(devices_used, int) else [f"P{i}" for i in range(1, devices_used + 1)]
    phones = len({d for d in devs if re.fullmatch(r"P\d+", str(d))})
    others = len(set(devs)) - phones
    where = " and ".join(x for x in [_plural(phones, "phone") if phones else "",
                                      "the laptop" if others == 1 else (f"{others} other devices" if others else "")] if x)
    code = votes = checked = unsure = loose = missing = 0
    vote_n = []
    for s in steps:
        v = verified.get(s["id"])
        if not _usable(v):
            missing += 1
        elif v.get("unsure"):
            unsure += 1
        elif v.get("code_verified"):
            code += 1
        elif int(v.get("votes") or 0) >= 2:
            votes += 1
            vote_n.append(int(v["votes"]))
        elif v.get("checker") is True:
            checked += 1
        else:
            loose += 1
    bits = []
    if code:
        bits.append(f"{code} checked by running the code")
    if votes:
        bits.append(f"{votes} by {_NUM_WORDS.get(min(vote_n), str(min(vote_n)))} phones agreeing")
    if checked:
        bits.append(f"{checked} by a checker model")
    if unsure:
        bits.append(f"{unsure} not sure")
    if loose:
        bits.append(f"{loose} unchecked")
    if missing:
        bits.append(f"{missing} not answered")
    head = f"Split into {_plural(len(steps), 'part')}" + (f" on {where}" if where else "")
    return "; ".join([head] + ([", ".join(bits)] if bits else []) + [f"{round(float(seconds or 0)):d} s"]) + "."


def should_fallback(score: float, final_ok: bool | None, budget_left: float | None) -> bool:
    """True: the laptop answers solo (or the baseline answer is used) and the split counts as a loss.
    final_ok None means no final check ran; budget_left None means no budget was set."""
    return score < 0.5 or final_ok is False or (budget_left is not None and budget_left <= 0)
