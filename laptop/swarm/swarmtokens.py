"""Swarm token counts into the laptop's daily token log (tokenlog.py, laptop cbb9123): one line per model call,
counts only, never text. Brains P1..P8 (phones) and L1 (the laptop 9B via /handoff); sources "eval", "swarm" (job
parts), "agent" (phone agent tasks) and "bake".

    py swarmtokens.py eval --run RUN       append evalbrain's token lines for a judged run (once per run)
    py swarmtokens.py undo --run RUN       take that run's lines out again (the day files are rewritten)
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import tokenlog

HERE = Path(__file__).resolve().parent
KEEP = ("brain", "model", "prompt", "completion", "cached", "seconds", "source", "kind", "task", "case", "level",
        "batch", "run", "estimated")


def _n(v):
    try:
        return int(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def write(row: dict) -> None:
    """One line, in tokenlog's file and format, keeping run/estimated (which tokenlog.record would drop)."""
    try:
        line = {"at": round(float(row.get("at") or time.time()), 2), **{k: row[k] for k in KEEP if k in row}}
        for k in ("prompt", "completion", "cached"):
            if k in line:
                line[k] = _n(line[k])
        f = tokenlog.folder()
        f.mkdir(parents=True, exist_ok=True)
        with tokenlog._lock, (f / time.strftime("tokens-%Y-%m-%d.jsonl", time.localtime(line["at"]))).open(
                "a", encoding="utf-8") as fh:
            fh.write(json.dumps(line) + "\n")
    except Exception:  # counting never fails the work
        pass


def call(brain: str, source: str, task, timings: dict | None = None, usage: dict | None = None,
         seconds: float | None = None, model: str | None = None, **kw) -> None:
    """One model call from llama-server's timings (prompt_n read, cache_n reused, predicted_n written) or an
    OpenAI-style usage block."""
    t, u = timings or {}, usage or {}
    p = t.get("prompt_n") if t.get("prompt_n") is not None else u.get("prompt_tokens")
    c = t.get("predicted_n") if t.get("predicted_n") is not None else u.get("completion_tokens")
    if p is None and c is None:
        return
    cached = t.get("cache_n")
    if cached is None:
        cached = (u.get("prompt_tokens_details") or {}).get("cached_tokens")
    write({"brain": brain, "model": model, "prompt": p, "completion": c, "cached": cached,
           "seconds": round(seconds, 2) if isinstance(seconds, (int, float)) else None, "source": source,
           "task": str(task) if task is not None else None, **{k: v for k, v in kw.items() if k in KEEP}})


def _days() -> list[Path]:
    return sorted(tokenlog.folder().glob("tokens-*.jsonl"))


def has_run(run: str) -> bool:
    for p in _days():
        for l in p.read_text(encoding="utf-8").splitlines():
            if f'"run": "{run}"' in l and '"source": "eval"' in l:
                return True
    return False


def eval_run(run: str, lines: list[dict] | None = None) -> int:
    if has_run(run):
        return 0
    if lines is None:
        import evalbrain
        lines = evalbrain.token_lines(evalbrain.ROOT, run)
    for r in lines:
        write(dict(r, run=run))
    return len(lines)


def undo(run: str) -> int:
    gone = 0
    for p in _days():
        keep = []
        for l in p.read_text(encoding="utf-8").splitlines():
            try:
                d = json.loads(l)
            except ValueError:
                keep.append(l)
                continue
            if d.get("run") == run and d.get("source") == "eval":
                gone += 1
            else:
                keep.append(l)
        with tokenlog._lock:
            p.write_text("".join(x + "\n" for x in keep), encoding="utf-8")
    return gone


if __name__ == "__main__":
    cmd, run = sys.argv[1], sys.argv[sys.argv.index("--run") + 1]
    print({"eval": eval_run, "undo": undo}[cmd](run))
