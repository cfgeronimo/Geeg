"""One heavy job on the laptop at a time (the laptop load rule).

This laptop shuts off when heavy things overlap, so every session and the app itself take turns through one file,
C:\\Geeg\\heavy.lock: {"who", "what", "at"}. A lock older than 45 minutes is taken as left behind by a crash.
Heavy: a build, an install, a benchmark, a swarm job, a model load, picture work, the nightly reflection.

A dead holder's lock is stale at once, not after 45 minutes:
  - a lock written before the laptop last started belongs to a process the power cut killed;
  - a lock that names its process ("pid", and "started" = that process's start time in epoch seconds) is stale when
    that process is gone, or when the number now belongs to a process started at another time.
Any tool may add "pid" and "started" to its own lock; a lock without them falls under the first rule and the 45 minutes.

    python heavy.py recover      at logon: clears a dead lock, old wait files and a left-over l1.writing; prints what it cleared
    python heavy.py holder       prints the live holder as JSON, or nothing (exit 1) when the lock is free
"""
from __future__ import annotations

import ctypes
import json
import os
import sys
import time
from pathlib import Path

STALE_S = 45 * 60
WAIT_STALE_S = 15 * 60
MIN_FREE_GB = 2.0
ME = "laptop app"


def path() -> Path:
    if os.environ.get("GEEG_HEAVY_LOCK"):
        return Path(os.environ["GEEG_HEAVY_LOCK"])
    if sys.platform == "win32" and "unittest" not in sys.modules:      # a test run never touches the real lock
        return Path(r"C:\Geeg\heavy.lock")
    import tempfile
    return Path(tempfile.gettempdir()) / f"geeg-heavy-{os.getpid()}.lock"      # tests and other systems: one per process


BOOT_SLACK_S = 10          # clocks and the uptime counter do not agree to the second
START_SLACK_S = 5


def boot_time(now: float | None = None) -> float | None:
    """When this machine last started (epoch seconds), or None when it cannot be told."""
    now = now or time.time()
    try:
        if sys.platform == "win32":
            ctypes.windll.kernel32.GetTickCount64.restype = ctypes.c_ulonglong
            return now - ctypes.windll.kernel32.GetTickCount64() / 1000
        return now - float(Path("/proc/uptime").read_text().split()[0])
    except (OSError, ValueError, AttributeError, IndexError):
        return None


def started(pid: int) -> float | None:
    """When process `pid` started (epoch seconds); None when there is no such process."""
    try:
        if sys.platform == "win32":
            k = ctypes.windll.kernel32
            k.OpenProcess.restype = ctypes.c_void_p
            h = k.OpenProcess(0x1000, False, int(pid))                 # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                return None
            try:
                code = ctypes.c_ulong()
                if not k.GetExitCodeProcess(ctypes.c_void_p(h), ctypes.byref(code)) or code.value != 259:      # 259 = still running
                    return None
                t = [ctypes.c_ulonglong() for _ in range(4)]
                if not k.GetProcessTimes(ctypes.c_void_p(h), *[ctypes.byref(x) for x in t]):
                    return None
                return t[0].value / 1e7 - 11644473600                    # 100 ns steps since 1601 -> epoch seconds
            finally:
                k.CloseHandle(ctypes.c_void_p(h))
        stat = Path(f"/proc/{int(pid)}/stat").read_text()
        ticks = float(stat.rsplit(")", 1)[1].split()[19])
        return time.time() - float(Path("/proc/uptime").read_text().split()[0]) + ticks / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, AttributeError, IndexError, TypeError):
        return None


def dead(d: dict, at: float, now: float, boot=boot_time, proc=started) -> str | None:
    """Why this lock's holder is surely gone, or None when it may still be alive."""
    b = boot(now)
    if b is not None and at < b - BOOT_SLACK_S:
        return "it was written before the laptop last started"
    pid = d.get("pid")
    if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0:
        s = proc(pid)
        if s is None:
            return f"its process {pid} is gone"
        if isinstance(d.get("started"), (int, float)) and abs(s - d["started"]) > START_SLACK_S:
            return f"process {pid} is now another program"
    return None


def read(p: Path) -> tuple[dict, float] | None:
    try:
        d = json.loads(p.read_text(encoding="utf-8-sig"))
        if not isinstance(d, dict):
            raise ValueError
        return d, float(d.get("at") or p.stat().st_mtime)
    except (OSError, ValueError, TypeError):
        try:
            return {"who": "unknown", "what": "unknown"}, p.stat().st_mtime      # another tool's lock in its own format
        except OSError:
            return None


def holder(now: float | None = None, p: Path | None = None, boot=boot_time, proc=started) -> dict | None:
    """Who holds the lock now, or None (free, unreadable, stale, or its holder is dead)."""
    p, now = p or path(), now or time.time()
    got = read(p)
    if got is None:
        return None
    d, at = got
    if now - at > STALE_S or dead(d, at, now, boot, proc):
        return None
    return {"who": str(d.get("who") or "unknown"), "what": str(d.get("what") or ""), "at": at}


def recover(now: float | None = None, p: Path | None = None, boot=boot_time, proc=started) -> list[str]:
    """The step at logon and at the app's start: clear what a cut left behind. -> what was cleared, in plain words."""
    p, now, out = p or path(), now or time.time(), []
    got = read(p)
    if got is not None:
        d, at = got
        why = "it is older than 45 minutes" if now - at > STALE_S else dead(d, at, now, boot, proc)
        if why:
            try:
                p.unlink()
                out.append(f"heavy lock of {d.get('who') or 'unknown'} ({d.get('what') or ''}): {why}")
            except OSError:
                pass
    b = boot(now)
    for f, label, limit in ((p.with_suffix(".wait"), "wait file", WAIT_STALE_S), (p.parent / "l1.writing", "l1.writing", 600)):
        try:
            at = f.stat().st_mtime
        except OSError:
            continue
        if now - at > limit or (b is not None and at < b - BOOT_SLACK_S):
            try:
                f.unlink()
                out.append(f"{label} from {time.strftime('%H:%M:%S', time.localtime(at))}")
            except OSError:
                pass
    for line in out:
        _event("recover: cleared " + line)
    return out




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
    body = json.dumps({"who": who, "what": what, "at": now, "when": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
                       "pid": os.getpid(), **({"started": round(_me, 1)} if (_me := started(os.getpid())) else {})})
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


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "recover":
        print(json.dumps({"cleared": recover()}))
    elif cmd == "holder":
        h = holder()
        if h:
            print(json.dumps(h))
        sys.exit(0 if h else 1)
    else:
        print(__doc__)
        sys.exit(2)
