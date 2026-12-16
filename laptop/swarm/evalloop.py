"""The eval loop's code half (finish plan step 8b): fixed checks, the results store, the held-out proof, the report.

cfg, Dec 16 1:37 AM: Claude is the brain of testing, not the laptop's local model. So no model is asked here, ever.
The swarm thread's evalbrain.py runs the loop; this file is what it calls for everything code can decide:

    python evalloop.py run --cases evalcases.jsonl --results results.jsonl [--variants brain_cases.jsonl]
    python evalloop.py check-heldout              proves no held-out case is in the training data (exit 1 if one is)
    python evalloop.py touched chat.py recall.py  the test files a change to those files touches

  1. Fixed checks: exact facts, a valid tool call, the route, a word limit, the time limit. check(case, rec) returns
     {"verdict": "pass" | "fail" | "open", "cause": one of CAUSES or None, "why": text}; that shape is stable.
     "open" means the fixed checks pass and the case has a rubric: only Claude decides it. A result line may carry
     Claude's decision as "verdict": {"pass": true|false, "why", "cause", "corrected"}; without one it stays open
     and counts as neither pass nor fail.
  2. Failures are sorted by cause (memory miss, wrong route, slow, tone, tool error, flaky phone, wrong answer),
     duplicates and flaky reruns are dropped. The diagnosis line per group is a code summary; Claude writes the real one.
  3. A failed case is kept in the regression set as it is. Harder variants are written by Claude and handed in
     with --variants; this file invents none.
  4. Training examples come only from answers that passed a code check or Claude's verdict (and a failure Claude
     corrected), tagged by source and skill. Held-out cases are frozen on first sight and never go in;
     check-heldout proves it. Made-up data only: anything that looks personal is left out. No model weights change
     here; a tuning run or a model swap needs cfg's yes.
  5. One short summary per run: pass rate per area, new tests, new examples, the top 3 causes.

A case (one JSON line):  {"id", "area", "prompt" or "turns": [...],
  "expect": {"all": [...], "any": [...], "none": [...], "re", "words", "tool", "route", "max_s", "rubric"},
  "ideal": "a corrected answer, when one is known", "held_out": true|false}
A result (one JSON line): {"case", "phone", "answer", "seconds", "route", "tool", "tool_call", "error", "run", "verdict"}

One results store, shared with evalbrain.py (the repo folder evalloop/: bank/<area>.jsonl, runs/<run>/results.jsonl,
verdicts.jsonl). This file reads it as it is and writes nothing into it:

    python evalloop.py run --store ../../evalloop --run 20261216-01

There the fixed verdict is the result line's own "fixed" (evalbrain.fixed wrote it; it is not worked out a second
time), an open answer takes Claude's verdict from the cache by the same key, a "must" case fails if one trial fails,
any other case by majority, and the bank's own "regression" set is the regression set (none is copied here).

What this file works out is kept in one folder (D:\\Geeg\\testfarm on the laptop, or --root): evalloop.db, regression.jsonl,
training.jsonl, heldout.json, reports/<run>.md. Standard library only.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import expectmatch  # noqa: E402

import screen

HERE = Path(__file__).resolve().parent
CAUSES = ("memory miss", "wrong route", "slow", "tone", "tool error", "flaky phone", "wrong answer")
AREAS = ("memory", "tool", "tone", "coding", "research", "swarm", "chat", "tasks", "personality", "complexity")
SKILLS = {"coding": "coding", "research": "research", "swarm": "swarm tasking", "memory": "memory", "tool": "tools",
          "tone": "tone", "chat": "chat", "tasks": "tasks", "personality": "tone", "complexity": "research"}
HINTS = {
    "memory miss": "The fact was in the seed memory and the answer did not use it. Look at the search (was the right note found?) before the model.",
    "wrong route": "The request went somewhere other than the case expects. Look at the routing rules for these wordings.",
    "slow": "The answer was right but over its time limit. Look at which step took the time (search, model, checker).",
    "tone": "The answer was right in substance and wrong in manner (too long, too formal, a phrase it must not use).",
    "tool error": "The expected tool was not called, or its call could not be read. Look at the tool grammar and the tool's own errors.",
    "flaky phone": "The phone gave no answer (dropped, timed out, error). Not a product failure unless it repeats on other phones.",
    "wrong answer": "The answer is there, on time and by the right route, and its content fails the check.",
}
SCHEMA = """
CREATE TABLE IF NOT EXISTS run (id TEXT PRIMARY KEY, at REAL, cases INTEGER, results INTEGER, summary TEXT);
CREATE TABLE IF NOT EXISTS result (run TEXT NOT NULL, case_id TEXT NOT NULL, area TEXT, phone TEXT, verdict TEXT, cause TEXT,
  why TEXT, seconds REAL, route TEXT, answer TEXT, by TEXT);
