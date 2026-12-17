"""Roll the worker script (worker/geeg-worker.sh) out to phones one at a time, each with its undo line.

    py rollout_worker.py P5            one phone (test first)
    py rollout_worker.py P1,P2,...     the rest

Per phone: keep the old script as geeg-worker.sh.prev, push the new one, restart the loop (the model server restarts
with the same serve.conf), wait for it to answer. Undo: mv the .prev back and restart the loop.
"""
import sys
import time

import provision as p
import workerbake as wb

UNDO = ("mv /data/adb/service.d/geeg-worker.sh.prev /data/adb/service.d/geeg-worker.sh; "
        "pkill -f [g]eeg-worker.sh; pkill -f [/]data/geeg/bin/llama-server; "
        "setsid sh /data/adb/service.d/geeg-worker.sh </dev/null >/dev/null 2>&1")


def roll(wid: str) -> dict:
    w = p.load_workers()[wid]
    s, wk = w["serial"], wb.Worker(wid, w)
    p.adb(s, "push", str(p.HERE / "worker" / "geeg-worker.sh"), "/data/local/tmp/geeg-worker.sh")
    p.su(s, "cp -p /data/adb/service.d/geeg-worker.sh /data/adb/service.d/geeg-worker.sh.prev && "
            "mv /data/local/tmp/geeg-worker.sh /data/adb/service.d/geeg-worker.sh && "
            "chmod 755 /data/adb/service.d/geeg-worker.sh && chown 0:0 /data/adb/service.d/geeg-worker.sh")
    wk.undo("worker script with pause-until", UNDO)
    p.su(s, "pkill -f [g]eeg-worker.sh; pkill -f [/]data/geeg/bin/llama-server; sleep 1", check=False)
    p.su(s, "setsid sh /data/adb/service.d/geeg-worker.sh </dev/null >/dev/null 2>&1", check=False, timeout=60)
    up = wk.ready(240)
    ok = up and bool(wk.chat("Say OK.")[0].strip())
    return {"id": wid, "answers": ok}


def pause_test(wid: str) -> dict:
    """pause-until 40 s ahead: the server must stop, then come back by itself."""
    w = p.load_workers()[wid]
    s, wk = w["serial"], wb.Worker(wid, w)
    p.su(s, "echo $(( $(date +%s) + 40 )) > /data/geeg/pause-until", check=False)
    time.sleep(25)
    stopped = not str(p.su(s, "pgrep -f [/]data/geeg/bin/llama-server", check=False)).strip()
    back = wk.ready(240)
    gone = not str(p.su(s, "ls /data/geeg/pause-until 2>/dev/null", check=False)).strip()
    return {"id": wid, "stopped_while_paused": stopped, "serving_again": back, "file_gone": gone}


if __name__ == "__main__":
    import json
    for wid in sys.argv[1].split(","):
        r = roll(wid)
        if len(sys.argv) > 2 and sys.argv[2] == "--test":
            r.update(pause_test(wid))
        print(json.dumps(r), flush=True)
        if not r.get("answers"):
            break
