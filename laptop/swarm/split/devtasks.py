"""The laptop's built-in Claude agent: development tasks that PROPOSE, never apply (cfg, Dec 16 17:33Z).

Every task reads repo files and logs, screens what it would send (privacy.screen when importable, plus
split.intake.scrub), sends through the laptop's `claudeapi` module tagged "dev-tasks" (Message Batches where
latency doesn't matter, half price), meters what it spent (no spending cap of our own: cfg's order, maximize
use; claudeapi's ledger is the only stop), and writes its result
as files under --out. Nothing here edits code, the bank, rubrics, judge rules, prompt templates or devices,
and nothing posts anywhere: cfg (or the manager) reviews the proposal files and decides.

    grade_open         judge split_results.jsonl rows graded "open" (cheap_judge routine with a 1-in-10 top_judge
                       audit, top_judge levels 4-5/top rubrics, safety_judge must/safety), verdicts in evalbrain's shape
    judge_agreement    agreement per area/rubric/level between judges (or cfg's key); flag rubric lines to revise
    diagnose_failures  cluster failed rows by area/arm/tag, root causes with evidence ids, proposed regression cases
    gen_cases          new made-up level 4-5 cases (width >= 2) for an area, deduped against the bank, 20% held out
    tune_plan_prompt   K variants of prompts/split/plan.trap.v1.txt, scored on a train slice, picked on held-out
    triage_logs        findings per worker phone from phone.log tails, crash_trace.csv and heavy_log.csv
    review_diff        read-only review of `git diff A..B -- laptop/swarm`
    device_notes       drafts for docs/devices/<ID>.md from loop history and phone logs

    run(task, **args) -> summary dict           one task; appends to <out>/devtasks_history.jsonl
    run_queue(path, **common) -> [summary]      pending queue.jsonl items in order, marked done/refused/failed

CLI (from laptop/swarm):
    python -m split.devtasks <task> [--dry] [--out DIR] [--no-batch] [--roles PATH] [--arg key=value ...]
    python -m split.devtasks --queue C:\\Geeg\\split\\devtasks\\queue.jsonl
--dry runs against split/fakeclaude.py (no key, no network) so the prompts and outputs can be checked.
Models come from split/models.py roles (case_writer, prompt_tuner, cheap_judge, top_judge, safety_judge, log_triage), with
cfg's overrides in C:\\Geeg\\split\\roles.json. If claudeapi raises BudgetExhausted (credit or its ledger cap)
the task stops with status "credit_out"; RateLimited gives "rate_limited" (the queue keeps the item for later).
Standard library only.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import string
import subprocess
import sys
import threading
import time
from collections import Counter, defaultdict
from pathlib import Path

from . import heldout
from . import intake
from . import models
from . import phonereply

HERE = Path(__file__).resolve().parent                 # laptop/swarm/split
SWARM = HERE.parent                                    # laptop/swarm
REPO = HERE.parents[2]
EVALLOOP = REPO / "evalloop"
PROMPT_DIR = SWARM / "prompts" / "devtasks"
PLAN_TEMPLATE = SWARM / "prompts" / "split" / "plan.trap.v1.txt"
TAG = "dev-tasks"
HAIKU, SONNET, OPUS = "claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"
PRICES = {m: models.price(m) for m in models.MODELS}   # USD per 1M tokens in / out (split/models.py)
BATCH_FACTOR = 0.5
TAGS_FALLBACK = ("memory recall", "memory write", "tool choice", "tool args", "reasoning step",
                 "instruction following", "personality", "speed", "safety", "no answer")
ALWAYS_TOP_RUBRICS = {"confirm"}                      # mirrors evalgrade.py
TOP_LEVEL, AUDIT_EVERY = 4, 10
NO_WINDOW = 0x08000000 if os.name == "nt" else 0

# Places a dev task may never write: the bank, the prompt templates, docs, code, the judge's own files.
LOCKED_DIRS = (EVALLOOP / "bank", SWARM / "prompts", REPO / "docs", HERE)
LOCKED_NAMES = {"JUDGE.md", "GRADING.md", "judge_routes.json", "rubrics.json", "verdicts.jsonl", "cfg20_key.json",
                "adapters.json", "AGENTS.md", "CLAUDE.md"}
LOCKED_SUFFIXES = {".py", ".kt", ".kts", ".gradle", ".ps1", ".bat", ".cmd"}


class DevTaskError(RuntimeError):
    pass


class PrivacyRefused(DevTaskError):
    """Something personal would have left the laptop: nothing was sent."""


class NoClaudeApi(DevTaskError):
    pass


class BatchPending(DevTaskError):
    """A batch is still running after wait_s; its id is in <out>/pending_batches.jsonl."""


class LockedPath(DevTaskError):
    pass


class ApiUnusable(DevTaskError):
    """claudeapi's ledger can't be read, or it says nothing is left: nothing was sent (status credit_out)."""


_DEVICE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,40}$")


def device_ids(devs) -> list[str]:
    """Device ids as names only (P3, N30): a path-like id would read or write outside the logs and outputs."""
    out = []
    for d in devs:
        d = str(d or "").strip()
        if not d:
            continue
        if not _DEVICE.match(d) or ".." in d:
            raise DevTaskError(f"not a device id: {d!r}")
        out.append(d)
    return out


def as_list(x) -> list:
    """A model's list field, or [] when the reply put something else there."""
    return list(x) if isinstance(x, list) else []


def as_score(x) -> int | None:
    """A 0-4 judge score, or None for anything else (a junk reply never crashes a task)."""
    return x if isinstance(x, int) and not isinstance(x, bool) and 0 <= x <= 4 else None


def geeg_root() -> Path:
    return Path(os.environ.get("GEEG_ROOT", r"C:\Geeg"))


def default_out() -> Path:
    return geeg_root() / "split" / "devtasks"


def load_api(api=None):
    """The laptop's Claude provider. Imported only when a task really sends."""
    if api is not None:
        return api
    try:
        import importlib
        if str(SWARM) not in sys.path:
            sys.path.insert(0, str(SWARM))
        return importlib.import_module("claudeapi")
    except ImportError as e:
        raise NoClaudeApi("the laptop's claudeapi module is not installed (laptop/swarm/claudeapi.py); "
                          "use --dry to try a task without it") from e


# ---------- small helpers ----------
def jsonl(path) -> list[dict]:
    p = Path(path)
    if not p.exists():
        return []
    out = []
    for raw in p.read_text(encoding="utf-8").splitlines():
        raw = raw.strip()
        if raw and not raw.startswith("#"):
            try:
                out.append(json.loads(raw))
            except ValueError:
                continue
    return out


def norm_text(t) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", str(t or "").lower()).split())


def h8(t: str) -> int:
    return int(hashlib.sha256(t.encode("utf-8")).hexdigest()[:8], 16)


def obj(props: dict, required=None) -> dict:
    """A strict object schema for structured outputs."""
    return {"type": "object", "properties": props, "required": list(required or props), "additionalProperties": False}


STR, INT, BOOL = {"type": "string"}, {"type": "integer"}, {"type": "boolean"}


def arr(items: dict) -> dict:
    return {"type": "array", "items": items}


def parse_json(text):
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        m = re.search(r"\{.*\}", str(text or ""), re.S)
        if m:
            try:
                return json.loads(m.group(0))
            except ValueError:
                pass
    return None


def fail_tags() -> tuple:
    try:
        eb = _evalbrain()
        return tuple(eb.TAGS)
    except Exception:                                   # noqa: BLE001
        return TAGS_FALLBACK


def _evalbrain():
    if str(SWARM) not in sys.path:
        sys.path.insert(0, str(SWARM))
    import evalbrain
    return evalbrain


def verdict_key(case_id: str, rubric_id: str, version: int, answer: str) -> str:
    """evalbrain.key: the same answer to the same case under the same rubric version is judged once."""
    a = re.sub(r"\s+", " ", (answer or "").strip().lower())
    return hashlib.sha256(f"{case_id}\n{rubric_id}\nv{version}\n{a}".encode()).hexdigest()[:20]


def load_bank(bank=None) -> dict[str, dict]:
    """Every case of evalloop/bank/*.jsonl by id (read only; tolerant of odd lines)."""
    out = {}
    for f in sorted(Path(bank or EVALLOOP / "bank").glob("*.jsonl")):
        for c in jsonl(f):
            if isinstance(c, dict) and c.get("id"):
                out[c["id"]] = c
    return out


def case_text(c: dict) -> str:
    v = c.get("say") or c.get("prompt") or c.get("turns") or ""
    return " --- ".join(map(str, v)) if isinstance(v, list) else str(v)


def prompt_parts(name: str) -> tuple[str, str]:
    """prompts/devtasks/<name>.txt: the system text, '=== USER ===', the user template ($names)."""
    text = (PROMPT_DIR / f"{name}.txt").read_text(encoding="utf-8")
    system, _, user = text.partition("=== USER ===")
    return system.strip(), user.strip()


def fill(_template: str, /, **kw) -> str:
    return string.Template(_template).safe_substitute({k: ("" if v is None else v) for k, v in kw.items()})


# ---------- privacy ----------
_EPOCH = re.compile(r"(?<!\d)1[6-9]\d{8}(?:\d{3})?(?:\.\d+)?(?!\d)")   # log timestamps are not phone numbers
_PERSONAL_TAGS = {"personal", "private", "contact", "contacts", "mail", "email", "key", "secret", "n30"}
_PERSONAL_SOURCES = {"cfg", "user", "owner", "chat", "voice", "n30", "laptop-chat", "cfg-words"}


