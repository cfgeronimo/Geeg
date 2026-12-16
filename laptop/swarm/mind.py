"""Geeg's mind on the laptop: memory bank, projects with files, conversations, teaching. Standard library only.

Same shape as the N30's app.geeg.mind (Memory.kt, Projects.kt) so the two can sync later: the same ten
categories (SELF, FACT, PREFERENCE, PERSON, SCRIPT, DOC, EVENT, NOTE, LESSON, PLAN), projects with tasks,
decisions and files, and the same starter memory (mind-seed/seed_v1.tsv, seed_v2.tsv, copied from the
phone app). The phone stays the authority for its own memory: items it sends arrive with source "n30".

Architecture (local-first, like MemX arXiv 2603.16171 and the phone's ranking):
  - one SQLite file on the 5 TB drive (D:\\Geeg\\mind.db), WAL, survives restarts
  - hybrid recall: FTS5 BM25 keyword match + optional embeddings (cosine) when an embedding server is
    running (llama-server --embedding on GEEG_EMBED_URL, e.g. Qwen3-Embedding-0.6B GGUF), then
    weighted by category importance, pins, how often an item was used and how recent it is
  - nothing is deleted on "forget": the item is marked forgotten and can be restored from the page
  - teaching: cfg adds, edits, pins or forgets items; "remember that ..." in chat adds one; a Reflect
    run proposes items as suggestions that cfg accepts or rejects (never saved silently)
  - conversations keep every message plus a rolling summary, so long chats stay inside the context
"""
from __future__ import annotations

import json
import tokenlog
import math
import os
import re
import sqlite3
import struct
import threading
import time
import urllib.request
from pathlib import Path

CATEGORIES = ("SELF", "FACT", "PREFERENCE", "PERSON", "SCRIPT", "DOC", "EVENT", "NOTE", "LESSON", "PLAN")
IMPORTANCE = {"SELF": 2, "FACT": 3, "PERSON": 3, "PREFERENCE": 2, "EVENT": 2, "LESSON": 2, "PLAN": 2,
              "SCRIPT": 1, "DOC": 1, "NOTE": 1}
MAX_FILE = 2_000_000
TEXT_EXT = {".txt", ".md", ".py", ".kt", ".json", ".csv", ".tsv", ".ps1", ".sh", ".html", ".js", ".yaml", ".yml", ".log"}
_SAFE = re.compile(r"[^A-Za-z0-9._ -]")
STOP = set("a an the and or but if to of in on at for with is are was were be been it this that i you me my "
           "we our your do does did can could would should will what which who how when where why".split())

SCHEMA = """
CREATE TABLE IF NOT EXISTS memory (id INTEGER PRIMARY KEY AUTOINCREMENT, category TEXT NOT NULL, text TEXT NOT NULL,
  source TEXT DEFAULT 'cfg', created REAL, updated REAL, uses INTEGER DEFAULT 0, last_used REAL,
  pinned INTEGER DEFAULT 0, forgotten INTEGER DEFAULT 0, vec BLOB);
CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(text, content='memory', content_rowid='id', tokenize='porter unicode61');
CREATE TRIGGER IF NOT EXISTS memory_ai AFTER INSERT ON memory BEGIN
  INSERT INTO memory_fts(rowid, text) VALUES (new.id, new.text); END;
CREATE TRIGGER IF NOT EXISTS memory_ad AFTER DELETE ON memory BEGIN
  INSERT INTO memory_fts(memory_fts, rowid, text) VALUES('delete', old.id, old.text); END;
CREATE TRIGGER IF NOT EXISTS memory_au AFTER UPDATE OF text ON memory BEGIN
  INSERT INTO memory_fts(memory_fts, rowid, text) VALUES('delete', old.id, old.text);
  INSERT INTO memory_fts(rowid, text) VALUES (new.id, new.text); END;
CREATE TABLE IF NOT EXISTS suggestion (id INTEGER PRIMARY KEY AUTOINCREMENT, category TEXT, text TEXT, why TEXT,
  created REAL, state TEXT DEFAULT 'open');
CREATE TABLE IF NOT EXISTS project (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, goal TEXT DEFAULT '',
  updated REAL);
CREATE TABLE IF NOT EXISTS task (id INTEGER PRIMARY KEY AUTOINCREMENT, project INTEGER NOT NULL, text TEXT NOT NULL,
  done INTEGER DEFAULT 0, updated REAL);
CREATE TABLE IF NOT EXISTS decision (id INTEGER PRIMARY KEY AUTOINCREMENT, project INTEGER NOT NULL, text TEXT NOT NULL,
  at REAL);
CREATE TABLE IF NOT EXISTS pfile (id INTEGER PRIMARY KEY AUTOINCREMENT, project INTEGER NOT NULL, name TEXT NOT NULL,
  path TEXT NOT NULL, bytes INTEGER, updated REAL, UNIQUE(project, name));
CREATE VIRTUAL TABLE IF NOT EXISTS pfile_fts USING fts5(file_id UNINDEXED, project UNINDEXED, name, body, tokenize='porter unicode61');
CREATE TABLE IF NOT EXISTS conversation (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, project INTEGER,
  created REAL, updated REAL, summary TEXT DEFAULT '', summarized_upto INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS message (id INTEGER PRIMARY KEY AUTOINCREMENT, conversation INTEGER NOT NULL,
  role TEXT NOT NULL, content TEXT NOT NULL, meta TEXT, at REAL);
CREATE TABLE IF NOT EXISTS custom_test (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, prompt TEXT NOT NULL,
  max_tokens INTEGER DEFAULT 200, checks TEXT NOT NULL, created REAL);
CREATE TABLE IF NOT EXISTS setting (key TEXT PRIMARY KEY, value TEXT);
"""


