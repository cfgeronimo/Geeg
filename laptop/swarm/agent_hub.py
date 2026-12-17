"""Agent tasks, worker logs and the per-phone scorecard (coordinator side). Standard library only.

Phones run worker-agent/agent.py in Termux. Over USB (`adb reverse tcp:8770`) each one:
  POST /agent/next    {"id": "P2"}            -> a task with the template chosen for it, or {} when idle
  POST /agent/result  {"task": 5, ...log...}   stores the log, closes the task
both authenticated with that phone's own worker token (header `Authorization: Bearer <token>`).
The laptop side (swarm token) uses:
  POST /agent/submit  {"type": "research"|"coding"|"shell", "prompt": "...", "worker": "P2"?, "root": false}
  GET  /agent/tasks[/<id>]   GET /agent/scorecard

Learning rule (per worker x task type x model): use the template with the best verified success rate,
then the fastest; 1 time in 10 try another one. With the `scorecard_ts` switch on, scorecard2.py decides instead
(design 3.9: pooled cells, Thompson, at least 8 runs before "best", at most 2 arms per kind, utility, archive). Logs are also appended to the 5 TB drive's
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
import urllib.request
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
# Design 3.12: 3, the same number as the shared power gate's lease cap (waves.MAX_LEASES).
MAX_BUSY = int(os.environ.get("GEEG_MAX_BUSY", "3"))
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
# Held-out and select discipline (design 3.8): the hub's own record decides a job's split (agent_tasks.split, set at
# submit from extra's case id and the bank's ids files, checked again at use); a result body's "split" is ignored.
BANK = Path(__file__).resolve().parents[2] / "evalloop" / "bank"
PROTECTED = ("heldout", "select")
GATE_HOLDER = "hub"
# extra keys only the hub writes: the lesson.v2 ids it put in the packet (votes go to these only)
HUB_ONLY_EXTRA = ("lessons", "lessons_sent")
SC2_ARCHIVE_S = 3600  # scorecard_ts on: the template set (picks included) is archived at most hourly from results
LESSON_CHARS = 200  # lesson.v2 text cap (worker_schemas.MAX_LESSON)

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
                "notes", "want_model", "web")
# Model per task kind for phones in router mode (routerswap.py). Off unless this file says {"on": true, "kinds": {"coding":
# {"P7": "Qwen2.5-Coder-3B-Instruct-abliterated-Q4_K_M", "*": "..."}}}; the phone loads the named model by itself.
MODEL_BY_KIND = Path(r"C:\Geeg\model_by_kind.json")
WEBGATE = "http://127.0.0.1:8772"                               # webgate.py, laptop only
WEB_ADMIN_TOKEN = Path(os.environ.get("GEEG_ROOT", r"C:\Geeg")) / "admin.token"
WEB_KINDS, WEB_LEASE_S = ("research", "multistep"), 900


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


def build_packet(task: dict, extra: dict, switches: dict | None = None, lessons=None) -> dict:
    """The only way a job is shaped for a worker: an allow-list of fields, personal-tagged items dropped.
    `lessons` (top level, worker_job.v1) are the lesson.v2 items the hub chose for this job (AgentHub.lessons_for);
    a caller's own extra never supplies them."""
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
        elif k == "web":  # the webgate lease for this job: its id and nonce only (design step 14)
            if not isinstance(v, dict) or not v.get("job") or not v.get("nonce"):
                continue
            v = {"job": str(v["job"]), "nonce": str(v["nonce"])}
        elif k == "playbook":
            if is_personal(v):
                continue
            v = str(v.get("text", "") if isinstance(v, dict) else v)[:20000]
        x[k] = v
    p = {"task": task["id"], "type": task["type"], "prompt": task["prompt"], "template": task["template"],
         "root": bool(task["root"]), "model": task.get("model"), "lane": task.get("lane") or "real", "extra": x}
    if lessons:  # {id, text} only, at most 200 characters each, never a personal-looking one
        p["lessons"] = [{"id": str(ls["id"]), "text": str(ls["text"])[:LESSON_CHARS]} for ls in lessons
                        if isinstance(ls, dict) and ls.get("id") and ls.get("text") and not is_personal(ls)]
    if switches:  # phone-side switches that are on (switches.phone_switches); absent means all off
        p["switches"] = {k: True for k, v in switches.items() if v is True}
    return p


