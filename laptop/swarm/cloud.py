"""Paid models, only when cfg names one for that request (roadmap phase 23). Standard library only.

Rules (ROADMAP "Rules added for the swarm"): never chosen by the router, never a fallback, one
request at a time, keys only on the laptop (environment variables), every answer labelled.

  claude    ANTHROPIC_API_KEY, model GEEG_CLAUDE_MODEL (default claude-sonnet-5-5)
  chatgpt   OPENAI_API_KEY,    model GEEG_OPENAI_MODEL (required: set the one cfg pays for)
  deepseek  DEEPSEEK_API_KEY,  model GEEG_DEEPSEEK_MODEL (required)
"""
from __future__ import annotations

import json
import os
import urllib.request

PROVIDERS = {
    "claude": {"key": "ANTHROPIC_API_KEY", "model_env": "GEEG_CLAUDE_MODEL", "default": "claude-sonnet-5-5",
               "label": "Claude"},
    "chatgpt": {"key": "OPENAI_API_KEY", "model_env": "GEEG_OPENAI_MODEL", "default": None,
                "url": "https://api.openai.com/v1/chat/completions", "label": "ChatGPT"},
    "deepseek": {"key": "DEEPSEEK_API_KEY", "model_env": "GEEG_DEEPSEEK_MODEL", "default": None,
                 "url": "https://api.deepseek.com/chat/completions", "label": "DeepSeek"},
}
ALIASES = {"anthropic": "claude", "openai": "chatgpt", "gpt": "chatgpt"}


class CloudError(Exception):
    pass


def name_of(s: str | None) -> str | None:
    s = (s or "").strip().lower()
    s = ALIASES.get(s, s)
    return s if s in PROVIDERS else None


def available() -> dict:
    out = {}
    for n, p in PROVIDERS.items():
        out[n] = {"key_set": bool(os.environ.get(p["key"])),
                  "model": os.environ.get(p["model_env"]) or p["default"]}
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
    key = os.environ.get(p["key"])
    model = os.environ.get(p["model_env"]) or p["default"]
    if not key:
        raise CloudError(f"{p['label']} isn't set up on the laptop ({p['key']} missing)")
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
        else:
            r = post(p["url"], {"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                     {"model": model, "messages": messages, "max_tokens": max_tokens})
            text = r["choices"][0]["message"]["content"]
    except (OSError, ValueError, KeyError, IndexError, TypeError) as e:
        raise CloudError(f"{p['label']} failed: {str(e)[:200]}") from e
    return {"text": text, "provider": n, "model": model, "label": f"{p['label']} (paid)"}
