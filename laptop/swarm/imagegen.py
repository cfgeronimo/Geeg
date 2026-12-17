"""Pictures on the laptop: a local image model run through stable-diffusion.cpp's command line (finish plan, step 3
item 5). Standard library only; nothing leaves the laptop.

    Images(get, save, pause, resume).draw(prompt, folder) -> {"ok", "file", "seconds", "seed", "problems", "tries"}

The GPU has 6 GB and the laptop's chat model already fills most of it, so the two take turns: `pause()` stops
the laptop model and holds it out of the queue, the picture is drawn, and `resume()` starts it again, always,
also after an error. One picture at a time.

The command is a list kept in Settings (`image.args`), so flags can follow the tool without a code change.
Placeholders: {exe} {model} {vae} {llm} {prompt} {out} {w} {h} {steps} {seed}. An empty model path means
"not installed": the hub then says so instead of trying.

A picture is checked before it is shown: the file is a real PNG of the asked size and is not one flat colour
(a black or grey frame is what a failed run on a small GPU looks like). A bad one is drawn once more with a new seed.
"""
from __future__ import annotations

import os
import random
import struct
import subprocess
import threading
import time
import zlib
from pathlib import Path

NO_WINDOW = 0x08000000 if os.name == "nt" else 0
DEFAULT_ARGS = ["{exe}", "--diffusion-model", "{model}", "--vae", "{vae}", "--llm", "{llm}", "-p", "{prompt}", "--cfg-scale", "1.0",
                "--steps", "{steps}", "-W", "{w}", "-H", "{h}", "--seed", "{seed}", "--offload-to-cpu", "--vae-tiling", "-o", "{out}"]
DEFAULTS = {"on": False, "exe": "", "model": "", "vae": "", "llm": "", "name": "", "args": DEFAULT_ARGS, "w": 768, "h": 768,
            "steps": 8, "timeout_s": 600, "pause_l1": True}
SIZES = {"square": (768, 768), "wide": (1024, 576), "tall": (576, 1024)}