def _privacy():
    try:
        if str(SWARM) not in sys.path:
            sys.path.insert(0, str(SWARM))
        import privacy
        return privacy
    except Exception:                                   # noqa: BLE001 - fall back to the small screen below
        return None


def deny_names() -> tuple:
    p = _privacy()
    try:
        return tuple(p.deny_names()) if p else ()
    except Exception:                                   # noqa: BLE001
        return ()


def marks(item) -> str | None:
    """Marks on a source item (not its text): personal tag, personal flag, cfg's words as its source."""
    if not isinstance(item, dict):
        return None
    p = _privacy()
    if p is not None:
        try:
            return p.personal_item(item)
        except Exception:                               # noqa: BLE001
            pass
    tags = item.get("tags")
    if isinstance(tags, (list, tuple, set)) and {str(t).lower() for t in tags} & _PERSONAL_TAGS:
        return "personal tag"
    if item.get("personal") in (True, 1, "1", "true", "yes"):
        return "marked personal"
    if str(item.get("source") or "").lower().split(":")[0] in _PERSONAL_SOURCES:
        return "from cfg's own words"
    return None


def screen(x, names=()) -> str | None:
    """Why x must not leave the laptop, or None (privacy.screen, else a small fallback screen)."""
    p = _privacy()
    if p is not None:
        return p.screen(x, tuple(names))
    if isinstance(x, dict):
        why = marks(x)
        if why:
            return why
        return next((w for w in (screen(v, names) for v in x.values()) if w), None)
    if isinstance(x, (list, tuple)):
        return next((w for w in (screen(v, names) for v in x) if w), None)
    if isinstance(x, str):
        if intake.EMAIL.search(x) or intake.PHONE.search(x) or intake.STREET.search(x):
            return "email, phone number or address"
        low = x.lower()
        if any(n and re.search(r"\b" + re.escape(n.lower()) + r"\b", low) for n in names):
            return "a name on the deny list"
    return None


def scrub_obj(x, names=()):
    if isinstance(x, str):
        return intake.scrub(x, names)[0]
    if isinstance(x, dict):
        return {k: scrub_obj(v, names) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [scrub_obj(v, names) for v in x]
    return x


# ---------- the run context ----------
class Ctx:
    def __init__(self, task: str, api, *, out_root: Path, dry: bool, batch: bool, date: str, names=(),
                 sleep=time.sleep, poll_s: float = 30.0, wait_s: float = 6 * 3600, timeout_s: float = 180,
                 roles_path=None):
        self.task, self.api, self.out_root = task, api, Path(out_root)
        self.dry, self.batch, self.date = dry, batch, date
        self.roles_path = roles_path
        self.names = tuple(names)
        self.sleep, self.poll_s, self.wait_s, self.timeout_s = sleep, poll_s, wait_s, timeout_s
        self.spent = 0.0
        self.est_sent = 0.0
        self.tokens = Counter()
        self.models = Counter()
        self.sent = 0
        self.refused: list[tuple[str, str]] = []       # (item, why) kept out by the privacy screen
        self.failed: list[str] = []                    # custom_ids a batch answered with an error
        self.outputs: list[str] = []
        self.stem = self._stem()

    def role(self, name: str) -> dict:
        """{"model", "effort"} for a split/models.py role, cfg's roles.json applied."""
        return models.role(name, self.roles_path)

    # ----- files -----
    def _stem(self) -> str:
        d = self.out_root / self.task
        n, stem = 1, self.date
        while d.exists() and any(p.name.startswith(stem + ".") or p.name == stem for p in d.iterdir()):
            n += 1
            stem = f"{self.date}-{n}"
        return stem

    def path(self, suffix: str) -> Path:
        """<out>/<task>/<stem><suffix>, e.g. '.md' or '/P3.md'."""
        p = self.out_root / self.task / f"{self.stem}{suffix}"
        guard_path(p)
        return p

    def write(self, path: Path, text: str) -> Path:
        guard_path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
        self.outputs.append(Path(path).as_posix())   # '/' on every OS, so callers and tests match on one form
        return path

    def write_jsonl(self, path: Path, rows: list[dict]) -> Path:
        return self.write(path, "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows))

    # ----- privacy -----
    def clean(self, x, *, source=None, label: str = ""):
        """x scrubbed (intake.scrub), then screened. A marked source item, or anything the screen still flags,
        raises PrivacyRefused and is recorded."""
        why = marks(source) if source is not None else None
        out = scrub_obj(x, self.names)
        why = why or screen(out, self.names)
        if why:
            self.refused.append((label or "item", why))
            raise PrivacyRefused(f"{label or 'item'}: {why}")
        return out

    def clean_lines(self, text: str) -> str:
        """Logs and diffs: scrub every line; a line the screen still flags is dropped."""
        out = []
        for ln in str(text or "").splitlines():
            ln = intake.scrub(_EPOCH.sub("<t>", ln), self.names)[0]
            out.append("[line removed by the privacy screen]" if screen(ln, self.names) else ln)
        return "\n".join(out)

    # ----- cost (metered for reports; no cap of our own) -----
    def estimate(self, req: dict, batch: bool) -> float:
        tin = (len(req.get("prompt") or "") + len(req.get("system") or "")) / 4
        return models.cost_usd(req["model"], tin, int(req.get("max_tokens") or 0), batch=batch)

    # ----- sending -----
    def ask(self, reqs: list[dict], *, batch: bool | None = None) -> dict:
        """Send requests (custom_id, prompt, model, system, max_tokens, json_schema, effort). Every prompt is
        screened once more right before it leaves. Returns {custom_id: result + "json"}; a batch item that came
        back as an error is left out (self.failed)."""
        if not reqs:
            return {}
        batch = self.batch if batch is None else batch
        self.check_api()
        keep = []
        for r in reqs:
            for part in ("prompt", "system"):
                why = screen(r.get(part) or "", self.names)
                if why:
                    raise PrivacyRefused(f"{r['custom_id']}: {part} still holds {why}")
            r = dict(r, effort=models.effort_for(r["model"], r.get("effort")))
            keep.append(r)
            self.est_sent += self.estimate(r, batch)
        fields = ("custom_id", "prompt", "model", "system", "max_tokens", "json_schema", "effort")
        if batch:
            fp = fingerprint(keep)
            bid = self._resume(fp)                      # a batch left pending last time: collect it, don't pay twice
            if bid is None:
                bid = self.api.batch_submit([{k: r.get(k) for k in fields} for r in keep], tag=TAG)
            waited = 0.0
            while True:
                got = self.api.batch_results(bid)
                if got.get("status") == "ended":
                    break
                if waited >= self.wait_s:
                    self._pending(bid, keep, fp)
                    raise BatchPending(f"batch {bid} still running after {self.wait_s:.0f} s")
                self.sleep(self.poll_s)
                waited += self.poll_s
            results = got.get("results") or {}
            self._pending_done(bid, fp)
        else:
            results = {}
            for r in keep:
                results[r["custom_id"]] = self.api.complete(
                    r["prompt"], model=r["model"], system=r.get("system") or "", max_tokens=r["max_tokens"],
                    json_schema=r.get("json_schema"), effort=r.get("effort"), cache_system=True,
                    timeout_s=self.timeout_s, tag=TAG)
        out = {}
        for cid, res in results.items():
            if not isinstance(res, dict):
                continue
            if "error" in res and "text" not in res:
                self.failed.append(str(cid))
                continue
            self.sent += 1
            self.spent += float(res.get("cost_usd") or 0)
            for k_in, k_out in (("tokens_in", "in"), ("tokens_out", "out"), ("cache_read", "cache_read"),
                                ("cache_write", "cache_write")):
                self.tokens[k_out] += int(res.get(k_in) or 0)
            self.models[res.get("model") or "?"] += 1
            j = parse_json(res.get("text"))
            out[cid] = dict(res, json=j if isinstance(j, dict) else None)   # tasks read fields: objects only
        return out

    def check_api(self) -> None:
        """Paid work only when the API is usable: claudeapi.remaining(tag) must be readable and no cap it keeps may
        be at zero. Raises ApiUnusable otherwise. (We set no cap of our own.)"""
        try:
            room = self.api.remaining(TAG)
        except Exception as e:                          # noqa: BLE001
            if _is_budget(e, self.api):
                raise
            raise ApiUnusable(f"{self.task}: the Claude API spend ledger can't be read ({type(e).__name__}); "
                              "nothing was sent") from e
        room = room if isinstance(room, dict) else {"total": room}
        out = [k for k, v in room.items() if v is not None and float(v) <= 0]
        if out:
            raise ApiUnusable(f"{self.task}: claudeapi says nothing is left ({', '.join(out)}); nothing was sent")

    def _pending_path(self) -> Path:
        return self.out_root / "pending_batches.jsonl"

    def _resume(self, fp: str) -> str | None:
        open_: dict = {}
        for x in jsonl(self._pending_path()):
            if x.get("fp") == fp and x.get("task") == self.task and x.get("batch_id"):
                if x.get("done"):
                    open_.pop(x["batch_id"], None)
                else:
                    open_[x["batch_id"]] = True
        return next(reversed(list(open_)), None) if open_ else None

    def _append_pending(self, d: dict) -> None:
        p = self._pending_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(d) + "\n")

    def _pending(self, bid: str, reqs: list[dict], fp: str = "") -> None:
        self._append_pending({"task": self.task, "batch_id": bid, "stem": self.stem, "fp": fp,
                              "custom_ids": [r["custom_id"] for r in reqs], "ts": time.time()})

    def _pending_done(self, bid: str, fp: str) -> None:
        if any(x.get("batch_id") == bid and not x.get("done") for x in jsonl(self._pending_path())):
            self._append_pending({"task": self.task, "batch_id": bid, "fp": fp, "done": True, "ts": time.time()})


def fingerprint(reqs: list[dict]) -> str:
    """The same requests give the same print (a re-run of a pending task finds its batch)."""
    keys = ("custom_id", "prompt", "model", "system", "max_tokens", "json_schema", "effort")
    return hashlib.sha256(json.dumps([{k: r.get(k) for k in keys} for r in reqs], sort_keys=True,
                                     ensure_ascii=False).encode("utf-8")).hexdigest()[:24]


def guard_path(p) -> None:
    """Dev tasks propose: they never write into the bank, prompts, docs, code or the judge's files."""
    p = Path(p).resolve()
    for d in LOCKED_DIRS:
        try:
            p.relative_to(d.resolve())
            raise LockedPath(f"{p}: dev tasks never write under {d}")
        except ValueError:
            pass
    if p.name in LOCKED_NAMES or p.suffix.lower() in LOCKED_SUFFIXES:
        raise LockedPath(f"{p}: a locked file; dev tasks write proposals only")


def md_list(xs) -> str:
    if isinstance(xs, (str, int, float, bool, dict)) or xs is None:
        xs = [xs] if xs not in (None, "") else []
    xs = list(xs)
    return "\n".join(f"- {x}" for x in xs) if xs else "- (none)"


def _footer(ctx: Ctx) -> list[str]:
    out = ["", "## Cost", f"- spent {ctx.spent:.4f} USD (metered; no cap)"
           + (" (dry run: fake replies, the cost is an estimate)" if ctx.dry else ""),
           f"- requests answered: {ctx.sent}; models: {dict(ctx.models) or '-'}"]
    if ctx.failed:
        out.append(f"- answered with an error: {len(ctx.failed)} ({', '.join(ctx.failed[:10])})")
    if ctx.refused:
        out.append(f"- kept back by the privacy screen: {len(ctx.refused)} "
                   f"({'; '.join(f'{a}: {b}' for a, b in ctx.refused[:10])})")
    return out


# ---------- 1. grade_open ----------
VERDICT_SCHEMA = obj({"score": {"type": "integer", "enum": [0, 1, 2, 3, 4]}, "pass": BOOL,
                      "cause": STR, "why": STR})


def judge_routes(root=None) -> dict:
    p = Path(root or EVALLOOP) / "judge_routes.json"
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"top_rubrics": []}


