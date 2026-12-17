"""Where a worker's idle power goes (coordinator, 10:41Z, step 1). Read-only: changes nothing on the phone.

    py idlemeasure.py P1,P4,P5,P7,P8 [seconds=120]

Per phone, model loaded and no job: every 10 s battery current and voltage (watts in or out), charge state; once:
governor and min/max/cur frequency per cluster, online cores, screen state, our wake lock, Doze state, top CPU users.
"""
from __future__ import annotations

import json
import re
import statistics
import sys
import time

import provision as p

ONCE = r"""
for c in /sys/devices/system/cpu/cpufreq/policy*; do echo "POL ${c##*/} $(cat $c/scaling_governor) $(cat $c/scaling_min_freq) $(cat $c/scaling_max_freq) $(cat $c/scaling_cur_freq) $(cat $c/related_cpus | tr ' ' ,)"; done
echo "ONLINE $(cat /sys/devices/system/cpu/online)"
echo "WAKELOCK $(cat /sys/power/wake_lock)"
echo "SCREEN $(dumpsys power | grep -m1 -E 'mWakefulness=' | tr -d ' ')"
echo "DOZE $(dumpsys deviceidle enabled 2>/dev/null | tr '\n' ' ')"
echo "BRIGHT $(settings get system screen_brightness)"
for f in /sys/devices/system/cpu/cpu*/core_ctl/min_cpus; do [ -f $f ] && echo "CORECTL $f $(cat $f)"; done
top -b -d 2 -n 2 -m 6 -o %CPU,ARGS 2>/dev/null | tail -6 | sed "s/^/TOP /"
"""
SAMPLE = ("echo $(cat /sys/class/power_supply/battery/current_now) $(cat /sys/class/power_supply/battery/voltage_now) "
          "$(cat /sys/class/power_supply/battery/status) $(cat /sys/class/power_supply/battery/capacity)")


def watts(cur: int, volt: int) -> float:
    """Battery power in watts; + means into the battery. current_now is µA (some phones mA), sign differs by maker."""
    a = cur / 1e6 if abs(cur) > 20000 else cur / 1e3
    v = volt / 1e6 if volt > 100000 else volt / 1e3
    return a * v


def measure(wid: str, secs: int = 120) -> dict:
    s = p.load_workers()[wid]["serial"]
    import tempfile, os
    with tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False, newline="\n") as t:
        t.write(ONCE)
    try:
        p.adb(s, "push", t.name, "/data/local/tmp/geeg-idle.sh", check=False)
    finally:
        os.unlink(t.name)
    once = str(p.su(s, "sh /data/local/tmp/geeg-idle.sh; rm -f /data/local/tmp/geeg-idle.sh", check=False, timeout=120))
    rows = []
    end = time.time() + secs
    while time.time() < end:
        out = str(p.su(s, SAMPLE, check=False)).split()
        if len(out) >= 4:
            rows.append((int(out[0]), int(out[1]), "_".join(out[2:-1]), int(out[-1])))
        time.sleep(10)
    w = [watts(c, v) for c, v, _, _ in rows]
    status = rows[-1][2] if rows else "?"
    return {"id": wid, "status": status, "level": rows[-1][3] if rows else None,
            "battery_w_median": round(statistics.median(w), 2) if w else None,
            "battery_w_range": [round(min(w), 2), round(max(w), 2)] if w else None,
            "volt": round(rows[-1][1] / 1e6, 2) if rows else None,
            "policies": re.findall(r"POL (\S+) (\S+) (\d+) (\d+) (\d+) (\S+)", once),
            "online": (re.search(r"ONLINE (\S+)", once) or [None, None])[1],
            "wakelock": (re.search(r"WAKELOCK (.*)", once) or [None, ""])[1].strip(),
            "screen": (re.search(r"SCREEN (\S*)", once) or [None, ""])[1],
            "doze": (re.search(r"DOZE (.*)", once) or [None, ""])[1].strip(),
            "brightness": (re.search(r"BRIGHT (\S+)", once) or [None, ""])[1],
            "core_ctl": re.findall(r"CORECTL \S*cpu(\d+)\S* (\d+)", once),
            "top": [l[4:].strip()[:90] for l in once.splitlines() if l.startswith("TOP ")]}


if __name__ == "__main__":
    secs = int(sys.argv[2]) if len(sys.argv) > 2 else 120
    for wid in sys.argv[1].split(","):
        print(json.dumps(measure(wid, secs)), flush=True)
