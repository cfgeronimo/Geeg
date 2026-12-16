"""Claude at the helm of the laptop app (cfg, 2026-12-16).

While switched on, Claude is the laptop's main brain: "Best available" chat and the N30's hand-offs go
to it first. The app talks to Claude itself, over Anthropic's API, with a key cfg pastes into Settings
(kept only on the laptop, in keys.json next to laptop.json, never shown again and never sent anywhere
else). No Claude Code is involved. Local models stay the fallback: with no key, an error, or no credit
left, the request goes to the laptop model or the swarm as before, and the helm rests a few minutes
before it is tried again.

Claude is a brain only here: one reply per request, no tools. Everything sent to it (the question,
persona and the memories picked for that turn) leaves the laptop.
"""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_MODEL = "claude-opus-5-5"
API_URL = "https://api.anthropic.com/v1/messages"
REST_S = 600           # after a failure (no credit, bad key, network) wait this long before trying again


MIN_TOKENS = 8000      # the model thinks before it answers and that counts inside max_tokens


class HelmError(Exception):
    pass


class HelmDeclined(HelmError):
    """Claude answered, but with a refusal or nothing usable. That turn goes to the local model; no rest."""


def split(messages: list[dict]) -> tuple[str, list[dict]]:
    """OpenAI-style messages -> (system text, alternating user/assistant turns that start with the user)."""
    system = "\n\n".join(m["content"] for m in messages if m.get("role") == "system" and m.get("content"))
    turns: list[dict] = []
    for m in messages:
        if m.get("role") not in ("user", "assistant") or not m.get("content"):
            continue
        if turns and turns[-1]["role"] == m["role"]:
            turns[-1]["content"] += "\n\n" + m["content"]
        else:
            turns.append({"role": m["role"], "content": m["content"]})
    while turns and turns[0]["role"] != "user":
        turns.pop(0)
    return system, turns


def open_stream(key: str, body: dict, timeout: float):
    req = urllib.request.Request(API_URL, data=json.dumps(body).encode(), method="POST", headers={
        "x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    return urllib.request.urlopen(req, timeout=timeout)


class Helm:
    def __init__(self, settings=None, save=None, keyfile: str | Path | None = None, opener=open_stream):
        self._get = settings or (lambda: {})
        self._save = save or (lambda d: None)
        self.keyfile = Path(keyfile) if keyfile else None
        self.opener = opener
        self.rest_until = 0.0
        self.last_error = ""
        self.lock = threading.Lock()      # one request at a time

    # ----- settings -----
    def conf(self) -> dict:
        return {"on": False, "model": DEFAULT_MODEL, **(self._get() or {})}

    def key(self) -> str:
        try:
            k = json.loads(self.keyfile.read_text()).get("anthropic", "") if self.keyfile else ""
        except (OSError, ValueError, AttributeError):
            k = ""
        return k or os.environ.get("ANTHROPIC_API_KEY", "")

    def set(self, on: bool | None = None, model: str | None = None, key: str | None = None) -> dict:
        d = self.conf()
        if key is not None and self.keyfile:
            try:
                keys = json.loads(self.keyfile.read_text())
            except (OSError, ValueError):
                keys = {}
            keys["anthropic"] = key.strip()
            self.keyfile.parent.mkdir(parents=True, exist_ok=True)
            self.keyfile.write_text(json.dumps(keys))
            self.rest_until, self.last_error = 0.0, ""
        if on is not None:
            d["on"] = bool(on)
            self.rest_until, self.last_error = 0.0, ""
        if model:
            d["model"] = str(model).strip()[:80]
        self._save({"on": d["on"], "model": d["model"]})
        return self.status()

    def status(self) -> dict:
        d, k = self.conf(), self.key()
        return {"on": d["on"], "model": d["model"], "key_set": bool(k), "key_end": k[-4:] if len(k) > 12 else "",
                "ready": self.ready(), "resting_s": max(0, round(self.rest_until - time.time())),
                "last_error": self.last_error}

    def ready(self) -> bool:
        return bool(self.conf()["on"] and self.key() and time.time() >= self.rest_until)

    # ----- one reply -----
    def stream(self, messages: list[dict], on_text=None, stop: threading.Event | None = None,
               max_tokens: int = 2000, timeout: float = 300) -> dict:
        """Returns {"text", "model", "seconds"}; raises HelmError (and rests) when Claude can't answer."""
        if not self.ready():
            raise HelmError(self.last_error or "Claude is switched off or has no key")
        system, turns = split(messages)
        if not turns:
            raise HelmError("nothing to ask")
        model = self.conf()["model"]
        body = {"model": model, "max_tokens": max(int(max_tokens), MIN_TOKENS), "messages": turns, "stream": True}
        stop_reason = None
        if system:
            body["system"] = system
        t0, parts = time.time(), []
        with self.lock:
            try:
                with self.opener(self.key(), body, timeout) as r:
                    for raw in r:
                        if stop is not None and stop.is_set():
                            break
                        line = raw.decode("utf-8", "replace").strip() if isinstance(raw, bytes) else raw.strip()
                        if not line.startswith("data:"):
                            continue
                        try:
                            ev = json.loads(line[5:])
                        except ValueError:
                            continue
                        t = ev.get("type")
                        if t == "content_block_delta" and (ev.get("delta") or {}).get("type") == "text_delta":
                            parts.append(ev["delta"]["text"])
                            if on_text:
                                on_text(ev["delta"]["text"])
                        elif t == "message_delta":
                            stop_reason = (ev.get("delta") or {}).get("stop_reason") or stop_reason
                        elif t == "error":
                            return self._fail(str((ev.get("error") or {}).get("message") or "Claude returned an error")[:300])
            except urllib.error.HTTPError as e:
                try:
                    msg = (json.loads(e.read()).get("error") or {}).get("message", "")
                except (OSError, ValueError, AttributeError):
                    msg = ""
                why = {401: "the key was not accepted", 403: "the key may not use this model",
                       404: f"model {model} was not found", 429: "the rate or spending limit was reached"}.get(e.code, f"error {e.code}")
                if "credit balance" in msg.lower():      # nothing will change until cfg adds credit: wait longer
                    return self._fail("The Anthropic account has no API credit. Add credit at console.anthropic.com "
                                      "(Plans & Billing), then press Try again.", 6 * 3600)
                return self._fail(f"Claude: {why}" + (f" ({msg[:160]})" if msg else ""), 3600 if e.code in (401, 403) else REST_S)
            except (OSError, ValueError) as e:
                return self._fail(f"Claude could not be reached: {str(e)[:160]}")
        text = "".join(parts).strip()
        if stop_reason == "refusal":
            raise HelmDeclined("Claude declined this one")
        if not text and not (stop is not None and stop.is_set()):
            raise HelmDeclined("Claude gave no answer" + (f" ({stop_reason})" if stop_reason else ""))
        self.last_error = ""
        return {"text": text, "model": model, "seconds": round(time.time() - t0, 1)}

    def complete(self, messages: list[dict], max_tokens: int = 2000, timeout: float = 300) -> dict:
        return self.stream(messages, None, None, max_tokens, timeout)

    def _fail(self, why: str, rest_s: float = REST_S):
        self.last_error = why
        self.rest_until = time.time() + rest_s
        raise HelmError(why)
