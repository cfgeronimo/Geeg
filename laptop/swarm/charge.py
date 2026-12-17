"""Charge control on the worker phones, so their charging never adds up to a laptop power cut (cfg, 2026-12-16 15:05Z;
two cuts with ~5.7 A of phone charging on the hub). Workers only: the N30 (de55e241) is never touched.

    py charge.py status                 battery %, current mA, charging on/off, per phone
    py charge.py pause P1 | resume P1
    py charge.py resume [all]          every worker back to the 40-80 % hold, one at a time, 20 s apart
    py charge.py auto [--loop 60]       apply the rule (once, or every 60 s until stopped; resumes all on exit)

Switches (root, all undoable; the 40-80 % hold in geeg-tune.sh stays as it is):
  OnePlus (P1-P4)  battery/charging_enabled 0/1 (geeg-tune.sh turns it on again only at 40 % or under 3.75 V)
  Pixel (P7, P8)   google,charger charge_stop_level/charge_start_level: pause = stop at the current level
  Moto (P5, P6)    qpnp_adaptive_charge upper_limit/lower_limit: pause = hold at the current level
Rule (auto): under 40 % a phone always charges (battery safety first); at 50 % or more it is paused; between,
it charges lowest first while the estimated total stays under 2.5 A (P1, P2, P4 ~1.5 A each, others ~0.5 A).
Every switch is written to the phone's log (phone.log, event "charge") and to /data/geeg/tune/undo.sh.
"""
from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

N30 = "de55e241"
ALWAYS_BELOW, PAUSE_FROM, BUDGET_MA = 40, 50, 2500
DRAW_MA = {"P1": 1500, "P2": 1500, "P4": 1500}
DEFAULT_DRAW_MA = 500
KIND = {"P1": "oneplus", "P2": "oneplus", "P3": "oneplus", "P4": "oneplus",
        "P5": "moto", "P6": "moto", "P7": "pixel", "P8": "pixel"}
PIXEL = "/sys/devices/platform/soc/soc:google,charger"
MOTO = "/sys/module/qpnp_adaptive_charge/parameters"
OP = "/sys/class/power_supply/battery"
HIGH, LOW = 80, 40          # geeg-tune.sh CHG_HIGH / CHG_LOW: what "resume" puts back
MOTO_LOW = HIGH - 5


def read_cmd(kind: str) -> str:
    # no single quotes: provision.su() would fall back to double quotes and the outer shell would eat $B
    base = f"B={OP}; echo l=$(cat $B/capacity) i=$(cat $B/current_now)"
    tail = " s=$(cat $B/status)"
    if kind == "oneplus":
        return base + " e=$(cat $B/charging_enabled)" + tail
    if kind == "pixel":
        return base + f" stop=$(cat {PIXEL}/charge_stop_level)" + tail
    return base + f" up=$(cat {MOTO}/upper_limit)" + tail


def parse(out: str) -> dict:
    st = re.search(r"\bs=(.*)$", out.strip(), re.M)
    d = dict(re.findall(r"(\w+)=(-?\d+|\S+)", out[:st.start()] if st else out))
    d["s"] = st.group(1).strip() if st else None
    num = lambda k: int(d[k]) if re.fullmatch(r"-?\d+", d.get(k, "")) else None  # noqa: E731
    i = num("i")
    return {"level": num("l"), "status": d.get("s"), "ma": abs(i) // 1000 if i is not None else None,  # all report uA
            "enabled": num("e"), "stop": num("stop"), "up": num("up")}


def charging(kind: str, r: dict) -> bool:
    """Is charging allowed right now by our switch (not whether current flows)."""
    if kind == "oneplus":
        return r.get("enabled") == 1
    # paused = our limit is below the 40-80 % hold's 80 (a pause sets it to the level, which then drains below it)
    if kind == "pixel":
        return (r.get("stop") or 0) >= HIGH
    return (r.get("up") or 0) >= HIGH


def switch_cmds(kind: str, on: bool, level: int) -> tuple[str, str]:
    """(command, undo) for one switch."""
    if kind == "oneplus":
        return (f"echo {1 if on else 0} > {OP}/charging_enabled" + (f"; [ -f {OP}/input_suspend ] && echo 0 > {OP}/input_suspend" if on else ""),
                f"echo {0 if on else 1} > {OP}/charging_enabled")
    stop = HIGH if on else max(min(level, HIGH - 1), ALWAYS_BELOW)  # under 80, so it reads as paused
    if kind == "pixel":
        start = LOW if on else max(stop - 1, LOW)
        return (f"echo {stop} > {PIXEL}/charge_stop_level; echo {start} > {PIXEL}/charge_start_level",
                f"echo {HIGH} > {PIXEL}/charge_stop_level; echo {LOW} > {PIXEL}/charge_start_level")
    low = MOTO_LOW if on else max(stop - 1, ALWAYS_BELOW)
    return (f"echo {stop} > {MOTO}/upper_limit; echo {low} > {MOTO}/lower_limit",
            f"echo {HIGH} > {MOTO}/upper_limit; echo {MOTO_LOW} > {MOTO}/lower_limit")


