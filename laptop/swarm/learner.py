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
import math
import random
import re
import threading
import time
from pathlib import Path

# Task kinds. The upper-case ones are the N30's TaskPlacement.Job names (app.geeg.assist), so a
# hand-off from the phone keeps its kind; the lower-case ones are swarm subtask kinds (phase 21).
MIN_MODEL_B = {
    "QUICK_ANSWER": 0.8, "SMALL_SCRIPT": 2, "OFFLINE": 0.8,
    "CODE_OR_BUILD": 9, "BIG_THINKING": 4, "LONG_RESEARCH": 2, "MEDIA_SERVER": 0.8,
    "plan": 4, "extract": 0.8, "classify": 0.8, "check": 0.8, "summarize": 2, "draft": 4,
    "research": 2, "merge": 4, "chat": 0.8,
}
DEFAULT_KIND = "QUICK_ANSWER"
HOT_C = 90.0
GPU_HOT_C = 83.0
WARM_C = 80.0
TIME_WEIGHT = 0.5
TIME_SCALE = 60.0
EWMA = 0.3

LEARN_SCHEMA = """
CREATE TABLE IF NOT EXISTS learn_quality (kind TEXT, model TEXT, ok REAL DEFAULT 0, bad REAL DEFAULT 0,
  PRIMARY KEY(kind, model));
CREATE TABLE IF NOT EXISTS learn_speed (worker TEXT, model TEXT, pp_tps REAL, tg_tps REAL, n INTEGER DEFAULT 0,
  temp_c REAL, PRIMARY KEY(worker, model));
CREATE TABLE IF NOT EXISTS learn_quality_len (kind TEXT, model TEXT, bucket TEXT, ok REAL DEFAULT 0, bad REAL DEFAULT 0,
  PRIMARY KEY(kind, model, bucket));
CREATE TABLE IF NOT EXISTS learn_baseline (kind TEXT PRIMARY KEY, swarm REAL DEFAULT 0, l1 REAL DEFAULT 0, same REAL DEFAULT 0);
CREATE TABLE IF NOT EXISTS learn_meta (key TEXT PRIMARY KEY, value TEXT);
"""
DECAY_PER_DAY = 0.98     # old results fade, so a retuned phone or a swapped model gets a fresh chance
BUCKET_MIN_TRIES = 5     # a prompt-length bucket is trusted once it has this many results
POOL_CAP = 4             # a job's parts go to at most this many workers, the best for the kind
BASELINE_RATE = 0.1      # 1 job in 10 is also run on the laptop model alone, to compare
BASELINE_MIN = 20        # comparisons before a kind can be taken away from the swarm


def bucket(tokens: float | None) -> str | None:
    """Small models do fine on short prompts and fail on long ones, so quality is also kept per length."""
    if tokens is None:
        return None
    return "short" if tokens <= 500 else "medium" if tokens <= 2000 else "long"


