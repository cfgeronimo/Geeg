"""Claude on cfg's API key for a conversation with tools, streamed as it is written (the built-in testing agent).
Standard library only.

claudeapi.complete() asks one prompt and waits for the whole answer. This module adds the other shape: a list of
messages (user turns, assistant turns with their content blocks, tool results), client tools, and Server-Sent
Events so every word reaches the page as Claude writes it. Everything about the key and the money is claudeapi's:
the key is read only by claudeapi._key() (DPAPI, C:\\Tools\\claude-api\\key.dat), the worst case is reserved and
then settled on claudeapi's shared ledger under the caller's tag, and prices come from claudeapi.cost(). Nothing
here copies key or ledger code.

    converse(messages, *, model, system, tools, max_tokens, effort, thinking, tag, on_event, cancel, timeout_s,
             http=None) -> {"content", "stop_reason", "stop_details", "model", "usage", "cost_usd", "request_id",
                            "stopped"}

on_event(kind, data) is called while the answer streams:
    ("text", {"text"})            a piece of the answer
    ("thinking", {"text"})        a piece of the readable thinking summary (display "summarized")
    ("tool", {"id", "name"})      Claude started a tool call (its input follows when the block ends)
    ("fallback", {"model"})       the server moved the answer to a fallback model after a refusal
cancel: a threading.Event; when set, the stream is closed and the partial answer comes back with stopped=True.

Request rules kept (API 2026-10-21): no temperature/top_p/top_k; adaptive thinking with a readable summary; effort
in output_config; Opus 5.5 / Sonnet 5.5 get the server-side refusal fallback like claudeapi.complete(); client
tools stream their input (eager_input_streaming), so a tool input that does not parse comes back with
"_bad_input" set and the caller answers it with an error tool_result instead of running it.

echo(content) -> the blocks to send back as the assistant turn: unchanged, except after a mid-answer fallback,
where thinking, tool_use and unknown blocks before the last "fallback" block are left out (the API's rule).
runnable_tool_uses(content) -> the tool_use blocks to run (those after the last fallback block).
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request

import claudeapi
import tokenlog

RETRIES = 4
KNOWN_BLOCKS = ("text", "thinking", "redacted_thinking", "tool_use", "fallback")


class Cancelled(Exception):
    pass


# ----- the HTTP stream -----
def _open(body: dict, beta: str, timeout: float):
    """POST /v1/messages with stream on. -> (iterator of (event, data dict), response headers dict, close())."""
    headers = {"x-api-key": claudeapi._key(), "anthropic-version": claudeapi.VERSION,
               "content-type": "application/json", "accept": "text/event-stream"}
    if beta:
        headers["anthropic-beta"] = beta
    req = urllib.request.Request(f"{claudeapi.API}/messages", data=json.dumps(body).encode(), method="POST",
                                 headers=headers)
    r = urllib.request.urlopen(req, timeout=timeout)
    hdrs = {k.lower(): v for k, v in r.headers.items()}
    return sse_events(r), hdrs, r.close


def sse_events(lines):
    """Server-Sent Events from an iterable of byte (or str) lines -> (event name, parsed data)."""
    ev, data = None, []
    for raw in lines:
        line = raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
        line = line.rstrip("\r\n")
        if not line:
            if data:
                try:
                    d = json.loads("\n".join(data))
                except ValueError:
                    d = {}
                yield ev or (d.get("type") if isinstance(d, dict) else None), d if isinstance(d, dict) else {}
            ev, data = None, []
            continue
        if line.startswith(":"):
            continue
        if line.startswith("event:"):
            ev = line[6:].strip()
        elif line.startswith("data:"):
            data.append(line[5:].lstrip())
    if data:
        try:
            d = json.loads("\n".join(data))
        except ValueError:
            d = {}
        yield ev or (d.get("type") if isinstance(d, dict) else None), d if isinstance(d, dict) else {}


def _connect(body: dict, beta: str, timeout: float, http):
    """Opens the stream, retrying 429, 529 and 5xx (retry-after honoured) before any word has come back."""
    http = http or _open
    last = None
    for attempt in range(RETRIES + 1):
        try:
            return http(body, beta, timeout)
        except urllib.error.HTTPError as e:
            last = e
            if e.code in (429, 500, 502, 503, 504, 529) and attempt < RETRIES:
                try:
                    wait = float(e.headers.get("retry-after") or 0)
                except (TypeError, ValueError, AttributeError):
                    wait = 0
                time.sleep(min(60.0, max(wait, 2 ** attempt)))
                continue
            break
        except (OSError, ValueError) as e:
            last = e
            if attempt < 1:
                time.sleep(2)
                continue
            break
    code = getattr(last, "code", None)
    detail = ""
    try:
        detail = json.loads(last.read().decode())["error"]["message"][:200] if code else ""
    except Exception:      # noqa: BLE001
        pass
    if code == 429:
        raise claudeapi.RateLimited(f"Claude kept answering 429 (too many requests) {detail}".strip())
    why = {401: "the key was refused", 403: "the key may not do this", 402: "the account has no credit",
           529: "Claude is overloaded"}.get(code, detail or str(last)[:200])
    raise claudeapi.ClaudeAPIError(f"Claude API failed ({code or 'network'}): {why}")


# ----- the request -----
def params(messages: list, *, model: str, system, tools: list | None, max_tokens: int, effort: str | None,
           thinking: str | None) -> tuple[dict, str]:
    body: dict = {"model": model, "max_tokens": int(max_tokens), "messages": messages, "stream": True}
    if system:
        body["system"] = system if isinstance(system, list) else [
            {"type": "text", "text": str(system), "cache_control": {"type": "ephemeral"}}]
    if tools:
        body["tools"] = [dict(t, eager_input_streaming=True) if "input_schema" in t else t for t in tools]
    if thinking:
        body["thinking"] = {"type": "adaptive", "display": thinking}
    if effort in claudeapi.EFFORTS:
        body["output_config"] = {"effort": effort}
    beta = ""
    if model in claudeapi.FALLBACK_MODELS:
        body["fallbacks"] = "default"
        beta = claudeapi.FALLBACK_BETA
    return body, beta


def converse(messages: list, *, model: str = claudeapi.DEFAULT_MODEL, system=None, tools: list | None = None,
             max_tokens: int = 32000, effort: str | None = "medium", thinking: str | None = "summarized",
             tag: str = "", on_event=None, cancel=None, timeout_s: float = 300, http=None) -> dict:
    if not messages:
        raise claudeapi.ClaudeAPIError("nothing to ask")
    body, beta = params(messages, model=model, system=system, tools=tools, max_tokens=max_tokens, effort=effort,
                        thinking=thinking)
    sys_text = json.dumps(body.get("system") or "") + json.dumps(body.get("tools") or [])
    rid = claudeapi._reserve(claudeapi.worst_case(model, json.dumps(messages), sys_text, max_tokens), tag)
    emit = on_event or (lambda kind, data: None)
    blocks: dict[int, dict] = {}
    usage: dict = {}
    out = {"content": [], "stop_reason": None, "stop_details": None, "model": model, "usage": usage,
           "cost_usd": 0.0, "request_id": "", "stopped": False}
    close = None
    try:
        events, hdrs, close = _connect(body, beta, timeout_s, http)
        out["request_id"] = hdrs.get("request-id", "")
        for ev, d in events:
            if cancel is not None and cancel.is_set():
                out["stopped"] = True
                break
            t = d.get("type") or ev
            if t == "message_start":
                m = d.get("message") or {}
                out["model"] = m.get("model") or model
                out["request_id"] = out["request_id"] or m.get("id", "")
                usage.update({k: v for k, v in (m.get("usage") or {}).items() if isinstance(v, (int, float))})
            elif t == "content_block_start":
                b = dict(d.get("content_block") or {})
                i = int(d.get("index", len(blocks)))
                if b.get("type") == "tool_use":
                    b["_json"] = ""
                    b.setdefault("input", {})
                    emit("tool", {"id": b.get("id"), "name": b.get("name")})
                elif b.get("type") == "fallback":
                    emit("fallback", {"model": ((b.get("to") or {}).get("model")) or ""})
                elif b.get("type") == "text" and b.get("text"):
                    emit("text", {"text": b["text"]})
                blocks[i] = b
            elif t == "content_block_delta":
                b = blocks.setdefault(int(d.get("index", 0)), {"type": "text", "text": ""})
                dl = d.get("delta") or {}
                k = dl.get("type")
                if k == "text_delta":
                    b["text"] = b.get("text", "") + dl.get("text", "")
                    emit("text", {"text": dl.get("text", "")})
                elif k == "thinking_delta":
                    b["thinking"] = b.get("thinking", "") + dl.get("thinking", "")
                    if dl.get("thinking"):
                        emit("thinking", {"text": dl["thinking"]})
                elif k == "signature_delta":
                    b["signature"] = b.get("signature", "") + dl.get("signature", "")
                elif k == "input_json_delta":
                    b["_json"] = b.get("_json", "") + dl.get("partial_json", "")
                elif k == "citations_delta":
                    b.setdefault("citations", []).append(dl.get("citation"))
            elif t == "content_block_stop":
                b = blocks.get(int(d.get("index", 0)))
                if b is not None and b.get("type") == "tool_use":
                    _finish_tool(b)
            elif t == "message_delta":
                dl = d.get("delta") or {}
                if dl.get("stop_reason"):
                    out["stop_reason"] = dl["stop_reason"]
                if dl.get("stop_details"):
                    out["stop_details"] = dl["stop_details"]
                usage.update({k: v for k, v in (d.get("usage") or {}).items() if isinstance(v, (int, float))})
            elif t == "error":
                e = d.get("error") or {}
                kind, msg = e.get("type", "error"), str(e.get("message") or "")[:200]
                if kind == "rate_limit_error":
                    raise claudeapi.RateLimited(f"Claude stopped the answer: {msg}")
                raise claudeapi.ClaudeAPIError(f"Claude stopped the answer ({kind}): {msg}")
            elif t == "message_stop":
                break
    finally:
        if close:
            try:
                close()
            except Exception:      # noqa: BLE001
                pass
        if usage:
            out["cost_usd"] = round(claudeapi.cost(out["model"], usage), 6)
        claudeapi._settle(rid, out["cost_usd"], tag)
    for b in blocks.values():
        if b.get("type") == "tool_use" and "_json" in b:
            _finish_tool(b)
    out["content"] = [blocks[i] for i in sorted(blocks)]
    if out["stopped"]:
        out["content"] = [b for b in out["content"] if b.get("type") == "text" and b.get("text")]
        out["stop_reason"] = "stopped"
    try:
        tokenlog.from_usage("claude-api", usage, out["model"])
    except Exception:      # noqa: BLE001 - the token log never stops an answer
        pass
    return out


def _finish_tool(b: dict) -> None:
    raw = b.pop("_json", "")
    if not raw.strip():
        b["input"] = b.get("input") or {}
        return
    try:
        v = json.loads(raw)
        if not isinstance(v, dict):
            raise ValueError("not an object")
        b["input"] = v
    except ValueError:
        b["input"] = {}
        b["_bad_input"] = True


# ----- what goes back -----
def _last_fallback(content: list) -> int:
    idx = [i for i, b in enumerate(content) if isinstance(b, dict) and b.get("type") == "fallback"]
    return idx[-1] if idx else -1


def echo(content: list) -> list:
    """The assistant turn as it must be sent back (private keys dropped)."""
    k = _last_fallback(content)
    out = []
    for i, b in enumerate(content):
        if not isinstance(b, dict):
            continue
        b = {key: v for key, v in b.items() if not key.startswith("_")}
        if i < k and b.get("type") != "text":
            continue          # before a mid-answer fallback: only the text continues
        out.append(b)
    return out


def runnable_tool_uses(content: list) -> list:
    k = _last_fallback(content)
    return [b for i, b in enumerate(content) if i > k and isinstance(b, dict) and b.get("type") == "tool_use"]


def text_of(content: list) -> str:
    return "".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