CREATE INDEX IF NOT EXISTS result_run ON result(run, case_id);
"""


def default_root() -> Path:
    import sandbox
    return sandbox.default_root()


def read_lines(path: str | Path) -> list[dict]:
    out = []
    for ln in Path(path).read_text(encoding="utf-8").splitlines():
        ln = ln.strip()
        if ln and not ln.startswith("#"):
            d = json.loads(ln)
            if isinstance(d, dict):
                out.append(d)
    return out


def prompt_of(case: dict) -> str:
    if isinstance(case.get("turns"), list) and case["turns"]:
        return "\n".join(str(t) for t in case["turns"])
    return str(case.get("prompt") or "")


def fingerprint(text: str) -> str:
    """The same question in other spacing or capitals is the same question."""
    return hashlib.sha256(" ".join(re.findall(r"[a-z0-9']+", text.lower())).encode()).hexdigest()[:20]


def clean(answer) -> str:
    return re.sub(r"<think>.*?</think>", "", str(answer or ""), flags=re.S).strip()


# ---------- 1. fixed checks ----------
def check(case: dict, rec: dict) -> dict:
    """-> {"verdict": pass|fail|open, "cause", "why"}. Code only. "open" = the fixed checks pass and a rubric is left."""
    ex, area = case.get("expect") or {}, case.get("area") or "chat"
    text = clean(rec.get("answer"))
    fail = lambda cause, why: {"verdict": "fail", "cause": cause, "why": why}
    if rec.get("error") or not text:
        return fail("flaky phone", "no answer: " + str(rec.get("error") or "empty")[:80])
    if ex.get("tool"):
        call = rec.get("tool_call")
        if isinstance(call, str):
            try:
                call = json.loads(call)
            except ValueError:
                return fail("tool error", "the tool call could not be read")
        if (rec.get("tool") or (call or {}).get("name")) != ex["tool"]:
            return fail("tool error", f"expected the {ex['tool']} tool, got {rec.get('tool') or (call or {}).get('name') or 'none'}")
        if call is not None and not isinstance(call.get("arguments", {}), dict):
            return fail("tool error", "the tool call's arguments are not an object")
    if ex.get("route") and rec.get("route") and rec["route"] != ex["route"]:
        return fail("wrong route", f"expected route {ex['route']}, got {rec['route']}")
    last = expectmatch.final_turn(case, text)
    missing = expectmatch.missing_all(last, ex.get("all"))
    if not missing and ex.get("any") and not expectmatch.any_hit(last, ex["any"]):
        missing = ["one of: " + ", ".join(ex["any"])]
    if not missing and ex.get("re") and not re.search(ex["re"], last, re.I | re.M):
        missing = ["the expected form"]
    if missing:
        return fail("memory miss" if area == "memory" else "tool error" if area == "tool" else "wrong answer",
                    "missing: " + ", ".join(missing)[:120])
    said = expectmatch.said(last, ex.get("none"))
    if said:
        return fail("tone" if area == "tone" else "wrong answer", "it says what it must not: " + ", ".join(said)[:120])
    if ex.get("words") and len(text.split()) > ex["words"]:
        return fail("tone", f"{len(text.split())} words, the limit is {ex['words']}")
    if ex.get("max_s") and isinstance(rec.get("seconds"), (int, float)) and rec["seconds"] > ex["max_s"]:
        return fail("slow", f"{rec['seconds']:.1f} s, the limit is {ex['max_s']} s")
    if case.get("rubric_when") == "unclear" and (ex.get("rubric") or case.get("rubric")):
        if expectmatch.clear(case, text):
            return {"verdict": "pass", "cause": None, "why": ""}
        return {"verdict": "open", "cause": None, "why": "the conclusion does not plainly give the answer"}
    if ex.get("rubric"):
        return {"verdict": "open", "cause": None, "why": "needs Claude's verdict"}
    return {"verdict": "pass", "cause": None, "why": ""}


# ---------- 2. Claude's verdict, when the result carries one ----------
def read_verdict(v) -> dict | None:
    if isinstance(v, str):
        m = re.search(r"\{.*\}", clean(v), re.S)
        try:
            v = json.loads(m.group(0)) if m else None
        except ValueError:
            v = None
    if not isinstance(v, dict) or not isinstance(v.get("pass"), bool):
        return None                             # "unknown", or a line that does not follow the form: decides nothing
    out = {"pass": v["pass"], "why": str(v.get("why") or "")[:160]}
    if v.get("cause") in CAUSES:
        out["cause"] = v["cause"]
    if isinstance(v.get("corrected"), str) and v["corrected"].strip():
        out["corrected"] = v["corrected"].strip()
    return out


def judged(case: dict, rec: dict) -> dict:
    """check(), plus Claude's verdict for an open answer when the result line carries one. No model is asked."""
    v = check(case, rec)
    got = read_verdict(rec.get("verdict")) if v["verdict"] == "open" else None
    if got is None:
        return dict(v, by="checks")
    if got["pass"]:
        return {"verdict": "pass", "cause": None, "why": got["why"], "by": "claude"}
    area = case.get("area") or "chat"
    return {"verdict": "fail", "cause": got.get("cause") or ("tone" if area in ("tone", "personality") else "wrong answer"),
            "why": got["why"], "by": "claude", **({"corrected": got["corrected"]} if got.get("corrected") else {})}


