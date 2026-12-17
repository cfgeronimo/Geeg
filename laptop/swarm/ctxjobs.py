"""Job parts with context by fingerprint (POST /jobs), coordinator side.

A job part is a list of context blocks plus the part's own text. Each block is identified by
h = sha256 of its normalised UTF-8 text (\\n line ends, trailing whitespace stripped from each line and the end),
full lowercase hex. The sender gives a block's text the first time, and later only {"h"}; the coordinator keeps
every block it has seen, and knows which work items each phone holds in its own cache, so a block a phone already
holds goes to it as {"h"} alone. The phone rebuilds the prompt byte-for-byte the same way every time, so the model
server's prompt cache can reuse the shared prefix:

    system = SYSTEM[kind]                      (constant per kind)
    user   = SEP.join(block texts in list order) + SEP + text      (SEP below; no ids, no timestamps)

Block order is the sender's: playbook, task, work items sorted by hash, then the part's text last. Work items the
coordinator adds from the shared lesson pool join the work-item group, which stays sorted by hash.
"""
from __future__ import annotations

import hashlib
import json
import re
import time

SEP = "\n\n---\n\n"
KINDS = {"code": "code_part", "coding": "code_part", "code_part": "code_part",
         "research": "research_part", "research_part": "research_part",
         "summary": "summary_part", "summary_part": "summary_part",
         "extract": "extract_part", "extraction": "extract_part", "extract_part": "extract_part",
         "chat": "chat_part", "chat_part": "chat_part"}
BLOCK_KINDS = ("task", "playbook", "work_item", "file")
# constant per kind, so the prefix the model server caches never changes
SYSTEM = {
    "code_part": "You write one part of a larger program. Use the context above the last block. Reply with complete, "
                 "correct Python code in one ```python block, nothing else.",
    "research_part": "Answer the last block using only the context above it. Name the context lines you used. "
                     "If the context does not contain the answer, say: not in context.",
    "summary_part": "Summarise the context above the last block as the last block asks. Be short and exact.",
    "extract_part": "Extract exactly what the last block asks from the context above it. Reply with JSON only.",
    "chat_part": "Answer the last block. Use the context above it where it helps. Be short.",
}
ORDER = {"playbook": 0, "task": 1, "work_item": 2, "file": 3}
MAX_BLOCK = 60_000

SCHEMA = """
CREATE TABLE IF NOT EXISTS ctx_blocks (h TEXT PRIMARY KEY, kind TEXT, text TEXT, size INTEGER, at REAL);
CREATE TABLE IF NOT EXISTS ctx_held (worker TEXT, h TEXT, PRIMARY KEY (worker, h));
CREATE TABLE IF NOT EXISTS ctx_stats (task INTEGER PRIMARY KEY, worker TEXT, bytes_sent INTEGER,
  bytes_referenced INTEGER, blocks INTEGER, at REAL);
"""
# Byte counts (agreed with the laptop app's ctxsend.resent_share): bytes_sent = context bytes that travelled to the
# phone as text; bytes_referenced = context bytes that went as a hash only (the phone had them). They don't
# overlap: total = sent + referenced, resent_share = sent / total.


def normalise(text: str) -> str:
    t = str(text).replace("\r\n", "\n").replace("\r", "\n")
    return "\n".join(l.rstrip() for l in t.split("\n")).rstrip()


def fingerprint(text: str) -> str:
    return hashlib.sha256(normalise(text).encode("utf-8")).hexdigest()


class Reject(Exception):
    def __init__(self, code: int, body: dict):
        super().__init__(body.get("error", ""))
        self.code, self.body = code, body


