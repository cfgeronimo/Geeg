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

A phone is taken only when it is idle (no agent job running), not hot (pause at CPU >= 85 C or battery >= 45 C, as the coordinator; a phone refused as hot waits until it is under 70 C / 40 C) and charged (>= 35%);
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

import contextlib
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


class _NoLock:
    def step(self, what):
        return contextlib.nullcontext()


LOCK = _NoLock()  # main() sets a heavylock.Brief: heavy.lock only for the steps that load the laptop or USB
RUNNER = f"{TEST_PKG}/androidx.test.runner.AndroidJUnitRunner"
N30_RESULTS = f"/sdcard/Android/data/{APP_PKG}/files/farm_results.jsonl"
SANDBOX_PORT = 8779
MIN_BATT = 35
# Same rule as coordinator.py: pause at 85 C CPU / 45 C battery, resume under 70 C / 40 C.
MAX_CPU_C, MAX_BATT_C, COOL_CPU_C, COOL_BATT_C = 85.0, 45.0, 70.0, 40.0
_HOT: set[str] = set()   # phones refused as hot in this process, held until cool again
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
    skipped: list = field(default_factory=list)
    tripped: list = field(default_factory=list)
    done: list = field(default_factory=list)
    not_finished: list = field(default_factory=list)
    rerun: list = field(default_factory=list)
    crashed: list = field(default_factory=list)     # tests running when the process died (even if a rerun passed)
    first_device: str | None = None                 # where the shard started, when it moved
    arm: str | None = None                          # plain | fast: which app build the phone ran
    fallback: str | None = None                     # "SIGILL on fast: reran on plain"

    def row(self) -> dict:
        return {"index": self.index, "kind": self.kind, "device": self.device, "green": self.green,
                "tests": self.tests, "failed": self.failed, "seconds": round(self.seconds, 1),
                "rerun_on_laptop": self.rerun_on_laptop, "reason": self.reason, "skipped": self.skipped,
                "not_finished": self.not_finished, "rerun": self.rerun, "crashed": self.crashed,
                "first_device": self.first_device or self.device, "arm": self.arm, "fallback": self.fallback}


TIMINGS = FARM / "timings.json"
REPLAY = FARM / "replay"            # D: is archive-only (cfg's rule), so replay results stay on C:
REGRESSION = FARM / "regression"    # the laptop thread's regression cases (*.jsonl); run with every farm run


