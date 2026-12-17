"""Swarm split, layer 9: model adapters (docs/SWARM_SPLIT_DESIGN.md section 10).

One small interface for every "model" a split job can use, so the planner, scheduler and checker never care
what sits behind a worker id:

    adapter.complete(prompt, max_tokens=300, json_schema=None, timeout_s=90, system="") -> contract.result(...)

The adapters:
    OpenAICompat  any OpenAI-style /chat/completions server: the phones' llama-server (P1..P8 on
                  127.0.0.1:18091-18098), Groq's free tier and other relays. Counts requests per model per day
                  and stops at the daily cap; a 429 pauses it.
    ClaudeApi     Claude through the laptop's claudeapi module (cfg's dev credit, cost "paid_dev"): test loops and
                  dev tasks only. The module keeps the key and the spend ledger; this adapter never sees a key.
    ClaudeCli     Claude on cfg's own plan through a hidden `claude -p`, with helm.py's safety flags (no API key,
                  no tools, no connectors, no saved session, empty working folder, no console window).
    LaptopGate    the laptop model (L1), only through the laptop app (:8770), never its llama-server (:8091).
    Code          code-able steps: split/codeops.py's run(op, args). Free and exact.
    Fake          for tests; records every call.
    Chain         tries its members in order; a member that runs out (Exhausted) is skipped until its quota
                  comes back. This is how "free Groq until it runs out, then Claude Haiku" works.

Privacy: every adapter whose text leaves the laptop, or reaches a phone, calls the privacy guard right before
sending (privacy.gate, or a small email/phone screen when privacy.py can't be imported). A hit raises Refused
and nothing is sent (AGENTS.md rule 3).

load(path, profile) builds the adapters named in split/adapters.json. Standard library only.
"""
from __future__ import annotations

import datetime as _dt
import importlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

from . import contract
from . import models as _models

HERE = Path(__file__).resolve().parent
DEFAULT_CONFIG = HERE / "adapters.json"
NO_WINDOW = 0x08000000 if os.name == "nt" else 0          # CREATE_NO_WINDOW
COSTS = ("free_local", "free_cloud", "plan_capped", "paid_dev", "paid")
# paid_dev: cfg's Claude API development credit. Allowed in the test loop and dev tasks; refused for real requests
# unless cfg picks it (ClaudeApi(dev_ok=True), a profile with "purpose": "test", or GEEG_PAID_DEV=1).
ROLES = ("step", "plan", "check", "merge")
LAPTOP_MODEL_PORT = 8091            # the laptop 9B's own llama-server: refused for every adapter (only :8770 may call it)
TOOLS_MARK = "PHONE TOOLS"          # split/casectx.py's tools block: a system text with it gives the model the phone's tools
THINK_ROOM = 2000                   # extra max_tokens for a model whose thinking is always on (it counts as output)
_LOCK = threading.Lock()


def root() -> Path:
    return Path(os.environ.get("GEEG_ROOT", r"C:\Geeg"))


def today() -> str:
    return time.strftime("%Y-%m-%d")


def end_of_day() -> float:
    """Local midnight tonight, as a timestamp: daily quotas come back then."""
    tomorrow = _dt.date.today() + _dt.timedelta(days=1)
    return time.mktime(tomorrow.timetuple())


# ---------- errors ----------
class AdapterError(RuntimeError):
    """The model could not answer this time (down, bad reply, timeout). A Chain tries its next member."""


class Exhausted(AdapterError):
    """A quota is used up: daily cap, HTTP 429, or Claude's usage limit. `until` is when to try again. `reason`:
    "quota" (a free tier's daily cap), "rate_limited" (back off, try again soon) or "credit_out" (the Claude API credit
    or the claudeapi ledger's cap is spent)."""

    def __init__(self, msg: str, until: float | None = None, reason: str = "quota"):
        super().__init__(msg)
        self.until = until if until is not None else end_of_day()
        self.reason = reason


# ---------- privacy guard ----------
def _load_privacy():
    try:
        return importlib.import_module("privacy")
    except ImportError:
        parent = str(HERE.parent)
        if parent not in sys.path:
            sys.path.append(parent)
        try:
            return importlib.import_module("privacy")
        except Exception:
            return None
    except Exception:
        return None


_privacy = _load_privacy()
if _privacy is not None:
    Refused = _privacy.Refused
else:
    class Refused(ValueError):  # type: ignore[no-redef]
        """Personal text found: nothing was sent."""

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_PHONE = re.compile(r"(?<!\d)(?:\+?\d[\d ().-]{7,}\d)(?!\d)")


def fallback_guard(payload, route: str = "split", worker: str | None = None):
    """Used only when privacy.py can't be imported: still refuses obvious emails and phone numbers."""
    text = json.dumps(payload, ensure_ascii=False)
    if _EMAIL.search(text) or _PHONE.search(text):
        raise Refused(f"{route}: refused for {worker or 'worker'} (email or phone number)")
    return payload