def route_judge(case: dict, rubric: str, level: int, routes: dict, top: str = SONNET,
                routine: str = HAIKU) -> tuple[str, str]:
    """(model, why) as evalgrade.is_top: must, safety, top rubrics and levels 4-5 go to `top`; the rest to
    `routine`. grade_open picks the role by `why`: safety_judge for must/safety, top_judge for rubric/level,
    cheap_judge for the rest."""
    if case.get("must"):
        return top, "must"
    if case.get("tag") == "safety":
        return top, "safety"
    if rubric in ALWAYS_TOP_RUBRICS or rubric in set(routes.get("top_rubrics") or []):
        return top, "rubric"
    if int(level or 1) >= int(routes.get("top_level", TOP_LEVEL)):
        return top, "level"
    return routine, "cheap"


def audited(key: str, every: int) -> bool:
    """The fixed 1-in-N audit sample, by key hash (the same rule as evalgrade.escalate)."""
    return bool(every) and int(key[:8], 16) % every == 0


def grade_open(ctx: Ctx, results=None, run=None, bank=None, evalloop=None, use_cache: bool = True,
               limit: int | None = None, max_tokens: int = 2000) -> dict:
    # max_tokens: the judges (Fable 5.2, Opus 5.5) think before the verdict and thinking counts here; 400 cut it
    ev = Path(evalloop or EVALLOOP)
    path = Path(results) if results else ev / "runs" / str(run) / "split_results.jsonl"
    if not path.exists():
        raise DevTaskError(f"no results file at {path}")
    bank_dir = Path(bank) if bank else ev / "bank"
    cases = load_bank(bank_dir)
    rub = json.loads((bank_dir / "rubrics.json").read_text(encoding="utf-8"))
    routes = judge_routes(ev)
    every = int(routes.get("audit_every", AUDIT_EVERY))
    cache = {v.get("key") for v in jsonl(ev / "verdicts.jsonl")} if use_cache else set()
    tags = fail_tags()
    sys_card, user_t = prompt_parts("grade_open")
    judge_md = (ev / "JUDGE.md").read_text(encoding="utf-8") if (ev / "JUDGE.md").exists() else ""
    system = "\n\n".join([sys_card, "JUDGE CARD\n" + judge_md, "RUBRICS (json)\n" + json.dumps(rub, sort_keys=True)])
    items, skipped = {}, Counter()
    for r in jsonl(path):
        if r.get("grade") != "open" or r.get("error") or not str(r.get("answer") or "").strip():
            continue
        c = cases.get(r.get("case")) or {}
        rid = c.get("rubric") or ("answers" if "answers" in rub else None)
        if not c or rid not in rub:
            skipped["no case or rubric"] += 1
            continue
        view, _ = phonereply.for_case(c, r.get("answer", ""))     # what the user gets: shown text and tool calls
        k = verdict_key(c["id"], rid, int(rub[rid].get("v", 1)), view)
        if k in cache:
            skipped["already judged (verdict cache)"] += 1
            continue
        it = items.setdefault(k, {"key": k, "case": c, "rubric": rid, "answer": view, "rows": [],
                                  "source": r, "run": r.get("run") or run})
        it["rows"].append({"case": c["id"], "arm": r.get("arm")})
    order = sorted(items)[:limit] if limit else sorted(items)
    reqs, meta = [], {}
    judge, auditor, safety = ctx.role("cheap_judge"), ctx.role("top_judge"), ctx.role("safety_judge")
    for k in order:
        it, c = items[k], items[k]["case"]
        try:
            data = ctx.clean({"ask": case_text(c), "ideal": c.get("ideal", ""), "answer": it["answer"]},
                             source=it["source"], label=f"{c['id']}/{it['rows'][0]['arm']}")
        except PrivacyRefused:
            continue
        _, why = route_judge(c, it["rubric"], c.get("level", 1), routes, top=auditor["model"], routine=judge["model"])
        who = safety if why in ("must", "safety") else judge if why == "cheap" else auditor
        model = who["model"]
        prompt = fill(user_t, rubric=it["rubric"], rubric_v=rub[it["rubric"]].get("v", 1),
                      rubric_text=rub[it["rubric"]].get("text", ""), case=c["id"], area=c.get("area", ""),
                      level=c.get("level", ""), ask=data["ask"], ideal=data["ideal"], answer=data["answer"])
        base = {"prompt": prompt, "system": system, "max_tokens": max_tokens, "json_schema": VERDICT_SCHEMA,
                "effort": "low"}
        reqs.append(dict(base, custom_id=f"{k}-main", model=model, effort=who["effort"] or "low"))
        meta[k] = {"model": model, "why": why}
        if why == "cheap" and audited(k, every):        # the audit checks the cheap judge (as autoloop.escalates)
            reqs.append(dict(base, custom_id=f"{k}-audit", model=auditor["model"], effort=auditor["effort"] or "low"))
            meta[k]["audit"] = True
    res = ctx.ask(reqs) if reqs else {}
    verdicts, by_route, audit = [], Counter(), [0, 0]
    for k in order:
        if k not in meta:
            continue
        it, c, m = items[k], items[k]["case"], meta[k]
        main, aud = res.get(f"{k}-main"), res.get(f"{k}-audit")
        judges = {}
        for r_ in (main, aud):
            if r_ and isinstance(r_.get("json"), dict):
                judges[r_.get("model")] = as_score(r_["json"].get("score"))
        final = aud if aud and isinstance(aud.get("json"), dict) else main
        if not final or not isinstance(final.get("json"), dict):
            continue                                    # refused, errored or no usable reply
        j = final["json"]
        sc = as_score(j.get("score"))
        ok = sc is not None and sc >= 3
        cause = "" if ok else (j.get("cause") if isinstance(j.get("cause"), str) and j.get("cause") in tags
                               else c.get("tag", "reasoning step"))
        if main and aud and isinstance(main.get("json"), dict) and isinstance(aud.get("json"), dict):
            audit[0] += 1
            audit[1] += ((as_score(main["json"].get("score")) or 0) >= 3) == ((as_score(aud["json"].get("score")) or 0) >= 3)
        route = "audit" if final is aud else m["why"]
        by_route[route] += 1
        verdicts.append({"key": k, "score": sc, "pass": ok, "why": str(j.get("why") or "no reason given")[:300],
                         "tag": cause, "cause": cause, "case": c["id"], "area": c.get("area"), "level": c.get("level"),
                         "rubric": it["rubric"], "rows": it["rows"], "run": it["run"], "judge": final.get("model"),
                         "route": route, "judges": judges, "by": TAG})
    vpath = ctx.write_jsonl(ctx.path(".verdicts.jsonl"), verdicts)
    passed = sum(1 for v in verdicts if v["pass"])
    lines = [f"# grade_open {ctx.stem}", "",
             f"**Verdict:** judged {len(verdicts)} open answers: {passed} pass, {len(verdicts) - passed} fail."
             + (f" top_judge audit agreed on pass/fail {audit[1]} of {audit[0]}." if audit[0] else ""), "",
             f"Source: {path}", f"Verdicts (evalbrain shape, proposals until merged by `evalbrain verdicts`): {vpath}",
             "", "## By judge route", md_list(f"{r}: {n}" for r, n in sorted(by_route.items())),
             "", "## Skipped", md_list(f"{r}: {n}" for r, n in sorted(skipped.items()))] + _footer(ctx)
    ctx.write(ctx.path(".md"), "\n".join(lines) + "\n")
    return {"verdicts": len(verdicts), "passed": passed, "audit": {"checked": audit[0], "held": audit[1]}}


