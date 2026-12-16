"""Work memory: what a worker learned doing jobs, so it codes and researches better next time.

Saved only after a verified outcome (code decides, not a model's opinion):
  fix       error -> the change that made the tests pass          evidence: the test that passed
  pattern   code that passed its tests                           evidence: the test that passed
  failed    what did not work, for a failure seen more than once  evidence: the test that failed
  lesson    a short lesson (from the laptop's teacher model)      evidence: the task it came from
  source    a fetched page that backed a verified answer         evidence: its URL
  finding   a verified research answer                           evidence: the URLs cited
  question  something still open                                 evidence: the task it came from
  note      a project note
Each item: kind, task type, topic, short text (600 chars at most), evidence, origin (phone id or teacher:<model>),
uses, wins (times it was used in a job that then passed). Near-identical items are merged; an item used 5 times
without a win is dropped; past the cap the least useful, oldest items go first.

Never personal: every item passes `scrub()` on save and again on sync, and anything that looks personal (an email,
a phone number, a street address, a name on the deny list, a personal tag) is dropped, not edited.

The same file is used on the phone (agent.py, ~/geeg/work_memory.db) and on the laptop (agent_hub.py keeps the
combined copy in the coordinator's database).
"""
from __future__ import annotations

import hashlib
import re
import sqlite3
import time

KINDS = ("fix", "pattern", "failed", "lesson", "source", "finding", "question", "note")
CAP = 5000
MAX_TEXT = 600
DROP_AFTER_USES = 5
PERSONAL_TAGS = {"personal", "private", "contact", "contacts", "mail", "email", "memory", "key", "secret", "n30"}
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_PHONE = re.compile(r"(?<![\w.])(?:\+?\d[\s().-]?){9,14}\d(?![\w.])")
_ADDRESS = re.compile(r"\b\d{1,5}\s+(?:[A-Z][a-z]+\s+){1,3}(?:St|Street|Ave|Avenue|Rd|Road|Blvd|Lane|Ln|Dr|Drive|Ct|Way)\b")
# words every task prompt has: they say nothing about what the task is
STOP = set("""a an the and or of to in on for with that this these those it its is are be as by from at into than then
write function returns return given list lists string strings number numbers integer integers int value values test
tests script python code make use using each every which what when where how should must also only one two all any
new result results output input example examples first second called name named answer short""".split())
COLS = ("hid", "kind", "ttype", "topic", "text", "evidence", "origin", "uses", "wins", "created", "used", "ver")


def personal(text: str, tags=(), deny_names=()) -> bool:
    if {str(t).lower() for t in tags or ()} & PERSONAL_TAGS:
        return True
    if _EMAIL.search(text) or _PHONE.search(text) or _ADDRESS.search(text):
        return True
    low = text.lower()
    return any(n and re.search(r"\b" + re.escape(n.lower()) + r"\b", low) for n in deny_names)


def words(text: str) -> list[str]:
    return [w for w in dict.fromkeys(re.findall(r"[a-z][a-z0-9_]{2,}", text.lower())) if w not in STOP]


def item_id(kind: str, text: str, evidence: str) -> str:
    """Same id for near-identical items: case, spacing and punctuation don't count."""
    norm = re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()[:300]
    return hashlib.sha1(f"{kind}|{norm}|{evidence.strip().lower()}".encode()).hexdigest()[:16]


def scrub(items, deny_names=()) -> list[dict]:
    """Keep only well-formed, non-personal work items, cut to size."""
    out = []
    for it in items or []:
        if not isinstance(it, dict) or it.get("kind") not in KINDS:
            continue
        text = str(it.get("text", "")).strip()[:MAX_TEXT]
        ev = str(it.get("evidence") or it.get("key") or "")[:300]
        topic = str(it.get("topic", ""))[:200]
        if not text or personal(" ".join((text, ev, topic)), it.get("tags"), deny_names):
            continue
        out.append({"hid": it.get("hid") or item_id(it["kind"], text, ev), "kind": it["kind"],
                    "ttype": str(it.get("ttype", ""))[:20], "topic": topic, "text": text, "evidence": ev})
    return out


