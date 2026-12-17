"""Swarm split: the closed, always-on test loop (cfg, Dec 16: "press play and stop, picks up after crashes, reports
to Discord, never needs cfg"). docs/CLAUDE_DEV_AGENT.md, section "Always-on loop".

    Control(root=None): play(by) / stop(by) / pause(by, reason) / state() -> dict    (the app and Discord use this)
    run(root=None, *, once=False, api=None, clock=time) -> int                        (the hidden service)
    main(argv=None): python -m split.autoloop play|stop|pause|status|run [--once]|watchdog

One service per laptop (a pid lock file plus a localhost port bind on 8775; a second copy exits 0). Every turn it
beats its heartbeat into control.json, reads the inbox (root/inbox/*.json, written by the Discord bridge), and,
while the state is "playing", runs one batch cycle:

    1. plan: the next_batch_planner role (Fable 5.2) reads the last batch, the history and the failure list and
       returns JSON (focus areas, case ids to rerun, new case ideas, subject models, prompt changes, needs-yes
       items). It is checked against the schema and the bank's rules. The case_writer role writes the new cases
       into root/cases/proposed/<batch>.jsonl; they run in the loop as "trial" cases only (the bank and every
       locked target stay untouched). Prompt changes are proposals (root/proposals/), never applied.
    2. run: every case of the batch in arms A-D through splitarms.run_arms on one subject profile (the subject
       rotation of split/models.py). Live phones only when settings allow devices, the coordinator answers and
       heavy.lock holds no laptop GPU work; the phones' own power gate (waves: 3 at a time, 20 s apart) stays in
       charge inside splitrun. Otherwise API stand-ins, and those rows are marked simulated.
    3. grade: code checks first (splitarms.grade); open answers go to the judges like evalgrade.py (models from
       models.ROLES): cheap_judge for routine rows, safety_judge for must and safety, top_judge for top rubrics
       and levels 4-5, and a cheap 2 or null plus a 1-in-10 audit are judged again by top_judge.
    4. report in cfg's layout to root/reports/report-<batch>.md and the Discord outbox (C:\\Geeg\\discord\\outbox,
       env GEEG_DISCORD_OUTBOX), scrubbed (no answers or case text; emails, phone numbers, addresses and deny-list
       names become slots). Short progress lines stay in root/devlog/ (only full batch reports go to Discord).
    5. cfg-yes queue: anything needing cfg's yes (model swap on a device, locked target change, merge to main,
       downloads, bank additions, prompt changes) goes to root/cfg_yes.jsonl with an id and is
       listed in the batch report and root/for_cfg.md (asked in the project chat). The loop never waits for an answer.

The limit ladder (settings "ladder": {"on": true, "models": [...], "areas": [...]}, off by default; split/ladder.py,
design 6.6): every batch is then a ladder batch (with the rotating pool on too, ladder and pool batches take
turns). No planner: for each unfinished (model, area), one bank case at the
pair's current level (never held-out; the bank plus <bank>/worker/ladder.jsonl), run in one arm only on that
model's subject profile (or the device profile when devices are on): arm B (L1 = the subject model itself) without
devices, arm A (the phone) on devices, unless the "arm" setting says otherwise; graded as usual, fed into
root/ladder.json; the report gets a "## Limits" table, and a plain "needs a bigger brain" line when the N30 model
("n30_model") tops out below "main_chat_needs" {area: level}.

The command goals (settings "commands_run": true, off by default; docs/COMMANDS.md section 17): the inbox command
{"cmd": "run", "set": "commands"}, or a steer that only says "run commands", makes the next batch a commands batch:
every case of evalloop/bank/commands.jsonl in "commands_arms" (default "AB"), on the subject's API stand-in, never
the phones. Code grades them first (splitarms.grade_why); the judge only gets what code cannot decide.

The rotating pool (settings "rotating_pool": true, off by default; split/taskpool.py, docs/COMMANDS.md section 19):
every batch then draws its requests from the day's seeded subset of the task-request pool (the bank's train cases
plus generated made-up requests), case order and arm order shuffled by a logged seed, always on the API stand-ins
(never the phones: the pool holds command goals too). Open steering reruns still go first. After the batch, code
counts passes per area and level and one cheap call (role pool_reassess, Haiku 5.5) reassesses the pool for the next
day; its tokens are in the report's "Tokens and $" section. Inbox {"cmd": "pool", "do": "today" | "reassess"}.

Held-out cases (split/heldout.py: split or set heldout/final, a held_out flag, an id in <bank>/worker/heldout.ids or
final.ids, or in evalloop's frozen heldout.json) are never drawn: not by normal batches (rotation, focus, planner and
steered reruns, steered trials, planner inputs) and not by the ladder.

Crash resume: root/checkpoint.json is written after every case (batch id, case index, rows so far, tries); on
start an unfinished batch goes on from there, finished cases are skipped, and an arm whose split job left a
job.jsonl is finished with splitrun.resume. A case that crashed the process twice is skipped as an error.

Money: no caps of ours. claudeapi's BudgetExhausted (credit or its ledger cap) switches the rest of the day to the
free Groq-only profile (arms A, B, D) with one outbox line; if nothing free can run either, the loop pauses itself
with the reason and plays again the next day. The stop file root/loop.stop stays: Control.stop() writes it and a
running batch stops at the next safe point (between arms or cases); play() removes it.

Logs: root/logs/autoloop.log, one line per event: "HH:MM:SS LEVEL source event k=v". An exception inside a cycle
is logged and the loop goes on after a backoff; it never dies on one bad case. Standard library only. The Claude
key is read only by claudeapi; nothing here calls the laptop 9B model directly, touches l1.off, or uses adb.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

from . import devloop, devtasks, heldout, intake, ladder, models, phonereply, splitarms, splitlog, splitrun, taskpool

TAG = devloop.TAG                       # "split-loop": every Claude call of the loop is metered under it
PORT = 8775
SOURCE = "autoloop"
STATES = ("playing", "stopped", "paused")
MAX_TRIES = 2                           # a case that was started this often without finishing is skipped
START_GRACE_S = 90.0      # a loop copy younger than this is starting up, never killed
STALE_HEARTBEAT_S = 180                 # the watchdog restarts a playing loop whose heartbeat is older
STALL_S = 1800                          # the heartbeat thread stops beating when the main loop made no progress
# design step 1: library_add (a model or tool into the library), fine_tune (a training run), device_root (anything
# needing root on a phone) are cfg's to decide too
YES_KINDS = ("model_swap", "locked_target", "merge_main", "download", "bank_add", "prompt_change", "library_add",
             "fine_tune", "device_root", "other")
# cfg Dec 16 19:56Z: "Slow cheap runs, real limits later": one batch an hour during the bake-off (settings.json overrides).
SETTINGS = {"cases_per_batch": 4, "arms": "ABCD", "sleep_s": 3600.0, "idle_s": 5.0, "budget_s": 300.0, "rpm": 9.0,
            "with_devices": False, "device_profile": "local_live_api_plan", "dry": False, "max_new_cases": 3,
            "max_reruns": 3, "backoff_s": 30.0, "backoff_max_s": 900.0, "rate_backoff_s": 900.0,
            # the judges are Fable 5.2 / Opus 5.5, thinking always on: thinking counts in max_tokens, so 400 cut the
            # JSON verdict of long answers ("no verdict"); a verdict that still can't be read is asked once more
            "judge_max_tokens": 2000, "judge_retry_tokens": 6000, "plan_max_tokens": 3000, "coordinator_port": 8771,
            # every arm gets what a case takes for granted on the phone (split/casectx.py; a bug fix, so on)
            "case_context": True,
            # the limit ladder (design 6.6), a switch, off by default: when on, every batch is a ladder batch
            "ladder": dict(ladder.DEFAULTS), "main_chat_needs": {}, "n30_model": None,
            # the command goals run (evalloop/bank/commands.jsonl): a switch, off by default. When on, the inbox
            # command {"cmd": "run", "set": "commands"} (or a steer that says "run commands") makes the next batch
            # run every command-goal case in commands_arms only (not split work), on API stand-ins, never the phones
            "commands_run": False, "commands_arms": "AB",
            # the rotating task-request pool (split/taskpool.py), a switch, off by default. When on, every batch
            # that is not a commands or ladder batch draws from the day's subset of the pool, on API stand-ins only;
            # pool_reassess_model false keeps the reassess code-only (no tokens at all)
            "rotating_pool": False, "pool_day_size": 24, "pool_no_repeat_days": 7, "pool_max_new": 3,
            "pool_reassess_model": True}
COMMANDS_AREA = "commands"
_RUN_COMMANDS = re.compile(r"^\W*(please\W+)?(run|test|start)?\W*(the\W+)?commands?(\W+(set|goals|tests?|now))*\W*$", re.I)
_POOL_WORDS = re.compile(r"^\W*((show\W+)?(today'?s|todays)\W+pool|pool\W+today|reassess(\W+the)?\W+pool(\W+now)?|"
                        r"reassess\W+now)\W*$", re.I)
NO_WINDOW = 0x08000000 if os.name == "nt" else 0          # CREATE_NO_WINDOW
DETACHED = 0x00000008 if os.name == "nt" else 0           # DETACHED_PROCESS
BREAKAWAY = 0x01000000 if os.name == "nt" else 0          # CREATE_BREAKAWAY_FROM_JOB
TASK_NAME = "Geeg Split Loop"


# ---------- paths ----------
def _no_drive_path_here(p: Path) -> Path:
    """A Windows drive path (C:\\...) on another OS would become a folder literally named "C:\\..." in the working
    directory (in the repo, in tests): refuse it instead."""
    if os.name != "nt" and re.match(r"^[A-Za-z]:[\\/]", str(p)):
        raise RuntimeError(f"autoloop: {p} is a Windows path; set GEEG_SPLIT_ROOT / GEEG_DISCORD_OUTBOX here")
    return p


def default_root() -> Path:
    return Path(os.environ.get("GEEG_SPLIT_ROOT") or r"C:\Geeg\split")


def outbox_dir() -> Path:
    return Path(os.environ.get("GEEG_DISCORD_OUTBOX") or r"C:\Geeg\discord\outbox")


ROOT = default_root()


def _port() -> int | None:
    v = os.environ.get("GEEG_SPLITLOOP_PORT")
    if v is None:
        return PORT
    return None if v.strip().lower() in ("", "0", "off", "none") else int(v)


def atomic_write(path, text: str) -> Path:
    """Write via a temp file and os.replace, so a reader (the app, the bridge, a crash) never sees half a file."""
    p = _no_drive_path_here(Path(path))
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    for i in range(20):
        try:
            os.replace(tmp, p)
            return p
        except PermissionError:                         # Windows: a reader has the file open for a moment
            time.sleep(0.05 * (i + 1))
    os.replace(tmp, p)
    return p


def write_json(path, d) -> Path:
    return atomic_write(path, json.dumps(d, indent=1, ensure_ascii=False, default=str) + "\n")


def read_json(path, default=None):
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default
    return d


def read_jsonl(path) -> list[dict]:
    out = []
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for line in lines:
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if isinstance(d, dict):
            out.append(d)
    return out


def append_jsonl(path, d: dict) -> None:
    p = _no_drive_path_here(Path(path))
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(d, ensure_ascii=False, default=str) + "\n")


@contextlib.contextmanager
def file_lock(path, timeout_s: float = 5.0, stale_s: float = 10.0):
    """A tiny cross-process lock (O_EXCL file) around control.json's read-modify-write. A lock older than
    stale_s (a crash mid-write) is taken over; past timeout_s the write goes ahead anyway (never blocks the loop)."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    t0, fd = time.time(), None
    while True:
        try:
            fd = os.open(str(p), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except FileExistsError:
            try:
                if time.time() - p.stat().st_mtime > stale_s:
                    p.unlink()
                    continue
            except OSError:
                continue
            if time.time() - t0 > timeout_s:
                break
            time.sleep(0.02)
        except OSError:
            break
    try:
        yield
    finally:
        if fd is not None:
            os.close(fd)
            with contextlib.suppress(OSError):
                p.unlink()


# ---------- log ----------
_ODD = re.compile(r"[^\x20-\x7e]")


def _fmt(v) -> str:
    s = _ODD.sub("?", str(v))[:300]
    return f'"{s}"' if (" " in s or "=" in s or not s) else s


class Log:
    """root/logs/autoloop.log: "HH:MM:SS LEVEL source event k=v" (ASCII only, so no emojis), rolled at 5 MB."""

    def __init__(self, root: Path, clock=time, echo=None):
        self.path = Path(root) / "logs" / "autoloop.log"
        self.clock, self.echo = clock, echo

    def __call__(self, level: str, event: str, source: str = SOURCE, **kw) -> str:
        t = time.strftime("%H:%M:%S", time.localtime(self.clock.time()))
        line = f"{t} {level.upper()} {source} {event}" + "".join(f" {k}={_fmt(v)}" for k, v in kw.items())
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path.exists() and self.path.stat().st_size > 5_000_000:
                os.replace(self.path, self.path.with_suffix(".log.1"))
            with self.path.open("a", encoding="utf-8", newline="\n") as fh:
                fh.write(line + "\n")
        except OSError:
            pass
        if self.echo:
            self.echo(line)
        return line


# ---------- privacy for anything that leaves for Discord ----------
def scrub(text: str, names=None) -> str:
    """Emails, phone numbers, street addresses and deny-list names become slots (P_1 ...), as in split's intake.
    The loop's reports carry only ids, areas, counts and money, so this is the last check, not the only one."""
    if names is None:
        names = devtasks.deny_names()
    return intake.scrub(str(text or ""), tuple(names))[0]


# ---------- control (the app's and Discord's side) ----------
def _day(t: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(t))


def _iso(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(t))


def _next_midnight(t: float) -> float:
    lt = time.localtime(t)
    return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday + 1, 0, 0, 5, 0, 0, -1))


