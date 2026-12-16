"""Geeg Laptop: the Windows app. Double-click (or the Start menu / desktop shortcut from install.ps1).

  GeegLaptop.pyw            start the Geeg laptop service if it isn't running, then open its window
  GeegLaptop.pyw --server   run only the service (what the "start with Windows" shortcut uses)
  GeegLaptop.pyw --stop     stop the service

The service is laptop_app.py (coordinator + learning router + swarm jobs + N30 hand-off + storage +
experiments). The window is Microsoft Edge in app mode with its own profile, so it shows as its own
"Geeg" window and taskbar entry. Tokens are made once and kept in C:\\Geeg\\laptop.json (never in
the repo); the window gets the coordinator token through the address fragment, which is not sent
over the network. Home network only, like everything else here.
"""
from __future__ import annotations

import json
import os
import secrets
import socket
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("GEEG_ROOT", r"C:\Geeg"))
CONF = ROOT / "laptop.json"
PIDFILE = ROOT / "laptop-app.pid"
LOG = ROOT / "logs" / "laptop-app.log"
PORT = int(os.environ.get("GEEG_SWARM_PORT", "8770"))
EDGE = [Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Microsoft/Edge/Application/msedge.exe",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Microsoft/Edge/Application/msedge.exe"]


def lan_ip() -> str:
    """The laptop's home-network address (no packet is sent; UDP connect only picks a route)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.168.1.1", 9))
            ip = s.getsockname()[0]
            if ip.startswith(("192.168.", "10.", "172.")):
                return ip
    except OSError:
        pass
    return "192.168.1.7"


def host_here(ip: str) -> bool:
    """True when this address belongs to the laptop right now (it can be bound)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind((ip, 0))
        return True
    except OSError:
        return False


def config() -> dict:
    ROOT.mkdir(parents=True, exist_ok=True)
    try:
        conf = json.loads(CONF.read_text())
    except (OSError, ValueError):
        conf = {}
    changed = False
    for k in ("swarm_token", "phone_token"):
        if len(conf.get(k, "")) < 24:
            conf[k] = secrets.token_urlsafe(32)
            changed = True
    if not conf.get("host"):
        conf["host"] = os.environ.get("GEEG_SWARM_HOST") or lan_ip()
        changed = True
    if changed:
        CONF.write_text(json.dumps(conf, indent=2))
    if not host_here(conf["host"]):
        # another network (e.g. the N30's hotspot): use today's address for this run, keep the saved one for home
        conf["host"] = lan_ip() if host_here(lan_ip()) else "127.0.0.1"
    return conf


def health(conf: dict) -> str | None:
    try:
        with urllib.request.urlopen(f"http://{conf['host']}:{PORT}/health", timeout=2) as r:
            return json.loads(r.read()).get("service")
    except (OSError, ValueError):
        return None


def message(text: str):
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, "Geeg Laptop", 0x40)
    except Exception:
        print(text)


def hide_child_consoles():
    """The service runs under pythonw (no console), so every console program it starts (adb for the
    phone temperature check every 30 s, adb for Load) would pop up its own Command Prompt window.
    Start them all with CREATE_NO_WINDOW instead."""
    if os.name != "nt" or getattr(subprocess.Popen, "_geeg_hidden", False):
        return
    orig = subprocess.Popen.__init__

    def init(self, *args, **kw):
        kw["creationflags"] = kw.get("creationflags", 0) | 0x08000000  # CREATE_NO_WINDOW
        orig(self, *args, **kw)

    subprocess.Popen.__init__ = init
    subprocess.Popen._geeg_hidden = True


def supervise(conf: dict, spawn=None, sleep=time.sleep, max_restarts: int | None = None) -> int:
    """`--server`: keep the service up. Runs it as a hidden child (`--serve`) and starts it again if it
    dies. `--stop` kills this process and the child together, so a stop stays stopped."""
    LOG.parent.mkdir(parents=True, exist_ok=True)
    PIDFILE.write_text(str(os.getpid()))
    exe = Path(sys.executable)
    cmd = [str(exe), str(HERE / "GeegLaptop.pyw"), "--serve"]
    spawn = spawn or (lambda: subprocess.call(cmd, cwd=str(HERE), creationflags=0x08000000 if os.name == "nt" else 0))
    restarts, wait = 0, 2
    try:
        while True:
            t0 = time.time()
            code = spawn()
            if code == 0:
                return 0
            restarts += 1
            if max_restarts is not None and restarts > max_restarts:
                return code
            wait = 2 if time.time() - t0 > 300 else min(wait * 2, 60)   # back off only on crash loops
            with open(LOG, "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} service ended (code {code}); restarting in {wait} s\n")
            sleep(wait)
    finally:
        PIDFILE.unlink(missing_ok=True)


