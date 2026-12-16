"""Swarm split, layer 1: task intake (docs/SWARM_SPLIT_DESIGN.md section 2).

The job in plain words: look at one request and decide, with code only (no model), how hard it is and
where it should run. Then cut out the personal words so the request can leave the N30 as a task card.

    classify(text)      -> kind, the same rules as the N30's TaskPlacement (first match wins)
    deliverables(text)  -> the named items the answer must contain ("a, b and c", list lines)
    score(text, ...)    -> score 0-10, level 1-5, width, the signs that added points, needs_yes
    route(sc, ...)      -> SOLO_N30 | SOLO_LAPTOP | SPLIT | OUTSIDE (design 2.3)
    scrub(text, names)  -> text with personal words replaced by slots P_1, P_2 ... and the slot map
    fill(text, slots)   -> the reverse of scrub (only ever done on the N30 or the laptop merge)
    make_card(text,...) -> a task.v1 card (contract.card). The slot map never goes into the card.

Width rule (design 2.3 leaves it open): every deliverable counts as independent unless it starts with
an order word ("then", "after that", "before", "next", "finally"), which means it waits on the item
before it. width = max(1, number of independent deliverables).
"""
from __future__ import annotations

import re

from . import contract

# ---------- kind (mirror of TaskPlacement.kt, first match wins) ----------
_I = re.IGNORECASE
KIND_RULES = (
    ("MEDIA_SERVER", re.compile(r"\b(jellyfin|movie|film|tv|episode|media server|homehub|adguard)\b", _I)),
    ("CODE_OR_BUILD", re.compile(r"\b(build|compile|apk|app|code|coding|program|refactor|debug|repo|git|"
                                 r"pull request|deploy|claude code)\b", _I)),
    ("LONG_RESEARCH", re.compile(r"\b(research|deep dive|compare .* and|report on|look into|find everything|"
                                 r"summari[sz]e (this|these|the) (pdf|document|book|article)s?)\b", _I)),
    ("SMALL_SCRIPT", re.compile(r"\b(script|termux|shell|rename (my|the) files|batch)\b", _I)),
    ("OPEN_APP", re.compile(r"\b(open|launch|start|close)\s+\w+", _I)),
    ("PHONE_CONTROL", re.compile(r"\b(wi-?fi|bluetooth|brightness|volume|flashlight|torch|alarm|timer|"
                                 r"do not disturb|airplane|battery)\b", _I)),
    ("BIG_THINKING", re.compile(r"\b(plan|strategy|essay|in detail|step by step|think (it )?through|"
                                r"analy[sz]e|pros and cons)\b", _I)),
)
KINDS = tuple(k for k, _ in KIND_RULES) + ("QUICK_ANSWER",)
_BUILD_WORDS = re.compile(r"\b(build|compile)\b", _I)
_OPEN_FIRST = re.compile(r"^(open|launch|start|close)\b", _I)

# ---------- signs (design 2.2) ----------
HARD = re.compile(r"\b(prove|derive|step by step|trade-?offs?|architecture|design a|strategy|analy[sz]e|in depth|"
                  r"deep dive|debug|refactor|algorithm|optimi[sz]e|legal|contract|diagnos\w+|pros and cons|"
                  r"compare)\b", _I)
_DAYS = r"(monday|tuesday|wednesday|thursday|friday|saturday|sunday|tonight|tomorrow|today)"
_CLOCK = r"(noon|midnight|\d{1,2}:\d{2}\s*(am|pm)?|\d{1,2}\s*(am|pm))"
ORDER = re.compile(rf"\b(then|after|before|by ({_CLOCK}|{_DAYS}|end of (the )?day)|closes at)\b", _I)
ACTION = re.compile(r"\b(text|send|email|message|call|pay|buy|book|delete)\b", _I)
# "text"/"book"/"message"/"call" are often nouns ("the book", "text files", "a call"): those need no yes.
_NOT_VERB_BEFORE = {"a", "an", "the", "this", "that", "these", "those", "my", "your", "his", "her", "our", "their",
                    "its", "of", "in", "on", "per", "plain", "whole", "each", "every", "any", "some", "no", "which",
                    "what", "function", "phone", "video", "api", "system", "rich", "raw"}
_NOT_VERB_AFTER = {"file", "files", "box", "boxes", "field", "fields", "editor", "size", "format", "mode", "list",
                   "lists", "club", "shelf", "case", "string", "strings", "messages", "stack", "queue", "button",
                   "log", "logs", "body", "bodies", "address", "addresses", "template", "templates"}
