"""An offline stand-in for the laptop's `claudeapi` module (tests and --dry runs; never calls the network, never
reads a key). It mirrors claudeapi's interface exactly:

    complete(prompt, *, model=DEFAULT_MODEL, system="", max_tokens=4096, json_schema=None, effort="low",
             cache_system=True, timeout_s=120, tag="", http=None)
        -> {text, stop_reason, tokens_in, tokens_out, cache_read, cache_write, cost_usd, request_id, model}
           plus "json" (parsed, or None) when json_schema is given and the reply is not a refusal
    batch_submit(requests, *, tag="", http=None) -> batch id
    batch_results(batch_id, http=None) -> {"status", "counts", "results"}   (results None until "ended", then
        {custom_id: result dict, or {"error": "..."}})
    spent(tag=None) -> USD (all tags when tag is None or "")
    remaining(tag="") -> {"total", "today"} (only the caps that are set), plus "tag_total"/"tag_today"
    ClaudeAPIError, BudgetExhausted(ClaudeAPIError), RateLimited(ClaudeAPIError); PRICES; refusals are returned
    (stop_reason "refusal"), not raised.

Use it as an object (FakeClaudeApi(responder, ...)) or as a module (the functions below use a shared default
instance; reset() replaces it).

responder(req) -> reply: req holds prompt, model, system, max_tokens, json_schema, effort, tag, batch and
custom_id (batches). The reply is text; or a dict that may set "text" and "stop_reason" (e.g. {"stop_reason":
"refusal"}); or an exception (instance or class) to raise. Without a responder the reply is the smallest JSON that
fits json_schema, else "ok". Token counts are chars/4; batch calls cost half.

Money, as in claudeapi: before a request its worst case (input estimate + max_tokens of output) must fit under
every cap that is set, else BudgetExhausted and nothing is "sent". Caps: budget_usd (all time, the credit),
day_usd, tag_caps {tag: {"total_usd", "day_usd"}}. Standard library only.
"""
from __future__ import annotations

import json
import time

from . import models as _models

DEFAULT_MODEL = "claude-opus-5-5"
# $ per million tokens: input, output, cache read (claudeapi's shape), for every model in split/models.py.
PRICES = {m: (d["in"], d["out"], round(d["in"] / 10, 4)) for m, d in _models.MODELS.items()}
# same rows as claudeapi.PRICES ($/1M in, out, cache read), including models that are priced but not test subjects
PRICES.update({"claude-fable-5-2": (8.0, 40.0, 0.2), "claude-fable-5-1": (10.0, 50.0, 0.25),
               "claude-opus-5-5": (4.0, 20.0, 0.2), "claude-opus-5": (5.0, 25.0, 0.5),
               "claude-sonnet-5-5": (2.0, 10.0, 0.1)})
UNKNOWN_PRICE = (10.00, 50.00, 1.00)
EFFORTS = ("low", "medium", "high", "xhigh", "max")


class ClaudeAPIError(Exception):
    pass


class BudgetExhausted(ClaudeAPIError):
    pass


class RateLimited(ClaudeAPIError):
    pass


def price_of(model: str) -> tuple:
    return PRICES.get(model, UNKNOWN_PRICE)


def worst_case(model: str, prompt: str, system: str, max_tokens: int, batch: bool = False) -> float:
    pin, pout, _ = price_of(model)
    est_in = (len(prompt or "") + len(system or "")) / 3 + 50
    return (est_in * pin * 1.25 + int(max_tokens or 0) * pout) / 1e6 * (0.5 if batch else 1.0)


def skeleton(schema):
    """The smallest value that fits a JSON schema (enough for dry runs)."""
    if not isinstance(schema, dict):
        return None
    if "enum" in schema:
        return schema["enum"][0]
    t = schema.get("type")
    t = t[0] if isinstance(t, list) else t
    if t == "object":
        props = schema.get("properties") or {}
        return {k: skeleton(props[k]) for k in (schema.get("required") or list(props)) if k in props}
    if t == "array":
        return [skeleton(schema.get("items") or {})]
    return {"string": "", "integer": 0, "number": 0, "boolean": False}.get(t)


def _raise_if_error(x):
    if isinstance(x, BaseException) or (isinstance(x, type) and issubclass(x, BaseException)):
        raise x