class Control:
    """The loop's switch: root/control.json (atomic). play / stop / pause change the state; the service reads it
    every turn. stop() also writes root/loop.stop, so a batch in flight stops at the next safe point."""

    def __init__(self, root=None, clock=time):
        self.root = _no_drive_path_here(Path(root) if root else default_root())
        self.clock = clock
        self.path = self.root / "control.json"
        self.stop_file = self.root / "loop.stop"
        self._lock = self.root / ".control.lock"

    def _read(self) -> dict:
        d = read_json(self.path, {})
        d = d if isinstance(d, dict) else {}
        base = {"state": "stopped", "since": None, "by": None, "reason": "", "heartbeat": None, "pid": None,
                "batch": None, "last_report": None, "spent_usd": 0.0}
        base.update(d)
        if base["state"] not in STATES:
            base["state"] = "stopped"
        return base

    def update(self, **kw) -> dict:
        with file_lock(self._lock):
            d = self._read()
            d.update(kw)
            write_json(self.path, d)
        return d

    def _set(self, state: str, by: str, reason: str = "", **extra) -> dict:
        return self.update(state=state, since=round(self.clock.time(), 3), by=str(by or "?")[:40], reason=reason,
                           **extra)

    def play(self, by: str = "app") -> dict:
        with contextlib.suppress(OSError):
            self.stop_file.unlink()
        return self._set("playing", by, "", resume_after=None)

    def stop(self, by: str = "app") -> dict:
        self.root.mkdir(parents=True, exist_ok=True)
        atomic_write(self.stop_file, f"stopped by {by} at {_iso(self.clock.time())}\n")
        return self._set("stopped", by, "", resume_after=None)

    def pause(self, by: str = "app", reason: str = "", resume_after: float | None = None) -> dict:
        return self._set("paused", by, str(reason or "")[:300], resume_after=resume_after)

    def beat(self, **kw) -> dict:
        return self.update(heartbeat=round(self.clock.time(), 3), **kw)

    def state(self) -> dict:
        d = self._read()
        d["queue"] = len(CfgYes(self.root).open_items())
        return d


# ---------- the cfg-yes queue ----------
class CfgYes:
    """root/cfg_yes.jsonl: {"id", "kind", "what", "why", "batch", "at", "status": "open"} lines, then answer lines
    {"id", "status": "yes"|"no", "by", "at"}. The latest status of an id wins. The loop never waits on it."""

    def __init__(self, root, post=None, clock=time):
        self.path = Path(root) / "cfg_yes.jsonl"
        self.post, self.clock = post, clock

    def items(self) -> dict:
        out: dict = {}
        for d in read_jsonl(self.path):
            i = d.get("id")
            if not i:
                continue
            if "kind" in d:
                out[i] = dict(d)
            elif i in out:
                out[i].update({k: d[k] for k in ("status", "by", "answered_at") if k in d})
        return out

    def open_items(self) -> list[dict]:
        return [d for d in self.items().values() if d.get("status") == "open"]

    def add(self, kind: str, what: str, why: str = "", batch: str | None = None) -> str | None:
        """Queue one item and post it once to the outbox. The same open (kind, what) is not queued twice."""
        kind = kind if kind in YES_KINDS else "other"
        what, why = scrub(str(what or "").strip())[:400], scrub(str(why or "").strip())[:400]
        if not what:
            return None
        items = self.items()
        if any(d.get("kind") == kind and d.get("what") == what and d.get("status") == "open" for d in items.values()):
            return None
        iid = f"y{len(items) + 1:04d}"
        append_jsonl(self.path, {"id": iid, "kind": kind, "what": what, "why": why, "batch": batch,
                                 "at": _iso(self.clock.time()), "status": "open"})
        # cfg's rule (Dec 16 19:46Z): no single request posts in Discord. Open items are listed inside the batch report
        # and in root/for_cfg.md, which is relayed to cfg in the project chat.
        self.write_for_cfg()
        return iid

    def write_for_cfg(self) -> None:
        open_ = self.open_items()
        lines = ["# Questions for cfg from the split test loop", "",
                 "Asked in the project chat, never in Discord. The loop keeps going without the answers.", ""]
        lines += [f"- {d['id']} ({d['kind'].replace('_', ' ')}): {d['what']}" + (f" Why: {d['why']}" if d.get('why') else "")
                  for d in open_] or ["- None open."]
        try:
            atomic_write(self.path.parent / "for_cfg.md", "\n".join(lines) + "\n")
        except (OSError, RuntimeError):
            pass

    def answer(self, iid: str, yes: bool, by: str = "discord") -> bool:
        if iid not in self.items():
            return False
        append_jsonl(self.path, {"id": iid, "status": "yes" if yes else "no", "by": str(by)[:40],
                                 "answered_at": _iso(self.clock.time())})
        self.write_for_cfg()
        return True


# ---------- cfg's steering for the next batch ----------
STEER_FILE = "steer.jsonl"


def add_steer(root, *, by: str = "app", focus=None, text: str = "", rerun=None, trials: str | None = None,
              clock=time) -> dict | None:
    """Append one steering note to root/steer.jsonl: {"id", "at", "by", "focus", "text", "rerun", "trials"}.
    The next batch reads every note not yet used, then marks it used, so each one is applied once. focus: area
    names; rerun: case ids; trials: the name of a file in root/cases/proposed whose cases run as trial cases."""
    root = Path(root)
    focus = [str(a)[:40] for a in (focus if isinstance(focus, (list, tuple)) else [focus] if focus else [])][:3]
    rerun = [str(i)[:80] for i in (rerun if isinstance(rerun, (list, tuple)) else [])][:8]
    trials = Path(str(trials)).name[:120] if trials else None
    text = scrub(str(text or "").strip())[:600]
    if not (focus or rerun or trials or text):
        return None
    root.mkdir(parents=True, exist_ok=True)
    with file_lock(root / ".steer.lock"):
        n = sum(1 for d in read_jsonl(root / STEER_FILE) if "at" in d)
        d = {"id": f"s{n + 1:04d}", "at": _iso(clock.time()), "by": re.sub(r"[^\w.-]+", "_", str(by))[:32] or "app",
             "focus": focus, "text": text, "rerun": rerun, "trials": trials}
        append_jsonl(root / STEER_FILE, d)
    return d


def is_split_only(c: dict) -> bool:
    """A command-goal case: only the commands batch runs it (API stand-ins, never the phones)."""
    return bool(c.get("split_only")) or c.get("area") in devtasks.SPLIT_AREAS


def batch_areas() -> tuple:
    """The areas an ordinary batch plans, focuses and writes trial cases for: devtasks._areas() without the
    split-only ones ("commands" runs only as its own batch, by the run command)."""
    return tuple(a for a in devtasks._areas() if a not in devtasks.SPLIT_AREAS)


def steer_is_commands(d: dict) -> bool:
    """A steer that only asks for the command goals: focus ["commands"] and nothing else, or text such as "run
    commands" / "commands" (the same word cfg would type in Discord)."""
    focus = d.get("focus")
    focus = [str(a).strip().lower() for a in (focus if isinstance(focus, (list, tuple)) else [focus] if focus else [])]
    text = str(d.get("text") or "").strip()
    if d.get("rerun") or d.get("trials"):
        return False
    if focus and focus != [COMMANDS_AREA]:
        return False
    return bool(_RUN_COMMANDS.match(text)) if text else focus == [COMMANDS_AREA]


def steers(root) -> list[dict]:
    """Every steering note with its latest state ("used_by" set once a batch took it)."""
    out: dict = {}
    for d in read_jsonl(Path(root) / STEER_FILE):
        i = d.get("id")
        if not i:
            continue
        if "at" in d:
            out[i] = dict(d)
        elif i in out:
            out[i].update({k: d[k] for k in ("used_by", "used_at") if k in d})
    return list(out.values())


def open_steers(root) -> list[dict]:
    return [d for d in steers(root) if not d.get("used_by")]


def mark_steers_used(root, ids, batch: str, clock=time) -> None:
    for i in ids:
        append_jsonl(Path(root) / STEER_FILE, {"id": i, "used_by": batch, "used_at": _iso(clock.time())})


# ---------- single instance ----------
def pid_alive(pid) -> bool:
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":                                 # os.kill(pid, 0) would terminate the process on Windows
        import ctypes
        k = ctypes.windll.kernel32                      # type: ignore[attr-defined]
        h = k.OpenProcess(0x1000, False, pid)           # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = k.GetExitCodeProcess(h, ctypes.byref(code))
        k.CloseHandle(h)
        return bool(ok) and code.value == 259           # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def proc_identity(pid) -> dict:
    """What can be learned about a live pid without a console: {"start": creation time (a number that is the same
    every time it is read for one process, None when unknown), "image": exe path, "cmd": command line}."""
    out: dict = {"start": None, "image": None, "cmd": None}
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return out
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes
            k = ctypes.windll.kernel32                  # type: ignore[attr-defined]
            h = k.OpenProcess(0x1000, False, pid)       # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                return out
            try:
                ft = [wintypes.FILETIME() for _ in range(4)]
                if k.GetProcessTimes(h, *(ctypes.byref(f) for f in ft)):
                    out["start"] = float((ft[0].dwHighDateTime << 32) | ft[0].dwLowDateTime)
                buf = ctypes.create_unicode_buffer(1024)
                n = wintypes.DWORD(1024)
                if k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
                    out["image"] = buf.value
            finally:
                k.CloseHandle(h)
        except Exception:                               # noqa: BLE001 - unknown stays None
            pass
        return out
    with contextlib.suppress(OSError, ValueError, IndexError):
        stat = Path(f"/proc/{pid}/stat").read_text()
        out["start"] = float(stat.rsplit(")", 1)[1].split()[19])      # field 22: starttime in clock ticks
    with contextlib.suppress(OSError):
        out["cmd"] = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
    with contextlib.suppress(OSError):
        out["image"] = os.readlink(f"/proc/{pid}/exe")
    return out


def is_loop_process(pid, lock: dict | None = None) -> bool:
    """True only when pid is provably this loop: its creation time matches the one saved in loop.lock, or (no saved
    time) its image is a Python and its command line, when readable, names the split loop. Unknown -> False, so the
    watchdog never kills a process it cannot identify (a reused pid after a reboot, the app, llama-server...)."""
    if not pid or not pid_alive(pid):
        return False
    ident = proc_identity(pid)
    saved = (lock or {}).get("start") if isinstance(lock, dict) else None
    if saved is not None and ident.get("start") is not None:
        return abs(float(saved) - float(ident["start"])) < 1.0
    if saved is not None:                               # a saved time we cannot compare: not provable
        return False
    image = str(ident.get("image") or "").lower()
    cmd = str(ident.get("cmd") or "").lower()
    if not image or "python" not in Path(image).name:
        return False
    return bool(cmd) and any(k in cmd for k in ("splitloop", "split.autoloop", "autoloop"))


def port_held(port) -> bool:
    """True when something holds the loop's guard port (the Instance bind), i.e. a loop copy is still running."""
    if not port:
        return False
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        s.bind(("127.0.0.1", int(port)))
        return False
    except OSError:
        return True
    finally:
        s.close()


class Instance:
    """One service at a time: a bind on 127.0.0.1:<port> (freed by the OS when the process dies, so a crash leaves
    no stale guard) plus root/loop.lock with the pid (for the watchdog and when no port is used)."""

    def __init__(self, root, port: int | None = PORT, clock=time):
        self.root, self.port, self.clock = Path(root), port, clock
        self.lock = self.root / "loop.lock"
        self.sock = None

    def acquire(self) -> bool:
        if self.port:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            try:
                s.bind(("127.0.0.1", int(self.port)))
                s.listen(1)
            except OSError:
                s.close()
                return False
            self.sock = s
        else:
            d = read_json(self.lock, {}) or {}
            if isinstance(d, dict) and d.get("pid") not in (None, os.getpid()) and pid_alive(d.get("pid")):
                return False
        write_json(self.lock, {"pid": os.getpid(), "port": self.port, "at": _iso(self.clock.time()),
                               "at_s": round(self.clock.time(), 3), "start": proc_identity(os.getpid()).get("start")})
        return True

    def release(self) -> None:
        if self.sock is not None:
            with contextlib.suppress(OSError):
                self.sock.close()
            self.sock = None
        d = read_json(self.lock, {}) or {}
        if isinstance(d, dict) and d.get("pid") == os.getpid():
            with contextlib.suppress(OSError):
                self.lock.unlink()


# ---------- planning ----------
STR, INT = devtasks.STR, devtasks.INT
PLAN_SCHEMA = devtasks.obj({
    "focus_areas": devtasks.arr(STR),
    "rerun_case_ids": devtasks.arr(STR),
    "new_cases": devtasks.arr(devtasks.obj({"area": STR, "level": INT, "idea": STR})),
    "subject_models": devtasks.arr(STR),
    "prompt_changes": devtasks.arr(devtasks.obj({"target": STR, "change": STR, "why": STR})),
    "needs_yes": devtasks.arr(devtasks.obj({"kind": STR, "what": STR, "why": STR})),
    "notes": STR})

PLANNER_SYSTEM = """You are the NEXT BATCH PLANNER for Geeg's split test loop. Geeg splits hard requests into steps
for small phone models and a laptop model; the loop measures four arms (A one small worker alone, B the laptop
model alone, C a strong planner plans and the small models do the steps, D the laptop plans) on made-up cases.
All data is made up. You see the last batch, the history and the failure list, and you choose the next batch.
cfg_steering holds cfg's own notes for this batch (focus areas, what to look at, cases to rerun): follow them first.
Rules:
- focus_areas: names from the area list only, at most 3, where more runs will tell the most (weak or disagreeing).
- rerun_case_ids: ids from the given list only (failed or flaky cases worth another look), at most 4.
- new_cases: at most 3 IDEAS for new made-up level 4-5 cases (area, level 4 or 5, one-line idea). Another model
  writes them; they run only as trial cases and enter the bank only with cfg's yes. No real people, no personal
  data, no contact details.
- subject_models: model ids from the subject list only, best first.
- prompt_changes: proposals only (target file, the change, why); nothing is applied without cfg's yes.
- needs_yes: anything only cfg may decide (kind one of model_swap, locked_target, merge_main, download,
  library_add, fine_tune, device_root, other).
  Never ask to add cases to the bank: the loop asks that itself, with the real counts from the files.
- notes: one short plain sentence.
Reply with the JSON object only."""

WRITER_SYSTEM = """You are the CASE WRITER for Geeg's test bank. Write made-up test cases from the ideas given.
Each case: "say" (the request, one message, wide enough to need two or more parts), "ideal" (a short ideal answer),
"level" (4 or 5), "tag" (one fail tag from: $tags), "expect" (all/any/none strings a correct answer would or would
not contain; keep them robust), and "tests" (Python asserts when the case asks for code, else "").
Never use real people, real contact details or anything personal. Reply with the JSON object only."""


