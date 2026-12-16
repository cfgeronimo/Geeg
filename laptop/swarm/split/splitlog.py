"""Swarm split: the per-job log (design section 11, layer 10).

    log = JobLog(r"D:\\Geeg\\jobs\\j-0042", "j-0042", outbox=r"C:\\Geeg\\discord\\outbox.jsonl")
    log.event("result", step="s3", step_kind="draft", device="P3", ok=True, seconds=28.2, answer="...")
    log.tokens("P3", 610, 290)

job.jsonl (one JSON line per event: card, plan, plan check, step start, result, check, vote, retry, reroute,
merge, deliver) stays on the laptop, so step text and answers may go in it.

Discord is different: discord_line() builds a short line from safe fields only (device, step kind, step id,
status, seconds, score), never step text, answers or the goal: "P3 draft s3 pass 28 s". With an outbox path, each
such line is appended there as {"channel": device or "swarm", "text": line} for the existing Discord hub.

Token totals are kept per source (N30, L1, P1..P8, cloud, paid); "helm" (Opus) stays in its own column. Writing
never fails a job.
"""
from __future__ import annotations

import json
import math
import re
import threading
import time
from pathlib import Path

from . import contract

LOG_NAME = "job.jsonl"
STEP_KINDS = ("start", "result", "check", "vote", "retry", "reroute", "step")        # one line to the device
JOB_KINDS = ("job", "plan", "merge", "deliver", "fallback", "done")               # one line to the swarm channel
STATUS = ("pass", "fail", "retry", "unsure", "done", "more", "start", "timeout", "error", "skip", "red-flag",
          "fallback", "ok", "solo", "split")
DEVICE = re.compile(r"[A-Z]\d{1,2}|N30|helm|code|laptop|cloud|paid|deepseek|fake\d*")
STEP_ID = re.compile(r"s\d{1,2}")
JOB_ID = re.compile(r"j-[A-Za-z0-9_-]{1,24}|job")


def _safe(x, rx) -> str:
    """A token that can only be a device id, step id, step kind or job id: anything else is dropped."""
    s = str(x if x is not None else "")
    return s if rx.fullmatch(s) else ""


def _kind(x) -> str:
    return str(x) if str(x) in contract.KINDS else ""


def _status(ev: dict) -> str:
    for k in ("status", "verdict", "state"):
        v = str(ev.get(k) or "").lower()
        if v in STATUS:
            return v
    if isinstance(ev.get("ok"), bool):
        return "pass" if ev["ok"] else "fail"
    return ""


def _num(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _int(x) -> int:
    try:
        return int(x or 0)
    except (TypeError, ValueError, OverflowError):
        return 0


def discord_line(ev: dict) -> str:
    """A short line for Discord, or "" when the event is not posted. Built only from whitelisted fields."""
    kind = str(ev.get("kind") or "")
    secs = ev.get("seconds")
    tail = f"{round(float(secs)):d} s" if _num(secs) else ""
    if kind in STEP_KINDS and _safe(ev.get("device"), DEVICE):
        bits = [_safe(ev.get("device"), DEVICE), _kind(ev.get("step_kind")), _safe(ev.get("step"), STEP_ID),
                _status(ev) or (kind if kind != "result" else ""), tail]
    elif kind in JOB_KINDS:
        sc = ev.get("score")
        bits = ["job", _safe(ev.get("job"), JOB_ID), kind, _status(ev),
                f"score {float(sc):.2f}" if _num(sc) else "",
                f"{ev['steps']} step{'' if ev['steps'] == 1 else 's'}" if isinstance(ev.get("steps"), int) else "", tail]
    else:
        return ""
    return " ".join(b for b in bits if b)


def load(job_dir) -> list[dict]:
    """Every event of a job, in order (for resume). Bad lines are skipped."""
    f = Path(job_dir) / LOG_NAME
    out = []
    try:
        lines = f.read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for line in lines:
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if isinstance(d, dict):
            out.append(d)
    return out


class JobLog:
    def __init__(self, job_dir, job_id: str, clock=time.time, outbox=None):
        self.dir, self.job, self.clock = Path(job_dir), str(job_id), clock
        self.outbox = Path(outbox) if outbox else None
        self.path = self.dir / LOG_NAME
        self._lock = threading.Lock()
        self.totals: dict[str, dict[str, int]] = {}
        for ev in load(self.dir):                         # a resumed job keeps its token counts
            if ev.get("kind") == "tokens":
                self._add(ev.get("source"), ev.get("tin"), ev.get("tout"))

    load = staticmethod(load)

    def _append(self, path: Path, row: dict) -> None:
        try:
            with self._lock:
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("a", encoding="utf-8", newline="\n") as fh:
                    fh.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
        except (OSError, ValueError, TypeError):           # disk trouble or an odd field: never fail the job
            pass

    def event(self, kind: str, **fields) -> dict:
        """Append one event; also post its Discord line to the outbox when there is one."""
        ev = {"at": round(float(self.clock()), 3), "job": self.job, "kind": kind, **fields}
        self._append(self.path, ev)
        if self.outbox is not None:
            line = discord_line(ev)
            if line:
                dev = _safe(ev.get("device"), DEVICE) if kind in STEP_KINDS else ""
                self._append(self.outbox, {"channel": dev or "swarm", "text": line})
        return ev

    def _add(self, source, tin, tout) -> None:
        t = self.totals.setdefault(str(source or "?"), {"in": 0, "out": 0, "calls": 0})
        t["in"] += _int(tin)
        t["out"] += _int(tout)
        t["calls"] += 1

    def tokens(self, source: str, tin: int, tout: int) -> None:
        self._add(source, tin, tout)
        self.event("tokens", source=str(source), tin=_int(tin), tout=_int(tout))

    def summary(self) -> dict:
        evs = load(self.dir)
        steps: dict[str, str] = {}
        kinds: dict[str, int] = {}
        for ev in evs:
            kinds[ev.get("kind", "?")] = kinds.get(ev.get("kind", "?"), 0) + 1
            if ev.get("step") and _status(ev):
                steps[str(ev["step"])] = _status(ev)
        swarm = {k: v for k, v in self.totals.items() if k != "helm"}
        ats = [e["at"] for e in evs if isinstance(e.get("at"), (int, float))]
        return {"job": self.job, "events": len(evs), "kinds": kinds, "steps": steps,
                "tokens": swarm, "tokens_in": sum(v["in"] for v in swarm.values()),
                "tokens_out": sum(v["out"] for v in swarm.values()),
                "helm": dict(self.totals.get("helm") or {"in": 0, "out": 0, "calls": 0}),
                "seconds": round(max(ats) - min(ats), 2) if ats else 0.0}
