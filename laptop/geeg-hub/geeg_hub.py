"""Geeg hub: the laptop side of Geeg, for the home network only.

Standard library only. It does two things for the phone, both behind one bearer token:
  POST /v1/chat/completions  forwarded to the local llama-server (127.0.0.1 only)
  POST /commands             runs one of Geeg's fixed commands, never anything else
  GET  /health               {"service": "geeg-hub"} (no token needed, says nothing else)

It never deletes or writes media, and never runs a shell: each command is a fixed argument list.

Run:  set GEEG_HUB_TOKEN=<long random text>  &  python geeg_hub.py
Stop: Ctrl+C. Remove: delete this folder (and the firewall rule, if one was added).
"""
from __future__ import annotations

import hmac
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HOST = os.environ.get("GEEG_HUB_HOST", "192.168.1.7")  # the laptop's home Wi-Fi address
PORT = int(os.environ.get("GEEG_HUB_PORT", "8765"))
LLAMA_URL = os.environ.get("GEEG_LLAMA_URL", "http://127.0.0.1:8091")
MAX_BODY = 1_000_000
MAX_ARG = 200

# The fixed tools. Each maps a command to its exact argument list (see README.md for the syntax).
# play.py needs spotipy, which lives only in the tool's own virtual environment,
# so it runs with that Python (what play.cmd does), not with this one.
SPOTIFY_PLAY = [r"C:\Tools\spotify-play\.venv\Scripts\python.exe", r"C:\Tools\spotify-play\play.py"]
# movie.py is standard library only; movie.cmd runs it as "py -I movie.py".
MOVIE_PLAY = [sys.executable, "-I", r"C:\Tools\movie-play\movie.py"]

# name -> (takes_text, argv builder)
COMMANDS = {
    "spotify.play": (True, lambda arg: SPOTIFY_PLAY + [arg]),
    "movie.play": (True, lambda arg: MOVIE_PLAY + ["play", arg]),
    "movie.pause": (False, lambda _: MOVIE_PLAY + ["pause"]),
    "movie.resume": (False, lambda _: MOVIE_PLAY + ["resume"]),
    "movie.stop": (False, lambda _: MOVIE_PLAY + ["stop"]),
    "movie.skip": (False, lambda _: MOVIE_PLAY + ["skip"]),
    "movie.back": (False, lambda _: MOVIE_PLAY + ["back"]),
    "movie.restart": (False, lambda _: MOVIE_PLAY + ["restart"]),
    "movie.mute": (False, lambda _: MOVIE_PLAY + ["mute"]),
    "movie.random": (False, lambda _: MOVIE_PLAY + ["random"]),
    "movie.next": (False, lambda _: MOVIE_PLAY + ["next"]),
    "movie.volume": (True, lambda arg: MOVIE_PLAY + ["volume", arg]),
}


def build_argv(name: str, arg: str | None) -> list[str]:
    """The argument list for a command, or ValueError when it is not an allowed command."""
    if name not in COMMANDS:
        raise ValueError("unknown command")
    takes_text, build = COMMANDS[name]
    if not takes_text:
        return build(None)
    if not isinstance(arg, str) or not arg.strip() or len(arg) > MAX_ARG:
        raise ValueError("missing or too long text")
    arg = arg.strip()
    # The tools may be .bat files, where cmd.exe reads these characters as syntax.
    arg = arg.replace("&", " and ")
    if any(ord(c) < 32 or c in '|<>^%"!' for c in arg) or arg.startswith("-"):
        raise ValueError("text not allowed")
    arg = " ".join(arg.split())
    if name == "movie.volume" and not (arg.isdigit() and 0 <= int(arg) <= 100):
        raise ValueError("volume must be 0 to 100")
    return build(arg)


def run_tool(argv: list[str]) -> tuple[bool, str]:
    """Runs a fixed tool without a shell. Returns (ok, short output)."""
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=150, shell=False)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f"could not run the tool: {type(e).__name__}"
    output = (done.stdout or done.stderr or "").strip()[-300:]
    return done.returncode == 0, output


def load_token() -> str:
    token = os.environ.get("GEEG_HUB_TOKEN") or ""
    path = Path(__file__).with_name("token.txt")
    if not token and path.exists():
        token = path.read_text(encoding="utf-8").strip()
    if len(token) < 24:
        sys.exit("Set GEEG_HUB_TOKEN (or token.txt) to at least 24 random characters.")
    return token


def make_handler(token: str, runner=run_tool, llama_url: str = LLAMA_URL):
    class Handler(BaseHTTPRequestHandler):
        server_version = "geeg-hub"

        def log_message(self, fmt, *args):  # no request bodies or headers in the log
            sys.stderr.write(f"{self.address_string()} {self.command} {self.path.split('?')[0]}\n")

        def _send(self, status: int, payload: dict) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _authorized(self) -> bool:
            given = self.headers.get("Authorization", "")
            return hmac.compare_digest(given.encode(), f"Bearer {token}".encode())

        def _body(self) -> bytes | None:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > MAX_BODY:
                return None
            return self.rfile.read(length)

        def do_GET(self):
            if self.path == "/health":
                self._send(200, {"service": "geeg-hub"})
            else:
                self._send(404, {"error": "not found"})

        def do_POST(self):
            if not self._authorized():
                self._send(401, {"error": "unauthorized"})
                return
            body = self._body()
            if body is None:
                self._send(400, {"error": "bad body"})
                return
            if self.path == "/commands":
                self._command(body)
            elif self.path == "/v1/chat/completions":
                self._chat(body)
            else:
                self._send(404, {"error": "not found"})

        def _command(self, body: bytes) -> None:
            try:
                request = json.loads(body)
                argv = build_argv(request.get("name"), request.get("arg"))
            except (ValueError, AttributeError, json.JSONDecodeError) as e:
                self._send(400, {"ok": False, "error": f"Not an allowed command ({e})."})
                return
            ok, output = runner(argv)
            if ok:
                self._send(200, {"ok": True, "output": output})
            else:
                self._send(200, {"ok": False, "error": output or "The tool reported a problem."})

        def _chat(self, body: bytes) -> None:
            forward = urllib.request.Request(
                f"{llama_url}/v1/chat/completions",
                data=body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(forward, timeout=300) as reply:
                    data, status = reply.read(), reply.status
            except urllib.error.HTTPError as e:
                data, status = e.read(), e.code
            except (urllib.error.URLError, TimeoutError):
                self._send(503, {"error": "the laptop model is not running"})
                return
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    return Handler


def main() -> None:
    token = load_token()
    server = ThreadingHTTPServer((HOST, PORT), make_handler(token))
    print(f"geeg-hub listening on http://{HOST}:{PORT} (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
