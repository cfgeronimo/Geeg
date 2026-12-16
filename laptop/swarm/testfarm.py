"""Test farm: one build's tests sharded across the worker phones side by side (finish plan step 8).

    py testfarm.py run --commit <sha> [--tree DIR] [--apk app.apk --test-apk app-androidTest.apk]
                       [--phones P1,P2] [--laptop-alone] [--shard-timeout 900]
    py testfarm.py status                                  # which phones the farm could take now

Two kinds of shard:
  android  the farm build (package app.geeg.test, tests app.geeg.test.test) installed on a phone as a test device,
           `am instrument -e numShards N -e shardIndex i`; it talks to a sandbox of the laptop service on port 8779,
           which runs here on the laptop (sandbox.py serve, its own folder and made-up tokens) and reaches the phone
           with `adb reverse tcp:8779 tcp:8779` (removed after the run). The token goes in as -e farmToken, never logged.
  python   the laptop app's tests (sandbox.py list / tests), split by file, run in Termux on the phone from a clean
           copy of that commit's laptop/ tree (~/farm/<run>, removed after).

A phone is taken only when it is idle (no agent job running), cool (CPU < 70 C, battery < 40 C) and charged (>= 35%);
while the farm has it, the coordinator gives it no jobs (C:\\Geeg\\farm\\hold.json). The live N30 is never a test
device. A shard whose phone drops, runs hot, runs low or times out is rerun on the laptop (python; under
C:\\Geeg\\heavy.lock) or on another phone (android: the laptop has no Android device). Green only if every shard is green.

Report: C:\\Geeg\\farm\\reports\\<commit>.json and C:\\Geeg\\farm\\latest.json (written atomically):
{"commit","green","started","finished","apk_sha256":{"app","test"},"shards":[{"index","kind","device","green","tests",
"failed","seconds","rerun_on_laptop","reason"}],"laptop_alone_seconds"}. Exit code 0 when green, 1 when red: an
install script must not install a red build (`testfarm.py gate <commit>` exits 1 unless that commit's report is green
and its APK hashes match the files about to be installed).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("GEEG_ROOT", r"C:\Geeg"))
FARM = ROOT / "farm"
HOLD = FARM / "hold.json"
N30_SERIALS = {"de55e241"}            # the live assistant phone: never a test device
APP_PKG, TEST_PKG = "app.geeg.test", "app.geeg.test.test"
RUNNER = f"{TEST_PKG}/androidx.test.runner.AndroidJUnitRunner"
SANDBOX_PORT = 8779
MIN_BATT, MAX_CPU_C, MAX_BATT_C = 35, 70.0, 40.0
MIN_SDK = int(os.environ.get("GEEG_FARM_MIN_SDK", "28"))  # the farm build's minSdk (P4 is Android 9 = 28)
TERMUX_HOME = "/data/data/com.termux/files/home"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


# ---------- shards and the report (pure: unit-tested without phones) ----------
@dataclass
class Shard:
    index: int
    kind: str                       # android | python
    files: list = field(default_factory=list)
    device: str | None = None
    green: bool = False
    tests: int = 0
    failed: list = field(default_factory=list)
    seconds: float = 0.0
    rerun_on_laptop: bool = False
    reason: str | None = None       # dropped | hot | low_battery | timeout | no_device | None

    def row(self) -> dict:
        return {"index": self.index, "kind": self.kind, "device": self.device, "green": self.green,
                "tests": self.tests, "failed": self.failed, "seconds": round(self.seconds, 1),
                "rerun_on_laptop": self.rerun_on_laptop, "reason": self.reason}


def split(files: list[str], n: int) -> list[list[str]]:
    """Round-robin by file, biggest first, so shards come out about even. Empty shards are dropped."""
    out = [[] for _ in range(max(1, n))]
    for i, f in enumerate(files):
        out[i % len(out)].append(f)
    return [s for s in out if s]


def eligible(phone: dict) -> str | None:
    """Why this phone can't be taken now, or None."""
    if phone.get("serial") in N30_SERIALS:
        return "live N30"
    if phone.get("state") != "device":
        return "dropped"
    if phone.get("busy"):
        return "busy"
    if (phone.get("batt_level") or 0) < MIN_BATT:
        return "low_battery"
    if (phone.get("cpu_c") or 0) >= MAX_CPU_C or (phone.get("batt_c") or 0) >= MAX_BATT_C:
        return "hot"
    return None