class ContextStore:
    def __init__(self, db, lock):
        self.db, self.lock = db, lock
        with self.lock:
            self.db.executescript(SCHEMA)
            cols = {r[1] for r in self.db.execute("PRAGMA table_info(ctx_stats)")}
            for c in ("cached_tokens", "new_prompt_tokens"):
                if c not in cols:
                    self.db.execute(f"ALTER TABLE ctx_stats ADD COLUMN {c} INTEGER")

    def resolve(self, blocks: list, personal) -> list[dict]:
        """Check every block; learn new texts. Unknown hash -> 409 missing; personal text -> 422."""
        if not isinstance(blocks, list):
            raise Reject(400, {"error": "context must be a list"})
        out, missing = [], []
        for b in blocks:
            if not isinstance(b, dict) or not re.fullmatch(r"[0-9a-f]{64}", str(b.get("h", ""))):
                raise Reject(400, {"error": "each block needs h: 64 lowercase hex"})
            h = b["h"]
            if "text" in b:
                text = normalise(b["text"])
                if len(text) > MAX_BLOCK:
                    raise Reject(413, {"error": f"block {h[:12]} over {MAX_BLOCK} chars"})
                if fingerprint(text) != h:
                    raise Reject(400, {"error": f"block {h[:12]} text does not match its hash"})
                kind = b.get("kind") if b.get("kind") in BLOCK_KINDS else "task"
                if personal(text) or personal({k: v for k, v in b.items() if k != "text"}):
                    raise Reject(422, {"error": "personal block refused", "h": h})
                with self.lock:
                    self.db.execute("INSERT OR IGNORE INTO ctx_blocks VALUES (?,?,?,?,?)",
                                    (h, kind, text, len(text.encode()), time.time()))
                out.append({"h": h, "kind": kind, "text": text})
                continue
            with self.lock:
                r = self.db.execute("SELECT kind, text FROM ctx_blocks WHERE h=?", (h,)).fetchone()
            if not r:
                missing.append(h)
                continue
            if personal(r[1]):
                raise Reject(422, {"error": "personal block refused", "h": h})
            out.append({"h": h, "kind": r[0], "text": r[1]})
        if missing:
            raise Reject(409, {"missing": missing})
        return out

    def with_memory(self, blocks: list[dict], items: list[dict]) -> list[dict]:
        """Add work-memory items as work_item blocks; keep the group order rule (work items sorted by hash)."""
        have = {b["h"] for b in blocks}
        for it in items:
            text = normalise(f"[{it['kind']}] {it['text']}")
            h = fingerprint(text)
            if h not in have:
                have.add(h)
                with self.lock:
                    self.db.execute("INSERT OR IGNORE INTO ctx_blocks VALUES (?,?,?,?,?)",
                                    (h, "work_item", text, len(text.encode()), time.time()))
                blocks.append({"h": h, "kind": "work_item", "text": text})
        head = [b for b in blocks if b["kind"] != "work_item" and ORDER.get(b["kind"], 3) < 2]
        items_ = sorted((b for b in blocks if b["kind"] == "work_item"), key=lambda b: b["h"])
        tail = [b for b in blocks if b["kind"] != "work_item" and ORDER.get(b["kind"], 3) >= 2]
        return head + items_ + tail

    def for_phone(self, worker: str, blocks: list[dict]) -> tuple[list[dict], int, int]:
        """The packet's context: {"h"} alone for work items the phone holds, else the full block."""
        with self.lock:
            held = {r[0] for r in self.db.execute("SELECT h FROM ctx_held WHERE worker=?", (worker,))}
        out, sent, ref = [], 0, 0
        for b in blocks:
            size = len(b["text"].encode())
            if b["kind"] == "work_item" and b["h"] in held:
                out.append({"h": b["h"]})
                ref += size
            else:
                out.append({"h": b["h"], "kind": b["kind"], "text": b["text"]})
                sent += size
        return out, sent, ref

    def record(self, task: int, worker: str, sent: int, ref: int, n: int) -> None:
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO ctx_stats (task, worker, bytes_sent, bytes_referenced, blocks, at) "
                            "VALUES (?,?,?,?,?,?)",
                            (task, worker, sent, ref, n, time.time()))

    def record_tokens(self, task: int, cached: int, new: int) -> None:
        with self.lock:
            self.db.execute("UPDATE ctx_stats SET cached_tokens=?, new_prompt_tokens=? WHERE task=?", (cached, new, task))

    def stats(self, task: int) -> dict:
        """Per part: bytes (see above) and the model server's prompt cache: cached_share = cached prompt tokens /
        all prompt tokens (llama-server timings cache_n and prompt_n)."""
        with self.lock:
            r = self.db.execute("SELECT bytes_sent, bytes_referenced, cached_tokens, new_prompt_tokens FROM ctx_stats "
                                "WHERE task=?", (task,)).fetchone()
        if not r:
            return {"bytes_sent": None, "bytes_referenced": None, "resent_share": None, "cached_tokens": None,
                    "new_prompt_tokens": None, "cached_share": None}
        tot, toks = (r[0] or 0) + (r[1] or 0), (r[2] or 0) + (r[3] or 0)
        return {"bytes_sent": r[0], "bytes_referenced": r[1], "resent_share": round(r[0] / tot, 3) if tot else None,
                "cached_tokens": r[2], "new_prompt_tokens": r[3],
                "cached_share": round(r[2] / toks, 3) if r[2] is not None and toks else None}

    @staticmethod
    def item_hash(it: dict) -> str:
        return fingerprint(f"[{it['kind']}] {it['text']}")

    def set_held(self, worker: str, hashes) -> None:
        if not isinstance(hashes, list):
            return
        hs = [h for h in hashes if isinstance(h, str) and re.fullmatch(r"[0-9a-f]{64}", h)]
        with self.lock:
            self.db.execute("DELETE FROM ctx_held WHERE worker=?", (worker,))
            self.db.executemany("INSERT OR IGNORE INTO ctx_held VALUES (?,?)", [(worker, h) for h in hs])

    def held(self, worker: str) -> list[str]:
        with self.lock:
            return [r[0] for r in self.db.execute("SELECT h FROM ctx_held WHERE worker=? ORDER BY h", (worker,))]

    def text_of(self, hashes) -> list[dict]:
        with self.lock:
            return [{"h": r[0], "kind": r[1], "text": r[2]} for r in self.db.execute(
                f"SELECT h, kind, text FROM ctx_blocks WHERE h IN ({','.join('?' * len(hashes))})", list(hashes))]


