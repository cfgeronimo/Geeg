"""Claude at the helm of the laptop app (cfg, 2026-12-16).

While switched on, Claude is the laptop's main brain: "Best available" chat and the N30's hand-offs go
to it first, and it can be picked by name in chat. cfg has no API credit and does not want the API, so
the app runs Claude on cfg's own Claude plan: it drives the Claude command line that is signed in on the
laptop (`claude -p`), hidden in the background, and cfg only ever sees Geeg. Local models stay the
fallback: when the command is missing, errors, or the plan's usage runs out, the request goes to the
laptop model or the swarm as before, and the helm rests a few minutes before it is tried again.

Rules for the child process: no API key in its environment (so it can only use the plan sign-in), no
tools (`--tools ""`: a brain only, no files, no commands), an empty working folder (no project
instructions), no console window. This file never reads the plan's sign-in token.
What is asked, the persona and the memories picked for that turn leave the laptop.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import threading
import time

DEFAULT_MODEL = "claude-opus-5-5"
NO_WINDOW = 0x08000000 if os.name == "nt" else 0
REST_S = 600           # after a failure (usually the usage limit) wait this long before trying again
# One reply, nothing else. `{model}` is filled in. Override with GEEG_HELM_ARGS (a JSON list) if the CLI changes.
DEFAULT_ARGS = ["-p", "--model", "{model}", "--output-format", "stream-json", "--verbose",
                "--include-partial-messages", "--max-turns", "1", "--tools", ""]
STRIP_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")     # the child may only use the plan sign-in


class HelmError(Exception):
    pass


def render(messages: list[dict]) -> tuple[str, str]:
    """OpenAI-style messages -> (system text, one prompt). Earlier turns become a short transcript."""
    system = "\n\n".join(m["content"] for m in messages if m.get("role") == "system" and m.get("content"))
    turns = [m for m in messages if m.get("role") in ("user", "assistant") and m.get("content")]
    if not turns:
        return system, ""
    if len(turns) == 1:
        return system, turns[0]["content"]
    past = "\n\n".join(f"{'cfg' if m['role'] == 'user' else 'You'}: {m['content']}" for m in turns[:-1])
    return system, f"The conversation so far:\n\n{past}\n\nReply to cfg's new message:\n\n{turns[-1]['content']}"


class Helm:
    def __init__(self, settings=None, save=None, popen=subprocess.Popen, which=shutil.which):
        self._get = settings or (lambda: {})
        self._save = save or (lambda d: None)
        self.popen, self.which = popen, which
        self.rest_until = 0.0
        self.last_error = ""
        self.lock = threading.Lock()      # one request at a time: it is one plan's usage

    # ----- settings -----
    def conf(self) -> dict:
        d = {"on": False, "model": DEFAULT_MODEL, **(self._get() or {})}
        return d

    def set(self, on: bool | None = None, model: str | None = None, args: list | None = None) -> dict:
        d = self.conf()
        if on is not None:
            d["on"] = bool(on)
            self.rest_until, self.last_error = 0.0, ""
        if model:
            d["model"] = str(model)[:80]
        if isinstance(args, list):      # the CLI's flags, should they change; [] goes back to the defaults
            d["args"] = [str(a) for a in args][:40]
        self._save({k: d[k] for k in ("on", "model", "args") if k in d and (k != "args" or d[k])})
        return self.status()

    def exe(self) -> str | None:
        found = os.environ.get("GEEG_HELM_CMD") or self.which("claude")
        if found:
            return found
        # the installer puts it in ~/.local/bin, which a background service often does not have on PATH
        home = os.path.join(os.path.expanduser("~"), ".local", "bin", "claude.exe")
        return home if self.which is shutil.which and os.path.isfile(home) else None

    def status(self) -> dict:
        d = self.conf()
        resting = max(0, round(self.rest_until - time.time()))
        return {"on": d["on"], "model": d["model"], "args": d.get("args") or DEFAULT_ARGS, "installed": bool(self.exe()), "ready": self.ready(),
                "resting_s": resting, "last_error": self.last_error}

    def ready(self) -> bool:
        return bool(self.conf()["on"] and self.exe() and time.time() >= self.rest_until)

    def label(self) -> str:
        return f"Claude ({self.conf()['model']})"

    @staticmethod
    def workdir() -> str:
        """An empty folder of its own, so Claude Code picks up no project files or instructions."""
        d = os.environ.get("GEEG_HELM_CWD") or os.path.join(tempfile.gettempdir(), "geeg-helm")
        os.makedirs(d, exist_ok=True)
        return d

    # ----- one reply -----
    def args(self, model: str, system: str) -> list[str]:
        raw = os.environ.get("GEEG_HELM_ARGS")
        try:
            args = json.loads(raw) if raw else (self.conf().get("args") or DEFAULT_ARGS)
        except ValueError:
            args = DEFAULT_ARGS
        out = [str(a).replace("{model}", model) for a in args]
        if system:
            out += ["--system-prompt", system[:20000]]
        return out

    def stream(self, messages: list[dict], on_text=None, stop: threading.Event | None = None,
               max_tokens: int = 0, timeout: float = 300) -> dict:
        """Returns {"text", "model", "label", "seconds"}; raises HelmError (and rests) when Claude can't answer."""
        if not self.ready():
            raise HelmError(self.last_error or "Claude is not switched on or not installed")
        system, prompt = render(messages)
        if not prompt:
            raise HelmError("nothing to ask")
        model = self.conf()["model"]
        t0 = time.time()
        with self.lock:
            try:
                p = self.popen([self.exe(), *self.args(model, system)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                               creationflags=NO_WINDOW, cwd=self.workdir(),
                               env={k: v for k, v in os.environ.items() if k not in STRIP_ENV})
            except OSError as e:
                return self._fail(f"could not start Claude: {e}")
            killer = threading.Timer(timeout, p.kill)
            killer.start()
            parts, final, err = [], None, ""
            try:
                p.stdin.write(prompt)
                p.stdin.close()
                for line in p.stdout:
                    if stop is not None and stop.is_set():
                        p.kill()
                        break
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        ev = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(ev, dict):
                        continue
                    t = ev.get("type")
                    if t == "stream_event":
                        d = (ev.get("event") or {}).get("delta") or {}
                        if d.get("type") == "text_delta" and d.get("text"):
                            parts.append(d["text"])
                            if on_text:
                                on_text(d["text"])
                    elif t == "result":
                        final = ev
                err = (p.stderr.read() or "")[-400:]
                p.wait(timeout=10)
            except (OSError, ValueError, subprocess.SubprocessError) as e:
                err = err or str(e)
            finally:
                killer.cancel()
        text = "".join(parts).strip()
        if final is not None:
            if final.get("is_error"):
                return self._fail(str(final.get("result") or final.get("subtype") or "Claude returned an error")[:300])
            whole = str(final.get("result") or "").strip()
            if whole and not text:
                text = whole
                if on_text:
                    on_text(whole)
        if stop is not None and stop.is_set():
            return {"text": text, "model": model, "label": self.label(), "seconds": round(time.time() - t0, 1)}
        if not text:
            return self._fail((err or f"Claude gave no answer (exit {p.returncode})").strip()[:300])
        self.last_error = ""
        return {"text": text, "model": model, "label": self.label(), "seconds": round(time.time() - t0, 1)}

    def complete(self, messages: list[dict], max_tokens: int = 0, timeout: float = 300) -> dict:
        return self.stream(messages, None, None, max_tokens, timeout)

    def _fail(self, why: str):
        self.last_error = why
        self.rest_until = time.time() + REST_S
        raise HelmError(why)
