"""Each worker as a thread (cfg, Dec 16 2:07 AM): its tasks, what it is thinking and writing right now, a steer box,
and the test farm's and eval loop's progress on it. Standard library only.

  Live         what every running task has thought and written so far (memory only), and the steers waiting for it
  ask()        the dispatcher's model call, streamed, so Live fills as the worker writes. A steer stops the answer,
               hands the worker what it wrote so far plus cfg's note, and lets it carry on: same task, same id,
               so a job part or a hand-off never notices. Returns the same shape as the call it replaces.
  Feed         lines the test farm and the eval loop post per phone (start, case, answer, thinking, log, done, error),
               kept in the coordinator's SQLite file, and cfg's "stop" or "skip" for a run to pick up between cases
  thread()     one worker's thread: its past tasks with thinking and answer, the running one live, the test lines

The feed carries made-up test data only. A steer is cfg's own words to one worker and goes nowhere else.
"""
from __future__ import annotations

import json
import threading
import time

STEER_MAX = 4          # steers taken by one task; more than that is a new task
KEEP_S = 120           # a finished task's live text stays this long, so the page can show how it ended
FEED_KEEP = 5000       # feed lines kept per worker
KINDS = ("start", "case", "answer", "thinking", "log", "done", "error")
SOURCES = ("farm", "eval", "bake", "together")
SCHEMA = """
CREATE TABLE IF NOT EXISTS device_feed (id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL, worker TEXT NOT NULL, source TEXT,
  run TEXT, kind TEXT, case_id TEXT, text TEXT, n INTEGER, of INTEGER, ok INTEGER, ms INTEGER, model TEXT);
CREATE INDEX IF NOT EXISTS device_feed_w ON device_feed(worker, id);
CREATE TABLE IF NOT EXISTS task_steers (task_id INTEGER, at REAL, worker TEXT, text TEXT, after_chars INTEGER);
"""


class Live:
    def __init__(self, now=time.time):
        self.now, self.lock, self.tasks = now, threading.Lock(), {}

    def start(self, tid: int, worker: str) -> dict:
        e = {"task": tid, "worker": worker, "started": self.now(), "thinking": "", "text": "", "steers": [], "waiting": [],
             "restart": threading.Event(), "done": None}
        with self.lock:
            for k in [k for k, v in self.tasks.items() if v["done"] and self.now() - v["done"] > KEEP_S]:
                del self.tasks[k]
            self.tasks[tid] = e
        return e

    def end(self, tid: int):
        with self.lock:
            if tid in self.tasks:
                self.tasks[tid]["done"] = self.now()

    def of_worker(self, worker: str) -> dict | None:
        """The task this worker is writing now (else the one it just finished)."""
        with self.lock:
            mine = [e for e in self.tasks.values() if e["worker"] == worker]
        running = [e for e in mine if not e["done"]]
        return (running or sorted(mine, key=lambda e: e["done"] or 0)[-1:] or [None])[-1]

    def view(self, e: dict | None, after: int = 0, after_think: int = 0) -> dict | None:
        if e is None:
            return None
        return {"task": e["task"], "seconds": round((e["done"] or self.now()) - e["started"], 1), "running": not e["done"],
                "thinking": e["thinking"][after_think:], "thinking_at": len(e["thinking"]),
                "text": e["text"][after:], "text_at": len(e["text"]), "steers": list(e["steers"]), "waiting": len(e["waiting"])}

    def steer(self, worker: str, text: str) -> int | None:
        """-> the task that will take the steer, or None when the worker is not writing anything."""
        e = self.of_worker(worker)
        if e is None or e["done"] or len(e["steers"]) + len(e["waiting"]) >= STEER_MAX:
            return None
        e["waiting"].append(text)
        e["restart"].set()
        return e["task"]


