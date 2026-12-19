"""Geegee's way to cfg's Claude plan (cfg, Dec 18 2026: "claude login so i can use my weekly usage
through geeg", then "Yes for everything").

Anthropic lets a subscriber sign in with a plan only in its own apps and in Claude Code, so the plan
cannot be signed in to inside Geegee. This small service runs on the laptop instead: Geegee on the N30
sends it a question, it asks the Claude Code that cfg signed in on this laptop (`claude -p`, the way
the Geeg Laptop app's helm does, laptop/swarm/helm.py) and sends the answer back. One file, standard
library only, nothing imported from the other code lines.

What it will and will not do
  - Only the plan. The child process gets no API key and no other provider (child_env), and the
    sign-in is checked (`claude auth status`): anything but the plan sign-in stops it. Nothing in this
    file reads an API key, so nothing here can bill one.
  - Only text. No tools, no connectors, no settings, skills or commands of the laptop's own Claude
    Code, nothing saved as a session, an empty working folder. The system text goes in a temporary
    file and the question on standard input, never on a command line.
  - Builds keep their share. When the plan's usage window is at "handover_at" (85%) it steps back for
    half an hour at a time and says so; Geegee then uses its free services.
  - One question at a time. No text is logged: the log has the time, model, seconds and token counts.

Who may ask
  The phone holds a token made here once (claude-plan.json in the state folder, never in the repo).
  The token itself is never sent. The phone first asks /v1/hello with a random nonce and goes on only
  when the answer proves this service holds the same token, so a stranger's device at the same address
  on another network gets nothing. Every request after that carries a time, a nonce and an HMAC of
  method, path and body, and every answer is signed the same way. It listens on 127.0.0.1 (the USB
  cable, kept open with `adb reverse`) and on the laptop's home-network address. Home network only.

  GET  /v1/hello?n=<nonce>      {"service", "time", "proof"}                             (open)
  GET  /v1/status               what the phone's Brain page shows                         (signed)
  GET  /v1/models               the Claude models that can be asked                       (signed)
  POST /v1/chat/completions     {"model", "messages", "reasoning_effort"?} -> the answer, in the
                                chat-completions shape the phone's brain already reads   (signed)

State folder: C:\\Geeg\\geegee (GEEGEE_ROOT overrides): claude-plan.json (token, port, settings),
claude-plan.log, claude-plan.pid.

  pythonw claude_plan.py --serve    the service (the "Geegee Claude plan" shortcut in Startup)
  python  claude_plan.py --status   is it running, signed in, how much of the plan is used
  python  claude_plan.py --stop
  python  claude_plan.py --link FILE   writes the phone's link ({"key": "<token>@<address>"}) to FILE;
                                       tools\\geegee-claude-link.ps1 hands it to Geegee and deletes it
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SERVICE = "geegee-claude"
PORT = 8780
N30_SERIAL = "de55e241"
ADB = os.environ.get("GEEG_ADB", r"C:\Android\sdk\platform-tools\adb.exe")
MODELS = {"claude-sonnet-5-5": "Sonnet 5.5", "claude-opus-5-5": "Opus 5.5", "claude-haiku-5-5": "Haiku 5.5",
          "claude-fable-5-2": "Fable 5.2"}
EFFORTS = ("low", "medium", "high")
NO_WINDOW = 0x08000000 if os.name == "nt" else 0
# One reply and nothing else; the same flags as the laptop app's helm. `{model}` is filled in.
ARGS = ["-p", "--model", "{model}", "--output-format", "stream-json", "--verbose", "--include-partial-messages",
        "--max-turns", "1", "--tools", "", "--disallowedTools", "mcp__*", "--strict-mcp-config", "--setting-sources", "",
        "--disable-slash-commands", "--no-session-persistence"]
# The child may only use the plan sign-in that Claude Code keeps itself: no key, no other provider, and nothing of a
# Claude Code session this service may have been started from.
STRIP_PREFIXES = ("ANTHROPIC_", "CLAUDE_", "CLAUDECODE", "AWS_BEARER_TOKEN_BEDROCK")
PLAN_AUTH = ("claude.ai", "oauth_token")
AUTH_EVERY_S = 3 * 3600      # how often a good sign-in is looked at again
AUTH_RETRY_S = 60            # and a bad one, so signing in is noticed soon
HANDOVER_AT = 0.85           # share of the plan's usage window at which Geegee steps back
HANDOVER_REST_S = 1800
LIMIT_REST_S = 600           # after the plan's own "usage limit" answer
RUN_TIMEOUT_S = 200          # the phone waits 240 s for an answer
QUEUE_WAIT_S = 90            # how long a second question waits for the first
MAX_BODY = 2_000_000
SKEW_S = 300                 # how far a request's time may be off
LINK_EVERY_S = 20
EVERY = "*"                  # every model, where a rest is kept per model
WIDE_WINDOWS = ("five_hour", "seven_day")      # the plan-wide windows; any other window is a model's or an add-on's own
# Without a system text of its own Claude Code uses its whole coding-assistant one (Dec 18: 3,842 tokens read
# for a one-word test question, against 636 with a system text). A question that brings none gets this line.
PLAIN_SYSTEM = "Answer the message directly and plainly."
LIMIT_WORDS = re.compile(r"usage limit|limit reached|rate limit|out of (usage|credits)|hit your limit|quota", re.I)
NONCE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")


def root() -> Path:
    if os.environ.get("GEEGEE_ROOT"):
        return Path(os.environ["GEEGEE_ROOT"])
    return Path(r"C:\Geeg\geegee") if sys.platform == "win32" else Path.home() / ".geegee"


# ---------- settings and the token ----------

def load_conf(folder: Path | None = None) -> dict:
    """The saved settings; the token is made on first use. Never printed."""
    folder = folder or root()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "claude-plan.json"
    conf: dict = {}
    if path.is_file():
        try:
            conf = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            conf = {}
    changed = False
    if not isinstance(conf.get("token"), str) or len(conf["token"]) < 32:
        conf["token"] = secrets.token_urlsafe(32)
        changed = True
    for k, v in (("port", PORT), ("handover_at", HANDOVER_AT), ("serial", N30_SERIAL)):
        if k not in conf:
            conf[k] = v
            changed = True
    if changed:
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(conf, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    return conf


# ---------- signing ----------

def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def mac(token: str, text: str) -> str:
    return hmac.new(token.encode(), text.encode(), hashlib.sha256).hexdigest()


def hello_proof(token: str, nonce: str, at: int) -> str:
    return mac(token, f"hello\n{nonce}\n{at}")


def request_sign(token: str, method: str, path: str, at: str, nonce: str, body: bytes) -> str:
    return mac(token, f"{method}\n{path}\n{at}\n{nonce}\n{sha(body)}")


def reply_sign(token: str, nonce: str, status: int, body: bytes) -> str:
    return mac(token, f"reply\n{nonce}\n{status}\n{sha(body)}")


class Nonces:
    """Nonces seen in the last while: a request cannot be sent twice."""

    def __init__(self, keep_s: int = 2 * SKEW_S):
        self.keep_s, self.seen, self.lock = keep_s, {}, threading.Lock()

    def fresh(self, nonce: str, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        with self.lock:
            for k in [k for k, t in self.seen.items() if now - t > self.keep_s]:
                del self.seen[k]
            if nonce in self.seen:
                return False
            self.seen[nonce] = now
            return True


# ---------- Claude Code on the plan ----------

class PlanError(Exception):
    """[status] is the HTTP status the phone gets; [retry_s] its Retry-After."""

    def __init__(self, message: str, status: int = 502, retry_s: int | None = None):
        super().__init__(message)
        self.status, self.retry_s = status, retry_s


def render(messages: list) -> tuple[str, str]:
    """Chat messages -> (system text, one prompt). Earlier turns become a short transcript."""
    def text(m) -> str:
        c = m.get("content") if isinstance(m, dict) else None
        if isinstance(c, list):      # content given as parts
            c = "".join(p.get("text", "") for p in c if isinstance(p, dict))
        return c.strip() if isinstance(c, str) else ""
    system = "\n\n".join(text(m) for m in messages if isinstance(m, dict) and m.get("role") == "system" and text(m))
    turns = [m for m in messages if isinstance(m, dict) and m.get("role") in ("user", "assistant") and text(m)]
    if not turns:
        return system, ""
    if len(turns) == 1:
        return system, text(turns[0])
    past = "\n\n".join(f"{'User' if m['role'] == 'user' else 'You'}: {text(m)}" for m in turns[:-1])
    return system, f"The conversation so far:\n\n{past}\n\nReply to the user's new message:\n\n{text(turns[-1])}"


def child_env(environ=None) -> dict:
    environ = os.environ if environ is None else environ
    return {k: v for k, v in environ.items() if not k.upper().startswith(STRIP_PREFIXES)}


class Plan:
    """Asks the signed-in Claude Code, one question at a time, and keeps what it says about the plan's usage."""

    def __init__(self, conf=None, popen=subprocess.Popen, which=shutil.which, log=None, now=time.time):
        self._conf = conf or (lambda: {})
        self.popen, self.which, self.now = popen, which, now
        self.log = log or (lambda line: None)
        self.turn = threading.Semaphore(1)
        self.resting: dict[str, tuple[float, str]] = {}      # model, or EVERY for all of them -> (until, why)
        self.last_error = ""
        self.auth = {"at": 0.0, "method": "", "ok": True, "checked": False}
        self.plan: dict = {}          # the plan-wide window as the command last reported it: {"used", "resets_at"}
        self.loaded: dict = {}        # what the last run started with: tools, connectors, plugins (all should be 0)
        self.used = {"day": "", "turns": 0, "input": 0, "output": 0}

    def exe(self) -> str | None:
        found = os.environ.get("GEEGEE_CLAUDE_CMD") or self.which("claude")
        if found:
            # a .cmd or .bat shim would go through cmd.exe, where text in an argument can run commands
            return None if found.lower().endswith((".cmd", ".bat")) else found
        home = os.path.join(os.path.expanduser("~"), ".local", "bin", "claude.exe")
        return home if self.which is shutil.which and os.path.isfile(home) else None

    @staticmethod
    def workdir() -> str:
        """An empty folder of its own, so Claude Code picks up no project files or instructions."""
        d = os.environ.get("GEEGEE_CLAUDE_CWD") or os.path.join(tempfile.gettempdir(), "geegee-claude")
        os.makedirs(d, exist_ok=True)
        return d

    def handover_at(self) -> float:
        v = (self._conf() or {}).get("handover_at", HANDOVER_AT)
        return min(1.0, max(0.3, float(v))) if isinstance(v, (int, float)) and not isinstance(v, bool) else HANDOVER_AT

    def resting_s(self, model: str = EVERY) -> int:
        """How long [model] still rests; with no model, how long all of them do."""
        until = max(self.resting.get(EVERY, (0.0, ""))[0], self.resting.get(model, (0.0, ""))[0])
        return max(0, round(until - self.now()))

    def rest_why(self, model: str = EVERY) -> str:
        for k in (EVERY, model):
            until, why = self.resting.get(k, (0.0, ""))
            if until > self.now():
                return why
        return ""

    def rest(self, model: str, seconds: float, why: str) -> None:
        self.resting[model] = (self.now() + seconds, why)

    def status(self) -> dict:
        installed = bool(self.exe())
        used = self.plan.get("used") if self.plan else None
        models_resting = {m: self.resting_s(m) for m in MODELS if self.resting_s(m) and not self.resting_s()}
        if not installed:
            line = "Claude Code is not installed on the laptop."
        elif self.auth["checked"] and not self.auth["ok"]:
            line = self.last_error or "Claude Code on the laptop is not signed in with your plan."
        elif self.resting_s():
            line = self.rest_why() or "Resting for a while."
        else:
            line = "Signed in with your Claude plan." if self.auth["checked"] else "Ready."
            if isinstance(used, (int, float)):
                line += f" This week's usage is at {round(used * 100)}%."
            for m in models_resting:
                line += " " + self.rest_why(m)
        return {"service": SERVICE, "installed": installed, "ready": installed and self.auth["ok"] and not self.resting_s(),
                "sign_in": self.auth["method"], "plan_used": used, "resets_at": self.plan.get("resets_at") if self.plan else None,
                "resting_s": self.resting_s(), "models_resting": models_resting, "handover_at": self.handover_at(),
                "today": dict(self.used), "loaded": self.loaded, "line": line}

    # ----- the sign-in -----
    def check_sign_in(self) -> None:
        """The command must be signed in with the plan. A key helper or another provider would bill elsewhere
        with no sign of it, so anything else stops the service. An answer that cannot be read does not."""
        every = AUTH_EVERY_S if self.auth["ok"] else AUTH_RETRY_S
        if self.now() - self.auth["at"] < every and self.auth["checked"]:
            if not self.auth["ok"]:
                raise PlanError(self.last_error or "Claude Code on the laptop is not signed in with your plan.", 503, AUTH_RETRY_S)
            return
        self.auth["at"] = self.now()
        try:
            p = self.popen([self.exe(), "auth", "status", "--json"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                           creationflags=NO_WINDOW, cwd=self.workdir(), env=child_env())
            killer = threading.Timer(20, p.kill)
            killer.start()
            try:
                st = json.loads(p.stdout.read() or "{}")
            finally:
                killer.cancel()
        except (OSError, ValueError, subprocess.SubprocessError):
            return
        if not isinstance(st, dict) or "loggedIn" not in st:
            return
        method = str(st.get("authMethod") or "")
        self.auth.update(method=method, ok=bool(st.get("loggedIn")) and method in PLAN_AUTH, checked=True)
        if not self.auth["ok"]:
            self.last_error = ("Claude Code on the laptop is not signed in with your plan" + (f" (it uses {method})" if method else "")
                               + ". Sign in there with the Claude plan.")
            raise PlanError(self.last_error, 503, AUTH_RETRY_S)

    # ----- what the command says about the plan -----
    def note_plan(self, info) -> tuple[float | None, float | None, str | None]:
        """-> (the plan-wide share, the share of the limits this request counts against, its status).

        Only the request's own limits count: the plan-wide windows and the scope it claims. A scope listed under
        "others" belongs to other models (seen Dec 18: Fable 5.2's own weekly limit stood at 85% and rode along,
        as "others", on every Sonnet, Opus and Haiku answer, whose own window stood at 58%)."""
        if not isinstance(info, dict):
            return None, None, None

        def num(x):
            return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None
        windows = info.get("unifiedWindows") if isinstance(info.get("unifiedWindows"), dict) else {}
        wide = [num(w.get("utilization")) for k, w in windows.items() if k in WIDE_WINDOWS and isinstance(w, dict)]
        own = [num(info.get("utilization"))] + [num(w.get("utilization")) for w in windows.values() if isinstance(w, dict)]
        scopes = info.get("usageScopes") if isinstance(info.get("usageScopes"), dict) else {}
        claimed = scopes.get("claimed")
        if isinstance(claimed, dict):
            own.append(num(claimed.get("utilization")))
        wide = [x for x in wide if x is not None]
        own = [x for x in own if x is not None]
        resets = [info.get("resetsAt")] + [w.get("resetsAt") for w in windows.values() if isinstance(w, dict)]
        if wide:
            self.plan = {"used": max(wide), "resets_at": next((r for r in resets if isinstance(r, (int, float))), None)}
        status = info.get("status") if isinstance(info.get("status"), str) else None
        return (max(wide) if wide else None), (max(own) if own else None), status

    def note_usage(self, final: dict) -> dict:
        u = final.get("usage") if isinstance(final.get("usage"), dict) else {}
        last = {"input": int(u.get("input_tokens") or 0) + int(u.get("cache_read_input_tokens") or 0)
                + int(u.get("cache_creation_input_tokens") or 0), "output": int(u.get("output_tokens") or 0)}
        day = time.strftime("%Y-%m-%d", time.localtime(self.now()))
        if self.used["day"] != day:
            self.used = {"day": day, "turns": 0, "input": 0, "output": 0}
        self.used["turns"] += 1
        self.used["input"] += last["input"]
        self.used["output"] += last["output"]
        return last

    def step_back(self, model: str, wide: float | None, own: float | None, status: str | None) -> None:
        """After an answer: at its share of the plan, Geegee waits so builds keep theirs. The plan-wide window rests
        every model; a model's own limit rests only that model."""
        at = self.handover_at()
        reset = self.plan.get("resets_at") if self.plan else None
        wait = HANDOVER_REST_S
        if isinstance(reset, (int, float)) and self.now() < reset < self.now() + HANDOVER_REST_S:
            wait = int(reset - self.now()) + 5
        if wide is not None and wide >= at:
            self.rest(EVERY, wait, f"Your Claude plan's usage is at {round(wide * 100)}% this week, so Geegee leaves the rest to your builds for now.")
        elif own is not None and own >= at:
            self.rest(model, wait, f"{MODELS[model]}'s own limit on your plan is at {round(own * 100)}%, so Geegee leaves it to your builds for now.")
        elif own is None and wide is None and status not in (None, "allowed"):
            self.rest(model, wait, f"Your plan says {MODELS[model]} is close to its limit, so Geegee leaves it to your builds for now.")

    # ----- one answer -----
    def args(self, model: str, system_file: str, effort: str) -> list[str]:
        out = [a.replace("{model}", model) for a in ARGS]
        if effort in EFFORTS:
            out += ["--effort", effort]
        if system_file:
            out += ["--system-prompt-file", system_file]
        return out

    def ask(self, messages: list, model: str, effort: str = "medium", timeout: float = RUN_TIMEOUT_S, via: str = "") -> dict:
        """-> {"text", "model", "seconds", "usage", "plan_used"}; raises PlanError when Claude cannot answer.
        [via] is only for the log: how the question came in ("cable" or "wifi")."""
        if model not in MODELS:
            raise PlanError(f"{model} is not a model this service asks.", 404)
        if not self.exe():
            raise PlanError("Claude Code is not installed on the laptop.", 503, 600)
        if self.resting_s(model):
            raise PlanError(self.rest_why(model) or "Resting for a while.", 429, self.resting_s(model))
        system, prompt = render(messages)
        if not prompt:
            raise PlanError("There is nothing to ask.", 400)
        system = system or PLAIN_SYSTEM
        if not self.turn.acquire(timeout=QUEUE_WAIT_S):
            raise PlanError("Another question is still being answered.", 503, 30)
        t0 = self.now()
        try:
            self.check_sign_in()
            return self._run(system, prompt, model, effort, timeout, t0, via)
        finally:
            self.turn.release()

    def _run(self, system: str, prompt: str, model: str, effort: str, timeout: float, t0: float, via: str = "") -> dict:
        sysfile = ""
        if system:      # in a file, not on the command line
            fd, sysfile = tempfile.mkstemp(prefix="geegee-sys-", suffix=".txt")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(system[:200000])
        try:
            try:
                p = self.popen([self.exe(), *self.args(model, sysfile, effort)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                               creationflags=NO_WINDOW, cwd=self.workdir(), env=child_env())
            except OSError as e:
                raise self._failed(model, f"Claude Code could not be started: {e}")
            killer = threading.Timer(timeout, p.kill)
            killer.start()
            parts, final, err, limits = [], None, "", (None, None, None)
            try:
                p.stdin.write(prompt)
                p.stdin.close()
                for line in p.stdout:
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
                    elif t == "result":
                        final = ev
                    elif t == "rate_limit_event":
                        limits = self.note_plan(ev.get("rate_limit_info"))
                    elif t == "system" and ev.get("subtype") == "init":
                        self.loaded = {k: len(ev.get(k) or []) for k in ("tools", "mcp_servers", "plugins", "skills", "slash_commands")
                                       if isinstance(ev.get(k), list)}
                err = (p.stderr.read() or "")[-400:]
                p.wait(timeout=10)
            except (OSError, ValueError, subprocess.SubprocessError) as e:
                err = err or str(e)
            finally:
                killer.cancel()
        finally:
            if sysfile:
                try:
                    os.remove(sysfile)
                except OSError:
                    pass
        text = "".join(parts).strip()
        usage = {}
        if final is not None:
            usage = self.note_usage(final)
            if final.get("is_error"):
                raise self._failed(model, str(final.get("result") or final.get("subtype") or "Claude returned an error")[:300])
            whole = str(final.get("result") or "").strip()
            if whole and not text:
                text = whole
        if not text:
            took = self.now() - t0
            if took >= timeout - 1:
                raise self._failed(model, "Claude took too long to answer.", 504)
            raise self._failed(model, (err or f"Claude gave no answer (exit {p.returncode}).").strip()[:300])
        self.last_error = ""
        self.step_back(model, *limits)      # this answer stands; at its share the next ones wait
        seconds = round(self.now() - t0, 1)
        answered = final.get("model") if final is not None and isinstance(final.get("model"), str) else model
        own = limits[1]
        self.log(f"ask {model} {effort or '-'} ok {seconds}s in={usage.get('input', 0)} out={usage.get('output', 0)} "
                 f"week={self._pct()} own={round(own * 100) if own is not None else '?'}%" + (f" via={via}" if via else ""))
        return {"text": text, "model": answered, "seconds": seconds, "usage": usage, "plan_used": self.plan.get("used") if self.plan else None}

    def _pct(self) -> str:
        used = self.plan.get("used") if self.plan else None
        return f"{round(used * 100)}%" if isinstance(used, (int, float)) else "?"

    def _failed(self, model: str, why: str, status: int = 502) -> PlanError:
        """The plan's own limit rests that model; anything else is this one question's trouble."""
        self.last_error = why
        if LIMIT_WORDS.search(why):
            reset = self.plan.get("resets_at") if self.plan else None
            wait = LIMIT_REST_S
            if isinstance(reset, (int, float)) and self.now() < reset < self.now() + LIMIT_REST_S:
                wait = max(60, int(reset - self.now()) + 5)
            self.rest(model, wait, f"Your Claude plan has no {MODELS[model]} usage left for now.")
            self.log(f"ask {model} limit: resting {wait}s")
            return PlanError(self.rest_why(model), 429, wait)
        self.log(f"ask {model} failed: " + why.replace("\n", " ")[:160])
        return PlanError(why, status)


# ---------- the web side ----------

def make_handler(token: str, plan: Plan, nonces: Nonces | None = None, now=time.time):
    nonces = nonces or Nonces()

    class H(BaseHTTPRequestHandler):
        server_version = SERVICE
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):      # no request lines anywhere
            pass

        def send(self, status: int, obj: dict, nonce: str = "", retry_s: int | None = None):
            body = json.dumps(obj).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            if retry_s:
                self.send_header("Retry-After", str(int(retry_s)))
            if nonce:
                self.send_header("X-Geegee-Sign", reply_sign(token, nonce, status, body))
            self.end_headers()
            self.wfile.write(body)

        def here(self) -> list:
            """Where this laptop is on the home network right now, for a phone whose link has an older address
            (the router gave the laptop a new one on Dec 18). It goes out in a signed answer only."""
            ip = lan_ip()
            return [f"{ip}:{self.server.server_address[1]}"] if ip else []

        def signed(self, method: str, path: str, body: bytes) -> str | None:
            """The request's nonce when its signature is right and new; otherwise the refusal has been sent."""
            at, nonce, sign = (self.headers.get(h, "") for h in ("X-Geegee-Time", "X-Geegee-Nonce", "X-Geegee-Sign"))
            try:
                off = abs(now() - int(at))
            except ValueError:
                off = None
            ok = (off is not None and off <= SKEW_S and bool(NONCE.match(nonce))
                  and hmac.compare_digest(sign.encode(), request_sign(token, method, path, at, nonce, body).encode()))
            if not ok or not nonces.fresh(nonce, now()):
                self.send(401, {"error": {"message": "not signed with this laptop's token"}})
                return None
            return nonce

        def do_GET(self):
            url = urllib.parse.urlsplit(self.path)
            if url.path == "/v1/hello":
                n = (urllib.parse.parse_qs(url.query).get("n") or [""])[0]
                if not NONCE.match(n):
                    return self.send(400, {"error": {"message": "need a nonce"}})
                at = int(now())
                return self.send(200, {"service": SERVICE, "time": at, "proof": hello_proof(token, n, at)})
            if url.path not in ("/v1/status", "/v1/models"):
                return self.send(404, {"error": {"message": "not found"}})
            nonce = self.signed("GET", url.path, b"")
            if nonce is None:
                return
            if url.path == "/v1/status":
                return self.send(200, {**plan.status(), "addresses": self.here()}, nonce)
            return self.send(200, {"object": "list", "data": [{"id": k, "display_name": v, "object": "model"} for k, v in MODELS.items()],
                                   "geegee": plan.status(), "addresses": self.here()}, nonce)

        def do_POST(self):
            url = urllib.parse.urlsplit(self.path)
            try:
                size = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                size = -1
            if size < 0 or size > MAX_BODY:
                return self.send(413, {"error": {"message": "too large"}})
            body = self.rfile.read(size)
            if url.path != "/v1/chat/completions":
                return self.send(404, {"error": {"message": "not found"}})
            nonce = self.signed("POST", url.path, body)
            if nonce is None:
                return
            try:
                b = json.loads(body or b"{}")
            except ValueError:
                b = None
            if not isinstance(b, dict) or not isinstance(b.get("messages"), list):
                return self.send(400, {"error": {"message": "need messages"}}, nonce)
            model = str(b.get("model") or "")
            effort = str(b.get("reasoning_effort") or "medium")
            try:
                # Over the cable the phone arrives as this laptop itself (adb reverse); over Wi-Fi with its own address.
                via = "cable" if self.client_address[0].startswith("127.") else "wifi"
                r = plan.ask(b["messages"], model, effort if effort in EFFORTS else "medium", via=via)
            except PlanError as e:
                return self.send(e.status, {"error": {"message": str(e)}, "geegee": plan.status()}, nonce, e.retry_s)
            except Exception as e:      # never a bare 500 page with a traceback
                plan.log("ask crashed: " + type(e).__name__)
                return self.send(500, {"error": {"message": "the laptop's Claude service had a problem of its own"}}, nonce)
            u = r.get("usage") or {}
            return self.send(200, {
                "id": "plan-" + secrets.token_hex(6), "object": "chat.completion", "created": int(now()), "model": r["model"],
                "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": r["text"]}}],
                "usage": {"prompt_tokens": u.get("input", 0), "completion_tokens": u.get("output", 0)},
                "geegee": {"plan": True, "seconds": r["seconds"], "plan_used": r.get("plan_used")}}, nonce)

    return H


