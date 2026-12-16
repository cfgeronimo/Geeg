"""Learning router for the Geeg laptop app (roadmap phase 18, "routing by RAM and measured speed",
and the learning half of phase 21). Standard library only.

The laptop treats every phone (and its own llama-server) as a worker that runs one model. For each
task it learns two things and picks the worker with the best sampled score:

  quality  per (task kind, model): a Beta(ok + 1, bad + 1) posterior. "ok" = completed and not
           rejected by a checker or by cfg; "bad" = failed, rejected, or thumbs-down from the N30.
           Thompson sampling: each pick draws from the posterior, so new or rarely used models still
           get tried now and then (exploration) without a separate test mode. Same idea as the
           bandit-feedback LLM routers (arXiv 2510.07429, 2510.00841), kept tiny.
  speed    per (worker, model): moving averages of prompt and generation tokens/s, seeded from the
           first bench (results/bench-raw.jsonl), updated from llama-server's `timings` after every task.

Hard limits come first (capability), learning only orders what is left:
  - a kind's minimum model size (no 0.8B for big thinking or code),
  - heat: a worker whose last reading is at or above HOT_C is skipped, WARM_C and up is slowed,
  - the request's own `worker` pin, if any.

score = sampled_quality - TIME_WEIGHT * expected_seconds / (expected_seconds + TIME_SCALE)
"""
from __future__ import annotations

import json
import random
import re
import threading
from pathlib import Path

# Task kinds. The upper-case ones are the N30's TaskPlacement.Job names (app.geeg.assist), so a
# hand-off from the phone keeps its kind; the lower-case ones are swarm subtask kinds (phase 21).
MIN_MODEL_B = {
    "QUICK_ANSWER": 0.8, "SMALL_SCRIPT": 2, "OFFLINE": 0.8,
    "CODE_OR_BUILD": 9, "BIG_THINKING": 4, "LONG_RESEARCH": 2, "MEDIA_SERVER": 0.8,
    "plan": 4, "extract": 0.8, "classify": 0.8, "check": 0.8, "summarize": 2, "draft": 2,
    "research": 2, "merge": 4, "chat": 0.8,
}
DEFAULT_KIND = "QUICK_ANSWER"
HOT_C = 90.0
WARM_C = 80.0
TIME_WEIGHT = 0.5
TIME_SCALE = 60.0
EWMA = 0.3

LEARN_SCHEMA = """
CREATE TABLE IF NOT EXISTS learn_quality (kind TEXT, model TEXT, ok REAL DEFAULT 0, bad REAL DEFAULT 0,
  PRIMARY KEY(kind, model));
CREATE TABLE IF NOT EXISTS learn_speed (worker TEXT, model TEXT, pp_tps REAL, tg_tps REAL, n INTEGER DEFAULT 0,
  temp_c REAL, PRIMARY KEY(worker, model));
CREATE TABLE IF NOT EXISTS learn_settings (key TEXT PRIMARY KEY, value TEXT);
"""
# cfg's knobs (Geeg Desktop -> Learning), stored in learn_settings and read on every pick:
#   time_weight  0 = only quality matters, 1+ = speed matters as much as quality
#   explore      1 = Thompson sampling (new models still get tried), 0 = always the current best
#   min_b        per kind: smallest model size allowed (overrides MIN_MODEL_B)
#   pins         per kind: always this worker when it is free

_SIZE = re.compile(r"(\d+(?:\.\d+)?)\s*B\b", re.I)


def model_size_b(model: str | None) -> float:
    """'Huihui-Qwen3.5-2B-abliterated.Q8_0.gguf' -> 2.0; unknown -> 0 (treated as smallest)."""
    if not model:
        return 0.0
    m = _SIZE.search(model.replace("_", " ").replace("-", " "))
    return float(m.group(1)) if m else 0.0


def model_key(model: str | None) -> str:
    """Strip folders and .gguf so the same file on two phones shares what it learned."""
    if not model:
        return "?"
    return Path(model.replace("\\", "/")).name.removesuffix(".gguf")


