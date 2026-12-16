"""Claude at the helm of the laptop app (cfg, 2026-12-16).

While switched on, Claude is the laptop's main brain: "Best available" chat and the N30's hand-offs go
to it first, and it can be picked by name in chat. cfg has no API credit and does not want the API, so
the app runs Claude on cfg's own Claude plan: it drives the Claude command line that is signed in on the
laptop (`claude -p`), hidden in the background, and cfg only ever sees Geeg. Local models stay the
fallback: when the command is missing, errors, or the plan's usage runs out, the request goes to the
laptop model or the swarm as before, and the helm rests a few minutes before it is tried again.

Rules for the child process: no API key in its environment (so it can only use the plan sign-in), no
tools of any kind (`--tools ""` for the built-in ones, `--disallowedTools mcp__*` and
`--strict-mcp-config` for connectors), no settings, skills or commands of the laptop's own Claude Code,
nothing saved as a Claude Code session, an empty working folder (no project instructions), no console
window. The system text goes in a temporary file, never on the command line. The sign-in is checked
every few hours (`claude auth status`): anything but the plan sign-in stops the helm, so it can never
bill somewhere else unseen. This file never reads the plan's sign-in token.

Auto-switch to the API key (cfg, 2026-12-16 17:54Z: "Yes, auto-switch"): when the plan's usage window passes the
hand-over share, or a run fails on the plan's usage limit, the helm moves to cfg's Anthropic API key instead of resting,
if C:\\Tools\\claude-api\\key.dat can be read. The key is decrypted for that one run and given only to that child
process's environment; nothing else changes (same flags, no tools). The helm stays on the key until the plan's window
resets (or HANDOVER_REST_S, when no reset time is known), then tries the plan again. Each run's cost goes into the
shared ledger (claudeapi, tag "helm"). Setting "api_fallback": false turns this off.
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
import re
import tokenlog
import cloud
import claudeapi

DEFAULT_MODEL = "claude-opus-5-5"
NO_WINDOW = 0x08000000 if os.name == "nt" else 0
REST_S = 600           # after a failure (usually the usage limit) wait this long before trying again
# One reply, nothing else. `{model}` is filled in. Override with GEEG_HELM_ARGS (a JSON list) if the CLI changes.
DEFAULT_ARGS = ["-p", "--model", "{model}", "--output-format", "stream-json", "--verbose",
                "--include-partial-messages", "--max-turns", "1", "--tools", "",
                "--disallowedTools", "mcp__*", "--strict-mcp-config", "--setting-sources", "",
                "--disable-slash-commands", "--no-session-persistence"]
# the child may only use the plan sign-in: no key, no other provider
STRIP_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_USE_BEDROCK",
             "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY")
PLAN_AUTH = ("claude.ai", "oauth_token")
AUTH_EVERY_S = 3 * 3600
EFFORTS = ("low", "medium", "high")
HANDOVER_AT = 0.85       # share of the plan's usage window at which Geeg steps back, so builds keep their share
HANDOVER_REST_S = 1800   # then look again after this long
LIMIT_WORDS = re.compile(r"usage limit|limit reached|rate limit|out of (usage|credits)|hit your limit|quota", re.I)
# Where Claude is and what it can do there. Without this it took the phone's persona at its word and
# offered alarms and Wi-Fi switches from the laptop.
WHERE = {
    "laptop": ("Where you are: you are Geeg's main brain, running on cfg's laptop inside the Geeg Laptop app. "
               "Here you think, explain, plan, write and answer in text. You have no tools in this chat: you cannot "
               "set alarms, change settings, call, text, open apps, play media or touch files yourself, on the laptop "
               "or the phone. Phone actions happen in the Geeg app on cfg's phone (the N30): if cfg asks for one "
               "here, say it has to be asked on the phone, and never say you did it."),
    "handoff": ("Where you are: cfg's phone (the N30) handed this request to the laptop because it needs more "
                "thinking. You are Geeg's brain on the laptop and you answer in text only. Any phone abilities "
                "described above belong to the Geeg app on the phone, which runs them itself: do not offer or claim "
                "to set alarms, change settings, call, text or open apps. The answer may be read aloud on the phone, "
                "so keep it short and plain."),
}


class HelmError(Exception):
    pass


def render(messages: list[dict], where: str = "") -> tuple[str, str]:
    """OpenAI-style messages -> (system text, one prompt). Earlier turns become a short transcript."""
    system = "\n\n".join([m["content"] for m in messages if m.get("role") == "system" and m.get("content")]
                         + ([WHERE[where]] if where in WHERE else []))
    turns = [m for m in messages if m.get("role") in ("user", "assistant") and m.get("content")]
    if not turns:
        return system, ""
    if len(turns) == 1:
        return system, turns[0]["content"]
    past = "\n\n".join(f"{'cfg' if m['role'] == 'user' else 'You'}: {m['content']}" for m in turns[:-1])
    return system, f"The conversation so far:\n\n{past}\n\nReply to cfg's new message:\n\n{turns[-1]['content']}"


class Helm:
    def __init__(self, settings=None, save=None, popen=subprocess.Popen, which=shutil.which, api_key=None):
        self._get = settings or (lambda: {})
        self._save = save or (lambda d: None)
        self.popen, self.which = popen, which
        self.rest_until = 0.0
        self.last_error = ""
        self.lock = threading.Lock()      # one request at a time: it is one plan's usage
        self.auth = {"at": 0.0, "method": "", "ok": True}
        self.loaded: dict = {}            # what the last run started with: tools, connectors, plugins (all should be 0)
        self.used = {"day": "", "turns": 0, "input": 0, "output": 0, "last": {}}     # what Geeg cost the plan today
        self.plan: dict = {}              # the plan's own usage window, as the command reports it: {"used", "resets_at", "status"}
        self.api_until = 0.0              # on the API key until then (auto-switch); 0 = on the plan
        self.api_why = ""
        self._api_key = api_key or (lambda: cloud._from_keydat("claude"))
        self.api_used = {"day": "", "turns": 0, "usd": 0.0}

    # ----- settings -----
    def conf(self) -> dict:
        d = {"on": False, "model": DEFAULT_MODEL, "handover_at": HANDOVER_AT, "api_fallback": True, **(self._get() or {})}
        return d

    def set(self, on: bool | None = None, model: str | None = None, args: list | None = None,
            handover_at: float | None = None, api_fallback: bool | None = None) -> dict:
        d = self.conf()
        if on is not None:
            d["on"] = bool(on)
            self.rest_until, self.last_error = 0.0, ""
        if model:
            d["model"] = str(model)[:80]
        if isinstance(args, list):      # the CLI's flags, should they change; [] goes back to the defaults
            d["args"] = [str(a) for a in args][:40]
        if isinstance(handover_at, (int, float)) and not isinstance(handover_at, bool):
            d["handover_at"] = min(1.0, max(0.3, float(handover_at)))
        if api_fallback is not None:
            d["api_fallback"] = bool(api_fallback)
            if not d["api_fallback"]:
                self.api_until = 0.0
        self._save({k: d[k] for k in ("on", "model", "args", "handover_at", "api_fallback") if k in d and (k != "args" or d[k])})
        return self.status()

    def exe(self) -> str | None:
        found = os.environ.get("GEEG_HELM_CMD") or self.which("claude")
        if found:
            # a .cmd or .bat shim would go through cmd.exe, where text in an argument can run commands
            return None if found.lower().endswith((".cmd", ".bat")) else found
        # the installer puts it in ~/.local/bin, which a background service often does not have on PATH
        home = os.path.join(os.path.expanduser("~"), ".local", "bin", "claude.exe")
        return home if self.which is shutil.which and os.path.isfile(home) else None

    def status(self) -> dict:
        d = self.conf()
        resting = max(0, round(self.rest_until - time.time()))
        return {"on": d["on"], "model": d["model"], "args": d.get("args") or DEFAULT_ARGS, "installed": bool(self.exe()), "ready": self.ready(),
                "resting_s": resting, "last_error": self.last_error, "sign_in": self.auth["method"],
                "loaded": self.loaded, "used": self.used, "plan": self.plan, "handover_at": d["handover_at"],
                "api_fallback": d["api_fallback"], "on_api_key": self.on_api(), "api_why": self.api_why if self.on_api() else "",
                "api_used": self.api_used}

    def ready(self) -> bool:
        return bool(self.conf()["on"] and self.exe() and time.time() >= self.rest_until)

    def label(self) -> str:
        return f"Claude ({self.conf()['model']}{', API key' if self.on_api() else ''})"

    # ----- the API key, when the plan runs low -----
    def on_api(self) -> bool:
        return bool(self.conf().get("api_fallback")) and time.time() < self.api_until

    def to_api(self, why: str) -> bool:
        """Move to the API key until the plan's window resets. -> False when that can't be done (off, no key)."""
        if not self.conf().get("api_fallback") or not self._api_key():
            return False
        now = time.time()
        reset = self.plan.get("resets_at") if isinstance(self.plan.get("resets_at"), (int, float)) else None
        self.api_until = reset if reset and now < reset < now + 8 * 86400 else now + HANDOVER_REST_S
        self.api_why = why
        self.rest_until, self.last_error = 0.0, ""
        return True

    def _child_env(self, api: bool) -> dict | None:
        env = {k: v for k, v in os.environ.items() if k not in STRIP_ENV}
        if api:
            key = self._api_key()
            if not key:
                return None
            env["ANTHROPIC_API_KEY"] = key
        return env

    @staticmethod
    def workdir() -> str:
        """An empty folder of its own, so Claude Code picks up no project files or instructions."""
        d = os.environ.get("GEEG_HELM_CWD") or os.path.join(tempfile.gettempdir(), "geeg-helm")
        os.makedirs(d, exist_ok=True)
        return d

    # ----- one reply -----
    def args(self, model: str, system_file: str = "", effort: str = "") -> list[str]:
        raw = os.environ.get("GEEG_HELM_ARGS")
        try:
            args = json.loads(raw) if raw else (self.conf().get("args") or DEFAULT_ARGS)
        except ValueError:
            args = DEFAULT_ARGS
        out = [str(a).replace("{model}", model) for a in args]
        if effort in EFFORTS and "--effort" not in out:
            out += ["--effort", effort]
        if system_file:
            out += ["--system-prompt-file", system_file]
        return out

    def check_sign_in(self) -> None:
        """Every few hours: the command must be signed in with the plan. A key helper or another provider would
        bill elsewhere with no sign of it, so anything else stops the helm. An unreadable answer does not."""
        if time.time() - self.auth["at"] < AUTH_EVERY_S:
            if not self.auth["ok"]:
                raise HelmError(self.last_error or "Claude is not signed in with the plan")
            return
        self.auth["at"] = time.time()
        try:
            p = self.popen([self.exe(), "auth", "status", "--json"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                           creationflags=NO_WINDOW, cwd=self.workdir(),
                           env={k: v for k, v in os.environ.items() if k not in STRIP_ENV})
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
        self.auth.update(method=method, ok=bool(st.get("loggedIn")) and method in PLAN_AUTH)
        if not self.auth["ok"]:
            self._fail("Claude on this laptop is not signed in with the plan" + (f" (it uses {method})" if method else "")
                       + ". Sign in with the Claude plan, then switch Claude on again.")

    def _plan(self, info) -> None:
        if not isinstance(info, dict):
            return
        shares, resets = [], [info.get("resetsAt")]
        for w in (info.get("unifiedWindows") or {}).values():
            if isinstance(w, dict):
                shares.append(w.get("utilization"))
                resets.append(w.get("resetsAt"))
        for group in (info.get("usageScopes") or {}).values():
            for w in (group or {}).values() if isinstance(group, dict) else []:
                if isinstance(w, dict):
                    shares.append(w.get("utilization"))
        shares = [float(x) for x in shares if isinstance(x, (int, float))]
        self.plan = {"used": max(shares) if shares else 0.0, "status": info.get("status"),
                     "resets_at": next((r for r in resets if isinstance(r, (int, float))), None)}

    def _note(self, final: dict) -> dict:
        u = final.get("usage") if isinstance(final.get("usage"), dict) else {}
        last = {"input": int(u.get("input_tokens") or 0) + int(u.get("cache_read_input_tokens") or 0)
                + int(u.get("cache_creation_input_tokens") or 0), "output": int(u.get("output_tokens") or 0)}
        day = time.strftime("%Y-%m-%d")
        if self.used["day"] != day:
            self.used = {"day": day, "turns": 0, "input": 0, "output": 0, "last": {}}
        self.used["turns"] += 1
        self.used["input"] += last["input"]
        self.used["output"] += last["output"]
        self.used["last"] = last
        tokenlog.record("helm", final.get("model") if isinstance(final.get("model"), str) else None, last["input"], last["output"],
                        int(u.get("cache_read_input_tokens") or 0))
        return last

    def stream(self, messages: list[dict], on_text=None, stop: threading.Event | None = None,
               max_tokens: int = 0, timeout: float = 300, where: str = "laptop", effort: str = "medium",
               model: str | None = None) -> dict:
        """Returns {"text", "model", "label", "seconds"}; raises HelmError (and rests) when Claude can't answer."""
        if not self.ready():
            raise HelmError(self.last_error or "Claude is not switched on or not installed")
        system, prompt = render(messages, where)
        if not prompt:
            raise HelmError("nothing to ask")
        model = model or self.conf()["model"]
        t0 = time.time()
        try:
            return self._run(system, prompt, on_text, stop, timeout, effort, model, t0)
        except HelmError as e:
            if not self.on_api() and LIMIT_WORDS.search(str(e)) and self.to_api(f"the plan's usage limit was hit ({str(e)[:80]})"):
                return self._run(system, prompt, on_text, stop, timeout, effort, model, t0)
            raise

    def _run(self, system, prompt, on_text, stop, timeout, effort, model, t0) -> dict:
        api = self.on_api()
        with self.lock:
            if not api:
                self.check_sign_in()
            env = self._child_env(api)
            if env is None:
                self.api_until = 0.0
                return self._fail("the API key in key.dat could not be read")
            sysfile = ""
            if system:      # in a file, not on the command line: it carries memories and web snippets
                fd, sysfile = tempfile.mkstemp(prefix="geeg-sys-", suffix=".txt")
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(system[:200000])
            try:
                p = self.popen([self.exe(), *self.args(model, sysfile, effort)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                               creationflags=NO_WINDOW, cwd=self.workdir(), env=env)
                env = None
            except OSError as e:
                self._drop(sysfile)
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
                    elif t == "rate_limit_event" and not api:
                        self._plan(ev.get("rate_limit_info"))
                    elif t == "system" and ev.get("subtype") == "init":
                        self.loaded = {k: len(ev.get(k) or []) for k in ("tools", "mcp_servers", "plugins", "skills",
                                                                         "slash_commands") if isinstance(ev.get(k), list)}
                err = (p.stderr.read() or "")[-400:]
                p.wait(timeout=10)
            except (OSError, ValueError, subprocess.SubprocessError) as e:
                err = err or str(e)
            finally:
                killer.cancel()
                self._drop(sysfile)
        text = "".join(parts).strip()
        usage = {}
        if final is not None:
            usage = self._note(final)
            if api:
                self._api_cost(final)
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
        at = float(self.conf()["handover_at"])
        if not api and self.plan and (self.plan.get("used", 0) >= at or self.plan.get("status") not in (None, "allowed")) \
                and self.to_api(f"your plan's usage is at {round(self.plan.get('used', 0) * 100)}%"):
            pass      # this answer stands; the next ones go on the API key
        elif not api and self.plan and (self.plan.get("used", 0) >= at or self.plan.get("status") not in (None, "allowed")):
            # this answer stands; the next ones go to the laptop model until the plan has room again
            self.last_error = (f"Your Claude plan's usage is at {round(self.plan.get('used', 0) * 100)}%, so the laptop model "
                               f"answers for now and builds keep their share.")
            self.rest_until = time.time() + HANDOVER_REST_S
        return {"text": text, "model": model, "label": self.label() if not api else f"Claude ({model}, API key)",
                "seconds": round(time.time() - t0, 1), "usage": usage, "api_key": api}

    def _api_cost(self, final: dict) -> None:
        usd = final.get("total_cost_usd")
        if not isinstance(usd, (int, float)) or isinstance(usd, bool):
            return
        day = time.strftime("%Y-%m-%d")
        if self.api_used["day"] != day:
            self.api_used = {"day": day, "turns": 0, "usd": 0.0}
        self.api_used["turns"] += 1
        self.api_used["usd"] = round(self.api_used["usd"] + float(usd), 6)
        try:
            claudeapi.record(float(usd), "helm")
        except Exception as e:      # the ledger must never stop an answer
            print("helm: ledger:", str(e)[:120], flush=True)

    def complete(self, messages: list[dict], max_tokens: int = 0, timeout: float = 300, where: str = "handoff",
                 effort: str = "low", model: str | None = None) -> dict:
        return self.stream(messages, None, None, max_tokens, timeout, where, effort, model)

    @staticmethod
    def _drop(path: str) -> None:
        if path:
            try:
                os.remove(path)
            except OSError:
                pass

    def _fail(self, why: str):
        self.last_error = why
        self.rest_until = time.time() + REST_S
        raise HelmError(why)