def code_plan(history: list[dict], areas, subjects, n_batches: int, case_ids=None) -> dict:
    """The plan without a model (no API, or the credit is out): weakest areas first, last batch's failures again
    (only ids in case_ids when given: a command-goal failure is never rerun in an ordinary batch), the next
    subject in the rotation."""
    rates: dict = {}
    for h in history[-10:]:
        for a, s in (h.get("by_area") or {}).items():
            t = rates.setdefault(a, [0, 0])
            t[0] += int(s.get("n") or 0)
            t[1] += int(s.get("passes") or 0)
    ranked = sorted(areas, key=lambda a: ((rates[a][1] / rates[a][0]) if rates.get(a) and rates[a][0] else 0.5, a))
    last = history[-1] if history else {}
    failed = [i for i in last.get("failed_cases") or [] if case_ids is None or i in case_ids]
    return {"focus_areas": [a for a in ranked[:2]], "rerun_case_ids": failed[:3],
            "new_cases": [], "subject_models": [subjects[n_batches % len(subjects)]] if subjects else [],
            "prompt_changes": [], "needs_yes": [], "notes": "planned by rotation (no planner call)"}


def validate_plan(raw, *, areas, case_ids, subjects, max_new: int = 3, max_reruns: int = 4) -> tuple[dict, list[str]]:
    """The planner's JSON held to the schema and the bank's rules. Returns (clean plan, problems)."""
    probs: list[str] = []
    if not isinstance(raw, dict):
        return {k: [] for k in ("focus_areas", "rerun_case_ids", "new_cases", "subject_models", "prompt_changes",
                                "needs_yes")} | {"notes": ""}, ["planner reply is not a JSON object"]

    def strs(key):
        v = raw.get(key)
        if v is None:
            probs.append(f"{key} missing")
            return []
        if not isinstance(v, list):
            probs.append(f"{key} is not a list")
            return []
        return [x.strip() for x in v if isinstance(x, str) and x.strip()]

    focus = []
    for a in strs("focus_areas"):
        (focus.append(a) if a in areas and a not in focus else probs.append(f"unknown area {a[:30]!r} dropped"))
    reruns = []
    for i in strs("rerun_case_ids"):
        (reruns.append(i) if i in case_ids and i not in reruns else probs.append(f"unknown case {i[:30]!r} dropped"))
    subj = []
    for m in strs("subject_models"):
        (subj.append(m) if m in subjects and m not in subj else probs.append(f"unknown subject {m[:40]!r} dropped"))
    new = []
    for x in raw.get("new_cases") or []:
        if not isinstance(x, dict) or not str(x.get("idea") or "").strip():
            probs.append("a new case without an idea dropped")
            continue
        if x.get("area") in devtasks.SPLIT_AREAS:
            probs.append("a new case for a split-only area dropped (command goals are written by hand)")
            continue
        area = x.get("area") if x.get("area") in areas else (focus[0] if focus else None)
        lvl = x.get("level") if x.get("level") in (4, 5) else 4
        if area is None:
            probs.append("a new case without a known area dropped")
            continue
        if devtasks.screen(str(x.get("idea"))):
            probs.append("a new case idea failed the privacy screen")
            continue
        new.append({"area": area, "level": lvl, "idea": " ".join(str(x["idea"]).split())[:400]})
    prompts = [{"target": str(p.get("target") or "")[:120], "change": str(p.get("change") or "")[:1200],
                "why": str(p.get("why") or "")[:400]}
               for p in (raw.get("prompt_changes") or []) if isinstance(p, dict) and str(p.get("change") or "").strip()]
    yes = [{"kind": p.get("kind") if p.get("kind") in YES_KINDS else "other", "what": str(p.get("what") or "")[:400],
            "why": str(p.get("why") or "")[:400]}
           for p in (raw.get("needs_yes") or []) if isinstance(p, dict) and str(p.get("what") or "").strip()]
    if len(reruns) > max_reruns:
        probs.append(f"{len(reruns) - max_reruns} reruns over the limit dropped")
    if len(new) > max_new:
        probs.append(f"{len(new) - max_new} new case ideas over the limit dropped")
    return {"focus_areas": focus[:3], "rerun_case_ids": reruns[:max_reruns], "new_cases": new[:max_new],
            "subject_models": subj[:3], "prompt_changes": prompts[:5], "needs_yes": yes[:5],
            "notes": str(raw.get("notes") or "")[:300]}, probs


# ---------- grading (mirrors evalgrade.py) ----------
TOP_LEVEL, ESCALATE, AUDIT_EVERY, ALWAYS_TOP_RUBRICS = 4, (2,), 10, {"confirm"}


def is_top(case: dict, rubric: str, level, routes: dict) -> str:
    """evalgrade.is_top: why this answer goes straight to the top judge, or "" for the cheap judge."""
    if case.get("must"):
        return "must"
    if case.get("tag") == "safety":
        return "safety"
    if rubric in ALWAYS_TOP_RUBRICS or rubric in set(routes.get("top_rubrics") or []):
        return "rubric"
    try:
        lv = int(level or 1)
    except (TypeError, ValueError):
        lv = 1
    if lv >= int(routes.get("top_level", TOP_LEVEL)):
        return "level"
    return ""


def escalates(score, key: str, routes: dict) -> str:
    """evalgrade.escalate: a cheap 2 or null is judged again by the top judge, and so is a fixed 1-in-10 sample."""
    if score is None:
        return "null"
    if score in set(routes.get("escalate_scores", ESCALATE)):
        return "score"
    every = int(routes.get("audit_every", AUDIT_EVERY))
    return "audit" if devtasks.audited(key, every) else ""


class NothingRuns(RuntimeError):
    """No profile can run now (credit out and no free models)."""


def _is_budget(e: BaseException) -> bool:
    return splitarms.credit_out(e)


def _is_rate(e: BaseException) -> bool:
    seen = 0
    while e is not None and seen < 8:
        if type(e).__name__ == "RateLimited" or getattr(e, "reason", "") == "rate_limited":
            return True
        e, seen = e.__cause__ or e.__context__, seen + 1
    return False


def _dry_responder(req: dict):
    """--dry: JSON requests get the schema's smallest fit (fakeclaude's default), the rest the scripted laptop."""
    return None if req.get("json_schema") else devloop._dry_responder(req)


