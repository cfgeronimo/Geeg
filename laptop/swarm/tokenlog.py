"""Every model call's token counts, one JSON line each, so test reports can sum them (cfg, Dec 16 3:50 AM:
"token usage should be reported to see how much is being used and for optimization"). Standard library only.

    C:\\Geeg\\logs\\tokens-YYYY-MM-DD.jsonl   (GEEG_TOKEN_LOG folder overrides; a temp folder under tests)
    {"at", "brain": "L1" | "P3" | "helm" | "C1" | "embed" | ..., "model", "prompt", "completion", "cached",
     "seconds", "source", "kind", "task", "case", "level"}

A caller says what the calls are for with `with tokenlog.tag(source="evalloop", case="chat-d01"): ...`; tags nest
and stay with the thread. Counts only: never the text. Logging never fails a call.

    python tokenlog.py sum [--since 2026-12-16T11:00] [--by brain,source]      totals for a report
"""
from __future__ import annotations

import contextlib
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

_tl = threading.local()
_lock = threading.Lock()
TAGS = ("source", "kind", "task", "case", "level", "batch")


def folder() -> Path:
    if os.environ.get("GEEG_TOKEN_LOG"):
        return Path(os.environ["GEEG_TOKEN_LOG"])
    if sys.platform == "win32" and "unittest" not in sys.modules:
        return Path(r"C:\Geeg\logs")
    return Path(tempfile.gettempdir()) / f"geeg-tokens-{os.getpid()}"


@contextlib.contextmanager
def tag(**kw):
    old = dict(getattr(_tl, "tags", {}) or {})
    _tl.tags = {**old, **{k: v for k, v in kw.items() if k in TAGS and v is not None}}
    try:
        yield
    finally:
        _tl.tags = old


def tags() -> dict:
    return dict(getattr(_tl, "tags", {}) or {})


def record(brain: str, model: str | None = None, prompt: int | None = None, completion: int | None = None,
           cached: int | None = None, seconds: float | None = None, **extra):
    try:
        row = {"at": round(time.time(), 2), "brain": str(brain or "?"), "model": model, "prompt": _n(prompt),
               "completion": _n(completion), "cached": _n(cached), "seconds": round(seconds, 2) if isinstance(seconds, (int, float)) else None,
               **tags(), **{k: v for k, v in extra.items() if k in TAGS and v is not None}}
        f = folder()
        f.mkdir(parents=True, exist_ok=True)
        with _lock, (f / time.strftime("tokens-%Y-%m-%d.jsonl")).open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")
    except Exception:          # counting is never a reason for an answer to fail
        pass


def from_timings(brain: str, timings: dict | None, model: str | None = None, seconds: float | None = None):
    """llama-server's own counts: timings.prompt_n (read now), cache_n (taken from cache), predicted_n (written)."""
    t = timings or {}
    if not any(isinstance(t.get(k), (int, float)) for k in ("prompt_n", "predicted_n")):
        return
    record(brain, model, t.get("prompt_n"), t.get("predicted_n"), t.get("cache_n"), seconds)


def from_usage(brain: str, usage: dict | None, model: str | None = None, seconds: float | None = None):
    """OpenAI-style usage (prompt_tokens, completion_tokens) or Claude's (input, output)."""
    u = usage or {}
    p = u.get("prompt_tokens", u.get("input", u.get("input_tokens")))
    c = u.get("completion_tokens", u.get("output", u.get("output_tokens")))
    if p is None and c is None:
        return
    record(brain, model, p, c, None, seconds)


def _n(v):
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def rows(since: float = 0, until: float | None = None) -> list[dict]:
    out, f = [], folder()
    for p in sorted(f.glob("tokens-*.jsonl")) if f.exists() else []:
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get("at", 0) >= since and (until is None or r["at"] <= until):
                out.append(r)
    return out


def total(rs: list[dict], by: tuple[str, ...] = ("brain",)) -> list[dict]:
    """Sums per group, biggest first: {group..., "calls", "prompt", "completion", "cached", "seconds"}."""
    g: dict[tuple, dict] = {}
    for r in rs:
        k = tuple(r.get(b) for b in by)
        x = g.setdefault(k, {**dict(zip(by, k)), "calls": 0, "prompt": 0, "completion": 0, "cached": 0, "seconds": 0.0})
        x["calls"] += 1
        for f in ("prompt", "completion", "cached"):
            x[f] += r.get(f) or 0
        x["seconds"] = round(x["seconds"] + (r.get("seconds") or 0), 1)
    return sorted(g.values(), key=lambda x: -(x["prompt"] + x["completion"]))


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=("sum",))
    ap.add_argument("--since", default="")
    ap.add_argument("--by", default="brain")
    a = ap.parse_args()
    since = time.mktime(time.strptime(a.since, "%Y-%m-%dT%H:%M")) if a.since else 0
    print(json.dumps(total(rows(since), tuple(a.by.split(","))), indent=1))
