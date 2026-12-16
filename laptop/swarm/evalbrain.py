"""The eval loop's brain side (finish plan step 8b, cfg's change of Dec 16): Claude judges, plans and diagnoses.

The local model is only a subject under test. Code decides whatever code can decide (evalloop.py's fixed checks);
this file handles the rest, cheaply:

    python evalbrain.py packet  --run RUN    write the open answers Claude still has to judge (runs/RUN/packet.jsonl)
    python evalbrain.py verdicts --run RUN   take Claude's verdicts (runs/RUN/verdicts.jsonl) into the verdict cache
    python evalbrain.py score   --run RUN    per-area pass rates for the run (runs/RUN/summary.json)
    python evalbrain.py gate                 is the N30 stable? (reads every runs/*/summary.json)
    python evalbrain.py picks                the model bake-off table: best model per area per device (picks.json)

Everything lives in the repo folder evalloop/ (made-up data only), so a new session picks up from git:
    bank/<area>.jsonl      the case bank: {"id","area","set": dev|regression|heldout,"must": bool,"say"|"turns",
                           "expect": {"all": [], "any": [], "none": []}, "tests": "python asserts run on the phone",
                           "rubric": "<rubric id>" for an open answer, "ideal": "what a right answer says"}
    bank/rubrics.json      {"<rubric id>": {"v": 1, "text": "...", "examples": [...]}}; one criterion per rubric
    runs/<run>/results.jsonl   one line per answer and trial: {"case","trial","phone","device","model","ms","answer","fixed": pass|fail|open,
                               "cause","error"}; "fixed" comes from the code checks
    runs/<run>/packet.jsonl    what Claude judges: grouped by rubric, answers not already in the cache
    runs/<run>/verdicts.jsonl  Claude's lines: {"key","pass": true|false|null,"why","cause","corrected"}; null = unknown;
                               "corrected" = a right answer for a failed one (how a failure becomes a training example)
    verdicts.jsonl         the verdict cache: one line per (case, rubric version, answer text); never judged twice
    failures.jsonl         the failure log with causes (written by hand from the diagnosis)
    NOTES.md               the short notes file read at the start of every run

Standard library only. Nothing here calls a model.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "evalloop"
AREAS = ("chat", "tasks", "personality", "complexity", "coding")
TARGETS = {"chat": 0.90, "tasks": 0.95, "personality": 0.90, "complexity": 0.80, "coding": 0.80}
REGRESSION_TARGET = 0.98          # the regression set sits near 100%; 2% is the measured run-to-run noise allowance
HELDOUT_GAP = 0.10                # the held-out rate may sit at most this far under the dev rate of the same area
STABLE_RUNS = 3                   # full runs in a row
TRIALS = 3                        # a "must" case passes only if every trial passes (pass^3)
BATCH = 8                         # answers per judging batch; one rubric per batch


def lines(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        raw = raw.strip()
        if raw and not raw.startswith("#"):
            out.append(json.loads(raw))
    return out


def dump(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows), encoding="utf-8")


EXTRA_CASES: list[Path] = []   # --cases: case files outside bank/ (e.g. together/cases.jsonl), for this call only


def bank(root: Path) -> dict[str, dict]:
    cases = {}
    for f in sorted((root / "bank").glob("*.jsonl")) + list(EXTRA_CASES):
        for c in lines(f):
            if c["id"] in cases:
                raise ValueError(f"case id twice in the bank: {c['id']}")
            if c.get("area") not in AREAS or c.get("set") not in ("dev", "regression", "heldout"):
                raise ValueError(f"case {c['id']}: needs an area of {AREAS} and a set")
            cases[c["id"]] = c
    return cases


def rubrics(root: Path) -> dict[str, dict]:
    p = root / "bank" / "rubrics.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def key(case_id: str, rubric_id: str, version: int, answer: str) -> str:
    """The same answer to the same case under the same rubric version is judged once, ever."""
    return hashlib.sha256(f"{case_id}\n{rubric_id}\nv{version}\n{norm(answer)}".encode()).hexdigest()[:20]


def cache(root: Path) -> dict[str, dict]:
    return {v["key"]: v for v in lines(root / "verdicts.jsonl")}


def fixed(case: dict, got: str, tests_ok: bool | None = None) -> tuple[str, str]:
    """The code check for one answer: ("pass"|"fail"|"open", cause). Plain substring checks on the raw answer:
    expect.all (every one), expect.any (at least one), expect.none (not one). A case with "tests" also needs
    tests_ok (its hidden tests ran green on the phone). Only an answer that passes every code check and has a
    rubric goes on to Claude as "open"."""
    e, got = case.get("expect") or {}, got or ""
    if not got.strip():
        return "fail", "no answer"
    if any(w not in got for w in e.get("all", [])) or (e.get("any") and not any(w in got for w in e["any"])):
        return "fail", "wrong answer"
    if any(w in got for w in e.get("none", [])):
        return "fail", "forbidden phrase"
    if case.get("tests"):
        if tests_ok is None:
            return "fail", "tests not run"
        if not tests_ok:
            return "fail", "code fails its tests"
    return ("open", "") if case.get("rubric") else ("pass", "")


def open_rows(root: Path, run: str):
    """Every answer of the run that code could not decide, with its cache key."""
    cases, rub = bank(root), rubrics(root)
    for r in lines(root / "runs" / run / "results.jsonl"):
        c = cases.get(r["case"])
        if not c or r.get("error") or r.get("fixed") != "open":
            continue
        rid = c.get("rubric")
        if rid not in rub:
            raise ValueError(f"case {c['id']} is open but names no known rubric")
        yield r, c, rid, key(c["id"], rid, rub[rid]["v"], r.get("answer", ""))


def packet(root: Path, run: str) -> dict:
    """Group what is still unjudged by rubric, in small batches, in a fixed shuffled order (hash order)."""
    seen, todo = cache(root), {}
    n_open = 0
    for r, c, rid, k in open_rows(root, run):
        n_open += 1
        if k not in seen and k not in todo:
            todo[k] = {"key": k, "rubric": rid, "case": c["id"],
                       "ask": c.get("say") or c.get("prompt") or c.get("turns"), "ideal": c.get("ideal", ""), "answer": r.get("answer", "")}
    by = defaultdict(list)
    for k in sorted(todo):                       # hash order: neighbours in a batch are arbitrary, and stable
        by[todo[k]["rubric"]].append(todo[k])
    out = []
    for rid in sorted(by):
        items = by[rid]
        for i in range(0, len(items), BATCH):
            out.append({"rubric": rid, "items": [{x: it[x] for x in ("key", "case", "ask", "ideal", "answer")} for it in items[i:i + BATCH]]})
    dump(root / "runs" / run / "packet.jsonl", out)
    return {"open": n_open, "to_judge": len(todo), "batches": len(out), "cached": n_open - len(todo)}


def take_verdicts(root: Path, run: str) -> dict:
    """Claude's verdicts go into the cache. A verdict needs a reason; null (unknown) is kept and counts as not passed."""
    wanted = {it["key"] for b in lines(root / "runs" / run / "packet.jsonl") for it in b["items"]}
    seen, added = cache(root), 0
    for v in lines(root / "runs" / run / "verdicts.jsonl"):
        if v.get("key") not in wanted:
            raise ValueError(f"verdict for a key that is not in the packet: {v.get('key')}")
        if v.get("pass") not in (True, False, None) or not str(v.get("why", "")).strip():
            raise ValueError(f"verdict {v['key']}: needs pass true/false/null and a reason")
        if v["key"] not in seen:
            added += 1
        seen[v["key"]] = {"key": v["key"], "pass": v["pass"], "why": v["why"], "cause": v.get("cause", ""), "run": run,
                          **({"corrected": v["corrected"]} if v.get("corrected") else {})}
    dump(root / "verdicts.jsonl", [seen[k] for k in sorted(seen)])
    return {"added": added, "missing": len(wanted - set(seen))}