def parse_instrument(out: str) -> tuple[bool, int, list[str]]:
    """`am instrument -w` output -> (green, tests run, failed test names)."""
    failed = re.findall(r"(?m)^\d+\) (\S+)\(([\w.$]+)\)", out)
    names = [f"{c}#{m}" for m, c in failed]
    m = re.search(r"OK \((\d+) tests?\)", out)
    if m:
        return (not names), int(m.group(1)), names
    m = re.search(r"Tests run: (\d+),\s+Failures: (\d+)", out)
    if m:
        return False, int(m.group(1)), names or [f"{m.group(2)} failures"]
    if "INSTRUMENTATION_FAILED" in out or "Process crashed" in out or "INSTRUMENTATION_RESULT: shortMsg" in out:
        return False, 0, names or ["instrumentation crashed"]
    return False, 0, names or ["no result"]


def parse_python(lines: str) -> tuple[bool, int, list[str]]:
    """sandbox.py tests: one JSON line per file {"file","ok","ran","seconds","why"}."""
    ran, failed, seen = 0, [], 0
    for line in lines.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            r = json.loads(line)
        except ValueError:
            continue
        seen += 1
        ran += int(r.get("ran") or 0)
        if not r.get("ok"):
            failed.append(f"{r.get('file')}: {str(r.get('why') or '')[:200]}")
    return seen > 0 and not failed, ran, failed or ([] if seen else ["no result"])


def sha256(path) -> str | None:
    if not path or not Path(path).exists():
        return None
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def report(commit: str, shards: list[Shard], started: float, apk: dict, laptop_alone: float | None) -> dict:
    return {"commit": commit, "green": bool(shards) and all(s.green for s in shards),
            "started": started, "finished": time.time(), "apk_sha256": apk,
            "shards": [s.row() for s in shards], "laptop_alone_seconds": laptop_alone}


def write_report(rep: dict, farm: Path = FARM) -> Path:
    """reports/<commit>.json and latest.json, each written to a temp file and renamed into place."""
    out = farm / "reports" / f"{rep['commit']}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    for p in (out, farm / "latest.json"):
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(rep, indent=1), encoding="utf-8")
        os.replace(tmp, p)
    return out


def gate(commit: str, apk: str | None = None, test_apk: str | None = None, farm: Path = FARM) -> tuple[bool, str]:
    """For install scripts: True only when this commit's report is green and the APKs are the ones tested."""
    p = farm / "reports" / f"{commit}.json"
    if not p.exists():
        return False, f"no farm report for {commit}"
    rep = json.loads(p.read_text(encoding="utf-8"))
    if not rep.get("green"):
        bad = [s for s in rep.get("shards", []) if not s.get("green")]
        return False, f"red: {len(bad)} shard(s) failed"
    for k, f in (("app", apk), ("test", test_apk)):
        if f and rep.get("apk_sha256", {}).get(k) != sha256(f):
            return False, f"{k} APK is not the one the farm tested"
    return True, "green"


# ---------- holding phones away from jobs ----------
def hold(ids: list[str], farm: Path = FARM) -> None:
    farm.mkdir(parents=True, exist_ok=True)
    tmp = farm / "hold.tmp"
    tmp.write_text(json.dumps({"ids": sorted(ids), "at": time.time()}), encoding="utf-8")
    os.replace(tmp, farm / "hold.json")


def held(path: Path = HOLD, ttl: float = 3600) -> set[str]:
    """Phones the farm has now (the coordinator skips them). A stale file (farm died) is ignored after an hour."""
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        return set(d.get("ids") or []) if time.time() - float(d.get("at") or 0) < ttl else set()
    except (OSError, ValueError):
        return set()


