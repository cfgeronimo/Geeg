"""Scorecard v2 (docs/SWARM_WORKER_DESIGN.md 3.9, D18, D19; design step 15). Behind the `scorecard_ts` switch: off,
agent_hub keeps today's per-phone scorecard and its best-rate-then-fastest rule with 1-in-10 exploring.

- **Pooled cells**: model + quant + SoC class (OnePlus SD835: P1 to P4; Moto: P5, P6; Pixel: P7, P8) + kind, and
  the template arm inside it. Per-phone counts are kept in the view for display, never for picks.
- **Thompson sampling** on Beta(pass+1, fail+1) per (cell, arm). The draw picks; arms whose draw is within 0.05 of
  the best draw are broken by mean utility.
- **Best** (the top pick of a cell) needs at least MIN_N (8) runs: an arm under 8 runs is never "best", and a cell
  with no such arm has no best ("too few"). Best is the arm that wins most of DRAWS seeded Thompson draws among the
  arms with 8 runs or more, so two replays with different seeds agree unless two arms are truly close.
- **At most 2 arms tried at once per kind**: the incumbent (highest posterior mean with 8+ runs, pooled over the
  kind's cells; else the first option) and one challenger, the first queued arm with under CHALLENGE_N runs; the
  rest wait in the queue. Once every arm has had its turn, the runner-up stays as challenger.
- **Utility per run**: 0.5 x pass + 0.25 x (1 - seconds/180) + 0.25 x (1 - tokens_out/budget), budget =
  sampling.max_tokens x k_used (from the hub's own job record; the result's draft count for k); x 0.5 on timeout.
  `preempted` and `memguard` runs are left out.
- **Splits** (D18): a pick never sees a held-out row: the hub's record decides (stored split, the case id against
  the ids files now, lane `heldout` on the task or the log); a result body's own split is never read; a log with no
  task record is left out. Select rows may steer picks (D18: select is for template picks, scored by laptop code);
  the view (`view()`, GET /agent/scorecard when on) is train-only (guard 5: it may reach the teacher, Fable, GEPA).
- **Archive and rollback**: every distinct template set (active hints, picks, active arms, pins) is a row in
  `template_versions`, with the lesson states of that moment in `lesson_sets` (lessons_v2, when it exists).
  `rollback(v)` puts the hints' active flags, the lesson states and texts (lessons added since v retire) and the
  picks of version v back, pins those picks
  (`scorecard_pins`; `unpin()` frees them), and archives the result as a new version.

    py scorecard2.py picks    [--db swarm.db] [--seed N]       top pick per cell (train + select rows)
    py scorecard2.py view     [--db swarm.db]                  pooled train-only view
    py scorecard2.py versions [--db swarm.db]
    py scorecard2.py archive  [--db swarm.db] [--note TEXT]
    py scorecard2.py rollback VERSION [--db swarm.db]
    py scorecard2.py unpin    [--db swarm.db]
    py scorecard2.py replay   FILE.jsonl [--seed N] [--days 30]  picks from an agent_logs export (temp DB)
    py scorecard2.py export   OUT.jsonl [--db swarm.db] [--days 30]  the export replay reads, from the database
    (picks also takes --days N: the last N days of the database's own logs)

Standard library only. Nothing here calls a model or the network.
"""
from __future__ import annotations

import json
import os
import random
import re
import sqlite3
import sys
import time
from collections import Counter
from pathlib import Path

MIN_N = 8                 # runs before an arm may be "best"
TIE = 0.05                # draws within this of the best draw are broken by mean utility
MAX_ARMS = 2              # arms tried at once per kind
CHALLENGE_N = 2 * MIN_N   # a challenger's turn: this many pooled runs for the kind
DRAWS = 4000              # Monte Carlo draws for "best"
WALL_S = 180.0
DEFAULT_MAX_TOKENS = 512
SOC = {"P1": "sd835", "P2": "sd835", "P3": "sd835", "P4": "sd835", "P5": "moto", "P6": "moto",
       "P7": "pixel", "P8": "pixel"}
LEFT_OUT = ("preempted", "memguard")
_QUANT = re.compile(r"(?:^|[-_.\s])((?:i?q\d(?:_[a-z0-9]+)*)|bf16|f16|f32)(?=$|[-_.\s])", re.I)

