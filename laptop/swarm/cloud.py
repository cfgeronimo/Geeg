"""Paid models, only when cfg names one for that request (roadmap phase 23). Standard library only.

Rules (ROADMAP "Rules added for the swarm"): never chosen by the router, never a fallback, one
request at a time, keys only on the laptop (environment variables), every answer labelled.

  claude    ANTHROPIC_API_KEY, model GEEG_CLAUDE_MODEL (default claude-sonnet-5-5)
  chatgpt   OPENAI_API_KEY,    model GEEG_OPENAI_MODEL (required: set the one cfg pays for)
  deepseek  DEEPSEEK_API_KEY,  model GEEG_DEEPSEEK_MODEL (default deepseek-flash; thinking off unless GEEG_DEEPSEEK_THINK=1)

For Claude, cfg's key is also read from C:\\Tools\\claude-api\\key.dat (cfg, 2026-12-16): the file the Claude Code launcher
uses, encrypted with Windows DPAPI for cfg's Windows user. It is decrypted at the moment of a request, held only for that
request, and never written, logged or put in an environment variable. GEEG_CLAUDE_KEYDAT points elsewhere; "off" stops it.
Claude stays opt-in: nothing routes to it unless cfg picks it.

A key can also be pasted in Settings: it is kept in paid_keys.json next to the app's data on the laptop (never in
the repository, never shown again, never sent anywhere but its own provider). DeepSeek is an option only (cfg,
2026-12-16: "I just want it built but it doesn't need to be the main thing right now"): nothing routes to it by
itself, and a request that carries cfg's personal text is not sent to it.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.request
import tokenlog
from pathlib import Path

PROVIDERS = {
    "claude": {"key": "ANTHROPIC_API_KEY", "model_env": "GEEG_CLAUDE_MODEL", "default": "claude-sonnet-5-5",
               "label": "Claude"},
    "chatgpt": {"key": "OPENAI_API_KEY", "model_env": "GEEG_OPENAI_MODEL", "default": None,
                "url": "https://api.openai.com/v1/chat/completions", "label": "ChatGPT"},
    "deepseek": {"key": "DEEPSEEK_API_KEY", "model_env": "GEEG_DEEPSEEK_MODEL", "default": "deepseek-flash",
                 "url": "https://api.deepseek.com/chat/completions", "label": "DeepSeek"},
}
ALIASES = {"anthropic": "claude", "openai": "chatgpt", "gpt": "chatgpt"}


class CloudError(Exception):
    pass


def name_of(s: str | None) -> str | None:
    s = (s or "").strip().lower()
    s = ALIASES.get(s, s)
    return s if s in PROVIDERS else None


NO_PERSONAL = ("deepseek",)      # until cfg says it may see them: no memory, files, past chats or personal text


def keyfile() -> Path:
    return Path(os.environ.get("GEEG_PAID_KEYS") or (r"C:\Geeg\paid_keys.json" if os.name == "nt" else str(Path.home() / ".geeg" / "paid_keys.json")))


def _saved() -> dict:
    if "unittest" in sys.modules and not os.environ.get("GEEG_PAID_KEYS"):      # a test never reads cfg's real keys
        return {}
    try:
        d = json.loads(keyfile().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


KEYDAT = {"claude": r"C:\Tools\claude-api\key.dat"}


def keydat_path(n: str) -> str | None:
    if n not in KEYDAT or os.name != "nt":
        return None
    p = os.environ.get("GEEG_CLAUDE_KEYDAT")
    if p and p.lower() == "off":
        return None
    if not p and "unittest" in sys.modules:      # a test never reads cfg's real key
        return None
    return p or KEYDAT[n]


def _dpapi(hex_text: str) -> str | None:
    """ConvertFrom-SecureString's output (hex of a DPAPI blob of UTF-16 text) -> the text, for this Windows user only."""
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]
    try:
        raw = bytes.fromhex(hex_text.strip())
    except ValueError:
        return None
    buf = ctypes.create_string_buffer(raw, len(raw))
    src, out = Blob(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), Blob()
    if not ctypes.windll.crypt32.CryptUnprotectData(ctypes.byref(src), None, None, None, None, 0, ctypes.byref(out)):
        return None
    try:
        text = ctypes.string_at(out.pbData, out.cbData).decode("utf-16-le", errors="replace")
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)
    return text.strip() or None


