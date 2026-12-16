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

STEER_MAX = 4          # notes one task takes; after that cfg is asked to send a follow-up instead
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
STEER_COLUMNS = ("partial TEXT",)        # added later: the half answer the note stopped


NOTE_WRAP = "A change from cfg while you were writing:\n{notes}\n\nWrite the complete answer again with this change."
TAIL_CHARS = 1500      # of a half answer, kept as the earlier turn when a note comes in; the head goes first when the window is small


class Live:
    def __init__(self, now=time.time):
        self.now, self.lock, self.tasks = now, threading.Lock(), {}

    def start(self, tid: int, worker: str) -> dict:
        """A live entry for one attempt at a task. A retry of the same task keeps the notes it already took."""
        with self.lock:
            old = self.tasks.get(tid)
            e = {"task": tid, "worker": worker, "started": self.now(), "thinking": "", "text": "",
                 "steers": list(old["steers"]) if old else [], "waiting": [], "restart": threading.Event(),
                 "done": None, "closing": False, "cancelled": False, "lock": self.lock}
            for k in [k for k, v in self.tasks.items() if v["done"] and self.now() - v["done"] > KEEP_S]:
                del self.tasks[k]
            self.tasks[tid] = e
        return e

    def end(self, tid: int):
        with self.lock:
            if tid in self.tasks:
                self.tasks[tid]["done"] = self.now()
                self.tasks[tid]["closing"] = True

    def cancel(self, tid: int) -> bool:
        """The task was cancelled (Stop, a hand-off cancel, a deadline): close its stream so the phone stops writing."""
        with self.lock:
            e = self.tasks.get(tid)
            if e is None or e["done"]:
                return False
            e["cancelled"] = e["closing"] = True
            e["restart"].set()
        return True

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

    def steer(self, worker: str, text: str, task: int | None = None) -> tuple[str, int | None]:
        """A note for the task cfg is looking at. -> (outcome, task id):
        ("taken", n)  it will carry on with the note;  ("ended", n)  task n finished before the note arrived;
        ("other", n)  the device is now on task n, not the one named;  ("full", n)  it already took STEER_MAX notes;
        ("idle", None)  the device is writing nothing that can take a note."""
        with self.lock:
            if task is not None:
                e = self.tasks.get(int(task))
                if e is None or e["worker"] != worker:
                    cur = next((x for x in self.tasks.values() if x["worker"] == worker and not x["closing"]), None)
                    return ("other", cur["task"]) if cur else ("idle", None)
            else:
                e = next((x for x in self.tasks.values() if x["worker"] == worker and not x["closing"]), None)
                if e is None:
                    return "idle", None
            if e["closing"]:
                return "ended", e["task"]
            if len(e["steers"]) + len(e["waiting"]) >= STEER_MAX:
                return "full", e["task"]
            e["waiting"].append(text)
            e["restart"].set()
            return "taken", e["task"]


def _turns(msgs: list[dict], partial: str, notes: list[str]) -> list[dict]:
    """The task's own turns, the half answer (its tail) and the notes as one user turn. A note before the first word
    joins the last user turn rather than making two user turns in a row."""
    said = NOTE_WRAP.format(notes="\n".join("- " + n for n in notes))
    out = list(msgs)
    if partial.strip():
        out.append({"role": "assistant", "content": partial[-TAIL_CHARS:]})
        out.append({"role": "user", "content": said})
    elif out and out[-1].get("role") == "user":
        out[-1] = dict(out[-1], content=f"{out[-1].get('content') or ''}\n\n{said}")
    else:
        out.append({"role": "user", "content": said})
    return out


def _fitted(msgs: list[dict], fit, first_user: str) -> list[dict]:
    """Fit to the worker's window without losing the task itself: the head of the half answer goes first, then the
    half answer, and only then does the window's own trimming decide."""
    if not fit:
        return msgs
    keeps = lambda ms: any(m.get("role") == "user" and first_user and first_user in str(m.get("content") or "") for m in ms)
    tries = [msgs]
    if len(msgs) >= 2 and msgs[-2].get("role") == "assistant":
        tries += [msgs[:-2] + [dict(msgs[-2], content=msgs[-2]["content"][-300:]), msgs[-1]], msgs[:-2] + [msgs[-1]]]
    for ms in tries:
        got = fit(ms)
        if keeps(got):
            return got
    return fit(tries[-1])


