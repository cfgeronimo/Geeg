"""Claude on cfg's Anthropic API key for Geeg's own jobs (test loop, dev-agent tasks). Standard library only.

The key comes only from C:\\Tools\\claude-api\\key.dat (DPAPI, cfg's Windows user), decrypted per request through
cloud._from_keydat. It is never written, logged, put in the environment or sent anywhere but api.anthropic.com.

Every call is charged to a shared spend ledger, C:\\Geeg\\claude-api\\spend.json (GEEG_CLAUDE_SPEND overrides the folder;
tests use a temp folder). The ledger holds the caps too, so cfg can change them in one place:

    "caps": {"total_usd": null, "day_usd": null, "tags": {}}      (null = no cap; cfg wants none, 2026-12-16)
    e.g. {"total_usd": 25, "day_usd": 5, "tags": {"split-loop": {"day_usd": 3}}} would put them back

Before a request its worst case (input estimate + max_tokens of output) is reserved; afterwards the real cost replaces
the reservation. A request whose worst case would pass any cap (total, today, the tag's total or today) is not sent:
BudgetExhausted. A 429 that persists through the retries raises RateLimited.

    complete(prompt, *, model, system, max_tokens, json_schema, effort, cache_system, timeout_s, tag) -> dict
    batch_submit(requests, *, tag) -> batch id      batch_results(id) -> dict      spent(tag) -> float      remaining() -> dict
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

import cloud
import tokenlog

API = "https://api.anthropic.com/v1"
VERSION = "2026-10-21"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
DEFAULT_MODEL = "claude-opus-5-5"
# $ per million tokens: input, output, cache read. Cache writes (5 minutes) are 1.25x input; batches are half price.
PRICES = {
    "claude-opus-5-5": (4.00, 20.00, 0.20),
    "claude-sonnet-5-5": (2.00, 10.00, 0.10),
    "claude-haiku-5-5": (0.10, 0.50, 0.01),         # prompts up to 100K tokens; HAIKU_LONG above that
    "claude-fable-5-2": (8.00, 40.00, 0.20),
    "claude-fable-5-1": (10.00, 50.00, 0.25),
    "claude-opus-5": (5.00, 25.00, 0.50),
    "claude-opus-4-8": (5.00, 25.00, 0.50),
    "claude-sonnet-5": (2.00, 10.00, 0.20),
    "claude-sonnet-4-6": (3.00, 15.00, 0.30),
    "claude-haiku-4-5": (1.00, 5.00, 0.10),
}
HAIKU_LONG = (0.50, 2.50, 0.05)      # Claude Haiku 5.5 when the prompt is over 100K tokens
UNKNOWN_PRICE = (10.00, 50.00, 1.00)      # a model not listed is charged as the dearest one, so caps still hold
FALLBACK_MODELS = ("claude-opus-5-5", "claude-sonnet-5-5")     # server-side refusal fallback, "default" routing
DEFAULT_CAPS = {"total_usd": None, "day_usd": None, "tags": {}}      # no caps (cfg, 2026-12-16 17:40Z); spend is still logged
EFFORTS = ("low", "medium", "high", "xhigh", "max")
PENDING_TTL_S = 3600
RETRIES = 4


class ClaudeAPIError(Exception):
    pass


class BudgetExhausted(ClaudeAPIError):
    pass


class RateLimited(ClaudeAPIError):
    pass


# ----- ledger -----
def folder() -> Path:
    if os.environ.get("GEEG_CLAUDE_SPEND"):
        return Path(os.environ["GEEG_CLAUDE_SPEND"])
    if "unittest" in sys.modules:
        return Path(tempfile.gettempdir()) / "geeg-claude-api-test"
    return Path(r"C:\Geeg\claude-api" if os.name == "nt" else Path.home() / ".geeg" / "claude-api")


def _today() -> str:
    return time.strftime("%Y-%m-%d")


class _Locked:
    """One writer at a time across processes: an O_EXCL lock file, broken when older than 30 s."""
    def __init__(self):
        self.path = folder() / "spend.lock"

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        t0 = time.time()
        while True:
            try:
                os.close(os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
                return self
            except (FileExistsError, PermissionError):     # Windows: PermissionError while it is being deleted
                try:
                    if time.time() - self.path.stat().st_mtime > 30:
                        self.path.unlink()
                        continue
                except OSError:
                    pass
                if time.time() - t0 > 20:
                    raise ClaudeAPIError("the spend ledger stayed locked")
                time.sleep(0.05)

    def __exit__(self, *a):
        try:
            self.path.unlink()
        except OSError:
            pass


def _load() -> dict:
    try:
        d = json.loads((folder() / "spend.json").read_text(encoding="utf-8"))
        if not isinstance(d, dict):
            d = {}
    except (OSError, ValueError):
        d = {}
    d.setdefault("caps", json.loads(json.dumps(DEFAULT_CAPS)))
    d.setdefault("total", 0.0)
    d.setdefault("tags", {})
    d.setdefault("days", {})
    d.setdefault("pending", {})
    d.setdefault("batches", {})
    now = time.time()
    d["pending"] = {k: v for k, v in d["pending"].items() if now - float(v.get("at", 0)) < PENDING_TTL_S}
    return d


def _save(d: dict) -> None:
    f = folder() / "spend.json"
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, indent=1), encoding="utf-8")
    for i in range(50):      # Windows refuses the swap while a reader has the file open for a moment
        try:
            os.replace(tmp, f)
            return
        except PermissionError:
            time.sleep(0.02)
    os.replace(tmp, f)


def _pending(d: dict, tag: str | None = None, day: str | None = None) -> float:
    return sum(float(v["usd"]) for v in d["pending"].values()
               if (tag is None or v.get("tag") == tag) and (day is None or v.get("day") == day))


def _room(d: dict, tag: str) -> dict:
    """What is left under each cap that applies to this tag (None = no cap)."""
    caps, day = d["caps"], _today()
    today = d["days"].get(day, {})
    out = {}
    if caps.get("total_usd") is not None:
        out["total"] = float(caps["total_usd"]) - d["total"] - _pending(d)
    if caps.get("day_usd") is not None:
        out["today"] = float(caps["day_usd"]) - float(today.get("total", 0)) - _pending(d, day=day)
    tc = (caps.get("tags") or {}).get(tag) or {}
    if tag and tc.get("total_usd") is not None:
        out["tag_total"] = float(tc["total_usd"]) - float(d["tags"].get(tag, 0)) - _pending(d, tag)
    if tag and tc.get("day_usd") is not None:
        out["tag_today"] = float(tc["day_usd"]) - float((today.get("tags") or {}).get(tag, 0)) - _pending(d, tag, day)
    return out


def _reserve(usd: float, tag: str) -> str:
    with _Locked():
        d = _load()
        room = _room(d, tag)
        short = [k for k, v in room.items() if v < usd]
        if short:
            raise BudgetExhausted(f"Claude budget would be passed ({', '.join(short)}): needs up to ${usd:.4f}, "
                                  f"left " + ", ".join(f"{k} ${max(0.0, room[k]):.4f}" for k in short))
        rid = f"r{time.time_ns()}{os.getpid()}"
        d["pending"][rid] = {"usd": round(usd, 6), "tag": tag, "day": _today(), "at": time.time()}
        _save(d)
        return rid


def _settle(rid: str | None, usd: float, tag: str) -> None:
    with _Locked():
        d = _load()
        if rid:
            d["pending"].pop(rid, None)
        if usd > 0:
            day = d["days"].setdefault(_today(), {"total": 0.0, "tags": {}})
            d["total"] = round(d["total"] + usd, 6)
            day["total"] = round(day["total"] + usd, 6)
            if tag:
                d["tags"][tag] = round(float(d["tags"].get(tag, 0)) + usd, 6)
                day["tags"][tag] = round(float(day["tags"].get(tag, 0)) + usd, 6)
        _save(d)


def record(usd: float, tag: str) -> None:
    """Spend made outside this module on the same key (the helm's `claude -p` runs on the API key)."""
    if usd and usd > 0:
        _settle(None, float(usd), tag)


def spent(tag: str | None = None) -> float:
    """All-time spend in USD, for one tag or everything."""
    d = _load()
    return round(float(d["tags"].get(tag, 0)) if tag else d["total"], 6)


def remaining(tag: str = "") -> dict:
    """USD left under each cap: {"total", "today"} plus "tag_total"/"tag_today" when the tag has caps."""
    return {k: round(max(0.0, v), 6) for k, v in _room(_load(), tag).items()}


# ----- pricing -----
def price_of(model: str) -> tuple:
    return PRICES.get(model, UNKNOWN_PRICE)


def cost(model: str, usage: dict, batch: bool = False) -> float:
    pin, pout, pread = price_of(model)
    u = usage or {}
    if model == "claude-haiku-5-5" and sum(int(u.get(k) or 0) for k in ("input_tokens", "cache_read_input_tokens",
                                                                         "cache_creation_input_tokens")) > 100_000:
        pin, pout, pread = HAIKU_LONG
    usd = (int(u.get("input_tokens") or 0) * pin + int(u.get("output_tokens") or 0) * pout
           + int(u.get("cache_read_input_tokens") or 0) * pread
           + int(u.get("cache_creation_input_tokens") or 0) * pin * 1.25) / 1e6
    return usd * (0.5 if batch else 1.0)


def worst_case(model: str, prompt: str, system: str, max_tokens: int, batch: bool = False) -> float:
    pin, pout, _ = price_of(model)
    est_in = (len(prompt) + len(system)) / 3 + 50          # generous: about 3 characters a token
    return (est_in * pin * 1.25 + max_tokens * pout) / 1e6 * (0.5 if batch else 1.0)


# ----- HTTP -----
def _key() -> str:
    k = cloud._from_keydat("claude")
    if not k:
        raise ClaudeAPIError("no Claude key: C:\\Tools\\claude-api\\key.dat is missing or can't be read by this user")
    return k


def _http(method: str, url: str, body: dict | None, timeout: float, beta: str = "") -> tuple[dict | str, dict]:
    key = _key()
    headers = {"x-api-key": key, "anthropic-version": VERSION, "content-type": "application/json"}
    if beta:
        headers["anthropic-beta"] = beta
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None, method=method,
                                 headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read().decode("utf-8", errors="replace")
        hdrs = {k.lower(): v for k, v in r.headers.items()}
    try:
        return json.loads(raw), hdrs
    except ValueError:
        return raw, hdrs


def _call(method: str, url: str, body: dict | None, timeout: float, beta: str = "", http=None):
    """Retries 429, 529 and 5xx with backoff (retry-after honoured). Never puts the key in an error."""
    http = http or _http
    last = None
    for attempt in range(RETRIES + 1):
        try:
            return http(method, url, body, timeout, beta)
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
    except Exception:
        pass
    if code == 429:
        raise RateLimited(f"Claude kept answering 429 (too many requests) {detail}".strip())
    why = {401: "the key was refused", 403: "the key may not do this", 402: "the account has no credit",
           529: "Claude is overloaded"}.get(code, detail or str(last)[:200])
    raise ClaudeAPIError(f"Claude API failed ({code or 'network'}): {why}")


# ----- requests -----
def _params(prompt: str, model: str, system: str, max_tokens: int, json_schema: dict | None, effort: str,
            cache_system: bool) -> dict:
    p = {"model": model, "max_tokens": int(max_tokens), "messages": [{"role": "user", "content": prompt}]}
    if system:
        block = {"type": "text", "text": system}
        if cache_system:
            block["cache_control"] = {"type": "ephemeral"}
        p["system"] = [block]
    oc = {}
    if effort in EFFORTS:
        oc["effort"] = effort
    if json_schema:
        oc["format"] = {"type": "json_schema", "schema": json_schema}
    if oc:
        p["output_config"] = oc
    return p


def _result(msg: dict, model: str, batch: bool, request_id: str = "") -> dict:
    u = msg.get("usage") or {}
    used = msg.get("model") or model
    text = "".join(b.get("text", "") for b in msg.get("content") or [] if b.get("type") == "text")
    out = {"text": text, "stop_reason": msg.get("stop_reason"), "tokens_in": int(u.get("input_tokens") or 0),
           "tokens_out": int(u.get("output_tokens") or 0), "cache_read": int(u.get("cache_read_input_tokens") or 0),
           "cache_write": int(u.get("cache_creation_input_tokens") or 0), "cost_usd": round(cost(used, u, batch), 6),
           "request_id": request_id or msg.get("id", ""), "model": used}
    return out


def complete(prompt: str, *, model: str = DEFAULT_MODEL, system: str = "", max_tokens: int = 4096,
             json_schema: dict | None = None, effort: str = "low", cache_system: bool = True, timeout_s: float = 120,
             tag: str = "", http=None) -> dict:
    """One request. -> dict(text, stop_reason, tokens_in, tokens_out, cache_read, cache_write, cost_usd, request_id,
    model), plus "json" (parsed) when json_schema is given. stop_reason "refusal" comes back as is: check it."""
    if not prompt:
        raise ClaudeAPIError("nothing to ask")
    body = _params(prompt, model, system, max_tokens, json_schema, effort, cache_system)
    beta = ""
    if model in FALLBACK_MODELS:
        body["fallbacks"] = "default"
        beta = FALLBACK_BETA
    rid = _reserve(worst_case(model, prompt, system, max_tokens), tag)
    usd = 0.0
    try:
        msg, hdrs = _call("POST", f"{API}/messages", body, timeout_s, beta, http)
        if not isinstance(msg, dict):
            raise ClaudeAPIError("Claude API gave an unreadable answer")
        out = _result(msg, model, False, hdrs.get("request-id", ""))
        usd = out["cost_usd"]
        tokenlog.from_usage("claude-api", msg.get("usage"), out["model"])
    finally:
        _settle(rid, usd, tag)
    if json_schema and out["stop_reason"] != "refusal":
        try:
            out["json"] = json.loads(out["text"])
        except ValueError:
            out["json"] = None
    return out


def batch_submit(requests: list[dict], *, tag: str = "", http=None) -> str:
    """requests: [{"custom_id", "prompt", and any of model, system, max_tokens, json_schema, effort, cache_system}].
    Half price, answers within 24 h. The worst case is reserved until batch_results settles it."""
    if not requests:
        raise ClaudeAPIError("no requests")
    items, worst, ids = [], 0.0, set()
    for r in requests:
        cid = str(r["custom_id"])
        if cid in ids:
            raise ClaudeAPIError(f"custom_id {cid!r} is used twice")
        ids.add(cid)
        model = r.get("model") or DEFAULT_MODEL
        mt = int(r.get("max_tokens") or 4096)
        items.append({"custom_id": cid, "params": _params(r["prompt"], model, r.get("system", ""), mt, r.get("json_schema"),
                                                          r.get("effort", "low"), r.get("cache_system", True))})
        worst += worst_case(model, r["prompt"], r.get("system", ""), mt, batch=True)
    rid = _reserve(worst, tag)
    try:
        b, _ = _call("POST", f"{API}/messages/batches", {"requests": items}, 120, "", http)
    except Exception:
        _settle(rid, 0.0, tag)
        raise
    bid = b["id"]
    with _Locked():
        d = _load()
        if rid in d["pending"]:
            d["pending"][rid]["at"] = time.time() + 24 * 3600    # a batch may take a day: keep its reservation
        d["batches"][bid] = {"tag": tag, "reserve": rid, "at": time.time(), "settled": False}
        _save(d)
    return bid


def batch_results(batch_id: str, http=None) -> dict:
    """-> {"status", "counts", "results"}; results is None until the batch has ended, then
    {custom_id: result dict as complete() gives, or {"error": "..."}}. Spend is settled once, when it ends."""
    b, _ = _call("GET", f"{API}/messages/batches/{batch_id}", None, 60, "", http)
    out = {"status": b.get("processing_status"), "counts": b.get("request_counts"), "results": None}
    if out["status"] != "ended":
        return out
    raw, _ = _call("GET", b["results_url"], None, 120, "", http)
    lines = raw.splitlines() if isinstance(raw, str) else [json.dumps(raw)]
    results, usd = {}, 0.0
    for line in lines:
        try:
            item = json.loads(line)
        except ValueError:
            continue
        res = item.get("result") or {}
        if res.get("type") == "succeeded":
            r = _result(res.get("message") or {}, "", True)
            usd += r["cost_usd"]
            results[item.get("custom_id")] = r
        else:
            err = (res.get("error") or {}).get("error", {}).get("message") if isinstance(res.get("error"), dict) else None
            results[item.get("custom_id")] = {"error": err or res.get("type") or "failed"}
    out["results"] = results
    with _Locked():
        d = _load()
        info = d["batches"].get(batch_id)
        settle = info is not None and not info.get("settled")
        if settle:
            info["settled"] = True
            d["pending"].pop(info.get("reserve"), None)
            _save(d)
    if settle:
        _settle(None, usd, info.get("tag", ""))
    return out
