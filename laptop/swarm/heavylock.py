"""C:\\Geeg\\heavy.lock: one heavy laptop-side job at a time (worker installs, suite runs, benchmarks, local-model
teaching), after the laptop hard-reset three times on 2026-12-16 with several jobs running at once.

    with heavy("swarm suite"):   # waits while another fresh lock exists (under 45 min old), checking every 2 min
        ...
"""
from __future__ import annotations

import contextlib
import json
import os
import threading
import time
from pathlib import Path

LOCK = Path(os.environ.get("GEEG_ROOT", r"C:\Geeg")) / "heavy.lock"
STALE_S = 45 * 60
WAIT = LOCK.with_name("heavy.wait")
WAIT_STALE_S = 15 * 60
BEAT_S = 4 * 60


def _beat(stop: threading.Event, who: str, every: float = BEAT_S) -> None:
    """Keep a long hold from looking left behind: rewrite "at" (same who, what, pid) every few minutes."""
    while not stop.wait(every):
        try:
            d = json.loads(LOCK.read_text(encoding="utf-8"))
            if d.get("pid") == os.getpid() and d.get("who") == who:
                d["at"] = int(time.time())
                LOCK.write_text(json.dumps(d))
        except (OSError, ValueError, AttributeError):
            pass


@contextlib.contextmanager
def _beating(who: str):
    stop = threading.Event()
    t = threading.Thread(target=_beat, args=(stop, who, BEAT_S), daemon=True)
    t.start()
    try:
        yield
    finally:
        stop.set()
        t.join(10)  # no refresh may land after the lock is given back


def others_waiting(who: str) -> bool:
    """Someone else wrote a fresh heavy.wait: a free lock is theirs first."""
    try:
        d = json.loads(WAIT.read_text(encoding="utf-8"))
        return d.get("who") != who and time.time() - float(d.get("at") or 0) < WAIT_STALE_S
    except (OSError, ValueError, TypeError):
        return False


def held() -> bool:
    """A lock younger than 45 minutes (by its "at" field, else the file time) is held."""
    try:
        try:
            at = float(json.loads(LOCK.read_text(encoding="utf-8")).get("at"))
        except (ValueError, TypeError, AttributeError):
            at = LOCK.stat().st_mtime
        return time.time() - at < STALE_S
    except OSError:
        return False


@contextlib.contextmanager
def heavy(what: str, who: str = "swarm-thread", wait_s: float = 120, log=print):
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    try:  # already ours (a laptop rerun inside a farm run): no second take, no deadlock
        if json.loads(LOCK.read_text()).get("pid") == os.getpid():
            yield
            return
    except (OSError, ValueError, AttributeError):
        pass
    waited = False
    while held() or others_waiting(who):
        if not others_waiting(who):  # say we're next (refreshed each check, ignored by others after 15 min)
            WAIT.write_text(json.dumps({"who": who, "what": what, "at": int(time.time())}))
            waited = True
        log("heavy.lock is held or another job is waiting; waiting")
        time.sleep(wait_s)
    if waited:
        try:
            if json.loads(WAIT.read_text()).get("who") == who:
                WAIT.unlink()
        except (OSError, ValueError):
            pass
    # the laptop app's format (80d51ba): {"who", "what", "at": unix seconds}
    LOCK.write_text(json.dumps({"who": who, "what": what, "at": int(time.time()), "pid": os.getpid()}))
    try:
        with _beating(who):
            yield
    finally:
        try:
            d = json.loads(LOCK.read_text())
            if d.get("pid") == os.getpid() and d.get("who") == who:
                LOCK.unlink()
        except (OSError, ValueError):
            pass


@contextlib.contextmanager
def try_heavy(what: str, who: str = "swarm-thread"):
    """Take the lock only if it is free right now; yields True if taken (released after), else False."""
    if held():
        yield False
        return
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    LOCK.write_text(json.dumps({"who": who, "what": what, "at": int(time.time()), "pid": os.getpid()}))
    try:
        with _beating(who):
            yield True
    finally:
        try:
            d = json.loads(LOCK.read_text())
            if d.get("pid") == os.getpid() and d.get("who") == who:
                LOCK.unlink()
        except (OSError, ValueError):
            pass
