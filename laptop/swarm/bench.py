"""Run llama-bench on a worker phone and record speed, free RAM and temperature.

  py bench.py P2 Huihui-Qwen3.5-2B-abliterated.Q8_0.gguf [more models...]
  py bench.py --tuned P2 MODEL...   same runs, as the tuned worker runs: the worker server is paused,
                                    and llama-bench gets nice -10 and the top-app scheduling group

For each model: pp128/tg64 at 2 threads, 4 threads, and the fast cores only (taskset).
While it runs, MemAvailable and temperatures are sampled every 2 s; under 400 MB free the run
is stopped and noted. Rows are appended to results/bench-raw.jsonl.
"""
from __future__ import annotations

import datetime as _dt
import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import provision as p

RESULTS = p.HERE / "results" / "bench-raw.jsonl"
MIN_FREE_MB = 400


def thermal_max(s: str) -> tuple[float | None, float | None]:
    """(hottest CPU-ish zone, battery) in degrees C."""
    t = p.parse_thermal(p.su(s, "for z in /sys/class/thermal/thermal_zone*; do "
                               "echo $(cat $z/type 2>/dev/null)=$(cat $z/temp 2>/dev/null); done", check=False))
    cpu = [v for k, v in t.items() if "cpu" in k.lower() or "tsens" in k.lower()]
    bat = p.parse_battery(p.sh(s, "dumpsys battery", check=False)).get("temperature_c")
    return (max(cpu) if cpu else (max(t.values()) if t else None)), bat


def sampler(s: str, stop: threading.Event, out: dict):
    while not stop.is_set():
        try:
            mem = p.parse_meminfo(p.sh(s, "cat /proc/meminfo", timeout=10)).get("MemAvailable", 0) // 1024
            cpu_t, _ = thermal_max(s)
        except Exception:
            stop.wait(2)
            continue
        out["min_free_mb"] = min(out.get("min_free_mb", 10**9), mem)
        if cpu_t is not None:
            out["max_cpu_c"] = max(out.get("max_cpu_c", -100), cpu_t)
        if mem < MIN_FREE_MB and not out.get("killed"):
            out["killed"] = f"free RAM {mem} MB < {MIN_FREE_MB} MB"
            p.su(s, "pkill -f [/]data/geeg/bin/llama-bench", check=False)
        stop.wait(2)


TUNED_PREFIX = ("for D in /dev/cpuset/top-app /dev/stune/top-app /dev/cpuctl/top-app; do "
                "[ -d $D ] && echo $$ > $D/tasks; done; renice -n -10 -p $$ >/dev/null; ")


def run_one(wid: str, w: dict, model: str, threads: int, cores: list[int] | None, tuned: bool = False) -> dict:
    s = w["serial"]
    cmd = (f"/data/geeg/bin/llama-bench -m /data/geeg/models/{model} -p 128 -n 64 -r 2 -t {threads} -o json")
    if cores:
        mask = sum(1 << c for c in cores)
        cmd = f"taskset {mask:x} {cmd}"
    if tuned:
        cmd = TUNED_PREFIX + "exec " + cmd
    cpu0, bat0 = thermal_max(s)
    stop, samp = threading.Event(), {}
    th = threading.Thread(target=sampler, args=(s, stop, samp), daemon=True)
    th.start()
    t0 = time.time()
    r = subprocess.run([p.ADB, "-s", s, "shell", f"su -c '{cmd}'"], capture_output=True, timeout=1800, creationflags=p.NO_WINDOW)
    stop.set()
    th.join(15)
    cpu1, bat1 = thermal_max(s)
    row = {"id": wid, "phone": w["model"], "model": model, "threads": threads, "tuned": tuned,
           "cores": cores or "any", "seconds": round(time.time() - t0), "at": _dt.datetime.now().isoformat(timespec="seconds"),
           "cpu_c_before": cpu0, "cpu_c_after": cpu1, "max_cpu_c": samp.get("max_cpu_c"),
           "battery_c_before": bat0, "battery_c_after": bat1, "min_free_mb": samp.get("min_free_mb")}
    out = r.stdout.decode(errors="replace")
    try:
        data = json.loads(out[out.index("["):out.rindex("]") + 1])
        for d in data:
            key = "pp128_tps" if d.get("n_prompt") else "tg64_tps"
            row[key] = round(d["avg_ts"], 2)
            row["model_size_mb"] = round(d.get("model_size", 0) / 1048576)
    except ValueError:
        row["error"] = samp.get("killed") or (r.stderr.decode(errors="replace")[-400:] or out[-400:]).strip()
    if samp.get("killed"):
        row["error"] = samp["killed"]
    return row


PAUSE_MIN = 120


def pause_worker(s: str, minutes: int = PAUSE_MIN) -> None:
    """A pause with an end (/data/geeg/pause-until), never the kill switch: if the bench dies (a cut, a stop), the
    phone serves again by itself when the time runs out. P8 was left switched off by a run that never resumed it."""
    p.su(s, f"echo $(( $(date +%s) + {minutes * 60} )) > /data/geeg/pause-until; chmod 644 /data/geeg/pause-until; "
            "pkill -f [/]data/geeg/bin/llama-server; sleep 3; sync; echo 3 > /proc/sys/vm/drop_caches", check=False)


def resume_worker(s: str) -> None:
    p.su(s, "rm -f /data/geeg/pause-until; pkill -f [g]eeg-worker.sh; sleep 1", check=False)
    p.su(s, "setsid sh /data/adb/service.d/geeg-worker.sh </dev/null >/dev/null 2>&1", check=False, timeout=60)


def main(argv: list[str]) -> int:
    tuned = bool(argv) and argv[0] == "--tuned"
    if tuned:
        argv = argv[1:]
    wid, models = argv[0], argv[1:]
    w = p.load_workers()[wid]
    insp = json.loads((p.GEEG_ROOT / "workers" / wid / "inspect.json").read_text())
    fast = insp["fast_cores"]
    RESULTS.parent.mkdir(exist_ok=True)
    if tuned:
        pause_worker(w["serial"])
    try:
        for m in models:
            for threads, cores in ((2, None), (4, None), (len(fast), fast)):
                if tuned:
                    pause_worker(w["serial"])  # renew the end time before each run
                row = run_one(wid, w, m, threads, cores, tuned)
                print(json.dumps(row), flush=True)
                with open(RESULTS, "a", encoding="utf-8") as f:
                    f.write(json.dumps(row) + "\n")
                time.sleep(20)  # let the phone cool a little between runs
    finally:
        if tuned:
            resume_worker(w["serial"])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