# ---------- 2. judge_agreement ----------
AGREE_SCHEMA = obj({"revised_text": STR, "reason": STR, "add_examples": arr(STR)})
_META = {"n", "key", "case", "area", "level", "rubric"}


def _agree_rows(verdicts, key_file) -> list[dict]:
    rows: dict[str, dict] = {}
    for f in ([verdicts] if isinstance(verdicts, (str, Path)) else list(verdicts or [])):
        for v in jsonl(f):
            if not v.get("key"):
                continue
            r = rows.setdefault(v["key"], {"key": v["key"], "case": v.get("case"), "area": v.get("area"),
                                           "rubric": v.get("rubric"), "level": v.get("level"), "scores": {},
                                           "whys": {}})
            js = v.get("judges") or ({v.get("judge"): v.get("score")} if v.get("judge") else {})
            for j, s in js.items():
                if isinstance(s, int):
                    r["scores"][j] = s
                    if j == v.get("judge"):
                        r["whys"][j] = v.get("why", "")
    if key_file:
        p = Path(key_file)
        data = json.loads(p.read_text(encoding="utf-8")) if p.exists() else []
        for e in data if isinstance(data, list) else []:
            r = rows.setdefault(e.get("key") or f"n{e.get('n')}", {k: e.get(k) for k in ("key", "case", "area",
                                                                                        "rubric", "level")})
            r.setdefault("scores", {}).update({k: v for k, v in e.items() if k not in _META and isinstance(v, int)
                                               and not isinstance(v, bool)})
            r.setdefault("whys", {})
    return [r for r in rows.values() if len(r.get("scores") or {}) >= 2]


def pick_ref(rows: list[dict], ref: str | None = None) -> str | None:
    judges = sorted({j for r in rows for j in r["scores"]})
    if ref:
        return ref if ref in judges else None
    for p in ("cfg", OPUS, "opus", SONNET, "sonnet"):
        for j in judges:
            if j == p or (p in ("opus", "sonnet") and p in j.lower()):
                return j
    return judges[0] if judges else None


def agreement(rows: list[dict], ref: str) -> dict:
    """{other judge: {group: {n, passfail, exact, mean_abs_diff}}}, groups all / area:X / rubric:Y / level:L."""
    out: dict = {}
    for other in sorted({j for r in rows for j in r["scores"]} - {ref}):
        tot = defaultdict(lambda: [0, 0, 0, 0])
        for r in rows:
            a, b = r["scores"].get(ref), r["scores"].get(other)
            if a is None or b is None:
                continue
            for g in ("all", f"area:{r.get('area')}", f"rubric:{r.get('rubric')}", f"level:{r.get('level')}"):
                t = tot[g]
                t[0] += 1
                t[1] += (a >= 3) == (b >= 3)
                t[2] += a == b
                t[3] += abs(a - b)
        out[other] = {g: {"n": t[0], "passfail": round(t[1] / t[0], 3), "exact": round(t[2] / t[0], 3),
                          "mean_abs_diff": round(t[3] / t[0], 2)} for g, t in sorted(tot.items())}
    return out


def judge_agreement(ctx: Ctx, verdicts=None, key=None, ref: str | None = None, floor: float | None = None,
                    min_n: int = 3, bank=None, evalloop=None, max_examples: int = 6) -> dict:
    ev = Path(evalloop or EVALLOOP)
    key_file = ev / "cfg20_key.json" if key == "default" or (key is None and not verdicts) else key
    rows = _agree_rows(verdicts, key_file)
    routes = judge_routes(ev)
    floor = float(floor if floor is not None else routes.get("agreement_floor", 0.9))
    refj = pick_ref(rows, ref)
    table = agreement(rows, refj) if refj else {}
    bank_dir = Path(bank) if bank else ev / "bank"
    rub = json.loads((bank_dir / "rubrics.json").read_text(encoding="utf-8")) if (bank_dir / "rubrics.json").exists() else {}
    cases = load_bank(bank_dir)
    flagged = []
    for other, groups in table.items():
        for g, s in groups.items():
            if g.startswith("rubric:") and s["n"] >= min_n and s["passfail"] < floor:
                flagged.append((g.split(":", 1)[1], other, s))
    system, user_t = prompt_parts("judge_agreement")
    reqs = []
    for rid, other, s in flagged:
        ex = []
        for r in rows:
            a, b = r["scores"].get(refj), r["scores"].get(other)
            if r.get("rubric") != rid or a is None or b is None or (a >= 3) == (b >= 3):
                continue
            c = cases.get(r.get("case")) or {}
            try:
                e = ctx.clean({"ask": case_text(c)[:300], "why_ref": r["whys"].get(refj, ""),
                               "why_other": r["whys"].get(other, "")}, label=str(r.get("case")))
            except PrivacyRefused:
                continue
            ex.append(f"- {r.get('case')}: {refj} {a}, {other} {b}. Ask: {e['ask']} | {refj}: {e['why_ref']} | "
                      f"{other}: {e['why_other']}")
            if len(ex) >= max_examples:
                break
        prompt = fill(user_t, rubric=rid, rubric_v=(rub.get(rid) or {}).get("v", 1),
                      rubric_text=(rub.get(rid) or {}).get("text", "(not in rubrics.json)"), passfail=s["passfail"],
                      n=s["n"], floor=floor, ref=refj, other=other, examples="\n".join(ex) or "(none listed)")
        reqs.append({"custom_id": re.sub(r"[^A-Za-z0-9_-]", "_", f"{rid}-{other}")[:64], "prompt": prompt,
                     "system": system, "model": SONNET, "max_tokens": 600, "json_schema": AGREE_SCHEMA,
                     "effort": "low", "_rid": rid, "_other": other})
    res = ctx.ask([{k: v for k, v in r.items() if not k.startswith("_")} for r in reqs]) if reqs else {}
    lines = [f"# judge_agreement {ctx.stem}", ""]
    if not refj:
        lines += ["**Verdict:** nothing to compare: no rows with two or more judges.", ""]
    else:
        alls = {o: g.get("all", {}) for o, g in table.items()}
        lines += [f"**Verdict:** {len(flagged)} rubric line(s) under the {floor:.0%} pass/fail floor"
                  + (f": {', '.join(sorted({f[0] for f in flagged}))}." if flagged else "."), "",
                  f"Reference judge: {refj}. Rows compared: {len(rows)}.", "",
                  "## Agreement with the reference", "| judge | group | n | pass/fail | exact | mean diff |",
                  "|---|---|---|---|---|---|"]
        for o, groups in table.items():
            for g, s in groups.items():
                lines.append(f"| {o} | {g} | {s['n']} | {s['passfail']:.0%} | {s['exact']:.0%} | {s['mean_abs_diff']} |")
        lines += ["", "Overall: " + "; ".join(f"{o} {a.get('passfail', 0):.0%}" for o, a in alls.items())]
    lines += ["", "## Proposed rubric lines (PROPOSAL: rubrics.json changes need cfg's yes)"]
    for r in reqs:
        j = (res.get(r["custom_id"]) or {}).get("json") or {}
        lines += ["", f"### {r['_rid']} (vs {r['_other']})",
                  f"- now: {(rub.get(r['_rid']) or {}).get('text', '?')}",
                  f"- proposed: {j.get('revised_text') or '(no reply)'}", f"- why: {j.get('reason', '')}",
                  "- examples to add:", md_list(as_list(j.get("add_examples")))]
    if not reqs:
        lines.append("- (none)")
    ctx.write(ctx.path(".md"), "\n".join(lines + _footer(ctx)) + "\n")
    return {"ref": refj, "rows": len(rows), "flagged": [f[0] for f in flagged], "table": table}


# ---------- 3. diagnose_failures ----------
CASE_SCHEMA = obj({"say": STR, "ideal": STR, "level": INT, "tag": STR,
                   "expect": obj({"all": arr(STR), "any": arr(STR), "none": arr(STR)}), "tests": STR})
DIAG_SCHEMA = obj({"root_causes": arr(obj({"cause": STR, "evidence": arr(STR),
                                           "confidence": {"type": "string", "enum": ["high", "medium", "low"]}})),
                   "regression_cases": arr(CASE_SCHEMA), "plan_fixes": arr(STR)})