def score(root: Path, run: str) -> dict:
    """Per case: all trials must pass for a "must" case, a majority for the rest. A phone error is not an answer."""
    cases, seen = bank(root), cache(root)
    verdict_key = {(r["case"], r.get("trial", 0), r.get("phone")): k for r, _, _, k in open_rows(root, run)}
    trials, errors, unjudged = defaultdict(list), 0, 0
    for r in lines(root / "runs" / run / "results.jsonl"):
        c = cases.get(r["case"])
        if not c:
            continue
        if r.get("error"):
            errors += 1
            continue
        if r.get("fixed") == "open":
            v = seen.get(verdict_key[(r["case"], r.get("trial", 0), r.get("phone"))])
            if v is None:
                unjudged += 1
                continue
            ok, cause = v["pass"] is True, v.get("cause") or ("unknown" if v["pass"] is None else "wrong answer")
        else:
            ok, cause = r.get("fixed") == "pass", r.get("cause") or "wrong answer"
        trials[r["case"]].append((ok, cause))
    per = {a: {s: [0, 0] for s in ("dev", "regression", "heldout")} for a in AREAS}
    causes, failed, must_failed = defaultdict(int), [], []
    for cid, ts in trials.items():
        c = cases[cid]
        good = sum(1 for ok, _ in ts if ok)
        ok = good == len(ts) if c.get("must") else good * 2 > len(ts)
        cell = per[c["area"]][c["set"]]
        cell[1] += 1
        cell[0] += ok
        if not ok:
            for _, cause in {(o, ca) for o, ca in ts if not o}:
                causes[cause] += 1
            if c["set"] != "heldout":            # a held-out failure is counted, never named or handed on
                failed.append(cid)
            if c.get("must"):
                must_failed.append(cid if c["set"] != "heldout" else "(held-out)")
    s = {"run": run, "per": per, "causes": dict(causes), "failed": sorted(failed), "must_failed": sorted(must_failed),
         "errors": errors, "unjudged": unjudged, "cases_run": len(trials), "cases_in_bank": len(cases)}
    (root / "runs" / run).mkdir(parents=True, exist_ok=True)
    (root / "runs" / run / "summary.json").write_text(json.dumps(s, indent=1, sort_keys=True), encoding="utf-8")
    return s


