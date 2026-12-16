"""Geeg's mind on the laptop: memory bank, projects with files, conversations, and the memory log.
Standard library + sqlite3 (FTS5) only. Lives on the 5 TB drive beside the vault (<root>\\mind.db,
<root>\\projects\\<id>\\files).

Memory bank (docs/LAPTOP_MIND.md has the research behind it):
  - The same ten categories as the N30 (app.geeg.mind.MemoryCategory), so items move between devices.
  - Core memory (MemGPT/Letta): pinned items plus the top facts, people and preferences always go to
    the model. Everything else is recalled per message.
  - Recall is hybrid in the cheap, local way the 2026 local-memory systems use (MemX, memweave, m3):
    SQLite FTS5 BM25 for relevance, then Generative Agents' importance + recency + use count, and a
    pin bonus. Every recalled item carries the reason it scored, and every recall is written to the
    memory log, so cfg can see exactly what Geeg looked at for each answer.
  - cfg can add, edit, pin, forget and re-categorize every item; Geeg only ever adds (from
    "remember that ...", a teach, or a thumbs-down with a correction). Nothing is deleted without cfg.

Projects: name, note, tasks, decisions and files. Small text files are indexed, so the chat can find
the right file, quote a few lines and link to it (geeg://file/<project>/<name>).
"""
from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import threading
import time
from pathlib import Path

CATEGORIES = ["SELF", "FACT", "PREFERENCE", "PERSON", "SCRIPT", "DOC", "EVENT", "NOTE", "LESSON", "PLAN"]
IMPORTANCE = {"FACT": 3, "PERSON": 3, "PREFERENCE": 2, "EVENT": 2, "LESSON": 2}
CORE = ("FACT", "PERSON", "PREFERENCE")
TEXT_EXT = {".txt", ".md", ".py", ".json", ".csv", ".kt", ".js", ".html", ".css", ".ps1", ".sh", ".yaml",
            ".yml", ".toml", ".ini", ".log", ".xml", ".sql", ".bat", ".cfg"}