def _from_keydat(n: str) -> str | None:
    p = keydat_path(n)
    if not p:
        return None
    try:
        with open(p, encoding="utf-8-sig") as f:
            return _dpapi(f.read())
    except (OSError, ValueError):
        return None


def source_of(n: str) -> str | None:
    """Where the key would come from, without reading it out: "env", "settings", "key.dat" or None."""
    if os.environ.get(PROVIDERS[n]["key"]):
        return "env"
    if _saved().get(n):
        return "settings"
    p = keydat_path(n)
    return "key.dat" if p and os.path.isfile(p) else None


def key_of(n: str) -> str | None:
    """The environment variable wins; then the key pasted in Settings; then, for Claude, key.dat (decrypted now)."""
    return os.environ.get(PROVIDERS[n]["key"]) or (_saved().get(n) or None) or _from_keydat(n)


def set_key(provider: str, key: str | None) -> bool:
    """Saves (or, with an empty key, removes) a pasted key. -> True when one is set afterwards."""
    n = name_of(provider)
    if not n:
        raise CloudError(f"unknown paid model {provider!r}; use claude, chatgpt or deepseek")
    key = (key or "").strip()
    if key and (len(key) < 8 or len(key) > 400 or any(ch.isspace() for ch in key)):
        raise CloudError("that does not look like a key")
    d = _saved()
    d.pop(n, None)
    if key:
        d[n] = key
    f = keyfile()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(d), encoding="utf-8")
    return bool(key_of(n))


def available() -> dict:
    out = {}
    for n, p in PROVIDERS.items():
        src = source_of(n)
        out[n] = {"key_set": bool(src), "model": os.environ.get(p["model_env"]) or p["default"]}
        if src == "key.dat":
            out[n]["source"] = src
    return out


def _post(url: str, headers: dict, body: dict, timeout: float = 120) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST")
    for k, v in headers.items():
        req.add_header(k, v)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def complete(provider: str, messages: list[dict], max_tokens: int = 1024, post=_post) -> dict:
    """Returns {"text", "provider", "model", "label"}. Raises CloudError with a plain reason."""
    n = name_of(provider)
    if not n:
        raise CloudError(f"unknown paid model {provider!r}; use claude, chatgpt or deepseek")
    p = PROVIDERS[n]
    key = key_of(n)
    model = os.environ.get(p["model_env"]) or p["default"]
    if not key:
        raise CloudError(f"{p['label']} isn't set up on the laptop: paste its key in Settings, under Paid models")
    if not model:
        raise CloudError(f"{p['label']} needs a model name in {p['model_env']}")
    try:
        if n == "claude":
            system = "\n\n".join(m["content"] for m in messages if m.get("role") == "system")
            msgs = [{"role": m["role"], "content": m["content"]} for m in messages if m.get("role") in ("user", "assistant")]
            body = {"model": model, "max_tokens": max_tokens, "messages": msgs}
            if system:
                body["system"] = system
            r = post("https://api.anthropic.com/v1/messages",
                     {"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"}, body)
            text = "".join(b.get("text", "") for b in r.get("content", []) if b.get("type") == "text")
            tokenlog.from_usage(n, r.get("usage"), model)
        else:
            body = {"model": model, "messages": messages, "max_tokens": max_tokens}
            if n == "deepseek":      # its API thinks by default (slow, and billed): off unless asked for
                body["thinking"] = {"type": "enabled" if os.environ.get("GEEG_DEEPSEEK_THINK") == "1" else "disabled"}
            r = post(p["url"], {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}, body)
            text = r["choices"][0]["message"]["content"] or ""
            tokenlog.from_usage(n, r.get("usage"), model)
            if not text.strip():
                raise ValueError("an empty answer")
    except (OSError, ValueError, KeyError, IndexError, TypeError) as e:
        why = str(e)[:200].replace(key, "[key]")
        code = getattr(e, "code", None)
        if code in (401, 403):
            why = "the key was refused"
        elif code == 402:
            why = "the account has no credit"
        elif code == 429:
            why = "too many requests just now"
        raise CloudError(f"{p['label']} failed: {why}") from e
    return {"text": text, "provider": n, "model": model, "label": f"{p['label']} (paid)"}