def ask(streamer, url: str, token, body: dict, timeout: float, e: dict, fit=None, note=None) -> dict:
    """One model call for a task, streamed into its live entry `e`. -> the non-streamed response shape:
    {"choices": [{"message": {"content", "reasoning_content"}, "finish_reason"}], "timings", "usage"}."""
    msgs = list(body.get("messages") or [])
    while True:
        e["restart"].clear()
        e["text"], seen = "", len(e["thinking"])

        def on_reason(s):
            e["thinking"] += s

        def on_text(s):
            e["text"] += s
        info = streamer(url, token, dict(body, messages=fit(msgs) if fit else msgs), on_reason, on_text, e["restart"], timeout) or {}
        if not e["waiting"]:
            break
        said = e["waiting"].pop(0)                      # cfg steered: the worker carries on from what it has, with the note
        e["steers"].append({"at": time.time(), "text": said, "after_chars": len(e["text"])})
        if note:
            note(e["task"], e["worker"], said, len(e["text"]))
        if e["text"].strip():
            msgs.append({"role": "assistant", "content": e["text"]})
        msgs.append({"role": "user", "content": said})
        e["thinking"] = e["thinking"][:seen] + (e["thinking"][seen:] and e["thinking"][seen:] + "\n\n[steered]\n\n")
    timings = {k: v for k, v in info.items() if k != "finish_reason"}
    return {"choices": [{"message": {"content": e["text"], "reasoning_content": e["thinking"] or None},
                         "finish_reason": info.get("finish_reason")}],
            "timings": timings or None, "usage": info.get("usage")}