MAX_FILE = 200 * 1024 ** 2
MAX_INDEX = 400_000          # characters of one text file that go into search
HALF_LIFE_DAYS = 30.0
_SAFE = re.compile(r"[^A-Za-z0-9 ._()-]")
_STOP = {"what", "when", "where", "which", "about", "that", "this", "with", "have", "your", "from", "there", "they",
         "tell", "know", "does", "will", "would", "could", "should", "the", "and", "for", "are", "you", "can", "how",
         "please", "geeg", "into", "just", "like", "want", "need", "some", "them", "then", "than"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS memory (id INTEGER PRIMARY KEY AUTOINCREMENT, category TEXT NOT NULL, text TEXT NOT NULL,
  at REAL NOT NULL, updated REAL, uses INTEGER NOT NULL DEFAULT 0, pinned INTEGER NOT NULL DEFAULT 0,
  source TEXT NOT NULL DEFAULT 'cfg');
CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(text, content='memory', content_rowid='id');
CREATE TRIGGER IF NOT EXISTS memory_ai AFTER INSERT ON memory BEGIN
  INSERT INTO memory_fts(rowid, text) VALUES (new.id, new.text); END;
CREATE TRIGGER IF NOT EXISTS memory_ad AFTER DELETE ON memory BEGIN
  INSERT INTO memory_fts(memory_fts, rowid, text) VALUES('delete', old.id, old.text); END;
CREATE TRIGGER IF NOT EXISTS memory_au AFTER UPDATE OF text ON memory BEGIN
  INSERT INTO memory_fts(memory_fts, rowid, text) VALUES('delete', old.id, old.text);
  INSERT INTO memory_fts(rowid, text) VALUES (new.id, new.text); END;
CREATE TABLE IF NOT EXISTS memlog (id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL, kind TEXT, chat TEXT, msg INTEGER,
  text TEXT, ids TEXT);
CREATE TABLE IF NOT EXISTS project (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, note TEXT DEFAULT '',
  updated REAL);
CREATE TABLE IF NOT EXISTS ptask (id INTEGER PRIMARY KEY AUTOINCREMENT, project INTEGER, text TEXT, done INTEGER DEFAULT 0,
  updated REAL);
CREATE TABLE IF NOT EXISTS decision (id INTEGER PRIMARY KEY AUTOINCREMENT, project INTEGER, text TEXT, at REAL);
CREATE TABLE IF NOT EXISTS pfile (project INTEGER, name TEXT, bytes INTEGER, added REAL, PRIMARY KEY(project, name));
CREATE VIRTUAL TABLE IF NOT EXISTS pfile_fts USING fts5(project UNINDEXED, name, body);
CREATE TABLE IF NOT EXISTS chat (id TEXT PRIMARY KEY, title TEXT, created REAL, updated REAL, project INTEGER);
CREATE TABLE IF NOT EXISTS message (id INTEGER PRIMARY KEY AUTOINCREMENT, chat TEXT, role TEXT, content TEXT,
  thinking TEXT, meta TEXT, at REAL);
CREATE INDEX IF NOT EXISTS message_chat ON message(chat, id);
"""


def words(s: str) -> list[str]:
    out = []
    for w in re.sub(r"[^\w ]", " ", (s or "").lower()).split():
        if len(w) > 2 and w not in _STOP and w not in out:
            out.append(w)
    return out


def fts_query(s: str, limit: int = 12) -> str | None:
    ws = words(s)[:limit]
    return " OR ".join(f'"{w}"*' for w in ws) if ws else None


def categorize(text: str) -> str:
    """Rules first, like the N30's MemoryText.categorize; NOTE when nothing fits."""
    t = (text or "").strip().lower()
    rules = [
        ("SCRIPT", r"(^#!|\btermux\b|\bscript\b|\bbash\b|\bpython\b|\badb\b|\bpowershell\b)"),
        ("DOC", r"^(how to|steps (to|for)|to \w+ you\b)|\bguide\b|\bdocs?\b"),
        ("LESSON", r"^(when i say|if i ask|always|never|don'?t ever|from now on|next time)\b"),
        ("PREFERENCE", r"\b(i|we) (like|love|hate|prefer|don'?t like|can'?t stand|enjoy)\b|\bmy favou?rite\b"),
        ("EVENT", r"\b(birthday|anniversary|appointment|on (monday|tuesday|wednesday|thursday|friday|saturday|sunday)"
                  r"|on (jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\w*)\b"),
        ("PERSON", r"\bis my (brother|sister|mom|mum|dad|mother|father|wife|husband|girlfriend|boyfriend|partner|friend|"
                   r"boss|son|daughter|cousin|aunt|uncle|grandma|grandpa|coworker|roommate)\b|^my (brother|sister|mom|"
                   r"mum|dad|mother|father|wife|husband|girlfriend|boyfriend|partner|friend|boss|son|daughter|cousin)"
                   r"('s name)? is\b"),
        ("PLAN", r"^(i plan|i'?m planning|plan to|i want to|i'?m going to|goal)\b"),
        ("FACT", r"^(my|i am|i'm|i have|i live|i work)\b"),
    ]
    for cat, pat in rules:
        if re.search(pat, t):
            return cat
    return "NOTE"


_REMEMBER = re.compile(r"^\s*(?:hey geeg,?\s*)?(?:please\s+)?(?:remember|note|keep in mind)\s+(?:that\s+)?(.{4,})$",
                       re.I | re.S)


def remember_request(text: str) -> str | None:
    """'remember that my sister is Ana' -> 'my sister is Ana'. Questions ('do you remember ...') are not."""
    m = _REMEMBER.match(text or "")
    if not m or text.strip().endswith("?"):
        return None
    return m.group(1).strip().rstrip(".")


def safe_name(name: str) -> str:
    s = _SAFE.sub("_", Path(str(name or "")).name)[:120].strip(" ._")
    if not s:
        raise ValueError("empty file name")
    return s


class Mind:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "projects").mkdir(exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(str(self.root / "mind.db"), check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        with self.lock:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.executescript(SCHEMA)

    def _q(self, sql, args=()):
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args)]

    def _x(self, sql, args=()):
        with self.lock:
            return self.db.execute(sql, args)

    def log(self, kind: str, text: str, ids=(), chat: str | None = None, msg: int | None = None):
        self._x("INSERT INTO memlog(at, kind, chat, msg, text, ids) VALUES(?,?,?,?,?,?)",
                (time.time(), kind, chat, msg, (text or "")[:500], json.dumps(list(ids))))

    def logs(self, limit: int = 200, chat: str | None = None) -> list[dict]:
        rows = self._q("SELECT * FROM memlog " + ("WHERE chat=? " if chat else "") + "ORDER BY id DESC LIMIT ?",
                       ((chat, limit) if chat else (limit,)))
        for r in rows:
            r["ids"] = json.loads(r["ids"] or "[]")
        return rows

    # ---------- memory ----------
    def add(self, text: str, category: str | None = None, source: str = "cfg", pinned: bool = False,
            chat: str | None = None) -> dict:
        text = (text or "").strip()[:2000]
        if not text:
            raise ValueError("empty memory")
        cat = category if category in CATEGORIES else categorize(text)
        dup = self._q("SELECT id FROM memory WHERE lower(text)=lower(?)", (text,))
        if dup:
            return self.get(dup[0]["id"])
        now = time.time()
        mid = self._x("INSERT INTO memory(category, text, at, updated, pinned, source) VALUES(?,?,?,?,?,?)",
                      (cat, text, now, now, int(pinned), source)).lastrowid
        self.log("save" if source != "teach" else "teach", text, [mid], chat)
        return self.get(mid)

    def get(self, mid: int) -> dict | None:
        r = self._q("SELECT * FROM memory WHERE id=?", (mid,))
        return r[0] if r else None

    def update(self, mid: int, text: str | None = None, category: str | None = None, pinned: bool | None = None) -> dict | None:
        cur = self.get(mid)
        if not cur:
            return None
        text = (text if isinstance(text, str) and text.strip() else cur["text"]).strip()[:2000]
        cat = category if category in CATEGORIES else cur["category"]
        pin = cur["pinned"] if pinned is None else int(bool(pinned))
        self._x("UPDATE memory SET text=?, category=?, pinned=?, updated=? WHERE id=?", (text, cat, pin, time.time(), mid))
        self.log("edit", text, [mid])
        return self.get(mid)

    def forget(self, mid: int) -> bool:
        cur = self.get(mid)
        if not cur:
            return False
        self._x("DELETE FROM memory WHERE id=?", (mid,))
        self.log("forget", cur["text"], [mid])
        return True

    def list(self, category: str | None = None, q: str = "", limit: int = 500) -> list[dict]:
        if q.strip():
            return self.search(q, limit=limit, categories={category} if category else None, log=False)
        if category:
            return self._q("SELECT * FROM memory WHERE category=? ORDER BY pinned DESC, at DESC LIMIT ?", (category, limit))
        return self._q("SELECT * FROM memory ORDER BY pinned DESC, at DESC LIMIT ?", (limit,))

    def counts(self) -> dict:
        return {r["category"]: r["n"] for r in self._q("SELECT category, count(*) n FROM memory GROUP BY category")}

    def core(self, limit: int = 8) -> list[dict]:
        pinned = self._q("SELECT * FROM memory WHERE pinned=1 ORDER BY at DESC LIMIT ?", (limit,))
        rest = self._q(f"SELECT * FROM memory WHERE pinned=0 AND category IN ({','.join('?' * len(CORE))}) "
                       "ORDER BY uses DESC, at DESC LIMIT ?", (*CORE, limit))
        rest.sort(key=lambda m: (-IMPORTANCE.get(m["category"], 1), -m["uses"], -m["at"]))
        return (pinned + rest)[:limit]

    def search(self, query: str, limit: int = 5, categories: set | None = None, log: bool = True,
               chat: str | None = None, exclude: set | None = None, now: float | None = None) -> list[dict]:
        """BM25 relevance first, then importance, recency, uses and pin. Each hit says why it scored."""
        fq = fts_query(query)
        if not fq:
            return []
        now = now or time.time()
        rows = self._q("SELECT m.*, bm25(memory_fts) AS bm FROM memory_fts JOIN memory m ON m.id=memory_fts.rowid "
                       "WHERE memory_fts MATCH ? ORDER BY bm LIMIT 60", (fq,))
        rows = [r for r in rows if (not categories or r["category"] in categories) and r["id"] not in (exclude or ())]
        if not rows:
            return []
        top = max(-r["bm"] for r in rows) or 1.0
        for r in rows:
            rel = -r["bm"] / top
            age_d = max(0.0, (now - (r["updated"] or r["at"])) / 86400)
            rec = 0.5 ** (age_d / HALF_LIFE_DAYS)
            imp = IMPORTANCE.get(r["category"], 1)
            r["score"] = round(rel + 0.12 * imp + 0.2 * rec + 0.05 * math.log1p(r["uses"]) + 0.3 * r["pinned"], 3)
            r["why"] = f"match {rel:.2f}, importance {imp}, recent {rec:.2f}, used {r['uses']}x" + (", pinned" if r["pinned"] else "")
            del r["bm"]
        rows.sort(key=lambda r: -r["score"])
        hits = rows[:limit]
        if log and hits:
            self._x(f"UPDATE memory SET uses=uses+1 WHERE id IN ({','.join('?' * len(hits))})", [h["id"] for h in hits])
            self.log("recall", query, [h["id"] for h in hits], chat)
        return hits

    def lessons(self, limit: int = 30) -> list[dict]:
        return self._q("SELECT * FROM memory WHERE category='LESSON' ORDER BY pinned DESC, at DESC LIMIT ?", (limit,))

    def import_lessons(self, lessons: list[str]) -> int:
        n = 0
        for t in lessons or []:
            if t and not self._q("SELECT 1 FROM memory WHERE lower(text)=lower(?)", (t,)):
                self.add(t, "LESSON", source="persona")
                n += 1
        return n

    def import_items(self, items: list[dict], source: str = "n30") -> int:
        """Items from the N30's memory (category + text); duplicates are skipped."""
        n = 0
        for it in items or []:
            t = str(it.get("text", "")).strip()
            if t and not self._q("SELECT 1 FROM memory WHERE lower(text)=lower(?)", (t,)):
                self.add(t, str(it.get("category", "")).upper() or None, source=source)
                n += 1
        return n

    # ---------- projects ----------
    def projects(self) -> list[dict]:
        ps = self._q("SELECT * FROM project ORDER BY updated DESC")
        for p in ps:
            p["open_tasks"] = self._q("SELECT count(*) n FROM ptask WHERE project=? AND done=0", (p["id"],))[0]["n"]
            p["files"] = self._q("SELECT count(*) n FROM pfile WHERE project=?", (p["id"],))[0]["n"]
        return ps

    def project(self, pid: int) -> dict | None:
        r = self._q("SELECT * FROM project WHERE id=?", (pid,))
        if not r:
            return None
        p = r[0]
        p["tasks"] = self._q("SELECT * FROM ptask WHERE project=? ORDER BY done, id", (pid,))
        p["decisions"] = self._q("SELECT * FROM decision WHERE project=? ORDER BY id", (pid,))
        p["files"] = self._q("SELECT name, bytes, added FROM pfile WHERE project=? ORDER BY name", (pid,))
        return p

    def add_project(self, name: str, note: str = "") -> dict:
        name = (name or "").strip()[:120]
        if not name:
            raise ValueError("need a name")
        pid = self._x("INSERT INTO project(name, note, updated) VALUES(?,?,?)", (name, note[:4000], time.time())).lastrowid
        (self.root / "projects" / str(pid)).mkdir(parents=True, exist_ok=True)
        return self.project(pid)

    def update_project(self, pid: int, name: str | None = None, note: str | None = None) -> dict | None:
        p = self.project(pid)
        if not p:
            return None
        self._x("UPDATE project SET name=?, note=?, updated=? WHERE id=?",
                ((name or p["name"]).strip()[:120], (p["note"] if note is None else note)[:4000], time.time(), pid))
        return self.project(pid)

    def _touch(self, pid: int):
        self._x("UPDATE project SET updated=? WHERE id=?", (time.time(), pid))

    def add_task(self, pid: int, text: str) -> dict:
        tid = self._x("INSERT INTO ptask(project, text, done, updated) VALUES(?,?,0,?)",
                      (pid, text.strip()[:500], time.time())).lastrowid
        self._touch(pid)
        return self._q("SELECT * FROM ptask WHERE id=?", (tid,))[0]

    def set_task(self, tid: int, done: bool):
        self._x("UPDATE ptask SET done=?, updated=? WHERE id=?", (int(done), time.time(), tid))

    def add_decision(self, pid: int, text: str):
        self._x("INSERT INTO decision(project, text, at) VALUES(?,?,?)", (pid, text.strip()[:500], time.time()))
        self._touch(pid)

    def file_path(self, pid: int, name: str) -> Path:
        return self.root / "projects" / str(int(pid)) / safe_name(name)

    def put_file(self, pid: int, name: str, stream, length: int) -> dict:
        if not self.project(pid):
            raise ValueError("no such project")
        if length > MAX_FILE:
            raise ValueError("file too large")
        name = safe_name(name)
        path = self.file_path(pid, name)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp, left = path.with_name(path.name + ".part"), length
        with open(tmp, "wb") as f:
            while left > 0:
                chunk = stream.read(min(1 << 20, left))
                if not chunk:
                    break
                f.write(chunk)
                left -= len(chunk)
        if left:
            tmp.unlink(missing_ok=True)
            raise ValueError("incomplete upload")
        os.replace(tmp, path)
        body = ""
        if path.suffix.lower() in TEXT_EXT:
            try:
                body = path.read_text(encoding="utf-8", errors="replace")[:MAX_INDEX]
            except OSError:
                body = ""
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO pfile VALUES(?,?,?,?)", (pid, name, length, time.time()))
            self.db.execute("DELETE FROM pfile_fts WHERE project=? AND name=?", (pid, name))
            self.db.execute("INSERT INTO pfile_fts(project, name, body) VALUES(?,?,?)", (pid, name, body))
        self._touch(pid)
        return {"project": pid, "name": name, "bytes": length, "link": f"geeg://file/{pid}/{name}"}

    def delete_file(self, pid: int, name: str) -> bool:
        name = safe_name(name)
        with self.lock:
            n = self.db.execute("DELETE FROM pfile WHERE project=? AND name=?", (pid, name)).rowcount
            self.db.execute("DELETE FROM pfile_fts WHERE project=? AND name=?", (pid, name))
        self.file_path(pid, name).unlink(missing_ok=True)
        return bool(n)

    def find_files(self, query: str, limit: int = 3) -> list[dict]:
        fq = fts_query(query)
        if not fq:
            return []
        rows = self._q("SELECT f.project, f.name, snippet(pfile_fts, 2, '', '', ' … ', 40) AS snip, p.name AS pname "
                       "FROM pfile_fts f JOIN project p ON p.id=f.project WHERE pfile_fts MATCH ? ORDER BY bm25(pfile_fts) "
                       "LIMIT ?", (fq, limit))
        for r in rows:
            r["link"] = f"geeg://file/{r['project']}/{r['name']}"
        return rows

    def find_projects(self, query: str, limit: int = 3) -> list[dict]:
        ws = set(words(query))
        out = []
        for p in self._q("SELECT * FROM project ORDER BY updated DESC"):
            if ws & set(words(p["name"] + " " + (p["note"] or ""))):
                out.append(p)
        return out[:limit]

    # ---------- conversations ----------
    def new_chat(self, title: str = "", project: int | None = None) -> dict:
        cid = f"l{int(time.time() * 1000)}"
        now = time.time()
        self._x("INSERT INTO chat VALUES(?,?,?,?,?)", (cid, title[:120], now, now, project))
        return {"id": cid, "title": title, "created": now, "updated": now, "project": project}

    def chats(self, limit: int = 100, q: str = "") -> list[dict]:
        if q.strip():
            like = f"%{q.strip()}%"
            return self._q("SELECT DISTINCT c.* FROM chat c LEFT JOIN message m ON m.chat=c.id WHERE c.title LIKE ? OR "
                           "m.content LIKE ? ORDER BY c.updated DESC LIMIT ?", (like, like, limit))
        return self._q("SELECT * FROM chat ORDER BY updated DESC LIMIT ?", (limit,))

    def chat(self, cid: str) -> dict | None:
        r = self._q("SELECT * FROM chat WHERE id=?", (cid,))
        if not r:
            return None
        c = r[0]
        c["messages"] = self.messages(cid)
        return c

    def messages(self, cid: str) -> list[dict]:
        ms = self._q("SELECT * FROM message WHERE chat=? ORDER BY id", (cid,))
        for m in ms:
            m["meta"] = json.loads(m["meta"] or "{}")
        return ms

    def add_message(self, cid: str, role: str, content: str, thinking: str = "", meta: dict | None = None) -> int:
        mid = self._x("INSERT INTO message(chat, role, content, thinking, meta, at) VALUES(?,?,?,?,?,?)",
                      (cid, role, content, thinking, json.dumps(meta or {}), time.time())).lastrowid
        c = self._q("SELECT title FROM chat WHERE id=?", (cid,))
        title = c[0]["title"] if c else ""
        if not title and role == "user":
            title = re.sub(r"\s+", " ", content).strip()[:60]
        self._x("UPDATE chat SET updated=?, title=? WHERE id=?", (time.time(), title, cid))
        return mid

    def set_meta(self, mid: int, **kv):
        r = self._q("SELECT meta FROM message WHERE id=?", (mid,))
        if r:
            meta = json.loads(r[0]["meta"] or "{}")
            meta.update(kv)
            self._x("UPDATE message SET meta=? WHERE id=?", (json.dumps(meta), mid))

    def drop_last_answer(self, cid: str) -> dict | None:
        """For Retry: removes the last assistant message and returns the user message before it."""
        ms = self.messages(cid)
        if ms and ms[-1]["role"] == "assistant":
            self._x("DELETE FROM message WHERE id=?", (ms[-1]["id"],))
            ms = ms[:-1]
        return ms[-1] if ms and ms[-1]["role"] == "user" else None

    def delete_chat(self, cid: str) -> bool:
        with self.lock:
            self.db.execute("DELETE FROM message WHERE chat=?", (cid,))
            return bool(self.db.execute("DELETE FROM chat WHERE id=?", (cid,)).rowcount)