sys.path.insert(0, str(Path(__file__).resolve().parent / "worker-agent"))
import workmem  # noqa: E402  (shared with the phones)


def deny_names() -> tuple:
    """Names that must never go to a phone, one per line in C:\\Geeg\\deny_names.txt (laptop only)."""
    import privacy
    return privacy.deny_names()


class AgentHub:
    def __init__(self, db: sqlite3.Connection, lock: threading.RLock, workers=lambda: [],
                 archive: Path | None = ARCHIVE, rng=random.random, other_busy=lambda: set(),
                 max_busy: int = MAX_BUSY, rest_s: float = REST_S, workmem_path=None, gate=None, guard=None):
        self.db, self.lock, self.workers, self.archive, self.rng = db, lock, workers, archive, rng
        self.other_busy, self.max_busy, self.rest_s = other_busy, max_busy, rest_s
        # waves.SharedGate (the coordinator passes one): a phone gets a job only with a lease, never waiting for it
        self.gate = gate
        self._guard = guard
        self.trainlog_root = None  # train_log's folder (None: trainlog.default_root(), C:\\Geeg\\trainlog)
        self.last_done: dict[str, float] = {}
        self._sc2_archived = 0.0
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
            if "split" not in cols:
                self.db.execute("ALTER TABLE agent_tasks ADD COLUMN split TEXT DEFAULT 'train'")
            self.db.execute("CREATE TABLE IF NOT EXISTS hub_settings (k TEXT PRIMARY KEY, v TEXT)")

    # ---- held-out and select (design 3.8) ----
    @property
    def guard(self):
        if self._guard is None:
            from split import heldout
            self._guard = heldout.Guard(BANK)
        return self._guard

    def split_of(self, row) -> str:
        """heldout | select | train from the hub's own record (stored split, extra's case id and marks, the ids
        files now); the strongest wins, so a later heldout.ids still protects an old task."""
        d = dict(row) if row is not None else {}
        try:
            ex = json.loads(d.get("extra") or "{}") if isinstance(d.get("extra"), str) else (d.get("extra") or {})
        except ValueError:
            ex = {}
        now = self.guard.split(ex if isinstance(ex, dict) else {})
        stored = d.get("split") or "train"
        for s in ("heldout", "select"):
            if s in (now, stored):
                return s
        return "train"

    def no_memory(self, row) -> str | None:
        """Why a job neither reads nor writes the shared pool (guard 4), or None."""
        d = dict(row) if row is not None else {}
        sp = self.split_of(d)
        if sp in PROTECTED:
            return sp
        try:
            ex = json.loads(d.get("extra") or "{}") if isinstance(d.get("extra"), str) else (d.get("extra") or {})
        except ValueError:
            ex = {}
        if (d.get("lane") or "real") == "practice":
            return "practice"
        if (d.get("lane") or "") == "autoloop" or str(ex.get("source") or ex.get("origin") or "").startswith("autoloop"):
            return "autoloop"
        if ex.get("tainted") or ex.get("taint_from"):
            return "tainted"
        return None

    def sync_splits(self) -> int:
        """Bring the stored split up to the ids files now (only ever stronger: train -> select -> heldout), so SQL
        views that read agent_tasks.split see a heldout.ids or select.ids written after the task. Runs when the
        guard has read its files again; returns the number of tasks moved."""
        g = self.guard
        g.fresh()
        if getattr(self, "_split_ver", None) == g.version:
            return 0
        n = 0
        with self.lock:
            rows = self.db.execute("SELECT id, extra, split FROM agent_tasks "
                                   "WHERE IFNULL(split,'train') <> 'heldout'").fetchall()
            for r in rows:
                sp = self.split_of({"extra": r[1], "split": r[2]})
                if sp != (r[2] or "train"):
                    self.db.execute("UPDATE agent_tasks SET split=? WHERE id=?", (sp, r[0]))
                    n += 1
        self._split_ver = g.version
        return n

    def train_task_sql(self) -> str:
        """SQL condition on agent_logs: the row's task is a train job (guard 5: views for teacher, Fable, GEPA).
        The stored split is first brought up to the ids files now (sync_splits)."""
        self.sync_splits()
        return ("IFNULL(task,0) NOT IN (SELECT id FROM agent_tasks WHERE IFNULL(split,'train') IN ('heldout','select'))")

    # ---- the shared power gate ----
    def _sweep_lost(self) -> None:
        """Expired hub leases: the job is lost; it goes back to the queue once, the second time it stays lost."""
        if self.gate is None:
            return
        try:
            lost = self.gate.take_lost(GATE_HOLDER)
        except (OSError, TimeoutError):
            return
        for l in lost:
            try:
                tid = int(l.get("job") or 0)
            except (TypeError, ValueError):
                continue
            with self.lock:
                r = self.db.execute("SELECT state, extra FROM agent_tasks WHERE id=?", (tid,)).fetchone()
                if not r or r[0] != "running":
                    continue
                ex = json.loads(r[1] or "{}")
                if ex.get("lost_once"):
                    self.db.execute("UPDATE agent_tasks SET state='lost', updated=? WHERE id=?", (time.time(), tid))
                else:
                    ex["lost_once"] = True
                    self.db.execute("UPDATE agent_tasks SET state='pending', worker=NULL, extra=?, updated=? WHERE id=?",
                                    (json.dumps(ex), time.time(), tid))

    def _renew(self, wid: str, tid=None) -> None:
        if self.gate is None:
            return
        try:
            self.gate.renew(wid, GATE_HOLDER, int(tid) if tid else None)
        except (OSError, TimeoutError, ValueError):
            pass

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
        extra = {k: v for k, v in extra.items() if k not in HUB_ONLY_EXTRA}  # set by the hub, never by a caller
        now = time.time()
        split = self.guard.split(extra)  # the ids files win over anything the caller says
        with self.lock:
            cur = self.db.execute(
                "INSERT INTO agent_tasks (created, updated, type, prompt, want_worker, root, state, extra, lane, split) "
                "VALUES (?,?,?,?,?,?, 'pending', ?, ?, ?)",
                (now, now, t, body["prompt"][:20000], body.get("worker"), int(bool(body.get("root"))),
                 json.dumps(extra)[:50000], lane, split))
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

    @property
    def sc2(self):
        """Scorecard v2 (design 3.9, step 15), read only while the `scorecard_ts` switch is on."""
        if getattr(self, "_sc2", None) is None:
            import scorecard2
            self._sc2 = scorecard2.Scorecard(self.db, self.lock, split_of=self.split_of,
                                             options=lambda k: TEMPLATES.get(k, []) + list(self.hints(k)),
                                             rng=random.Random())
        return self._sc2

    def scorecard(self) -> list[dict]:
        if self.switch("scorecard_ts") == "on":  # pooled cells, train rows only (guard 5)
            return self.sc2.view()
        with self.lock:
            return [dict(r) for r in self.db.execute(
                "SELECT worker, type, model, template, COUNT(*) AS runs, "
                "ROUND(AVG(verified), 3) AS verified_rate, ROUND(AVG(ok), 3) AS ok_rate, "
                "ROUND(AVG(gen_tps), 2) AS gen_tps, ROUND(AVG(seconds), 1) AS seconds, "
                "ROUND(MAX(cpu_c), 1) AS max_cpu_c FROM agent_logs WHERE " + self.train_task_sql() + " "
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
        if self.switch("scorecard_ts") == "on":  # Thompson over at most 2 arms in the phone's pooled cell
            return self.sc2.choose(worker, ttype, model, options)
        with self.lock:
            rows = {r["template"]: r for r in self.db.execute(
                "SELECT template, AVG(verified) AS v, AVG(seconds) AS s, COUNT(*) AS n FROM agent_logs "
                "WHERE worker=? AND type=? AND IFNULL(model,'')=IFNULL(?, '') AND " + self.train_task_sql() +
                " GROUP BY template",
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
                "AVG(seconds) AS seconds FROM agent_logs WHERE " + self.train_task_sql() +
                " GROUP BY worker, type").fetchall()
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

    def switch(self, name: str) -> str:
        import switches
        return self.setting(name, switches.BY_NAME[name].default)

    def switches(self) -> dict:
        import switches
        return {s.name: self.setting(s.name, s.default) for s in switches.REGISTRY}

    def settings(self, body: dict | None = None) -> dict:
        """Every switch of the registry (switches.py; all off, web_mode enforce, on a fresh database), plus
        quiet_hours: "HH-HH" with no practice and overnight_hours: "HH-HH". {"command": "worker.profile on"} works
        too. Admin token only for changes (coordinator)."""
        import switches
        body = dict(body or {})
        if body.get("command"):
            k, v = switches.parse_command(str(body.pop("command")))
            body[k] = v
        todo = []
        for k, v in body.items():
            if k in switches.BY_NAME:
                todo.append((k, switches.validate(k, v)))
            elif k in ("quiet_hours", "overnight_hours"):
                v = str(v).strip().lower()
                if v and not re.fullmatch(r"\d{1,2}-\d{1,2}", v):
                    raise ValueError(f"bad {k}")
                todo.append((k, v))
            else:
                raise ValueError(f"unknown setting {k}")
        with self.lock:
            for k, v in todo:
                self.db.execute("INSERT OR REPLACE INTO hub_settings VALUES (?,?)", (k, v))
        return {**self.switches(), "quiet_hours": self.setting("quiet_hours", ""),
                "overnight_hours": self.setting("overnight_hours", OVERNIGHT_HOURS)}

    def still(self, w: dict, tid) -> dict:
        """Asked by a phone before each step and every few seconds while its model writes: keep going (the task is
        still running here), and cfg's notes it has not seen yet (each note is handed over once)."""
        tid = int(tid or 0)
        with self.lock:
            r = self.db.execute("SELECT state FROM agent_tasks WHERE id=? AND worker=?", (tid, w["id"])).fetchone()
            go = bool(r) and r[0] == "running"
            if go:
                self._renew(w["id"], tid)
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
        """Queue one suite task for each idle, cool, charged phone while nothing real is waiting (at most MAX_BUSY
        busy). Off by default (switch practice). Only cases the laptop grades by code (a known answer) are sent;
        hidden tests are never copied into a practice packet, and held-out or select suite cases are never drawn."""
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
        specs = [(k, sp) for k in ("coding", "reasoning", "multistep") for sp in suite.get(k, [])
                 if isinstance(sp, dict) and "answer" in sp
                 and self.guard.split({"id": sp.get("name"), **{x: sp.get(x) for x in ("split", "set", "held_out")}})
                 == "train"]
        if not specs:
            return []
        for w in workers:
            if len(busy) + len(out) >= self.max_busy:
                break
            if w["id"] in busy or w["id"] in queued or (available and not available(w, now)):
                continue
            if (w.get("batt_level") is not None and w["batt_level"] < 50):
                continue
            kind, sp = specs[int(self.rng() * len(specs)) % len(specs)]
            extra = {"suite": sp["name"], "expect": expect_for(kind, sp)}  # graded here; no hidden tests copied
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
                self._release(w["id"], p["task"])  # the job never went out: its lease goes back at once
        return {}

    def _release(self, wid: str, tid) -> None:
        if self.gate is None:
            return
        try:
            self.gate.release(wid, GATE_HOLDER, int(tid) if tid else None)
        except (OSError, TimeoutError, ValueError):
            pass

    def _next_for(self, w: dict) -> dict:
        now = time.time()
        self._sweep_lost()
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
                # a task claimed more than 15 min ago and never answered goes back to the queue (and its lease too)
                stale = self.db.execute("SELECT id, worker FROM agent_tasks WHERE state='running' AND updated < ?",
                                        (now - 900,)).fetchall()
                self.db.execute("UPDATE agent_tasks SET state='pending', worker=NULL WHERE state='running' "
                                "AND updated < ?", (now - 900,))
                for tid, wid in stale:
                    if wid:
                        self._release(wid, tid)
                return {}
            if self.gate is not None:  # the shared power gate, never waited on: no lease, no job this time
                try:
                    lease, why = self.gate.try_acquire(w["id"], GATE_HOLDER, int(r["id"]))
                except (OSError, TimeoutError):
                    lease, why = None, "gate file"
                if lease is None:
                    return {}
            extra = json.loads(r["extra"] or "{}")
            if self.no_memory(r):  # held-out, select, practice, autoloop, tainted: no pool in or out (guard 4)
                extra["memory_off"] = True
                extra.pop("ctx_mem", None)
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
            lessons = []
            if not extra.get("memory_off") and self.switch("lesson_votes") == "on":  # step 18: lesson.v2 in packets
                lessons = self.lessons_for(r["type"], w.get("model"))
                stored = json.loads(r["extra"] or "{}")
                stored["lessons_sent"] = [ls["id"] for ls in lessons]  # what the job carried: the votes' only source
                self.db.execute("UPDATE agent_tasks SET extra=? WHERE id=?", (json.dumps(stored), r["id"]))
            web = self.lease_web(r, w["id"], now)
            if web:
                extra["web"] = web
            if "+hint" in tpl:  # the phone runs the base template with the teacher's tip added
                extra["hint"] = self.hints(r["type"]).get(tpl, "")
            self.db.execute("UPDATE agent_tasks SET state='running', worker=?, model=?, template=?, updated=? "
                            "WHERE id=?", (w["id"], w.get("model"), tpl, now, r["id"]))
        import switches
        return build_packet({"id": r["id"], "type": r["type"], "prompt": r["prompt"], "template": tpl.split("+")[0],
                             "root": r["root"], "model": w.get("model"), "lane": r["lane"]}, extra,
                            switches.phone_switches(self.switches()), lessons=lessons)

    def lease_web(self, r, phone: str, now: float) -> dict | None:
        """Design step 14: a research or multistep job gets a webgate lease (job id, 128-bit nonce, 15 min) when its
        lane may use the web: worker_web for practice, web_real for real and overnight. Shadow and select jobs never.
        The admin token stays on the laptop; the phone gets only the job id and nonce. No lease, no web: the phone
        refuses research as before."""
        if r["type"] not in WEB_KINDS:
            return None
        lane = r["lane"] or "real"
        gate_lane = {"practice": "practice", "real": "real", "overnight": "real"}.get(lane)
        if gate_lane is None or self.switch("worker_web") != "on":
            return None
        if gate_lane == "real" and self.switch("web_real") != "on":
            return None
        try:
            tok = (WEB_ADMIN_TOKEN.read_text(encoding="utf-8-sig") or "").strip()
        except OSError:
            return None
        if len(tok) < 24:
            return None
        import secrets
        job, nonce = f"t{r['id']}w{secrets.token_urlsafe(6)}", secrets.token_urlsafe(16)  # no digit runs: the privacy gate reads those as phone numbers
        body = json.dumps({"job": job, "phone": phone, "nonce": nonce, "deadline": now + WEB_LEASE_S,
                           "lane": gate_lane, "question": str(r["prompt"])[:500]}).encode()
        req = urllib.request.Request(WEBGATE + "/admin/job", data=body, method="POST",
                                     headers={"Content-Type": "application/json", "Authorization": f"Bearer {tok}"})
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                if not json.loads(resp.read() or b"{}").get("ok"):
                    return None
        except (OSError, ValueError):
            return None
        return {"job": job, "nonce": nonce}

    def lessons_for(self, ttype: str, model) -> list[dict]:
        """lesson.v2 items for a job (design 3.2): not retired, this kind and the phone's model family (or "all"),
        by importance, whole lessons until the kind's token budget (workerprof.pack_lessons); none holding a run of
        a held-out or select prompt or looking personal."""
        import teacher2
        import workerprof
        with self.lock:
            if not self.db.execute("SELECT 1 FROM sqlite_master WHERE name='lessons_v2'").fetchone():
                return []
            kind = teacher2.kind_of(ttype)
            rows = self.db.execute("SELECT doc FROM lessons_v2 WHERE state<>'retired' AND kind=? AND family IN (?, 'all') "
                                   "ORDER BY id", (kind, model_family(model))).fetchall()
        docs = []
        for (doc,) in rows:
            try:
                d = json.loads(doc)
            except ValueError:
                continue
            text = str(d.get("text") or "")
            if not text or len(text) > LESSON_CHARS or self.guard.leaks(text) or looks_personal(text):
                continue
            docs.append({"id": str(d.get("id")), "text": text, "importance": int(d.get("importance") or 0)})
        docs.sort(key=lambda d: -d["importance"])
        return [{"id": d["id"], "text": d["text"]} for d in workerprof.pack_lessons(docs, kind)]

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
            self._release(w["id"], tid)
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
        blocked = self.no_memory(r)  # the hub's record, never the body's own "split"
        if blocked:  # held-out, select, practice, autoloop, tainted: memory and used are dropped (guard 4)
            body = {k: v for k, v in body.items() if k not in ("memory", "used")}
        elif exr.get("ctx_mem"):  # a job part: the pool items it carried were in its prompt, so they were used (H17)
            body = dict(body, used=list(dict.fromkeys(list(body.get("used") or []) + list(exr["ctx_mem"].values()))))
        if self.ctx and ("cached_tokens" in body or "new_prompt_tokens" in body):
            self.ctx.record_tokens(tid, int(body.get("cached_tokens") or 0), int(body.get("new_prompt_tokens") or 0))
        if (not blocked and bool(exr.get("expect") or exr.get("hidden_tests")) and r["state"] not in
                ("cancelled", "preempted") and not f("preempted") and not f("cancelled")
                and str(f("status") or "") not in ("preempted", "memguard")
                and self.switch("lesson_votes") == "on"):  # step 18: lesson.v2 importance from code-checked outcomes
            import teacher2
            teacher2.vote(self.db, self.lock, teacher2.sent_lessons(exr), bool(f("verified")), tid,
                          split_of=self.split_of)
        if self.wm and not blocked:  # into the shared pool (scrubbed again: the deny list is laptop-only), then credit
            # small models never write rules: a phone adds evidence only (verified fixes, patterns, findings;
            # sources and failures it saw); lessons come from the teacher or the laptop's rule book
            mem = [dict(m, ttype=r["type"], state="trial", source=w["id"]) for m in (body.get("memory") or [])
                   if isinstance(m, dict) and m.get("kind") in PHONE_KINDS
                   and (f("verified") or m.get("kind") in ("failed", "source", "question"))]
            with self.lock:
                if mem:
                    self.wm.add(mem, origin=w["id"])
                self.wm.credit(body.get("used") or [], won, fam)
        if self.switch("scorecard_ts") == "on" and now - self._sc2_archived >= SC2_ARCHIVE_S:
            self._sc2_archived = now  # picks move with results: a changed template set becomes a new version (3.9)
            try:
                self.sc2.archive(note="scorecard tick")
            except Exception:
                pass
        self._archive({"task": tid, "worker": w["id"], "type": r["type"], "model": r["model"],
                       "template": r["template"], **{k: v for k, v in body.items() if k != "task"}})
        if self.switch("train_log") == "on":  # step 23: a train_record.v1 (never held-out, select, tainted, personal)
            try:
                import trainlog
                trainlog.from_hub(self, w, r, body)
            except Exception:
                pass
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
