"""Run report lines from evalloop/runs/<run>/summary.json (grading v2): per-area pass rate, mean score by level,
level_reached and fail-tag counts. `py evalreport.py RUN` prints them."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "evalloop"


def lines(s: dict) -> list[str]:
    out = []
    for a in sorted(s.get("per", {})):
        cells = s["per"][a]
        ok, n = sum(c[0] for c in cells.values()), sum(c[1] for c in cells.values())
        if not n:
            continue
        parts = ", ".join(f"{k} {c[0]}/{c[1]}" for k, c in cells.items() if c[1])
        lv = s.get("by_level", {}).get(a, {})
        means = " ".join(f"L{l} {c[2] / c[1]:.1f}" for l, c in sorted(lv.items(), key=lambda x: int(x[0])) if c[1])
        out.append(f"{a}: {ok}/{n} pass ({100 * ok // n}%; {parts}); mean score by level {means or '-'}; "
                   f"level reached {s.get('level_reached', {}).get(a, 0)}")
    tags = s.get("tags") or {}
    out.append("fail tags: " + (", ".join(f"{t} {k}" for t, k in sorted(tags.items(), key=lambda x: -x[1])) or "none"))
    if s.get("must_failed"):
        out.append("must cases failed: " + ", ".join(s["must_failed"]))
    n = lambda v: len(v) if isinstance(v, (list, dict)) else int(v or 0)  # noqa: E731
    out.append(f"cases run {s.get('cases_run')} of {s.get('cases_in_bank')}; errors {n(s.get('errors'))}, "
               f"unjudged {n(s.get('unjudged'))}")
    return out


if __name__ == "__main__":
    print("\n".join(lines(json.loads((ROOT / "runs" / sys.argv[1] / "summary.json").read_text(encoding="utf-8")))))
