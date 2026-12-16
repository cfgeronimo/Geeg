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
}
EXPLORE = 0.1
# Never run every phone flat out: at most MAX_BUSY phones work at once (agent jobs and chat jobs together), and
# while the cap is reached a phone that just finished rests REST_S before its next job, so the work rotates.
MAX_BUSY = int(os.environ.get("GEEG_MAX_BUSY", "5"))
REST_S = float(os.environ.get("GEEG_REST_S", "60"))
LIGHT_REST_S = float(os.environ.get("GEEG_LIGHT_REST_S", "600"))  # "light" duty phones: one job, then 10 min off
ARCHIVE = Path(os.environ.get("GEEG_ARCHIVE", r"D:\Geeg\archive"))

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
"""


# A job reaches a worker phone as a task-scoped packet: the task, one playbook section and task files. Nothing
# personal (memory items, contacts, mail, N30 keys) ever goes to a worker; only these fields pass.
PACKET_EXTRA = ("hidden_tests", "template", "suite", "playbook", "files", "memory", "memory_off", "hint", "check")
MEMORY_KINDS = {"coding": ("fix", "pattern", "failed", "lesson", "note"),
                "research": ("source", "finding", "question", "lesson"),
                "multistep": ("source", "finding", "fix", "pattern", "lesson"),
                "reasoning": ("lesson",)}
PERSONAL_TAGS = {"personal", "private", "contact", "contacts", "mail", "email", "memory", "key", "secret", "n30"}


def is_personal(item) -> bool:
    tags = item.get("tags") if isinstance(item, dict) else None
    return bool(tags) and bool({str(t).lower() for t in tags} & PERSONAL_TAGS)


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
        elif k == "memory_off":
            v = bool(v)
        elif k == "hint":
            v = str(v)[:workmem.MAX_TEXT]
        elif k == "playbook":
            if is_personal(v):
                continue
            v = str(v.get("text", "") if isinstance(v, dict) else v)[:20000]
        x[k] = v
    return {"task": task["id"], "type": task["type"], "prompt": task["prompt"], "template": task["template"],
            "root": bool(task["root"]), "model": task.get("model"), "extra": x}


sys.path.insert(0, str(Path(__file__).resolve().parent / "worker-agent"))
import workmem  # noqa: E402  (shared with the phones)


def deny_names(root: Path = Path(os.environ.get("GEEG_ROOT", r"C:\Geeg"))) -> tuple:
    """Names that must never go into work memory, one per line in C:\\Geeg\\deny_names.txt (laptop only)."""
    f = root / "deny_names.txt"
    return tuple(l.strip() for l in f.read_text(encoding="utf-8").splitlines() if l.strip()) if f.exists() else ()


class AgentHub:
    def __init__(self, db: sqlite3.Connection, lock: threading.RLock, workers=lambda: [],
                 archive: Path | None = ARCHIVE, rng=random.random, other_busy=lambda: set(),
                 max_busy: int = MAX_BUSY, rest_s: float = REST_S, workmem_path=None):
        self.db, self.lock, self.workers, self.archive, self.rng = db, lock, workers, archive, rng
        self.other_busy, self.max_busy, self.rest_s = other_busy, max_busy, rest_s
        self.last_done: dict[str, float] = {}
        # the laptop's combined work memory from all phones (work_memory table in the coordinator's database)
        self.wm = workmem.WorkMemory(workmem_path, deny_names=deny_names()) if workmem_path else None
        with self.lock:
            self.db.executescript(SCHEMA)
            if "extra" not in {r[1] for r in self.db.execute("PRAGMA table_info(agent_tasks)")}:
                self.db.execute("ALTER TABLE agent_tasks ADD COLUMN extra TEXT")

    # ---- auth ----
    def worker_for(self, wid: str, auth_header: str) -> dict | None:
        for w in self.workers():
            if w["id"] == wid and w.get("token") and \
                    hmac.compare_digest(auth_header.encode(), f"Bearer {w['token']}".encode()):
                return w
        return None

    # ---- laptop side ----
    def submit(self, body: dict) -> dict:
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
                "INSERT INTO agent_tasks (created, updated, type, prompt, want_worker, root, state, extra) "
                "VALUES (?,?,?,?,?,?, 'pending', ?)",
                (now, now, t, body["prompt"][:20000], body.get("worker"), int(bool(body.get("root"))),
                 json.dumps(extra)[:50000]))
        return {"id": cur.lastrowid}

    def task(self, tid: int) -> dict | None:
        with self.lock:
            r = self.db.execute("SELECT * FROM agent_tasks WHERE id=?", (tid,)).fetchone()
            logs = [dict(x) for x in self.db.execute(
                "SELECT * FROM agent_logs WHERE task=? ORDER BY id", (tid,))] if r else []
        if not r:
            return None
        d = dict(r)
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
        now = time.time()
        if w.get("cooling") or w.get("battery_flag") or w.get("low_batt") or not self.may_start(w["id"], now):
            return {}
        if w.get("duty") == "light" and now - self.last_done.get(w["id"], 0) < LIGHT_REST_S:
            return {}
        with self.lock:
            r = self.db.execute(
                "SELECT * FROM agent_tasks WHERE state='pending' AND (want_worker IS NULL OR want_worker=?) "
                "ORDER BY (want_worker IS NULL), id LIMIT 1", (w["id"],)).fetchone()
            if not r:
                # a task claimed more than 15 min ago and never answered goes back to the queue
                self.db.execute("UPDATE agent_tasks SET state='pending', worker=NULL WHERE state='running' "
                                "AND updated < ?", (now - 900,))
                return {}
            extra = json.loads(r["extra"] or "{}")
            if self.wm and r["type"] in MEMORY_KINDS and not extra.get("memory_off"):  # what any phone learned
                extra["memory"] = self.wm.search(r["prompt"], MEMORY_KINDS[r["type"]], limit=3, ttype=r["type"])
            tpl = extra.get("template") or self.choose_template(w["id"], r["type"], w.get("model"))
            if extra.get("memory_off"):  # measuring without lessons: no teacher tips either
                tpl = tpl.split("+")[0]
            if "+hint" in tpl:  # the phone runs the base template with the teacher's tip added
                extra["hint"] = self.hints(r["type"]).get(tpl, "")
            self.db.execute("UPDATE agent_tasks SET state='running', worker=?, model=?, template=?, updated=? "
                            "WHERE id=?", (w["id"], w.get("model"), tpl, now, r["id"]))
        return build_packet({"id": r["id"], "type": r["type"], "prompt": r["prompt"], "template": tpl.split("+")[0],
                             "root": r["root"], "model": w.get("model")}, extra)

    def result(self, w: dict, body: dict) -> dict:
        tid = int(body.get("task") or 0)
        now = time.time()
        self.last_done[w["id"]] = now
        with self.lock:
            r = self.db.execute("SELECT * FROM agent_tasks WHERE id=? AND worker=?", (tid, w["id"])).fetchone()
            if not r:
                raise ValueError("not your task")
            f = lambda k, d=None: body.get(k, d)  # noqa: E731
            self.db.execute(
                "INSERT INTO agent_logs (task, worker, type, model, template, tools, prompt_tokens, gen_tokens, "
                "gen_tps, seconds, cpu_c, battery_c, ok, verified, result, at, raw) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (tid, w["id"], r["type"], r["model"], r["template"], json.dumps(f("tools", [])),
                 f("prompt_tokens"), f("gen_tokens"), f("gen_tps"), f("seconds"), f("cpu_c"), f("battery_c"),
                 int(bool(f("ok"))), int(bool(f("verified"))), str(f("result", ""))[:50000], now,
                 json.dumps(body)[:200000]))
            self.db.execute("UPDATE agent_tasks SET state=?, result=?, verified=?, updated=? WHERE id=?",
                            ("done" if f("ok") else "failed", json.dumps({"text": str(f("result", ""))[:50000],
                             "sources": f("sources", []), "files": f("files", [])}),
                             int(bool(f("verified"))), now, tid))
        if self.wm:  # into the shared pool (scrubbed again here: the deny list is laptop-only), then credit
            mem = [dict(m, ttype=r["type"]) for m in (body.get("memory") or []) if isinstance(m, dict)]
            with self.lock:
                if mem:
                    self.wm.add(mem, origin=w["id"])
                self.wm.credit(body.get("used") or [], bool(f("verified")))
        self._archive({"task": tid, "worker": w["id"], "type": r["type"], "model": r["model"],
                       "template": r["template"], **{k: v for k, v in body.items() if k != "task"}})
        return {"stored": tid}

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
        ch["items"] = [i for i in ch["items"] if workmem.scrub([i], self.wm.deny)]  # personal filter on every sync
        return ch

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