def req_tokens(req: dict) -> float:
    return len(json.dumps(req.get("messages") or req.get("prompt", ""))) / 4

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
        # cfg's adjustments from the Teach page (laptop_app loads/saves them): min_model_b, time_weight, hot_c, warm_c
        self.knobs: dict = {}
        with self.lock:
            self.db.executescript(LEARN_SCHEMA)

    def knob(self, name: str, default: float) -> float:
        v = self.knobs.get(name)
        return float(v) if isinstance(v, (int, float)) else default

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
                if not r.get("tg64_tps"):
                    continue          # failed or cut-short bench row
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

    # ---------- learning ----------
    def decay(self, now: float | None = None) -> float:
        """Once a day (or after several): shrink every good and bad count. Returns the factor applied."""
        now = now or time.time()
        with self.lock:
            r = self.db.execute("SELECT value FROM learn_meta WHERE key='decayed_at'").fetchone()
            last = float(r[0]) if r else None
            days = int((now - last) // 86400) if last else 0
            if last is None or days >= 1:
                self.db.execute("INSERT OR REPLACE INTO learn_meta(key, value) VALUES('decayed_at', ?)",
                                (str(now if last is None else last + days * 86400),))
            if days < 1:
                return 1.0
            f = self.knob("decay_per_day", DECAY_PER_DAY) ** days
            for t in ("learn_quality", "learn_quality_len"):
                self.db.execute(f"UPDATE {t} SET ok=ok*?, bad=bad*?", (f, f))
        return f

    def record_quality(self, kind: str, model: str | None, ok: bool, weight: float = 1.0, tokens: float | None = None):
        col = "ok" if ok else "bad"
        self.decay()
        with self.lock:
            self.db.execute("INSERT INTO learn_quality(kind, model) VALUES(?,?) ON CONFLICT DO NOTHING",
                            (kind, model_key(model)))
            self.db.execute(f"UPDATE learn_quality SET {col}={col}+? WHERE kind=? AND model=?",
                            (weight, kind, model_key(model)))
            b = bucket(tokens)
            if b:
                self.db.execute("INSERT INTO learn_quality_len(kind, model, bucket) VALUES(?,?,?) ON CONFLICT DO NOTHING",
                                (kind, model_key(model), b))
                self.db.execute(f"UPDATE learn_quality_len SET {col}={col}+? WHERE kind=? AND model=? AND bucket=?",
                                (weight, kind, model_key(model), b))

    # ---------- small facts kept as JSON ----------
    def _meta(self, key: str, default=None):
        with self.lock:
            r = self.db.execute("SELECT value FROM learn_meta WHERE key=?", (key,)).fetchone()
        try:
            return json.loads(r[0]) if r else default
        except (ValueError, TypeError):
            return default

    def _set_meta(self, key: str, value):
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO learn_meta(key, value) VALUES(?, ?)", (key, json.dumps(value)))

    # ---------- how long an answer of each kind really is ----------
    def record_answer_len(self, kind: str, tokens: float):
        """A running average of the answer length per kind, so the time guess is not a fixed 300 tokens."""
        if tokens <= 0:
            return
        m = self._meta("anslen:" + kind) or {"avg": float(tokens), "n": 0}
        m["avg"] = round(m["avg"] + (tokens - m["avg"]) / min(m["n"] + 1, 20), 1)
        m["n"] += 1
        self._set_meta("anslen:" + kind, m)

    def answer_len(self, kind: str, default: float) -> float:
        m = self._meta("anslen:" + kind)
        return m["avg"] if m and m.get("n", 0) >= 5 else default

    # ---------- swarm against the laptop model alone ----------
    def record_baseline(self, kind: str, winner: str, swarm_s: float | None = None, l1_s: float | None = None):
        col = winner if winner in ("swarm", "l1") else "same"
        with self.lock:
            self.db.execute("INSERT INTO learn_baseline(kind) VALUES(?) ON CONFLICT DO NOTHING", (kind,))
            self.db.execute(f"UPDATE learn_baseline SET {col}={col}+1 WHERE kind=?", (kind,))
        if swarm_s and l1_s:      # the seconds of both, so a kind that is slower and no better stops going to the swarm
            m = self._meta("base_s:" + kind) or {"swarm": 0.0, "l1": 0.0, "n": 0}
            self._set_meta("base_s:" + kind, {"swarm": round(m["swarm"] + swarm_s, 1), "l1": round(m["l1"] + l1_s, 1), "n": m["n"] + 1})

    def baseline_seconds(self, kind: str) -> dict | None:
        """{"swarm": average s, "l1": average s, "n"} from the comparisons that were timed, or None."""
        m = self._meta("base_s:" + kind)
        return {"swarm": round(m["swarm"] / m["n"], 1), "l1": round(m["l1"] / m["n"], 1), "n": m["n"]} if m and m.get("n") else None

    def baseline(self) -> list[dict]:
        with self.lock:
            rows = [dict(zip(("kind", "swarm", "l1", "same"), r)) for r in
                    self.db.execute("SELECT kind, swarm, l1, same FROM learn_baseline ORDER BY kind")]
        for r in rows:
            r["l1_only"] = self.swarm_loses(r["kind"], r)
        return rows

    def swarm_loses(self, kind: str, row: dict | None = None) -> bool:
        """After enough comparisons, a kind the swarm keeps losing goes straight to the laptop model."""
        if row is None:
            with self.lock:
                r = self.db.execute("SELECT swarm, l1, same FROM learn_baseline WHERE kind=?", (kind,)).fetchone()
            row = {"swarm": r[0], "l1": r[1], "same": r[2]} if r else None
        if not row:
            return False
        total = row["swarm"] + row["l1"] + row["same"]
        if total < self.knob("baseline_min", BASELINE_MIN):
            return False
        if row["l1"] > row["swarm"]:
            return True
        t = self.baseline_seconds(kind)      # slower and not clearly better: the laptop model alone is the better deal
        return bool(t and t["n"] >= 3 and t["swarm"] > t["l1"] and row["swarm"] <= total / 2)

    def want_baseline(self) -> bool:
        return self.rng.random() < self.knob("baseline_rate", BASELINE_RATE)

    def pool(self, kind: str, workers: list[dict], req: dict | None = None) -> set:
        """The ids of the best few workers for this kind: a job's parts stay within them."""
        n = int(self.knob("pool_cap", POOL_CAP))
        req = req or {"prompt": "x" * 400, "max_tokens": 256}
        ok = [w for w in workers if self.fits(kind, w) and not self.policy(kind, w)[0]] or list(workers)
        return {w["id"] for w in sorted(ok, key=lambda w: -self.score(kind, w, req, sample=False))[:max(1, n)]}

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
    def quality(self, kind: str, model: str | None, tokens: float | None = None) -> tuple[float, float]:
        """With a prompt size, the counts for that length are used once there are enough of them."""
        b = bucket(tokens)
        with self.lock:
            if b:
                r = self.db.execute("SELECT ok, bad FROM learn_quality_len WHERE kind=? AND model=? AND bucket=?",
                                    (kind, model_key(model), b)).fetchone()
                if r and r[0] + r[1] >= BUCKET_MIN_TRIES:
                    return (r[0], r[1])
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
            r["ok"], r["bad"] = round(r["ok"], 2), round(r["bad"], 2)
            r["mean"] = round((r["ok"] + 1) / (r["ok"] + r["bad"] + 2), 3)
        return {"quality": q, "speed": s, "baseline": self.baseline()}

    # ---------- picking ----------
    def fits(self, kind: str, w: dict) -> bool:
        mins = {**MIN_MODEL_B, **(self.knobs.get("min_model_b") or {})}
        need = mins.get(kind, mins[DEFAULT_KIND])
        size = model_size_b(w.get("model"))
        return size >= need if size else need <= 0.8

    def expected_seconds(self, w: dict, req: dict) -> float:
        sp = self.speed(w["id"], w.get("model"))
        tg = sp["tg_tps"] or 2.0      # unknown: assume slow so measured workers are preferred
        pp = sp["pp_tps"] or 5 * tg
        prompt_tokens = req_tokens(req)
        secs = prompt_tokens / pp + int(req.get("max_tokens", 256)) / tg
        temp = sp["temp_c"] if sp["temp_c"] is not None else w.get("temp_c")
        if temp is not None and temp >= self.knob("warm_c", WARM_C):
            secs *= 1.5               # hot phones throttle
        return secs

    def record_battery(self, worker: str, level: int | None):
        self.__dict__.setdefault("_battery", {})[worker] = level

    def battery(self, worker: str) -> int | None:
        return self.__dict__.get("_battery", {}).get(worker)

    def low_battery(self, w: dict) -> bool:
        """A phone under the low-battery line (default 20%) is left to charge: no work goes to it."""
        lvl = self.battery(w["id"])
        return lvl is not None and lvl < self.knob("low_battery", 20)

    def too_hot(self, w: dict) -> bool:
        if self.low_battery(w):      # treated like a hot phone everywhere work is handed out
            return True
        t = self.speed(w["id"], w.get("model"))["temp_c"]
        t = t if t is not None else w.get("temp_c")
        if w["id"] == "L1":      # the laptop's graphics card: this laptop cuts out under long full load, so it rests earlier
            return t is not None and t >= self.knob("gpu_hot_c", GPU_HOT_C)
        return t is not None and t >= self.knob("hot_c", HOT_C)

    def reserve(self, wid: str, seconds: float = 90):
        """A live chat is using this worker: background work (job parts, tests) waits or goes elsewhere."""
        self.__dict__.setdefault("_reserved", {})[wid] = time.time() + seconds

    def release(self, wid: str, linger: float = 20):
        """The chat turn ended; keep the worker free a little longer, because a follow-up usually comes."""
        self.__dict__.setdefault("_reserved", {})[wid] = time.time() + linger

    def reserved(self, now: float | None = None) -> set:
        now = now or time.time()
        return {w for w, until in self.__dict__.get("_reserved", {}).items() if until > now}

    @property
    def held(self) -> set:
        """Workers cfg put on hold from the Devices page: no automatic work goes to them."""
        return set(self.knobs.get("held") or [])

    def size_prior(self, model: str | None) -> float:
        b = model_size_b(model)
        return min(4.0, max(0.0, math.log2(b)) * float(self.knob("size_prior", 1.5))) if b and b > 0 else 0.0

    def score(self, kind: str, w: dict, req: dict, sample: bool = True) -> float:
        ok, bad = self.quality(kind, w.get("model"), req_tokens(req))
        # before there is feedback, a bigger model is assumed better (a 9B starts ahead of a 2B);
        # it counts as a few early good results, so real thumbs up/down soon outweigh it
        ok += self.size_prior(w.get("model"))
        q = self.rng.betavariate(ok + 1, bad + 1) if sample else (ok + 1) / (ok + bad + 2)
        secs = self.expected_seconds(w, req)
        tw = self.knob("time_weight", TIME_WEIGHT)
        return q - tw * secs / (secs + TIME_SCALE) + self.policy(kind, w)[1]

    def pick(self, task: dict, free: list[dict]) -> dict | None:
        req = task["request"]
        kind = req.get("kind") or DEFAULT_KIND
        free = [w for w in free if not self.policy(kind, w)[0]]   # retired for this kind
        cands = [w for w in free if self.fits(kind, w) and not self.too_hot(w)]
        if not cands:
            # nothing big enough: the largest model that is not too hot (a weaker answer beats none),
            # unless the caller asked for strict capability.
            if req.get("strict"):
                return None
            cands = sorted((w for w in free if not self.too_hot(w)), key=lambda w: model_size_b(w.get("model")))[-1:]
        if not cands:
            return None
        return max(cands, key=lambda w: self.score(kind, w, req))

    def explain(self, kind: str, workers: list[dict], req: dict | None = None) -> list[dict]:
        """For the Desktop page: why each worker would or would not get a task of this kind."""
        req = req or {"prompt": "x" * 400, "max_tokens": 256}
        out = []
        for w in workers:
            ok, bad = self.quality(kind, w.get("model"))
            out.append({"worker": w["id"], "model": model_key(w.get("model")), "fits": self.fits(kind, w),
                        "hot": self.too_hot(w), "retired": self.policy(kind, w)[0], "quality": round((ok + 1) / (ok + bad + 2), 3),
                        "tries": ok + bad, "est_s": round(self.expected_seconds(w, req), 1),
                        "score": round(self.score(kind, w, req, sample=False), 3)})
        return sorted(out, key=lambda r: (not r["fits"], r["hot"], -r["score"]))