def safe_name(name: str) -> str:
    s = _SAFE.sub("_", Path(str(name or "")).name)[:120].strip(" .")
    if not s:
        raise ValueError("bad file name")
    return s


def words(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9']+", (text or "").lower()) if w not in STOP and len(w) > 1]


def categorize(text: str) -> str:
    """Same rules as the phone's MemoryText.categorize."""
    t = (text or "").strip().lower()
    if re.search(r"(^#!|\btermux\b|\bscript\b|\bbash\b|\bpython\b|\badb\b)", t):
        return "SCRIPT"
    if re.search(r"^(how to|steps (to|for)|to \w+ you\b)|\bguide\b|\bdocs?\b", t):
        return "DOC"
    if re.search(r"\b(i|we) (like|love|hate|prefer|don'?t like|can'?t stand|enjoy)\b|\bmy favou?rite\b", t):
        return "PREFERENCE"
    if re.search(r"\b(birthday|anniversary|appointment|on (monday|tuesday|wednesday|thursday|friday|saturday|sunday))\b", t):
        return "EVENT"
    if re.search(r"\bis my (brother|sister|mom|mum|dad|mother|father|wife|husband|girlfriend|boyfriend|partner|friend|boss|"
                 r"son|daughter|cousin)\b|^my (brother|sister|mom|dad|mother|father|wife|husband|partner|friend|boss|son|"
                 r"daughter)('s name)? is\b", t):
        return "PERSON"
    if re.search(r"^(always|never|when i ask|don'?t|do not|next time)\b", t):
        return "LESSON"
    if re.search(r"^(my|i am|i'm|i have|i live|i work)\b", t):
        return "FACT"
    return "NOTE"


def pack(v: list[float]) -> bytes:
    return struct.pack(f"{len(v)}f", *v)


def unpack(b: bytes) -> list[float]:
    return list(struct.unpack(f"{len(b) // 4}f", b))


def cosine(a: list[float], b: list[float]) -> float:
    if not a or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def http_embed(url: str):
    """An embedder for llama-server started with --embedding (OpenAI-style /v1/embeddings)."""
    def embed(texts: list[str]) -> list[list[float]] | None:
        try:
            req = urllib.request.Request(url.rstrip("/") + "/v1/embeddings", method="POST",
                                         data=json.dumps({"input": texts}).encode(),
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=10) as r:
                got = json.loads(r.read())
            u = got.get("usage") or {}
            tokenlog.record("embed", got.get("model"), u.get("prompt_tokens") if u else sum(len(t) for t in texts) // 4, 0)
            return [d["embedding"] for d in got["data"]]
        except (OSError, ValueError, KeyError, TypeError):
            return None
    return embed


class Mind:
    def __init__(self, root: str | Path, embed=None):
        self.root = Path(root)
        (self.root / "projects").mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(str(self.root / "mind.db"), check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.embed = embed
        if embed is None and os.environ.get("GEEG_EMBED_URL"):
            self.embed = http_embed(os.environ["GEEG_EMBED_URL"])
        with self.lock:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.executescript(SCHEMA)
            # superseded: a newer item says otherwise (the N30's flag, Mem0's pattern). Kept and shown on the Memory
            # page, never used in answers or searches. Batch 1 scored memory 65% with replaced facts still in use.
            if "superseded" not in {r[1] for r in self.db.execute("PRAGMA table_info(memory)")}:
                self.db.execute("ALTER TABLE memory ADD COLUMN superseded REAL")

    def q(self, sql: str, args=()) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args)]

    def x(self, sql: str, args=()):
        with self.lock:
            return self.db.execute(sql, args)

    # ---------- settings (teaching knobs) ----------
    def setting(self, key: str, default=None):
        r = self.q("SELECT value FROM setting WHERE key=?", (key,))
        return json.loads(r[0]["value"]) if r else default

    def set_setting(self, key: str, value):
        self.x("INSERT OR REPLACE INTO setting VALUES(?,?)", (key, json.dumps(value)))

    # ---------- memory ----------
    def seed(self, folder: str | Path) -> int:
        if self.setting("seeded"):
            return 0
        n = 0
        for f in sorted(Path(folder).glob("seed_v*.tsv")):
            for line in f.read_text(encoding="utf-8").splitlines():
                if not line.strip() or line.startswith("#") or "\t" not in line:
                    continue
                cat, text = line.split("\t", 1)
                if cat.strip() in CATEGORIES:
                    self.add(cat.strip(), text.strip(), source="seed")
                    n += 1
        self.set_setting("seeded", True)
        return n

    def add(self, category: str | None, text: str, source: str = "cfg", pinned: bool = False) -> dict:
        text = (text or "").strip()
        if not text:
            raise ValueError("empty memory")
        cat = category if category in CATEGORIES else categorize(text)
        dup = self.q("SELECT id FROM memory WHERE forgotten=0 AND lower(text)=lower(?)", (text,))
        if dup:
            return self.get(dup[0]["id"])
        now = time.time()
        vec = None
        if self.embed:
            v = self.embed([text])
            vec = pack(v[0]) if v else None
        mid = self.x("INSERT INTO memory(category, text, source, created, updated, pinned, vec) VALUES(?,?,?,?,?,?,?)",
                     (cat, text[:2000], source, now, now, int(pinned), vec)).lastrowid
        return self.get(mid)

    def get(self, mid: int) -> dict | None:
        r = self.q("SELECT id, category, text, source, created, updated, uses, last_used, pinned, forgotten, superseded "
                   "FROM memory WHERE id=?", (mid,))
        return r[0] if r else None

    def update(self, mid: int, **f) -> dict | None:
        allowed = {k: v for k, v in f.items() if k in ("category", "text", "pinned", "forgotten")}
        if "category" in allowed and allowed["category"] not in CATEGORIES:
            raise ValueError("unknown category")
        if "text" in allowed:
            allowed["text"] = str(allowed["text"]).strip()[:2000]
            if not allowed["text"]:
                raise ValueError("empty memory")
            if self.embed:
                v = self.embed([allowed["text"]])
                allowed["vec"] = pack(v[0]) if v else None
        for k in ("pinned", "forgotten"):
            if k in allowed:
                allowed[k] = int(bool(allowed[k]))
        if allowed:
            sets = ", ".join(f"{k}=?" for k in allowed)
            self.x(f"UPDATE memory SET {sets}, updated=? WHERE id=?", (*allowed.values(), time.time(), mid))
        return self.get(mid)

    def list(self, category: str | None = None, forgotten: bool = False, limit: int = 500) -> list[dict]:
        sql = ("SELECT id, category, text, source, created, updated, uses, last_used, pinned, forgotten, superseded FROM memory "
               "WHERE forgotten=?" + (" AND category=?" if category else "") + " ORDER BY pinned DESC, updated DESC LIMIT ?")
        return self.q(sql, (int(forgotten), category, limit) if category else (int(forgotten), limit))

    def search(self, query: str, limit: int = 6, categories: set | None = None, mark_used: bool = True) -> list[dict]:
        """Hybrid recall: keyword (BM25) + meaning (cosine, if embeddings) + importance, pins, use, recency."""
        ws = words(query)
        cands: dict[int, dict] = {}
        if ws:
            match = " OR ".join(f'"{w}"' for w in ws[:12])
            for r in self.q("SELECT m.id, bm25(memory_fts) AS bm FROM memory_fts JOIN memory m ON m.id=memory_fts.rowid "
                            "WHERE memory_fts MATCH ? AND m.forgotten=0 AND m.superseded IS NULL ORDER BY bm LIMIT 40", (match,)):
                cands[r["id"]] = {"kw": -r["bm"]}
        qv = None
        if self.embed and query.strip():
            v = self.embed([query])
            qv = v[0] if v else None
        if qv:
            for r in self.q("SELECT id, vec FROM memory WHERE forgotten=0 AND superseded IS NULL AND vec IS NOT NULL"):
                c = cosine(qv, unpack(r["vec"]))
                if c > 0.35:
                    cands.setdefault(r["id"], {})["cos"] = c
        if not cands:
            return []
        top_kw = max((v.get("kw", 0) for v in cands.values()), default=0) or 1
        now = time.time()
        out = []
        for mid, s in cands.items():
            m = self.get(mid)
            if categories and m["category"] not in categories:
                continue
            age_days = (now - (m["last_used"] or m["updated"] or now)) / 86400
            score = (0.55 * s.get("kw", 0) / top_kw + 0.45 * s.get("cos", 0)
                     + 0.06 * IMPORTANCE.get(m["category"], 1) + 0.15 * m["pinned"]
                     + 0.03 * math.log1p(m["uses"]) + 0.05 * math.exp(-age_days / 30))
            out.append(dict(m, score=round(score, 3)))
        out.sort(key=lambda m: -m["score"])
        out = out[:limit]
        if mark_used and out:
            self.x(f"UPDATE memory SET uses=uses+1, last_used=? WHERE id IN ({','.join('?' * len(out))})",
                   (now, *[m["id"] for m in out]))
        return out

    def core(self, limit: int = 8) -> list[dict]:
        """Always in mind: pinned items, then SELF and LESSON (how cfg wants things done)."""
        return self.q("SELECT id, category, text FROM memory WHERE forgotten=0 AND superseded IS NULL AND (pinned=1 OR category IN ('LESSON','SELF')) "
                      "ORDER BY pinned DESC, CASE category WHEN 'LESSON' THEN 0 ELSE 1 END, updated DESC LIMIT ?", (limit,))

    # ---------- suggestions (teaching by approval) ----------
    def suggest(self, category: str, text: str, why: str = "") -> dict:
        sid = self.x("INSERT INTO suggestion(category, text, why, created) VALUES(?,?,?,?)",
                     (category if category in CATEGORIES else categorize(text), text.strip()[:1000], why[:300],
                      time.time())).lastrowid
        return self.q("SELECT * FROM suggestion WHERE id=?", (sid,))[0]

    def suggestions(self, state: str = "open") -> list[dict]:
        return self.q("SELECT * FROM suggestion WHERE state=? ORDER BY id DESC", (state,))

    def decide(self, sid: int, accept: bool, text: str | None = None, category: str | None = None) -> dict | None:
        s = self.q("SELECT * FROM suggestion WHERE id=? AND state='open'", (sid,))
        if not s:
            return None
        self.x("UPDATE suggestion SET state=? WHERE id=?", ("accepted" if accept else "rejected", sid))
        if accept:
            return self.add(category or s[0]["category"], text or s[0]["text"], source="reflection")
        return {"rejected": sid}

    # ---------- projects ----------
    def projects(self) -> list[dict]:
        return self.q("SELECT p.*, (SELECT COUNT(*) FROM task t WHERE t.project=p.id AND t.done=0) AS open_tasks, "
                      "(SELECT COUNT(*) FROM pfile f WHERE f.project=p.id) AS files FROM project p ORDER BY updated DESC")

    def project(self, pid: int) -> dict | None:
        p = self.q("SELECT * FROM project WHERE id=?", (pid,))
        if not p:
            return None
        d = p[0]
        d["tasks"] = self.q("SELECT * FROM task WHERE project=? ORDER BY done, id", (pid,))
        d["decisions"] = self.q("SELECT * FROM decision WHERE project=? ORDER BY at DESC", (pid,))
        d["files"] = self.q("SELECT id, name, bytes, updated FROM pfile WHERE project=? ORDER BY name", (pid,))
        return d

    def project_by_name(self, name: str) -> dict | None:
        r = self.q("SELECT id FROM project WHERE lower(name)=lower(?)", (name.strip(),))
        return self.project(r[0]["id"]) if r else None

    def add_project(self, name: str, goal: str = "") -> dict:
        name = name.strip()[:120]
        if not name:
            raise ValueError("empty name")
        have = self.project_by_name(name)
        if have:
            return have
        pid = self.x("INSERT INTO project(name, goal, updated) VALUES(?,?,?)", (name, goal.strip()[:1000], time.time())).lastrowid
        return self.project(pid)

    def touch(self, pid: int):
        self.x("UPDATE project SET updated=? WHERE id=?", (time.time(), pid))

    def update_project(self, pid: int, name: str | None = None, goal: str | None = None) -> dict | None:
        if name is not None and name.strip():
            self.x("UPDATE project SET name=? WHERE id=?", (name.strip()[:120], pid))
        if goal is not None:
            self.x("UPDATE project SET goal=? WHERE id=?", (goal.strip()[:1000], pid))
        self.touch(pid)
        return self.project(pid)

    def add_task(self, pid: int, text: str) -> dict:
        self.x("INSERT INTO task(project, text, updated) VALUES(?,?,?)", (pid, text.strip()[:500], time.time()))
        self.touch(pid)
        return self.project(pid)

    def set_task(self, tid: int, done: bool):
        self.x("UPDATE task SET done=?, updated=? WHERE id=?", (int(done), time.time(), tid))

    def add_decision(self, pid: int, text: str) -> dict:
        self.x("INSERT INTO decision(project, text, at) VALUES(?,?,?)", (pid, text.strip()[:500], time.time()))
        self.touch(pid)
        return self.project(pid)

    def put_file(self, pid: int, name: str, data: bytes) -> dict:
        if len(data) > MAX_FILE:
            raise ValueError("file too large (2 MB max)")
        if not self.project(pid):
            raise ValueError("no such project")
        name = safe_name(name)
        d = self.root / "projects" / str(pid)
        d.mkdir(parents=True, exist_ok=True)
        (d / name).write_bytes(data)
        rel = f"projects/{pid}/{name}"
        with self.lock:
            self.db.execute("INSERT INTO pfile(project, name, path, bytes, updated) VALUES(?,?,?,?,?) "
                            "ON CONFLICT(project, name) DO UPDATE SET bytes=excluded.bytes, updated=excluded.updated",
                            (pid, name, rel, len(data), time.time()))
            fid = self.db.execute("SELECT id FROM pfile WHERE project=? AND name=?", (pid, name)).fetchone()[0]
            self.db.execute("DELETE FROM pfile_fts WHERE file_id=?", (fid,))
            if Path(name).suffix.lower() in TEXT_EXT:
                self.db.execute("INSERT INTO pfile_fts VALUES(?,?,?,?)", (fid, pid, name, data.decode("utf-8", "replace")))
        self.touch(pid)
        return {"id": fid, "project": pid, "name": name, "bytes": len(data), "link": f"geeg://file/{fid}"}

    def file(self, fid: int) -> tuple[dict, bytes] | None:
        r = self.q("SELECT * FROM pfile WHERE id=?", (fid,))
        if not r:
            return None
        p = self.root / r[0]["path"]
        return (r[0], p.read_bytes()) if p.exists() else None

    def delete_file(self, fid: int) -> bool:
        r = self.q("SELECT * FROM pfile WHERE id=?", (fid,))
        if not r:
            return False
        (self.root / r[0]["path"]).unlink(missing_ok=True)
        self.x("DELETE FROM pfile WHERE id=?", (fid,))
        self.x("DELETE FROM pfile_fts WHERE file_id=?", (fid,))
        return True

    def search_files(self, query: str, project: int | None = None, limit: int = 3) -> list[dict]:
        ws = words(query)
        if not ws:
            return []
        match = " OR ".join(f'"{w}"' for w in ws[:12])
        sql = ("SELECT file_id, project, name, snippet(pfile_fts, 3, '', '', ' … ', 40) AS snip FROM pfile_fts "
               "WHERE pfile_fts MATCH ?" + (" AND project=?" if project else "") + " ORDER BY bm25(pfile_fts) LIMIT ?")
        return self.q(sql, (match, project, limit) if project else (match, limit))

    # ---------- conversations ----------
    def new_conversation(self, title: str = "", project: int | None = None) -> dict:
        now = time.time()
        cid = self.x("INSERT INTO conversation(title, project, created, updated) VALUES(?,?,?,?)",
                     (title[:120] or "New chat", project, now, now)).lastrowid
        return self.conversation(cid)

    def conversation(self, cid: int) -> dict | None:
        c = self.q("SELECT * FROM conversation WHERE id=?", (cid,))
        if not c:
            return None
        d = c[0]
        d["messages"] = self.q("SELECT id, role, content, meta, at FROM message WHERE conversation=? ORDER BY id", (cid,))
        for m in d["messages"]:
            m["meta"] = json.loads(m["meta"]) if m["meta"] else None
        return d

    def conversations(self, limit: int = 100, query: str = "") -> list[dict]:
        if query.strip():
            like = "%" + query.strip().replace("%", "") + "%"
            return self.q("SELECT id, title, project, updated FROM conversation WHERE title LIKE ? OR id IN "
                          "(SELECT conversation FROM message WHERE content LIKE ?) ORDER BY updated DESC LIMIT ?", (like, like, limit))
        return self.q("SELECT id, title, project, updated FROM conversation ORDER BY updated DESC LIMIT ?", (limit,))

    def add_message(self, cid: int, role: str, content: str, meta: dict | None = None) -> int:
        now = time.time()
        mid = self.x("INSERT INTO message(conversation, role, content, meta, at) VALUES(?,?,?,?,?)",
                     (cid, role, content, json.dumps(meta) if meta else None, now)).lastrowid
        self.x("UPDATE conversation SET updated=? WHERE id=?", (now, cid))
        c = self.q("SELECT title FROM conversation WHERE id=?", (cid,))
        if role == "user" and c and c[0]["title"] == "New chat":
            self.x("UPDATE conversation SET title=? WHERE id=?", (re.sub(r"\s+", " ", content).strip()[:60], cid))
        return mid

    def truncate_conversation(self, cid: int, from_id: int) -> int:
        """Drop this message and everything after it (edit and resend, regenerate)."""
        n = self.x("DELETE FROM message WHERE conversation=? AND id>=?", (cid, from_id)).rowcount
        self.x("UPDATE conversation SET summarized_upto=MIN(COALESCE(summarized_upto, 0), ?) WHERE id=?", (from_id - 1, cid))
        return n

    def rename_conversation(self, cid: int, title: str = None, project: int | None = -1):
        if title:
            self.x("UPDATE conversation SET title=? WHERE id=?", (title.strip()[:120], cid))
        if project != -1:
            self.x("UPDATE conversation SET project=? WHERE id=?", (project, cid))
        return self.conversation(cid)

    def delete_conversation(self, cid: int):
        self.x("DELETE FROM message WHERE conversation=?", (cid,))
        self.x("DELETE FROM conversation WHERE id=?", (cid,))

    def set_summary(self, cid: int, summary: str, upto: int):
        self.x("UPDATE conversation SET summary=?, summarized_upto=? WHERE id=?", (summary, upto, cid))

    # ---------- custom tests ----------
    def custom_tests(self, kind: str | None = None) -> list[dict]:
        rows = self.q("SELECT * FROM custom_test" + (" WHERE kind=?" if kind else "") + " ORDER BY id", (kind,) if kind else ())
        for r in rows:
            r["checks"] = json.loads(r["checks"])
        return rows

    def add_custom_test(self, kind: str, prompt: str, checks: dict, max_tokens: int = 200) -> dict:
        ok = {k: checks[k] for k in ("all", "any", "re", "json", "words") if checks.get(k) not in (None, "", [])}
        if not prompt.strip() or not ok:
            raise ValueError("a test needs a prompt and at least one check")
        if "re" in ok:
            re.compile(ok["re"])
        tid = self.x("INSERT INTO custom_test(kind, prompt, max_tokens, checks, created) VALUES(?,?,?,?,?)",
                     (kind, prompt.strip(), int(max_tokens), json.dumps(ok), time.time())).lastrowid
        return self.custom_tests_by_id(tid)

    def custom_tests_by_id(self, tid: int) -> dict | None:
        r = self.q("SELECT * FROM custom_test WHERE id=?", (tid,))
        if not r:
            return None
        r[0]["checks"] = json.loads(r[0]["checks"])
        return r[0]

    def delete_custom_test(self, tid: int):
        self.x("DELETE FROM custom_test WHERE id=?", (tid,))
