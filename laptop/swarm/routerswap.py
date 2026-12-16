"""Fast model switching on a worker phone (llama-server router mode, b13304 / 2dbf557).

    py routerswap.py P7 Qwen2.5-Coder-1.5B-Instruct-abliterated.Q8_0   switch by API (router mode), no restart
    py routerswap.py P7 --router on [--max 1] | --router off              turn router mode on or off (undoable)
    py routerswap.py P7 --measure A B                                     restart switch vs router switch, A<->B

Router mode (serve.conf ROUTER=1, see worker/geeg-worker.sh) keeps one llama-server router up; every GGUF in
/data/geeg/models can be loaded by name, at most MODELS_MAX at a time (1 by default: the old model is unloaded
first, so RAM never holds two). A switch is POST /models/load and a wait for "loaded"; serve.conf MODEL follows,
so a reboot comes back on the same model. Every serve.conf change goes into /data/geeg/tune/undo.sh with its undo
line (copied to C:\\Geeg\\workers\\<ID>\\undo.sh). The one-model mode stays the default.
The memory and heat guards are untouched; they act on every llama-server process.
"""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))


def stem(model: str) -> str:
    return model.removesuffix(".gguf")


class Router:
    def __init__(self, wk):
        self.wk = wk

    def _req(self, path: str, body: dict | None = None, timeout: float = 30):
        req = urllib.request.Request(self.wk.url + path, json.dumps(body).encode() if body is not None else None,
                                     {"Content-Type": "application/json",
                                      "Authorization": f"Bearer {self.wk.token}"},
                                     method="POST" if body is not None else "GET")
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")

    def models(self) -> dict[str, str]:
        """name -> status (loaded, loading, unloaded, ...); {} when the server is not a router."""
        try:
            data = self._req("/models").get("data") or []
        except (urllib.error.URLError, OSError, ValueError):
            return {}
        return {m["id"]: (m.get("status") or {}).get("value", "") for m in data if isinstance(m.get("status"), dict)}

    def is_router(self) -> bool:
        return bool(self.models())

    def load(self, model: str, wait_s: float = 300) -> float:
        """Switch to `model`; returns seconds until it is loaded. Others are unloaded first (MODELS_MAX 1)."""
        name = stem(model)
        t = time.time()
        now = self.models()
        if name not in now:
            raise LookupError(f"{name} is not in /data/geeg/models on {self.wk.id}")
        if now[name] != "loaded":
            for other, st in now.items():
                if other != name and st in ("loaded", "loading"):
                    self._req("/models/unload", {"model": other})
            try:
                self._req("/models/load", {"model": name})
            except urllib.error.HTTPError as e:
                if e.code != 400:  # 400: already loading
                    raise
            while time.time() - t < wait_s:
                st = self.models().get(name)
                if st == "loaded":
                    break
                if st in ("failed", "error"):
                    raise RuntimeError(f"{name} failed to load on {self.wk.id}")
                time.sleep(0.5)
            else:
                raise TimeoutError(f"{name} not loaded on {self.wk.id} after {wait_s:.0f} s")
        secs = time.time() - t
        old = self.wk.serving()
        if old != (model if model.endswith(".gguf") else model + ".gguf"):
            full = model if model.endswith(".gguf") else model + ".gguf"
            self.wk.p.su(self.wk.s, f"sed -i 's/^MODEL=.*/MODEL=\"{full}\"/' /data/geeg/serve.conf", check=False)
            self.wk.undo(f"swap.py MODEL {full}", f"sed -i 's/^MODEL=.*/MODEL=\"{old}\"/' /data/geeg/serve.conf")
        self.wk.cur = model if model.endswith(".gguf") else model + ".gguf"
        return secs


def set_router(wk, on: bool, models_max: int = 1) -> None:
    """serve.conf ROUTER/MODELS_MAX on or off, then a server restart through the worker loop (undoable)."""
    if on:
        wk.p.su(wk.s, "sed -i '/^ROUTER=/d;/^MODELS_MAX=/d' /data/geeg/serve.conf; "
                      f"echo ROUTER=1 >> /data/geeg/serve.conf; echo MODELS_MAX={int(models_max)} >> /data/geeg/serve.conf; "
                      "pkill -f [/]data/geeg/bin/llama-server", check=False)
        wk.undo("swap.py router mode on", "sed -i '/^ROUTER=/d;/^MODELS_MAX=/d' /data/geeg/serve.conf; "
                                          "pkill -f /data/geeg/bin/llama-server")
    else:
        wk.p.su(wk.s, "sed -i '/^ROUTER=/d;/^MODELS_MAX=/d' /data/geeg/serve.conf; "
                      "pkill -f [/]data/geeg/bin/llama-server", check=False)
        wk.undo("swap.py router mode off", "true")


def restart_switch(wk, model: str) -> float:
    """The current way: serve.conf MODEL, restart, wait for /health."""
    t = time.time()
    wk.switch(model)
    if not wk.ready(300):
        raise TimeoutError(f"{wk.id} did not come up on {model}")
    return time.time() - t


def first_answer(wk) -> float:
    t = time.time()
    wk.chat("Say OK.")
    return time.time() - t


def measure(wk, a: str, b: str, rounds: int = 2) -> dict:
    """Switch times A->B->A..., old restart way vs router way; each includes the first short answer."""
    out = {"phone": wk.id, "a": a, "b": b, "restart": [], "router": []}
    start = wk.serving()
    try:
        for m in [b, a] * rounds:
            s = restart_switch(wk, m)
            out["restart"].append(round(s + first_answer(wk), 1))
        set_router(wk, True)
        r = Router(wk)
        end = time.time() + 300
        while not r.is_router() and time.time() < end:
            time.sleep(2)
        if not r.is_router():
            raise RuntimeError(f"{wk.id}: router mode did not come up")
        while r.models().get(stem(a)) != "loaded" and time.time() < end:
            time.sleep(1)
        for m in [b, a] * rounds:
            s = r.load(m)
            out["router"].append(round(s + first_answer(wk), 1))
    finally:
        set_router(wk, False)
        wk.switch(start)
        out["back_on"] = start if wk.ready(300) else None
    for k in ("restart", "router"):
        v = sorted(out[k])
        out[k + "_median_s"] = v[len(v) // 2] if v else None
    return out


def main(argv: list[str]) -> int:
    import argparse
    import provision as p
    import workerbake as wb
    a = argparse.ArgumentParser()
    a.add_argument("phone")
    a.add_argument("model", nargs="?")
    a.add_argument("--router", choices=("on", "off"))
    a.add_argument("--max", type=int, default=1)
    a.add_argument("--measure", nargs=2, metavar=("A", "B"))
    o = a.parse_args(argv)
    ws = p.load_workers()
    if o.phone not in ws or ws[o.phone]["serial"] == "de55e241":
        print("unknown phone")
        return 2
    wk = wb.Worker(o.phone, ws[o.phone])
    if o.router:
        set_router(wk, o.router == "on", o.max)
        print(json.dumps({"phone": o.phone, "router": o.router, "up": wk.ready(300)}))
        return 0
    if o.measure:
        print(json.dumps(measure(wk, *o.measure)))
        return 0
    r = Router(wk)
    if not r.is_router():
        print(f"{o.phone} is not in router mode (py swap.py {o.phone} --router on)")
        return 2
    print(json.dumps({"phone": o.phone, "model": o.model, "seconds": round(r.load(o.model), 1)}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
