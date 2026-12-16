"""One running log per worker phone (cfg 10:59Z): C:\\Geeg\\workers\\<ID>\\phone.log, JSON lines, appended, kept.

    import phonelog; phonelog.event("P3", "case", run="...", case="chat-d01", ms=1500, ok=False)
    py phonelog.py P3|all [--since 2h]          short summary per phone

Writers: testfarm and the eval runners (runs, cases, failures, crashes), the coordinator's per-minute USB watch
(adb drops and returns, battery and current every 5 min, and the phone's own worker/tune log lines: guard pauses
and resumes, memory guard, server restarts, model loaded, idle/work profile switches). Free text goes through the
privacy screen first; a trip writes "[withheld]". Never the N30. Writing never fails a caller.
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
ROOT = _DEFAULT = Path(os.environ.get("GEEG_ROOT", r"C:\Geeg")) / "workers"
TEXT_KEYS = ("text", "error", "stack", "why", "line", "answer")
_lock = threading.Lock()
_last: dict[tuple[str, str], float] = {}


def path(wid: str, root: Path | None = None) -> Path:
    return (root or ROOT) / wid / "phone.log"


def _under_test() -> bool:
    """Unit tests drive the runners with made-up phones named P1..P8: they must never write the real logs."""
    if os.environ.get("GEEG_PHONELOG_TESTS") == "real":
        return False
    return any("unittest" in str(x) or "pytest" in str(x) for x in sys.argv[:1])


def event(wid: str, kind: str, root: Path | None = None, now: float | None = None, **kw) -> None:
    if not re.fullmatch(r"P\d", wid or "") or (root is None and ROOT == _DEFAULT and _under_test()):
        return
    try:
        import privacy
        d = {"at": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now or time.time())), "event": kind}
        for k, v in kw.items():
            if v is None:
                continue
            if k in TEXT_KEYS:
                v = str(v)[:1500]
                if privacy.screen(v):
                    v = "[withheld]"
            d[k] = v
        p = path(wid, root)
        with _lock:
            p.parent.mkdir(parents=True, exist_ok=True)
            with p.open("a", encoding="utf-8") as f:
                f.write(json.dumps(d) + "\n")
    except Exception:  # noqa: BLE001  logging never breaks a run
        pass


def every(wid: str, kind: str, secs: float, now: float | None = None) -> bool:
    """True at most once per `secs` for this phone and kind (5-minute battery lines and the like)."""
    now = now or time.time()
    k = (wid, kind)
    if now - _last.get(k, 0) < secs:
        return False
    _last[k] = now
    return True


# ---- the phone's own logs ----
PATTERNS = [
    (r"heat guard: cpu (\d+) m°C battery (\d+) d°C, model server paused", "guard_pause",
     lambda m: {"cpu_c": int(m[1]) / 1000, "batt_c": int(m[2]) / 10}),
    (r"heat guard: cpu (\d+) m°C battery (\d+) d°C, resumed", "guard_resume",
     lambda m: {"cpu_c": int(m[1]) / 1000, "batt_c": int(m[2]) / 10}),
    (r"memory guard", "memory_guard", lambda m: {}),
    (r"geeg-worker starting", "worker_start", lambda m: {}),
    (r"starting (\S+\.gguf)", "model_loaded", lambda m: {"model": m[1]}),
    (r"paused until (\d+)", "eval_pause", lambda m: {"until": int(m[1])}),
    (r"pause over", "eval_pause_over", lambda m: {}),
    (r"profile (work|idle)", "profile", lambda m: {"mode": m[1]}),
    (r"charging (on|off)", "charge", lambda m: {"charging": m[1]}),
    (r"Wi-Fi restarted", "wifi_restart", lambda m: {}),
    (r"re-pinned", "repin", lambda m: {}),
]
PULL_CMD = "su -c 'tail -n 300 /data/geeg/worker.log; echo =====; tail -n 200 /data/geeg/tune/tune.log'"


def new_lines(lines: list[str], last: str | None) -> list[str]:
    if last and last in lines:
        return lines[len(lines) - lines[::-1].index(last):]
    return lines


def parse_phone_lines(lines: list[str]) -> list[tuple[str, dict, str]]:
    out = []
    for l in lines:
        for rx, kind, f in PATTERNS:
            m = re.search(rx, l)
            if m:
                out.append((kind, f(m), l[:30]))
                break
    return out


def pull(wid: str, serial: str, adb, root: Path | None = None) -> int:
    """Read the phone's worker and tune logs; write events for lines not seen before. -> events written."""
    root = root or ROOT
    state = root / wid / "phonelog.state.json"
    try:
        st = json.loads(state.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        st = {}
    raw = str(adb(serial, "shell", PULL_CMD))
    parts = raw.replace("\r\n", "\n").split("=====\n")
    n = 0
    for name, part in zip(("worker", "tune"), parts):
        lines = [l for l in part.splitlines() if l.strip()]
        if not lines:
            continue
        for kind, kw, when in parse_phone_lines(new_lines(lines, st.get(name))):
            event(wid, kind, root, phone_time=when, **kw)
            n += 1
        st[name] = lines[-1]
    try:
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_text(json.dumps(st), encoding="utf-8")
    except OSError:
        pass
    return n


# ---- summary ----
def since_s(arg: str | None) -> float | None:
    if not arg:
        return None
    m = re.fullmatch(r"(\d+)([mhd])", arg)
    return int(m[1]) * {"m": 60, "h": 3600, "d": 86400}[m[2]] if m else None


def summary(wid: str, since: float | None = None, root: Path | None = None, now: float | None = None) -> dict:
    now = now or time.time()
    cut = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now - since)) if since else ""
    rows = []
    try:
        for l in path(wid, root).read_text(encoding="utf-8").splitlines():
            try:
                d = json.loads(l)
            except ValueError:
                continue
            if d.get("at", "") >= cut:
                rows.append(d)
    except OSError:
        pass
    count = lambda *k: sum(1 for r in rows if r["event"] in k)  # noqa: E731
    last_batt = {**next((r for r in reversed(rows) if r["event"] == "vitals"), {}),
                 **next((r for r in reversed(rows) if r["event"] == "battery"), {})}
    slow = sorted((r for r in rows if r["event"] == "case" and r.get("ms")), key=lambda r: -r["ms"])[:3]
    return {"id": wid, "events": len(rows), "last": rows[-1]["at"] if rows else None,
            "last_state": {k: last_batt.get(k) for k in ("level", "ma", "status", "cpu_c", "batt_c", "mem_mb")
                           if last_batt.get(k) is not None},
            "crashes": count("crash"), "adb_drops": count("adb_drop"), "guard_pauses": count("guard_pause"),
            "memory_guard": count("memory_guard"), "failures": count("failure") + sum(
                1 for r in rows if r["event"] == "case" and r.get("ok") is False),
            "server_restarts": count("worker_start"),
            "slowest": [f"{r.get('case')} {round(r['ms'] / 1000, 1)} s" for r in slow]}


