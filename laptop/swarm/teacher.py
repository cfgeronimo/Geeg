r"""The teacher: a stronger model on the laptop reads the phones' failed or slow jobs and writes short lessons into the
shared lesson pool (work memory), plus prompt tips the scorecard tries like any other template.

The phones never call the teacher or Claude: they only read lessons from the pool, so what they learn stays when the
teacher is off. Only work packets reach the teacher (task, the phone's attempt, errors, test output: no personal data).
Guards (design 3.8, guard 1): waiting() and packet() refuse any held-out or select job (the hub's own record and the
bank's ids files decide, never a result body), and a packet holding a 30-character run of a held-out prompt is refused.
The privacy gate (privacy.gate) runs on every message list before it leaves for Claude or the laptop model; a job it
refuses is marked done with no lessons and never sent.

  TEACHER=claude  (default) Claude through the laptop app's /helm/complete route on cfg's plan, at most
                  TEACHER_DAILY_CAP calls a day; when Claude is off, resting or capped it falls back to the local
                  model only if it can take C:\Geeg\heavy.lock, else the job waits (TEACHER_FALLBACK=none: never)
  TEACHER=local   the laptop's own model, only through the laptop app's gated queue (POST /handoff on :8770)
  TEACHER=off     no teacher; lessons already in the pool keep working

  py teacher.py run [N]     teach up to N waiting jobs now (the coordinator also does this every 2 minutes)
  py teacher.py status
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

MODE = os.environ.get("TEACHER", "off").lower()  # off until told (GPU power-cap check first)
# Claude only. The laptop's own model is never called straight on its port (laptop load rule, 2026-12-16: the
# laptop cut out while its model answered a direct request); until the laptop app offers a gated route,
# "local" is unavailable and the job waits for a later pass. TEACHER_FALLBACK=local only tries that route.
FALLBACK = os.environ.get("TEACHER_FALLBACK", "none").lower()
DAILY_CAP = int(os.environ.get("TEACHER_DAILY_CAP", "200"))
HELM_URL = os.environ.get("TEACHER_HELM_URL", "http://127.0.0.1:8770/helm/complete")
# the laptop app's single gate to its model: one answer at a time, waits while heavy.lock is held elsewhere
HANDOFF_URL = os.environ.get("TEACHER_HANDOFF_URL", "http://127.0.0.1:8770/handoff")
LOCAL_WAIT_S = float(os.environ.get("TEACHER_LOCAL_WAIT_S", "600"))  # then the lesson waits for a later pass
LAPTOP_CONF = Path(os.environ.get("GEEG_ROOT", r"C:\Geeg")) / "laptop.json"
SLOW_S = 300            # a job slower than this is worth a look even if it passed
PER_PASS = 2            # jobs taught per pass, one call at a time
MAX_HINTS = 2           # prompt tips per task type the scorecard tries at once

SCHEMA = """
CREATE TABLE IF NOT EXISTS teacher_done (task INTEGER PRIMARY KEY, at REAL, model TEXT, lessons INTEGER, note TEXT);
CREATE TABLE IF NOT EXISTS teacher_calls (day TEXT PRIMARY KEY, n INTEGER);
CREATE TABLE IF NOT EXISTS template_hints (id INTEGER PRIMARY KEY AUTOINCREMENT, ttype TEXT, text TEXT,
  model TEXT, task INTEGER, at REAL, active INTEGER DEFAULT 1);
