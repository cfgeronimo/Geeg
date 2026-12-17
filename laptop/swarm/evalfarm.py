"""The farm side of the eval loop (finish plan step 8b, cfg's change: Claude judges, the laptop's model judges nothing).

    py evalfarm.py run [--run RUN] [--phones P1,P2] [--no-push]

1. cases from evalloop/bank/*.jsonl (made-up data only); a "must" case gets 3 trials, others 1
2. the worker phones replay them at the laptop sandbox (testfarm's phones, heavy.lock for the whole run)
3. fixed checks in code (the same rules as evalloop.py's check: tool, route, all/any/re, none, words, max_s;
   a rubric left over makes the answer "open")
4. every answer passes privacy.gate() before it is written; one that trips it is written as an error, no text
5. evalloop/runs/<run>/results.jsonl, one line per answer and trial:
   {"case","trial","phone","answer","fixed": pass|fail|open,"cause","error"}
6. `py evalbrain.py packet --run <run>` (the open answers Claude still has to judge), then commit and push
   evalloop/runs/<run>/ so the project thread can judge them.

No call to the laptop model (its own port) or to any judge model anywhere here.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import expectmatch  # noqa: E402

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1] / "evalloop"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
MUST_TRIALS = 3


def load_bank(root: Path = ROOT) -> list[dict]:
    out = []
    for p in sorted((root / "bank").glob("*.jsonl")):
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                c = json.loads(line)
                if not c.get("split_only"):     # command goals never go to a phone: no film, no real text
                    out.append(c)
    return out


def trials(cases: list[dict]) -> list[dict]:
    """One work item per (case, trial): evalbrain.trials_for (a must case 3 times, "trials" at levels 4-5, else once)."""
    import evalbrain
    return [dict(c, id=f"{c['id']}~{t}", _case=c["id"], _trial=t)
            for c in cases for t in range(1, evalbrain.trials_for(c) + 1)]


def fixed_check(case: dict, rec: dict) -> tuple[str, str | None]:
    """-> (pass|fail|open, cause). Code only; mirrors evalloop.py's check."""
    ex, area = case.get("expect") or {}, case.get("area") or "chat"
    text = str(rec.get("answer") or "").strip()
    if rec.get("error") or not text:
        return "fail", "flaky phone"
    if ex.get("tool") and (rec.get("tool") or "") != ex["tool"]:
        return "fail", "tool error"
    if ex.get("route") and rec.get("route") and rec["route"] != ex["route"]:
        return "fail", "wrong route"
    last = expectmatch.final_turn(case, text)
    missing = expectmatch.missing_all(last, ex.get("all"))
    if not missing and ex.get("any") and not expectmatch.any_hit(last, ex["any"]):
        missing = ["any"]
    if not missing and ex.get("re") and not re.search(ex["re"], last, re.I | re.M):
        missing = ["re"]
    if missing:
        return "fail", "memory miss" if area == "memory" else "tool error" if area == "tool" else "wrong answer"
    if expectmatch.said(last, ex.get("none")):
        return "fail", "tone" if area == "tone" else "wrong answer"
    if ex.get("words") and len(text.split()) > ex["words"]:
        return "fail", "tone"
    if ex.get("max_s") and isinstance(rec.get("seconds"), (int, float)) and rec["seconds"] > ex["max_s"]:
        return "fail", "slow"
    if case.get("rubric_when") == "unclear" and (ex.get("rubric") or case.get("rubric")):
        return ("pass", None) if expectmatch.clear(case, text) else ("open", None)
    if ex.get("rubric") or case.get("rubric"):
        return "open", None
    return "pass", None


