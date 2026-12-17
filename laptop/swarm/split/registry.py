"""Swarm split, layer 4: the capability registry (docs/SWARM_SPLIT_DESIGN.md section 5).

The registry answers one question for the scheduler: "which devices may take a step of this kind and size right
now, and how good and how fast is each one?" It keeps, per device:

    what it is      id, model size in billions, family, cost, whether text leaves home, high-draw phone, roles,
                    simulated (a stand-in), virtual (not a phone: no model file hash, e.g. Groq, Claude, code)
    its model       models(device, model, sha, state, since); state is probation | active | held | off.
                    A new file hash on a phone starts `probation`; old skill rows stay under the old model key.
    what it learned skills(device, model, kind, ok, bad, first_ok, n, sum_s), faded by DECAY_PER_DAY each day
                    (learner.py's 0.98), and speed(device, model, tg_tps, n).
    live readings   online, CPU and battery heat, battery %, charging, free RAM (guard and charge readings).
    holds, leases   a device held for a while (dead link, cfg's call) or leased to one running step.

Calibration (section 5.2): a probation pair gets real steps of a kind once it has CALIBRATE_N results of that kind
with a pass rate of CALIBRATE_PASS or better. Virtual devices have no hash and are switched on with activate();
paid ones stay held unless cfg picked them.

Nothing here talks to a device or a model. Standard library only.
"""
from __future__ import annotations

import sqlite3
import threading
import time

from . import contract

DECAY_PER_DAY = 0.98
CALIBRATE_N = 5
CALIBRATE_PASS = 0.6
PRIOR_N = 5                          # results before the size prior stops counting
STATES = ("probation", "active", "held", "off")
LIMITS = {"stop_cpu_c": 85.0, "stop_batt_c": 45.0, "min_free_mb": 300, "low_batt_pct": 20}
HIGH_DRAW = frozenset({"P1", "P2", "P4"})       # waves.HIGH_DRAW (not imported, so this module stays import-light)
CHARGE_ONLY = frozenset({"P8"})                 # dead battery: works only while the charger is on (design 6.1)
ALL_KINDS = "*"

