"""Lessons with states and counts (finish plan 7.9, smallest form).

A lesson is a memory item of category LESSON. Two kinds:
  cfg's own   cfg said or typed it (sources cfg, chat, teach, n30, persona, seed). Always followed, never counted out,
              never sent to a worker phone.
  learned     from the nightly reflection or from evidence seen twice. It starts on trial. For each model family it
              is proven after it helped at least twice and more often than it hurt, and retired after 5 uses with
              no help. A retired lesson never enters a prompt again.

Counts come from code: a checked answer that passed with the lesson in front of the model is a help, a failed one a
hurt; cfg's thumbs up or down counts the same way. No model edits this book.

Evidence (H15): a correction is kept as evidence first and becomes a lesson only when the same thing is seen twice.
"No, thanks" and the like save nothing.
"""
from __future__ import annotations

import json
import re
import time

import recall

SCHEMA = """
CREATE TABLE IF NOT EXISTS lesson_use(mid INTEGER NOT NULL, family TEXT NOT NULL, uses INTEGER DEFAULT 0, helped INTEGER DEFAULT 0,
  hurt INTEGER DEFAULT 0, PRIMARY KEY(mid, family));
CREATE TABLE IF NOT EXISTS lesson_evidence(id INTEGER PRIMARY KEY, text TEXT NOT NULL, kw TEXT NOT NULL, source TEXT, at REAL,
  seen INTEGER DEFAULT 1, mid INTEGER);
"""
CFG_SOURCES = ("cfg", "chat", "teach", "n30", "persona", "seed")
CAP_TOKENS = 150            # the lessons' share of the always-on block
ABOUT = 6                   # lines about cfg (pinned, SELF) that are always there
MAX_TRIAL = 2               # lessons on trial in one prompt
PROVEN_HELPS, RETIRE_USES = 2, 5
NOTHING = re.compile(r"^\s*(no+|nope|nah|no,? thanks?( you)?|never ?mind|nothing|it'?s fine|all good|ok(ay)?|thanks?( you)?|stop|cancel)\W*$", re.I)


def ready(mind):
    if not getattr(mind, "_lessons_ready", False):
        with mind.lock:
            mind.db.executescript(SCHEMA)
        mind._lessons_ready = True


def counts(mind, mid: int, family: str) -> dict:
    ready(mind)
    r = mind.q("SELECT uses, helped, hurt FROM lesson_use WHERE mid=? AND family=?", (mid, family))
    return r[0] if r else {"uses": 0, "helped": 0, "hurt": 0}


def learned_texts(mind) -> set:
    """Lessons the laptop itself proposed (reflection, evidence) and the phone saved: they come back with the phone
    as their source, but they are learned, not cfg's own words."""
    try:
        return {r["t"] for r in mind.q("SELECT lower(text) AS t FROM suggestion WHERE category='LESSON' AND COALESCE(explicit, 0)=0")}
    except Exception:      # no phone link yet: the suggestion table has no such column
        return set()


def origin(mind, mid: int) -> str | None:
    try:
        r = mind.q("SELECT origin FROM synced WHERE mid=? AND gone=0 LIMIT 1", (mid,))
    except Exception:      # no phone link, or a link from before the phone sent it
        return None
    return r[0]["origin"] if r else None


def is_learned(m: dict, learned: set) -> bool:
    if m.get("origin") in ("cfg", "seed"):      # the phone says who first said it
        return False
    if m.get("origin") in ("geeg", "laptop"):
        return True
    return (m.get("source") or "cfg") not in CFG_SOURCES or (m.get("text") or "").lower() in learned


def state_of(source: str | None, n: dict, learned: bool | None = None) -> str:
    if not learned if learned is not None else (source or "cfg") in CFG_SOURCES:
        return "cfg"
    if n["helped"] >= PROVEN_HELPS and n["helped"] > n["hurt"]:
        return "proven"
    if n["uses"] >= RETIRE_USES and n["helped"] == 0:
        return "retired"
    return "trial"