def window(wid: str, start: float, end: float | None = None, root: Path | None = None) -> dict:
    """phone.log counts for one run's time window (run.json "phone_log"); no phone time, local file only."""
    lo = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(start))
    hi = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(end or time.time()))
    rows = []
    try:
        for l in path(wid, root).read_text(encoding="utf-8").splitlines():
            try:
                d = json.loads(l)
            except ValueError:
                continue
            if lo <= d.get("at", "") <= hi:
                rows.append(d)
    except OSError:
        pass
    n = lambda *k: sum(1 for r in rows if r.get("event") in k)  # noqa: E731
    return {"crashes": n("crash"), "adb_drops": n("adb_drop"), "guard_pauses": n("guard_pause"),
            "memory_stops": n("memory_guard"),
            "sigill": sum(1 for r in rows if r.get("event") in ("crash", "sigill") and "SIGILL" in json.dumps(r))}


def run_window(ids, start: float, end: float | None = None, root: Path | None = None) -> dict:
    return {w: window(w, start, end, root) for w in sorted(ids)}


def summary_lines(ids: list[str], since: float | None = None, root: Path | None = None) -> list[str]:
    out = []
    for wid in ids:
        s = summary(wid, since, root)
        st = s["last_state"]
        out.append(f"{wid}: {s['events']} events, last {s['last'] or '-'}; "
                   f"battery {st.get('level', '?')}% {st.get('ma', '?')} mA {st.get('status', '')}, "
                   f"cpu {st.get('cpu_c', '?')} C; crashes {s['crashes']}, adb drops {s['adb_drops']}, "
                   f"guard pauses {s['guard_pauses']}, memory guard {s['memory_guard']}, failures {s['failures']}, "
                   f"server restarts {s['server_restarts']}"
                   + (f"; slowest {', '.join(s['slowest'])}" if s["slowest"] else ""))
    return out


ALL = [f"P{i}" for i in range(1, 9)]

if __name__ == "__main__":
    import argparse
    a = argparse.ArgumentParser()
    a.add_argument("phones")
    a.add_argument("--since")
    o = a.parse_args()
    for l in summary_lines(ALL if o.phones == "all" else o.phones.split(","), since_s(o.since)):
        print(l)