SCHEMA = """
CREATE TABLE IF NOT EXISTS skills (device TEXT, model TEXT, kind TEXT, ok REAL DEFAULT 0, bad REAL DEFAULT 0,
  first_ok REAL DEFAULT 0, n INTEGER DEFAULT 0, sum_s REAL DEFAULT 0, PRIMARY KEY(device, model, kind));
CREATE TABLE IF NOT EXISTS speed (device TEXT, model TEXT, tg_tps REAL, n INTEGER DEFAULT 0,
  PRIMARY KEY(device, model));
CREATE TABLE IF NOT EXISTS models (device TEXT, model TEXT, sha TEXT, state TEXT, since REAL,
  PRIMARY KEY(device, model));
CREATE TABLE IF NOT EXISTS kinds_ok (device TEXT, model TEXT, kind TEXT, PRIMARY KEY(device, model, kind));
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""


def size_prior(size_b: float) -> float:
    """The pass rate assumed for a model with few results: bigger models start more trusted."""
    return min(0.9, 0.5 + 0.05 * float(size_b or 0))


def default_tps(size_b: float) -> float:
    """Generation speed guess before any measurement: 6 tok/s for phone-sized models, 30 for 9B and up."""
    if size_b <= 4:
        return 6.0
    if size_b >= 9:
        return 30.0
    return 6.0 + (size_b - 4) * (24.0 / 5)


def device(id: str, *, size_b: float = 0.0, family: str = "", cost: str = "free_local", leaves_home: bool = False,
           high_draw: bool | None = None, roles=("step", "check"), simulated: bool = False,
           virtual: bool | None = None, charge_only: bool | None = None) -> dict:
    """One device description. A phone id (P1..P8) is not virtual; anything else is, unless said otherwise.
    charge_only: a phone with a dead battery (P8) that may only work while charging."""
    virtual = (not id.startswith("P")) if virtual is None else bool(virtual)
    return {"id": id, "size_b": float(size_b), "family": family, "cost": cost, "leaves_home": bool(leaves_home),
            "high_draw": id in HIGH_DRAW if high_draw is None else bool(high_draw), "roles": set(roles),
            "simulated": bool(simulated), "virtual": virtual,
            "charge_only": (id in CHARGE_ONLY and not virtual) if charge_only is None else bool(charge_only)}


def from_adapters(adapters) -> list[dict]:
    """Device dicts from adapter objects (split/adapters.py), read by attribute so nothing is imported."""
    out = []
    for a in adapters:
        phone = bool(getattr(a, "phone", False))
        out.append(device(a.id, size_b=getattr(a, "size_b", 0.0), family=getattr(a, "family", ""),
                          cost=getattr(a, "cost", "free_local"), leaves_home=getattr(a, "leaves_home", False),
                          high_draw=getattr(a, "high_draw", None), roles=getattr(a, "roles", ("step",)),
                          simulated=getattr(a, "simulated", False), virtual=not phone))
    return out


class Registry:
    def __init__(self, db_path: str = ":memory:", devices: list[dict] | None = None, now=time.time):
        self.now = now
        self.lock = threading.RLock()
        self.db = sqlite3.connect(db_path, check_same_thread=False, isolation_level=None)
        self.db.executescript(SCHEMA)
        self.devices: dict[str, dict] = {}
        self.live: dict[str, dict] = {}
        self.holds: dict[str, tuple[float, str]] = {}
        self.leases: dict[str, tuple[str, float]] = {}
        for d in devices or []:
            self.add(d)

    def add(self, d: dict) -> None:
        keys = ("id", "size_b", "family", "cost", "leaves_home", "high_draw", "roles", "simulated", "virtual",
                "charge_only")
        d = device(**{k: d[k] for k in keys if k in d})
        with self.lock:
            self.devices[d["id"]] = d
            self.live.setdefault(d["id"], {"online": None, "cpu_c": None, "batt_c": None, "batt_pct": None,
                                           "charging": None, "free_mb": None})

    # ---------- models and states ----------
    def current(self, dev: str) -> tuple[str, str] | None:
        """(model key, state) of the device's newest model row, or None."""
        with self.lock:
            r = self.db.execute("SELECT model, state FROM models WHERE device=? ORDER BY since DESC, rowid DESC LIMIT 1",
                                (dev,)).fetchone()
        return (r[0], r[1]) if r else None

    def state(self, dev: str) -> str | None:
        c = self.current(dev)
        return c[1] if c else None

    def observe_model(self, dev: str, model: str, sha: str) -> str:
        """The phone's server reported this model file. A new hash -> probation under a new key; same hash -> as before."""
        with self.lock:
            same = self.db.execute("SELECT model, state FROM models WHERE device=? AND sha=?", (dev, sha)).fetchone()
            if same:
                self.db.execute("UPDATE models SET since=? WHERE device=? AND model=?", (self.now(), dev, same[0]))
                return same[1]
            key = model
            if self.db.execute("SELECT 1 FROM models WHERE device=? AND model=?", (dev, key)).fetchone():
                key = f"{model}#{sha[:8]}"          # same file name, new contents: learn it apart
            self.db.execute("INSERT OR REPLACE INTO models VALUES(?,?,?,?,?)", (dev, key, sha, "probation", self.now()))
        return "probation"

    def activate(self, dev: str, *, picked: bool = False) -> str:
        """Switch on a device without a model hash (Groq, Claude, the laptop gate). Paid ones stay held unless
        cfg picked them for this task."""
        d = self.devices[dev]
        st = "held" if d["cost"] == "paid" and not picked else "active"
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO models VALUES(?,?,?,?,?)", (dev, dev, "", st, self.now()))
            self.db.execute("INSERT OR IGNORE INTO kinds_ok VALUES(?,?,?)", (dev, dev, ALL_KINDS))
        return st

    def set_state(self, dev: str, state: str) -> None:
        if state not in STATES:
            raise ValueError(f"state {state!r} not one of {STATES}")
        c = self.current(dev)
        if c:
            with self.lock:
                self.db.execute("UPDATE models SET state=? WHERE device=? AND model=?", (state, dev, c[0]))

    def calibrated(self) -> list[tuple[str, str, str]]:
        """Promote probation pairs: a kind with CALIBRATE_N results and pass >= CALIBRATE_PASS opens for real steps.
        Returns the (device, model, kind) triples opened now."""
        opened = []
        with self.lock:
            rows = self.db.execute(
                "SELECT s.device, s.model, s.kind, s.ok, s.bad, s.n FROM skills s JOIN models m "
                "ON s.device=m.device AND s.model=m.model WHERE m.state IN ('probation', 'active')").fetchall()
            for dev, model, kind, ok, bad, n in rows:
                if n < CALIBRATE_N or ok / max(ok + bad, 1e-9) < CALIBRATE_PASS:
                    continue
                if self.db.execute("SELECT 1 FROM kinds_ok WHERE device=? AND model=? AND kind IN (?, ?)",
                                   (dev, model, kind, ALL_KINDS)).fetchone():
                    continue
                self.db.execute("INSERT INTO kinds_ok VALUES(?,?,?)", (dev, model, kind))
                self.db.execute("UPDATE models SET state='active' WHERE device=? AND model=? AND state='probation'",
                                (dev, model))
                opened.append((dev, model, kind))
        return opened

    def open_for(self, dev: str, kind: str) -> bool:
        """The device's current model is active and calibrated for this kind (or switched on for all kinds)."""
        c = self.current(dev)
        if not c or c[1] != "active":
            return False
        with self.lock:
            return bool(self.db.execute("SELECT 1 FROM kinds_ok WHERE device=? AND model=? AND kind IN (?, ?)",
                                        (dev, c[0], kind, ALL_KINDS)).fetchone())

    # ---------- learning ----------
    def decay(self) -> float:
        """Once a day or more: fade good, bad and first-try counts (learner.py's rule). Returns the factor used."""
        now = self.now()
        with self.lock:
            r = self.db.execute("SELECT value FROM meta WHERE key='decayed_at'").fetchone()
            if r is None:
                self.db.execute("INSERT INTO meta VALUES('decayed_at', ?)", (str(now),))
                return 1.0
            days = int((now - float(r[0])) // 86400)
            if days < 1:
                return 1.0
            f = DECAY_PER_DAY ** days
            self.db.execute("UPDATE meta SET value=? WHERE key='decayed_at'", (str(float(r[0]) + days * 86400),))
            self.db.execute("UPDATE skills SET ok=ok*?, bad=bad*?, first_ok=first_ok*?", (f, f, f))
        return f

    def _model_key(self, dev: str, model: str | None) -> str:
        if model:
            return model
        c = self.current(dev)
        return c[0] if c else dev

    def record(self, dev: str, model: str | None, kind: str, ok: bool, seconds: float, first_try: bool = True,
               tokens_out: int = 0) -> None:
        """One finished call. model=None means the device's current model."""
        self.decay()
        mk = self._model_key(dev, model)
        with self.lock:
            self.db.execute("INSERT OR IGNORE INTO skills(device, model, kind) VALUES(?,?,?)", (dev, mk, kind))
            self.db.execute("UPDATE skills SET ok=ok+?, bad=bad+?, first_ok=first_ok+?, n=n+1, sum_s=sum_s+? "
                            "WHERE device=? AND model=? AND kind=?",
                            (1 if ok else 0, 0 if ok else 1, 1 if ok and first_try else 0, float(seconds or 0),
                             dev, mk, kind))
            if tokens_out and seconds and seconds > 0:
                self._record_speed(dev, mk, tokens_out / seconds)

    def _record_speed(self, dev: str, mk: str, tps: float) -> None:
        r = self.db.execute("SELECT tg_tps, n FROM speed WHERE device=? AND model=?", (dev, mk)).fetchone()
        if r is None:
            self.db.execute("INSERT INTO speed VALUES(?,?,?,1)", (dev, mk, tps))
        else:
            n = r[1] + 1
            self.db.execute("UPDATE speed SET tg_tps=?, n=? WHERE device=? AND model=?",
                            (r[0] + (tps - r[0]) / min(n, 10), n, dev, mk))

    def skill(self, dev: str, kind: str) -> dict:
        mk = self._model_key(dev, None)
        with self.lock:
            r = self.db.execute("SELECT ok, bad, first_ok, n, sum_s FROM skills WHERE device=? AND model=? AND kind=?",
                                (dev, mk, kind)).fetchone()
        ok, bad, first_ok, n, sum_s = r or (0.0, 0.0, 0.0, 0, 0.0)
        return {"ok": ok, "bad": bad, "first_ok": first_ok, "n": n, "mean_s": round(sum_s / n, 1) if n else None}

    def pass_rate(self, dev: str, kind: str) -> float:
        """ok / (ok + bad); with fewer than PRIOR_N results the size prior fills the missing ones."""
        s = self.skill(dev, kind)
        ok, bad, n = s["ok"], s["bad"], s["n"]
        if n >= PRIOR_N and ok + bad > 0:
            return ok / (ok + bad)
        k = PRIOR_N - min(n, PRIOR_N)
        return (ok + size_prior(self.devices[dev]["size_b"]) * k) / max(ok + bad + k, 1e-9)

    def tg_tps(self, dev: str) -> float:
        with self.lock:
            r = self.db.execute("SELECT tg_tps FROM speed WHERE device=? AND model=?",
                                (dev, self._model_key(dev, None))).fetchone()
        return r[0] if r and r[0] else default_tps(self.devices[dev]["size_b"])

    def expected_seconds(self, dev: str, step: dict) -> float:
        out = (step.get("est_tokens") or {}).get("out") or (step.get("output") or {}).get("max_tokens") or 300
        return float(out) / self.tg_tps(dev) + 2.0

    # ---------- live readings, holds, leases ----------
    def update_live(self, dev: str, online=None, cpu_c=None, batt_c=None, batt_pct=None, charging=None,
                    free_mb=None) -> None:
        """Store the readings given; None leaves a reading as it was."""
        new = {"online": online, "cpu_c": cpu_c, "batt_c": batt_c, "batt_pct": batt_pct, "charging": charging,
               "free_mb": free_mb}
        with self.lock:
            self.live.setdefault(dev, {}).update({k: v for k, v in new.items() if v is not None})

    def hold(self, dev: str, seconds: float, why: str = "") -> None:
        with self.lock:
            self.holds[dev] = (self.now() + seconds, why)

    def held(self) -> dict[str, str]:
        now = self.now()
        with self.lock:
            return {d: why for d, (until, why) in self.holds.items() if until > now}

    def lease(self, dev: str, step_id: str, seconds: float) -> None:
        with self.lock:
            self.leases[dev] = (step_id, self.now() + seconds)

    def release(self, dev: str) -> None:
        with self.lock:
            self.leases.pop(dev, None)

    def leased(self) -> dict[str, str]:
        now = self.now()
        with self.lock:
            return {d: sid for d, (sid, until) in self.leases.items() if until > now}

    def why_not(self, dev: str) -> str | None:
        """Why a device can't take work right now (heat, battery, RAM, offline, hold), or None."""
        lv = self.live.get(dev) or {}
        if lv.get("online") is False:
            return "offline"
        if dev in self.held():
            return "held: " + self.held()[dev]
        if lv.get("cpu_c") is not None and lv["cpu_c"] >= LIMITS["stop_cpu_c"]:
            return "cpu hot"
        if lv.get("batt_c") is not None and lv["batt_c"] >= LIMITS["stop_batt_c"]:
            return "battery hot"
        if lv.get("batt_pct") is not None and lv["batt_pct"] < LIMITS["low_batt_pct"] and not lv.get("charging"):
            return "low battery"
        if (self.devices.get(dev) or {}).get("charge_only") and lv.get("charging") is not True:
            return "dead battery: only while charging"
        if lv.get("free_mb") is not None and lv["free_mb"] < LIMITS["min_free_mb"]:
            return "low RAM"
        return None

    def candidates(self, kind: str, size: str, *, exclude=(), role: str = "step", include_leased: bool = False) -> list[str]:
        """Devices that may take a step of this kind and size class now. include_leased=True also lists devices
        that are only busy (they will free up), which the scheduler uses to decide between waiting and moving on."""
        need = contract.SIZES.get(size, contract.SIZES["M"])
        busy = set() if include_leased else set(self.leased())
        out = []
        for dev, d in sorted(self.devices.items()):
            if dev in exclude or dev in busy or role not in d["roles"] or d["size_b"] < need:
                continue
            if not self.open_for(dev, kind) or self.why_not(dev):
                continue
            out.append(dev)
        return out

    # ---------- report ----------
    def table(self) -> list[dict]:
        rows = []
        held, leased = self.held(), self.leased()
        for dev, d in sorted(self.devices.items()):
            c = self.current(dev)
            with self.lock:
                sk = self.db.execute("SELECT kind, ok, bad, first_ok, n, sum_s FROM skills WHERE device=? AND model=? "
                                     "ORDER BY kind", (dev, c[0] if c else dev)).fetchall()
            rows.append({"device": dev, "model": c[0] if c else None, "state": c[1] if c else None,
                         "size_b": d["size_b"], "family": d["family"], "cost": d["cost"],
                         "tg_tps": round(self.tg_tps(dev), 1), "live": dict(self.live.get(dev) or {}),
                         "held": held.get(dev), "leased": leased.get(dev), "why_not": self.why_not(dev),
                         "skills": {k: {"pass": round(ok / (ok + bad), 2) if ok + bad else None,
                                        "first_try": round(f / n, 2) if n else None,
                                        "mean_s": round(s / n, 1) if n else None, "n": n}
                                    for k, ok, bad, f, n, s in sk}})
        return rows