def decide(readings: dict[str, dict], busy: set[str] | None = None) -> dict[str, bool]:
    """phone -> charge on/off. Under 40 % always on; 50 %+ off; 40-50 % lowest first within the 2.5 A budget."""
    out: dict[str, bool] = {}
    used = 0
    for pid, r in sorted(readings.items(), key=lambda kv: (kv[1].get("level") is None, kv[1].get("level") or 0, kv[0])):
        lvl = r.get("level")
        if lvl is None:
            continue
        need = DRAW_MA.get(pid, DEFAULT_DRAW_MA)
        if lvl < ALWAYS_BELOW:
            out[pid], used = True, used + need
        elif lvl >= PAUSE_FROM:
            out[pid] = False
        else:
            out[pid] = used + need <= BUDGET_MA
            used += need if out[pid] else 0
    return out


class Phones:
    def __init__(self):
        import provision as p
        import workerbake as wb
        self.p, self.wb = p, wb
        self.ws = {k: v for k, v in p.load_workers().items() if v["serial"] != N30 and k in KIND}

    def read(self, pid: str) -> dict:
        return parse(str(self.p.su(self.ws[pid]["serial"], read_cmd(KIND[pid]), check=False)))

    def set(self, pid: str, on: bool, level: int, why: str) -> None:
        import phonelog
        cmd, undo = switch_cmds(KIND[pid], on, level)
        self.p.su(self.ws[pid]["serial"], cmd, check=False)
        self.wb.Worker(pid, self.ws[pid]).undo(f"charge.py {'resume' if on else 'pause'} ({why})", undo)
        phonelog.event(pid, "charge", on=on, level=level, why=why)


def status(ph: Phones) -> list[dict]:
    out = []
    for pid in sorted(ph.ws):
        r = ph.read(pid)
        out.append({"phone": pid, "kind": KIND[pid], "level": r["level"], "ma": r["ma"], "status": r["status"],
                    "charging_allowed": charging(KIND[pid], r)})
    return out


def apply(ph: Phones, readings: dict[str, dict], want: dict[str, bool], gap_s: float = 20, log=print) -> list[str]:
    """Pauses first (they lower the draw), then resumes 20 s apart."""
    done = []
    pauses = [p for p, on in want.items() if not on and charging(KIND[p], readings[p])]
    resumes = [p for p, on in want.items() if on and not charging(KIND[p], readings[p])]
    for pid in pauses:
        ph.set(pid, False, readings[pid]["level"], f"{readings[pid]['level']}% at or over {PAUSE_FROM}% or over budget")
        done.append(f"{pid} paused")
    for n, pid in enumerate(resumes):
        if n:
            time.sleep(gap_s)
        ph.set(pid, True, readings[pid]["level"], f"{readings[pid]['level']}%")
        done.append(f"{pid} charging")
    for d in done:
        log(d)
    return done


def resume_all(ph: Phones, gap_s: float = 20, log=print) -> None:
    """Back to the plain 40-80 % hold on every phone, one at a time."""
    for n, pid in enumerate(sorted(ph.ws)):
        try:
            r = ph.read(pid)
            if r["level"] is not None and r["level"] < HIGH and not charging(KIND[pid], r):
                if n:
                    time.sleep(gap_s)
            if KIND[pid] != "oneplus" or (r["level"] or 0) < HIGH:
                ph.set(pid, True, r["level"] or 0, "resume: back to the 40-80 % hold")
        except Exception as e:  # noqa: BLE001
            log(f"{pid}: resume failed: {type(e).__name__}")


def main(argv: list[str]) -> int:
    import argparse
    a = argparse.ArgumentParser()
    a.add_argument("cmd", choices=("status", "pause", "resume", "auto"))
    a.add_argument("phone", nargs="?")
    a.add_argument("--loop", type=float, default=0)
    o = a.parse_args(argv)
    ph = Phones()
    if o.cmd == "status":
        print(json.dumps(status(ph), indent=1))
        return 0
    if o.cmd == "resume" and o.phone in (None, "all"):
        resume_all(ph)
        return 0
    if o.cmd in ("pause", "resume"):
        if o.phone not in ph.ws:
            print("unknown phone (the N30 is never touched)")
            return 2
        r = ph.read(o.phone)
        ph.set(o.phone, o.cmd == "resume", r["level"] or 0, f"by hand: {o.cmd}")
        print(json.dumps({"phone": o.phone, o.cmd: True, "level": r["level"]}))
        return 0
    try:
        while True:
            readings = {pid: ph.read(pid) for pid in ph.ws}
            apply(ph, readings, decide(readings))
            if not o.loop:
                return 0
            time.sleep(o.loop)
    except BaseException:
        if o.loop:
            resume_all(ph)
        raise


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
