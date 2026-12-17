"""Geeg swarm coordinator (roadmap phase 18, first cut). Standard library + sqlite3 only.

Home network only: it listens on the laptop's LAN address (never 0.0.0.0) and every call but
GET /health needs  Authorization: Bearer <GEEG_SWARM_TOKEN>.

  workers   read from C:\\Geeg\\workers\\<ID>\\{worker.json,inspect.json} (written by provision.py);
            each worker's llama-server /health is polled every 10 s (last_seen, healthy).
  tasks     SQLite queue that survives restarts. A task is one chat completion sent to one worker.

API
  GET  /health                       {"service": "geeg-swarm"}  (no token)
  GET  /workers                      registry with last_seen / healthy
  POST /tasks                        {"prompt": "..."} or {"messages": [...]}, optional
                                     "worker": "P2", "max_tokens": 256, "max_attempts": 3, "thinking": false,
                                     "needs_approval": true, "verify": true
  GET  /tasks[?state=queued]         newest first (max 200)
  GET  /tasks/<id>
  POST /tasks/<id>/<action>          approve | verify | reject | pause | resume | cancel | retry

Run:  set GEEG_SWARM_TOKEN=<long random text> & py coordinator.py
Stop: Ctrl+C (running tasks go back to the queue on the next start).
"""
from __future__ import annotations

import hmac
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from agent_hub import AgentHub

HOST = os.environ.get("GEEG_SWARM_HOST", "192.168.1.7")
PORT = int(os.environ.get("GEEG_SWARM_PORT", "8770"))
GEEG_ROOT = Path(os.environ.get("GEEG_ROOT", r"C:\Geeg"))
WORKER_PORT = 8092
HEARTBEAT_S = 10
STALE_S = 35          # a worker not seen for this long is unhealthy
TASK_TIMEOUT_S = 600
MAX_BODY = 1_000_000

STATES = ("pending", "queued", "assigned", "running", "completed", "failed", "paused",
          "cancelled", "awaiting_approval", "awaiting_verification")