def result_rows(items: list[dict], rows_by_phone: dict[str, list[dict]]) -> list[dict]:
    """Replay rows -> the evalbrain results format; every answer through the privacy gate first."""
    sys.path.insert(0, str(HERE))
    import privacy
    by_id = {i["id"]: i for i in items}
    out = []
    for phone, rows in rows_by_phone.items():
        for r in rows:
            item = by_id.get(r.get("id"))
            if item is None:
                continue
            rec = {"answer": r.get("answer"), "error": r.get("error"), "tool": r.get("tool"),
                   "route": r.get("route"), "seconds": r.get("seconds")}
            try:
                privacy.gate(rec["answer"] or "", "evalloop results")
            except privacy.Refused:
                rec = {"answer": None, "error": "privacy gate", "tool": None, "route": None, "seconds": None}
            fixed, cause = fixed_check(item, rec)
            if rec["error"] == "privacy gate":
                cause = "privacy"
            out.append({"case": item["_case"], "trial": item["_trial"], "phone": phone, "answer": rec["answer"],
                        "fixed": fixed, "cause": cause, "error": rec["error"]})
    return sorted(out, key=lambda r: (r["case"], r["trial"]))


def replay_items(items: list[dict], phones_api, only: list[str] | None = None, farm: Path | None = None
                 ) -> dict[str, list[dict]]:
    """The items spread over the free phones (balanced by past seconds), each phone running its share."""
    import testfarm as tf
    farm = farm or tf.FARM
    free = [p for p in phones_api.list() if (not only or p["id"] in only) and tf.eligible(p) is None]
    if not free:
        return {}
    byid = {i["id"]: i for i in items}
    parts = tf.split(list(byid), len(free), tf.load_timings(farm / "timings.json"))
    out: dict[str, list[dict]] = {}
    tf.hold([p["id"] for p in free], farm)
    import waves
    gate = waves.default_gate()  # the shared power gate: in waves, a lease per phone (design 3.12)
    try:
        def go(ph, ids):
            with gate.slot(ph["id"]):
                out[ph["id"]] = phones_api.replay(ph, [byid[i] for i in ids], f"eval-{int(time.time())}")
        ths = [threading.Thread(target=go, args=(free[j], ids), daemon=True) for j, ids in enumerate(parts)]
        for t in ths:
            t.start()
        for t in ths:
            t.join(1800 * waves.rounds(len(ths)))
    finally:
        tf.hold([], farm)
    return out


def write_results(run: str, rows: list[dict], root: Path = ROOT) -> Path:
    d = root / "runs" / run
    d.mkdir(parents=True, exist_ok=True)
    p = d / "results.jsonl"
    p.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return p


def _sh(cmd: list[str], cwd: Path) -> int:
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, creationflags=NO_WINDOW).returncode


def run(run_id: str, phones_api, root: Path = ROOT, only: list[str] | None = None, sh=_sh,
        push: bool = True, farm: Path | None = None) -> dict:
    cases = load_bank(root)
    items = trials(cases)
    rows = result_rows(items, replay_items(items, phones_api, only, farm) if items else {})
    write_results(run_id, rows, root)
    sh([sys.executable, "evalbrain.py", "packet", "--run", run_id], HERE)
    if push:
        repo = root.parent
        sh(["git", "add", f"evalloop/runs/{run_id}"], repo)
        sh(["git", "commit", "-q", "-m", f"Eval loop: results for run {run_id} (farm replay, fixed checks)"], repo)
        sh(["git", "push", "-q"], repo)
    return {"run": run_id, "cases": len(cases), "answers": len(rows),
            "pass": sum(r["fixed"] == "pass" for r in rows), "fail": sum(r["fixed"] == "fail" for r in rows),
            "open": sum(r["fixed"] == "open" for r in rows)}


def main(argv: list[str]) -> int:
    import argparse
    a = argparse.ArgumentParser()
    a.add_argument("cmd", choices=("run",))
    a.add_argument("--run", default=time.strftime("%Y%m%d-%H%M"))
    a.add_argument("--phones")
    a.add_argument("--no-push", action="store_true")
    o = a.parse_args(argv)
    import testfarm as tf
    from heavylock import heavy
    with heavy(f"eval loop farm replay {o.run}"):
        print(json.dumps(run(o.run, tf.Phones(), only=o.phones.split(",") if o.phones else None,
                             push=not o.no_push)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
