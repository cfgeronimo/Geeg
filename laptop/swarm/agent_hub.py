"""Agent tasks, worker logs and the per-phone scorecard (coordinator side). Standard library only.

Phones run worker-agent/agent.py in Termux. Over USB (`adb reverse tcp:8770`) each one:
  POST /agent/next    {"id": "P2"}            -> a task with the template chosen for it, or {} when idle
  POST /agent/result  {"task": 5, ...log...}   stores the log, closes the task
both authenticated with that phone's own worker token (header `Authorization: Bearer <token>`).
The laptop side (swarm token) uses:
  POST /agent/submit  {"type": "research"|"coding"|"shell", "prompt": "...", "worker": "P2"?, "root": false}
  GET  /agent/tasks[/<id>]   GET /agent/scorecard

Learning rule (per worker x task type x model): use the template with the best verified success rate,
then the fastest; 1 time in 10 try another one. Logs are also appended to the 5 TB drive's
\\Geeg\\archive (GEEG_ARCHIVE, default D:\\Geeg\\archive) when that drive is mounted; nothing else is
written there.
"""
from __future__ import annotations

import datetime as _dt
import hmac
import json
import sys
import os
import random
import re
import sqlite3
import threading
import time
from pathlib import Path

TEMPLATES = {
    "research": ["search-read-cite", "snippets-cite"],
    "coding": ["write-test-fix", "write-run"],
    "shell": ["direct"],
    "reasoning": ["direct", "think"],
    "multistep": ["search-code-cite"],
    "check": ["code-then-judge"],
    # parts of bigger jobs with context by fingerprint (ctxjobs.py, POST /jobs)
    "code_part": ["direct"], "research_part": ["direct"], "summary_part": ["direct"], "extract_part": ["direct"],
    "chat_part": ["direct"],
}
EXPLORE = 0.1
# Never run every phone flat out: at most MAX_BUSY phones work at once (agent jobs and chat jobs together), and
# while the cap is reached a phone that just finished rests REST_S before its next job, so the work rotates.
MAX_BUSY = int(os.environ.get("GEEG_MAX_BUSY", "5"))
REST_S = float(os.environ.get("GEEG_REST_S", "60"))
OVERNIGHT_HOURS = os.environ.get("GEEG_OVERNIGHT_HOURS", "0-7")  # local time; overnight jobs wait for it
FARM_HOLD = Path(os.environ.get("GEEG_ROOT", r"C:\Geeg")) / "farm" / "hold.json"
LIGHT_REST_S = float(os.environ.get("GEEG_LIGHT_REST_S", "600"))  # "light" duty phones: one job, then 10 min off
ARCHIVE = Path(os.environ.get("GEEG_ARCHIVE", r"D:\Geeg\archive"))
# Phones are for checks, parts of big jobs, overnight work and practice; the laptop answers cfg live.
# Lanes, most urgent first: real (the laptop app's jobs), overnight (only in the quiet window), shadow (a live
# request answered out of sight for comparison), practice (suite tasks while the queue is empty).
LANES = ("real", "overnight", "shadow", "practice")
PROVEN_RUNS, PROVEN_RATE = 3, 0.6   # a phone gets real jobs of a kind after 3 verified passes at 60% or better

SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_tasks (
  id INTEGER PRIMARY KEY AUTOINCREMENT, created REAL, updated REAL, type TEXT, prompt TEXT,
  want_worker TEXT, root INTEGER DEFAULT 0, state TEXT, worker TEXT, model TEXT, template TEXT,
  result TEXT, verified INTEGER, extra TEXT);
CREATE TABLE IF NOT EXISTS agent_logs (
  id INTEGER PRIMARY KEY AUTOINCREMENT, task INTEGER, worker TEXT, type TEXT, model TEXT,
  template TEXT, tools TEXT, prompt_tokens INTEGER, gen_tokens INTEGER, gen_tps REAL, seconds REAL,
  cpu_c REAL, battery_c REAL, ok INTEGER, verified INTEGER, result TEXT, at REAL, raw TEXT);
CREATE INDEX IF NOT EXISTS agent_tasks_state ON agent_tasks(state);
CREATE TABLE IF NOT EXISTS agent_steer (
  id INTEGER PRIMARY KEY AUTOINCREMENT, task INTEGER, at REAL, kind TEXT, text TEXT, taken REAL);
