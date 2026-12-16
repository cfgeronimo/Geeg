"""A trace that survives a sudden power cut, to find what makes this laptop shut off (cfg, 2026-12-16).

Three files in C:\\Geeg, all written with a flush to the disk itself:
  crash_trace.csv    one line every 5 s: graphics card (heat, watts, load, memory, what is on it), processor load and
                     heat, free memory, mains or battery, phones on adb, USB devices, the heavy lock, answers being
                     written by the laptop model, busy workers, the last request
  crash_events.log   one line the moment something starts or ends: a request arriving, the laptop model starting or
                     finishing an answer, the heavy lock taken or given back, the service starting or stopping
  crash_report.txt   after each start: one entry per stop that was not a clean one, with the last two minutes before it

Nothing here leaves the laptop. Request text is cut to 80 characters.
"""
from __future__ import annotations

import csv
import io
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

EVERY_S = 5
SLOW_EVERY_S = 30
GAP_S = 45                  # no line for this long, then a start without a stop before it: the laptop went down
WINDOW_S = 120
MAX_BYTES = 20 * 2 ** 20
FIELDS = ["time", "gpu_c", "gpu_w", "gpu_load", "vram_mb", "gpu_apps", "cpu_load", "cpu_c", "ram_free_gb", "ac", "battery",
          "adb", "usb", "heavy", "l1_writing", "busy", "last"]
HIDDEN = 0x08000000 if os.name == "nt" else 0
_lock = threading.Lock()
_notes: dict[str, str] = {}
_slow: dict[str, str] = {}
_cpu = [None]


def folder() -> Path | None:
    """Where the trace lives; None switches it off (tests, other systems) unless GEEG_CRASH_DIR is set."""
    if os.environ.get("GEEG_CRASH_DIR"):
        return Path(os.environ["GEEG_CRASH_DIR"])
    if sys.platform == "win32" and "unittest" not in sys.modules:
        return Path(r"C:\Geeg")
    return None


def _append(name: str, line: str, d: Path | None = None) -> bool:
    d = d or folder()
    if d is None:
        return False
    try:
        with _lock:
            p = d / name
            if name.endswith(".csv") and (not p.exists() or p.stat().st_size == 0):
                line = ",".join(FIELDS) + "\n" + line
            elif p.exists() and p.stat().st_size > MAX_BYTES:
                os.replace(p, p.with_suffix(p.suffix + ".old"))
            with open(p, "a", encoding="utf-8") as f:
                f.write(line)
                f.flush()
                os.fsync(f.fileno())
        return True
    except OSError:
        return False


def stamp(t: float | None = None) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t or time.time()))


def event(text: str, d: Path | None = None) -> bool:
    """One line now, on the disk before this returns. Never raises."""
    return _append("crash_events.log", f"{stamp()} {' '.join(str(text).split())[:200]}\n", d)


def note(key: str, value: str):
    """Something every trace line should carry from now on (the last request, for one)."""
    _notes[key] = " ".join(str(value).split())[:120]


# ----- readings -----
def _run(cmd: list[str], timeout: float = 10, run=subprocess.run) -> str:
    try:
        return run(cmd, capture_output=True, text=True, timeout=timeout, creationflags=HIDDEN).stdout or ""
    except (OSError, subprocess.SubprocessError, ValueError):
        return ""


def gpu(run=subprocess.run) -> dict:
    out = _run(["nvidia-smi", "--query-gpu=temperature.gpu,power.draw,utilization.gpu,memory.used", "--format=csv,noheader,nounits"], run=run)
    cells = [x.strip() for x in (out.strip().splitlines() or [""])[0].split(",")]
    d = dict(zip(("gpu_c", "gpu_w", "gpu_load", "vram_mb"), cells)) if len(cells) >= 4 else {}
    apps = _run(["nvidia-smi", "--query-compute-apps=process_name,used_memory", "--format=csv,noheader,nounits"], run=run)
    names = []
    for line in apps.strip().splitlines():
        a = [x.strip() for x in line.split(",")]
        if a and a[0]:
            names.append(a[0].replace("\\", "/").rsplit("/", 1)[-1] + (f":{a[1]}" if len(a) > 1 else ""))
    d["gpu_apps"] = " ".join(names)
    return d


def cpu_load() -> str:
    """Percent of all cores busy since the last call."""
    try:
        if sys.platform == "win32":
            import ctypes

            class FT(ctypes.Structure):
                _fields_ = [("lo", ctypes.c_ulong), ("hi", ctypes.c_ulong)]
            i, k, u = FT(), FT(), FT()
            if not ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(i), ctypes.byref(k), ctypes.byref(u)):
                return ""
            idle, total = (i.hi << 32) + i.lo, (k.hi << 32) + k.lo + (u.hi << 32) + u.lo      # kernel time includes idle
        else:
            v = [int(x) for x in Path("/proc/stat").read_text().splitlines()[0].split()[1:8]]
            idle, total = v[3] + v[4], sum(v)
        last, _cpu[0] = _cpu[0], (idle, total)
        if not last or total == last[1]:
            return ""
        return f"{100 * (1 - (idle - last[0]) / (total - last[1])):.0f}"
    except (OSError, ValueError, AttributeError, IndexError):
        return ""


