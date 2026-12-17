"""After a power cut or a crash: put the swarm side back the way a finished run leaves it, then report.

    py recover.py            (also started hidden by run_coordinator.pyw at logon)

1. our own heavy.lock and farm hold, if their holder is gone (dead pid, or written before the last boot)
2. USB forwards 1809N -> 8092 for every worker phone adb sees (the N30 is never touched)
3. per phone: leftover farm test apps uninstalled (their files and any model go with them), pushed temp files
   removed, a pause-until left by a dead run removed, the worker loop started if it is not running
4. each worker server asked for /health; C:\\Geeg\\recover.json says which answer
/data/geeg/disable (cfg's kill switch) is never touched. Nothing is printed that holds a token.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
N30 = "de55e241"


def clear_dead_locks(root: Path) -> list[str]:
    import heavylock
    import testfarm as tf
    out = []
    lock = heavylock.LOCK
    try:
        d = json.loads(lock.read_text(encoding="utf-8-sig"))
        if d.get("who") == "swarm-thread" and not heavylock.held():
            lock.unlink()
            out.append("our heavy.lock (holder gone)")
    except (OSError, ValueError):
        pass
    hold = root / "farm" / "hold.json"
    if hold.exists() and not tf.held(hold):
        try:
            d = json.loads(hold.read_text(encoding="utf-8"))
            if d.get("ids"):
                tf.hold([], root / "farm")
                out.append("farm hold (holder gone)")
        except (OSError, ValueError):
            pass
    return out


def phones_seen(devices) -> set[str]:
    out = str(devices())
    return {l.split()[0] for l in out.splitlines()[1:] if l.strip().endswith("device")}


def recover(p=None, make_worker=None, root: Path | None = None, tries: int = 3, wait_s: float = 60) -> dict:
    import provision
    import workerbake as wb
    p = p or provision
    root = root or Path(p.GEEG_ROOT)
    make_worker = make_worker or wb.Worker
    rep = {"at": time.time(), "cleared": clear_dead_locks(root), "phones": {}}
    ws = p.load_workers()

    def devices() -> str:
        import subprocess
        r = subprocess.run([p.ADB, "devices"], capture_output=True, timeout=60,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return r.stdout.decode(errors="replace")
    seen: set[str] = set()
    for i in range(tries):  # at logon adb and the hub may need a minute
        seen = phones_seen(devices)
        if all(w["serial"] in seen for w in ws.values()) or i == tries - 1:
            break
        time.sleep(wait_s)
    for wid, w in sorted(ws.items()):
        s = w["serial"]
        if s == N30:
            continue
        r: dict = {"on_usb": s in seen}
        if s in seen:
            n = int(wid[1:])
            p.adb(s, "forward", f"tcp:{18090 + n}", "tcp:8092", check=False)
            left = str(p.adb(s, "shell", "pm list packages app.geeg.test", check=False))
            if "app.geeg.test" in left:
                for pkg in ("app.geeg.test.test", "app.geeg.test"):
                    p.adb(s, "uninstall", pkg, check=False)
                r["swept"] = "farm test apps"
            p.su(s, "rm -rf /sdcard/Android/data/app.geeg.test /data/local/tmp/*.gguf /data/local/tmp/cases-*.jsonl "
                    "/data/local/tmp/evalt.sh /data/local/tmp/geeg-*.gguf /data/geeg/pause-until; "
                    "pgrep -f '[g]eeg-worker.sh' >/dev/null || [ -f /data/geeg/disable ] || "
                    "setsid sh /data/adb/service.d/geeg-worker.sh </dev/null >/dev/null 2>&1", check=False, timeout=60)
            on = str(p.su(s, "ls /data/geeg/disable 2>/dev/null && cat /data/geeg/disable", check=False)).strip()
            r["kill_switch_on"] = bool(on)
            if on:  # who set it and when, if the writer said so (coordinator battery check; by hand it is empty)
                r["kill_switch_by"] = on.split("\n", 1)[1].strip()[:120] if "\n" in on else "unknown (set by hand?)"
            r["answers"] = make_worker(wid, w).ready(180)
        rep["phones"][wid] = r
    rep["ok"] = sum(1 for r in rep["phones"].values() if r.get("answers"))
    rep["of"] = len(rep["phones"])
    (root / "recover.json").write_text(json.dumps(rep, indent=1), encoding="utf-8")
    return rep


if __name__ == "__main__":
    out = recover()
    print(json.dumps({k: out[k] for k in ("cleared", "ok", "of")}))
