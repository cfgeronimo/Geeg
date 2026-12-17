"""Per-phone suite results from the coordinator's database, for tasks with id >= FROM (light: reads only).

    py tally.py 422                # one run
    py tally.py 422 498 --json     # a range, as JSON
"""
import json
import os
import sqlite3
import sys

db = sqlite3.connect(os.environ.get("GEEG_SWARM_DB", r"C:\Geeg\agent-test.db"))
lo = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else 0
hi = int(sys.argv[2]) if len(sys.argv) > 2 and sys.argv[2].isdigit() else 10 ** 9
from pathlib import Path
from run_suite import grade  # the suite's own grading: hidden tests, the ANSWER number, the script result
SPECS = {sp["name"]: (k, sp) for k, v in json.loads((Path(__file__).parent / "suite.json").read_text()).items()
         if isinstance(v, list) for sp in v}
rows = []
for w, t, st, v, ex, res in db.execute(
        "SELECT want_worker, type, state, verified, extra, result FROM agent_tasks WHERE id BETWEEN ? AND ? "
        "AND extra LIKE '%\"suite\"%'", (lo, hi)).fetchall():
    k, sp = SPECS.get(json.loads(ex or "{}").get("suite"), (t, None))
    if sp and st in ("done", "failed"):
        v = grade(k, sp, {"verified": v, "result": json.loads(res) if res else {}})[0]
    rows.append((w, t, st, v))
out = {}
for w, t, st, v in rows:
    d = out.setdefault(w, {k: [0, 0, 0] for k in ("coding", "reasoning", "multistep")})
    if t in d:
        d[t][2] += 1                                   # submitted
        if st in ("done", "failed"):
            d[t][1] += 1                               # finished
            d[t][0] += int(bool(v))                    # passed
for w, d in out.items():
    d["phone_pass"] = d["coding"][0] >= 3 and d["reasoning"][0] >= 3 and d["multistep"][0] >= 1
if "--json" in sys.argv:
    print(json.dumps(out, indent=1))
else:
    print("phone  coding  reasoning  multistep   (passed/finished/submitted)  pass")
    for w in sorted(out):
        d = out[w]
        print(f"{w:5}  " + "  ".join(f"{d[k][0]}/{d[k][1]}/{d[k][2]}".ljust(9) for k in ("coding", "reasoning", "multistep"))
              + f"  {'yes' if d['phone_pass'] else 'no'}")
