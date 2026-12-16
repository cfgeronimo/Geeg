"""Replay client: plays request/conversation cases as a simulated N30 user and checks the answers (test farm step 8b).

Runs the same in Termux on a worker phone and on the laptop (stdlib only):
    python replay_client.py <cases.jsonl> <out.jsonl> [--laptop-url URL] [--token-file F] [--n30-cmd sh]

Case (one JSON object per line, made-up data only):
    {"id": "mem-1", "area": "memory|tools|tone|coding|research", "turns": ["what's the test garage code?"],
     "target": "laptop|n30", "held_out": false,
     "checks": [{"type": "contains", "text": "4421"}, {"type": "regex", "pattern": "\\b4421\\b"},
                {"type": "tool_call", "name": "calculator"}, {"type": "max_seconds", "seconds": 20},
                {"type": "judge", "rubric": "friendly and short"}]}
Result per case: {"id","area","target","answer","seconds","route","tool","pass","failed","needs_judge","error"}.
pass is true/false from the fixed checks; open checks ("judge") leave needs_judge true for the laptop.
A shard stops at its first hard failure (target unreachable, crash): the rest are recorded "not_run".

target laptop: POST <laptop-url>/v1/chat/completions (model geeg-auto) on the laptop sandbox (:8779, reached from a
phone through adb reverse); the route comes from GET /hub/route. target n30: the sandbox N30 build (app.geeg.test) on
this phone, through its instrumentation hook (the command in --n30-cmd gets the case as base64 in $CASE and prints
INSTRUMENTATION_STATUS lines answer=, route=, tool=); until that hook exists such cases are recorded "no_hook".
"""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HARD = ("unreachable", "crash", "no_hook")


def check(case: dict, answer: str, seconds: float, tool: str | None) -> tuple[bool | None, list[str], bool]:
    """-> (pass of the fixed checks, which failed, needs_judge)."""
    failed, judge = [], False
    for c in case.get("checks") or []:
        t = c.get("type")
        if t == "contains" and str(c.get("text", "")).lower() not in (answer or "").lower():
            failed.append(f"contains {c.get('text')!r}")
        elif t == "regex" and not re.search(c.get("pattern", ""), answer or "", re.I):
            failed.append(f"regex {c.get('pattern')!r}")
        elif t == "tool_call" and (tool or "") != c.get("name"):
            failed.append(f"tool_call {c.get('name')} (got {tool or 'none'})")
        elif t == "max_seconds" and seconds > float(c.get("seconds", 0)):
            failed.append(f"max_seconds {c.get('seconds')} (took {seconds:.1f})")
        elif t == "judge":
            judge = True
    return (not failed), failed, judge


def ask_laptop(url: str, token: str, turns: list[str], timeout: float = 120) -> tuple[str, str | None, str | None]:
    msgs, answer = [], ""
    hdr = {"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {})}
    for t in turns:
        msgs.append({"role": "user", "content": t})
        req = urllib.request.Request(url.rstrip("/") + "/v1/chat/completions", headers=hdr, method="POST",
                                     data=json.dumps({"model": "geeg-auto", "messages": msgs, "max_tokens": 300}).encode())
        with urllib.request.urlopen(req, timeout=timeout) as r:
            d = json.loads(r.read())
        answer = ((d.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        msgs.append({"role": "assistant", "content": answer})
    route = tool = None
    try:
        q = urllib.parse.urlencode({"text": turns[-1]})
        with urllib.request.urlopen(urllib.request.Request(url.rstrip("/") + "/hub/route?" + q, headers=hdr),
                                    timeout=20) as r:
            d = json.loads(r.read())
        route, tool = d.get("route"), d.get("tool")
    except (urllib.error.URLError, OSError, ValueError):
        pass
    return answer, route, tool


def ask_n30(cmd: str | None, case: dict, timeout: float = 180) -> tuple[str, str | None, str | None]:
    if not cmd:
        raise RuntimeError("no_hook")
    env = dict(os.environ, CASE=base64.b64encode(json.dumps(case).encode()).decode())
    p = subprocess.run(["sh", "-c", cmd], capture_output=True, text=True, timeout=timeout, env=env)
    out = dict(re.findall(r"INSTRUMENTATION_STATUS: (answer|route|tool)=(.*)", p.stdout))
    if "answer" not in out:
        raise RuntimeError("crash")
    return out["answer"], out.get("route"), out.get("tool")


def run(cases: list[dict], laptop_url: str, token: str = "", n30_cmd: str | None = None, ask=None) -> list[dict]:
    out, stop = [], None
    for case in cases:
        row = {"id": case.get("id"), "area": case.get("area"), "target": case.get("target", "laptop"),
               "answer": None, "seconds": 0.0, "route": None, "tool": None, "pass": None, "failed": [],
               "needs_judge": False, "error": None}
        if stop:
            row["error"] = "not_run"
            out.append(row)
            continue
        t0 = time.time()
        try:
            if ask:
                a, route, tool = ask(case)
            elif row["target"] == "n30":
                a, route, tool = ask_n30(n30_cmd, case)
            else:
                a, route, tool = ask_laptop(laptop_url, token, case.get("turns") or [case.get("prompt") or ""])
            row.update(answer=a, route=route, tool=tool, seconds=round(time.time() - t0, 2))
            row["pass"], row["failed"], row["needs_judge"] = check(case, a, row["seconds"], tool)
        except (urllib.error.URLError, ConnectionError, OSError, subprocess.TimeoutExpired, RuntimeError) as e:
            why = str(e) if str(e) in HARD else "unreachable"
            row.update(error=why, seconds=round(time.time() - t0, 2), route=row["route"] or "none")
            row["pass"] = False
            stop = why
        out.append(row)
    return out


def eval_rows(rows: list[dict], phone: str, run_id: str) -> list[dict]:
    """The laptop thread's evalloop results format: {"case","phone","answer","seconds","route","tool","error","run"}."""
    return [{"case": r["id"], "phone": phone, "answer": r["answer"], "seconds": r["seconds"], "route": r["route"],
             "tool": r["tool"], **({"error": r["error"]} if r.get("error") else {}), "run": run_id} for r in rows]


def main(argv: list[str]) -> int:
    import argparse
    a = argparse.ArgumentParser()
    a.add_argument("cases")
    a.add_argument("out")
    a.add_argument("--laptop-url", default="http://127.0.0.1:8779")
    a.add_argument("--token-file")
    a.add_argument("--n30-cmd")
    o = a.parse_args(argv)
    cases = [json.loads(l) for l in open(o.cases, encoding="utf-8") if l.strip()]
    token = json.load(open(o.token_file, encoding="utf-8"))["phone_token"] if o.token_file else ""
    rows = run(cases, o.laptop_url, token, o.n30_cmd)
    with open(o.out, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")
    print(json.dumps({"cases": len(rows), "passed": sum(1 for r in rows if r["pass"])}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
