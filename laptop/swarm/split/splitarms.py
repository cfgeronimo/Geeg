"""Swarm split: the four-arm test loop (docs/SWARM_SPLIT_DESIGN.md sections 11 and 15.3).

Each level 4 and 5 case of the eval bank (evalloop/bank/*.jsonl) runs in four arms, one after another:

    A  one small worker alone (a phone, or its stand-in V1)
    B  the laptop model (L1) alone
    C  helm (Opus) plans, the workers do the steps, L1 merges
    D  L1 plans, the workers do the steps, L1 merges

Every answer gets a cheap grade by code: the case's tests run against the code in the answer ("code"), else
its expect strings ("expect": any / all / none, case-insensitive), else no grade ("open", left out of the rates).

Rows go to evalloop/runs/<run>/split_results.jsonl and the totals to evalloop/runs/<run>/split_summary.json:
pass rate per arm by level and area, mean seconds, tokens per source, helm tokens per pass, the gains D-A, D-B
and C-D, and the promotion check (D8): split is promoted for an area after 3 batches at least 10 points over A
and 5 over B; Opus plans an area only where C beats D by 5 in those batches. Rows marked simulated (stand-in
models, e.g. Groq or Haiku in place of the phones and the laptop) never count toward promotion: cfg's rule is
that stand-in results don't promote.

Groq's free tier allows about 10 requests a minute, so every Groq call is paced (--rpm, default 9), arms never
run in parallel, and a Groq member that runs out hands over to Claude Haiku inside its adapters.Chain.

CLI:  python -m split.splitarms --profile groq_haiku --run 20261216-split-1 --limit 6 --arms A,B,C,D [--dry]
--dry uses scripted Fake adapters, so it runs offline and its rows are simulated. Standard library only.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import threading
import time
from collections import Counter
from pathlib import Path

from . import adapters as adapters_mod
from . import casectx, codeops, phonereply, splitrun

EVALLOOP = Path(__file__).resolve().parents[3] / "evalloop"
BANK = EVALLOOP / "bank"
RUNS = EVALLOOP / "runs"
RESULTS = "split_results.jsonl"
SUMMARY = "split_summary.json"
ARMS = ("A", "B", "C", "D")
PROMOTE_BATCHES = 3
PROMOTE_OVER_A = 10.0               # points
PROMOTE_OVER_B = 5.0
OPUS_OVER_D = 5.0


# ---------- cases ----------
def load_cases(bank=BANK, *, levels=(4, 5), areas=None, ids=None, limit=None) -> list[dict]:
    """Cases from every *.jsonl in the bank, in file and line order. Lines starting with '#' and cases without a
    single 'say' (multi-turn cases) are skipped."""
    out = []
    for f in sorted(Path(bank).glob("*.jsonl")):
        for line in f.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            try:
                c = json.loads(line)
            except ValueError:
                continue
            if not isinstance(c, dict) or not str(c.get("say") or "").strip():
                continue
            if levels and c.get("level") not in levels:
                continue
            if areas and c.get("area") not in areas:
                continue
            if ids and c.get("id") not in ids:
                continue
            out.append(c)
    return out[:limit] if limit else out


# ---------- grading ----------
def expect_ok(expect: dict, answer: str) -> bool:
    a = (answer or "").lower()
    if any(str(x).lower() in a for x in expect.get("none") or []):
        return False
    if expect.get("all") and not all(str(x).lower() in a for x in expect["all"]):
        return False
    if expect.get("any") and not any(str(x).lower() in a for x in expect["any"]):
        return False
    return True


def tests_ok(tests: str, answer: str) -> bool:
    code = codeops.extract_code(answer or "")
    if not code.strip():
        return False
    try:
        return bool(json.loads(codeops.run("exec_tests", {"code": code, "tests": tests})).get("pass"))
    except (ValueError, TypeError):
        return False


def grade(case: dict, answer: str) -> tuple[bool | None, str]:
    """(pass, how): tests first ("code"), then expect strings ("expect"), else (None, "open")."""
    return grade_why(case, answer)[:2]


def grade_why(case: dict, answer: str) -> tuple[bool | None, str, str]:
    """(pass, how, why). A command-goal case (expect names the call: phonereply.command_expect) is graded by code
    from what the phone takes off the answer ("code", or "open" when code cannot decide: the judge then grades
    it as any open answer). Otherwise tests first ("code"), then expect strings ("expect"), else "open"."""
    if phonereply.command_expect(case) is not None:
        ok, why = phonereply.check_command(case, answer)
        return ok, ("code" if ok is not None else "open"), why
    exp = case.get("expect") if isinstance(case.get("expect"), dict) else None
    if case.get("tests"):
        return tests_ok(case["tests"], answer) and (expect_ok(exp, answer) if exp else True), "code", ""
    if exp:
        return expect_ok(exp, answer), "expect", ""
    return None, "open", ""


# ---------- Groq pacing ----------
class Pacer:
    """At most rpm calls a minute, shared by every paced adapter (one Groq key)."""

    def __init__(self, rpm: float = 9, clock=time.monotonic, sleep=time.sleep):
        self.interval = 60.0 / rpm if rpm and rpm > 0 else 0.0
        self.clock, self.sleep = clock, sleep
        self.last = None
        self.lock = threading.Lock()

    def wait(self) -> float:
        with self.lock:
            waited = 0.0
            if self.last is not None:
                waited = max(0.0, self.last + self.interval - self.clock())
                if waited:
                    self.sleep(waited)
            self.last = self.clock()
            return waited


class Paced:
    """An adapter whose complete() waits for the pacer first; everything else is the adapter's own."""

    def __init__(self, inner, pacer: Pacer):
        self._inner, self._pacer = inner, pacer

    def complete(self, *a, **kw):
        self._pacer.wait()
        return self._inner.complete(*a, **kw)

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def __repr__(self):
        return f"<Paced {self._inner!r}>"


