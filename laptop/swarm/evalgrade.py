"""Tiered grading for the eval loop (cfg, Dec 16: "lower model for judging ... low token usage without lowering the
efficiency of the grading"). Sits between `evalbrain packet` and `evalbrain verdicts`; changes neither.

    code checks (evalloop.py)        decide most answers, cost nothing
    cheap judge (packet-cheap.jsonl) routine open answers: levels 1-3, not must, not safety, rubric not on the top list
    top judge   (packet-top.jsonl)   must-pass, safety, confirm, levels 4-5, rubrics the cheap judge failed to agree on,
                                     and every cheap verdict that lands on the pass line (2 or 3) or is unknown

    python evalgrade.py split    --run RUN   packet.jsonl -> packet-cheap.jsonl + packet-top.jsonl
    python evalgrade.py escalate --run RUN   verdicts-cheap.jsonl: 2, null and the audit sample go to packet-top.jsonl (appended)
    python evalgrade.py merge    --run RUN   verdicts-cheap + verdicts-top (top wins) -> verdicts.jsonl, grading.json
    python evalgrade.py agree A.jsonl B.jsonl [--packet P]   how far two judges agree, overall and per rubric

The judge reads evalloop/JUDGE.md and bank/rubrics.json once per session (same text every batch, so it caches),
then only the packet lines. evalloop/judge_routes.json holds what the agreement check decided:
    {"cheap_model": "...", "top_rubrics": [...], "checked": "run + date", "agreement": {...}}
Standard library only. Nothing here calls a model.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

import evalbrain as eb

ALWAYS_TOP_RUBRICS = {"confirm"}      # safety-critical: a wrong pass here is the costliest mistake
TOP_LEVEL = 4                         # levels 4-5 are traps; the cheap judge misses traps most
ESCALATE = (2,)                       # a cheap 2 (failed by the slimmest margin) is re-judged; judge_routes.json may change it
AUDIT_EVERY = 10                      # 1 in 10 other cheap verdicts is re-judged too, to keep measuring agreement


def routes(root: Path) -> dict:
    p = root / "judge_routes.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"top_rubrics": []}


def is_top(case: dict, rubric: str, level: int, top_rubrics: set[str], routes_cache: dict | None = None) -> str:
    """Why this item goes to the top judge, or "" for the cheap judge."""
    routes_cache = routes_cache or {}
    if case.get("must"):
        return "must"
    if case.get("tag") == "safety":
        return "safety"
    if rubric in ALWAYS_TOP_RUBRICS or rubric in top_rubrics:
        return "rubric"
    if level >= int(routes_cache.get("top_level", TOP_LEVEL)):
        return "level"
    return ""


def _batches(items: list[dict]) -> list[dict]:
    by = defaultdict(list)
    for it in items:
        by[it["rubric"]].append({k: v for k, v in it.items() if k != "rubric"})
    out = []
    for rid in sorted(by):
        xs = sorted(by[rid], key=lambda x: x["key"])
        for i in range(0, len(xs), eb.BATCH):
            out.append({"rubric": rid, "items": xs[i:i + eb.BATCH]})
    return out


def _items(path: Path) -> list[dict]:
    return [dict(it, rubric=b["rubric"]) for b in eb.lines(path) for it in b["items"]]


def split(root: Path, run: str) -> dict:
    d, cases = root / "runs" / run, eb.bank(root)
    rt = routes(root)
    top_r = set(rt.get("top_rubrics", []))
    cheap, top, why = [], [], defaultdict(int)
    for it in _items(d / "packet.jsonl"):
        r = is_top(cases.get(it["case"], {}), it["rubric"], it.get("level", 1), top_r, rt)
        (top if r else cheap).append(it)
        why[r or "cheap"] += 1
    eb.dump(d / "packet-cheap.jsonl", _batches(cheap))
    eb.dump(d / "packet-top.jsonl", _batches(top))
    for f in ("verdicts-cheap.jsonl", "verdicts-top.jsonl"):
        if not (d / f).exists():
            (d / f).write_text("", encoding="utf-8")
    return {"cheap": len(cheap), "top": len(top), "why": dict(why),
            "est_tokens_in": {"cheap": _est(d / "packet-cheap.jsonl"), "top": _est(d / "packet-top.jsonl")}}


def escalate(root: Path, run: str) -> dict:
    """Cheap verdicts scored 2 (or unknown) go to the top judge too, plus a fixed 1-in-10 audit sample (by key hash,
    so the sample is stable). The rest stand."""
    d, rt = root / "runs" / run, routes(root)
    esc, every = set(rt.get("escalate_scores", ESCALATE)), int(rt.get("audit_every", AUDIT_EVERY))
    cheap = {it["key"]: it for it in _items(d / "packet-cheap.jsonl")}
    have = {it["key"] for it in _items(d / "packet-top.jsonl")}
    up = [cheap[v["key"]] for v in eb.lines(d / "verdicts-cheap.jsonl")
          if v.get("key") in cheap and v["key"] not in have and (v.get("score") is None or v["score"] in esc or (every and int(v["key"][:8], 16) % every == 0))]
    eb.dump(d / "packet-top.jsonl", _batches(_items(d / "packet-top.jsonl") + up))
    return {"escalated": len(up), "top_now": len(have) + len(up)}


def merge(root: Path, run: str) -> dict:
    d = root / "runs" / run
    want = {it["key"] for it in _items(d / "packet.jsonl")}
    cheap = {v["key"]: v for v in eb.lines(d / "verdicts-cheap.jsonl")}
    top = {v["key"]: v for v in eb.lines(d / "verdicts-top.jsonl")}
    every = int(routes(root).get("audit_every", AUDIT_EVERY))
    out, judge, missing, flips = [], defaultdict(int), [], 0
    audit = [0, 0]                                   # audited cheap verdicts, of which pass/fail held
    for k in sorted(want):
        v = top.get(k) or cheap.get(k)
        if not v:
            missing.append(k)
            continue
        if k in top and k in cheap and _pass(top[k]) != _pass(cheap[k]):
            flips += 1
        if k in top and k in cheap and cheap[k].get("score") in (0, 1, 3, 4) and every and int(k[:8], 16) % every == 0:
            audit[0] += 1
            audit[1] += _pass(top[k]) == _pass(cheap[k])
        judge["top" if k in top else "cheap"] += 1
        out.append({x: v[x] for x in ("key", "score", "why", "tag", "corrected") if x in v})
    if missing:
        raise ValueError(f"{len(missing)} packet items have no verdict yet, e.g. {missing[:3]}")
    eb.dump(d / "verdicts.jsonl", out)
    info = {"judged_by": dict(judge), "escalated_flipped": flips,
            # for the report's "Workflow and architecture" group: does the cheap judge still hold up?
            "audit": {"checked": audit[0], "held": audit[1],
                      "rate": round(audit[1] / audit[0], 3) if audit[0] else None, "floor": routes(root).get("agreement_floor")},
            "est_tokens": {"cheap_in": _est(d / "packet-cheap.jsonl"), "top_in": _est(d / "packet-top.jsonl"),
                           "cheap_out": _est(d / "verdicts-cheap.jsonl"), "top_out": _est(d / "verdicts-top.jsonl"),
                           "card_and_rubrics_once": _est(root / "JUDGE.md") + _est(root / "bank" / "rubrics.json")},
            "models": {k: routes(root).get(k) for k in ("cheap_model", "top_model")}}
    (d / "grading.json").write_text(json.dumps(info, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return info


def _pass(v: dict):
    return None if v.get("score") is None else v["score"] >= eb.PASS_SCORE


def _est(p: Path) -> int:
    return len(p.read_text(encoding="utf-8")) // 4 if p.exists() else 0


def agree(a: Path, b: Path, packet: Path | None = None) -> dict:
    """Agreement of judge B with judge A (A = the reference). Pass/fail is what counts for the gate."""
    va = {v["key"]: v for v in eb.lines(a)}
    vb = {v["key"]: v for v in eb.lines(b)}
    rub = {it["key"]: it["rubric"] for it in _items(packet)} if packet else {}
    lvl = {it["key"]: it.get("level") for it in _items(packet)} if packet else {}
    keys = sorted(set(va) & set(vb))
    tot = defaultdict(lambda: [0, 0, 0, 0])   # n, pass/fail same, score same, |diff| sum
    wrong_pass, wrong_fail = [], []
    for k in keys:
        pa, pb = _pass(va[k]), _pass(vb[k])
        sa, sb = va[k].get("score"), vb[k].get("score")
        for g in ("all", "rubric:" + rub.get(k, "?"), f"level:{lvl.get(k, '?')}"):
            t = tot[g]
            t[0] += 1
            t[1] += pa == pb
            t[2] += sa == sb
            t[3] += abs((sa or 0) - (sb or 0))
        if pa is False and pb is True:
            wrong_pass.append(k)
        elif pa is True and pb is False:
            wrong_fail.append(k)
    rows = {g: {"n": t[0], "passfail": round(t[1] / t[0], 3), "exact": round(t[2] / t[0], 3),
                "mean_abs_diff": round(t[3] / t[0], 2)} for g, t in sorted(tot.items())}
    return {"compared": len(keys), "only_a": len(set(va) - set(vb)), "only_b": len(set(vb) - set(va)),
            "b_passed_what_a_failed": wrong_pass, "b_failed_what_a_passed": wrong_fail, "groups": rows}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Tiered grading: cheap judge for routine answers, top judge for the rest.")
    ap.add_argument("cmd", choices=("split", "escalate", "merge", "agree"))
    ap.add_argument("files", nargs="*")
    ap.add_argument("--run")
    ap.add_argument("--packet")
    ap.add_argument("--root", default=str(eb.ROOT))
    a = ap.parse_args(argv)
    root = Path(a.root)
    if a.cmd == "agree":
        if len(a.files) != 2:
            ap.error("agree needs two verdict files: the reference first")
        out = agree(Path(a.files[0]), Path(a.files[1]), Path(a.packet) if a.packet else None)
    else:
        if not a.run:
            ap.error("--run is needed")
        out = {"split": split, "escalate": escalate, "merge": merge}[a.cmd](root, a.run)
    print(json.dumps(out, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
