"""Worker columns and model_by_kind.json (SWARM_WORKER_DESIGN.md step 7, section 6.3). Code only.

    python workerpicks.py ROWS.jsonl [ROWS2.jsonl ...] [--bank evalloop/bank/worker] [--out DIR]

ROWS are graded worker results, one per line:
    {"case", "model", "device" (phone class, e.g. "OnePlus 6 8GB"), "phone", "seconds", "verdict"}
(verdict from workergrade: pass, fail, format_fail, excluded, observe). Case area and level come from the bank.

Writes:
- worker_picks.json: per device class and model: per kind (code, reason) and per area, pass rate, n, mean level
  passed, format_fail rate, median seconds; per area and level the pass rate (coding and reasoning by level).
- model_by_kind.json: per device class and kind, the model with the best pass rate (at least MIN_N graded rows);
  within CLOSE points the faster median wins. Ties break by name so the file is stable.
Held-out and final rows (ids in heldout.ids / final.ids) are never used, nor excluded or observed rows.
Standard library only.
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path

import workerbank as wb

MIN_N = 8
CLOSE = 0.03
KIND = {"code": "code", "reason": "reason", "research": "research"}


def bank_index(d: Path) -> tuple[dict, set]:
    cases, secret = {}, set()
    for f in sorted(d.glob("*.jsonl")):
        for raw in f.read_text(encoding="utf-8").splitlines():
            if raw.strip():
                c = json.loads(raw)
                cases[c["id"]] = c
    for name in ("heldout.ids", "final.ids"):
        p = d / name
        if p.exists():
            secret |= set(p.read_text(encoding="utf-8").split())
    secret |= {k for k, c in cases.items() if c.get("split") in ("heldout", "final")}
    return cases, secret


def picks(rows: list[dict], cases: dict, secret: set) -> tuple[dict, dict]:
    cell = defaultdict(lambda: {"n": 0, "pass": 0, "fmt": 0, "secs": [], "lvl": []})
    for r in rows:
        cid = r.get("case")
        if cid in secret or cid not in cases or r.get("verdict") not in ("pass", "fail", "format_fail"):
            continue
        c = cases[cid]
        area = c["area"]
        kind = KIND.get(area.split(".")[0])
        if not kind:
            continue
        ok = r["verdict"] == "pass"
        for key in ((r["device"], r["model"], "kind", kind), (r["device"], r["model"], "area", area),
                    (r["device"], r["model"], "level", f"{area}/{c['level']}")):
            x = cell[key]
            x["n"] += 1
            x["pass"] += ok
            x["fmt"] += r["verdict"] == "format_fail"
            if r.get("seconds") is not None:
                x["secs"].append(float(r["seconds"]))
            if ok:
                x["lvl"].append(c["level"])
    table: dict = defaultdict(lambda: defaultdict(lambda: {"kind": {}, "area": {}, "level": {}}))
    for (dev, model, what, name), x in sorted(cell.items()):
        table[dev][model][what][name] = {
            "n": x["n"], "pass": round(x["pass"] / x["n"], 3), "format_fail": round(x["fmt"] / x["n"], 3),
            "median_s": round(statistics.median(x["secs"]), 1) if x["secs"] else None,
            "mean_level_passed": round(statistics.mean(x["lvl"]), 2) if x["lvl"] else None}
    best: dict = defaultdict(dict)
    for dev, models in table.items():
        for kind in sorted({k for m in models.values() for k in m["kind"]}):
            cands = [(m, v["kind"][kind]) for m, v in models.items() if kind in v["kind"] and v["kind"][kind]["n"] >= MIN_N]
            if not cands:
                continue
            top = max(p["pass"] for _, p in cands)
            close = [(m, p) for m, p in cands if p["pass"] >= top - CLOSE - 1e-9]
            close.sort(key=lambda mp: (mp[1]["median_s"] if mp[1]["median_s"] is not None else 1e9, -mp[1]["pass"], mp[0]))
            m, p = close[0]
            best[dev][kind] = {"model": m, "pass": p["pass"], "n": p["n"], "median_s": p["median_s"],
                               "why": "best pass rate" if p["pass"] == top else f"within {int(CLOSE * 100)} points and faster"}
    return json.loads(json.dumps(table)), dict(best)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Worker picks and model_by_kind.json from graded worker rows.")
    ap.add_argument("rows", nargs="+")
    ap.add_argument("--bank", default=str(wb.ROOT))
    ap.add_argument("--out", default=str(wb.ROOT.parent.parent))
    a = ap.parse_args(argv)
    cases, secret = bank_index(Path(a.bank))
    rows = [json.loads(x) for f in a.rows for x in Path(f).read_text(encoding="utf-8").splitlines() if x.strip()]
    table, best = picks(rows, cases, secret)
    out = Path(a.out)
    (out / "worker_picks.json").write_text(json.dumps(table, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    (out / "model_by_kind.json").write_text(json.dumps(best, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(best, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