def build_prompt(system: str, texts: list[str], text: str) -> list[dict]:
    """The one way a part's prompt is assembled (phone side uses the same function)."""
    return [{"role": "system", "content": system}, {"role": "user", "content": SEP.join(list(texts) + [text])}]


def stats_json(row) -> dict:
    return json.loads(json.dumps(dict(row))) if row else {}


# ---------- phone side: the worker's own cache of work-item blocks ----------
CACHE_CAP = 64 * 1024 * 1024


class BlockCache:
    """~/geeg/ctx_cache.db on the phone: work items only, 64 MB, least recently used dropped first."""

    def __init__(self, path, cap: int = CACHE_CAP):
        import sqlite3
        self.db = sqlite3.connect(str(path))
        self.cap = cap
        self.db.execute("CREATE TABLE IF NOT EXISTS blocks (h TEXT PRIMARY KEY, text TEXT, size INTEGER, used REAL)")

    def get(self, h: str):
        r = self.db.execute("SELECT text FROM blocks WHERE h=?", (h,)).fetchone()
        if r:
            self.db.execute("UPDATE blocks SET used=? WHERE h=?", (time.time(), h))
        return r[0] if r else None

    def put(self, h: str, text: str) -> None:
        if fingerprint(text) != h:
            return
        self.db.execute("INSERT OR REPLACE INTO blocks VALUES (?,?,?,?)", (h, text, len(text.encode()), time.time()))
        total = self.db.execute("SELECT IFNULL(SUM(size),0) FROM blocks").fetchone()[0]
        while total > self.cap:
            r = self.db.execute("SELECT h, size FROM blocks ORDER BY used LIMIT 1").fetchone()
            self.db.execute("DELETE FROM blocks WHERE h=?", (r[0],))
            total -= r[1]

    def hashes(self) -> list[str]:
        return [r[0] for r in self.db.execute("SELECT h FROM blocks ORDER BY h")]

    def close(self) -> None:
        self.db.commit()
        self.db.close()


def assemble(packet_ctx: list[dict], cache: "BlockCache") -> tuple[list[str], list[str]]:
    """Block texts in order from the packet and the phone's cache; returns (texts, missing hashes)."""
    texts, missing = [], []
    for b in packet_ctx or []:
        if "text" in b:
            t = normalise(b["text"])
            if b.get("kind") == "work_item":
                cache.put(b["h"], t)
            texts.append(t)
        else:
            t = cache.get(b["h"])
            if t is None:
                missing.append(b["h"])
            else:
                texts.append(t)
    return texts, missing