FINAL = {"completed", "failed", "cancelled"}
# state -> states it may move to
ALLOWED = {
    "pending": {"queued", "awaiting_approval", "cancelled"},
    "awaiting_approval": {"queued", "cancelled"},
    "queued": {"assigned", "paused", "cancelled"},
    "assigned": {"running", "queued", "paused", "cancelled"},
    "running": {"completed", "awaiting_verification", "queued", "failed", "cancelled"},
    "awaiting_verification": {"completed", "queued", "failed", "cancelled"},
    "paused": {"queued", "cancelled"},
    "failed": {"queued"},          # manual retry
    "completed": set(),
    "cancelled": set(),
}
ACTIONS = {  # action -> (allowed from, to)
    "approve": ({"awaiting_approval"}, "queued"),
    "verify": ({"awaiting_verification"}, "completed"),
    "reject": ({"awaiting_verification"}, "failed"),
    "pause": ({"queued", "assigned"}, "paused"),
    "resume": ({"paused"}, "queued"),
    "cancel": (set(STATES) - FINAL, "cancelled"),
    "retry": ({"failed"}, "queued"),
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS workers (
  id TEXT PRIMARY KEY, serial TEXT, ip TEXT, port INTEGER, token TEXT, ram_gb INTEGER,
  model TEXT, last_seen REAL, healthy INTEGER DEFAULT 0, last_error TEXT,
  cpu_c REAL, batt_c REAL, mem_mb INTEGER, cooling INTEGER DEFAULT 0, vitals_at REAL);
CREATE TABLE IF NOT EXISTS tasks (
  id INTEGER PRIMARY KEY AUTOINCREMENT, created REAL, updated REAL, state TEXT NOT NULL,
  request TEXT NOT NULL, want_worker TEXT, worker TEXT, attempts INTEGER DEFAULT 0,
  max_attempts INTEGER DEFAULT 3, not_before REAL DEFAULT 0, verify INTEGER DEFAULT 0,
  result TEXT, error TEXT);
CREATE TABLE IF NOT EXISTS task_events (
  task_id INTEGER, at REAL, from_state TEXT, to_state TEXT, note TEXT);
CREATE INDEX IF NOT EXISTS tasks_state ON tasks(state);
CREATE TABLE IF NOT EXISTS battery_log (
  worker TEXT, at REAL, health TEXT, status INTEGER, level INTEGER, temp_c REAL, voltage_mv INTEGER,
  charge_counter INTEGER, cycles INTEGER, flagged INTEGER, why TEXT);
CREATE TABLE IF NOT EXISTS battery_watch (worker TEXT, at REAL, temp_c REAL, busy INTEGER);
"""


class Store:
    """All SQLite access. One connection guarded by a lock (the coordinator is small)."""

    def __init__(self, path: str | Path):
        self.db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.executescript(SCHEMA)
            have = {r[1] for r in self.db.execute("PRAGMA table_info(workers)")}
            for col, typ in (("cpu_c", "REAL"), ("batt_c", "REAL"), ("mem_mb", "INTEGER"),
                             ("cooling", "INTEGER DEFAULT 0"), ("vitals_at", "REAL"), ("battery_flag", "TEXT"),
                             ("duty", "TEXT"), ("batt_level", "INTEGER"), ("batt_mv", "INTEGER"),
                             ("low_batt", "INTEGER DEFAULT 0")):
                if col not in have:  # databases made before heat-aware routing
                    self.db.execute(f"ALTER TABLE workers ADD COLUMN {col} {typ}")

    # ---- workers ----
    def upsert_worker(self, w: dict):
        with self.lock:
            self.db.execute(
                "INSERT INTO workers(id, serial, ip, port, token, ram_gb, model, duty) VALUES(?,?,?,?,?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET serial=excluded.serial, ip=excluded.ip, port=excluded.port, "
                "token=excluded.token, ram_gb=excluded.ram_gb, model=excluded.model, duty=excluded.duty",
                (w["id"], w.get("serial"), w.get("ip"), w.get("port", WORKER_PORT), w.get("token"),
                 w.get("ram_gb"), w.get("model"), w.get("duty")))

    def workers(self, with_token: bool = False) -> list[dict]:
        with self.lock:
            rows = [dict(r) for r in self.db.execute("SELECT * FROM workers ORDER BY id")]
        if not with_token:
            for r in rows:
                r.pop("token", None)
        return rows

    def mark_seen(self, wid: str, ok: bool, err: str | None = None, now: float | None = None):
        now = now or time.time()
        with self.lock:
            if ok:
                self.db.execute("UPDATE workers SET last_seen=?, healthy=1, last_error=NULL WHERE id=?", (now, wid))
            else:
                self.db.execute("UPDATE workers SET healthy=0, last_error=? WHERE id=?", (err, wid))

    def set_vitals(self, wid: str, v: dict, now: float | None = None):
        """Store a phone's temperatures and free RAM, and work out whether it must cool down first."""
        with self.lock:
            row = self.db.execute("SELECT cooling, low_batt FROM workers WHERE id=?", (wid,)).fetchone()
            cooling = is_cooling(v, bool(row and row["cooling"]))
            low = is_low_battery(v, bool(row and row["low_batt"]))
            self.db.execute("UPDATE workers SET cpu_c=?, batt_c=?, mem_mb=?, cooling=?, vitals_at=?, batt_level=?, "
                            "batt_mv=?, low_batt=? WHERE id=?",
                            (v.get("cpu_c"), v.get("batt_c"), v.get("mem_mb"), int(cooling), now or time.time(),
                             v.get("level"), v.get("batt_mv"), int(low), wid))
        return cooling

    # ---- tasks ----
    def add_task(self, request: dict, want_worker: str | None = None, max_attempts: int = 3,
                 needs_approval: bool = False, verify: bool = False) -> int:
        now = time.time()
        with self.lock:
            cur = self.db.execute(
                "INSERT INTO tasks(created, updated, state, request, want_worker, max_attempts, verify) "
                "VALUES(?,?,?,?,?,?,?)", (now, now, "pending", json.dumps(request), want_worker,
                                          max_attempts, int(verify)))
            tid = cur.lastrowid
            self._event(tid, None, "pending", "created")
            self.transition(tid, "awaiting_approval" if needs_approval else "queued")
        return tid

    def get(self, tid: int) -> dict | None:
        with self.lock:
            r = self.db.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
        return self._out(r) if r else None

    def list(self, state: str | None = None, limit: int = 200) -> list[dict]:
        with self.lock:
            if state:
                rows = self.db.execute("SELECT * FROM tasks WHERE state=? ORDER BY id DESC LIMIT ?", (state, limit))
            else:
                rows = self.db.execute("SELECT * FROM tasks ORDER BY id DESC LIMIT ?", (limit,))
            return [self._out(r) for r in rows]

    def events(self, tid: int) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.db.execute(
                "SELECT at, from_state, to_state, note FROM task_events WHERE task_id=? ORDER BY rowid", (tid,))]

    def transition(self, tid: int, to: str, note: str = "", expect: set | None = None, **fields) -> bool:
        """Move a task to `to` if allowed (and if its state is in `expect`, when given). Returns success."""
        with self.lock:
            r = self.db.execute("SELECT state FROM tasks WHERE id=?", (tid,)).fetchone()
            if not r:
                return False
            cur = r["state"]
            if (expect is not None and cur not in expect) or to not in ALLOWED[cur]:
                return False
            sets = ", ".join(f"{k}=?" for k in fields)
            self.db.execute(f"UPDATE tasks SET state=?, updated=?{', ' + sets if sets else ''} WHERE id=?",
                            (to, time.time(), *fields.values(), tid))
            self._event(tid, cur, to, note)
            return True

    def recover(self) -> int:
        """After a restart: work that was in flight goes back to the queue."""
        n = 0
        with self.lock:
            for r in self.db.execute("SELECT id FROM tasks WHERE state IN ('assigned','running')").fetchall():
                n += self.transition(r["id"], "queued", "coordinator restarted", worker=None)
        return n

    def next_queued(self, now: float) -> list[dict]:
        with self.lock:
            return [self._out(r) for r in self.db.execute(
                "SELECT * FROM tasks WHERE state='queued' AND not_before<=? ORDER BY id", (now,))]

    def busy_workers(self) -> set[str]:
        with self.lock:
            return {r["worker"] for r in self.db.execute(
                "SELECT worker FROM tasks WHERE state IN ('assigned','running') AND worker IS NOT NULL")}

    def _event(self, tid, frm, to, note):
        self.db.execute("INSERT INTO task_events VALUES(?,?,?,?,?)", (tid, time.time(), frm, to, note))

    @staticmethod
    def _out(r) -> dict:
        d = dict(r)
        d["request"] = json.loads(d["request"])
        d["verify"] = bool(d["verify"])
        return d


# ---------- workers on disk ----------

def load_worker_files(root: Path = GEEG_ROOT) -> list[dict]:
    out = []
    for d in sorted((root / "workers").glob("P*")):
        try:
            ident = json.loads((d / "worker.json").read_text())
            insp = json.loads((d / "inspect.json").read_text())
        except (OSError, ValueError):
            continue
        serve = json.loads((d / "serve.json").read_text()) if (d / "serve.json").exists() else {}
        usb = serve.get("usb_port")  # phones stay on USB: reach them through `adb forward` (cfg, 2026-12-15)
        out.append({"id": ident["id"], "serial": ident["serial"], "token": ident["token"],
                    "ip": "127.0.0.1" if usb else insp.get("wifi_ip"), "port": usb or WORKER_PORT,
                    "ram_gb": round(insp["mem"]["MemTotal"] / 1048576),
                    "model": serve.get("model"),
                    # "light": one job, then a long rest (P8: worn battery, cfg 2026-12-16)
                    "duty": serve.get("duty")})
    return out


# ---------- talking to a worker ----------

def http_json(url: str, token: str | None, body: dict | None = None, timeout: float = 5) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method="POST" if data else "GET")
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


def worker_url(w: dict) -> str:
    return f"http://{w['ip']}:{w['port'] or WORKER_PORT}"


