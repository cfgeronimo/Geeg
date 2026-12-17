"""Training-ready records of finished worker jobs (docs/SWARM_WORKER_DESIGN.md 3.14, D23; build step 23).

Behind the `train_log` switch (`trainlog.on`, `trainlog.off`; off by default). While it is on, the hub calls
`from_hub` when a worker job finishes, and one `train_record.v1` line (the job's `worker_result.v1` plus a case
ref) is appended to <root>/<UTC date>.jsonl. Root: GEEG_TRAINLOG, else <GEEG_ROOT>\\trainlog (C:\\Geeg\\trainlog).
Laptop only: nothing here sends anything anywhere, and there is no training code. A fine-tune is a cfg-yes
proposal (YES_KINDS `fine_tune`, `propose`), never a run.

A record is never written for (each counted by reason in <root>/counts.json, with no id and no text):
  - a held-out or select job: the hub's own record decides (stored split, the case id against heldout.ids,
    final.ids, select.ids and evalloop's heldout.json now; the ids files win over any body; a body's "split" is
    never read), and the held-out lane;
  - a tainted job (the result or the task says tainted, taint_from is set, or an injection was seen);
  - cfg's own live requests (lane shadow);
  - a run that did not finish (preempted, memguard, cancelled);
  - a record holding a 30-character run of a held-out or select prompt (Guard.leaks);
  - a record the privacy screen refuses (personal tag or source, email, phone number, address, deny-list name);
  - a record that does not validate (train_record.v1 and its worker_result.v1).
Reading (`records`, `pairs`, `stats`, `propose`) applies the same checks again with the ids files as they are now,
so an id added to heldout.ids after its job was logged is never used.

    py trainlog.py stats [--root DIR]          record counts per day and skip counts
    py trainlog.py check [--root DIR]          every line re-checked; exit 1 if any line fails
    py trainlog.py pairs [--root DIR]          DPO pairs (a failed and a passed record on the same case)
    py trainlog.py propose --baseline TEXT --phones P1,P5 [--yes-root DIR] [--root DIR]
                                               a fine_tune item in the cfg-yes queue (counts only)
Standard library only.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import worker_schemas as ws  # noqa: E402

SCHEMA = "train_record.v1"
SWITCH = "train_log"
PROTECTED = ("heldout", "select")
NOT_FINISHED = ("preempted", "memguard", "cancelled")
MAX_TEXT = 50000
_QUANT = re.compile(r"(?i)(?:^|[-_.])((?:i?q\d(?:_[a-z0-9]+)*)|f16|bf16|fp16|f32)$")

CASE_REF = ws._obj({"id": ws.STR_OR_NULL, "area": ws.STR_OR_NULL,
                    "level": {"type": ["integer", "null"], "minimum": 1, "maximum": 5},
                    "split": {"const": "train"}}, ["id", "split"])
TRAIN_RECORD = ws._obj({
    "schema": {"const": SCHEMA}, "id": ws._s(pattern="^tr-[0-9a-f]{16}$"), "at": ws._s(min_len=1),
    "job": ws._s(min_len=1), "phone": ws.STR, "lane": ws.STR, "type": ws.STR, "template": ws.STR_OR_NULL,
    "model": ws.STR_OR_NULL, "quant": ws.STR_OR_NULL, "case": CASE_REF,
    "prompt": ws._s(MAX_TEXT, min_len=1), "completion": ws._s(MAX_TEXT), "lessons": ws.STRS,
    "tests": ws.STR_OR_NULL, "verified": ws.BOOL, "graded": ws.BOOL,
    "seconds": {"type": ["number", "null"]}, "tokens_in": {"type": ["integer", "null"], "minimum": 0},
    "tokens_out": {"type": ["integer", "null"], "minimum": 0}, "correction": ws.STR_OR_NULL,
    "pref": {"type": ["string", "null"], "enum": ["chosen", "rejected", None]},
    "worker_result": {"type": "object"},
}, ["schema", "id", "at", "job", "phone", "lane", "type", "case", "prompt", "completion", "verified", "graded",
    "worker_result"])
CORRECTION = ws._obj({"schema": {"const": "train_correction.v1"}, "job": ws._s(min_len=1), "at": ws._s(min_len=1),
                      "model": ws.STR, "answer": ws._s(MAX_TEXT, min_len=1)},
                     ["schema", "job", "at", "model", "answer"])
CORRECTIONS = "corrections.jsonl"
COUNTS = "counts.json"


def default_root() -> Path:
    env = os.environ.get("GEEG_TRAINLOG")
    if env:
        return Path(env)
    return Path(os.environ.get("GEEG_ROOT", r"C:\Geeg")) / "trainlog"


def quant_of(model) -> str | None:
    m = _QUANT.search(str(model or ""))
    return m.group(1).lower() if m else None


def _json(x) -> dict:
    if isinstance(x, dict):
        return x
    try:
        d = json.loads(x or "{}")
    except (TypeError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def _int(v):
    try:
        return None if v is None or isinstance(v, bool) else max(0, int(v))
    except (TypeError, ValueError):
        return None


def _num(v):
    try:
        return None if v is None or isinstance(v, bool) else float(v)
    except (TypeError, ValueError):
        return None


def _iso(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


# ---------------------------------------------------------------- building a record

def worker_result(body: dict, job: str, phone: str, model, status: str, verified: bool) -> dict:
    """The job's worker_result.v1: the phone's own when it sent one (the laptop's verified wins), else built from
    the older result body. Only schema fields are kept (no memory, used, split or anything else)."""
    keep = set(ws.WORKER_RESULT["properties"])
    if body.get("schema") == "worker_result.v1":
        wr = {k: v for k, v in body.items() if k in keep}
    else:
        wr = {"schema": "worker_result.v1", "answer": str(body.get("answer") or body.get("result") or "")}
        for src, dst, conv in (("seconds", "seconds", _num), ("prompt_tokens", "tokens_in", _int),
                               ("gen_tokens", "tokens_out", _int), ("tokens_in", "tokens_in", _int),
                               ("tokens_out", "tokens_out", _int), ("cpu_c", "max_cpu_c", _num)):
            v = conv(body.get(src))
            if v is not None:
                wr[dst] = v
        for k in ("drafts", "chosen", "rule", "repairs", "self_check", "unsure", "docs", "lessons_used",
                  "inject_seen", "planned_s"):
            if k in body:
                wr[k] = body[k]
    wr.update({"job": job, "phone": phone, "model": model, "status": status, "verified": bool(verified),
               "tainted": False})
    wr["answer"] = str(wr.get("answer") or "")[:MAX_TEXT]
    return wr


def tainted(body: dict, extra: dict) -> bool:
    if body.get("tainted") or extra.get("tainted") or extra.get("taint_from") or body.get("taint_from"):
        return True
    try:
        return int(body.get("inject_seen") or 0) > 0
    except (TypeError, ValueError):
        return True


def build(task: dict, body: dict, phone: str, split: str, now: float | None = None) -> tuple[dict | None, str]:
    """(record, "") or (None, reason). task is the hub's agent_tasks row as a dict (its split, lane, extra, prompt
    are the hub's own); split is the hub's verdict (agent_hub.split_of) for that row."""
    now = time.time() if now is None else now
    extra = _json(task.get("extra"))
    lane = str(task.get("lane") or "real")
    if split in PROTECTED or lane == "heldout" or str(task.get("split") or "train") in PROTECTED:
        return None, split if split in PROTECTED else "heldout"
    if lane == "shadow":
        return None, "shadow"
    if tainted(body, extra):
        return None, "tainted"
    state = str(task.get("state") or "")
    status = str(body.get("status") or "")
    if state in NOT_FINISHED or status in NOT_FINISHED or body.get("preempted") or body.get("cancelled"):
        return None, "unfinished"
    if status not in ("done", "failed", "timeout", "refused"):
        status = "done" if body.get("ok") else "failed"
    graded = bool(extra.get("expect") or extra.get("hidden_tests") or task.get("type") == "check")
    verified = bool(body.get("verified"))
    job = str(task.get("id"))
    from split import heldout
    cid = heldout.case_view(extra).get("id")
    level = extra.get("level")
    case = {"id": cid, "area": str(extra["area"]) if extra.get("area") else None,
            "level": level if isinstance(level, int) and not isinstance(level, bool) and 1 <= level <= 5 else None,
            "split": "train"}
    lessons = []
    for ls in extra.get("lessons") or body.get("lessons_used") or ():
        lid = ls.get("id") if isinstance(ls, dict) else ls
        if isinstance(lid, str) and lid and lid not in lessons:
            lessons.append(lid)
    tests = extra.get("hidden_tests") or extra.get("tests")
    model = task.get("model") or body.get("model")
    wr = worker_result(body, job, phone, model, status, verified)
    rec = {"schema": SCHEMA, "id": "tr-" + hashlib.sha256(f"{job}|{phone}|{now}".encode()).hexdigest()[:16],
           "at": _iso(now), "job": job, "phone": str(phone), "lane": lane, "type": str(task.get("type") or ""),
           "template": task.get("template"), "model": model, "quant": quant_of(model), "case": case,
           "prompt": str(task.get("prompt") or "")[:MAX_TEXT], "completion": wr["answer"], "lessons": lessons,
           "tests": str(tests) if tests else None, "verified": verified, "graded": graded,
           "seconds": wr.get("seconds"), "tokens_in": wr.get("tokens_in"), "tokens_out": wr.get("tokens_out"),
           "correction": None, "pref": ("chosen" if verified else "rejected") if graded and cid else None,
           "worker_result": wr}
    return rec, ""


# ---------------------------------------------------------------- the checks (write and read)

def errors(rec) -> list[str]:
    """train_record.v1 schema errors plus its worker_result.v1 contract; [] means valid."""
    if not isinstance(rec, dict):
        return ["$: expected an object"]
    errs = ws.validate(rec, schema=TRAIN_RECORD)
    wr = rec.get("worker_result")
    if isinstance(wr, dict):
        errs += [f"$.worker_result{e[1:]}" for e in ws.check(wr, name="worker_result.v1")]
        if str(wr.get("job")) != str(rec.get("job")):
            errs.append("$.worker_result.job: not the record's job")
        if wr.get("tainted"):
            errs.append("$.worker_result.tainted: a tainted job is never logged")
    return errs


def refuse(rec, guard, names=None) -> str | None:
    """Why rec must not be in the dataset (with the ids files as they are now), or None."""
    import privacy
    if errors(rec):
        return "invalid"
    if guard is not None:
        cid = (rec.get("case") or {}).get("id")
        if cid is not None and guard.protected({"id": str(cid)}):
            return guard.split({"id": str(cid)})
        if str(rec.get("job")) in guard.ids():
            return "heldout"
        if guard.leaks(rec):
            return "leak"
    if rec.get("lane") in ("heldout", "shadow") or (rec.get("case") or {}).get("split") != "train":
        return "heldout"
    if privacy.screen(rec, names) is not None:
        return "privacy"
    return None


class TrainLog:
    """The dataset folder. guard: split.heldout.Guard (the ids files win); names: deny list (None reads the
    laptop's own); clock for tests."""

    def __init__(self, root=None, guard=None, names=None, clock=time.time):
        self.root = Path(root) if root is not None else default_root()
        self.guard, self.names, self.clock = guard, names, clock

    def _count(self, day: str, reason: str) -> None:
        p = self.root / COUNTS
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            d = {}
        d.setdefault(day, {})
        d[day][reason] = int(d[day].get(reason, 0)) + 1
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, sort_keys=True), encoding="utf-8")
        os.replace(tmp, p)

    def counts(self) -> dict:
        try:
            return json.loads((self.root / COUNTS).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def write(self, rec: dict | None, reason: str = "") -> str:
        """Append rec when every check passes; returns "written" or the reason it was not."""
        now = self.clock()
        day = time.strftime("%Y-%m-%d", time.gmtime(now))
        self.root.mkdir(parents=True, exist_ok=True)
        why = reason or ("invalid" if rec is None else refuse(rec, self.guard, self.names))
        if why:
            self._count(day, why)
            return why
        with open(self.root / f"{day}.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False, sort_keys=True) + "\n")
        self._count(day, "written")
        return "written"

    def correct(self, job, answer: str, model: str) -> str:
        """Opus's corrected answer for a logged train job (read back into its record's `correction`)."""
        now = self.clock()
        doc = {"schema": "train_correction.v1", "job": str(job), "at": _iso(now), "model": str(model),
               "answer": str(answer or "")[:MAX_TEXT]}
        import privacy
        if ws.validate(doc, schema=CORRECTION):
            return "invalid"
        if self.guard is not None and (str(job) in self.guard.ids() or self.guard.leaks(doc)):
            return "heldout"
        if privacy.screen(doc, self.names) is not None:
            return "privacy"
        self.root.mkdir(parents=True, exist_ok=True)
        with open(self.root / CORRECTIONS, "a", encoding="utf-8") as f:
            f.write(json.dumps(doc, ensure_ascii=False, sort_keys=True) + "\n")
        return "written"

    def files(self) -> list[Path]:
        return sorted(p for p in self.root.glob("*.jsonl")
                      if re.fullmatch(r"\d{4}-\d{2}-\d{2}\.jsonl", p.name)) if self.root.exists() else []

    def lines(self):
        """(file, line number, parsed or None) for every line of every day file."""
        for p in self.files():
            for i, ln in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
                if not ln.strip():
                    continue
                try:
                    yield p, i, json.loads(ln)
                except ValueError:
                    yield p, i, None

    def records(self) -> list[dict]:
        """Every record that still passes every check now (ids files read again), with its correction."""
        if self.guard is not None:
            self.guard.refresh()
        fixes = {}
        try:
            for ln in (self.root / CORRECTIONS).read_text(encoding="utf-8").splitlines():
                try:
                    d = json.loads(ln)
                except ValueError:
                    continue
                if isinstance(d, dict) and not ws.validate(d, schema=CORRECTION):
                    fixes[d["job"]] = d["answer"]
        except OSError:
            pass
        out = []
        for _, _, rec in self.lines():
            if rec is None or refuse(rec, self.guard, self.names):
                continue
            if rec["job"] in fixes:
                rec = dict(rec, correction=fixes[rec["job"]])
                if refuse(rec, self.guard, self.names):
                    rec = dict(rec, correction=None)
            out.append(rec)
        return out

    def check(self) -> list[str]:
        """One line per stored line that fails a check now (file:line reason); [] means the whole dataset passes."""
        if self.guard is not None:
            self.guard.refresh()
        bad = []
        for p, i, rec in self.lines():
            why = "not json" if rec is None else refuse(rec, self.guard, self.names)
            if why:
                bad.append(f"{p.name}:{i} {why}")
        return bad

    def pairs(self) -> list[dict]:
        """DPO pairs: on the same case and template type, a failed (rejected) and a passed (chosen) record."""
        by: dict = {}
        for r in self.records():
            cid = (r.get("case") or {}).get("id")
            if r.get("pref") and cid:
                by.setdefault((cid, r["type"]), {"chosen": [], "rejected": []})[r["pref"]].append(r)
        out = []
        for (cid, t), d in sorted(by.items()):
            for c, rj in zip(d["chosen"], d["rejected"]):
                out.append({"case": cid, "type": t, "chosen": c["id"], "rejected": rj["id"]})
        return out

    def stats(self) -> dict:
        recs = self.records()
        days: dict = {}
        for r in recs:
            days[r["at"][:10]] = days.get(r["at"][:10], 0) + 1
        return {"records": len(recs), "verified": sum(1 for r in recs if r["verified"]), "pairs": len(self.pairs()),
                "per_day": days, "counts": self.counts()}

    def propose(self, yes_root, baseline: str, phones, batch: str | None = None) -> str | None:
        """A fine_tune item for cfg (split/autoloop.CfgYes): record count, the held-out baseline, the phones that
        would get new weights. Counts only, no task text. Nothing is trained here."""
        from split import autoloop
        st = self.stats()
        what = (f"Fine-tune from train_log: {st['records']} records ({st['verified']} verified, {st['pairs']} DPO "
                f"pairs); held-out baseline {str(baseline)[:80]}; new weights for {', '.join(map(str, phones))}")
        why = "train_log records only (held-out, select, tainted and personal excluded); no training code runs here"
        return autoloop.CfgYes(yes_root).add("fine_tune", what, why, batch)


# ---------------------------------------------------------------- the hub's hook

def from_hub(hub, w: dict, task, body: dict, root=None, now: float | None = None) -> str:
    """Called by agent_hub.result when the train_log switch is on: one record for this finished job, or a count of
    why not. Never raises into the hub (the caller wraps it too)."""
    t = dict(task) if task is not None else {}
    split = hub.split_of(t)  # the hub's own record and the ids files now; the body's "split" is never read
    if hub.no_memory(t) == "tainted":
        split, reason = "train", "tainted"
    else:
        reason = ""
    rec, why = build(t, body, w.get("id", ""), split, now)
    log = TrainLog(root if root is not None else getattr(hub, "trainlog_root", None), hub.guard,
                   clock=(lambda: now) if now is not None else time.time)
    return log.write(rec, reason or why)


# ---------------------------------------------------------------- command line

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="trainlog.py", description="train_log records (design 3.14, step 23)")
    ap.add_argument("cmd", choices=("stats", "check", "pairs", "propose"))
    ap.add_argument("--root", default=None)
    ap.add_argument("--bank", default=None)
    ap.add_argument("--baseline", default="")
    ap.add_argument("--phones", default="")
    ap.add_argument("--yes-root", default=None)
    a = ap.parse_args(argv)
    from split import heldout
    import agent_hub
    log = TrainLog(a.root, heldout.Guard(a.bank or agent_hub.BANK))
    if a.cmd == "stats":
        print(json.dumps(log.stats(), indent=1, sort_keys=True))
    elif a.cmd == "check":
        bad = log.check()
        print("\n".join(bad) if bad else "ok: every record passes")
        return 1 if bad else 0
    elif a.cmd == "pairs":
        print(json.dumps(log.pairs(), indent=1))
    else:
        if not a.baseline or not a.phones or not a.yes_root:
            ap.error("propose needs --baseline, --phones and --yes-root")
        print(log.propose(a.yes_root, a.baseline, [p for p in a.phones.split(",") if p]) or "already open")
    return 0


if __name__ == "__main__":
    sys.exit(main())
