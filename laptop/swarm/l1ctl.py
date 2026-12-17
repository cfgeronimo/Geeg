"""Start and stop the laptop's own model (worker L1) from the app's Settings page.

L1 is llama-server on 127.0.0.1:8091. C:\\Geeg\\l1.pyw holds the model cfg chose and its settings; it
starts llama-server hidden and does nothing if one already answers. Start runs that launcher. Stop ends
only the process that listens on 8091, and only if it is llama-server (never anything else that might
hold a port). Which model L1 runs is still cfg's choice in l1.pyw: nothing here swaps a model.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

PORT = 8091
NO_WINDOW = 0x08000000 if os.name == "nt" else 0
LAUNCHER = Path(os.environ.get("GEEG_ROOT", r"C:\Geeg")) / "l1.pyw"


def health(port: int = PORT, opener=urllib.request.urlopen) -> dict:
    try:
        with opener(f"http://127.0.0.1:{port}/v1/models", timeout=2) as r:
            data = json.loads(r.read())
        return {"up": True, "model": str((data.get("data") or [{}])[0].get("id") or "").replace("\\", "/").split("/")[-1]}
    except (OSError, ValueError, AttributeError, IndexError):
        return {"up": False, "model": None}


def status(launcher: Path | None = None, opener=urllib.request.urlopen) -> dict:
    return {**health(opener=opener), "can_start": (launcher or LAUNCHER).exists()}


def start(launcher: Path | None = None, popen=subprocess.Popen, opener=urllib.request.urlopen) -> dict:
    launcher = launcher or LAUNCHER
    if health(opener=opener)["up"]:
        return {"started": False, "reason": "The laptop model is already running."}
    if not launcher.exists():
        return {"started": False, "reason": f"No launcher at {launcher}."}
    try:
        popen([sys.executable, str(launcher)], cwd=str(launcher.parent), creationflags=NO_WINDOW)
    except OSError as e:
        return {"started": False, "reason": f"Could not start it: {e}"}
    return {"started": True}


def listener_pid(netstat: str, port: int = PORT) -> int | None:
    for line in netstat.splitlines():
        m = re.match(rf"\s*TCP\s+(127\.0\.0\.1|0\.0\.0\.0|\[::1?\]):{port}\s+\S+\s+LISTENING\s+(\d+)", line)
        if m:
            return int(m.group(2))
    return None


def stop(run=subprocess.run, port: int = PORT) -> dict:
    def out(cmd):
        return run(cmd, capture_output=True, text=True, timeout=15, creationflags=NO_WINDOW).stdout or ""
    try:
        pid = listener_pid(out(["netstat", "-ano", "-p", "TCP"]), port)
        if not pid:
            return {"stopped": False, "reason": "Nothing is running on the laptop model's port."}
        image = out(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"])
        if "llama-server" not in image.lower():
            return {"stopped": False, "reason": "The program on that port is not the laptop model, so it was left alone."}
        run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, text=True, timeout=15, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as e:
        return {"stopped": False, "reason": f"Could not stop it: {e}"}
    return {"stopped": True}