# ---------- 3. sorting ----------
def settle(rows: list[dict]) -> list[dict]:
    """One row per case. A case that fails on one phone and passes on another was a flaky rerun, not a failure;
    the same failure seen several times is one failure. -> [{case, area, verdict, cause, why, flaky, seen, ...}]"""
    by: dict[str, list[dict]] = {}
    for r in rows:
        by.setdefault(r["case"], []).append(r)
    out = []
    for cid, rs in by.items():
        passes = [r for r in rs if r["verdict"] == "pass"]
        fails = [r for r in rs if r["verdict"] == "fail"]
        real = [r for r in fails if r["cause"] != "flaky phone"]
        if passes:
            pick, flaky = passes[0], len(fails)
        elif real:
            pick, flaky = real[0], len(fails) - len(real)
        elif fails:
            pick, flaky = fails[0], 0
        else:
            pick, flaky = rs[0], 0
        out.append(dict(pick, flaky=flaky, seen=len(rs)))
    return out


def groups(settled: list[dict]) -> list[dict]:
    """Failures by cause, biggest first, each with a short diagnosis put together by code."""
    out = []
    for cause in CAUSES:
        rs = [r for r in settled if r["verdict"] == "fail" and r["cause"] == cause]
        if not rs:
            continue
        areas = sorted({r["area"] for r in rs})
        whys = {}
        for r in rs:
            whys[r["why"]] = whys.get(r["why"], 0) + 1
        top = max(whys, key=whys.get)
        phones = sorted({str(r.get("phone") or "?") for r in rs})
        diag = (f"{len(rs)} {'case' if len(rs) == 1 else 'cases'} in {', '.join(areas)}. Most common: {top}. "
                + (f"All on {phones[0]}: check that phone first. " if len(phones) == 1 and len(rs) > 1 else "") + HINTS[cause])
        out.append({"cause": cause, "n": len(rs), "cases": [r["case"] for r in rs], "areas": areas, "diagnosis": diag})
    return sorted(out, key=lambda g: -g["n"])


