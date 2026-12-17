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
uses, wins (times it was used in a job that then passed). Near-identical items are merged; past the cap the least
useful, oldest items go first.

States (plan 7.9, one learning loop): every item is on `trial` when it arrives, `proven` for a model family once it
helped at least twice and more often than it hurt, `retired` for a family after 5 uses there with no help (and
everywhere once retired in every family it was tried in). Counts per family: uses, helped, hurt. Scope: `all`,
`family:<qwen|gemma|...>` or `device:<P3>`. Real work gets proven items only; trial items go to practice jobs.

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
DROP_AFTER_USES = 5  # retired (for that family) after this many uses with no help
PROVEN_HELPED = 2
STATES = ("trial", "proven", "retired")
PERSONAL_SOURCES = {"cfg", "user", "owner", "chat", "voice", "n30", "laptop-chat", "cfg-words"}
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
        if it.get("personal") in (True, 1, "1", "true", "yes") or \
                str(it.get("source") or "").lower().split(":")[0] in PERSONAL_SOURCES:
            continue  # marked personal, or cfg's own words: never in the workers' pool
        scope = str(it.get("scope") or "all")
        if not re.fullmatch(r"all|family:[a-z0-9]+|device:P\d+", scope):
            scope = "all"
        out.append({"hid": it.get("hid") or item_id(it["kind"], text, ev), "kind": it["kind"],
                    "ttype": str(it.get("ttype", ""))[:20], "topic": topic, "text": text, "evidence": ev,
                    "state": it.get("state") if it.get("state") in STATES else "trial", "scope": scope,
                    "source": str(it.get("source") or "")[:60]})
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
        # 7.9: base state (trial | proven from the rule book | retired), scope, source; counts per model family
        self.db.execute("CREATE TABLE IF NOT EXISTS work_memory_state (hid TEXT PRIMARY KEY, state TEXT, scope TEXT, "
                        "source TEXT)")
        self.db.execute("CREATE TABLE IF NOT EXISTS work_memory_family (hid TEXT, family TEXT, uses INTEGER DEFAULT 0, "
                        "helped INTEGER DEFAULT 0, hurt INTEGER DEFAULT 0, PRIMARY KEY (hid, family))")
        self.db.commit()

    # ---- states (7.9) ----
    def base(self, hid: str) -> tuple:
        r = self.db.execute("SELECT state, scope, source FROM work_memory_state WHERE hid=?", (hid,)).fetchone()
        return r or ("trial", "all", "")

    def families(self, hid: str) -> dict:
        return {f: {"uses": u, "helped": h, "hurt": x} for f, u, h, x in self.db.execute(
            "SELECT family, uses, helped, hurt FROM work_memory_family WHERE hid=?", (hid,))}

    def state_for(self, hid: str, family: str | None = None) -> str:
        """The item's state for one model family (None: its overall state)."""
        base, _, _ = self.base(hid)
        if base == "retired":
            return "retired"
        fams = self.families(hid)
        if family is None:
            return base
        c = fams.get(family)
        if c and c["uses"] >= DROP_AFTER_USES and c["helped"] == 0:
            return "retired"
        if c and c["helped"] >= PROVEN_HELPED and c["helped"] > c["hurt"]:
            return "proven"
        return base

    def _restate(self, hid: str) -> None:
        """States are worked out from the per-family counts when asked (state_for, overall); the base state is set
        only by whoever added the item (trial, or proven from the rule book)."""

    def overall(self, hid: str) -> str:
        """For the rule book: proven if proven in some family; retired once retired in every family it was tried in
        (an untried family still gets it on trial)."""
        base = self.base(hid)[0]
        fams = self.families(hid)
        if base == "retired" or not fams:
            return base
        st = [self.state_for(hid, f) for f in fams]
        return "proven" if "proven" in st else "retired" if all(v == "retired" for v in st) else base

    def in_scope(self, scope: str, family: str | None, device: str | None) -> bool:
        return scope in ("", "all", None) or scope == f"family:{family}" or scope == f"device:{device}"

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
            self.db.execute("INSERT OR REPLACE INTO work_memory_state VALUES (?,?,?,?)",
                            (it["hid"], "proven" if it["state"] == "proven" else "trial", it["scope"],
                             it["source"] or origin))
            n += 1
        self.prune()
        self.db.commit()
        return n

    def _drop(self, where: str, args=()) -> None:
        for (h,) in self.db.execute(f"SELECT hid FROM work_memory WHERE {where}", args).fetchall():
            self.db.execute("DELETE FROM work_memory WHERE hid=?", (h,))
            self.db.execute("INSERT OR REPLACE INTO work_memory_gone VALUES (?,?)", (h, self.next_ver()))

    def prune(self, prefer_ttypes=()) -> None:
        # retired items stay (the laptop's rule book reads them); only the cap removes items
        over = self.db.execute("SELECT COUNT(*) FROM work_memory").fetchone()[0] - self.cap
        if over > 0:  # the least useful, oldest first (a phone keeps its own task types' items longest)
            mine = ",".join("'%s'" % re.sub(r"\W", "", t) for t in prefer_ttypes) or "''"
            self._drop(f"rowid IN (SELECT rowid FROM work_memory ORDER BY (ttype IN ({mine})), "
                       "CAST(wins AS INTEGER), CAST(uses AS INTEGER), CAST(used AS REAL) LIMIT ?)", (over,))

    def search(self, query: str, kinds=KINDS, limit: int = 3, ttype: str | None = None, family: str | None = None,
               states=("trial", "proven"), device: str | None = None) -> list[dict]:
        """Items that share the task's telling words (not 'write a function that returns'), best first, in one of
        `states` for this model family and in scope for this family/device. Uses are counted when the job reports
        back (`credit`), not here."""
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
            if self.state_for(item["hid"], family) not in states or \
                    not self.in_scope(self.base(item["hid"])[1], family, device):
                continue
            out.append(item)
            if len(out) >= limit:
                break
        for it in out:
            it.pop("rowid")
            it["state"] = self.state_for(it["hid"], family)
        return out

    def credit(self, hids, won: bool | None, family: str = "unknown") -> None:
        """A job that used these items finished: one more use each (for this model family), helped if it passed,
        hurt if it failed a check, neither if nothing judged it (yet)."""
        for h in dict.fromkeys(str(h) for h in hids or ()):
            self.db.execute("UPDATE work_memory SET uses=CAST(uses AS INTEGER)+1, wins=CAST(wins AS INTEGER)+?, "
                            "used=?, ver=? WHERE hid=?", (int(won is True), time.time(), self.next_ver(), h))
            self.db.execute("INSERT OR IGNORE INTO work_memory_family (hid, family) VALUES (?,?)", (h, family))
            self.db.execute("UPDATE work_memory_family SET uses=uses+1, helped=helped+?, hurt=hurt+? "
                            "WHERE hid=? AND family=?", (int(won is True), int(won is False), h, family))
            self._restate(h)
        self.prune()
        self.db.commit()

    def outcome(self, hids, passed: bool, family: str = "unknown") -> None:
        """A use already counted was judged later (a job part's outcome): helped or hurt."""
        for h in dict.fromkeys(str(h) for h in hids or ()):
            self.db.execute("UPDATE work_memory SET wins=CAST(wins AS INTEGER)+?, ver=? WHERE hid=?",
                            (int(bool(passed)), self.next_ver(), h))
            self.db.execute("INSERT OR IGNORE INTO work_memory_family (hid, family) VALUES (?,?)", (h, family))
            self.db.execute("UPDATE work_memory_family SET helped=helped+?, hurt=hurt+? WHERE hid=? AND family=?",
                            (int(bool(passed)), int(not passed), h, family))
            self._restate(h)
        self.db.commit()

    def win(self, hids) -> None:
        self.outcome(hids, True)

    def pool(self, state: str | None = None, limit: int = 500) -> list[dict]:
        """Read-only view for the laptop's rule book: items with base state, scope, source and per-family counts."""
        out = []
        for it in self.items(limit=CAP):
            _, scope, src = self.base(it["hid"])
            st = self.overall(it["hid"])
            if state and st != state:
                continue
            out.append(dict(it, state=st, scope=scope, source=src, families=self.families(it["hid"]),
                            family_states={f: self.state_for(it["hid"], f) for f in self.families(it["hid"])}))
            if len(out) >= limit:
                break
        return out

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
            # the pool sends this phone the item's state for its own model family
            self.db.execute("INSERT OR REPLACE INTO work_memory_state VALUES (?,?,?,?)",
                            (it["hid"], raw.get("state") if raw.get("state") in STATES else "trial", it["scope"],
                             it["source"]))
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
