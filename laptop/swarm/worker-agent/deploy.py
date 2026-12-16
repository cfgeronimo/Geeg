"""Set up the Termux coding / research environment and the worker agent on worker phones.

  py deploy.py install P2|all     Termux + Termux:Boot APKs (C:\\Geeg\\downloads\\termux, sha256 checked)
  py deploy.py setup   P2|all     packages + pip tools inside Termux (background; log ~/geeg/setup.log)
  py deploy.py agent   P2|all     agent files, token, laptop ssh key, Termux:Boot script; start (no root grant)
  py deploy.py status  P2|all     setup log tail, agent alive, sshd alive

Undo per phone: `pm uninstall com.termux.boot com.termux` removes all of it (Termux keeps everything in
its own app data). Termux gets no root: deploy never writes a Magisk policy, removes any old Termux row
(`magisk --sqlite "DELETE FROM policies WHERE uid=<termux uid>"`) and stops if one is still there.
Ports (design D27): adb reverse holds exactly tcp:8771 (coordinator) and tcp:8772 (webgate), read back
after setting; never the laptop app's or the laptop model's port. Only serials in workers.json, never
the N30 (provision.adb refuses it too).
"""
from __future__ import annotations

import hashlib
import os
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import provision as p  # noqa: E402

HERE = Path(__file__).resolve().parent
APKS = Path(r"C:\Geeg\downloads\termux")
APK_SHA = {"termux-app-0.118.3-arm64.apk": "72fdb596045116bf5ba1b5bdf5b26fddb9acc0bd074ad9f2da9eb0ae85e83a4e",
           "termux-boot-0.8.1.apk": "97e6d336f05b59f7cb25e8efa7173e0a6e665f3022b75c6d55a69b6399ecacc8"}
H = "/data/data/com.termux/files/home"
SSH_KEY = Path(r"C:\Geeg\ssh\geeg_workers")  # laptop key for sshd on the phones (USB only)
COORD_PORT, WEBGATE_PORT = 8771, 8772  # constants (D27): not GEEG_SWARM_PORT, which once pointed at 8770
REVERSE = {f"tcp:{COORD_PORT}", f"tcp:{WEBGATE_PORT}"}
N30 = "de55e241"


def worker_serial(s: str) -> str:
    """Only a serial listed in workers.json, and never the N30."""
    if s == N30 or s in getattr(p, "FORBIDDEN", ()):
        raise PermissionError("refusing the N30")
    if s not in {w["serial"] for w in p.load_workers().values()}:
        raise PermissionError(f"{s} is not a worker in workers.json")
    return s


def reverse_ports(s: str) -> dict:
    """adb reverse set to exactly {8771, 8772}, then read back; anything else stops the deploy."""
    worker_serial(s)
    p.adb(s, "reverse", "--remove-all", check=False)
    for port in sorted(REVERSE):
        p.adb(s, "reverse", port, port)
    got = {ln.split()[1] for ln in p.adb(s, "reverse", "--list", check=False).splitlines() if len(ln.split()) >= 3}
    if got != REVERSE:
        raise RuntimeError(f"adb reverse is {sorted(got)}, expected exactly {sorted(REVERSE)}")
    return {"reverse": sorted(got)}


def no_root(s: str, u: str) -> dict:
    """Termux has no Magisk grant: remove an old row, then check none is left."""
    p.su(s, f"magisk --sqlite \"DELETE FROM policies WHERE uid={int(u)}\"", check=False)
    left = p.su(s, f"magisk --sqlite \"SELECT uid FROM policies WHERE uid={int(u)}\"", check=False).strip()
    if left:
        raise RuntimeError(f"Termux uid {u} still has a Magisk policy row: not starting the agent")
    return {"root": "none"}


def uid(s: str) -> str:
    return p.su(s, "stat -c %u /data/data/com.termux").strip()


def put_home(s: str, local: Path, rel: str, mode: str = "600") -> None:
    """Copy a laptop file into the Termux home, owned by the Termux user."""
    p.adb(s, "push", str(local), "/data/local/tmp/geeg-put")
    u = uid(s)
    d = f"{H}/{rel}".rsplit("/", 1)[0]
    # cat, not mv (mv into app data fails), then owner and the app's SELinux categories
    p.su(s, f"C=$(ls -Zd {H} | cut -d\" \" -f1); mkdir -p {d} && cat /data/local/tmp/geeg-put > {H}/{rel} && "
            f"rm /data/local/tmp/geeg-put && chown {u}:{u} {d} {H}/{rel} && chmod {mode} {H}/{rel} && "
            f"chcon $C {d} {H}/{rel}")


def tx(s: str, script_rel: str, background: bool = False, timeout: int = 600, little: str = "") -> str:
    # little: run on the little cores at lowest priority, so builds don't slow the model server
    cmd = (f"taskset {little} nice -n 19 " if little else "") + f"sh /data/geeg/tx.sh {H}/{script_rel}"
    if background:
        return p.su(s, f"setsid {cmd} </dev/null >/dev/null 2>&1 &", check=False, timeout=60)
    return p.su(s, cmd, check=False, timeout=timeout)