"""

SYSTEM = ("You coach a small AI model (2-4B parameters, on a phone) that does coding, research and reasoning jobs. "
          "You see one job it failed or did slowly: the task, its attempt, the errors and the test output. "
          "Write what would help it pass this KIND of job next time, not just this one. Reply with JSON only: "
          '{"lessons": ["...", "..."], "hint": "..."}. 1 to 3 lessons, each one or two plain sentences, '
          "under 300 characters, concrete (a rule, a pitfall, a working pattern). "
          '"hint" is one sentence to add to the model\'s instructions for this kind of job, or "" if none.')


def _helm_token() -> str:
    try:
        c = json.loads(LAPTOP_CONF.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    return str(c.get("token") or c.get("swarm_token") or "")


class Unavailable(Exception):
    pass


class Refused(ValueError):
    """This job must never reach the teacher (held-out, select, or personal)."""


class Teacher:
    """Pluggable: `backends` is tried in order; claude falls back to local."""

    def __init__(self, db, lock, mode: str = MODE, post=None, cap: int = DAILY_CAP, fallback: str = FALLBACK,
                 get=None, wait_s: float = LOCAL_WAIT_S, clock=time.time, guard=None):
        self.db, self.lock, self.mode, self.cap, self.fallback = db, lock, mode, cap, fallback
        self._guard = guard
        self.post, self.get = post or _post, get or _get
        self.wait_s, self.clock = wait_s, clock
        with self.lock:
            self.db.executescript(SCHEMA)

    @property
    def guard(self):
        if self._guard is None:
            import agent_hub
            from split import heldout
            self._guard = heldout.Guard(agent_hub.BANK)
        return self._guard

    def split_of(self, t: dict) -> str:
        """The hub's own record: the stored split and the task's extra (case id, marks) against the ids files."""
        try:
            ex = json.loads(t.get("extra") or "{}") if isinstance(t.get("extra"), str) else (t.get("extra") or {})
        except ValueError:
            ex = {}
        now = self.guard.split(ex if isinstance(ex, dict) else {})
        for sp in ("heldout", "select"):
            if sp in (now, t.get("split")):
                return sp
        return "train"

    # ---- backends ----
    def calls_today(self) -> int:
        with self.lock:
            r = self.db.execute("SELECT n FROM teacher_calls WHERE day=?", (_dt.date.today().isoformat(),)).fetchone()
        return r[0] if r else 0

    def _count_call(self) -> None:
        with self.lock:
            self.db.execute("INSERT INTO teacher_calls VALUES (?,1) ON CONFLICT(day) DO UPDATE SET n=n+1",
                            (_dt.date.today().isoformat(),))

    def claude(self, messages: list[dict]) -> tuple[str, str]:
        if self.calls_today() >= self.cap:
            raise Unavailable("daily cap reached")
        tok = _helm_token()
        if not tok:
            raise Unavailable("no laptop app token")
        import privacy
        try:  # the last check before text leaves for Claude
            privacy.gate(messages, "teacher/claude", "teacher")
        except privacy.Refused as e:
            raise Unavailable("privacy gate") from e
        code, body = self.post(HELM_URL, {"caller": "teacher", "messages": messages, "max_tokens": 600,
                                          "effort": "low", "daily_cap": self.cap}, tok)
        if code != 200:
            raise Unavailable(f"helm {code}")  # 429 capped/plan busy, 503 off/resting, 502 error, 404 not deployed
        self._count_call()
        return body.get("text", ""), "claude:" + str(body.get("model") or "opus")

    def local(self, messages: list[dict]) -> tuple[str, str]:
        """The laptop model through the laptop app's queue (never its own port): one request at a time, the
        privacy gate on the text first, the daily cap as for Claude, a total wait limit (then: queued for later).
        No heavy.lock here: the queue itself waits while another program holds it."""
        if self.calls_today() >= self.cap:
            raise Unavailable("daily cap reached")
        tok = _helm_token()
        if not tok:
            raise Unavailable("no laptop app token")
        import privacy
        if privacy.screen(json.dumps(messages)):
            raise Unavailable("privacy gate")
        t0 = self.clock()
        code, body = self.post(HANDOFF_URL, {"messages": messages, "worker": "L1", "kind": "QUICK_ANSWER",
                                             "max_tokens": 300, "source": "teacher"}, tok)
        if code != 201 or not body.get("id"):
            raise Unavailable(f"handoff {code}")
        self._count_call()
        hid, state = str(body["id"]), str(body.get("state") or "")
        while not body.get("final"):
            if self.clock() - t0 > self.wait_s:
                raise Unavailable("laptop model: wait limit, queued for later")
            code, got = self.get(f"{HANDOFF_URL}/{urllib.parse.quote(hid)}?"
                                 + urllib.parse.urlencode({"since": state, "wait": 25}), tok)
            if code != 200:
                raise Unavailable(f"handoff {code}")
            body, state = got, str(got.get("state") or state)
        if body.get("error") or not body.get("text"):
            raise Unavailable(f"laptop model: {str(body.get('error') or 'no answer')[:80]}")
        return body["text"], "local:" + str(body.get("model") or "laptop")

    def ask(self, messages: list[dict]) -> tuple[str, str]:
        order = {"claude": (self.claude,) + ((self.local,) if self.fallback == "local" else ()),
                 "local": (self.local,)}.get(self.mode, ())
        err = "teacher off"
        for b in order:
            try:
                return b(messages)
            except Unavailable as e:
                err = str(e)
        raise Unavailable(err)

    # ---- jobs ----
    def waiting(self, limit: int = PER_PASS) -> list[dict]:
        """Finished jobs not yet taught that failed, weren't verified, or were slow."""
        with self.lock:
            cols = {r[1] for r in self.db.execute("PRAGMA table_info(agent_tasks)")}
            rows = self.db.execute(
                "SELECT t.id, t.type, t.prompt, t.template, t.worker, t.model, t.result, t.extra, t.verified, "
                + ("t.split, " if "split" in cols else "NULL AS split, ") +
                "(SELECT MAX(seconds) FROM agent_logs l WHERE l.task=t.id) AS seconds FROM agent_tasks t "
                "WHERE t.state IN ('done','failed') AND t.id NOT IN (SELECT task FROM teacher_done) "
                "AND t.type IN ('coding','research','multistep','reasoning') ORDER BY t.id DESC LIMIT 200").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            if self.split_of(d) != "train":  # guard 1: held-out and select jobs never reach the teacher
                continue
            res = d.get("result") or ""
            if "agent error" in res and ("Connection refused" in res or "HTTPError 400" in res):
                continue  # the phone's server was down or overloaded: nothing about the task to learn
            if not d["verified"] or (d["seconds"] or 0) > SLOW_S:
                out.append(d)
            if len(out) >= limit:
                break
        return out

    def packet(self, t: dict) -> str:
        """Work only: the task, the phone's attempt and what the tests said. Refuses held-out and select jobs."""
        if self.split_of(t) != "train":
            raise Refused(f"task {t.get('id')}: {self.split_of(t)} job, never sent to the teacher")
        res = json.loads(t["result"] or "{}") if (t["result"] or "").startswith("{") else {"text": t["result"] or ""}
        code = next((f.get("text", "") for f in res.get("files") or [] if f.get("name") == "main.py"), "")
        hidden = (json.loads(t["extra"] or "{}") or {}).get("hidden_tests", "")
        parts = [f"Job type: {t['type']} (template {t['template']}), "
                 f"{'passed but slow' if t['verified'] else 'FAILED'} ({t['seconds'] or '?'} s)",
                 f"Task:\n{t['prompt'][:1500]}"]
        if code:
            parts.append(f"Its code:\n{code[:2500]}")
        parts.append(f"Output / errors:\n{str(res.get('text', ''))[-2000:]}")
        if hidden:
            parts.append(f"Hidden tests it had to pass:\n{hidden[:800]}")
        out = "\n\n".join(parts)
        if self.guard.leaks(out):
            raise Refused(f"task {t.get('id')}: holds a run of a held-out or select prompt")
        return out

    def teach(self, t: dict, wm) -> dict:
        import agent_hub
        import privacy
        try:
            msgs = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": self.packet(t)}]
            why = privacy.screen(msgs)
            if why:
                raise Refused(f"privacy gate ({why})")
        except Refused as e:  # never sent; marked done so it is not tried again
            with self.lock:
                self.db.execute("INSERT OR REPLACE INTO teacher_done VALUES (?,?,?,?,?)",
                                (t["id"], time.time(), "refused", 0, str(e)[:300]))
            return {"task": t["id"], "refused": str(e)[:200]}
        text, model = self.ask(msgs)
        m = re.search(r"\{.*\}", text, re.S)
        try:
            got = json.loads(m.group(0)) if m else {}
        except ValueError:
            got = {}
        lessons = [str(x)[:600] for x in (got.get("lessons") or []) if str(x).strip()][:3]
        topic = t["prompt"][:150]
        items = [{"kind": "lesson", "ttype": t["type"], "topic": topic, "text": x, "evidence": f"task {t['id']}"}
                 for x in lessons]
        with self.lock:
            n = wm.add(items, origin="teacher:" + model) if wm else 0
            hint = str(got.get("hint") or "").strip()[:300]
            if hint and t["type"] in agent_hub.TEMPLATES:
                self.db.execute("INSERT INTO template_hints (ttype, text, model, task, at) VALUES (?,?,?,?,?)",
                                (t["type"], hint, model, t["id"], time.time()))
                self.db.execute("UPDATE template_hints SET active=0 WHERE ttype=? AND id NOT IN (SELECT id FROM "
                                "template_hints WHERE ttype=? ORDER BY id DESC LIMIT ?)", (t["type"], t["type"], MAX_HINTS))
            self.db.execute("INSERT OR REPLACE INTO teacher_done VALUES (?,?,?,?,?)",
                            (t["id"], time.time(), model, n, (hint or "")[:300]))
        if hint and t["type"] in agent_hub.TEMPLATES:  # a new template set: archived so rollback can undo it (3.9)
            import scorecard2
            scorecard2.archive_change(self.db, self.lock, f"teacher hint (task {t['id']})", split_of=self.split_of)
        return {"task": t["id"], "model": model, "lessons": n, "hint": bool(hint)}

    def run_once(self, wm, limit: int = PER_PASS) -> list[dict]:
        if self.mode == "off":
            return []
        out = []
        for t in self.waiting(limit):  # one call at a time, never parallel
            try:
                out.append(self.teach(t, wm))
            except Unavailable as e:
                out.append({"task": t["id"], "error": str(e)})
                break
        return out

    def status(self) -> dict:
        with self.lock:
            done = self.db.execute("SELECT COUNT(*), IFNULL(SUM(lessons),0) FROM teacher_done").fetchone()
            hints = [dict(r) for r in self.db.execute(
                "SELECT id, ttype, text, model FROM template_hints WHERE active=1")]
        return {"mode": self.mode, "calls_today": self.calls_today(), "cap": self.cap,
                "jobs_taught": done[0], "lessons": done[1], "hints": hints}


def _post(url: str, body: dict, token: str | None, timeout: float = 180) -> tuple[int, dict]:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, {}
    except (urllib.error.URLError, OSError, ValueError):
        return 599, {}  # not reachable


def _get(url: str, token: str | None, timeout: float = 40) -> tuple[int, dict]:
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"} if token else {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, {}
    except (urllib.error.URLError, OSError, ValueError):
        return 599, {}


def main() -> int:
    import sqlite3
    import threading
    sys.path.insert(0, str(Path(__file__).resolve().parent / "worker-agent"))
    import workmem
    path = os.environ.get("GEEG_SWARM_DB") or str(Path(os.environ.get("GEEG_ROOT", r"C:\Geeg")) / "swarm.db")
    db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
    db.row_factory = sqlite3.Row
    t = Teacher(db, threading.RLock())
    if sys.argv[1:2] == ["run"]:
        wm = workmem.WorkMemory(path)
        print(json.dumps(t.run_once(wm, int(sys.argv[2]) if len(sys.argv) > 2 else PER_PASS), indent=2))
        wm.close()
    else:
        print(json.dumps(t.status(), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
