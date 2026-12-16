"""Phones in waves, so the laptop's power path is never overloaded (cfg, 2026-12-16 15:05Z: two power cuts with
all phones busy and charging; "Stagger the runs so it doesn't overload the laptop").

Rules for every runner (workerbake, evalapp, testfarm):
  - at most MAX_ACTIVE phones working at once (env MAX_ACTIVE, default 3);
  - a phone starts at least GAP_S (20 s) after the one before it;
  - at most one of the high-draw phones (P1, P2, P4: about 1.5 A each when charging) at a time;
  - no new phone starts while heavy.lock is held for laptop GPU work (the 9B load or answers).
All phones still run every chunk, just not all together. plan() shows the order; Gate enforces it at run time:

    gate = default_gate()
    def one(pid):
        with gate.slot(pid):
            ...work on the phone...

SharedGate (docs/SWARM_WORKER_DESIGN.md 3.12) is the same rule set across processes: the coordinator's agent hub, the
split scheduler, autoloop with devices, workerbake, testfarm and evalfarm all take a lease in one file,
<GEEG_ROOT>/gate/leases.json, written atomically under an OS lock on leases.lock (dropped by the system when its
holder exits, so never broken by age). try_acquire never blocks: it
returns (lease, None) or (None, reason) with reason one of busy3, gap, highdraw, heavy, charge, heat, phone.
A lease lasts 240 s unless renewed; an expired one frees its slot and is kept in "lost" for its holder to re-queue
the job once (take_lost). Every grant is appended to <GEEG_ROOT>/gate/gate.log (one JSON line) for audits.
Gate (in-process, blocking) wraps SharedGate when given one: default_gate() does that for the real runs.
"""
from __future__ import annotations

import contextlib
import json
import math
import os
import threading
import time
import uuid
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


MAX_LEASES = 3          # a rule, not a setting: never more than 3 phones working at once across every process
LEASE_TTL_S = 240.0
REASONS = ("busy3", "gap", "highdraw", "heavy", "charge", "heat", "phone")


def gate_dir() -> Path:
    return Path(os.environ.get("GEEG_ROOT", r"C:\Geeg")) / "gate"


def heavy_by_other() -> bool:
    """heavy.lock is held (fresh, holder alive) by another process; a run holding it itself still starts phones."""
    import heavylock
    try:
        if not heavylock.held():
            return False
        return not heavylock.mine(json.loads(heavylock.LOCK.read_text(encoding="utf-8-sig")))
    except (OSError, ValueError, AttributeError):
        return False


def _os_lock(fh) -> None:
    """Exclusive, non-blocking; OSError when another handle (thread or process) holds it."""
    if os.name == "nt":
        import msvcrt
        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _os_unlock(fh) -> None:
    if os.name == "nt":
        import msvcrt
        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def replace_retry(src, dst, tries: int = 40, pause: float = 0.025) -> None:
    """os.replace, retried for about a second: on Windows it fails (WinError 5 or 32) while another process has
    dst open for a read, which ends within milliseconds. Any other error, or the last try's, is raised."""
    for i in range(tries):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if i == tries - 1:
                raise
            time.sleep(pause)


def heavy_any() -> bool:
    """heavy.lock is held (fresh, holder alive) by anyone, this process included: the coordinator's rule, where
    nothing that holds heavy.lock (teacher2's reference runs) ever needs phones (design 3.13)."""
    import heavylock
    try:
        return bool(heavylock.held())
    except (OSError, ValueError, AttributeError):
        return False


def swarm_db() -> Path:
    return Path(os.environ.get("GEEG_SWARM_DB") or Path(os.environ.get("GEEG_ROOT", r"C:\Geeg")) / "swarm.db")


class PhoneState:
    """charge.py and heat state for the gate, from the coordinator's workers table (cooling from the heat guard's
    vitals; low_batt and battery_flag from the battery watch), read-only and cached for `every` seconds, so any
    process can apply the same rule. A phone with no row, or no database, is allowed (nothing known against it)."""

    def __init__(self, db_path=None, every: float = 5.0, clock=time.monotonic):
        self.db_path, self.every, self.clock = Path(db_path) if db_path else swarm_db(), every, clock
        self._at, self._rows = -1e9, {}

    def rows(self) -> dict:
        if self.clock() - self._at < self.every:
            return self._rows
        self._at = self.clock()
        rows = {}
        if self.db_path.exists():
            import sqlite3
            try:
                con = sqlite3.connect(f"file:{self.db_path.as_posix()}?mode=ro", uri=True, timeout=1)
                try:
                    cols = {r[1] for r in con.execute("PRAGMA table_info(workers)")}
                    want = [c for c in ("cooling", "low_batt", "battery_flag") if c in cols]
                    if want:
                        for r in con.execute(f"SELECT id, {', '.join(want)} FROM workers"):
                            rows[r[0]] = dict(zip(want, r[1:]))
                finally:
                    con.close()
            except sqlite3.Error:
                rows = self._rows
        self._rows = rows
        return rows

    def heat(self, phone: str) -> bool:
        return not (self.rows().get(phone) or {}).get("cooling")

    def charge(self, phone: str) -> bool:
        r = self.rows().get(phone) or {}
        return not (r.get("low_batt") or r.get("battery_flag"))


