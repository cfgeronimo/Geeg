"""Meaning index on the laptop (finish plan 7.7): find things cfg said or decided without the exact words.

One index over three kinds of text:
  memory   the N30's synced memory items (the read copy in mind.db)
  n30      the N30's past conversations, sent in by the phone (POST /mind/recall/ingest)
  import   cfg's old Claude and ChatGPT exports, read from D:\\Geeg\\imports

Each text is cut into chunks, kept in mind.db with a keyword index (FTS5) and a vector from a small embedding
model that runs on the CPU only (llama-server --embedding with no GPU layers, GEEG_EMBED_URL). Search mixes the
two, so it still works by keyword when the embedding server is down. Indexing is heavy work and takes the laptop's
one heavy turn. Nothing here ever goes to a worker phone or a cloud model.
"""
from __future__ import annotations

import array
import hashlib
import json
import math
import re
import time
import urllib.request
import zipfile
from pathlib import Path

import heavy

SCHEMA = """
CREATE TABLE IF NOT EXISTS recall_doc (id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT NOT NULL, ref TEXT NOT NULL, part INTEGER DEFAULT 0,
  title TEXT DEFAULT '', text TEXT NOT NULL, at REAL, hash TEXT NOT NULL, vec BLOB, UNIQUE(source, ref, part));
CREATE INDEX IF NOT EXISTS recall_doc_hash ON recall_doc(hash);
CREATE TABLE IF NOT EXISTS recall_line (id INTEGER PRIMARY KEY, c INTEGER, role TEXT, text TEXT, via TEXT, at REAL);
CREATE TABLE IF NOT EXISTS recall_gone (kw TEXT PRIMARY KEY, at REAL);
CREATE VIRTUAL TABLE IF NOT EXISTS recall_fts USING fts5(title, text, content='recall_doc', content_rowid='id', tokenize='porter unicode61');
CREATE TRIGGER IF NOT EXISTS recall_ai AFTER INSERT ON recall_doc BEGIN
  INSERT INTO recall_fts(rowid, title, text) VALUES (new.id, new.title, new.text); END;
CREATE TRIGGER IF NOT EXISTS recall_ad AFTER DELETE ON recall_doc BEGIN
  INSERT INTO recall_fts(recall_fts, rowid, title, text) VALUES ('delete', old.id, old.title, old.text); END;
"""
SOURCES = ("memory", "n30", "import")
CHUNK = 900                  # characters; about 220 tokens, well inside a small embedding model's window
DIMS = 256                   # vectors are cut to their first 256 numbers (Matryoshka models keep their meaning there)
BATCH = 16
MAX_EXPORT = 800 * 2 ** 20     # a conversations file bigger than this is left alone
RERANK_POOL, RERANK_CHARS = 4, 400      # how many of the best matches the reranker reads, and how much of each (live,
                                        # Dec 16: 6 x 600 characters took 2.5 s on the processor, 6 short notes 0.35 s)
RERANK_CLEAR = 0.1                      # a best match this far ahead of the next needs no second opinion
FORGOTTEN = "[forgotten]"                # what the phone sends in place of a new line that says a forgotten thing
CHAT_SOURCES = ("n30", "import")        # past conversations: a forgotten memory hides the exchanges that carry it
MIN_COS = 0.30
GOOD = 0.35                  # a search score at or above this is a real match; below it is a guess
QUERY_PREFIX = "task: search result | query: "
DOC_PREFIX = "title: {title} | text: "
STOP = set("a an and are as at be but by did do for from had has have how i if in is it me my of on or our so that the this to was we "
           "were what when where which who why will with you your about".split())
_dot = getattr(math, "sumprod", None) or (lambda a, b: sum(x * y for x, y in zip(a, b)))


def chunks(text: str, size: int = CHUNK) -> list[str]:
    """Cut at paragraph, then sentence ends, so a chunk reads as a whole thought."""
    text = re.sub(r"[ \t]+", " ", (text or "").replace("\r\n", "\n")).strip()
    if len(text) <= size:
        return [text] if text else []
    out, cur = [], ""
    for piece in re.split(r"(?<=[.!?])\s+|\n{2,}", text):
        piece = piece.strip()
        while len(piece) > size:                       # one very long run: cut it hard
            out.append((cur + " " + piece[:size - len(cur) - 1]).strip() if cur else piece[:size])
            piece, cur = piece[len(out[-1]) - (len(cur) + 1 if cur else 0):], ""
        if cur and len(cur) + len(piece) + 1 > size:
            out.append(cur)
            cur = piece
        else:
            cur = (cur + " " + piece).strip()
    if cur:
        out.append(cur)
    return out


