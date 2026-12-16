"""Roll worker/geeg-tune.sh out to one phone at a time, with its undo line (old script kept as .prev)."""
import json
import sys

import provision as p
import workerbake as wb

UNDO = ("mv /data/adb/service.d/geeg-tune.sh.prev /data/adb/service.d/geeg-tune.sh; "
        "for p in $(pgrep -f /data/adb/service.d/geeg-tune.sh); do [ $p != $$ ] && kill $p; done; "
        "setsid sh /data/adb/service.d/geeg-tune.sh </dev/null >/dev/null 2>&1")


def roll(wid: str) -> dict:
    w = p.load_workers()[wid]
    s = w["serial"]
    p.adb(s, "push", str(p.HERE / "worker" / "geeg-tune.sh"), "/data/local/tmp/geeg-tune.sh")
    p.su(s, "cp -p /data/adb/service.d/geeg-tune.sh /data/adb/service.d/geeg-tune.sh.prev && "
            "mv /data/local/tmp/geeg-tune.sh /data/adb/service.d/geeg-tune.sh && "
            "chmod 755 /data/adb/service.d/geeg-tune.sh && chown 0:0 /data/adb/service.d/geeg-tune.sh")
    wb.Worker(wid, w).undo("tune script with idle/work profile", UNDO)
    p.su(s, "pkill -f [g]eeg-tune.sh", check=False)  # alone: in one command it would match that command itself
    p.su(s, "setsid sh /data/adb/service.d/geeg-tune.sh </dev/null >/dev/null 2>&1", check=False, timeout=60)
    return {"id": wid, "rolled": True}


if __name__ == "__main__":
    for wid in sys.argv[1].split(","):
        print(json.dumps(roll(wid)), flush=True)