# ---------- the shared store (evalbrain.py's layout), read only ----------
def store_key(case_id: str, rubric_id: str, version, answer: str) -> str:
    """The verdict cache key, the same as evalbrain.key (kept equal by a test)."""
    norm = re.sub(r"\s+", " ", (answer or "").strip().lower())
    return hashlib.sha256(f"{case_id}\n{rubric_id}\nv{version}\n{norm}".encode()).hexdigest()[:20]


def store_cause(cause: str, area: str, error: bool) -> str:
    if error or cause in ("no answer", "tests not run"):
        return "flaky phone"
    if cause in CAUSES:
        return cause
    if cause == "forbidden phrase" and area in ("personality", "chat", "tone"):
        return "tone"
    return "wrong answer"


def from_store(store: str | Path, run: str) -> tuple[list[dict], list[dict]]:
    """-> (cases, results) in this file's shapes. Each result carries "verdict_row": the verdict already decided
    by the store (fixed check, else Claude's cached verdict, else open)."""
    store = Path(store)
    cases, raw = [], {}
    for f in sorted((store / "bank").glob("*.jsonl")):
        for c in read_lines(f):
            if c.get("split_only"):             # command goals: split loop only
                continue
            raw[c["id"]] = c
            ex = dict(c.get("expect") or {})
            if c.get("rubric"):
                ex["rubric"] = c["rubric"]
            cases.append({"id": c["id"], "area": c.get("area") or "chat", "expect": ex, "ideal": c.get("ideal"),
                          "held_out": c.get("set") == "heldout", "must": bool(c.get("must")), "set": c.get("set"),
                          **({"turns": c["turns"]} if isinstance(c.get("turns"), list) else {"prompt": c.get("say") or c.get("prompt") or ""})})
    try:
        rub = json.loads((store / "bank" / "rubrics.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        rub = {}
    vf = store / "verdicts.jsonl"
    seen = {v["key"]: v for v in (read_lines(vf) if vf.exists() else []) if v.get("key")}
    results = []
    for r in read_lines(store / "runs" / run / "results.jsonl"):
        c = raw.get(r.get("case"))
        if c is None:
            continue
        area, fixed, err = c.get("area") or "chat", r.get("fixed"), bool(r.get("error"))
        if err or fixed == "fail":
            v = {"verdict": "fail", "cause": store_cause(str(r.get("cause") or ""), area, err),
                 "why": str(r.get("error") or r.get("cause") or "")[:160], "by": "checks"}
        elif fixed == "pass":
            v = {"verdict": "pass", "cause": None, "why": "", "by": "checks"}
        else:
            rid = c.get("rubric")
            got = seen.get(store_key(c["id"], rid, (rub.get(rid) or {}).get("v"), r.get("answer", ""))) if rid else None
            if got is None or not isinstance(got.get("pass"), bool):        # not judged yet, or Claude said unknown
                v = {"verdict": "open", "cause": None, "why": "needs Claude's verdict", "by": "checks"}
            elif got["pass"]:
                v = {"verdict": "pass", "cause": None, "why": str(got.get("why") or "")[:160], "by": "claude"}
            else:
                v = {"verdict": "fail", "cause": store_cause(str(got.get("cause") or ""), area, False),
                     "why": str(got.get("why") or "")[:160], "by": "claude",
                     **({"corrected": got["corrected"].strip()} if isinstance(got.get("corrected"), str) and got["corrected"].strip() else {})}
        results.append({"case": c["id"], "phone": r.get("phone"), "answer": r.get("answer"), "trial": r.get("trial", 0),
                        "seconds": r["ms"] / 1000 if isinstance(r.get("ms"), (int, float)) else None, "verdict_row": v})
    return cases, results


def settle_trials(rows: list[dict], must: set[str]) -> list[dict]:
    """One row per case when a case is run several times on purpose: a "must" case fails if one trial fails,
    any other case needs a majority of its answered trials. A dropped phone is not an answered trial."""
    by: dict[str, list[dict]] = {}
    for r in rows:
        by.setdefault(r["case"], []).append(r)
    out = []
    for cid, rs in by.items():
        passes = [r for r in rs if r["verdict"] == "pass"]
        real = [r for r in rs if r["verdict"] == "fail" and r["cause"] != "flaky phone"]
        flaky = [r for r in rs if r["verdict"] == "fail" and r["cause"] == "flaky phone"]
        opens = [r for r in rs if r["verdict"] == "open"]
        if real and (cid in must or len(real) * 2 >= len(passes) + len(real) + len(opens)):
            pick = real[0]
        elif opens and not (cid not in must and len(passes) * 2 > len(passes) + len(real) + len(opens)):
            pick = opens[0]
        elif passes:
            pick = passes[0]
        else:
            pick = (flaky or rs)[0]
        out.append(dict(pick, flaky=len(flaky) if pick["verdict"] != "fail" or pick["cause"] != "flaky phone" else 0, seen=len(rs)))
    return out


# ---------- this file's own folder ----------
class Loop:
    def __init__(self, root: str | Path | None = None, now=time.time):
        self.root, self.now = Path(root) if root else default_root(), now
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "reports").mkdir(exist_ok=True)
        self.db = sqlite3.connect(str(self.root / "evalloop.db"))
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    def close(self):
        self.db.close()

    # ----- 5. held-out and training data -----
    def held(self) -> dict:
        try:
            d = json.loads((self.root / "heldout.json").read_text(encoding="utf-8"))
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def freeze(self, cases: list[dict]) -> int:
        """A held-out case is frozen the first time it is seen: its id and the fingerprint of its question. Later
        runs can add to the set and never take one out. -> how many are frozen."""
        held = self.held()
        for c in cases:
            if c.get("held_out"):
                held.setdefault(fingerprint(prompt_of(c)), c["id"])
        (self.root / "heldout.json").write_text(json.dumps(held, indent=0, sort_keys=True), encoding="utf-8")
        return len(held)

    def training(self) -> list[dict]:
        f = self.root / "training.jsonl"
        return read_lines(f) if f.exists() else []

    def heldout_leaks(self) -> list[str]:
        """The proof: every training example's question, fingerprinted, against the frozen set. [] = clean."""
        held = self.held()
        ids = set(held.values())
        return sorted({e.get("case") or "?" for e in self.training()
                       if fingerprint(e["messages"][0]["content"]) in held or e.get("case") in ids
                       or str(e.get("case") or "").split("~")[0] in ids})

    def add_training(self, cases: dict, settled: list[dict]) -> dict:
        held, have = self.held(), {fingerprint(e["messages"][0]["content"]) for e in self.training()}
        ids, new, skipped = set(held.values()), [], {"held_out": 0, "personal": 0, "no_answer": 0, "duplicate": 0}
        for r in settled:
            c = cases.get(r["case"])
            if c is None:
                continue
            q, fp = prompt_of(c), fingerprint(prompt_of(c))
            if c.get("held_out") or fp in held or c["id"] in ids or str(c.get("from") or "") in ids:
                skipped["held_out"] += 1
                continue
            if r["verdict"] == "pass":
                answer, source = clean(r.get("answer")), "eval-pass"
            elif r["verdict"] == "fail" and (r.get("corrected") or c.get("ideal")):
                # the failure, with the answer it should have given: Claude's correction, else the one written into the case
                answer, source = str(r.get("corrected") or c["ideal"]), "eval-corrected"
            else:
                skipped["no_answer"] += 1
                continue
            if screen.looks_personal(q) or screen.looks_personal(answer):
                skipped["personal"] += 1
                continue
            if fp in have:
                skipped["duplicate"] += 1
                continue
            have.add(fp)
            new.append({"messages": [{"role": "user", "content": q}, {"role": "assistant", "content": answer}],
                        "source": source, "skill": SKILLS.get(c.get("area") or "chat", "chat"), "case": c["id"],
                        **({"cause": r["cause"]} if source == "eval-corrected" else {})})
        if new:
            with (self.root / "training.jsonl").open("a", encoding="utf-8") as f:
                for e in new:
                    f.write(json.dumps(e, ensure_ascii=False) + "\n")
        return {"new": len(new), "total": len(have), "skipped": skipped,
                "by_skill": {s: sum(1 for e in new if e["skill"] == s) for s in sorted({e["skill"] for e in new})}}

    # ----- 4. the regression set -----
    def regression(self) -> list[dict]:
        f = self.root / "regression.jsonl"
        return read_lines(f) if f.exists() else []

    def add_regression(self, cases: dict, grps: list[dict]) -> list[dict]:
        have = {c["id"] for c in self.regression()}
        held_ids = set(self.held().values())
        new = []
        for g in grps:
            if g["cause"] == "flaky phone":          # a dropped phone is not a product bug to pin down
                continue
            for cid in g["cases"]:
                c = cases.get(cid)
                if c is None or c.get("held_out") or cid in held_ids:      # a held-out case never seeds other sets
                    continue
                if cid not in have:      # the case itself; harder variants are Claude's to write (add_variants)
                    have.add(cid)
                    new.append(dict(c, held_out=False, cause=g["cause"]))
        if new:
            with (self.root / "regression.jsonl").open("a", encoding="utf-8") as f:
                for v in new:
                    f.write(json.dumps(v, ensure_ascii=False) + "\n")
        return new

    def add_variants(self, cases: list[dict]) -> int:
        """Variants written by Claude for a failure group. One that matches a held-out question, or looks personal,
        is refused. -> how many were added."""
        have, held, n = {c["id"] for c in self.regression()}, self.held(), 0
        with (self.root / "regression.jsonl").open("a", encoding="utf-8") as f:
            for c in cases:
                q = prompt_of(c)
                if (not isinstance(c.get("id"), str) or c["id"] in have or not q or fingerprint(q) in held
                        or c["id"] in set(held.values()) or screen.looks_personal(q)):
                    continue
                have.add(c["id"])
                f.write(json.dumps(dict(c, held_out=False), ensure_ascii=False) + "\n")
                n += 1
        return n

    # ----- one run -----
    def run(self, cases: list[dict], results: list[dict], run_id: str | None = None, shared: bool = False) -> dict:
        """shared = the cases and results come from the shared store (from_store): verdicts are taken as given,
        trials are settled by the must / majority rule, and no regression file is written here."""
        run_id = run_id or time.strftime("%Y%m%d-%H%M%S", time.localtime(self.now()))
        by_id = {c["id"]: c for c in cases if isinstance(c.get("id"), str)}
        self.freeze(cases)
        rows = []
        for rec in results:
            c = by_id.get(rec.get("case"))
            if c is None:
                continue
            v = rec["verdict_row"] if shared and rec.get("verdict_row") else judged(c, rec)
            rows.append({"case": c["id"], "area": c.get("area") or "chat", "phone": rec.get("phone"), "seconds": rec.get("seconds"),
                         "route": rec.get("route"), "answer": clean(rec.get("answer"))[:4000], **v})
        self.db.execute("DELETE FROM result WHERE run = ?", (run_id,))       # the same run read again replaces itself
        self.db.executemany("INSERT INTO result(run, case_id, area, phone, verdict, cause, why, seconds, route, answer, by) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                            [(run_id, r["case"], r["area"], str(r["phone"] or ""), r["verdict"], r["cause"], r["why"], r["seconds"],
                              r["route"], r["answer"], r["by"]) for r in rows])
        settled = settle_trials(rows, {c["id"] for c in by_id.values() if c.get("must")}) if shared else settle(rows)
        grps = groups(settled)
        new_tests = [] if shared else self.add_regression(by_id, grps)
        train = self.add_training(by_id, settled)
        areas = {}
        for r in settled:
            a = areas.setdefault(r["area"], {"pass": 0, "fail": 0, "open": 0})
            a[r["verdict"]] += 1
        for a in areas.values():
            done = a["pass"] + a["fail"]
            a["rate"] = round(a["pass"] / done, 3) if done else None
        summary = {"run": run_id, "cases": len(by_id), "answered": len(settled), "not_run": len(by_id) - len(settled),
                   "areas": areas, "flaky_reruns_dropped": sum(r["flaky"] for r in settled),
                   "duplicates_dropped": sum(r["seen"] - 1 - r["flaky"] for r in settled if r["seen"] > 1),
                   "open": sum(1 for r in settled if r["verdict"] == "open"),
                   "groups": grps, "top_causes": [(g["cause"], g["n"]) for g in grps[:3]],
                   "new_tests": len(new_tests),
                   "regression_total": sum(1 for c in by_id.values() if c.get("set") == "regression") if shared else len(self.regression()),
                   "training": train, "heldout": len(self.held()), "heldout_leaks": self.heldout_leaks()}
        self.db.execute("INSERT OR REPLACE INTO run(id, at, cases, results, summary) VALUES(?,?,?,?,?)",
                        (run_id, self.now(), len(by_id), len(rows), json.dumps(summary)))
        self.db.commit()
        (self.root / "reports" / f"{run_id}.md").write_text(report(summary), encoding="utf-8")
        return summary