class WorkMemory:
    def __init__(self, path, cap: int = CAP, deny_names=()):
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.cap, self.deny = cap, tuple(deny_names)
        have = [r[1] for r in self.db.execute("PRAGMA table_info(work_memory)")]
        if have and "ver" not in have:  # an earlier layout: start over (it only held test runs)
            self.db.execute("DROP TABLE work_memory")
        try:
            self.db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS work_memory USING fts5(hid UNINDEXED, kind UNINDEXED, "
                            "ttype UNINDEXED, topic, text, evidence, origin UNINDEXED, uses UNINDEXED, wins UNINDEXED, "
                            "created UNINDEXED, used UNINDEXED, ver UNINDEXED)")
            self.fts = True
        except sqlite3.OperationalError:  # sqlite built without FTS5
            self.db.execute("CREATE TABLE IF NOT EXISTS work_memory (" + ", ".join(COLS) + ")")
            self.fts = False
        # ver: the pool's change counter (laptop) or the last pool version synced (phone); gone: pruned items
        self.db.execute("CREATE TABLE IF NOT EXISTS work_memory_meta (k TEXT PRIMARY KEY, v)")
        self.db.execute("CREATE TABLE IF NOT EXISTS work_memory_gone (hid TEXT PRIMARY KEY, ver INTEGER)")
        self.db.commit()

    # ---- versions (the laptop's pool numbers every change; phones catch up from the last number they saw) ----
    def meta(self, k: str, default=0):
        r = self.db.execute("SELECT v FROM work_memory_meta WHERE k=?", (k,)).fetchone()
        return r[0] if r else default

    def set_meta(self, k: str, v) -> None:
        self.db.execute("INSERT OR REPLACE INTO work_memory_meta VALUES (?,?)", (k, v))

    def next_ver(self) -> int:
        v = int(self.meta("ver")) + 1
        self.set_meta("ver", v)
        return v

    def add(self, items, origin: str = "") -> int:
        n = 0
        now = time.time()
        for it in scrub(items, self.deny):
            if self.db.execute("SELECT 1 FROM work_memory WHERE hid=?", (it["hid"],)).fetchone():
                continue
            self.db.execute("INSERT INTO work_memory (" + ", ".join(COLS) + ") VALUES (?,?,?,?,?,?,?,0,0,?,?,?)",
                            (it["hid"], it["kind"], it["ttype"], it["topic"], it["text"], it["evidence"],
                             origin, now, now, self.next_ver()))
            self.db.execute("DELETE FROM work_memory_gone WHERE hid=?", (it["hid"],))
            n += 1
        self.prune()
        self.db.commit()
        return n

    def _drop(self, where: str, args=()) -> None:
        for (h,) in self.db.execute(f"SELECT hid FROM work_memory WHERE {where}", args).fetchall():
            self.db.execute("DELETE FROM work_memory WHERE hid=?", (h,))
            self.db.execute("INSERT OR REPLACE INTO work_memory_gone VALUES (?,?)", (h, self.next_ver()))

    def prune(self, prefer_ttypes=()) -> None:
        self._drop("CAST(uses AS INTEGER) >= ? AND CAST(wins AS INTEGER) = 0", (DROP_AFTER_USES,))
        over = self.db.execute("SELECT COUNT(*) FROM work_memory").fetchone()[0] - self.cap
        if over > 0:  # the least useful, oldest first (a phone keeps its own task types' items longest)
            mine = ",".join("'%s'" % re.sub(r"\W", "", t) for t in prefer_ttypes) or "''"
            self._drop(f"rowid IN (SELECT rowid FROM work_memory ORDER BY (ttype IN ({mine})), "
                       "CAST(wins AS INTEGER), CAST(uses AS INTEGER), CAST(used AS REAL) LIMIT ?)", (over,))

    def search(self, query: str, kinds=KINDS, limit: int = 3, ttype: str | None = None) -> list[dict]:
        """Items that share the task's telling words (not 'write a function that returns'), best first.
        Uses and wins are counted when the job reports back (`credit`), not here."""
        ws = words(query)[:16]
        if not ws:
            return []
        marks = ",".join("?" * len(kinds))
        sel = "SELECT rowid, " + ", ".join(COLS[:6]) + " FROM work_memory"  # hid kind ttype topic text evidence
        if self.fts:
            q = " OR ".join(f'"{w}"' for w in ws)
            rows = self.db.execute(f"{sel} WHERE work_memory MATCH ? AND kind IN ({marks}) ORDER BY rank LIMIT ?",
                                   (q, *kinds, limit * 4)).fetchall()
        else:
            like = " OR ".join("lower(topic || ' ' || text) LIKE ?" for _ in ws)
            rows = self.db.execute(f"{sel} WHERE ({like}) AND kind IN ({marks}) LIMIT ?",
                                   (*[f"%{w}%" for w in ws], *kinds, limit * 4)).fetchall()
        out = []
        for r in rows:
            item = dict(zip(("rowid",) + COLS[:6], r))
            if ttype and item["ttype"] and item["ttype"] != ttype:
                continue
            shared = set(words(item["topic"] + " " + item["text"])) & set(ws)
            if not shared:
                continue
            out.append(item)
            if len(out) >= limit:
                break
        for it in out:
            it.pop("rowid")
        return out

    def credit(self, hids, won: bool) -> None:
        """A job that used these items finished: one more use each, and a win each if it passed."""
        for h in dict.fromkeys(str(h) for h in hids or ()):
            self.db.execute("UPDATE work_memory SET uses=CAST(uses AS INTEGER)+1, wins=CAST(wins AS INTEGER)+?, "
                            "used=?, ver=? WHERE hid=?", (int(bool(won)), time.time(), self.next_ver(), h))
        self.prune()
        self.db.commit()

    def win(self, hids) -> None:
        """A use already counted turned out to be a win (the caller judged a job part good later)."""
        for h in dict.fromkeys(str(h) for h in hids or ()):
            self.db.execute("UPDATE work_memory SET wins=CAST(wins AS INTEGER)+1, ver=? WHERE hid=?",
                            (self.next_ver(), h))
        self.db.commit()

    # ---- pool sync ----
    def changes(self, since: int = 0, limit: int = 2000) -> dict:
        """Laptop side: everything changed after version `since` (items and pruned ids), in version order."""
        rows = self.db.execute("SELECT " + ", ".join(COLS) + " FROM work_memory WHERE CAST(ver AS INTEGER) > ? "
                               "ORDER BY CAST(ver AS INTEGER) LIMIT ?", (int(since), limit)).fetchall()
        items = [dict(zip(COLS, r)) for r in rows]
        top = int(items[-1]["ver"]) if len(items) == limit else int(self.meta("ver"))
        gone = [h for (h,) in self.db.execute("SELECT hid FROM work_memory_gone WHERE ver > ? AND ver <= ?",
                                              (int(since), top))]
        return {"ver": top, "items": items, "gone": gone, "more": len(items) == limit}

    def apply(self, ch: dict, deny_names=(), prefer_ttypes=()) -> int:
        """Phone side: take the pool's changes (filtered again), drop what the pool pruned, remember the version."""
        n = 0
        keep = {i["hid"]: i for i in scrub(ch.get("items"), deny_names or self.deny)}
        for raw in ch.get("items") or []:
            it = keep.get(raw.get("hid"))
            if not it:
                continue
            self.db.execute("DELETE FROM work_memory WHERE hid=?", (it["hid"],))
            self.db.execute("INSERT INTO work_memory (" + ", ".join(COLS) + ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                            (it["hid"], it["kind"], it["ttype"], it["topic"], it["text"], it["evidence"],
                             str(raw.get("origin", ""))[:60], int(raw.get("uses") or 0), int(raw.get("wins") or 0),
                             float(raw.get("created") or 0), float(raw.get("used") or 0), int(raw.get("ver") or 0)))
            n += 1
        for h in ch.get("gone") or []:
            self.db.execute("DELETE FROM work_memory WHERE hid=?", (str(h),))
        self.set_meta("pool_ver", int(ch.get("ver") or 0))
        over = self.db.execute("SELECT COUNT(*) FROM work_memory").fetchone()[0] - self.cap
        if over > 0:  # local cap only: nothing is pruned from the pool for it
            mine = ",".join("'%s'" % re.sub(r"\W", "", t) for t in prefer_ttypes) or "''"
            self.db.execute(f"DELETE FROM work_memory WHERE rowid IN (SELECT rowid FROM work_memory ORDER BY "
                            f"(ttype IN ({mine})), CAST(wins AS INTEGER), CAST(uses AS INTEGER) LIMIT ?)", (over,))
        self.db.commit()
        return n

    def count(self, origin: str | None = None, kind: str | None = None) -> int:
        q, a = "SELECT COUNT(*) FROM work_memory WHERE 1=1", []
        if origin is not None:
            q, a = q + " AND origin=?", a + [origin]
        if kind is not None:
            q, a = q + " AND kind=?", a + [kind]
        return self.db.execute(q, a).fetchone()[0]

    def items(self, limit: int = 100) -> list[dict]:
        return [dict(zip(COLS, r)) for r in self.db.execute(
            "SELECT " + ", ".join(COLS) + " FROM work_memory ORDER BY CAST(created AS REAL) DESC LIMIT ?", (limit,))]

    def wipe(self, origin: str | None = None) -> int:
        n = self.db.execute("SELECT COUNT(*) FROM work_memory" + (" WHERE origin=?" if origin else ""),
                            (origin,) if origin else ()).fetchone()[0]
        self._drop("origin=?" if origin else "1=1", (origin,) if origin else ())  # gone everywhere at next sync
        self.db.commit()
        return n

    def close(self):
        self.db.close()
