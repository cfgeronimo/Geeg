"""Prompt builder: one structured prompt per piece of work, shaped for the model family that will run it
(finish plan, step 3 item 3).

A spec says what the work is, never how a given model likes to be asked:

    {"role": who the model is for this piece, "goal": the instruction itself,
     "context": [{"title", "text"}] most useful first, "constraints": [rules],
     "output": {"format": "text"|"markdown"|"json"|"code", "schema": {...}, "words": limit},
     "check": how the result will be checked, "kind": task kind, "example": {"input", "output"}}

`build(spec, model, n_ctx)` turns it into messages with the family's profile: where the role goes (Gemma has
no system turn), how sections are marked (Claude reads XML tags best, the small local models plain labels),
whether thinking is on, how much context fits (only what fits is sent, most useful first), and whether a
worked example is added (small models need one, large ones do not). The dispatcher calls it once the worker
is known, so the same job part reads right on a 2B phone, the laptop model, Claude or a hosted model.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

PROFILES = {
    # Claude: XML sections, long context, no example needed, says what it could not do rather than guessing
    "claude": {"sections": "xml", "system": True, "ctx": 150000, "example": False, "think_kinds": (),
               "extra": ["If something needed is missing, say what is missing instead of guessing."]},
    # Qwen 3.5 (laptop model and most phones): plain labels, thinking only for planning and hard kinds, one example
    "qwen": {"sections": "plain", "system": True, "ctx": 2048, "example": True,
             "think_kinds": ("BIG_THINKING", "LONG_RESEARCH", "CODE_OR_BUILD"),
             "extra": ["Answer directly. Do not repeat the instruction or add a preamble."]},
    # Gemma: no system turn (the role is folded into the user turn), short and literal, thinking off
    "gemma": {"sections": "plain", "system": False, "ctx": 2048, "example": True, "think_kinds": (),
              "extra": ["Answer directly and keep it short."]},
    # hosted free models (GPT-OSS, Llama, Gemini…): Markdown sections; nothing private is added by the caller
    "cloud": {"sections": "markdown", "system": True, "ctx": 6000, "example": False, "think_kinds": (),
              "extra": []},
    "generic": {"sections": "plain", "system": True, "ctx": 2048, "example": True, "think_kinds": (), "extra": []},
}
ROLES = {
    "plan": "You plan work for a team of small language models.",
    "check": "You are a strict checker of another model's work.",
    "merge": "You are an editor who combines partial answers into one complete, well-organised answer.",
    "research": "You are a careful researcher. You state facts and numbers, and you say when you are not sure.",
    "extract": "You pull exactly the requested items out of a text and add nothing.",
    "classify": "You label text. You reply with the label only.",
    "summarize": "You summarise faithfully: every point comes from the text.",
    "draft": "You are a clear writer.",
    "judge": "You compare two answers fairly.",
}
RESERVE_OUT = 96


def family(model: str | None) -> str:
    m = (model or "").lower()
    if "claude" in m:
        return "claude"
    if "qwen" in m:
        return "qwen"
    if "gemma" in m:
        return "gemma"
    if re.search(r"gpt|llama|gemini|nemotron|mistral|deepseek|openai/|groq|:free", m):
        return "cloud"
    return "generic"


def tokens(text: str) -> int:
    return len(text) // 4 + 1


def _section(style: str, title: str, body: str) -> str:
    if style == "xml":
        tag = re.sub(r"[^a-z0-9]+", "_", title.lower()).strip("_") or "section"
        return f"<{tag}>\n{body}\n</{tag}>"
    if style == "markdown":
        return f"## {title}\n{body}"
    return f"{title}:\n{body}"


def fit_context(items: list[dict], budget: int) -> tuple[list[dict], int]:
    """Whole items first, most useful first; the first one that does not fit is cut to what is left. Returns (kept, dropped)."""
    kept, left = [], budget
    for i, it in enumerate(items):
        text = str(it.get("text") or "")
        need = tokens(text) + 8
        if need <= left:
            kept.append({"title": it.get("title") or "Context", "text": text})
            left -= need
        else:
            if left > 60:
                kept.append({"title": it.get("title") or "Context", "text": text[: (left - 12) * 4].rstrip() + " …"})
            return kept, len(items) - len(kept)
    return kept, 0


# ---------- the shared playbook (one file for the N30, the laptop and the workers) ----------
PLAYBOOK_PATHS = (Path(__file__).resolve().parent / "mind-seed" / "playbook.md",      # the laptop's kept mirror first: the app
                  Path(__file__).resolve().parents[2] / "app" / "src" / "main" / "assets" / "mind" / "playbook.md")      # copy can be an older branch's
_playbook: dict = {}


def playbook(path: Path | None = None) -> list[dict]:
    """[{name, when (compiled or None), work (set of job kinds), text}] in file order; [] when the file is missing."""
    src = path or next((p for p in PLAYBOOK_PATHS if p.is_file()), None)
    if src is None:
        return []
    key = (str(src), src.stat().st_mtime)
    if _playbook.get("key") != key:
        secs = []
        for block in re.split(r"^## +", src.read_text(encoding="utf-8"), flags=re.M)[1:]:
            lines = [ln for ln in block.strip().splitlines() if ln.strip()]
            sec = {"name": lines[0].strip(), "when": None, "work": set(), "text": ""}
            body = []
            for ln in lines[1:]:
                if ln.startswith("when:"):
                    try:
                        sec["when"] = re.compile(ln[5:].strip())
                    except re.error:
                        pass
                elif ln.startswith("work:"):
                    sec["work"] = {w.strip() for w in ln[5:].split(",") if w.strip()}
                else:
                    body.append(ln.strip())
            sec["text"] = " ".join(body)
            if sec["text"]:
                secs.append(sec)
        _playbook.update(key=key, secs=secs)
    return _playbook["secs"]


def playbook_full(path: Path | None = None) -> str:
    """The whole playbook, for a model with room (Claude, the laptop model)."""
    return "\n".join("- " + s["text"] for s in playbook(path))


def playbook_for(text: str = "", kind: str = "", path: Path | None = None) -> str:
    """The small cut: the base line plus the one section that fits the request, or the one a job kind needs."""
    secs = playbook(path)
    base = next((s["text"] for s in secs if s["name"] == "base"), "")
    hit = next((s for s in secs if kind and kind in s["work"]), None) or \
        next((s for s in secs if text and s["when"] and s["when"].search(text.lower())), None)
    return "\n".join(x for x in (base, hit["text"] if hit else "") if x)


def build(spec: dict, model: str | None = None, n_ctx: int | None = None, max_tokens: int = 256) -> dict:
    """-> {"messages", "thinking", "family", "dropped"}; "dropped" counts context items that did not fit."""
    fam = family(model)
    p = PROFILES[fam]
    style = p["sections"]
    kind = spec.get("kind") or ""
    out = spec.get("output") or {}
    role = spec.get("role") or ROLES.get(kind, "You are Geeg's helper for one piece of a larger job.")
    rules = list(spec.get("constraints") or []) + list(p["extra"])
    if out.get("words"):
        rules.append(f"At most {int(out['words'])} words.")
    fmt = out.get("format") or "text"
    if fmt == "json":
        rules.append("Reply with JSON only, no other text" + (", matching this schema: " + json.dumps(out["schema"]) if out.get("schema") and fam != "claude" else "."))
    elif fmt == "code":
        rules.append("Reply with the complete code in fenced code blocks, each preceded by its file name.")
    elif fmt == "markdown":
        rules.append("Write in Markdown with headings.")
    system = role + ("\n\n" + _section(style, "Rules", "\n".join("- " + r for r in rules)) if rules else "")
    how = playbook_full() if fam == "claude" else playbook_for(kind=kind)      # a worker gets only the section its job needs
    if how and kind:
        system += "\n\n" + _section(style, "How to work", how)
    if spec.get("check"):
        system += "\n\n" + _section(style, "How this will be checked", spec["check"])
    goal = str(spec.get("goal") or "").strip()
    tail = []
    if fmt == "json" and out.get("schema") and fam == "claude":
        tail.append(_section(style, "Output schema", json.dumps(out["schema"])))
    if p["example"] and spec.get("example"):
        ex = spec["example"]
        tail.append(_section(style, "Example", f"Input: {ex.get('input', '')}\nOutput: {ex.get('output', '')}"))
    window = min(int(n_ctx or p["ctx"]), p["ctx"]) if n_ctx else p["ctx"]
    fixed = tokens(system) + tokens(goal) + sum(tokens(t) for t in tail) + int(max_tokens) + RESERVE_OUT
    kept, dropped = fit_context(list(spec.get("context") or []), max(0, window - fixed))
    body = goal
    if kept:
        body += "\n\n" + "\n\n".join(_section(style, c["title"], c["text"]) for c in kept)
    if tail:
        body += "\n\n" + "\n\n".join(tail)
    if p["system"]:
        messages = [{"role": "system", "content": system}, {"role": "user", "content": body}]
    else:
        messages = [{"role": "user", "content": system + "\n\n" + body}]
    think = spec.get("thinking")
    if think is None:
        think = kind in p["think_kinds"]
    return {"messages": messages, "thinking": bool(think), "family": fam, "dropped": dropped}


def plain(spec: dict) -> str:
    """One string for places that show or store a prompt (logs, the Tasks page)."""
    b = build(spec, None, 100000)
    return b["messages"][-1]["content"]