def rate(cell) -> float | None:
    return cell[0] / cell[1] if cell[1] else None


def run_ok(s: dict, known_causes: set[str]) -> list[str]:
    """Why one run does not count towards stable (empty list = it counts)."""
    why = []
    if s["unjudged"]:
        why.append(f"{s['unjudged']} answers not judged yet")
    if s["cases_run"] < s["cases_in_bank"]:
        why.append(f"only {s['cases_run']} of {s['cases_in_bank']} cases ran")
    if s["must_failed"]:
        why.append(f"must-not-break cases failed: {', '.join(s['must_failed'])}")
    reg = [0, 0]
    for a in AREAS:
        dev, held, r = (s["per"][a][k] for k in ("dev", "heldout", "regression"))
        reg[0] += r[0]
        reg[1] += r[1]
        d, h = rate(dev), rate(held)
        if d is None or h is None:
            why.append(f"{a}: no {'dev' if d is None else 'held-out'} cases ran")
            continue
        if d < TARGETS[a]:
            why.append(f"{a}: {d:.0%} is under its target {TARGETS[a]:.0%}")
        if h < TARGETS[a] - HELDOUT_GAP or h < d - HELDOUT_GAP:
            why.append(f"{a}: held-out {h:.0%} does not hold against dev {d:.0%}")
    if reg[1] and reg[0] / reg[1] < REGRESSION_TARGET:
        why.append(f"regression set at {reg[0] / reg[1]:.0%}, under {REGRESSION_TARGET:.0%}")
    new = set(s["causes"]) - known_causes
    if new:
        why.append(f"new failure types: {', '.join(sorted(new))}")
    return why