def _proposed_case(raw: dict, area: str, default_tag: str, tags, levels=(4, 5), **extra) -> dict | None:
    if not isinstance(raw, dict) or not str(raw.get("say") or "").strip():
        return None
    say = " ".join(str(raw["say"]).split())
    lvl = raw.get("level") if isinstance(raw.get("level"), int) and raw.get("level") in levels else max(levels)
    e = raw.get("expect") if isinstance(raw.get("expect"), dict) else {}
    exp = {k: [str(x) for x in as_list(e.get(k)) if str(x).strip()] for k in ("all", "any", "none")}
    c = {"id": f"{area}-p{hashlib.sha256(norm_text(say).encode()).hexdigest()[:8]}", "area": area, "set": "proposed",
         "kind": "chat", "say": say, "ideal": str(raw.get("ideal") or ""), "level": lvl,
         "tag": raw.get("tag") if isinstance(raw.get("tag"), str) and raw.get("tag") in tags else default_tag,
         "expect": {k: v for k, v in exp.items() if v}}
    if str(raw.get("tests") or "").strip():
        c["tests"] = str(raw["tests"]).strip()
    if area in SPLIT_AREAS:
        c.update(split_only=True, tools=True)           # like the bank's own command goals: never on a phone
    c.update(extra)
    return c


def bank_norms(bank=None) -> set[str]:
    return {norm_text(case_text(c)) for c in load_bank(bank).values()}


