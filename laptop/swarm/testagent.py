"""Geeg's built-in testing agent (cfg, Dec 16 19:32Z): a chat in the laptop app that only does testing, on cfg's
Claude API credit. Standard library only.

    Agent(root=None, *, api=None, split_root=None, repo=None, bank=None)
      .conversations(q="") / .new_conversation() / .view(cid) / .rename(cid, title) / .delete(cid)
      .turn(cid, text, *, model="auto", effort=None, emit, cancel, edit_of=None, retry=False)
      .answer_approval(aid, yes) -> dict          (only the app's Yes/No buttons call this)

How a turn runs: cfg's message is screened (nothing personal goes to the API), stored, and sent with the
conversation so far, the fixed charter and the knowledge pack (both cached as the prompt prefix) and the tools
below to claudechat.converse(), which streams the answer. Tool calls run here and their results go back, until
Claude answers without a tool. Every event goes to emit(event, data) for the page:
    text {text} · thinking {text} · tool {id, name, label} · tool_done {id, ok, summary} ·
    approval {id, kind, what, why, status} · note {text} · error {message} · done {model, cost_usd, seconds}

Tools (testing only): loop_status, loop_control, steer_next_batch, loop_history, list_reports, read_report,
read_log, list_cases, read_case, read_doc, draft_cases, draft_prompt_change, try_case, run_devtask,
devtask_status, list_cfg_yes, request_cfg_yes. Drafts go to the split root's cases/proposed and proposals
folders; the bank, rubrics, targets and prompts are never written. Anything only cfg may decide becomes a Yes/No
card (request_cfg_yes); only his tap applies it (answer_approval), and the agent learns the answer on its next
turn through an app note.

Answered by code, no model call (cfg 22:06Z: tokens as low as possible), each behind a switch, off by default:
  - the Step 10 live guide (settings.json "live_guide": true in this agent's folder; liveguide.py): "start guide",
    then one check at a time, cfg answers pass / fail <note> / odd <note> / skip; "skip part", "back",
    "build <id>", "guide summary", "restart guide", "resend loop", "stop guide". Results in live_checks.jsonl,
    resumable in any chat. The built command goals go to the split loop's inbox instead of to cfg.
  - the rotating pool's chat words (the split loop's own "rotating_pool" switch; split/taskpool.py): "today's pool"
    and "reassess now" (one cheap pool_reassess call, its tokens in the answer).
These turns are stored for the page but never sent to Claude with later turns.

Held-out cases are never listed, read, tried, steered or shown, and their ids are blanked in every text the agent
reads. Nothing here calls the laptop model, adb or a phone.

History: C:\\Geeg\\testagent\\agent.db (GEEG_TESTAGENT_ROOT overrides; ~/.geeg/testagent off Windows).
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import re
import sqlite3
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent                       # laptop/swarm
REPO = HERE.parents[1]
PROMPTS = HERE / "prompts" / "testagent"
TAG = "test-agent"
MAX_STEPS = 40                                               # tool rounds in one turn
MAX_TOKENS = 32000
TOOL_TEXT_MAX = 24000                                        # characters of one tool result
MODELS = ("claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5", "claude-fable-5-2")
MODEL_LABELS = {"claude-opus-5-5": "Opus 5.5", "claude-sonnet-5-5": "Sonnet 5.5", "claude-haiku-5-5": "Haiku 5.5",
                "claude-fable-5-2": "Fable 5.2"}
PLAN_ASK = re.compile(r"\b(plan|planning|roadmap|strategy|next (few |two |three |\d+ )?batch(es)?|"
                      r"batches ahead|test plan)\b", re.I)
YES_KINDS = ("bank_add", "locked_target", "model_swap", "download", "merge_main", "prompt_change")
YES_LABELS = {"bank_add": "Add cases to the bank", "locked_target": "Change a locked target",
              "model_swap": "Swap a model", "download": "Download a model", "merge_main": "Merge into main",
              "prompt_change": "Apply a prompt or rubric change"}
AREAS = ("chat", "tasks", "personality", "complexity", "coding", "memory")
TAGS = ("memory recall", "memory write", "tool choice", "tool args", "reasoning step", "instruction following",
        "personality", "speed", "safety")
# the knowledge pack: (label, path); missing files are skipped, so a doc that lands later joins on its own
PACK_DOCS = (
    ("Knowledge pack", PROMPTS / "knowledge.md"),
    ("evalloop/DESIGN.md", REPO / "evalloop" / "DESIGN.md"),
    ("evalloop/GRADING.md", REPO / "evalloop" / "GRADING.md"),
    ("evalloop/JUDGE.md", REPO / "evalloop" / "JUDGE.md"),
    ("evalloop/NOTES.md", REPO / "evalloop" / "NOTES.md"),
    ("evalloop/bank/rubrics.json", REPO / "evalloop" / "bank" / "rubrics.json"),
    ("evalloop/judge_routes.json", REPO / "evalloop" / "judge_routes.json"),
    ("docs/BATCH_FLOW.md", PROMPTS / "refs" / "BATCH_FLOW.md"),
    ("Report layout (sample)", PROMPTS / "refs" / "REPORT_LAYOUT.md"),
    ("docs/GEEG_TESTING_MATRIX.md", REPO / "docs" / "GEEG_TESTING_MATRIX.md"),
    ("docs/CLAUDE_DEV_AGENT.md", REPO / "docs" / "CLAUDE_DEV_AGENT.md"),
    ("docs/SWARM_SPLIT_DESIGN.md", REPO / "docs" / "SWARM_SPLIT_DESIGN.md"),
    ("docs/SWARM_WORKER_DESIGN.md", REPO / "docs" / "SWARM_WORKER_DESIGN.md"),
)
# read_doc may open these (relative to the repo); never the bank's case files (list_cases / read_case filter them)
DOC_ROOTS = ("evalloop", "docs", "laptop/swarm/prompts")
DOC_SUFFIXES = (".md", ".txt", ".json")
# this agent's own switches (<root>/settings.json); every one off by default
SETTINGS = {"live_guide": False, "live_guide_file": ""}
CODE_MODEL = "code"
GUIDE_START = re.compile(r"^(please\s+)?(start|begin|resume|continue|open|run)\s+(the\s+)?(step\s*10\s+)?(live\s+)?"
                         r"(test\s+)?(guide|checks)\W*$|^(step\s*10\s+)?live\s+(guide|checks)\W*$|^guide\W*$", re.I)
GUIDE_RESTART = re.compile(r"^(restart|reset)\s+(the\s+)?(live\s+)?guide\W*$|^new\s+guide\s+round\W*$", re.I)
GUIDE_SUMMARY = re.compile(r"^(live\s+)?(guide|checks?|live checks?)\s+(summary|status|results)\W*$", re.I)
GUIDE_STOP = re.compile(r"^(stop|pause|end|close|leave)\s+(the\s+)?(live\s+)?guide\W*$", re.I)
GUIDE_BUILD = re.compile(r"^build\s+([0-9a-f]{6,40})\W*$", re.I)
GUIDE_RESEND = re.compile(r"^resend\s+(the\s+)?loop\W*$", re.I)
POOL_TODAY = re.compile(r"^(show\s+(me\s+)?)?(today'?s|todays)\s+(task\s+)?pool\W*$|^pool\s+today\W*$", re.I)
POOL_REASSESS = re.compile(r"^reassess(\s+the)?(\s+pool)?(\s+now)?\W*$", re.I)


def default_root() -> Path:
    if os.environ.get("GEEG_TESTAGENT_ROOT"):
        return Path(os.environ["GEEG_TESTAGENT_ROOT"])
    return Path(r"C:\Geeg\testagent") if os.name == "nt" else Path.home() / ".geeg" / "testagent"


WITHHELD = "[line withheld by the privacy screen]"


def _split():
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))
    from split import autoloop, devtasks, models
    return autoloop, devtasks, models


def _iso(t: float | None = None) -> str:
    return _dt.datetime.fromtimestamp(time.time() if t is None else t).strftime("%Y-%m-%dT%H:%M")


def _cut(s, n: int) -> str:
    s = str(s or "")
    return s if len(s) <= n else s[:n] + "…"


def _jsonl(path: Path) -> list[dict]:
    out = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for ln in lines:
        ln = ln.strip()
        if not ln or ln.startswith("#"):
            continue
        try:
            d = json.loads(ln)
        except ValueError:
            continue
        if isinstance(d, dict):
            out.append(d)
    return out


def is_heldout(c: dict) -> bool:
    return str(c.get("set") or "").replace("-", "").replace("_", "").lower() == "heldout" or bool(c.get("held_out"))


def _err_name(e: BaseException) -> str:
    return type(e).__name__


# ---------- the real API (the tests pass split/fakeclaude.FakeClaudeApi instead) ----------
class RealApi:
    def __init__(self):
        import claudeapi
        import claudechat
        self._a, self._c = claudeapi, claudechat
        self.ClaudeAPIError, self.BudgetExhausted, self.RateLimited = (claudeapi.ClaudeAPIError,
                                                                       claudeapi.BudgetExhausted,
                                                                       claudeapi.RateLimited)

    def converse(self, messages, **kw):
        return self._c.converse(messages, **kw)

    def complete(self, prompt, **kw):
        return self._a.complete(prompt, **kw)

    def spent(self, tag=None):
        return self._a.spent(tag)


def _echo(content: list) -> list:
    try:
        import claudechat
        return claudechat.echo(content)
    except Exception:      # noqa: BLE001 - the same rule, kept here for a laptop without claudechat
        return [{k: v for k, v in b.items() if not k.startswith("_")} for b in content if isinstance(b, dict)]


def _runnable(content: list) -> list:
    k = max([i for i, b in enumerate(content) if isinstance(b, dict) and b.get("type") == "fallback"] or [-1])
    return [b for i, b in enumerate(content) if i > k and isinstance(b, dict) and b.get("type") == "tool_use"]


# ---------- storage ----------
SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (id INTEGER PRIMARY KEY, title TEXT, created REAL, updated REAL,
    cost REAL DEFAULT 0, model TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS messages (id INTEGER PRIMARY KEY, conv INTEGER, role TEXT, api TEXT, meta TEXT,
    created REAL);
CREATE INDEX IF NOT EXISTS messages_conv ON messages(conv, id);
CREATE TABLE IF NOT EXISTS guide_conv (conv INTEGER PRIMARY KEY, active INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS approvals (id TEXT PRIMARY KEY, conv INTEGER, tool_use TEXT, kind TEXT, what TEXT,
    why TEXT, payload TEXT, status TEXT, created REAL, answered REAL, result TEXT, told INTEGER DEFAULT 0);
"""


