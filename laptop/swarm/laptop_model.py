"""The laptop's own model (worker L1): pick a GGUF, start or stop llama-server on 127.0.0.1:8091.
Standard library only. Nothing starts on its own: only when cfg presses Start in Geeg Desktop.

Laptop (measured 2026-12-15): GTX 1660 Ti 6 GB, 16 GB RAM, i7-9750H, llama.cpp CUDA build 13304.
llama-server's `--fit on` places as many layers (and, for MoE models, experts) on the GPU as fit
and keeps the rest in RAM, so one setting works for 4B, 9B and 27B files alike. Thinking is
separated by `--reasoning-format deepseek` (message.reasoning_content), which the chat shows as
Geeg's "Thinking" block; each request can switch thinking on or off.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
import urllib.request
from pathlib import Path

ROOT = Path(os.environ.get("GEEG_ROOT", r"C:\Geeg"))
CONF = ROOT / "laptop-model.json"
LOG = ROOT / "logs" / "llama-server.log"
SERVER = Path(os.environ.get("GEEG_LLAMA_SERVER", r"C:\Tools\llama.cpp\llama-server.exe"))
MODEL_DIRS = [Path(p) for p in os.environ.get("GEEG_MODEL_DIRS", r"C:\Models").split(";") if p]
PORT = 8091
VRAM_GB = 6.0
RAM_GB = 16.0
DEFAULTS = {"model": "", "ctx": 16384, "fit": True, "ngl": None, "n_cpu_moe": None, "threads": None,
            "kv_q8": True, "thinking_default": True}

_proc: subprocess.Popen | None = None


def gguf_files(dirs=None) -> list[dict]:
    out, seen = [], set()
    for d in dirs or MODEL_DIRS:
        if not d.exists():
            continue
        for f in sorted(d.rglob("*.gguf")):
            if f.name in seen or "mmproj" in f.name.lower():
                continue
            seen.add(f.name)
            gb = f.stat().st_size / 1e9
            out.append({"name": f.name, "path": str(f), "gb": round(gb, 1), "fit": fit_note(f.name, gb)})
    return sorted(out, key=lambda m: -m["gb"])


def is_moe(name: str) -> bool:
    return bool(re.search(r"\bA\d+(\.\d+)?B\b|moe|mixtral", name.replace("-", " ").replace("_", " "), re.I))


def fit_note(name: str, gb: float) -> str:
    if gb <= VRAM_GB - 1.0:
        return "fits on the GPU: fast"
    if is_moe(name) and gb <= RAM_GB - 3.0:
        return "MoE: experts in RAM, rest on GPU: good"
    if gb <= RAM_GB - 3.0:
        return "split GPU + RAM: slower, smarter"
    return "too big for 16 GB RAM"


def config() -> dict:
    try:
        return {**DEFAULTS, **json.loads(CONF.read_text())}
    except (OSError, ValueError):
        return dict(DEFAULTS)


def save_config(upd: dict) -> dict:
    cur = config()
    for k in DEFAULTS:
        if k in upd:
            cur[k] = upd[k]
    CONF.parent.mkdir(parents=True, exist_ok=True)
    CONF.write_text(json.dumps(cur, indent=2))
    return cur


def command(conf: dict, path: str) -> list[str]:
    cmd = [str(SERVER), "-m", path, "--host", "127.0.0.1", "--port", str(PORT), "--jinja",
           "--reasoning-format", "deepseek", "-fa", "auto", "--metrics"]
    if conf.get("ctx"):
        cmd += ["-c", str(int(conf["ctx"]))]
    if conf.get("ngl") is not None:
        cmd += ["-ngl", str(int(conf["ngl"]))]
    if conf.get("n_cpu_moe") is not None:
        cmd += ["--n-cpu-moe", str(int(conf["n_cpu_moe"]))]
    if conf.get("fit", True) and conf.get("ngl") is None:
        cmd += ["--fit", "on", "--fit-ctx", str(min(int(conf.get("ctx") or 8192), 8192))]
    if conf.get("kv_q8"):
        cmd += ["-ctk", "q8_0", "-ctv", "q8_0"]
    if conf.get("threads"):
        cmd += ["-t", str(int(conf["threads"]))]
    return cmd


def health(url: str = f"http://127.0.0.1:{PORT}") -> dict:
    try:
        with urllib.request.urlopen(url + "/v1/models", timeout=2) as r:
            data = json.loads(r.read())
        return {"up": True, "model": (data.get("data") or [{}])[0].get("id")}
    except (OSError, ValueError):
        return {"up": False, "model": None}


def status() -> dict:
    h = health()
    running = _proc is not None and _proc.poll() is None
    st = {"up": h["up"], "model": h["model"], "starting": running and not h["up"], "managed": running,
          "pid": _proc.pid if running else None, "config": config(), "server": str(SERVER),
          "server_found": SERVER.exists()}
    if not h["up"] and _proc is not None and _proc.poll() is not None:
        st["exit_code"] = _proc.returncode
        st["log_tail"] = log_tail(8)
    return st


def log_tail(n: int = 20) -> list[str]:
    try:
        return LOG.read_text(encoding="utf-8", errors="replace").splitlines()[-n:]
    except OSError:
        return []


def start(model: str | None = None, popen=subprocess.Popen) -> dict:
    """Starts llama-server with cfg's chosen model. Refuses if something already answers on 8091."""
    global _proc
    conf = config()
    if model:
        conf = save_config({"model": model})
    if health()["up"]:
        raise RuntimeError("a model server already answers on port 8091; stop it first")
    files = {m["name"]: m["path"] for m in gguf_files()}
    path = files.get(conf["model"]) or (conf["model"] if Path(conf["model"]).exists() else None)
    if not path:
        raise RuntimeError(f"model file {conf['model']!r} is not in {', '.join(map(str, MODEL_DIRS))}")
    if not SERVER.exists():
        raise RuntimeError(f"llama-server not found at {SERVER}")
    LOG.parent.mkdir(parents=True, exist_ok=True)
    log = open(LOG, "ab")
    log.write(f"\n==== {time.strftime('%Y-%m-%d %H:%M:%S')} start {Path(path).name}\n".encode())
    flags = 0x08000000 if os.name == "nt" else 0       # CREATE_NO_WINDOW: no console pops up
    _proc = popen(command(conf, path), stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                  creationflags=flags)
    return {"started": True, "model": Path(path).name, "pid": _proc.pid}


def stop() -> dict:
    """Stops only the llama-server this app started."""
    global _proc
    if _proc is None or _proc.poll() is not None:
        return {"stopped": False, "reason": "this app did not start the running model server"}
    _proc.terminate()
    try:
        _proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        _proc.kill()
    _proc = None
    return {"stopped": True}
