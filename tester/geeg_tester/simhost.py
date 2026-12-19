"""Drives one `geeg-simhost` process, line by line.

`geeg-simhost` (`laptop/crates/simhost`) hosts the real orchestrator under a virtual clock. It
reads one JSON object per line and answers each with one line, flushed:

- `{"at": 0, "cmd": "config", "config": {...}}`, before any event, sets the orchestrator's
  settings and is answered `{"at": 0, "config": {...}}`;
- an event, `{"at": T, "event": "tick"}` and the others of the orchestrator's `Event` (snake
  case), is answered `{"at": T, "effects": [...], "next_wakeup": N|null}`;
- `{"at": T, "cmd": "state"}` is answered `{"at": T, "tasks": [...], "next_wakeup": N|null}`;
- a line it cannot take is answered `{"error": "line N: ..."}`, and the process ends.

`"lease_id": "$lease"` and `"leases": "$held"` stand in for values a script cannot know. The
simulator does not use them: it sends the lease ids it learned from offers.
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any

DEFAULT_TIMEOUT_S = 20.0


class SimhostError(RuntimeError):
    """simhost refused a line, ended, or stopped answering."""


def default_path() -> Path:
    """Where the workspace builds simhost: `target/debug/geeg-simhost(.exe)` at the repository
    root, two folders above `tester/geeg_tester`."""
    root = Path(__file__).resolve().parents[2]
    name = "geeg-simhost.exe" if os.name == "nt" else "geeg-simhost"
    return root / "target" / "debug" / name


class Simhost:
    """One simhost process. Use as a context manager, or call `close()`."""

    def __init__(self, path: str | Path, *, timeout_s: float = DEFAULT_TIMEOUT_S) -> None:
        self.path = Path(path)
        if not self.path.is_file():
            raise SimhostError(f"geeg-simhost is not at {self.path}")
        self.timeout_s = timeout_s
        self.lines_sent = 0
        self._last_at = 0
        self._stderr = tempfile.TemporaryFile()
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        self._process = subprocess.Popen(
            [str(self.path)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self._stderr,
            bufsize=0,
            creationflags=flags,
        )
        self._lines: queue.Queue[bytes | None] = queue.Queue()
        self._reader = threading.Thread(target=self._read, name="simhost-stdout", daemon=True)
        self._reader.start()
        self._closed = False

    def _read(self) -> None:
        stdout = self._process.stdout
        assert stdout is not None
        for line in iter(stdout.readline, b""):
            self._lines.put(line)
        self._lines.put(None)

    def _stderr_text(self) -> str:
        try:
            self._stderr.seek(0)
            return self._stderr.read().decode("utf-8", "replace")[-2000:]
        except (OSError, ValueError):
            return ""

    def send(self, message: dict[str, Any]) -> dict[str, Any]:
        """Writes one line and returns simhost's answer to it."""
        if self._closed:
            raise SimhostError("simhost is closed")
        at = message.get("at")
        if not isinstance(at, int):
            raise SimhostError("every line needs a whole-number time 'at'")
        if at < self._last_at:
            raise SimhostError(f"time went backwards: {at} after {self._last_at}")
        self._last_at = at
        data = (json.dumps(message, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
        stdin = self._process.stdin
        assert stdin is not None
        try:
            stdin.write(data)
            stdin.flush()
        except OSError:
            raise SimhostError(f"simhost has ended: {self._stderr_text()}") from None
        self.lines_sent += 1
        try:
            line = self._lines.get(timeout=self.timeout_s)
        except queue.Empty:
            self.close()
            raise SimhostError(f"simhost did not answer within {self.timeout_s} seconds") from None
        if line is None:
            raise SimhostError(f"simhost ended without answering: {self._stderr_text()}")
        try:
            answer = json.loads(line)
        except json.JSONDecodeError:
            raise SimhostError(f"simhost answered a line that is not JSON: {line[:200]!r}") from None
        if not isinstance(answer, dict):
            raise SimhostError("simhost answered a line that is not an object")
        if "error" in answer:
            raise SimhostError(f"simhost refused a line: {answer['error']}")
        return answer

    def config(self, config: dict[str, Any]) -> dict[str, Any]:
        return self.send({"at": 0, "cmd": "config", "config": config})

    def event(self, at: int, event: dict[str, Any]) -> dict[str, Any]:
        message = dict(event)
        message["at"] = at
        return self.send(message)

    def state(self, at: int) -> dict[str, Any]:
        return self.send({"at": at, "cmd": "state"})

    def close(self) -> int | None:
        if self._closed:
            return self._process.returncode
        self._closed = True
        try:
            if self._process.stdin:
                self._process.stdin.close()
        except OSError:
            pass
        try:
            code = self._process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self._process.kill()
            code = self._process.wait(timeout=5)
        self._reader.join(timeout=5)
        for stream in (self._process.stdout, self._stderr):
            try:
                if stream is not None:
                    stream.close()
            except OSError:
                pass
        return code

    def __enter__(self) -> "Simhost":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()
