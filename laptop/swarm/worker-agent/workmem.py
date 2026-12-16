"""Work memory: what a worker learned doing jobs, so it codes and researches better next time.

Work only: error -> fix, code patterns, project notes, scorecard lessons, checked sources, findings, open
questions. Never personal: every item passes `scrub()` on save and again on sync, and anything that looks personal
(an email, a phone number, a street address, a name on the deny list, a personal tag) is dropped, not edited.

The same file is used on the phone (agent.py, ~/geeg/work_memory.db) and on the laptop (agent_hub.py keeps the
combined copy in the coordinator's database).
"""
from __future__ import annotations

import re
import sqlite3
import time

KINDS = ("fix", "pattern", "note", "lesson", "source", "finding", "question")
CAP = 5000
PERSONAL_TAGS = {"personal", "private", "contact", "contacts", "mail", "email", "memory", "key", "secret", "n30"}
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_PHONE = re.compile(r"(?<![\w.])(?:\+?\d[\s().-]?){9,14}\d(?![\w.])")
_ADDRESS = re.compile(r"\b\d{1,5}\s+(?:[A-Z][a-z]+\s+){1,3}(?:St|Street|Ave|Avenue|Rd|Road|Blvd|Lane|Ln|Dr|Drive|Ct|Way)\b")


def personal(text: str, tags=(), deny_names=()) -> bool:
    if {str(t).lower() for t in tags or ()} & PERSONAL_TAGS:
        return True
    if _EMAIL.search(text) or _PHONE.search(text) or _ADDRESS.search(text):
        return True
    low = text.lower()
    return any(n and re.search(r"\b" + re.escape(n.lower()) + r"\b", low) for n in deny_names)


def scrub(items, deny_names=()) -> list[dict]:
    """Keep only well-formed, non-personal work items."""
    out = []
    for it in items or []:
        if not isinstance(it, dict) or it.get("kind") not in KINDS:
            continue
        text = str(it.get("text", ""))[:4000].strip()
        key = str(it.get("key", ""))[:500]
        if not text or personal(text + " " + key, it.get("tags"), deny_names):
            continue
        out.append({"kind": it["kind"], "text": text, "key": key, "topic": str(it.get("topic", ""))[:200]})
    return out


class WorkMemory:
    def __init__(self, path, cap: int = CAP, deny_names=()):
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.cap, self.deny = cap, tuple(deny_names)
        try:
            self.db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS work_memory USING fts5(kind UNINDEXED, topic, text, key, "
                            "origin UNINDEXED, uses UNINDEXED, created UNINDEXED, used UNINDEXED)")
            self.fts = True
        except sqlite3.OperationalError:  # sqlite built without FTS5
            self.db.execute("CREATE TABLE IF NOT EXISTS work_memory (kind, topic, text, key, origin, uses, created, used)")
            self.fts = False
        self.db.commit()

    def add(self, items, origin: str = "") -> int:
        n = 0
        now = time.time()
        for it in scrub(items, self.deny):
            dup = self.db.execute("SELECT rowid FROM work_memory WHERE kind=? AND text=? AND key=?",
                                  (it["kind"], it["text"], it["key"])).fetchone()
            if dup:
                continue
            self.db.execute("INSERT INTO work_memory (kind, topic, text, key, origin, uses, created, used) VALUES (?,?,?,?,?,0,?,?)",
                            (it["kind"], it["topic"], it["text"], it["key"], origin, now, now))
            n += 1
        over = self.db.execute("SELECT COUNT(*) FROM work_memory").fetchone()[0] - self.cap
        if over > 0:  # drop the least used, oldest first
            self.db.execute("DELETE FROM work_memory WHERE rowid IN (SELECT rowid FROM work_memory ORDER BY CAST(uses AS INTEGER), "
                            "CAST(used AS REAL) LIMIT ?)", (over,))
        self.db.commit()
        return n

    def search(self, query: str, kinds=KINDS, limit: int = 4) -> list[dict]:
        words = [w for w in re.findall(r"[a-z0-9_]{3,}", query.lower())][:12]
        if not words:
            return []
        marks = ",".join("?" * len(kinds))
        if self.fts:
            q = " OR ".join(f'"{w}"' for w in words)
            rows = self.db.execute(f"SELECT rowid, kind, topic, text, key FROM work_memory WHERE work_memory MATCH ? AND kind IN ({marks}) "
                                   "ORDER BY rank LIMIT ?", (q, *kinds, limit)).fetchall()
        else:
            like = " OR ".join("lower(topic || ' ' || text) LIKE ?" for _ in words)
            rows = self.db.execute(f"SELECT rowid, kind, topic, text, key FROM work_memory WHERE ({like}) AND kind IN ({marks}) "
                                   "LIMIT ?", (*[f"%{w}%" for w in words], *kinds, limit)).fetchall()
        now = time.time()
        for r in rows:
            self.db.execute("UPDATE work_memory SET uses=CAST(uses AS INTEGER)+1, used=? WHERE rowid=?", (now, r[0]))
        self.db.commit()
        return [{"kind": k, "topic": t, "text": x, "key": y} for _, k, t, x, y in rows]

    def count(self, origin: str | None = None) -> int:
        if origin is None:
            return self.db.execute("SELECT COUNT(*) FROM work_memory").fetchone()[0]
        return self.db.execute("SELECT COUNT(*) FROM work_memory WHERE origin=?", (origin,)).fetchone()[0]

    def wipe(self, origin: str | None = None) -> int:
        cur = self.db.execute("DELETE FROM work_memory" + (" WHERE origin=?" if origin else ""), (origin,) if origin else ())
        self.db.commit()
        return cur.rowcount

    def close(self):
        self.db.close()