class SharedGate:
    """Leases for phone work, shared by every process on the laptop through one file. Never blocks."""

    def __init__(self, root=None, max_leases: int = MAX_LEASES, gap_s: float = GAP_S, high: frozenset = HIGH_DRAW,
                 ttl: float = LEASE_TTL_S, clock=time.time, heavy=heavy_by_other, charge=None, heat=None):
        self.root = Path(root) if root else gate_dir()
        self.max_leases, self.gap_s, self.high, self.ttl = min(int(max_leases), MAX_LEASES), gap_s, high, ttl
        self.clock, self.heavy, self.charge, self.heat = clock, heavy, charge, heat
        self.path, self.lock_path, self.log_path = (self.root / "leases.json", self.root / "leases.lock",
                                                    self.root / "gate.log")

    # ---- the file, under the lock ----
    @contextlib.contextmanager
    def _locked(self, wait_s: float = 5.0):
        """An OS lock on leases.lock held through an open handle (flock on POSIX, msvcrt.locking on Windows): the
        system drops it when the holder exits or dies, so there is no stale-lock guess, no takeover race, and a
        holder that stalls keeps it. The file itself is never deleted. Raises TimeoutError after wait_s."""
        self.root.mkdir(parents=True, exist_ok=True)
        fh = open(self.lock_path, "a+b")
        try:
            t0 = time.time()
            while True:
                try:
                    _os_lock(fh)
                    break
                except OSError:
                    if time.time() - t0 > wait_s:
                        raise TimeoutError("gate: leases.lock stays held")
                    time.sleep(0.005)
            try:
                yield
            finally:
                try:
                    _os_unlock(fh)
                except OSError:
                    pass
        finally:
            fh.close()

    def _read(self) -> dict:
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            d = {}
        d = d if isinstance(d, dict) else {}
        d.setdefault("leases", {})
        d.setdefault("last_start", None)
        d.setdefault("lost", [])
        return d

    def _write(self, d: dict) -> None:
        tmp = self.path.with_name(f"leases.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
        tmp.write_text(json.dumps(d), encoding="utf-8")
        replace_retry(tmp, self.path)

    def _expire(self, d: dict, now: float) -> None:
        for ph, l in list(d["leases"].items()):
            if float(l.get("expires") or 0) <= now:
                d["lost"].append(dict(l, phone=ph, lost_at=now))
                del d["leases"][ph]
        d["lost"] = d["lost"][-200:]

    def _log(self, rec: dict) -> None:
        try:
            with open(self.log_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec) + "\n")
        except OSError:
            pass

    # ---- the rules ----
    def why_not(self, d: dict, phone: str, now: float) -> str | None:
        if self.heavy and self.heavy():
            return "heavy"
        if self.heat and not self.heat(phone):
            return "heat"
        if self.charge and not self.charge(phone):
            return "charge"
        if phone in d["leases"]:
            return "phone"
        if len(d["leases"]) >= self.max_leases:
            return "busy3"
        if phone in self.high and any(p in self.high for p in d["leases"]):
            return "highdraw"
        if d["last_start"] is not None and now - float(d["last_start"]) < self.gap_s:
            return "gap"
        return None

    def try_acquire(self, phone: str, holder: str, job=None, ttl: float | None = None):
        """(lease, None) or (None, reason). The same holder and job asking again renews its own lease."""
        with self._locked():
            now = self.clock()
            d = self._read()
            self._expire(d, now)
            cur = d["leases"].get(phone)
            if cur and cur.get("holder") == holder and cur.get("job") == job:
                cur["expires"] = now + (ttl or self.ttl)
                self._write(d)
                return dict(cur, phone=phone), None
            why = self.why_not(d, phone, now)
            if why:
                self._write(d)
                return None, why
            gap = None if d["last_start"] is None else now - float(d["last_start"])
            lease = {"holder": holder, "job": job, "since": now, "expires": now + (ttl or self.ttl)}
            d["leases"][phone] = lease
            d["last_start"] = now
            self._write(d)
            self._log({"at": now, "phone": phone, "holder": holder, "job": job, "gap": gap,
                       "active": sorted(d["leases"])})
            return dict(lease, phone=phone), None

    def renew(self, phone: str, holder: str, job=None, ttl: float | None = None) -> bool:
        with self._locked():
            now = self.clock()
            d = self._read()
            self._expire(d, now)
            cur = d["leases"].get(phone)
            ok = bool(cur) and cur.get("holder") == holder and (job is None or cur.get("job") == job)
            if ok:
                cur["expires"] = now + (ttl or self.ttl)
            self._write(d)
            return ok

    def release(self, phone: str, holder: str, job=None) -> bool:
        with self._locked():
            now = self.clock()
            d = self._read()
            self._expire(d, now)
            cur = d["leases"].get(phone)
            ok = bool(cur) and cur.get("holder") == holder and (job is None or cur.get("job") == job)
            if ok:
                del d["leases"][phone]
            self._write(d)
            return ok

    def leases(self) -> dict:
        with self._locked():
            now = self.clock()
            d = self._read()
            self._expire(d, now)
            self._write(d)
            return dict(d["leases"])

    def take_lost(self, holder: str | None = None) -> list[dict]:
        """Expired leases (each once), for their holder to mark the job lost and re-queue it once."""
        with self._locked():
            now = self.clock()
            d = self._read()
            self._expire(d, now)
            mine = [x for x in d["lost"] if holder is None or x.get("holder") == holder]
            d["lost"] = [x for x in d["lost"] if not (holder is None or x.get("holder") == holder)]
            self._write(d)
            return mine