def cmd_install(wid: str, w: dict) -> dict:
    s = worker_serial(w["serial"])
    out = {}
    for name, sha in APK_SHA.items():
        f = APKS / name
        if hashlib.sha256(f.read_bytes()).hexdigest() != sha:
            raise RuntimeError(f"{name}: sha256 mismatch")
        p.sh(s, "input keyevent KEYCODE_WAKEUP", check=False)  # Play Protect only checks with the screen on
        # Android 14+ blocks apps that target an old SDK (Termux targets 28) unless asked not to
        sdk = int(p.sh(s, "getprop ro.build.version.sdk", check=False).strip() or 0)
        extra = ["--bypass-low-target-sdk-block"] if sdk >= 34 else []
        out[name] = p.adb(s, "install", "-r", *extra, str(f), check=False, timeout=300).strip().splitlines()[-1]
    p.sh(s, "input keyevent KEYCODE_WAKEUP; wm dismiss-keyguard; am start -n com.termux/.app.TermuxActivity", check=False)
    for _ in range(30):  # first start unpacks the bootstrap
        time.sleep(3)
        if p.su(s, "ls /data/data/com.termux/files/usr/bin/bash 2>/dev/null", check=False).strip():
            break
    p.sh(s, "am start -n com.termux.boot/.BootActivity", check=False)  # registers the boot receiver
    # without this a background Termux gets REJECT_ALL from the network policy (standby rules)
    for pkg in ("com.termux", "com.termux.boot"):
        p.sh(s, f"dumpsys deviceidle whitelist +{pkg}; am set-standby-bucket {pkg} active; "
                f"cmd appops set {pkg} RUN_ANY_IN_BACKGROUND allow", check=False)
    p.adb(s, "push", str(HERE / "tx.sh"), "/data/local/tmp/geeg-tx.sh")
    p.su(s, "mv /data/local/tmp/geeg-tx.sh /data/geeg/tx.sh && chmod 755 /data/geeg/tx.sh")
    out["bootstrap"] = bool(p.su(s, "ls /data/data/com.termux/files/usr/bin/bash", check=False).strip())
    return {"id": wid, **out}


def cmd_setup(wid: str, w: dict) -> dict:
    s = worker_serial(w["serial"])
    put_home(s, HERE / "setup-termux.sh", "geeg/setup.sh", "700")
    big = int(json.loads((p.GEEG_ROOT / "workers" / wid / "serve.json").read_text()).get("cpumask") or "f0", 16)
    tx(s, "geeg/setup.sh", background=True, little=f"{0xff & ~big:02x}")
    return {"id": wid, "setup": "started, log ~/geeg/setup.log"}


def cmd_agent(wid: str, w: dict) -> dict:
    s = worker_serial(w["serial"])
    u = uid(s)
    for f in ("agent.py", "workmem.py", "workerprof.py", "../ctxjobs.py", "start-geeg.sh"):
        put_home(s, HERE / f, f"geeg/{Path(f).name}", "700")
    put_home(s, HERE / "start-geeg.sh", ".termux/boot/start-geeg", "700")
    # identity for the coordinator: id + this phone's worker token (the laptop copy of worker.json)
    token = json.loads((p.GEEG_ROOT / "workers" / wid / "worker.json").read_text())["token"]
    tmp = HERE / f".agent-{wid}.json"
    tmp.write_text(json.dumps({"id": wid, "token": token, "coordinator": f"http://127.0.0.1:{COORD_PORT}",
                               "llm": "http://127.0.0.1:8092"}))
    try:
        put_home(s, tmp, "geeg/agent.json", "600")
    finally:
        tmp.unlink()
    if not SSH_KEY.exists():
        raise RuntimeError(f"missing {SSH_KEY}.pub (ssh-keygen -t ed25519 -N '' -f {SSH_KEY})")
    put_home(s, SSH_KEY.with_suffix(".pub"), ".ssh/authorized_keys", "600")
    p.su(s, f"chmod 700 {H}/.ssh")
    done = no_root(s, u)
    done.update(reverse_ports(s))  # phone -> laptop coordinator and webgate over USB, nothing else
    p.adb(s, "forward", f"tcp:{19020 + int(wid[1:])}", "tcp:8022", check=False)
    p.su(s, f"pkill -u {u} -f [g]eeg/agent.py", check=False)
    p.adb(s, "push", str(HERE / "geeg-agent.sh"), "/data/local/tmp/geeg-agent.sh")
    p.su(s, "cat /data/local/tmp/geeg-agent.sh > /data/adb/service.d/geeg-agent.sh && rm /data/local/tmp/geeg-agent.sh && "
            "chmod 755 /data/adb/service.d/geeg-agent.sh")
    tx(s, "geeg/start-geeg.sh", background=True)
    return {"id": wid, "agent": "started", **done, "ssh": f"ssh -p {19020 + int(wid[1:])} -i {SSH_KEY} 127.0.0.1"}


def cmd_status(wid: str, w: dict) -> dict:
    s = worker_serial(w["serial"])
    r = p.su(s, f"tail -3 {H}/geeg/setup.log 2>/dev/null; grep -E 'PIP_(OK|FAIL)' {H}/geeg/setup.log 2>/dev/null | tr '\\n' ' '; "
                f"echo; pgrep -f [g]eeg/agent.py >/dev/null && echo agent:up || echo agent:down; "
                f"pgrep -f [s]shd >/dev/null && echo sshd:up || echo sshd:down", check=False)
    return {"id": wid, "status": [l for l in r.splitlines() if l.strip()]}


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[0] not in ("install", "setup", "agent", "status"):
        print(__doc__)
        return 2
    if argv[0] in ("install", "setup", "agent"):  # 7.10: nothing goes to the phones unless the privacy gate passes
        sys.path.insert(0, str(HERE.parent))
        import privacy
        ok, out = privacy.gate_passes()
        if not ok:
            print(json.dumps({"error": "privacy gate failed (py -m unittest test_privacy_gate): not deploying",
                              "detail": out[-600:]}))
            return 1
    fn = {"install": cmd_install, "setup": cmd_setup, "agent": cmd_agent, "status": cmd_status}[argv[0]]
    for wid, w in p.targets(argv[1]):
        try:
            print(json.dumps(fn(wid, w)), flush=True)
        except Exception as e:
            print(json.dumps({"id": wid, "error": str(e)[:300]}), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