class Learner:
    def __init__(self, db, lock: threading.RLock | None = None, rng: random.Random | None = None):
        self.db, self.lock, self.rng = db, lock or threading.RLock(), rng or random.Random()
        # experiments.Experiments sets this: (kind, worker) -> (excluded, score bonus)
        self.policy = lambda kind, w: (False, 0.0)
        with self.lock:
            self.db.executescript(LEARN_SCHEMA)

    # ---------- seeding ----------
    def seed_bench(self, path: str | Path) -> int:
        """Load the best bench row per (worker, model) as a starting speed. Learned rows win."""
        best: dict[tuple, dict] = {}
        try:
            lines = Path(path).read_text().splitlines()
        except OSError:
            return 0
        for line in lines:
            try:
                r = json.loads(line)
                k = (r["id"], model_key(r["model"]))
                if k not in best or r["tg64_tps"] > best[k]["tg64_tps"]:
                    best[k] = r
            except (ValueError, KeyError, TypeError):
                continue
        with self.lock:
            for (wid, mk), r in best.items():
                self.db.execute("INSERT OR IGNORE INTO learn_speed(worker, model, pp_tps, tg_tps, n, temp_c) "
                                "VALUES(?,?,?,?,0,NULL)", (wid, mk, r.get("pp128_tps"), r["tg64_tps"]))
        return len(best)

    # ---------- cfg's knobs ----------
    def settings(self) -> dict:
        with self.lock:
            rows = dict(self.db.execute("SELECT key, value FROM learn_settings").fetchall())
        out = {"time_weight": TIME_WEIGHT, "explore": 1.0, "min_b": {}, "pins": {}}
        for k, v in rows.items():
            try:
                out[k] = json.loads(v)
            except ValueError:
                pass
        out["min_b_default"] = MIN_MODEL_B
        return out

    def set_settings(self, upd: dict) -> dict:
        clean = {}
        if "time_weight" in upd:
            clean["time_weight"] = min(2.0, max(0.0, float(upd["time_weight"])))
        if "explore" in upd:
            clean["explore"] = min(1.0, max(0.0, float(upd["explore"])))
        if isinstance(upd.get("min_b"), dict):
            clean["min_b"] = {str(k): float(v) for k, v in upd["min_b"].items() if v not in (None, "")}
        if isinstance(upd.get("pins"), dict):
            clean["pins"] = {str(k): str(v) for k, v in upd["pins"].items() if v}
        with self.lock:
            for k, v in clean.items():
                self.db.execute("INSERT OR REPLACE INTO learn_settings VALUES(?,?)", (k, json.dumps(v)))
        return self.settings()

    def set_quality(self, kind: str, model: str | None, ok: float | None = None, bad: float | None = None):
        """cfg corrects what was learned: set the counts, or reset them (both 0)."""
        with self.lock:
            self.db.execute("INSERT INTO learn_quality(kind, model) VALUES(?,?) ON CONFLICT DO NOTHING",
                            (kind, model_key(model)))
            self.db.execute("UPDATE learn_quality SET ok=?, bad=? WHERE kind=? AND model=?",
                            (max(0.0, float(ok or 0)), max(0.0, float(bad or 0)), kind, model_key(model)))

    # ---------- learning ----------
    def record_quality(self, kind: str, model: str | None, ok: bool, weight: float = 1.0):
        col = "ok" if ok else "bad"
        with self.lock:
            self.db.execute("INSERT INTO learn_quality(kind, model) VALUES(?,?) ON CONFLICT DO NOTHING",
                            (kind, model_key(model)))
            self.db.execute(f"UPDATE learn_quality SET {col}={col}+? WHERE kind=? AND model=?",
                            (weight, kind, model_key(model)))

    def record_speed(self, worker: str, model: str | None, timings: dict | None, temp_c: float | None = None):
        t = timings or {}
        pp, tg = t.get("prompt_per_second"), t.get("predicted_per_second")
        mk = model_key(model)
        with self.lock:
            r = self.db.execute("SELECT pp_tps, tg_tps, n FROM learn_speed WHERE worker=? AND model=?",
                                (worker, mk)).fetchone()
            if r is None:
                self.db.execute("INSERT INTO learn_speed VALUES(?,?,?,?,?,?)",
                                (worker, mk, pp, tg, 1 if tg else 0, temp_c))
                return
            npp = pp if r[0] is None else (r[0] if pp is None else (1 - EWMA) * r[0] + EWMA * pp)
            ntg = tg if r[1] is None else (r[1] if tg is None else (1 - EWMA) * r[1] + EWMA * tg)
            self.db.execute("UPDATE learn_speed SET pp_tps=?, tg_tps=?, n=n+?, temp_c=COALESCE(?, temp_c) "
                            "WHERE worker=? AND model=?", (npp, ntg, 1 if tg else 0, temp_c, worker, mk))

    def record_temp(self, worker: str, model: str | None, temp_c: float):
        self.record_speed(worker, model, None, temp_c)

    # ---------- reading ----------
    def quality(self, kind: str, model: str | None) -> tuple[float, float]:
        with self.lock:
            r = self.db.execute("SELECT ok, bad FROM learn_quality WHERE kind=? AND model=?",
                                (kind, model_key(model))).fetchone()
        return (r[0], r[1]) if r else (0.0, 0.0)

    def speed(self, worker: str, model: str | None) -> dict:
        with self.lock:
            r = self.db.execute("SELECT pp_tps, tg_tps, n, temp_c FROM learn_speed WHERE worker=? AND model=?",
                                (worker, model_key(model))).fetchone()
        return {"pp_tps": r[0], "tg_tps": r[1], "n": r[2], "temp_c": r[3]} if r else \
            {"pp_tps": None, "tg_tps": None, "n": 0, "temp_c": None}

    def table(self) -> dict:
        with self.lock:
            q = [dict(zip(("kind", "model", "ok", "bad"), r)) for r in
                 self.db.execute("SELECT kind, model, ok, bad FROM learn_quality ORDER BY kind, model")]
            s = [dict(zip(("worker", "model", "pp_tps", "tg_tps", "n", "temp_c"), r)) for r in
                 self.db.execute("SELECT * FROM learn_speed ORDER BY worker, model")]
        for r in q:
            r["mean"] = round((r["ok"] + 1) / (r["ok"] + r["bad"] + 2), 3)
        return {"quality": q, "speed": s}

    # ---------- picking ----------
    def fits(self, kind: str, w: dict, st: dict | None = None) -> bool:
        st = st if st is not None else self.settings()
        need = st["min_b"].get(kind, MIN_MODEL_B.get(kind, MIN_MODEL_B[DEFAULT_KIND]))
        size = model_size_b(w.get("model"))
        return size >= need if size else need <= 0.8

    def expected_seconds(self, w: dict, req: dict) -> float:
        sp = self.speed(w["id"], w.get("model"))
        tg = sp["tg_tps"] or 2.0      # unknown: assume slow so measured workers are preferred
        pp = sp["pp_tps"] or 5 * tg
        prompt_tokens = len(json.dumps(req.get("messages") or req.get("prompt", ""))) / 4
        secs = prompt_tokens / pp + int(req.get("max_tokens", 256)) / tg
        temp = sp["temp_c"] if sp["temp_c"] is not None else w.get("temp_c")
        if temp is not None and temp >= WARM_C:
            secs *= 1.5               # hot phones throttle
        return secs

    def too_hot(self, w: dict) -> bool:
        t = self.speed(w["id"], w.get("model"))["temp_c"]
        t = t if t is not None else w.get("temp_c")
        return t is not None and t >= HOT_C

    def score(self, kind: str, w: dict, req: dict, sample: bool = True, st: dict | None = None) -> float:
        st = st if st is not None else self.settings()
        ok, bad = self.quality(kind, w.get("model"))
        q = mean = (ok + 1) / (ok + bad + 2)
        if sample and st["explore"] > 0:
            q = mean + st["explore"] * (self.rng.betavariate(ok + 1, bad + 1) - mean)
        secs = self.expected_seconds(w, req)
        return q - st["time_weight"] * secs / (secs + TIME_SCALE) + self.policy(kind, w)[1]

    def pick(self, task: dict, free: list[dict]) -> dict | None:
        req = task["request"]
        kind = req.get("kind") or DEFAULT_KIND
        st = self.settings()
        free = [w for w in free if not self.policy(kind, w)[0]]   # retired for this kind
        pin = st["pins"].get(kind)
        if pin and not req.get("avoid"):
            pinned = [w for w in free if w["id"] == pin and not self.too_hot(w)]
            if pinned:
                return pinned[0]
        cands = [w for w in free if self.fits(kind, w, st) and not self.too_hot(w)]
        if not cands:
            # nothing big enough: the largest model that is not too hot (a weaker answer beats none),
            # unless the caller asked for strict capability.
            if req.get("strict"):
                return None
            cands = sorted((w for w in free if not self.too_hot(w)), key=lambda w: model_size_b(w.get("model")))[-1:]
        if not cands:
            return None
        return max(cands, key=lambda w: self.score(kind, w, req, st=st))

    def explain(self, kind: str, workers: list[dict], req: dict | None = None) -> list[dict]:
        """For the Desktop page: why each worker would or would not get a task of this kind."""
        req = req or {"prompt": "x" * 400, "max_tokens": 256}
        st = self.settings()
        out = []
        for w in workers:
            ok, bad = self.quality(kind, w.get("model"))
            out.append({"worker": w["id"], "model": model_key(w.get("model")), "fits": self.fits(kind, w, st),
                        "pinned": st["pins"].get(kind) == w["id"],
                        "hot": self.too_hot(w), "retired": self.policy(kind, w)[0], "quality": round((ok + 1) / (ok + bad + 2), 3),
                        "tries": ok + bad, "est_s": round(self.expected_seconds(w, req), 1),
                        "score": round(self.score(kind, w, req, sample=False, st=st), 3)})
        return sorted(out, key=lambda r: (not r["fits"], r["hot"], -r["score"]))