def is_groq(a) -> bool:
    return "groq" in str(getattr(a, "url", "") or "").lower()


def pace(ads: dict, pacer: Pacer) -> int:
    """Wrap every Groq adapter (also inside chains) with the pacer. Returns how many were wrapped."""
    n = 0
    for k, a in list(ads.items()):
        members = getattr(a, "members", None)
        if isinstance(members, list):
            for i, m in enumerate(members):
                if is_groq(m) and not isinstance(m, Paced):
                    members[i] = Paced(m, pacer)
                    n += 1
        elif is_groq(a) and not isinstance(a, Paced):
            ads[k] = Paced(a, pacer)
            n += 1
    return n


# ---------- dry adapters (offline, scripted) ----------
_PASS = '{"verdict": "pass", "reason": "dry run"}'


def _dry_planner(prompt: str) -> str:
    goal = re.search(r"^Goal: (.*)$", prompt, re.M)
    deliv = re.search(r"^Deliverables the final answer must cover: (.*)$", prompt, re.M)
    parts = deliv.group(1).strip() if deliv and "(none named)" not in deliv.group(1) else ""
    s1 = "Work out the key facts and steps for: " + (goal.group(1).strip() if goal else "the job")
    if parts:
        s1 += " Cover: " + parts
    return json.dumps({"trap": "", "steps": [
        {"id": "s1", "kind": "reason", "size": "L", "format": "short_text", "title": s1},
        {"id": "s2", "kind": "draft", "size": "M", "format": "short_text", "deps": ["s1"],
         "title": "Write a short final answer from the result of s1."}]})


def _dry_laptop(prompt: str) -> str:
    if "You plan a job" in prompt:
        return _dry_planner(prompt)
    if "You check another model" in prompt:
        return _PASS
    if prompt.startswith("Write the final answer") or prompt.startswith("In two or three"):
        return "Dry merged answer."
    if "Which one is right" in prompt:
        return "1"
    return "Dry laptop answer."


def _dry_worker(prompt: str) -> str:
    return _PASS if "You check another model" in prompt else "Dry step answer."


def dry_adapters() -> dict:
    """Fake adapters shaped like the groq_haiku profile (V1-V3, L1, X1, helm, code); all simulated."""
    F = adapters_mod.Fake
    ads = {f"V{i}": F(f"V{i}", _dry_worker, family="dry-small", size_b=2, roles=("step", "check"), simulated=True)
           for i in (1, 2, 3)}
    ads["L1"] = F("L1", _dry_laptop, family="dry-small", size_b=9, roles=("step", "plan", "merge", "check"),
                  simulated=True)
    ads["X1"] = F("X1", _dry_worker, family="dry-other", size_b=4, roles=("check",), simulated=True)
    ads["helm"] = F("helm", _dry_laptop, family="claude", roles=("plan",), simulated=True, stand_in_for="opus")
    ads["code"] = adapters_mod.Code("code")
    return ads