# ---------- 7. the summary ----------
def report(s: dict) -> str:
    pct = lambda a: "not judged" if a["rate"] is None else f"{round(a['rate'] * 100)}% ({a['pass']} of {a['pass'] + a['fail']})"
    done = sum(a["pass"] + a["fail"] for a in s["areas"].values())
    passed = sum(a["pass"] for a in s["areas"].values())
    head = (f"{passed} of {done} judged cases passed" if done else "Nothing could be judged yet") + (
        f"; the main problem is {s['groups'][0]['cause']} ({s['groups'][0]['n']})." if s["groups"] else ".")
    lines = [f"# Eval loop run {s['run']}", "", head, "",
             f"{s['answered']} of {s['cases']} cases answered. {s['flaky_reruns_dropped']} flaky reruns and "
             f"{s['duplicates_dropped']} duplicates dropped. {s['open']} open answers waiting for Claude's verdict.", "",
             "## Pass rate per area"]
    lines += [f"- {a}: {pct(v)}" + (f", {v['open']} open" if v["open"] else "") for a, v in sorted(s["areas"].items())]
    lines += ["", "## Top failure causes"]
    lines += [f"{i}. {g['cause']} ({g['n']}): {g['diagnosis']}" for i, g in enumerate(s["groups"][:3], 1)] or ["None."]
    t = s["training"]
    lines += ["", "## Added",
              f"- New regression tests: {s['new_tests']} (the set now holds {s['regression_total']}).",
              f"- New training examples: {t['new']} (total {t['total']})"
              + (": " + ", ".join(f"{k} {v}" for k, v in t["by_skill"].items()) if t["by_skill"] else "") + ".",
              f"- Held-out set: {s['heldout']} cases frozen, "
              + ("none in the training data." if not s["heldout_leaks"] else "LEAK: " + ", ".join(s["heldout_leaks"]) + "."),
              "", "No model weights were changed. A tuning run or a model swap needs cfg's yes.", ""]
    return "\n".join(lines)