LEADING_ORDER = re.compile(r"^(then|after that|afterwards|after|before|next|finally)\b", _I)
LONG_WORDS = 220
BIG_FILE_TOKENS = 4000
SOLO_PASS_FLOOR = 0.7


def classify(text: str) -> str:
    """TaskPlacement kind of a request, exactly as TaskPlacement.classify: a request that STARTS with
    open/launch/start/close is OPEN_APP before any other rule ("open jellyfin", "open the camera app"),
    unless it also says build or compile; then the rules in order, first match wins."""
    t = (text or "").strip()
    if _OPEN_FIRST.search(t) and not _BUILD_WORDS.search(t):
        return "OPEN_APP"
    for kind, rx in KIND_RULES:
        if rx.search(t):
            return kind
    return "QUICK_ANSWER"


# ---------- deliverables ----------
_LIST_LINE = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+(.+)$")
_SPLIT = re.compile(r",(?!\d{3}\b)|;|\s+and\s+", _I)          # "1,500" is a number, not a list
MAX_ITEM_WORDS = 12


def _item_part(text: str) -> str:
    """The part of the request that holds the list: after a colon (to the end of that sentence), else the first sentence."""
    t = " ".join((text or "").split())
    colon = re.search(r"(?<!\d):|:(?!\d)", t)             # "10:30" is a time, not a list colon
    if colon:
        t = t[colon.end():]
    m = re.search(r"[.!?](\s|$)", t)
    return t[:m.start()] if m else t


def deliverables(text: str) -> list[str]:
    """Named items the answer must hold. Fewer than 2 items means nothing was named, so []."""
    lines = [m.group(1).strip() for m in map(_LIST_LINE.match, (text or "").splitlines()) if m]
    if len(lines) >= 2:
        items = lines
    else:
        items = _SPLIT.split(_item_part(text))
    out = []
    for it in items:
        it = re.sub(r"^\s*(and|or)\b", "", it.strip(), flags=_I).strip(" .!?;:,")
        if it:
            out.append(" ".join(it.split()[:MAX_ITEM_WORDS]))
    return out if len(out) >= 2 else []


def width(items: list[str]) -> int:
    """Independent deliverables: an item that starts with an order word waits on the one before it."""
    return max(1, sum(1 for it in items if not LEADING_ORDER.match(it)))


def level_of(points: int) -> int:
    return 1 if points <= 1 else 2 if points <= 3 else 3 if points <= 5 else 4 if points <= 7 else 5


def needs_yes(text: str) -> list[str]:
    """Actions that need cfg's yes before they happen (RiskyAction), as lower-case verbs, in order, no repeats."""
    t = text or ""
    seen = []
    for m in ACTION.finditer(t):
        before = re.findall(r"[\w'-]+", t[:m.start()])
        after = re.match(r"[\s-]*([\w']+)", t[m.end():])
        if (before and before[-1].lower() in _NOT_VERB_BEFORE) or (after and after.group(1).lower() in _NOT_VERB_AFTER):
            continue                                         # used as a noun, not an action
        v = m.group(1).lower()
        if v not in seen:
            seen.append(v)
    return seen


def score(text: str, *, kind: str | None = None, input_types: list[str] | None = None,
          past_solo_rate: float | None = None, file_tokens: int = 0) -> dict:
    """Complexity score from the sign table of design 2.2 (code only)."""
    kind = kind or classify(text)
    items = deliverables(text)
    signs: list[tuple[str, int]] = []
    if kind in ("CODE_OR_BUILD", "BIG_THINKING"):
        signs.append((f"kind {kind}", 3))
    elif kind == "LONG_RESEARCH":
        signs.append((f"kind {kind}", 2))
    if items:
        signs.append((f"{len(items)} deliverables", min(3, len(items))))
    if ORDER.search(text or ""):
        signs.append(("order words", 1))
    if HARD.search(text or ""):
        signs.append(("hard words", 2))
    if len((text or "").split()) > LONG_WORDS or file_tokens > BIG_FILE_TOKENS:
        signs.append(("long input", 2))
    if set(input_types or ()) & {"code", "file", "files"}:
        signs.append(("code or file input", 1))
    yes = needs_yes(text)
    if yes:
        signs.append(("action needs yes", 1))
    if past_solo_rate is not None and past_solo_rate < SOLO_PASS_FLOOR:
        signs.append(("past solo pass rate low", 1))
    total = min(10, sum(p for _, p in signs))
    return {"score": total, "level": level_of(total), "width": width(items), "kind": kind,
            "deliverables": items, "signs": signs, "needs_yes": yes}