class FakeClaudeApi:
    ClaudeAPIError = ClaudeAPIError
    BudgetExhausted = BudgetExhausted
    RateLimited = RateLimited
    PRICES = PRICES

    def __init__(self, responder=None, *, budget_usd: float | None = 200.0, day_usd: float | None = None,
                 tag_caps: dict | None = None, batch_status: str = "ended", clock=time.time):
        self.responder = responder
        self.budget = None if budget_usd is None else float(budget_usd)
        self.day_usd = None if day_usd is None else float(day_usd)
        self.tag_caps = dict(tag_caps or {})
        self.batch_status = batch_status       # "in_progress" keeps batches pending (poll tests)
        self.clock = clock
        self.calls: list[dict] = []            # every request answered, batch or not (batch ones carry custom_id)
        self.ledger: list[tuple] = []          # (tag, usd) or (tag, usd, day)
        self.batches: dict[str, dict] = {}

    # ----- ledger -----
    def _today(self) -> str:
        return time.strftime("%Y-%m-%d", time.localtime(self.clock()))

    def _sum(self, tag=None, day=None) -> float:
        tot = 0.0
        for e in self.ledger:
            t, usd = e[0], float(e[1])
            d = e[2] if len(e) > 2 else self._today()
            if (not tag or t == tag) and (day is None or d == day):
                tot += usd
        return tot

    def _room(self, tag: str) -> dict:
        out, day = {}, self._today()
        if self.budget is not None:
            out["total"] = self.budget - self._sum()
        if self.day_usd is not None:
            out["today"] = self.day_usd - self._sum(day=day)
        tc = self.tag_caps.get(tag) or {}
        if tag and tc.get("total_usd") is not None:
            out["tag_total"] = float(tc["total_usd"]) - self._sum(tag)
        if tag and tc.get("day_usd") is not None:
            out["tag_today"] = float(tc["day_usd"]) - self._sum(tag, day)
        return out

    def _reserve(self, usd: float, tag: str) -> None:
        room = self._room(tag)
        short = [k for k, v in room.items() if v < usd]
        if short:
            raise BudgetExhausted(f"Claude budget would be passed ({', '.join(short)}): needs up to ${usd:.4f}")

    def spent(self, tag: str | None = None) -> float:
        return round(self._sum(tag or None), 6)

    def remaining(self, tag: str = "") -> dict:
        return {k: round(max(0.0, v), 6) for k, v in self._room(tag).items()}

    # ----- answers -----
    def _answer(self, req: dict, batch: bool) -> dict:
        req = dict(req)
        self.calls.append(req)
        reply = self.responder(req) if self.responder is not None else None
        _raise_if_error(reply)
        stop = "end_turn"
        if isinstance(reply, dict):
            stop = reply.get("stop_reason") or stop
            text = reply.get("text")
            if text is None:
                text = "" if stop == "refusal" else self._default_text(req)
        elif reply is None:
            text = self._default_text(req)
        else:
            text = str(reply)
        model = req.get("model") or DEFAULT_MODEL
        tin = (len(req.get("prompt") or "") + len(req.get("system") or "")) // 4
        tout = len(text) // 4
        pin, pout, _ = price_of(model)
        cost = round((tin * pin + tout * pout) / 1e6 * (0.5 if batch else 1.0), 8)
        self.ledger.append((req.get("tag") or "", cost, self._today()))
        out = {"text": text, "stop_reason": stop, "tokens_in": tin, "tokens_out": tout, "cache_read": 0,
               "cache_write": 0, "cost_usd": cost, "request_id": f"req_{len(self.calls)}", "model": model}
        if req.get("json_schema") and stop != "refusal":
            try:
                out["json"] = json.loads(text)
            except ValueError:
                out["json"] = None
        return out

    @staticmethod
    def _default_text(req: dict) -> str:
        return json.dumps(skeleton(req["json_schema"])) if req.get("json_schema") else "ok"

    def complete(self, prompt: str, *, model: str = DEFAULT_MODEL, system: str = "", max_tokens: int = 4096,
                 json_schema: dict | None = None, effort: str = "low", cache_system: bool = True,
                 timeout_s: float = 120, tag: str = "", http=None) -> dict:
        if not prompt:
            raise ClaudeAPIError("nothing to ask")
        self._reserve(worst_case(model, prompt, system, max_tokens), tag)
        return self._answer({"prompt": prompt, "model": model, "system": system, "max_tokens": max_tokens,
                             "json_schema": json_schema, "effort": effort, "tag": tag, "batch": False}, False)

    def converse(self, messages: list, *, model: str = DEFAULT_MODEL, system=None, tools: list | None = None,
                 max_tokens: int = 32000, effort: str | None = "medium", thinking: str | None = "summarized",
                 tag: str = "", on_event=None, cancel=None, timeout_s: float = 300, http=None) -> dict:
        """claudechat.converse() offline. The responder gets {"messages", "model", "system", "tools", "effort",
        "tag", "converse": True} and returns: text; a list of content blocks (text, thinking, tool_use); a dict with
        "content" (blocks) and/or "text", "stop_reason"; or an exception. Text and thinking stream to on_event in
        small pieces; a tool_use announces itself with ("tool", {"id", "name"})."""
        if not messages:
            raise ClaudeAPIError("nothing to ask")
        sys_text = json.dumps(system or "") + json.dumps(tools or [])
        self._reserve(worst_case(model, json.dumps(messages), sys_text, max_tokens), tag)
        req = {"messages": json.loads(json.dumps(messages)), "model": model, "system": system, "tools": tools,
               "effort": effort, "thinking": thinking, "tag": tag, "converse": True}
        self.calls.append(req)
        reply = self.responder(req) if self.responder is not None else None
        _raise_if_error(reply)
        stop = None
        if isinstance(reply, dict):
            stop = reply.get("stop_reason")
            content = list(reply.get("content") or ([{"type": "text", "text": reply["text"]}] if reply.get("text")
                                                     else []))
        elif isinstance(reply, list):
            content = list(reply)
        else:
            content = [{"type": "text", "text": "ok" if reply is None else str(reply)}]
        content = [dict(b) for b in content]
        for b in content:
            if b.get("type") == "tool_use":
                b.setdefault("id", f"toolu_{len(self.calls)}_{content.index(b)}")
                b.setdefault("input", {})
        stop = stop or ("tool_use" if any(b.get("type") == "tool_use" for b in content) else "end_turn")
        emit = on_event or (lambda kind, data: None)
        stopped = False
        for b in content:
            if cancel is not None and cancel.is_set():
                stopped = True
                break
            k = b.get("type")
            if k in ("text", "thinking"):
                s = b.get("text" if k == "text" else "thinking") or ""
                for i in range(0, len(s), 12):
                    if cancel is not None and cancel.is_set():
                        stopped = True
                        break
                    emit(k, {"text": s[i:i + 12]})
            elif k == "tool_use":
                emit("tool", {"id": b["id"], "name": b.get("name")})
        tin = (len(json.dumps(messages)) + len(sys_text)) // 4
        tout = len(json.dumps(content)) // 4
        pin, pout, _ = price_of(model)
        cost = round((tin * pin + tout * pout) / 1e6, 8)
        self.ledger.append((tag or "", cost, self._today()))
        if stopped:
            content, stop = [b for b in content if b.get("type") == "text"], "stopped"
        return {"content": content, "stop_reason": stop, "stop_details": None, "model": model,
                "usage": {"input_tokens": tin, "output_tokens": tout}, "cost_usd": cost,
                "request_id": f"req_{len(self.calls)}", "stopped": stopped}

    def batch_submit(self, requests: list[dict], *, tag: str = "", http=None) -> str:
        if not requests:
            raise ClaudeAPIError("no requests")
        ids, worst, items = set(), 0.0, []
        for r in requests:
            cid = str(r["custom_id"])
            if cid in ids:
                raise ClaudeAPIError(f"custom_id {cid!r} is used twice")
            ids.add(cid)
            model = r.get("model") or DEFAULT_MODEL
            mt = int(r.get("max_tokens") or 4096)
            worst += worst_case(model, r["prompt"], r.get("system", "") or "", mt, batch=True)
            items.append({"custom_id": cid, "prompt": r["prompt"], "model": model, "system": r.get("system", "") or "",
                          "max_tokens": mt, "json_schema": r.get("json_schema"), "effort": r.get("effort", "low"),
                          "tag": tag, "batch": True})
        self._reserve(worst, tag)
        bid = f"batch_{len(self.batches) + 1}"
        self.batches[bid] = {"requests": items, "results": None}
        return bid

    def batch_results(self, batch_id: str, http=None) -> dict:
        b = self.batches.get(batch_id)
        if b is None:
            raise ClaudeAPIError(f"Claude API failed (404): no batch {batch_id}")
        n = len(b["requests"])
        if self.batch_status != "ended":
            return {"status": self.batch_status, "counts": {"processing": n}, "results": None}
        if b["results"] is None:                       # answered once, like the real results file
            res = {}
            for r in b["requests"]:
                try:
                    res[r["custom_id"]] = self._answer(r, True)
                except ClaudeAPIError as e:
                    res[r["custom_id"]] = {"error": str(e)[:200] or type(e).__name__}
            b["results"] = res
        res = b["results"]
        errored = sum(1 for v in res.values() if "error" in v)
        return {"status": "ended", "counts": {"succeeded": n - errored, "errored": errored}, "results": dict(res)}


# ----- module-level use (the same calls as `import claudeapi`) -----
_default = FakeClaudeApi()


def reset(responder=None, **kw) -> FakeClaudeApi:
    global _default
    _default = FakeClaudeApi(responder, **kw)
    return _default


def complete(prompt: str, *, model: str = DEFAULT_MODEL, system: str = "", max_tokens: int = 4096,
             json_schema: dict | None = None, effort: str = "low", cache_system: bool = True, timeout_s: float = 120,
             tag: str = "", http=None) -> dict:
    return _default.complete(prompt, model=model, system=system, max_tokens=max_tokens, json_schema=json_schema,
                             effort=effort, cache_system=cache_system, timeout_s=timeout_s, tag=tag, http=http)


def batch_submit(requests: list[dict], *, tag: str = "", http=None) -> str:
    return _default.batch_submit(requests, tag=tag, http=http)


def batch_results(batch_id: str, http=None) -> dict:
    return _default.batch_results(batch_id, http=http)


def spent(tag: str | None = None) -> float:
    return _default.spent(tag)


def remaining(tag: str = "") -> dict:
    return _default.remaining(tag)
