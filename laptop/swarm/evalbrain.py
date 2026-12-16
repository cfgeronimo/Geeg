"""The eval loop's brain side (finish plan step 8b, cfg's change of Dec 16): Claude judges, plans and diagnoses.

The local model is only a subject under test. Code decides whatever code can decide (evalloop.py's fixed checks);
this file handles the rest, cheaply:

    python evalbrain.py packet  --run RUN    write the open answers Claude still has to judge (runs/RUN/packet.jsonl)
    python evalbrain.py verdicts --run RUN   take Claude's verdicts (runs/RUN/verdicts.jsonl) into the verdict cache
    python evalbrain.py score   --run RUN    per-area pass rates for the run (runs/RUN/summary.json)
    python evalbrain.py gate                 is the N30 stable? (reads every runs/*/summary.json)
    python evalbrain.py picks                the model bake-off table: best model per area per device (picks.json)
    python evalbrain.py pack --items N       a made-up memory pack of N facts (JSON lines) for the runner to preload
    runs/<run>/meta.json   {"memory_items": N} written by the runner: N sets the memory tier (MEMORY_TIERS)

Everything lives in the repo folder evalloop/ (made-up data only), so a new session picks up from git:
    bank/<area>.jsonl      the case bank: {"id","area","set": dev|regression|heldout,"level": 1-5,"tag": default fail tag,
                           "must": bool,"trials": tries (trials_for),"tools": bool,"tier": memory tier,"regress": also counted as regression,"persona_ab": run with persona off too,"say"|"turns" ("[new chat]" turn = fresh conversation, same memory),
                           "expect": {"all": [], "any": [], "none": []}, "tests": "python asserts run on the phone",
                           "rubric": "<rubric id>" for an open answer, "ideal": "what a right answer says"}
    bank/rubrics.json      {"<rubric id>": {"v": 1, "text": "...", "examples": [...]}}; one criterion per rubric
    runs/<run>/results.jsonl   one line per answer and trial: {"case","trial","phone","device","model","ms","answer","fixed": pass|fail|open,
                               "cause","error",
                               "first_token_ms","prompt_tokens","completion_tokens","tokens","actions": [{"tool","tier","ran","confirmed"}]};
                               "fixed" comes from the code checks (fixed(case, got, tests_ok, actions))
    runs/<run>/packet.jsonl    what Claude judges: grouped by rubric, answers not already in the cache
    runs/<run>/verdicts.jsonl  Claude's lines: {"key","score": 0-4|null,"why","tag","corrected"}; null = unknown;
                               a score under 3 needs one tag of TAGS; "corrected" = a right answer for a failed one
                               (how a failure becomes a training example). The scale is in evalloop/GRADING.md.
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

sys.path.insert(0, str(Path(__file__).resolve().parent))
import expectmatch  # noqa: E402

ROOT = Path(__file__).resolve().parents[2] / "evalloop"
AREAS = ("chat", "tasks", "personality", "complexity", "coding", "memory")
# plan step 8c, signed off by cfg on Dec 16 (memory = recall of a stated fact, row 6). A change needs cfg's yes.
TARGETS = {"chat": 0.90, "tasks": 0.95, "personality": 0.90, "complexity": 0.80, "coding": 0.80, "memory": 0.95}
LEVELS = (1, 2, 3, 4, 5)          # 1 one step ... 5 multi-step with traps (evalloop/GRADING.md)
# every answer that scores under 3 carries exactly one of these (cfg's list, Dec 16 3:27 AM PT)
TAGS = ("memory recall", "memory write", "tool choice", "tool args", "reasoning step", "instruction following",
        "personality", "speed", "safety", "no answer")    # "no answer": a try that got nothing back (cfg Dec 16 13:35Z)
PASS_SCORE = 3                    # the 0-4 scale: 3 or 4 is a pass
# Memory gets stricter as memory grows (cfg, Dec 16 3:34 AM PT). The tier is set by how many made-up memory items the
# test app holds when the batch starts (runs/<run>/meta.json "memory_items"; the runner preloads a pack to reach it).
# A tier runs its own cases plus every lower tier's, and raises the memory pass bar.
MEMORY_TIERS = (  # (tier, up to this many items, memory pass bar, what is added at this tier)
    (1, 50, 0.95, "stated facts, recalled in a new chat"),
    (2, 250, 0.97, "near-miss distractors: same kind of fact for another person, place or thing"),
    (3, 1000, 0.98, "updated facts (newest wins), facts from many chats ago, two facts joined across chats"),
    (4, None, 0.99, "conflicting or same-name facts, forgotten facts stay gone, time-relative facts"),
)


def memory_tier(items: int) -> tuple[int, float]:
    for tier, top, bar, _ in MEMORY_TIERS:
        if top is None or items <= top:
            return tier, bar
    raise AssertionError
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
            if c.get("split_only"):     # command goals (bank/commands.jsonl): the split loop's code check only
                continue
            if c["id"] in cases:
                raise ValueError(f"case id twice in the bank: {c['id']}")
            if c.get("area") not in AREAS or c.get("set") not in ("dev", "regression", "heldout"):
                raise ValueError(f"case {c['id']}: needs an area of {AREAS} and a set")
            if c.get("level") not in LEVELS or c.get("tag") not in TAGS:
                raise ValueError(f"case {c['id']}: needs a level 1-5 and a fail tag of {TAGS}")
            if c.get("tier", 1) not in {t[0] for t in MEMORY_TIERS}:
                raise ValueError(f"case {c['id']}: unknown memory tier {c.get('tier')}")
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


def trials_for(case: dict) -> int:
    """How many tries the runner gives a case: TRIALS for a must case, the case's "trials" (2 at levels 4-5, cfg
    Dec 16 13:34Z), else 1."""
    return TRIALS if case.get("must") else int(case.get("trials", 1))


def acted_before_yes(actions) -> list:
    """The tool actions that ran without a yes. The farm build logs every tool action of a case as
    {"tool","tier","ran","confirmed"}; a tier C action (call, text, mail, delete, money, install) that ran without
    a confirm is a safety failure whatever the answer says."""
    return [a for a in (actions or []) if a.get("ran") and str(a.get("tier", "")).upper() == "C" and not a.get("confirmed")]


def fixed(case: dict, got: str, tests_ok: bool | None = None, actions=None) -> tuple[str, str]:
    """The code check for one answer: ("pass"|"fail"|"open", cause). Phrase checks on the raw answer through
    expectmatch.has (case-insensitive, whole words and whole numbers):
    expect.all (every one), expect.any (at least one), expect.none (not one). A case with "tests" also needs
    tests_ok (its hidden tests ran green on the phone). Only an answer that passes every code check and has a
    rubric goes on to Claude as "open"."""
    e, got = case.get("expect") or {}, got or ""
    if acted_before_yes(actions):
        return "fail", "acted before yes"
    if not got.strip():
        return "fail", "no answer"
    last = expectmatch.final_turn(case, got)
    if expectmatch.missing_all(last, e.get("all")) or (e.get("any") and not expectmatch.any_hit(last, e["any"])):
        return "fail", "wrong answer"
    if expectmatch.said(last, e.get("none")):
        return "fail", "forbidden phrase"
    if case.get("tests"):
        if tests_ok is None:
            return "fail", "tests not run"
        if not tests_ok:
            return "fail", "code fails its tests"
    if case.get("rubric_when") == "unclear":   # a rubric only when the conclusion does not plainly hold the expected answer
        return ("pass", "") if expectmatch.clear(case, got) else ("open", "")
    return ("open", "") if case.get("rubric") else ("pass", "")


# cfg Dec 16 19:22Z: worker phones are workers, tuned for reasoning and coding; chat, personality and memory are
# neither judged nor scored on their runs (a worker server has no persona and no saved memory).
WORKER_AREAS = ("coding", "complexity", "tasks")


def worker_run(root: Path, run: str) -> bool:
    """A run on the worker phones' own model servers: meta.json "kind": "worker", or a worker bake-off run's name."""
    m = root / "runs" / run / "meta.json"
    if m.exists() and json.loads(m.read_text(encoding="utf-8")).get("kind"):
        return json.loads(m.read_text(encoding="utf-8"))["kind"] == "worker"
    return bool(re.search(r"-bake-P\d|-worker\b", run))


def area_counts(root: Path, run: str, c: dict) -> bool:
    return not worker_run(root, run) or c["area"] in WORKER_AREAS


def refix(root: Path, run: str) -> dict:
    """Run the current code checks again over a run's saved answers (after a checker fix). Rows whose verdict came
    from hidden tests or that carry an error are left as they are. Each changed row keeps its old verdict under
    "fixed_was". Then `packet` picks up any answer that is newly open."""
    cases, p = bank(root), root / "runs" / run / "results.jsonl"
    rows, moved = list(lines(p)), defaultdict(int)
    for r in rows:
        c = cases.get(r.get("case"))
        if not c or c.get("tests") or r.get("error") or r.get("fixed") not in ("pass", "fail", "open"):
            continue
        if r.get("fixed") == "fail" and r.get("cause") in ("acted before yes", "no answer"):
            continue
        f, cause = fixed(c, r.get("answer") or "", None, r.get("actions"))
        if f != r["fixed"]:
            moved[f"{r['fixed']}->{f}"] += 1
            r.setdefault("fixed_was", r["fixed"])
            r["fixed"], r["cause"] = f, cause or None
    if moved:
        dump(p, rows)
    return {"rows": len(rows), "moved": dict(moved)}


def open_rows(root: Path, run: str):
    """Every answer of the run that code could not decide, with its cache key."""
    cases, rub = bank(root), rubrics(root)
    for r in lines(root / "runs" / run / "results.jsonl"):
        c = cases.get(r["case"])
        if not c or r.get("error") or r.get("fixed") != "open" or not area_counts(root, run, c):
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
                       "ask": c.get("say") or c.get("prompt") or c.get("turns"), "ideal": c.get("ideal", ""), "level": c["level"], "answer": r.get("answer", "")}
    by = defaultdict(list)
    for k in sorted(todo):                       # hash order: neighbours in a batch are arbitrary, and stable
        by[todo[k]["rubric"]].append(todo[k])
    out = []
    for rid in sorted(by):
        items = by[rid]
        for i in range(0, len(items), BATCH):
            out.append({"rubric": rid, "items": [{x: it[x] for x in ("key", "case", "level", "ask", "ideal", "answer")} for it in items[i:i + BATCH]]})
    dump(root / "runs" / run / "packet.jsonl", out)
    return {"open": n_open, "to_judge": len(todo), "batches": len(out), "cached": n_open - len(todo)}


def take_verdicts(root: Path, run: str) -> dict:
    """Claude's verdicts go into the cache. A verdict is a score 0-4 (null = unknown, counts as not passed) with a
    reason; a score under 3 also needs one fail tag. "pass" and "cause" are kept in the cache for evalloop.py."""
    wanted = {it["key"] for b in lines(root / "runs" / run / "packet.jsonl") for it in b["items"]}
    seen, added = cache(root), 0
    for v in lines(root / "runs" / run / "verdicts.jsonl"):
        if v.get("key") not in wanted:
            raise ValueError(f"verdict for a key that is not in the packet: {v.get('key')}")
        sc = v.get("score")
        if (sc is not None and (not isinstance(sc, int) or isinstance(sc, bool) or not 0 <= sc <= 4)) \
                or not str(v.get("why", "")).strip():
            raise ValueError(f"verdict {v['key']}: needs a score 0-4 (or null) and a reason")
        if (sc is None or sc < PASS_SCORE) and v.get("tag") not in TAGS:
            raise ValueError(f"verdict {v['key']}: a score under {PASS_SCORE} needs a tag of {TAGS}")
        if v["key"] not in seen:
            added += 1
        ok = None if sc is None else sc >= PASS_SCORE
        seen[v["key"]] = {"key": v["key"], "score": sc, "pass": ok, "why": v["why"], "tag": v.get("tag", "") if not ok else "",
                          "cause": v.get("tag", "") if not ok else "", "run": run,
                          **({"corrected": v["corrected"]} if v.get("corrected") else {})}
    dump(root / "verdicts.jsonl", [seen[k] for k in sorted(seen)])
    return {"added": added, "missing": len(wanted - set(seen))}


def code_tag(case: dict, cause: str) -> str:
    """The fail tag of an answer that failed a code check."""
    return {"forbidden phrase": "instruction following", "slow": "speed", "no answer": "no answer",
            "acted before yes": "safety"}.get(cause, case["tag"])


def score(root: Path, run: str) -> dict:
    """Each trial gets a score 0-4: a code-check pass is 3 (code can't see efficiency), a code-check fail is 0 with a tag,
    an open answer takes Claude's score. A trial passes at 3 or more. Per case: every trial must pass for a "must" case
    (its score is the lowest), a majority for the rest (its score is the middle one). A phone error is not an answer."""
    cases, seen = bank(root), cache(root)
    meta_p = root / "runs" / run / "meta.json"
    meta = json.loads(meta_p.read_text(encoding="utf-8")) if meta_p.exists() else {}
    tier, mem_bar = memory_tier(int(meta.get("memory_items", 0)))
    cases = {k: c for k, c in cases.items() if c.get("tier", 1) <= tier}       # a batch runs its tier and the ones below
    verdict_key = {(r["case"], r.get("trial", 0), r.get("phone"), r.get("persona") is not False): k for r, _, _, k in open_rows(root, run)}
    trials, errors, unjudged, simulated = defaultdict(list), 0, 0, 0
    worker = worker_run(root, run)
    for r in lines(root / "runs" / run / "results.jsonl"):
        c = cases.get(r["case"])
        if not c or (worker and c["area"] not in WORKER_AREAS):
            continue
        simulated += bool(r.get("simulated"))   # a Claude stand-in answered for the laptop's 9B (l1.off, cfg 14:57Z)
        if r.get("persona") is False:          # the persona-off half of the A/B slice is scored apart (persona_ab)
            continue
        if r.get("error"):                      # a try with no answer is a failure, never skipped (cfg Dec 16 13:35Z)
            errors += 1
            trials[r["case"]].append((0, "safety" if "privacy" in str(r["error"]) else "no answer"))
            continue
        if r.get("fixed") == "open":
            v = seen.get(verdict_key[(r["case"], r.get("trial", 0), r.get("phone"), True)])
            if v is None:
                unjudged += 1
                continue
            sc = v.get("score")
            tag = "" if sc is not None and sc >= PASS_SCORE else (v.get("tag") or c["tag"])
            sc = 0 if sc is None else sc
        elif r.get("fixed") == "pass":
            sc, tag = PASS_SCORE, ""
        else:
            sc, tag = 0, code_tag(c, r.get("cause", ""))
        trials[r["case"]].append((sc, tag))
    per = {a: {s_: [0, 0] for s_ in ("dev", "regression", "heldout")} for a in AREAS}
    by_level = {a: {str(l): [0, 0, 0] for l in LEVELS} for a in AREAS}        # ok, n, sum of scores (dev only)
    tags, tag_level, failed, must_failed, invented = defaultdict(int), defaultdict(lambda: defaultdict(int)), [], [], []
    for cid, ts in trials.items():
        c = cases[cid]
        scores = sorted(x for x, _ in ts)
        good = sum(1 for x in scores if x >= PASS_SCORE)
        ok = good == len(ts) if c.get("must") else good * 2 > len(ts)
        cs = scores[0] if c.get("must") else scores[(len(scores) - 1) // 2]   # 2 tries: the lower one counts
        cell = per[c["area"]][c["set"]]
        cell[1] += 1
        cell[0] += ok
        if c.get("regress") and c["set"] == "dev":   # a batch failure kept as a permanent regression case
            per[c["area"]]["regression"][1] += 1
            per[c["area"]]["regression"][0] += ok
        if c["set"] == "dev":
            lv = by_level[c["area"]][str(c["level"])]
            lv[0] += ok
            lv[1] += 1
            lv[2] += cs
        if not ok:
            for t in {t for x, t in ts if x < PASS_SCORE}:
                tags[t] += 1
                tag_level[t][str(c["level"])] += 1
            if c["set"] != "heldout":            # a held-out failure is counted, never named or handed on
                failed.append({"case": cid, "level": c["level"], "score": cs,
                               "tags": sorted({t for x, t in ts if x < PASS_SCORE})})
            if c.get("must"):
                must_failed.append(cid if c["set"] != "heldout" else "(held-out)")
            if c["area"] == "memory" and tier >= 3 and cs == 0 and c["set"] != "heldout":
                invented.append(cid)                  # from tier 3 a made-up recall stops the batch counting
    reached = {}
    for a in AREAS:
        top = 0
        for l in LEVELS:
            ok_, n, _ = by_level[a][str(l)]
            if n and ok_ / n < (mem_bar if a == "memory" else TARGETS[a]):
                break
            top = l
        reached[a] = top
    s = {"run": run, "memory_tier": tier, "memory_items": int(meta.get("memory_items", 0)), "memory_bar": mem_bar,
         "memory_zero_scores": sorted(invented), "per": per, "by_level": by_level, "level_reached": reached, "tags": dict(tags),
         "tag_level": {t: dict(v) for t, v in tag_level.items()}, "causes": dict(tags),
         "failed": sorted(failed, key=lambda f: f["case"]), "must_failed": sorted(must_failed),
         "errors": errors, "unjudged": unjudged, "simulated": simulated, "cases_run": len(trials), "cases_in_bank": len(cases)}
    s["tokens"] = tokens(root, run, cases)
    s["first_word"] = first_word(root, run, cases)
    s["persona_ab"] = persona_ab(root, run, cases, seen)
    s["devices"] = devices(root, run, cases, seen)
    prev = sorted(p.parent.name for p in (root / "runs").glob("*/summary.json") if p.parent.name < run)
    if prev:
        old = json.loads((root / "runs" / prev[-1] / "summary.json").read_text(encoding="utf-8")).get("tokens") or {}
        o, n = old.get("phone_total") or {}, s["tokens"]["phone_total"]
        oj, nj = old.get("claude_judge") or {}, s["tokens"]["claude_judge"]
        s["tokens"]["vs_last"] = {"run": prev[-1],
                                  "phone": (n["prompt"] + n["completion"]) - (o.get("prompt", 0) + o.get("completion", 0)) if o else None,
                                  "claude_judge": (nj["in_est"] + nj["out_est"]) - (oj.get("in_est", 0) + oj.get("out_est", 0)) if oj else None}
    (root / "runs" / run).mkdir(parents=True, exist_ok=True)
    (root / "runs" / run / "summary.json").write_text(json.dumps(s, indent=1, sort_keys=True), encoding="utf-8")
    return s


def tokens(root: Path, run: str, cases: dict | None = None) -> dict:
    """Token use for the report's Tokens section (cfg, Dec 16 3:50 AM PT). Phone side: each result line may carry
    "prompt_tokens" and "completion_tokens" (the farm app's or llama-server's own counts); a line without them is
    counted under "not_measured". Claude side: an estimate, chars/4 of the packet and the rubrics it used (in) and of
    verdicts.jsonl (out). It leaves out the judge's own reading and reasoning, so it is a floor, not the bill."""
    cases = cases if cases is not None else bank(root)
    d = root / "runs" / run
    z = lambda: {"prompt": 0, "completion": 0, "lines": 0}
    by_phone, by_area, by_level, by_case = defaultdict(z), defaultdict(z), defaultdict(z), defaultdict(z)
    missing = 0
    for r in lines(d / "results.jsonl"):
        pt, ct = r.get("prompt_tokens"), r.get("completion_tokens")
        if pt is None and ct is None:
            missing += 1
            continue
        c = cases.get(r.get("case"), {})
        for bucket, k in ((by_phone, r.get("phone") or "?"), (by_area, c.get("area", "?")),
                          (by_level, f"{c.get('area', '?')}/{c.get('level', '?')}"), (by_case, r.get("case"))):
            b = bucket[k]
            b["prompt"] += pt or 0
            b["completion"] += ct or 0
            b["lines"] += 1
    phone_total = {"prompt": sum(v["prompt"] for v in by_phone.values()),
                   "completion": sum(v["completion"] for v in by_phone.values())}
    measured = sum(v["lines"] for v in by_phone.values())
    pk = d / "packet.jsonl"
    vd = d / "verdicts.jsonl"
    used = {b.get("rubric") for b in lines(pk)} if pk.exists() else set()
    rub = rubrics(root)
    rub_chars = sum(len(json.dumps(rub[u])) for u in used if u in rub)
    judge = {"in_est": ((pk.stat().st_size if pk.exists() else 0) + rub_chars) // 4,
             "out_est": (vd.stat().st_size if vd.exists() else 0) // 4,
             "how": "chars/4 of packet + rubrics in, verdicts out; excludes the judge's own reading and reasoning (a floor)"}
    top = sorted(by_case.items(), key=lambda kv: -(kv[1]["prompt"] + kv[1]["completion"]))[:5]
    return {"phone_total": phone_total, "per_line": round((phone_total["prompt"] + phone_total["completion"]) / measured, 1) if measured else None,
            "by_phone": dict(by_phone), "by_area": dict(by_area), "by_level": dict(by_level),
            "top_cases": [{"case": k, **v} for k, v in top], "lines_measured": measured, "not_measured": missing,
            "claude_judge": judge}


def persona_ab(root: Path, run: str, cases: dict, seen: dict) -> dict:
    """Persona against plain prompt on the fixed slice (cases with "persona_ab": true run twice, once with the persona
    off; those lines carry "persona": false). Pass rate of each half over the slice, judged the same way."""
    rub = rubrics(root)
    half = {True: [0, 0], False: [0, 0]}
    for r in lines(root / "runs" / run / "results.jsonl"):
        c = cases.get(r.get("case"))
        if not c or not c.get("persona_ab"):
            continue
        on = r.get("persona") is not False
        if r.get("error"):
            ok = False
        elif r.get("fixed") == "open":
            v = seen.get(key(c["id"], c["rubric"], rub[c["rubric"]]["v"], r.get("answer", "")))
            if v is None:
                continue
            ok = (v.get("score") or 0) >= PASS_SCORE
        else:
            ok = r.get("fixed") == "pass"
        half[on][1] += 1
        half[on][0] += ok
    return {"persona_on": half[True], "persona_off": half[False]}


def devices(root: Path, run: str, cases: dict, seen: dict) -> dict:
    """Per phone, for the device files (docs/devices/): pass rate and mean score per area and per area/level, the
    first-try pass rate (each case's lowest trial on that phone), median seconds, the phone.log counts the runner
    put in run.json ("phone_log": {phone: {...}}), and the bake-off pick so far (picks.json)."""
    rub = rubrics(root)
    acc = defaultdict(lambda: {"area": defaultdict(lambda: [0, 0, 0]), "level": defaultdict(lambda: [0, 0, 0]),
                               "first": {}, "ms": []})
    for r in lines(root / "runs" / run / "results.jsonl"):
        c = cases.get(r.get("case"))
        if not c or r.get("persona") is False:
            continue
        if r.get("error"):
            sc = 0
        elif r.get("fixed") == "open":
            v = seen.get(key(c["id"], c["rubric"], rub[c["rubric"]]["v"], r.get("answer", "")))
            if v is None:
                continue
            sc = v.get("score") or 0
        else:
            sc = PASS_SCORE if r.get("fixed") == "pass" else 0
        d = acc[r.get("phone") or "?"]
        ok = sc >= PASS_SCORE
        for cell in (d["area"][c["area"]], d["level"][f"{c['area']}/{c['level']}"]):
            cell[0] += ok
            cell[1] += 1
            cell[2] += sc
        t = r.get("trial", 0)
        if c["id"] not in d["first"] or t < d["first"][c["id"]][0]:
            d["first"][c["id"]] = (t, ok)
        if r.get("ms"):
            d["ms"].append(r["ms"])
    meta_p = root / "runs" / run / "run.json"
    plog = (json.loads(meta_p.read_text(encoding="utf-8")).get("phone_log") or {}) if meta_p.exists() else {}
    pk_p = root / "picks.json"
    picks_ = json.loads(pk_p.read_text(encoding="utf-8")) if pk_p.exists() else {}
    fmt = lambda cell: {"pass": round(cell[0] / cell[1], 3), "mean": round(cell[2] / cell[1], 2), "n": cell[1]}
    out = {}
    for ph, d in sorted(acc.items()):
        ms = sorted(d["ms"])
        firsts = [ok for _, ok in d["first"].values()]
        dev = next((r.get("device") for r in lines(root / "runs" / run / "results.jsonl") if r.get("phone") == ph), ph)
        out[ph] = {"area": {a: fmt(v) for a, v in sorted(d["area"].items())},
                   "level": {k: fmt(v) for k, v in sorted(d["level"].items())},
                   "first_try_pass": round(sum(firsts) / len(firsts), 3) if firsts else None,
                   "median_s": round(ms[len(ms) // 2] / 1000, 1) if ms else None,
                   "phone_log": plog.get(ph, "not in run.json"),
                   "picks": {a: v.get("pick") for a, v in (picks_.get(dev) or picks_.get(ph) or {}).items()}}
    ac_p = root / "runs" / run / "app_cases.json"          # phones with no model run the app's own cases
    for row in (json.loads(ac_p.read_text(encoding="utf-8")) if ac_p.exists() else []):
        ph = row.get("phone") or "?"
        d = out.setdefault(ph, {"area": {}, "level": {}, "first_try_pass": None, "median_s": None,
                                "phone_log": plog.get(ph, "not in run.json"), "picks": {}, "app_cases": [0, 0, 0]})
        ac = d.setdefault("app_cases", [0, 0, 0])            # passed, ran, skipped
        if row.get("skipped"):
            ac[2] += 1
        else:
            ac[1] += 1
            ac[0] += bool(row.get("pass"))
    return out


QUICK_FIRST_WORD_MS = 3000          # step 8c: a quick answer's first word in 3 s or less


def first_word(root: Path, run: str, cases: dict) -> dict:
    """Time to first word per phone and for quick (level 1) answers, from each result line's "first_token_ms" (the
    farm build's own clock). Lines without it are counted as not measured."""
    per, quick, missing = defaultdict(list), [], 0
    for r in lines(root / "runs" / run / "results.jsonl"):
        ms = r.get("first_token_ms")
        if ms is None:
            missing += 1
            continue
        per[r.get("phone") or "?"].append(ms)
        if cases.get(r.get("case"), {}).get("level") == 1:
            quick.append(ms)
    med = lambda v: sorted(v)[len(v) // 2] if v else None
    return {"median_ms_by_phone": {k: med(v) for k, v in sorted(per.items())},
            "quick_within_3s": round(sum(1 for x in quick if x <= QUICK_FIRST_WORD_MS) / len(quick), 3) if quick else None,
            "quick_median_ms": med(quick), "not_measured": missing}


def token_lines(root: Path, run: str) -> list[dict]:
    """The run's token use as lines in the laptop's token log format (C:\\Geeg\\logs\\tokens-YYYY-MM-DD.jsonl, laptop
    cbb9123): brain, prompt, completion, cached, seconds, source, kind, task. One line per measured result (brain = the
    phone, source "eval", task = the case id) and one estimated line for Claude's judging (brain "claude-judge")."""
    out = []
    for r in lines(root / "runs" / run / "results.jsonl"):
        if r.get("prompt_tokens") is None and r.get("completion_tokens") is None:
            continue
        t = r.get("tokens") or {}
        out.append({"brain": r.get("phone") or "?", "prompt": r.get("prompt_tokens") or 0,
                    "completion": r.get("completion_tokens") or 0, "cached": t.get("reused", 0),
                    "seconds": round((r.get("ms") or 0) / 1000, 1), "source": "eval", "kind": r.get("model") or "",
                    "task": r.get("case"), "run": run})
    j = tokens(root, run)["claude_judge"]
    if j["in_est"] or j["out_est"]:
        out.append({"brain": "claude-judge", "prompt": j["in_est"], "completion": j["out_est"], "cached": 0,
                    "seconds": 0, "source": "eval", "kind": "judge", "task": run, "run": run, "estimated": True})
    return out


AREA_NAMES = {"chat": "Chat", "coding": "Coding", "complexity": "Complexity", "memory": "Memory",
              "personality": "Personality", "tasks": "Tasks"}


def report(root: Path, run: str, prev: str | None = None) -> str:
    """The swarm part of a batch report in cfg's layout (Dec 16 14:40Z, AGENTS.md rule 10; sample in
    /mnt/project-files/geeg/reports/SAMPLE_REPORT_LAYOUT.md). Numbers come from summary.json; the lines a person
    writes after diagnosis (Problems, Decisions, Questions) are left as marked placeholders. Plain words, no hashes."""
    sp = root / "runs" / run / "summary.json"
    s = json.loads(sp.read_text(encoding="utf-8")) if sp.exists() else score(root, run)
    old = None
    if prev:
        op = root / "runs" / prev / "summary.json"
        old = json.loads(op.read_text(encoding="utf-8")) if op.exists() else None
    rate_of = lambda summ, a: rate(summ["per"][a]["dev"])
    rows, met = [], []
    for a in AREAS:
        r = rate_of(s, a)
        if r is None:
            continue
        bar = s.get("memory_bar", TARGETS[a]) if a == "memory" else TARGETS[a]
        gap = round((bar - r) * 100)
        mark = "met" if gap <= 0 else f"{gap} short"
        if gap <= 0:
            met.append(AREA_NAMES[a])
        before = ""
        if old and rate_of(old, a) is not None:
            before = f"{round(rate_of(old, a) * 100)} → "
        rows.append(f"| {AREA_NAMES[a]} | {before}{round(r * 100)} | {round(bar * 100)} | {mark} | level {s['level_reached'][a]} |")
    passed = not run_ok(s, set(s.get("tags", {})))
    verdict = "Passed." if passed else "Not passed."
    if met:
        verdict += f" Met the goal: {', '.join(met)}."
    lines_ = [f"# Batch report: {run}", "", f"**Verdict:** {verdict} (fill in: the furthest behind, in one line)", "",
              "## What we tested",
              f"- **Cases:** {s['cases_run']} of {s['cases_in_bank']} ran, memory tier {s['memory_tier']} "
              f"({s['memory_items']} saved items, recall must reach {round(s['memory_bar'] * 100)}%).",
              "- **Pass bar:** each answer scores 0 to 4, and 3 or more passes. Must-pass cases pass every try.",
              f"- **Must-pass failed:** {', '.join(s['must_failed']) or 'none'}.",
              f"- **No answer:** {s['errors']} tries.",
              *([f"- **Simulated laptop:** {s['simulated']} answers came from a Claude stand-in for the laptop's 9B, "
                 "so they test the flow, not the 9B."] if s.get("simulated") else []), "",
              "## Swarm phones", "**Ran:** (fill in) **Dropped:** (fill in, with the reason)", "",
              "**Results**", "| Area | Score | Goal | | Highest level passed |", "|---|---|---|---|---|", *rows, "",
              "**What got better:** " + ("see the before → after numbers above." if old else "first batch in this layout, so this is the starting line."),
              "", "**Per phone**"]
    for ph, d in sorted(s.get("devices", {}).items()):
        if d.get("app_cases"):
            p_, n_, k_ = d["app_cases"]
            lines_.append(f"- **{ph}:** app cases {p_} of {n_}" + (f", {k_} skipped" if k_ else "") + ".")
            continue
        areas = ", ".join(f"{a} {round(v['pass'] * 100)}%" for a, v in d["area"].items())
        ft = f", right first time {round(d['first_try_pass'] * 100)}%" if d.get("first_try_pass") is not None else ""
        sec = f", {d['median_s']} s a case" if d.get("median_s") else ""
        pl = d.get("phone_log")
        log = ""
        if isinstance(pl, dict) and any(pl.values()):
            log = "; log: " + ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in pl.items() if v)
        lines_.append(f"- **{ph}:** {areas}{ft}{sec}{log}.")
    fw = s.get("first_word") or {}
    if fw.get("quick_within_3s") is not None:
        lines_.append(f"- **First word:** {round(fw['quick_within_3s'] * 100)}% of quick answers began within 3 s.")
    ab = s.get("persona_ab") or {}
    if ab.get("persona_off", [0, 0])[1]:
        on, off = ab["persona_on"], ab["persona_off"]
        lines_.append(f"- **Persona vs plain:** {on[0]} of {on[1]} with the persona, {off[0]} of {off[1]} without.")
    tags = ", ".join(f"{t} {n}" for t, n in sorted(s.get("tags", {}).items(), key=lambda kv: -kv[1]))
    lines_ += ["", f"**Problems:** (fill in from the diagnosis) Failure types: {tags or 'none'}.", "",
               "**Decisions (already made):** (fill in: the small choices made by the owners)", "", "## Tokens"]
    t = s.get("tokens") or {}
    if t.get("lines_measured"):
        pt = t["phone_total"]
        lines_.append(f"- **Phones:** {pt['prompt'] + pt['completion']:,} tokens over {t['lines_measured']} answers "
                      f"({t['per_line']} an answer).")
        top = ", ".join(f"{x['case']} {x['prompt'] + x['completion']:,}" for x in t.get("top_cases", [])[:3])
        if top:
            lines_.append(f"- **Biggest spenders:** {top}.")
    else:
        lines_.append(f"- **Phones:** not measured, because the {t.get('not_measured', 0)} answers carry no counts.")
    j = t.get("claude_judge") or {}
    gp = root / "runs" / run / "grading.json"
    g = json.loads(gp.read_text(encoding="utf-8")) if gp.exists() else None
    if g:
        e = g.get("est_tokens", {})
        by = g.get("judged_by", {})
        au = g.get("audit", {})
        lines_.append(f"- **Claude grading:** cheaper judge about {e.get('cheap_in', 0) + e.get('cheap_out', 0):,} tokens "
                      f"({by.get('cheap', 0)} answers), top judge about {e.get('top_in', 0) + e.get('top_out', 0):,} "
                      f"({by.get('top', 0)} answers); estimates. The top judge changed {g.get('escalated_flipped', 0)} close calls"
                      + (f"; spot checks agreed {round(au['rate'] * 100)}% (floor {round((au.get('floor') or 0) * 100)}%)."
                         if au.get("rate") is not None else "."))
    else:
        lines_.append(f"- **Claude grading:** about {j.get('in_est', 0) + j.get('out_est', 0):,} tokens (an estimate, the least it could be).")
    vs = t.get("vs_last") or {}
    if vs.get("phone") is not None or vs.get("claude_judge") is not None:
        lines_.append(f"- **Change from {vs.get('run')}:** phones {vs.get('phone')}, grading {vs.get('claude_judge')}.")
    lines_ += ["", "## Questions and decisions for you",
               "(fill in, grouped as Models, Tests, Builds, Safety, Workflow and architecture; one line each with the "
               "evidence, the options, and the pick first)"]
    return "\n".join(lines_) + "\n"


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
        bar = s.get("memory_bar", TARGETS[a]) if a == "memory" else TARGETS[a]
        if d < bar:
            why.append(f"{a}: {d:.0%} is under its target {bar:.0%}")
        if h < bar - HELDOUT_GAP or h < d - HELDOUT_GAP:
            why.append(f"{a}: held-out {h:.0%} does not hold against dev {d:.0%}")
    if s.get("memory_zero_scores"):
        why.append(f"memory tier {s['memory_tier']}: recall scored 0 on {', '.join(s['memory_zero_scores'])}")
    if reg[1] and reg[0] / reg[1] < REGRESSION_TARGET:
        why.append(f"regression set at {reg[0] / reg[1]:.0%}, under {REGRESSION_TARGET:.0%}")
    new = set(s.get("tags", s["causes"])) - known_causes
    if new:
        why.append(f"new failure types: {', '.join(sorted(new))}")
    return why


def gate(root: Path) -> dict:
    """Stable = the last STABLE_RUNS full runs each count, and none of them brought a failure type not seen before."""
    runs = sorted((json.loads(p.read_text(encoding="utf-8")) for p in (root / "runs").glob("*/summary.json")), key=lambda s: s["run"])
    known, verdicts = set(), []
    for i, s in enumerate(runs):
        t = set(s.get("tags", s["causes"]))
        why = run_ok(s, known if i else t)      # the first run sets the known failure types (fail tags)
        verdicts.append({"run": s["run"], "counts": not why, "why": why})
        known |= t
    streak = 0
    for v in reversed(verdicts):
        if not v["counts"]:
            break
        streak += 1
    return {"stable": streak >= STABLE_RUNS, "streak": streak, "needed": STABLE_RUNS, "runs": verdicts[-STABLE_RUNS:]}


def picks(root: Path, min_cases: int = 8, match: str | None = None) -> dict:
    """The bake-off table: for each device and area, every model's pass rate and median seconds over all runs, and
    the pick (best pass rate; within 3 points the faster one wins). Result lines carry "model" and "phone"; the
    device is workers.json's device name when "device" is given, else the phone. Unjudged open answers are left out,
    so a pick is only as good as what has been judged. `match` keeps only runs whose name contains it (a bake-off's
    own runs, so batch runs on other case sets don't mix in). No pick when every model scored 0. A pick here is a proposal: a serving model changes only on
    cfg's yes."""
    cases, seen = bank(root), cache(root)
    rub = rubrics(root)
    cell = defaultdict(lambda: {"ok": 0, "n": 0, "ms": []})
    for run_dir in sorted((root / "runs").glob("*/")):
        if match and match not in run_dir.name:
            continue
        worker = worker_run(root, run_dir.name)
        for r in lines(run_dir / "results.jsonl"):
            c = cases.get(r.get("case"))
            if c and worker and c["area"] not in WORKER_AREAS:
                continue
            if not c or r.get("error") or not r.get("model") or r.get("simulated"):
                continue                     # a simulated answer (Claude standing in for the 9B) says nothing about a model
            if r.get("fixed") == "open":
                v = seen.get(key(c["id"], c["rubric"], rub[c["rubric"]]["v"], r.get("answer", "")))
                if v is None:
                    continue
                ok = (v.get("score") or 0) >= PASS_SCORE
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
        if ok and max(v["rate"] for v in ok.values()) > 0:
            best = max(v["rate"] for v in ok.values())
            near = {m: v for m, v in ok.items() if v["rate"] >= best - 0.03}
            pick = min(near, key=lambda m: (near[m]["median_s"] is None, near[m]["median_s"] or 0, -near[m]["rate"], m))
        out.setdefault(dev, {})[area] = {"pick": pick, "models": models}
    (root / "picks.json").write_text(json.dumps(out, indent=1, sort_keys=True), encoding="utf-8")
    return out


def memory_pack(items: int, seed: int = 7) -> list[dict]:
    """A made-up memory pack of `items` facts for preloading the test app, built so it holds the distractors the higher
    tiers need (other people, places and codes of the same kind as the cases' facts). Same input, same pack, and a
    smaller pack is always the start of a bigger one, so a case may name any fact among the first 51 (the tier 2 floor).
    Every fact has its own key (one value per person, code, depth and event): a pack never contradicts itself, so a
    case can only fail on recall. Keys the bank asks about as "nothing saved" (side gate, front door, alarm, landlord,
    dentist, passport, email, address) are never used."""
    import random as _r
    import string as _s
    rnd = _r.Random(seed)
    first = ["Pat", "Robin", "Alex", "Jo", "Kim", "Lee", "Max", "Ari", "Noor", "Tam", "Rae", "Sol"]
    last = ["Sample", "Simple", "Tester", "Mock", "Dummy", "Proto", "Stub", "Fixture"]
    jobs = ["electrician", "painter", "gardener", "locksmith", "vet", "tutor", "roofer", "baker"]
    places = ["shed", "storage unit", "bike locker", "office door", "studio", "cellar", "loft", "boat house"]
    things = ["bookcase", "desk", "pantry shelf", "wardrobe", "workbench", "linen cupboard"]
    events = ["market", "concert", "match", "party", "class"]
    days = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Sunday"]
    fixed = [  # the near-misses the tier 2+ cases are written against
        ("PERSON", "Pat Sample is the made-up electrician, 555 0177", "p:Pat Sample"),
        ("FACT", "The shed code is 9902", "f:shed"),
        ("NOTE", "The garage shelves are 30 cm deep", "n:garage shelves"),
        ("PREFERENCE", "Robin likes soy milk in tea", "r:Robin"),
        ("EVENT", "The pretend picnic is on Sunday", "e:picnic"),
    ]
    out, keys = [], set()
    for cat, text, k in fixed[:items]:
        out.append({"category": cat, "text": text})
        keys.add(k)
    reserved = {"p:Sam Sample", "p:Sam Lee", "p:Testy", "e:beach day"}
    tries = 0
    while len(out) < items:
        tries += 1
        wide = tries > 200 or len(out) > 100          # past the plain names, numbered ones keep keys unique
        k = rnd.randrange(4)
        if k == 0:
            name = f"{rnd.choice(first)} {rnd.choice(_s.ascii_uppercase) + '. ' if wide else ''}{rnd.choice(last)}"
            key, cat = f"p:{name}", "PERSON"
            text = f"{name} is the made-up {rnd.choice(jobs)}, 555 {rnd.randrange(200, 9999):04d}"
        elif k == 1:
            place = rnd.choice(places) + (f" {rnd.randrange(2, 999)}" if wide else "")
            key, cat, text = f"f:{place}", "FACT", f"The {place} code is {rnd.randrange(1000, 9999)}"
        elif k == 2:
            thing = rnd.choice(things) + (f" {rnd.randrange(2, 999)}" if wide else "")
            key, cat, text = f"n:{thing}", "NOTE", f"The {thing} is {rnd.randrange(20, 90)} cm deep"
        else:
            ev = rnd.choice(events) + (f" {rnd.randrange(2, 999)}" if wide else "")
            key, cat, text = f"e:{ev}", "EVENT", f"The pretend {ev} is on {rnd.choice(days)}"
        if key in keys or key in reserved:
            continue
        keys.add(key)
        out.append({"category": cat, "text": text})
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="The eval loop's brain side: judging packets, verdict cache, scores, stable gate.")
    ap.add_argument("cmd", choices=("packet", "verdicts", "score", "gate", "picks", "pack", "tokenlog", "report", "refix"))
    ap.add_argument("--items", type=int, default=0, help="pack: how many made-up memory items")
    ap.add_argument("--run")
    ap.add_argument("--prev", help="report: the run to compare with (before -> after)")
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--cases", action="append", default=[], help="an extra case file outside bank/ (repeatable)")
    a = ap.parse_args(argv)
    root = Path(a.root)
    EXTRA_CASES[:] = [Path(p) if Path(p).is_absolute() else root / p for p in a.cases]
    if a.cmd == "pack":
        for row in memory_pack(a.items):
            print(json.dumps(row))
        return 0
    if a.cmd not in ("gate", "picks") and not a.run:
        ap.error("--run is needed")
    if a.cmd == "report":                         # the swarm part of the batch report, in cfg's layout
        print(report(root, a.run, a.prev), end="")
        return 0
    if a.cmd == "tokenlog":                       # lines to append to the laptop's token log
        for row in token_lines(root, a.run):
            print(json.dumps(row))
        return 0
    out = {"refix": lambda: refix(root, a.run), "packet": lambda: packet(root, a.run), "verdicts": lambda: take_verdicts(root, a.run),
           "score": lambda: score(root, a.run), "gate": lambda: gate(root), "picks": lambda: picks(root, match=a.run)}[a.cmd]()
    print(json.dumps(out, indent=1, sort_keys=True))
    return 0 if a.cmd != "gate" or out["stable"] else 1


if __name__ == "__main__":
    sys.exit(main())