# ---------- route (design 2.3) ----------
SPLIT_ARMS = ("C", "D")                                      # four-arm loop: C and D are the split arms


def route(sc: dict, *, laptop_up: bool = True, promoted: bool = False, user_split: bool = False,
          test_arm: str | None = None, outside_pick: str | None = None) -> str:
    """Where the task runs. A test arm decides for itself: A phone alone, B laptop alone, C/D split."""
    if outside_pick:
        return "OUTSIDE"
    if not laptop_up:
        return "SOLO_N30"
    arm = (test_arm or "").upper()
    if arm in SPLIT_ARMS:
        return "SPLIT"
    if arm == "A":
        return "SOLO_N30"
    if arm == "B":
        return "SOLO_LAPTOP"
    lvl = sc["level"]
    if lvl <= 2:
        return "SOLO_N30"
    if lvl == 3:
        return "SOLO_LAPTOP"
    if sc.get("width", 1) >= 2 and (promoted or user_split):
        return "SPLIT"
    return "SOLO_LAPTOP"                                     # width 1: one step with votes, laptop checks


# ---------- privacy cut ----------
EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")
PHONE = re.compile(r"(?<![\w+])(?:\+\d{1,3}[\s.-]?)?(?:\(?\d{3}\)?[\s.-]?){1,2}\d{4}(?!\w)")
STREET = re.compile(r"\b\d{1,5}\s+(?:[A-Za-z]+\s+){1,3}(?:street|st|avenue|ave|road|rd|boulevard|blvd|lane|ln|"
                    r"drive|dr|way|court|ct|place|pl|terrace|circle)\b", _I)


def scrub(text: str, names=()) -> tuple[str, dict]:
    """Replace emails, phone numbers, street addresses and the given names with P_1, P_2 ...
    The same value (any case) reuses its slot. Returns (scrubbed text, {"P_1": original})."""
    slots: dict[str, str] = {}
    by_value: dict[str, str] = {}

    def slot_for(m: re.Match) -> str:
        val = m.group(0)
        key = val.lower()
        if key not in by_value:
            by_value[key] = f"P_{len(slots) + 1}"
            slots[by_value[key]] = val
        return by_value[key]

    out = text or ""
    for rx in (EMAIL, PHONE, STREET):
        out = rx.sub(slot_for, out)
    for n in sorted({n.strip() for n in names if n and n.strip()}, key=len, reverse=True):
        out = re.sub(rf"(?<!\w){re.escape(n)}(?!\w)", slot_for, out, flags=_I)
    return out, slots


def fill(text: str, slots: dict) -> str:
    """Put the personal words back. Unknown slots stay as they are."""
    return contract.SLOT.sub(lambda m: slots.get(m.group(0), m.group(0)), text or "")


# ---------- task card ----------
_ROUTE_KEYS = ("laptop_up", "promoted", "user_split", "test_arm", "outside_pick")
_SCORE_KEYS = ("kind", "input_types", "past_solo_rate", "file_tokens")


def make_card(text: str, *, names=(), slots_out: dict | None = None, id: str = "", budget_s: float = 300,
              constraints: list[str] | None = None, spoken: bool = False, **kwargs) -> dict:
    """Score, route and scrub one request into a task.v1 card. Pass slots_out={} to get the slot map back
    (it stays on the N30); the card only lists the slot keys. Other kwargs go to score() or route()."""
    bad = set(kwargs) - set(_ROUTE_KEYS) - set(_SCORE_KEYS)
    if bad:
        raise TypeError(f"unknown arguments: {sorted(bad)}")
    goal, slots = scrub(text, names)
    if slots_out is not None:
        slots_out.update(slots)
    sc = score(goal, **{k: v for k, v in kwargs.items() if k in _SCORE_KEYS})
    rt = route(sc, **{k: v for k, v in kwargs.items() if k in _ROUTE_KEYS})
    return contract.card(goal, level=sc["level"], kind=sc["kind"], route=rt, deliverables=sc["deliverables"],
                         input_types=kwargs.get("input_types"), constraints=constraints, needs_yes=sc["needs_yes"],
                         slots=slots, spoken=spoken, budget_s=budget_s, outside_ok=bool(kwargs.get("outside_pick")),
                         id=id, score=sc["score"], width=sc["width"])
