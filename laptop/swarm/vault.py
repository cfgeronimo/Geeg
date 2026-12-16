"""Geeg storage on the laptop's 5 TB external drive (D:), plus the shared Geeg persona.
Standard library only.

  <root>\\chats\\<device>\\<yyyy>\\<id>.json.gz   compacted chats the N30 (or Desktop) sends; indexed with
                                                SQLite FTS5 so either side can search and reopen them
  <root>\\backups\\<device>\\<name>\\<stamp>.bin   backups (the N30's encrypted DB export, worker /data/geeg
                                                tarballs); sha256 checked, last KEEP per name kept
  <root>\\persona.json                           who Geeg is, the same on the N30 and the laptop; cfg edits it
                                                and adds lessons ("teach") from Desktop or the phone

<root> = GEEG_STORE, else D:\\Geeg when D: exists (the 5 TB drive, beside D:\\Media and D:\\Backup,
which this never touches), else C:\\Geeg\\store. The N30 stays the authority for its own memory:
these are copies it chose to send, and deleting one here never deletes anything on the phone.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import shutil
import sqlite3
import threading
import time
from pathlib import Path

KEEP = 7
MAX_BACKUP = 4 * 1024 ** 3
_SAFE = re.compile(r"[^A-Za-z0-9._-]")

DEFAULT_PERSONA = {
    "name": "Geeg",
    "user_names": ["cfg", "los", "boss"],
    # Same wording as the N30's ConversationStyle.systemPromptLine (app.geeg.assist), so both sound alike.
    "style": ("You are Geeg, cfg's own assistant, on cfg's phone and laptop. "
              "The user goes by cfg, los, boss (lowercase). Answer first, in plain spoken words, "
              "matching their length and tone. If a request is unclear, ask one short question at most; "
              "if you already asked, make your best guess and say it is a guess. Use what was just said "
              "for follow-ups instead of asking them to repeat. Never claim you did something you did not do."),
    "lessons": [],
}


def default_root() -> Path:
    if os.environ.get("GEEG_STORE"):
        return Path(os.environ["GEEG_STORE"])
    if os.name == "nt" and Path("D:/").exists():
        return Path("D:/Geeg")
    return Path(os.environ.get("GEEG_ROOT", r"C:\Geeg")) / "store"


def safe(name: str) -> str:
    s = _SAFE.sub("_", str(name or ""))[:80].strip("._")
    if not s:
        raise ValueError("empty name")
    return s


class Vault:
    def __init__(self, root: str | Path | None = None):
        self.root = Path(root) if root else default_root()
        (self.root / "chats").mkdir(parents=True, exist_ok=True)
        (self.root / "backups").mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.teach_sink = None      # set by laptop_app: where "teach" goes (the memory bank)
        self.lesson_source = None   # set by laptop_app: lessons from the memory bank
        self.db = sqlite3.connect(str(self.root / "vault.db"), check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        with self.lock:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.executescript("""
CREATE TABLE IF NOT EXISTS chats (id TEXT PRIMARY KEY, device TEXT, title TEXT, project TEXT, updated REAL,
  messages INTEGER, path TEXT);