def load_timings(path: Path = TIMINGS) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_timings(new: dict, path: Path = TIMINGS) -> None:
    """Keeps a running average per test file / case id (seconds)."""
    t = load_timings(path)
    for k, v in new.items():
        t[k] = round(v if k not in t else 0.5 * t[k] + 0.5 * v, 2)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(t, indent=0, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def split(items: list[str], n: int, timings: dict | None = None, default: float = 10.0) -> list[list[str]]:
    """Balance shards by past seconds, not by count: longest first onto the shard with the least time so far.
    Items with no history count as `default` (the median of known ones when there are any). Empty shards dropped."""
    t = timings or {}
    known = sorted(t.values())
    d = known[len(known) // 2] if known else default
    out = [[] for _ in range(max(1, n))]
    load = [0.0] * len(out)
    for it in sorted(items, key=lambda x: (-t.get(x, d), x)):
        i = load.index(min(load))
        out[i].append(it)
        load[i] += t.get(it, d)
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
    cpu, bat, key = phone.get("cpu_c") or 0, phone.get("batt_c") or 0, phone.get("serial") or phone.get("id")
    if phone.get("cooling") is not None:   # the coordinator's call, which knows each phone's own CPU limit (step B)
        if phone["cooling"] or bat >= MAX_BATT_C:
            _HOT.add(key)
            return "hot"
        _HOT.discard(key)
        return None
    if cpu >= MAX_CPU_C or bat >= MAX_BATT_C:
        _HOT.add(key)
        return "hot"
    if key in _HOT:
        if cpu >= COOL_CPU_C or bat >= COOL_BATT_C:
            return "hot"
        _HOT.discard(key)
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


def parse_raw(out: str) -> tuple[bool, int, list[str], list[str]]:
    """`am instrument -r` output -> (green, tests finished, failed names, skipped names). Codes: 0 ok, -1 error,
    -2 failure, -3 ignored, -4 assumption failure (skipped). Falls back to the plain parser without status codes."""
    cur, done, stack_of, in_stack = {}, [], {}, None
    for line in out.splitlines():
        if in_stack is not None and not line.startswith("INSTRUMENTATION_"):
            in_stack.append(line)
            continue
        in_stack = None
        if line.startswith("INSTRUMENTATION_STATUS: stack="):
            in_stack = cur.setdefault("stack", [line.split("=", 1)[1]])
            continue
        m = re.match(r"INSTRUMENTATION_STATUS: (class|test)=(.*)", line)
        if m:
            cur[m.group(1)] = m.group(2).strip()
            continue
        m = re.match(r"INSTRUMENTATION_STATUS_CODE: (-?\d+)", line)
        if m:
            code = int(m.group(1))
            if code != 1 and cur.get("test"):
                name = f"{cur.get('class', '')}#{cur['test']}"
                done.append((name, code))
                if cur.get("stack"):  # first lines of the failure, no more (test text only, no app data)
                    stack_of[name] = " | ".join(l.strip() for l in cur["stack"][:3] if l.strip())[:300]
            cur = {}
    if not done:
        g, n, failed = parse_instrument(out)
        return g, n, failed, []
    failed = [f"{t}: {stack_of[t]}" if t in stack_of else t for t, c in done if c in (-1, -2)]
    skipped = [t for t, c in done if c in (-3, -4)]
    # only "INSTRUMENTATION_CODE: -1" means the runner finished (code 0 also ends keyDispatchingTimedOut, attach failures)
    crashed = "INSTRUMENTATION_FAILED" in out or "Process crashed" in out or "INSTRUMENTATION_CODE: -1" not in out
    ran = len(done) - len(skipped)
    return (not failed and not crashed and bool(done)), ran, failed + (["instrumentation did not finish"] if crashed else []), skipped


def listed_tests(out: str) -> list[str]:
    """Test names from a listing run (`-e log true -r`): every test reports without running."""
    names, cur = [], {}
    for line in out.splitlines():
        m = re.match(r"INSTRUMENTATION_STATUS: (class|test)=(.*)", line)
        if m:
            cur[m.group(1)] = m.group(2).strip()
        elif line.startswith("INSTRUMENTATION_STATUS_CODE: 1") and cur.get("test"):
            n = f"{cur.get('class', '')}#{cur['test']}"
            if n not in names:
                names.append(n)
    return names


TEXT_EXT = (".txt", ".tsv", ".csv", ".json", ".jsonl", ".md", ".xml", ".yaml", ".yml", ".properties")
SEED_NAME = re.compile(r"(^|/)[^/]*(mind[-_]?seed|seed)[^/]*$", re.I)


KNOWN_SKIP = re.compile(os.environ.get("GEEG_FARM_KNOWN_SKIP", r"FarmReplayTest#.*chat"), re.I)  # no model file
ALLOW_FILE = HERE / "farm_allow.json"   # exact path + sha256 of the bytes in the APK; nothing is skipped by name


def load_allow(path: Path = ALLOW_FILE) -> dict:
    """path -> set of exact sha256 values allowed at that path."""
    out: dict = {}
    try:
        for a in json.loads(path.read_text(encoding="utf-8")):
            out.setdefault(a["path"], set()).add(a["sha256"].lower())
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    return out


class _Archive:
    """An APK (zip) or a Python-shard tarball, read the same way: names and bytes."""

    def __init__(self, path):
        import tarfile
        import zipfile
        self.zip = zipfile.ZipFile(path) if zipfile.is_zipfile(path) else None
        self.tar = None if self.zip else tarfile.open(path)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        (self.zip or self.tar).close()

    def namelist(self) -> list[str]:
        if self.zip:
            return self.zip.namelist()
        return [m.name for m in self.tar.getmembers() if m.isfile()]

    def read(self, name: str) -> bytes:
        return self.zip.read(name) if self.zip else self.tar.extractfile(name).read()


def scan_apk(path, allowed: list | None = None, allow: dict | None = None) -> list[str]:
    """Problems that stop an install: a seed-like file, or a text asset the privacy gate trips on (or that names
    the owner's handle). Never prints what tripped it, only the file name and the reason. A file listed in
    farm_allow.json passes only when its bytes hash to the listed sha256; `allowed` collects the files that did."""
    import hashlib as _h
    sys.path.insert(0, str(HERE))
    import privacy
    allow = load_allow() if allow is None else allow
    bad = []
    with _Archive(path) as z:
        for name in z.namelist():
            if name in allow:
                ok = allow[name] if isinstance(allow[name], (set, frozenset)) else {allow[name]}
                if _h.sha256(z.read(name)).hexdigest() in ok:
                    if allowed is not None:
                        allowed.append(name)
                    continue
                bad.append(f"{name}: not the allowed content (hash differs)")
                continue
            low = name.lower()
            if SEED_NAME.search(low) and not low.endswith((".class", ".dex")):
                bad.append(f"{name}: seed file in the package")
                continue
            if not low.endswith(TEXT_EXT) or low.startswith(("meta-inf/", "res/")) or low == "androidmanifest.xml":
                continue
            text = z.read(name).decode("utf-8", "replace")
            why = privacy.screen(text)
            if why or re.search(r"\bcfg\b", text, re.I):
                bad.append(f"{name}: privacy gate ({why or 'names the owner'})")
    return bad


def parse_python(lines: str, expected: list[str] | None = None) -> tuple[bool, int, list[str]]:
    """sandbox.py tests: one JSON line per file {"file","ok","ran","seconds","why"} ("ran" may be text such as
    "Ran 3 tests in 0.1s"). Every file sent must come back: a missing one is "not finished", never a pass."""
    ran, failed, seen, done = 0, [], set(), None
    for line in lines.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if r.get("done"):                       # sandbox.py's closing line {"done", "files", "failed"}
            done = r
            continue
        if "file" not in r:
            continue
        seen.add(r.get("file"))
        m = re.search(r"\d+", str(r.get("tests", r.get("ran")) or "0"))
        ran += int(m.group()) if m else 0
        if not r.get("ok"):
            failed.append(f"{r.get('file')}: {str(r.get('why') or '')[:200]}")
    if expected is not None:
        missing = [f for f in expected if f not in seen]
        if missing:
            failed.append("not finished: " + ", ".join(missing))
    elif not seen:
        failed.append("no result")
    if seen and done is None:
        failed.append("not finished: no closing line")
    return bool(seen) and not failed, ran, failed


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


KINDS = (("oneplus5", "a5000"), ("oneplus5t", "a5010"), ("motog", "moto g"), ("pixel4a", "pixel 4a"),
         ("pixel4", "pixel 4"))


def kind_of(model: str) -> str:
    m = (model or "").lower()
    return next((k for k, mark in KINDS if mark in m), m or "unknown")


def one_of_each_kind(phones: list[dict], models: dict[str, str], farm: Path = FARM) -> tuple[list[str], list[str]]:
    """Gating default: one free healthy phone of each kind (the Android 9 OnePlus 5 always among them); unknown or
    equal phones of a kind take turns run after run. -> (picked ids, kinds left out because none was healthy)."""
    last = set()
    try:
        last = {r.get("first_device") or r.get("device")
                for r in json.loads((farm / "latest.json").read_text(encoding="utf-8")).get("shards", [])}
    except (OSError, ValueError):
        pass
    by: dict[str, list[dict]] = {}
    for p in phones:
        by.setdefault(kind_of(models.get(p["id"], "")), []).append(p)
    picked, left = [], []
    for kind in sorted(by):
        ok = [p for p in by[kind] if eligible(p) is None]
        if not ok:
            left.append(f"{kind} ({', '.join(p['id'] for p in by[kind])}: not healthy)")
            continue
        ok.sort(key=lambda p: (p["id"] in last, p["id"]))  # rotation: the one used last time goes to the back
        picked.append(ok[0]["id"])
    return picked, left


def fastest(phones: list[dict], n: int = 3, farm: Path = FARM) -> list[str]:
    """The n healthy phones with the fewest seconds per test in the last report (unknown ones last)."""
    speed = {}
    try:
        for r in json.loads((farm / "latest.json").read_text(encoding="utf-8")).get("shards", []):
            if r.get("kind") == "android" and r.get("tests"):
                speed[r["device"]] = r["seconds"] / r["tests"]
    except (OSError, ValueError):
        pass
    ok = [p["id"] for p in phones if eligible(p) is None]
    return sorted(ok, key=lambda i: speed.get(i, 1e9))[:n]


def install_ok(rep: dict, farm: Path = FARM) -> bool:
    """The N30 install gate's field: green, every crashed test also passed on a second phone in this run or in
    the previous green run, and no test crashed in two runs in a row."""
    crashed = rep.get("crashed") or []
    if not rep.get("green"):
        return False
    prev = {}
    try:
        prev = json.loads((farm / "latest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    if prev.get("commit") == rep.get("commit") and prev.get("started") == rep.get("started"):
        prev = {}
    prev_crashed = set(prev.get("crashed") or [])
    prev_green = bool(prev.get("green")) and bool(prev.get("final"))
    for t in crashed:
        if t in prev_crashed:
            return False
        if not (rep.get("second_phone") or {}).get(t) and not prev_green:
            return False
    return True


def finish(rep: dict, farm: Path = FARM) -> Path:
    """The one write of a run's report, at the very end: install_ok and final set here and nowhere else."""
    rep["install_ok"] = install_ok(rep, farm)
    rep["final"] = True
    return write_report(rep, farm)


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
    if not rep.get("final"):
        return False, "report not final (run still going, or cut off)"
    if rep.get("green") and not rep.get("install_ok"):
        return False, "red: crashed test(s) not confirmed on a second phone: " + ", ".join(rep.get("crashed") or [])
    if not rep.get("green"):
        bad = [s for s in rep.get("shards", []) if not s.get("green")]
        why = [f"{len(bad)} shard(s) failed"]
        for k in ("not_run", "unexpected_skips", "privacy_tripped", "refused"):
            if rep.get(k):
                why.append(f"{k}: {len(rep[k])}")
        if rep.get("error"):
            why.append("runner error")
        return False, "red: " + ", ".join(why)
    andr = [x for x in rep.get("shards", []) if x.get("kind") == "android"]
    if not andr or sum(int(x.get("tests") or 0) for x in andr) <= 0:
        return False, "no android tests ran"
    if not rep.get("apk_sha256", {}).get("app"):
        return False, "report has no app APK hash"
    for k, f in (("app", apk), ("test", test_apk)):
        if f and rep.get("apk_sha256", {}).get(k) != sha256(f):
            return False, f"{k} APK is not the one the farm tested"
    return True, "green"


# ---------- holding phones away from jobs ----------
def hold(ids: list[str], farm: Path = FARM) -> None:
    farm.mkdir(parents=True, exist_ok=True)
    tmp = farm / "hold.tmp"
    from heavylock import me
    tmp.write_text(json.dumps({"ids": sorted(ids), "at": time.time(), **me()}), encoding="utf-8")
    os.replace(tmp, farm / "hold.json")


def held(path: Path = HOLD, ttl: float = 3 * 3600) -> set[str]:
    """Phones the farm has now (the coordinator skips them). Free again at once when the holder's process is gone
    or the file was written before the laptop's last boot (heavylock's rule); after 3 hours in any case."""
    from heavylock import dead
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        at = float(d.get("at") or 0)
        if time.time() - at >= ttl or dead(d, at):
            return set()
        return set(d.get("ids") or [])
    except (OSError, ValueError, TypeError):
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
            vit = {r[0]: r[1:] for r in db.execute("SELECT id, batt_level, cpu_c, batt_c, cooling FROM workers")}
            db.close()
        except Exception:
            vit = {}
        for wid, w in self.p.load_workers().items():
            st = self.p.adb(w["serial"], "get-state", check=False)
            lvl, cpu, bat, cool = vit.get(wid, (None, None, None, None))
            out.append({"id": wid, "serial": w["serial"], "state": str(st).strip(), "busy": wid in busy,
                        "batt_level": lvl, "cpu_c": cpu, "batt_c": bat, "cooling": cool})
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

    def fast(self, ph: dict) -> bool:
        """The CPU has the dot-product instructions the fast app build needs ("asimddp" in Features)."""
        return "asimddp" in str(self.p.adb(ph["serial"], "shell", "grep -m1 Features /proc/cpuinfo", check=False))

    def stop_tests(self, ph: dict) -> None:
        """End a running instrument run: force-stop the test packages (am instrument -w then returns)."""
        for pkg in (TEST_PKG if "TEST_PKG" in globals() else APP_PKG + ".test", APP_PKG):
            self.p.adb(ph["serial"], "shell", "am", "force-stop", pkg, check=False)

    def sigill(self, ph: dict) -> bool:
        """The test app died on an illegal instruction (crash buffer)."""
        out = str(self.p.adb(ph["serial"], "logcat", "-d", "-b", "crash", "-t", "200", check=False))
        return "SIGILL" in out and APP_PKG in out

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

    def mapped(self, s: str) -> bool:
        """The phone's `adb reverse tcp:8779` is there (adb drops it when the USB link blips, F14)."""
        return f"tcp:{SANDBOX_PORT} tcp:{SANDBOX_PORT}" in str(self.p.adb(s, "reverse", "--list", check=False))

    def map(self, s: str) -> bool:
        self.p.adb(s, "reverse", f"tcp:{SANDBOX_PORT}", f"tcp:{SANDBOX_PORT}", check=False)
        return self.mapped(s)

    def replay(self, ph: dict, cases: list[dict], run: str, timeout: float = 1800) -> list[dict]:
        """Runs replay_client.py in Termux on the phone against the laptop sandbox (adb reverse 8779).
        F14: when the mapping went missing during the run, the cases that could not connect are run once more after
        it is put back; if it cannot be put back they count as not run (unfinished), never as hard failures."""
        s = ph["serial"]
        try:
            self.map(s)
            rows = self._replay_once(s, cases, run, timeout)
            cut = {r["id"] for r in rows if r.get("error") in ("unreachable", "not_run")}
            if cut and not self.mapped(s):
                if self.map(s):
                    again = {r["id"]: r for r in self._replay_once(s, [c for c in cases if c["id"] in cut], run, timeout)}
                    rows = [again.get(r["id"], r) if r["id"] in cut else r for r in rows]
                else:
                    for r in rows:
                        if r["id"] in cut:
                            r.update(error="not_run", mapping_lost=True)
            return rows
        finally:
            self.p.adb(s, "reverse", "--remove", f"tcp:{SANDBOX_PORT}", check=False)

    def _replay_once(self, s: str, cases: list[dict], run: str, timeout: float) -> list[dict]:
        tmp = Path(tempfile.mkdtemp())
        base = f"/data/local/tmp/replay-{run}"
        try:
            (tmp / "cases.jsonl").write_text("".join(json.dumps(c) + "\n" for c in cases), encoding="utf-8")
            (tmp / "tok.json").write_text(json.dumps({"phone_token": sandbox_token()}), encoding="utf-8")
            (tmp / "go.sh").write_text(
                f"cd {base} && python replay_client.py cases.jsonl out.jsonl --token-file tok.json\n", newline="\n")
            self.p.adb(s, "shell", f"mkdir -p {base}", check=False)
            for f in (HERE / "replay_client.py", tmp / "cases.jsonl", tmp / "tok.json", tmp / "go.sh"):
                self.p.adb(s, "push", str(f), f"{base}/{f.name}", check=False)
            self.p.su(s, f"chmod 777 {base}; chmod 666 {base}/*", check=False)
            self.p.su(s, f"sh /data/geeg/tx.sh {base}/go.sh", check=False, timeout=timeout)
            out = self.p.su(s, f"cat {base}/out.jsonl 2>/dev/null", check=False)
            rows = [json.loads(l) for l in str(out).splitlines() if l.strip().startswith("{")]
            got = {r["id"] for r in rows}
            rows += [{"id": c["id"], "area": c.get("area"), "target": c.get("target", "laptop"), "answer": None,
                      "seconds": 0, "route": "none", "tool": None, "pass": False, "failed": [],
                      "needs_judge": False, "error": "unreachable"} for c in cases if c["id"] not in got]
            return rows
        finally:
            self.p.su(s, f"rm -rf {base}", check=False)
            for f in tmp.iterdir():
                f.unlink()
            tmp.rmdir()

    def install(self, ph: dict, apk: str, test_apk: str) -> bool:
        ok = True
        for a in (apk, test_apk):
            out = str(self.p.adb(ph["serial"], "install", "-r", "-t", a, check=False, timeout=300))
            ok = ok and "Success" in out
        return ok

    def sweep(self, ph: dict) -> None:
        """Before a run: uninstall test apps an earlier run may have left behind."""
        left = str(self.p.adb(ph["serial"], "shell", f"pm list packages {APP_PKG}", check=False))
        if APP_PKG in left:
            self.uninstall(ph)

    def uninstall(self, ph: dict) -> None:
        """Nothing of the farm stays on the phone: both packages, their data, the reverse port."""
        s = ph["serial"]
        for pkg in (TEST_PKG, APP_PKG):
            self.p.adb(s, "uninstall", pkg, check=False)
        self.p.su(s, f"rm -rf /sdcard/Android/data/{APP_PKG}", check=False)
        self.p.adb(s, "reverse", "--remove", f"tcp:{SANDBOX_PORT}", check=False)
        self.p.su(s, "logcat -c", check=False)  # the test app's log lines go too

    def wake(self, ph: dict) -> None:
        """Screen tests need an awake, unlocked screen (the workers have no lock code)."""
        self.p.adb(ph["serial"], "shell", "input keyevent KEYCODE_WAKEUP; wm dismiss-keyguard", check=False)

    def list_tests(self, ph: dict, timeout: float = 300) -> list[str]:
        return listed_tests(str(self.p.adb(ph["serial"], "shell", "am", "instrument", "-w", "-r", "-e", "log", "true",
                                           RUNNER, check=False, timeout=timeout)))

    def run_android(self, ph: dict, tests: list[str], token: str, timeout: float) -> str:
        s = ph["serial"]
        self.wake(ph)
        self.p.adb(s, "reverse", f"tcp:{SANDBOX_PORT}", f"tcp:{SANDBOX_PORT}", check=False)
        self.p.adb(s, "shell", f"rm -f {N30_RESULTS}", check=False)
        args = ["shell", "am", "instrument", "-w", "-r", "-e", "class", ",".join(tests)]
        if token:
            args += ["-e", "farmToken", token]
        out = str(self.p.adb(s, *args, RUNNER, check=False, timeout=timeout))
        # FarmReplayTest: one line per request case {"id","kind","pass","ms","got"}; kept only past the privacy gate
        got = str(self.p.adb(s, "shell", f"cat {N30_RESULTS} 2>/dev/null; rm -f {N30_RESULTS}", check=False))
        self.tripped = keep_results(ph["id"], [l for l in got.splitlines() if l.strip().startswith("{")])
        return out


def keep_results(phone: str, rows: list[str], out_dir: Path | None = None) -> list[str]:
    """Case results pulled from a phone; a row the privacy gate trips on is never written: its case id is
    returned (the run goes red), its text is not."""
    import privacy
    ok, tripped = [], []
    for r in rows:
        if privacy.screen(r):
            try:
                tripped.append(str(json.loads(r).get("id")))
            except ValueError:
                tripped.append("?")
        else:
            ok.append(r)
    if ok:
        d = (out_dir or REPLAY) / f"farm-{time.strftime('%Y%m%d')}"
        d.mkdir(parents=True, exist_ok=True)
        with open(d / f"{phone}.jsonl", "a", encoding="utf-8") as f:
            f.write("\n".join(ok) + "\n")
    return tripped


def run_python_on_laptop(tree: Path, files: list[str], timeout: float) -> str:
    """A rerun of python shards on the laptop, under heavy.lock (one heavy job at a time)."""
    from heavylock import heavy
    with heavy("test farm: laptop rerun"):
        p = subprocess.run([sys.executable, "sandbox.py", "tests", *files], cwd=tree / "laptop" / "swarm",
                           capture_output=True, text=True, timeout=timeout, creationflags=NO_WINDOW)
    return p.stdout


# ---------- the run ----------
class Refused(Exception):
    pass


def finished_names(out: str) -> set[str]:
    """Tests that reported an end status in `am instrument -r` output."""
    cur, done = {}, set()
    for line in out.splitlines():
        m = re.match(r"INSTRUMENTATION_STATUS: (class|test)=(.*)", line)
        if m:
            cur[m.group(1)] = m.group(2).strip()
            continue
        m = re.match(r"INSTRUMENTATION_STATUS_CODE: (-?\d+)", line)
        if m:
            if int(m.group(1)) != 1 and cur.get("test"):
                done.add(f"{cur.get('class', '')}#{cur['test']}")
            cur = {}
    return done


def started_names(out: str) -> list[str]:
    """Tests that reported a start (status 1) but no end: the one running when the process died."""
    cur, started = {}, []
    for line in out.splitlines():
        m = re.match(r"INSTRUMENTATION_STATUS: (class|test)=(.*)", line)
        if m:
            cur[m.group(1)] = m.group(2).strip()
            continue
        m = re.match(r"INSTRUMENTATION_STATUS_CODE: (-?\d+)", line)
        if m:
            if cur.get("test"):
                name = f"{cur.get('class', '')}#{cur['test']}"
                if int(m.group(1)) == 1:
                    started.append(name)
                elif name in started:
                    started.remove(name)
            cur = {}
    return started


PY_LIST = HERE / "farm_python.json"   # {"files": {"laptop/swarm/test_x.py": "<sha256>", ...}}: the only files sent


def python_list(tree: Path, path: Path = PY_LIST) -> list[str]:
    """The named, hash-pinned python files; Refused if the list is missing or a file differs from its pin."""
    if not path.exists():
        raise Refused("python shards need a named, hash-pinned file list (farm_python.json); none yet")
    pins = json.loads(path.read_text(encoding="utf-8")).get("files") or {}
    bad = [f for f, h in pins.items() if sha256(tree / f) != h]
    if bad:
        raise Refused("python files differ from their pins: " + ", ".join(bad[:5]))
    return sorted(pins)


def make_tarball(tree: Path, commit: str, run_id: str, files: list[str] | None = None) -> Path:
    tarball = Path(tempfile.gettempdir()) / f"farm-{run_id}.tar"
    paths = list(files) if files else ["laptop"]
    if (tree / ".git").exists():
        subprocess.run(["git", "-C", str(tree), "archive", "-o", str(tarball), commit, "--", *paths], check=False,
                       creationflags=NO_WINDOW)
    else:
        subprocess.run(["tar", "cf", str(tarball), "-C", str(tree), *paths], check=False, creationflags=NO_WINDOW)
    return tarball


def run(commit: str, tree: Path, phones_api, apk: str | None = None, test_apk: str | None = None,
        only: list[str] | None = None, shard_timeout: float = 900, laptop_rerun=run_python_on_laptop,
        python_files: list[str] | None = None, token: str = "", laptop_alone: float | None = None,
        farm: Path = FARM, pause: float = 10.0, python: bool = False, tar_maker=make_tarball,
        write: bool = True, feed=None, wait_busy: float = 0, apk_fast: str | None = None) -> dict:
    """One farm run. Python shards only with python=True (their tarball goes through the same content scan as
    the APKs). Whatever happens, the test apps are uninstalled, the phones released and a report written."""
    started = time.time()
    if feed is None:
        from feed import NoFeed
        feed = NoFeed()
    apkh = {"app": sha256(apk), "test": sha256(test_apk)}
    if apk_fast:
        apkh["app_fast"] = sha256(apk_fast)
    arm: dict[str, str] = {}
    stopped_by_cfg: set = set()
    allowed: list = []
    shards: list[Shard] = []
    adev, listed, tarball, left_out = [], None, None, []
    rep = None
    try:
        if apk and test_apk:  # nothing personal may reach a worker phone: refuse the whole run before any install
            bad = scan_apk(apk, allowed) + scan_apk(test_apk, allowed) + (scan_apk(apk_fast, allowed) if apk_fast else [])
            if bad:
                raise Refused(bad)
        run_id = f"{commit[:12]}-{int(started)}"
        phones = [p for p in phones_api.list() if (not only or p["id"] in only)]
        # every worker phone takes part (cfg 10:59Z): hold them all, let a running job finish (up to wait_busy s)
        hold([p["id"] for p in phones if p.get("serial") not in N30_SERIALS], farm)
        waited = 0
        while wait_busy and waited < wait_busy and any(p.get("busy") for p in phones):
            time.sleep(15)
            waited += 15
            phones = [p for p in phones_api.list() if (not only or p["id"] in only)]
        free = [p for p in phones if eligible(p) is None]
        left_out += [{"phone": p["id"], "why": eligible(p)} for p in phones
                     if eligible(p) not in (None, "live N30")]
        hold([p["id"] for p in free], farm)  # before any install: no job lands on a phone mid-install
        files = list(python_files or []) if python else []
        if files and free:
            tarball = tar_maker(tree, commit, run_id, files)
            bad = scan_apk(tarball, allowed)
            if bad:
                raise Refused(bad)
        if apk and test_apk:
            adev = [p for p in free if phones_api.sdk(p) >= MIN_SDK]
            for p in adev:  # leftovers of an earlier run go first
                if hasattr(phones_api, "sweep"):
                    phones_api.sweep(p)
            for p in list(adev):  # one phone at a time, with a pause: no burst of parallel installs on the hub
                arm[p["id"]] = "fast" if apk_fast and hasattr(phones_api, "fast") and phones_api.fast(p) else "plain"
                with LOCK.step(f"install {p['id']}"):
                    ok_ = phones_api.install(p, apk_fast if arm[p["id"]] == "fast" else apk, test_apk)
                if ok_ is False:
                    adev.remove(p)
                    left_out.append({"phone": p["id"], "why": "install failed"})
                    try:
                        phones_api.uninstall(p)
                    except Exception:  # noqa: BLE001
                        pass
                if pause:
                    time.sleep(pause)
            if not adev:
                raise RuntimeError("install failed on every phone")
            listed = list(phones_api.list_tests(adev[0])) if adev else []
            for i, part in enumerate(split(listed, len(adev), load_timings(farm / "timings.json"))):
                shards.append(Shard(i, "android", files=part, device=adev[i]["id"]))
        for j, fs in enumerate(split(files, len(free) or 1, load_timings(farm / "timings.json")) if files else []):
            shards.append(Shard(j, "python", files=fs, device=free[j]["id"] if j < len(free) else None))
        byid = {p["id"]: p for p in phones}

        def android(sh: Shard, ph: dict, tests: list[str]) -> None:
            feed.line(ph["id"], "start", of=len(tests), text=f"farm shard {sh.index}: {len(tests)} tests")
            import phonelog
            phonelog.event(ph["id"], "run_start", run=f"farm-{commit[:12]}", tests=len(tests))
            t0 = time.time()
            done_ev = threading.Event()

            def watch():  # cfg's stop from the device thread ends this shard's instrument run at once
                while not done_ev.wait(5):
                    if feed.ask(ph["id"]).get("stop"):
                        stopped_by_cfg.add(ph["id"])
                        if hasattr(phones_api, "stop_tests"):
                            phones_api.stop_tests(ph)
                        return
            threading.Thread(target=watch, daemon=True).start()
            try:
                out = phones_api.run_android(ph, tests, token, shard_timeout)
            finally:
                done_ev.set()
            if ph["id"] in stopped_by_cfg:
                sh.reason = "stopped by cfg"
                feed.line(ph["id"], "error", text="stopped by cfg")
            sh.arm = sh.arm or arm.get(ph["id"])
            if arm.get(ph["id"]) == "fast" and started_names(out) and hasattr(phones_api, "sigill") \
                    and phones_api.sigill(ph):   # the fast build died on this CPU: once more on the plain build
                arm[ph["id"]] = sh.arm = "plain"
                sh.fallback = "SIGILL on the fast build: reinstalled plain and reran"
                phonelog_event = __import__("phonelog").event
                phonelog_event(ph["id"], "crash", why="SIGILL (fast build)", run=f"farm-{commit[:12]}")
                with LOCK.step(f"reinstall {ph['id']} (plain)"):
                    phones_api.uninstall(ph)
                    phones_api.install(ph, apk, test_apk)
                out = phones_api.run_android(ph, tests, token, shard_timeout)
            fin_ = finished_names(out)
            bad = [x for x in parse_raw(out)[2]]
            feed.line(ph["id"], "log", text=f"{len(fin_)}/{len(tests)} finished, failed: {', '.join(bad) or 'none'}",
                      ms=int((time.time() - t0) * 1000))
            feed.done(ph["id"], n=len(fin_), of=len(tests), ok=not bad)
            secs = round(time.time() - t0, 1)
            for name in bad:
                i = out.find(name.split("#")[-1])
                phonelog.event(ph["id"], "failure", run=f"farm-{commit[:12]}", test=name,
                               stack="\n".join(out[i:].splitlines()[1:6]) if i >= 0 else None)
            for name in started_names(out):
                phonelog.event(ph["id"], "crash", run=f"farm-{commit[:12]}", test=name, why="process crashed")
            phonelog.event(ph["id"], "run_end", run=f"farm-{commit[:12]}", tests=len(tests), passed=len(fin_) - len(bad),
                           failed=len(bad), s=secs)
            sh.tripped += list(getattr(phones_api, "tripped", []) or [])
            _, n, failed, skipped = parse_raw(out)
            fin = finished_names(out)
            sh.crashed += [t for t in started_names(out) if t not in sh.crashed]
            sh.tests += n
            # a cut-off run (nothing finished, or no closing code) leaves its tests "not finished", not failed
            sh.failed += [x for x in failed if x not in ("no result", "instrumentation did not finish",
                                                         "instrumentation crashed")] if fin else []
            sh.skipped += skipped
            sh.done = sorted(set(sh.done) | fin)
            sh.not_finished = sorted(set(sh.files) - set(sh.done))
            if fin and "INSTRUMENTATION_CODE: -1" not in out and not sh.not_finished:  # all reported, never closed
                sh.failed.append("instrumentation did not finish")

        def do(sh: Shard):
            t0 = time.time()
            ph = byid.get(sh.device)
            try:
                if ph is None:
                    raise RuntimeError("no_device")
                if sh.kind == "android":
                    android(sh, ph, sh.files)
                else:
                    sh.green, sh.tests, sh.failed = parse_python(
                        phones_api.run_python(ph, tarball, sh.files, run_id, shard_timeout), sh.files)
                if time.time() - t0 > shard_timeout:
                    raise RuntimeError("timeout")
                if sh.kind == "python" and not sh.green and sh.failed and sh.failed[-1].startswith("not finished"):
                    why = phones_api.alive(ph)
                    if why:
                        raise RuntimeError(why)
            except (RuntimeError, subprocess.TimeoutExpired, OSError) as e:
                sh.reason = str(e) if str(e) in ("dropped", "hot", "low_battery", "timeout", "no_device") else \
                    "timeout" if isinstance(e, subprocess.TimeoutExpired) else "dropped"
                if sh.kind == "android":
                    sh.not_finished = sorted(set(sh.files) - set(sh.done))
            sh.seconds = time.time() - t0

        import waves
        gate = waves.default_gate()

        def do_w(s):
            with gate.slot(s.device or f"laptop-{s.index}") if s.kind == "android" else waves.NoGate().slot(""):
                do(s)
        threads = [threading.Thread(target=do_w, args=(s,), daemon=True) for s in shards]
        for t in threads:
            t.start()
        for t in threads:
            t.join((shard_timeout + 120) * waves.rounds(len(shards)))
        for sh in shards:
            t0 = time.time()
            if sh.kind == "python" and sh.reason is not None:  # dropped/hot/low/timeout: rerun on the laptop
                sh.rerun_on_laptop = True
                sh.green, sh.tests, sh.failed = parse_python(laptop_rerun(tree, sh.files, shard_timeout), sh.files)
            elif sh.kind == "android" and sh.not_finished and byid.get(sh.device):
                # a cut-off shard: only the tests that never finished, once: on the same phone if it answers,
                # else on a phone whose own shard finished green (an unplugged phone's tests move)
                ph = byid[sh.device]
                why = phones_api.alive(ph)
                if why:
                    sh.reason = sh.reason or why
                    ph = next((byid[x.device] for x in shards if x.kind == "android" and x is not sh
                               and x.done and not x.failed and not x.not_finished), None)
                    if ph is not None:
                        sh.first_device = sh.first_device or sh.device
                        sh.device = ph["id"]
                if ph is not None:
                    sh.rerun = list(sh.not_finished)
                    # the test that killed the process runs on its own, so a second crash cannot take its mates
                    alone = [t for t in sh.rerun if t in sh.crashed]
                    rest = [t for t in sh.rerun if t not in alone]
                    for part in ([alone] if alone else []) + ([rest] if rest else []):
                        android(sh, ph, part)
            sh.seconds += time.time() - t0
            if sh.kind == "android":
                sh.green = not sh.failed and not sh.not_finished and not sh.tripped and bool(sh.done)
        # a test that killed the process and then passed counts only if it also passes on a second phone
        second = {}
        for sh in shards:
            for t in sh.crashed:
                if t in sh.done and not any(t in x for x in sh.failed):
                    other = next((byid[x.device] for x in shards if x.kind == "android" and x.device != sh.device
                                  and x.green is not False and x.done and not x.failed), None)
                    if other is None:
                        second[t] = None
                        continue
                    out = phones_api.run_android(other, [t], token, shard_timeout)
                    second[t] = t in finished_names(out) and parse_raw(out)[0]
        rep = report(commit, shards, started, apkh, laptop_alone)
        rep["allowed_files"] = allowed
        rep["second_phone"] = second
        if listed is not None:  # every listed test accounted for exactly once: run or a known skip
            andr = [x for x in shards if x.kind == "android"]
            seen = [t for x in andr for t in x.files]
            run_n = sum(x.tests for x in andr)
            skipped = [t for x in andr for t in x.skipped]
            odd_skips = [t for t in skipped if not KNOWN_SKIP.search(t)]
            not_run = sorted(t for x in andr for t in x.not_finished)
            rep.update(listed=len(listed), run=run_n, skipped=len(skipped),
                       failed=sum(len(x.failed) for x in andr), unexpected_skips=odd_skips, not_run=not_run)
            if sorted(seen) != sorted(listed) or len(listed) - run_n - len(skipped) != 0 or run_n <= 0 \
                    or odd_skips or not_run:
                rep["green"] = False
        rep["crashed"] = sorted({t for x in shards for t in x.crashed})
        tripped = [i for s in shards for i in s.tripped]
        if tripped:  # a pulled result tripped the privacy gate: red, case ids only
            rep.update(green=False, privacy_tripped=tripped)
        save_timings({f: s.seconds / max(1, len(s.files)) for s in shards if s.green and s.files
                      for f in s.files}, farm / "timings.json")
        rep["left_out"] = left_out
    except Refused as e:
        rep = report(commit, [], started, apkh, laptop_alone)
        rep.update(green=False, refused=e.args[0], allowed_files=allowed)
    except Exception as e:  # noqa: BLE001  a crash in the runner is a red run, never a silent one
        rep = report(commit, shards, started, apkh, laptop_alone)
        rep.update(green=False, error=f"{type(e).__name__}: {str(e)[:200]}", allowed_files=allowed)
    finally:
        for p in adev:  # one at a time again; nothing of the farm stays on a phone
            try:
                with LOCK.step(f"uninstall {p['id']}"):
                    phones_api.uninstall(p)
            except Exception:  # noqa: BLE001
                pass
        hold([], farm)
        if tarball and Path(tarball).exists():
            Path(tarball).unlink()
    rep.setdefault("left_out", left_out)
    if write:
        finish(rep, farm)
    return rep


# ---------- replay (step 8b): phones as simulated N30 users ----------
SANDBOX_ROOT = Path(os.environ.get("GEEG_SANDBOX_ROOT", r"D:\Geeg\testfarm"))  # the laptop thread's sandbox (read only)


def sandbox_token() -> str:
    """The sandbox's made-up phone token (never printed or logged)."""
    try:
        return json.loads((SANDBOX_ROOT / "sandbox.json").read_text(encoding="utf-8"))["phone_token"]
    except (OSError, ValueError, KeyError):
        return ""

def load_cases(*dirs: Path) -> list[dict]:
    out = []
    for d in dirs:
        if d and Path(d).exists():
            for p in sorted(Path(d).glob("*.jsonl")):
                out += [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]
    return out


def replay(cases: list[dict], phones_api, run_id: str | None = None, only: list[str] | None = None,
           out_dir: Path = REPLAY, farm: Path = FARM, laptop_alone=None) -> dict:
    """Cases spread over the free phones by past time; each phone runs its share with replay_client.py (fixed checks
    on the phone), results in <out_dir>/<run>/<phone>.jsonl. Cases with no free phone run on the laptop."""
    import replay_client
    run_id = run_id or time.strftime("%Y%m%d-%H%M%S")
    t0 = time.time()
    free = [p for p in phones_api.list() if (not only or p["id"] in only) and eligible(p) is None]
    byid = {c["id"]: c for c in cases}
    shards = split(list(byid), len(free) or 1, load_timings(farm / "timings.json"))
    hold([p["id"] for p in free], farm)
    d = out_dir / run_id
    d.mkdir(parents=True, exist_ok=True)
    results: dict[str, list] = {}

    import waves
    gate = waves.default_gate()

    def do(ph, ids):
        with gate.slot(ph["id"]):  # in waves (waves.py)
            rows = phones_api.replay(ph, [byid[i] for i in ids], run_id)
        results[ph["id"] if ph else "laptop"] = rows

    try:
        threads = []
        for j, ids in enumerate(shards):
            ph = free[j] if j < len(free) else None
            if ph is None:
                results.setdefault("laptop", []).extend(
                    replay_client.run([byid[i] for i in ids], "http://127.0.0.1:8779", sandbox_token()))
                continue
            th = threading.Thread(target=do, args=(ph, ids), daemon=True)
            th.start()
            threads.append(th)
        for th in threads:
            th.join(1800 * waves.rounds(len(threads)))
    finally:
        hold([], farm)
    for who, rows in results.items():
        (d / f"{who}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    rows = [r for rs in results.values() for r in rs]
    save_timings({r["id"]: r["seconds"] for r in rows if r.get("error") is None}, farm / "timings.json")
    summary = {"run": run_id, "cases": len(cases), "passed": sum(1 for r in rows if r.get("pass")),
               "failed": [r["id"] for r in rows if r.get("pass") is False and r.get("error") is None],
               "hard": [r["id"] for r in rows if r.get("error") not in (None, "not_run")],
               "not_run": [r["id"] for r in rows if r.get("error") == "not_run"],
               "needs_judge": [r["id"] for r in rows if r.get("needs_judge")],
               "answered": sorted({r["id"] for r in rows if r.get("error") != "not_run"}),
               "missing": sorted(set(byid) - {r["id"] for r in rows if r.get("error") != "not_run"}),
               "seconds": round(time.time() - t0, 1), "laptop_alone_seconds": laptop_alone}
    summary["complete"] = not summary["missing"]
    (d / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    return summary


def with_regression(rep: dict, phones_api, cases_dir: Path | None = None) -> dict:
    """The laptop thread's regression cases ride along with a green run; any trouble makes the run red."""
    regression = load_cases(cases_dir or REGRESSION)
    if not (regression and rep.get("green")):
        return rep
    rs = replay(regression, phones_api, run_id=f"{rep['commit'][:12]}-regression")
    ids = {c["id"] for c in regression}
    rep["regression"] = {k: rs.get(k) for k in ("cases", "passed", "failed", "hard", "not_run", "missing")}
    rep["green"] = bool(rs.get("complete")) and not rs["failed"] and not rs["hard"] and set(rs.get("answered", [])) >= ids
    return rep


def main(argv: list[str]) -> int:
    if argv and argv[0] == "replay":
        import argparse
        a = argparse.ArgumentParser()
        a.add_argument("cmd")
        a.add_argument("cases", nargs="?", default=None)
        a.add_argument("--phones")
        a.add_argument("--laptop-alone", action="store_true")
        o = a.parse_args(argv)
        cases = load_cases(*(Path(x) for x in ([o.cases] if o.cases else [])), REGRESSION)
        alone = None
        if o.laptop_alone:  # the same cases one after another from the laptop, for the speed comparison
            import replay_client
            from heavylock import heavy
            with heavy("test farm: replay laptop-alone timing"):
                t0 = time.time()
                replay_client.run(cases, "http://127.0.0.1:8779", sandbox_token())
                alone = round(time.time() - t0, 1)
        print(json.dumps(replay(cases, Phones(), only=o.phones.split(",") if o.phones else None,
                                laptop_alone=alone)))
        return 0
    if argv and argv[0] == "scan":  # the privacy gate's APK scan on its own: py testfarm.py scan a.apk b.apk ...
        out = {str(p): {"sha256": sha256(p), "findings": scan_apk(p, [])} for p in argv[1:]}
        print(json.dumps(out, indent=1))
        return 0 if out and not any(v["findings"] for v in out.values()) else 1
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
    a.add_argument("--apk-fast", help="dotprod app build for phones whose CPU has asimddp")
    a.add_argument("--sha", help="expected SHA-256: app=..,test=..[,fast=..]; the run is refused on any mismatch")
    a.add_argument("--phones")
    a.add_argument("--all-phones", action="store_true", help="kept for old command lines; every run uses all 8")
    a.add_argument("--shard-timeout", type=float, default=900)
    a.add_argument("--laptop-alone", action="store_true")
    a.add_argument("--python", action="store_true", help="also python shards (off by default; scanned like the APKs)")
    a.add_argument("--no-python", action="store_true", help="the default now; kept for old scripts")
    a.add_argument("--token-file", help="sandbox.json holding the made-up phone_token (never printed)")
    o = a.parse_args(argv)
    tree = Path(o.tree)
    try:
        lst = python_list(tree) if o.python else []
    except Refused as e:
        print(json.dumps({"green": False, "refused": e.args[0]}))
        return 1
    if o.apk:
        want = dict(x.split("=", 1) for x in (o.sha or "").split(",") if "=" in x)
        got = {"app": o.apk, "test": o.test_apk, **({"fast": o.apk_fast} if o.apk_fast else {})}
        bad = [k for k, f in got.items() if not want.get(k) or (sha256(f) or "").lower() != want[k].lower()]
        if bad:
            print(json.dumps({"green": False, "refused": f"APK hash not given or not matching: {', '.join(bad)}"}))
            return 1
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
    if o.laptop_alone and lst:  # no python files: nothing to time
        t0 = time.time()
        run_python_on_laptop(tree, lst, 3600)
        alone = round(time.time() - t0, 1)
    import heavylock
    global LOCK  # heavy.lock only around installs and uninstalls; the phones' own test runs hold nothing (AGENTS.md 2)
    LOCK = heavylock.Brief(f"test farm run {o.commit[:12]}")
    lock = contextlib.nullcontext()
    lock.__enter__()
    rep = report(o.commit, [], time.time(), {}, alone)
    try:
        left = []
        if o.phones:
            only = o.phones.split(",")
        else:  # all 8 worker phones every time (cfg 10:59Z); --phones for an explicit narrower run
            only = None
        rep = run(o.commit, tree, Phones(), o.apk, o.test_apk, only,
                  o.shard_timeout, python_files=lst, token=token, laptop_alone=alone, python=o.python, write=False, wait_busy=300,
                  feed=__import__("feed").Feed("farm", o.commit[:12]), apk_fast=o.apk_fast)
        rep["left_out"] = (rep.get("left_out") or []) + [{"phone": k, "why": "no healthy phone of this kind"}
                                                         for k in left]
        rep = with_regression(rep, Phones())
    except Exception as e:  # noqa: BLE001  any error ends in a red report, never a green one
        rep.update(green=False, error=f"{type(e).__name__}: {str(e)[:200]}")
    finally:
        try:  # the 8-phone summary over this run (cfg 10:59Z)
            import phonelog
            rep["phones_summary"] = phonelog.summary_lines(phonelog.ALL, time.time() - rep.get("started", time.time())
                                                           + 60)
        except Exception:  # noqa: BLE001
            pass
        finish(rep)  # the only write: final, with install_ok
        if sandbox:
            sandbox.terminate()
        lock.__exit__(None, None, None)
    print(json.dumps({"green": rep["green"], "shards": len(rep["shards"]),
                      "seconds": round(rep["finished"] - rep["started"], 1), "laptop_alone_seconds": alone}))
    return 0 if rep["green"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