ADB = os.environ.get("GEEG_ADB", r"C:\Android\sdk\platform-tools\adb.exe")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def ensure_forwards(workers: list[dict], run=subprocess.run) -> list[str]:
    """Re-create missing `adb forward tcp:<usb port> tcp:8092` links (lost when a phone reconnects
    or the adb server restarts). Returns the ids that were re-linked."""
    usb = [w for w in workers if w.get("ip") == "127.0.0.1" and w.get("serial")]
    if not usb:
        return []
    try:
        have = run([ADB, "forward", "--list"], capture_output=True, text=True, timeout=10,
                   creationflags=NO_WINDOW).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    fixed = []
    for w in usb:
        try:  # phone -> laptop coordinator, for the Termux agent
            rev = run([ADB, "-s", w["serial"], "reverse", "--list"], capture_output=True, text=True,
                      timeout=10, creationflags=NO_WINDOW).stdout
            if f"tcp:{PORT} tcp:{PORT}" not in (rev or ""):
                run([ADB, "-s", w["serial"], "reverse", f"tcp:{PORT}", f"tcp:{PORT}"],
                    capture_output=True, timeout=10, creationflags=NO_WINDOW)
        except (OSError, subprocess.SubprocessError):
            pass
        if f"{w['serial']} tcp:{w['port']} tcp:{WORKER_PORT}" not in have:
            try:
                run([ADB, "-s", w["serial"], "forward", f"tcp:{w['port']}", f"tcp:{WORKER_PORT}"],
                    capture_output=True, timeout=10, creationflags=NO_WINDOW)
                fixed.append(w["id"])
            except (OSError, subprocess.SubprocessError):
                pass
    return fixed


def heartbeat_once(store: Store, fetch=http_json, forward=ensure_forwards):
    forward(store.workers(with_token=True))
    for w in store.workers(with_token=True):
        if not w["ip"]:
            store.mark_seen(w["id"], False, "no Wi-Fi address")
            continue
        try:
            h = fetch(worker_url(w) + "/health", w["token"], timeout=4)
            store.mark_seen(w["id"], h.get("status") == "ok", None if h.get("status") == "ok" else json.dumps(h))
        except (OSError, ValueError) as e:
            store.mark_seen(w["id"], False, str(e)[:200])


# Heat and memory limits for handing out work, the same as the phone's own heat guard (geeg-worker.sh): a phone at
# 85 C CPU or 45 C battery, or under 400 MB free, is "cooling" and gets no new task until it is under 70 C CPU and
# 40 C battery again (and has the RAM back), so it doesn't flap.
HOT_CPU_C, HOT_BATT_C, COOL_CPU_C, COOL_BATT_C = 85.0, 45.0, 70.0, 40.0
# A 3 GB Moto idles at ~330 MB free with its model loaded; the phone itself stops the model under 300 MB.
MIN_FREE_MB = int(os.environ.get("GEEG_MIN_FREE_MB", "250"))
# Phones keep charging, but one about to die gets no work: under 20% or 3.5 V it is skipped until it is back over 35%.
LOW_PCT, LOW_MV, BACK_PCT = 20, 3500, 35


def is_low_battery(v: dict, was_low: bool) -> bool:
    lvl, mv = v.get("level"), v.get("batt_mv")
    if mv is not None and mv < LOW_MV:
        return True
    if lvl is None:
        return was_low
    return lvl < (BACK_PCT if was_low else LOW_PCT)
VITALS_EVERY_S = 30
# run as root (all workers are rooted): some phones hide thermal zones or the battery from the shell user.
# Labelled, so a value that can't be read doesn't shift the others.
VITALS_CMD = ("su -c 'M=0; for z in /sys/class/thermal/thermal_zone*; do case $(cat $z/type 2>/dev/null) in "
              "*lmh*|*limit*|*ibat*|*vbat*|*soc*|battery) continue ;; esac; v=$(cat $z/temp 2>/dev/null); "
              "[ -n \"$v\" ] && [ \"$v\" -gt \"$M\" ] 2>/dev/null && M=$v; done; "
              "echo c=$M b=$(cat /sys/class/power_supply/battery/temp 2>/dev/null) "
              "l=$(cat /sys/class/power_supply/battery/capacity 2>/dev/null) "
              "v=$(cat /sys/class/power_supply/battery/voltage_now 2>/dev/null) "
              "m=$(sed -n \"s/^MemAvailable: *\\([0-9]*\\).*/\\1/p\" /proc/meminfo) "
              "h=$(sed -n \"s/^HEAT_CPU_C=\\\"*\\([0-9]*\\).*/\\1/p\" /data/geeg/serve.conf 2>/dev/null | tail -1)'")


def is_cooling(v: dict, was_cooling: bool) -> bool:
    cpu, batt, mem = v.get("cpu_c"), v.get("batt_c"), v.get("mem_mb")
    hot_cpu = v.get("cpu_hot") or HOT_CPU_C   # the phone's own HEAT_CPU_C (speed plan step B), else 85
    cool_cpu = hot_cpu - (HOT_CPU_C - COOL_CPU_C)
    cpu_lim, batt_lim = (cool_cpu, COOL_BATT_C) if was_cooling else (hot_cpu, HOT_BATT_C)
    hot = (cpu is not None and cpu >= cpu_lim) or (batt is not None and batt >= batt_lim)
    return hot or (mem is not None and mem < MIN_FREE_MB)


def parse_vitals(out: str) -> dict:
    """`c=<cpu> b=<battery> m=<MemAvailable kB>` -> degrees C and MB. Kernels give m°C, d°C or °C for zones;
    the battery driver gives tenths of a degree."""
    def deg(x: int) -> float:
        return x / 1000 if x > 1000 else x / 10 if x > 150 else float(x)
    f = dict(re.findall(r"\b([cbmlvh])=(-?\d+)", out or ""))
    v = {}
    if int(f.get("c", 0)) > 0:
        v["cpu_c"] = round(deg(int(f["c"])), 1)
    if "b" in f:
        v["batt_c"] = round(int(f["b"]) / 10, 1)
    if "m" in f:
        v["mem_mb"] = int(f["m"]) // 1024
    if "l" in f:
        v["level"] = int(f["l"])
    if "h" in f and 70 <= int(f["h"]) <= 109:   # same bounds as the phone's guard
        v["cpu_hot"] = float(f["h"])
    if "v" in f and int(f["v"]) > 0:
        x = int(f["v"])
        v["batt_mv"] = x // 1000 if x > 100000 else x  # µV or mV
    return v