default_guard = _privacy.gate if _privacy is not None else fallback_guard


# ---------- the interface ----------
class Adapter:
    """Base class. Subclasses implement _complete(); complete() adds the guard and the stand-in note."""
    phone = False

    def __init__(self, id: str, *, family: str = "", cost: str = "free_local", leaves_home: bool = False,
                 roles=("step", "check"), size_b: float = 0.0, simulated: bool = False, guard=None,
                 caps: dict | None = None, stand_in_for: str = ""):
        if cost not in COSTS:
            raise ValueError(f"{id}: cost {cost!r} not one of {COSTS}")
        self.id, self.family, self.cost, self.leaves_home = id, family, cost, bool(leaves_home)
        self.roles, self.size_b = set(roles), float(size_b)
        self._simulated, self.stand_in_for = bool(simulated), stand_in_for
        self.guard = guard or default_guard
        self._caps = {"ctx": 4096, "json_schema": False, "grammar": False, "max_tokens": 2000, "thinking": False,
                      **(caps or {})}

    @property
    def simulated(self) -> bool:
        return self._simulated

    @property
    def quota_key(self) -> str:
        """What runs out together (Chain remembers exhausted members by this)."""
        return self.id

    @property
    def guarded(self) -> bool:
        return self.leaves_home or self.phone

    def caps(self) -> dict:
        return dict(self._caps)

    def health(self) -> dict:
        return {"id": self.id, "online": None, "simulated": self.simulated}

    def check(self, prompt: str, system: str) -> None:
        """The privacy guard, right before sending. Raises Refused."""
        if self.guarded:
            self.guard({"system": system, "prompt": prompt}, route="split", worker=self.id)

    def system_for(self, system: str) -> str:
        """A stand-in for a small local model is told to answer like one (laptop_app.SIM_SYSTEM in spirit)."""
        if self.simulated and 0 < self.size_b <= 9:
            # a case run with the phone's tools (casectx) gives them in the system text: then "no tools" would be false
            how = ("with no web of your own and no thinking aloud; the phone tools below are yours"
                   if TOOLS_MARK in (system or "") else "with no tools, no web and no thinking aloud")
            note = (f"You are standing in for a small local {self.size_b:g}-billion-parameter model in a test. Answer "
                    f"the way such a model would: plainly and briefly, {how}.")
            return (note + "\n\n" + system).strip()
        return system

    def complete(self, prompt: str, *, max_tokens: int = 300, json_schema: dict | None = None, timeout_s: float = 90,
                 system: str = "") -> dict:
        system = self.system_for(system)
        self.check(prompt, system)
        return self._complete(prompt, max_tokens=max_tokens, json_schema=json_schema, timeout_s=timeout_s, system=system)

    def _complete(self, prompt, *, max_tokens, json_schema, timeout_s, system) -> dict:
        raise NotImplementedError

    def result(self, text: str, **kw) -> dict:
        return contract.result(text, by=self.id, simulated=self.simulated, cost=self.cost, **kw)

    def __repr__(self):
        return f"<{type(self).__name__} {self.id}>"


# ---------- daily request counts (shared by every adapter using the same usage file) ----------
class Usage:
    """{"day": "2026-12-16", "models": {"<host>:<model>": {"n": 12, "pause_until": 0, "remaining": null}}}"""

    def __init__(self, path: str | Path | None):
        self.path = Path(path) if path else None
        self.mem: dict = {}

    def _read(self) -> dict:
        d = self.mem
        if self.path is not None:
            try:
                d = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                d = {}
        if not isinstance(d, dict) or d.get("day") != today():
            d = {"day": today(), "models": {}}
        return d

    def _write(self, d: dict) -> None:
        self.mem = d
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(d, indent=1), encoding="utf-8")

    def get(self, key: str) -> dict:
        with _LOCK:
            return dict(self._read()["models"].get(key) or {})

    def take(self, key: str, cap: int | None) -> bool:
        """Count one request unless today's cap is reached; check and count in one step (threads share a model)."""
        with _LOCK:
            d = self._read()
            m = d["models"].setdefault(key, {"n": 0})
            if cap is not None and int(m.get("n", 0)) >= cap:
                return False
            m["n"] = int(m.get("n", 0)) + 1
            self._write(d)
            return True

    def update(self, key: str, **changes) -> dict:
        with _LOCK:
            d = self._read()
            m = d["models"].setdefault(key, {"n": 0})
            for k, v in changes.items():
                m[k] = m.get("n", 0) + v if k == "n" else v
            self._write(d)
            return dict(m)