class Gate:
    """Blocking slots for a runner's own threads. With `shared` (default_gate gives it), every slot also holds a
    SharedGate lease, renewed while the work runs and released after, so other processes see this phone working."""

    def __init__(self, max_active: int = MAX_ACTIVE, gap_s: float = GAP_S, high: frozenset = HIGH_DRAW,
                 gpu=gpu_busy, clock=time.monotonic, sleep=time.sleep, log=None, shared: SharedGate | None = None,
                 holder: str | None = None):
        self.max_active, self.gap_s, self.high = max_active, gap_s, high
        self.gpu, self.clock, self.sleep, self.log = gpu, clock, sleep, log
        self.shared = shared
        self.holder = holder or f"gate:{os.getpid()}:{uuid.uuid4().hex[:6]}"
        self.active: set[str] = set()
        self.last_start = -1e9
        self.cv = threading.Condition()
        self.started: list[str] = []
        self.refused: list[str] = []

    def _may_start(self, pid: str) -> bool:
        if len(self.active) >= live_max(self.max_active):
            return False
        if pid in self.high and self.active & self.high:
            return False
        return self.clock() - self.last_start >= self.gap_s

    def _shared_ok(self, pid: str, job: str) -> bool:
        if self.shared is None:
            return True
        try:
            lease, why = self.shared.try_acquire(pid, self.holder, job)
        except (OSError, TimeoutError):  # the gate file is busy or unreadable: a refusal, never a crash
            lease, why = None, "gate file"
        if why:
            self.refused.append(why)
        return lease is not None

    @contextlib.contextmanager
    def slot(self, pid: str):
        job = f"slot-{uuid.uuid4().hex[:8]}"
        with self.cv:
            while True:
                if self._may_start(pid) and not self.gpu() and self._shared_ok(pid, job):
                    break
                self.cv.wait(timeout=1.0)
            self.active.add(pid)
            self.last_start = self.clock()
            self.started.append(pid)
        if self.log:
            self.log(f"wave: {pid} starts ({len(self.active)} working)")
        stop = threading.Event()
        if self.shared is not None:  # keep the lease while the work runs (renewed 4 times per lease)
            def beat():
                while not stop.wait(self.shared.ttl / 4):
                    try:
                        self.shared.renew(pid, self.holder, job)
                    except (OSError, TimeoutError):
                        pass
            threading.Thread(target=beat, daemon=True).start()
        try:
            yield
        finally:
            stop.set()
            if self.shared is not None:
                try:
                    self.shared.release(pid, self.holder, job)
                except (OSError, TimeoutError):
                    pass
            with self.cv:
                self.active.discard(pid)
                self.cv.notify_all()


def default_gate(log=None):
    """The real gate, except under unit tests (made-up phones, no waiting)."""
    import sys
    if any("unittest" in str(x) or "pytest" in str(x) for x in sys.argv[:1]) and os.environ.get("GEEG_WAVES_IN_TESTS") != "1":
        return NoGate()
    return Gate(log=log, shared=default_shared())


def default_shared(store_state: PhoneState | None = None, heavy=heavy_by_other) -> SharedGate:
    """The real SharedGate with the charge and heat rules from the coordinator's state (PhoneState)."""
    st = store_state or PhoneState()
    return SharedGate(heavy=heavy, charge=st.charge, heat=st.heat)


class NoGate:
    @contextlib.contextmanager
    def slot(self, pid: str):
        yield