# ---------- the loop ----------
def run_arms(cases: list[dict], ads: dict, *, run: str, arms=ARMS, runs_dir=RUNS, budget_s: float = 300,
             names=(), runner=None, job_root=None, log=print, case_context: bool = True) -> list[dict]:
    """Every case in every arm, one after another. split_results.jsonl starts empty for this batch, and each row
    is appended as it is made, so a stopped run keeps what it has. case_context: every arm gets what the case
    takes for granted on the phone (casectx: saved facts, and the phone's tools for a "tools" case), the same
    text in every arm; False sends the bare "say" as before."""
    runner = runner or splitrun.run_task
    out_dir = Path(runs_dir) / run
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / RESULTS).write_text("", encoding="utf-8")
    rows = []
    paused = ""
    for case in cases:
        if paused:
            break
        cx = casectx.for_case(case) if case_context else {"text": ""}
        ctx = cx["text"]
        for arm in arms:
            kw = {"arm": arm, "names": names, "budget_s": budget_s, "expected_answer": case.get("ideal"),
                  "tests": case.get("tests")}
            if ctx:
                kw["context"] = ctx
            if job_root:
                kw["job_dir"] = Path(job_root) / f"{case.get('id')}-{arm}"
            t0 = time.monotonic()
            try:
                rep = runner(case["say"], ads, **kw)
            except Exception as e:                      # noqa: BLE001 - one broken case never stops the batch
                rep = {"answer": "", "tags": ["route"], "error": f"{type(e).__name__}: {e}"[:300],
                       "seconds": round(time.monotonic() - t0, 2), "simulated": False}
                if credit_out(e):                       # the Claude credit or ledger cap is spent: pause, report
                    paused = rep["error"]
            ok, how, why = grade_why(case, rep.get("answer") or "")
            row = {"run": run, "case": case.get("id"), "area": case.get("area"), "level": case.get("level"),
                   "arm": arm, "pass": ok, "grade": how, "answer": rep.get("answer") or "",
                   "seconds": rep.get("seconds"), "tokens": rep.get("tokens") or {},
                   "helm_tokens": rep.get("helm_tokens") or {"in": 0, "out": 0},
                   "simulated": bool(rep.get("simulated")), "tags": rep.get("tags") or [],
                   "route": rep.get("route"), "score": rep.get("score"), "unsure": bool(rep.get("unsure")),
                   "fallback": bool(rep.get("fallback"))}
            if rep.get("error"):
                row["error"] = rep["error"]
            if why:
                row["code_why"] = why                   # a command goal's code check: what it saw
            # the calls the phone would take off this answer (phonereply), so rows compare across arms and batches
            row["tool_calls"] = phonereply.row_calls(phonereply.for_case(case, row["answer"])[1])
            if ctx:
                row["context"] = {k: cx[k] for k in ("tools", "facts", "dropped")}
            rows.append(row)
            with (out_dir / RESULTS).open("a", encoding="utf-8", newline="\n") as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            if log:
                log(f"split arms: {row['case']} {arm} {'pass' if ok else 'fail' if ok is False else 'open'} "
                    f"{row['seconds']} s{' (simulated)' if row['simulated'] else ''}")
            if paused:
                if log:
                    log(f"split arms: paused, the Claude budget is spent ({paused}); {len(rows)} rows kept")
                break
    return rows


def credit_out(e: BaseException) -> bool:
    """claudeapi.BudgetExhausted, raw or as the adapters' Exhausted(reason "credit_out"), anywhere in the chain."""
    seen = 0
    while e is not None and seen < 8:
        if type(e).__name__ == "BudgetExhausted" or getattr(e, "reason", "") == "credit_out":
            return True
        e, seen = e.__cause__ or e.__context__, seen + 1
    return False


# ---------- the summary ----------
def _rate(rows: list[dict]) -> dict:
    graded = [r for r in rows if r.get("pass") is not None]
    passes = sum(1 for r in graded if r["pass"])
    return {"n": len(graded), "passes": passes, "rate": round(100.0 * passes / len(graded), 1) if graded else None}


def _add_tokens(into: dict, toks: dict) -> None:
    for src, t in (toks or {}).items():
        d = into.setdefault(src, {"in": 0, "out": 0})
        d["in"] += int((t or {}).get("in") or 0)
        d["out"] += int((t or {}).get("out") or 0)