def norm(v: list[float]) -> array.array:
    v = list(v)[:DIMS]
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return array.array("f", (x / n for x in v))


def keywords(q: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9']{2,}", q.lower()) if w not in STOP][:12]


def holds_forgotten(text: str, forgotten: list[set]) -> bool:
    """True when the text carries a forgotten memory: most of that item's own words are in it."""
    low = text.lower()
    for kw in forgotten:
        n = sum(1 for w in kw if w in low)
        if n >= 2 and n / len(kw) >= 0.6:
            return True
    return False


def note_forgotten(mind, text: str, now=time.time) -> bool:
    """A memory the phone forgot: only its key words are kept (not the sentence), so the past conversations that
    carry it stay out of every search. Nothing is deleted; the exchanges are hidden."""
    kw = sorted(set(keywords(text or "")))
    if len(kw) < 2:
        return False
    mind.x("CREATE TABLE IF NOT EXISTS recall_gone (kw TEXT PRIMARY KEY, at REAL)")
    mind.x("INSERT OR REPLACE INTO recall_gone(kw, at) VALUES(?,?)", (" ".join(kw), now()))
    return True


def forgotten_words(mind) -> list[set]:
    """The key words of every forgotten item: the phone's (kept as words) and the laptop's own (marked forgotten)."""
    out = []
    try:
        out = [set(r["kw"].split()) for r in mind.q("SELECT kw FROM recall_gone")]
    except Exception:
        pass
    for r in mind.q("SELECT text FROM memory WHERE forgotten=1"):
        kw = set(keywords(r["text"]))
        if len(kw) >= 2:
            out.append(kw)
    return out


# ---------- readers for cfg's old chats ----------
def export_files(folder: Path) -> list[tuple[str, tuple, object]]:
    """The conversations files under the imports folder, also inside the .zip an export arrives as.
    -> [(name for refs, (size, mtime) to tell a changed file, a function that returns its bytes)]"""
    out = []
    for f in sorted(folder.rglob("*")):
        try:
            if f.is_file() and f.suffix.lower() == ".json" and f.name.lower().startswith("conversations"):
                st = f.stat()
                out.append((f"{f.parent.name}/{f.name}", (st.st_size, int(st.st_mtime)), f.read_bytes))
            elif f.is_file() and f.suffix.lower() == ".zip":
                st = f.stat()
                with zipfile.ZipFile(f) as z:
                    for n in z.namelist():
                        base = n.rsplit("/", 1)[-1].lower()
                        if base.startswith("conversations") and base.endswith(".json") and z.getinfo(n).file_size <= MAX_EXPORT:
                            out.append((f"{f.stem}/{n}", (st.st_size, int(st.st_mtime)), lambda f=f, n=n: zipfile.ZipFile(f).read(n)))
        except (OSError, zipfile.BadZipFile):
            continue          # still being copied, or not a real zip: the next pass tries again
    return out


def read_export(path, raw: bytes | None = None) -> list[dict]:
    """A Claude or ChatGPT export file (conversations.json) -> [{"ref", "title", "text", "at"}], one per exchange."""
    try:
        data = json.loads(raw.decode("utf-8", "replace") if raw is not None else Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    path = Path(str(path))
    out = []
    for conv in data if isinstance(data, list) else []:
        if not isinstance(conv, dict):
            continue
        cid = str(conv.get("uuid") or conv.get("id") or conv.get("conversation_id") or hashlib.sha1(json.dumps(conv)[:2000].encode()).hexdigest()[:16])
        title = str(conv.get("name") or conv.get("title") or "")[:120]
        turns = []
        if isinstance(conv.get("chat_messages"), list):                       # Claude
            for m in conv["chat_messages"]:
                text = m.get("text") or " ".join(str(c.get("text") or "") for c in m.get("content") or [] if isinstance(c, dict))
                turns.append(("cfg" if m.get("sender") == "human" else "assistant", text, _when(m.get("created_at"))))
        elif isinstance(conv.get("mapping"), dict):                           # ChatGPT
            nodes = [n.get("message") for n in conv["mapping"].values() if isinstance(n, dict) and n.get("message")]
            for m in sorted(nodes, key=lambda m: m.get("create_time") or 0):
                role = (m.get("author") or {}).get("role")
                parts = (m.get("content") or {}).get("parts") or []
                text = " ".join(p for p in parts if isinstance(p, str))
                if role in ("user", "assistant") and text.strip():
                    turns.append(("cfg" if role == "user" else "assistant", text, m.get("create_time")))
        pair, n = [], 0
        for who, text, at in turns:
            if not (text or "").strip():
                continue
            if who == "cfg" and pair:
                out.append(_exchange(path, cid, n, title, pair))
                pair, n = [], n + 1
            pair.append((who, text.strip(), at))
        if pair:
            out.append(_exchange(path, cid, n, title, pair))
    return out


def _when(s) -> float | None:
    if isinstance(s, (int, float)):
        return float(s)
    try:
        return time.mktime(time.strptime(str(s)[:19], "%Y-%m-%dT%H:%M:%S"))
    except (ValueError, TypeError):
        return None


def _exchange(path: Path, cid: str, n: int, title: str, pair: list) -> dict:
    text = "\n".join(f"{who}: {t[:4000]}" for who, t, _ in pair)
    return {"ref": f"{Path(path).parent.name}/{cid}/{n}", "title": title, "text": text, "at": next((a for _, _, a in pair if a), None),
            "turns": [(who, t) for who, t, _ in pair]}


# ---------- the index ----------
def http_rerank(url: str, timeout: float = 1.5, post=None):
    """A llama-server started with --reranking: POST /v1/rerank {"query", "documents"} -> a score per document.
    The short time limit keeps a memory question quick: a slow reranker is skipped, not waited for."""
    def rerank(query: str, texts: list[str]):
        body = json.dumps({"query": query, "documents": texts}).encode()
        if post is not None:
            out = post(url.rstrip("/") + "/v1/rerank", body, timeout)
        else:
            req = urllib.request.Request(url.rstrip("/") + "/v1/rerank", data=body, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                out = json.loads(r.read())
        scores = [None] * len(texts)
        for x in out.get("results") or []:
            if isinstance(x.get("index"), int) and 0 <= x["index"] < len(texts):
                scores[x["index"]] = float(x.get("relevance_score", x.get("score", 0)))
        return None if any(v is None for v in scores) else scores
    return rerank


class Recall:
    def __init__(self, mind, embed=None, now=time.time):
        """embed(texts) -> [[float]] or None when the embedding server is down."""
        self.mind, self.embed, self.now = mind, embed, now
        self.rerank = None           # rerank(query, texts) -> [score per text] or None; set once a reranker is installed
        self._rerank_down = 0.0
        with mind.lock:
            mind.db.executescript(SCHEMA)
        self._vecs = None            # [(id, array)] kept in memory; dropped when the index changes
        self._down_until = 0.0       # the embedding server did not answer: not asked again for a minute

    def _embed(self, texts: list[str]):
        if self.embed is None or self.now() < self._down_until:
            return None
        v = self.embed(texts)
        if not v:
            self._down_until = self.now() + 60
        return v

    # ----- putting text in -----
    def put(self, source: str, ref: str, title: str, text: str, at: float | None = None) -> int:
        """Stores one text as chunks (replacing what that ref held when it changed). -> chunks written; 0 = unchanged."""
        assert source in SOURCES
        parts = chunks(text)
        h = hashlib.sha256((title + "\n" + text).encode("utf-8", "replace")).hexdigest()[:24]
        have = self.mind.q("SELECT hash FROM recall_doc WHERE source=? AND ref=? LIMIT 1", (source, ref))
        if have and have[0]["hash"] == h:
            return 0
        self.mind.x("DELETE FROM recall_doc WHERE source=? AND ref=?", (source, ref))
        for i, p in enumerate(parts):
            self.mind.x("INSERT INTO recall_doc(source, ref, part, title, text, at, hash) VALUES(?,?,?,?,?,?,?)",
                        (source, ref, i, title[:200], p, at, h))
        self._vecs = None
        return len(parts)

    def remove(self, source: str, ref: str):
        self.mind.x("DELETE FROM recall_doc WHERE source=? AND ref=?", (source, ref))
        self._vecs = None

    def sync_memory(self) -> int:
        """The synced memory items are in the index too, so one search covers everything. -> texts changed."""
        n, live = 0, set()
        for m in self.mind.q("SELECT id, category, text, updated FROM memory WHERE forgotten=0 AND superseded IS NULL"):
            live.add(str(m["id"]))
            n += 1 if self.put("memory", str(m["id"]), m["category"].lower(), m["text"], m["updated"]) else 0
        for r in self.mind.q("SELECT DISTINCT ref FROM recall_doc WHERE source='memory'"):
            if r["ref"] not in live:
                self.remove("memory", r["ref"])
                n += 1
        return n

    def import_folder(self, folder: str | Path) -> dict:
        """Reads every conversations file under the imports folder (loose, or inside an export .zip). A file that has
        not changed since it was read is skipped. -> {"files", "exchanges", "new"}"""
        folder, files, total, new = Path(folder), 0, 0, 0
        if not folder.is_dir():
            return {"files": 0, "exchanges": 0, "new": 0}
        seen = self.mind.setting("recall_imports", {}) or {}
        for name, stamp, read in export_files(folder):
            if seen.get(name) == list(stamp):
                continue
            try:
                docs = read_export(name, read())
            except (OSError, zipfile.BadZipFile, MemoryError):
                continue
            files += 1 if docs else 0
            for d in docs:
                total += 1
                new += 1 if self.put("import", d["ref"], d["title"], d["text"], d["at"]) else 0
            seen[name] = list(stamp)
            self.mind.set_setting("recall_imports", seen)
        return {"files": files, "exchanges": total, "new": new}

    def ingest(self, docs: list) -> int:
        """Past conversations sent by the N30: [{"ref", "title", "text", "at"}] (a ref sent again replaces itself)."""
        n = 0
        for d in docs[:500]:
            if isinstance(d, dict) and isinstance(d.get("ref"), str) and isinstance(d.get("text"), str) and d["text"].strip():
                at = d.get("at") if isinstance(d.get("at"), (int, float)) else None
                n += 1 if self.put("n30", d["ref"][:120], str(d.get("title") or "")[:200], d["text"][:40000], at) else 0
        return n

    def clear_phone(self) -> int:
        """Drops the phone's chat lines and their index entries (its history was cleared there). -> lines dropped."""
        n = self.mind.x("DELETE FROM recall_line").rowcount
        self.mind.set_setting("recall_hide", [])
        self.mind.x("DELETE FROM recall_doc WHERE source='n30'")
        self._vecs = None
        return n

    def take_lines(self, lines: list, history: int | None = None, hide: list | None = None) -> int:
        """The N30's chat history, as it sends it: [{"id" rising, "c" chat number, "role" USER|ASSISTANT, "text", "via", "at" ms}].
        Lines are kept as they are and each chat touched is cut again into exchanges (cfg's line and the answers to it).
        history: a number the phone changes when its history is cleared; a new one drops what the laptop held.
        hide: every line id cfg's "forget" covers (the whole list each time). Those lines stay stored and are left
        out of the exchanges, so no search and no answer quotes them (cfg, Dec 16: "Hide them").
        -> the highest line id held."""
        if isinstance(history, int) and not isinstance(history, bool):
            if self.mind.setting("recall_history") not in (None, history):
                self.clear_phone()
            self.mind.set_setting("recall_history", history)
        touched = set()
        for ln in lines[:200]:
            if not (isinstance(ln, dict) and isinstance(ln.get("id"), int) and isinstance(ln.get("text"), str)):
                continue
            c_no = ln.get("c") if isinstance(ln.get("c"), int) else 0
            role = "cfg" if str(ln.get("role") or "").upper() == "USER" else "assistant"
            at = ln.get("at") / 1000 if isinstance(ln.get("at"), (int, float)) else None
            self.mind.x("INSERT OR REPLACE INTO recall_line(id, c, role, text, via, at) VALUES(?,?,?,?,?,?)",
                        (ln["id"], c_no, role, ln["text"][:8000], str(ln.get("via") or "")[:8], at))
            touched.add(c_no)
        if isinstance(hide, list):
            want = {i for i in hide[:2000] if isinstance(i, int) and not isinstance(i, bool)}
            have = set(self.mind.setting("recall_hide", []) or [])
            if want != have:
                changed = sorted(want ^ have)
                for k in range(0, len(changed), 500):
                    part = changed[k:k + 500]
                    touched.update(r["c"] for r in self.mind.q(f"SELECT DISTINCT c FROM recall_line WHERE id IN ({','.join('?' * len(part))})", part))
                self.mind.set_setting("recall_hide", sorted(want))
        hidden = set(self.mind.setting("recall_hide", []) or [])
        for c_no in touched:
            rows = [r for r in self.mind.q("SELECT id, role, text, at FROM recall_line WHERE c=? ORDER BY id", (c_no,))
                    if r["id"] not in hidden and r["text"].strip() != FORGOTTEN]
            group, refs = [], set()
            for r in rows + [None]:
                if group and (r is None or r["role"] == "cfg"):
                    text = "\n".join(f"{g['role']}: {g['text']}" for g in group)
                    refs.add(f"chat{c_no}/{group[0]['id']}")
                    self.put("n30", f"chat{c_no}/{group[0]['id']}", "", text, group[0]["at"])
                    group = []
                if r is not None:
                    group.append(r)
            for r in self.mind.q("SELECT DISTINCT ref FROM recall_doc WHERE source='n30' AND ref LIKE ?", (f"chat{c_no}/%",)):
                if r["ref"] not in refs:      # an exchange whose lines are hidden now
                    self.remove("n30", r["ref"])
        return self.have_lines()

    def have_lines(self) -> int:
        return self.mind.q("SELECT COALESCE(MAX(id), 0) AS n FROM recall_line")[0]["n"]

    # ----- vectors -----
    def pending(self) -> int:
        return self.mind.q("SELECT COUNT(*) AS n FROM recall_doc WHERE vec IS NULL")[0]["n"]

    def embed_pending(self, limit: int = 400, rest: float = 0.0, sleep=time.sleep) -> dict:
        """Gives vectors to chunks that have none, in small batches. Heavy: it takes the laptop's one heavy turn.
        -> {"done", "left", "why"?}"""
        if self.embed is None:
            return {"done": 0, "left": self.pending(), "why": "no embedding model is set up"}
        done = 0
        with heavy.Turn("memory index") as turn:
            if not turn:
                return {"done": 0, "left": self.pending(), "why": "the laptop is busy with another heavy job, or short of memory"}
            while done < limit:
                rows = self.mind.q("SELECT id, title, text FROM recall_doc WHERE vec IS NULL ORDER BY id LIMIT ?", (BATCH,))
                if not rows:
                    break
                vs = self._embed([DOC_PREFIX.format(title=r["title"] or "none") + r["text"] for r in rows])
                if not vs or len(vs) != len(rows):
                    return {"done": done, "left": self.pending(), "why": "the embedding model did not answer"}
                for r, v in zip(rows, vs):
                    self.mind.x("UPDATE recall_doc SET vec=? WHERE id=?", (norm(v).tobytes(), r["id"]))
                done += len(rows)
                heavy.take("memory index")           # keep the lock fresh on a long run
                if rest:
                    sleep(rest)
        self._vecs = None
        return {"done": done, "left": self.pending()}

    def _vectors(self) -> list:
        if self._vecs is None:
            vs = []
            for r in self.mind.q("SELECT id, vec FROM recall_doc WHERE vec IS NOT NULL"):
                a = array.array("f")
                a.frombytes(r["vec"])
                vs.append((r["id"], a))
            self._vecs = vs
        return self._vecs

    # ----- finding -----
    def search(self, query: str, limit: int = 5, sources: tuple | None = None) -> list[dict]:
        """[{source, ref, title, text, at, score, by}] best first. by: "meaning", "words" or "both"."""
        query = (query or "").strip()
        if not query:
            return []
        scores: dict[int, dict] = {}
        ws = keywords(query)
        if ws:
            match = " OR ".join(f'"{w}"' for w in ws)
            rows = self.mind.q("SELECT rowid AS id, bm25(recall_fts, 2.0, 1.0) AS bm FROM recall_fts WHERE recall_fts MATCH ? ORDER BY bm LIMIT 40", (match,))
            top = max((-r["bm"] for r in rows), default=0) or 1
            for r in rows:
                scores[r["id"]] = {"kw": -r["bm"] / top}
        qv = None
        v = self._embed([QUERY_PREFIX + query])
        qv = norm(v[0]) if v else None
        vec_ids = {i for i, _ in self._vectors()} if qv is not None else set()
        if qv is not None:
            best = sorted(((_dot(qv, a), i) for i, a in self._vectors() if len(a) == len(qv)), reverse=True)[:40]
            for cos, i in best:
                if cos >= MIN_COS:
                    scores.setdefault(i, {})["cos"] = cos
        if not scores:
            return []
        ids = list(scores)
        rows = {r["id"]: r for r in self.mind.q(f"SELECT id, source, ref, part, title, text, at FROM recall_doc WHERE id IN ({','.join('?' * len(ids))})", ids)}
        out = []
        for i, s in scores.items():
            r = rows.get(i)
            if not r or (sources and r["source"] not in sources):
                continue
            # words alone count by how much of the question they cover: one shared word out of three is a guess
            low = (r["title"] + " " + r["text"]).lower()
            cover = sum(1 for w in ws if (w[:5] if len(w) > 5 else w) in low) / len(ws) if ws else 0.0      # "decided" counts for "decide"
            kw = (0.5 + 0.5 * s.get("kw", 0)) * cover if "kw" in s else 0.0
            # a chunk that has no vector yet is judged by its words alone, as when there is no embedding model
            score = 0.6 * s.get("cos", 0) + 0.4 * kw if (qv is not None and i in vec_ids) else kw
            out.append({"source": r["source"], "ref": r["ref"], "title": r["title"], "text": r["text"], "at": r["at"], "score": round(score, 3),
                        "by": "both" if "cos" in s and "kw" in s else "meaning" if "cos" in s else "words"})
        out.sort(key=lambda d: -d["score"])
        gone = forgotten_words(self.mind)
        seen, top = set(), []
        for d in out:                                  # one chunk per text is enough
            if gone and d["source"] in CHAT_SOURCES and holds_forgotten(d["title"] + "\n" + d["text"], gone):
                continue                               # cfg said forget: the old exchange that says it stays hidden
            if (d["source"], d["ref"]) not in seen:
                seen.add((d["source"], d["ref"]))
                top.append(d)
        return self.reranked(query, top[:max(limit, RERANK_POOL)])[:limit]

    def search_wide(self, query: str, limit: int = 5, sources: tuple | None = None) -> list[dict]:
        """search(), asked twice for a long question: as it was said, and by its key words alone. A long question
        waters its own meaning down ("what happened when I asked you to note something about ..."); the better score
        of the two counts (live, Dec 16: 0 hits for the full question, 0.47 for its short form)."""
        found = self.search(query, limit, sources)
        short = " ".join(keywords(query))
        if len(query) < 40 or not short or short.lower() == query.lower().strip(" ?"):
            return found
        best = {(h["source"], h["ref"]): h for h in found}
        for h in self.search(short, limit, sources):
            k = (h["source"], h["ref"])
            if k not in best or h["score"] > best[k]["score"]:
                best[k] = h
        return sorted(best.values(), key=lambda h: -h["score"])[:limit]

    def reranked(self, query: str, hits: list[dict]) -> list[dict]:
        """A small reranker reads the question against each of the best few matches and puts them in order, so the
        phone gets the two that really answer it. The matches keep the scores of the places they move to (the
        phone's bar stays the same bar). Without a reranker, or when it is slow or down, the order stays."""
        if self.rerank is None or len(hits) < 2 or self.now() < self._rerank_down:
            return hits
        if hits[0]["score"] - hits[1]["score"] >= RERANK_CLEAR:
            return hits
        pool = hits[:RERANK_POOL]
        try:
            got = self.rerank(query, [(h["title"] + "\n" if h["title"] else "") + h["text"][:RERANK_CHARS] for h in pool])
        except Exception:
            got = None
        if not got or len(got) != len(pool):
            self._rerank_down = self.now() + 60
            return hits
        order = sorted(range(len(pool)), key=lambda i: -got[i])
        scores = [h["score"] for h in pool]
        # the reranker's own opinion goes along as "rerank", always 0 to 1 (a raw logit is squashed)
        own = [g if 0.0 <= g <= 1.0 else 1 / (1 + math.exp(-max(-30.0, min(30.0, g)))) for g in got]
        return [dict(pool[i], score=scores[k], rerank=round(own[i], 3), by=pool[i]["by"] + "+rerank") for k, i in enumerate(order)] + hits[RERANK_POOL:]

    def status(self) -> dict:
        by = {r["source"]: r["n"] for r in self.mind.q("SELECT source, COUNT(*) AS n FROM recall_doc GROUP BY source")}
        rr = None
        if self.rerank is not None:
            try:
                rr = bool(self.rerank("ping", ["ping", "pong"]))
            except Exception:
                rr = False
        return {"chunks": by, "without_vectors": self.pending(), "embedding": bool(self._embed(["ping"])), "reranker": rr}