CREATE VIRTUAL TABLE IF NOT EXISTS chats_fts USING fts5(id UNINDEXED, title, body);
CREATE TABLE IF NOT EXISTS backups (device TEXT, name TEXT, stamp TEXT, path TEXT, bytes INTEGER, sha256 TEXT);
""")

    # ---------- chats ----------
    def put_chat(self, c: dict) -> dict:
        cid, device = safe(c["id"]), safe(c.get("device", "n30"))
        msgs = c.get("messages") or []
        if not isinstance(msgs, list):
            raise ValueError("messages must be a list")
        doc = {"id": cid, "device": device, "title": str(c.get("title") or "")[:200],
               "project": c.get("project"), "summary": c.get("summary"), "messages": msgs,
               "updated": float(c.get("updated") or time.time())}
        rel = Path("chats") / device / time.strftime("%Y", time.localtime(doc["updated"])) / f"{cid}.json.gz"
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        with gzip.open(tmp, "wt", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False)
        os.replace(tmp, path)
        body = (doc["summary"] or "") + "\n" + "\n".join(str(m.get("content", "")) for m in msgs if isinstance(m, dict))
        with self.lock:
            old = self.db.execute("SELECT path FROM chats WHERE id=?", (cid,)).fetchone()
            if old and old["path"] != str(rel):
                (self.root / old["path"]).unlink(missing_ok=True)
            self.db.execute("INSERT OR REPLACE INTO chats VALUES(?,?,?,?,?,?,?)",
                            (cid, device, doc["title"], doc["project"], doc["updated"], len(msgs), str(rel)))
            self.db.execute("DELETE FROM chats_fts WHERE id=?", (cid,))
            self.db.execute("INSERT INTO chats_fts VALUES(?,?,?)", (cid, doc["title"], body))
        return {"id": cid, "messages": len(msgs), "path": str(rel)}

    def get_chat(self, cid: str) -> dict | None:
        with self.lock:
            r = self.db.execute("SELECT path FROM chats WHERE id=?", (safe(cid),)).fetchone()
        if not r:
            return None
        with gzip.open(self.root / r["path"], "rt", encoding="utf-8") as f:
            return json.load(f)

    def find_chats(self, q: str = "", limit: int = 30) -> list[dict]:
        with self.lock:
            if q.strip():
                terms = " ".join('"' + t.replace('"', "") + '"' for t in q.split()[:8])
                rows = self.db.execute(
                    "SELECT c.*, snippet(chats_fts, 2, '[', ']', '…', 12) AS snip FROM chats_fts "
                    "JOIN chats c ON c.id=chats_fts.id WHERE chats_fts MATCH ? ORDER BY rank LIMIT ?", (terms, limit))
            else:
                rows = self.db.execute("SELECT *, NULL AS snip FROM chats ORDER BY updated DESC LIMIT ?", (limit,))
            return [{k: r[k] for k in ("id", "device", "title", "project", "updated", "messages", "snip")} for r in rows]

    # ---------- backups ----------
    def put_backup(self, device: str, name: str, stream, length: int, sha256: str | None = None) -> dict:
        if length > MAX_BACKUP:
            raise ValueError("too large")
        device, name = safe(device), safe(name)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        d = self.root / "backups" / device / name
        d.mkdir(parents=True, exist_ok=True)
        path, tmp, h, left = d / f"{stamp}.bin", d / f"{stamp}.part", hashlib.sha256(), length
        with open(tmp, "wb") as f:
            while left > 0:
                chunk = stream.read(min(1 << 20, left))
                if not chunk:
                    break
                f.write(chunk)
                h.update(chunk)
                left -= len(chunk)
        if left or (sha256 and sha256.lower() != h.hexdigest()):
            tmp.unlink(missing_ok=True)
            raise ValueError("incomplete upload" if left else "sha256 mismatch")
        os.replace(tmp, path)
        with self.lock:
            self.db.execute("INSERT INTO backups VALUES(?,?,?,?,?,?)",
                            (device, name, stamp, str(path.relative_to(self.root)), length, h.hexdigest()))
            old = self.db.execute("SELECT rowid, path FROM backups WHERE device=? AND name=? ORDER BY stamp DESC "
                                  "LIMIT -1 OFFSET ?", (device, name, KEEP)).fetchall()
            for r in old:
                (self.root / r["path"]).unlink(missing_ok=True)
                self.db.execute("DELETE FROM backups WHERE rowid=?", (r["rowid"],))
        return {"device": device, "name": name, "stamp": stamp, "bytes": length, "sha256": h.hexdigest()}

    def backups(self) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.db.execute("SELECT * FROM backups ORDER BY device, name, stamp DESC")]

    def usage(self) -> dict:
        du = shutil.disk_usage(self.root)
        return {"root": str(self.root), "free_gb": round(du.free / 1e9, 1), "total_gb": round(du.total / 1e9, 1)}

    # ---------- persona ----------
    def persona(self) -> dict:
        p = self.root / "persona.json"
        try:
            return {**DEFAULT_PERSONA, **json.loads(p.read_text(encoding="utf-8"))}
        except (OSError, ValueError):
            return dict(DEFAULT_PERSONA)

    def set_persona(self, upd: dict) -> dict:
        cur = self.persona()
        for k in ("name", "style"):
            if isinstance(upd.get(k), str) and upd[k].strip():
                cur[k] = upd[k].strip()[:4000]
        if isinstance(upd.get("user_names"), list):
            cur["user_names"] = [str(x)[:30] for x in upd["user_names"]][:10]
        if isinstance(upd.get("lessons"), list):
            cur["lessons"] = [str(x)[:500] for x in upd["lessons"]][:100]
        if isinstance(upd.get("teach"), str) and upd["teach"].strip():
            if self.teach_sink:                       # laptop app: lessons live in the memory bank (LESSON)
                self.teach_sink(upd["teach"].strip()[:500])
            else:
                cur["lessons"] = (cur["lessons"] + [upd["teach"].strip()[:500]])[-100:]
        p = self.root / "persona.json"
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, p)
        return cur

    def system_prompt(self) -> str:
        p = self.persona()
        s = p["style"]
        seen, lessons = set(), []
        for x in p["lessons"] + (self.lesson_source() if self.lesson_source else []):      # a lesson said twice is said once
            k = re.sub(r"[\s.!;:,]+$", "", re.sub(r"\s+", " ", str(x).strip().lower()))
            if k and k not in seen:
                seen.add(k)
                lessons.append(x)
        if lessons:
            s += "\n\nThings cfg taught you:\n" + "\n".join(f"- {x}" for x in lessons[-30:])
        return s