def arm_summary(rows: list[dict]) -> dict:
    s = _rate(rows)
    secs = [float(r["seconds"]) for r in rows if isinstance(r.get("seconds"), (int, float))]
    toks: dict = {}
    helm = {"in": 0, "out": 0}
    tags: Counter = Counter()
    for r in rows:
        _add_tokens(toks, r.get("tokens"))
        helm["in"] += int((r.get("helm_tokens") or {}).get("in") or 0)
        helm["out"] += int((r.get("helm_tokens") or {}).get("out") or 0)
        tags.update(r.get("tags") or [])
    by = lambda key: {str(k): _rate([r for r in rows if r.get(key) == k])            # noqa: E731
                      for k in sorted({r.get(key) for r in rows}, key=str)}
    return {**s, "rows": len(rows), "by_level": by("level"), "by_area": by("area"),
            "mean_seconds": round(sum(secs) / len(secs), 2) if secs else None, "tokens": toks,
            "helm_tokens": helm,
            "helm_tokens_per_pass": round((helm["in"] + helm["out"]) / s["passes"], 1) if s["passes"] else None,
            "fallbacks": sum(1 for r in rows if r.get("fallback")), "simulated": sum(1 for r in rows if r.get("simulated")),
            "tags": dict(tags)}


def _gain(a: dict, x: str, y: str):
    rx, ry = (a.get(x) or {}).get("rate"), (a.get(y) or {}).get("rate")
    return round(rx - ry, 1) if rx is not None and ry is not None else None


def real_rates(rows: list[dict]) -> dict:
    """Per area, per arm: rates from rows that were NOT simulated (the only ones that may promote)."""
    real = [r for r in rows if not r.get("simulated")]
    out: dict = {}
    for area in sorted({r.get("area") for r in real}, key=str):
        out[str(area)] = {arm: _rate([r for r in real if r.get("area") == area and r.get("arm") == arm])
                          for arm in ARMS}
    return out


def promotion(batches: list[dict]) -> dict:
    """D8 over batches (oldest first), each {"run", "real": {area: {arm: {n, rate}}}}. Per area: the last
    PROMOTE_BATCHES batches with real (not simulated) A, B and D results must each have D >= A + 10 and
    D >= B + 5; Opus plans the area only if C >= D + 5 in each of them too."""
    areas = sorted({a for b in batches for a in (b.get("real") or {})})
    out = {}
    for area in areas:
        usable = []
        for b in batches:
            r = (b.get("real") or {}).get(area) or {}
            if all((r.get(x) or {}).get("rate") is not None for x in ("A", "B", "D")):
                usable.append((b.get("run"), r))
        last = usable[-PROMOTE_BATCHES:]
        if len(last) < PROMOTE_BATCHES:
            out[area] = {"promoted": False, "opus_plan": False, "batches": [x for x, _ in last],
                         "why": f"{len(last)} of {PROMOTE_BATCHES} batches with real results"}
            continue
        d_a = [r["D"]["rate"] - r["A"]["rate"] for _, r in last]
        d_b = [r["D"]["rate"] - r["B"]["rate"] for _, r in last]
        c_d = [(r.get("C") or {}).get("rate") for _, r in last]
        promoted = all(x >= PROMOTE_OVER_A for x in d_a) and all(x >= PROMOTE_OVER_B for x in d_b)
        opus = all(c is not None and c - r["D"]["rate"] >= OPUS_OVER_D for c, (_, r) in zip(c_d, last))
        out[area] = {"promoted": promoted, "opus_plan": promoted and opus, "batches": [x for x, _ in last],
                     "d_minus_a": d_a, "d_minus_b": d_b,
                     "why": "D beats A by 10 and B by 5 in each batch" if promoted else "D not far enough ahead"}
    return out


def earlier_batches(runs_dir=RUNS, exclude: str | None = None) -> list[dict]:
    """Earlier runs' split summaries, oldest run name first."""
    out = []
    for f in sorted(Path(runs_dir).glob(f"*/{SUMMARY}")):
        if f.parent.name == exclude:
            continue
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        out.append({"run": d.get("run") or f.parent.name, "real": d.get("real") or {}})
    return out