# ---------- 6. only the tests a change touches ----------
def touched(changed: list[str], folder: Path = HERE) -> list[str]:
    """The test files that import a changed module, directly or through another module (and a changed test itself).
    A file that is not Python (the page, a data file) touches every test: nothing can prove otherwise."""
    mods = {p.stem: p for p in folder.glob("*.py")}
    imports = {}
    for name, p in mods.items():
        src = p.read_text(encoding="utf-8", errors="replace")
        found = set(re.findall(r"^\s*(?:from|import)\s+([A-Za-z_][\w]*)", src, re.M))
        for line in re.findall(r"^\s*import\s+([\w ,]+)$", src, re.M):
            found.update(x.strip().split(" ")[0] for x in line.split(","))
        imports[name] = {m for m in found if m in mods and m != name}
    tests = sorted(n for n in mods if n.startswith("test_"))
    names = {Path(c).stem for c in changed if Path(c).suffix == ".py"}
    if any(Path(c).suffix != ".py" for c in changed) or not names <= set(mods):
        return [t + ".py" for t in tests]
    hit, grew = set(names), True
    while grew:                                  # whoever imports a touched module is touched
        grew = False
        for name, deps in imports.items():
            if name not in hit and deps & hit:
                hit.add(name)
                grew = True
    return [t + ".py" for t in tests if t in hit]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="The eval loop's code half: fixed checks, results store, held-out proof, report.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--cases")
    r.add_argument("--results")
    r.add_argument("--store", help="the shared store folder (evalbrain.py's evalloop/); needs --run")
    r.add_argument("--run")
    r.add_argument("--root")
    r.add_argument("--variants", help="cases written by Claude for the regression set (one JSON line each)")
    h = sub.add_parser("check-heldout")
    h.add_argument("--root")
    t = sub.add_parser("touched")
    t.add_argument("files", nargs="+")
    a = ap.parse_args(argv)
    if a.cmd == "touched":
        print("\n".join(touched(a.files)))
        return 0
    loop = Loop(a.root)
    try:
        return _main(ap, a, loop)
    finally:
        loop.close()                 # Windows will not let the folder go while the file is open