def lan_ip() -> str | None:
    """The laptop's home-network address right now (no packet is sent; the UDP connect only picks a route)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.168.1.1", 9))
            ip = s.getsockname()[0]
    except OSError:
        return None
    return ip if ip.startswith(("192.168.", "10.")) else None


def ensure_phone_link(serial: str, port: int, run=subprocess.run) -> str:
    """Keeps `adb reverse tcp:<port> tcp:<port>` on the N30, so Geegee reaches this service at 127.0.0.1 over the
    cable. It only sets the port link; it never changes the phone. -> "absent" | "ok" | "linked" | "error"."""
    kw = {"capture_output": True, "text": True, "timeout": 10, "creationflags": NO_WINDOW}
    try:
        devs = run([ADB, "devices"], **kw).stdout
        if not re.search(rf"^{re.escape(serial)}\s+device\b", devs, re.M):
            return "absent"
        if f"tcp:{port} tcp:{port}" in run([ADB, "-s", serial, "reverse", "--list"], **kw).stdout:
            return "ok"
        r = run([ADB, "-s", serial, "reverse", f"tcp:{port}", f"tcp:{port}"], **kw)
        return "linked" if r.returncode == 0 else "error"
    except (OSError, subprocess.SubprocessError):
        return "error"


class Server(ThreadingHTTPServer):
    # On Windows "reuse address" lets a second copy listen on the same port: one service only.
    allow_reuse_address = os.name != "nt"
    daemon_threads = True


class Listeners:
    """One server per address: 127.0.0.1 always, the home-network address while the laptop has one."""

    def __init__(self, handler, port: int, log):
        self.handler, self.port, self.log, self.live = handler, port, log, {}

    def want(self, addresses: list[str]) -> None:
        for ip in [ip for ip in self.live if ip not in addresses]:
            server = self.live.pop(ip)
            threading.Thread(target=server.shutdown, daemon=True).start()
            self.log(f"stopped listening on {ip}")
        for ip in addresses:
            if ip in self.live:
                continue
            try:
                server = Server((ip, self.port), self.handler)
            except OSError as e:
                if ip == "127.0.0.1":
                    raise
                self.log(f"could not listen on {ip}: {e}")
                continue
            self.live[ip] = server
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.log(f"listening on {ip}:{self.port}")


def serve() -> int:
    folder = root()
    conf = load_conf(folder)
    logfile = folder / "claude-plan.log"
    lock = threading.Lock()

    def log(line: str) -> None:
        with lock:
            try:
                if logfile.is_file() and logfile.stat().st_size > 2_000_000:
                    os.replace(logfile, folder / "claude-plan.log.1")
                with open(logfile, "a", encoding="utf-8") as f:
                    f.write(time.strftime("%Y-%m-%dT%H:%M:%S ") + line + "\n")
            except OSError:
                pass

    if sys.stdout is None or sys.stderr is None:      # pythonw: keep a crash's last words
        sys.stdout = sys.stderr = open(folder / "claude-plan.err", "a", encoding="utf-8")
    plan = Plan(lambda: conf, log=log)

    def first_look():      # so the phone's page can say how the sign-in is before anything was asked
        try:
            if plan.exe():
                plan.check_sign_in()
            log(f"sign-in: {plan.auth['method'] or 'not read'}, {'the plan' if plan.auth['ok'] and plan.auth['checked'] else 'not checked' if not plan.auth['checked'] else 'NOT the plan'}")
        except PlanError as e:
            log("sign-in: " + str(e)[:160])
    threading.Thread(target=first_look, daemon=True).start()
    listeners = Listeners(make_handler(conf["token"], plan), int(conf["port"]), log)
    try:
        listeners.want(["127.0.0.1"])
    except OSError as e:
        log(f"not started: {e}")      # most likely it is already running
        return 1
    (folder / "claude-plan.pid").write_text(str(os.getpid()), encoding="utf-8")
    log(f"started, pid {os.getpid()}, Claude Code {'found' if plan.exe() else 'NOT found'}")
    last_link = ""
    try:
        while True:
            ip = lan_ip()
            listeners.want(["127.0.0.1"] + ([ip] if ip else []))
            link = ensure_phone_link(str(conf.get("serial") or N30_SERIAL), int(conf["port"]))
            if link != last_link:
                log(f"cable link to the N30: {link}")
                last_link = link
            time.sleep(LINK_EVERY_S)
    except KeyboardInterrupt:
        return 0


def running_pid(folder: Path) -> int | None:
    try:
        pid = int((folder / "claude-plan.pid").read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None
    conf = load_conf(folder)
    try:
        with socket.create_connection(("127.0.0.1", int(conf["port"])), timeout=1):
            return pid
    except OSError:
        return None


def ask_self(path: str, conf: dict) -> dict | None:
    """A signed GET to the running service on this laptop."""
    import urllib.request
    at, nonce = str(int(time.time())), secrets.token_urlsafe(18)
    req = urllib.request.Request(f"http://127.0.0.1:{int(conf['port'])}{path}", headers={
        "X-Geegee-Time": at, "X-Geegee-Nonce": nonce, "X-Geegee-Sign": request_sign(conf["token"], "GET", path, at, nonce, b"")})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read())
    except (OSError, ValueError):
        return None


def main(argv: list[str]) -> int:
    folder = root()
    if "--serve" in argv:
        return serve()
    conf = load_conf(folder)
    if "--status" in argv:
        st = ask_self("/v1/status", conf) if running_pid(folder) else None
        if st is None:
            print("not running")
            return 1
        print(json.dumps({k: st.get(k) for k in ("ready", "installed", "sign_in", "plan_used", "resting_s", "today", "loaded", "line")}, indent=2))
        return 0
    if "--stop" in argv:
        pid = running_pid(folder)
        if pid is None:
            print("not running")
            return 0
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, creationflags=NO_WINDOW)
        else:
            os.kill(pid, 15)
        print("stopped")
        return 0
    if "--link" in argv:
        i = argv.index("--link")
        if i + 1 >= len(argv):
            print("--link needs a file to write")
            return 2
        addresses = [a for a in [lan_ip()] if a]
        key = conf["token"] + "@" + ",".join(f"{a}:{int(conf['port'])}" for a in (addresses or ["127.0.0.1"]))
        Path(argv[i + 1]).write_text(json.dumps({"key": key}), encoding="utf-8")
        print("link written for " + (", ".join(addresses) if addresses else "the cable only") + f", port {int(conf['port'])}")
        return 0
    print(__doc__.split("\n\n")[-1])
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