def start_laptop_model(launcher: Path | None = None, popen=subprocess.Popen) -> bool:
    """Start the laptop's own model (worker L1) with the service, so it is back after sign-in or a crash.
    C:\\Geeg\\l1.pyw holds the model and its settings; it starts llama-server hidden and does nothing
    if one is already running. No launcher file means no laptop model, which is fine."""
    launcher = launcher or ROOT / "l1.pyw"
    if not launcher.exists():
        return False
    try:
        popen([sys.executable, str(launcher)], cwd=str(launcher.parent),
              creationflags=0x08000000 if os.name == "nt" else 0)
        return True
    except OSError as e:
        print("could not start the laptop model:", e)
        return False


def start_discord_bridge(cfg: Path | None = None, popen=subprocess.Popen) -> bool:
    """Geeg on cfg's Discord (discord_bridge.py), as its own hidden process so a Discord problem never touches the
    service. Only when C:\\Geeg\\discord.json exists; the bridge itself leaves if one is already running."""
    cfg = cfg or ROOT / "discord.json"
    if not cfg.exists():
        return False
    exe = Path(sys.executable)
    pyw = exe.with_name("pythonw.exe") if exe.name.lower() == "python.exe" and exe.with_name("pythonw.exe").exists() else exe
    try:
        popen([str(pyw), str(HERE / "discord_bridge.py"), "run"], cwd=str(HERE),
              stdout=open(ROOT / "discord_bridge.log", "a", encoding="utf-8"), stderr=subprocess.STDOUT,
              creationflags=0x08000000 if os.name == "nt" else 0)
        return True
    except OSError as e:
        print("could not start the Discord bridge:", e)
        return False


def run_server(conf: dict, own_pid: bool = True) -> int:
    hide_child_consoles()
    LOG.parent.mkdir(parents=True, exist_ok=True)
    if sys.stdout is None or sys.executable.lower().endswith("pythonw.exe"):
        log = open(LOG, "a", buffering=1, encoding="utf-8")
        sys.stdout = sys.stderr = log
    os.environ.update({"GEEG_SWARM_TOKEN": conf["swarm_token"], "GEEG_PHONE_TOKEN": conf["phone_token"],
                       "GEEG_SWARM_HOST": conf["host"], "GEEG_SWARM_PORT": str(PORT)})
    if own_pid:
        PIDFILE.write_text(str(os.getpid()))
    sys.path.insert(0, str(HERE))
    os.chdir(HERE)
    print(time.strftime("%Y-%m-%d %H:%M:%S"), "starting Geeg laptop service")
    start_laptop_model()
    start_discord_bridge()
    import laptop_app
    try:
        return laptop_app.main()
    finally:
        if own_pid:
            PIDFILE.unlink(missing_ok=True)


def start_server_detached():
    exe = Path(sys.executable)
    pyw = exe.with_name("pythonw.exe") if exe.name.lower() == "python.exe" else exe
    flags = 0x00000008 | 0x00000200 | 0x08000000  # DETACHED_PROCESS | NEW_PROCESS_GROUP | CREATE_NO_WINDOW
    subprocess.Popen([str(pyw), str(HERE / "GeegLaptop.pyw"), "--server"], creationflags=flags,
                     cwd=str(HERE), close_fds=True)


def stop_server() -> int:
    try:
        pid = int(PIDFILE.read_text())
    except (OSError, ValueError):
        message("The Geeg laptop service isn't running.")
        return 0
    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
    PIDFILE.unlink(missing_ok=True)
    return 0


def open_window(conf: dict):
    url = f"http://{conf['host']}:{PORT}/#t={conf['swarm_token']}"
    edge = next((p for p in EDGE if p.exists()), None)
    if edge:
        subprocess.Popen([str(edge), f"--app={url}", f"--user-data-dir={ROOT / 'window'}",
                          "--window-size=1200,820", "--no-first-run"])
    else:
        webbrowser.open(url)


def main(argv: list[str]) -> int:
    conf = config()
    if "--stop" in argv:
        return stop_server()
    if "--serve" in argv:
        return run_server(conf, own_pid=False)
    if "--server" in argv:
        return supervise(conf)
    svc = health(conf)
    if svc == "geeg-swarm":
        message("coordinator.py is already running on port 8770. Geeg Laptop includes it, so stop that one "
                "(Ctrl+C in its window) and open Geeg Laptop again.")
        return 1
    if svc != "geeg-laptop":
        start_server_detached()
        for _ in range(40):
            time.sleep(0.5)
            if health(conf) == "geeg-laptop":
                break
        else:
            message(f"The Geeg laptop service didn't start. Its log is {LOG}.")
            return 1
    open_window(conf)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
