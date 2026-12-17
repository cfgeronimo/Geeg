"""Geeg laptop app (roadmap phases 18, 20, 21, 22). Standard library + sqlite3 only.

The laptop is an extension of Geeg on the N30: the phone hands it heavier work, the laptop runs it on
its own model server (worker L1, llama-server on :8091) or spreads it over the worker phones, learns
which worker and model suit each kind of task, and hands the answer back.

It is built on top of coordinator.py (PR 5) and does not change it: same SQLite file, same task
states, same worker registry and HTTP API. Run this INSTEAD of coordinator.py, never both at once.

  learner.py    which worker/model gets a task (quality per kind+model, speed per worker, heat)
  jobs          phase 21: plan -> parts on several workers -> a different worker checks each -> merge
  /handoff      phase 22: the N30 sends a task or job, long-polls progress, sends thumbs up/down
  /v1/...       OpenAI-compatible, so the N30's LaptopClient and Open WebUI can use the swarm as a model
  /             phase 20: Geeg Desktop page (workers, why-this-worker, tasks, jobs, what it learned)

Extra API (on top of coordinator.py's):
  POST /handoff                {"text": "...", "kind": "LONG_RESEARCH", "swarm": false, "max_tokens": 512,
                                "needs_approval": false}  -> {"id": "t12" | "j3", "state": ...}
  GET  /handoff/<id>?since=<state>&wait=25   long-poll: returns when the state differs from `since`
  POST /handoff/<id>/cancel
  POST /handoff/<id>/feedback  {"good": true}     cfg's verdict, learned with double weight
  POST /jobs                   {"goal": "...", "parts": ["...", ...]?, "kind": "research", "check": true}
  GET  /jobs, GET /jobs/<n>
  GET  /learning[?kind=LONG_RESEARCH]
  GET  /v1/models, POST /v1/chat/completions (model geeg-auto | geeg-swarm | geeg-<KIND> | cloud-<name>; stream ok)
  GET|POST /persona            who Geeg is on both devices; {"teach": "..."} adds a lesson     (phone ok)
  POST /archive/chats          compacted chat from the N30 -> 5 TB drive; GET /archive/chats?q=  (phone ok)
  GET  /archive/chats/<id>                                                                     (phone ok)
  POST /backup/<device>/<name> raw bytes, optional X-Sha256 header; last 7 kept                (phone ok)
  GET  /storage                drive usage and backups
  GET|POST /experiments, POST /experiments/<id>/<trial|promoted|retired>,
  POST /experiments/evaluate {"kind"}, GET /experiments/swaps
  GET  /cloud                  which paid models have keys (used only when cfg names one: "cloud": "claude")
  GET|POST /tests              test runs; POST {"exp_id", "worker"} or {"all": true}; GET /tests/suites
  POST /experiments/<id>/load {"worker"}   load that trial model on a phone (provision push-model + serve)
  GET  /pair                   what the N30 needs to connect (address + phone token)

Tokens: GEEG_SWARM_TOKEN opens everything. GEEG_PHONE_TOKEN (optional, for the N30) opens only
/handoff and /v1. Home network only, like coordinator.py.
"""
from __future__ import annotations

import contextlib
import hmac
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
from http.server import ThreadingHTTPServer
from pathlib import Path

import cloud
import coordinator as c
import swap
from testsuite import SUITES, TestRunner
from experiments import Experiments
from learner import DEFAULT_KIND, MIN_MODEL_B, Learner, model_key, model_size_b, req_tokens
from vault import Vault
import web_mind
import web_testagent
import chat
import prompts
import products
import screen
import l1ctl
import heavy
import crashlog
import precompute
import ctxsend
import threads
import tokenlog
from imagegen import Images
from memsync import Sync
import ladder as ladder_mod
from ladder import Ladder
import media as media_mod
from media import Media
from reflect import Reflection
import recall as recall_mod
from recall import Recall, http_rerank
from mind import http_embed
from chat import ChatEngine
from helm import Helm
from relay import Relays
from triage import Triage
from hub import HELPERS, Hub
from mind import Mind

HERE = Path(__file__).resolve().parent
LAPTOP_ID = "L1"
LAPTOP_URL = os.environ.get("GEEG_LAPTOP_MODEL_URL", "http://127.0.0.1:8091")
MAX_PARTS = 6
PRODUCT_TYPES = {".md": "text/markdown; charset=utf-8", ".html": "text/html; charset=utf-8", ".csv": "text/csv; charset=utf-8",
                 ".py": "text/plain; charset=utf-8", ".txt": "text/plain; charset=utf-8", ".png": "image/png",
                 ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                 ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}
L1_OFF_FILE = Path(os.environ.get("GEEG_ROOT", r"C:\Geeg")) / "l1.off"
SIM_MODEL = os.environ.get("GEEG_L1_SIM_MODEL", "haiku")      # the Claude model that stands in for the laptop model in tests
SIM_SYSTEM = ("You are standing in for a small local 9-billion-parameter model in a test of a home assistant. Answer the way such a "
              "model would: plainly and briefly, with no tools, no web and no thinking aloud, at most 400 tokens.")


def l1_off() -> bool:
    """cfg, Dec 16 14:57Z: "avoid testing with laptop model ... keep laptop requests to claude but use a model that acts
    similar to the local model to simulate testing". While C:\\Geeg\\l1.off exists (or GEEG_L1_OFF=1) nothing is sent
    to the laptop model: cfg's requests go to Claude, and work routed to the laptop model is answered by SIM_MODEL,
    marked simulated. Delete the file to turn the laptop model back on."""
    if os.environ.get("GEEG_L1_OFF") in ("0", "1"):
        return os.environ["GEEG_L1_OFF"] == "1"
    return "unittest" not in sys.modules and L1_OFF_FILE.exists()      # tests never read the laptop's real switch


HANDOFF = "laptop app hand-off"      # the heavy lock's holder name while a hand-off from the phone runs
L1_REST_S = 10              # the pause between two answers of the laptop model (knob l1_rest_s)
V1_QUEUE_S = 45             # how long a hand-off waits for its turn and for the heavy lock
V1_QUEUE_CALL_S = 8         # the same in a live call, where cfg is listening to silence
V1_JOB_WAIT_S = 140         # how long an N30 hand-off waits for a swarm job before the brain answers alone
PART_DEADLINE_S = 90       # a job part that runs longer than this on one worker is moved
WAIT_MAX_S = 30
HEAT_EVERY_S = 30

JOB_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY AUTOINCREMENT, created REAL, updated REAL, state TEXT NOT NULL, kind TEXT,
  goal TEXT NOT NULL, check_parts INTEGER DEFAULT 1, plan_task INTEGER, merge_task INTEGER,
  max_tokens INTEGER DEFAULT 400, result TEXT, error TEXT, source TEXT);
CREATE TABLE IF NOT EXISTS job_parts (
  job_id INTEGER, idx INTEGER, prompt TEXT, task_id INTEGER, check_task INTEGER, redo INTEGER DEFAULT 0,
  verdict TEXT, PRIMARY KEY(job_id, idx));
"""
JOB_FINAL = {"done", "failed", "cancelled"}

PLAN_PROMPT = (
    "Split this job into at most {n} parts that small models can each do alone "
    "(research one angle, extract, draft one section). Reply with only JSON: a list of objects "
    '{{"instruction": a complete instruction, "kind": one of {kinds}, "depends_on": [numbers of earlier parts '
    "whose results this part needs, counted from 1]}}. Use the lightest kind that fits. "
    "Together the parts must cover everything the job asks for: one part for each thing it names "
    "(for example cost, lifespan and safety are three parts). "
    "Keep it to as few parts as that needs: do not add separate extract-then-draft steps for the same thing, "
    "because the answers are combined and written up afterwards anyway. "
    "If it cannot be split, reply with a one-item list.\n\nJob: {goal}")
CHECK_PROMPT = (
    "You check another model's work. Instruction:\n{task}\n\nAnswer:\n{answer}\n\n"
    "Does the answer do everything the instruction asks, without obvious errors? "
    "Fail it if it leaves out something the instruction names or stops mid-sentence. "
    'Reply with only JSON: {{"verdict": "pass" or "fail", "reason": one short reason}}.')
JUDGE_PROMPT = (
    "Two answers to the same job. Which one is better: more complete, more correct, clearer?\n\nJob: {goal}\n\n"
    "Answer A:\n{a}\n\nAnswer B:\n{b}\n\n"
    'Reply with only JSON: {{"better": "A", "B" or "same"}}.')
JUDGE_FORMAT = {"type": "json_schema", "json_schema": {"name": "judge", "strict": True, "schema": {
    "type": "object", "required": ["better"], "additionalProperties": False,
    "properties": {"better": {"type": "string", "enum": ["A", "B", "same"]}}}}}
PART_KINDS = ["extract", "classify", "summarize", "research", "draft"]
PLAN_FORMAT = {"type": "json_schema", "json_schema": {"name": "plan", "strict": True, "schema": {
    "type": "array", "minItems": 1, "maxItems": MAX_PARTS, "items": {
        "type": "object", "required": ["instruction", "kind", "depends_on"], "additionalProperties": False,
        "properties": {"instruction": {"type": "string"}, "kind": {"type": "string", "enum": PART_KINDS},
                       "depends_on": {"type": "array", "items": {"type": "integer"}}}}}}}
CHECK_FORMAT = {"type": "json_schema", "json_schema": {"name": "check", "strict": True, "schema": {
    "type": "object", "required": ["verdict", "reason"], "additionalProperties": False,
    "properties": {"verdict": {"type": "string", "enum": ["pass", "fail"]}, "reason": {"type": "string"}}}}}
_REFUSAL = re.compile(r"^\W*(i('m| am) (sorry|unable)|i can(no|')t (help|assist|do)|as an ai\b|sorry, (but )?i)", re.I)


def forget_api_key(keyfile: Path) -> bool:
    """cfg dropped the API route (2026-12-16): remove the Anthropic key an earlier version stored."""
    try:
        keys = json.loads(keyfile.read_text())
    except (OSError, ValueError):
        return False
    if "anthropic" not in keys:
        return False
    keys.pop("anthropic")
    keyfile.write_text(json.dumps(keys))
    return True


def is_cloud(wid: str | None) -> bool:
    """C1, C2…: a hosted model attached through relay.py."""
    return bool(wid) and wid[0] == "C" and wid[1:].isdigit()


def hard_check(text: str, finish: str | None = None) -> str | None:
    """Free checks before any model is asked: returns why the answer is unusable, or None."""
    t = (text or "").strip()
    if len(t) < 2:
        return "empty answer"
    if _REFUSAL.search(t) and len(t) < 400:
        return "refused"
    lines = [x.strip() for x in t.splitlines() if x.strip()]
    if len(lines) >= 6 and max(lines.count(x) for x in set(lines)) >= max(4, len(lines) // 2):
        return "repeats itself"
    words = t.split()
    if len(words) >= 60 and len(set(words[-40:])) <= 5:
        return "repeats itself"
    if finish == "length" and not t.endswith((".", "!", "?", "```", ")", "]", "}", '"')):
        return "cut off"
    return None


def parse_verdict(text: str) -> tuple[bool, str]:
    """The checker's reply as JSON ({"verdict","reason"}) or the older 'PASS reason' / 'FAIL reason'."""
    t = (text or "").strip()
    m = re.search(r"\{.*\}", t, re.S)
    if m:
        try:
            d = json.loads(m.group(0))
            return str(d.get("verdict", "")).lower() == "pass", str(d.get("reason", ""))[:200]
        except (ValueError, AttributeError):
            pass
    return t.upper().startswith("PASS"), t[:200]
MERGE_PROMPT = (
    "Combine these partial answers into one clear answer to the job. Drop repeats, keep facts, note gaps.\n\n"
    "Job: {goal}\n\n{parts}")

# Mirrors the N30's TaskPlacement.classify (app.geeg.assist) for requests that arrive without a kind.
_KIND_RULES = [
    ("MEDIA_SERVER", r"\b(jellyfin|movie|film|episode|media server|homehub|adguard)\b"),
    ("CODE_OR_BUILD", r"\b(build|compile|apk|code|coding|program|refactor|debug|repo|git|pull request|deploy)\b"),
    ("LONG_RESEARCH", r"\b(research|deep dive|compare .* and|report on|look into|find everything)\b"),
    ("SMALL_SCRIPT", r"\b(script|termux|shell|batch)\b"),
    ("BIG_THINKING", r"\b(plan|strategy|essay|in detail|step by step|think (it )?through|analy[sz]e|pros and cons)\b"),
]


def classify(text: str) -> str:
    for kind, pat in _KIND_RULES:
        if re.search(pat, text or "", re.I):
            return kind
    return DEFAULT_KIND


def task_text(t: dict) -> str:
    try:
        return json.loads(t["result"])["text"] if t.get("result") else ""
    except (ValueError, KeyError, TypeError):
        return ""


def prompt_of(req: dict) -> str:
    if req.get("prompt"):
        return req["prompt"]
    msgs = req.get("messages") or []
    return next((m.get("content", "") for m in reversed(msgs) if m.get("role") == "user"), "")


def phone_state(store: c.Store, learner: Learner, now: float | None = None) -> list[dict]:
    """What the hub needs to know about each phone before it sends work there."""
    now = now or time.time()
    busy = store.busy_workers()
    return [{"id": w["id"], "model": w.get("model"), "up": c.is_available(w, now), "busy": w["id"] in busy,
             "hot": learner.too_hot(w), "low": learner.low_battery(w), "battery": learner.battery(w["id"]), "held": w["id"] in learner.held, "size_b": model_size_b(w.get("model"))}
            for w in store.workers() if re.fullmatch(r"P\d+", w["id"])]


NO_GATE = contextlib.nullcontext()


def ask_l1(store: c.Store, fetch=c.http_json, gate=None):
    """The triage's short question to the laptop model: thinking off, 80 tokens, a JSON schema. None when L1 is down."""
    def ask(prompt: str, schema: dict):
        w = next((w for w in store.workers(with_token=True) if w["id"] == "L1"), None)
        if not w or not c.is_available(w, time.time()):
            return None
        if l1_off() or gate is not None and (gate.busy or gate.lock.locked() or (gate.hold and gate.hold())):
            # the laptop model is writing, someone waits for it, or another program's heavy job has the laptop:
            # the routing rules decide at once (batch 1: a route question sat 60 s behind a test run's lock)
            return None
        with gate or NO_GATE:
            r = fetch(c.worker_url(w) + "/v1/chat/completions", w.get("token"),
                      {"messages": [{"role": "user", "content": prompt}], "max_tokens": 80, "temperature": 0,
                       "chat_template_kwargs": {"enable_thinking": False},
                       "response_format": {"type": "json_schema", "json_schema": {"name": "triage", "strict": True, "schema": schema}}},
                      timeout=20)
        return json.loads(r["choices"][0]["message"]["content"])
    return ask