# ---------- phones (adb) ----------
class Phones:
    """What the farm does on phones. Tests replace this with a fake."""

    def __init__(self):
        sys.path.insert(0, str(HERE))
        import provision as p
        self.p = p

    def list(self) -> list[dict]:
        out = []
        import sqlite3
        busy = set()
        try:
            db = sqlite3.connect(str(ROOT / "agent-test.db"))
            busy = {r[0] for r in db.execute("SELECT worker FROM agent_tasks WHERE state='running'")}
            vit = {r[0]: r[1:] for r in db.execute("SELECT id, batt_level, cpu_c, batt_c FROM workers")}
            db.close()
        except Exception:
            vit = {}
        for wid, w in self.p.load_workers().items():
            st = self.p.adb(w["serial"], "get-state", check=False)
            lvl, cpu, bat = vit.get(wid, (None, None, None))
            out.append({"id": wid, "serial": w["serial"], "state": str(st).strip(), "busy": wid in busy,
                        "batt_level": lvl, "cpu_c": cpu, "batt_c": bat})
        return out

    def alive(self, ph: dict) -> str | None:
        """Re-check a phone during its shard: dropped, hot or low battery."""
        st = str(self.p.adb(ph["serial"], "get-state", check=False)).strip()
        if st != "device":
            return "dropped"
        t = self.p.su(ph["serial"], "cat /sys/class/power_supply/battery/capacity /sys/class/power_supply/battery/temp",
                      check=False, timeout=20).split()
        try:
            if int(t[0]) < 20:
                return "low_battery"
            if int(t[1]) >= 450:
                return "hot"
        except (IndexError, ValueError):
            pass
        return None

    def sdk(self, ph: dict) -> int:
        try:
            return int(str(self.p.adb(ph["serial"], "shell", "getprop", "ro.build.version.sdk", check=False)).strip())
        except ValueError:
            return 0

    def run_python(self, ph: dict, tarball: Path, files: list[str], run: str, timeout: float) -> str:
        s = ph["serial"]
        d = f"{TERMUX_HOME}/farm/{run}"
        self.p.adb(s, "push", str(tarball), f"/data/local/tmp/farm-{run}.tar", check=False)
        script = (f"rm -rf {d}; mkdir -p {d} && cd {d} && tar xf /data/local/tmp/farm-{run}.tar && "
                  f"cd laptop/swarm && timeout {int(timeout)} python sandbox.py tests {' '.join(map(shlex.quote, files))}"
                  f"; cd {TERMUX_HOME}; rm -rf {d}")
        self.p.adb(s, "shell", f"echo {shlex.quote(script)} > /data/local/tmp/farm-{run}.sh", check=False)
        self.p.su(s, f"chmod 644 /data/local/tmp/farm-{run}.tar /data/local/tmp/farm-{run}.sh", check=False)
        try:
            return self.p.su(s, f"sh /data/geeg/tx.sh /data/local/tmp/farm-{run}.sh", check=False, timeout=timeout + 60)
        finally:
            self.p.su(s, f"rm -f /data/local/tmp/farm-{run}.tar /data/local/tmp/farm-{run}.sh", check=False)

    def run_android(self, ph: dict, apk: str, test_apk: str, index: int, n: int, token: str, timeout: float) -> str:
        s = ph["serial"]
        try:
            for a in (apk, test_apk):
                self.p.adb(s, "install", "-r", "-t", a, check=False, timeout=300)
            self.p.adb(s, "reverse", f"tcp:{SANDBOX_PORT}", f"tcp:{SANDBOX_PORT}", check=False)
            args = ["shell", "am", "instrument", "-w", "-e", "numShards", str(n), "-e", "shardIndex", str(index)]
            if token:
                args += ["-e", "farmToken", token]
            return str(self.p.adb(s, *args, RUNNER, check=False, timeout=timeout))
        finally:  # test app data is separate from the worker agent's; nothing of the farm stays on the phone
            for pkg in (TEST_PKG, APP_PKG):
                self.p.adb(s, "uninstall", pkg, check=False)
            self.p.adb(s, "reverse", "--remove", f"tcp:{SANDBOX_PORT}", check=False)


def run_python_on_laptop(tree: Path, files: list[str], timeout: float) -> str:
    """A rerun of python shards on the laptop, under heavy.lock (one heavy job at a time)."""
    from heavylock import heavy
    with heavy("test farm: laptop rerun"):
        p = subprocess.run([sys.executable, "sandbox.py", "tests", *files], cwd=tree / "laptop" / "swarm",
                           capture_output=True, text=True, timeout=timeout, creationflags=NO_WINDOW)
    return p.stdout