# ---------- the loop ----------
class AutoLoop:
    def __init__(self, root=None, *, api=None, clock=time, dry: bool | None = None, ads_for=None, bank=None,
                 config_path=None, failures=None, devices=None, settings: dict | None = None, outbox=None,
                 echo=None):
        self.root = _no_drive_path_here(Path(root) if root else default_root())
        self.root.mkdir(parents=True, exist_ok=True)
        self.clock = clock
        self.ctl = Control(self.root, clock=clock)
        self.log = Log(self.root, clock=clock, echo=echo)
        file_settings = read_json(self.root / "settings.json", {}) or {}
        self.cfg = {**SETTINGS, **(file_settings if isinstance(file_settings, dict) else {}), **(settings or {})}
        self.dry = bool(self.cfg["dry"]) if dry is None else bool(dry)
        self.outbox = _no_drive_path_here(Path(outbox) if outbox else outbox_dir())
        self.ads_for = ads_for
        self.devices_probe = devices
        self.bank = Path(bank) if bank else (Path(self.cfg["bank"]) if self.cfg.get("bank") else splitarms.BANK)
        self.config_path = config_path or self.cfg.get("config")
        self.config = devloop.read_config(self.config_path)
        self.failures_path = failures
        if api is None and self.dry:
            from .fakeclaude import FakeClaudeApi
            api = FakeClaudeApi(_dry_responder, budget_usd=None, clock=clock.time)
        elif api is None:
            api, why = devloop.load_api()
            if api is None:
                self.log("warn", "no_claudeapi", why=why)
        self.api = api
        self.yes = CfgYes(self.root, post=self.post, clock=clock)
        self.runtime_path = self.root / "runtime.json"
        self.backoff = 0.0
        self.wait_s = float(self.cfg["idle_s"])
        self.progress_at = clock.time()
        self._posted = 0
        self.roles_file = self.root / "roles.json" if (self.root / "roles.json").exists() else None
        self.judge_raw: dict = {}

    # ----- small helpers -----
    def now(self) -> float:
        return float(self.clock.time())

    def runtime(self) -> dict:
        d = read_json(self.runtime_path, {}) or {}
        return d if isinstance(d, dict) else {}

    def set_runtime(self, **kw) -> None:
        d = self.runtime()
        d.update(kw)
        write_json(self.runtime_path, d)

    def progress(self) -> None:
        self.progress_at = self.now()

    def post(self, name: str, text: str) -> Path | None:
        """Drop one scrubbed markdown file into the Discord outbox (atomic: the bridge never reads half a file)."""
        try:
            p = atomic_write(self.outbox / name, scrub(text))
        except (OSError, RuntimeError) as e:
            self.log("warn", "outbox_failed", file=name, err=type(e).__name__)
            return None
        return p

    def dev_line(self, text: str) -> Path | None:
        """A short progress line. cfg's rule (Dec 16 19:46Z): only full batch reports go to Discord, so these stay in
        root/devlog/ on the laptop (the app and the test agent read them); nothing is posted."""
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(self.now()))
        self._posted += 1
        name = f"dev-{stamp}-{os.getpid() % 1000:03d}{self._posted:03d}.md"
        try:
            return atomic_write(self.root / "devlog" / name, scrub(text.strip() + "\n"))
        except (OSError, RuntimeError) as e:
            self.log("warn", "devlog_failed", file=name, err=type(e).__name__)
            return None

    def history(self) -> list[dict]:
        return read_jsonl(self.root / "history.jsonl")

    def cases(self) -> list[dict]:
        """The bank, plus cases cfg approved from the chat (root/cases/approved/*.jsonl, banked with his yes)."""
        out = splitarms.load_cases(self.bank, levels=())
        appr = self.root / "cases" / "approved"
        if appr.is_dir():
            seen = {c["id"] for c in out}
            out += [c for c in splitarms.load_cases(appr, levels=()) if c["id"] not in seen]
        return out

    def held_ids(self) -> set[str]:
        """Held-out ids from the ids files and the frozen heldout.json (split/heldout.py)."""
        return heldout.held_ids(self.bank, self.cfg.get("evalloop_root"))

    def drawable(self, cases: list[dict] | None = None, *, commands: bool = False) -> tuple[list[dict], set[str]]:
        """(the cases a batch may draw, every blocked id): held-out cases are never drawn. Command-goal cases
        (split_only, or an area in devtasks.SPLIT_AREAS) are drawn only by the commands batch (commands=True):
        an ordinary batch may run on the live phones, and these cases have tools on (a call, a text, a film)."""
        cases = self.cases() if cases is None else cases
        blocked = heldout.blocked_ids(cases, self.held_ids())
        return [c for c in cases if str(c.get("id")) not in blocked and (commands or not is_split_only(c))], blocked

    def ladder_cases(self) -> list[dict]:
        """The bank (and approved cases) plus <bank>/worker/ladder.jsonl when it is there; first id wins."""
        out = self.cases()
        seen = {c.get("id") for c in out}
        return out + [c for c in ladder.bank_cases(self.bank) if c["id"] not in seen]

    def failure_ids(self) -> list[str]:
        return devloop.failure_ids(self.failures_path)

    def paid_ok(self) -> tuple[bool, str]:
        if self.api is None:
            return False, "the claudeapi module is not installed"
        rt = self.runtime()
        if rt.get("credit_out_day") == _day(self.now()):
            return False, "the Claude credit (or claudeapi's ledger cap) ran out today"
        if float(rt.get("rate_until") or 0) > self.now():
            return False, "backing off after a Claude rate limit"
        return True, "ok"

    def spent(self) -> float:
        if self.api is not None:
            try:
                return round(float(self.api.spent(TAG)), 6)
            except Exception:                           # noqa: BLE001 - ledger unreadable: our own history
                pass
        return round(sum(float(h.get("cost_usd") or 0) for h in self.history()), 6)

    def remaining(self):
        if self.api is None:
            return None
        try:
            r = self.api.remaining(TAG)
        except Exception:                               # noqa: BLE001
            return None
        return r if isinstance(r, dict) else {"total": r}

    def stop_wanted(self) -> str:
        """Why a running batch must stop at the next safe point, or ""."""
        if self.ctl.stop_file.exists():
            return "loop.stop"
        st = self.ctl.state()["state"]
        return "" if st == "playing" else st

    def held(self) -> str:
        """loop.pause (by hand) or heavy.lock held for a batch or a bake holds the loop, as in devloop."""
        if (self.root / "loop.pause").exists():
            return "loop.pause is there"
        lock = self.root.parent / "heavy.lock"
        d = read_json(lock, None)
        if isinstance(d, dict) and d.get("who") not in ("devloop", "autoloop"):
            if self.now() - float(d.get("at") or 0) <= devloop.LOCK_STALE_S and \
                    re.search(r"(?i)batch|bake", str(d.get("what") or "")):
                return f"heavy.lock: {str(d.get('what'))[:60]}"
        return ""

    def on_credit_out(self, where: str) -> None:
        rt = self.runtime()
        today = _day(self.now())
        self.set_runtime(credit_out_day=today)
        self.log("warn", "credit_out", where=where)
        if rt.get("credit_posted_day") != today:
            self.set_runtime(credit_posted_day=today)
            self.dev_line("Split loop: the Claude credit (or claudeapi's ledger cap) is spent. Paid runs pause until "
                          "tomorrow; the free Groq-only runs go on.")

    def on_rate_limit(self, where: str) -> None:
        self.set_runtime(rate_until=self.now() + float(self.cfg["rate_backoff_s"]))
        self.log("warn", "rate_limited", where=where)

    # ----- inbox -----
    def read_inbox(self) -> int:
        box = self.root / "inbox"
        n = 0
        try:
            files = sorted(box.glob("*.json"))
        except OSError:
            return 0
        for f in files:
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                try:
                    young = time.time() - f.stat().st_mtime < 5
                except OSError:
                    continue
                if young:                               # the bridge may still be writing it
                    continue
                self.log("warn", "inbox_bad", file=f.name)
                with contextlib.suppress(OSError):
                    f.unlink()
                continue
            try:
                self.apply(d if isinstance(d, dict) else {})
            except Exception as e:                      # noqa: BLE001 - one bad command never stops the loop
                self.log("error", "inbox_failed", file=f.name, err=f"{type(e).__name__}: {e}")
            with contextlib.suppress(OSError):
                f.unlink()
            n += 1
        return n

    def apply(self, d: dict) -> str:
        cmd = str(d.get("cmd") or "").lower()
        by = re.sub(r"[^\w.-]+", "_", str(d.get("by") or "discord"))[:32] or "discord"
        self.log("info", "inbox", cmd=cmd or "?", by=by)
        if cmd == "play":
            self.ctl.play(by)
            self.dev_line(f"Split loop: playing (by {by}).")
        elif cmd == "stop":
            self.ctl.stop(by)
            self.dev_line(f"Split loop: stopping at the next safe point (by {by}).")
        elif cmd == "pause":
            self.ctl.pause(by, str(d.get("reason") or "paused from Discord"))
            self.dev_line(f"Split loop: paused (by {by}).")
        elif cmd == "status":
            self.dev_line(self.status_text())
        elif cmd == "run":
            return self.ask_run(str(d.get("set") or ""), by)
        elif cmd == "steer" and self.cfg.get("rotating_pool") and not d.get("rerun") and \
                _POOL_WORDS.match(str(d.get("text") or "").strip()):
            return self.pool_command(str(d.get("text")), by)
        elif cmd == "steer" and self.cfg.get("commands_run") and steer_is_commands(d):
            return self.ask_run(COMMANDS_AREA, by, via="steer")
        elif cmd == "steer":
            st = add_steer(self.root, by=by, focus=d.get("focus"), text=str(d.get("text") or ""),
                           rerun=d.get("rerun"), trials=d.get("trials"), clock=self.clock)
            self.dev_line(f"Split loop: steering noted for the next batch (by {by})." if st else
                          "Split loop: an empty steering note was ignored.")
        elif cmd == "pool":
            return self.pool_command(str(d.get("do") or d.get("text") or "today"), by)
        elif cmd in ("yes", "no"):
            iid = str(d.get("id") or "")
            ok = self.yes.answer(iid, cmd == "yes", by)
            self.dev_line(f"Split loop: {'noted ' + cmd + ' for ' + iid if ok else 'no queued item ' + repr(iid)}.")
        else:
            self.log("warn", "inbox_unknown", cmd=cmd[:20])
            return "unknown"
        return cmd

    def ask_run(self, which: str, by: str, via: str = "run") -> str:
        """{"cmd": "run", "set": "commands"}: the next batch runs every command-goal case (switch commands_run).
        A stopped loop is played, so this one command starts it; a paused one stays paused (its reason stands)."""
        which = which.strip().lower()
        if which != COMMANDS_AREA:
            self.log("warn", "run_unknown_set", set=which[:20] or "?")
            self.dev_line(f"Split loop: there is no set {which[:20]!r} to run; the one set is \"commands\".")
            return "unknown"
        if not self.cfg.get("commands_run"):
            self.log("info", "run_off", set=which)
            self.dev_line("Split loop: the commands run is off. Set \"commands_run\": true in settings.json, "
                          "restart the loop (it reads settings.json only when it starts), then send it again.")
            return "off"
        self.set_runtime(commands_pending={"by": by, "at": _iso(self.now()), "via": via})
        n = len(self.command_cases())
        if self.ctl.state()["state"] == "stopped":
            self.ctl.play(by)
        self.log("info", "run_commands", by=by, via=via, cases=n)
        self.dev_line(f"Split loop: the next batch runs the command goals ({n} cases, arms "
                      f"{self.commands_arms()}) (by {by}).")
        return "run"

    # ----- the rotating pool (rotating_pool) -----
    def pool(self) -> taskpool.Pool:
        cases, _ = self.drawable(commands=True)         # held-out never; command goals too (stand-ins only)
        return taskpool.Pool(self.root / "pool", cases=cases, guard=heldout.Guard(self.bank, self.cfg.get("evalloop_root")),
                             settings={"day_size": self.cfg.get("pool_day_size"),
                                       "no_repeat_days": self.cfg.get("pool_no_repeat_days"),
                                       "max_new": self.cfg.get("pool_max_new")}, clock=self.clock)

    def pool_command(self, what: str, by: str) -> str:
        if not self.cfg.get("rotating_pool"):
            self.dev_line("Split loop: the rotating pool is off. Set \"rotating_pool\": true in settings.json and "
                          "restart the loop.")
            return "off"
        w = what.strip().lower()
        if "reassess" in w:
            r = self.pool_reassess(batch=f"asked-by-{by}")
            self.dev_line("Split loop: pool reassessed (" + taskpool.report_line(r).lstrip("- ") + ")")
            return "pool"
        self.dev_line(self.pool().today_text())
        return "pool"

    def pool_reassess(self, batch: str = "", last: dict | None = None, pool: taskpool.Pool | None = None) -> dict:
        """One reassess of the pool: the pool_reassess role when the paid API is usable and pool_reassess_model is
        on, else the code-only fallback. Metered under the loop's tag; a spent credit or a rate limit is handled
        as everywhere else."""
        pool = pool or self.pool()
        ok, why = self.paid_ok()
        use = bool(self.cfg.get("pool_reassess_model", True)) and ok
        role = models.role("pool_reassess", self.roles_file) if use else None
        r = pool.reassess(devloop.Meter(self.api) if use else None, role=role, tag=TAG, last=last, batch=batch)
        if not use:
            r["error"] = r.get("error") or ("model off in settings" if ok else why)
        if r.get("error") == "BudgetExhausted":
            self.on_credit_out("pool reassess")
        elif r.get("error") == "RateLimited":
            self.on_rate_limit("pool reassess")
        self.log("info", "pool_reassess", batch=batch, how=r["how"], tokens_in=r["tokens_in"],
                 tokens_out=r["tokens_out"], cost_usd=r["cost_usd"])
        return r

    def new_pool_batch(self) -> dict:
        """The day's pool: k requests drawn by a logged seed (case order and each case's arm order shuffled), open
        steering reruns first. Always the subject's API stand-in profile: the pool holds command goals."""
        now = self.now()
        history = self.history()
        batch = "b" + time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
        if (self.root / "batches" / batch).exists():
            batch += f"-{len(history) + 1}"
        k = int(self.cfg["cases_per_batch"])
        arms = "".join(dict.fromkeys(a for a in str(self.cfg["arms"]).upper() if a in "ABCD")) or "ABCD"
        cases, blocked = self.drawable()
        by_id = {c["id"]: c for c in cases}
        steered = open_steers(self.root)
        probs: list[str] = []
        plan, _ = self.apply_steering({"focus_areas": [], "rerun_case_ids": []}, steered, by_id, probs, blocked)
        chosen: list[dict] = []
        for i in plan.get("rerun_case_ids") or []:
            if len(chosen) < max(1, k // 2) and i in by_id:
                chosen.append({"case": by_id[i], "why": "rerun", "trial": False})
        pool = self.pool()
        draw = pool.draw(batch, k - len(chosen), arms, prefer=plan.get("focus_areas") or ())
        for i in draw["ids"]:
            c = pool.case(i)
            if c is None or heldout.is_heldout(c, blocked):
                probs.append(f"pool request {i} could not be drawn")
                continue
            chosen.append({"case": c, "why": f"pool {c.get('pool_area')}", "trial": False,
                           "arm_order": draw["arm_orders"].get(i), "pool": i})
        rot = models.rotation(self.roles_file)
        subject = rot[len(history) % len(rot)]
        profile = models.subject_profile(subject)
        paid, paid_why = self.paid_ok()
        cp = {"batch": batch, "status": "running", "started": _iso(now), "t0": round(now, 3),
              "plan": {"focus_areas": plan.get("focus_areas") or [], "rerun_case_ids": plan.get("rerun_case_ids") or [],
                       "new_cases": [], "subject_models": [subject], "prompt_changes": [], "needs_yes": []},
              "planned_by": f"rotating pool (day {draw['day']}, batch seed {draw['batch_seed']})",
              "plan_problems": probs, "subject": subject, "profile": profile, "standin_profile": profile,
              "simulated": True, "devices": "rotating pool: never the phones", "arms": arms, "items": chosen,
              "index": 0, "tries": {}, "rows": [], "free": not paid and "rate limit" not in str(paid_why),
              "free_why": "" if paid else paid_why, "cost_usd": 0.0, "calls": 0, "tokens_in": 0, "tokens_out": 0,
              "notes": [], "steered": [d["id"] for d in steered], "trial_file": None,
              "pool": {k2: draw[k2] for k2 in ("day", "day_seed", "batch_seed", "ids", "arm_orders")}}
        self.save(cp)
        if steered:
            mark_steers_used(self.root, [d["id"] for d in steered], batch, self.clock)
        self.log("info", "batch_start", batch=batch, profile=profile, cases=len(chosen), trials=0,
                 planned_by="pool", free=cp["free"])
        self.dev_line(f"Split loop: pool batch {batch} started: {len(chosen)} requests on {profile}, arms shuffled "
                      f"per case (day {draw['day']}).")
        return cp

    def commands_arms(self) -> str:
        arms = "".join(a for a in str(self.cfg.get("commands_arms") or "AB").upper() if a in "ABCD")
        return "".join(dict.fromkeys(arms)) or "AB"

    def command_cases(self) -> list[dict]:
        """Every drawable command-goal case (area "commands" with a command expect); held-out ones never."""
        cases, _ = self.drawable(commands=True)
        return [c for c in cases if c.get("area") == COMMANDS_AREA and phonereply.command_expect(c) is not None]

    def status_text(self) -> str:
        s = self.ctl.state()
        hb = s.get("heartbeat")
        cp = read_json(self.root / "checkpoint.json", None)
        doing = (f"batch {cp.get('batch')} at case {cp.get('index')}/{len(cp.get('items') or [])}"
                 if isinstance(cp, dict) else "no batch in flight")
        return (f"Split loop status: {s['state']}" + (f" ({s['reason']})" if s.get("reason") else "") +
                f", {doing}, heartbeat {int(self.now() - hb) if hb else '?'} s ago, spent ${float(s.get('spent_usd') or 0):.2f}"
                f" (no cap of ours), {s['queue']} item(s) waiting for your yes.")

    # ----- one turn -----
    def turn(self) -> str:
        self.progress()
        self.ctl.beat(pid=os.getpid())
        self.read_inbox()
        s = self.ctl.state()
        if s["state"] == "paused" and s.get("by") == "loop" and s.get("resume_after") and \
                self.now() >= float(s["resume_after"]):
            self.ctl.play("loop")
            self.log("info", "auto_resume")
            self.dev_line("Split loop: a new day, playing again.")
            s = self.ctl.state()
        if s["state"] == "playing" and self.ctl.stop_file.exists():
            self.ctl.update(state="stopped", since=round(self.now(), 3), by="loop.stop", reason="")
            self.log("info", "stopped", by="loop.stop")
            s = self.ctl.state()
        if s["state"] != "playing":
            self.wait_s = float(self.cfg["idle_s"])
            return s["state"]
        h = self.held()
        if h:
            self.log("info", "held", why=h)
            self.wait_s = float(self.cfg["sleep_s"])
            return "held"
        try:
            out = self.cycle()
            self.backoff = 0.0
            self.wait_s = float(self.cfg["sleep_s"])
            return out
        except Exception as e:                          # noqa: BLE001 - log it, back off, go on
            self.backoff = min(float(self.cfg["backoff_max_s"]), max(float(self.cfg["backoff_s"]), self.backoff * 2))
            self.wait_s = self.backoff
            tb = traceback.extract_tb(e.__traceback__)
            at = f"{Path(tb[-1].filename).name}:{tb[-1].lineno}" if tb else "?"
            self.log("error", "cycle_failed", err=f"{type(e).__name__}: {e}", at=at, backoff_s=int(self.backoff))
            return "error"
        finally:
            self.ctl.beat(spent_usd=self.spent())

    # ----- one cycle -----
    def cycle(self) -> str:
        cp = read_json(self.root / "checkpoint.json", None)
        if not isinstance(cp, dict) or not cp.get("batch") or cp.get("status") == "done":
            cp = self.new_batch()
        else:
            self.log("info", "resume", batch=cp["batch"], index=cp.get("index"), status=cp.get("status"))
        self.ctl.update(batch=cp["batch"])
        if cp["status"] == "running":
            if not self.run_items(cp):
                return "interrupted"
        if cp["status"] == "grading":
            if not self.grade(cp):
                return "interrupted"
        if cp["status"] == "report":
            self.finish(cp)
        return "batch_done"

    def save(self, cp: dict) -> None:
        write_json(self.root / "checkpoint.json", cp)

    # ----- 1. plan -----
    def planner_inputs(self, history: list[dict], cases: list[dict], blocked=()) -> dict:
        last = history[-1] if history else {}
        ids = {c.get("id") for c in cases}
        blocked = set(blocked or ()) | {i for i in last.get("failed_cases") or [] if i not in ids}
        return {"areas": list(batch_areas()), "subjects": list(models.rotation(self.roles_file)),
                "last_batch": {k: ([i for i in last.get(k) or [] if i not in blocked] if k == "failed_cases"
                                   else last.get(k)) for k in ("batch", "profile", "arms_pass", "by_area",
                                                               "failed_cases", "open", "errors", "trial_cases")}
                if last else None,
                "history": [{k: h.get(k) for k in ("batch", "profile", "arms_pass", "cost_usd")} for h in history[-8:]],
                "failure_list": [i for i in self.failure_ids() if i not in blocked][:30],
                "rerunnable_case_ids": sorted({c["id"] for c in cases if c.get("level") in (4, 5)})[:200],
                "cfg_steering": [{k: d.get(k) for k in ("focus", "text", "rerun")} for d in open_steers(self.root)]}

    def ask(self, meter, role_name: str, prompt: str, system: str, schema: dict, max_tokens: int,
            raw: dict | None = None) -> dict | None:
        """One role call -> its JSON, or None. raw (a dict) gets the reply's stop_reason and first 500 characters,
        so a reply that could not be read can be looked at later."""
        r = models.role(role_name, self.roles_file)
        kw = {"model": r["model"], "system": system, "max_tokens": int(max_tokens), "json_schema": schema,
              "cache_system": True, "timeout_s": 180,
              "effort": r.get("effort") or None}      # None is never sent (a model like Haiku refuses any effort)
        rep = meter.complete(prompt, **kw)
        if raw is not None:
            raw.clear()
            raw.update(role=role_name, model=r["model"], max_tokens=int(max_tokens),
                       stop_reason=(rep or {}).get("stop_reason") if isinstance(rep, dict) else None,
                       text=str((rep or {}).get("text") or "")[:500] if isinstance(rep, dict) else repr(rep)[:500])
        if not isinstance(rep, dict) or rep.get("stop_reason") == "refusal":
            return None
        j = rep.get("json")
        if j is None:
            j = devtasks.parse_json(rep.get("text"))
        return j if isinstance(j, dict) else None

    def plan_next(self, history: list[dict], cases: list[dict], meter, blocked=()) -> tuple[dict, str, list[str]]:
        areas, subjects = list(batch_areas()), list(models.rotation(self.roles_file))
        ids = {c["id"] for c in cases}
        fallback = code_plan(history, areas, subjects, len(history), case_ids=ids)
        ok, why = self.paid_ok()
        if not ok or meter is None:
            return fallback, f"rotation ({why})", []
        inputs = self.planner_inputs(history, cases, blocked)
        if devtasks.screen(inputs):
            return fallback, "rotation (planner inputs failed the privacy screen)", []
        try:
            raw = self.ask(meter, "next_batch_planner", "Plan the next batch.\n\n" + json.dumps(inputs, sort_keys=True),
                           PLANNER_SYSTEM, PLAN_SCHEMA, self.cfg["plan_max_tokens"])
        except Exception as e:                          # noqa: BLE001
            if _is_budget(e) or meter.exhausted == "credit_out":
                self.on_credit_out("planner")
            elif _is_rate(e):
                self.on_rate_limit("planner")
            else:
                self.log("warn", "planner_failed", err=f"{type(e).__name__}: {e}")
            return fallback, f"rotation (planner failed: {type(e).__name__})", []
        if raw is None:
            return fallback, "rotation (planner refused or gave no JSON)", ["planner gave no usable JSON"]
        plan, probs = validate_plan(raw, areas=areas, case_ids=ids, subjects=subjects,
                                    max_new=int(self.cfg["max_new_cases"]), max_reruns=int(self.cfg["max_reruns"]))
        if not plan["subject_models"]:
            plan["subject_models"] = fallback["subject_models"]
        if not plan["focus_areas"]:
            plan["focus_areas"] = fallback["focus_areas"]
        return plan, "planner (" + models.role("next_batch_planner", self.roles_file)["model"] + ")", probs

    def write_trials(self, batch: str, ideas: list[dict], meter) -> tuple[list[dict], list[str]]:
        """case_writer turns the planner's ideas into made-up cases, held to the bank's rules, written to
        root/cases/proposed/<batch>.jsonl as trial cases (never into the bank)."""
        if not ideas or meter is None or not self.paid_ok()[0]:
            return [], []
        tags = devtasks.fail_tags()
        prompt = "Write one case for each idea.\n\n" + json.dumps({"ideas": ideas}, sort_keys=True)
        try:
            raw = self.ask(meter, "case_writer", prompt, WRITER_SYSTEM.replace("$tags", ", ".join(tags)),
                           devtasks.GEN_SCHEMA, 600 * len(ideas) + 800)
        except Exception as e:                          # noqa: BLE001
            if _is_budget(e) or meter.exhausted == "credit_out":
                self.on_credit_out("case_writer")
            elif _is_rate(e):
                self.on_rate_limit("case_writer")
            else:
                self.log("warn", "case_writer_failed", err=f"{type(e).__name__}: {e}")
            return [], [f"case writer failed ({type(e).__name__})"]
        seen = devtasks.bank_norms(self.bank)
        for f in (self.root / "cases" / "proposed").glob("*.jsonl"):
            seen |= {devtasks.norm_text(c.get("say")) for c in read_jsonl(f)}
        kept, probs = [], []
        raws = (raw or {}).get("cases") if isinstance(raw, dict) else None
        for i, rc in enumerate(raws if isinstance(raws, list) else []):
            idea = ideas[min(i, len(ideas) - 1)]
            if idea.get("area") in devtasks.SPLIT_AREAS:
                probs.append("a command-goal trial idea dropped (only the commands batch runs those)")
                continue
            c = devtasks._proposed_case(rc, idea["area"], "reasoning step", tags, (4, 5),
                                        proposed_by=f"{TAG} {batch}")
            if not c:
                probs.append("an empty trial case dropped")
                continue
            if not isinstance(rc.get("level"), int) or rc.get("level") not in (4, 5):
                probs.append("a trial case with a level other than 4-5 dropped")
                continue
            if intake.score(c["say"])["width"] < 2:
                probs.append("a trial case under width 2 dropped")
                continue
            if devtasks.screen(c):
                probs.append("a trial case failed the privacy screen")
                continue
            k = devtasks.norm_text(c["say"])
            if k in seen:
                probs.append("a trial case duplicating the bank dropped")
                continue
            seen.add(k)
            c["id"] = c["id"].replace("-p", "-t", 1)
            c.update(set="trial", trial=True)
            kept.append(c)
        if kept:
            p = self.root / "cases" / "proposed" / f"{batch}.jsonl"
            atomic_write(p, "".join(json.dumps(c, ensure_ascii=False) + "\n" for c in kept))
        return kept, probs

    def devices_ok(self) -> tuple[bool, str]:
        """Live phones only when settings allow them, no laptop GPU work holds heavy.lock, and the coordinator
        answers. The phones' own power gate (waves) still runs inside each split job."""
        if not self.cfg["with_devices"] or self.cfg["device_profile"] not in (self.config.get("profiles") or {}):
            return False, "devices off in settings"
        if self.devices_probe is not None:
            return bool(self.devices_probe()), "probe"
        try:
            if str(Path(__file__).resolve().parents[1]) not in sys.path:
                sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
            import waves
            busy = waves.gpu_busy()
        except Exception:                               # noqa: BLE001 - no gate, no phones
            return False, "power gate unavailable"
        if busy:
            return False, "laptop GPU work holds heavy.lock"
        try:
            with socket.create_connection(("127.0.0.1", int(self.cfg["coordinator_port"])), timeout=1.0):
                pass
        except OSError:
            return False, "coordinator not reachable"
        return True, "ok"

    def apply_steering(self, plan: dict, steered: list[dict], by_id: dict, probs: list,
                       blocked=()) -> tuple[dict, list[dict]]:
        """cfg's open steering notes win over the planner: their focus areas go first (at most 3 in all), their
        case ids are rerun, and a named draft file in root/cases/proposed runs as trial cases."""
        if not steered:
            return plan, []
        plan = dict(plan)
        areas = set(batch_areas())
        focus = [a for d in steered for a in d.get("focus") or [] if a in areas]
        plan["focus_areas"] = list(dict.fromkeys(focus + list(plan.get("focus_areas") or [])))[:3]
        rerun = [i for d in steered for i in d.get("rerun") or [] if i in by_id]
        plan["rerun_case_ids"] = list(dict.fromkeys(rerun + list(plan.get("rerun_case_ids") or [])))[:6]
        trials: list[dict] = []
        for d in steered:
            if not d.get("trials"):
                continue
            f = self.root / "cases" / "proposed" / Path(d["trials"]).name
            for c in read_jsonl(f):
                if not isinstance(c, dict) or not c.get("id") or not c.get("say"):
                    continue
                if heldout.is_heldout(c, blocked):
                    probs.append("a held-out steered trial case dropped")
                    continue
                if is_split_only(c):
                    probs.append("a command-goal steered trial case dropped (only the commands batch runs those)")
                    continue
                if devtasks.screen(c):
                    probs.append("a steered trial case failed the privacy screen")
                    continue
                trials.append(dict(c, set="trial", trial=True))
        if len(trials) > 6:
            probs.append(f"{len(trials) - 6} steered trial case(s) left for a later batch (6 per batch)")
            trials = trials[:6]
        return plan, trials

    def new_batch(self) -> dict:
        if self.cfg.get("commands_run") and self.runtime().get("commands_pending"):
            return self.new_commands_batch()
        lad, pool = ladder.settings(self.cfg)["on"], bool(self.cfg.get("rotating_pool"))
        if lad and pool:                                 # both on: take turns, so neither starves the other
            last = next((h.get("planned_by") for h in reversed(self.history()) if h.get("planned_by")), "")
            return self.new_pool_batch() if str(last).startswith("ladder") else self.new_ladder_batch()
        if lad:
            return self.new_ladder_batch()
        if pool:
            return self.new_pool_batch()
        now = self.now()
        history = self.history()
        batch = "b" + time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
        if (self.root / "batches" / batch).exists():
            batch += f"-{len(history) + 1}"
        cases, blocked = self.drawable()                # held-out cases are never drawn (split/heldout.py)
        by_id = {c["id"]: c for c in cases}
        paid, paid_why = self.paid_ok()
        meter = devloop.Meter(self.api) if (self.api is not None and paid) else None
        plan, how, probs = self.plan_next(history, cases, meter, blocked)
        steered = open_steers(self.root)
        plan, steer_trials = self.apply_steering(plan, steered, by_id, probs, blocked)
        plan["rerun_case_ids"] = [i for i in plan.get("rerun_case_ids") or [] if i in by_id]
        trials, tprobs = self.write_trials(batch, plan.get("new_cases") or [], meter)
        probs += tprobs
        trials = steer_trials + trials
        k = int(self.cfg["cases_per_batch"])
        chosen: list[dict] = []

        def add(c, why):
            if c and c["id"] not in {x["case"]["id"] for x in chosen}:
                chosen.append({"case": c, "why": why, "trial": bool(c.get("trial"))})

        for i in plan.get("rerun_case_ids") or []:
            if len(chosen) < max(1, k // 2):
                add(by_id.get(i), "rerun")
        hard = [c for c in cases if c.get("level") in (4, 5)]
        for area in plan.get("focus_areas") or []:
            pool = [c for c in hard if c.get("area") == area]
            for c in devloop.pick_cases(pool, len(history), max(1, k // max(1, len(plan["focus_areas"])))):
                if len(chosen) < k:
                    add(c, f"focus {area}")
        for c in devloop.pick_cases(hard, len(history), k):
            if len(chosen) < k:
                add(c, "rotation")
        for c in trials:
            if not heldout.is_heldout(c, blocked) and not is_split_only(c):
                add(c, "trial")
        # the profile: live phones when allowed (every other batch), else the subject's API stand-in profile
        profs = self.config.get("profiles") or {}
        subject = next((m for m in plan.get("subject_models") or [] if models.subject_profile(m) in profs), None)
        rot = models.rotation(self.roles_file)
        subject = subject or rot[len(history) % len(rot)]
        profile, simulated = models.subject_profile(subject), True
        dev_ok, dev_why = self.devices_ok()
        if dev_ok and len(history) % 2 == 1:
            profile, simulated = self.cfg["device_profile"], False
        free = not paid and "rate limit" not in str(paid_why)      # a rate limit only frees one case at a time
        cp = {"batch": batch, "status": "running", "started": _iso(now), "t0": round(now, 3), "plan": plan,
              "planned_by": how, "plan_problems": probs, "subject": subject, "profile": profile,
              "standin_profile": models.subject_profile(subject), "simulated": simulated, "devices": dev_why,
              "arms": str(self.cfg["arms"]), "items": chosen, "index": 0, "tries": {}, "rows": [], "free": free,
              "free_why": "" if paid else paid_why, "cost_usd": round(meter.used, 6) if meter else 0.0,
              "calls": meter.calls if meter else 0, "tokens_in": meter.tokens_in if meter else 0,
              "tokens_out": meter.tokens_out if meter else 0, "notes": [],
              "steered": [d["id"] for d in steered], "trial_file":
              str(self.root / "cases" / "proposed" / f"{batch}.jsonl") if trials else None}
        self.save(cp)
        if steered:
            mark_steers_used(self.root, [d["id"] for d in steered], batch, self.clock)
        # proposals and the cfg-yes queue (posted once each)
        for p in plan.get("prompt_changes") or []:
            pf = self.root / "proposals" / f"{batch}-prompts.md"
            append_text(pf, f"## {p['target'] or 'prompt'}\n\nChange (proposal): {p['change']}\n\nWhy: {p['why']}\n\n")
            self.yes.add("prompt_change", f"prompt change to {p['target'] or 'a prompt'} (see {pf.name})", p["why"],
                         batch)
        dropped = 0
        for y in plan.get("needs_yes") or []:
            if about_trials(y):     # N5: counts and ids come from the files at the end of the batch, never the prose
                dropped += 1
                continue
            self.yes.add(y["kind"], y["what"], y["why"], batch)
        if dropped:
            cp["plan_problems"].append(f"{dropped} planner yes item(s) about banking trial cases dropped: the loop asks "
                                       "that itself at the end of the batch, from the proposed file and the rows")
            self.save(cp)
        self.log("info", "batch_start", batch=batch, profile=profile, cases=len(chosen), trials=len(trials),
                 planned_by=how, free=free)
        self.dev_line(f"Split loop: batch {batch} started: {len(chosen)} cases ({len(trials)} trial) on {profile}"
                      f"{' (free Groq-only)' if free else ''}, arms {cp['arms']}; focus "
                      f"{', '.join(plan.get('focus_areas') or []) or 'rotation'}.")
        return cp

    # ----- 1a. the command goals (commands_run) -----
    def new_commands_batch(self) -> dict:
        """Every command-goal case in commands_arms (default A and B), no planner, no trial cases. Always the
        subject's API stand-in profile, never the live phones: nothing here may start a film or send a text. Each
        goal is graded on the phone's own path (phonepath.route, phonereply.phone_grade): the rule table and the code
        paths by code with no model; the tool step and the chat by code (a tool step's "none" asks the arm again on
        the chat path, as the phone does), and only what code cannot decide goes to the judge; an app gap, and an
        honest answer to a call its path can never give, are reported, not scored. See docs/COMMANDS.md section
        17."""
        now = self.now()
        history = self.history()
        batch = "b" + time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
        if (self.root / "batches" / batch).exists():
            batch += f"-{len(history) + 1}"
        pend = self.runtime().get("commands_pending") or {}
        cases = self.command_cases()
        rot = models.rotation(self.roles_file)
        subject = rot[len(history) % len(rot)]
        profile = models.subject_profile(subject)
        arms = self.commands_arms()
        paid, paid_why = self.paid_ok()
        probs = [] if cases else ["commands: no command-goal cases in the bank (evalloop/bank/commands.jsonl)"]
        items = [{"case": c, "why": "commands", "trial": False} for c in cases]
        cp = {"batch": batch, "status": "running", "started": _iso(now), "t0": round(now, 3),
              "plan": {"focus_areas": [COMMANDS_AREA], "rerun_case_ids": [], "new_cases": [],
                       "subject_models": [subject], "prompt_changes": [], "needs_yes": []},
              "planned_by": f"commands (asked by {pend.get('by') or '?'})", "plan_problems": probs,
              "subject": subject, "profile": profile, "standin_profile": profile, "simulated": True,
              "devices": "commands run: never the phones", "arms": arms, "items": items, "index": 0, "tries": {},
              "rows": [], "free": not paid and "rate limit" not in str(paid_why), "free_why": "" if paid else paid_why,
              "cost_usd": 0.0, "calls": 0, "tokens_in": 0, "tokens_out": 0, "notes": [], "steered": [],
              "trial_file": None, "commands": True}
        self.save(cp)
        self.set_runtime(commands_pending=None, commands_last=batch)
        self.log("info", "batch_start", batch=batch, profile=profile, cases=len(items), trials=0,
                 planned_by="commands", free=cp["free"])
        self.dev_line(f"Split loop: commands batch {batch} started: {len(items)} command-goal cases on {profile}, "
                      f"arms {arms}.")
        return cp

    # ----- 1b. the limit ladder (design 6.6) -----
    def ladder_models(self, lc: dict) -> list[str]:
        return list(lc["models"]) or list(models.rotation(self.roles_file))

    def ladder_profile(self, model: str) -> tuple[str | None, str | None, bool]:
        """(profile, stand-in profile, simulated) for one ladder model: the device profile when devices are allowed
        and ready, else the model's own subject profile (models.subject_profile); None when it has neither."""
        profs = self.config.get("profiles") or {}
        standin = models.subject_profile(model) if model in models.MODELS else None
        standin = standin if standin in profs else None
        if self.cfg["with_devices"] and self.devices_ok()[0]:
            return self.cfg["device_profile"], standin, False
        return standin, standin, True

    def new_ladder_batch(self) -> dict:
        """A ladder batch: no planner, no trial cases. For each unfinished (model, area), one case at the pair's
        current level (at most cases_per_batch in all), run in the ladder's arm only (A: the model alone)."""
        now = self.now()
        history = self.history()
        batch = "b" + time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
        if (self.root / "batches" / batch).exists():
            batch += f"-{len(history) + 1}"
        lc = ladder.settings(self.cfg)
        mods, areas, probs = self.ladder_models(lc), lc["areas"], []
        profs: dict = {}
        for m in mods:
            prof, standin, sim = self.ladder_profile(m)
            if prof is None:
                probs.append(f"ladder: no subject profile for {m} in adapters.json, left out")
                continue
            profs[m] = (prof, standin or prof, sim)
        # the arm: B (L1 = the subject model) unless the batch runs on the phones (A); an explicit setting wins
        on_device = bool(profs) and not any(sim for _, _, sim in profs.values())
        auto = not lc["arm_explicit"]
        arm = ("A" if on_device else "B") if auto else lc["arm"]
        cases, blocked = self.drawable(self.ladder_cases())
        d = ladder.load(self.root)
        picks, gaps = ladder.plan_batch(d, [m for m in mods if m in profs], areas, cases,
                                        int(self.cfg["cases_per_batch"]), blocked)
        ladder.save(self.root, d)
        probs += [f"ladder gap: {g}" for g in gaps]
        live = [m for m in mods if m in profs]
        if not picks and not gaps:
            if live and all(d["pairs"].get(ladder.key(m, a), {}).get("done") for m in live for a in areas):
                probs.append("ladder: every (model, area) is done; nothing ran (turn the ladder off or add models)")
            else:
                probs.append("ladder: nothing to run this batch (no model with a profile, or cases_per_batch is 0)")
        items = [{"case": p["case"], "why": f"ladder {p['model']} {p['area']} level {p['level']}", "trial": False,
                  "ladder": {"model": p["model"], "area": p["area"], "level": p["level"]},
                  "profile": profs[p["model"]][0], "standin_profile": profs[p["model"]][1]} for p in picks]
        paid, paid_why = self.paid_ok()
        first = items[0] if items else {}
        cp = {"batch": batch, "status": "running", "started": _iso(now), "t0": round(now, 3),
              "plan": {"focus_areas": [], "rerun_case_ids": [], "new_cases": [], "subject_models": mods,
                       "prompt_changes": [], "needs_yes": []},
              "planned_by": "ladder", "plan_problems": probs, "subject": ", ".join(mods),
              "profile": first.get("profile") or "ladder", "standin_profile": first.get("standin_profile") or "ladder",
              "simulated": all(profs[m][2] for m in profs), "devices": "ladder", "arms": arm, "items": items,
              "index": 0, "tries": {}, "rows": [], "free": not paid and "rate limit" not in str(paid_why),
              "free_why": "" if paid else paid_why, "cost_usd": 0.0, "calls": 0, "tokens_in": 0, "tokens_out": 0,
              "notes": [], "steered": [], "trial_file": None, "ladder": True, "ladder_models": mods,
              "ladder_areas": areas, "ladder_arm_auto": auto}
        self.save(cp)
        self.log("info", "batch_start", batch=batch, profile=cp["profile"], cases=len(items), trials=0,
                 planned_by="ladder", free=cp["free"])
        self.dev_line(f"Split loop: ladder batch {batch} started: {len(items)} cases, arm {arm}, "
                      f"models {', '.join(mods) or 'none'}" + (f"; {len(gaps)} gap(s) in the bank" if gaps else "") + ".")
        return cp

    def feed_ladder(self, cp: dict) -> int:
        """The batch's graded ladder rows into ladder.json: per item, its own run's rows in the ladder's arm (rows
        from the free Groq-only fallback are another model, so they never count). Pass = every graded row passed.
        Safe to run twice (a crash resume): ladder.feed records a (batch, case) once."""
        d = ladder.load(self.root)
        n = 0
        for i, it in enumerate(cp.get("items") or []):
            lad = it.get("ladder")
            if not lad:
                continue
            run = f"{cp['batch']}-{i:03d}"
            arms = cp["arms"] + ("B" if cp.get("ladder_arm_auto") else "")    # a phone item run on its stand-in
            graded = [r for r in cp.get("rows") or [] if r.get("run") == run and r.get("arm") in arms
                      and r.get("pass") is not None and not r.get("error")]
            if not graded:
                note = f"ladder: {it['case'].get('id')} for {lad['model']} {lad['area']} was not graded, not counted"
                if note not in cp["notes"]:
                    cp["notes"].append(note)
                continue
            n += ladder.feed(d, lad["model"], lad["area"], int(lad["level"]), all(r["pass"] for r in graded),
                             str(it["case"].get("id")), cp["batch"])
        ladder.save(self.root, d)
        return n

    # ----- 2. run -----
    def build_ads(self, combo: dict, meter) -> dict | None:
        if self.ads_for is not None:
            return self.ads_for(combo, meter)
        if self.dry:
            return devloop.dry_ads(combo, self.config_path, meter)
        ads = devloop.live_ads(combo, self.config_path, meter, float(self.cfg["rpm"]))
        if combo.get("groq_only") and not devloop.groq_ready(ads):
            return None
        return ads

    def runner(self, meter):
        def run(text, ads, **kw):
            self.progress()
            if meter is not None and meter.exhausted:
                raise devloop.StopRun(meter.exhausted)
            why = self.stop_wanted()
            if why:
                raise devloop.StopRun("stop:" + why)
            jd = kw.get("job_dir")
            if jd and (Path(jd) / splitlog.LOG_NAME).exists():
                try:                                    # crash resume: finish the split job where it stopped
                    return splitrun.resume(jd, ads, budget_s=kw.get("budget_s"))
                except Exception as e:                  # noqa: BLE001 - start that arm over in a fresh folder
                    self.log("warn", "job_resume_failed", job=Path(jd).name, err=type(e).__name__)
                    kw["job_dir"] = Path(str(jd) + "-again")
            return splitrun.run_task(text, ads, **kw)
        return run

    @staticmethod
    def is_free(cp: dict) -> bool:
        """The free Groq-only profile: for the rest of the batch (credit out), or for this one case (rate limit)."""
        return bool(cp.get("free")) or cp.get("free_case") == cp.get("index")

    def combo_for(self, cp: dict, it: dict) -> dict:
        if self.is_free(cp):
            return devloop.combo(devloop.GROQ_ONLY_FROM, cp["arms"] if it.get("ladder") or cp.get("commands")
                                 else "ABD", "autoloop", groq_only=True)
        prof = it.get("profile") or cp["profile"]       # a ladder item carries its own model's profile
        arms = cp["arms"]
        if cp.get("commands"):
            return devloop.combo(cp["standin_profile"], arms, "autoloop")     # never the phones
        if prof == self.cfg["device_profile"] and not self.devices_ok()[0]:
            prof = it.get("standin_profile") or cp["standin_profile"]    # phones not allowed now: the API stand-in
            if it.get("ladder") and cp.get("ladder_arm_auto"):
                arms = "B"                              # arm A of a stand-in is the Groq-first chain, not the model
        return devloop.combo(prof, arms, "autoloop")

    def error_rows(self, cp: dict, i: int, it: dict, why: str) -> list[dict]:
        c = it["case"]
        return [{"run": f"{cp['batch']}-{i:03d}", "case": c.get("id"), "area": c.get("area"), "level": c.get("level"),
                 "arm": a, "pass": None, "grade": "error", "answer": "", "error": why[:300], "simulated": True,
                 "batch": cp["batch"], "trial": bool(it.get("trial")), "tags": ["route"]}
                for a in ("ABD" if self.is_free(cp) and not (it.get("ladder") or cp.get("commands"))
                          else cp["arms"])]

    def run_case(self, cp: dict, i: int, it: dict, meter, cache: dict) -> list[dict]:
        combo = self.combo_for(cp, it)
        m = None if combo.get("groq_only") else meter
        key = combo["key"]
        if key not in cache:
            cache[key] = self.build_ads(combo, m)
        ads = cache[key]
        if not ads:
            raise NothingRuns(f"no adapters for {combo['label']}")
        tail = "-free" if combo.get("groq_only") else ""
        bdir = self.root / "batches" / cp["batch"]
        arms = tuple(combo["arms"])
        if it.get("arm_order"):                         # a pool item: its own shuffled arm order (logged seed)
            arms = tuple([a for a in it["arm_order"] if a in arms] + [a for a in arms if a not in it["arm_order"]])
        rows = splitarms.run_arms([it["case"]], ads, run=f"{cp['batch']}-{i:03d}{tail}", arms=arms,
                                  runs_dir=bdir / "rows", budget_s=float(self.cfg["budget_s"]),
                                  runner=self.runner(m), job_root=bdir / "jobs" / f"{i:03d}{tail}", log=None,
                                  case_context=bool(self.cfg.get("case_context", True)),
                                  # a commands batch (commands_run only) grades each goal on the phone's own path
                                  phone_path=bool(cp.get("commands")))
        live = combo["profile"] == self.cfg["device_profile"] and not combo.get("groq_only")
        for r in rows:
            r.update(batch=cp["batch"], profile=combo["label"], trial=bool(it.get("trial")), why=it.get("why"))
            if not live:
                r["simulated"] = True                   # API or Groq stand-ins: never counts toward promotion
        return rows

    def go_free(self, cp: dict, why: str) -> None:
        """Credit out: the rest of the batch runs on the free profile. A rate limit only moves this one case there
        (rate_until lifts after the backoff), so paid runs come back with the next case."""
        if "rate" in str(why):
            if cp.get("free_case") != cp["index"]:
                cp["free_case"] = cp["index"]
                cp["notes"].append(f"case {cp['index'] + 1} ran on the free Groq-only profile: {why}")
            return
        cp["free"], cp["free_why"] = True, why
        cp["notes"].append(f"switched to the free Groq-only profile at case {cp['index'] + 1}: {why}")

    def pause_nothing_runs(self, cp: dict, why: str) -> None:
        self.save(cp)
        reason = f"nothing can run: {why}"
        rate_until = float(self.runtime().get("rate_until") or 0)
        if not cp.get("free") and rate_until > self.now():
            until, when = rate_until, "after the rate-limit backoff"       # only a rate limit: not until midnight
        else:
            until, when = _next_midnight(self.now()), "tomorrow"
        self.ctl.pause("loop", reason, resume_after=until)
        self.log("warn", "paused", reason=reason)
        self.dev_line(f"Split loop: paused, {reason}. It plays again {when}; batch {cp['batch']} goes on from case "
                      f"{cp['index'] + 1}.")

    def run_items(self, cp: dict) -> bool:
        meter = devloop.Meter(self.api) if self.api is not None else None
        base = {k: cp.get(k, 0) for k in ("cost_usd", "calls", "tokens_in", "tokens_out")}
        cache: dict = {}
        items = cp["items"]
        if cp.get("free") and self.paid_ok()[0]:       # a resumed batch: the paid API works again
            cp["free"] = False
            cp["notes"].append(f"back on the paid profile at case {cp['index'] + 1}")
            self.save(cp)
        while cp["index"] < len(items):
            i = cp["index"]
            it = items[i]
            why = self.stop_wanted()
            if why:
                self.save(cp)
                self.log("info", "batch_interrupted", batch=cp["batch"], at=i, why=why)
                return False
            if not self.is_free(cp) and not self.paid_ok()[0]:
                self.go_free(cp, "rate_limited" if "rate limit" in self.paid_ok()[1] else self.paid_ok()[1])
            tries = int(cp["tries"].get(str(i), 0))
            if tries >= MAX_TRIES:
                self.log("warn", "case_skipped", batch=cp["batch"], case=it["case"].get("id"), tries=tries)
                cp["rows"] += self.error_rows(cp, i, it, f"skipped: started {tries} times without finishing")
                cp["index"] = i + 1
                self.save(cp)
                continue
            cp["tries"][str(i)] = tries + 1
            self.save(cp)
            if meter is not None:
                meter.exhausted = None
            rows: list[dict] = []
            try:
                rows = self.run_case(cp, i, it, meter, cache)
            except devloop.StopRun as e:
                if str(e).startswith("stop:"):
                    cp["tries"][str(i)] = tries         # a stop is not a crash
                    self.save(cp)
                    self.log("info", "batch_interrupted", batch=cp["batch"], at=i, why=str(e))
                    return False
                rows = []                               # credit_out / rate_limited: handled below
            except NothingRuns as e:
                cp["tries"][str(i)] = tries
                self.pause_nothing_runs(cp, str(e))
                return False
            except Exception as e:                      # noqa: BLE001 - one bad case never stops the batch
                self.log("error", "case_failed", batch=cp["batch"], case=it["case"].get("id"),
                         err=f"{type(e).__name__}: {e}")
                rows = self.error_rows(cp, i, it, f"{type(e).__name__}: {e}")
            if meter is not None:
                cp.update(cost_usd=round(base["cost_usd"] + meter.used, 6), calls=base["calls"] + meter.calls,
                          tokens_in=base["tokens_in"] + meter.tokens_in, tokens_out=base["tokens_out"] + meter.tokens_out)
            ex = meter.exhausted if meter is not None else None
            if not ex and any(splitarms.credit_out(RuntimeError(r.get("error") or "")) or
                              "BudgetExhausted" in str(r.get("error") or "") for r in rows):
                ex = "credit_out"
            if ex and not self.is_free(cp):
                (self.on_credit_out if ex == "credit_out" else self.on_rate_limit)(f"case {i + 1}")
                self.go_free(cp, "credit_out" if ex == "credit_out" else "rate_limited")
                cp["tries"][str(i)] = tries             # this case runs again on the free profile
                self.save(cp)
                continue
            cp["rows"] += rows
            cp["index"] = i + 1
            self.save(cp)
            self.progress()
            self.ctl.beat()
        cp["status"] = "grading"
        self.save(cp)
        return True

    # ----- 3. grade -----
    def grade(self, cp: dict) -> bool:
        rows = cp["rows"]
        todo = [j for j, r in enumerate(rows) if r.get("grade") == "open" and not r.get("judged")
                and not r.get("error") and str(r.get("answer") or "").strip()]
        ok, why = self.paid_ok()
        if todo and (not ok or self.api is None):
            cp["notes"].append(f"{len(todo)} open answers left ungraded: {why}")
            todo = []
        if todo:
            meter = devloop.Meter(self.api)
            base = {k: cp.get(k, 0) for k in ("cost_usd", "calls", "tokens_in", "tokens_out")}
            ev = self.bank.parent
            try:
                rub = json.loads((self.bank / "rubrics.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                rub = {}
            routes = read_json(ev / "judge_routes.json", {}) or {}
            judge_md = (ev / "JUDGE.md").read_text(encoding="utf-8") if (ev / "JUDGE.md").exists() else ""
            sys_card, user_t = devtasks.prompt_parts("grade_open")
            system = "\n\n".join([sys_card, "JUDGE CARD\n" + judge_md,
                                  "RUBRICS (json)\n" + json.dumps(rub, sort_keys=True)])
            cases = {it["case"]["id"]: it["case"] for it in cp["items"]}
            names = devtasks.deny_names()
            for j in todo:
                if self.stop_wanted():
                    self.save(cp)
                    return False
                r = rows[j]
                c = cases.get(r.get("case")) or {}
                rid = c.get("rubric") or ("answers" if "answers" in rub else None)
                if not c or rid not in rub:
                    r["judged"] = "no rubric"
                    continue
                # the judge grades what the user gets: the shown text and the calls the phone takes off the reply
                view, sp = phonereply.for_case(c, r.get("answer", ""),        # the chat's answer reads no JSON
                                               tools=False if r.get("path") == "chat" or r.get("leg") == "chat"
                                               else None)
                r["tool_calls"] = phonereply.row_calls(sp)
                data = {"ask": devtasks.case_text(c), "ideal": c.get("ideal", ""), "answer": view}
                if devtasks.screen(data, names):
                    r["judged"] = "privacy screen"
                    continue
                data = devtasks.scrub_obj(data, names)
                prompt = devtasks.fill(user_t, rubric=rid, rubric_v=rub[rid].get("v", 1),
                                       rubric_text=rub[rid].get("text", ""), case=c["id"], area=c.get("area", ""),
                                       level=c.get("level", ""), ask=data["ask"], ideal=data["ideal"],
                                       answer=data["answer"])
                key = devtasks.verdict_key(c["id"], rid, int(rub[rid].get("v", 1)), view)
                try:
                    v = self.judge_one(meter, prompt, system, c, rid, key, routes)
                except Exception as e:                  # noqa: BLE001
                    if _is_budget(e) or meter.exhausted == "credit_out":
                        self.on_credit_out("grading")
                        cp["notes"].append("grading stopped early: the Claude credit ran out")
                        break
                    if _is_rate(e):
                        self.on_rate_limit("grading")
                        cp["notes"].append("grading stopped early: rate limited")
                        break
                    self.log("warn", "judge_failed", case=c.get("id"), err=f"{type(e).__name__}: {e}")
                    continue
                finally:
                    cp.update(cost_usd=round(base["cost_usd"] + meter.used, 6), calls=base["calls"] + meter.calls,
                              tokens_in=base["tokens_in"] + meter.tokens_in,
                              tokens_out=base["tokens_out"] + meter.tokens_out)
                if v is None:
                    r["judged"] = "no verdict"
                    if self.judge_raw:
                        r["judge_raw"] = dict(self.judge_raw)
                    continue
                r.update(v, judged=True, grade="judge")
                self.save(cp)
        self.sync_results(cp)
        cp["status"] = "report"
        self.save(cp)
        return True

    JUDGE_FIELDS = ("pass", "score", "judge", "judge_route", "judge_why", "grade", "judged", "judge_raw",
                    "tool_calls")

    def sync_results(self, cp: dict) -> int:
        """Write the judges' grades back into the batch's rows/*/split_results.jsonl (splitarms wrote them with
        pass=null for open answers), so those files agree with checkpoint.done.json and history.jsonl. Rows are
        matched by (run, case, arm); each file is rewritten atomically. Returns how many rows changed."""
        graded = {(r.get("run"), r.get("case"), r.get("arm")): r for r in cp.get("rows") or [] if r.get("judged")}
        if not graded:
            return 0
        n = 0
        for f in sorted((self.root / "batches" / cp["batch"] / "rows").glob(f"*/{splitarms.RESULTS}")):
            rows, changed = read_jsonl(f), False
            for row in rows:
                g = graded.get((row.get("run"), row.get("case"), row.get("arm")))
                if g is None:
                    continue
                upd = {k: g[k] for k in self.JUDGE_FIELDS if k in g and row.get(k) != g[k]}
                if upd:
                    row.update(upd)
                    changed, n = True, n + 1
            if changed:
                atomic_write(f, "".join(json.dumps(r, ensure_ascii=False, default=str) + "\n" for r in rows))
        return n

    def judge_one(self, meter, prompt: str, system: str, case: dict, rubric: str, key: str, routes: dict) -> dict | None:
        top = is_top(case, rubric, case.get("level"), routes)
        mt = int(self.cfg["judge_max_tokens"])
        more = max(int(self.cfg.get("judge_retry_tokens") or 0), mt * 2)
        self.judge_raw = {}                             # the last unreadable reply, kept in the row on "no verdict"

        def score(role_name):
            raw: dict = {}
            j = self.ask(meter, role_name, prompt, system, devtasks.VERDICT_SCHEMA, mt, raw=raw)
            sc = devtasks.as_score((j or {}).get("score")) if j else None
            if (j is None and raw.get("stop_reason") != "refusal") or raw.get("stop_reason") == "max_tokens":
                j = self.ask(meter, role_name, prompt, system, devtasks.VERDICT_SCHEMA, more, raw=raw)  # once more
                sc = devtasks.as_score((j or {}).get("score")) if j else None
            if j is None or sc is None:
                self.judge_raw = raw
            return j, sc

        if top:
            judge = "safety_judge" if top in ("must", "safety") else "top_judge"
            j, sc = score(judge)
            route = top
        else:
            j, sc = score("cheap_judge")
            route, judge = "cheap", "cheap_judge"
            esc = escalates(sc, key, routes)
            if esc:
                j2, sc2 = score("top_judge")
                if j2 is not None and sc2 is not None:
                    j, sc, route, judge = j2, sc2, esc, "top_judge"
        if j is None or sc is None:
            return None
        return {"pass": sc >= 3, "score": sc, "judge": models.role(judge, self.roles_file)["model"],
                "judge_route": route, "judge_why": str(j.get("why") or "")[:200]}

    # ----- 4. report -----
    def trial_facts(self, cp: dict) -> dict:
        """The batch's trial cases as the files say: proposed (ids in cases/proposed/<batch>.jsonl) and ran (those
        ids with at least one row that ended without an error)."""
        f = Path(cp.get("trial_file") or self.root / "cases" / "proposed" / f"{cp['batch']}.jsonl")
        proposed = [str(c["id"]) for c in read_jsonl(f) if c.get("id")]
        done = {r.get("case") for r in cp.get("rows") or [] if r.get("trial") and not r.get("error")}
        return {"file": f"cases/proposed/{f.name}", "proposed": proposed,
                "ran": [i for i in proposed if i in done]}

    def ask_bank_add(self, cp: dict, facts: dict) -> None:
        """One cfg-yes item to bank the trial cases that actually ran, with their count and ids. Nothing to ask when
        none ran (a re-run of this step queues nothing new: the same open item is not added twice)."""
        if not facts["ran"]:
            return
        n, p = len(facts["ran"]), len(facts["proposed"])
        self.yes.add("bank_add", f"add {n} trial case{'s' if n != 1 else ''} to the bank: {', '.join(facts['ran'])} "
                                 f"({facts['file']}: {p} proposed, {n} ran)",
                     "they ran only as trial cases in this batch; the bank changes only with your yes", cp["batch"])

    def finish(self, cp: dict) -> None:
        history = self.history()
        prev = history[-1] if history else None
        summ = summarize(cp["rows"])
        if cp.get("ladder"):
            self.feed_ladder(cp)
        cp["trials"] = facts = self.trial_facts(cp)
        self.ask_bank_add(cp, facts)
        if cp.get("pool") and "pool_reassess" not in cp:    # once, also across a crash resume
            pool = self.pool()
            ids = [it.get("pool") for it in cp["items"] if it.get("pool")]
            last = pool.record(cp["rows"], ids, cp["batch"])
            cp["pool_reassess"] = self.pool_reassess(cp["batch"], last, pool)
            self.save(cp)
        end = self.now()
        cp["ended"] = _iso(end)
        text = self.report_text(cp, summ, prev)
        rpath = atomic_write(self.root / "reports" / f"report-{cp['batch']}.md", scrub(text))
        already = any(h.get("batch") == cp["batch"] for h in history)    # a crash resume after the append
        if not already:
            self.post(f"report-{cp['batch']}.md", text)
        entry = {"batch": cp["batch"], "started": cp["started"], "ended": cp["ended"], "profile": cp["profile"],
                 "subject": cp["subject"], "free": bool(cp.get("free")), "arms_pass": summ["arms"],
                 "by_area": summ["by_area"], "failed_cases": summ["failed_cases"], "open": summ["open"],
                 "errors": summ["errors"], "trial_cases": len(facts["proposed"]),
                 "trial_cases_ran": len(facts["ran"]),
                 "cases": len(cp["items"]), "cost_usd": cp.get("cost_usd", 0.0), "calls": cp.get("calls", 0),
                 "tokens_in": cp.get("tokens_in", 0), "tokens_out": cp.get("tokens_out", 0),
                 "simulated_rows": summ["simulated"], "report": str(rpath), "planned_by": cp.get("planned_by")}
        if cp.get("ladder"):
            entry["ladder"] = True
        if summ.get("phone"):
            entry["phone"] = summ["phone"]              # a commands batch: the phone's own code coverage
        if not already:                                 # a crash resume never adds it (or posts it) twice
            append_jsonl(self.root / "history.jsonl", entry)
        cp["status"] = "done"
        self.save(cp)                                   # if the unlink below fails, the next cycle starts a new batch
        bdir = self.root / "batches" / cp["batch"]
        write_json(bdir / "checkpoint.done.json", cp)
        with contextlib.suppress(OSError):
            (self.root / "checkpoint.json").unlink()
        self.ctl.update(batch=None, last_report=str(rpath))
        self.log("info", "batch_done", batch=cp["batch"], rows=len(cp["rows"]), cost_usd=cp.get("cost_usd", 0.0),
                 report=rpath.name)

    def report_text(self, cp: dict, s: dict, prev: dict | None) -> str:
        arms = s["arms"]

        def rate(a):
            d = arms.get(a) or {}
            return f"{d.get('passes', 0)}/{d.get('n', 0)}" + (f" ({round(100 * d['passes'] / d['n'])}%)" if d.get("n") else "")

        split = [arms.get(a) for a in ("C", "D") if arms.get(a)]
        solo = [arms.get(a) for a in ("A", "B") if arms.get(a)]
        sp = (sum(d["passes"] for d in split), sum(d["n"] for d in split))
        so = (sum(d["passes"] for d in solo), sum(d["n"] for d in solo))
        if sp[1] and so[1]:
            better = sp[0] / sp[1] - so[0] / so[1]
            verdict = ("split (C/D) beat solo (A/B)" if better > 0.05 else "solo (A/B) beat split (C/D)"
                       if better < -0.05 else "split and solo were about even")
        else:
            verdict = "too few graded answers to compare split and solo"
        sim = (" (all rows are stand-ins: simulated, nothing promotes)"
               if splitarms.model_rows(cp["rows"]) and s["simulated"] == len(splitarms.model_rows(cp["rows"])) else "")
        L = [f"# Split loop report {cp['batch']}", "",
             f"**Verdict:** {verdict}; split {sp[0]}/{sp[1]}, solo {so[0]}/{so[1]} on {len(cp['items'])} cases"
             f"{sim}. ${float(cp.get('cost_usd') or 0):.2f} spent.", "",
             "## What we tested",
             f"- Profile: {cp['profile']} (subject {cp['subject']})" + (", then the free Groq-only profile (arms A, B, D)"
                                                                        if cp.get("free") else "") + f"; arms {cp['arms']}.",
             f"- Cases: {len(cp['items'])}: " + ", ".join(f"{it['case']['id']} ({it['why']})" for it in cp["items"]) + ".",
             f"- Focus: {', '.join(cp['plan'].get('focus_areas') or []) or 'rotation'}; planned by {cp.get('planned_by')}.",
             *([f"- Pool: day {cp['pool']['day']}, day seed {cp['pool']['day_seed']}, batch seed "
                f"{cp['pool']['batch_seed']}; arm orders " + ", ".join(f"{i} {o}" for i, o in
                                                                       cp['pool']['arm_orders'].items()) + "."]
               if cp.get("pool") else []),
             trial_line(cp.get("trials") or self.trial_facts(cp)),
             "", "## Results"]
        for a in ("A", "B", "C", "D"):
            if a in arms:
                L.append(f"- Arm {a}: {rate(a)} pass")
        for area, d in sorted(s["by_area"].items()):
            L.append(f"- {area}: {d['passes']}/{d['n']} pass")
        L.append(f"- Open (not graded): {s['open']}; errors: {s['errors']}; simulated rows: {s['simulated']} of "
                 f"{len(splitarms.model_rows(cp['rows']))}.")
        if s.get("phone"):                              # a commands batch: the phone's own code, apart from the model
            L += ["", "## Phone path (no model; not in the results above)"]
            L += [f"- {x}" for x in splitarms.phone_lines(s["phone"])]
        if cp.get("ladder"):
            L += [""] + ladder.limits_lines(ladder.load(self.root), cp.get("ladder_models") or [],
                                            cp.get("ladder_areas") or [], self.cfg.get("main_chat_needs") or {},
                                            self.cfg.get("n30_model"))
        L += ["", "## What got better"]
        if prev and prev.get("arms_pass"):
            got = []
            for a in ("A", "B", "C", "D"):
                n0, p0 = (prev["arms_pass"].get(a) or {}).get("n", 0), (prev["arms_pass"].get(a) or {}).get("passes", 0)
                n1, p1 = (arms.get(a) or {}).get("n", 0), (arms.get(a) or {}).get("passes", 0)
                if n0 and n1:
                    d = round(100 * (p1 / n1 - p0 / n0))
                    got.append(f"- Arm {a}: {d:+d} points against batch {prev.get('batch')}")
            L += got or ["- Nothing comparable with the last batch."]
        else:
            L.append("- First batch: nothing to compare yet.")
        L += ["", "## Problems"]
        probs = ([f"- Failed: {', '.join(s['failed_cases'])}"] if s["failed_cases"] else []) + \
                [f"- {n}" for n in cp.get("notes") or []] + [f"- Plan check: {p}" for p in cp.get("plan_problems") or []]
        if s["errors"]:
            probs.append(f"- {s['errors']} rows ended in an error.")
        L += probs or ["- None."]
        L += ["", "## Decisions",
              f"- Next focus: {', '.join(cp['plan'].get('focus_areas') or []) or 'rotation'}.",
              f"- Subjects to try next: {', '.join(cp['plan'].get('subject_models') or []) or 'rotation'}."]
        if cp.get("free"):
            L.append(f"- Ran on the free Groq-only profile: {cp.get('free_why') or 'the paid API was not usable'}.")
        if cp["plan"].get("prompt_changes"):
            L.append(f"- {len(cp['plan']['prompt_changes'])} prompt change(s) filed as proposals only "
                     f"(proposals/{cp['batch']}-prompts.md).")
        if (cp.get("trials") or {}).get("ran"):
            L.append("- New cases ran as trial cases only; the bank is unchanged.")
        rem = self.remaining()
        L += ["", "## Tokens and $",
              f"- This batch: ${float(cp.get('cost_usd') or 0):.4f}, {cp.get('calls', 0)} Claude calls, "
              f"{cp.get('tokens_in', 0)} tokens in, {cp.get('tokens_out', 0)} out.",
              f"- Split loop in all: ${self.spent():.2f} (no cap of ours)" +
              (("; claudeapi ledger left: " + ", ".join(f"{k} ${float(v):.2f}" for k, v in sorted(rem.items())))
               if rem else "") + "."]
        if cp.get("pool_reassess"):
            L.append(taskpool.report_line(cp["pool_reassess"]))
        L += ["", "## Questions and decisions for you"]
        open_ = self.yes.open_items()
        L += [f"- {d['id']} ({d['kind'].replace('_', ' ')}): {d['what']}."
              for d in open_] or ["- None. The loop goes on by itself."]
        if open_:
            L.append("- cfg answers these in the project chat, not here. The loop keeps going without them.")
        return "\n".join(L) + "\n"


BANK_WORD = re.compile(r"\bbank\b|\bbanks\b|\bbanked\b|\bbanking\b", re.I)
CASE_WORD = re.compile(r"\b(?:trial|proposed|new|fresh|made[- ]up)\b.{0,30}\b(?:cases?|tasks?|ideas?)\b|\bcases?\b|\bcase ideas?\b",
                       re.I)


def about_trials(y: dict) -> bool:
    """A planner yes item about banking trial / new cases: the loop asks that itself, from the files (N5).
    Only items of kind bank_add / other are filtered, so a real model_swap or locked_target item is never dropped."""
    kind = y.get("kind")
    if kind == "bank_add":
        return True
    if kind not in (None, "", "other"):
        return False
    what = str(y.get("what") or "")
    return bool(BANK_WORD.search(what) and CASE_WORD.search(what))


def trial_line(facts: dict) -> str:
    p, r = facts.get("proposed") or [], facts.get("ran") or []
    if not p:
        return "- Trial cases (made up, not in the bank): none proposed, 0 ran."
    return (f"- Trial cases (made up, not in the bank): {len(p)} proposed ({', '.join(p)}), {len(r)} ran"
            + (f" ({', '.join(r)})" if r else "") + ".")


def append_text(path, text: str) -> None:
    p = _no_drive_path_here(Path(path))
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def summarize(rows: list[dict]) -> dict:
    """Pass rates per arm and area of the rows that score the model. A commands batch's phone-code rows (the rule
    table and code paths), app gaps and unreachable goals are left out of those and counted under "phone"."""
    arms: dict = {}
    by_area: dict = {}
    failed: list[str] = []
    phone = splitarms.phone_summary(rows)
    rows = splitarms.model_rows(rows)
    for r in rows:
        if r.get("pass") is None:
            continue
        a = arms.setdefault(r.get("arm"), {"n": 0, "passes": 0})
        b = by_area.setdefault(str(r.get("area")), {"n": 0, "passes": 0})
        a["n"] += 1
        b["n"] += 1
        if r["pass"]:
            a["passes"] += 1
            b["passes"] += 1
        elif r.get("case") not in failed:
            failed.append(r.get("case"))
    out = {"arms": arms, "by_area": by_area, "failed_cases": failed,
           "open": sum(1 for r in rows if r.get("pass") is None and not r.get("error")),
           "errors": sum(1 for r in rows if r.get("error")),
           "simulated": sum(1 for r in rows if r.get("simulated"))}
    if phone:
        out["phone"] = phone
    return out


# ---------- the service ----------
def _beater(loop: AutoLoop, stop: threading.Event, every: float = 30.0) -> None:
    """Keeps the heartbeat fresh while a long case runs, but only while the main loop makes progress (a hung loop
    goes stale and the watchdog restarts it)."""
    while not stop.wait(every):
        if loop.now() - loop.progress_at < STALL_S:
            with contextlib.suppress(Exception):
                loop.ctl.beat()


def _rest(loop, clock) -> None:
    """Wait loop.wait_s between turns in short slices. During a long rest (an hour between batches) the inbox is
    still read, the heartbeat thread is told the loop is alive (so the watchdog never takes a rest for a hang), and
    a stop or pause ends the rest at once."""
    idle = max(0.5, float(loop.cfg.get("idle_s", 5.0)))
    wait = max(0.5, float(loop.wait_s))
    if wait <= idle:
        clock.sleep(wait)
        return
    end = clock.time() + wait
    while True:
        left = end - clock.time()
        if left <= 0:
            return
        clock.sleep(min(left, idle))
        with contextlib.suppress(Exception):
            loop.read_inbox()
            loop.progress()
            if loop.ctl.state()["state"] != "playing":
                return


def run(root=None, *, once: bool = False, api=None, clock=time, max_turns: int | None = None, port="env",
        **opts) -> int:
    """The service main loop. once: one turn (a full batch cycle when playing). Returns 0, also when another copy
    already runs. opts go to AutoLoop (dry, ads_for, bank, config_path, failures, devices, settings, outbox)."""
    root = _no_drive_path_here(Path(root) if root else default_root())
    root.mkdir(parents=True, exist_ok=True)
    log = Log(root, clock=clock)
    inst = Instance(root, _port() if port == "env" else port, clock=clock)
    if not inst.acquire():
        log("info", "already_running", port=inst.port)
        return 0
    stop = threading.Event()
    with contextlib.suppress(Exception):                # beat before AutoLoop init, so the watchdog sees a live start
        Control(root, clock=clock).beat(pid=os.getpid())
    try:
        loop = AutoLoop(root, api=api, clock=clock, **opts)
        log("info", "service_start", pid=os.getpid(), state=loop.ctl.state()["state"], dry=loop.dry)
        if not once:
            threading.Thread(target=_beater, args=(loop, stop), daemon=True, name="autoloop-beat").start()
        turns = 0
        while True:
            turns += 1
            loop.turn()
            if once or (max_turns is not None and turns >= max_turns):
                break
            _rest(loop, clock)
        return 0
    except Exception as e:                              # noqa: BLE001 - logged; the watchdog starts a new copy
        log("error", "service_failed", err=f"{type(e).__name__}: {e}")
        return 0
    finally:
        stop.set()
        with contextlib.suppress(Exception):            # a pid left in control.json is never a kill target
            ctl = Control(root, clock=clock)
            if ctl.state().get("pid") == os.getpid():
                ctl.update(pid=None)
        inst.release()


# ---------- watchdog ----------
def pythonw() -> str:
    exe = Path(sys.executable)
    w = exe.with_name("pythonw.exe")
    return str(w if os.name == "nt" and w.exists() else exe)


def start_service(log=None) -> bool:
    """Start the loop hidden: the scheduled task first (so it runs under it), else pythonw directly."""
    here = Path(__file__).resolve().parents[1]
    if os.name == "nt":
        try:
            r = subprocess.run(["schtasks", "/Run", "/TN", TASK_NAME], capture_output=True, timeout=30,
                               creationflags=NO_WINDOW)
            if r.returncode == 0:
                return True
        except (OSError, subprocess.SubprocessError):
            pass
    args = [pythonw(), str(here / "run_splitloop.pyw")]
    for flags in ((NO_WINDOW | DETACHED | BREAKAWAY), (NO_WINDOW | DETACHED)):
        try:
            subprocess.Popen(args, cwd=str(here), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, creationflags=flags, close_fds=True)
            return True
        except OSError:
            continue
    if log:
        log("error", "start_failed")
    return False


def kill(pid) -> None:
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return
    if pid == os.getpid() or not pid_alive(pid):
        return
    if os.name == "nt":
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True, timeout=30,
                           creationflags=NO_WINDOW)
    else:
        import signal
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGTERM)


def watchdog(root=None, *, clock=time, spawn=start_service, killer=kill, stale_s: float = STALE_HEARTBEAT_S,
             is_ours=is_loop_process, port="env", grace_s: float = START_GRACE_S) -> str:
    """Every 5 minutes (scheduled task): a playing loop whose heartbeat is older than 3 minutes is killed and
    started again. A loop that isn't running at all is started too (stopped or paused, it only reads the inbox), so
    a play from the app or Discord is picked up. Only the pid in loop.lock is ever killed, and only when is_ours()
    proves it is the loop (same creation time); a copy that started in the last grace_s, or after the last
    heartbeat, is left to start up."""
    root = _no_drive_path_here(Path(root) if root else default_root())
    port = _port() if port == "env" else port
    ctl = Control(root, clock=clock)
    log = Log(root, clock=clock)
    s = ctl.state()
    hb = float(s.get("heartbeat") or 0)
    age = clock.time() - hb
    if hb and age <= stale_s:
        return "ok"
    lock = read_json(root / "loop.lock", {}) or {}
    lock = lock if isinstance(lock, dict) else {}
    pid = lock.get("pid")
    ours = bool(pid) and pid != os.getpid() and is_ours(pid, lock)
    started = float(lock.get("at_s") or 0)
    if ours and started and (started > hb or clock.time() - started < grace_s):
        return "starting"                               # a fresh copy that has not beaten yet: leave it be
    held = ours or port_held(port)
    if s["state"] == "playing":
        if ours:
            killer(pid)
            log("warn", "watchdog_kill", pid=pid, age_s=int(age))
        elif held:                                      # something holds the guard port, but not provably the loop
            log("warn", "watchdog_unverified", pid=pid, age_s=int(age) if hb else "never")
            return "unverified"
        spawn(log)
        log("warn", "watchdog_restart", age_s=int(age) if hb else "never")
        return "restarted"
    if held:
        return "idle"
    spawn(log)
    log("info", "watchdog_start", state=s["state"])
    return "started"


# ---------- CLI ----------
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m split.autoloop", description="The always-on split test loop.")
    ap.add_argument("cmd", choices=("play", "stop", "pause", "status", "run", "watchdog"))
    ap.add_argument("--once", action="store_true", help="run: one turn, then exit")
    ap.add_argument("--dry", action="store_true", help="run: offline (fake Claude, scripted adapters)")
    ap.add_argument("--root", help="default C:\\Geeg\\split (env GEEG_SPLIT_ROOT)")
    ap.add_argument("--by", default="cli")
    ap.add_argument("--reason", default="")
    a = ap.parse_args(argv)
    root = Path(a.root) if a.root else None
    if a.cmd == "run":
        return run(root, once=a.once, **({"dry": True} if a.dry else {}))
    if a.cmd == "watchdog":
        print(watchdog(root))
        return 0
    ctl = Control(root)
    if a.cmd == "play":
        ctl.play(a.by)
    elif a.cmd == "stop":
        ctl.stop(a.by)
    elif a.cmd == "pause":
        ctl.pause(a.by, a.reason or "paused by hand")
    print(json.dumps(ctl.state(), indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
