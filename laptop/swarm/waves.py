"""Phones in waves, so the laptop's power path is never overloaded (cfg, 2026-12-16 15:05Z: two power cuts with
all phones busy and charging; "Stagger the runs so it doesn't overload the laptop").

Rules for every runner (workerbake, evalapp, testfarm):
  - at most MAX_ACTIVE phones working at once (env MAX_ACTIVE, default 3);
  - a phone starts at least GAP_S (20 s) after the one before it;
  - at most one of the high-draw phones (P1, P2, P4: about 1.5 A each when charging) at a time;
  - no new phone starts while heavy.lock is held for laptop GPU work (the 9B load or answers).
All phones still run every chunk, just not all together. plan() shows the order; Gate enforces it at run time:

    gate = Gate()
    def one(pid):
        with gate.slot(pid):
            ...work on the phone...
"""
from __future__ import annotations

import contextlib
import json
import math
import os
import threading
import time
from pathlib import Path

MAX_ACTIVE = int(os.environ.get("MAX_ACTIVE", "3"))
GAP_S = float(os.environ.get("WAVE_GAP_S", "20"))
HIGH_DRAW = frozenset({"P1", "P2", "P4"})
GPU_WORDS = ("l1", "9b", "gpu", "laptop model", "llama", "usb model copy")


OVERRIDE = Path(r"C:\Geeg\waves.max")  # a number here overrides MAX_ACTIVE at each start (one bake only)


def live_max(default: int) -> int:
    try:
        return max(1, int(OVERRIDE.read_text().strip()))
    except (OSError, ValueError):
        return default


def plan(ids: list[str], max_active: int = MAX_ACTIVE, high: frozenset = HIGH_DRAW) -> list[list[str]]:
    """Waves: each at most max_active phones and at most one high-draw phone; high-draw phones spread first, every
    phone placed once, the order otherwise kept."""
    waves: list[list[str]] = []
    for pid in sorted(ids, key=lambda p: (p not in high, ids.index(p))):
        for w in waves:
            if len(w) < max_active and not (pid in high and any(x in high for x in w)):
                w.append(pid)
                break
        else:
            waves.append([pid])
    return waves


def rounds(n: int, max_active: int = MAX_ACTIVE) -> int:
    """How many waves n phones need at least (for scaling join timeouts)."""
    return max(1, math.ceil(n / max(1, max_active)), min(n, len(HIGH_DRAW)))


def gpu_busy(lock_path=None) -> str | None:
    """heavy.lock held for laptop GPU work -> what it is; else None."""
    import heavylock
    try:
        h = json.loads((lock_path or heavylock.LOCK).read_text())
    except (OSError, ValueError):
        return None
    text = f"{h.get('who', '')} {h.get('what', '')}".lower()
    return text if any(w in text for w in GPU_WORDS) else None


class Gate:
    def __init__(self, max_active: int = MAX_ACTIVE, gap_s: float = GAP_S, high: frozenset = HIGH_DRAW,
                 gpu=gpu_busy, clock=time.monotonic, sleep=time.sleep, log=None):
        self.max_active, self.gap_s, self.high = max_active, gap_s, high
        self.gpu, self.clock, self.sleep, self.log = gpu, clock, sleep, log
        self.active: set[str] = set()
        self.last_start = -1e9
        self.cv = threading.Condition()
        self.started: list[str] = []

    def _may_start(self, pid: str) -> bool:
        if len(self.active) >= live_max(self.max_active):
            return False
        if pid in self.high and self.active & self.high:
            return False
        return self.clock() - self.last_start >= self.gap_s

    @contextlib.contextmanager
    def slot(self, pid: str):
        with self.cv:
            while True:
                if self._may_start(pid) and not self.gpu():
                    break
                self.cv.wait(timeout=1.0)
            self.active.add(pid)
            self.last_start = self.clock()
            self.started.append(pid)
        if self.log:
            self.log(f"wave: {pid} starts ({len(self.active)} working)")
        try:
            yield
        finally:
            with self.cv:
                self.active.discard(pid)
                self.cv.notify_all()


def default_gate(log=None):
    """The real gate, except under unit tests (made-up phones, no waiting)."""
    import sys
    if any("unittest" in str(x) or "pytest" in str(x) for x in sys.argv[:1]) and os.environ.get("GEEG_WAVES_IN_TESTS") != "1":
        return NoGate()
    return Gate(log=log)


class NoGate:
    @contextlib.contextmanager
    def slot(self, pid: str):
        yield