# ---------- OpenAI-compatible servers ----------
def read_key(keys_path: str | Path | None, key_name: str) -> str | None:
    """A key from keys.json: top-level {"groq": "..."} or {"groq": {"key": ...}}, or relay.py's providers list."""
    path = Path(keys_path or os.environ.get("GEEG_KEYS") or root() / "keys.json")
    try:
        k = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    v = k.get(key_name) if isinstance(k, dict) else None
    if isinstance(v, dict):
        v = v.get("key")
    if isinstance(v, str) and v:
        return v
    for p in (k.get("providers") or []) if isinstance(k, dict) else []:
        if isinstance(p, dict) and key_name.lower() in (str(p.get("id", "")).lower(), str(p.get("label", "")).lower()):
            return p.get("key") or None
    return None


def _header(headers, name: str):
    try:
        return headers.get(name) if headers is not None else None
    except AttributeError:
        return None


def _int(v) -> int:
    """A token count from a model reply; junk (None, text, lists) counts as 0."""
    try:
        return max(0, int(v))
    except (TypeError, ValueError):
        return 0


def _strip_think(text: str) -> str:
    return re.sub(r"(?s)<think>.*?</think>", "", text or "").strip()


class OpenAICompat(Adapter):
    """POST {url}/chat/completions. url ends at the API root, e.g. http://127.0.0.1:18091/v1."""

    def __init__(self, id: str, url: str, model: str, *, key: str | None = None, key_name: str | None = None,
                 keys_path=None, family: str = "", cost: str = "free_local", leaves_home: bool = False,
                 daily_cap: int | None = None, usage_path=None, extra: dict | None = None, headroom: int = 0,
                 opener=urllib.request.urlopen, phone: bool = False, **kw):
        if urlparse(url).port == LAPTOP_MODEL_PORT:
            raise ValueError(f"{id}: the laptop model goes through the laptop app (:8770), never its llama-server")
        kw.setdefault("caps", {"json_schema": True})
        super().__init__(id, family=family, cost=cost, leaves_home=leaves_home, **kw)
        self.url, self.model = url.rstrip("/"), model
        self._key, self.key_name, self.keys_path = key, key_name, keys_path
        self.daily_cap, self.usage = daily_cap, Usage(usage_path)
        self.extra, self.headroom, self.opener, self.phone = dict(extra or {}), int(headroom), opener, phone

    @property
    def quota_key(self) -> str:
        return f"{urlparse(self.url).netloc}:{self.model}"

    def key(self) -> str | None:
        if self._key:
            return self._key
        return read_key(self.keys_path, self.key_name) if self.key_name else None

    def left(self) -> int | None:
        """Requests left today by our count and the provider's own header (None: no cap known)."""
        u = self.usage.get(self.quota_key)
        n = None if self.daily_cap is None else self.daily_cap - int(u.get("n", 0))
        rem = u.get("remaining")
        if isinstance(rem, int):
            n = rem if n is None else min(n, rem)
        return None if n is None else max(0, n)

    def health(self) -> dict:
        u = self.usage.get(self.quota_key)
        h = {**super().health(), "model": self.model, "left": self.left(),
             "paused_s": max(0, round(float(u.get("pause_until") or 0) - time.time()))}
        if not self.leaves_home:
            try:
                with self.opener(self.url.rsplit("/v1", 1)[0] + "/health", timeout=3) as r:
                    h["online"] = 200 <= getattr(r, "status", 200) < 300
            except (OSError, ValueError):
                h["online"] = False
        return h

    def body(self, prompt: str, max_tokens: int, json_schema: dict | None, system: str) -> dict:
        msgs = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
        b = {"model": self.model, "messages": msgs, "max_tokens": int(max_tokens) + self.headroom, "temperature": 0.2}
        lean = self.phone and os.environ.get("GEEG_SPLIT_PHONE_LEAN") == "1"
        if json_schema is not None and (self._caps.get("json_schema") or lean):
            # lean phones (speed research Part 2 item 6): llama-server turns the schema into a grammar, so a typed
            # step can't come back unparseable
            b["response_format"] = {"type": "json_schema", "json_schema": {"name": "answer", "schema": json_schema}}
        if lean:
            # items 1 and 8: a phone step never thinks unless asked, and keeps its prompt cache
            b["chat_template_kwargs"] = {"enable_thinking": False}
            b["cache_prompt"] = True
        b.update(self.extra)
        return b

    def ready_or_raise(self) -> None:
        u = self.usage.get(self.quota_key)
        pause = float(u.get("pause_until") or 0)
        if time.time() < pause:
            raise Exhausted(f"{self.id}: {self.model} said its limit is reached; paused", until=pause)
        if self.left() == 0:
            raise Exhausted(f"{self.id}: today's {self.daily_cap} requests for {self.model} are used up")

    def _note_headers(self, headers, limited: bool) -> None:
        rem = _header(headers, "x-ratelimit-remaining-requests")
        try:
            if rem is not None:
                self.usage.update(self.quota_key, remaining=int(float(rem)))
        except ValueError:
            pass
        if limited:
            try:
                wait = float(_header(headers, "retry-after") or 0)
            except ValueError:
                wait = 0
            self.usage.update(self.quota_key, pause_until=time.time() + (wait if wait > 0 else 900))

    def _complete(self, prompt, *, max_tokens, json_schema, timeout_s, system) -> dict:
        self.ready_or_raise()
        key = self.key()
        if self.key_name and not key:
            raise AdapterError(f"{self.id}: no key '{self.key_name}' in keys.json")
        headers = {"Content-Type": "application/json", "User-Agent": "geeg-laptop"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        data = json.dumps(self.body(prompt, max_tokens, json_schema, system)).encode()
        req = urllib.request.Request(self.url + "/chat/completions", data=data, method="POST", headers=headers)
        if self.daily_cap is not None and not self.usage.take(self.quota_key, self.daily_cap):
            raise Exhausted(f"{self.id}: today's {self.daily_cap} requests for {self.model} are used up")
        t0 = time.monotonic()
        try:
            with self.opener(req, timeout=timeout_s) as r:
                self._note_headers(getattr(r, "headers", None), False)
                reply = json.loads(r.read())
        except urllib.error.HTTPError as e:
            self._note_headers(e.headers, e.code == 429)
            if e.code == 429:
                raise Exhausted(f"{self.id}: {self.model} rate limit (429)",
                                until=float(self.usage.get(self.quota_key).get("pause_until") or 0)) from e
            raise AdapterError(f"{self.id}: HTTP {e.code}") from e
        except (OSError, ValueError) as e:
            raise AdapterError(f"{self.id}: {str(e)[:160]}") from e
        return self.parse(reply, time.monotonic() - t0)

    def parse(self, reply: dict, seconds: float) -> dict:
        try:
            ch = reply["choices"][0]
            text = _strip_think(ch["message"].get("content") or "")
        except (KeyError, IndexError, TypeError, AttributeError) as e:
            raise AdapterError(f"{self.id}: reply without choices") from e
        u = reply.get("usage") if isinstance(reply.get("usage"), dict) else {}
        return self.result(text, model=str(reply.get("model") or self.model), finish=str(ch.get("finish_reason") or "stop"),
                           tokens_in=_int(u.get("prompt_tokens")), tokens_out=_int(u.get("completion_tokens")),
                           seconds=seconds)


# ---------- the laptop model, through the laptop app only ----------
def l1_off() -> bool:
    """laptop_app.l1_off(): GEEG_L1_OFF=1/0 wins, else whether <GEEG_ROOT>/l1.off exists."""
    if os.environ.get("GEEG_L1_OFF") in ("0", "1"):
        return os.environ["GEEG_L1_OFF"] == "1"
    return (root() / "l1.off").exists()


class LaptopGate(OpenAICompat):
    """L1 through the laptop app's /v1/chat/completions. The model name geeg-CODE_OR_BUILD needs 9B, so only the
    laptop model qualifies (phones are 2-4B). While l1.off exists the app answers with its stand-in: simulated."""

    def __init__(self, id: str = "L1", url: str = "http://127.0.0.1:8770", *, model: str = "geeg-CODE_OR_BUILD",
                 key_name: str | None = "laptop", **kw):
        if urlparse(url).port == LAPTOP_MODEL_PORT:
            raise ValueError("L1 goes through the laptop app (:8770), never its llama-server")
        kw.setdefault("family", "qwen")
        kw.setdefault("roles", ("step", "plan", "merge", "check"))
        kw.setdefault("size_b", 9)
        super().__init__(id, url.rstrip("/") + "/v1", model, key_name=key_name, **kw)

    @property
    def guarded(self) -> bool:
        return True      # the app may hand a geeg-<kind> request to a worker phone

    def key(self) -> str | None:
        return self._key or os.environ.get("GEEG_SWARM_TOKEN") or super().key()

    @property
    def simulated(self) -> bool:
        return self._simulated or l1_off()


# ---------- Claude on cfg's plan ----------
CLAUDE_FLAGS = ["--output-format", "json", "--max-turns", "1", "--tools", "", "--disallowedTools", "mcp__*",
                "--strict-mcp-config", "--setting-sources", "", "--disable-slash-commands", "--no-session-persistence"]
STRIP_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_USE_BEDROCK",
             "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY")
