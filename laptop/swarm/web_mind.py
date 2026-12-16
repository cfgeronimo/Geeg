"""HTTP routes for chat, memory, projects, teaching knobs and custom tests (used by laptop_app).
All of these are open to the full token and the N30's phone token: it is cfg's own phone.

  GET  /models                                   who can answer in chat (auto, workers up, paid with keys)
  GET  /chat/conversations    POST {title, project}
  GET  /chat/conversations/<id>   POST /chat/conversations/<id> {title, project}   POST .../<id>/delete
  POST /chat/conversations/<id>/send {text, model, thinking: auto|true|false, web}   -> text/event-stream
  POST /chat/messages/<id>/feedback {good, lesson?}
  GET  /mind/memory?category=&q=&forgotten=1     POST {category, text, pinned}
  POST /mind/memory/<id> {text, category, pinned, forgotten}
  GET  /mind/suggestions   POST /mind/suggestions/<id> {accept, text?, category?}   POST /mind/reflect {conversation?}
  GET|POST /mind/projects   GET|POST /mind/projects/<id>   POST /mind/projects/<id>/tasks|decisions {text}
  POST /mind/tasks/<id> {done}   POST /mind/projects/<id>/files?name=<file> (raw body)
  GET  /mind/files/<id>  (download)   POST /mind/files/<id>/delete
  GET|POST /knobs {min_model_b: {kind: b}, time_weight, size_prior, hot_c, warm_c, decay_per_day, pool_cap, baseline_rate, baseline_min, swarm_off}
  GET|POST /tests/custom {kind, prompt, max_tokens, checks: {all, any, re, json, words}}   POST /tests/custom/<id>/delete
  POST /arena {prompt, kind, workers: [..]}   POST /arena/verdict {kind, winner, others}
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.parse

import cloud
import lessons
import prompts
import recall as recall_mod
import l1ctl
import media as media_mod
import coordinator as c
import screen
import threads
import tokenlog
from learner import MIN_MODEL_B, model_key
from mind import CATEGORIES

LAPTOP_WORKER = "L1"      # the laptop's own model: the one worker a personal note may go to


class Agent:
    """The phone agents' own steering, on the swarm coordinator (127.0.0.1:8771): a job part that went out by
    fingerprint runs there as an agent task with its own id, so a note or a stop for it goes through
    POST /agent/note and /agent/cancel. Only work text: personal notes never reach this (403 before it)."""

    def __init__(self, url: str, token: str, call=None):
        self.url, self.token = url.rstrip("/"), token
        self.call = call or self._http

    def _http(self, method: str, path: str, body=None):
        import urllib.request
        import urllib.error
        req = urllib.request.Request(self.url + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": "Bearer " + self.token, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read() or b"{}")
            except ValueError:
                return e.code, {}

    def running(self, wid: str) -> int | None:
        """The agent task this phone is running now, if any."""
        try:
            code, rows = self.call("GET", "/agent/tasks")
        except (OSError, ValueError):
            return None
        if code != 200 or not isinstance(rows, list):
            return None
        return max((r["id"] for r in rows if r.get("worker") == wid and r.get("state") == "running"), default=None)

    def note(self, wid: str, text: str) -> tuple[str, int | None]:
        aid = self.running(wid)
        if aid is None:
            return "idle", None
        try:
            code, out = self.call("POST", "/agent/note", {"task": aid, "note": text})
        except (OSError, ValueError):
            return "down", aid
        return ("taken" if code == 200 and out.get("taken") else "personal" if code == 400 else "ended"), aid

    def cancel(self, wid: str) -> int | None:
        aid = self.running(wid)
        if aid is None:
            return None
        try:
            code, out = self.call("POST", "/agent/cancel", {"task": aid})
        except (OSError, ValueError):
            return None
        return aid if code == 200 and out.get("taken") else None


AGENT: Agent | None = None      # set by laptop_app.main

PREFIXES = ("mind", "chat", "knobs", "models", "arena", "devices", "helm", "providers", "laptop", "image", "media", "commands", "check")


def wants(parts: list[str]) -> bool:
    return bool(parts) and (parts[0] in PREFIXES or parts[:2] == ["tests", "custom"])


def _int(s) -> int | None:
    try:
        return int(s)
    except (TypeError, ValueError):
        return None


def handle(h, method: str, parts: list[str], q: dict, ctx: dict):
    mind, engine, learner, store, tests = ctx["mind"], ctx["engine"], ctx["learner"], ctx["store"], ctx.get("tests")
    if not h.gate(True):
        return
    q = {k: urllib.parse.unquote_plus(v) for k, v in q.items()}
    b = {}
    raw_upload = method == "POST" and len(parts) == 4 and parts[:2] == ["mind", "projects"] and parts[3] == "files"
    if method == "POST" and not raw_upload:
        b = h.body()
        if b is None:
            return
    send = h.send
    try:
        # ---------- models ----------
        if parts == ["models"]:
            now = time.time()
            ws = [{"id": w["id"], "model": model_key(w.get("model")), "up": c.is_available(w, now)} for w in store.workers()]
            paid = [{"id": f"cloud-{n}", "label": f"{n} (paid)"} for n, v in cloud.available().items() if v["key_set"] and v["model"]]
            helm = ctx.get("helm")
            return send(200, {"workers": ws, "paid": paid, "helm": helm.status() if helm else None})

        # ---------- Claude at the helm ----------
        if parts == ["helm"]:
            helm = ctx.get("helm")
            if helm is None:
                return send(404, {"error": "no helm"})
            if method == "POST":
                if not h.gate(False):      # switching the brain is cfg's call, from the Desktop only
                    return
                return send(200, helm.set(b.get("on") if "on" in b else None, b.get("model"),
                                           b.get("args") if isinstance(b.get("args"), list) else None, b.get("handover_at"),
                                           b.get("api_fallback") if isinstance(b.get("api_fallback"), bool) else None))
            return send(200, helm.status())
        if parts == ["check"] and method == "POST":      # is this answer good? cheap checks, then a local judge
            if not h.gate(False):
                return
            if not isinstance(b.get("question"), str) or not isinstance(b.get("answer"), str):
                return send(400, {"error": "question and answer are needed"})
            return send(200, engine.check(b["question"], b["answer"], b.get("exact") if isinstance(b.get("exact"), str) else None,
                                          str(b.get("by") or "L1")))
        if parts == ["helm", "complete"] and method == "POST":
            # Background helpers on this laptop (the workers' teacher) borrow Claude here: work-only text, no persona,
            # no memory. They come last: a daily cap per caller, and nothing once the plan's usage passes 60%.
            helm = ctx.get("helm")
            if not h.gate(False):
                return
            if helm is None or not helm.ready():
                return send(503, {"error": "Claude isn't available", "detail": (helm.status().get("last_error") if helm else None)})
            caller = re.sub(r"[^a-z0-9_-]", "", str(b.get("caller") or "").lower())[:24]
            msgs = b.get("messages")
            if not caller or not isinstance(msgs, list) or not msgs:
                return send(400, {"error": "caller and messages are needed"})
            day = time.strftime("%Y-%m-%d")
            used = mind.setting("helm_calls", {})
            used = used if used.get("day") == day else {"day": day}
            cap = max(1, min(int(b.get("daily_cap") or 200), 200))
            if used.get(caller, 0) >= cap:
                return send(429, {"error": f"{caller} has used its {cap} calls for today"})
            if (helm.plan or {}).get("used", 0) >= 0.6:
                return send(429, {"error": "the plan's usage is past 60%, kept for chats and hand-offs"})
            used[caller] = used.get(caller, 0) + 1
            mind.set_setting("helm_calls", used)
            try:
                r = helm.complete(msgs, int(b.get("max_tokens") or 600), where="job", effort=str(b.get("effort") or "low"))
            except Exception as e:
                return send(502, {"error": str(e)[:200]})
            return send(200, {"text": r["text"], "model": r["model"], "calls_today": used[caller], "cap": cap})

        # ---------- films, music and HomeHub (docs/COMMANDS.md section 15) ----------
        med = getattr(ctx.get("engine"), "media", None)
        if parts and parts[0] in ("media", "commands") and med is None:
            return send(404, {"error": "media is not set up"})
        if parts == ["media"]:
            if method == "POST":
                if not h.gate(False):
                    return
                return send(200, med.set(b))
            return send(200, med.status())
        if parts == ["media", "suggest"]:      # one line the phone may offer ("You're 40 min into Alien"), or ""
            return send(200, {"text": med.suggest()})
        if parts == ["commands"] and method == "POST":      # the phone's fixed commands: {"name", "arg"} or {"text": what cfg said}
            cmd = (str(b.get("name") or ""), b.get("arg")) if b.get("name") else media_mod.parse(str(b.get("text") or ""))
            if not cmd or cmd[0] not in media_mod.COMMANDS:
                return send(400, {"ok": False, "error": "unknown command"})
            r = med.run(cmd[0], str(cmd[1]) if cmd[1] is not None else None)
            hub = ctx.get("hub")
            if hub is not None:
                hid = hub.log("n30" if h.auth_level() == "phone" else "desktop", str(b.get("text") or " ".join(x for x in cmd if x)),
                              {"route": "tool", "tool": "media", "product": "answer", "kind": "QUICK_ANSWER"}, ref="commands")
                hub.finish(hid, worker="Media", model="media", seconds=r["seconds"], ok=r["ok"])
            return send(200, {"ok": r["ok"], "output": r["text"], "command": r["command"]})

        # ---------- the image maker ----------
        if parts == ["image"]:
            images = getattr(ctx.get("engine"), "images", None)
            if images is None:
                return send(404, {"error": "no image maker"})
            if method == "POST":
                if not h.gate(False):      # which program and model draw pictures is cfg's call, from the Desktop only
                    return
                return send(200, images.set(b))
            return send(200, images.status())

        # ---------- the laptop's own model (L1): see it, start it, stop it ----------
        if parts[:2] == ["laptop", "model"]:
            ctl = ctx.get("l1ctl") or l1ctl
            if method == "GET" and len(parts) == 2:
                return send(200, ctl.status())
            if method == "POST" and len(parts) == 3 and parts[2] in ("start", "stop"):
                if not h.gate(False):      # cfg's call, from the Desktop only
                    return
                return send(200, ctl.start() if parts[2] == "start" else ctl.stop())
            return send(404, {"error": "not found"})

        # ---------- free cloud models attached as workers C1.. ----------
        if parts and parts[0] == "providers":
            relays = ctx.get("relays")
            if relays is None:
                return send(404, {"error": "no cloud models"})
            if not h.gate(False):          # keys and outside services: the Desktop only, never the phone token
                return
            import relay as relay_mod
            if len(parts) == 1:
                if method == "POST":
                    try:
                        return send(201, relays.save(b))
                    except (ValueError, TypeError) as e:
                        return send(400, {"error": str(e)})
                return send(200, {"providers": relays.list(), "presets": relay_mod.PRESETS, "held": sorted(learner.held)})
            if method == "POST" and len(parts) == 3 and parts[2] == "delete":
                return send(200, {"removed": relays.remove(parts[1])})
            if method == "POST" and len(parts) == 3 and parts[2] == "test":
                return send(200, relays.test(parts[1]))
            return send(404, {"error": "not found"})

        # ---------- devices: what each one is doing, its log, hold, steer, its own chat ----------
        if parts and parts[0] == "devices":
            if method == "POST" and parts[2:3] in (["feed"], ["steer"], ["tests"]) and h.auth_level() != "full":
                return send(403, {"error": "this needs the laptop's own token"})      # steering and the test feed are not the phone's to send
            return devices(send, method, parts[1:], q, b, mind, learner, store)

        # ---------- chat ----------
        if parts == ["chat", "conversations"]:
            if method == "GET":
                return send(200, mind.conversations(query=q.get("q", "")))
            return send(201, mind.new_conversation(str(b.get("title", "")), _int(b.get("project"))))
        if len(parts) >= 3 and parts[:2] == ["chat", "conversations"] and _int(parts[2]):
            cid = int(parts[2])
            if len(parts) == 3:
                if method == "GET":
                    conv = mind.conversation(cid)
                    return send(200, conv) if conv else send(404, {"error": "no such chat"})
                proj = _int(b["project"]) if "project" in b else -1
                return send(200, mind.rename_conversation(cid, b.get("title"), proj))
            if parts[3] == "delete":
                mind.delete_conversation(cid)
                return send(200, {"ok": True})
            if parts[3] == "send":
                text = str(b.get("text", "")).strip()
                if not text and not b.get("regenerate"):
                    return send(400, {"error": "empty message"})
                return stream_turn(h, engine, cid, text, b)
        if len(parts) == 4 and parts[:2] == ["chat", "messages"] and parts[3] == "feedback":
            mid = _int(parts[2])
            row = mind.q("SELECT meta FROM message WHERE id=?", (mid,))
            meta = json.loads(row[0]["meta"]) if row and row[0]["meta"] else {}
            good = bool(b.get("good"))
            if meta.get("model") and meta.get("kind"):
                learner.record_quality(meta["kind"], meta["model"], good, 2.0)
            meta["feedback"] = "good" if good else "bad"
            mind.x("UPDATE message SET meta=? WHERE id=?", (json.dumps(meta), mid))
            out = {"ok": True}
            if meta.get("memories") and meta.get("model"):      # cfg's thumb counts for the learned lessons that answer had
                lessons.record(mind, meta["memories"], prompts.family(meta["model"]), good)
            if isinstance(b.get("lesson"), str) and b["lesson"].strip():
                # a correction is evidence first; it becomes a lesson when the same thing is seen twice ("no, thanks" saves nothing)
                sy = ctx.get("sync")
                add = (lambda t: sy.suggest("LESSON", t, "seen twice in cfg's corrections")) if sy is not None and sy.linked() else None
                out["lesson"] = lessons.evidence(mind, b["lesson"], "feedback", add)
                if out["lesson"].get("memory") and add is None:
                    out["memory"] = out["lesson"]["memory"]
            return send(200, out)

        # ---------- memory ----------
        sync = ctx.get("sync")
        if parts == ["mind", "sync"] and sync is not None:      # the phone is the writer; this is its line in
            if method == "GET":
                return send(200, sync.status())
            code, out = sync.apply(b)
            return send(code, out)
        if parts == ["mind", "today"] and method == "GET" and ctx.get("today") is not None:
            return send(200, ctx["today"]())      # the today card: put together by code, refreshed in the nightly run
        rec = ctx.get("recall")
        if rec is not None and parts[:1] == ["mind"] and parts[1:] in (["chats"], ["search"], ["recall"]):
            if parts[1] == "chats" and method == "POST":      # the phone's chat history, read only, for the meaning index
                if b.get("v") != 1 or not isinstance(b.get("lines"), list):
                    return send(400, {"error": "v 1 and lines are needed"})
                rec.take_lines(b["lines"], b.get("history") if isinstance(b.get("history"), int) else None,
                               b.get("hide") if isinstance(b.get("hide"), list) else None)
            if parts[1] == "chats":
                hist = rec.mind.setting("recall_history")
                return send(200, {"have": rec.have_lines(), **({"history": hist} if hist is not None else {})})
            if parts[1] == "search" and method == "POST":     # search by meaning: memory, phone chats and old chats
                k = max(1, min(_int(b.get("k")) or 5, 10))
                label = {"memory": "memory", "n30": "chat", "import": "old_chat"}
                hits = [{"text": h["text"][:700], "source": label[h["source"]], "at": int(h["at"] * 1000) if h["at"] else None,
                         "score": max(0.0, min(1.0, h["score"])), "title": h["title"], "by": h["by"],
                         **({"rerank": h["rerank"]} if "rerank" in h else {})} for h in rec.search_wide(str(b.get("q") or ""), k)]
                return send(200, {"hits": hits, "good": recall_mod.GOOD})
            if parts[1] == "recall":                          # the Desktop's view: what is indexed; POST indexes now
                if not h.gate(False):
                    return
                if method == "POST":
                    rec.sync_memory()
                    out = {"imports": rec.import_folder(ctx["imports"]) if ctx.get("imports") else None, "vectors": rec.embed_pending(int(b.get("limit") or 400), 0.1)}
                    return send(200, dict(out, status=rec.status()))
                return send(200, rec.status())
        refl = ctx.get("reflection")
        if parts == ["mind", "reflect"] and refl is not None:   # the nightly reflection: when it last ran; POST runs it now
            if method == "POST":
                return send(200, dict(refl.run(force=True), status=refl.status()))
            return send(200, refl.status())
        if sync is not None and sync.linked() and method == "POST" and parts[:2] == ["mind", "memory"]:
            # one writer: with a phone linked, the laptop only suggests
            if len(parts) == 2:
                sg = sync.suggest(b.get("category"), str(b.get("text", "")), "cfg typed it on the laptop", explicit=True)
                return send(202, {"suggested": sg["id"], "note": "Sent to your phone to save. It shows here once the phone has it."})
            if len(parts) == 3 and _int(parts[2]) and sync.is_synced(int(parts[2])):
                return send(409, {"error": "This memory lives on your phone. Change or forget it there and it follows here."})
        if parts == ["mind", "memory"]:
            if method == "GET":
                if q.get("q"):
                    return send(200, mind.search(q["q"], limit=50, mark_used=False))
                cat = q.get("category") if q.get("category") in CATEGORIES else None
                return send(200, mind.list(cat, forgotten=q.get("forgotten") == "1"))
            return send(201, mind.add(b.get("category"), str(b.get("text", "")), source=str(b.get("source", "cfg"))[:20],
                                      pinned=bool(b.get("pinned"))))
        if len(parts) == 3 and parts[:2] == ["mind", "memory"] and _int(parts[2]):
            if method == "GET":
                m = mind.get(int(parts[2]))
                return send(200, m) if m else send(404, {"error": "no such memory"})
            return send(200, mind.update(int(parts[2]), **b))
        if parts == ["mind", "suggestions"]:
            return send(200, mind.suggestions(q.get("state", "open")))
        if len(parts) == 3 and parts[:2] == ["mind", "suggestions"] and _int(parts[2]):
            r = mind.decide(int(parts[2]), bool(b.get("accept")), b.get("text"), b.get("category"))
            return send(200, r) if r else send(404, {"error": "no open suggestion"})
        if parts == ["mind", "reflect"]:
            return send(200, engine.reflect(_int(b.get("conversation"))))

        # ---------- projects ----------
        if parts == ["mind", "projects"]:
            if method == "GET":
                return send(200, mind.projects())
            return send(201, mind.add_project(str(b.get("name", "")), str(b.get("goal", ""))))
        if len(parts) >= 3 and parts[:2] == ["mind", "projects"] and _int(parts[2]):
            pid = int(parts[2])
            if not mind.project(pid):
                return send(404, {"error": "no such project"})
            if len(parts) == 3:
                if method == "GET":
                    return send(200, mind.project(pid))
                return send(200, mind.update_project(pid, b.get("name"), b.get("goal")))
            if parts[3] == "tasks":
                return send(200, mind.add_task(pid, str(b.get("text", ""))))
            if parts[3] == "decisions":
                return send(200, mind.add_decision(pid, str(b.get("text", ""))))
            if parts[3] == "files":
                n = int(h.headers.get("Content-Length") or -1)
                if n < 0 or n > 2_000_000:
                    return send(413 if n > 0 else 411, {"error": "file must be under 2 MB"})
                return send(201, mind.put_file(pid, q.get("name", "file.txt"), h.rfile.read(n)))
        if len(parts) == 3 and parts[:2] == ["mind", "tasks"] and _int(parts[2]):
            mind.set_task(int(parts[2]), bool(b.get("done")))
            return send(200, {"ok": True})
        if len(parts) >= 3 and parts[:2] == ["mind", "files"] and _int(parts[2]):
            fid = int(parts[2])
            if len(parts) == 4 and parts[3] == "delete":
                return send(200, {"ok": mind.delete_file(fid)})
            got = mind.file(fid)
            if not got:
                return send(404, {"error": "no such file"})
            meta, data = got
            h.send_response(200)
            ctype = "text/plain; charset=utf-8" if meta["name"].rsplit(".", 1)[-1] in ("txt", "md", "py", "kt", "json", "csv", "tsv", "log") \
                else "application/octet-stream"
            h.send_header("Content-Type", ctype)
            h.send_header("Content-Disposition", f'inline; filename="{meta["name"]}"')
            h.send_header("Content-Length", str(len(data)))
            h.end_headers()
            return h.wfile.write(data)

        # ---------- teaching knobs ----------
        if parts == ["knobs"]:
            if method == "POST":
                k = dict(learner.knobs)
                if isinstance(b.get("min_model_b"), dict):
                    k["min_model_b"] = {kk: float(v) for kk, v in b["min_model_b"].items() if kk in MIN_MODEL_B}
                for name, lo, hi in (("time_weight", 0, 2), ("hot_c", 60, 110), ("warm_c", 50, 100), ("size_prior", 0, 4),
                                     ("decay_per_day", 0.5, 1), ("part_deadline_s", 30, 1200), ("pool_cap", 1, 8), ("baseline_rate", 0, 1), ("baseline_min", 5, 200)):
                    if name in b:
                        k[name] = min(hi, max(lo, float(b[name])))
                if isinstance(b.get("swarm_off"), list):      # kinds that never go to the swarm
                    k["swarm_off"] = [str(x) for x in b["swarm_off"]][:20]
                learner.knobs = k
                mind.set_setting("knobs", k)
            return send(200, {"knobs": learner.knobs, "defaults": {"min_model_b": MIN_MODEL_B, "time_weight": 0.5, "size_prior": 1.5,
                                                                    "hot_c": 90.0, "warm_c": 80.0, "decay_per_day": 0.98, "pool_cap": 4,
                                                                    "baseline_rate": 0.1, "baseline_min": 20, "swarm_off": []}})

        # ---------- custom tests + arena ----------
        if parts == ["tests", "custom"]:
            if method == "GET":
                return send(200, mind.custom_tests(q.get("kind")))
            return send(201, mind.add_custom_test(str(b.get("kind", "QUICK_ANSWER")), str(b.get("prompt", "")),
                                                  b.get("checks") or {}, int(b.get("max_tokens", 200))))
        if len(parts) == 4 and parts[:2] == ["tests", "custom"] and parts[3] == "delete":
            mind.delete_custom_test(int(parts[2]))
            return send(200, {"ok": True})
        if parts == ["arena"] and tests:
            return send(201, tests.arena(str(b.get("prompt", "")), str(b.get("kind", "chat")),
                                         [str(x) for x in b.get("workers") or []], int(b.get("max_tokens", 400))))
        if parts == ["arena", "verdict"] and tests:
            return send(200, tests.arena_verdict(str(b.get("kind", "chat")), int(b["winner"]),
                                                 [int(x) for x in b.get("others") or []]))
        return send(404, {"error": "not found"})
    except (ValueError, KeyError, TypeError) as e:
        return send(400, {"error": str(e)[:200]})


def _prompt(req: dict) -> str:
    if req.get("prompt"):
        return str(req["prompt"])
    return next((m.get("content", "") for m in reversed(req.get("messages") or []) if m.get("role") == "user"), "")



def devices(send, method, parts, q, b, mind, learner, store):
    ws = {w["id"]: w for w in store.workers()}
    now = time.time()
    held = learner.held
    live = getattr(store, "live", None)
    feed = getattr(store, "feed", None)
    if feed is None:
        feed = store.feed = threads.Feed(store.db, store.lock)
    if not parts:
        with store.lock:
            running = [dict(r) for r in store.db.execute(
                "SELECT id, state, request, worker, updated FROM tasks WHERE state IN ('assigned','running') AND worker IS NOT NULL")]
            waiting = [dict(r) for r in store.db.execute(
                "SELECT want_worker w, COUNT(*) n FROM tasks WHERE state='queued' AND want_worker IS NOT NULL GROUP BY want_worker")]
            day = [dict(r) for r in store.db.execute(
                "SELECT worker w, SUM(state='completed') ok, SUM(state='failed') bad FROM tasks "
                "WHERE worker IS NOT NULL AND updated>? GROUP BY worker", (now - 86400,))]
        speed = {r["worker"]: r for r in learner.table()["speed"]}
        out = []
        for wid, w in ws.items():
            cur = next((t for t in running if t["worker"] == wid), None)
            doing = None
            if cur:
                req = json.loads(cur["request"])
                doing = {"task": cur["id"], "kind": req.get("kind"), "job": req.get("job"),
                         "prompt": _prompt(req)[:200], "seconds": round(now - cur["updated"])}
            sp = speed.get(wid) or {}
            up = c.is_available(w, now)
            out.append({"id": wid, "model": model_key(w.get("model")), "ram_gb": w.get("ram_gb"), "up": up,
                        "note": w.get("last_error"), "last_seen": w.get("last_seen"), "held": wid in held,
                        "status": "off" if not up else "working" if doing else "on hold" if wid in held else "idle",
                        "doing": doing, "testing": feed.testing(wid), "temp_c": sp.get("temp_c"), "tg_tps": sp.get("tg_tps"),
                        "waiting": next((x["n"] for x in waiting if x["w"] == wid), 0),
                        "day": next(({"ok": x["ok"] or 0, "bad": x["bad"] or 0} for x in day if x["w"] == wid), {"ok": 0, "bad": 0})})
        return send(200, out)
    wid = parts[0]
    if wid not in ws:
        return send(404, {"error": "no such device"})
    act = parts[1] if len(parts) > 1 else ""
    if act == "thread" and method == "GET":      # this device as a thread: its tasks with thinking and answer, the live one, its test run
        return send(200, threads.thread(store, wid, live, feed, _int(q.get("limit")) or 30, _prompt))
    if act == "live" and method == "GET":        # only what is new since the page last looked: thinking, text, test lines
        e = live.of_worker(wid) if live else None
        same = e is not None and str(e["task"]) == str(q.get("task") or "")
        return send(200, {"live": live.view(e, _int(q.get("text")) or 0 if same else 0, _int(q.get("thinking")) or 0 if same else 0) if live else None,
                          "feed": feed.since(wid, _int(q.get("feed")) or 0), "testing": feed.testing(wid)})
    if act == "feed" and parts[2:] == ["ask"] and method == "GET":      # a test runner asks, between cases, whether cfg said stop or skip
        return send(200, feed.take(wid, q.get("run", "")))
    if act == "feed" and method == "GET":
        return send(200, feed.since(wid, _int(q.get("after")) or 0))
    if act == "feed" and method == "POST":       # the test farm and the eval loop tell what this phone is doing (made-up test data only)
        return send(201, {"added": feed.add(wid, b.get("lines") if isinstance(b.get("lines"), list) else b)})
    if act == "tests" and method == "POST":      # cfg's word to the run on this phone: {"stop": true} or {"skip": "<case>"}
        what = {"stop": True} if b.get("stop") else {"skip": str(b["skip"])} if b.get("skip") else None
        if what is None:
            return send(400, {"error": "need stop or skip"})
        feed.tell(wid, what)
        feed.add(wid, {"source": (feed.testing(wid) or {}).get("source"), "run": (feed.testing(wid) or {}).get("run"), "kind": "log",
                       "text": "cfg: stop the tests on this phone" if b.get("stop") else f"cfg: skip {what['skip']}"})
        return send(200, {"told": what})
    if act == "steer" and method == "POST":      # like a note to Claude mid-answer: tied to the task cfg is looking at
        text = str(b.get("text") or "").strip()
        if not text:
            return send(400, {"error": "need text"})
        if wid != LAPTOP_WORKER:
            why = screen.looks_personal(text)
            if why:      # a worker phone never gets personal text, the same rule as for tasks
                return send(403, {"error": f"That stays on the laptop: it holds {why}, and {wid} is a worker phone. Send it to L1 instead."})
        task = _int(b.get("task"))
        if task is not None:
            outcome, tid = live.steer(wid, text, task) if live else ("idle", None)
            if outcome == "taken":
                return send(200, {"steered": tid})
            msg = {"ended": f"Task #{task} finished before your note arrived. Send it again to make it a follow-up to #{task}.",
                   "other": f"{wid} has moved on to task #{tid}; your note was for #{task}. Nothing was sent.",
                   "full": f"Task #{task} already took {threads.STEER_MAX} notes. Send this as a follow-up when it finishes.",
                   "idle": f"Task #{task} is not being written on {wid} now. Send it again to make it a follow-up to #{task}."}[outcome]
            with store.lock:
                cur = store.db.execute("SELECT id FROM tasks WHERE worker=? AND state='running'", (wid,)).fetchone()
            if outcome in ("idle", "other") and cur and live and not any(e["task"] == cur["id"] and not e["done"] for e in list(live.tasks.values())):
                # a job part its own phone agent runs: the note goes to that agent, which rewrites the answer with it
                got, aid = AGENT.note(wid, text) if AGENT is not None else ("down", None)
                if got == "taken":
                    return send(200, {"steered": cur["id"], "agent_task": aid})
                msg = {"idle": f"Task #{cur['id']} on {wid} just finished on the phone. Nothing was sent.",
                       "ended": f"Task #{cur['id']} on {wid} ended before your note arrived. Nothing was sent.",
                       "personal": f"The phone agent refused that note as personal. Send it to L1 instead.",
                       "down": f"Task #{cur['id']} on {wid} runs on its phone agent, and the swarm coordinator did not answer. Nothing was sent."}[got]
                outcome = "agent"
            return send(409, {"error": msg, "outcome": outcome, "task": tid, "follow": task if outcome in ("ended", "idle", "full") else None})
        req = {"prompt": text, "kind": str(b.get("kind") or "chat"), "max_tokens": int(b.get("max_tokens") or 400), "source": "manual"}
        follow = _int(b.get("follow"))
        if follow is not None:      # a follow-up: the earlier task's question and answer come along as earlier turns
            with store.lock:
                r = store.db.execute("SELECT request, result FROM tasks WHERE id=?", (follow,)).fetchone()
            if r:
                prev = json.loads(r["request"])
                try:
                    got = json.loads(r["result"] or "{}").get("text") or ""
                except ValueError:
                    got = ""
                req = {**req, "messages": [{"role": "user", "content": _prompt(prev)}]
                       + ([{"role": "assistant", "content": got[-threads.TAIL_CHARS:]}] if got.strip() else [])
                       + [{"role": "user", "content": f"Follow-up about your answer above (keep the same subject): {text}"}], "follow": follow}
                req.pop("prompt")
                if wid != LAPTOP_WORKER and screen.looks_personal(" ".join(m["content"] for m in req["messages"])):
                    return send(403, {"error": f"That stays on the laptop: task #{follow} holds something personal, and {wid} is a worker phone."})
        tid = store.add_task(req, want_worker=wid, max_attempts=1)
        return send(201, {"task": tid})
    if act == "log" and method == "GET":
        after = float(q.get("after") or 0)
        with store.lock:
            rows = [dict(r) for r in store.db.execute(
                "SELECT e.at, e.task_id, e.from_state, e.to_state, e.note, t.request, t.error FROM task_events e "
                "JOIN tasks t ON t.id=e.task_id WHERE (t.worker=? OR t.want_worker=?) AND e.at>? ORDER BY e.at DESC LIMIT 200",
                (wid, wid, after))]
        out = []
        for r in reversed(rows):
            req = json.loads(r["request"])
            out.append({"at": r["at"], "task": r["task_id"], "from": r["from_state"], "to": r["to_state"], "note": r["note"],
                        "kind": req.get("kind"), "prompt": _prompt(req)[:120],
                        "error": r["error"] if r["to_state"] in ("failed", "queued") else None})
        return send(200, out)
    if method != "POST":
        return send(404, {"error": "not found"})
    if act == "hold":
        k = dict(learner.knobs)
        hs = set(k.get("held") or [])
        hs.add(wid) if b.get("on", True) else hs.discard(wid)
        k["held"] = sorted(hs)
        learner.knobs = k
        mind.set_setting("knobs", k)
        return send(200, {"id": wid, "held": wid in hs})
    if act == "task":
        text = str(b.get("prompt") or "").strip()
        if not text:
            return send(400, {"error": "need prompt"})
        if wid != LAPTOP_WORKER and screen.looks_personal(text):
            return send(403, {"error": f"That stays on the laptop: it holds {screen.looks_personal(text)}, and {wid} is a worker phone."})
        tid = store.add_task({"prompt": text, "kind": str(b.get("kind") or "chat"),
                              "max_tokens": int(b.get("max_tokens") or 400), "source": "manual"}, want_worker=wid, max_attempts=1)
        return send(201, {"task": tid})
    if act == "stop":      # cancel what it is doing and what waits for it by name; the stream is closed too (threads.watch_cancels)
        with store.lock:
            ids = [r["id"] for r in store.db.execute(
                "SELECT id FROM tasks WHERE (worker=? AND state IN ('assigned','running')) OR (want_worker=? AND state='queued')",
                (wid, wid))]
        done = [t for t in ids if store.transition(t, "cancelled", f"stopped on {wid} by cfg", expect=set(c.STATES) - c.FINAL)]
        if live:
            for t in done:
                live.cancel(t)
        aid = AGENT.cancel(wid) if AGENT is not None and wid != LAPTOP_WORKER else None      # a job part on the phone's own agent
        return send(200, {"cancelled": done, **({"agent_task": aid} if aid else {})})
    if act == "chat":      # this device's own chat: one conversation per device, kept
        chats = mind.setting("device_chats", {}) or {}
        conv = mind.conversation(int(chats[wid])) if chats.get(wid) else None
        if not conv or b.get("new"):
            conv = mind.new_conversation(f"Direct: {wid}")
            chats[wid] = conv["id"]
            mind.set_setting("device_chats", chats)
        return send(200, conv)
    return send(404, {"error": "not found"})


def stream_turn(h, engine, cid: int, text: str, b: dict):
    h.send_response(200)
    h.send_header("Content-Type", "text/event-stream")
    h.send_header("Cache-Control", "no-cache")
    h.send_header("X-Accel-Buffering", "no")
    h.end_headers()
    stop = threading.Event()
    lock = threading.Lock()

    def emit(event: str, data: dict):
        if stop.is_set():
            return
        try:
            with lock:
                h.wfile.write(f"event: {event}\ndata: {json.dumps(data)}\n\n".encode())
                h.wfile.flush()
        except OSError:
            stop.set()     # the page pressed Stop or closed: end the model stream too

    opts = {"raw": bool(b.get("raw")), "model": b.get("model") or "auto", "thinking": b.get("thinking", "auto"), "web": bool(b.get("web")),
            "max_tokens": b.get("max_tokens") or (3000 if b.get("thinking") is True else 1200),
            "regenerate": bool(b.get("regenerate")), "edit_of": _int(b.get("edit_of"))}
    with tokenlog.tag(source="desktop"):
        engine.turn(cid, text, opts, emit, stop)