SCHEMA = """
CREATE TABLE IF NOT EXISTS template_versions (id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL, note TEXT, body TEXT);
CREATE TABLE IF NOT EXISTS lesson_sets (id INTEGER PRIMARY KEY AUTOINCREMENT, version INTEGER, at REAL, body TEXT);
CREATE TABLE IF NOT EXISTS scorecard_pins (cell TEXT PRIMARY KEY, arm TEXT, version INTEGER);
"""


# ---- cells ----
def soc_class(worker) -> str:
    w = str(worker or "")
    return SOC.get(w, "other:" + w)


def quant_of(model) -> tuple[str, str]:
    """('qwen2.5-coder-3b-instruct-abliterated', 'q4_k_m') from 'Qwen2.5-Coder-3B-Instruct-abliterated-Q4_K_M'."""
    m = str(model or "").strip()
    q = list(_QUANT.finditer(m))
    if not q:
        return m.lower(), "?"
    last = q[-1]
    base = (m[:last.start()] + m[last.end():]).strip("-_. ")
    return base.lower(), last.group(1).lower()


def cell_of(worker, model, kind) -> str:
    base, quant = quant_of(model)
    return "|".join((base or "?", quant, soc_class(worker), str(kind or "?")))


def kind_of_cell(cell: str) -> str:
    return cell.rsplit("|", 1)[-1]


