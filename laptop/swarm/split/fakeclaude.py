"""A tiny offline stand-in for the laptop's `claudeapi` module (tests and --dry runs; never calls the network).

Same interface as the real provider:
    complete(prompt, *, model, system="", max_tokens, json_schema=None, effort="low", cache_system=True,
             timeout_s=120, tag="") -> {text, stop_reason, tokens_in, tokens_out, cache_read, cache_write,
                                        cost_usd, request_id, model}
    batch_submit(requests) -> batch_id ; batch_results(batch_id) -> {"status", "results": {custom_id: ...}}
    spent(tag=None) -> USD ; remaining() -> USD ; BudgetExhausted, RateLimited

responder(req) -> str gives the reply text; req holds prompt, model, system, json_schema, effort, max_tokens,
custom_id (batches) and tag. Without a responder the reply is the smallest JSON that fits json_schema, else "ok".
Token counts are chars/4; batch calls cost half. Standard library only.
"""
from __future__ import annotations

import json

PRICES = {"claude-haiku-5-5": (0.10, 0.50), "claude-sonnet-5-5": (2.0, 10.0), "claude-opus-5-5": (4.0, 20.0)}


class BudgetExhausted(RuntimeError):
    pass


class RateLimited(RuntimeError):
    pass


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


class FakeClaudeApi:
    BudgetExhausted = BudgetExhausted
    RateLimited = RateLimited

    def __init__(self, responder=None, *, budget_usd: float = 200.0, batch_status: str = "ended"):
        self.responder = responder
        self.budget = float(budget_usd)
        self.batch_status = batch_status       # "in_progress" keeps batches pending (poll tests)
        self.calls: list[dict] = []            # every request, batch or not (batch requests carry custom_id)
        self.ledger: list[tuple[str, float]] = []
        self.batches: dict[str, list[dict]] = {}

    def _one(self, req: dict, factor: float) -> dict:
        req = dict(req)
        self.calls.append(req)
        if self.responder is not None:
            text = self.responder(req)
        elif req.get("json_schema"):
            text = json.dumps(skeleton(req["json_schema"]))
        else:
            text = "ok"
        if isinstance(text, BaseException) or (isinstance(text, type) and issubclass(text, BaseException)):
            raise text
        tin = (len(req.get("prompt") or "") + len(req.get("system") or "")) // 4
        tout = len(text) // 4
        pin, pout = PRICES.get(req.get("model"), (0.0, 0.0))
        cost = round((tin * pin + tout * pout) / 1e6 * factor, 8)
        if self.spent() + cost > self.budget:
            raise BudgetExhausted(f"fake budget of {self.budget} USD reached")
        self.ledger.append((req.get("tag") or "", cost))
        return {"text": text, "stop_reason": "end_turn", "tokens_in": tin, "tokens_out": tout, "cache_read": 0,
                "cache_write": 0, "cost_usd": cost, "request_id": f"req_{len(self.calls)}", "model": req.get("model")}

    def complete(self, prompt, *, model, system="", max_tokens=1024, json_schema=None, effort="low",
                 cache_system=True, timeout_s=120, tag="") -> dict:
        return self._one({"prompt": prompt, "model": model, "system": system, "max_tokens": max_tokens,
                          "json_schema": json_schema, "effort": effort, "tag": tag, "batch": False}, 1.0)

    def batch_submit(self, requests) -> str:
        bid = f"batch_{len(self.batches) + 1}"
        self.batches[bid] = [dict(r, batch=True) for r in requests]
        return bid

    def batch_results(self, batch_id) -> dict:
        reqs = self.batches[batch_id]
        if self.batch_status != "ended":
            return {"status": self.batch_status, "results": {}}
        if not isinstance(reqs, dict):                     # answer each batch once, like the real results file
            self.batches[batch_id] = {r["custom_id"]: self._one(r, 0.5) for r in reqs}
        return {"status": "ended", "results": dict(self.batches[batch_id])}

    def spent(self, tag=None) -> float:
        return round(sum(c for t, c in self.ledger if tag is None or t == tag), 8)

    def remaining(self) -> float:
        return round(self.budget - self.spent(), 8)