class Feed:
    def __init__(self, db, lock, now=time.time):
        self.db, self.lock, self.now, self.asks = db, lock, now, {}
        with lock:
            db.executescript(SCHEMA)
            db.commit()

    def add(self, worker: str, lines) -> int:
        rows = []
        for ln in lines if isinstance(lines, list) else [lines]:
            if not isinstance(ln, dict) or ln.get("kind") not in KINDS:
                continue
            num = lambda k: int(ln[k]) if isinstance(ln.get(k), (int, float)) and not isinstance(ln.get(k), bool) else None
            ok = ln.get("ok")
            rows.append((self.now(), worker, ln.get("source") if ln.get("source") in SOURCES else "farm", str(ln.get("run") or "")[:80],
                         ln["kind"], str(ln.get("case") or "")[:80], str(ln.get("text") or "")[:4000], num("n"), num("of"),
                         None if not isinstance(ok, bool) else int(ok), num("ms"), str(ln.get("model") or "")[:80]))
        if rows:
            with self.lock:
                self.db.executemany("INSERT INTO device_feed(at, worker, source, run, kind, case_id, text, n, of, ok, ms, model) "
                                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", rows)
                self.db.execute("DELETE FROM device_feed WHERE worker=? AND id <= (SELECT MAX(id) FROM device_feed WHERE worker=?) - ?",
                                (worker, worker, FEED_KEEP))
                self.db.commit()
        return len(rows)

    def since(self, worker: str, after: int = 0, limit: int = 300) -> list[dict]:
        with self.lock:
            rows = [dict(r) for r in self.db.execute(
                "SELECT * FROM (SELECT * FROM device_feed WHERE worker=? AND id>? ORDER BY id DESC LIMIT ?) ORDER BY id",
                (worker, int(after), int(limit)))]
        for r in rows:
            r["case"] = r.pop("case_id")
            r["ok"] = None if r["ok"] is None else bool(r["ok"])
        return rows

    def testing(self, worker: str, fresh_s: float = 300) -> dict | None:
        """The run this phone is in the middle of: its last start with no done after it, and how far it is."""
        with self.lock:
            last = self.db.execute("SELECT * FROM device_feed WHERE worker=? AND kind IN ('start','done') ORDER BY id DESC LIMIT 1",
                                   (worker,)).fetchone()
            if last is None or last["kind"] == "done":
                return None
            rows = [dict(r) for r in self.db.execute(
                "SELECT id, kind, case_id, text, n, of, ok, at FROM device_feed WHERE worker=? AND id>=? AND kind IN ('start','case','answer','error') ORDER BY id",
                (worker, last["id"]))]
        if self.now() - rows[-1]["at"] > fresh_s:
            return None                                  # a run that went quiet without a "done" is not shown as running
        answers = [r for r in rows if r["kind"] == "answer"]
        cases = [r for r in rows if r["kind"] == "case"]
        cur = cases[-1] if cases and (not answers or cases[-1]["id"] > answers[-1]["id"]) else None
        return {"source": last["source"], "run": last["run"], "model": last["model"], "of": last["of"],
                "done": max([r["n"] for r in rows if r["n"] is not None and r["kind"] == "answer"] + [len(answers)]),
                "passed": sum(1 for r in answers if r["ok"] == 1), "failed": sum(1 for r in answers if r["ok"] == 0),
                "case": cur["case_id"] if cur else None, "asking": (cur["text"] or "")[:200] if cur else None,
                "seconds": round(self.now() - rows[-1]["at"])}

    # cfg's word to a run on one phone, picked up by the runner between cases
    def tell(self, worker: str, what: dict):
        self.asks[worker] = dict(what, at=self.now())

    def take(self, worker: str, run: str = "") -> dict:
        a = self.asks.pop(worker, None)
        if not a or self.now() - a["at"] > 600:
            return {}
        return {k: v for k, v in a.items() if k != "at"}

    def steer_note(self, tid: int, worker: str, text: str, after_chars: int):
        with self.lock:
            self.db.execute("INSERT INTO task_steers VALUES(?,?,?,?,?)", (tid, self.now(), worker, text[:2000], after_chars))
            self.db.commit()


def thread(store, worker: str, live: Live | None, feed: Feed | None, limit: int = 30, prompt_of=None) -> dict:
    """One worker's thread, oldest first: {"tasks": [...], "live": {...} | None, "testing": {...} | None}."""
    with store.lock:
        rows = [dict(r) for r in store.db.execute(
            "SELECT id, created, updated, state, request, worker, want_worker, attempts, result, error FROM tasks "
            "WHERE worker=? OR (want_worker=? AND worker IS NULL) ORDER BY id DESC LIMIT ?", (worker, worker, int(limit)))]
        ids = [r["id"] for r in rows]
        steers = {}
        if ids and feed is not None:
            for s in store.db.execute(f"SELECT task_id, at, text, after_chars FROM task_steers WHERE task_id IN ({','.join('?' * len(ids))}) ORDER BY at", ids):
                steers.setdefault(s["task_id"], []).append({"at": s["at"], "text": s["text"], "after_chars": s["after_chars"]})
    out = []
    for r in reversed(rows):
        req = json.loads(r["request"])
        try:
            res = json.loads(r["result"]) if r["result"] else {}
        except ValueError:
            res = {}
        ask_text = prompt_of(req) if prompt_of else str(req.get("prompt") or "")
        t = (res.get("timings") or {}) if isinstance(res, dict) else {}
        out.append({"task": r["id"], "state": r["state"], "kind": req.get("kind"), "job": req.get("job"),
                    "from": req.get("source") or ("job" if req.get("job") else "geeg"), "at": r["created"], "updated": r["updated"],
                    "ask": ask_text[:6000], "answer": str(res.get("text") or "")[:12000] if r["state"] not in ("queued", "assigned", "running") else "",
                    "thinking": str(res.get("reasoning") or "")[:8000], "error": r["error"] if r["state"] in ("failed", "queued") else None,
                    "seconds": round(r["updated"] - r["created"], 1) if r["state"] not in ("queued", "assigned", "running") else None,
                    "tps": t.get("predicted_per_second"), "steers": steers.get(r["id"], [])})
    return {"tasks": out, "live": live.view(live.of_worker(worker)) if live else None,
            "testing": feed.testing(worker) if feed else None}