def power() -> dict:
    """Mains or battery, and the battery's charge. A cut with 'ac' at 1 and a charged battery is not a flat battery."""
    try:
        if sys.platform != "win32":
            return {}
        import ctypes

        class S(ctypes.Structure):
            _fields_ = [("ac", ctypes.c_ubyte), ("flag", ctypes.c_ubyte), ("pct", ctypes.c_ubyte), ("res", ctypes.c_ubyte),
                        ("life", ctypes.c_ulong), ("full", ctypes.c_ulong)]
        s = S()
        if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(s)):
            return {}
        return {"ac": str(s.ac) if s.ac in (0, 1) else "", "battery": str(s.pct) if s.pct <= 100 else ""}
    except (OSError, AttributeError):
        return {}


def adb_path() -> str:
    """The first that exists: GEEG_ADB, C:\\adb\\adb.exe (this laptop), adb on the path, the SDK's copy."""
    for p in (os.environ.get("GEEG_ADB"), r"C:\adb\adb.exe", shutil.which("adb"), r"C:\Android\sdk\platform-tools\adb.exe"):
        if p and os.path.exists(p):
            return p
    return "adb"


def adb_count(run=subprocess.run) -> str:
    out = _run([adb_path(), "devices"], 8, run)
    if "List of devices" not in out:
        return ""
    return str(sum(1 for ln in out.splitlines()[1:] if ln.strip().endswith("\tdevice")))


SLOW_PS = ("$t=(Get-CimInstance Win32_PerfFormattedData_Counters_ThermalZoneInformation -ErrorAction SilentlyContinue | "
           "Measure-Object Temperature -Maximum).Maximum; "
           "$u=@(Get-PnpDevice -PresentOnly -Class USB -ErrorAction SilentlyContinue).Count; \"$t,$u\"")


def slow_once(run=subprocess.run):
    """Processor heat (the thermal zone, in kelvin) and the count of USB devices: slower to ask, so every 30 s."""
    if sys.platform != "win32":
        return
    cells = (_run(["powershell", "-NoProfile", "-NonInteractive", "-Command", SLOW_PS], 25, run).strip().splitlines() or [""])[-1].split(",")
    try:
        k = float(cells[0])
        _slow["cpu_c"] = f"{k - 273.15:.0f}" if k > 200 else f"{k:.0f}"
    except (ValueError, IndexError):
        _slow["cpu_c"] = ""
    _slow["usb"] = cells[1].strip() if len(cells) > 1 and cells[1].strip().isdigit() else ""


def sample(state=None, run=subprocess.run) -> dict:
    import heavy
    d = {"time": stamp(), **gpu(run), "cpu_load": cpu_load(), **power(), "adb": adb_count(run), **_slow}
    free = heavy.free_ram_gb()
    d["ram_free_gb"] = f"{free:.1f}" if free is not None else ""
    h = heavy.holder()
    d["heavy"] = f"{h['who']}: {h['what']}" if h else ""
    try:
        d.update(state() if state else {})
    except Exception:      # the trace must never stop because the app's own state could not be read
        pass
    d["last"] = _notes.get("last", "")
    _latest.clear()
    _latest.update(d, _at=time.time())
    return d


_latest: dict = {}


def gpu_c(max_age: float = 20.0) -> float | None:
    """The graphics card's temperature from the newest trace line, or None when there is no fresh reading."""
    try:
        if time.time() - _latest.get("_at", 0) > max_age:
            return None
        return float(_latest.get("gpu_c") or "")
    except (TypeError, ValueError):
        return None


def line(d: dict) -> str:
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\n").writerow([str(d.get(k, "")) for k in FIELDS])
    return buf.getvalue()


def once(state=None, d: Path | None = None, run=subprocess.run) -> bool:
    return _append("crash_trace.csv", line(sample(state, run)), d)


# ----- after a start: what happened before each stop that was not a clean one -----
def _t(s: str) -> float | None:
    try:
        return time.mktime(time.strptime(s[:19], "%Y-%m-%d %H:%M:%S"))
    except ValueError:
        return None


def read_trace(d: Path) -> list[dict]:
    rows = []
    for name in ("crash_trace.csv.old", "crash_trace.csv"):
        try:
            with open(d / name, encoding="utf-8", newline="") as f:
                for r in csv.DictReader(f):
                    t = _t(r.get("time") or "")
                    if t:
                        rows.append(dict(r, t=t))
        except OSError:
            pass
    return rows


def read_events(d: Path) -> list[tuple[float, str]]:
    out = []
    for name in ("crash_events.log.old", "crash_events.log"):
        try:
            for ln in (d / name).read_text(encoding="utf-8", errors="replace").splitlines():
                t = _t(ln)
                if t:
                    out.append((t, ln[20:]))
        except OSError:
            pass
    return out


def stops(rows: list[dict], events: list[tuple[float, str]]) -> list[float]:
    """Times of the last trace line before each unclean stop: a gap in the trace with no 'service stop' inside it."""
    out = []
    for a, b in zip(rows, rows[1:]):
        if b["t"] - a["t"] > GAP_S and not any(a["t"] - EVERY_S <= t <= b["t"] and x.startswith("service stop") for t, x in events):
            out.append(a["t"])
    return out


