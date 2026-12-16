"""C:\\Geeg\\heavy.lock: one heavy laptop-side job at a time (worker installs, suite runs, benchmarks, local-model
teaching), after the laptop hard-reset three times on 2026-12-16 with several jobs running at once.

    with heavy("swarm suite"):   # waits while another fresh lock exists (under 45 min old), checking every 2 min
        ...
"""
from __future__ import annotations

import contextlib
import ctypes
import json
import os
import sys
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
            if mine(d) and d.get("who") == who:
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


BOOT_SLACK_S, START_SLACK_S = 10, 5


def boot_time(now: float | None = None) -> float | None:
    """When this machine last started (epoch seconds), or None. Same rule as the laptop app's heavy.py (281b144)."""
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
            h = k.OpenProcess(0x1000, False, int(pid))
            if not h:
                return None
            try:
                code = ctypes.c_ulong()
                if not k.GetExitCodeProcess(ctypes.c_void_p(h), ctypes.byref(code)) or code.value != 259:
                    return None
                t = [ctypes.c_ulonglong() for _ in range(4)]
                if not k.GetProcessTimes(ctypes.c_void_p(h), *[ctypes.byref(x) for x in t]):
                    return None
                return t[0].value / 1e7 - 11644473600
            finally:
                k.CloseHandle(ctypes.c_void_p(h))
        stat = Path(f"/proc/{int(pid)}/stat").read_text()
        ticks = float(stat.rsplit(")", 1)[1].split()[19])
        return time.time() - float(Path("/proc/uptime").read_text().split()[0]) + ticks / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, AttributeError, IndexError, TypeError):
        return None


def mine(d: dict) -> bool:
    """This lock was written by this very process: same pid and (when both are known) the same start time."""
    if d.get("pid") != os.getpid():
        return False
    s, st = started(os.getpid()), d.get("started")
    return not (isinstance(st, (int, float)) and s and abs(s - st) > START_SLACK_S)


def me() -> dict:
    """pid and started for a lock or hold this process writes."""
    s = started(os.getpid())
    return {"pid": os.getpid(), **({"started": round(s, 1)} if s else {})}


def dead(d: dict, at: float, now: float | None = None, boot=boot_time, proc=started) -> str | None:
    """Why a lock's holder is surely gone (written before the last boot, process gone, pid reused), or None."""
    now = now or time.time()
    b = boot(now)
    if b is not None and at < b - BOOT_SLACK_S:
        return "it was written before the laptop last started"
    pid = d.get("pid")
    if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0:
        st = proc(pid)
        if st is None:
            return f"its process {pid} is gone"
        if isinstance(d.get("started"), (int, float)) and abs(st - d["started"]) > START_SLACK_S:
            return f"process {pid} is now another program"
    return None


def held(boot=boot_time, proc=started) -> bool:
    """Held: under 45 minutes old (by "at", else the file time) and its holder not surely gone."""
    try:
        try:
            d = json.loads(LOCK.read_text(encoding="utf-8-sig"))
            d = d if isinstance(d, dict) else {}
            at = float(d.get("at"))
        except (ValueError, TypeError, AttributeError):
            d, at = {}, LOCK.stat().st_mtime
        now = time.time()
        return now - at < STALE_S and dead(d, at, now, boot, proc) is None
    except OSError:
        return False


@contextlib.contextmanager
def heavy(what: str, who: str = "swarm-thread", wait_s: float = 120, log=print):
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    try:  # already ours (a laptop rerun inside a farm run): no second take, no deadlock
        if mine(json.loads(LOCK.read_text(encoding="utf-8-sig"))):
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
    LOCK.write_text(json.dumps({"who": who, "what": what, "at": int(time.time()), **me()}))
    try:
        with _beating(who):
            yield
    finally:
        try:
            d = json.loads(LOCK.read_text())
            if mine(d) and d.get("who") == who:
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
    LOCK.write_text(json.dumps({"who": who, "what": what, "at": int(time.time()), **me()}))
    try:
        with _beating(who):
            yield True
    finally:
        try:
            d = json.loads(LOCK.read_text())
            if mine(d) and d.get("who") == who:
                LOCK.unlink()
        except (OSError, ValueError):
            pass


class Brief:
    """heavy.lock only for the steps that load the laptop or USB (installs, pushes, result pulls, cleanup): a step
    takes the lock, steps that start while it is held join that hold (one adb step at a time, so never two
    installs at once), and when the last one ends the lock is given back. A hold is not joined after `cap_s`
    (about 10 min). Between holds the lock stays free at least `gap_s` (60 s), and longer while heavy.wait shows
    another job waiting (heavy() lets it go first). The phones answering on their own hold nothing."""

    def __init__(self, what: str, who: str = "swarm-thread", gap_s: float = 60, cap_s: float = 600,
                 wait_s: float = 20, log=print, clock=time.time, sleep=time.sleep, take=None):
        self.what, self.who, self.gap_s, self.cap_s, self.wait_s = what, who, gap_s, cap_s, wait_s
        self.log, self.clock, self.sleep = log, clock, sleep
        self.take = take or (lambda w: heavy(w, self.who, self.wait_s, self.log))
        self.cv = threading.Condition()
        self.step_lock = threading.Lock()
        self.users, self.since, self.last_free, self.cm, self.closing = 0, 0.0, 0.0, None, False
        self.holds: list[tuple[float, float]] = []  # (taken, given back), for tests and the run log

    def _acquire(self, what: str) -> None:
        with self.cv:
            while True:
                if self.cm is not None and not self.closing and self.clock() - self.since < self.cap_s:
                    self.users += 1
                    return
                if self.cm is None and not self.closing:
                    break
                self.cv.wait(1)
            self.closing = True  # we are taking it: others wait for us
        lag = self.gap_s - (self.clock() - self.last_free) if self.last_free else 0
        if lag > 0:
            self.sleep(lag)
        cm = self.take(f"{self.what}: {what}")
        cm.__enter__()
        with self.cv:
            self.cm, self.since, self.users, self.closing = cm, self.clock(), 1, False
            self.cv.notify_all()

    def _release(self) -> None:
        with self.cv:
            self.users -= 1
            if self.users:
                return
            cm, self.cm, self.closing = self.cm, None, True
        try:
            cm.__exit__(None, None, None)
        finally:
            with self.cv:
                self.last_free = self.clock()
                self.holds.append((self.since, self.last_free))
                self.closing = False
                self.cv.notify_all()

    @contextlib.contextmanager
    def step(self, what: str):
        self._acquire(what)
        try:
            with self.step_lock:
                yield
        finally:
            self._release()


class NoBrief:
    @contextlib.contextmanager
    def step(self, what: str):
        yield
