"""Geeg Desktop's API for chat, memory, projects and files, the laptop model, learning knobs and tests.
Called from laptop_app's handler before its own routes; returns True when it answered.

  POST /chat/send            {"chat"?, "text", "model": auto|laptop|phones|swarm|cloud-*, "thinking"?, "regenerate"?}
                             -> application/x-ndjson, one event per line (see chat.py); closing the
                             connection is Stop (what was written so far is kept, marked stopped)
  POST /chat/feedback        {"msg", "good", "note"?}   thumbs up/down; a note becomes a lesson
  GET  /chats[?q=], GET /chats/<id>, POST /chats/<id>/delete
  GET  /mind/memory[?category=&q=], POST /mind/memory {"text","category"?,"pinned"?}
  POST /mind/memory/<id> {"text"?,"category"?,"pinned"?}, POST /mind/memory/<id>/forget
  GET  /mind/log[?chat=], POST /mind/import {"items": [{"category","text"}]}            (phone ok)
  GET|POST /projects, GET|POST /projects/<id>, POST /projects/<id>/tasks|decisions {"text"},
  POST /projects/tasks/<tid> {"done"}
  GET|PUT-as-POST /files/<project>/<name> (raw bytes), POST /files/<project>/<name>/delete
  GET  /laptop/model, POST /laptop/model/start {"model", "ctx"?}, /laptop/model/stop, /laptop/model/config
  GET|POST /learning/settings, POST /learning/quality {"kind","model","ok","bad"}
  GET  /tests/suites, POST /tests/custom {"kind","p","t","all"|"any"|"re"|"words"|"json"},
  POST /tests/custom/<id>/delete, POST /tests/quick {"kind","worker"}, POST /tests/compare {"prompt","workers"}
"""
from __future__ import annotations

import json
import mimetypes
import urllib.parse

import laptop_model as lm


def _u(s: str) -> str:
    return urllib.parse.unquote_plus(s or "")


def stream_events(h, events):
    h.send_response(200)
    h.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
    h.send_header("Cache-Control", "no-store")
    h.send_header("X-Accel-Buffering", "no")
    h.end_headers()
    try:
        for ev in events:
            h.wfile.write(json.dumps(ev, ensure_ascii=False).encode() + b"\n")
            h.wfile.flush()
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
        events.close()       # Stop: the engine keeps what it had, marked stopped
    h.close_connection = True


def handle_get(h, parts, q, ctx) -> bool:
    mind, engine, tests, learner = ctx["mind"], ctx["engine"], ctx["tests"], ctx["learner"]
    if parts == ["chats"]:
        return h.gate(False) and h.send(200, mind.chats(q=_u(q.get("q", "")))) or True
    if len(parts) == 2 and parts[0] == "chats":
        if h.gate(False):
            c = mind.chat(_u(parts[1]))
            h.send(200, c) if c else h.send(404, {"error": "no such chat"})
        return True
    if parts == ["mind", "memory"]:
        if h.gate(False):
            cat = q.get("category") or None
            h.send(200, {"items": mind.list(cat, _u(q.get("q", ""))), "counts": mind.counts(),
                         "core": [m["id"] for m in mind.core()]})
        return True
    if parts == ["mind", "log"]:
        return h.gate(False) and h.send(200, mind.logs(chat=_u(q.get("chat", "")) or None)) or True
    if parts == ["projects"]:
        return h.gate(False) and h.send(200, mind.projects()) or True
    if len(parts) == 2 and parts[0] == "projects" and parts[1].isdigit():
        if h.gate(False):
            p = mind.project(int(parts[1]))
            h.send(200, p) if p else h.send(404, {"error": "no such project"})
        return True
    if len(parts) == 3 and parts[0] == "files" and parts[1].isdigit():
        if not h.gate(True):
            return True
        try:
            path = mind.file_path(int(parts[1]), _u(parts[2]))
        except ValueError:
            path = None
        if not path or not path.exists():
            h.send(404, {"error": "no such file"})
            return True
        data = path.read_bytes()
        h.send_response(200)
        h.send_header("Content-Type", mimetypes.guess_type(path.name)[0] or "application/octet-stream")
        h.send_header("Content-Length", str(len(data)))
        h.send_header("Content-Disposition", f"inline; filename*=UTF-8''{urllib.parse.quote(path.name)}")
        h.end_headers()
        h.wfile.write(data)
        return True
    if parts == ["laptop", "model"]:
        return h.gate(False) and h.send(200, dict(lm.status(), files=lm.gguf_files())) or True
    if parts == ["learning", "settings"]:
        return h.gate(False) and h.send(200, learner.settings()) or True
    if parts == ["tests", "suites"] and tests:
        return h.gate(False) and h.send(200, tests.suites()) or True
    return False