# ---------- the run ----------
def run(commit: str, tree: Path, phones_api, apk: str | None = None, test_apk: str | None = None,
        only: list[str] | None = None, shard_timeout: float = 900, laptop_rerun=run_python_on_laptop,
        python_files: list[str] | None = None, token: str = "", laptop_alone: float | None = None,
        farm: Path = FARM) -> dict:
    started = time.time()
    run_id = f"{commit[:12]}-{int(started)}"
    phones = [p for p in phones_api.list() if (not only or p["id"] in only)]
    free = [p for p in phones if eligible(p) is None]
    shards: list[Shard] = []
    # android shards: one per phone that can install the build
    if apk and test_apk:
        adev = [p for p in free if phones_api.sdk(p) >= MIN_SDK]
        shards += [Shard(i, "android", device=p["id"]) for i, p in enumerate(adev)]
    # python shards: split by file over the free phones
    files = python_files if python_files is not None else []
    pshards = split(files, len(free) or 1)
    for j, fs in enumerate(pshards):
        shards.append(Shard(j, "python", files=fs, device=free[j]["id"] if j < len(free) else None))
    hold([p["id"] for p in free], farm)
    tarball = None
    if pshards and free:
        tarball = Path(tempfile.gettempdir()) / f"farm-{run_id}.tar"
        subprocess.run(["git", "-C", str(tree), "archive", "-o", str(tarball), commit, "laptop"], check=False,
                       creationflags=NO_WINDOW) if (tree / ".git").exists() else \
            subprocess.run(["tar", "cf", str(tarball), "-C", str(tree), "laptop"], check=False, creationflags=NO_WINDOW)
    byid = {p["id"]: p for p in phones}
    n_android = sum(1 for s in shards if s.kind == "android")

    def do(sh: Shard):
        t0 = time.time()
        ph = byid.get(sh.device)
        try:
            if ph is None:
                raise RuntimeError("no_device")
            if sh.kind == "android":
                out = phones_api.run_android(ph, apk, test_apk, sh.index, n_android, token, shard_timeout)
                sh.green, sh.tests, sh.failed = parse_instrument(out)
            else:
                out = phones_api.run_python(ph, tarball, sh.files, run_id, shard_timeout)
                sh.green, sh.tests, sh.failed = parse_python(out)
            if time.time() - t0 > shard_timeout:
                raise RuntimeError("timeout")
            if not sh.green and sh.failed == ["no result"]:
                why = phones_api.alive(ph)
                if why:
                    raise RuntimeError(why)
        except (RuntimeError, subprocess.TimeoutExpired, OSError) as e:
            sh.reason = str(e) if str(e) in ("dropped", "hot", "low_battery", "timeout", "no_device") else "timeout" \
                if isinstance(e, subprocess.TimeoutExpired) else "dropped"
            sh.green = False
        sh.seconds = time.time() - t0

    threads = [threading.Thread(target=do, args=(s,), daemon=True) for s in shards]
    for t in threads:
        t.start()
    for t in threads:
        t.join(shard_timeout + 120)
    # reruns: python shards on the laptop; android shards on another free phone that passed its own shard
    for sh in shards:
        if sh.reason is None:
            continue
        t0 = time.time()
        if sh.kind == "python":
            sh.rerun_on_laptop = True
            sh.green, sh.tests, sh.failed = parse_python(laptop_rerun(tree, sh.files, shard_timeout))
        else:
            other = next((byid[s.device] for s in shards if s.kind == "android" and s.green and s.device != sh.device),
                         None)
            if other:
                out = phones_api.run_android(other, apk, test_apk, sh.index, n_android, token, shard_timeout)
                sh.green, sh.tests, sh.failed = parse_instrument(out)
                sh.device = other["id"]
        sh.seconds += time.time() - t0
    hold([], farm)
    if tarball and tarball.exists():
        tarball.unlink()
    rep = report(commit, shards, started, {"app": sha256(apk), "test": sha256(test_apk)}, laptop_alone)
    write_report(rep, farm)
    return rep


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in ("run", "status", "gate"):
        print(__doc__)
        return 2
    if argv[0] == "status":
        for p in Phones().list():
            print(p["id"], eligible(p) or "free")
        return 0
    if argv[0] == "gate":
        ok, why = gate(argv[1], *(argv[2:4]))
        print(json.dumps({"green": ok, "why": why}))
        return 0 if ok else 1
    import argparse
    a = argparse.ArgumentParser()
    a.add_argument("cmd")
    a.add_argument("--commit", required=True)
    a.add_argument("--tree", default=str(HERE.parent.parent))
    a.add_argument("--apk")
    a.add_argument("--test-apk")
    a.add_argument("--phones")
    a.add_argument("--shard-timeout", type=float, default=900)
    a.add_argument("--laptop-alone", action="store_true")
    a.add_argument("--token-file", help="sandbox.json holding the made-up phone_token (never printed)")
    o = a.parse_args(argv)
    tree = Path(o.tree)
    lst = subprocess.run([sys.executable, "sandbox.py", "list"], cwd=tree / "laptop" / "swarm", capture_output=True,
                         text=True, creationflags=NO_WINDOW).stdout.split()
    token, sandbox = "", None
    if o.token_file:
        token = json.loads(Path(o.token_file).read_text())["phone_token"]
    elif o.apk:  # the farm app talks to a sandbox of the service on the laptop (8779), reached by adb reverse
        sroot = FARM / f"sandbox-{o.commit[:12]}"
        sandbox = subprocess.Popen([sys.executable, "sandbox.py", "serve", "--root", str(sroot)],
                                   cwd=tree / "laptop" / "swarm", stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   creationflags=NO_WINDOW)
        for _ in range(30):
            if (sroot / "sandbox.json").exists():
                break
            time.sleep(1)
        token = json.loads((sroot / "sandbox.json").read_text())["phone_token"]
    alone = None
    if o.laptop_alone:
        t0 = time.time()
        run_python_on_laptop(tree, lst, 3600)
        alone = round(time.time() - t0, 1)
    try:
        rep = run(o.commit, tree, Phones(), o.apk, o.test_apk, o.phones.split(",") if o.phones else None,
                  o.shard_timeout, python_files=lst, token=token, laptop_alone=alone)
    finally:
        if sandbox:
            sandbox.terminate()
    print(json.dumps({"green": rep["green"], "shards": len(rep["shards"]),
                      "seconds": round(rep["finished"] - rep["started"], 1), "laptop_alone_seconds": alone}))
    return 0 if rep["green"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