def gate(root: Path) -> dict:
    """Stable = the last STABLE_RUNS full runs each count, and none of them brought a failure type not seen before."""
    runs = sorted((json.loads(p.read_text(encoding="utf-8")) for p in (root / "runs").glob("*/summary.json")), key=lambda s: s["run"])
    known, verdicts = set(), []
    for i, s in enumerate(runs):
        why = run_ok(s, known if i else set(s["causes"]))      # the first run sets the known failure types
        verdicts.append({"run": s["run"], "counts": not why, "why": why})
        known |= set(s["causes"])
    streak = 0
    for v in reversed(verdicts):
        if not v["counts"]:
            break
        streak += 1
    return {"stable": streak >= STABLE_RUNS, "streak": streak, "needed": STABLE_RUNS, "runs": verdicts[-STABLE_RUNS:]}


def picks(root: Path, min_cases: int = 8) -> dict:
    """The bake-off table: for each device and area, every model's pass rate and median seconds over all runs, and
    the pick (best pass rate; within 3 points the faster one wins). Result lines carry "model" and "phone"; the
    device is workers.json's device name when "device" is given, else the phone. Unjudged open answers are left out,
    so a pick is only as good as what has been judged. A pick here is a proposal: a serving model changes only on
    cfg's yes."""
    cases, seen = bank(root), cache(root)
    rub = rubrics(root)
    cell = defaultdict(lambda: {"ok": 0, "n": 0, "ms": []})
    for run_dir in sorted((root / "runs").glob("*/")):
        for r in lines(run_dir / "results.jsonl"):
            c = cases.get(r.get("case"))
            if not c or r.get("error") or not r.get("model"):
                continue
            if r.get("fixed") == "open":
                v = seen.get(key(c["id"], c["rubric"], rub[c["rubric"]]["v"], r.get("answer", "")))
                if v is None:
                    continue
                ok = v["pass"] is True
            else:
                ok = r.get("fixed") == "pass"
            x = cell[(r.get("device") or r.get("phone"), c["area"], r["model"])]
            x["ok"] += ok
            x["n"] += 1
            if r.get("ms"):
                x["ms"].append(r["ms"])
    table = defaultdict(dict)
    for (dev, area, model), x in cell.items():
        ms = sorted(x["ms"])
        table[(dev, area)][model] = {"rate": round(x["ok"] / x["n"], 3), "n": x["n"], "median_s": round(ms[len(ms) // 2] / 1000, 1) if ms else None}
    out = {}
    for (dev, area), models in sorted(table.items()):
        ok = {m: v for m, v in models.items() if v["n"] >= min_cases}
        pick = None
        if ok:
            best = max(v["rate"] for v in ok.values())
            near = {m: v for m, v in ok.items() if v["rate"] >= best - 0.03}
            pick = min(near, key=lambda m: (near[m]["median_s"] is None, near[m]["median_s"] or 0, -near[m]["rate"], m))
        out.setdefault(dev, {})[area] = {"pick": pick, "models": models}
    (root / "picks.json").write_text(json.dumps(out, indent=1, sort_keys=True), encoding="utf-8")
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="The eval loop's brain side: judging packets, verdict cache, scores, stable gate.")
    ap.add_argument("cmd", choices=("packet", "verdicts", "score", "gate", "picks"))
    ap.add_argument("--run")
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--cases", action="append", default=[], help="an extra case file outside bank/ (repeatable)")
    a = ap.parse_args(argv)
    root = Path(a.root)
    EXTRA_CASES[:] = [Path(p) if Path(p).is_absolute() else root / p for p in a.cases]
    if a.cmd not in ("gate", "picks") and not a.run:
        ap.error("--run is needed")
    out = {"packet": lambda: packet(root, a.run), "verdicts": lambda: take_verdicts(root, a.run),
           "score": lambda: score(root, a.run), "gate": lambda: gate(root), "picks": lambda: picks(root)}[a.cmd]()
    print(json.dumps(out, indent=1, sort_keys=True))
    return 0 if a.cmd != "gate" or out["stable"] else 1


if __name__ == "__main__":
    sys.exit(main())