def ask(streamer, url: str, token, body: dict, timeout: float, e: dict, fit=None, note=None) -> dict:
    """One model call for a task, streamed into its live entry `e`. -> the non-streamed response shape:
    {"choices": [{"message": {"content", "reasoning_content"}, "finish_reason"}], "timings", "usage"}.
    Notes that arrive while it writes stop the answer; every note waiting then goes in as one turn and the worker
    writes the complete answer again with the change. Notes taken on an earlier attempt are sent again on a retry."""
    base = list(body.get("messages") or [])
    first_user = next((str(m.get("content") or "") for m in base if m.get("role") == "user"), "")
    taken = [s["text"] for s in e["steers"]]
    partial = ""
    lock = e.get("lock") or threading.Lock()
    # the server sends a comment line every second, so a note or a stop is seen within a second even before the first word
    body = dict(body, sse_ping_interval=1, return_progress=True)
    while True:
        msgs = _turns(base, partial, taken) if taken else base
        e["text"], seen = "", len(e["thinking"])

        def on_reason(s):
            e["thinking"] += s

        def on_text(s):
            e["text"] += s
        info = streamer(url, token, dict(body, messages=_fitted(msgs, fit, first_user)), on_reason, on_text, e["restart"], timeout) or {}
        with lock:
            notes, e["waiting"] = e["waiting"], []
            if e["cancelled"]:
                raise OSError(f"{e['worker']}: stopped by cfg")
            if not notes:
                e["closing"] = True                     # from here on a note is refused, never silently dropped
                e["restart"].clear()
                break
            e["restart"].clear()
        at = len(e["text"])
        partial = e["text"] if e["text"].strip() else partial
        for said in notes:
            e["steers"].append({"at": time.time(), "text": said, "after_chars": at})
            if note:
                note(e["task"], e["worker"], said, at, partial)
        taken += notes
        e["thinking"] = e["thinking"][:seen] + (e["thinking"][seen:] and e["thinking"][seen:] + "\n\n[steered]\n\n")
    timings = {k: v for k, v in info.items() if k != "finish_reason"}
    return {"choices": [{"message": {"content": e["text"], "reasoning_content": e["thinking"] or None},
                         "finish_reason": info.get("finish_reason")}],
            "timings": timings or None, "usage": info.get("usage")}


def watch_cancels(store, live: Live):
    """Every move of a task to cancelled (Stop on the Workers page, a hand-off cancel, a job part's deadline) also
    closes its stream, so the phone stops writing and is really free. Wraps this store's transition only."""
    inner = store.transition

    def transition(tid, to, *a, **k):
        ok = inner(tid, to, *a, **k)
        if ok and to == "cancelled":
            live.cancel(int(tid))
        return ok
    store.transition = transition
    return store


class Feed:
    def __init__(self, db, lock, now=time.time):
        self.db, self.lock, self.now, self.asks = db, lock, now, {}
        with lock:
            db.executescript(SCHEMA)
            for col in STEER_COLUMNS:
                try:
                    db.execute("ALTER TABLE task_steers ADD COLUMN " + col)
                except Exception:          # already there
                    pass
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

    def steer_note(self, tid: int, worker: str, text: str, after_chars: int, partial: str = ""):
        with self.lock:
            self.db.execute("INSERT INTO task_steers(task_id, at, worker, text, after_chars, partial) VALUES(?,?,?,?,?,?)",
                            (tid, self.now(), worker, text[:2000], after_chars, (partial or "")[:12000]))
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
            for s in store.db.execute(f"SELECT task_id, at, text, after_chars, partial FROM task_steers WHERE task_id IN ({','.join('?' * len(ids))}) ORDER BY at", ids):
                steers.setdefault(s["task_id"], []).append({"at": s["at"], "text": s["text"], "after_chars": s["after_chars"],
                                                           "partial": (s["partial"] or "")[-2000:]})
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
