"""The testing agent's routes in the laptop app. Full token for all; the N30's phone token only for the four POSTs
marked [phone] (cfg Dec 17: the same Test agent inside the N30 app; the key and tools stay on the laptop).

    GET  /testagent                               models, the default pick, spend under "test-agent"
    GET  /testagent/conversations[?q=]            the chat list, newest first
    POST /testagent/conversations                 a new chat -> {"id", "title"}  [phone]
    GET  /testagent/conversations/<id>            the chat for the page (user turns, answers with their steps)
    POST /testagent/conversations/<id>            {"title"} renames it
    POST /testagent/conversations/<id>/delete
    POST /testagent/conversations/<id>/send       {"text", "model", "effort", "edit_of"?, "retry"?} -> text/event-stream  [phone]
    POST /testagent/conversations/<id>/stop  [phone]
    POST /testagent/approvals/<aid>               {"answer": "yes"|"no"}: cfg's tap on a Yes / No card  [phone]

The stream's events are testagent.Agent.turn's (text, thinking, tool, tool_done, approval, note, error, done);
an approval event's card id is its "id".
Closing the page or pressing Stop ends the model's stream too.
"""
from __future__ import annotations

import json
import threading
import urllib.parse

import testagent as ta

AGENT: ta.Agent | None = None
_LOCK = threading.Lock()


def agent() -> ta.Agent:
    global AGENT
    with _LOCK:
        if AGENT is None:
            AGENT = ta.Agent()
        return AGENT


def phone_may(parts: list[str]) -> bool:
    """POST routes the N30's phone token may use: new chat, send, stop, answer a card. Nothing that lists, reads,
    renames or deletes chats."""
    r = parts[1:]
    return (r == ["conversations"] or (len(r) == 3 and r[0] == "conversations" and r[2] in ("send", "stop"))
            or (len(r) == 2 and r[0] == "approvals"))


def wants(parts: list[str]) -> bool:
    return bool(parts) and parts[0] == "testagent"


def _int(s) -> int | None:
    try:
        return int(s)
    except (TypeError, ValueError):
        return None


def handle(h, method: str, parts: list[str], q: dict, b: dict | None, ag: ta.Agent | None = None):
    ag = ag or agent()
    send = h.send
    rest = parts[1:]
    if rest == [] and method == "GET":
        spent = None
        try:
            spent = round(float(ag.api.spent(ta.TAG)), 4)
        except Exception:      # noqa: BLE001 - no key or no ledger yet: the page shows "not measured"
            pass
        pick = ag.role("test_agent")
        return send(200, {"models": [{"id": m, "label": ta.MODEL_LABELS[m]} for m in ta.MODELS],
                          "default": pick["model"], "planner": ag.role("test_agent_planner")["model"],
                          "spent_usd": spent})
    if rest == ["conversations"]:
        if method == "GET":
            return send(200, ag.conversations(urllib.parse.unquote_plus(q.get("q", "")) if q else ""))
        return send(200, ag.new_conversation(str((b or {}).get("title") or "")))
    if len(rest) >= 2 and rest[0] == "conversations":
        cid = _int(rest[1])
        if cid is None or not ag.exists(cid):
            return send(404, {"error": "no such chat"})
        act = rest[2] if len(rest) > 2 else ""
        if not act:
            if method == "GET":
                return send(200, ag.view(cid))
            if b and str(b.get("title") or "").strip():
                ag.rename(cid, b["title"])
            return send(200, {"ok": True})
        if method != "POST":
            return send(405, {"error": "POST only"})
        if act == "delete":
            ag.delete(cid)
            return send(200, {"ok": True})
        if act == "stop":
            return send(200, {"stopped": ag.stop(cid)})
        if act == "send":
            return stream(h, ag, cid, b or {})
    if len(rest) == 2 and rest[0] == "approvals" and method == "POST":
        ans = str((b or {}).get("answer") or "").lower()
        if ans not in ("yes", "no"):
            return send(400, {"error": "answer must be yes or no"})
        try:
            return send(200, ag.answer_approval(rest[1], ans == "yes"))
        except KeyError:
            return send(404, {"error": "no such card"})
    return send(404, {"error": "not found"})


def stream(h, ag: ta.Agent, cid: int, b: dict):
    h.send_response(200)
    h.send_header("Content-Type", "text/event-stream")
    h.send_header("Cache-Control", "no-cache")
    h.send_header("X-Accel-Buffering", "no")
    h.end_headers()
    cancel = threading.Event()
    lock = threading.Lock()

    def emit(event: str, data: dict):
        if cancel.is_set():
            return
        try:
            with lock:
                h.wfile.write(f"event: {event}\ndata: {json.dumps(data)}\n\n".encode())
                h.wfile.flush()
        except OSError:
            cancel.set()      # the page closed or pressed Stop: end the model's stream too

    model = str(b.get("model") or "auto")
    effort = b.get("effort") if b.get("effort") in ("low", "medium", "high", "xhigh", "max") else None
    ag.turn(cid, str(b.get("text") or ""), model=model, effort=effort, emit=emit, cancel=cancel,
            edit_of=_int(b.get("edit_of")), retry=bool(b.get("retry")))