class Store:
    """roles: "user" (cfg's words; meta.text), "assistant" (api = content blocks, meta = model, cost),
    "tool" (api = tool_result blocks, meta = per-tool summaries)."""

    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), check_same_thread=False, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock:
            self.db.executescript(SCHEMA)
            self.db.commit()

    def q(self, sql: str, args=()) -> list[sqlite3.Row]:
        with self.lock:
            return self.db.execute(sql, args).fetchall()

    def x(self, sql: str, args=()) -> int:
        with self.lock:
            cur = self.db.execute(sql, args)
            self.db.commit()
            return cur.lastrowid

    def close(self) -> None:
        with self.lock:
            self.db.close()

    def add(self, conv: int, role: str, api, meta=None) -> int:
        now = time.time()
        mid = self.x("INSERT INTO messages (conv, role, api, meta, created) VALUES (?,?,?,?,?)",
                     (conv, role, json.dumps(api), json.dumps(meta or {}), now))
        self.x("UPDATE conversations SET updated=? WHERE id=?", (now, conv))
        return mid

    def rows(self, conv: int) -> list[dict]:
        return [{"id": r["id"], "role": r["role"], "api": json.loads(r["api"] or "null"),
                 "meta": json.loads(r["meta"] or "{}"), "created": r["created"]}
                for r in self.q("SELECT * FROM messages WHERE conv=? ORDER BY id", (conv,))]