def handle_post(h, parts, ctx) -> bool:
    mind, engine, tests, learner, vault = ctx["mind"], ctx["engine"], ctx["tests"], ctx["learner"], ctx["vault"]
    # raw uploads first: their body is not JSON
    if len(parts) == 3 and parts[0] == "files" and parts[1].isdigit():
        if not h.gate(False):
            return True
        n = int(h.headers.get("Content-Length") or -1)
        if n < 0:
            h.send(411, {"error": "need Content-Length"})
            return True
        try:
            h.send(201, mind.put_file(int(parts[1]), _u(parts[2]), h.rfile, n))
        except ValueError as e:
            h.send(400, {"error": str(e)})
        return True
    routes = {("chat", "send"), ("chat", "feedback"), ("mind", "memory"), ("mind", "import"), ("projects",),
              ("laptop", "model", "start"), ("laptop", "model", "stop"), ("laptop", "model", "config"),
              ("learning", "settings"), ("learning", "quality"), ("tests", "custom"), ("tests", "quick"),
              ("tests", "compare")}
    key = tuple(parts)
    dynamic = (parts[:1] in (["chats"], ["projects"], ["files"]) or parts[:2] in (["mind", "memory"], ["tests", "custom"]))
    if key not in routes and not dynamic:
        return False
    if not h.gate(parts == ["mind", "import"]):
        return True
    b = h.body()
    if b is None:
        return True
    try:
        if parts == ["chat", "send"]:
            th = b.get("thinking")
            stream_events(h, engine.run(b.get("chat"), str(b.get("text") or ""), str(b.get("model") or "auto"),
                                        None if th is None else bool(th), bool(b.get("regenerate")),
                                        int(b.get("max_tokens") or 2048)))
            return True
        if parts == ["chat", "feedback"]:
            return h.send(200, engine.feedback(int(b["msg"]), bool(b.get("good")), str(b.get("note") or ""))) or True
        if len(parts) == 3 and parts[0] == "chats" and parts[2] == "delete":
            return h.send(200, {"ok": mind.delete_chat(_u(parts[1]))}) or True
        if parts == ["mind", "memory"]:
            return h.send(201, mind.add(str(b.get("text", "")), b.get("category"), source=b.get("source") or "teach",
                                        pinned=bool(b.get("pinned")))) or True
        if len(parts) == 3 and parts[:2] == ["mind", "memory"] and parts[2].isdigit():
            r = mind.update(int(parts[2]), b.get("text"), b.get("category"), b.get("pinned"))
            return (h.send(200, r) if r else h.send(404, {"error": "no such memory"})) or True
        if len(parts) == 4 and parts[:2] == ["mind", "memory"] and parts[3] == "forget":
            return h.send(200, {"ok": mind.forget(int(parts[2]))}) or True
        if parts == ["mind", "import"]:
            return h.send(200, {"added": mind.import_items(b.get("items") or [], str(b.get("source") or "n30"))}) or True
        if parts == ["projects"]:
            return h.send(201, mind.add_project(str(b.get("name", "")), str(b.get("note", "")))) or True
        if len(parts) == 2 and parts[0] == "projects" and parts[1].isdigit():
            r = mind.update_project(int(parts[1]), b.get("name"), b.get("note"))
            return (h.send(200, r) if r else h.send(404, {"error": "no such project"})) or True
        if len(parts) == 3 and parts[0] == "projects" and parts[1].isdigit() and parts[2] in ("tasks", "decisions"):
            if not str(b.get("text", "")).strip():
                return h.send(400, {"error": "write something first"}) or True
            if parts[2] == "tasks":
                return h.send(201, mind.add_task(int(parts[1]), str(b["text"]))) or True
            mind.add_decision(int(parts[1]), str(b["text"]))
            return h.send(201, mind.project(int(parts[1]))) or True
        if len(parts) == 3 and parts[:2] == ["projects", "tasks"] and parts[2].isdigit():
            mind.set_task(int(parts[2]), bool(b.get("done")))
            return h.send(200, {"ok": True}) or True
        if len(parts) == 4 and parts[0] == "files" and parts[3] == "delete":
            return h.send(200, {"ok": mind.delete_file(int(parts[1]), _u(parts[2]))}) or True
        if parts == ["laptop", "model", "config"]:
            return h.send(200, lm.save_config(b)) or True
        if parts == ["laptop", "model", "start"]:
            if b:
                lm.save_config({k: v for k, v in b.items() if k != "model"})
            return h.send(202, lm.start(b.get("model"))) or True
        if parts == ["laptop", "model", "stop"]:
            return h.send(200, lm.stop()) or True
        if parts == ["learning", "settings"]:
            return h.send(200, learner.set_settings(b)) or True
        if parts == ["learning", "quality"]:
            learner.set_quality(str(b["kind"]), str(b["model"]), b.get("ok"), b.get("bad"))
            return h.send(200, learner.table()) or True
        if parts == ["tests", "custom"]:
            return h.send(201, tests.add_custom(str(b.get("kind") or "chat"), b)) or True
        if len(parts) == 4 and parts[:2] == ["tests", "custom"] and parts[3] == "delete":
            return h.send(200, {"ok": tests.delete_custom(int(parts[2]))}) or True
        if parts == ["tests", "quick"]:
            return h.send(201, tests.quick(str(b.get("kind") or ""), str(b.get("worker") or ""))) or True
        if parts == ["tests", "compare"]:
            ws = [str(w) for w in b.get("workers") or []]
            return h.send(201, tests.compare(str(b.get("prompt") or ""), ws, int(b.get("max_tokens") or 400),
                                             bool(b.get("thinking")))) or True
    except (ValueError, KeyError, TypeError, RuntimeError) as e:
        h.send(400, {"error": str(e) or e.__class__.__name__})
        return True
    h.send(404, {"error": "not found"})
    return True