PLAN_AUTH = ("claude.ai", "oauth_token")
AUTH_EVERY_S = 3 * 3600
LIMIT_TEXT = re.compile(r"(?i)usage limit|rate.?limit|limit reached|out of (extra )?usage|hit your limit|"
                        r"too many requests|\b429\b")      # not "overloaded": that passes in minutes, not a quota


def find_claude() -> str | None:
    """helm.py's lookup: GEEG_HELM_CMD, PATH, then ~/.local/bin. Never a .cmd/.bat shim (cmd.exe parses arguments)."""
    found = os.environ.get("GEEG_HELM_CMD") or shutil.which("claude")
    if not found:
        home = Path.home() / ".local" / "bin" / ("claude.exe" if os.name == "nt" else "claude")
        found = str(home) if home.is_file() else None
    return None if found and found.lower().endswith((".cmd", ".bat")) else found


class ClaudeCli(Adapter):
    """A hidden `claude -p --model <model>` on cfg's plan. Prompt on stdin, system text in a temp file."""

    def __init__(self, id: str, model: str = "haiku", *, family: str = "claude", cost: str = "plan_capped",
                 runner=subprocess.run, exe: str | None = None, check_sign_in: bool = True, **kw):
        kw.setdefault("roles", ("step", "check"))
        super().__init__(id, family=family, cost=cost, leaves_home=True, **kw)
        self.model, self.runner, self.exe = model, runner, exe
        self.check_sign_in, self.auth_at, self.auth_ok = check_sign_in, 0.0, False

    @property
    def quota_key(self) -> str:
        return f"claude:{self.model}"

    @staticmethod
    def env() -> dict:
        return {k: v for k, v in os.environ.items() if k not in STRIP_ENV}

    def argv(self, system_file: str = "") -> list[str]:
        exe = self.exe or find_claude()
        if not exe:
            raise AdapterError(f"{self.id}: the claude command was not found")
        return [exe, "-p", "--model", self.model, *CLAUDE_FLAGS] + (["--system-prompt-file", system_file] if system_file else [])

    def run(self, argv: list[str], stdin: str, timeout_s: float, cwd: str):
        try:
            return self.runner(argv, input=stdin, capture_output=True, text=True, encoding="utf-8", errors="replace",
                               timeout=timeout_s, cwd=cwd, env=self.env(), creationflags=NO_WINDOW)
        except subprocess.TimeoutExpired as e:
            raise AdapterError(f"{self.id}: claude took longer than {timeout_s:g} s") from e
        except OSError as e:
            raise AdapterError(f"{self.id}: could not start claude: {e}") from e

    def sign_in(self, cwd: str) -> None:
        """Every few hours: only the plan sign-in is allowed, so nothing is ever billed elsewhere unseen."""
        if not self.check_sign_in or (self.auth_ok and time.time() - self.auth_at < AUTH_EVERY_S):
            return
        p = self.run([self.argv()[0], "auth", "status", "--json"], "", 20, cwd)
        try:
            st = json.loads(p.stdout or "{}")
        except ValueError:
            st = {}
        if isinstance(st, dict) and "loggedIn" in st:
            method = str(st.get("authMethod") or "")
            if not (st.get("loggedIn") and method in PLAN_AUTH):
                raise AdapterError(f"{self.id}: claude is not signed in with the plan ({method or 'signed out'})")
        self.auth_ok, self.auth_at = True, time.time()

    def _complete(self, prompt, *, max_tokens, json_schema, timeout_s, system) -> dict:
        if json_schema is not None:
            system = (system + "\n\nReply with only JSON matching this schema: " + json.dumps(json_schema)).strip()
        system = (system + f"\n\nKeep the answer under {int(max_tokens)} tokens.").strip()
        t0 = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="geeg-split-") as cwd:      # empty: no project files or instructions
            self.sign_in(cwd)
            fd, sysfile = tempfile.mkstemp(prefix="geeg-sys-", suffix=".txt")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(system[:200000])
                p = self.run(self.argv(sysfile), prompt, timeout_s, cwd)
            finally:
                try:
                    os.remove(sysfile)
                except OSError:
                    pass
        return self.parse(p, time.monotonic() - t0)

    def parse(self, p, seconds: float) -> dict:
        out, err = p.stdout or "", p.stderr or ""
        try:
            data = json.loads(out)
        except ValueError:
            data = None
        if isinstance(data, list):      # some versions print every event: the last "result" is the answer
            data = next((e for e in reversed(data) if isinstance(e, dict) and e.get("type") == "result"), None)
        if not isinstance(data, dict):
            why = (err or out or f"exit {p.returncode}").strip()[:300]
            raise (Exhausted if LIMIT_TEXT.search(why) else AdapterError)(f"{self.id}: {why}")
        text = str(data.get("result") or "").strip()
        if data.get("is_error") or p.returncode:
            why = (text or str(data.get("subtype") or "") or err).strip()[:300]
            raise (Exhausted if LIMIT_TEXT.search(why + " " + err) else AdapterError)(f"{self.id}: {why}")
        u = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        tin = sum(_int(u.get(k)) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
        return self.result(text, model=self.model, finish="stop", tokens_in=tin, tokens_out=_int(u.get("output_tokens")),
                           seconds=seconds)


# ---------- Claude through the API (cfg's dev credit) ----------
class PaidDevRefused(AdapterError):
    """A paid_dev adapter was asked outside a test loop or dev task, and cfg did not pick it."""


def load_claudeapi():
    """The laptop's claudeapi module (imported lazily: it may not be installed). Raises AdapterError if absent."""
    try:
        return importlib.import_module("claudeapi")
    except ImportError:
        parent = str(HERE.parent)
        if parent not in sys.path:
            sys.path.append(parent)
        try:
            return importlib.import_module("claudeapi")
        except ImportError as e:
            raise AdapterError("the claudeapi module is not installed on this laptop (laptop/swarm/claudeapi.py); "
                               "Claude API adapters can't run") from e


def _is(e: BaseException, api, name: str) -> bool:
    cls = getattr(api, name, None)
    return (isinstance(cls, type) and isinstance(e, cls)) or type(e).__name__ == name


STOP_REASONS = {"end_turn": "stop", "stop_sequence": "stop", "max_tokens": "length", "refusal": "refusal"}


class ClaudeApi(Adapter):
    """Claude via claudeapi.complete() (the real signature: complete(prompt, *, model, system, max_tokens,
    json_schema, effort, cache_system, timeout_s, tag)). Counts as cost "paid_dev"; leaves home, so the privacy
    guard runs first. We set no spending cap of our own: claudeapi keeps the key and the ledger.
    BudgetExhausted (credit or ledger cap) -> Exhausted(reason "credit_out", until midnight) and RateLimited ->
    Exhausted(reason "rate_limited", 15 min), so a Chain falls through to its next member. A refusal comes back as
    finish "refusal" (empty text), never as an error."""

    def __init__(self, id: str, model: str = "claude-haiku-5-5", *, effort: str | None = "low", tag: str = "split-loop",
                 api=None, dev_ok: bool = False, cache_system: bool = True, family: str = "claude",
                 cost: str = "paid_dev", **kw):
        kw.setdefault("roles", ("step", "check"))
        kw.setdefault("caps", {"ctx": 200000, "json_schema": True, "max_tokens": 8000})
        super().__init__(id, family=family, cost=cost, leaves_home=True, **kw)
        self.model, self.tag, self.api = model, tag, api
        self.effort = _models.effort_for(model, effort)
        self.dev_ok, self.cache_system = bool(dev_ok), cache_system

    @property
    def quota_key(self) -> str:
        return f"claudeapi:{self.model}"

    def allowed(self) -> bool:
        return self.cost != "paid_dev" or self.dev_ok or os.environ.get("GEEG_PAID_DEV") == "1"

    def room(self, max_tokens) -> int:
        """max_tokens to send: a model whose thinking is always on (Fable 5.2, Opus 5.5) spends output tokens on
        thinking first, so a small budget (a 400-token merge, a 20-token pick) came back cut or empty; it gets
        THINK_ROOM more."""
        n = int(max_tokens)
        return n + THINK_ROOM if (_models.MODELS.get(self.model) or {}).get("thinking") == "always" else n

    def module(self):
        if self.api is None:
            self.api = load_claudeapi()
        return self.api

    def health(self) -> dict:
        h = {**super().health(), "model": self.model, "allowed": self.allowed()}
        try:
            room = self.module().remaining(self.tag)
            room = room if isinstance(room, dict) else {"total": float(room)}
            h["remaining_usd"] = {k: float(v) for k, v in room.items()}
            h["online"] = all(v > 0 for v in h["remaining_usd"].values())
        except Exception:                               # noqa: BLE001 - absent module or ledger: just offline
            h["online"] = False
        return h

    def complete(self, prompt: str, *, max_tokens: int = 300, json_schema: dict | None = None, timeout_s: float = 90,
                 system: str = "") -> dict:
        if not self.allowed():
            raise PaidDevRefused(f"{self.id}: {self.model} uses cfg's API dev credit; only test loops and dev tasks "
                                 "may use it unless cfg picks it")
        return super().complete(prompt, max_tokens=max_tokens, json_schema=json_schema, timeout_s=timeout_s,
                                system=system)

    def _complete(self, prompt, *, max_tokens, json_schema, timeout_s, system) -> dict:
        api = self.module()
        t0 = time.monotonic()
        try:
            r = api.complete(prompt, model=self.model, system=system, max_tokens=self.room(max_tokens),
                             json_schema=json_schema, effort=self.effort, cache_system=self.cache_system,
                             timeout_s=timeout_s, tag=self.tag)
        except Exception as e:                          # noqa: BLE001 - mapped below
            if _is(e, api, "BudgetExhausted"):
                raise Exhausted(f"{self.id}: Claude API credit_out ({str(e)[:120]})", reason="credit_out") from e
            if _is(e, api, "RateLimited"):
                raise Exhausted(f"{self.id}: Claude API rate limit", until=time.time() + 900,
                                reason="rate_limited") from e
            raise AdapterError(f"{self.id}: {type(e).__name__}: {str(e)[:200]}") from e
        if not isinstance(r, dict):
            raise AdapterError(f"{self.id}: claudeapi returned {type(r).__name__}")
        tin = _int(r.get("tokens_in")) + _int(r.get("cache_read")) + _int(r.get("cache_write"))
        stop = str(r.get("stop_reason") or "end_turn")
        out = self.result(str(r.get("text") or "").strip(), model=str(r.get("model") or self.model),
                          finish=STOP_REASONS.get(stop, stop),
                          tokens_in=tin, tokens_out=_int(r.get("tokens_out")), seconds=time.monotonic() - t0)
        try:
            out["cost_usd"] = round(float(r.get("cost_usd") or 0.0), 6)
        except (TypeError, ValueError):
            out["cost_usd"] = 0.0
        return out


# ---------- code ----------
class Code(Adapter):
    """Code-able steps. complete() takes a JSON prompt {"op": ..., "args": {...}}; run(op, args) is the direct call."""

    def __init__(self, id: str = "code", run=None, **kw):
        kw.setdefault("family", "code")
        super().__init__(id, cost="free_local", leaves_home=False, **kw)
        self._run = run

    def runner(self):
        if self._run is None:
            try:
                self._run = importlib.import_module(__package__ + ".codeops").run
            except (ImportError, AttributeError) as e:
                raise AdapterError(f"{self.id}: split/codeops.py is not there yet") from e
        return self._run

    def run(self, op: str, args: dict | None = None) -> str:
        return str(self.runner()(op, dict(args or {})))

    def _complete(self, prompt, *, max_tokens, json_schema, timeout_s, system) -> dict:
        try:
            req = json.loads(prompt)
            op, args = req["op"], req.get("args") or {}
        except (ValueError, KeyError, TypeError) as e:
            raise AdapterError(f"{self.id}: prompt must be JSON {{\"op\", \"args\"}}") from e
        t0 = time.monotonic()
        try:
            text = self.run(op, args)
        except AdapterError:
            raise
        except Exception as e:
            raise AdapterError(f"{self.id}: {op} failed: {str(e)[:200]}") from e
        return self.result(text, model=f"code:{op}", seconds=time.monotonic() - t0)


# ---------- fake ----------
class Fake(Adapter):
    """answer: callable(prompt) -> str, or a list of strings used in turn (the last repeats). An exception (class
    or instance) in the list is raised instead, e.g. Exhausted to test a Chain."""

    def __init__(self, id: str, answer=None, *, family: str = "fake", **kw):
        super().__init__(id, family=family, **kw)
        self.answer = answer if answer is not None else (lambda p: "ok")
        self.calls: list[dict] = []

    def _complete(self, prompt, *, max_tokens, json_schema, timeout_s, system) -> dict:
        self.calls.append({"prompt": prompt, "system": system, "max_tokens": max_tokens, "json_schema": json_schema})
        if callable(self.answer):
            a = self.answer(prompt)
        else:
            a = self.answer[min(len(self.calls), len(self.answer)) - 1]
        if isinstance(a, BaseException) or (isinstance(a, type) and issubclass(a, BaseException)):
            raise a
        return self.result(str(a), model="fake", tokens_in=len(prompt.split()), tokens_out=len(str(a).split()))


# ---------- chain ----------
class Chain(Adapter):
    """Members in order. Exhausted: that member's quota is skipped until it comes back (saved in state_path, shared
    by every chain using the same file). Other errors: the next member answers this call only. Refused: raised."""

    def __init__(self, id: str, adapters: list[Adapter], *, family: str | None = None, state_path=None, **kw):
        if not adapters:
            raise ValueError(f"{id}: a chain needs members")
        kw.setdefault("roles", set().union(*(a.roles for a in adapters)))
        kw.setdefault("size_b", adapters[0].size_b)
        super().__init__(id, family=family or adapters[0].family, cost=adapters[0].cost,
                         leaves_home=any(a.leaves_home for a in adapters), **kw)
        self.members, self.fixed_family = list(adapters), family
        self.state = Usage(state_path)

    @property
    def simulated(self) -> bool:
        return self._simulated or any(a.simulated for a in self.members)

    def exhausted(self, a: Adapter) -> bool:
        return time.time() < float(self.state.get(a.quota_key).get("until") or 0)

    def current(self) -> Adapter | None:
        return next((a for a in self.members if not self.exhausted(a)), None)

    def mark(self, a: Adapter, until: float) -> None:
        self.state.update(a.quota_key, until=until)

    @property
    def family_now(self) -> str:
        """The family of the member that would answer now ("other family" checks should use this)."""
        cur = self.current()
        return self.fixed_family or (cur.family if cur else self.family)

    def caps(self) -> dict:
        cur = self.current() or self.members[-1]
        return cur.caps()

    def health(self) -> dict:
        cur = self.current()
        return {"id": self.id, "online": cur is not None, "simulated": self.simulated, "member": cur.id if cur else None,
                "exhausted": [a.id for a in self.members if self.exhausted(a)]}

    def complete(self, prompt: str, *, max_tokens: int = 300, json_schema: dict | None = None, timeout_s: float = 90,
                 system: str = "") -> dict:
        errors, all_exhausted = [], True
        for a in self.members:
            if self.exhausted(a):
                errors.append(f"{a.id}: exhausted")
                continue
            try:
                r = a.complete(prompt, max_tokens=max_tokens, json_schema=json_schema, timeout_s=timeout_s, system=system)
            except Exhausted as e:
                self.mark(a, e.until)
                errors.append(str(e))
                continue
            except Refused:
                raise
            except AdapterError as e:
                all_exhausted = False
                errors.append(str(e))
                continue
            r["simulated"] = bool(r["simulated"] or self.simulated)
            return r
        raise (Exhausted if all_exhausted else AdapterError)(f"{self.id}: no member could answer: " + "; ".join(errors))


# ---------- config ----------
def _expand(v):
    if isinstance(v, str):
        return v.replace("{root}", str(root())).replace("{keys}", os.environ.get("GEEG_KEYS") or str(root() / "keys.json"))
    return v


COMMON = ("family", "cost", "roles", "size_b", "simulated", "caps", "stand_in_for")


def _common(e: dict) -> dict:
    return {k: (set(e[k]) if k == "roles" else e[k]) for k in COMMON if k in e}


def build(e: dict, templates: dict | None = None, *, opener=None, runner=None, chain_state=None, api=None,
          dev_ok: bool = False) -> Adapter:
    """One adapter from a config entry. {"use": "<template>"} merges a template under the entry. api: a claudeapi
    stand-in for "claude_api" entries (default: the real module, imported on first use). dev_ok: the profile is a
    test or dev profile, so paid_dev adapters may run."""
    templates = templates or {}
    if "use" in e:
        e = {**templates[e["use"]], **{k: v for k, v in e.items() if k != "use"}}
    e = {k: _expand(v) for k, v in e.items()}
    t, c = e.get("type"), _common(e)
    net = {"opener": opener} if opener else {}
    if t in ("phone_llama", "groq", "relay", "openai"):
        defaults = {"phone_llama": ("free_local", False), "groq": ("free_cloud", True)}.get(t, ("free_cloud", True))
        c.setdefault("cost", defaults[0])
        return OpenAICompat(e["id"], e["url"], e.get("model", "local"), key_name=e.get("key_name"),
                            keys_path=e.get("keys_path"), leaves_home=e.get("leaves_home", defaults[1]),
                            daily_cap=e.get("daily_cap"), usage_path=e.get("usage_path"), extra=e.get("extra"),
                            headroom=e.get("headroom", 0), phone=t == "phone_llama", **net, **c)
    if t == "laptop_gate":
        return LaptopGate(e["id"], e.get("url", "http://127.0.0.1:8770"), model=e.get("model", "geeg-CODE_OR_BUILD"),
                          **net, **c)
    if t in ("helm", "claude_cli"):
        return ClaudeCli(e["id"], e.get("model", "haiku"), exe=e.get("exe"), **({"runner": runner} if runner else {}), **c)
    if t == "claude_api":
        return ClaudeApi(e["id"], e.get("model", "claude-haiku-5-5"), effort=e.get("effort", "low"),
                         tag=e.get("tag", "split-loop"), api=api, dev_ok=bool(e.get("dev_ok", dev_ok)),
                         cache_system=e.get("cache_system", True), **c)
    if t == "code":
        return Code(e["id"], **c)
    if t == "chain":
        members = []
        for i, m in enumerate(e["members"]):
            m = {**templates.get(m.get("use"), {}), **m}
            m.setdefault("id", f"{e['id']}/{m.get('label') or m.get('use') or i}")
            for k in ("size_b", "simulated"):
                if k in e:
                    m.setdefault(k, e[k])
            members.append(build(m, templates, opener=opener, runner=runner, api=api, dev_ok=dev_ok))
        c.pop("cost", None)
        return Chain(e["id"], members, state_path=e.get("state_path") or chain_state, **c)
    raise ValueError(f"{e.get('id')}: unknown adapter type {t!r}")


def load(path=None, profile: str = "live", *, opener=None, runner=None, api=None) -> dict[str, Adapter]:
    """The adapters of one profile in adapters.json, by id. A profile with "purpose": "test" (or "dev") lets its
    paid_dev (Claude API) adapters run; any other profile keeps them refused unless cfg picks them."""
    cfg = json.loads(Path(path or DEFAULT_CONFIG).read_text(encoding="utf-8"))
    prof = cfg["profiles"][profile]
    templates = prof.get("templates") or {}
    state = _expand(prof.get("chain_state")) if prof.get("chain_state") else None
    dev_ok = prof.get("purpose") in ("test", "dev")
    out = {}
    for e in prof["adapters"]:
        a = build(e, templates, opener=opener, runner=runner, chain_state=state, api=api, dev_ok=dev_ok)
        out[a.id] = a
    return out