# ---------- the agent ----------
class Agent:
    def __init__(self, root=None, *, api=None, split_root=None, repo=None, bank=None, clock=time, settings=None):
        self.root = Path(root) if root else default_root()
        self.root.mkdir(parents=True, exist_ok=True)
        self.store = Store(self.root / "agent.db")
        self._api = api
        self.repo = Path(repo) if repo else REPO
        self.bank = Path(bank) if bank else self.repo / "evalloop" / "bank"
        self._split_root = Path(split_root) if split_root else None
        self.clock = clock
        self.busy: dict[int, threading.Event] = {}           # conversation -> its cancel event while a turn runs
        self.busy_lock = threading.Lock()
        self.devjobs: dict[str, dict] = {}
        self._settings = dict(settings or {})

    def settings(self) -> dict:
        """This agent's switches: SETTINGS, then <root>/settings.json, then what the constructor was given."""
        try:
            d = json.loads((self.root / "settings.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            d = {}
        return {**SETTINGS, **(d if isinstance(d, dict) else {}), **self._settings}

    def split_settings(self) -> dict:
        autoloop, _, _ = _split()
        d = autoloop.read_json(self.split_root() / "settings.json", {}) or {}
        return {**autoloop.SETTINGS, **(d if isinstance(d, dict) else {})}

    # ----- wiring -----
    @property
    def api(self):
        if self._api is None:
            self._api = RealApi()
        return self._api

    def split_root(self) -> Path:
        if self._split_root is not None:
            return self._split_root
        autoloop, _, _ = _split()
        return autoloop._no_drive_path_here(autoloop.default_root())

    def names(self) -> tuple:
        _, devtasks, _ = _split()
        return devtasks.deny_names()

    def screen_marks(self, x) -> str | None:
        _, devtasks, _ = _split()
        if isinstance(x, dict):
            return devtasks.marks(x) or next((w for w in map(self.screen_marks, x.values()) if w), None)
        if isinstance(x, (list, tuple)):
            return next((w for w in map(self.screen_marks, x) if w), None)
        return None

    def screen(self, x) -> str | None:
        _, devtasks, _ = _split()
        return devtasks.screen(x, self.names())

    def scrub(self, x):
        """x with every line that fails the privacy screen replaced (numbers like dates and unix times can look like a
        phone number, so one bad line never sinks a whole document or tool result)."""
        if isinstance(x, dict):
            return {k: self.scrub(v) for k, v in x.items()}
        if isinstance(x, (list, tuple)):
            return [self.scrub(v) for v in x]
        if not isinstance(x, str) or not self.screen(x):
            return x
        return "\n".join(WITHHELD if self.screen(line) else line for line in x.split("\n"))

    def role(self, name: str) -> dict:
        _, _, models = _split()
        try:
            return models.role(name)
        except KeyError:
            return {"model": "claude-opus-5-5", "effort": "medium"}

    def pick_model(self, text: str, model: str, effort: str | None) -> tuple[str, str | None, str]:
        """auto: Fable 5.2 (test_agent_planner) for planning asks, else Opus 5.5 (test_agent)."""
        if model in MODELS:
            return model, effort or self.role("test_agent")["effort"], "picked"
        r = self.role("test_agent_planner" if PLAN_ASK.search(text or "") else "test_agent")
        return r["model"], effort or r.get("effort"), "auto"

    # ----- the bank, without held-out cases -----
    def heldout_ids(self) -> set[str]:
        ids = set()
        for f in sorted(self.bank.glob("*.jsonl")):
            ids |= {c["id"] for c in _jsonl(f) if c.get("id") and is_heldout(c)}
        return ids

    def redact(self, text: str, held: set | None = None) -> str:
        held = self.heldout_ids() if held is None else held
        if not held or not text:
            return text
        pat = re.compile(r"(?<![\w-])(" + "|".join(re.escape(i) for i in sorted(held, key=len, reverse=True)) +
                         r")(?![\w-])")
        return pat.sub("[held-out case]", text)

    def cases(self, source: str = "all") -> list[dict]:
        out = []
        if source in ("all", "bank"):
            for f in sorted(self.bank.glob("*.jsonl")):
                out += [dict(c, _source="bank") for c in _jsonl(f) if c.get("id")]
        sr = self.split_root() / "cases"
        if source in ("all", "approved"):
            for f in sorted((sr / "approved").glob("*.jsonl")):
                out += [dict(c, _source="approved") for c in _jsonl(f) if c.get("id")]
        if source in ("all", "proposed"):
            for f in sorted((sr / "proposed").glob("*.jsonl")):
                out += [dict(c, _source=f"proposed/{f.name}") for c in _jsonl(f) if c.get("id")]
        return [c for c in out if not is_heldout(c)]

    # ----- the system prompt (cached prefix) -----
    def pack(self) -> list[dict]:
        held = self.heldout_ids()
        charter = (PROMPTS / "charter.md").read_text(encoding="utf-8")
        parts, skipped = [], []
        for label, p in PACK_DOCS:
            try:
                text = Path(p).read_text(encoding="utf-8")
            except OSError:
                continue
            text = self.scrub(text)
            if text.count(WITHHELD) > max(3, text.count("\n") // 5):
                skipped.append(label)
                continue
            parts.append(f'<document name="{label}">\n{self.redact(text, held).strip()}\n</document>')
        if skipped:
            parts.append("Left out of this pack by the privacy screen: " + ", ".join(skipped))
        return [{"type": "text", "text": charter},
                {"type": "text", "text": "\n\n".join(parts), "cache_control": {"type": "ephemeral"}}]

    # ----- conversations -----
    def conversations(self, q: str = "") -> list[dict]:
        rows = self.store.q("SELECT * FROM conversations ORDER BY updated DESC LIMIT 200")
        out = [{"id": r["id"], "title": r["title"] or "New chat", "updated": r["updated"], "cost": r["cost"] or 0.0,
                "busy": r["id"] in self.busy} for r in rows]
        if q:
            out = [c for c in out if q.lower() in c["title"].lower()]
        return out

    def new_conversation(self, title: str = "") -> dict:
        now = time.time()
        cid = self.store.x("INSERT INTO conversations (title, created, updated) VALUES (?,?,?)",
                           (title[:80] or "New chat", now, now))
        return {"id": cid, "title": title[:80] or "New chat"}

    def exists(self, cid: int) -> bool:
        return bool(self.store.q("SELECT id FROM conversations WHERE id=?", (cid,)))

    def rename(self, cid: int, title: str) -> None:
        self.store.x("UPDATE conversations SET title=? WHERE id=?", (str(title).strip()[:80] or "New chat", cid))

    def delete(self, cid: int) -> None:
        ev = self.busy.get(cid)
        if ev:
            ev.set()
        self.store.x("DELETE FROM messages WHERE conv=?", (cid,))
        self.store.x("DELETE FROM conversations WHERE id=?", (cid,))

    def stop(self, cid: int) -> bool:
        ev = self.busy.get(cid)
        if ev:
            ev.set()
        return bool(ev)

    def view(self, cid: int) -> dict | None:
        r = self.store.q("SELECT * FROM conversations WHERE id=?", (cid,))
        if not r:
            return None
        appr = {a["id"]: self._approval_dict(a) for a in self.store.q("SELECT * FROM approvals WHERE conv=?", (cid,))}
        items: list[dict] = []
        cur = None
        for m in self.store.rows(cid):
            if m["role"] == "user":
                cur = None
                items.append({"kind": "user", "id": m["id"], "text": m["meta"].get("text", "")})
                continue
            if cur is None:
                cur = {"kind": "assistant", "id": m["id"], "parts": [], "cost_usd": 0.0, "model": ""}
                items.append(cur)
            if m["role"] == "assistant":
                cur["model"] = m["meta"].get("model") or cur["model"]
                cur["cost_usd"] = round(cur["cost_usd"] + float(m["meta"].get("cost_usd") or 0), 6)
                if m["meta"].get("note"):
                    cur["parts"].append({"t": "note", "text": m["meta"]["note"]})
                for b in m["api"] or []:
                    t = b.get("type")
                    if t == "thinking" and b.get("thinking"):
                        cur["parts"].append({"t": "thinking", "text": b["thinking"]})
                    elif t == "text" and b.get("text"):
                        cur["parts"].append({"t": "text", "text": b["text"]})
                    elif t == "tool_use":
                        cur["parts"].append({"t": "tool", "id": b.get("id"), "name": b.get("name"),
                                             "label": tool_label(b.get("name"), b.get("input") or {}),
                                             "ok": None, "summary": ""})
            elif m["role"] == "tool":
                for tid, s in (m["meta"].get("tools") or {}).items():
                    for p in cur["parts"]:
                        if p["t"] == "tool" and p["id"] == tid:
                            p.update(ok=s.get("ok"), summary=s.get("summary", ""))
                    if s.get("approval") and s["approval"] in appr:
                        cur["parts"].append(dict(appr[s["approval"]], t="approval"))
        return {"id": cid, "title": r[0]["title"] or "New chat", "cost_usd": round(r[0]["cost"] or 0.0, 6),
                "busy": cid in self.busy, "items": items}

    # ----- one turn -----
    def turn(self, cid: int, text: str, *, model: str = "auto", effort: str | None = None, emit=None, cancel=None,
             edit_of: int | None = None, retry: bool = False) -> dict:
        emit = emit or (lambda e, d: None)
        cancel = cancel or threading.Event()
        t0 = time.time()
        if not self.exists(cid):
            emit("error", {"message": "That chat no longer exists."})
            return {"ok": False}
        with self.busy_lock:
            if cid in self.busy:
                emit("error", {"message": "This chat is still answering. Stop it first."})
                return {"ok": False}
            self.busy[cid] = cancel
        try:
            if retry or edit_of is not None:
                rows = self.store.rows(cid)
                users = [m for m in rows if m["role"] == "user"]
                cut = next((m for m in users if m["id"] == edit_of), None) if edit_of is not None else \
                    (users[-1] if users else None)
                if cut is None:
                    emit("error", {"message": "There is no message to send again."})
                    return {"ok": False}
                if retry and not text:
                    text = cut["meta"].get("text", "")
                self.store.x("DELETE FROM messages WHERE conv=? AND id>=?", (cid, cut["id"]))
            text = str(text or "").strip()
            if not text:
                emit("error", {"message": "Nothing to send."})
                return {"ok": False}
            why = self.screen(text)
            if why:
                emit("error", {"message": f"That stays on the laptop ({why}), so it was not sent to Claude. "
                                          "This chat is for testing; use made-up names and data."})
                return {"ok": False, "refused": why}
            first = not self.store.q("SELECT id FROM messages WHERE conv=? LIMIT 1", (cid,))
            local = self.local_reply(cid, text)
            if local is not None:                       # answered by code: no model, no tokens
                self.store.add(cid, "user", [{"type": "text", "text": text}], {"text": text, "local": True})
                self.store.add(cid, "assistant", [{"type": "text", "text": local}],
                               {"model": CODE_MODEL, "cost_usd": 0.0, "local": True})
                if first:
                    self.rename(cid, _cut(" ".join(text.split()), 60))
                emit("text", {"text": local})
                secs = round(time.time() - t0, 1)
                emit("done", {"model": CODE_MODEL, "label": "Geeg (no model)", "cost_usd": 0.0, "seconds": secs,
                              "stopped": False})
                return {"ok": True, "local": True, "model": CODE_MODEL, "cost_usd": 0.0, "seconds": secs}
            notes = self.pending_notes(cid)
            content = [{"type": "text", "text": text}]
            if notes:
                content.insert(0, {"type": "text", "text": "(App note, written by the app, not typed by cfg: "
                                                           + " ".join(notes) + ")"})
            self.store.add(cid, "user", content, {"text": text})
            if first:
                self.rename(cid, _cut(" ".join(text.split()), 60))
            mdl, eff, how = self.pick_model(text, model, effort)
            out = self._loop(cid, mdl, eff, emit, cancel)
            out.update(model=mdl, how=how, seconds=round(time.time() - t0, 1))
            emit("done", {"model": mdl, "label": MODEL_LABELS.get(mdl, mdl), "cost_usd": out.get("cost_usd", 0.0),
                          "seconds": out["seconds"], "stopped": out.get("stopped", False)})
            return out
        finally:
            with self.busy_lock:
                self.busy.pop(cid, None)

    def api_messages(self, cid: int) -> list[dict]:
        """The conversation as the API takes it: tool_use blocks with no result (a stop or a crash) get an error
        result, so the history always stays valid."""
        msgs: list[dict] = []
        rows = self.store.rows(cid)
        rows = [m for m in rows if not m["meta"].get("local")]      # code-answered turns never go to Claude
        for i, m in enumerate(rows):
            role = "assistant" if m["role"] == "assistant" else "user"
            content = m["api"] or []
            if not content:
                continue
            msgs.append({"role": role, "content": content})
            if m["role"] == "assistant":
                uses = [b.get("id") for b in _runnable(content)]
                nxt = rows[i + 1] if i + 1 < len(rows) else None
                done = {b.get("tool_use_id") for b in (nxt["api"] or [])} if nxt and nxt["role"] == "tool" else set()
                missing = [u for u in uses if u not in done]
                if missing:
                    fill = [{"type": "tool_result", "tool_use_id": u, "is_error": True,
                             "content": "Not run: the answer was stopped before this tool ran."} for u in missing]
                    if nxt and nxt["role"] == "tool":
                        pass      # added to that row's message below
                    else:
                        msgs.append({"role": "user", "content": fill})
                        continue
                    nxt["api"] = list(nxt["api"]) + fill
        merged: list[dict] = []
        for m in msgs:                                   # the API merges same-role turns; do it here for clarity
            if merged and merged[-1]["role"] == m["role"]:
                merged[-1] = {"role": m["role"], "content": list(merged[-1]["content"]) + list(m["content"])}
            else:
                merged.append(m)
        while merged and merged[-1]["role"] == "assistant":
            merged.pop()                                 # never end on an assistant turn (no prefill)
        return merged

    def _loop(self, cid: int, model: str, effort: str | None, emit, cancel) -> dict:
        api = self.api
        cost, steps = 0.0, 0
        system = self.pack()
        tools = self.tools()
        for steps in range(1, MAX_STEPS + 1):
            if cancel.is_set():
                return {"ok": True, "stopped": True, "cost_usd": round(cost, 6)}
            msgs = self.api_messages(cid)
            try:
                res = api.converse(msgs, model=model, system=system, tools=tools, max_tokens=MAX_TOKENS,
                                   effort=effort, thinking="summarized", tag=TAG,
                                   on_event=lambda k, d: self._relay(k, d, emit), cancel=cancel)
            except Exception as e:      # noqa: BLE001 - say it plainly in the chat
                name = _err_name(e)
                if name == "BudgetExhausted":
                    msg = "The Claude API credit is spent, so I can't answer. The test loop's free Groq runs go on."
                elif name == "RateLimited":
                    msg = "Claude is rate limiting the key right now. Try again in a few minutes."
                else:
                    msg = f"Claude didn't answer: {str(e)[:300]}"
                self.store.add(cid, "assistant", [], {"note": msg, "model": model})
                emit("error", {"message": msg})
                return {"ok": False, "cost_usd": round(cost, 6), "error": name}
            c = float(res.get("cost_usd") or 0)
            cost += c
            self.store.x("UPDATE conversations SET cost=COALESCE(cost,0)+?, model=? WHERE id=?", (c, model, cid))
            content = _echo(res.get("content") or [])
            stop = res.get("stop_reason")
            note = ""
            if stop == "refusal":
                note = "Claude declined this one. Rephrase it as a testing question and try again."
            elif stop == "max_tokens":
                note = "The answer hit its length limit and was cut."
            self.store.add(cid, "assistant", content, {"model": res.get("model") or model, "cost_usd": c,
                                                       **({"note": note} if note else {})})
            if note:
                emit("note", {"text": note})
            if res.get("stopped") or cancel.is_set():
                return {"ok": True, "stopped": True, "cost_usd": round(cost, 6)}
            uses = _runnable(content) if stop == "tool_use" else []
            if not uses:
                return {"ok": True, "cost_usd": round(cost, 6), "steps": steps}
            results, metas = [], {}
            raw = {b.get("id"): b for b in res.get("content") or [] if isinstance(b, dict)}
            for b in uses:
                if cancel.is_set():
                    break
                bad = raw.get(b.get("id"), {}).get("_bad_input")
                r = self.run_tool(cid, b.get("id"), b.get("name"), b.get("input") or {}, bad=bool(bad), emit=emit)
                results.append({"type": "tool_result", "tool_use_id": b.get("id"), "content": r["text"],
                                **({"is_error": True} if not r["ok"] else {})})
                metas[b.get("id")] = {"ok": r["ok"], "summary": r["summary"],
                                      **({"approval": r["approval"]} if r.get("approval") else {})}
                emit("tool_done", {"id": b.get("id"), "ok": r["ok"], "summary": r["summary"]})
            if results:
                self.store.add(cid, "tool", results, {"tools": metas})
        msg = f"I stopped after {MAX_STEPS} tool rounds in one answer. Ask me to carry on if you want more."
        self.store.add(cid, "assistant", [], {"note": msg, "model": model})
        emit("note", {"text": msg})
        return {"ok": True, "cost_usd": round(cost, 6), "steps": steps}

    def tools(self) -> list[dict]:
        """The tools sent this turn: live_checks and task_pool only while their switch is on (fewer schema tokens)."""
        on = {"live_checks": bool(self.settings().get("live_guide")),
              "task_pool": bool(self.split_settings().get("rotating_pool"))}
        return [t for t in TOOLS if on.get(t["name"], True)]

    @staticmethod
    def _relay(kind: str, data: dict, emit) -> None:
        if kind == "tool":
            emit("tool", {"id": data.get("id"), "name": data.get("name"), "label": tool_label(data.get("name"), {})})
        elif kind in ("text", "thinking"):
            emit(kind, {"text": data.get("text", "")})
        elif kind == "fallback":
            emit("note", {"text": f"Claude handed this answer to {data.get('model') or 'another model'}."})

    # ----- answered by code (live guide, pool words) -----
    def guide(self):
        import liveguide
        f = str(self.settings().get("live_guide_file") or "")
        checks = liveguide.load_checks(self.repo, Path(f) if f else None) or liveguide.load_checks()
        return liveguide.Guide(self.root, checks, split_root=self.split_root(), bank=self.bank, clock=self.clock,
                               screen=self.screen)

    def guide_active(self, cid: int) -> bool:
        r = self.store.q("SELECT active FROM guide_conv WHERE conv=?", (cid,))
        return bool(r and r[0]["active"])

    def set_guide_active(self, cid: int, on: bool) -> None:
        self.store.x("INSERT INTO guide_conv (conv, active) VALUES (?,?) ON CONFLICT(conv) DO UPDATE SET active=?",
                     (cid, int(on), int(on)))

    def local_reply(self, cid: int, text: str) -> str | None:
        """The answer when code can give it (switches on), else None (the turn goes to Claude as before)."""
        t = " ".join(text.split())
        if self.settings().get("live_guide"):
            if GUIDE_RESTART.match(t):
                self.set_guide_active(cid, True)
                return self.guide().start(restart=True)
            if GUIDE_START.match(t):
                self.set_guide_active(cid, True)
                return self.guide().start()
            if GUIDE_SUMMARY.match(t):
                return self.guide().summary()
            m = GUIDE_BUILD.match(t)
            if m:
                self.set_guide_active(cid, True)
                return self.guide().set_build(m.group(1))
            if GUIDE_RESEND.match(t):
                return self.guide().resend()
            if self.guide_active(cid):
                if GUIDE_STOP.match(t):
                    self.set_guide_active(cid, False)
                    return "Guide paused. Your answers are kept; say *start guide* in any chat to go on."
                if t.lower() in ("summary", "status", "results"):
                    return self.guide().summary()
                g = self.guide()
                a = __import__("liveguide").parse_answer(t, g.by_id)
                if a is not None:
                    if a["verb"] == "back":
                        return g.back()
                    if a["verb"] == "show":
                        return g.prompt()
                    out = g.skip_part() if a["verb"] == "skip_part" else g.answer(a["verb"], a["note"], a["check"])
                    if g.current() is None:           # the round is done: later chat goes to Claude again
                        self.set_guide_active(cid, False)
                        out += "\n\nThe guide is done for this round, so this chat goes back to Claude."
                    return out
        if self.split_settings().get("rotating_pool"):
            if POOL_TODAY.match(t):
                return self.pool().today_text()
            if POOL_REASSESS.match(t):
                return self.pool_reassess_text()
        return None

    def pool(self):
        _, _, _ = _split()
        from split import splitarms, taskpool
        sr = self.split_root()
        cases = splitarms.load_cases(self.bank, levels=())
        seen = {c["id"] for c in cases}
        if (sr / "cases" / "approved").is_dir():
            cases += [c for c in splitarms.load_cases(sr / "cases" / "approved", levels=()) if c["id"] not in seen]
        cfg = self.split_settings()
        return taskpool.load(sr / "pool", self.bank, cases=cases, clock=self.clock, evalloop_root=cfg.get("evalloop_root"),
                             settings={"day_size": cfg.get("pool_day_size"), "no_repeat_days": cfg.get("pool_no_repeat_days"),
                                       "max_new": cfg.get("pool_max_new")})

    def pool_reassess_text(self) -> str:
        _, _, models = _split()
        from split import taskpool
        cfg = self.split_settings()
        sr = self.split_root()
        role = None
        if cfg.get("pool_reassess_model", True):
            rf = sr / "roles.json"
            role = models.role("pool_reassess", rf if rf.exists() else None)
        r = self.pool().reassess(self.api if role else None, role=role, tag=TAG, batch="chat")
        ch = r.get("changes") or {}
        if r.get("how") == "skipped":
            return "Nothing to reassess: no graded pool results yet. " + taskpool.report_line(r).lstrip("- ")
        lines = ["Pool reassessed for tomorrow's draw.", taskpool.report_line(r).lstrip("- "),
                 f"Weights changed: {', '.join(f'{k} {v}' for k, v in sorted(ch.get('weights', {}).items())) or 'none'}; "
                 f"retired {len(ch.get('retired') or [])}, retest {len(ch.get('retest') or [])}, "
                 f"new {len(ch.get('added') or [])}."]
        if ch.get("why"):
            lines.append(f"Why: {_cut(ch['why'], 200)}")
        return self.redact("\n".join(lines))

    def t_live_checks(self, **_) -> dict:
        if not self.settings().get("live_guide"):
            raise ToolError("the live guide is off (this agent's settings.json: \"live_guide\": true)")
        g = self.guide()
        st = g.state()
        cur = g.current(st)
        return {"summary": g.summary(st), "current": cur["id"] if cur else None,
                "how": "cfg walks it himself by typing 'start guide'; answers are recorded by code",
                "_summary": f"round {st['round']}"}

    def t_task_pool(self, action: str = "today", **_) -> dict:
        if not self.split_settings().get("rotating_pool"):
            raise ToolError("the rotating pool is off (the split loop's settings.json: \"rotating_pool\": true)")
        if action == "reassess":
            return {"result": self.pool_reassess_text(), "_summary": "pool reassessed"}
        return {"today": self.pool().today_text(), "_summary": "today's pool"}

    # ----- tools -----
    def run_tool(self, cid: int, tid: str, name: str, args: dict, *, bad: bool = False, emit=None) -> dict:
        if bad:
            return {"ok": False, "text": "INVALID_JSON: the tool input did not parse. Send it again.",
                    "summary": "input did not parse"}
        fn = getattr(self, "t_" + str(name), None) if name in TOOL_NAMES else None
        if fn is None:
            return {"ok": False, "text": f"No tool named {name!r}.", "summary": "unknown tool"}
        try:
            out = fn(cid=cid, tid=tid, emit=emit or (lambda e, d: None), **(args if isinstance(args, dict) else {}))
        except ToolError as e:
            return {"ok": False, "text": str(e), "summary": _cut(str(e), 90)}
        except TypeError as e:
            return {"ok": False, "text": f"Bad arguments for {name}: {e}", "summary": "bad arguments"}
        except Exception as e:      # noqa: BLE001 - a broken tool is an error result, never a dead chat
            return {"ok": False, "text": f"{name} failed: {_err_name(e)}: {_cut(e, 300)}", "summary": "failed"}
        if not isinstance(out, dict):
            out = {"data": out}
        summary = str(out.pop("_summary", "") or "done")
        approval = out.pop("_approval", None)
        if self.screen_marks(out):
            return {"ok": False, "text": "The result was withheld by the privacy screen (a personal item).",
                    "summary": "withheld by the privacy screen"}
        out = self.scrub(out)
        text = json.dumps(out, ensure_ascii=False, indent=1, default=str)
        text = self.redact(text)
        why = self.screen(text)
        if why:
            return {"ok": False, "text": f"The result was withheld by the privacy screen ({why}).",
                    "summary": "withheld by the privacy screen"}
        if len(text) > TOOL_TEXT_MAX:
            text = text[:TOOL_TEXT_MAX] + "\n…(cut; ask for a smaller part)"
        return {"ok": True, "text": text, "summary": summary, "approval": approval}

    # loop
    def t_loop_status(self, **_) -> dict:
        autoloop, _, _ = _split()
        root = self.split_root()
        s = autoloop.Control(root).state()
        cp = autoloop.read_json(root / "checkpoint.json", None)
        hist = autoloop.read_jsonl(root / "history.jsonl")
        hb = s.get("heartbeat")
        out = {"state": s.get("state"), "since": _iso(s["since"]) if s.get("since") else None, "by": s.get("by"),
               "reason": s.get("reason"), "heartbeat_age_s": int(time.time() - hb) if hb else None,
               "spent_usd_loop": s.get("spent_usd"), "cfg_yes_open": s.get("queue"),
               "batch_in_flight": {"batch": cp.get("batch"), "status": cp.get("status"), "index": cp.get("index"),
                                   "cases": len(cp.get("items") or []), "profile": cp.get("profile"),
                                   "focus": (cp.get("plan") or {}).get("focus_areas")}
               if isinstance(cp, dict) else None,
               "last_batches": [{k: h.get(k) for k in ("batch", "profile", "arms_pass", "by_area", "cost_usd")}
                                for h in hist[-3:]],
               "open_steering": [{k: d.get(k) for k in ("id", "focus", "text", "rerun", "trials")}
                                 for d in autoloop.open_steers(root)],
               "last_report": Path(s["last_report"]).name if s.get("last_report") else None}
        try:
            out["spent_usd_test_agent"] = round(float(self.api.spent(TAG)), 4)
        except Exception:      # noqa: BLE001
            pass
        return dict(out, _summary=f"loop {out['state']}")

    def t_loop_control(self, action: str = "", reason: str = "", **_) -> dict:
        autoloop, _, _ = _split()
        ctl = autoloop.Control(self.split_root())
        a = str(action).lower()
        if a == "play":
            s = ctl.play("test-agent")
        elif a == "pause":
            s = ctl.pause("test-agent", reason or "paused from the test agent chat")
        elif a == "stop":
            s = ctl.stop("test-agent")
        else:
            raise ToolError("action must be play, pause or stop")
        return {"state": s["state"], "note": "A batch in flight stops at its next safe point." if a == "stop" else "",
                "_summary": f"loop set to {s['state']}"}

    def t_steer_next_batch(self, focus=None, note: str = "", rerun_ids=None, trial_draft: str = "", **_) -> dict:
        autoloop, devtasks, _ = _split()
        root = self.split_root()
        areas = set(devtasks._areas()) or set(AREAS)
        focus = [a for a in (focus or []) if isinstance(a, str)]
        bad = [a for a in focus if a not in areas]
        if bad:
            raise ToolError(f"unknown area(s) {bad}; areas are {sorted(areas)}")
        known = {c["id"] for c in self.cases()}
        held = self.heldout_ids()
        rerun = [i for i in (rerun_ids or []) if isinstance(i, str)]
        if [i for i in rerun if i in held]:
            raise ToolError("one of those ids can't be steered")
        unknown = [i for i in rerun if i not in known]
        if unknown:
            raise ToolError(f"no such case id(s): {unknown}")
        draft = Path(str(trial_draft)).name if trial_draft else ""
        if draft and not (root / "cases" / "proposed" / draft).exists():
            raise ToolError(f"no draft file {draft!r} in cases/proposed")
        if not (focus or rerun or draft or str(note).strip()):
            raise ToolError("give a focus, a note, case ids or a draft file")
        if self.screen(str(note)):
            raise ToolError("the note failed the privacy screen; use made-up names")
        name = f"{time.strftime('%Y%m%dT%H%M%S')}-agent-{os.urandom(3).hex()}.json"
        autoloop.write_json(root / "inbox" / name, {"cmd": "steer", "by": "test-agent", "focus": focus,
                                                    "text": str(note)[:600], "rerun": rerun, "trials": draft or None})
        st = autoloop.Control(root).state()["state"]
        return {"queued": True, "loop_state": st,
                "applies": "to the next batch the loop starts" + ("" if st == "playing" else
                                                                   " (the loop is not playing now)"),
                "_summary": "steering queued for the next batch"}

    def t_loop_history(self, limit: int = 10, **_) -> dict:
        autoloop, _, _ = _split()
        hist = autoloop.read_jsonl(self.split_root() / "history.jsonl")[-max(1, min(int(limit), 40)):]
        keep = ("batch", "started", "profile", "simulated", "arms_pass", "by_area", "failed_cases", "open", "errors",
                "trial_cases", "cost_usd", "planned_by")
        return {"batches": [{k: h.get(k) for k in keep if k in h} for h in hist],
                "_summary": f"{len(hist)} batch(es)"}

    def t_list_reports(self, limit: int = 10, **_) -> dict:
        rd = self.split_root() / "reports"
        files = sorted((p for p in rd.glob("*.md") if p.is_file()), key=lambda p: p.stat().st_mtime, reverse=True) \
            if rd.exists() else []
        return {"reports": [{"name": p.name, "at": _iso(p.stat().st_mtime)} for p in files[:max(1, min(int(limit), 50))]],
                "_summary": f"{len(files)} report(s)"}

    def t_read_report(self, name: str = "", **_) -> dict:
        rd = self.split_root() / "reports"
        files = sorted((p for p in rd.glob("*.md") if p.is_file()), key=lambda p: p.stat().st_mtime, reverse=True) \
            if rd.exists() else []
        if not files:
            raise ToolError("no reports yet")
        p = next((f for f in files if f.name == Path(str(name)).name), None) if name else files[0]
        if p is None:
            raise ToolError(f"no report named {name!r}")
        return {"name": p.name, "text": p.read_text(encoding="utf-8", errors="replace"), "_summary": f"read {p.name}"}

    def t_read_log(self, which: str = "autoloop", lines: int = 80, **_) -> dict:
        root = self.split_root()
        p = {"autoloop": root / "logs" / "autoloop.log",
             "devtasks": root / "devtasks" / "devtasks_history.jsonl"}.get(str(which))
        if p is None:
            raise ToolError("which must be autoloop or devtasks")
        try:
            tail = p.read_text(encoding="utf-8", errors="replace").splitlines()[-max(1, min(int(lines), 400)):]
        except OSError:
            tail = []
        return {"log": which, "lines": tail, "_summary": f"{len(tail)} line(s) of {which}"}

    # cases and docs
    def t_list_cases(self, area: str = "", level: int | None = None, set: str = "", query: str = "",
                     source: str = "all", limit: int = 60, **_) -> dict:
        cs = self.cases(source if source in ("all", "bank", "proposed", "approved") else "all")
        if area:
            cs = [c for c in cs if c.get("area") == area]
        if level:
            cs = [c for c in cs if c.get("level") == int(level)]
        if set:
            cs = [c for c in cs if str(c.get("set")) == set]
        if query:
            _, devtasks, _ = _split()
            qn = devtasks.norm_text(query)
            cs = [c for c in cs if qn in devtasks.norm_text(devtasks.case_text(c)) or qn in str(c.get("id"))]
        n = len(cs)
        rows = [{"id": c.get("id"), "area": c.get("area"), "level": c.get("level"), "set": c.get("set"),
                 "tag": c.get("tag"), "rubric": c.get("rubric"), "must": c.get("must") or None,
                 "source": c.get("_source"), "say": _cut(_case_say(c), 160)} for c in cs[:max(1, min(int(limit), 200))]]
        return {"count": n, "cases": rows, "_summary": f"{n} case(s)"}

    def t_read_case(self, id: str = "", **_) -> dict:
        if id in self.heldout_ids():
            raise ToolError("that case can't be shown")
        c = next((c for c in self.cases() if c.get("id") == id), None)
        if c is None:
            raise ToolError(f"no case {id!r}")
        return {"case": {k: v for k, v in c.items() if k != "_source"}, "source": c.get("_source"),
                "_summary": f"read {id}"}

    def t_read_doc(self, path: str = "", offset: int = 0, **_) -> dict:
        if not path:
            found = []
            for r in DOC_ROOTS:
                base = self.repo / r
                found += sorted(str(p.relative_to(self.repo)).replace("\\", "/") for p in base.rglob("*")
                                if p.is_file() and p.suffix in DOC_SUFFIXES and _doc_ok(p.relative_to(self.repo)))
            return {"docs": found[:300], "_summary": f"{len(found)} doc(s)"}
        rel = Path(str(path).replace("\\", "/").lstrip("/"))
        p = (self.repo / rel).resolve()
        try:
            rel = p.relative_to(self.repo.resolve())
        except ValueError:
            raise ToolError("only files inside the repository's test docs can be read") from None
        if not _doc_ok(rel) or not p.is_file():
            raise ToolError(f"{path} is not a readable test doc (allowed: {', '.join(DOC_ROOTS)}; no case files)")
        text = p.read_text(encoding="utf-8", errors="replace")
        o = max(0, int(offset))
        part = text[o:o + 20000]
        return {"path": str(rel).replace("\\", "/"), "offset": o, "next_offset": o + len(part) if o + len(part) < len(text)
                else None, "text": part, "_summary": f"read {rel.name}"}

    def t_draft_cases(self, area: str = "", cases=None, note: str = "", **_) -> dict:
        _, devtasks, _ = _split()
        if area not in (set(devtasks._areas()) or set(AREAS)):
            raise ToolError(f"area must be one of {sorted(set(devtasks._areas()) or set(AREAS))}")
        if not isinstance(cases, list) or not cases:
            raise ToolError("give at least one case")
        seen = {devtasks.norm_text(_case_say(c)) for c in self.cases("all")}
        held_text = set()
        for f in sorted(self.bank.glob("*.jsonl")):
            held_text |= {devtasks.norm_text(_case_say(c)) for c in _jsonl(f) if is_heldout(c)}
        kept, probs = [], []
        for i, raw in enumerate(cases[:20]):
            c, why = _clean_case(raw, area)
            if c is None:
                probs.append(f"case {i + 1}: {why}")
                continue
            if self.screen(c):
                probs.append(f"case {i + 1}: failed the privacy screen (use made-up names, no contact details)")
                continue
            k = devtasks.norm_text(_case_say(c))
            if k in seen or k in held_text:
                probs.append(f"case {i + 1}: duplicates a case already in the bank or the drafts")
                continue
            seen.add(k)
            kept.append(c)
        if not kept:
            raise ToolError("no case was kept: " + "; ".join(probs))
        d = self.split_root() / "cases" / "proposed"
        d.mkdir(parents=True, exist_ok=True)
        name = f"agent-{time.strftime('%Y%m%dT%H%M%S')}-{area}.jsonl"
        lines = [json.dumps(dict(c, proposed_by=TAG, note=_cut(note, 200)) if note else dict(c, proposed_by=TAG),
                            ensure_ascii=False) for c in kept]
        (d / name).write_text("\n".join(lines) + "\n", encoding="utf-8")
        return {"draft_file": name, "ids": [c["id"] for c in kept], "problems": probs,
                "next": "steer_next_batch(trial_draft=...) runs them as trial cases; request_cfg_yes(kind='bank_add') "
                        "asks cfg to bank them",
                "_summary": f"{len(kept)} case(s) drafted in {name}"}

    def t_draft_prompt_change(self, target: str = "", before: str = "", after: str = "", why: str = "",
                              undo: str = "", **_) -> dict:
        if not target or not after:
            raise ToolError("give the target and the new text")
        if self.screen([before, after, why]):
            raise ToolError("the change failed the privacy screen")
        d = self.split_root() / "proposals"
        d.mkdir(parents=True, exist_ok=True)
        p = d / f"agent-{time.strftime('%Y-%m-%d')}.md"
        with p.open("a", encoding="utf-8") as fh:
            fh.write(f"## {target} ({_iso()})\n\nWhy: {why}\n\nBefore:\n```\n{before}\n```\n\nAfter (proposal):\n```\n"
                     f"{after}\n```\n\nUndo: {undo or 'restore the Before text'}\n\n")
        return {"proposal_file": p.name, "applied": False,
                "next": "request_cfg_yes(kind='prompt_change') asks cfg to apply it",
                "_summary": f"proposal for {target} written"}

    def t_try_case(self, case_id: str = "", say: str = "", model: str = "claude-haiku-5-5", system: str = "",
                   **_) -> dict:
        _, devtasks, models = _split()
        if model not in models.MODELS:
            raise ToolError(f"model must be one of {sorted(models.MODELS)}")
        case = None
        if case_id:
            if case_id in self.heldout_ids():
                raise ToolError("that case can't be tried here")
            case = next((c for c in self.cases() if c.get("id") == case_id), None)
            if case is None:
                raise ToolError(f"no case {case_id!r}")
            say = _case_say(case)
        if not str(say).strip():
            raise ToolError("give a case_id or the text to say")
        if self.screen([say, system]):
            raise ToolError("that text failed the privacy screen")
        r = self.api.complete(str(say), model=model, system=str(system or ""), max_tokens=1500,
                              effort=models.effort_for(model, "low"), tag=TAG, timeout_s=120)
        ans = str(r.get("text") or "")
        check = _expect_check(case.get("expect") if case else None, ans)
        return {"model": model, "answer": ans, "stop_reason": r.get("stop_reason"), "code_check": check,
                "rubric": (case or {}).get("rubric"), "ideal": (case or {}).get("ideal"),
                "cost_usd": r.get("cost_usd"),
                "_summary": f"{model}: " + ({True: "code check passed", False: "code check failed"}.get(check["pass"],
                                                                                                     "answered"))}

    def t_run_devtask(self, task: str = "", args=None, **_) -> dict:
        _, devtasks, _ = _split()
        if task not in devtasks.TASKS:
            raise ToolError(f"task must be one of {sorted(devtasks.TASKS)}")
        args = args if isinstance(args, dict) else {}
        if self.screen(args):
            raise ToolError("the arguments failed the privacy screen")
        jid = f"d{len(self.devjobs) + 1:03d}"
        job = {"id": jid, "task": task, "state": "running", "started": _iso(), "result": None}
        self.devjobs[jid] = job
        out = self.split_root() / "devtasks"

        def work():
            try:
                s = devtasks.run(task, out=out, batch=False, **args)
                job.update(state="done", result={k: s.get(k) for k in ("status", "cost_usd", "output", "error",
                                                                       "result") if s.get(k) is not None})
            except Exception as e:      # noqa: BLE001
                job.update(state="failed", result={"error": f"{_err_name(e)}: {_cut(e, 300)}"})

        threading.Thread(target=work, name=f"devtask {jid}", daemon=True).start()
        return {"job": jid, "state": "running", "check_with": "devtask_status", "_summary": f"{task} started ({jid})"}

    def t_devtask_status(self, job: str = "", **_) -> dict:
        j = self.devjobs.get(job)
        if j is None:
            raise ToolError(f"no dev task job {job!r} in this app session")
        return dict(j, _summary=f"{j['task']} {j['state']}")

    def t_list_cfg_yes(self, **_) -> dict:
        autoloop, _, _ = _split()
        items = autoloop.CfgYes(self.split_root()).open_items()
        mine = [self._approval_dict(a) for a in self.store.q("SELECT * FROM approvals WHERE status='open'")]
        return {"loop_queue": [{k: d.get(k) for k in ("id", "kind", "what", "why", "batch", "at")} for d in items],
                "chat_cards": mine, "_summary": f"{len(items) + len(mine)} open"}

    def t_request_cfg_yes(self, cid: int = 0, tid: str = "", emit=None, kind: str = "", what: str = "",
                          why: str = "", draft_file: str = "", case_ids=None, **_) -> dict:
        if kind not in YES_KINDS:
            raise ToolError(f"kind must be one of {list(YES_KINDS)}")
        if not str(what).strip():
            raise ToolError("say what cfg is saying yes to")
        payload: dict = {}
        if kind == "bank_add":
            name = Path(str(draft_file)).name if draft_file else ""
            f = self.split_root() / "cases" / "proposed" / name
            if not name or not f.exists():
                raise ToolError("bank_add needs draft_file: a file draft_cases wrote")
            ids = [i for i in (case_ids or []) if isinstance(i, str)]
            have = {c["id"] for c in _jsonl(f) if not is_heldout(c)}
            ids = ids or sorted(have)
            missing = [i for i in ids if i not in have]
            if missing:
                raise ToolError(f"not in {name}: {missing}")
            payload = {"draft_file": name, "case_ids": ids}
        if self.screen([what, why]):
            raise ToolError("the request failed the privacy screen")
        n = len(self.store.q("SELECT id FROM approvals")) + 1
        aid = f"a{n:04d}"
        self.store.x("INSERT INTO approvals (id, conv, tool_use, kind, what, why, payload, status, created) "
                     "VALUES (?,?,?,?,?,?,?,?,?)", (aid, cid, tid, kind, _cut(what, 400), _cut(why, 400),
                                                    json.dumps(payload), "open", time.time()))
        card = self._approval_dict(self.store.q("SELECT * FROM approvals WHERE id=?", (aid,))[0])
        if emit:
            emit("approval", card)
        return {"approval": aid, "status": "waiting for cfg's tap on the Yes / No card",
                "note": "Don't treat this as approved. You'll get an app note with his answer on the next turn.",
                "_summary": f"asked cfg: {YES_LABELS[kind]}", "_approval": aid}

    # ----- cfg's tap -----
    @staticmethod
    def _approval_dict(a) -> dict:
        return {"id": a["id"], "kind": a["kind"], "label": YES_LABELS.get(a["kind"], a["kind"]), "what": a["what"],
                "why": a["why"], "status": a["status"], "result": a["result"] or ""}

    def answer_approval(self, aid: str, yes: bool) -> dict:
        """Only the app's Yes / No buttons reach this (full token). Applies what the agent may not apply itself."""
        autoloop, _, _ = _split()
        rows = self.store.q("SELECT * FROM approvals WHERE id=?", (aid,))
        if not rows:
            raise KeyError(aid)
        a = rows[0]
        if a["status"] != "open":
            return self._approval_dict(a)
        root = self.split_root()
        yq = autoloop.CfgYes(root)
        loop_kind = {"bank_add": "bank_add", "locked_target": "locked_target", "model_swap": "model_swap",
                     "download": "download", "merge_main": "merge_main", "prompt_change": "prompt_change"}[a["kind"]]
        yid = yq.add(loop_kind, f"{a['what']} (from the test agent chat, {aid})", a["why"] or "")
        if yid:
            yq.answer(yid, bool(yes), "cfg (app)")
        result = "cfg said no; nothing was changed."
        if yes:
            p = json.loads(a["payload"] or "{}")
            if a["kind"] == "bank_add":
                src = root / "cases" / "proposed" / Path(p.get("draft_file", "")).name
                want = set(p.get("case_ids") or [])
                cs = [dict(c, set="dev", banked_by=f"cfg yes {aid}") for c in _jsonl(src)
                      if c.get("id") in want and not is_heldout(c)]
                dst = root / "cases" / "approved" / f"{aid}.jsonl"
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_text("".join(json.dumps(c, ensure_ascii=False) + "\n" for c in cs), encoding="utf-8")
                result = (f"Banked {len(cs)} case(s): the test loop runs them from its next batch, and the swarm "
                          f"thread folds them into evalloop/bank in git (cfg-yes {yid or 'recorded'}).")
            else:
                result = (f"cfg said yes. Recorded in the cfg-yes queue ({yid or 'already there'}); the thread that "
                          f"owns it carries it out, the agent does not.")
        self.store.x("UPDATE approvals SET status=?, answered=?, result=? WHERE id=?",
                     ("yes" if yes else "no", time.time(), result, aid))
        return self._approval_dict(self.store.q("SELECT * FROM approvals WHERE id=?", (aid,))[0])

    def pending_notes(self, cid: int) -> list[str]:
        rows = self.store.q("SELECT * FROM approvals WHERE conv=? AND status!='open' AND told=0", (cid,))
        out = [f"cfg tapped {'Yes' if r['status'] == 'yes' else 'No'} on card {r['id']} ({YES_LABELS.get(r['kind'])}: "
               f"{_cut(r['what'], 120)}). {r['result']}" for r in rows]
        for r in rows:
            self.store.x("UPDATE approvals SET told=1 WHERE id=?", (r["id"],))
        return out


class ToolError(Exception):
    pass


# ---------- small helpers ----------
def _case_say(c: dict) -> str:
    v = c.get("say") or c.get("prompt") or c.get("turns") or ""
    return " --- ".join(map(str, v)) if isinstance(v, list) else str(v)


def _doc_ok(rel: Path) -> bool:
    s = str(rel).replace("\\", "/")
    if not any(s == r or s.startswith(r + "/") for r in DOC_ROOTS):
        return False
    if s.startswith("evalloop/bank/") and not s.endswith("rubrics.json"):
        return False                                   # case files only through list_cases / read_case
    if s.startswith("evalloop/runs/") or s.endswith(".jsonl"):
        return False                                   # answers and verdicts stay out (they can name held-out cases)
    return Path(s).suffix in DOC_SUFFIXES


def _clean_case(raw, area: str) -> tuple[dict | None, str]:
    if not isinstance(raw, dict):
        return None, "not an object"
    turns = raw.get("turns") if isinstance(raw.get("turns"), list) and raw.get("turns") else None
    say = " ".join(str(raw.get("say") or "").split())
    if not say and not turns:
        return None, "no say or turns"
    lvl = raw.get("level")
    if not isinstance(lvl, int) or not 1 <= lvl <= 5:
        return None, "level must be 1 to 5"
    tag = raw.get("tag")
    if tag not in TAGS:
        return None, f"tag must be one of {list(TAGS)}"
    e = raw.get("expect") if isinstance(raw.get("expect"), dict) else {}
    exp = {k: [str(x) for x in (e.get(k) if isinstance(e.get(k), list) else [e[k]] if e.get(k) else []) if str(x).strip()]
           for k in ("all", "any", "none")}
    exp = {k: v for k, v in exp.items() if v}
    if not exp and not raw.get("rubric"):
        return None, "give expect checks or a rubric"
    text = say or " --- ".join(map(str, turns))
    c = {"id": f"{area}-a{hashlib.sha256(text.lower().encode()).hexdigest()[:8]}", "area": area, "set": "proposed",
         "kind": "chat", "level": lvl, "tag": tag}
    if turns:
        c["turns"] = [str(t) for t in turns]
    else:
        c["say"] = say
    if exp:
        c["expect"] = exp
    for k in ("rubric", "ideal", "tests"):
        if str(raw.get(k) or "").strip():
            c[k] = str(raw[k]).strip()
    if raw.get("must") is True:
        c["must"] = True
    if isinstance(raw.get("edits"), str) and raw["edits"].strip():
        c["edits"] = raw["edits"].strip()
    return c, ""


def _expect_check(expect, answer: str) -> dict:
    if not isinstance(expect, dict) or not any(expect.get(k) for k in ("all", "any", "none")):
        return {"pass": None, "why": "no code checks: an open answer (judge it against the rubric)"}
    a = answer.lower()
    miss = [s for s in expect.get("all") or [] if str(s).lower() not in a]
    anyl = expect.get("any") or []
    bad = [s for s in expect.get("none") or [] if str(s).lower() in a]
    ok = not miss and (not anyl or any(str(s).lower() in a for s in anyl)) and not bad
    why = []
    if miss:
        why.append(f"missing {miss}")
    if anyl and not any(str(s).lower() in a for s in anyl):
        why.append(f"none of {anyl}")
    if bad:
        why.append(f"contains forbidden {bad}")
    return {"pass": ok, "why": "; ".join(why) or "all checks met"}


LABELS = {"loop_status": "Checked the test loop", "loop_control": "Changed the test loop",
          "steer_next_batch": "Steered the next batch", "loop_history": "Read the batch history",
          "list_reports": "Listed the reports", "read_report": "Read a report", "read_log": "Read a log",
          "list_cases": "Searched the bank", "read_case": "Read a case", "read_doc": "Read a doc",
          "draft_cases": "Drafted cases", "draft_prompt_change": "Drafted a prompt change",
          "try_case": "Tried a case", "run_devtask": "Started a dev task", "devtask_status": "Checked a dev task",
          "list_cfg_yes": "Checked what waits for your yes", "request_cfg_yes": "Asked for your yes",
          "live_checks": "Read the live guide results", "task_pool": "Checked the task pool"}


def tool_label(name, args: dict) -> str:
    base = LABELS.get(str(name), str(name))
    hint = args.get("id") or args.get("case_id") or args.get("name") or args.get("path") or args.get("action") or \
        args.get("area") or args.get("task") or ""
    return f"{base}: {hint}" if hint else base


def _schema(props: dict, required=()) -> dict:
    return {"type": "object", "properties": props, "required": list(required), "additionalProperties": False}


S, I = {"type": "string"}, {"type": "integer"}
ARR_S = {"type": "array", "items": S}
CASE = {"type": "object", "properties": {
    "say": {"type": "string", "description": "the request, one message"},
    "turns": {"type": "array", "items": S, "description": "a multi-turn case instead of say"},
    "ideal": S, "level": I, "tag": {"type": "string", "enum": list(TAGS)},
    "expect": {"type": "object", "properties": {"all": ARR_S, "any": ARR_S, "none": ARR_S},
               "additionalProperties": False},
    "rubric": {"type": "string", "description": "a rubric name from bank/rubrics.json for open answers"},
    "tests": {"type": "string", "description": "Python asserts, for coding cases"},
    "must": {"type": "boolean"}, "edits": {"type": "string", "description": "the id of a bank case this replaces"}},
    "required": ["level", "tag"], "additionalProperties": False}

TOOLS = [
    {"name": "loop_status", "description": "The always-on test loop now: state, batch in flight, last batches, open "
     "steering notes, spend. Read this before talking about where testing stands.", "input_schema": _schema({})},
    {"name": "loop_control", "description": "Play, pause or stop the always-on test loop. Stop finishes at the next "
     "safe point.", "input_schema": _schema({"action": {"type": "string", "enum": ["play", "pause", "stop"]},
                                            "reason": S}, ["action"])},
    {"name": "steer_next_batch", "description": "Tell the next batch what to do: focus areas (at most 3), a note the "
     "planner reads, bank case ids to rerun, and/or a draft file from draft_cases to run as trial cases. Applied "
     "once, by the next batch.", "input_schema": _schema({"focus": ARR_S, "note": S, "rerun_ids": ARR_S,
                                                          "trial_draft": S})},
    {"name": "loop_history", "description": "The last batches: profile, pass rates per arm and area, failed cases, "
     "trial cases, cost.", "input_schema": _schema({"limit": I})},
    {"name": "list_reports", "description": "The batch reports, newest first.", "input_schema": _schema({"limit": I})},
    {"name": "read_report", "description": "One batch report in cfg's layout (newest when no name).",
     "input_schema": _schema({"name": S})},
    {"name": "read_log", "description": "The tail of the loop's log or the dev-task history.",
     "input_schema": _schema({"which": {"type": "string", "enum": ["autoloop", "devtasks"]}, "lines": I})},
    {"name": "list_cases", "description": "Search the case bank and the drafts (held-out cases are never included). "
     "Filter by area, level, set, words; source bank, proposed (drafts), approved or all.",
     "input_schema": _schema({"area": S, "level": I, "set": S, "query": S,
                              "source": {"type": "string", "enum": ["all", "bank", "proposed", "approved"]},
                              "limit": I})},
    {"name": "read_case", "description": "One case in full by id.", "input_schema": _schema({"id": S}, ["id"])},
    {"name": "read_doc", "description": "Read a test doc from the repo (evalloop/, docs/, laptop/swarm/prompts/; "
     "not case files). No path lists the docs. Long docs come in parts: pass next_offset as offset.",
     "input_schema": _schema({"path": S, "offset": I})},
    {"name": "draft_cases", "description": "Write new or edited cases for one area as a draft file (never into the "
     "bank). Each case is checked against the bank's format, screened for privacy and deduplicated. To edit a bank "
     "case, draft the new version with edits=<its id>.",
     "input_schema": _schema({"area": {"type": "string", "enum": list(AREAS)}, "cases": {"type": "array",
                              "items": CASE}, "note": S}, ["area", "cases"])},
    {"name": "draft_prompt_change", "description": "Write a proposed change to a prompt or rubric (target, before, "
     "after, why, undo) into the proposals file. Nothing is applied.",
     "input_schema": _schema({"target": S, "before": S, "after": S, "why": S, "undo": S}, ["target", "after", "why"])},
    {"name": "try_case", "description": "Ask one model a case (by id) or any made-up text now, and run the case's "
     "code checks on the answer. For quick checks of a case or a prompt before a batch.",
     "input_schema": _schema({"case_id": S, "say": S, "system": S,
                              "model": {"type": "string", "enum": list(MODELS) + ["claude-opus-4-8",
                                                                                   "claude-sonnet-5",
                                                                                   "claude-sonnet-4-6",
                                                                                   "claude-haiku-4-5"]}})},
    {"name": "run_devtask", "description": "Start one built-in dev task (proposals only) in the background: "
     "grade_open, judge_agreement, diagnose_failures, gen_cases, tune_plan_prompt, triage_logs, review_diff, "
     "device_notes. args are the task's own arguments (for example run, area, n).",
     "input_schema": _schema({"task": S, "args": {"type": "object"}}, ["task"])},
    {"name": "devtask_status", "description": "How a dev task started with run_devtask is doing.",
     "input_schema": _schema({"job": S}, ["job"])},
    {"name": "list_cfg_yes", "description": "What waits for cfg's yes: the loop's queue and this chat's cards.",
     "input_schema": _schema({})},
    {"name": "request_cfg_yes", "description": "Put a Yes / No card in front of cfg for a change only he may make: "
     "bank_add (bank a draft file's cases; give draft_file and case_ids), locked_target, model_swap, download, "
     "merge_main, prompt_change. Only his tap applies it; never assume the answer.",
     "input_schema": _schema({"kind": {"type": "string", "enum": list(YES_KINDS)}, "what": S, "why": S,
                              "draft_file": S, "case_ids": ARR_S}, ["kind", "what", "why"])},
    {"name": "live_checks", "description": "The Step 10 live guide's results so far (cfg walks it by typing 'start "
     "guide'; code records his answers).", "input_schema": _schema({})},
    {"name": "task_pool", "description": "The rotating task pool: today's subset, or reassess it now (one cheap call).",
     "input_schema": _schema({"action": {"type": "string", "enum": ["today", "reassess"]}})},
]
TOOL_NAMES = {t["name"] for t in TOOLS}