def summarize(rows: list[dict], *, run: str = "", history: list[dict] | None = None) -> dict:
    arms = {arm: arm_summary([r for r in rows if r.get("arm") == arm]) for arm in ARMS
            if any(r.get("arm") == arm for r in rows)}
    real = real_rates(rows)
    batches = list(history or []) + [{"run": run, "real": real}]
    return {"run": run, "rows": len(rows), "cases": len({r.get("case") for r in rows}),
            "simulated_rows": sum(1 for r in rows if r.get("simulated")),
            "arms": arms, "gains": {"D-A": _gain(arms, "D", "A"), "D-B": _gain(arms, "D", "B"),
                                    "C-D": _gain(arms, "C", "D")},
            "real": real, "promotion": promotion(batches),
            "note": "simulated rows (stand-in models) are counted in 'arms' but never in 'real' or 'promotion'"}


def write_summary(summary: dict, runs_dir=RUNS) -> Path:
    f = Path(runs_dir) / summary["run"] / SUMMARY
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(summary, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return f


def report_lines(summary: dict) -> list[str]:
    lines = [f"Split arms, run {summary['run']}: {summary['cases']} cases, {summary['rows']} rows "
             f"({summary['simulated_rows']} simulated)"]
    for arm, s in summary["arms"].items():
        lines.append(f"  {arm}: {s['passes']}/{s['n']} pass ({s['rate']}%), mean {s['mean_seconds']} s, "
                     f"fallbacks {s['fallbacks']}, helm tokens per pass {s['helm_tokens_per_pass']}")
    g = summary["gains"]
    lines.append(f"  gains: D-A {g['D-A']}, D-B {g['D-B']}, C-D {g['C-D']} points")
    for area, p in summary["promotion"].items():
        lines.append(f"  {area}: {'promoted' if p['promoted'] else 'not promoted'} ({p['why']})")
    return lines


# ---------- CLI ----------
def _csv(x: str | None) -> list[str]:
    return [p.strip() for p in (x or "").split(",") if p.strip()]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m split.splitarms", description="Four-arm split test loop.")
    ap.add_argument("--profile", default="groq_haiku")
    ap.add_argument("--config", default=None, help="adapters.json (default: the one next to split/)")
    ap.add_argument("--run", default=None, help="run name, e.g. 20261216-split-1")
    ap.add_argument("--arms", default="A,B,C,D")
    ap.add_argument("--levels", default="4,5")
    ap.add_argument("--areas", default="")
    ap.add_argument("--ids", default="")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--budget", type=float, default=300)
    ap.add_argument("--rpm", type=float, default=9, help="Groq requests per minute (free tier: 10)")
    ap.add_argument("--names", default="", help="made-up personal names to keep private, comma separated")
    ap.add_argument("--bank", default=str(BANK))
    ap.add_argument("--runs-dir", default=str(RUNS))
    ap.add_argument("--job-root", default=None, help="where job folders go (default: splitrun's default)")
    ap.add_argument("--dry", action="store_true", help="scripted Fake adapters, offline; rows are simulated")
    a = ap.parse_args(argv)
    arms = [x.upper() for x in _csv(a.arms)]
    bad = [x for x in arms if x not in ARMS]
    if bad:
        ap.error(f"unknown arms {bad}")
    run = a.run or time.strftime("%Y%m%d") + ("-split-dry" if a.dry else time.strftime("-split-%H%M"))
    cases = load_cases(a.bank, levels=tuple(int(x) for x in _csv(a.levels)), areas=_csv(a.areas) or None,
                       ids=_csv(a.ids) or None, limit=a.limit)
    if a.dry:
        ads = dry_adapters()
    else:
        ads = adapters_mod.load(a.config, a.profile)
        n = pace(ads, Pacer(a.rpm))
        print(f"split arms: {len(ads)} adapters from profile {a.profile}; {n} Groq members paced at {a.rpm:g}/min")
    print(f"split arms: run {run}, {len(cases)} cases x arms {','.join(arms)}")
    rows = run_arms(cases, ads, run=run, arms=arms, runs_dir=a.runs_dir, budget_s=a.budget, names=_csv(a.names),
                    job_root=a.job_root)
    summary = summarize(rows, run=run, history=earlier_batches(a.runs_dir, exclude=run))
    f = write_summary(summary, a.runs_dir)
    print("\n".join(report_lines(summary)))
    print(f"split arms: rows in {Path(a.runs_dir) / run / RESULTS}, summary in {f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
