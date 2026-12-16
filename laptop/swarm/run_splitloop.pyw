"""The always-on split test loop, hidden (pythonw: no console window). docs/CLAUDE_DEV_AGENT.md, "Always-on loop".

Started at logon by the scheduled task "Geeg Split Loop"; the task "Geeg Split Loop Watchdog" runs this file with
--watchdog every 5 minutes (a playing loop whose heartbeat is older than 3 minutes is restarted). Install or undo:
    powershell -ExecutionPolicy Bypass -File install_splitloop.ps1 [-Uninstall]
Play / stop: the laptop app, Discord, or `python -m split.autoloop play|stop|status`. Only one copy runs (port 8775).
Folder: C:\\Geeg\\split (env GEEG_SPLIT_ROOT); log: C:\\Geeg\\split\\logs\\autoloop.log.
"""
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
os.chdir(HERE)

from split import autoloop  # noqa: E402

root = autoloop.default_root()
try:                    # pythonw has no console: keep anything printed or raised in a file instead
    (root / "logs").mkdir(parents=True, exist_ok=True)
    out = open(root / "logs" / "run_splitloop.out", "a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr = out
except (OSError, RuntimeError):
    pass

if "--watchdog" in sys.argv[1:]:
    sys.exit(autoloop.main(["watchdog"]))
sys.exit(autoloop.run())