def reflect_l1(store: c.Store, fetch=c.http_json, gate=None):
    """The nightly reflection's one longer question to the laptop model: thinking off, a JSON schema. None when L1 is down."""
    def ask(prompt: str, schema: dict, max_tokens: int = 500):
        w = next((w for w in store.workers(with_token=True) if w["id"] == "L1"), None)
        if not w or not c.is_available(w, time.time()):
            return None
        body = {"messages": [{"role": "user", "content": prompt}], "max_tokens": max_tokens, "temperature": 0.2,
                "chat_template_kwargs": {"enable_thinking": False},
                "response_format": {"type": "json_schema", "json_schema": {"name": "reflection", "strict": True, "schema": schema}}}
        with gate.background() if gate is not None else NO_GATE:      # the reflection is background work
            r = fetch(c.worker_url(w) + "/v1/chat/completions", w.get("token"), chat.careful(body) if gate is not None else body,
                      timeout=180)
        return json.loads(r["choices"][0]["message"]["content"])
    return ask


# ---------- dispatcher that learns ----------

class LearningDispatcher(c.Dispatcher):
    """coordinator.Dispatcher with the learner choosing the worker, and every outcome fed back."""

    def __init__(self, store: c.Store, learner: Learner, fetch=c.http_json, backoff_s: float = 15):
        super().__init__(store, fetch, backoff_s)
        self.learner = learner
        self.helm = None          # laptop_app sets it: job pieces marked brain="helm" go to Claude while it is at the helm
        self.live = None          # threads.Live: with a streamer, every task's thinking and text show as they are written
        self.streamer = None      # chat.stream_llama on the laptop; None = one plain call per task, as before
        self.steer_note = None
        self._tl = threading.local()
        inner = self.fetch

        def fetch_with_extras(url, token, body=None, timeout=5):
            # coordinator.build_chat_request forwards only a few fields; add ours here (not its file)
            extra = getattr(self._tl, "extra", None)
            if extra and isinstance(body, dict) and "messages" in body:
                body = {**body, **extra}
            entry = getattr(self._tl, "entry", None)
            if entry is not None and self.streamer and isinstance(body, dict) and "messages" in body:
                n_ctx = getattr(self._tl, "n_ctx", 0)
                fit = (lambda msgs: chat.fit_request({"messages": msgs, "max_tokens": body.get("max_tokens", 256)}, n_ctx)["messages"]) if n_ctx else None
                return threads.ask(self.streamer, url.rsplit("/v1/chat/completions", 1)[0], token, body, timeout, entry, fit, self.steer_note)
            t0 = time.time()
            res = inner(url, token, body, timeout=timeout)
            if isinstance(body, dict) and "messages" in body and isinstance(res, dict):      # a plain call: counted here
                tokenlog.from_timings(chat._brain(url), res.get("timings"), seconds=time.time() - t0) if (res.get("timings") or {}).get("predicted_n") is not None \
                    else tokenlog.from_usage(chat._brain(url), res.get("usage"), seconds=time.time() - t0)
            return res
        self.fetch = fetch_with_extras

    def tick(self, now: float | None = None) -> list[threading.Thread]:
        now = now or time.time()
        workers = {w["id"]: w for w in self.store.workers(with_token=True)}
        busy = self.store.busy_workers()
        started = []
        for t in self.store.next_queued(now):
            if t["request"].get("brain") == "helm" and self.helm is not None and self.helm.ready():
                # the chosen brain plans and merges; the parts in between go to the phones and the laptop model
                if "Claude" not in busy and self.store.transition(t["id"], "assigned", "Claude", expect={"queued"}, worker="Claude"):
                    busy.add("Claude")
                    th = threading.Thread(target=self.run_helm, args=(t,), daemon=True)
                    th.start()
                    started.append(th)
                continue
            if (t["request"].get("job") or t["request"].get("test_run")) and (heavy.other(now=now) or {}).get("who") not in (None, "bench", HANDOFF):
                continue                  # another session has the laptop's one heavy turn: background work waits for it
            avoid = set(t["request"].get("avoid") or [])
            held = self.learner.held      # on hold: only work cfg sends to that device by name
            if (t["request"].get("job") or t["request"].get("test_run")) and not t["request"].get("biggest"):
                # chat and hand-offs come before background work. A plan, a merge or an escalation still waits for
                # the strongest model: giving those to a phone because the laptop model is spoken for cost 468 s live.
                held = held | self.learner.reserved(now)
            if t["request"].get("job"):
                # free cloud models have small daily allowances: never spent on job parts, plans or merges
                held = held | {wid for wid in workers if is_cloud(wid)}
            want = t["want_worker"]
            if any(wid != LAPTOP_ID for wid in workers) and self.personal(t):
                # nothing personal on a worker phone or a hosted model, whatever the route: the laptop model takes it
                held = held | {wid for wid in workers if wid != LAPTOP_ID}
                want = LAPTOP_ID if want and want != LAPTOP_ID else want
            free = [w for wid, w in workers.items() if wid not in busy and wid not in avoid
                    and c.is_available(w, now) and (wid == want if want else wid not in held)]
            req = t["request"]
            live = [w for wid, w in workers.items() if wid not in avoid and wid not in held and c.is_available(w, now)]
            if req.get("biggest") and live:       # merges, plans, escalations: the strongest model, wait for it
                top = max(model_size_b(w.get("model")) for w in live)
                free = [w for w in free if model_size_b(w.get("model")) >= top]
            elif req.get("min_b") and any(model_size_b(w.get("model")) >= req["min_b"] for w in live):
                free = [w for w in free if model_size_b(w.get("model")) >= req["min_b"]]   # checker >= producer
            elif req.get("job") and not t["want_worker"] and req.get("kind") not in ("check", "plan", "merge"):
                # parts stay with the best few, and only with workers expected to finish inside the part's time limit:
                # live, parts kept landing on phones that could not finish in time and had to be moved (a job ran past 11 min)
                limit = req.get("deadline_s") or self.learner.knob("part_deadline_s", PART_DEADLINE_S)
                quick = [w for w in live if self.learner.expected_seconds(w, req) <= limit * 0.8]
                pool = self.learner.pool(req.get("kind") or DEFAULT_KIND, quick or live, req)
                free = [w for w in free if w["id"] in pool]
            if not free:
                continue
            w = self.learner.pick(t, free)
            if w is None:
                continue
            if not self.store.transition(t["id"], "assigned", w["id"], expect={"queued"}, worker=w["id"]):
                continue
            busy.add(w["id"])
            th = threading.Thread(target=self.run, args=(t, w), daemon=True)
            th.start()
            started.append(th)
        return started

    def run_helm(self, t: dict):
        tid, req = t["id"], t["request"]
        if not self.store.transition(tid, "running", expect={"assigned"}, attempts=t["attempts"] + 1):
            return
        try:
            model = self.helm.conf()["model"]
            msgs = (prompts.build(req["spec"], model, None, int(req.get("max_tokens", 256)))["messages"] if isinstance(req.get("spec"), dict)
                    else req.get("messages") or [{"role": "user", "content": req.get("prompt", "")}])
            r = self.helm.complete(msgs, int(req.get("max_tokens", 256)), where="job", effort="medium")
        except Exception as e:      # usage ran out or Claude is away: the laptop model does this piece instead
            back = {k: v for k, v in req.items() if k != "brain"}
            self.store.transition(tid, "queued", f"Claude: {str(e)[:200]}; local model instead", expect={"running"}, worker=None,
                                  request=json.dumps(back), not_before=0)
            return
        result = json.dumps({"text": r["text"], "usage": r.get("usage"), "worker": "Claude", "model": r["model"]})
        self.store.transition(tid, "awaiting_verification" if t["verify"] else "completed", "Claude", expect={"running"},
                              result=result, error=None)

    def run_sim(self, t: dict):
        """Work routed to the laptop model while it is off: a Claude stand-in answers under the same limits (400 tokens,
        no thinking), and the result says it was simulated, so test numbers are never read as the real model's."""
        tid, req = t["id"], t["request"]
        if not self.store.transition(tid, "running", expect={"assigned"}, attempts=t["attempts"] + 1):
            return
        try:
            msgs = (prompts.build(req["spec"], "9b", None, min(int(req.get("max_tokens", 256)), 400))["messages"]
                    if isinstance(req.get("spec"), dict) else req.get("messages") or [{"role": "user", "content": req.get("prompt", "")}])
            msgs = [{"role": "system", "content": SIM_SYSTEM}] + [m for m in msgs if m.get("role") != "system"] + \
                [{"role": "system", "content": m["content"]} for m in msgs if m.get("role") == "system"][:1]
            with tokenlog.tag(source=req.get("source") or ("job" if req.get("job") else "task"), kind=req.get("kind"), task=tid):
                r = self.helm.complete(msgs, min(int(req.get("max_tokens", 256)), 400), where="job", effort="low", model=SIM_MODEL)
        except Exception as e:
            self.fail(tid, t["attempts"] + 1, t["max_attempts"], f"simulated laptop model: {str(e)[:300]}")
            return
        result = json.dumps({"text": r["text"], "usage": r.get("usage"), "worker": LAPTOP_ID, "model": "simulated by " + r["model"],
                             "simulated": True})
        self.store.transition(tid, "awaiting_verification" if t["verify"] else "completed", f"{LAPTOP_ID} (simulated)",
                              expect={"running"}, result=result, error=None)

    l1_gate = None       # a lock shared with the chat, so a queued task and a chat answer never overlap on the laptop model
    ctx_jobs = None      # ctxsend.Sender: job parts for phones go through the swarm coordinator's POST /jobs when the knob is on

    CTX_KIND = {"code": "code", "CODE_OR_BUILD": "code", "research": "research", "LONG_RESEARCH": "research", "summarize": "summary",
                "summary": "summary", "extract": "extract"}

    def personal(self, t: dict) -> bool:
        seen = self.__dict__.setdefault("_personal", {})
        if t["id"] not in seen:
            if len(seen) > 2000:
                seen.clear()
            seen[t["id"]] = bool(screen.looks_personal(screen.request_text(t["request"])))
        return seen[t["id"]]

    def run_ctx(self, t: dict, w: dict):
        """A job part sent with its context by fingerprint: the playbook section and the job's task travel once per
        phone, then only their sha256, so the phone does not read them again. Only work text goes this way."""
        tid, req = t["id"], t["request"]
        spec = req["spec"]
        if not self.store.transition(tid, "running", expect={"assigned"}, attempts=t["attempts"] + 1):
            return
        blocks = []
        pb = prompts.playbook_for(kind=str(spec.get("kind") or ""))
        if pb:
            blocks.append(ctxsend.block("playbook", pb))
        text = [str(spec.get("goal") or req.get("prompt") or "")]
        for cx in spec.get("context") or []:
            if str(cx.get("title", "")).startswith("The whole job"):
                blocks.append(ctxsend.block("task", "The whole job this part belongs to (for orientation only):\n" + str(cx.get("text") or "")))
            else:      # the result of an earlier part: different for every part, so it stays with the part's own text
                text.append(f"{cx.get('title')}:\n{cx.get('text')}")
        text += [str(x) for x in spec.get("constraints") or []]
        if (spec.get("output") or {}).get("words"):
            text.append(f"At most {spec['output']['words']} words.")
        try:
            r = self.ctx_jobs.send(self.CTX_KIND.get(str(spec.get("kind")), "chat"), "\n\n".join(x for x in text if x), blocks, worker=w["id"],
                                   max_tokens=min(int(req.get("max_tokens", 256)), 300), timeout=max(PART_DEADLINE_S, 180))      # slow phones write 5 tok/s
        except (OSError, ValueError) as e:
            r = {"status": 0, "error": str(e)}
        if r.get("status") != 200 or r.get("state") != "done" or not r.get("answer"):
            self.fail(tid, t["attempts"] + 1, t["max_attempts"], f"{w['id']} by fingerprint: {r.get('error') or r.get('state') or r.get('status')}"[:500])
            self.learner.record_quality(spec.get("kind") or DEFAULT_KIND, w.get("model"), False, 0.5, req_tokens(req))
            return
        result = json.dumps({"text": r["answer"], "worker": r.get("worker") or w["id"],
                             "ctx": {"bytes_sent": r.get("bytes_sent"), "bytes_referenced": r.get("bytes_referenced"),
                                     "cached_share": r.get("cached_share"), "job": r.get("job") or r.get("id") or r.get("job_id")}})
        to = "awaiting_verification" if t["verify"] else "completed"
        self.store.transition(tid, to, w["id"], expect={"running"}, result=result, error=None)
        if to == "completed":
            self.learner.record_quality(spec.get("kind") or DEFAULT_KIND, w.get("model"), True, 0.5, req_tokens(req))

    def run(self, t: dict, w: dict):
        req = t["request"]
        if w["id"] == LAPTOP_ID and l1_off():      # the laptop model is off: its stand-in answers, or the task waits
            if self.helm is not None and self.helm.ready():
                return self.run_sim(t)
            self.store.transition(t["id"], "queued", "the laptop model is off and Claude is not on", expect={"assigned"},
                                  worker=None, not_before=time.time() + 60)
            return
        if (self.ctx_jobs is not None and self.learner.knob("ctx_jobs", False) and req.get("job") and isinstance(req.get("spec"), dict)
                and not req.get("response_format") and not req.get("biggest") and re.fullmatch(r"P\d+", w["id"])):
            return self.run_ctx(t, w)
        # phones often run a 2,048-token window: trim persona + history so the prompt fits
        n_ctx = chat.ctx_for(w, self.fetch, self.__dict__.setdefault("_ctx", {}))
        if isinstance(req.get("spec"), dict):      # shaped for this worker's model family, with only the context that fits
            built = prompts.build(req["spec"], w.get("model"), n_ctx, min(int(req.get("max_tokens", 256)), max(96, n_ctx // 3)))
            req = {**{k: v for k, v in req.items() if k != "prompt"}, "messages": built["messages"]}
            req.setdefault("thinking", False)      # job pieces stay quick; the spec can ask for thinking by name
            if req["spec"].get("thinking"):
                req["thinking"] = True
        t = {**t, "request": chat.fit_request(req, n_ctx)}
        self._tl.extra = {k: t["request"][k] for k in ("response_format",) if k in t["request"]}
        gate = self.l1_gate if w["id"] == LAPTOP_ID else None      # the laptop model writes one answer at a time
        # everything that is not cfg's own live answer (job parts, tests, the teacher, a bake-off, practice) is held to
        # the careful limits here, in code: a short answer, thinking off, the server's time cut, the longer rest
        background = gate is not None and not t["request"].get("live")
        if background:
            held = chat.careful({"max_tokens": t["request"].get("max_tokens", 256)})
            t = {**t, "request": {**t["request"], "max_tokens": held["max_tokens"], "thinking": False}}
            self._tl.extra = {**self._tl.extra, "t_max_predict_ms": held["t_max_predict_ms"]}
        if gate is not None:
            gate.acquire(background=background)
        self._tl.n_ctx = n_ctx
        self._tl.entry = self.live.start(t["id"], w["id"]) if self.live is not None and self.streamer else None
        r0 = t["request"]
        try:
            with tokenlog.tag(source=r0.get("source") or ("job" if r0.get("job") else "task"), kind=r0.get("kind"), task=t["id"]):
                super().run(t, w)
        finally:
            self._tl.extra = self._tl.entry = None
            if self.live is not None:
                self.live.end(t["id"])
            if gate is not None:
                gate.release()
        after = self.store.get(t["id"]) or {}
        kind = t["request"].get("kind") or DEFAULT_KIND
        model = w.get("model")
        size = req_tokens(t["request"])
        if after.get("result") and after["state"] in ("completed", "awaiting_verification"):
            try:
                self.learner.record_speed(w["id"], model, json.loads(after["result"]).get("timings"))
            except ValueError:
                pass
            if after["state"] == "completed" and not t["request"].get("test_run"):
                self.learner.record_quality(kind, model, True, 0.5, size)   # finished, nobody checked it
        elif after.get("state") in ("queued", "failed") and not t["request"].get("test_run"):
            self.learner.record_quality(kind, model, False, 0.5, size)      # error or timeout on this worker


# ---------- phase 21: jobs ----------

class Jobs:
    def __init__(self, store: c.Store, learner: Learner):
        self.store, self.learner = store, learner
        with store.lock:
            store.db.executescript(JOB_SCHEMA)
            have = {r[1] for r in store.db.execute("PRAGMA table_info(job_parts)")}
            for col, typ in (("kind", "TEXT"), ("deps", "TEXT"), ("note", "TEXT")):
                if col not in have:
                    store.db.execute(f"ALTER TABLE job_parts ADD COLUMN {col} {typ}")
            have = {r[1] for r in store.db.execute("PRAGMA table_info(jobs)")}
            for col, typ in (("base_task", "INTEGER"), ("judge_task", "INTEGER"), ("base_verdict", "TEXT"), ("brain", "TEXT"),
                             ("deadline_s", "REAL")):
                if col not in have:
                    store.db.execute(f"ALTER TABLE jobs ADD COLUMN {col} {typ}")

    def _q(self, sql, args=()):
        with self.store.lock:
            return [dict(r) for r in self.store.db.execute(sql, args)]

    def _set(self, jid: int, **f):
        with self.store.lock:
            sets = ", ".join(f"{k}=?" for k in f)
            self.store.db.execute(f"UPDATE jobs SET {sets}, updated=? WHERE id=?", (*f.values(), time.time(), jid))

    def add(self, goal: str, parts: list[str] | None = None, kind: str = "research", check: bool = True,
            max_tokens: int = 700, source: str = "desktop", brain: str | None = None, deadline_s: float | None = None) -> int:
        """brain: "helm" has Claude plan and merge (the parts still go to the phones and the laptop model).
        deadline_s: how long one part may run on a worker before it moves (default: the part_deadline_s knob)."""
        now = time.time()
        with self.store.lock:
            jid = self.store.db.execute(
                "INSERT INTO jobs(created, updated, state, kind, goal, check_parts, max_tokens, source, brain, deadline_s) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)", (now, now, "planning", kind, goal, int(check), max_tokens, source, brain, deadline_s)).lastrowid
        if parts:
            self._start_parts(jid, parts[:MAX_PARTS])
        else:
            plan = PLAN_PROMPT.format(n=MAX_PARTS, goal=goal, kinds=", ".join(PART_KINDS))
            tid = self.store.add_task({"prompt": plan, "spec": {"kind": "plan", "goal": plan},
                                       "kind": "plan", "max_tokens": 500, "job": jid, "biggest": True, **({"brain": brain} if brain else {}),
                                       "response_format": PLAN_FORMAT})
            self._set(jid, plan_task=tid)
            # now and then the laptop model also does the whole job alone, to learn whether the swarm earns its time
            if self.learner.want_baseline() and any(w["id"] == LAPTOP_ID and c.is_available(w, now) for w in self.store.workers()):
                self._set(jid, base_task=self.store.add_task(
                    {"prompt": goal, "kind": kind, "max_tokens": max(512, max_tokens), "job": jid, "baseline": True},
                    want_worker=LAPTOP_ID))
        return jid

    def _start_parts(self, jid: int, parts: list):
        """parts: instructions as strings, or {"instruction", "kind", "depends_on"} from the planner.
        A part's task is created once the parts it depends on are settled (see _launch_ready)."""
        job = self.get(jid)
        for i, p in enumerate(parts):
            p = p if isinstance(p, dict) else {"instruction": p}
            kind = p.get("kind") if p.get("kind") in MIN_MODEL_B else job["kind"]
            deps = sorted({int(d) for d in p.get("depends_on") or [] if isinstance(d, int) and 0 <= d < i})
            with self.store.lock:
                self.store.db.execute("INSERT INTO job_parts(job_id, idx, prompt, kind, deps) VALUES(?,?,?,?,?)",
                                      (jid, i, p["instruction"], kind, json.dumps(deps)))
        self._set(jid, state="running")
        self._launch_ready(self.get(jid))

    def _launch_ready(self, j: dict):
        by = {p["idx"]: p for p in j["parts"]}
        for p in j["parts"]:
            if p["task_id"] or p["verdict"] is not None:
                continue
            deps = [by[d] for d in json.loads(p.get("deps") or "[]") if d in by]
            if any(d["verdict"] is None for d in deps):
                continue
            prompt = p["prompt"]
            kind = p.get("kind") or j["kind"]
            spec = {"kind": kind, "goal": p["prompt"], "context": [], "constraints": [],
                    "check": "Another model checks that the answer does everything the instruction asks and does not stop mid-sentence."}
            got = [(d, task_text(self.store.get(d["task_id"]))) for d in deps if d["verdict"] in ("pass", "unchecked")]
            if got:
                prompt += "\n\nResults from earlier parts that you can use:\n" + "\n\n".join(
                    f"[{d['prompt'][:100]}]\n{txt[:1500]}" for d, txt in got)
                spec["context"] = [{"title": f"Result of an earlier part ({d['prompt'][:100]})", "text": txt[:1500]} for d, txt in got]
            if len(j["parts"]) > 1:      # small models ramble until they are cut off; the merge does the writing
                prompt += "\n\nBe brief: at most 150 words, facts and numbers only, no introduction."
                spec["constraints"] = ["Facts and numbers only, no introduction."]
                spec["output"] = {"words": 150}
                spec["context"].append({"title": "The whole job this part belongs to (for orientation only)", "text": j["goal"][:600]})
            tid = self.store.add_task({"prompt": prompt, "spec": spec, "kind": kind,
                                       "max_tokens": j["max_tokens"], "job": j["id"]}, verify=bool(j["check_parts"]))
            self._part(j["id"], p["idx"], task_id=tid)

    @staticmethod
    def parse_plan(text: str, goal: str) -> list:
        """Never raises: a reply that is not a usable list becomes one part, the goal itself.
        Items may be strings (older planners) or objects; depends_on is 1-based in the reply."""
        m = re.search(r"\[.*\]", text or "", re.S)
        try:
            raw = json.loads(m.group(0)) if m else []
        except ValueError:
            raw = []
        parts = []
        for x in raw if isinstance(raw, list) else []:
            if isinstance(x, str) and x.strip():
                parts.append(x.strip())
            elif isinstance(x, dict) and isinstance(x.get("instruction"), str) and x["instruction"].strip():
                deps = [d - 1 for d in x.get("depends_on") or [] if isinstance(d, int) and not isinstance(d, bool)]
                parts.append({"instruction": x["instruction"].strip(), "kind": x.get("kind"), "depends_on": deps})
        if len(parts) == 1:      # a one-part plan tends to narrow the job: do the job as it was asked
            return [goal]
        return parts[:MAX_PARTS] or [goal]

    def get(self, jid: int) -> dict | None:
        r = self._q("SELECT * FROM jobs WHERE id=?", (jid,))
        if not r:
            return None
        j = r[0]
        j["parts"] = self._q("SELECT * FROM job_parts WHERE job_id=? ORDER BY idx", (jid,))
        return j

    def list(self, limit: int = 50) -> list[dict]:
        return self._q("SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,))

    def progress(self, j: dict) -> str:
        # a job is background work: it waits while another program has the laptop's one heavy turn. Batch 1 showed
        # "planning" for 301 s with no reason given, so the wait is named.
        h = heavy.other(HANDOFF) if j["state"] not in JOB_FINAL else None
        h = h if h and h.get("who") not in (heavy.ME, "bench") else None
        wait = f", waiting while {h.get('who')} runs {h.get('what') or 'a heavy job'}" if h else ""
        if j["state"] == "planning":
            return "planning" + wait
        done = sum(1 for p in j["parts"] if p["verdict"] in ("pass", "fail", "unchecked"))
        return f"{done}/{len(j['parts'])} parts" + (", merging" if j["state"] == "merging" else "") + wait

    def cancel(self, jid: int) -> bool:
        j = self.get(jid)
        if not j or j["state"] in JOB_FINAL:
            return False
        for tid in [j["plan_task"], j["merge_task"], j.get("base_task"), j.get("judge_task")] + [x for p in j["parts"] for x in (p["task_id"], p["check_task"])]:
            if tid:
                self.store.transition(tid, "cancelled", "job cancelled", expect=set(c.STATES) - c.FINAL)
        for p in j["parts"]:
            if p["verdict"] is None:
                self._part(jid, p["idx"], verdict="fail", note="cancelled")
        self._set(jid, state="cancelled")
        return True

    def worker_model(self, wid: str | None) -> str | None:
        return next((w["model"] for w in self.store.workers() if w["id"] == wid), None)

    def tick(self):
        live = self._q("SELECT id FROM jobs WHERE state NOT IN ('done','failed','cancelled')")
        # the laptop load rule: a swarm job is heavy, so the app holds the one lock while any job runs
        if live:
            self._heavy = heavy.take("swarm job " + ", ".join(str(j["id"]) for j in live[:4]))
        elif getattr(self, "_heavy", False):
            heavy.release()
            self._heavy = False
        for j in live:
            try:
                self._step(self.get(j["id"]))
            except Exception as e:  # one bad job must not stop the others
                print("job error:", j["id"], e, file=sys.stderr)
        for j in self._q("SELECT id FROM jobs WHERE base_task IS NOT NULL AND state IN ('done','failed','cancelled') "
                         "AND (base_verdict IS NULL OR base_verdict LIKE 'A=%')"):
            try:
                self._step_baseline(self.get(j["id"]))
            except Exception as e:
                print("baseline error:", j["id"], e, file=sys.stderr)

    def _step_baseline(self, j: dict):
        """Swarm answer against the laptop model's own answer to the same job: the strongest model says which is better."""
        jid, base = j["id"], self.store.get(j["base_task"])
        if j["state"] != "done" or not j["result"] or not base or base["state"] in ("failed", "cancelled"):
            if base and base["state"] not in c.FINAL:
                self.store.transition(base["id"], "cancelled", "job ended", expect=set(c.STATES) - c.FINAL)
            return self._set(jid, base_verdict="void")
        if base["state"] != "completed":
            return
        if not j["judge_task"]:
            first = "swarm" if self.learner.rng.random() < 0.5 else "l1"       # hide which is which
            a, b = (j["result"], task_text(base)) if first == "swarm" else (task_text(base), j["result"])
            tid = self.store.add_task({"prompt": JUDGE_PROMPT.format(goal=j["goal"], a=a[:3000], b=b[:3000]), "kind": "check",
                                       "max_tokens": 80, "job": jid, "biggest": True, "response_format": JUDGE_FORMAT})
            return self._set(jid, judge_task=tid, base_verdict=f"A={first}")
        t = self.store.get(j["judge_task"])
        if t["state"] in ("failed", "cancelled"):
            return self._set(jid, base_verdict="void")
        if t["state"] != "completed":
            return
        m = re.search(r'"better"\s*:\s*"(A|B|same)"', task_text(t) or "")
        if not m:
            return self._set(jid, base_verdict="void")
        a_is = j["base_verdict"][2:]
        winner = "same" if m.group(1) == "same" else a_is if m.group(1) == "A" else ("l1" if a_is == "swarm" else "swarm")
        def took(t):
            try:
                return max(0.0, float(t["updated"]) - float(t["created"])) if t and t.get("updated") and t.get("created") else None
            except (TypeError, ValueError, KeyError):
                return None
        merged = self.store.get(j["merge_task"]) if j.get("merge_task") else None      # the job ends when its merge does
        swarm_s = (float(merged["updated"]) - float(j["created"])) if merged and merged.get("updated") and j.get("created") else None
        self.learner.record_baseline(j["kind"], winner, swarm_s, took(base))
        self._set(jid, base_verdict=winner)

    def _step(self, j: dict):
        jid = j["id"]
        if j["state"] == "planning":
            t = self.store.get(j["plan_task"]) if j["plan_task"] else None
            if t and t["state"] == "completed":
                self._start_parts(jid, self.parse_plan(task_text(t), j["goal"]))
            elif t and t["state"] in ("failed", "cancelled"):
                self._start_parts(jid, [j["goal"]])    # no plan: one part, still checked and merged
            return
        if j["state"] == "running":
            for p in j["parts"]:
                if p["verdict"] is None and p["task_id"]:
                    self._step_part(j, p)
            j = self.get(jid)
            self._launch_ready(j)
            j = self.get(jid)
            if all(p["verdict"] is not None for p in j["parts"]):
                good = [(p, self.store.get(p["task_id"])) for p in j["parts"] if p["verdict"] in ("pass", "unchecked")]
                if not good:
                    return self._set(jid, state="failed", error="every part failed")
                if len(good) == 1 and len(j["parts"]) == 1:
                    return self._set(jid, state="done", result=task_text(good[0][1]))
                body = "\n\n".join(f"Part {i + 1} ({p['prompt'][:120]}):\n{task_text(t)}" for i, (p, t) in enumerate(good))
                failed = [p["prompt"][:120] for p in j["parts"] if p["verdict"] == "fail"]
                if failed:
                    body += "\n\nParts that failed (say these are missing): " + "; ".join(failed)
                # merging is where small models lose the most: always the biggest model that is up
                merge = MERGE_PROMPT.format(goal=j["goal"], parts=body)
                tid = self.store.add_task({"prompt": merge, "kind": "merge",
                                           "spec": {"kind": "merge", "goal": merge, "constraints": [
                                               "Answer the job completely: a finished answer, never an outline of one.",
                                               # a strong brain may repair what small models got wrong; a local merger sticks to the parts
                                               "The parts came from small models: correct anything you know to be wrong and fill small gaps "
                                               "from your own knowledge." if j.get("brain") else
                                               "Use only what the parts say. Where they disagree or something is missing, say so."]},
                                           "max_tokens": max(512, j["max_tokens"]), "job": jid, "biggest": True,
                                           **({"brain": j["brain"]} if j.get("brain") else {})})
                self._set(jid, state="merging", merge_task=tid)
            return
        if j["state"] == "merging":
            t = self.store.get(j["merge_task"])
            if t["state"] == "completed":
                self._set(jid, state="done", result=task_text(t))
            elif t["state"] in ("failed", "cancelled"):
                parts = [task_text(self.store.get(p["task_id"])) for p in j["parts"] if p["verdict"] in ("pass", "unchecked")]
                self._set(jid, state="done", result="\n\n".join(parts), error="merge failed; parts joined as they are")

    outcome = None       # set by main: outcome(coordinator job id, passed) for parts that went out by fingerprint

    def _part(self, jid: int, idx: int, **f):
        with self.store.lock:
            sets = ", ".join(f"{k}=?" for k in f)
            self.store.db.execute(f"UPDATE job_parts SET {sets} WHERE job_id=? AND idx=?", (*f.values(), jid, idx))
            row = self.store.db.execute("SELECT task_id FROM job_parts WHERE job_id=? AND idx=?", (jid, idx)).fetchone() \
                if self.outcome and f.get("verdict") in ("pass", "fail") else None
        if row and row[0]:      # the check of a part is a win or a miss for the work-memory notes the phone had
            try:
                cj = (json.loads((self.store.get(row[0]) or {}).get("result") or "{}").get("ctx") or {}).get("job")
                if cj:
                    threading.Thread(target=self.outcome, args=(cj, f["verdict"] == "pass"), daemon=True).start()
            except (ValueError, AttributeError, TypeError):
                pass

    def _biggest(self) -> dict | None:
        now = time.time()
        live = [w for w in self.store.workers() if c.is_available(w, now) and not is_cloud(w["id"])]
        return max(live, key=lambda w: model_size_b(w.get("model")), default=None)

    def _retry(self, j: dict, p: dict, t: dict, producer: str | None, why: str):
        """The cascade after a failed check: once more on another worker, then the biggest model, then give up."""
        tried = list(dict.fromkeys((t["request"].get("avoid") or []) + ([producer] if producer else [])))
        if why == "cut off":     # it ran out of room, so give the retry more
            t = dict(t, request=dict(t["request"], max_tokens=min(2000, int(t["request"].get("max_tokens", 256)) * 2)))

        def again(req: dict, note: str) -> dict:
            if t["state"] == "completed":      # an unchecked part is already final: run a fresh task instead
                return {"task_id": self.store.add_task(req, verify=bool(j["check_parts"]))}
            self.store.transition(t["id"], "queued", note, expect={"awaiting_verification"},
                                  worker=None, request=json.dumps(req), not_before=0)
            return {}
        big = self._biggest()
        # fail fast (speed research item 9): the one targeted repair is a cut-off answer redone with more room;
        # any other failure goes straight to the strongest model instead of looping at the same size
        fast = self.learner.knob("fail_fast", 1) and why != "cut off" and big and big["id"] not in tried
        if not p["redo"] and not fast:
            f = again(dict(t["request"], avoid=tried), f"{why}, redo elsewhere")
            return self._part(j["id"], p["idx"], check_task=None, redo=1, note=why, **f)
        if p["redo"] <= 1 and big and big["id"] not in tried:
            f = again(dict(t["request"], avoid=tried, biggest=True), f"{why}{' twice' if p['redo'] else ''}, escalated to {big['id']}")
            return self._part(j["id"], p["idx"], check_task=None, redo=2, note=f"escalated to {big['id']}", **f)
        self.store.transition(t["id"], "failed", f"{why} after {p['redo'] + 1} tries", expect={"awaiting_verification"})
        self._part(j["id"], p["idx"], verdict="fail", note=why)

    def _step_part(self, j: dict, p: dict):
        t = self.store.get(p["task_id"])
        kind = p.get("kind") or j["kind"]
        if t["state"] in ("failed", "cancelled"):
            return self._part(j["id"], p["idx"], verdict="fail")
        if t["state"] not in ("awaiting_verification", "completed"):
            # a part stuck on a slow phone holds the whole job up: past its deadline it moves to the strongest model
            limit = j.get("deadline_s") or self.learner.knob("part_deadline_s", PART_DEADLINE_S)
            if t["state"] in ("assigned", "running") and p["redo"] < 2 and time.time() - (t.get("updated") or time.time()) > limit:
                slow = t.get("worker")
                req = dict(t["request"], avoid=list(dict.fromkeys((t["request"].get("avoid") or []) + ([slow] if slow else []))), biggest=True)
                self.store.transition(t["id"], "cancelled", f"over {int(limit)} s on {slow}", expect={"assigned", "running"})
                self.learner.record_quality(kind, self.worker_model(slow), False, 0.5, req_tokens(t["request"]))
                self._part(j["id"], p["idx"], task_id=self.store.add_task(req, verify=bool(j["check_parts"])), check_task=None,
                           redo=2, note=f"too slow on {slow}, moved to the strongest model")
            return
        res = json.loads(t["result"]) if t.get("result") else {}
        producer = res.get("worker") or t.get("worker")
        if not p["check_task"]:
            # 1) free hard checks, before any model is asked
            used = (res.get("usage") or {}).get("completion_tokens") or 0
            cut = used and used >= int(t["request"].get("max_tokens", 256))
            why = hard_check(task_text(t), "length" if cut else res.get("finish"))
            if why:
                self.learner.record_quality(kind, self.worker_model(producer), False, 1.0, req_tokens(t["request"]))
                return self._retry(j, p, t, producer, why)
            if not j["check_parts"]:
                return self._part(j["id"], p["idx"], verdict="unchecked")
            # an escalated answer from the strongest model has no bigger checker: a smaller one would only add noise
            size = model_size_b(self.worker_model(producer))
            now = time.time()
            if p["redo"] == 2 and not any(w["id"] != producer and c.is_available(w, now)
                                          and model_size_b(w.get("model")) >= size for w in self.store.workers()):
                self.store.transition(t["id"], "completed", "strongest model, hard checks only", expect={"awaiting_verification"})
                return self._part(j["id"], p["idx"], verdict="unchecked", note=f"escalated to {producer}")
            # 2) a checker on another worker, at least as big as the producer when one is up
            check = CHECK_PROMPT.format(task=p["prompt"], answer=task_text(t))
            ct = self.store.add_task({"prompt": check, "spec": {"kind": "check", "goal": check},
                                      "kind": "check", "max_tokens": 80, "avoid": [producer], "job": j["id"],
                                      "min_b": model_size_b(self.worker_model(producer)),
                                      "response_format": CHECK_FORMAT})
            return self._part(j["id"], p["idx"], check_task=ct)
        ct = self.store.get(p["check_task"])
        if ct["state"] in ("failed", "cancelled"):     # no checker answer: accept, but learn nothing
            self.store.transition(t["id"], "completed", "checker unavailable", expect={"awaiting_verification"})
            return self._part(j["id"], p["idx"], verdict="unchecked")
        if ct["state"] != "completed":
            return
        passed, reason = parse_verdict(task_text(ct))
        self.learner.record_quality(kind, self.worker_model(producer), passed, 1.0, req_tokens(t["request"]))
        if passed:
            self.store.transition(t["id"], "completed", "checker: pass", expect={"awaiting_verification"})
            return self._part(j["id"], p["idx"], verdict="pass")
        self._retry(j, p, t, producer, "checker: fail" + (f" ({reason[:80]})" if reason else ""))


# ---------- phase 22 + 20: HTTP ----------

def public_id(kind: str, n: int) -> str:
    return f"{kind}{n}"


def handoff_view(store: c.Store, jobs: Jobs, hid: str) -> dict | None:
    if hid[:1] == "t" and hid[1:].isdigit():
        t = store.get(int(hid[1:]))
        if not t:
            return None
        return {"id": hid, "state": t["state"], "progress": t["state"], "worker": t["worker"],
                "text": strip_process(task_text(t)) if t["state"] in ("completed", "awaiting_verification") else None,
                "error": t["error"], "final": t["state"] in c.FINAL}
    if hid[:1] == "j" and hid[1:].isdigit():
        j = jobs.get(int(hid[1:]))
        if not j:
            return None
        return {"id": hid, "state": j["state"], "progress": jobs.progress(j), "worker": None,
                "text": strip_process(j["result"]) if j["state"] == "done" else None, "error": j["error"],
                "final": j["state"] in JOB_FINAL}
    return None


def with_persona(msgs: list[dict], vault: Vault | None) -> list[dict]:
    """Same Geeg on both devices: the shared persona leads unless the caller sent its own system message."""
    if vault is None or any(m.get("role") == "system" for m in msgs if isinstance(m, dict)):
        return msgs
    return [{"role": "system", "content": vault.system_prompt()}] + msgs


def with_cue(msgs: list[dict], g) -> list[dict]:
    """The phone's cue and trait lines (docs/MEMORY_SYNC.md) ride inside the newest user message, so the persona and
    the model's prompt cache stay as they are. Only Claude and the laptop model get them, never a worker phone."""
    if not isinstance(g, dict):
        return msgs
    cue, traits = (str(g.get(k) or "").strip().replace("\n", " ")[:300] for k in ("cue", "traits"))
    if not cue and not traits:
        return msgs
    i = max((k for k, m in enumerate(msgs) if isinstance(m, dict) and m.get("role") == "user"), default=None)
    if i is None or not isinstance(msgs[i].get("content"), str):
        return msgs
    note = " ".join(x for x in ("Right now: " + cue if cue else "", "How Geeg sounds today: " + traits if traits else "") if x)
    out = list(msgs)
    out[i] = {**msgs[i], "content": msgs[i]["content"] + "\n\n(Note for Geeg, do not repeat it: " + note + ")"}
    return out


LIVE_SOURCES = ("n30", "phone", "desktop", "v1", "call", "discord")      # discord: cfg's own words from #steer


PROCESS_NOTE = re.compile(r"^\W*(after|before|during|upon)\b[^.:\n]{0,30}\b(task|answer|reply|response|conversation|session)s?\b"
                          r"|task completion|core learning|\b(always|never) (start|end|begin|finish) (your|each|every|the) (answer|reply|response)", re.I)


PROCESS_TAIL = re.compile(r"\n[\s*_#>-]*(\*{3,}|-{3,}|_{3,})?[\s*_#>-]*\**\s*(task completion|task|identify core learning|core learning)\s*:?\**\s*:"
                          r"(?=[\s\S]*\b(core learning|memory snippet|link to context|review (&|and) tag)\b)[\s\S]*$", re.I)


def strip_process(text: str | None) -> str | None:
    """Cuts a leaked self-review block off the end of an answer: a "Task Completion / Core Learning / Memory Snippet /
    Link to Context / Review & Tag" list is never part of the reply (it needs two of those headings to be cut)."""
    if not text:
        return text
    out = PROCESS_TAIL.sub("", text).rstrip()
    out = re.sub(r"\n[\s*_-]{3,}$", "", out).rstrip()      # the rule line left above the block
    return out or text


def with_memory(msgs: list[dict], mind, text: str, recall=None, recall_good: float = 0.35) -> list[dict]:
    """For a hand-off answered by Claude or the laptop model: the few synced memory items this turn needs, added
    inside the newest user message (as with_cue). Never used for a worker phone or a hosted model."""
    if mind is None or not text:
        return msgs
    # an item that tells Geeg how to work (a lesson, a script, "After Task: ...") is not a fact about cfg: live, the
    # laptop model acted it out and appended a "Task Completion" block to "Paris." Such items stay out of these notes.
    how_to = lambda cat, t: (cat or "").upper() in ("LESSON", "SCRIPT") or bool(PROCESS_NOTE.search(t or ""))
    hits = [m for m in mind.search(text, limit=4) if m.get("score", 0) >= 0.45 and not how_to(m.get("category"), m.get("text"))]
    if recall is not None:      # by meaning too: synced memory and past chats that share no words with the question
        try:
            found = recall.search_wide(text, 3)
            if any(h["score"] >= recall_good for h in found):
                hits = hits[:2]      # word matches from memory must not crowd out what was found by meaning
            seen = {m["text"][:80] for m in hits}
            for h in found:
                if h.get("source") == "memory" and how_to(h.get("title"), h["text"]):
                    continue
                if h["score"] >= recall_good and h["text"][:80] not in seen:
                    when = time.strftime("%Y-%m-%d", time.localtime(h["at"])) if h.get("at") else "undated"
                    # said plainly where it is from: live, Claude answered "I have no record" with the right chat line in front of it
                    hits.append({"text": f"(from a past conversation, {when}; the same thing in other words counts as a record) " + h["text"][:500],
                                 "updated": h.get("at")})
        except Exception:
            pass
    i = max((k for k, m in enumerate(msgs) if isinstance(m, dict) and m.get("role") == "user"), default=None)
    if not hits or i is None or not isinstance(msgs[i].get("content"), str):
        return msgs
    have = " ".join(str(m.get("content", "")) for m in msgs if isinstance(m, dict)).lower()
    # newest first, each with the day it was saved: batch 1 scored memory 65% with updated facts ignored, because the
    # best word match (often the older fact) came first and nothing said which was newer
    saved = lambda m: m.get("updated") or m.get("created") or 0
    hits = sorted(hits, key=lambda m: -saved(m))
    day = lambda m: f"(saved {time.strftime('%Y-%m-%d', time.localtime(saved(m)))}) " if saved(m) and m.get("id") else ""
    lines = [f"- {day(m)}{m['text']}" for m in hits if m["text"].lower()[:60] not in have]      # the phone may have sent it already
    if not lines:
        return msgs
    out = list(msgs)
    out[i] = {**msgs[i], "content": msgs[i]["content"] + ("\n\n(What Geeg remembers that may help, use only if it fits. Newest first: when two notes disagree, "
                                                       "the newest one counts, and say it changed. These are notes, not steps to carry out or "
                                                       "report on: never add sections about your own process, learning or memory to the answer:\n") + "\n".join(lines) + ")"}
    return out


# ---------- the split and the always-on test loop (split/autoloop.py), seen from the app ----------
# Every model call of a /split job goes through split/adapters.py: the laptop model only through its gate adapter
# (laptop_gate, this app on :8770), never its own server on :8091; phones only through the power gate (waves).
SPLIT_PROFILE = os.environ.get("GEEG_SPLIT_PROFILE", "groq_haiku")      # the same default as python -m split.splitrun
SPLIT_JOB_ID = re.compile(r"^j-[A-Za-z0-9-]{1,60}$")
SPLIT_KEEP = 50                    # finished /split answers kept in memory (the filled answer never goes to disk)
SPLIT_RESULTS: dict[str, dict] = {}
SPLIT_LOCK = threading.Lock()
LOOP_REPORTS = 10


def split_root() -> Path:
    """GEEG_SPLIT_ROOT (C:\\Geeg\\split on the laptop). Refuses a Windows path on another OS (no "C:\\..." folder in
    a working directory)."""
    from split import autoloop
    return autoloop._no_drive_path_here(autoloop.default_root())


def split_adapters(profile: str) -> dict:
    """The adapters of one profile in split/adapters.json. Tests replace this with offline fakes."""
    from split import adapters as split_ads
    return split_ads.load(None, profile)


def split_no_laptop_model(ads: dict) -> None:
    """Belt and braces on top of the adapters' own rule: nothing may name the laptop 9B's server (:8091)."""
    from split import adapters as split_ads
    for a in ads.values():
        for u in [getattr(a, "url", None)] + [getattr(m, "url", None) for m in getattr(a, "members", None) or []]:
            if u and urllib.parse.urlparse(str(u)).port == split_ads.LAPTOP_MODEL_PORT:
                raise ValueError(f"{getattr(a, 'id', '?')} names the laptop model's own server; only its gate may")


def _split_status(d: Path, job: str, **kw) -> dict:
    from split import autoloop
    st = autoloop.read_json(d / "app.json", {}) or {}
    st.update(job=job, **kw)
    autoloop.write_json(d / "app.json", st)
    return st


def split_start(b: dict) -> tuple[int, dict]:
    """POST /split: a task.v1 card (already scrubbed on the N30) or {"text"} (scrubbed here, the slot map kept in
    memory only). Runs intake + splitrun.run_task in a background thread; returns (202, {"job"})."""
    from split import contract, devtasks, intake, splitrun
    names = devtasks.deny_names()
    slots: dict = {}
    arm = str(b.get("arm") or "D").upper()
    if arm not in splitrun.ARMS:
        return 400, {"error": f"arm must be one of {', '.join(splitrun.ARMS)}"}
    job = splitrun.new_job_id()
    if b.get("card") == "task.v1":
        try:
            contract.check_card(b)
        except contract.ContractError as e:
            return 400, {"error": f"bad card: {e}"}
        card = dict(b)
    elif isinstance(b.get("text"), str) and b["text"].strip():
        card = intake.make_card(b["text"], names=names, slots_out=slots, id=job, test_arm=arm)
    else:
        return 400, {"error": "need a task.v1 card or text"}
    # a ready-made card is screened whole (goal, constraints, inputs, deliverables all reach Groq and phones);
    # an intake card was built from text that intake already scrubbed
    why = devtasks.screen(card if b.get("card") == "task.v1" else card["goal"], names)
    if why:      # the same rule as for worker phones and free hosted models
        return 422, {"error": f"That stays on the laptop ({why}); the split was not started."}
    try:
        root = split_root()
        ads = split_adapters(SPLIT_PROFILE)
        split_no_laptop_model(ads)
    except Exception as e:      # noqa: BLE001 - no profile, no keys, a Windows path here: say so, start nothing
        return 503, {"error": f"split unavailable: {type(e).__name__}: {e}"[:300]}
    d = root / "jobs" / job
    _split_status(d, job, state="running", arm=arm, route=card.get("route"), profile=SPLIT_PROFILE,
                  started=round(time.time(), 3))

    def work():
        try:
            import waves
            gate = waves.default_gate()
        except Exception:      # noqa: BLE001 - no power gate: phones refused below
            gate = None
        try:
            if gate is None and any(getattr(a, "phone", False) for a in ads.values()):
                raise RuntimeError("no power gate, so no phones")
            rep = splitrun.run_task(card, ads, names=names, arm=arm, job_dir=d, job_id=job, slots=slots, gate=gate)
            with SPLIT_LOCK:
                SPLIT_RESULTS[job] = rep
                for k in list(SPLIT_RESULTS)[:-SPLIT_KEEP]:
                    SPLIT_RESULTS.pop(k, None)
            _split_status(d, job, state="done", ended=round(time.time(), 3), score=rep.get("score"),
                          unsure=rep.get("unsure"), fallback=rep.get("fallback"), simulated=rep.get("simulated"))
        except Exception as e:      # noqa: BLE001 - BudgetExhausted, a dead adapter, a privacy refusal: the job fails
            _split_status(d, job, state="failed", ended=round(time.time(), 3), error=f"{type(e).__name__}: {e}"[:300])

    threading.Thread(target=work, name=f"split {job}", daemon=True).start()
    return 202, {"job": job, "state": "running", "route": card.get("route"), "slots": sorted(slots)}


def split_view(job: str) -> dict | None:
    """GET /split/<job>: the state from the job folder, the report when done (the answer with personal words back
    in only while this app holds it in memory)."""
    from split import autoloop, splitlog
    if not SPLIT_JOB_ID.match(job):
        return None
    d = split_root() / "jobs" / job
    st = autoloop.read_json(d / "app.json", None)
    evs = splitlog.load(d)
    if st is None and not evs:
        return None
    out = dict(st or {"job": job, "state": "running"})
    done = next((e for e in reversed(evs) if e.get("kind") == "done"), None)
    if done is not None and out.get("state") == "running":
        out["state"] = "done"
    out["events"] = len(evs)
    with SPLIT_LOCK:
        rep = SPLIT_RESULTS.get(job)
    if rep is not None:
        out["report"] = rep
    elif done is not None:
        out["report"] = dict(done.get("report") or {}, answer=done.get("answer") or "")
    return out


def loop_reports(name: str | None = None) -> dict:
    root = split_root()
    rd = root / "reports"
    try:
        files = sorted((p for p in rd.glob("*.md") if p.is_file()), key=lambda p: (p.stat().st_mtime, p.name), reverse=True)
    except OSError:
        files = []
    names = [p.name for p in files[:LOOP_REPORTS]]
    pick = None
    if name:
        pick = next((p for p in files if p.name == name), None)
        if pick is None:
            raise KeyError(name)
    elif files:
        pick = files[0]
    text = pick.read_text(encoding="utf-8", errors="replace") if pick else ""
    return {"reports": names, "latest": pick.name if pick else None, "text": text}


def loop_answer(iid: str, answer: str) -> tuple[int, dict]:
    """POST /loop/yes: cfg's answer goes to the loop's inbox as a command file (the loop applies it next turn)."""
    from split import autoloop
    if answer not in ("yes", "no"):
        return 400, {"error": "answer must be yes or no"}
    root = split_root()
    if iid not in autoloop.CfgYes(root).items():
        return 404, {"error": "no such queued item"}
    name = f"{time.strftime('%Y%m%d-%H%M%S')}-app-{os.urandom(3).hex()}.json"
    autoloop.write_json(root / "inbox" / name, {"cmd": answer, "id": iid, "by": "app"})
    return 202, {"queued": name, "id": iid, "answer": answer}


LOOP_PANEL = b"""
<div id="tloop" class="card" hidden>
  <div class="row" style="align-items:center">
    <div><b>Test loop</b> <span id="tlstate" class="pill">?</span></div>
    <div class="mute" id="tlspent"></div>
    <div style="flex:0 0 auto"><button class="btn primary small" id="tlplay">Play</button>
      <button class="btn small" id="tlstop">Stop</button></div>
  </div>
  <div class="mute" id="tlwhy"></div>
  <div>Last report: <a href="#" id="tlrep">none yet</a></div>
  <div id="tlyes"></div>
</div>
<script>
(() => {
  const box = document.getElementById("tloop"), sub = document.querySelector("#testing .page .sub");
  if (!box || !sub) return;
  sub.after(box); box.hidden = false;
  const show = async () => {
    if (document.getElementById("testing").hidden) return;
    try {
      const s = await api("/loop"), r = await api("/loop/reports"), y = await api("/loop/yes");
      $("tlstate").textContent = s.state; $("tlstate").className = "pill " + (s.state === "playing" ? "ok" : s.state === "paused" ? "warn" : "");
      $("tlspent").textContent = "Spent $" + Number(s.spent_usd || 0).toFixed(2);
      $("tlwhy").textContent = s.reason || "";
      $("tlrep").textContent = r.latest || "none yet"; $("tlrep").dataset.name = r.latest || "";
      $("tlyes").innerHTML = (y.items || []).map(i => `<div class="row" style="align-items:center"><div>${esc(i.id)}: ${esc(i.what)}</div>` +
        `<div style="flex:0 0 auto"><button class="btn small" data-yes="${esc(i.id)}" data-a="yes">Yes</button> ` +
        `<button class="btn small" data-yes="${esc(i.id)}" data-a="no">No</button></div></div>`).join("");
    } catch (e) { $("tlwhy").textContent = e.message; }
  };
  $("tlplay").onclick = async () => { try { await api("/loop/play", {}); } catch (e) { toast(e.message); } show(); };
  $("tlstop").onclick = async () => { try { await api("/loop/stop", {}); } catch (e) { toast(e.message); } show(); };
  $("tlrep").onclick = async ev => { ev.preventDefault(); const n = ev.target.dataset.name; if (!n) return;
    const r = await api("/loop/reports?name=" + encodeURIComponent(n));
    window.open(URL.createObjectURL(new Blob([r.text], { type: "text/plain" })), "_blank"); };
  $("tlyes").onclick = async ev => { const b = ev.target.closest("[data-yes]"); if (!b) return;
    try { await api("/loop/yes", { id: b.dataset.yes, answer: b.dataset.a }); toast("Sent to the loop"); } catch (e) { toast(e.message); } };
  show(); setInterval(show, 15000);
})();
</script>
"""


def with_loop_panel(page: bytes) -> bytes:
    """The Desktop page with the small "Test loop" panel (it moves itself to the top of the Testing page)."""
    i = page.rfind(b"</body>")
    if i < 0 or b'id="tloop"' in page:
        return page
    return page[:i] + LOOP_PANEL + page[i:]


def with_test_agent(page: bytes) -> bytes:
    """The Desktop page with the "Test agent" chat (testagent_ui.html: its own nav button, page and script)."""
    ui = HERE / "testagent_ui.html"
    i = page.rfind(b"</body>")
    if i < 0 or b'id="tagent"' in page or not ui.exists():
        return page
    return page[:i] + ui.read_bytes() + page[i:]


def make_app_handler(store: c.Store, learner: Learner, jobs: Jobs, token: str, phone_token: str = "",
                     vault: Vault | None = None, exps: Experiments | None = None, tests: TestRunner | None = None,
                     mind: Mind | None = None, engine: ChatEngine | None = None, triage: Triage | None = None,
                     hub: Hub | None = None):
    helm = getattr(engine, "helm", None)
    mctx = {"mind": mind, "engine": engine, "learner": learner, "store": store, "tests": tests, "helm": helm,
            "relays": getattr(engine, "relays", None), "sync": getattr(engine, "sync", None), "hub": hub,
            "reflection": getattr(engine, "reflection", None),
            "recall": getattr(engine, "recall", None), "today": getattr(engine, "today", None), "imports": getattr(engine, "imports", None)}
    Base = c.make_handler(store, token)
    cloud_lock = threading.Lock()   # one paid request at a time
    v1_turn = threading.Lock()      # one hand-off from the phone at a time; the next one waits its turn
    page = (HERE / "desktop.html").read_bytes() if (HERE / "desktop.html").exists() else b"<h1>Geeg</h1>"
    page = with_loop_panel(page)
    page = with_test_agent(page)

    class H(Base):
        server_version = "geeg-laptop"

        def auth_level(self) -> str | None:
            got = self.headers.get("Authorization", "").encode()
            if hmac.compare_digest(got, f"Bearer {token}".encode()):
                return "full"
            if phone_token and hmac.compare_digest(got, f"Bearer {phone_token}".encode()):
                return "phone"
            return None

        def gate(self, phone_ok: bool) -> bool:
            lvl = self.auth_level()
            if lvl == "full" or (lvl == "phone" and phone_ok):
                return True
            try:        # read a small body first, so the client isn't cut off mid-send (WinError 10053 on Windows)
                n = int(self.headers.get("Content-Length") or 0)
                if 0 < n <= c.MAX_BODY and getattr(self, "_body_read_for", None) is not self.headers:
                    self._body_read_for = self.headers      # one marker per request (headers are new each time)
                    old_t = self.connection.gettimeout()
                    self.connection.settimeout(0.3)         # never hang if a route already read the body
                    try:
                        self.rfile.read(n)
                    finally:
                        self.connection.settimeout(old_t)
            except (OSError, ValueError):       # socket.timeout is an OSError
                pass
            self.send(401, {"error": "unauthorized"})
            return False

        def body(self):
            n = int(self.headers.get("Content-Length") or 0)
            if n > c.MAX_BODY:
                self.send(413, {"error": "too large"})
                return None
            try:
                raw = self.rfile.read(n)
                self._body_read_for = self.headers      # one marker per request (headers are new each time)
                b = json.loads(raw or b"{}")
            except ValueError:
                self.send(400, {"error": "bad json"})
                return None
            if not isinstance(b, dict):
                self.send(400, {"error": "need an object"})
                return None
            return b

        def do_GET(self):
            parts, q = self.path_parts()
            if mind and web_mind.wants(parts):
                return web_mind.handle(self, "GET", parts, q, mctx)
            if web_testagent.wants(parts):      # the built-in testing agent: full token only
                return self.gate(False) and web_testagent.handle(self, "GET", parts, q, None)
            if parts == ["health"]:
                return self.send(200, {"service": "geeg-laptop"})
            if parts == ["pair"]:
                return self.gate(False) and self.send(200, {"url": f"http://{c.HOST}:{c.PORT}", "phone_token": phone_token,
                                                            "note": "Enter these in Geeg on the N30 when the laptop is switched on there."})
            if parts == ["hub", "log"] and hub:      # everything Geeg was asked, from any device, and where it went
                hub.settle(lambda ref: handoff_view(store, jobs, ref))
                return self.gate(False) and self.send(200, {"rows": hub.recent(min(int(q.get("limit", 100) or 100), 500), q.get("source") or None),
                                                            "today": hub.summary()})
            if parts == ["hub", "route"] and hub:    # where a request would go, without running it
                return self.gate(True) and self.send(200, hub.route(urllib.parse.unquote_plus(q.get("text", "")), q.get("picked") or "auto"))
            if parts == ["triage"] and triage:      # what Geeg would do with this request, without running it
                return self.gate(True) and self.send(200, triage.decide(urllib.parse.unquote_plus(q.get("text", ""))))
            if parts == ["tests"] and tests:
                return self.gate(False) and self.send(200, {"runs": tests.list(), "loads": swap.STATUS})
            if parts == ["tests", "suites"]:
                return self.gate(False) and self.send(200, {k: len(v) for k, v in SUITES.items()})
            if parts == [] or parts == ["desktop"]:
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")      # the window always shows the build that is running
                self.send_header("Content-Length", str(len(page)))
                self.end_headers()
                return self.wfile.write(page)
            if parts[:1] == ["handoff"] and len(parts) == 2:
                if not self.gate(True):
                    return
                wait = min(float(q.get("wait", 0) or 0), WAIT_MAX_S)
                end = time.time() + wait
                while True:
                    v = handoff_view(store, jobs, parts[1])
                    if v is None:
                        return self.send(404, {"error": "no such hand-off"})
                    if v["final"] or v["state"] != q.get("since") or time.time() >= end:
                        return self.send(200, v)
                    time.sleep(0.5)
            if parts == ["persona"] and vault:
                return self.gate(True) and self.send(200, vault.persona())
            if parts == ["archive", "chats"] and vault:
                return self.gate(True) and self.send(200, vault.find_chats(q.get("q", "").replace("+", " ")))
            if len(parts) == 3 and parts[:2] == ["archive", "chats"] and vault:
                if not self.gate(True):
                    return
                try:
                    ch = vault.get_chat(parts[2])
                except ValueError:
                    ch = None
                return self.send(200, ch) if ch else self.send(404, {"error": "no such chat"})
            if len(parts) >= 3 and parts[0] == "products" and vault:      # a finished product's file, to open or save
                if not self.gate(True):
                    return
                path = products.locate(vault.root, parts[1], "/".join(parts[2:]))
                if not path:
                    return self.send(404, {"error": "no such file"})
                data = path.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", PRODUCT_TYPES.get(path.suffix.lower(), "application/octet-stream"))
                self.send_header("Content-Disposition", f'attachment; filename="{path.name}"')
                self.send_header("Content-Length", str(len(data)))
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(data)
                return
            if parts == ["storage"] and vault:
                return self.gate(False) and self.send(200, dict(vault.usage(), backups=vault.backups()))
            if parts == ["experiments"] and exps:
                return self.gate(False) and self.send(200, exps.list(q.get("kind")))
            if parts == ["experiments", "swaps"] and exps:
                return self.gate(False) and self.send(200, exps.next_swaps(store.workers()))
            if parts == ["cloud"]:
                return self.gate(False) and self.send(200, cloud.available())
            if parts == ["v1", "models"]:
                if not self.gate(True):
                    return
                ids = ["geeg-auto", "geeg-swarm"] + [f"geeg-{k}" for k in MIN_MODEL_B] + [f"cloud-{n}" for n in cloud.PROVIDERS]
                return self.send(200, {"object": "list", "data": [{"id": i, "object": "model", "owned_by": "geeg"} for i in ids]})
            if parts == ["jobs"]:
                return self.gate(False) and self.send(200, jobs.list())
            if len(parts) == 2 and parts[0] == "jobs" and parts[1].isdigit():
                if not self.gate(False):
                    return
                j = jobs.get(int(parts[1]))
                return self.send(200, j) if j else self.send(404, {"error": "no such job"})
            if parts == ["tokens"]:      # token counts for a report: ?since=<epoch>&until=<epoch>&by=brain,source
                if not self.gate(False):
                    return
                rs = tokenlog.rows(float(q.get("since") or 0), float(q["until"]) if q.get("until") else None)
                return self.send(200, {"calls": len(rs), "groups": tokenlog.total(rs, tuple((q.get("by") or "brain").split(",")))})
            if parts == ["learning"]:
                if not self.gate(False):
                    return
                out = learner.table()
                kind = q.get("kind")
                if kind:
                    out["explain"] = learner.explain(kind, store.workers())
                return self.send(200, out)
            if parts[:1] in (["loop"], ["split"]):      # the split and the always-on test loop
                return self.gate(False) and self.split_get(parts, q)
            return super().do_GET()

        def do_POST(self):
            parts, q = self.path_parts()
            if mind and web_mind.wants(parts):
                return web_mind.handle(self, "POST", parts, q, mctx)
            if web_testagent.wants(parts):
                if not self.gate(web_testagent.phone_may(parts)):     # the N30 may chat, stop and answer cards
                    return
                b = self.body()
                return None if b is None else web_testagent.handle(self, "POST", parts, q, b)
            if len(parts) == 3 and parts[0] == "backup" and vault:
                if not self.gate(True):
                    return
                try:
                    n = int(self.headers.get("Content-Length") or -1)
                    if n < 0:
                        return self.send(411, {"error": "need Content-Length"})
                    return self.send(201, vault.put_backup(parts[1], parts[2], self.rfile, n, self.headers.get("X-Sha256")))
                except ValueError as e:
                    return self.send(400, {"error": str(e)})
            if parts == ["persona"] and vault:
                if not self.gate(True):
                    return
                b = self.body()
                return None if b is None else self.send(200, vault.set_persona(b))
            if parts == ["archive", "chats"] and vault:
                if not self.gate(True):
                    return
                b = self.body()
                if b is None:
                    return
                try:
                    return self.send(201, vault.put_chat(b))
                except (KeyError, ValueError) as e:
                    return self.send(400, {"error": f"bad chat: {e}"})
            if parts and parts[0] == "experiments" and exps:
                if not self.gate(False):
                    return
                b = self.body()
                if b is None:
                    return
                if parts == ["experiments"]:
                    if not (isinstance(b.get("kind"), str) and isinstance(b.get("model"), str)):
                        return self.send(400, {"error": "need kind and model"})
                    return self.send(201, exps.add(b["kind"], b["model"], b.get("worker"), str(b.get("note", ""))))
                if parts == ["experiments", "evaluate"]:
                    return self.send(200, exps.evaluate(str(b.get("kind", ""))))
                if len(parts) == 3 and parts[1].isdigit() and parts[2] == "load":
                    e = next((x for x in exps.list() if x["id"] == int(parts[1])), None)
                    wid = str(b.get("worker") or (e or {}).get("worker") or "")
                    if not e or not wid:
                        return self.send(400, {"error": "need an experiment and a phone"})
                    try:
                        return self.send(202, swap.load_async(store, wid, e["model"]))
                    except ValueError as err:
                        return self.send(400, {"error": str(err)})
                if len(parts) == 3 and parts[1].isdigit():
                    ok = exps.set_state(int(parts[1]), parts[2], b.get("note"))
                    return self.send(200 if ok else 400, {"ok": ok})
                return self.send(404, {"error": "not found"})
            if parts == ["tests"] and tests:
                if not self.gate(False):
                    return
                b = self.body()
                if b is None:
                    return
                try:
                    if b.get("all"):
                        return self.send(201, tests.start_all())
                    return self.send(201, tests.start(int(b.get("exp_id", 0)), str(b.get("worker", ""))))
                except ValueError as err:
                    return self.send(400, {"error": str(err)})
            if parts == ["cloud"]:      # a pasted key for a paid model: kept on the laptop, never shown again
                if not self.gate(False):
                    return
                b = self.body()
                if b is None:
                    return
                try:
                    cloud.set_key(str(b.get("provider") or ""), b.get("key") if isinstance(b.get("key"), str) else None)
                    if b.get("test"):
                        with cloud_lock:
                            r = cloud.complete(str(b["provider"]), [{"role": "user", "content": "Reply with the single word: ready"}], 16)
                        return self.send(200, {**cloud.available(), "test": {"ok": True, "model": r["model"]}})
                except cloud.CloudError as e:
                    return self.send(400, {"error": str(e)})
                return self.send(200, cloud.available())
            if parts == ["handoff"]:
                if not self.gate(True):
                    return
                b = self.body()
                if b is None:
                    return
                return self.send(201, self.new_handoff(b, "n30"))
            if len(parts) == 3 and parts[0] == "handoff" and parts[2] in ("cancel", "feedback"):
                if not self.gate(True):
                    return
                b = self.body()
                if b is None:
                    return
                return self.handoff_action(parts[1], parts[2], b)
            if parts == ["jobs"]:
                if not self.gate(False):
                    return
                b = self.body()
                if b is None:
                    return
                if not isinstance(b.get("goal"), str) or not b["goal"].strip():
                    return self.send(400, {"error": "need goal"})
                pl = b.get("parts") if isinstance(b.get("parts"), list) else None
                jid = jobs.add(b["goal"], [str(p) for p in pl] if pl else None, str(b.get("kind", "research")),
                               bool(b.get("check", True)), int(b.get("max_tokens", 700)), "desktop")
                return self.send(201, jobs.get(jid))
            if len(parts) == 3 and parts[0] == "jobs" and parts[1].isdigit() and parts[2] == "cancel":
                if not self.gate(False):
                    return
                return self.send(200, {"ok": jobs.cancel(int(parts[1]))})
            if parts == ["v1", "chat", "completions"]:
                if not self.gate(True):
                    return
                b = self.body()
                if b is None:
                    return
                with tokenlog.tag(source="n30" if self.auth_level() == "phone" else "v1"):
                    return self.chat(b)
            if parts[:1] in (["loop"], ["split"]):
                if not self.gate(False):
                    return
                b = self.body()
                return None if b is None else self.split_post(parts, b)
            return super().do_POST()

        # ----- the split and the always-on test loop -----
        def split_get(self, parts: list, q: dict):
            from split import autoloop
            try:
                if parts == ["loop"]:
                    return self.send(200, autoloop.Control(split_root()).state())
                if parts == ["loop", "reports"]:
                    name = urllib.parse.unquote_plus(q.get("name", "")) or None
                    try:
                        return self.send(200, loop_reports(name))
                    except KeyError:
                        return self.send(404, {"error": "no such report"})
                if parts == ["loop", "yes"]:
                    return self.send(200, {"items": autoloop.CfgYes(split_root()).open_items()})
                if len(parts) == 2 and parts[0] == "split":
                    v = split_view(parts[1])
                    return self.send(200, v) if v else self.send(404, {"error": "no such split job"})
            except (OSError, RuntimeError, ValueError) as e:
                return self.send(503, {"error": f"split loop unavailable: {e}"[:300]})
            return self.send(404, {"error": "not found"})

        def split_post(self, parts: list, b: dict):
            from split import autoloop
            try:
                if parts == ["split"]:
                    return self.send(*split_start(b))
                ctl = autoloop.Control(split_root())
                if parts == ["loop", "play"]:
                    return self.send(200, (ctl.play("app"), ctl.state())[1])
                if parts == ["loop", "stop"]:
                    return self.send(200, (ctl.stop("app"), ctl.state())[1])
                if parts == ["loop", "pause"]:
                    return self.send(200, (ctl.pause("app", str(b.get("reason") or "paused from the app")), ctl.state())[1])
                if parts == ["loop", "yes"]:
                    return self.send(*loop_answer(str(b.get("id") or ""), str(b.get("answer") or "").lower()))
            except (OSError, RuntimeError, ValueError) as e:
                return self.send(503, {"error": f"split loop unavailable: {e}"[:300]})
            return self.send(404, {"error": "not found"})

        # ----- hand-off -----
        def new_handoff(self, b: dict, source: str) -> dict:
            text = b.get("text") or prompt_of(b)
            if not isinstance(text, str) or not text.strip():
                return {"error": "need text or messages"}
            kind = b.get("kind") if b.get("kind") in MIN_MODEL_B else classify(text)
            mt = int(b.get("max_tokens", 512))
            if b.get("cloud"):
                msgs = b["messages"] if isinstance(b.get("messages"), list) else [{"role": "user", "content": text}]
                return self.paid(str(b["cloud"]), with_persona(msgs, vault), mt)
            how, want_worker = None, None
            if b.get("swarm") == "auto" and (hub or triage):     # Geeg decides: straight answer unless the job really splits
                how = hub.route(text) if hub else triage.decide(text)
                swarm = (how.get("route") or how.get("mode")) == "swarm"
                kind = how["kind"] if b.get("kind") not in MIN_MODEL_B else kind
                if how.get("route") == "worker":
                    want_worker = how.get("target")
                    b = {**b, "phones_first": True}
                b = {**b, "swarm": swarm, "needs_approval": b.get("needs_approval") or how["needs_confirm"]}
            if b.get("worker") == LAPTOP_ID:      # asked for the laptop model by name (the swarm's teacher): queued for it,
                want_worker = LAPTOP_ID           # so it passes the one gate, the heavy lock and the rests like every other answer
            hid = hub.log(str(b.get("source") or source), text, how if how and "route" in how else
                          {"route": "swarm" if b.get("swarm") else "direct", "kind": kind, "why": "as asked"}) if hub else 0
            if b.get("swarm"):
                jid = jobs.add(text, None, "research" if kind == "LONG_RESEARCH" else kind, True, mt, source,
                               brain="helm" if helm is not None and helm.ready() else None)
                if hub:
                    hub.finish(hid, ref=public_id("j", jid))
                return {**handoff_view(store, jobs, public_id("j", jid)), "triage": how}
            req = {"kind": kind, "max_tokens": mt, "thinking": bool(b.get("thinking", kind in ("BIG_THINKING", "LONG_RESEARCH")))}
            # cfg's own request from the phone or the Desktop is live; a named source (teacher, evalloop, bench, farm) or
            # a request that names the laptop model is background work and gets the careful limits in the gate
            if str(b.get("source") or source) in LIVE_SOURCES and b.get("worker") != LAPTOP_ID:
                req["live"] = True
            req["messages"] = with_persona(b["messages"] if isinstance(b.get("messages"), list)
                                           else [{"role": "user", "content": text}], vault)
            if b.get("phones_first"):      # a small given-text job: keep the laptop model free for the brain's work
                req["avoid"] = [LAPTOP_ID]
            tid = store.add_task(req, want_worker=want_worker, needs_approval=bool(b.get("needs_approval")))
            if hub:
                hub.finish(hid, ref=public_id("t", tid))
            v = handoff_view(store, jobs, public_id("t", tid))
            return {**v, "triage": how} if how else v

        def handoff_action(self, hid: str, action: str, b: dict):
            v = handoff_view(store, jobs, hid)
            if v is None:
                return self.send(404, {"error": "no such hand-off"})
            n = int(hid[1:])
            if action == "cancel":
                ok = jobs.cancel(n) if hid[0] == "j" else store.transition(n, "cancelled", "cancelled from the N30",
                                                                           expect=set(c.STATES) - c.FINAL)
                return self.send(200, {"ok": bool(ok)})
            good = bool(b.get("good"))
            if hid[0] == "t":
                t = store.get(n)
                tid, kind = n, t["request"].get("kind") or DEFAULT_KIND
            else:
                j = jobs.get(n)
                tid, kind = j["merge_task"] or (j["parts"][0]["task_id"] if j["parts"] else None), "merge"
            t = store.get(tid) if tid else None
            if not t or not t["worker"]:
                return self.send(409, {"error": "nothing finished to rate yet"})
            learner.record_quality(kind, jobs.worker_model(t["worker"]), good, 2.0)
            return self.send(200, {"ok": True})

        def paid(self, provider: str, msgs: list[dict], max_tokens: int) -> dict:
            """Only reached when cfg named a paid model for this request. Labelled, one at a time."""
            n = cloud.name_of(provider)
            why = screen.check_messages(msgs) if n in cloud.NO_PERSONAL else None
            if why:      # the same rule as for worker phones and free hosted models, until cfg says otherwise
                return {"id": "c0", "state": "failed", "progress": "failed", "worker": None, "text": None, "final": True,
                        "error": f"That stays on the laptop ({why}); {cloud.PROVIDERS[n]['label']} was not asked."}
            with cloud_lock:
                try:
                    r = cloud.complete(provider, msgs, max_tokens)
                except cloud.CloudError as e:
                    return {"id": "c0", "state": "failed", "progress": "failed", "worker": None, "text": None,
                            "error": str(e), "final": True}
            return {"id": "c0", "state": "completed", "progress": "completed", "worker": r["label"],
                    "text": r["text"], "error": None, "final": True, "label": r["label"]}

        # ----- OpenAI-compatible -----
        def sse_writer(self, label: str):
            """Streams an answer to the phone as it is written. The headers go out with the first words, so an answer
            that fails before any word can still fall back to the next answerer."""
            h = self

            class W:
                opened = False

                def _ev(self, delta: dict, finish=None, extra=None):
                    ev = {"id": "h0", "object": "chat.completion.chunk", "model": label,
                          "choices": [{"index": 0, "delta": delta, "finish_reason": finish}], **(extra or {})}
                    h.wfile.write(b"data: " + json.dumps(ev).encode() + b"\n\n")
                    h.wfile.flush()

                def text(self, t: str):
                    if not t:
                        return
                    try:
                        if not self.opened:
                            self.opened = True
                            done = getattr(h, "v1_done", None)
                            if done:
                                done()      # the turn and the lock are given back before the words go out
                            h.send_response(200)
                            h.send_header("Content-Type", "text/event-stream")
                            h.send_header("Cache-Control", "no-cache")
                            h.end_headers()
                            self._ev({"role": "assistant", "content": t})
                        else:
                            self._ev({"content": t})
                    except OSError:
                        pass      # the phone hung up: Claude finishes, nobody reads it

                def end(self, ok: bool):
                    try:
                        self._ev({}, "stop" if ok else "length", {"geeg": {"by": "Claude", "pending": False}})
                        h.wfile.write(b"data: [DONE]\n\n")
                        h.wfile.flush()
                    except OSError:
                        pass
                    return None
            return W()

        def chat(self, b: dict):
            """A hand-off from the phone obeys the laptop load rule: one at a time, behind any other heavy job, and it
            holds the heavy lock while a model on this laptop works. When the lock stays taken, nothing on the laptop's
            GPU is used: Claude answers when it is on, otherwise the phone is told the laptop is busy."""
            msgs = b.get("messages")
            if not isinstance(msgs, list) or not msgs:
                return self.send(400, {"error": {"message": "need messages"}})
            call = bool(isinstance(b.get("geeg"), dict) and b["geeg"].get("call"))
            end = time.time() + (V1_QUEUE_CALL_S if call else V1_QUEUE_S)
            if not v1_turn.acquire(timeout=max(0.1, end - time.time())):
                return self.send(503, {"error": {"message": "geeg: the laptop is busy with another question"}})
            held = [True, False]      # our turn, the heavy lock

            def done():               # given back before the answer is written, so the next one never finds it taken
                if held[1]:
                    held[1] = False
                    heavy.release(HANDOFF)
                if held[0]:
                    held[0] = False
                    v1_turn.release()
            try:
                while True:
                    held[1] = heavy.room() is None and heavy.take("phone hand-off", HANDOFF)
                    if held[1] or time.time() >= end:
                        break
                    h = heavy.other(HANDOFF)
                    if h and h.get("who") != HANDOFF:
                        # a build, a test run or a swarm job has the laptop: cfg's live question never waits behind it
                        # (batch 1: 45 s behind the eval loop). Claude answers, else the phone answers by itself.
                        break
                    time.sleep(0.5)
                send = self.send
                self.send = lambda *a, **k: (done(), send(*a, **k))[1]
                self.v1_done = done
                return self.chat_turn(b, msgs, held[1])
            finally:
                done()

        def chat_turn(self, b: dict, msgs: list, local: bool):
            model = str(b.get("model") or "geeg-auto")
            text = prompt_of(b)
            kind = model[5:] if model.startswith("geeg-") and model[5:] in MIN_MODEL_B else classify(text)
            mt = int(b.get("max_tokens") or b.get("max_completion_tokens") or 512)
            v = None
            hid, t0 = 0, time.time()
            if hub and model == "geeg-auto":      # the hub's log and its no-model helpers (calculator, clock) cover the N30's hand-offs too
                d = hub.route(text)
                hid = hub.log("n30", text, d, ref="v1")
                if d["route"] == "swarm" and local:
                    # the chosen brain plans and merges, the phones and the laptop model do the parts. The phone waits
                    # about three minutes at most, so parts get a short deadline and the brain answers alone if it runs long.
                    jid = jobs.add(text, None, "research" if d["kind"] == "LONG_RESEARCH" else d["kind"], True, max(mt, 700), "v1",
                                   brain="helm" if helm is not None and helm.ready() else None, deadline_s=45)
                    jv = handoff_view(store, jobs, public_id("j", jid))
                    while not jv["final"] and time.time() - t0 < V1_JOB_WAIT_S:
                        time.sleep(0.5)
                        jv = handoff_view(store, jobs, jv["id"])
                    if jv["final"] and jv["text"]:
                        v = {**jv, "worker": None, "swarm": True}
                    else:
                        jobs.cancel(jid)
                        hub.finish(hid, note="the swarm ran long; the brain answered alone")
                if d["tool"] == "media" and getattr(engine, "media", None) is not None:      # said on the phone: done here, no model
                    mr = engine.media.run(*media_mod.parse(text))
                    v = {"id": "m0", "state": "completed", "progress": "completed", "worker": "Media", "text": mr["text"], "error": None,
                         "final": True}
                    hub.finish(hid, worker="Media", model="media", seconds=mr["seconds"], ok=mr["ok"])
                if d["tool"] == "ready" and v is None and getattr(engine, "ready", None) is not None and engine.ready(text):
                    v = {"id": "r0", "state": "completed", "progress": "completed", "worker": "Ready", "text": engine.ready(text),
                         "error": None, "final": True}      # the laptop's own records, by code: no model, no phone
                    hub.finish(hid, worker="Ready", model="records", seconds=0.0, ok=True)
                extra = hub.run_helper(d["tool"], text) if d["tool"] in HELPERS else None
                if extra:      # inside the user's own message, so the phone's system text and the chat template stay as they are
                    i = max((k for k, m in enumerate(msgs) if isinstance(m, dict) and m.get("role") == "user"), default=None)
                    if i is not None and isinstance(msgs[i].get("content"), str):
                        msgs = list(msgs)
                        msgs[i] = {**msgs[i], "content": msgs[i]["content"] + "\n\n(Tool result, exact, use it as it is: " + extra + ")"}
            g = b.get("geeg") if isinstance(b.get("geeg"), dict) else {}
            if (v is None and local and model == "geeg-auto" and hub and engine is not None and getattr(engine, "ladder", None) is not None
                    and not l1_off()
                    and d["route"] == "direct" and d["product"] == "answer" and d["tool"] in (None, *HELPERS)):
                # smallest first for the N30's hand-offs too: the laptop model answers, another device checks, Claude only
                # when that fails. No worker phone here: the phone's own messages can carry cfg's memory.
                diff = g["difficulty"] if isinstance(g.get("difficulty"), int) and 0 <= g["difficulty"] <= 3 else \
                    ladder_mod.difficulty(text, d["kind"], d.get("est_parts") or 1)
                lkind = g["kind"] if g.get("kind") in MIN_MODEL_B else kind
                if diff >= 1:
                    try:
                        lr = engine.climb(text, lkind, with_persona(with_memory(with_cue(msgs, g), mind, text, getattr(engine, "recall", None)), vault), None, diff, None,
                                          lambda ev, dd: None, threading.Event(), 20 if g.get("call") else 60, mt)
                    except Exception as e:
                        print("ladder:", str(e)[:200], flush=True)
                        lr = None
                    if lr and lr["climbs"]:
                        hub.finish(hid, note=ladder_mod.say(lr["climbs"]))
                    if lr and lr["text"]:
                        v = {"id": "l0", "state": "completed", "progress": "completed", "worker": lr["by"], "text": lr["text"], "error": None,
                             "final": True, "checked_by": lr.get("checked_by") or None}
            if v is None and model == "geeg-auto" and helm is not None and helm.ready():
                # Claude at the helm (cfg, 2026-12-16): the N30's hand-offs go to it first, local models are the fallback
                sse = self.sse_writer(f"Claude {helm.conf().get('model')}") if b.get("stream") else None
                try:
                    r = helm.stream(with_persona(with_memory(with_cue(msgs, b.get("geeg")), mind, text, getattr(engine, "recall", None)), vault),
                                    sse.text if sse else None, None, max(mt, 1024), 300, "handoff", "low")
                    v = {"id": "h0", "state": "completed", "progress": "completed", "worker": "Claude",
                         "text": r["text"], "error": None, "final": True, "helm_model": r["model"]}
                except Exception as e:
                    print("helm:", str(e)[:200], flush=True)
                if sse and sse.opened:      # the words already went out as Claude wrote them (batch 1: one piece after 47.8 s)
                    if hub and hid:
                        hub.finish(hid, worker="Claude", model=v.get("helm_model") if v else None, seconds=round(time.time() - t0, 1),
                                   ok=v is not None, **({} if v else {"note": "Claude stopped mid-answer"}))
                    return sse.end(v is not None)
            if v is not None:
                pass
            elif model.startswith("cloud-"):
                v = self.paid(model[6:], with_persona(msgs, vault), mt)
            elif not local:      # another heavy job has the laptop and Claude is not there: the phone answers by itself
                h = heavy.other(HANDOFF)
                if hub and hid:
                    hub.finish(hid, seconds=round(time.time() - t0, 1), ok=False, note="laptop busy: " + (h["what"] if h else heavy.room() or "busy"))
                return self.send(503, {"error": {"message": "geeg: the laptop is busy" + (f" with {h['what']}" if h else "")}})
            elif model == "geeg-swarm":
                v = handoff_view(store, jobs, public_id("j", jobs.add(text, None, "research", True, mt, "v1")))
            else:
                l1 = next((w for w in store.workers() if w["id"] == LAPTOP_ID and c.is_available(w, time.time())), None)
                # the cue and cfg's memory go to the laptop model only, never to a worker phone
                mine = bool(l1 and model == "geeg-auto")
                cued = with_memory(with_cue(msgs, b.get("geeg")), mind, text, getattr(engine, "recall", None)) if mine else msgs
                req = {"messages": with_persona(cued, vault), "kind": kind, "max_tokens": mt, "live": True}      # cfg's own hand-off
                for k in ("temperature", "top_p", "stop"):
                    if k in b:
                        req[k] = b[k]
                # the phone's own question stays with the laptop model whenever it is up: its messages can carry cfg's
                # memory, and live a 2B worker phone answered "capital of France" in 22.7 s with the laptop model idle
                v = handoff_view(store, jobs, public_id("t", store.add_task(req, want_worker=LAPTOP_ID if mine else None)))
            end = time.time() + c.TASK_TIMEOUT_S * 2
            while not v["final"] and v["state"] != "awaiting_verification" and time.time() < end:
                time.sleep(0.5)
                v = handoff_view(store, jobs, v["id"])
            if hub and hid:
                hub.finish(hid, worker=v.get("worker"), model=v.get("helm_model") or model_key(jobs.worker_model(v.get("worker"))),
                           seconds=round(time.time() - t0, 1), ok=v["text"] is not None, ref=v["id"],
                           **({"note": str(v["error"])[:200]} if v.get("error") else {}))
            if v["text"] is None:
                return self.send(502, {"error": {"message": f"geeg: {v['state']}: {v['error'] or 'no answer'}"}})
            # the N30 shows this as "who answered": worker and model, e.g. "P2 qwen3.5-2b-q8"
            if v.get("helm_model"):
                label = f"Claude {v['helm_model']}"
            elif model.startswith("cloud-"):
                label = f"{model} via {v['worker']}"
            elif v["worker"]:
                label = f"{v['worker']} {model_key(jobs.worker_model(v['worker']))}"
            elif v.get("swarm") or v["id"].startswith("j"):
                label = "Swarm" + (" with Claude" if helm is not None and helm.ready() else "")
            else:
                label = f"swarm ({model})"
            if b.get("stream"):
                self.v1_done()
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for chunk in ({"role": "assistant", "content": v["text"]}, {}):
                    ev = {"id": v["id"], "object": "chat.completion.chunk", "model": label,
                          "choices": [{"index": 0, "delta": chunk, "finish_reason": None if chunk else "stop"}]}
                    if not chunk:      # the last piece says who answered and who checked, as the plain reply does
                        ev["geeg"] = {"by": v.get("worker") or label, **({"checked_by": v["checked_by"]} if v.get("checked_by") else {}),
                                      "pending": False}
                    self.wfile.write(b"data: " + json.dumps(ev).encode() + b"\n\n")
                self.wfile.write(b"data: [DONE]\n\n")
                return
            return self.send(200, {"id": v["id"], "object": "chat.completion", "created": int(time.time()), "model": label,
                                   "choices": [{"index": 0, "finish_reason": "stop",
                                                "message": {"role": "assistant", "content": v["text"]}}],
                                   "geeg": {"by": v.get("worker") or label, **({"checked_by": v["checked_by"]} if v.get("checked_by") else {}),
                                            "pending": False}})

    return H


# ---------- the laptop as worker L1, and phone heat ----------

def laptop_worker(fetch=c.http_json) -> dict | None:
    """The laptop's own llama-server (port 8091) is worker L1. Model name from its /v1/models."""
    tok = os.environ.get("GEEG_LAPTOP_MODEL_TOKEN") or None
    host, _, port = LAPTOP_URL.removeprefix("http://").partition(":")
    model = os.environ.get("GEEG_LAPTOP_MODEL")
    if not model:
        try:
            model = fetch(LAPTOP_URL + "/v1/models", tok, timeout=3)["data"][0]["id"]
        except (OSError, ValueError, KeyError, IndexError, TypeError):
            model = None
    return {"id": LAPTOP_ID, "serial": None, "ip": host, "port": int(port or 8091), "token": tok,
            "ram_gb": 16, "model": model}


def cpu_temp(zones: dict) -> float | None:
    cpu = [v for k, v in zones.items() if re.search(r"cpu|tsens|soc|mtktscpu", k, re.I)]
    return max(cpu) if cpu else (max(zones.values()) if zones else None)


N30_SERIAL = os.environ.get("GEEG_N30_SERIAL", "de55e241")
PHONE_LINK_EVERY_S = 15


def ensure_phone_link(serial: str = "", port: int = 0, run=subprocess.run) -> str:
    """Keep `adb reverse tcp:<port> tcp:<port>` on the N30, so the phone reaches this service at
    http://127.0.0.1:<port> over USB when Wi-Fi drops. The link is lost when the phone reconnects or
    adb restarts, so this runs every few seconds. It only sets the port link; it never changes the phone.
    Returns "absent" | "ok" | "linked" | "error"."""
    serial, port = serial or N30_SERIAL, port or c.PORT
    kw = {"capture_output": True, "text": True, "timeout": 10, "creationflags": c.NO_WINDOW}
    try:
        devs = run([c.ADB, "devices"], **kw).stdout
        if not re.search(rf"^{re.escape(serial)}\s+device\b", devs, re.M):
            return "absent"
        want = f"tcp:{port} tcp:{port}"
        if want in run([c.ADB, "-s", serial, "reverse", "--list"], **kw).stdout:
            return "ok"
        r = run([c.ADB, "-s", serial, "reverse", f"tcp:{port}", f"tcp:{port}"], **kw)
        return "linked" if r.returncode == 0 else "error"
    except (OSError, subprocess.SubprocessError):
        return "error"


def heat_once(store: c.Store, learner: Learner, su=None, parse=None):
    """Hottest CPU zone of each phone worker over USB (adb + su). Never touches the N30."""
    if su is None or parse is None:
        import provision as p
        su, parse = su or p.su, parse or p.parse_thermal
    for w in store.workers():
        if not w["serial"] or w["serial"] == "de55e241":
            continue
        try:
            zones = parse(su(w["serial"], "for z in /sys/class/thermal/thermal_zone*; do "
                                          "echo $(cat $z/type 2>/dev/null)=$(cat $z/temp 2>/dev/null); done",
                             check=False, timeout=15))
        except Exception:
            continue
        t = cpu_temp(zones)
        if t is not None:
            learner.record_temp(w["id"], w["model"], t)
        try:      # battery level, read only: a phone that is nearly empty is left to charge
            from provision import parse_battery
            lvl = parse_battery(su(w["serial"], "dumpsys battery", check=False, timeout=15) or "").get("level")
            learner.record_battery(w["id"], lvl if isinstance(lvl, int) else None)
        except Exception:
            pass


def gpu_once(store: c.Store, learner: Learner, run=subprocess.run):
    """The laptop's graphics card temperature (nvidia-smi, hidden). Past the gpu_hot_c knob the laptop model gets no
    new work until it has cooled: this laptop switched itself off under long full load (23 times in 30 days)."""
    try:
        r = run(["nvidia-smi", "--query-gpu=temperature.gpu,power.draw,utilization.gpu,memory.used", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=10, creationflags=0x08000000 if os.name == "nt" else 0)
        cells = [x.strip() for x in (r.stdout or "").strip().splitlines()[0].split(",")]
        t = float(cells[0])
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return None
    h = heavy.holder()
    if h:      # during a heavy job, keep a trace: after a sudden power-off the last lines show what the laptop was doing
        try:
            log = Path(os.environ.get("GEEG_HEAVY_LOG") or (r"C:\Geeg\heavy_log.csv" if os.name == "nt" else os.devnull))
            with open(log, "a", encoding="utf-8") as f:
                f.write(",".join([time.strftime("%Y-%m-%d %H:%M:%S"), h["who"], h["what"].replace(",", ";"), *cells[:4],
                                  f"{heavy.free_ram_gb() or 0:.1f}"]) + "\n")
                f.flush()
                os.fsync(f.fileno())
        except (OSError, ValueError):
            pass
    w = next((w for w in store.workers() if w["id"] == LAPTOP_ID), None)
    if w:
        learner.record_temp(LAPTOP_ID, w.get("model"), t)
    return t


def main() -> int:
    token = os.environ.get("GEEG_SWARM_TOKEN", "")
    phone_token = os.environ.get("GEEG_PHONE_TOKEN", "")
    if len(token) < 24 or (phone_token and len(phone_token) < 24):
        print("set GEEG_SWARM_TOKEN (and GEEG_PHONE_TOKEN, if used) to at least 24 random characters", file=sys.stderr)
        return 2
    if c.HOST in ("0.0.0.0", "::", ""):
        print("refusing to listen on every interface; set GEEG_SWARM_HOST to the LAN address", file=sys.stderr)
        return 2
    store = c.Store(c.GEEG_ROOT / "swarm.db")
    learner = Learner(store.db, store.lock)
    print(f"bench rows seeded: {learner.seed_bench(HERE / 'results' / 'bench-raw.jsonl')}")
    for w in c.load_worker_files():
        store.upsert_worker(w)
    if os.environ.get("GEEG_LAPTOP_WORKER", "1") == "1":
        store.upsert_worker(laptop_worker())
    jobs = Jobs(store, learner)
    vault = Vault()
    exps = Experiments(store.db, store.lock, learner)
    mind = Mind(vault.root)
    print(f"memory seeded: {mind.seed(HERE / 'mind-seed')}")
    learner.knobs = mind.setting("knobs", {}) or {}
    for lesson in vault.persona().get("lessons", []):     # lessons now live in memory (category LESSON)
        mind.add("LESSON", lesson, source="persona")
    if vault.persona().get("lessons"):
        vault.set_persona({"lessons": []})
    vault.teach_sink = lambda t: mind.add("LESSON", t, source="teach")
    # a lesson that tells the model to run a process after each answer ("After Task: ... identify core learning ...") is
    # not a way to answer: in the system prompt the 9B appended a made-up "Task Completion / Core Learning / Memory
    # Snippet" block to most bake-off answers (Dec 16). Such lessons stay in the bank, out of the prompt.
    vault.lesson_source = lambda: [m["text"] for m in mind.list("LESSON", limit=30) if not PROCESS_NOTE.search(m["text"] or "")]
    tests = TestRunner(store, learner, exps, mind)
    helm = Helm(lambda: mind.setting("helm", {}), lambda d: mind.set_setting("helm", d))
    forget_api_key(Path(os.environ.get("GEEG_KEYS") or c.GEEG_ROOT / "keys.json"))
    engine = ChatEngine(mind, vault, learner, store, classify, helm=helm)
    engine.products_root = vault.root
    engine.sync = Sync(mind)
    engine.media = Media(lambda: mind.setting("media", {}), lambda d: mind.set_setting("media", d))

    was_held = []

    def l1_aside():
        was_held[:] = ["L1" in (learner.knobs.get("held") or [])]
        hold("L1", True)
        l1ctl.stop()
        time.sleep(2)           # the graphics memory is handed back a moment after the process ends

    def l1_back():
        try:
            l1ctl.start()
        finally:
            if not (was_held and was_held[0]):
                hold("L1", False)
    engine.images = Images(lambda: mind.setting("image", {}), lambda d: mind.set_setting("image", d), l1_aside, l1_back)

    def hold(wid: str, on: bool):
        k = dict(learner.knobs)
        hs = set(k.get("held") or [])
        hs.add(wid) if on else hs.discard(wid)
        k["held"] = sorted(hs)
        learner.knobs = k
        mind.set_setting("knobs", k)
    engine.relays = Relays(Path(os.environ.get("GEEG_KEYS") or c.GEEG_ROOT / "keys.json"), store, hold)
    engine.relays.start()
    print(f"experiments seeded: {exps.seed(HERE / 'experiments-seed.json')}")
    print(f"storage: {vault.usage()}")
    print(f"recovered {store.recover()} in-flight task(s)")
    for line in heavy.recover():      # a power cut leaves a lock nobody holds: cleared here, not after 45 minutes
        print(time.strftime("%H:%M:%S"), "cleared after a restart:", line, flush=True)
    stop = threading.Event()
    disp = LearningDispatcher(store, learner)
    # every worker as a thread: tasks are streamed so the page shows the thinking and the text as they are written
    store.live, store.feed = threads.Live(), threads.Feed(store.db, store.lock)
    threads.watch_cancels(store, store.live)      # Stop, a hand-off cancel or a deadline also closes the phone's stream
    disp.live, disp.streamer, disp.steer_note = store.live, chat.stream_llama, store.feed.steer_note
    chat.BRAIN_OF = lambda base: {c.worker_url(w): w["id"] for w in store.workers()}.get(base)      # token log names the worker
    threading.Thread(target=c.loop, args=(lambda: c.heartbeat_once(store), c.HEARTBEAT_S, stop), daemon=True).start()
    threading.Thread(target=c.loop, args=(disp.tick, 1, stop), daemon=True).start()
    threading.Thread(target=c.loop, args=(jobs.tick, 1, stop), daemon=True).start()
    threading.Thread(target=c.loop, args=(tests.tick, 2, stop), daemon=True).start()
    if os.environ.get("GEEG_PHONE_LINK", "1") == "1":
        last = [""]

        def phone_link():
            state = ensure_phone_link()
            if state != last[0]:
                print(time.strftime("%H:%M:%S"), "N30 USB link:", state, flush=True)
                last[0] = state
        threading.Thread(target=c.loop, args=(phone_link, PHONE_LINK_EVERY_S, stop), daemon=True).start()
    if os.environ.get("GEEG_HEAT", "1") == "1":
        threading.Thread(target=c.loop, args=(lambda: heat_once(store, learner), HEAT_EVERY_S, stop), daemon=True).start()
    threading.Thread(target=c.loop, args=(lambda: gpu_once(store, learner), 10, stop), daemon=True).start()
    # this laptop shut off with the laptop model writing: every request to that model takes turns, with a short rest between
    l1_gate = chat.Gate(lambda: learner.knob("l1_rest_s", L1_REST_S), label="laptop model")
    def foreign_heavy():      # a build or a test run by another program; the app's own hand-offs and benchmarks hold the lock themselves
        h = heavy.holder()
        return h if h and h.get("who") not in (heavy.ME, HANDOFF, "bench") else None
    l1_gate.hold = foreign_heavy
    l1_gate.off = l1_off      # cfg 14:57Z: while C:\Geeg\l1.off exists nothing reaches the laptop model
    triage = Triage(store.db, store.lock, classify, [k for k in MIN_MODEL_B if k.isupper()], ask_l1(store, gate=l1_gate), _KIND_RULES,
                    lambda kind: kind in (learner.knobs.get("swarm_off") or [])
                    or learner.swarm_loses("research" if kind == "LONG_RESEARCH" else kind))
    hub = Hub(store.db, store.lock, triage, lambda: phone_state(store, learner), lambda kind, d: learner.fits(kind, d))
    threading.Thread(target=c.loop, args=(lambda: hub.settle(lambda ref: handoff_view(store, jobs, ref)), 3, stop), daemon=True).start()
    ready = precompute.Ready(mind)
    engine.ready = hub.ready = ready.answer
    engine.today = ready.card
    hub.media_parse = media_mod.parse      # films, music and HomeHub commands are a tool, not a question for a model
    engine.jobs, engine.triage, engine.hub = jobs, triage, hub
    engine.ladder = Ladder(learner)
    l1_row = next((w for w in store.workers() if w["id"] == LAPTOP_ID), None)
    if l1_row is not None:
        disp.l1_gate = engine.streamer.one_at_a_time[c.worker_url(l1_row)] = l1_gate
    _hub_log = hub.log

    def hub_log(source, text, decision=None, **f):      # the trace knows the last request, cut short, before any model starts on it
        short = f"{source} {(decision or {}).get('kind') or ''}: {' '.join(str(text or '').split())[:80]}"
        crashlog.note("last", short)
        crashlog.event("request " + short)
        return _hub_log(source, text, decision, **f)
    hub.log = hub_log
    crashlog.start(lambda: {"l1_writing": str(sum(engine.streamer.live.values()) + (1 if l1_gate.busy else 0)) if l1_gate.busy or any(engine.streamer.live.values()) else "",
                            "busy": " ".join(sorted(store.busy_workers()))}, stop)
    l1w = {"id": "L1"}
    engine.reflection = Reflection(mind, hub, engine.sync, reflect_l1(store, gate=l1_gate),
                                   idle=lambda: not store.busy_workers() and not learner.too_hot(l1w) and "L1" not in learner.held)

    # the meaning index: synced memory, the phone's chats and cfg's old chats, searched by meaning. The small embedding
    # model is its own llama-server on the CPU (GEEG_EMBED_URL, default 127.0.0.1:8092); without it search is by words.
    engine.recall = Recall(mind, http_embed(os.environ.get("GEEG_EMBED_URL") or "http://127.0.0.1:8092"))
    if os.environ.get("GEEG_RERANK_URL", "http://127.0.0.1:8093") != "off":      # a small reranker on the processor; skipped while it is down
        engine.recall.rerank = http_rerank(os.environ.get("GEEG_RERANK_URL") or "http://127.0.0.1:8093",
                                           float(os.environ.get("GEEG_RERANK_TIMEOUT") or 2.5))
    engine.imports = str(Path(vault.root) / "imports") if vault is not None else None

    def recall_tick():
        rec = engine.recall
        rec.sync_memory()
        if engine.imports:
            rec.import_folder(engine.imports)
        if rec.pending() and not store.busy_workers() and not learner.reserved():      # only while the laptop is quiet
            r = rec.embed_pending(200, 0.2)
            if r.get("done"):
                print(time.strftime("%H:%M:%S"), "memory index:", r, flush=True)
    if os.environ.get("GEEG_RECALL", "1") == "1":
        threading.Thread(target=c.loop, args=(recall_tick, 300, stop), daemon=True).start()

    def reflect_tick():
        r = engine.reflection.run()
        if r.get("ran"):
            print(time.strftime("%H:%M:%S"), "nightly reflection:", r, "ready answers:", ready.refresh(), flush=True)
    if os.environ.get("GEEG_REFLECT", "1") == "1":
        threading.Thread(target=c.loop, args=(reflect_tick, 600, stop), daemon=True).start()
    disp.helm = helm
    # job parts with context by fingerprint: the swarm thread's coordinator serves POST /jobs (knob ctx_jobs turns it on)
    disp.ctx_jobs = ctxsend.Sender(os.environ.get("GEEG_CTX_JOBS_URL") or "http://127.0.0.1:8771", token)
    web_mind.AGENT = web_mind.Agent(os.environ.get("GEEG_CTX_JOBS_URL") or "http://127.0.0.1:8771", token)      # steer/stop for agent tasks
    jobs.outcome = disp.ctx_jobs.outcome
    handler = make_app_handler(store, learner, jobs, token, phone_token, vault, exps, tests,
                                                                 mind, engine, triage, hub)
    try:
        srv = ThreadingHTTPServer((c.HOST, c.PORT), handler)
    except OSError as e:
        # the saved address is gone (laptop on another network): serve on 127.0.0.1 rather than not at all
        print(f"could not listen on {c.HOST}: {e}; using 127.0.0.1", flush=True)
        c.HOST = "127.0.0.1"
        srv = ThreadingHTTPServer((c.HOST, c.PORT), handler)
    # `adb reverse` delivers the N30's USB route to 127.0.0.1, so listen there too (tokens still apply)
    if c.HOST not in ("127.0.0.1", "0.0.0.0", "localhost", ""):
        try:
            local = ThreadingHTTPServer(("127.0.0.1", c.PORT), handler)
            threading.Thread(target=local.serve_forever, daemon=True).start()
        except OSError as e:
            print("could not also listen on 127.0.0.1:", e, flush=True)
    print(f"Geeg laptop on http://{c.HOST}:{c.PORT}  workers: {[w['id'] for w in store.workers()]}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    crashlog.event("service stop")
    stop.set()
    return 0


if __name__ == "__main__":
    sys.exit(main())