def png_info(data: bytes) -> dict | None:
    """Width, height and whether the picture is one flat colour, from the PNG itself (8-bit, not interlaced)."""
    if data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        return None
    w, h, depth, ctype, _, _, lace = struct.unpack(">IIBBBBB", data[16:29])
    idat, pos = [], 8
    while pos + 8 <= len(data):
        n, tag = struct.unpack(">I4s", data[pos:pos + 8])
        if tag == b"IDAT":
            idat.append(data[pos + 8:pos + 8 + n])
        pos += 12 + n
    flat = None
    channels = {0: 1, 2: 3, 4: 2, 6: 4}.get(ctype)
    if depth == 8 and channels and not lace and idat:
        try:
            raw = zlib.decompress(b"".join(idat))
        except zlib.error:
            return None
        stride = w * channels + 1
        if len(raw) < stride * h:
            return None
        # sample rows; filter bytes differ, so compare the spread of the pixel bytes within sampled rows
        seen = set()
        for y in range(0, h, max(1, h // 24)):
            row = raw[y * stride + 1:(y + 1) * stride]
            seen.update(row[::max(1, len(row) // 64)])
            if len(seen) > 12:
                break
        flat = len(seen) <= 12
    return {"w": w, "h": h, "flat": flat}


def check(path: Path, w: int, h: int) -> list[str]:
    if not path.is_file():
        return ["No picture file was written."]
    info = png_info(path.read_bytes())
    if not info:
        return ["The file is not a readable PNG."]
    p = []
    if (info["w"], info["h"]) != (w, h):
        p.append(f"The picture is {info['w']}x{info['h']}, not {w}x{h}.")
    if info["flat"]:
        p.append("The picture came out as one flat colour (a failed run).")
    return p


class Images:
    def __init__(self, get, save, pause=None, resume=None, run=subprocess.run, exists=os.path.isfile):
        self.get, self.save = get, save
        self.pause, self.resume = pause or (lambda: None), resume or (lambda: None)
        self.run, self.exists = run, exists
        self.lock = threading.Lock()
        self.last = {}

    def conf(self) -> dict:
        return {**DEFAULTS, **(self.get() or {})}

    def missing(self) -> list[str]:
        c = self.conf()
        return [k for k in ("exe", "model") if not c[k] or not self.exists(c[k])] + \
               [k for k in ("vae", "llm") if c[k] and not self.exists(c[k])]

    def ready(self) -> bool:
        return bool(self.conf()["on"]) and not self.missing()

    def status(self) -> dict:
        c = self.conf()
        return {"on": bool(c["on"]), "ready": self.ready(), "missing": self.missing(), "name": c["name"], "w": c["w"], "h": c["h"],
                "steps": c["steps"], "pause_l1": bool(c["pause_l1"]), "busy": self.lock.locked(), "last": self.last,
                "exe": c["exe"], "model": c["model"], "vae": c["vae"], "llm": c["llm"], "args": c["args"], "timeout_s": c["timeout_s"]}

    def set(self, d: dict) -> dict:
        c = self.conf()
        for k in ("exe", "model", "vae", "llm", "name"):
            if isinstance(d.get(k), str):
                c[k] = d[k].strip()
        for k, lo, hi in (("w", 256, 1536), ("h", 256, 1536), ("steps", 1, 60), ("timeout_s", 30, 3600)):
            if isinstance(d.get(k), (int, float)):
                c[k] = max(lo, min(hi, int(d[k]))) // (16 if k in ("w", "h") else 1) * (16 if k in ("w", "h") else 1)
        if isinstance(d.get("args"), list) and all(isinstance(a, str) for a in d["args"]) and d["args"]:
            c["args"] = d["args"]
        for k in ("on", "pause_l1"):
            if k in d:
                c[k] = bool(d[k])
        self.save(c)
        return self.status()

    def command(self, c: dict, prompt: str, out: Path, w: int, h: int, seed: int) -> list[str]:
        vals = {"exe": c["exe"], "model": c["model"], "vae": c["vae"], "llm": c["llm"], "prompt": prompt, "out": str(out), "w": str(w),
                "h": str(h), "steps": str(c["steps"]), "seed": str(seed)}
        cmd, skip = [], False
        for i, a in enumerate(c["args"]):
            if skip:
                skip = False
                continue
            nxt = c["args"][i + 1] if i + 1 < len(c["args"]) else ""
            if nxt in ("{vae}", "{llm}") and not vals[nxt[1:-1]]:      # a model in one file has no separate vae or llm
                skip = True
                continue
            for k, v in vals.items():
                a = a.replace("{" + k + "}", v)
            cmd.append(a)
        return cmd

    def draw(self, prompt: str, folder: Path, shape: str = "", on_step=None, redo: int = 1) -> dict:
        step = on_step or (lambda s: None)
        if not self.ready():
            raise RuntimeError("The image maker isn't set up on this laptop yet." if self.missing() else "The image maker is switched off in Settings.")
        c = self.conf()
        w, h = SIZES.get(shape) or (c["w"], c["h"])
        if shape in SIZES and c["w"] < 768:      # a small-GPU setting scales the shapes down too
            w, h = (int(w * c["w"] / 768) // 16 * 16, int(h * c["w"] / 768) // 16 * 16)
        folder.mkdir(parents=True, exist_ok=True)
        if not self.lock.acquire(timeout=c["timeout_s"]):
            raise RuntimeError("Another picture is still being drawn.")
        t0, problems, tries, out, seed, paused = time.time(), [], 0, folder / "picture.png", 0, False
        try:
            if c["pause_l1"]:
                step("Making room on the graphics card (the laptop model steps aside)")
                self.pause()
                paused = True
            for tries in range(1, redo + 2):
                seed = random.randint(1, 2 ** 31 - 1)
                out = folder / (f"picture-{tries}.png" if tries > 1 else "picture.png")
                step("Drawing the picture" if tries == 1 else "Drawing it again")
                try:
                    r = self.run(self.command(c, prompt, out, w, h, seed), capture_output=True, text=True, timeout=c["timeout_s"],
                                 creationflags=NO_WINDOW, cwd=str(folder))
                except subprocess.TimeoutExpired:
                    problems = [f"Drawing took longer than {c['timeout_s']} seconds."]
                    break
                except OSError as e:
                    problems = [f"The image tool could not start: {e}"]
                    break
                step("Checking the picture")
                problems = check(out, w, h)
                if not problems:
                    break
                if r.returncode:
                    tail = ((r.stderr or "") + (r.stdout or "")).strip().splitlines()[-3:]
                    problems.append("The image tool said: " + " | ".join(t[-160:] for t in tail))
        finally:
            try:
                if paused:
                    step("Bringing the laptop model back")
                    self.resume()
            finally:
                self.lock.release()
        self.last = {"at": int(time.time()), "ok": not problems, "seconds": round(time.time() - t0, 1), "w": w, "h": h, "tries": tries,
                     "problems": problems}
        return {"ok": not problems, "file": out.name if not problems else "", "seconds": self.last["seconds"], "seed": seed, "w": w, "h": h,
                "tries": tries, "problems": problems, "by": c["name"] or Path(c["model"]).stem}
