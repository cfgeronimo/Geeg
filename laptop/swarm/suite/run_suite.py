"""Worker suite: 5 coding, 5 reasoning and 1 multi-step task per phone, graded by code, never by a model.

    py run_suite.py P2 P3 P4                 # all tasks on these phones
    py run_suite.py P5 --only reasoning      # one group
    py run_suite.py P1 --reasoning think     # force a reasoning template (direct | think)
    py run_suite.py P1..P8 --no-memory --label baseline   # without lessons (work memory off for these jobs)

Tasks go through the coordinator's agent queue (`/agent/submit`), each aimed at one phone, so they run in Termux
on that phone. Coding is graded by hidden tests the model never sees (run on the phone), reasoning by the number on
the `ANSWER:` line, the multi-step task by the source fact, a cited URL and the script's `RESULT:` line.
Results: results/suite/<time>.json and a line per phone. A phone passes with >=3/5 coding, >=3/5 reasoning and
the multi-step task.

Env: GEEG_SWARM_PORT (default 8771), GEEG_AGENT_TOKEN_FILE (default C:\\Geeg\\agent-test.token).
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
SUITE = json.loads((HERE / "suite.json").read_text(encoding="utf-8"))
PORT = int(os.environ.get("GEEG_SWARM_PORT", "8771"))
TOKEN = Path(os.environ.get("GEEG_AGENT_TOKEN_FILE", r"C:\Geeg\agent-test.token")).read_text().strip()
BASE = f"http://127.0.0.1:{PORT}"
OUT = HERE.parent / "results" / "suite"


def api(path: str, body: dict | None = None) -> dict | list:
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"},
                                 method="POST" if body is not None else "GET")
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def number_after(label: str, text: str) -> float | None:
    """The first number on the last `LABEL:` line ("$2.80" -> 2.8, "215 minutes" -> 215)."""
    lines = re.findall(label + r"\s*:\s*(.+)", text or "", re.I)
    if not lines:
        return None
    m = re.search(r"-?\d[\d,]*\.?\d*", lines[-1])
    return float(m.group(0).replace(",", "")) if m else None


def grade(kind: str, spec: dict, task: dict) -> tuple[bool, str]:
    r = task.get("result") or {}
    text = r.get("text") if isinstance(r, dict) else str(r)
    text = text or ""
    if kind == "coding":
        return bool(task.get("verified")), "hidden tests passed" if task.get("verified") else "hidden tests failed"
    if kind == "reasoning":
        got = number_after("ANSWER", text)
        ok = got is not None and abs(got - spec["answer"]) < 1e-6
        return ok, f"answer {got} (want {spec['answer']})"
    got = number_after("Script result", text)
    if got is None:
        got = number_after("RESULT", text)
    facts = all(s in text for s in spec.get("must_contain", []))
    url = "http" in text
    ok = facts and url and got is not None and abs(got - spec["answer"]) < 1e-6
    return ok, f"result {got} (want {spec['answer']}), facts {'yes' if facts else 'no'}, source {'yes' if url else 'no'}"


def main(argv: list[str]) -> int:
    phones = [a for a in argv if re.fullmatch(r"P\d+", a)]
    only = argv[argv.index("--only") + 1] if "--only" in argv else None
    rtpl = argv[argv.index("--reasoning") + 1] if "--reasoning" in argv else None
    nomem = "--no-memory" in argv
    label = argv[argv.index("--label") + 1] if "--label" in argv else ""
    if not phones:
        print(__doc__)
        return 2
    jobs = []
    for wid in phones:
        for kind in ("coding", "reasoning", "multistep"):
            if only and kind != only:
                continue
            for spec in SUITE[kind]:
                extra = {"suite": spec["name"]}
                if nomem:
                    extra["memory_off"] = True
                if "answer" in spec:  # graded on the laptop by code, so it counts toward proven kinds
                    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
                    from agent_hub import expect_for
                    extra["expect"] = expect_for(kind, spec)
                if kind == "coding":
                    extra["hidden_tests"] = spec["hidden"]
                    extra["template"] = "write-test-fix"
                if kind == "reasoning" and rtpl:
                    extra["template"] = rtpl
                tid = api("/agent/submit", {"type": kind, "worker": wid, "prompt": spec["prompt"], "extra": extra})["id"]
                jobs.append({"id": tid, "worker": wid, "kind": kind, "spec": spec})
    print(f"submitted {len(jobs)} tasks", flush=True)
    deadline = time.time() + 6 * 3600
    pending = {j["id"] for j in jobs}
    while pending and time.time() < deadline:
        time.sleep(30)
        for j in jobs:
            if j["id"] in pending:
                t = api(f"/agent/tasks/{j['id']}")
                if t["state"] in ("done", "failed"):
                    pending.discard(j["id"])
                    j["ok"], j["why"] = grade(j["kind"], j["spec"], t)
                    log = (t.get("logs") or [{}])[-1]
                    j.update({"template": t.get("template"), "model": t.get("model"),
                              "seconds": log.get("seconds"), "gen_tps": log.get("gen_tps"), "cpu_c": log.get("cpu_c")})
                    print(f"{j['worker']} {j['kind']:9} {j['spec']['name']:16} {'PASS' if j['ok'] else 'fail'} "
                          f"{j['why']} ({j['seconds']} s)", flush=True)
    summary = {}
    for wid in phones:
        mine = [j for j in jobs if j["worker"] == wid]
        by = {k: [j for j in mine if j["kind"] == k] for k in ("coding", "reasoning", "multistep")}
        passed = {k: sum(1 for j in v if j.get("ok")) for k, v in by.items()}
        mins = sum(j.get("seconds") or 0 for j in mine) / 60
        summary[wid] = {"model": next((j.get("model") for j in mine if j.get("model")), None),
                        **{k: f"{passed[k]}/{len(v)}" for k, v in by.items() if v},
                        "passes_per_min": round(sum(passed.values()) / mins, 3) if mins else None,
                        "phone_pass": (passed["coding"] >= 3 and passed["reasoning"] >= 3 and passed["multistep"] >= 1)
                        if not only else None,
                        "unfinished": sum(1 for j in mine if "ok" not in j)}
        print(wid, json.dumps(summary[wid]), flush=True)
    OUT.mkdir(parents=True, exist_ok=True)
    f = OUT / time.strftime("%Y%m%d-%H%M%S.json")
    f.write_text(json.dumps({"phones": phones, "only": only, "reasoning_template": rtpl, "memory": not nomem,
                             "label": label, "teacher": os.environ.get("TEACHER", "claude"), "summary": summary,
                             "jobs": [{k: v for k, v in j.items() if k != "spec"} | {"name": j["spec"]["name"]}
                                      for j in jobs]}, indent=2))
    print("saved", f)
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from heavylock import heavy
    with heavy("worker suite " + " ".join(sys.argv[1:])):  # one heavy laptop-side job at a time
        sys.exit(main(sys.argv[1:]))