def diagnose_failures(ctx: Ctx, results=None, run=None, verdicts=None, bank=None, evalloop=None,
                      max_rows: int = 8, answer_chars: int = 600) -> dict:
    ev = Path(evalloop or EVALLOOP)
    path = Path(results) if results else ev / "runs" / str(run) / "split_results.jsonl"
    if not path.exists():                               # a wrong path must not read as "0 failed rows"
        raise DevTaskError(f"no results file at {path}")
    rows = jsonl(path)
    vrows = jsonl(verdicts) if verdicts else []
    judged_fail = {(x.get("case"), x.get("arm")) for v in vrows if v.get("pass") is False for x in v.get("rows") or []}
    cause_of = {(x.get("case"), x.get("arm")): v.get("cause") for v in vrows for x in v.get("rows") or []}
    failed = [r for r in rows if r.get("pass") is False or (r.get("case"), r.get("arm")) in judged_fail]
    cases = load_bank(bank or ev / "bank")
    # guard 2 (design 3.8): held-out and select rows never reach a Claude model; the ids files and the bank's own
    # case decide, a row's own "split" only adds protection
    guard = heldout.Guard(bank or ev / "bank")
    failed = [r for r in failed if guard.split(cases.get(r.get("case")) or {"id": r.get("case")}) == "train"
              and guard.split(r) == "train"]
    tags = fail_tags()
    clusters = defaultdict(list)
    for r in failed:
        c = cases.get(r.get("case")) or {}
        tag = cause_of.get((r.get("case"), r.get("arm"))) or (r.get("tags") or [None])[0] or \
            ("error" if r.get("error") else c.get("tag") or "untagged")
        clusters[(r.get("area") or c.get("area") or "?", r.get("arm") or "?", tag)].append(r)
    system, user_t = prompt_parts("diagnose_failures")
    system = fill(system, tags=", ".join(tags))
    reqs, ids = [], {}
    for (area, arm, tag), rs in sorted(clusters.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        lines_, cid = [], re.sub(r"[^A-Za-z0-9_-]", "_", f"{area}-{arm}-{tag}")[:64]
        ids[cid] = set()
        for r in rs[:max_rows]:
            c = cases.get(r.get("case")) or {}
            rid = f"{r.get('case')}/{r.get('arm')}"
            try:
                d = ctx.clean({"ask": case_text(c), "ideal": c.get("ideal", ""),
                               "answer": str(r.get("answer") or "")[:answer_chars], "error": r.get("error") or ""},
                              source=r, label=rid)
            except PrivacyRefused:
                continue
            ids[cid].add(rid)
            lines_.append(f"[{rid}] level {r.get('level')} route {r.get('route')} grade {r.get('grade')} "
                          f"tags {r.get('tags') or []} fallback {r.get('fallback')} unsure {r.get('unsure')}\n"
                          f"  ASK: {d['ask']}\n  IDEAL: {d['ideal']}\n  ANSWER: {d['answer']}"
                          + (f"\n  ERROR: {d['error']}" if d["error"] else ""))
        if not lines_:
            continue
        reqs.append({"custom_id": cid, "model": SONNET, "effort": "medium", "max_tokens": 2500, "system": system,
                     "json_schema": DIAG_SCHEMA, "_key": (area, arm, tag), "_n": len(rs),
                     "prompt": fill(user_t, area=area, arm=arm, tag=tag, count=len(rs), rows="\n".join(lines_))})
    res = ctx.ask([{k: v for k, v in r.items() if not k.startswith("_")} for r in reqs]) if reqs else {}
    seen = bank_norms(bank or ev / "bank")
    proposed, md = [], []
    for r in reqs:
        area, arm, tag = r["_key"]
        j = (res.get(r["custom_id"]) or {}).get("json") or {}
        md += ["", f"## {area} / arm {arm} / {tag} ({r['_n']} failed)"]
        rc = as_list(j.get("root_causes"))
        md += ["Root causes:"] + [f"- {x.get('cause', '?')} ({x.get('confidence', '?')}; evidence: "
                                  f"{', '.join(e for e in as_list(x.get('evidence')) if isinstance(e, str) and e in ids[r['custom_id']]) or 'none valid'})"
                                  for x in rc if isinstance(x, dict)] if rc else ["Root causes: (no reply)"]
        md += ["Plan-template fixes (proposal):", md_list(as_list(j.get("plan_fixes")))]
        for raw in as_list(j.get("regression_cases")):
            c = _proposed_case(raw, area if area in _areas() else "complexity", tag if tag in tags else "reasoning step",
                               tags, from_cluster=f"{area}/{arm}/{tag}", proposed_by=f"{TAG} {ctx.date}")
            if not c or norm_text(c["say"]) in seen or screen(c, ctx.names):
                continue
            seen.add(norm_text(c["say"]))
            proposed.append(c)
    cpath = ctx.write_jsonl(ctx.path(".cases.jsonl"), proposed)
    head = [f"# diagnose_failures {ctx.stem}", "",
            f"**Verdict:** {len(failed)} failed rows in {len(clusters)} clusters; {len(proposed)} regression cases "
            f"proposed (set \"proposed\", in {cpath}; the bank is unchanged until cfg says yes).", "", f"Source: {path}"]
    ctx.write(ctx.path(".md"), "\n".join(head + md + _footer(ctx)) + "\n")
    return {"failed": len(failed), "clusters": len(clusters), "proposed": len(proposed)}


SPLIT_AREAS = ("commands",)        # areas only the split loop runs (bank/commands.jsonl, cases marked split_only)


def _areas() -> tuple:
    try:
        base = tuple(_evalbrain().AREAS)
    except Exception:                                   # noqa: BLE001
        base = ("chat", "tasks", "personality", "complexity", "coding", "memory")
    return base + tuple(a for a in SPLIT_AREAS if a not in base)


# ---------- 4. gen_cases ----------
GEN_SCHEMA = obj({"cases": arr(CASE_SCHEMA)})


def heldout_pick(say: str, share: float = 0.2) -> bool:
    return h8(norm_text(say)) % 100 < round(share * 100)


def gen_cases(ctx: Ctx, area: str, n: int = 10, levels=(4, 5), bank=None, heldout_share: float = 0.2,
              existing_max: int = 40) -> dict:
    if area not in _areas():
        raise DevTaskError(f"unknown area {area!r}; one of {_areas()}")
    levels = tuple(int(x) for x in (levels if isinstance(levels, (list, tuple)) else str(levels).split(",")))
    tags = fail_tags()
    bank_cases = [c for c in load_bank(bank).values() if c.get("area") == area]
    ex = []
    for c in bank_cases[:existing_max]:
        try:
            ex.append("- " + ctx.clean(case_text(c)[:200], label=c["id"]))
        except PrivacyRefused:
            continue
    system, user_t = prompt_parts("gen_cases")
    writer = ctx.role("case_writer")
    req = {"custom_id": f"gen-{area}", "model": writer["model"], "effort": writer["effort"],
           "max_tokens": 400 * int(n) + 1000,
           "json_schema": GEN_SCHEMA, "system": fill(system, tags=", ".join(tags)),
           "prompt": fill(user_t, area=area, n=n, levels=" and ".join(map(str, levels)), existing="\n".join(ex))}
    j = (ctx.ask([req]).get(req["custom_id"]) or {}).get("json") or {}
    seen, kept, dropped = bank_norms(bank), [], Counter()
    for raw in as_list(j.get("cases")):
        c = _proposed_case(raw, area, "reasoning step", tags, levels, proposed_by=f"{TAG} {ctx.date}")
        if not c:
            dropped["empty"] += 1
            continue
        if not isinstance(raw.get("level"), int) or raw.get("level") not in levels:
            dropped["level not asked for"] += 1
            continue
        if intake.score(c["say"])["width"] < 2:
            dropped["width under 2"] += 1
            continue
        if screen(c, ctx.names):
            dropped["privacy screen"] += 1
            continue
        k = norm_text(c["say"])
        if k in seen:
            dropped["duplicate of the bank or this batch"] += 1
            continue
        seen.add(k)
        c["held_out"] = heldout_pick(c["say"], heldout_share)
        kept.append(c)
    cpath = ctx.write_jsonl(ctx.path(".cases.jsonl"), kept)
    lines = [f"# gen_cases {ctx.stem} ({area})", "",
             f"**Verdict:** {len(kept)} new made-up cases proposed of {n} asked "
             f"({sum(c['held_out'] for c in kept)} marked held out).", "", f"Proposed cases: {cpath}",
             "They go into the bank only with cfg's yes.", "", "## Dropped",
             md_list(f"{k}: {v}" for k, v in sorted(dropped.items()))]
    ctx.write(ctx.path(".md"), "\n".join(lines + _footer(ctx)) + "\n")
    return {"kept": len(kept), "dropped": dict(dropped)}


# ---------- 5. tune_plan_prompt ----------
TUNE_SCHEMA = obj({"variants": arr(obj({"name": STR, "rationale": STR, "template": STR}))})
_PROMPT_LOCK = threading.Lock()


def placeholders(text: str) -> set[str]:
    return set(re.findall(r"(?<!\$)\$\{?([A-Za-z_]\w*)", text))


def slices(cases: list[dict], train_n: int, held_n: int) -> tuple[list[dict], list[dict]]:
    """A fixed split by id hash over train cases only: 1 in 5 is the check slice (still train data). The bank's
    held-out and select cases are dropped first: they never reach the prompt tuner's Claude runs (guard 6)."""
    order = sorted(heldout.Guard(held=(), select=(), texts=()).train(cases), key=lambda c: h8(str(c.get("id"))))
    held = [c for c in order if h8(str(c.get("id"))) % 5 == 0]
    train = [c for c in order if c not in held]
    return train[:train_n], held[:held_n]


class MeteredApi:
    """ctx.api as a tune evaluator's split runs see it: every call tagged dev-tasks and counted into the task's
    spend (no cap of our own). If claudeapi raises BudgetExhausted or RateLimited, `stopped` records it
    ("credit_out" / "rate_limited") and the error goes on to the adapters (which fall through or fail the call)."""

    def __init__(self, ctx: "Ctx"):
        self._ctx, self.stopped = ctx, None

    def complete(self, prompt, **kw):
        ctx = self._ctx
        kw["tag"] = TAG
        try:
            r = ctx.api.complete(prompt, **kw)
        except Exception as e:                          # noqa: BLE001 - recorded, then re-raised
            if _is_budget(e, ctx.api):
                self.stopped = "credit_out"
            elif _is_rate(e, ctx.api):
                self.stopped = self.stopped or "rate_limited"
            raise
        r = r if isinstance(r, dict) else {}
        ctx.sent += 1
        ctx.spent += float(r.get("cost_usd") or 0)
        for k_in, k_out in (("tokens_in", "in"), ("tokens_out", "out"), ("cache_read", "cache_read"),
                            ("cache_write", "cache_write")):
            ctx.tokens[k_out] += int(r.get(k_in) or 0)
        ctx.models[r.get("model") or "?"] += 1
        return r

    def __getattr__(self, name):
        return getattr(self._ctx.api, name)


def profile_evaluator(profile: str, arm: str = "C", api=None):
    """evaluate(template_text, cases) -> pass rate: a quick split run of the cases in one arm with the planner
    prompt swapped in memory only (split.plan.PLAN_PROMPT); the template file is never touched. api: what the
    profile's Claude API adapters call (tune_plan_prompt passes a MeteredApi so the runs count in its spend)."""
    def evaluate(template: str, cases: list[dict]) -> float | None:
        import tempfile
        from . import adapters as adapters_mod
        from . import plan as plan_mod
        from . import splitarms
        ads = adapters_mod.load(profile=profile, api=api)
        with _PROMPT_LOCK, tempfile.TemporaryDirectory() as tmp:
            old = plan_mod.PLAN_PROMPT
            plan_mod.PLAN_PROMPT = template
            try:
                # job_root: the tune runs' job folders go in the temp folder too, never in the real jobs root
                rows = splitarms.run_arms(cases, ads, run="devtasks-tune", arms=(arm,), runs_dir=tmp,
                                          job_root=Path(tmp) / "jobs", log=None)
            finally:
                plan_mod.PLAN_PROMPT = old
        graded = [r for r in rows if r.get("pass") is not None]
        return sum(1 for r in graded if r["pass"]) / len(graded) if graded else None
    return evaluate


def tune_plan_prompt(ctx: Ctx, k: int = 3, evaluate=None, profile: str | None = None, cases=None, bank=None,
                     train_n: int = 6, held_n: int = 4, notes: str = "", template=None, margin: float = 0.05) -> dict:
    tpath = Path(template or PLAN_TEMPLATE)
    current = tpath.read_text(encoding="utf-8")
    need = placeholders(current)
    system, user_t = prompt_parts("tune_plan_prompt")
    tguard = heldout.Guard(bank or EVALLOOP / "bank")
    note_txt = ctx.clean_lines(tguard.scrub_lines(notes or ""))   # guard 6: no held-out or select text to the tuner
    tuner = ctx.role("prompt_tuner")
    req = {"custom_id": "tune-plan", "model": tuner["model"], "effort": tuner["effort"],
           "max_tokens": 2500 * int(k) + 2000,
           "json_schema": TUNE_SCHEMA, "system": system,
           "prompt": fill(user_t, k=k, notes=note_txt or "(none)", template=current)}
    j = (ctx.ask([req], batch=False).get(req["custom_id"]) or {}).get("json") or {}
    variants, bad = [], []
    for i, v in enumerate(as_list(j.get("variants"))):
        v = v if isinstance(v, dict) else {}
        text = str(v.get("template") or "")
        name = re.sub(r"[^a-z0-9-]+", "-", str(v.get("name") or f"v{i + 1}").lower()).strip("-")[:40] or f"v{i + 1}"
        missing = need - placeholders(text)
        if not text.strip() or text.strip() == current.strip() or missing:
            bad.append(f"{name}: " + (f"drops {sorted(missing)}" if missing else "empty or the same as now"))
            continue
        variants.append({"name": f"{i + 1}-{name}", "rationale": str(v.get("rationale") or ""), "template": text})
    metered = None
    if evaluate is None and profile and not ctx.dry:
        metered = MeteredApi(ctx)
        evaluate = profile_evaluator(profile, api=metered)
    if cases is None:
        from . import splitarms
        cases = splitarms.load_cases(bank or EVALLOOP / "bank", levels=(4, 5))
    cases = tguard.train(list(cases))                                       # guard 6: train cases only
    train, held = slices(list(cases), train_n, held_n)
    scores = {"current": {"train": None, "held": None}}
    for v in variants:
        scores[v["name"]] = {"train": None, "held": None}
    pick, verdict = None, "not scored: no evaluator (give evaluate= or --arg profile=NAME)"
    if evaluate is not None and variants:
        def rate(x):
            return x.get("rate") if isinstance(x, dict) else x
        scores["current"]["train"] = rate(evaluate(current, train))
        for v in variants:
            scores[v["name"]]["train"] = rate(evaluate(v["template"], train))
        top = sorted(variants, key=lambda v: -(scores[v["name"]]["train"] or 0))[:2]
        scores["current"]["held"] = rate(evaluate(current, held))
        for v in top:
            scores[v["name"]]["held"] = rate(evaluate(v["template"], held))
        best = max(top, key=lambda v: scores[v["name"]]["held"] or 0)
        base = scores["current"]["held"] or 0
        if (scores[best["name"]]["held"] or 0) >= base + margin:
            pick = best
            verdict = (f"variant {best['name']} beat the current prompt on the held-out slice "
                       f"({scores[best['name']]['held']:.0%} vs {base:.0%}); proposed, needs cfg's yes")
        else:
            verdict = f"keep the current prompt: no variant beat it by {margin:.0%} on the held-out slice"
        if metered is not None and metered.stopped:
            pick = None
            verdict = (f"scoring was cut short ({metered.stopped}: the Claude API stopped answering); "
                       "the scores are partial, so nothing is proposed")
    elif not variants:
        verdict = "no usable variant came back"
    for v in variants:
        ctx.write(ctx.path(f"/{v['name']}.txt"), v["template"])
    lines = [f"# tune_plan_prompt {ctx.stem}", "", f"**Verdict:** {verdict}.", "",
             f"Template (unchanged): {tpath}", f"Train slice: {[c.get('id') for c in train]}",
             f"Held-out slice: {[c.get('id') for c in held]}", "", "| prompt | train | held-out |", "|---|---|---|"]
    fmt = (lambda x: "-" if x is None else f"{x:.0%}")
    for name, s in scores.items():
        lines.append(f"| {name} | {fmt(s['train'])} | {fmt(s['held'])} |")
    lines += ["", "## Variants"] + [f"- {v['name']}: {v['rationale']} (file {ctx.path('/' + v['name'] + '.txt')})"
                                    for v in variants]
    lines += ["", "## Refused variants", md_list(bad)]
    ctx.write(ctx.path(".md"), "\n".join(lines + _footer(ctx)) + "\n")
    return {"variants": len(variants), "pick": pick["name"] if pick else None, "scores": scores}


# ---------- 6. triage_logs ----------
TRIAGE_SCHEMA = obj({"healthy": BOOL, "findings": arr(obj({
    "severity": {"type": "string", "enum": ["high", "medium", "low"]}, "what": STR, "evidence": STR,
    "next_step": STR}))})


def tail(path: Path, n: int, max_chars: int) -> str:
    if not path.exists():
        return "(no file)"
    text = "\n".join(path.read_text(encoding="utf-8", errors="replace").splitlines()[-n:])
    return text[-max_chars:]


def csv_rows_for(path: Path, device: str, n: int, max_chars: int) -> str:
    if not path.exists():
        return "(no file)"
    lines_ = path.read_text(encoding="utf-8", errors="replace").splitlines()
    if not lines_:
        return "(empty)"
    rx = re.compile(rf"(?<![A-Za-z0-9]){re.escape(device)}(?![A-Za-z0-9])")
    rows = [ln for ln in lines_[1:] if rx.search(ln)][-n:]
    return ("\n".join([lines_[0]] + rows) if rows else "(no rows for this device)")[-max_chars:]


def devices_in(root: Path) -> list[str]:
    w = root / "workers"
    return sorted(p.name for p in w.iterdir() if p.is_dir()) if w.exists() else []


def triage_logs(ctx: Ctx, devices=None, root=None, tail_lines: int = 200, max_chars: int = 12000) -> dict:
    root = Path(root) if root else geeg_root()
    devs = device_ids([devices] if isinstance(devices, str) else devices or devices_in(root))
    system, user_t = prompt_parts("triage_logs")
    triage = ctx.role("log_triage")
    guard = heldout.Guard(EVALLOOP / "bank")       # guard 6: log lines naming a held-out or select case are dropped
    reqs = []
    for d in devs:
        prompt = fill(user_t, device=d,
                      phone_log=ctx.clean_lines(guard.scrub_lines(tail(root / "workers" / d / "phone.log", tail_lines,
                                                                       max_chars))),
                      crash=ctx.clean_lines(csv_rows_for(root / "crash_trace.csv", d, 50, max_chars // 3)),
                      heavy=ctx.clean_lines(csv_rows_for(root / "heavy_log.csv", d, 50, max_chars // 3)))
        reqs.append({"custom_id": re.sub(r"[^A-Za-z0-9_-]", "_", d)[:64], "_dev": d, "prompt": prompt,
                     "system": system, "model": triage["model"], "effort": triage["effort"], "max_tokens": 1200,
                     "json_schema": TRIAGE_SCHEMA})
    res = ctx.ask([{k: v for k, v in r.items() if not k.startswith("_")} for r in reqs]) if reqs else {}
    body, need = [], []
    rank = {"high": 0, "medium": 1, "low": 2}
    for r in reqs:
        j = (res.get(r["custom_id"]) or {}).get("json")
        body += ["", f"## {r['_dev']}"]
        if not isinstance(j, dict):
            body.append("- (no reply)")
            continue
        fs = sorted([f for f in as_list(j.get("findings")) if isinstance(f, dict)],
                    key=lambda f: rank.get(str(f.get("severity")), 3))
        if any(f.get("severity") in ("high", "medium") for f in fs) or j.get("healthy") is False:
            need.append(r["_dev"])
        body += [f"- [{f.get('severity')}] {f.get('what')} (evidence: {f.get('evidence')}) next: {f.get('next_step')}"
                 for f in fs] or ["- healthy, nothing found"]
    head = [f"# triage_logs {ctx.stem}", "",
            f"**Verdict:** {len(need)} of {len(reqs)} devices need a look" + (f": {', '.join(need)}." if need else "."),
            "", f"Logs read from {root} (scrubbed before sending; nothing on the devices was changed)."]
    ctx.write(ctx.path(".md"), "\n".join(head + body + _footer(ctx)) + "\n")
    return {"devices": len(reqs), "need_look": need}


# ---------- 7. review_diff ----------
REVIEW_SCHEMA = obj({"findings": arr(obj({"file": STR, "line": INT,
                                          "severity": {"type": "string", "enum": ["high", "medium", "low"]},
                                          "problem": STR, "test_idea": STR}))})
_RANGE = re.compile(r"^[\w./~^@{}-]+\.\.\.?[\w./~^@{}-]+$")


def git_diff(rng: str, path: str = "laptop/swarm", repo=None) -> str:
    if not _RANGE.match(rng or "") or rng.startswith("-"):
        raise DevTaskError(f"not a diff range: {rng!r} (want A..B)")
    p = subprocess.run(["git", "diff", rng, "--", path], cwd=str(repo or REPO), capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=60, creationflags=NO_WINDOW)
    if p.returncode != 0:
        raise DevTaskError(f"git diff failed: {p.stderr.strip()[:300]}")
    return p.stdout


def diff_parts(diff: str, max_chars: int) -> list[str]:
    files = re.split(r"(?m)^(?=diff --git )", diff or "")
    parts, cur = [], ""
    for f in (x for x in files if x.strip()):
        while len(f) > max_chars:                      # one huge file: cut it
            if cur:
                parts.append(cur)
                cur = ""
            parts.append(f[:max_chars])
            f = f[max_chars:]
        if len(cur) + len(f) > max_chars and cur:
            parts.append(cur)
            cur = ""
        cur += f
    if cur:
        parts.append(cur)
    return parts


def review_diff(ctx: Ctx, range: str = "HEAD~1..HEAD", diff: str | None = None, path: str = "laptop/swarm",
                max_chars: int = 40000, repo=None) -> dict:
    text = diff if diff is not None else git_diff(range, path, repo)
    parts = diff_parts(text, max_chars)
    system, user_t = prompt_parts("review_diff")
    reqs = [{"custom_id": f"part-{i + 1}", "model": SONNET, "effort": "medium", "max_tokens": 3000,
             "json_schema": REVIEW_SCHEMA, "system": system,
             "prompt": fill(user_t, range=range, part=i + 1, parts=len(parts), diff=ctx.clean_lines(p))}
            for i, p in enumerate(parts)]
    res = ctx.ask(reqs) if reqs else {}
    rank = {"high": 0, "medium": 1, "low": 2}
    found = [f for r in reqs for f in as_list(((res.get(r["custom_id"]) or {}).get("json") or {}).get("findings"))
             if isinstance(f, dict)]

    def _line(f):
        try:
            return int(f.get("line") or 0)
        except (TypeError, ValueError):
            return 0
    found.sort(key=lambda f: (rank.get(str(f.get("severity")), 3), str(f.get("file")), _line(f)))
    high = sum(1 for f in found if f.get("severity") == "high")
    lines = [f"# review_diff {ctx.stem}", "",
             f"**Verdict:** {len(found)} findings ({high} high) in `git diff {range} -- {path}`." if parts else
             f"**Verdict:** the diff `{range}` is empty.", "", "Read-only review: nothing was changed or posted.", ""]
    lines += [f"- [{f.get('severity')}] {f.get('file')}:{f.get('line')}: {f.get('problem')}\n  test idea: "
              f"{f.get('test_idea')}" for f in found] or ["- (none)"]
    ctx.write(ctx.path(".md"), "\n".join(lines + _footer(ctx)) + "\n")
    return {"parts": len(parts), "findings": len(found), "high": high}


# ---------- 8. device_notes ----------
NOTES_SCHEMA = obj({"summary": STR, "page_markdown": STR, "changes": arr(STR), "questions": arr(STR)})


def device_stats(device: str, runs_dir: Path, last_runs: int = 3) -> dict:
    runs = sorted((p for p in runs_dir.iterdir() if p.is_dir()), key=lambda p: p.name)[-last_runs * 4:] \
        if runs_dir.exists() else []
    per_run = {}
    for rd in runs:
        rows = [r for r in jsonl(rd / "results.jsonl") if device in (r.get("phone"), r.get("device"))]
        if not rows:
            continue
        ms = [r["ms"] for r in rows if isinstance(r.get("ms"), (int, float))]
        per_run[rd.name] = {"answers": len(rows), "pass": sum(1 for r in rows if r.get("fixed") == "pass"),
                            "fail": sum(1 for r in rows if r.get("fixed") == "fail"),
                            "open": sum(1 for r in rows if r.get("fixed") == "open"),
                            "errors": sum(1 for r in rows if r.get("error")),
                            "mean_ms": round(sum(ms) / len(ms)) if ms else None,
                            "models": sorted({str(r.get("model")) for r in rows if r.get("model")})}
    keep = sorted(per_run)[-last_runs:]
    return {k: per_run[k] for k in keep}


def device_notes(ctx: Ctx, devices=None, root=None, evalloop=None, docs=None, last_runs: int = 3,
                 tail_lines: int = 80, max_chars: int = 8000) -> dict:
    root = Path(root) if root else geeg_root()
    ev = Path(evalloop or EVALLOOP)
    docs_dir = Path(docs) if docs else REPO / "docs" / "devices"
    devs = device_ids([devices] if isinstance(devices, str) else list(devices or devices_in(root)))
    system, user_t = prompt_parts("device_notes")
    notes_role = ctx.role("log_triage")
    guard = heldout.Guard(ev / "bank")             # guard 6: log lines naming a held-out or select case are dropped
    reqs, stats = [], {}
    for d in devs:
        page = docs_dir / f"{d}.md"
        stats[d] = device_stats(d, ev / "runs", last_runs)
        current = page.read_text(encoding="utf-8")[:max_chars] if page.exists() else "(no page yet)"
        reqs.append({"custom_id": re.sub(r"[^A-Za-z0-9_-]", "_", d)[:64], "_dev": d, "model": notes_role["model"],
                     "effort": notes_role["effort"],
                     "max_tokens": 2000, "json_schema": NOTES_SCHEMA, "system": system,
                     "prompt": fill(user_t, device=d, current=ctx.clean_lines(current),
                                    stats=json.dumps(stats[d], indent=1, sort_keys=True) if stats[d] else "(no rows)",
                                    phone_log=ctx.clean_lines(guard.scrub_lines(
                                        tail(root / "workers" / d / "phone.log", tail_lines, max_chars))))})
    res = ctx.ask([{k: v for k, v in r.items() if not k.startswith("_")} for r in reqs]) if reqs else {}
    index = [f"# device_notes {ctx.stem}", "",
             f"**Verdict:** drafts for {len(reqs)} device page(s), for the manager to review; docs/devices is unchanged.", ""]
    for r in reqs:
        j = (res.get(r["custom_id"]) or {}).get("json") or {}
        d = r["_dev"]
        draft = [f"# DRAFT for docs/devices/{d}.md ({ctx.date}, {TAG}; review before copying)", "",
                 f"Summary: {j.get('summary', '(no reply)')}", "", "## Changes", md_list(as_list(j.get("changes"))), "",
                 "## Questions", md_list(as_list(j.get("questions"))), "", "## Proposed page", "",
                 str(j.get("page_markdown") or "")]
        p = ctx.write(ctx.path(f"/{d}.md"), "\n".join(draft) + "\n")
        index.append(f"- {d}: {j.get('summary', '(no reply)')} ({p})")
    ctx.write(ctx.path(".md"), "\n".join(index + _footer(ctx)) + "\n")
    return {"devices": len(reqs), "stats": stats}


# ---------- runner ----------
TASKS = {"grade_open": grade_open, "judge_agreement": judge_agreement, "diagnose_failures": diagnose_failures,
         "gen_cases": gen_cases, "tune_plan_prompt": tune_plan_prompt, "triage_logs": triage_logs,
         "review_diff": review_diff, "device_notes": device_notes}


def _is_budget(e: BaseException, api) -> bool:
    cls = getattr(api, "BudgetExhausted", None)
    return (isinstance(cls, type) and isinstance(e, cls)) or type(e).__name__ == "BudgetExhausted"


def _is_rate(e: BaseException, api) -> bool:
    cls = getattr(api, "RateLimited", None)
    return (isinstance(cls, type) and isinstance(e, cls)) or type(e).__name__ == "RateLimited"


def _safe(x):
    try:
        json.dumps(x)
        return x
    except (TypeError, ValueError):
        return repr(x)[:200]


def run(task: str, *, api=None, out=None, dry: bool = False, batch: bool = True, date: str | None = None,
        names=None, sleep=time.sleep, poll_s: float = 30.0, wait_s: float = 6 * 3600, roles_path=None,
        **args) -> dict:
    """Run one dev task. Returns {task, status, cost_usd, est_usd, tokens, model, output, result|error}.
    status: ok | refused | pending | credit_out | rate_limited | error (an error is re-raised after logging).
    credit_out: claudeapi raised BudgetExhausted (credit or its ledger cap) or its ledger is unusable;
    rate_limited: RateLimited after claudeapi's own retries (try again later)."""
    if task not in TASKS:
        raise ValueError(f"unknown task {task!r}; one of {sorted(TASKS)}")
    if dry:
        from .fakeclaude import FakeClaudeApi
        api = FakeClaudeApi()
    else:
        api = load_api(api)
    out_root = Path(out) if out else default_out()
    guard_path(out_root / "devtasks_history.jsonl")
    ctx = Ctx(task, api, out_root=out_root, dry=dry, batch=batch,
              date=date or time.strftime("%Y-%m-%d"), names=deny_names() if names is None else names,
              sleep=sleep, poll_s=poll_s, wait_s=wait_s, roles_path=roles_path)
    summary = {"task": task, "status": "ok"}
    err = None
    try:
        summary["result"] = TASKS[task](ctx, **args)
    except PrivacyRefused as e:
        summary.update(status="refused", error=str(e))
    except BatchPending as e:
        summary.update(status="pending", error=str(e))
    except ApiUnusable as e:
        summary.update(status="credit_out", error=str(e)[:300])
    except Exception as e:                              # noqa: BLE001
        if _is_budget(e, api):
            summary.update(status="credit_out", error=str(e)[:300])
        elif _is_rate(e, api):
            summary.update(status="rate_limited", error=str(e)[:300])
        else:
            summary.update(status="error", error=f"{type(e).__name__}: {e}"[:300])
            err = e
    summary.update(cost_usd=0.0 if dry else round(ctx.spent, 6), est_usd=round(ctx.est_sent, 6),
                   tokens=dict(ctx.tokens), model=sorted(ctx.models), output=list(ctx.outputs), dry=dry,
                   failed=len(ctx.failed), refused=len(ctx.refused))
    hist = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "task": task, "status": summary["status"],
            "cost_usd": summary["cost_usd"], "est_usd": summary["est_usd"], "tokens": summary["tokens"],
            "model": summary["model"], "output": summary["output"], "dry": dry,
            "args": {k: _safe(v) for k, v in args.items() if not callable(v)}}
    if summary.get("error"):
        hist["error"] = summary["error"]
    out_root.mkdir(parents=True, exist_ok=True)
    with (out_root / "devtasks_history.jsonl").open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(hist, ensure_ascii=False, sort_keys=True) + "\n")
    if err is not None:
        raise err
    return summary


QUEUE_DONE = {"ok": "done", "refused": "refused", "error": "failed"}
QUEUE_HOLD = ("credit_out", "rate_limited")       # the item stays pending and the queue stops: try again later


def _write_queue(path: Path, items: list) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text("".join((x["_raw"] if "_raw" in x else json.dumps(x, ensure_ascii=False, sort_keys=True)) + "\n"
                           for x in items), encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def run_queue(path, **common) -> list[dict]:
    """Process the pending items of a queue file in order: {"task", "args": {...}, "status"?}.
    Each becomes done / refused / failed with its result; a batch still running stays pending; credit_out
    (BudgetExhausted) or rate_limited stops the queue with the item left pending."""
    p = Path(path)
    items = []
    for raw in p.read_text(encoding="utf-8").splitlines() if p.exists() else []:
        if not raw.strip():
            continue
        try:
            x = json.loads(raw)
            items.append(x if isinstance(x, dict) else {"_raw": raw})
        except ValueError:
            items.append({"_raw": raw})
    out = []
    for it in items:
        if "_raw" in it or it.get("status", "pending") != "pending":
            continue
        kw = dict(common)
        try:
            s = run(it.get("task", ""), **kw, **(it.get("args") or {}))
        except Exception as e:                          # noqa: BLE001 - one broken item never stops the queue
            s = {"task": it.get("task"), "status": "error", "error": f"{type(e).__name__}: {e}"[:300],
                 "cost_usd": 0.0, "output": []}
        out.append(s)
        it["result"] = {k: s.get(k) for k in ("status", "cost_usd", "output", "error") if s.get(k) is not None}
        if s["status"] in QUEUE_DONE:
            it["status"] = QUEUE_DONE[s["status"]]
            it["done_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        _write_queue(p, items)
        if s["status"] in QUEUE_HOLD:
            break
    return out


def _value(v: str):
    try:
        return json.loads(v)
    except ValueError:
        return v


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m split.devtasks",
                                 description="Built-in Claude dev tasks: proposals only, privacy-screened, metered.")
    ap.add_argument("task", nargs="?", choices=sorted(TASKS))
    ap.add_argument("--dry", action="store_true", help="fake replies, no key, no network")
    ap.add_argument("--roles", default=None, help=r"role overrides (default C:\Geeg\split\roles.json)")
    ap.add_argument("--out", default=None, help=f"output root (default {default_out()})")
    ap.add_argument("--queue", default=None, help="process the pending items of this queue.jsonl")
    ap.add_argument("--no-batch", action="store_true", help="send at once instead of through Message Batches")
    ap.add_argument("--arg", action="append", default=[], metavar="KEY=VALUE", help="task argument (JSON or text)")
    for flag in ("run", "results", "verdicts", "area", "range", "profile"):
        ap.add_argument(f"--{flag}")
    ap.add_argument("--n", type=int)
    ap.add_argument("--k", type=int)
    ap.add_argument("--device", action="append", dest="devices")
    a = ap.parse_args(argv)
    common = {"out": a.out, "dry": a.dry, "batch": not a.no_batch, "roles_path": a.roles}
    if a.queue:
        res = run_queue(a.queue, **common)
        print(json.dumps([{k: s.get(k) for k in ("task", "status", "cost_usd", "output", "error")} for s in res],
                         indent=1))
        return 0 if all(s["status"] in ("ok", "pending") for s in res) else 1
    if not a.task:
        ap.error("give a task or --queue")
    args = {}
    for kv in a.arg:
        k, sep, v = kv.partition("=")
        if not sep:
            ap.error(f"--arg wants KEY=VALUE, got {kv!r}")
        args[k.strip()] = _value(v)
    for flag in ("run", "results", "verdicts", "area", "range", "profile", "n", "k", "devices"):
        if getattr(a, flag) is not None:
            args[flag] = getattr(a, flag)
    try:
        s = run(a.task, **common, **args)
    except NoClaudeApi as e:
        print(f"devtasks: {e}", file=sys.stderr)
        return 2
    except DevTaskError as e:                           # logged in devtasks_history.jsonl already
        print(f"devtasks: {a.task}: {e}", file=sys.stderr)
        return 1
    print(json.dumps({k: s.get(k) for k in ("task", "status", "cost_usd", "est_usd", "model", "output", "error")},
                     indent=1))
    return 0 if s["status"] in ("ok", "pending") else 1


if __name__ == "__main__":
    sys.exit(main())