def read_vitals(serial: str, run=subprocess.run) -> dict:
    r = run([ADB, "-s", serial, "shell", VITALS_CMD], capture_output=True, text=True, timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return parse_vitals(r.stdout) if r.returncode == 0 else {}


IDLE_RISE_C, IDLE_WINDOW_S = 3.0, 600


def farm_held() -> set:
    """Phones the test farm or an in-app eval run holds (hold.json): busy, though no coordinator job shows it."""
    try:
        import testfarm
        return testfarm.held()
    except Exception:  # noqa: BLE001  a missing or odd hold file never stops the vitals loop
        return set()


def running_now(store, held=None) -> set:
    busy = set(store.busy_workers()) | (held or farm_held)()
    with store.lock:
        if store.db.execute("SELECT 1 FROM sqlite_master WHERE name='agent_tasks'").fetchone():
            busy |= {r[0] for r in store.db.execute("SELECT worker FROM agent_tasks WHERE state='running'")}
    return busy


def watch_light_duty(store, w: dict, v: dict, busy: set, stop, now: float) -> str | None:
    """Light-duty phones (worn battery): log battery temperature every reading; if it climbs 3 C or more over
    10 min while the phone does nothing, stop its worker and flag it for cfg. "Nothing" means no job and no farm or
    eval hold for the window and the 10 min before it: a phone cooling down from work warms its battery for a while
    (P8 was stopped on Dec 16 by heat left over from an in-app run)."""
    if v.get("batt_c") is None:
        return None
    with store.lock:
        store.db.execute("INSERT INTO battery_watch VALUES (?,?,?,?)", (w["id"], now, v["batt_c"], int(w["id"] in busy)))
        rows = store.db.execute("SELECT temp_c, busy FROM battery_watch WHERE worker=? AND at>=? ORDER BY at",
                                (w["id"], now - IDLE_WINDOW_S)).fetchall()
        worked = store.db.execute("SELECT 1 FROM battery_watch WHERE worker=? AND at>=? AND busy=1 LIMIT 1",
                                  (w["id"], now - 2 * IDLE_WINDOW_S)).fetchone()
        store.db.execute("DELETE FROM battery_watch WHERE at < ?", (now - 7 * 86400,))
    if len(rows) < 3 or worked:
        return None
    if rows[-1][0] - min(r[0] for r in rows) >= IDLE_RISE_C:
        why = f"battery warming while idle: {min(r[0] for r in rows)} -> {rows[-1][0]} C"
        with store.lock:
            store.db.execute("UPDATE workers SET battery_flag=? WHERE id=?", (why, w["id"]))
        stop(w["serial"])
        return why
    return None


def vitals_once(store, read=read_vitals, stop=None, now: float | None = None) -> dict:
    out = {}
    now = now or time.time()
    stop = stop or stop_worker
    busy = running_now(store)
    for w in store.workers():
        if not w.get("serial"):
            continue
        try:
            v = read(w["serial"])
        except (OSError, subprocess.SubprocessError):
            continue
        if v:
            out[w["id"]] = store.set_vitals(w["id"], v, now=now)
            try:
                import phonelog
                if phonelog.every(w["id"], "vitals", 300, now):
                    phonelog.event(w["id"], "vitals", cpu_c=v.get("cpu_c"), batt_c=v.get("batt_c"),
                                   mem_mb=v.get("mem_mb"), level=v.get("level"), batt_mv=v.get("batt_mv"))
            except Exception:  # noqa: BLE001
                pass
            if w.get("duty") == "light":
                watch_light_duty(store, w, v, busy, stop, now)
    return out


# ---- battery health, hourly ----
BATTERY_EVERY_S = 3600
HEALTH = {"1": "UNKNOWN", "2": "GOOD", "3": "OVERHEAT", "4": "DEAD", "5": "OVER_VOLTAGE", "6": "FAILURE", "7": "COLD"}
BATT_STOP_C, VOLT_MIN_MV, VOLT_MAX_MV = 50.0, 3300, 4550


def parse_battery(out: str) -> dict:
    """`dumpsys battery` -> the fields we keep. Cycle count only where the phone exposes it."""
    def field(name):
        m = re.search(rf"^\s*{name}:\s*(-?\d+)", out or "", re.M | re.I)
        return int(m.group(1)) if m else None
    h = field("health")
    b = {"health": HEALTH.get(str(h), str(h)) if h is not None else None, "status": field("status"),
         "level": field("level"), "voltage_mv": field("voltage"), "charge_counter": field("Charge counter"),
         "cycles": field("cycle count")}
    t = field("temperature")
    b["temp_c"] = t / 10 if t is not None else None
    return b


STOP_HEALTH = {"OVERHEAT", "OVER_VOLTAGE"}   # a worn ("DEAD") battery keeps working, by cfg's call 2026-12-16


def battery_problem(b: dict) -> str | None:
    """A reason to stop the phone's worker and flag it for cfg, or None."""
    if b.get("health") in STOP_HEALTH:
        return f"health {b['health']}"
    if b.get("temp_c") is not None and b["temp_c"] >= BATT_STOP_C:
        return f"battery {b['temp_c']} C"
    v = b.get("voltage_mv")
    if v and v > VOLT_MAX_MV:
        return f"voltage {v} mV"
    return None


def read_battery(serial: str, run=subprocess.run) -> dict:
    r = run([ADB, "-s", serial, "shell", "dumpsys battery"], capture_output=True, text=True, timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return parse_battery(r.stdout) if r.returncode == 0 else {}


def stop_worker(serial: str, run=subprocess.run):
    """Same kill switch as by hand: the worker script stops the model server and stays off across reboots.
    The file says who set it and when, so a phone found switched off can be traced (recover.py prints it)."""
    run([ADB, "-s", serial, "shell", "su -c 'echo \"coordinator battery check $(date -u +%FT%TZ)\" > /data/geeg/disable'"], capture_output=True, timeout=15,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def battery_once(store, read=read_battery, stop=stop_worker, now: float | None = None) -> dict:
    """Log each phone's battery; a phone whose battery looks failing is stopped and flagged for cfg."""
    now = now or time.time()
    flagged = {}
    for w in store.workers():
        if not w.get("serial"):
            continue
        try:
            b = read(w["serial"])
        except (OSError, subprocess.SubprocessError):
            continue
        if not b:
            continue
        why = battery_problem(b)
        with store.lock:
            store.db.execute("INSERT INTO battery_log VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                             (w["id"], now, b["health"], b["status"], b["level"], b["temp_c"], b["voltage_mv"],
                              b["charge_counter"], b["cycles"], int(bool(why)), why))
            if why:
                store.db.execute("UPDATE workers SET battery_flag=? WHERE id=?", (why, w["id"]))
        if why:
            stop(w["serial"])
            flagged[w["id"]] = why
    return flagged


def battery_report(store) -> list[dict]:
    with store.lock:
        return [dict(r) for r in store.db.execute(
            "SELECT b.* FROM battery_log b JOIN (SELECT worker, MAX(at) at FROM battery_log GROUP BY worker) l "
            "ON b.worker=l.worker AND b.at=l.at ORDER BY b.worker")]


def is_available(w: dict, now: float) -> bool:
    return (bool(w["healthy"]) and w["last_seen"] is not None and now - w["last_seen"] < STALE_S
            and not w.get("cooling") and not w.get("battery_flag") and not w.get("low_batt"))


from agent_hub import model_family  # noqa: E402  (one definition, shared with the pool's families)


def pick_checker(workers: list[dict], producer: str | None, producer_model: str | None, now: float,
                 busy=()) -> dict | None:
    """Never the phone that made the answer; a different model family first, then a free phone, then most RAM."""
    fam = model_family(producer_model) if producer_model else None
    ok = [w for w in workers if w["id"] != producer and is_available(w, now)]
    if not ok:
        return None
    return sorted(ok, key=lambda w: (fam is not None and model_family(w.get("model")) == fam,
                                     w["id"] in busy, -(w.get("ram_gb") or 0)))[0]


def build_chat_request(req: dict) -> dict:
    msgs = req.get("messages") or [{"role": "user", "content": req["prompt"]}]
    body = {"messages": msgs, "max_tokens": int(req.get("max_tokens", 256)), "stream": False,
            # Qwen3.5 thinks first by default and can spend every token on it; off unless asked
            "chat_template_kwargs": {"enable_thinking": bool(req.get("thinking", False))}}
    for k in ("temperature", "top_p", "stop"):
        if k in req:
            body[k] = req[k]
    return body


GATE_HOLDER = "dispatcher"  # the /tasks chat path's holder name in the shared gate


class Dispatcher:
    """Moves queued tasks onto free healthy workers, one task per worker at a time."""

    def __init__(self, store: Store, fetch=http_json, backoff_s: float = 15, max_busy: int | None = None,
                 other_busy=lambda: set(), gate=None):
        self.store, self.fetch, self.backoff_s = store, fetch, backoff_s
        # at most max_busy phones work at once, counting the agent jobs (other_busy) too; never above the shared
        # gate's cap (waves.MAX_LEASES, 3), whatever GEEG_MAX_BUSY says
        import waves
        mb = max_busy if max_busy is not None else int(os.environ.get("GEEG_MAX_BUSY", "3"))
        self.max_busy = min(mb, waves.MAX_LEASES)
        self.other_busy = other_busy
        # waves.SharedGate (main() passes the hub's): a chat job goes out only with a lease, never waiting for it,
        # so leases held by other processes (workerbake, testfarm, evalfarm, the split scheduler) count here too
        self.gate = gate

    def _lease(self, wid: str, tid) -> bool:
        if self.gate is None:
            return True
        try:
            lease, _why = self.gate.try_acquire(wid, GATE_HOLDER, f"task-{tid}")
        except (OSError, TimeoutError):
            return False
        return lease is not None

    def _release(self, wid: str, tid) -> None:
        if self.gate is None:
            return
        try:
            self.gate.release(wid, GATE_HOLDER, f"task-{tid}")
        except (OSError, TimeoutError):
            pass

    def tick(self, now: float | None = None) -> list[threading.Thread]:
        now = now or time.time()
        workers = {w["id"]: w for w in self.store.workers(with_token=True)}
        busy = self.store.busy_workers() | set(self.other_busy())
        started = []
        for t in self.store.next_queued(now):
            if len(busy & {wid for wid in workers if not wid[:1] in "LC"}) >= self.max_busy:
                break
            free = [w for wid, w in workers.items() if wid not in busy and is_available(w, now)
                    and (not t["want_worker"] or wid == t["want_worker"])]
            if not free:
                continue
            # coolest first (unknown counts as warm), then the most RAM
            free.sort(key=lambda w: (w.get("cpu_c") if w.get("cpu_c") is not None else 70.0, -(w["ram_gb"] or 0)))
            w = next((x for x in free if self._lease(x["id"], t["id"])), None)  # the shared gate's lease first
            if w is None:
                continue
            if not self.store.transition(t["id"], "assigned", w["id"], expect={"queued"}, worker=w["id"]):
                self._release(w["id"], t["id"])
                continue
            busy.add(w["id"])
            th = threading.Thread(target=self.run, args=(t, w), daemon=True)
            th.start()
            started.append(th)
        return started

    def run(self, t: dict, w: dict):
        stop = threading.Event()
        if self.gate is not None:  # keep the lease while the phone answers (renewed 4 times per lease)
            def beat():
                while not stop.wait(self.gate.ttl / 4):
                    try:
                        self.gate.renew(w["id"], GATE_HOLDER, f"task-{t['id']}")
                    except (OSError, TimeoutError):
                        pass
            threading.Thread(target=beat, daemon=True).start()
        try:
            self._run(t, w)
        finally:
            stop.set()
            self._release(w["id"], t["id"])

    def _run(self, t: dict, w: dict):
        tid = t["id"]
        if not self.store.transition(tid, "running", expect={"assigned"}, attempts=t["attempts"] + 1):
            return  # paused or cancelled meanwhile
        import privacy
        try:
            req = privacy.gate(build_chat_request(t["request"]), "tasks", w["id"])
        except privacy.Refused as e:
            self.store.transition(tid, "failed", str(e), expect={"running"}, error=str(e))
            return
        try:
            res = self.fetch(worker_url(w) + "/v1/chat/completions", w["token"], req, timeout=TASK_TIMEOUT_S)
            msg = res["choices"][0]["message"]
            text = msg["content"]
        except (OSError, ValueError, KeyError, IndexError, TypeError) as e:
            self.fail(tid, t["attempts"] + 1, t["max_attempts"], f"{w['id']}: {e}"[:500])
            return
        try:  # counts only, for the laptop's token log
            import swarmtokens
            swarmtokens.call(w["id"], "swarm", tid, timings=res.get("timings"), usage=res.get("usage"),
                             model=w.get("model"), kind="task")
        except Exception:
            pass
        result = json.dumps({"text": text, "reasoning": msg.get("reasoning_content"), "usage": res.get("usage"), "timings": res.get("timings"),
                             "worker": w["id"]})
        to = "awaiting_verification" if t["verify"] else "completed"
        self.store.transition(tid, to, w["id"], expect={"running"}, result=result, error=None)

    def fail(self, tid: int, attempts: int, max_attempts: int, err: str):
        if attempts < max_attempts:
            self.store.transition(tid, "queued", "retry: " + err, expect={"running"}, worker=None, error=err,
                                  not_before=time.time() + self.backoff_s * attempts)
        else:
            self.store.transition(tid, "failed", err, expect={"running"}, error=err)


# ---------- HTTP API ----------

def app_tokens(token: str, root: Path = GEEG_ROOT) -> list[str]:
    """The coordinator's own token, plus the laptop app's ("token" in C:\\Geeg\\laptop.json) so the app can call
    /jobs, /check and the rest as a client. Never printed."""
    out = [token]
    try:
        conf = json.loads((root / "laptop.json").read_text(encoding="utf-8"))
        out += [str(conf[k]) for k in ("token", "swarm_token") if len(str(conf.get(k) or "")) >= 24]
    except (OSError, ValueError):
        pass
    return out


ADMIN_TOKEN_FILE = "admin.token"


def admin_tokens(token: str = "", root: Path = GEEG_ROOT) -> list[str]:
    """Who may change /agent/settings (design 3.4, section 7): only the laptop-side admin token in
    C:\\Geeg\\admin.token (24+ characters), which never goes to a phone and is not the swarm token every laptop
    client holds. No file, no admin: every settings change is refused (403) until cfg writes one. `token` (the
    coordinator's own) is never an admin token."""
    try:
        t = (Path(root) / ADMIN_TOKEN_FILE).read_text(encoding="utf-8-sig").strip()
    except OSError:
        return []
    return [t] if len(t) >= 24 and t != token else []


def make_handler(store: Store, token: str, hub: AgentHub | None = None, root: Path | None = None):
    admins = admin_tokens(token, root or GEEG_ROOT)
    tokens = app_tokens(token, root or GEEG_ROOT) + admins  # the admin token may also read

    class H(BaseHTTPRequestHandler):
        server_version = "geeg-swarm"

        def log_message(self, *a):
            pass

        def send(self, code: int, obj):
            b = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def authed(self) -> bool:
            got = self.headers.get("Authorization", "").encode()
            if any(hmac.compare_digest(got, f"Bearer {t}".encode()) for t in tokens):
                return True
            self.send(401, {"error": "unauthorized"})
            return False

        def worker_token(self) -> bool:
            """The Authorization header is some worker phone's own token (not a laptop client's)."""
            got = self.headers.get("Authorization", "")
            if hub is None or any(hmac.compare_digest(got.encode(), f"Bearer {t}".encode()) for t in admins):
                return False
            return any(w.get("token") and hmac.compare_digest(got.encode(), f"Bearer {w['token']}".encode())
                       for w in hub.workers())

        def admin(self) -> bool:
            got = self.headers.get("Authorization", "").encode()
            if any(hmac.compare_digest(got, f"Bearer {t}".encode()) for t in admins):
                return True
            if self.worker_token() or any(hmac.compare_digest(got, f"Bearer {t}".encode()) for t in tokens):
                self.send(403, {"error": "admin token only"})
            else:
                self.send(401, {"error": "unauthorized"})
            return False

        def path_parts(self):
            p, _, q = self.path.partition("?")
            return [x for x in p.split("/") if x], dict(kv.partition("=")[::2] for kv in q.split("&") if kv)

        def do_GET(self):
            parts, q = self.path_parts()
            if parts == ["health"]:
                return self.send(200, {"service": "geeg-swarm"})
            if hub and parts == ["agent", "settings"] and self.worker_token():
                return self.send(403, {"error": "not for worker tokens"})
            if not self.authed():
                return
            if hub and parts[:1] == ["agent"]:
                if parts == ["agent", "tasks"]:
                    return self.send(200, hub.tasks())
                if len(parts) == 3 and parts[1] == "tasks" and parts[2].isdigit():
                    t = hub.task(int(parts[2]))
                    return self.send(200, t) if t else self.send(404, {"error": "no such task"})
                if parts == ["agent", "scorecard"]:
                    return self.send(200, hub.scorecard())
                if parts == ["agent", "proven"]:
                    return self.send(200, hub.proven())
                if parts == ["agent", "settings"]:
                    return self.send(200, hub.settings())
                if parts == ["agent", "battery"]:
                    return self.send(200, battery_report(store))
            if hub and parts == ["pool"]:  # the shared pool with states and counts (read-only, for the rule book)
                return self.send(200, hub.pool_view(q.get("state"), int(q.get("limit", 500))))
            if hub and len(parts) == 3 and parts[0] == "workers" and parts[2] == "ctx":  # hashes the phone holds
                return self.send(200, {"worker": parts[1], "held": hub.ctx.held(parts[1])})
            if parts == ["workers"]:
                now = time.time()
                return self.send(200, [dict(w, available=is_available(w, now)) for w in store.workers()])
            if parts == ["tasks"]:
                st = q.get("state")
                if st and st not in STATES:
                    return self.send(400, {"error": "unknown state"})
                return self.send(200, store.list(st))
            if len(parts) == 2 and parts[0] == "tasks" and parts[1].isdigit():
                t = store.get(int(parts[1]))
                return self.send(200, dict(t, events=store.events(t["id"]))) if t else self.send(404, {"error": "no such task"})
            self.send(404, {"error": "not found"})

        def do_POST(self):
            parts, _ = self.path_parts()
            phone = hub is not None and parts in (["agent", "next"], ["agent", "result"], ["agent", "memory"],
                                                  ["agent", "still"])
            if hub and parts == ["agent", "settings"]:  # switches: the admin token only (design section 7)
                if not self.admin():
                    return
            elif not phone and not self.authed():
                return
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_BODY:
                return self.send(413, {"error": "too large"})
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                return self.send(400, {"error": "bad json"})
            if phone:  # a phone's agent, authenticated with its own worker token
                w = hub.worker_for(str(body.get("id", "")), self.headers.get("Authorization", "")) \
                    if isinstance(body, dict) else None
                if not w:
                    return self.send(401, {"error": "unauthorized"})
                try:
                    if parts[1] == "still":  # a practice job asks whether to keep going
                        return self.send(200, hub.still(w, body.get("task")))
                    if parts[1] == "memory":  # the shared lesson pool, from the version this phone last saw
                        return self.send(200, hub.memory_since(w, body.get("since", 0)))
                    return self.send(200, hub.next_for(w) if parts[1] == "next" else hub.result(w, body))
                except ValueError as e:
                    return self.send(400, {"error": str(e)})
            if hub and len(parts) == 3 and parts[0] == "jobs" and parts[1].isdigit() and parts[2] == "outcome":
                try:
                    return self.send(200, hub.job_outcome(int(parts[1]), bool((body or {}).get("passed"))))
                except ValueError as e:
                    return self.send(404, {"error": str(e)})
            if hub and parts == ["jobs"]:  # a job part with context by fingerprint (README "Job parts")
                import ctxjobs
                try:
                    b = body if isinstance(body, dict) else {}
                    return self.send(200, hub.job(b, wait=bool(b.get("wait", True)),
                                                  timeout=float(b.get("timeout", 600))))
                except ctxjobs.Reject as e:
                    return self.send(e.code, e.body)
                except ValueError as e:
                    return self.send(400, {"error": str(e)})
            if hub and parts == ["check"]:  # another phone checks an answer (see README "Checking answers")
                if not isinstance(body, dict):
                    return self.send(400, {"error": "need a JSON object"})
                prod = body.get("producer")
                pmodel = body.get("producer_model") or next(
                    (w.get("model") for w in store.workers() if w["id"] == prod), None)
                w = pick_checker(store.workers(), prod, pmodel, time.time(), hub.busy())
                if not w:
                    return self.send(503, {"error": "no checker phone free", "pass": None})
                try:
                    return self.send(200, hub.check(body, w["id"], timeout=float(body.get("timeout", 300))))
                except ValueError as e:
                    return self.send(400, {"error": str(e)})
            if hub and parts == ["pool", "rules"]:  # rules pushed from the laptop's rule book
                return self.send(200, hub.pool_push((body or {}).get("rules") if isinstance(body, dict) else []))
            if hub and parts == ["agent", "settings"]:
                try:
                    return self.send(200, hub.settings(body if isinstance(body, dict) else {}))
                except ValueError as e:
                    return self.send(400, {"error": str(e)})
            if hub and parts in (["agent", "steer"], ["agent", "note"], ["agent", "cancel"]):  # cfg steers a task
                b = dict(body) if isinstance(body, dict) else {}
                if parts[1] == "cancel":
                    b["cancel"] = True
                try:
                    return self.send(200, hub.steer(b))
                except LookupError as e:
                    return self.send(404, {"error": str(e)})
                except ValueError as e:
                    return self.send(422 if "personal" in str(e) else 400, {"error": str(e)})
            if hub and parts == ["agent", "submit"]:
                try:
                    return self.send(200, hub.submit(body if isinstance(body, dict) else {}))
                except ValueError as e:
                    return self.send(400, {"error": str(e)})
            if parts == ["tasks"]:
                if not isinstance(body, dict) or not (isinstance(body.get("prompt"), str)
                                                      or isinstance(body.get("messages"), list)):
                    return self.send(400, {"error": "need prompt or messages"})
                import privacy
                why = privacy.screen({k: body.get(k) for k in ("prompt", "messages", "tags", "personal", "source")})
                if why:
                    return self.send(422, {"error": f"refused for worker phones ({why})"})
                want = body.get("worker")
                if want and want not in {w["id"] for w in store.workers()}:
                    return self.send(400, {"error": "unknown worker"})
                tid = store.add_task({k: body[k] for k in ("prompt", "messages", "max_tokens", "temperature",
                                                           "top_p", "stop", "thinking") if k in body},
                                     want, int(body.get("max_attempts", 3)),
                                     bool(body.get("needs_approval")), bool(body.get("verify")))
                return self.send(201, store.get(tid))
            if len(parts) == 3 and parts[0] == "tasks" and parts[1].isdigit() and parts[2] in ACTIONS:
                frm, to = ACTIONS[parts[2]]
                tid = int(parts[1])
                if not store.get(tid):
                    return self.send(404, {"error": "no such task"})
                extra = {"worker": None, "not_before": 0} if to == "queued" else {}
                if store.transition(tid, to, parts[2], expect=frm, **extra):
                    return self.send(200, store.get(tid))
                return self.send(409, {"error": f"cannot {parts[2]} a task that is {store.get(tid)['state']}"})
            self.send(404, {"error": "not found"})

    return H


def loop(fn, every: float, stop: threading.Event):
    while not stop.is_set():
        try:
            fn()
        except Exception as e:  # keep the coordinator alive; log and continue
            print("loop error:", e, file=sys.stderr)
        stop.wait(every)


def wipe_work_memory(which: str, run=subprocess.run) -> dict:
    """`py coordinator.py wipe-work-memory P3|all`: forget what the phone(s) learned, on the laptop and the phone."""
    from agent_hub import workmem
    store = Store(os.environ.get("GEEG_SWARM_DB") or GEEG_ROOT / "swarm.db")
    wm = workmem.WorkMemory(os.environ.get("GEEG_SWARM_DB") or GEEG_ROOT / "swarm.db")
    out = {}
    for w in store.workers():
        if which not in ("all", w["id"]):
            continue
        out[w["id"]] = {"laptop_items": wm.wipe(w["id"])}
        if w.get("serial"):
            r = run([ADB, "-s", w["serial"], "shell", "su -c 'rm -f /data/data/com.termux/files/home/geeg/work_memory.db'"],
                    capture_output=True, text=True, timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            out[w["id"]]["phone"] = "wiped" if r.returncode == 0 else (r.stderr or r.stdout).strip()[:200]
    if which == "all":
        out["rest"] = wm.wipe()
    wm.close()
    store.db.close()
    return out


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "wipe-work-memory":
        print(json.dumps(wipe_work_memory(sys.argv[2] if len(sys.argv) > 2 else "all"), indent=2))
        return 0
    token = os.environ.get("GEEG_SWARM_TOKEN", "")
    if len(token) < 24:
        print("set GEEG_SWARM_TOKEN to at least 24 random characters", file=sys.stderr)
        return 2
    if HOST in ("0.0.0.0", "::", ""):
        print("refusing to listen on every interface; set GEEG_SWARM_HOST to the LAN address", file=sys.stderr)
        return 2
    store = Store(os.environ.get("GEEG_SWARM_DB") or GEEG_ROOT / "swarm.db")
    for w in load_worker_files():
        store.upsert_worker(w)
    print(f"recovered {store.recover()} in-flight task(s)")
    stop = threading.Event()
    hub_ref = {}
    import waves  # the shared power gate (design 3.12): one SharedGate for the hub and the chat dispatcher
    # heavy.lock held by anyone (this process too: teacher2's reference runs) stops new phone starts (3.13); charge
    # and heat from the coordinator's own workers table
    phone_state = waves.PhoneState(os.environ.get("GEEG_SWARM_DB") or GEEG_ROOT / "swarm.db")
    gate = waves.SharedGate(heavy=waves.heavy_any, charge=phone_state.charge, heat=phone_state.heat)
    disp = Dispatcher(store, other_busy=lambda: hub_ref["hub"].busy() if "hub" in hub_ref else set(), gate=gate)
    threading.Thread(target=loop, args=(lambda: heartbeat_once(store), HEARTBEAT_S, stop), daemon=True).start()
    threading.Thread(target=loop, args=(lambda: vitals_once(store), VITALS_EVERY_S, stop), daemon=True).start()
    threading.Thread(target=loop, args=(lambda: battery_once(store), BATTERY_EVERY_S, stop), daemon=True).start()
    threading.Thread(target=loop, args=(disp.tick, 1, stop), daemon=True).start()
    if os.environ.get("GEEG_USB_LOG", "1") == "1":  # per minute: phones on USB (drops/returns) and charge draw
        import charging
        import provision

        def _adb(serial, *args):
            cmd = [str(provision.ADB)] + (["-s", serial] if serial else []) + list(args)
            return subprocess.run(cmd, capture_output=True, text=True, timeout=20,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        watch = charging.UsbWatch()
        threading.Thread(target=loop, args=(lambda: charging.once(
            {w["id"]: w for w in load_worker_files() if w.get("serial")}, _adb, watch,
            log=lambda m: print(time.strftime("%FT%T"), m, flush=True)), 60, stop), daemon=True).start()
    # a phone gets an agent job only with a lease (design 3.12)
    hub = AgentHub(store.db, store.lock, lambda: store.workers(with_token=True), other_busy=store.busy_workers,
                   workmem_path=os.environ.get("GEEG_SWARM_DB") or GEEG_ROOT / "swarm.db", gate=gate)
    hub_ref["hub"] = hub
    threading.Thread(target=loop, args=(hub.backup_memory, 86400, stop), daemon=True).start()  # pool -> D:\Geeg\archive
    suite_file = Path(__file__).resolve().parent / "suite" / "suite.json"
    suite = json.loads(suite_file.read_text(encoding="utf-8")) if suite_file.exists() else {}
    threading.Thread(target=loop, args=(lambda: hub.practice_once(store.workers(), suite, available=is_available),
                                        60, stop), daemon=True).start()  # practice while the queue is empty
    import teacher  # failed/slow jobs -> lessons in the pool (TEACHER=claude|local|off)
    teach = teacher.Teacher(store.db, store.lock)
    import teacher2  # teacher_diag on: teacher v2 (clustered packets to Opus through the helm) instead, never local
    teach2 = teacher2.Teacher2(store.db, store.lock, leases=gate.leases)  # reference runs wait for no lease
    threading.Thread(target=loop, args=(lambda: teach2.run_once() if teach2.on() else teach.run_once(hub.wm), 120,
                                        stop), daemon=True).start()
    srv = ThreadingHTTPServer((HOST, PORT), make_handler(store, token, hub))
    if HOST != "127.0.0.1":  # phones reach the coordinator over USB: adb reverse -> laptop 127.0.0.1
        lo = ThreadingHTTPServer(("127.0.0.1", PORT), make_handler(store, token, hub))
        threading.Thread(target=lo.serve_forever, daemon=True).start()
    print(f"geeg-swarm on http://{HOST}:{PORT}  workers: {[w['id'] for w in store.workers()]}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    stop.set()
    return 0


if __name__ == "__main__":
    sys.exit(main())
