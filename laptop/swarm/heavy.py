"""One heavy job on the laptop at a time (the laptop load rule).

This laptop shuts off when heavy things overlap, so every session and the app itself take turns through one file,
C:\\Geeg\\heavy.lock: {"who", "what", "at"}. A lock older than 45 minutes is taken as left behind by a crash.
Heavy: a build, an install, a benchmark, a swarm job, a model load, picture work, the nightly reflection.
"""
from __future__ import annotations

import ctypes
import json
import os
import sys
import time
from pathlib import Path

STALE_S = 45 * 60
MIN_FREE_GB = 2.0
ME = "laptop app"


def path() -> Path:
    if os.environ.get("GEEG_HEAVY_LOCK"):
        return Path(os.environ["GEEG_HEAVY_LOCK"])
    if sys.platform == "win32" and "unittest" not in sys.modules:      # a test run never touches the real lock
        return Path(r"C:\Geeg\heavy.lock")
    import tempfile
    return Path(tempfile.gettempdir()) / f"geeg-heavy-{os.getpid()}.lock"      # tests and other systems: one per process


def holder(now: float | None = None, p: Path | None = None) -> dict | None:
    """Who holds the lock now, or None (free, unreadable or stale)."""
    p = p or path()
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        at = float(d.get("at") or p.stat().st_mtime)
    except (OSError, ValueError, TypeError):
        try:
            at, d = p.stat().st_mtime, {"who": "unknown", "what": "unknown"}      # another tool's lock in its own format
        except OSError:
            return None
    if (now or time.time()) - at > STALE_S:
        return None
    return {"who": str(d.get("who") or "unknown"), "what": str(d.get("what") or ""), "at": at}


WAIT_STALE_S = 15 * 60


def waiter(who: str = ME, now: float | None = None, p: Path | None = None) -> dict | None:
    """Another session that has asked for the next turn (it wrote heavy.wait beside the lock), or None."""
    w = (p or path()).with_suffix(".wait")
    try:
        d = json.loads(w.read_text(encoding="utf-8"))
        at = float(d.get("at") or w.stat().st_mtime)
    except (OSError, ValueError, TypeError):
        try:
            at, d = w.stat().st_mtime, {"who": "unknown", "what": ""}
        except OSError:
            return None
    if (now or time.time()) - at > WAIT_STALE_S or d.get("who") == who:
        return None
    return {"who": str(d.get("who") or "unknown"), "what": str(d.get("what") or ""), "at": at}


def take(what: str, who: str = ME, now: float | None = None, p: Path | None = None) -> bool:
    """True when the lock is now ours (taken, or already ours and refreshed). A free lock is left for a session
    that is waiting for it: installs and deploys come before the app's own benchmarks, jobs and indexing."""
    p, now = p or path(), now or time.time()
    h = holder(now, p)
    if h and h["who"] != who:
        return False
    if h is None and waiter(who, now, p):
        return False
    body = json.dumps({"who": who, "what": what, "at": now, "when": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now))})
    try:
        if h is None:
            try:
                p.unlink()                       # a stale or broken lock
            except OSError:
                pass
            fd = os.open(str(p), os.O_CREAT | os.O_EXCL | os.O_WRONLY)      # two takers at once: only one creates it
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(body)
            _event(f"heavy lock taken by {who}: {what}")
        else:
            p.write_text(body, encoding="utf-8")
        return True
    except OSError:
        return False


def release(who: str = ME, p: Path | None = None) -> bool:
    p = p or path()
    h = holder(p=p)
    if h and h["who"] != who:
        return False
    try:
        p.unlink()
        _event(f"heavy lock given back by {who}")
    except OSError:
        pass
    return True


def _event(text: str):
    try:
        import crashlog
        crashlog.event(text)
    except Exception:      # the trace is never a reason for the lock to fail
        pass


def other(who: str = ME, now: float | None = None, p: Path | None = None) -> dict | None:
    """The holder when it is somebody else, else None."""
    h = holder(now, p)
    return h if h and h["who"] != who else None


def free_ram_gb() -> float | None:
    try:
        if sys.platform == "win32":
            class M(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong)] + \
                           [(n, ctypes.c_ulonglong) for n in ("ullTotalPhys", "ullAvailPhys", "ullTotalPageFile", "ullAvailPageFile",
                                                              "ullTotalVirtual", "ullAvailVirtual", "ullAvailExtendedVirtual")]
            m = M()
            m.dwLength = ctypes.sizeof(M)
            if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
                return None
            return m.ullAvailPhys / 2 ** 30
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) / 2 ** 20
    except (OSError, ValueError, AttributeError):
        pass
    return None


def room(ram=free_ram_gb) -> str | None:
    """None when a heavy job may start as far as memory goes; else why not, in plain words."""
    if ram is free_ram_gb and "unittest" in sys.modules:      # a test run never depends on how full this machine is
        return None
    free = ram()
    return f"only {free:.1f} GB of memory is free" if free is not None and free < MIN_FREE_GB else None


class Turn:
    """with Turn("benchmark", who="bench") as ok: ...  ok is False when somebody else holds the lock or memory is short."""

    def __init__(self, what: str, who: str = ME, ram=free_ram_gb):
        self.what, self.who, self.ram, self.ok = what, who, ram, False

    def __enter__(self) -> bool:
        self.ok = room(self.ram) is None and take(self.what, self.who)
        return self.ok

    def __exit__(self, *exc):
        if self.ok:
            release(self.who)
        return False