def _num(rows, key):
    v = []
    for r in rows:
        try:
            v.append(float(r.get(key) or ""))
        except ValueError:
            pass
    return v


def describe(at: float, rows: list[dict], events: list[tuple[float, str]], windows: str = "") -> str:
    win = [r for r in rows if at - WINDOW_S <= r["t"] <= at]
    last = win[-1] if win else {}
    parts = [f"== Stopped without a clean shutdown; last trace line {stamp(at)}"]
    for key, label, unit in (("gpu_c", "graphics card heat", " C"), ("gpu_w", "graphics card power", " W"), ("gpu_load", "graphics card load", "%"),
                             ("vram_mb", "graphics memory", " MB"), ("cpu_load", "processor load", "%"), ("cpu_c", "processor heat", " C"),
                             ("ram_free_gb", "free memory", " GB")):
        v = _num(win, key)
        if v:
            parts.append(f"{label}: last {last.get(key) or '?'}{unit}, highest {max(v):g}{unit}, lowest {min(v):g}{unit} in the last 2 minutes")
    parts.append(f"mains: {last.get('ac') or '?'} (1 = plugged in), battery {last.get('battery') or '?'}%")
    for key, label in (("adb", "phones on adb"), ("usb", "USB devices")):
        seen = [r.get(key) for r in rows if at - 600 <= r["t"] <= at and r.get(key)]
        if seen:
            parts.append(f"{label}: {seen[-1]} at the end" + (f", was {seen[0]} ten minutes before" if seen[0] != seen[-1] else ", unchanged for ten minutes"))
    for key, label in (("gpu_apps", "on the graphics card"), ("heavy", "heavy lock"), ("l1_writing", "answers the laptop model was writing"),
                       ("busy", "busy workers"), ("last", "last request")):
        parts.append(f"{label}: {last.get(key) or 'none'}")
    ev = [f"  {stamp(t)[11:]} {x}" for t, x in events if at - WINDOW_S <= t <= at + EVERY_S * 2]
    parts.append("events in the last 2 minutes:" + ("\n" + "\n".join(ev[-25:]) if ev else " none"))
    if windows.strip():
        parts.append("Windows event log around it:\n" + "\n".join("  " + ln for ln in windows.strip().splitlines()[:30]))
    return "\n".join(parts) + "\n\n"


WIN_PS = ("Get-WinEvent -FilterHashtable @{{LogName='System'; StartTime=[datetime]'{a}'; EndTime=[datetime]'{b}'}} -ErrorAction SilentlyContinue | "
          "Where-Object {{ $_.Id -in 41,6008,1001,219 -or $_.ProviderName -match 'WHEA|USB|Kernel-PnP|Kernel-Power|Kernel-Processor-Power|Display|nvlddmkm|ACPI' }} | "
          "Sort-Object TimeCreated | Select-Object -Last 30 | "
          "ForEach-Object {{ '{{0}} {{1}} {{2}} {{3}}' -f $_.TimeCreated.ToString('HH:mm:ss'), $_.ProviderName, $_.Id, (($_.Message -split \"`n\")[0]) }}")


def windows_events(at: float, run=subprocess.run) -> str:
    """The System log from ten minutes before the stop to five after: power, hardware errors, USB and display drivers."""
    if sys.platform != "win32":
        return ""
    f = lambda t: time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(t))      # noqa: E731
    return _run(["powershell", "-NoProfile", "-NonInteractive", "-Command", WIN_PS.format(a=f(at - 600), b=f(at + 300))], 60, run)


def report(d: Path | None = None, win=windows_events) -> int:
    """Adds an entry for every unclean stop not yet written up. -> how many were added."""
    d = d or folder()
    if d is None:
        return 0
    rows, events = read_trace(d), read_events(d)
    try:
        done = (d / "crash_report.txt").read_text(encoding="utf-8", errors="replace")
    except OSError:
        done = ""
    n = 0
    for at in stops(rows, events):
        if f"last trace line {stamp(at)}" in done:
            continue
        try:
            w = win(at)
        except Exception:
            w = ""
        n += _append("crash_report.txt", describe(at, rows, events, w), d)
    return n


def start(state=None, stop: threading.Event | None = None) -> bool:
    """Starts the trace (two quiet threads) and writes up earlier stops. False when the trace is switched off here."""
    d = folder()
    if d is None:
        return False
    stop = stop or threading.Event()
    once(state, d)                      # a first line, so the gap since the last one is on record
    event("service start", d)

    def fast():
        while not stop.wait(EVERY_S):
            once(state, d)

    def slow():
        try:
            report(d)
        except Exception as e:
            event("crash report failed: " + str(e)[:120], d)
        while True:
            slow_once()
            if stop.wait(SLOW_EVERY_S):
                break
    threading.Thread(target=fast, daemon=True, name="crash-trace").start()
    threading.Thread(target=slow, daemon=True, name="crash-trace-slow").start()
    return True
