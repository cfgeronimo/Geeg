"""Provision Geeg worker phones (roadmap phase 17). Standard library only.

  py provision.py map                 adb devices -> P1..P8 (writes workers.json beside this file)
  py provision.py inspect  P1|all     facts -> C:\\Geeg\\workers\\<ID>\\inspect.json
  py provision.py identity P1|all     permanent /data/geeg/worker.json on the phone (never rewritten)
  py provision.py backup   P1|all     boot partition image -> C:\\Geeg\\backups\\<ID>\\ (+ sha256)
  py provision.py push-bin P1|all     llama-server + llama-bench -> /data/geeg/bin (sha256 checked)
  py provision.py push-model P1 F     C:\\Models\\library\\F -> /data/geeg/models/F (sha256 checked)
  py provision.py usb      P1|all     serve on 0.0.0.0 too and link laptop port 1809N -> phone 8092 over USB
  py provision.py serve P1 F T M C [L] install worker/geeg-worker.sh as a Magisk service.d script with
                                      model F, T threads, taskset mask M ("-" for none), context C; start it (L: load mode, mmap or none; mlock is refused)

The OnePlus N30 (serial de55e241) is never touched: every command refuses it.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
from pathlib import Path

ADB = os.environ.get("GEEG_ADB", r"C:\Android\sdk\platform-tools\adb.exe")
HERE = Path(__file__).resolve().parent
WORKERS_FILE = HERE / "workers.json"
GEEG_ROOT = Path(os.environ.get("GEEG_ROOT", r"C:\Geeg"))
# no console window flashing on the desktop for each adb call (cfg, 2026-12-15)
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
FORBIDDEN = {"de55e241"}  # the OnePlus N30: Geeg's own phone, never a worker

# ID -> (model substring, RAM class in GB). Identical phones are ordered by serial.
PLAN = [
    ("P1", "A5010", 8), ("P2", "A5010", 6), ("P3", "A5010", 6), ("P4", "A5000", 6),
    ("P5", "moto g 5G - 2024", 4), ("P6", "moto g 5G - 2024", 4),
    ("P7", "Pixel 4", 6), ("P8", "Pixel 4a", 6),
]


# ---------- parsers (pure, unit tested) ----------

def parse_devices(text: str) -> list[str]:
    """Serials in state 'device' from `adb devices -l`."""
    out = []
    for line in text.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device":
            out.append(parts[0])
    return out


def parse_meminfo(text: str) -> dict:
    """{'MemTotal': kB, 'MemAvailable': kB, ...}"""
    out = {}
    for line in text.splitlines():
        m = re.match(r"(\w+):\s+(\d+)", line)
        if m:
            out[m.group(1)] = int(m.group(2))
    return out


def ram_class_gb(mem_total_kb: int) -> int:
    """Marketed RAM size from MemTotal (the kernel reserves some): 3.5 GB -> 4, 5.6 -> 6, 7.5 -> 8."""
    gb = mem_total_kb / 1024 / 1024
    for size in (2, 3, 4, 6, 8, 12, 16):
        if gb <= size:
            return size
    return round(gb)


def parse_df(text: str) -> dict:
    """Last data line of `df -k <path>` -> sizes in kB."""
    rows = [l.split() for l in text.strip().splitlines() if l.strip()]
    if len(rows) < 2:
        return {}
    p = rows[-1]
    if len(p) < 6:
        return {}
    return {"filesystem": p[0], "size_kb": int(p[1]), "used_kb": int(p[2]),
            "avail_kb": int(p[3]), "mount": p[5]}


def parse_battery(text: str) -> dict:
    out = {}
    for line in text.splitlines():
        m = re.match(r"\s*(level|temperature|status|health|AC powered|USB powered|voltage):\s*(\S+)", line)
        if m:
            k, v = m.group(1).replace(" ", "_").lower(), m.group(2)
            out[k] = v == "true" if v in ("true", "false") else int(v) if v.lstrip("-").isdigit() else v
    if "temperature" in out:
        out["temperature_c"] = out["temperature"] / 10
    return out


def parse_thermal(text: str) -> dict:
    """Lines 'type=millidegrees' -> {type: celsius}. Unreadable zones are skipped."""
    out = {}
    for line in text.splitlines():
        if "=" not in line:
            continue
        name, _, val = line.strip().partition("=")
        try:
            v = int(val)
        except ValueError:
            continue
        # millidegrees on most kernels; SD835 tsens zones report decidegrees (687 = 68.7 C)
        c = v / 1000 if abs(v) >= 1000 else v / 10 if abs(v) >= 200 else float(v)
        if name and -40 < c < 150:
            out[name] = round(c, 1)
    return out


def parse_wifi_ip(text: str) -> str | None:
    m = re.search(r"inet (\d+\.\d+\.\d+\.\d+)/", text)
    return m.group(1) if m else None


def parse_cpu_freqs(text: str) -> dict:
    """Lines 'cpuN=maxkHz' -> {N: kHz}."""
    out = {}
    for line in text.splitlines():
        m = re.match(r"cpu(\d+)=(\d+)", line.strip())
        if m:
            out[int(m.group(1))] = int(m.group(2))
    return out


def fast_cores(freqs: dict) -> list[int]:
    """Cores above the slowest (little) cluster: prime + big cores. One cluster -> all cores."""
    if not freqs:
        return []
    low = min(freqs.values())
    big = sorted(c for c, f in freqs.items() if f > low)  # everything above the little cluster
    return big or sorted(freqs)


def assign_ids(devices: list[dict]) -> dict:
    """devices: [{'serial','model','mem_kb'}] -> {ID: device}. Raises if a plan slot has no phone."""
    used, out = set(), {}
    for wid, model, ram in PLAN:
        cands = sorted((d for d in devices if d["serial"] not in used and d["serial"] not in FORBIDDEN
                        and model_matches(d["model"], model) and ram_class_gb(d["mem_kb"]) == ram),
                       key=lambda d: d["serial"])
        if not cands:
            raise LookupError(f"no phone for {wid} ({model}, {ram} GB)")
        out[wid] = cands[0]
        used.add(cands[0]["serial"])
    return out


def model_matches(model: str, want: str) -> bool:
    if want == "Pixel 4":
        return model.strip() == "Pixel 4"
    return want in model


# ---------- adb ----------

def adb(serial: str, *args: str, check: bool = True, binary: bool = False, timeout: int = 300):
    if serial in FORBIDDEN:
        raise PermissionError("refusing to touch the N30")
    r = subprocess.run([ADB, "-s", serial, *args], capture_output=True, timeout=timeout, creationflags=NO_WINDOW)
    if check and r.returncode != 0:
        raise RuntimeError(f"adb {' '.join(args)} on {serial}: {r.stderr.decode(errors='replace').strip()}")
    return r.stdout if binary else r.stdout.decode(errors="replace").replace("\r\n", "\n")


def sh(serial: str, cmd: str, **kw) -> str:
    return adb(serial, "shell", cmd, **kw)


def su(serial: str, cmd: str, **kw) -> str:
    return adb(serial, "shell", "su", "-c", f"'{cmd}'", **kw) if "'" not in cmd else \
        adb(serial, "shell", f"su -c \"{cmd}\"", **kw)


def load_workers() -> dict:
    return json.loads(WORKERS_FILE.read_text())["workers"]


def targets(arg: str) -> list[tuple[str, dict]]:
    w = load_workers()
    if arg == "all":
        return list(w.items())
    return [(i, w[i]) for i in arg.split(",")]


# ---------- commands ----------

def cmd_map() -> dict:
    txt = subprocess.run([ADB, "devices", "-l"], capture_output=True, text=True, creationflags=NO_WINDOW).stdout
    devs = []
    for s in parse_devices(txt):
        if s in FORBIDDEN:
            continue
        model = sh(s, "getprop ro.product.model").strip()
        mem = parse_meminfo(sh(s, "cat /proc/meminfo"))["MemTotal"]
        devs.append({"serial": s, "model": model, "mem_kb": mem})
    ids = assign_ids(devs)
    data = {"note": "Permanent worker IDs. Identical phones are ordered by serial. Never reassign.",
            "workers": {k: {"serial": v["serial"], "model": v["model"], "ram_gb": ram_class_gb(v["mem_kb"])}
                        for k, v in ids.items()}}
    if WORKERS_FILE.exists():
        old = json.loads(WORKERS_FILE.read_text())["workers"]
        for k, v in old.items():
            if data["workers"].get(k, {}).get("serial") != v["serial"]:
                raise RuntimeError(f"{k} would move from {v['serial']}; refusing to rewrite workers.json")
    WORKERS_FILE.write_text(json.dumps(data, indent=2) + "\n")
    return data


PROPS = ["ro.product.manufacturer", "ro.product.model", "ro.build.version.release", "ro.build.version.sdk",
         "ro.product.cpu.abi", "ro.board.platform", "ro.soc.model", "ro.hardware", "ro.build.fingerprint",
         "ro.boot.slot_suffix"]


def cmd_inspect(wid: str, w: dict) -> dict:
    s = w["serial"]
    props = dict(zip(PROPS, sh(s, "; ".join(f"getprop {p}" for p in PROPS)).split("\n")))
    rid = su(s, "id", check=False).strip()
    info = {
        "id": wid, "serial": s, "inspected": _dt.datetime.now().isoformat(timespec="seconds"),
        "props": props,
        "mem": parse_meminfo(sh(s, "cat /proc/meminfo")),
        "data_df": parse_df(sh(s, "df -k /data")),
        "root": {"su_id": rid, "ok": rid.startswith("uid=0("),
                 "magisk": su(s, "magisk -v; magisk -V", check=False).split()},
        "battery": parse_battery(sh(s, "dumpsys battery")),
        "thermal_c": parse_thermal(su(s, "for z in /sys/class/thermal/thermal_zone*; do "
                                         "echo $(cat $z/type 2>/dev/null)=$(cat $z/temp 2>/dev/null); done", check=False)),
        "wifi_ip": parse_wifi_ip(sh(s, "ip -4 addr show wlan0", check=False)),
    }
    freqs = parse_cpu_freqs(sh(s, "for c in /sys/devices/system/cpu/cpu[0-9]*; do "
                                  "echo \"${c##*/}=$(cat $c/cpufreq/cpuinfo_max_freq 2>/dev/null)\"; done"))
    info["cpu_max_khz"] = freqs
    info["fast_cores"] = fast_cores(freqs)
    d = GEEG_ROOT / "workers" / wid
    d.mkdir(parents=True, exist_ok=True)
    (d / "inspect.json").write_text(json.dumps(info, indent=2) + "\n")
    return info


def cmd_identity(wid: str, w: dict) -> dict:
    """Write /data/geeg/worker.json once. If it exists it is read back, never replaced."""
    s = w["serial"]
    local = GEEG_ROOT / "workers" / wid / "worker.json"
    existing = su(s, "cat /data/geeg/worker.json 2>/dev/null", check=False).strip()
    if existing.startswith("{"):
        ident = json.loads(existing)
        if ident.get("serial") != s or ident.get("id") != wid:
            raise RuntimeError(f"{wid}: phone already holds identity {ident.get('id')}/{ident.get('serial')}")
    else:
        ident = {"id": wid, "serial": s, "token": secrets.token_urlsafe(32),
                 "created": _dt.datetime.now().isoformat(timespec="seconds")}
        tmp = HERE / f".worker-{wid}.json"
        tmp.write_text(json.dumps(ident))
        try:
            adb(s, "push", str(tmp), "/data/local/tmp/geeg-worker.json")
        finally:
            tmp.unlink()
        su(s, "mkdir -p /data/geeg/bin /data/geeg/models && chmod 700 /data/geeg && "
              "cp /data/local/tmp/geeg-worker.json /data/geeg/worker.json && chmod 600 /data/geeg/worker.json && "
              "rm /data/local/tmp/geeg-worker.json")
    local.parent.mkdir(parents=True, exist_ok=True)
    local.write_text(json.dumps(ident, indent=2) + "\n")
    return {"id": wid, "serial": s, "token_saved": str(local)}


def boot_partition(s: str, slot: str) -> str:
    for base in ("/dev/block/by-name", "/dev/block/bootdevice/by-name"):
        p = f"{base}/boot{slot}"
        if su(s, f"ls {p} 2>/dev/null", check=False).strip() == p:
            return p
    raise FileNotFoundError(f"{s}: no boot{slot} partition found")


def cmd_backup(wid: str, w: dict) -> dict:
    s = w["serial"]
    slot = sh(s, "getprop ro.boot.slot_suffix").strip()
    fp = sh(s, "getprop ro.build.fingerprint").strip()
    d = GEEG_ROOT / "backups" / wid
    meta_path = d / f"boot{slot or ''}.json"
    if meta_path.exists() and json.loads(meta_path.read_text()).get("fingerprint") == fp:
        return {"id": wid, "skipped": "backup for this build already exists", "path": str(meta_path)}
    part = boot_partition(s, slot)
    name = f"boot{slot}.img"
    tmp = f"/data/local/tmp/geeg-{name}"
    su(s, f"dd if={part} of={tmp} bs=4194304 && chmod 644 {tmp}", timeout=600)
    try:
        phone_sha = sh(s, f"sha256sum {tmp}").split()[0]
        d.mkdir(parents=True, exist_ok=True)
        img = d / name
        adb(s, "pull", tmp, str(img), timeout=600)
    finally:
        su(s, f"rm -f {tmp}", check=False)
    local_sha = hashlib.sha256(img.read_bytes()).hexdigest()
    if local_sha != phone_sha:
        raise RuntimeError(f"{wid}: sha256 mismatch {local_sha} != {phone_sha}")
    meta = {"id": wid, "serial": s, "slot": slot or "(none: A-only device)", "partition": part,
            "fingerprint": fp, "file": name, "size": img.stat().st_size, "sha256": local_sha,
            "taken": _dt.datetime.now().isoformat(timespec="seconds")}
    meta_path.write_text(json.dumps(meta, indent=2) + "\n")
    return meta


MODELS_DIR = Path(os.environ.get("GEEG_MODELS", r"C:\Models\library"))


def cpu_build(w: dict) -> str:
    """SD835 OnePlus 5/5T have no dotprod (Cortex-A73 based); the newer phones do."""
    return "armv8a" if "A50" in w["model"] else "dotprod"


def local_sha256(path: Path) -> str:
    cache_file = GEEG_ROOT / "sha256-cache.json"
    cache = json.loads(cache_file.read_text()) if cache_file.exists() else {}
    key = f"{path}|{path.stat().st_size}|{int(path.stat().st_mtime)}"
    if key not in cache:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        cache[key] = h.hexdigest()
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(json.dumps(cache, indent=1))
    return cache[key]


def push_root_file(s: str, src: Path, dest: str, mode: str = "600") -> str:
    """Push src to a root-only path, verify sha256 on the phone. Skips if already identical."""
    want = local_sha256(src)
    have = su(s, f"sha256sum {dest} 2>/dev/null", check=False).split()
    if have and have[0] == want:
        return "already there"
    tmp = f"/data/local/tmp/geeg-{src.name}"
    adb(s, "push", str(src), tmp, timeout=1800)
    su(s, f"mkdir -p {dest.rsplit('/', 1)[0]} && mv {tmp} {dest} && chmod {mode} {dest}")
    got = su(s, f"sha256sum {dest}").split()[0]
    if got != want:
        su(s, f"rm -f {dest}", check=False)
        raise RuntimeError(f"sha256 mismatch for {dest}: {got} != {want}")
    return "pushed, sha256 ok"


def cmd_push_bin(wid: str, w: dict) -> dict:
    b = cpu_build(w)
    out = {}
    for t in ("llama-server", "llama-bench"):
        out[t] = push_root_file(w["serial"], HERE / "bin" / f"{t}-{b}", f"/data/geeg/bin/{t}", "700")
    return {"id": wid, "build": b, **out}


def cmd_push_model(wid: str, w: dict, name: str) -> dict:
    return {"id": wid, "model": name,
            "result": push_root_file(w["serial"], MODELS_DIR / name, f"/data/geeg/models/{name}", "600")}


def cmd_serve(wid: str, w: dict, model: str, threads: str, mask: str, ctx: str, load: str = "") -> dict:
    """Install the boot service with these settings and start it now (no reboot needed)."""
    s = w["serial"]
    if not re.fullmatch(r"[\w.\-]+\.gguf", model) or not threads.isdigit() or not ctx.isdigit() \
            or not re.fullmatch(r"[0-9a-f]*", mask) or load not in ("", "mmap", "none"):
        raise ValueError("bad serve settings")
    conf = f'MODEL="{model}"\nTHREADS={threads}\nCPUMASK="{mask}"\nCTX={ctx}\nLOADMODE="{load}"\n'
    old = GEEG_ROOT / "workers" / wid / "serve.json"
    usb = json.loads(old.read_text()).get("usb_port") if old.exists() else None
    if usb:  # keep the USB link set up by `usb`
        conf += "HOST=0.0.0.0\n"
    tmp = HERE / f".worker-{wid}.conf"
    tmp.write_text(conf, newline="\n")
    try:
        adb(s, "push", str(tmp), "/data/local/tmp/geeg-serve.conf")
    finally:
        tmp.unlink()
    adb(s, "push", str(HERE / "worker" / "geeg-worker.sh"), "/data/local/tmp/geeg-worker.sh")
    su(s, "mv /data/local/tmp/geeg-serve.conf /data/geeg/serve.conf && chmod 600 /data/geeg/serve.conf && chown 0:0 /data/geeg/serve.conf && "
          "mkdir -p /data/adb/service.d && mv /data/local/tmp/geeg-worker.sh /data/adb/service.d/geeg-worker.sh && "
          "chmod 755 /data/adb/service.d/geeg-worker.sh && chown 0:0 /data/adb/service.d/geeg-worker.sh")
    # restart: stop any old loop and server, then start the script detached from this adb session
    # (two calls: a pkill pattern would match its own command line if the start were in it too)
    su(s, "pkill -f [g]eeg-worker.sh; pkill -f [/]data/geeg/bin/llama-server; sleep 1", check=False)
    su(s, "setsid sh /data/adb/service.d/geeg-worker.sh </dev/null >/dev/null 2>&1", check=False, timeout=60)
    info = {"model": model, "threads": int(threads), "cpumask": mask, "ctx": int(ctx), "load_mode": load or "auto", "port": 8092}
    if usb:
        info.update({"host": "0.0.0.0", "usb_port": usb})
    (GEEG_ROOT / "workers" / wid / "serve.json").write_text(json.dumps(info, indent=2) + "\n")
    return {"id": wid, **info}


def usb_port(wid: str) -> int:
    return 18090 + int(wid[1:])


def cmd_usb(wid: str, w: dict) -> dict:
    """Bind llama-server to 0.0.0.0 (HOST in serve.conf) and add the adb forward. Undo: remove the
    HOST line from /data/geeg/serve.conf and restart the worker; `adb -s <serial> forward --remove-all`."""
    s = w["serial"]
    adb(s, "push", str(HERE / "worker" / "geeg-worker.sh"), "/data/local/tmp/geeg-worker.sh")
    su(s, "mv /data/local/tmp/geeg-worker.sh /data/adb/service.d/geeg-worker.sh && "
          "chmod 755 /data/adb/service.d/geeg-worker.sh && chown 0:0 /data/adb/service.d/geeg-worker.sh && "
          "sed -i -e /^HOST=/d -e 's/^LOADMODE=.*mlock.*/LOADMODE=\"mmap\"/' /data/geeg/serve.conf && "
          "echo HOST=0.0.0.0 >> /data/geeg/serve.conf")
    su(s, "pkill -f [g]eeg-worker.sh; pkill -f [/]data/geeg/bin/llama-server; sleep 1", check=False)
    su(s, "setsid sh /data/adb/service.d/geeg-worker.sh </dev/null >/dev/null 2>&1", check=False, timeout=60)
    port = usb_port(wid)
    adb(s, "forward", f"tcp:{port}", "tcp:8092")
    f = GEEG_ROOT / "workers" / wid / "serve.json"
    info = json.loads(f.read_text()) if f.exists() else {}
    info.update({"host": "0.0.0.0", "usb_port": port})
    f.write_text(json.dumps(info, indent=2) + "\n")
    return {"id": wid, "usb": f"http://127.0.0.1:{port}"}


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    cmd = argv[0]
    if cmd == "map":
        print(json.dumps(cmd_map(), indent=2))
        return 0
    if cmd == "serve":  # serve P2 model.gguf THREADS MASK|- CTX
        wid = argv[1]
        mask = "" if argv[4] == "-" else argv[4]
        print(json.dumps(cmd_serve(wid, load_workers()[wid], argv[2], argv[3], mask, argv[5], argv[6] if len(argv) > 6 else "")))
        return 0
    if cmd == "push-model":  # push-model P2 file.gguf
        wid = argv[1]
        import privacy
        if not privacy.model_ok(argv[2]):  # H13: a model tuned on cfg's chats never goes to a worker
            print(json.dumps({"id": wid, "error": "refused: personal model"}))
            return 1
        print(json.dumps(cmd_push_model(wid, load_workers()[wid], argv[2])))
        return 0
    if cmd in ("push-bin", "usb"):  # 7.10: swarm code goes to phones only when the privacy gate passes
        import privacy
        ok, out = privacy.gate_passes()
        if not ok:
            print(json.dumps({"error": "privacy gate failed (py -m unittest test_privacy_gate): not pushing",
                              "detail": out[-600:]}))
            return 1
    fn = {"inspect": cmd_inspect, "identity": cmd_identity, "backup": cmd_backup,
          "push-bin": cmd_push_bin, "usb": cmd_usb}[cmd]
    rc = 0
    for wid, w in targets(argv[1] if len(argv) > 1 else "all"):
        try:
            r = fn(wid, w)
            if cmd == "inspect":
                r = {"id": wid, "root": r["root"]["ok"], "android": r["props"]["ro.build.version.release"],
                     "ip": r["wifi_ip"], "fast_cores": r["fast_cores"],
                     "avail_mb": r["mem"].get("MemAvailable", 0) // 1024,
                     "data_free_gb": round(r["data_df"].get("avail_kb", 0) / 1048576, 1)}
            print(json.dumps(r))
        except Exception as e:  # report and carry on with the next phone
            rc = 1
            print(json.dumps({"id": wid, "error": str(e)}))
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
