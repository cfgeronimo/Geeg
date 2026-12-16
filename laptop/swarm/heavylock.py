"""C:\\Geeg\\heavy.lock: one heavy laptop-side job at a time (worker installs, suite runs, benchmarks, local-model
teaching), after the laptop hard-reset three times on 2026-12-16 with several jobs running at once.

    with heavy("swarm suite"):   # waits while another fresh lock exists (under 45 min old), checking every 2 min
        ...
"""
from __future__ import annotations

import contextlib
import json
import os
import time
from pathlib import Path

LOCK = Path(os.environ.get("GEEG_ROOT", r"C:\Geeg")) / "heavy.lock"
STALE_S = 45 * 60


def held() -> bool:
    try:
        return time.time() - LOCK.stat().st_mtime < STALE_S
    except OSError:
        return False


@contextlib.contextmanager
def heavy(what: str, who: str = "swarm thread", wait_s: float = 120, log=print):
    while held():
        log(f"heavy.lock is held ({LOCK.read_text(errors='replace')[:200].strip()}); waiting")
        time.sleep(wait_s)
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    LOCK.write_text(json.dumps({"who": who, "what": what, "start": time.strftime("%Y-%m-%dT%H:%M:%S"),
                                "pid": os.getpid()}))
    try:
        yield
    finally:
        try:
            if json.loads(LOCK.read_text()).get("pid") == os.getpid():
                LOCK.unlink()
        except (OSError, ValueError):
            pass
