"""A sandbox for the laptop app: its tests and a test copy of the service, the same on the laptop and in Termux on a
worker phone (finish plan step 8, the test farm).

    python sandbox.py list                         the test files, one per line (they split cleanly by file)
    python sandbox.py tests [test_x.py ...]        runs each file by itself, one JSON line per file
    python sandbox.py serve [--model-url URL]      a test copy of the service on 127.0.0.1:8779

Everything stays apart from the real app: its own port, its own data folder (D:\\Geeg\\testfarm on the laptop, a temp
folder elsewhere), made-up data only. It never calls the live service (:8770), the laptop model (:8091), the search
or rerank models (:8092, :8093), Claude, a hosted model, adb or the swarm coordinator. The model is a stub that gives
a fixed answer, or the phone's own llama-server when --model-url names one (never a live laptop port).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
PORT, STUB_PORT = 8779, 18091      # 8779 is what the phone's test build (app.geeg.test) points at
LIVE_PORTS = (8770, 8771, 8091, 8092, 8093, 8096, 8080)
LIVE_ROOTS = (r"c:\geeg", r"d:\geeg")
DEAD = "http://127.0.0.1:9"          # a port nothing listens on: calls to it fail at once
PROVIDER_KEYS = ("ANTHROPIC_API_KEY", "GROQ_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "OPENROUTER_API_KEY", "OPENAI_API_KEY", "DEEPSEEK_API_KEY")


def default_root() -> Path:
    if sys.platform == "win32" and Path("D:/Geeg").exists():
        return Path(r"D:\Geeg\testfarm")
    return Path(tempfile.gettempdir()) / "geeg-testfarm"


def check(root: Path, port: int, model_url: str | None):
    """Refuses anything that would touch the real app."""
    if str(root).lower().rstrip("\\/") in LIVE_ROOTS:
        raise SystemExit(f"sandbox: {root} is the live data folder; use a folder of its own")
    if port in LIVE_PORTS:
        raise SystemExit(f"sandbox: port {port} belongs to the live setup")
    if model_url:
        tail = model_url.rstrip("/").rsplit(":", 1)[-1]
        if sys.platform == "win32" and tail.isdigit() and int(tail) in LIVE_PORTS:
            raise SystemExit("sandbox: that is a live model on the laptop; on the laptop the sandbox uses the stub")


def env(root: Path, port: int = PORT, model_url: str | None = None) -> dict:
    """The whole environment of a sandbox run. Tokens are made up per folder and kept in it."""
    check(root, port, model_url)
    root.mkdir(parents=True, exist_ok=True)
    conf = root / "sandbox.json"
    try:
        tok = json.loads(conf.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        tok = {"token": "sandbox-" + secrets.token_hex(16), "phone_token": "sandbox-phone-" + secrets.token_hex(16)}
        conf.write_text(json.dumps(tok), encoding="utf-8")
    e = {k: v for k, v in os.environ.items() if k not in PROVIDER_KEYS and not k.startswith("GEEG_")}
    e.update({
        "GEEG_SANDBOX": "1", "GEEG_ROOT": str(root), "GEEG_STORE": str(root / "store"), "GEEG_KEYS": str(root / "keys.json"),
        "GEEG_SWARM_HOST": "127.0.0.1", "GEEG_SWARM_PORT": str(port), "GEEG_SWARM_TOKEN": tok["token"], "GEEG_PHONE_TOKEN": tok["phone_token"],
        "GEEG_LAPTOP_MODEL_URL": model_url or f"http://127.0.0.1:{STUB_PORT}", "GEEG_LAPTOP_MODEL": "sandbox-stub-2B.Q4_K_M.gguf" if not model_url else "",
        "GEEG_EMBED_URL": DEAD, "GEEG_RERANK_URL": "off", "GEEG_CTX_JOBS_URL": DEAD, "GEEG_HELM_CMD": str(root / "no-claude-here"),
        "GEEG_PHONE_LINK": "0", "GEEG_HEAT": "0", "GEEG_REFLECT": "0", "GEEG_ADB": str(root / "no-adb-here"),
        "GEEG_CRASH_DIR": str(root), "GEEG_HEAVY_LOCK": str(root / "heavy.lock"), "GEEG_HEAVY_LOG": str(root / "heavy_log.csv"),
        "GEEG_DENY_NAMES": str(root / "deny_names.txt"), "PYTHONIOENCODING": "utf-8"})
    if not e["GEEG_LAPTOP_MODEL"]:
        e.pop("GEEG_LAPTOP_MODEL")
    return e


class Stub(BaseHTTPRequestHandler):
    """Stands in for llama-server: always up, always the same short answer."""
    ANSWER = "Sandbox answer."

    def log_message(self, *a):
        pass

    def _json(self, d):
        b = json.dumps(d).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.path.startswith("/v1/models"):
            return self._json({"data": [{"id": "sandbox-stub-2B.Q4_K_M.gguf"}]})
        if self.path.startswith("/props"):
            return self._json({"default_generation_settings": {"n_ctx": 4096}})
        return self._json({"status": "ok"})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        text = '{"pass": true, "why": "sandbox"}' if body.get("response_format") else self.ANSWER
        timings = {"prompt_per_second": 100.0, "predicted_per_second": 20.0, "prompt_n": 10, "predicted_n": 3}
        if not body.get("stream"):
            return self._json({"choices": [{"message": {"role": "assistant", "content": text}, "finish_reason": "stop"}], "timings": timings})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for ev in ({"choices": [{"delta": {"content": text}}]}, {"choices": [{"delta": {}, "finish_reason": "stop"}], "timings": timings}):
            self.wfile.write(b"data: " + json.dumps(ev).encode() + b"\n\n")
        self.wfile.write(b"data: [DONE]\n\n")


def start_stub(port: int = STUB_PORT) -> ThreadingHTTPServer:
    srv = ThreadingHTTPServer(("127.0.0.1", port), Stub)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def test_files() -> list[str]:
    return sorted(p.name for p in HERE.glob("test_*.py"))


def run_tests(files: list[str], root: Path, timeout: float = 900, here: Path = HERE) -> int:
    """Each file by itself, in its own process: a file never depends on another, so a farm can hand them out.
    One JSON line per file: {"file", "ok", "tests" and "skipped" as whole numbers, "ran" (unittest's own line),
    "seconds", "why"}. The last line is {"done": true, "files", "failed"}: a run that was cut off has no such line."""
    # the tests bring their own temp folders and fakes; they get a clean environment, with no setting and no key of the live app
    check(root, PORT, None)
    e, bad, names = {k: v for k, v in os.environ.items() if k not in PROVIDER_KEYS and not k.startswith("GEEG_")}, 0, files or test_files()
    e.update({"GEEG_SANDBOX": "1", "PYTHONIOENCODING": "utf-8"})
    for name in names:
        t0, n, skipped = time.time(), 0, 0
        try:
            r = subprocess.run([sys.executable, "-m", "unittest", name[:-3] if name.endswith(".py") else name], cwd=str(here), env=e,
                               capture_output=True, text=True, timeout=timeout, creationflags=0x08000000 if os.name == "nt" else 0)
            tail = (r.stderr or "").strip().splitlines()
            ran = next((ln for ln in reversed(tail) if ln.startswith("Ran ")), "")
            m = re.match(r"Ran (\d+) tests?", ran)
            n = int(m.group(1)) if m else 0
            sk = re.search(r"skipped=(\d+)", tail[-1] if tail else "")
            skipped = int(sk.group(1)) if sk else 0
            ok = r.returncode == 0 and n > 0          # a file that ran nothing proves nothing
            why = "" if ok else "; ".join(ln for ln in tail if ln.startswith(("FAIL:", "ERROR:")))[:400] or (tail[-1] if tail else "no output")
        except subprocess.TimeoutExpired:
            ok, ran, why = False, "", f"no result after {timeout:.0f} s"
        bad += 0 if ok else 1
        print(json.dumps({"file": name, "ok": ok, "tests": n, "skipped": skipped, "ran": ran, "seconds": round(time.time() - t0, 1),
                          **({"why": why} if why else {})}), flush=True)
    print(json.dumps({"done": True, "files": len(names), "failed": bad}), flush=True)
    return 1 if bad else 0


def serve(root: Path, port: int, model_url: str | None) -> int:
    os.environ.clear()
    os.environ.update(env(root, port, model_url))
    if not model_url:
        start_stub()
    sys.path.insert(0, str(HERE))
    import laptop_app                      # read only now: the modules take their settings from the environment
    print(f"sandbox: data in {root}, service on http://127.0.0.1:{port}, model {'stub' if not model_url else model_url}", flush=True)
    return laptop_app.main()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("what", choices=("list", "tests", "serve"))
    ap.add_argument("files", nargs="*")
    ap.add_argument("--root", default=None)
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--model-url", default=None, help="a phone's own llama-server; never a live laptop port")
    a = ap.parse_args(argv)
    root = Path(a.root) if a.root else default_root()
    if a.what == "list":
        print("\n".join(test_files()))
        return 0
    if a.what == "tests":
        return run_tests(a.files, root)
    return serve(root, a.port, a.model_url)


if __name__ == "__main__":
    sys.exit(main())