# ---- rows ----
def _json(v) -> dict:
    if isinstance(v, dict):
        return v
    try:
        d = json.loads(v or "{}")
    except (TypeError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def _num(v, default=None):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def utility(passed: bool, seconds, tokens_out, max_tokens, k_used, timeout: bool = False) -> float:
    s = min(1.0, max(0.0, (_num(seconds, WALL_S) or 0.0) / WALL_S))
    budget = max(1.0, (_num(max_tokens, DEFAULT_MAX_TOKENS) or DEFAULT_MAX_TOKENS) * max(1, int(k_used or 1)))
    t = min(1.0, max(0.0, (_num(tokens_out, budget) or 0.0) / budget))
    u = 0.5 * (1.0 if passed else 0.0) + 0.25 * (1 - s) + 0.25 * (1 - t)
    return u * 0.5 if timeout else u


def default_split(guard=None):
    """The hub's rule without a hub: stored split and the ids files now (heldout first); the body never counts."""
    if guard is None:
        from split import heldout
        guard = heldout.Guard(Path(__file__).resolve().parents[2] / "evalloop" / "bank")

    def split_of(task: dict) -> str:
        now = guard.split(_json(task.get("extra")))
        stored = task.get("split") or "train"
        for s in ("heldout", "select"):
            if s in (now, stored):
                return s
        return "train"
    return split_of


ROW_SQL = ("SELECT l.id AS log_id, l.task, l.worker, l.type, l.model, l.template, l.gen_tokens, l.seconds, "
           "l.verified, l.raw, l.lane AS log_lane, l.at, t.id AS task_id, t.split, t.extra, t.lane AS task_lane, "
           "t.state, t.prompt FROM agent_logs l LEFT JOIN agent_tasks t ON t.id = l.task")


def read_rows(db: sqlite3.Connection, split_of, since: float | None = None, select: bool = True) -> list[dict]:
    """Runs usable for picks (select=True: train and select) or for the view (select=False: train only).
    Held-out never: lane heldout on the task or the log, or the hub's split (ids files win). No task record, no row.
    Preempted and memguard runs are left out."""
    cur = db.cursor()
    cur.row_factory = sqlite3.Row
    q, a = ROW_SQL, ()
    if since is not None:
        q, a = q + " WHERE l.at >= ?", (since,)
    out = []
    for r in cur.execute(q + " ORDER BY l.id", a):
        d = dict(r)
        if d["task_id"] is None:
            continue
        if "heldout" in (_norm(d["log_lane"]), _norm(d["task_lane"])):
            continue
        sp = split_of({"split": d["split"], "extra": d["extra"], "lane": d["task_lane"]})
        if sp == "heldout" or (sp == "select" and not select):
            continue
        body, ex = _json(d["raw"]), _json(d["extra"])
        status = str(body.get("status") or "").lower()
        if status in LEFT_OUT or d["state"] in LEFT_OUT or body.get("preempted") or body.get("memguard"):
            continue
        samp = ex.get("sampling") if isinstance(ex.get("sampling"), dict) else {}
        pipe = ex.get("pipeline") if isinstance(ex.get("pipeline"), dict) else {}
        drafts = body.get("drafts") if isinstance(body.get("drafts"), list) else []
        k_used = len(drafts) or int(_num(pipe.get("k"), 1) or 1)
        max_tok = samp.get("max_tokens") or ex.get("max_tokens") or DEFAULT_MAX_TOKENS
        tokens = body.get("tokens_out", d["gen_tokens"])
        seconds = body.get("seconds", d["seconds"])
        passed = bool(d["verified"])
        arm = ex.get("arm") if isinstance(ex.get("arm"), str) and ex.get("arm") else (d["template"] or "?")
        out.append({"cell": cell_of(d["worker"], d["model"], d["type"]), "arm": arm, "worker": d["worker"],
                    "kind": d["type"], "pass": passed, "split": sp, "seconds": _num(seconds),
                    "utility": utility(passed, seconds, tokens, max_tok, k_used,
                                       timeout=status == "timeout" or bool(body.get("timeout"))),
                    "task": d["task_id"], "at": d["at"]})
    return out


def _norm(v) -> str:
    return str(v or "").replace("-", "").replace("_", "").strip().lower()


def stats(rows) -> dict:
    """{cell: {arm: {n, pass, fail, util, rate, phones}}}"""
    out: dict = {}
    for r in rows:
        s = out.setdefault(r["cell"], {}).setdefault(r["arm"], {"n": 0, "pass": 0, "util_sum": 0.0,
                                                                "sec_sum": 0.0, "phones": Counter()})
        s["n"] += 1
        s["pass"] += int(r["pass"])
        s["util_sum"] += r["utility"]
        s["sec_sum"] += r["seconds"] or 0.0
        s["phones"][r["worker"]] += 1
    for arms in out.values():
        for s in arms.values():
            s["fail"] = s["n"] - s["pass"]
            s["util"] = s["util_sum"] / s["n"]
            s["rate"] = s["pass"] / s["n"]
            s["seconds"] = s["sec_sum"] / s["n"]
    return out


def pooled_by_kind(st: dict) -> dict:
    """{kind: {arm: {n, pass, util_sum}}} pooled over every cell of the kind (for the active-arm queue)."""
    out: dict = {}
    for cell, arms in st.items():
        for arm, s in arms.items():
            p = out.setdefault(kind_of_cell(cell), {}).setdefault(arm, {"n": 0, "pass": 0, "util_sum": 0.0})
            p["n"] += s["n"]
            p["pass"] += s["pass"]
            p["util_sum"] += s["util_sum"]
    return out


# ---- picks ----
def _pmean(s) -> float:
    return (s["pass"] + 1) / (s["n"] + 2)


def active_arms(kind: str, options: list, pooled: dict) -> list:
    """At most MAX_ARMS arms for a kind: the incumbent and one challenger; the rest wait in the queue (options order)."""
    opts = list(dict.fromkeys(options))
    if len(opts) <= MAX_ARMS:
        return opts
    k = pooled.get(kind, {})
    ripe = [a for a in opts if k.get(a, {}).get("n", 0) >= MIN_N]
    inc = max(ripe, key=lambda a: (_pmean(k[a]), k[a]["util_sum"] / k[a]["n"], -opts.index(a))) if ripe else opts[0]
    queue = [a for a in opts if a != inc]
    waiting = [a for a in queue if k.get(a, {}).get("n", 0) < CHALLENGE_N]
    if waiting:
        return [inc, waiting[0]]
    ch = max(queue, key=lambda a: (_pmean(k[a]), -opts.index(a)))
    return [inc, ch]


def draw(arms: dict, rng: random.Random, names=None):
    """One Thompson draw over {arm: stats} (missing stats = Beta(1,1)); within TIE of the best, best mean utility."""
    names = list(names if names is not None else arms)
    if not names:
        return None
    zero = {"pass": 0, "fail": 0, "util": 0.0, "n": 0}
    d = {a: rng.betavariate(arms.get(a, zero)["pass"] + 1, arms.get(a, zero)["fail"] + 1) for a in names}
    top = max(d.values())
    near = [a for a in names if d[a] >= top - TIE]
    return max(near, key=lambda a: (arms.get(a, zero)["util"], d[a]))


def best(arms: dict, seed=0, draws: int = DRAWS):
    """(arm, share) for the arm winning most seeded draws among arms with MIN_N+ runs; (None, 0.0) if none."""
    ripe = sorted(a for a, s in arms.items() if s["n"] >= MIN_N)
    if not ripe:
        return None, 0.0
    if len(ripe) == 1:
        return ripe[0], 1.0
    rng = random.Random(seed)
    wins = Counter(draw(arms, rng, ripe) for _ in range(draws))
    arm, n = max(wins.items(), key=lambda kv: (kv[1], kv[0]))
    return arm, n / draws


def picks(st: dict, seed=0, draws: int = DRAWS) -> dict:
    """{cell: {"best": arm|None, "share": p, "runs": {arm: n}}}"""
    out = {}
    for cell in sorted(st):
        arm, share = best(st[cell], seed=seed, draws=draws)
        out[cell] = {"best": arm, "share": round(share, 3), "runs": {a: s["n"] for a, s in sorted(st[cell].items())}}
    return out


# ---- the store ----
class Scorecard:
    """Scorecard v2 over the coordinator's database (agent_logs, agent_tasks, template_hints, lessons_v2)."""

    def __init__(self, db: sqlite3.Connection, lock=None, split_of=None, options=None, rng=None):
        import threading
        self.db, self.lock = db, lock or threading.RLock()
        self.split_of = split_of or default_split()
        self.options = options or (lambda kind: [])      # kind -> template options in queue order
        self.rng = rng or random.Random()
        with self.lock:
            self.db.executescript(SCHEMA)

    def rows(self, select: bool = True, since=None) -> list[dict]:
        with self.lock:
            return read_rows(self.db, self.split_of, since=since, select=select)

    def stats(self, select: bool = True) -> dict:
        return stats(self.rows(select=select))

    def picks(self, seed=0) -> dict:
        return picks(self.stats(), seed=seed)

    def pins(self) -> dict:
        with self.lock:
            return dict(self.db.execute("SELECT cell, arm FROM scorecard_pins").fetchall())

    def choose(self, worker: str, kind: str, model, options: list) -> str:
        """The template arm for one job: a pin (after a rollback) if still an option, else one Thompson draw over
        the kind's (at most 2) active arms in this phone's pooled cell."""
        opts = list(dict.fromkeys(options))
        if len(opts) == 1:
            return opts[0]
        cell = cell_of(worker, model, kind)
        pin = self.pins().get(cell)
        if pin in opts:
            return pin
        st = self.stats()
        act = active_arms(kind, opts, pooled_by_kind(st))
        return draw(st.get(cell, {}), self.rng, act) or opts[0]

    def view(self) -> list[dict]:
        """Train-only pooled rows for display (guard 5), with the per-phone counts; best marks need 8+ runs."""
        st = stats(self.rows(select=False))
        pk = picks(st)
        out = []
        for cell in sorted(st):
            base, quant, soc, kind = cell.split("|")
            for arm, s in sorted(st[cell].items()):
                out.append({"cell": cell, "model": base, "quant": quant, "soc": soc, "type": kind, "template": arm,
                            "runs": s["n"], "verified_rate": round(s["rate"], 3), "utility": round(s["util"], 3),
                            "seconds": round(s["seconds"], 1), "best": pk[cell]["best"] == arm,
                            "too_few": s["n"] < MIN_N, "phones": dict(sorted(s["phones"].items()))})
        return out

    # ---- archive and rollback ----
    def _has(self, table: str) -> bool:
        return bool(self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone())

    def template_set(self, seed=0) -> dict:
        with self.lock:
            hints = [dict(zip(("id", "ttype", "text", "model", "active"), r)) for r in self.db.execute(
                "SELECT id, ttype, text, model, active FROM template_hints ORDER BY id")] if self._has("template_hints") else []
        st = self.stats()
        pooled = pooled_by_kind(st)
        kinds = sorted({kind_of_cell(c) for c in st} | {h["ttype"] for h in hints})
        active = {}
        for k in kinds:
            opts = list(self.options(k)) or sorted(pooled.get(k, {}))
            if opts:
                active[k] = active_arms(k, opts, pooled)
        return {"hints": hints, "picks": {c: p["best"] for c, p in picks(st, seed=seed).items() if p["best"]},
                "active": active, "pins": self.pins()}

    def lesson_set(self) -> list[dict]:
        with self.lock:
            if not self._has("lessons_v2"):
                return []
            out = []
            for i, st, doc in self.db.execute("SELECT id, state, doc FROM lessons_v2 ORDER BY id"):
                out.append({"id": i, "state": st, "text": _json(doc).get("text")})
            return out

    def versions(self, limit: int = 50) -> list[dict]:
        with self.lock:
            return [{"version": i, "at": at, "note": n} for i, at, n in self.db.execute(
                "SELECT id, at, note FROM template_versions ORDER BY id DESC LIMIT ?", (limit,))]

    def version(self, vid: int) -> dict | None:
        with self.lock:
            r = self.db.execute("SELECT body FROM template_versions WHERE id=?", (int(vid),)).fetchone()
            ls = self.db.execute("SELECT body FROM lesson_sets WHERE version=? ORDER BY id DESC LIMIT 1",
                                 (int(vid),)).fetchone()
        if not r:
            return None
        return {"templates": json.loads(r[0]), "lessons": json.loads(ls[0]) if ls else None}

    def archive(self, note: str = "", seed=0, now: float | None = None) -> int:
        """Archive the template set and lesson states; an unchanged set returns the latest version's id."""
        body, lessons = self.template_set(seed=seed), self.lesson_set()
        bj, lj = json.dumps(body, sort_keys=True), json.dumps(lessons, sort_keys=True)
        with self.lock:
            last = self.db.execute("SELECT id, body FROM template_versions ORDER BY id DESC LIMIT 1").fetchone()
            if last and last[1] == bj:
                ls = self.db.execute("SELECT body FROM lesson_sets WHERE version=? ORDER BY id DESC LIMIT 1",
                                     (last[0],)).fetchone()
                if ls and ls[0] == lj:
                    return last[0]
            t = time.time() if now is None else now
            vid = self.db.execute("INSERT INTO template_versions (at, note, body) VALUES (?,?,?)",
                                  (t, note, bj)).lastrowid
            self.db.execute("INSERT INTO lesson_sets (version, at, body) VALUES (?,?,?)", (vid, t, lj))
            self.db.commit()
        return vid

    def rollback(self, vid: int) -> int:
        """Put version vid back: hint active flags (missing hints re-added), lesson states, picks as pins. The
        rolled-back state is archived as a new version, whose id is returned."""
        v = self.version(vid)
        if v is None:
            raise ValueError(f"no template version {vid}")
        tset = v["templates"]
        with self.lock:
            if tset.get("hints") is not None and (self._has("template_hints") or tset["hints"]):
                self.db.execute("CREATE TABLE IF NOT EXISTS template_hints (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                                "ttype TEXT, text TEXT, model TEXT, task INTEGER, at REAL, active INTEGER DEFAULT 1)")
                keep = {int(h["id"]) for h in tset["hints"]}
                for h in tset["hints"]:
                    if self.db.execute("SELECT 1 FROM template_hints WHERE id=?", (h["id"],)).fetchone():
                        self.db.execute("UPDATE template_hints SET active=? WHERE id=?", (int(h["active"] or 0), h["id"]))
                    else:
                        self.db.execute("INSERT INTO template_hints (id, ttype, text, model, at, active) "
                                        "VALUES (?,?,?,?,?,?)", (h["id"], h["ttype"], h["text"], h.get("model"),
                                                                 time.time(), int(h["active"] or 0)))
                for (hid,) in self.db.execute("SELECT id FROM template_hints").fetchall():
                    if hid not in keep:
                        self.db.execute("UPDATE template_hints SET active=0 WHERE id=?", (hid,))
            if v["lessons"] is not None and self._has("lessons_v2"):
                was = {it["id"]: it for it in v["lessons"]}
                for lid, cur in self.db.execute("SELECT id, doc FROM lessons_v2").fetchall():
                    doc = _json(cur)
                    it = was.get(lid)
                    if it is None:  # added after version vid: retired (kept for the record, never sent)
                        doc["state"] = "retired"
                    else:
                        doc["state"] = it["state"]
                        if it.get("text") and it["text"] != doc.get("text"):  # an EDIT after vid: the old text back
                            import lessonpool
                            old = dict(doc, text=it["text"])
                            try:
                                self.db.execute("UPDATE lessons_v2 SET state=?, norm=?, doc=? WHERE id=?",
                                                (old["state"], lessonpool.norm(it["text"]),
                                                 json.dumps(old, ensure_ascii=False), lid))
                                continue
                            except sqlite3.IntegrityError:  # the old text is another lesson's now: state only
                                pass
                    self.db.execute("UPDATE lessons_v2 SET state=?, doc=? WHERE id=?",
                                    (doc["state"], json.dumps(doc, ensure_ascii=False), lid))
            self.db.execute("DELETE FROM scorecard_pins")
            pins = dict(tset.get("pins") or {})
            pins.update(tset.get("picks") or {})
            self.db.executemany("INSERT INTO scorecard_pins (cell, arm, version) VALUES (?,?,?)",
                                [(c, a, int(vid)) for c, a in sorted(pins.items())])
            self.db.commit()
        return self.archive(note=f"rollback to {int(vid)}")

    def unpin(self) -> int:
        with self.lock:
            n = self.db.execute("DELETE FROM scorecard_pins").rowcount
            self.db.commit()
        return n


def hub_options(db: sqlite3.Connection, lock=None):
    """The hub's template options per kind (agent_hub.TEMPLATES plus the active teacher hints as <base>+hint<id>)."""
    import agent_hub

    def options(kind: str) -> list:
        base = list(agent_hub.TEMPLATES.get(kind, []))
        if not base:
            return base
        try:
            if lock is not None:
                lock.acquire()
            try:
                if not db.execute("SELECT 1 FROM sqlite_master WHERE name='template_hints'").fetchone():
                    return base
                ids = [r[0] for r in db.execute("SELECT id FROM template_hints WHERE ttype=? AND active=1", (kind,))]
            finally:
                if lock is not None:
                    lock.release()
        except sqlite3.Error:
            return base
        return base + [f"{base[0]}+hint{i}" for i in ids]
    return options


def archive_change(db: sqlite3.Connection, lock=None, note: str = "", split_of=None, guard=None) -> int | None:
    """Archive the template set and lesson states after a change (design 3.9, "every version is archived"): the
    teachers call it after writing a hint or a lesson, lesson votes after a retirement, the hub on a pick change.
    An unchanged set adds no row. Never raises (the change itself already happened); None on an error."""
    try:
        sc = Scorecard(db, lock, split_of=split_of or default_split(guard), options=hub_options(db, lock))
        return sc.archive(note=str(note)[:200])
    except Exception:  # noqa: BLE001 - archiving must never undo or break the write it follows
        return None


# ---- replay ----
def load_export(path, db: sqlite3.Connection) -> int:
    """An agent_logs export (JSON lines: {"log": {...agent_logs row}, "task": {...agent_tasks row}}) into db."""
    db.executescript("CREATE TABLE IF NOT EXISTS agent_tasks (id INTEGER PRIMARY KEY, created REAL, updated REAL, "
                     "type TEXT, prompt TEXT, want_worker TEXT, root INTEGER DEFAULT 0, state TEXT, worker TEXT, "
                     "model TEXT, template TEXT, result TEXT, verified INTEGER, extra TEXT, lane TEXT, split TEXT);"
                     "CREATE TABLE IF NOT EXISTS agent_logs (id INTEGER PRIMARY KEY AUTOINCREMENT, task INTEGER, "
                     "worker TEXT, type TEXT, model TEXT, template TEXT, tools TEXT, prompt_tokens INTEGER, "
                     "gen_tokens INTEGER, gen_tps REAL, seconds REAL, cpu_c REAL, battery_c REAL, ok INTEGER, "
                     "verified INTEGER, result TEXT, at REAL, raw TEXT, lane TEXT);")
    n = 0
    for ln in Path(path).read_text(encoding="utf-8").splitlines():
        if not ln.strip():
            continue
        rec = json.loads(ln)
        t, lg = rec.get("task") or {}, rec.get("log") or {}
        if t:
            cols = [c for c in ("id", "created", "updated", "type", "prompt", "state", "worker", "model", "template",
                                "verified", "extra", "lane", "split") if c in t]
            db.execute(f"INSERT OR REPLACE INTO agent_tasks ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                       [json.dumps(t[c]) if isinstance(t[c], (dict, list)) else t[c] for c in cols])
        if lg:
            cols = [c for c in ("task", "worker", "type", "model", "template", "gen_tokens", "seconds", "ok",
                                "verified", "at", "raw", "lane") if c in lg]
            db.execute(f"INSERT INTO agent_logs ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                       [json.dumps(lg[c]) if isinstance(lg[c], (dict, list)) else lg[c] for c in cols])
            n += 1
    db.commit()
    return n


def export(db: sqlite3.Connection, path, days: float | None = None, now: float | None = None) -> int:
    """agent_logs JOIN agent_tasks (the last `days` days when given) as load_export's JSON lines ({"log", "task"}),
    so the step-15 replay runs on real logs. Every split is written (replay's own reader drops held-out rows);
    the file stays on the laptop."""
    since = None
    if days is not None:
        since = (time.time() if now is None else now) - float(days) * 86400
    cur = db.cursor()
    cur.row_factory = sqlite3.Row
    tcols = {r[1] for r in db.execute("PRAGMA table_info(agent_tasks)")}
    lcols = {r[1] for r in db.execute("PRAGMA table_info(agent_logs)")}
    tkeep = [c for c in ("id", "created", "updated", "type", "prompt", "state", "worker", "model", "template",
                         "verified", "extra", "lane", "split") if c in tcols]
    lkeep = [c for c in ("task", "worker", "type", "model", "template", "gen_tokens", "seconds", "ok", "verified",
                         "at", "raw", "lane") if c in lcols]
    q = "SELECT * FROM agent_logs" + (" WHERE at >= ?" if since is not None else "") + " ORDER BY id"
    n = 0
    tmp = Path(str(path) + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        for lg in cur.execute(q, (since,) if since is not None else ()).fetchall():
            t = db.execute(f"SELECT {','.join(tkeep)} FROM agent_tasks WHERE id=?", (lg["task"],)).fetchone()
            rec = {"log": {c: lg[c] for c in lkeep}, "task": dict(zip(tkeep, t)) if t else {}}
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            n += 1
    os.replace(tmp, path)
    return n


def replay(path, seed=0, split_of=None, days: float | None = None, now: float | None = None) -> dict:
    """Picks from an export in a throwaway in-memory database (the last `days` days when given)."""
    db = sqlite3.connect(":memory:")
    load_export(path, db)
    since = None
    if days is not None:
        t = now if now is not None else (db.execute("SELECT MAX(at) FROM agent_logs").fetchone()[0] or time.time())
        since = t - days * 86400
    rows = read_rows(db, split_of or default_split(), since=since, select=True)
    db.close()
    return picks(stats(rows), seed=seed)


def _db(arg) -> Path:
    return Path(arg or os.environ.get("GEEG_SWARM_DB") or Path(os.environ.get("GEEG_ROOT", r"C:\Geeg")) / "swarm.db")


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="scorecard2.py", description="scorecard v2 (design step 15)")
    ap.add_argument("cmd", choices=("picks", "view", "versions", "archive", "rollback", "unpin", "replay", "export"))
    ap.add_argument("arg", nargs="?")
    ap.add_argument("--db", help="the coordinator's database (default GEEG_SWARM_DB or C:\\Geeg\\swarm.db)")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--days", type=float, default=None)
    ap.add_argument("--note", default="manual")
    a = ap.parse_args(argv)
    if a.cmd == "replay":
        if not a.arg:
            ap.error("replay needs FILE.jsonl")
        print(json.dumps(replay(a.arg, seed=a.seed, days=a.days), indent=1))
        return 0
    path = _db(a.db)
    if not path.exists():
        print(f"no database at {path}", file=sys.stderr)
        return 1
    if a.cmd == "export":
        if not a.arg:
            ap.error("export needs OUT.jsonl")
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        print(json.dumps({"exported": export(con, a.arg, days=a.days), "file": a.arg}))
        con.close()
        return 0
    sc = Scorecard(sqlite3.connect(str(path)))
    if a.cmd == "picks":
        if a.days is not None:  # the last N days of this database's logs only
            out = picks(stats(read_rows(sc.db, sc.split_of, since=time.time() - a.days * 86400)), seed=a.seed)
        else:
            out = sc.picks(seed=a.seed)
    elif a.cmd == "view":
        out = sc.view()
    elif a.cmd == "versions":
        out = sc.versions()
    elif a.cmd == "archive":
        out = {"version": sc.archive(note=a.note, seed=a.seed)}
    elif a.cmd == "rollback":
        if not a.arg:
            ap.error("rollback needs VERSION")
        out = {"version": sc.rollback(int(a.arg)), "pins": sc.pins()}
    else:
        out = {"unpinned": sc.unpin()}
    print(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