"""


# A job reaches a worker phone as a task-scoped packet: the task, one playbook section and task files. Nothing
# personal (memory items, contacts, mail, N30 keys) ever goes to a worker; only these fields pass.
# kinds a phone may add to the pool: evidence, never rules ("lesson" is the teacher's or the rule book's)
PHONE_KINDS = ("fix", "pattern", "failed", "source", "finding", "question", "note")
# (extra "expect" stays on the laptop: the phone never sees the answer)
PACKET_EXTRA = ("hidden_tests", "template", "suite", "playbook", "files", "memory", "memory_off", "hint", "check", "context", "max_tokens",
                "notes", "want_model")
# Model per task kind for phones in router mode (routerswap.py). Off unless this file says {"on": true, "kinds": {"coding":
# {"P7": "Qwen2.5-Coder-3B-Instruct-abliterated-Q4_K_M", "*": "..."}}}; the phone loads the named model by itself.
MODEL_BY_KIND = Path(r"C:\Geeg\model_by_kind.json")


def want_model(kind: str, worker: str, path: Path | None = None) -> str | None:
    try:
        cfg = json.loads((path or MODEL_BY_KIND).read_text())
    except (OSError, ValueError):
        return None
    if not cfg.get("on"):
        return None
    k = (cfg.get("kinds") or {}).get(kind) or {}
    return k.get(worker) or k.get("*")
MEMORY_KINDS = {"coding": ("fix", "pattern", "failed", "lesson", "note"),
                "research": ("source", "finding", "question", "lesson"),
                "multistep": ("source", "finding", "fix", "pattern", "lesson"),
                "reasoning": ("lesson",)}
PERSONAL_TAGS = {"personal", "private", "contact", "contacts", "mail", "email", "memory", "key", "secret", "n30"}


def is_personal(item) -> bool:
    tags = item.get("tags") if isinstance(item, dict) else None
    return bool(tags) and bool({str(t).lower() for t in tags} & PERSONAL_TAGS)


def model_family(model: str | None) -> str:
    """qwen, gemma, llama, ... from a model file name (lessons are proven per family)."""
    m = (model or "").lower()
    for fam in ("gemma", "qwen", "llama", "phi", "mistral"):
        if fam in m:
            return fam
    return m.split("-")[0] or "unknown"


def number_after(label: str, text: str):
    lines = [l for l in text.splitlines() if label.lower() in l.lower()]
    m = re.search(r"-?\d[\d,]*\.?\d*", lines[-1].split(":", 1)[-1]) if lines else None
    return float(m.group(0).replace(",", "")) if m else None


def expect_for(kind: str, sp: dict) -> dict:
    if kind == "multistep":
        return {"answer": sp["answer"], "label": "Script result", "must_contain": sp.get("must_contain", []),
                "need_url": True}
    return {"answer": sp["answer"], "label": "ANSWER"}


def grade_expected(exp: dict, text: str) -> bool:
    """{"answer": number, "label": "ANSWER"|"Script result", "must_contain": [...], "need_url": bool}"""
    got = number_after(exp.get("label", "ANSWER"), text)
    if got is None and exp.get("label") == "Script result":
        got = number_after("RESULT", text)
    ok = got is not None and abs(got - float(exp["answer"])) < 1e-6
    ok = ok and all(s in text for s in exp.get("must_contain", []))
    return ok and (not exp.get("need_url") or "http" in text)


def in_window(hours: str, now: float) -> bool:
    """'23-7' style local-hour window (start inclusive, end exclusive, may wrap midnight); '' is never."""
    m = re.fullmatch(r"(\d{1,2})-(\d{1,2})", hours or "")
    if not m:
        return False
    a, b, h = int(m.group(1)) % 24, int(m.group(2)) % 24, time.localtime(now).tm_hour
    return a <= h < b if a <= b else (h >= a or h < b)


def looks_personal(x) -> bool:
    """Tagged or marked personal, from cfg's words, or text with an email, phone number, street address or a name on
    the deny list: the one screen in privacy.py."""
    import privacy
    return privacy.screen(x) is not None


def build_packet(task: dict, extra: dict) -> dict:
    """The only way a job is shaped for a worker: an allow-list of fields, personal-tagged items dropped."""
    x = {}
    for k in PACKET_EXTRA:
        if k not in extra:
            continue
        v = extra[k]
        if k == "files":
            v = [f for f in v if isinstance(f, dict) and not is_personal(f)
                 and set(f) <= {"name", "text", "tags"}]
            v = [{"name": str(f.get("name", ""))[:200], "text": str(f.get("text", ""))[:100000]} for f in v]
        elif k == "memory":  # work memory only, scrubbed again on the way out
            v = workmem.scrub([m for m in v if not is_personal(m)])
        elif k == "check":  # the product to check and its evidence (work only)
            v = {kk: v[kk] for kk in ("answer", "code", "tests", "numbers", "quotes", "source_text", "schema", "json")
                 if isinstance(v, dict) and kk in v}
        elif k == "context":  # blocks already checked (hash, personal filter) by ctxjobs.ContextStore
            v = [{kk: b[kk] for kk in ("h", "kind", "text") if kk in b} for b in v if isinstance(b, dict)]
        elif k == "max_tokens":
            v = max(16, min(int(v), 4000))
        elif k == "memory_off":
            v = bool(v)
        elif k == "hint":
            v = str(v)[:workmem.MAX_TEXT]
        elif k == "notes":  # cfg's changes said before the phone took the job (screened when they came in)
            v = [str(n)[:2000] for n in v if not is_personal(str(n))][:10]
        elif k == "playbook":
            if is_personal(v):
                continue
            v = str(v.get("text", "") if isinstance(v, dict) else v)[:20000]
        x[k] = v
    return {"task": task["id"], "type": task["type"], "prompt": task["prompt"], "template": task["template"],
            "root": bool(task["root"]), "model": task.get("model"), "lane": task.get("lane") or "real", "extra": x}


sys.path.insert(0, str(Path(__file__).resolve().parent / "worker-agent"))
import workmem  # noqa: E402  (shared with the phones)


def deny_names() -> tuple:
    """Names that must never go to a phone, one per line in C:\\Geeg\\deny_names.txt (laptop only)."""
    import privacy
    return privacy.deny_names()


class AgentHub:
    def __init__(self, db: sqlite3.Connection, lock: threading.RLock, workers=lambda: [],
                 archive: Path | None = ARCHIVE, rng=random.random, other_busy=lambda: set(),
                 max_busy: int = MAX_BUSY, rest_s: float = REST_S, workmem_path=None):
        self.db, self.lock, self.workers, self.archive, self.rng = db, lock, workers, archive, rng
        self.other_busy, self.max_busy, self.rest_s = other_busy, max_busy, rest_s
        self.last_done: dict[str, float] = {}
        # the laptop's combined work memory from all phones (work_memory table in the coordinator's database)
        self.wm = workmem.WorkMemory(workmem_path, deny_names=deny_names()) if workmem_path else None
        import ctxjobs
        self.ctx = ctxjobs.ContextStore(db, lock)
        with self.lock:
            self.db.executescript(SCHEMA)
            cols = {r[1] for r in self.db.execute("PRAGMA table_info(agent_tasks)")}
            if "extra" not in cols:
                self.db.execute("ALTER TABLE agent_tasks ADD COLUMN extra TEXT")
            if "lane" not in cols:
                self.db.execute("ALTER TABLE agent_tasks ADD COLUMN lane TEXT DEFAULT 'real'")
            if "lane" not in {r[1] for r in self.db.execute("PRAGMA table_info(agent_logs)")}:
                self.db.execute("ALTER TABLE agent_logs ADD COLUMN lane TEXT")
            self.db.execute("CREATE TABLE IF NOT EXISTS hub_settings (k TEXT PRIMARY KEY, v TEXT)")

    # ---- auth ----
    def worker_for(self, wid: str, auth_header: str) -> dict | None:
        for w in self.workers():
            if w["id"] == wid and w.get("token") and \
                    hmac.compare_digest(auth_header.encode(), f"Bearer {w['token']}".encode()):
                return w
        return None

    # ---- laptop side ----
    def submit(self, body: dict) -> dict:
        lane = body.get("lane") or "real"
        if body.get("type") == "shadow":  # {"type": "shadow", "kind": "coding", ...}: a live request, out of sight
            body = dict(body, type=body.get("kind"))
            lane = "shadow"
        if lane not in LANES:
            raise ValueError("lane one of " + ",".join(LANES))
        if looks_personal(body.get("prompt")) or looks_personal(body.get("extra")):  # every lane, not only shadow
            raise ValueError(f"{lane} job refused: it contains personal items")
        t = body.get("type")
        if t not in TEMPLATES or not isinstance(body.get("prompt"), str) or not body["prompt"].strip():
            raise ValueError("need type " + "|".join(TEMPLATES) + " and a prompt")
        extra = body.get("extra") or {}
        if is_personal(body) or (isinstance(extra, dict) and is_personal(extra)):
            raise ValueError("personal-tagged work is not sent to worker phones")
        if not isinstance(extra, dict) or (extra.get("template") and extra["template"] not in TEMPLATES[t]):
            raise ValueError("extra must be an object; extra.template one of " + ",".join(TEMPLATES[t]))
        now = time.time()
        with self.lock:
            cur = self.db.execute(
                "INSERT INTO agent_tasks (created, updated, type, prompt, want_worker, root, state, extra, lane) "
                "VALUES (?,?,?,?,?,?, 'pending', ?, ?)",
                (now, now, t, body["prompt"][:20000], body.get("worker"), int(bool(body.get("root"))),
                 json.dumps(extra)[:50000], lane))
            if lane == "real":  # a real job waits for no practice: stop the oldest practice job if all are busy
                if len(self.busy()) >= self.max_busy:
                    self.db.execute("UPDATE agent_tasks SET state='preempted', updated=? WHERE id=(SELECT id FROM "
                                    "agent_tasks WHERE state='running' AND lane='practice' ORDER BY updated LIMIT 1)",
                                    (now,))
        return {"id": cur.lastrowid}

    def task(self, tid: int) -> dict | None:
        with self.lock:
            r = self.db.execute("SELECT * FROM agent_tasks WHERE id=?", (tid,)).fetchone()
            logs = [dict(x) for x in self.db.execute(
                "SELECT * FROM agent_logs WHERE task=? ORDER BY id", (tid,))] if r else []
        if not r:
            return None
        d = dict(r)
        d["job"] = d["job_id"] = d["id"]  # the laptop app reads "id" or "job_id"; /jobs replies say "job"
        d["result"] = json.loads(d["result"]) if d["result"] else None
        for lg in logs:
            lg.pop("raw", None)
        d["logs"] = logs
        return d

    def tasks(self, limit: int = 50) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.db.execute(
                "SELECT id, created, type, state, worker, model, template, verified, substr(prompt,1,80) AS prompt "
                "FROM agent_tasks ORDER BY id DESC LIMIT ?", (limit,))]

    def scorecard(self) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.db.execute(
                "SELECT worker, type, model, template, COUNT(*) AS runs, "
                "ROUND(AVG(verified), 3) AS verified_rate, ROUND(AVG(ok), 3) AS ok_rate, "
                "ROUND(AVG(gen_tps), 2) AS gen_tps, ROUND(AVG(seconds), 1) AS seconds, "
                "ROUND(MAX(cpu_c), 1) AS max_cpu_c FROM agent_logs "
                "GROUP BY worker, type, model, template ORDER BY worker, type, verified_rate DESC")]

    # ---- learning ----
    def hints(self, ttype: str) -> dict:
        """Teacher-written prompt tips, tried as templates '<base>+hint<id>' and scored like any other."""
        with self.lock:
            if not self.db.execute("SELECT 1 FROM sqlite_master WHERE name='template_hints'").fetchone():
                return {}
            return {f"{TEMPLATES[ttype][0]}+hint{r[0]}": r[1] for r in self.db.execute(
                "SELECT id, text FROM template_hints WHERE ttype=? AND active=1", (ttype,))}

    def choose_template(self, worker: str, ttype: str, model: str | None) -> str:
        options = TEMPLATES[ttype] + list(self.hints(ttype))
        if len(options) == 1:
            return options[0]
        with self.lock:
            rows = {r["template"]: r for r in self.db.execute(
                "SELECT template, AVG(verified) AS v, AVG(seconds) AS s, COUNT(*) AS n FROM agent_logs "
                "WHERE worker=? AND type=? AND IFNULL(model,'')=IFNULL(?, '') GROUP BY template",
                (worker, ttype, model))}
        untried = [t for t in options if t not in rows]
        if untried:
            return untried[0]
        best = sorted(options, key=lambda t: (-(rows[t]["v"] or 0), rows[t]["s"] or 1e9))[0]
        if self.rng() < EXPLORE:
            others = [t for t in options if t != best]
            return others[int(self.rng() * len(others)) % len(others)]
        return best

    # ---- proven kinds, settings ----
    def proven_map(self) -> dict:
        """(worker, type) -> runs, verified passes, rate, seconds, proven; real and practice jobs count."""
        with self.lock:
            rows = self.db.execute(
                "SELECT worker, type, COUNT(*) AS runs, SUM(verified) AS passes, AVG(verified) AS rate, "
                "AVG(seconds) AS seconds FROM agent_logs GROUP BY worker, type").fetchall()
        return {(r["worker"], r["type"]): {"runs": r["runs"], "passes": r["passes"] or 0,
                                           "rate": round(r["rate"] or 0, 3), "seconds": round(r["seconds"] or 0, 1),
                                           "proven": (r["passes"] or 0) >= PROVEN_RUNS and (r["rate"] or 0) >= PROVEN_RATE}
                for r in rows}

    def proven(self) -> list[dict]:
        return [{"worker": k[0], "type": k[1], **v} for k, v in sorted(self.proven_map().items())]

    def setting(self, k: str, default: str = "") -> str:
        with self.lock:
            r = self.db.execute("SELECT v FROM hub_settings WHERE k=?", (k,)).fetchone()
        return r[0] if r else default

    def settings(self, body: dict | None = None) -> dict:
        """practice: on|off (default on); quiet_hours: "HH-HH" with no practice; overnight_hours: "HH-HH"."""
        for k, v in (body or {}).items():
            if k in ("practice", "quiet_hours", "overnight_hours"):
                v = str(v).strip().lower()
                if (k == "practice" and v not in ("on", "off")) or (k != "practice" and v and not
                                                                     re.fullmatch(r"\d{1,2}-\d{1,2}", v)):
                    raise ValueError(f"bad {k}")
                with self.lock:
                    self.db.execute("INSERT OR REPLACE INTO hub_settings VALUES (?,?)", (k, v))
        return {"practice": self.setting("practice", "on"), "quiet_hours": self.setting("quiet_hours", ""),
                "overnight_hours": self.setting("overnight_hours", OVERNIGHT_HOURS)}

    def still(self, w: dict, tid) -> dict:
        """Asked by a phone before each step and every few seconds while its model writes: keep going (the task is
        still running here), and cfg's notes it has not seen yet (each note is handed over once)."""
        tid = int(tid or 0)
        with self.lock:
            r = self.db.execute("SELECT state FROM agent_tasks WHERE id=? AND worker=?", (tid, w["id"])).fetchone()
            go = bool(r) and r[0] == "running"
            notes = []
            if go:
                rows = self.db.execute("SELECT id, text FROM agent_steer WHERE task=? AND kind='note' AND taken IS NULL "
                                       "ORDER BY id", (tid,)).fetchall()
                notes = [x[1] for x in rows]
                if rows:
                    self.db.execute(f"UPDATE agent_steer SET taken=? WHERE id IN ({','.join('?' * len(rows))})",
                                    (time.time(), *[x[0] for x in rows]))
        return {"go": go, "note": notes}

    def steer(self, body: dict) -> dict:
        """POST /agent/steer (laptop token): {"task": id, "notes": ["..."]} or {"task": id, "cancel": true}.
        A pending task gets its notes before it starts (or is cancelled); a running one gets them at its next step
        or mid-answer (the phone rewrites the answer with the change); a cancel stops it at once."""
        import privacy
        tid = int(body.get("task") or 0)
        notes = [str(n).strip()[:2000] for n in (body.get("notes") or []) if str(n).strip()]
        if body.get("note"):
            notes.append(str(body["note"]).strip()[:2000])
        for n in notes:
            if privacy.screen(n) or looks_personal(n):
                raise ValueError("personal text refused")
        now = time.time()
        with self.lock:
            r = self.db.execute("SELECT state, extra FROM agent_tasks WHERE id=?", (tid,)).fetchone()
            if not r:
                raise LookupError("no such task")
            state = r[0]
            if state not in ("pending", "running"):
                return {"task": tid, "state": state, "taken": False}
            if body.get("cancel"):
                self.db.execute("UPDATE agent_tasks SET state='cancelled', updated=? WHERE id=? AND state IN "
                                "('pending','running')", (now, tid))
                self.db.execute("INSERT INTO agent_steer (task, at, kind, text) VALUES (?,?,?,?)",
                                (tid, now, "cancel", None))
                return {"task": tid, "state": "cancelled", "was": state, "taken": True}
            if state == "pending":
                ex = json.loads(r[1] or "{}")
                ex["notes"] = list(ex.get("notes") or []) + notes
                self.db.execute("UPDATE agent_tasks SET extra=? WHERE id=?", (json.dumps(ex), tid))
            else:
                for n in notes:
                    self.db.execute("INSERT INTO agent_steer (task, at, kind, text) VALUES (?,?,?,?)",
                                    (tid, now, "note", n))
        return {"task": tid, "state": state, "notes": len(notes), "taken": True}

    def practice_once(self, workers: list[dict], suite: dict, now: float | None = None, available=None) -> list[int]:
        """Queue one suite task for each idle, cool, charged phone while nothing real is waiting (max 5 busy)."""
        now = now or time.time()
        s = self.settings()
        if s["practice"] != "on" or in_window(s["quiet_hours"], now):
            return []
        with self.lock:
            waiting = self.db.execute("SELECT COUNT(*) FROM agent_tasks WHERE state='pending' AND "
                                      "IFNULL(lane,'real') IN ('real','overnight','shadow')").fetchone()[0]
            queued = {r[0] for r in self.db.execute(
                "SELECT want_worker FROM agent_tasks WHERE state IN ('pending','running') AND lane='practice'")}
        if waiting:
            return []
        busy = self.busy()
        out = []
        specs = [(k, sp) for k in ("coding", "reasoning", "multistep") for sp in suite.get(k, [])]
        for w in workers:
            if len(busy) + len(out) >= self.max_busy:
                break
            if w["id"] in busy or w["id"] in queued or (available and not available(w, now)):
                continue
            if (w.get("batt_level") is not None and w["batt_level"] < 50):
                continue
            kind, sp = specs[int(self.rng() * len(specs)) % len(specs)]
            extra = {"suite": sp["name"]}
            if sp.get("hidden"):
                extra["hidden_tests"] = sp["hidden"]
            if "answer" in sp:
                extra["expect"] = expect_for(kind, sp)
            out.append(self.submit({"type": kind, "prompt": sp["prompt"], "worker": w["id"], "lane": "practice",
                                    "extra": extra})["id"])
        return out

    def busy(self) -> set:
        """Phones working right now: running agent jobs plus whatever the coordinator's chat dispatcher runs."""
        with self.lock:
            mine = {r[0] for r in self.db.execute("SELECT worker FROM agent_tasks WHERE state='running'")}
        return mine | set(self.other_busy())

    def may_start(self, wid: str, now: float) -> bool:
        busy = self.busy() - {wid}
        if len(busy) >= self.max_busy:
            return False
        if len(busy) >= self.max_busy - 1 and now - self.last_done.get(wid, 0) < self.rest_s:
            return False  # last free slot: let a rested phone have it
        return True

    # ---- phone side ----
    def next_for(self, w: dict) -> dict:
        """The next packet for this phone, through the privacy gate; a job the gate refuses fails and is never sent."""
        import privacy
        for _ in range(5):
            p = self._next_for(w)
            if not p:
                return p
            try:
                return privacy.gate(p, "agent/next", w["id"])
            except privacy.Refused as e:
                with self.lock:
                    self.db.execute("UPDATE agent_tasks SET state='failed', worker=NULL, result=? WHERE id=?",
                                    (json.dumps({"text": str(e)}), p["task"]))
        return {}

    def _next_for(self, w: dict) -> dict:
        now = time.time()
        import testfarm
        if w["id"] in testfarm.held(FARM_HOLD):  # the test farm has this phone for a run
            return {}
        if w.get("cooling") or w.get("battery_flag") or w.get("low_batt") or not self.may_start(w["id"], now):
            return {}
        if w.get("duty") == "light" and now - self.last_done.get(w["id"], 0) < LIGHT_REST_S:
            return {}
        lanes = ["real"] + (["overnight"] if in_window(self.setting("overnight_hours", OVERNIGHT_HOURS), now) else []) \
            + ["shadow", "practice"]
        with self.lock:
            proven = self.proven_map()
            r = None
            for cand in self.db.execute(
                    f"SELECT * FROM agent_tasks WHERE state='pending' AND (want_worker IS NULL OR want_worker=?) "
                    f"AND IFNULL(lane,'real') IN ({','.join('?' * len(lanes))}) ORDER BY CASE IFNULL(lane,'real') "
                    "WHEN 'real' THEN 0 WHEN 'overnight' THEN 1 WHEN 'shadow' THEN 2 ELSE 3 END, "
                    "(want_worker IS NULL), id LIMIT 50", (w["id"], *lanes)):
                if cand["want_worker"] is None and (cand["lane"] or "real") in ("real", "overnight"):
                    who = {k[0] for k, v in proven.items() if k[1] == cand["type"] and v["proven"]}
                    if who and w["id"] not in who:  # others have proven this kind: this phone only practises it
                        continue
                r = cand
                break
            if not r:
                # a task claimed more than 15 min ago and never answered goes back to the queue
                self.db.execute("UPDATE agent_tasks SET state='pending', worker=NULL WHERE state='running' "
                                "AND updated < ?", (now - 900,))
                return {}
            extra = json.loads(r["extra"] or "{}")
            if self.ctx and extra.get("ctx"):  # context by fingerprint: only what this phone doesn't hold
                blocks = {b["h"]: b for b in self.ctx.text_of(extra["ctx"])}
                mem = extra.get("ctx_mem") or {}
                ok = self.allowed_states(r["lane"])
                fam = model_family(w.get("model"))
                drop = {h for h, hid in mem.items() if self.wm and (self.wm.state_for(hid, fam) not in ok or
                        not self.wm.in_scope(self.wm.base(hid)[1], fam, w["id"]))}
                if drop:  # pool items not proven for this phone's model family stay out of a real part
                    keep = {h: hid for h, hid in mem.items() if h not in drop}
                    self.db.execute("UPDATE agent_tasks SET extra=? WHERE id=?",
                                    (json.dumps(dict(extra, ctx_mem=keep, ctx=[h for h in extra["ctx"] if h not in drop])),
                                     r["id"]))
                ordered = [blocks[h] for h in extra.pop("ctx") if h in blocks and h not in drop]
                extra["context"], sent, ref = self.ctx.for_phone(w["id"], ordered)
                self.ctx.record(r["id"], w["id"], sent, ref, len(ordered))
            if self.wm and r["type"] in MEMORY_KINDS and not extra.get("memory_off"):  # what any phone learned
                extra["memory"] = self.wm.search(r["prompt"], MEMORY_KINDS[r["type"]], limit=3, ttype=r["type"],
                                                 family=model_family(w.get("model")),
                                                 states=self.allowed_states(r["lane"]), device=w["id"])
            wm_name = want_model(r["type"], w["id"])
            if wm_name:
                extra["want_model"] = wm_name
            tpl = extra.get("template") or self.choose_template(w["id"], r["type"], w.get("model"))
            if extra.get("memory_off"):  # measuring without lessons: no teacher tips either
                tpl = tpl.split("+")[0]
            if "+hint" in tpl:  # the phone runs the base template with the teacher's tip added
                extra["hint"] = self.hints(r["type"]).get(tpl, "")
            self.db.execute("UPDATE agent_tasks SET state='running', worker=?, model=?, template=?, updated=? "
                            "WHERE id=?", (w["id"], w.get("model"), tpl, now, r["id"]))
        return build_packet({"id": r["id"], "type": r["type"], "prompt": r["prompt"], "template": tpl.split("+")[0],
                             "root": r["root"], "model": w.get("model"), "lane": r["lane"]}, extra)

    def result(self, w: dict, body: dict) -> dict:
        tid = int(body.get("task") or 0)
        now = time.time()
        self.last_done[w["id"]] = now
        with self.lock:
            ex = self.db.execute("SELECT extra FROM agent_tasks WHERE id=?", (tid,)).fetchone()
        exp = json.loads(ex[0] or "{}").get("expect") if ex else None
        if isinstance(exp, dict):  # a known answer (suite, practice): graded here by code, not by the phone
            body = dict(body, verified=grade_expected(exp, str(body.get("result", ""))))
        with self.lock:
            r = self.db.execute("SELECT * FROM agent_tasks WHERE id=? AND worker=?", (tid, w["id"])).fetchone()
            if not r:
                raise ValueError("not your task")
            f = lambda k, d=None: body.get(k, d)  # noqa: E731
            self.db.execute(
                "INSERT INTO agent_logs (task, worker, type, model, template, tools, prompt_tokens, gen_tokens, "
                "gen_tps, seconds, cpu_c, battery_c, ok, verified, result, at, raw, lane) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (tid, w["id"], r["type"], r["model"], r["template"], json.dumps(f("tools", [])),
                 f("prompt_tokens"), f("gen_tokens"), f("gen_tps"), f("seconds"), f("cpu_c"), f("battery_c"),
                 int(bool(f("ok"))), int(bool(f("verified"))), str(f("result", ""))[:50000], now,
                 json.dumps(body)[:200000], r["lane"] if "lane" in r.keys() else None))
            self.db.execute("UPDATE agent_tasks SET state=?, result=?, verified=?, updated=? WHERE id=?",
                            ("cancelled" if r["state"] == "cancelled" or f("cancelled") else
                             "preempted" if r["state"] == "preempted" or f("preempted") else "done" if f("ok") else "failed", json.dumps({"text": str(f("result", ""))[:50000],
                             "sources": f("sources", []), "files": f("files", [])}),
                             int(bool(f("verified"))), now, tid))
        try:  # token counts per model call for the laptop's token log (counts only)
            import swarmtokens
            src = "swarm" if str(r["type"]).endswith("_part") else "agent"
            calls = [c for c in (body.get("calls") or []) if isinstance(c, dict)]
            for c in calls:
                swarmtokens.call(w["id"], src, tid, timings=c, seconds=c.get("s"), model=r["model"], kind=r["type"])
            if not calls and (f("prompt_tokens") or f("gen_tokens")):
                swarmtokens.call(w["id"], src, tid, timings={"prompt_n": f("prompt_tokens"), "predicted_n": f("gen_tokens")},
                                 seconds=f("seconds"), model=r["model"], kind=r["type"])
        except Exception:
            pass
        if self.ctx and "ctx_held" in body:
            self.ctx.set_held(w["id"], body.get("ctx_held"))
        if self.ctx and body.get("ctx_missing"):  # the phone lost a block: send it again in full
            with self.lock:
                ex = json.loads(r["extra"] or "{}")
                self.db.execute("DELETE FROM ctx_held WHERE worker=?", (w["id"],))
                if ex.get("ctx") is not None and not ex.get("ctx_retry"):
                    ex["ctx_retry"] = True
                    self.db.execute("UPDATE agent_tasks SET state='pending', worker=NULL, extra=? WHERE id=?",
                                    (json.dumps(ex), tid))
        exr = json.loads(r["extra"] or "{}")
        fam = model_family(r["model"] or w.get("model"))
        graded = bool(exr.get("expect") or exr.get("hidden_tests") or r["type"] == "check")
        won = bool(f("verified")) if graded else (True if f("verified") else None)  # failed a check = hurt
        if exr.get("ctx_mem"):  # a job part: the pool items it carried were in its prompt, so they were used (H17)
            body = dict(body, used=list(dict.fromkeys(list(body.get("used") or []) + list(exr["ctx_mem"].values()))))
        if self.ctx and ("cached_tokens" in body or "new_prompt_tokens" in body):
            self.ctx.record_tokens(tid, int(body.get("cached_tokens") or 0), int(body.get("new_prompt_tokens") or 0))
        if self.wm:  # into the shared pool (scrubbed again here: the deny list is laptop-only), then credit
            # small models never write rules: a phone adds evidence only (verified fixes, patterns, findings;
            # sources and failures it saw); lessons come from the teacher or the laptop's rule book
            mem = [dict(m, ttype=r["type"], state="trial", source=w["id"]) for m in (body.get("memory") or [])
                   if isinstance(m, dict) and m.get("kind") in PHONE_KINDS
                   and (f("verified") or m.get("kind") in ("failed", "source", "question"))]
            with self.lock:
                if mem:
                    self.wm.add(mem, origin=w["id"])
                self.wm.credit(body.get("used") or [], won, fam)
        self._archive({"task": tid, "worker": w["id"], "type": r["type"], "model": r["model"],
                       "template": r["template"], **{k: v for k, v in body.items() if k != "task"}})
        return {"stored": tid}

    def job(self, body: dict, personal=None, wait: bool = True, timeout: float = 600, poll: float = 1.0) -> dict:
        """POST /jobs: a job part with context by fingerprint (see ctxjobs.py). 409 missing, 422 personal."""
        import ctxjobs
        kind = ctxjobs.KINDS.get(str(body.get("kind", "")))
        if not kind or not isinstance(body.get("text"), str) or not body["text"].strip():
            raise ctxjobs.Reject(400, {"error": "need kind (" + ",".join(sorted(set(ctxjobs.KINDS))) + ") and text"})
        personal = personal or looks_personal
        if personal(body["text"]):
            raise ctxjobs.Reject(422, {"error": "personal text refused"})
        blocks = self.ctx.resolve(body.get("context") or [], personal)
        if self.wm and body.get("add_memory", True):  # the part carries what the swarm learned about it
            mk = {"code_part": "coding", "research_part": "research"}.get(kind, "coding")
            with self.lock:
                items = self.wm.search(body["text"], MEMORY_KINDS.get(mk, ("lesson",)), limit=3)
            blocks = self.ctx.with_memory(blocks, items)
            mem_map = {self.ctx.item_hash(it): it["hid"] for it in items if it.get("hid")}
        else:
            mem_map = {}
        # extra carries hashes in order only; the texts live in ctx_blocks
        tid = self.submit({"type": kind, "prompt": body["text"], "worker": body.get("worker"),
                           "lane": body.get("lane") or "real",
                           "extra": {"ctx": [b["h"] for b in blocks], "max_tokens": int(body.get("max_tokens", 600)),
                                     "ctx_mem": mem_map}})["id"]
        if not wait:
            return {"job": tid, "id": tid, "job_id": tid, "state": "pending"}
        end = time.time() + timeout
        while time.time() < end:
            t = self.task(tid)
            if t and t["state"] in ("done", "failed"):
                return {"job": tid, "id": tid, "job_id": tid, "state": t["state"], "answer": (t.get("result") or {}).get("text", ""),
                        "worker": t["worker"], "model": t["model"], **self.ctx.stats(tid)}
            time.sleep(poll)
        with self.lock:  # its own time is up: the phone is told to stop at its next look, not left working
            self.db.execute("UPDATE agent_tasks SET state='cancelled', updated=? WHERE id=? AND state IN "
                            "('pending','running')", (time.time(), tid))
        return {"job": tid, "id": tid, "job_id": tid, "state": "cancelled", "why": f"no answer in {timeout:.0f} s"}

    def job_outcome(self, tid: int, passed: bool) -> dict:
        """POST /jobs/<id>/outcome: the caller says whether the part's answer was good; the pool items it carried
        get a win (their use was counted when the part finished)."""
        with self.lock:
            r = self.db.execute("SELECT extra FROM agent_tasks WHERE id=?", (tid,)).fetchone()
            if not r:
                raise ValueError("no such job")
            ex = json.loads(r[0] or "{}")
            if ex.get("outcome") is not None:
                return {"job": tid, "outcome": ex["outcome"], "credited": 0}
            ex["outcome"] = bool(passed)
            self.db.execute("UPDATE agent_tasks SET extra=? WHERE id=?", (json.dumps(ex), tid))
            hids = list((ex.get("ctx_mem") or {}).values())
            model = self.db.execute("SELECT model FROM agent_tasks WHERE id=?", (tid,)).fetchone()[0]
            if hids and self.wm:  # helped, or hurt (7.9)
                self.wm.outcome(hids, bool(passed), model_family(model))
        return {"job": tid, "outcome": bool(passed), "credited": len(hids)}

    @staticmethod
    def allowed_states(lane: str | None) -> tuple:
        """Real work gets proven items only; trial items are tried on practice jobs (7.9)."""
        return ("trial", "proven") if (lane or "real") == "practice" else ("proven",)

    def pool_view(self, state: str | None = None, limit: int = 500) -> list[dict]:
        """GET /pool: the shared pool with states and counts, read-only, for the laptop's rule book."""
        if not self.wm:
            return []
        with self.lock:
            return self.wm.pool(state, limit)

    def pool_push(self, rules: list) -> dict:
        """POST /pool/rules: rules from the laptop's rule book, with state/scope/personal mark. Personal ones, or
        ones from cfg's own words, are refused for the workers' pool."""
        import privacy
        added, refused = 0, []
        for r in rules if isinstance(rules, list) else []:
            if not isinstance(r, dict) or privacy.screen(r) is not None:
                refused.append((r or {}).get("text", "")[:60] if isinstance(r, dict) else "")
                continue
            r = dict(r, kind=r.get("kind") if r.get("kind") in workmem.KINDS else "lesson",
                     evidence=r.get("evidence") or "rule book")
            with self.lock:
                n = self.wm.add([r], origin="laptop:rulebook")
            added += n
            if not n:
                refused.append(str(r.get("text", ""))[:60])
        return {"added": added, "refused": refused}

    def check(self, body: dict, checker: str, timeout: float = 300, poll: float = 1.0) -> dict:
        """Send a check job to `checker` and wait for its verdict: {pass: true|false|null, checks, checker, model}.
        pass null means no verdict (timeout, or the judge's answer was not valid JSON)."""
        c = {k: body[k] for k in ("answer", "code", "tests", "numbers", "quotes", "source_text", "schema", "json")
             if k in body}
        if not isinstance(body.get("task"), str) or not body["task"].strip() or "answer" not in c:
            raise ValueError("need task (text) and answer")
        tid = self.submit({"type": "check", "prompt": body["task"], "worker": checker, "extra": {"check": c}})["id"]
        end = time.time() + timeout
        while time.time() < end:
            t = self.task(tid)
            if t and t["state"] in ("done", "failed"):
                with self.lock:
                    raw = self.db.execute("SELECT raw FROM agent_logs WHERE task=? ORDER BY id DESC LIMIT 1",
                                          (tid,)).fetchone()
                got = json.loads(raw[0]) if raw and raw[0] else {}
                return {"pass": got.get("verdict"), "checks": got.get("checks", []), "checker": t["worker"],
                        "model": t["model"], "task": tid}
            time.sleep(poll)
        with self.lock:
            self.db.execute("UPDATE agent_tasks SET state='cancelled' WHERE id=? AND state='pending'", (tid,))
        return {"pass": None, "checks": [{"name": "timeout", "pass": None, "detail": f"no answer in {timeout:.0f} s"}],
                "checker": checker, "model": None, "task": tid}

    def memory_since(self, w: dict, since) -> dict:
        """The shared lesson pool for a phone: what changed after the version it last saw."""
        if not self.wm:
            return {"ver": 0, "items": [], "gone": [], "more": False}
        try:
            since = max(0, int(since))
        except (TypeError, ValueError):
            since = 0
        with self.lock:
            ch = self.wm.changes(since)
        import privacy
        keep = []
        fam = model_family(w.get("model"))
        for i in ch["items"]:  # personal filter on every sync, then the gate; this phone's family state and scope
            with self.lock:
                st, scope = self.wm.state_for(i["hid"], fam), self.wm.base(i["hid"])[1]
            if workmem.scrub([i], self.wm.deny) and privacy.screen(i) is None and st != "retired" \
                    and self.wm.in_scope(scope, fam, w["id"]):
                keep.append(dict(i, state=st, scope=scope))
            else:
                ch["gone"].append(i["hid"])
        ch["items"] = keep
        return privacy.gate(ch, "agent/memory", w["id"])

    def backup_memory(self, root: Path | None = None) -> Path | None:
        """Daily copy of the pool to the archive drive (D:\\Geeg\\archive), one JSON line per item."""
        a = root or self.archive
        if not self.wm or not a or not Path(a.anchor or "/").exists():
            return None
        a.mkdir(parents=True, exist_ok=True)
        out = a / f"work-memory-{_dt.date.today().isoformat()}.jsonl"
        with self.lock:
            items = self.wm.items(limit=1_000_000)
        with open(out, "w", encoding="utf-8") as fh:
            for it in items:
                fh.write(json.dumps(it, ensure_ascii=False) + "\n")
        return out

    def _archive(self, row: dict) -> None:
        a = self.archive
        if not a or not Path(a.anchor or "/").exists():  # drive not mounted: skip quietly
            return
        try:
            a.mkdir(parents=True, exist_ok=True)
            day = _dt.date.today().isoformat()
            with open(a / f"agent-logs-{day}.jsonl", "a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        except OSError:
            pass
