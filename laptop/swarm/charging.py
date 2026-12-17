"""Phone charging on the hub: a per-minute log of USB links and charge draw, and a charging rotation rule.

The hub has its own power supply (cfg, 2026-12-16), so the phones don't charge from the laptop. What is logged each
minute in the coordinator log (light, read-only):
    usb: 8 phones (+N30) | P3 gone 00:51:32 | P3 back 00:58:10
    draw: total 2140 mA in (P1 13, P2 582, ...) | low and barely charging: P1 31% 13 mA
`total` is the sum of each phone's USB input current (usb/input_current_now) or, where a kernel has none, its battery
charge current while charging. If that total plateaus while several phones are low and barely charging, the hub's
supply is the limit: then the rotation (lowest battery first, at most 3 at once) would help; it is OFF by default
(GEEG_CHARGE_ROTATION=1 to plan it; nothing is applied to phones here).
"""
from __future__ import annotations

import os
import re
import time

MAX_ON = int(os.environ.get("GEEG_CHARGE_MAX_ON", "3"))
ALWAYS_BELOW, YIELD_ABOVE, CAP = 25, 60, 80
ROTATION_ON = os.environ.get("GEEG_CHARGE_ROTATION", "0") == "1"
READ_CMD = ("su -c 'B=/sys/class/power_supply/battery; U=/sys/class/power_supply/usb; "
            "echo l=$(cat $B/capacity) s=$(cat $B/status | tr -d \" \") i=$(cat $B/current_now) "
            "u=$(cat $U/input_current_now 2>/dev/null)'")


def plan(phones: list[dict], max_on: int = MAX_ON) -> set[str]:
    """Which phones may charge now. Under 25% always; otherwise lowest battery first up to max_on; over 60% yields
    (and at the 80% cap a phone isn't charging anyway)."""
    low = {p["id"] for p in phones if p.get("level") is not None and p["level"] < ALWAYS_BELOW}
    rest = sorted((p for p in phones if p["id"] not in low and p.get("level") is not None
                   and p["level"] <= YIELD_ABOVE), key=lambda p: (p["level"], p["id"]))
    out = set(low)
    for p in rest:
        if len(out) >= max_on:
            break
        out.add(p["id"])
    return out


def parse(out: str) -> dict:
    """`l=31 s=Charging i=-582000 u=509945` -> level, status, battery mA (+ in), USB input mA."""
    v = dict(re.findall(r"(\w)=(\S*)", out))

    def num(k):
        try:
            return int(v.get(k, ""))
        except ValueError:
            return None
    i, u = num("i"), num("u")
    st = v.get("s", "")
    bat_ma = abs(i) // 1000 if i is not None and st == "Charging" else 0
    return {"level": num("l"), "status": st, "battery_ma": bat_ma,
            "usb_ma": (u // 1000) if u is not None else None}


def draw_line(readings: dict) -> str:
    """One log line: total estimated draw and the phones that are low but barely charging."""
    parts, total, starved = [], 0, []
    for wid in sorted(readings):
        r = readings[wid]
        ma = r["usb_ma"] if r.get("usb_ma") is not None else r["battery_ma"]
        total += ma
        parts.append(f"{wid} {ma}")
        if r.get("level") is not None and r["level"] < 40 and r["battery_ma"] < 100:
            starved.append(f"{wid} {r['level']}% {r['battery_ma']} mA")
    line = f"draw: total {total} mA in ({', '.join(parts)})"
    return line + (" | low and barely charging: " + ", ".join(starved) if starved else "")


class UsbWatch:
    """Which worker phones adb sees, and when each one drops off or comes back."""

    def __init__(self):
        self.seen: set[str] | None = None

    def update(self, present: set[str], now: float | None = None) -> list[str]:
        t = time.strftime("%H:%M:%S", time.localtime(now or time.time()))
        ev = []
        if self.seen is not None:
            ev += [f"{w} gone {t}" for w in sorted(self.seen - present)]
            ev += [f"{w} back {t}" for w in sorted(present - self.seen)]
        self.seen = set(present)
        return ev


def once(workers: dict, adb, watch: UsbWatch, log=print) -> dict:
    """Read every connected phone once; log the USB line and the draw line. `adb(serial, *args)` -> str."""
    devs = adb(None, "devices")
    online = {l.split()[0] for l in str(devs).splitlines()[1:] if l.strip().endswith("device")}
    present = {wid for wid, w in workers.items() if w["serial"] in online}
    ev = watch.update(present)
    try:
        import phonelog
        for e in ev:
            wid, what = e.split()[:2]
            phonelog.event(wid, "adb_drop" if what == "gone" else "adb_back")
    except Exception:  # noqa: BLE001
        pass
    log(f"usb: {len(present)} phones ({','.join(sorted(present))})" + (" | " + " | ".join(ev) if ev else ""))
    readings = {}
    for wid in sorted(present):
        try:
            readings[wid] = parse(str(adb(workers[wid]["serial"], "shell", READ_CMD)))
        except Exception:
            continue
    if readings:
        log(draw_line(readings))
    try:  # per-phone logs: battery every 5 min, and the phone's own worker/tune log lines
        import phonelog
        for wid, r in readings.items():
            if phonelog.every(wid, "battery", 300):
                phonelog.event(wid, "battery", level=r.get("level"), status=r.get("status"), ma=r.get("battery_ma"),
                               usb_ma=r.get("usb_ma"))
                phonelog.pull(wid, workers[wid]["serial"], adb)
    except Exception:  # noqa: BLE001
        pass
    if ROTATION_ON and readings:
        log("rotation plan (not applied): " + ",".join(sorted(plan(
            [{"id": k, "level": v["level"]} for k, v in readings.items()]))))
    return readings
