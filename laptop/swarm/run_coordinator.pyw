"""Always-on swarm coordinator for this laptop: 127.0.0.1:8771, hidden (pythonw), restarted if it stops.

Started at logon by the scheduled task "Geeg Swarm Coordinator" (hidden). Undo:
    schtasks /Delete /TN "Geeg Swarm Coordinator" /F
then stop this pythonw process. Settings: database C:\\Geeg\\agent-test.db, token C:\\Geeg\\agent-test.token;
the laptop app's token ("token" in C:\\Geeg\\laptop.json) is accepted too. Log: C:\\Geeg\\coordinator-8771.log.
"""
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("GEEG_ROOT", r"C:\Geeg"))
env = dict(os.environ, GEEG_SWARM_HOST="127.0.0.1", GEEG_SWARM_PORT="8771",
           GEEG_SWARM_DB=str(ROOT / "agent-test.db"),
           GEEG_SWARM_TOKEN=(ROOT / "agent-test.token").read_text().strip(),
           TEACHER=os.environ.get("TEACHER", "off"))  # swarm development at rest (2026-12-16); "claude" to resume
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
BELOW_NORMAL = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
lock = ROOT / "coordinator-8771.pid"
# once per start (logon): put back what a power cut left behind (dead locks and holds, forwards, test apps, pause
# files, stopped worker loops); result in C:\Geeg\recover.json. Hidden, and the coordinator does not wait for it.
try:
    with open(ROOT / "recover.log", "a", encoding="utf-8") as rlog:
        subprocess.Popen([sys.executable, str(HERE / "recover.py")], cwd=HERE, stdout=rlog, stderr=subprocess.STDOUT,
                         creationflags=NO_WINDOW | BELOW_NORMAL)
except OSError:
    pass
backoff = 5
while True:
    with open(ROOT / "coordinator-8771.log", "a", encoding="utf-8") as log:
        t0 = time.time()
        p = subprocess.Popen([sys.executable, str(HERE / "coordinator.py")], cwd=HERE, env=env, stdout=log,
                             stderr=subprocess.STDOUT, creationflags=NO_WINDOW | BELOW_NORMAL)
        lock.write_text(str(p.pid))
        rc = p.wait()
        log.write(f"{time.ctime()} coordinator exited {rc}; restarting\n")
    backoff = 5 if time.time() - t0 > 300 else min(backoff * 2, 300)
    time.sleep(backoff)