def listing(mind, family: str) -> list[dict]:
    """Every lesson with its state and counts for this model family (for the Memory page and for tests)."""
    ready(mind)
    out, lt = [], learned_texts(mind)
    for m in mind.q("SELECT id, text, source, pinned, updated FROM memory WHERE forgotten=0 AND superseded IS NULL AND category='LESSON' ORDER BY updated DESC"):
        m["origin"] = origin(mind, m["id"])
        n = counts(mind, m["id"], family)
        out.append({**m, **n, "state": state_of(m["source"], n, is_learned(m, lt))})
    return out


def core(mind, family: str, cap_tokens: int = CAP_TOKENS) -> list[dict]:
    """The always-on block: the lines about cfg first, then lessons inside the cap. cfg's own lessons come before
    proven ones (best record first), then at most two on trial. Retired lessons stay out."""
    about = mind.q("SELECT id, category, text FROM memory WHERE forgotten=0 AND superseded IS NULL AND category<>'LESSON' AND (pinned=1 OR category='SELF') "
                   "ORDER BY pinned DESC, updated DESC LIMIT ?", (ABOUT,))
    ls = listing(mind, family)
    order = ([l for l in ls if l["pinned"]] + [l for l in ls if l["state"] == "cfg" and not l["pinned"]]
             + sorted((l for l in ls if l["state"] == "proven" and not l["pinned"]), key=lambda l: l["hurt"] - l["helped"])
             + [l for l in ls if l["state"] == "trial" and not l["pinned"]][:MAX_TRIAL])
    used, picked = 0, []
    for l in order:
        if l["state"] == "retired":
            continue
        cost = len(l["text"]) // 4 + 6
        if used + cost > cap_tokens:
            continue
        used += cost
        picked.append({"id": l["id"], "category": "LESSON", "text": l["text"]})
    return about + picked


def record(mind, mids, family: str, helped: bool) -> int:
    """A checked answer, or cfg's thumb: a help or a hurt for the learned lessons that were in the prompt."""
    ready(mind)
    ids = [int(i) for i in mids or [] if isinstance(i, int)]
    if not ids:
        return 0
    rows = mind.q(f"SELECT id, source, text FROM memory WHERE category='LESSON' AND id IN ({','.join('?' * len(ids))})", tuple(ids))
    n, lt = 0, learned_texts(mind)
    for r in rows:
        r["origin"] = origin(mind, r["id"])
        if not is_learned(r, lt):
            continue
        mind.x("INSERT INTO lesson_use(mid, family, uses, helped, hurt) VALUES(?,?,1,?,?) ON CONFLICT(mid, family) DO UPDATE SET "
               "uses=uses+1, helped=helped+excluded.helped, hurt=hurt+excluded.hurt", (r["id"], family, int(helped), int(not helped)))
        n += 1
    return n


def evidence(mind, text: str, source: str = "feedback", add=None, now=time.time) -> dict:
    """A correction. -> {"saved": None | "evidence" | "lesson", "seen", "memory"?}. add(text) saves the lesson (with a
    phone linked the laptop only suggests it to the phone); the default writes it to the laptop's memory on trial."""
    ready(mind)
    text = " ".join((text or "").split())[:500]
    kw = set(recall.keywords(text))
    if NOTHING.match(text) or len(kw) < 2:
        return {"saved": None, "seen": 0}
    for e in mind.q("SELECT id, kw, seen, mid FROM lesson_evidence ORDER BY at DESC LIMIT 200"):
        old = set(json.loads(e["kw"]))
        if len(kw & old) / min(len(kw), len(old)) >= 0.6:
            seen = e["seen"] + 1
            mind.x("UPDATE lesson_evidence SET seen=?, at=? WHERE id=?", (seen, now(), e["id"]))
            if seen >= 2 and not e["mid"]:
                m = add(text) if add else mind.add("LESSON", text, source="evidence")
                mind.x("UPDATE lesson_evidence SET mid=? WHERE id=?", (m["id"] if isinstance(m, dict) and isinstance(m.get("id"), int) else -1, e["id"]))
                return {"saved": "lesson", "seen": seen, **({"memory": m} if isinstance(m, dict) else {})}
            return {"saved": "evidence", "seen": seen}
    mind.x("INSERT INTO lesson_evidence(text, kw, source, at) VALUES(?,?,?,?)", (text, json.dumps(sorted(kw)), source, now()))
    return {"saved": "evidence", "seen": 1}