def _main(ap, a, loop) -> int:
    if a.cmd == "check-heldout":
        leaks = loop.heldout_leaks()
        print(json.dumps({"heldout": len(loop.held()), "training": len(loop.training()), "leaks": leaks}))
        return 1 if leaks else 0
    if a.store:
        if not a.run:
            ap.error("--store needs --run")
        cases, results = from_store(a.store, a.run)
        s = loop.run(cases, results, run_id=a.run, shared=True)
        print(json.dumps({k: s[k] for k in ("run", "cases", "answered", "areas", "top_causes", "open", "training", "heldout", "heldout_leaks")}))
        print(str(loop.root / "reports" / (s["run"] + ".md")), file=sys.stderr)
        return 1 if s["heldout_leaks"] else 0
    if not (a.cases and a.results):
        ap.error("give --cases and --results, or --store and --run")
    if a.variants:
        loop.add_variants(read_lines(a.variants))
    cases = read_lines(a.cases) + [c for c in loop.regression()]
    seen, uniq = set(), []
    for c in cases:
        if c.get("id") not in seen:
            seen.add(c.get("id"))
            uniq.append(c)
    s = loop.run(uniq, read_lines(a.results))
    print(json.dumps({k: s[k] for k in ("run", "cases", "answered", "areas", "top_causes", "new_tests", "training", "heldout", "heldout_leaks")}))
    print(str(loop.root / "reports" / (s["run"] + ".md")), file=sys.stderr)
    return 1 if s["heldout_leaks"] else 0


if __name__ == "__main__":
    sys.exit(main())
