"""Swarm split: the one held-out guard (docs/SWARM_WORKER_DESIGN.md section 3.8), shared by the limit ladder and
the normal autoloop batches (case selection, planner rerun ids, steered reruns and trials).

A case is held out, and never drawn, when any of these holds:
  - its id is listed in <bank>/worker/heldout.ids or <bank>/worker/final.ids (one id per line; the ids files win
    over the case body: a body claiming split "train" for a listed id is still held out);
  - its id is in evalloop's frozen heldout.json ({fingerprint: id}), read from evalloop's own folder (the testfarm
    data folder: GEEG_SANDBOX_ROOT when set, else D:\\Geeg\\testfarm on the laptop or <temp>/geeg-testfarm, or the
    "evalloop_root" setting) and from next to the bank (<bank>/../heldout.json);
  - its split or set field is heldout, held-out, held_out or final (any case);
  - a truthy held_out (or heldout) flag;
  - origin starting "generator:" with split heldout or final.

    held_ids(bank, evalloop_root=None) -> set[str]      is_heldout(case, held=()) -> bool
    blocked_ids(cases, held=()) -> set[str]             drop(cases, held=()) -> cases
    select_ids(bank) -> set[str]                        is_select(case, sel=()) -> bool
    split_of(case, held=(), sel=()) -> "heldout" | "select" | "train"
    Guard(bank)  .split(case_or_extra)  .train(...)  .leaks(text)  .scrub_lines(text)
                 .near(text) (5-gram Jaccard, design 3.7 and guard 8)

Select (design 3.8): ids in <bank>/worker/select.ids, or a body whose split/set says select. Select is scored by
laptop code only, so a select case is kept away from the teacher, Fable, GEPA and the shared pool exactly like a
held-out one (Guard.protected). Held-out wins over select; the ids files win over the case body.
Reads only; standard library only.
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from pathlib import Path

HELD_SPLITS = ("heldout", "final")              # after dropping "-", "_" and case
IDS_FILES = ("heldout.ids", "final.ids")
SELECT_FILES = ("select.ids",)
SELECT_SPLITS = ("select",)
PROTECTED = ("heldout", "select")
RUN_CHARS = 30                                  # a 30-character run of a held-out prompt counts as a leak
FROZEN = "heldout.json"


def _norm(v) -> str:
    return str(v or "").replace("-", "").replace("_", "").replace(" ", "").strip().lower()


def is_heldout(case: dict, held=()) -> bool:
    if not isinstance(case, dict):
        return False
    if case.get("id") is not None and str(case.get("id")) in held:     # the ids files win over the body
        return True
    split, st = _norm(case.get("split")), _norm(case.get("set"))
    if split in HELD_SPLITS or st in HELD_SPLITS:
        return True
    if bool(case.get("held_out")) or bool(case.get("heldout")):
        return True
    origin = str(case.get("origin") or "")
    return origin.startswith("generator:") and (split in HELD_SPLITS or st in HELD_SPLITS)


def blocked_ids(cases, held=()) -> set[str]:
    """Every id that must never be drawn: the held set plus the ids of cases whose body says held out."""
    held = {str(i) for i in held or ()}
    return held | {str(c.get("id")) for c in cases or () if isinstance(c, dict) and is_heldout(c, held)}


def drop(cases, held=()) -> list[dict]:
    held = {str(i) for i in held or ()}
    return [c for c in cases or () if not is_heldout(c, held)]


def evalloop_roots(override=None) -> list[Path]:
    """Where evalloop writes heldout.json (evalloop.Loop's root: sandbox.default_root(), or --root)."""
    if override:
        return [Path(override)]
    out = []
    env = os.environ.get("GEEG_SANDBOX_ROOT")
    if env:
        out.append(Path(env))
    if sys.platform == "win32" and Path("D:/Geeg").exists():
        out.append(Path(r"D:\Geeg\testfarm"))
    else:
        out.append(Path(tempfile.gettempdir()) / "geeg-testfarm")
    return out


def read_ids(path) -> set[str]:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        return set()
    return {ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("#")}


def read_frozen(path) -> set[str]:
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    return {str(v) for v in d.values() if v is not None} if isinstance(d, dict) else set()


def held_ids(bank=None, evalloop_root=None) -> set[str]:
    out: set[str] = set()
    if bank:
        b = Path(bank)
        for name in IDS_FILES:
            out |= read_ids(b / "worker" / name)
        out |= read_frozen(b.parent / FROZEN)
    for r in evalloop_roots(evalloop_root):
        out |= read_frozen(r / FROZEN)
    return out


def select_ids(bank=None) -> set[str]:
    out: set[str] = set()
    if bank:
        for name in SELECT_FILES:
            out |= read_ids(Path(bank) / "worker" / name)
    return out


def is_select(case: dict, sel=()) -> bool:
    if not isinstance(case, dict):
        return False
    if case.get("id") is not None and str(case.get("id")) in sel:
        return True
    return _norm(case.get("split")) in SELECT_SPLITS or _norm(case.get("set")) in SELECT_SPLITS


def split_of(case: dict, held=(), sel=()) -> str:
    """heldout, select or train. Held-out first; a listed id beats whatever the body says."""
    held = {str(i) for i in held or ()}
    sel = {str(i) for i in sel or ()}
    if is_heldout(case, held):
        return "heldout"
    if is_select(case, sel):
        return "select"
    return "train"


CASE_KEYS = ("id", "case", "case_id", "suite")


def case_view(rec: dict) -> dict:
    """A task record's extra (or a results row) seen as a case: its id under any of the usual keys, and the split
    marks the laptop wrote. Used by the hub and the teacher with the hub's own record, never a result body."""
    if not isinstance(rec, dict):
        return {}
    out = {k: rec.get(k) for k in ("split", "set", "held_out", "heldout", "origin")}
    for k in CASE_KEYS:
        if rec.get(k) is not None and str(rec.get(k)).strip():
            out["id"] = str(rec.get(k))
            break
    return out


def _squash(text: str) -> str:
    return " ".join(str(text or "").split())


NEAR_JACCARD = 0.5
SHINGLE = 5


def shingles(text, n: int = SHINGLE) -> set[str]:
    """Character 5-grams of the text, lower case, runs of anything but letters and digits as one space (so renamed
    spacing or punctuation does not hide a copy)."""
    t = re.sub(r"[^a-z0-9]+", " ", str(text or "").lower()).strip()
    return {t[i:i + n] for i in range(0, len(t) - n + 1)} if len(t) >= n else ({t} if t else set())


class Guard:
    """The held-out and select guard for one bank (guards 1 to 6 of design 3.8).

    split(rec)        heldout | select | train for a case, a task's extra or a results row (ids files win)
    protected(rec)    True for heldout and select
    leaks(text)       True when text holds a RUN_CHARS run of any held-out or select prompt (whitespace squashed)
    scrub_lines(text) the text without lines naming a protected id or holding such a run (log_triage inputs)
    The ids files (and the bank's case files) are read again at use whenever one of them changed (size, mtime,
    appearing or going away), so a heldout.ids or select.ids written while a coordinator runs protects its old and new
    tasks at once; refresh() reads them again unconditionally. `version` counts the reads."""

    def __init__(self, bank=None, evalloop_root=None, held=None, select=None, texts=None):
        self.bank, self.evalloop_root = bank, evalloop_root
        self._fixed = (held, select, texts)
        self.version = 0
        self._sig = None
        self.refresh()

    def _watched(self) -> list[Path]:
        """Every file whose change must be seen: ids files, frozen heldout.json files, the bank's case files."""
        held, select, texts = self._fixed
        out: list[Path] = []
        if held is None:
            if self.bank:
                b = Path(self.bank)
                out += [b / "worker" / n for n in IDS_FILES] + [b.parent / FROZEN]
            out += [r / FROZEN for r in evalloop_roots(self.evalloop_root)]
        if select is None and self.bank:
            out += [Path(self.bank) / "worker" / n for n in SELECT_FILES]
        if texts is None and self.bank:
            b = Path(self.bank)
            out += [b, b / "worker"]                    # a case file added or removed changes the folder
            out += sorted(list(b.glob("*.jsonl")) + list((b / "worker").glob("*.jsonl")))
        return out

    def _signature(self) -> tuple:
        sig = []
        for f in self._watched():
            try:
                st = f.stat()
                sig.append((str(f), st.st_mtime_ns, st.st_size))
            except OSError:
                sig.append((str(f), None, None))
        return tuple(sig)

    def fresh(self) -> "Guard":
        """Read the files again if any of them changed since the last read (cheap: a stat per file)."""
        held, select, texts = self._fixed
        if held is not None and select is not None and texts is not None:
            return self
        if self._signature() != self._sig:
            self.refresh()
        return self

    def refresh(self) -> "Guard":
        held, select, texts = self._fixed
        self._sig = self._signature()
        self.version += 1
        self.held = {str(i) for i in held} if held is not None else held_ids(self.bank, self.evalloop_root)
        self.select = {str(i) for i in select} if select is not None else select_ids(self.bank)
        self.refs: list[str] = []
        self.texts = list(texts) if texts is not None else self._bank_texts()
        self._runs = self._grams = None
        return self

    def _bank_texts(self) -> list[str]:
        """Prompts of every protected case in the bank (bank/*.jsonl and bank/worker/*.jsonl); their references
        and hidden tests go to self.refs (for near(), not for leaks())."""
        if not self.bank:
            return []
        out = []
        b = Path(self.bank)
        for f in sorted(list(b.glob("*.jsonl")) + list((b / "worker").glob("*.jsonl"))):
            try:
                lines = f.read_text(encoding="utf-8").splitlines()
            except OSError:
                continue
            for ln in lines:
                try:
                    c = json.loads(ln)
                except ValueError:
                    continue
                if isinstance(c, dict) and self._split(c) != "train":
                    out += [str(c[k]) for k in ("say", "prompt", "ask", "task") if c.get(k)]
                    self.refs += [str(c[k]) for k in ("reference", "tests_hidden") if c.get(k)]
        return out

    def split(self, rec) -> str:
        """The strongest split over every id-bearing key (id, case, case_id, suite) and the body's marks: an
        unrelated "id" next to the real case key never hides a held-out or select case."""
        self.fresh()
        return self._split(rec)

    def _split(self, rec) -> str:
        if not isinstance(rec, dict):
            return "train"
        base = {k: rec.get(k) for k in ("split", "set", "held_out", "heldout", "origin")}
        views = [dict(base, id=str(rec.get(k))) for k in CASE_KEYS
                 if rec.get(k) is not None and str(rec.get(k)).strip()] or [base]
        got = {split_of(v, self.held, self.select) for v in views}
        for s in PROTECTED:
            if s in got:
                return s
        return "train"

    def protected(self, rec) -> bool:
        return self.split(rec) in PROTECTED

    def train(self, rows):
        return [r for r in rows or () if not self.protected(r)]

    def ids(self) -> set[str]:
        self.fresh()
        return self.held | self.select

    def runs(self) -> set[str]:
        self.fresh()
        if self._runs is None:
            self._runs = set()
            for t in self.texts:
                t = _squash(t)
                self._runs |= {t[i:i + RUN_CHARS] for i in range(0, max(0, len(t) - RUN_CHARS) + 1)} \
                    if len(t) >= RUN_CHARS else set()
        return self._runs

    def leaks(self, text) -> bool:
        runs = self.runs()
        if not runs:
            return False
        t = _squash(text if isinstance(text, str) else json.dumps(text, ensure_ascii=False))
        return any(t[i:i + RUN_CHARS] in runs for i in range(0, max(0, len(t) - RUN_CHARS) + 1))

    def _protected_grams(self) -> list[set]:
        self.fresh()
        if self._grams is None:
            self._grams = [g for g in (shingles(t) for t in self.texts + self.refs) if g]
        return self._grams

    def nearest(self, text) -> float:
        """The highest Jaccard similarity on 5-gram shingles between text and any held-out or select item (its
        prompt, reference or hidden tests)."""
        g = shingles(text)
        if not g:
            return 0.0
        return max((len(g & p) / len(g | p) for p in self._protected_grams()), default=0.0)

    def near(self, text, threshold: float = NEAR_JACCARD) -> bool:
        """Guard 8 (design 3.7): a new case too close to a held-out or select item (0.5 or more), or holding a
        RUN_CHARS run of one."""
        return self.leaks(text) or self.nearest(text) >= threshold

    def scrub_lines(self, text: str) -> str:
        ids = self.ids()
        keep = []
        for ln in str(text or "").splitlines():
            words = set(re.findall(r"[A-Za-z0-9_.:-]+", ln))
            if words & ids or self.leaks(ln):
                continue
            keep.append(ln)
        return "\n".join(keep)
