"""Experiment registry: try many models per task kind and per phone, promote the winners.
Standard library only.

An entry says "try <model> for <kind> (on <worker>, or on any worker)". Its state is
  trial     gets tasks like any other candidate; the learner's Thompson sampling explores it
  promoted  the winner for that kind (and worker): small score bonus, shown as the pick on Desktop
  retired   never used for that kind again (other kinds are unaffected)

evaluate(kind) reads what the learner measured (quality per kind+model, from finished tasks, the
cross-checks and cfg's thumbs). With at least MIN_TRIES weighted results, the best mean is promoted
and anything more than MARGIN below it is retired. A phone runs one model at a time, so
next_swaps() lists which trial model each phone should load next (swapping itself is phase 19:
`provision.py push-model` + `serve`); nothing here touches a phone.
"""
from __future__ import annotations

import threading
import time

from learner import Learner, model_key, model_size_b

MIN_TRIES = 20
MARGIN = 0.1
BONUS = 0.1
STATES = ("trial", "promoted", "retired")


# rough bits per weight of common GGUF quants, to keep a trial off a phone it cannot fit
_BITS = {"Q8_0": 8.5, "Q6_K": 6.6, "Q5_K_M": 5.7, "Q4_K_M": 4.8, "Q4_0": 4.5, "IQ4_XS": 4.3, "Q3_K_M": 3.9,
         "IQ3_XXS": 3.1, "Q2_K": 3.0}


def file_gb(model: str) -> float:
    bits = next((v for k, v in _BITS.items() if k.lower() in model.lower()), 5.0)
    return model_size_b(model) * bits / 8


def fits_ram(model: str, w: dict) -> bool:
    """File must stay under ~40% of a phone's RAM (Android + context take the rest; matches the
    ROADMAP table: 4B Q4_K_M on 8 GB, 2B Q4_K_M on 4 GB). The laptop (L1, 6 GB GPU + 16 GB) takes up to 14 GB."""
    limit = 14.0 if w["id"].startswith("L") else 0.4 * (w.get("ram_gb") or 4)
    return file_gb(model) <= limit


class Experiments:
    def __init__(self, db, lock: threading.RLock, learner: Learner):
        self.db, self.lock, self.learner = db, lock, learner
        with self.lock:
            self.db.executescript("""
CREATE TABLE IF NOT EXISTS experiments (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL,
  worker TEXT, model TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'trial', created REAL, updated REAL, note TEXT,
  UNIQUE(kind, worker, model));
""")
        learner.policy = self.policy

    def seed(self, path) -> int:
        """Load experiments-seed.json once, into an empty table."""
        import json
        from pathlib import Path
        with self.lock:
            if self.db.execute("SELECT COUNT(*) FROM experiments").fetchone()[0]:
                return 0
        try:
            trials = json.loads(Path(path).read_text(encoding="utf-8"))["trials"]
        except (OSError, ValueError, KeyError):
            return 0
        for t in trials:
            self.add(t["kind"], t["model"], t.get("worker"), t.get("note", ""))
        return len(trials)

    def add(self, kind: str, model: str, worker: str | None = None, note: str = "") -> dict:
        now = time.time()
        with self.lock:
            self.db.execute("INSERT INTO experiments(kind, worker, model, state, created, updated, note) "
                            "VALUES(?,?,?,'trial',?,?,?) ON CONFLICT DO NOTHING",
                            (kind, worker or None, model_key(model), now, now, note[:300]))
            r = self.db.execute("SELECT * FROM experiments WHERE kind=? AND worker IS ? AND model=?",
                                (kind, worker or None, model_key(model))).fetchone()
        return dict(r)

    def set_state(self, eid: int, state: str, note: str | None = None) -> bool:
        if state not in STATES:
            return False
        with self.lock:
            return self.db.execute("UPDATE experiments SET state=?, updated=?, note=COALESCE(?, note) WHERE id=?",
                                   (state, time.time(), note, eid)).rowcount == 1

    def list(self, kind: str | None = None) -> list[dict]:
        with self.lock:
            rows = [dict(r) for r in (self.db.execute("SELECT * FROM experiments WHERE kind=? ORDER BY id", (kind,))
                                      if kind else self.db.execute("SELECT * FROM experiments ORDER BY kind, id"))]
        for r in rows:
            ok, bad = self.learner.quality(r["kind"], r["model"])
            r["tries"], r["mean"] = ok + bad, round((ok + 1) / (ok + bad + 2), 3)
        return rows

    # used by Learner.pick / score
    def policy(self, kind: str, w: dict) -> tuple[bool, float]:
        """(excluded, bonus) for this worker's current model on this kind."""
        mk = model_key(w.get("model"))
        with self.lock:
            rows = self.db.execute("SELECT worker, state FROM experiments WHERE kind=? AND model=? "
                                   "AND (worker IS NULL OR worker=?)", (kind, mk, w["id"])).fetchall()
        states = {r["state"] for r in rows}
        return "retired" in states, (BONUS if "promoted" in states else 0.0)

    def evaluate(self, kind: str, min_tries: float = MIN_TRIES, margin: float = MARGIN) -> dict:
        live = [e for e in self.list(kind) if e["state"] != "retired" and e["tries"] >= min_tries]
        if len(live) < 2:
            return {"kind": kind, "decided": False, "reason": f"need 2+ candidates with {min_tries}+ results"}
        best = max(live, key=lambda e: e["mean"])
        promoted, retired = [], []
        for e in live:
            if e["id"] == best["id"]:
                if e["state"] != "promoted":
                    self.set_state(e["id"], "promoted", f"best mean {e['mean']} over {e['tries']:.0f}")
                    promoted.append(e["model"])
            elif e["mean"] < best["mean"] - margin:
                self.set_state(e["id"], "retired", f"{e['mean']} vs best {best['mean']}")
                retired.append(e["model"])
            elif e["state"] == "promoted":
                self.set_state(e["id"], "trial", "a better model was promoted")
        return {"kind": kind, "decided": True, "best": best["model"], "promoted": promoted, "retired": retired}

    def next_swaps(self, workers: list[dict], min_tries: float = MIN_TRIES) -> list[dict]:
        """For each phone: a trial model (for that phone or any) still short of results, not loaded now."""
        out = []
        trials = sorted((e for e in self.list() if e["state"] == "trial" and e["tries"] < min_tries),
                        key=lambda e: (e["worker"] is None, e["id"]))   # trials meant for one phone first
        for w in workers:
            cur = model_key(w.get("model"))
            for e in trials:
                if e["model"] != cur and e["worker"] in (None, w["id"]) and fits_ram(e["model"], w):
                    out.append({"worker": w["id"], "load": e["model"], "for": e["kind"], "tries": e["tries"]})
                    break
        return out
