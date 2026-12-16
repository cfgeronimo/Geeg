"""Memory sync: the N30 is the only writer, the laptop keeps a read copy (docs/MEMORY_SYNC.md, format 1).

    Sync(mind).apply(body) -> (status, answer)      POST /mind/sync, called by the phone
    Sync(mind).status()                             GET  /mind/sync

The phone sends its change log (seq, id, v, put | forget). The laptop applies what is newer than it has, deletes
what was forgotten (text, search entry and vector; only the id stays, marked gone), and answers with its open
suggestions. Nothing the laptop learns is written into the copy: it goes back as a suggestion for the phone.
"""
from __future__ import annotations

import re

import screen
import time

from mind import pack

FORMAT = 1
MAX_CHANGES, MAX_TEXT, MAX_SUGGESTIONS = 200, 2000, 20
SCHEMA = """
CREATE TABLE IF NOT EXISTS synced (device TEXT NOT NULL, rid TEXT NOT NULL, v INTEGER NOT NULL, mid INTEGER,
  gone INTEGER DEFAULT 0, gen INTEGER DEFAULT 0, PRIMARY KEY(device, rid));
"""


class Sync:
    def __init__(self, mind, now=time.time):
        self.mind, self.now = mind, now
        with mind.lock:
            mind.db.executescript(SCHEMA)
            cols = {r["name"] for r in mind.q("PRAGMA table_info(suggestion)")}
            for col, kind in (("kind", "TEXT DEFAULT 'memory'"), ("explicit", "INTEGER DEFAULT 0")):
                if col not in cols:
                    mind.db.execute(f"ALTER TABLE suggestion ADD COLUMN {col} {kind}")

    # ----- state -----
    def state(self, device: str) -> dict:
        return self.mind.setting("sync:" + device, None) or {}

    def linked(self) -> bool:
        """True once a phone has synced: from then on the laptop does not write memory itself."""
        return bool(self.state("n30").get("at"))

    def is_synced(self, mid: int) -> bool:
        return bool(self.mind.q("SELECT 1 FROM synced WHERE mid=?", (mid,)))

    def status(self) -> dict:
        out = []
        for r in self.mind.q("SELECT key FROM setting WHERE key LIKE 'sync:%'"):
            dev = r["key"][5:]
            st = self.state(dev)
            n = self.mind.q("SELECT COUNT(*) AS n FROM synced WHERE device=? AND gone=0", (dev,))[0]["n"]
            out.append({"device": dev, "ack": st.get("ack", 0), "items": n, "at": st.get("at"), "full_open": bool(st.get("gen_open"))})
        return {"format": FORMAT, "devices": out, "suggestions": len(self.mind.suggestions())}

    # ----- one call from the phone -----
    def apply(self, b: dict) -> tuple[int, dict]:
        if not isinstance(b, dict) or not isinstance(b.get("format"), int):
            return 400, {"error": "format is missing"}
        if b["format"] > FORMAT:
            return 409, {"need_full": True, "format": FORMAT}
        dev = str(b.get("device") or "")
        if not re.fullmatch(r"[a-z0-9_-]{1,20}", dev):
            return 400, {"error": "device must be a short lowercase name"}
        changes, since, full = b.get("changes") or [], b.get("since"), bool(b.get("full"))
        if not isinstance(changes, list) or len(changes) > MAX_CHANGES or not isinstance(since, int):
            return 400, {"error": f"changes must be a list of at most {MAX_CHANGES}, and since a number"}
        clean = []
        for ch in changes:      # read the whole call first: a bad body changes nothing
            ok = (isinstance(ch, dict) and (full or isinstance(ch.get("seq"), int)) and ch.get("op") in ("put", "forget")
                  and isinstance(ch.get("v"), int) and str(ch.get("id") or "") and len(str(ch["id"])) <= 64)
            if ok and ch["op"] == "put":
                ok = isinstance(ch.get("text"), str) and 0 < len(ch["text"].strip()) <= MAX_TEXT and isinstance(ch.get("category"), str)
            if not ok:
                return 400, {"error": f"change {len(clean) + 1} cannot be read"}
            clean.append(ch)
        seqs = [] if full else [ch["seq"] for ch in clean]
        with self.mind.lock:
            st = self.state(dev)
            ack = st.get("ack", 0)
            # the copy lines up only if the phone continues exactly where the laptop stopped
            lined_up = bool(st.get("at")) and since == ack and seqs == list(range(ack + 1, ack + 1 + len(seqs)))
            if not full and not lined_up:
                return 200, self.answer(dev, ack, True)
            gen = st.get("gen_open") or 0
            if full and not gen:
                gen = st["gen_open"] = int(st.get("gen", 0)) + 1
            if full and b.get("more"):
                st["head_seen"] = max([st.get("head_seen", 0)] + [ch["seq"] for ch in clean if isinstance(ch.get("seq"), int)])
            for ch in clean:
                self.put(dev, ch, gen) if ch["op"] == "put" else self.forget(dev, str(ch["id"]), ch["v"])
            if seqs:
                ack = seqs[-1]
            if full and not b.get("more"):      # the last page: what the phone no longer has goes
                for r in self.mind.q("SELECT rid, v FROM synced WHERE device=? AND gone=0 AND gen<>?", (dev, gen)):
                    self.forget(dev, r["rid"], r["v"])
                st["gen"], st["gen_open"] = gen, 0
                heads = [b["head"]] if isinstance(b.get("head"), int) else [ch["seq"] for ch in clean if isinstance(ch.get("seq"), int)]
                ack = max(heads + [st.pop("head_seen", 0)]) if heads or st.get("head_seen") else since
            for hd in b.get("handled") or []:
                if isinstance(hd, dict) and isinstance(hd.get("sid"), int):
                    self.mind.x("UPDATE suggestion SET state=? WHERE id=? AND state='open'",
                                ("accepted" if hd.get("accepted") else "rejected", hd["sid"]))
            st.update(ack=ack, at=int(self.now()))
            self.mind.set_setting("sync:" + dev, st)
            try:      # the names the phones must never see follow the memory (laptop only)
                screen.write_names(self.mind)
            except Exception:
                pass
            return 200, self.answer(dev, ack, False)

    def answer(self, dev: str, ack: int, need_full: bool) -> dict:
        n = self.mind.q("SELECT COUNT(*) AS n FROM synced WHERE device=? AND gone=0", (dev,))[0]["n"]
        sugg = []
        for s in reversed(self.mind.suggestions()[:MAX_SUGGESTIONS]):
            d = {"sid": s["id"], "kind": s.get("kind") or "memory", "why": s["why"] or "", "at": int(s["created"] or 0)}
            m = re.fullmatch(r"(\w+) ([+-]?\d*\.?\d+)", s["text"]) if d["kind"] == "trait" else None
            if m:
                d.update(trait=m.group(1), delta=float(m.group(2)))
            else:
                d.update(kind="memory", category=s["category"], text=s["text"])
            if s.get("explicit"):
                d["explicit"] = True
            sugg.append(d)
        return {"format": FORMAT, "ack": ack, "need_full": need_full, "items": n, "suggestions": sugg}

    def put(self, dev: str, ch: dict, gen: int) -> None:
        rid, v, text, now = str(ch["id"]), ch["v"], ch["text"].strip(), self.now()
        row = self.mind.q("SELECT v, mid, gone FROM synced WHERE device=? AND rid=?", (dev, rid))
        if row and (row[0]["v"] > v or (row[0]["v"] == v and (row[0]["gone"] or row[0]["mid"]))):
            if row[0]["v"] == v and not row[0]["gone"]:
                self.mind.x("UPDATE synced SET gen=? WHERE device=? AND rid=?", (gen, dev, rid))
            return                              # nothing newer; a forgotten item stays gone
        vec = None
        if self.mind.embed:
            got = self.mind.embed([text])
            vec = pack(got[0]) if got else None
        cat = re.sub(r"[^A-Z_]", "", ch["category"].upper())[:20] or "NOTE"
        vals = (cat, text, float(ch.get("updated") or now), int(bool(ch.get("pinned"))), vec)
        mid = row[0]["mid"] if row else None
        if mid and self.mind.get(mid):
            self.mind.x("UPDATE memory SET category=?, text=?, updated=?, pinned=?, vec=?, forgotten=0 WHERE id=?", (*vals, mid))
        else:
            # the same words saved on the laptop before the link: the phone's copy takes its place
            self.mind.x("DELETE FROM memory WHERE lower(text)=lower(?) AND id NOT IN (SELECT mid FROM synced WHERE mid IS NOT NULL)", (text,))
            mid = self.mind.x("INSERT INTO memory(category, text, source, created, updated, pinned, vec) VALUES(?,?,?,?,?,?,?)",
                              (cat, text, dev, float(ch.get("created") or now), *vals[2:])).lastrowid
        self.mind.x("INSERT INTO synced(device, rid, v, mid, gone, gen) VALUES(?,?,?,?,0,?) ON CONFLICT(device, rid) DO UPDATE SET "
                    "v=excluded.v, mid=excluded.mid, gone=0, gen=excluded.gen", (dev, rid, v, mid, gen))

    def forget(self, dev: str, rid: str, v: int) -> None:
        row = self.mind.q("SELECT v, mid FROM synced WHERE device=? AND rid=?", (dev, rid))
        if row and row[0]["mid"]:
            self.mind.x("DELETE FROM memory WHERE id=?", (row[0]["mid"],))      # the trigger clears the search entry
        self.mind.x("INSERT INTO synced(device, rid, v, mid, gone) VALUES(?,?,?,NULL,1) ON CONFLICT(device, rid) DO UPDATE SET "
                    "v=max(v, excluded.v), mid=NULL, gone=1", (dev, rid, v))

    # ----- the laptop only suggests -----
    def suggest(self, category: str | None, text: str, why: str = "", explicit: bool = False, kind: str = "memory") -> dict:
        s = self.mind.suggest(category or "", text, why)
        self.mind.x("UPDATE suggestion SET kind=?, explicit=? WHERE id=?", (kind, int(explicit), s["id"]))
        return dict(s, kind=kind, explicit=int(explicit))
