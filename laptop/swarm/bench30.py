"""Run the fixed 30-task set against the running laptop app and score it (finish plan, step 3 item 7).

  py bench30.py --brain L1            the laptop model alone (picked by name)
  py bench30.py --brain helm          Claude picked by name (uses plan usage: once per big build only)
  py bench30.py --brain auto          as the app runs by itself (hub decides, swarm included)
  py bench30.py --routes              only score the routing, no model runs
  options: --url http://127.0.0.1:8770  --only q1,c2  --skip-images

Each task is a real chat turn through the hub (a new chat per task, source "bench", deleted after). Scores:
  route   the hub's route, tool and product against the reference in results/benchmark30.json
  pass    the answer against the task's checks (words that must appear, length, headings; for a code project its
          tests really passing; for a picture a checked file)
Saved to results/benchmark30-<brain>-<time>.json; a line is appended to results/benchmark30-scores.jsonl.
The token is read from C:\\Geeg\\laptop.json (or GEEG_CONF) and never printed.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).parent
TASKS = HERE / "results" / "benchmark30.json"


def words(text: str) -> int:
    return len(re.findall(r"\b[\w'’-]+\b", text))


def score(task: dict, text: str, meta: dict) -> tuple[bool, list[str]]:
    """Does the answer meet the task's checks? -> (pass, what failed)."""
    ch, low, bad = task["checks"], text.lower(), []
    product = meta.get("product") or {}
    if meta.get("error"):
        bad.append("error: " + str(meta["error"])[:120])
    if ch.get("any") and not any(a.lower() in low for a in ch["any"]):
        bad.append("none of " + ", ".join(ch["any"]))
    for a in ch.get("all") or []:
        if a.lower() not in low:
            bad.append("missing " + a)
    for group in ch.get("all_any") or []:      # each group needs one of its spellings
        if not any(a.lower() in low for a in group):
            bad.append("missing " + group[0])
    if ch.get("regex") and not re.search(ch["regex"], text):
        bad.append("pattern not found")
    if ch.get("min_words") and words(text) < ch["min_words"]:
        bad.append(f"{words(text)} words, needs {ch['min_words']}")
    if ch.get("max_words") and words(text) > ch["max_words"]:
        bad.append(f"{words(text)} words, at most {ch['max_words']}")
    if ch.get("list_items") and len(re.findall(r"^\s*(?:[-*•]|\d+[.)]|\[[ x]\])\s+\S", text, re.M)) < ch["list_items"]:
        bad.append("too few list items")
    if ch.get("headings") and len(re.findall(r"^#{1,3}\s+\S", text, re.M)) < ch["headings"]:
        bad.append("too few headings")
    if ch.get("tests_pass") and not (product.get("kind") == "code" and product.get("ok")):
        bad.append("no code project with passing tests")
    if ch.get("image") and not (product.get("kind") == "image" and product.get("ok")):
        bad.append("no checked picture")
    if task["product"] in ("document", "spreadsheet") and product and not product.get("ok"):
        bad.append("the product did not pass its own check")
    if not text.strip():
        bad.append("empty answer")
    return not bad, bad


def route_ok(task: dict, r: dict) -> bool:
    return (r.get("route"), r.get("tool"), r.get("product")) == (task["route"], task.get("tool"), task["product"])


class Client:
    def __init__(self, url: str, token: str, opener=urllib.request.urlopen):
        self.url, self.token, self.opener = url.rstrip("/"), token, opener

    def call(self, path: str, body=None, timeout: float = 30):
        req = urllib.request.Request(self.url + path, data=json.dumps(body).encode() if body is not None else None,
                                     method="POST" if body is not None else "GET",
                                     headers={"Authorization": "Bearer " + self.token, "Content-Type": "application/json"})
        with self.opener(req, timeout=timeout) as r:
            return r.read().decode("utf-8", "replace")

    def route(self, text: str) -> dict:
        return json.loads(self.call("/hub/route?text=" + urllib.parse.quote_plus(text)))

    def turn(self, text: str, brain: str, timeout: float = 900) -> tuple[str, dict, dict]:
        cid = json.loads(self.call("/chat/conversations", {"title": "bench"}))["id"]
        try:
            sse = self.call(f"/chat/conversations/{cid}/send", {"text": text, "model": brain, "source": "bench"}, timeout)
        finally:
            try:
                self.call(f"/chat/conversations/{cid}/delete", {})
            except (OSError, ValueError):
                pass
        answer, meta, route, ev = [], {}, {}, ""
        for line in sse.splitlines():
            if line.startswith("event:"):
                ev = line[6:].strip()
            elif line.startswith("data:"):
                try:
                    d = json.loads(line[5:])
                except ValueError:
                    continue
                if ev == "token":
                    answer.append(d.get("text", ""))
                elif ev == "done":
                    meta = d
                elif ev == "route":
                    route = d
                elif ev == "error":
                    meta.setdefault("error", d.get("message"))
        return "".join(answer), meta, route


def run(client: Client, tasks: list[dict], brain: str, routes_only: bool = False, say=print, rest: float = 0, sleep=time.sleep) -> dict:
    rows = []
    for n, t in enumerate(tasks):
        if n and rest and not routes_only:
            sleep(rest)      # a breather between tasks: this laptop cuts out under long full load
        row = {"id": t["id"], "category": t["category"]}
        t0 = time.time()
        try:
            if routes_only:
                r = client.route(t["prompt"])
            else:
                text, meta, r = client.turn(t["prompt"], brain)
                ok, bad = score(t, text, meta)
                row.update(passed=ok, failed=bad, worker=meta.get("worker"), model=meta.get("model"), words=words(text),
                           tries=(meta.get("product") or {}).get("tries"), answer=text[:600])
                if brain != "auto" or not r:      # a brain picked by name changes the turn's route; score the hub's own choice
                    r = client.route(t["prompt"])
            row.update(route=[r.get("route"), r.get("tool"), r.get("product")], route_ok=route_ok(t, r))
        except (OSError, ValueError, KeyError) as e:
            row.update(passed=False, failed=["could not run: " + str(e)[:160]], route_ok=False)
        row["seconds"] = round(time.time() - t0, 1)
        rows.append(row)
        say(f"{t['id']:>3} route {'ok ' if row.get('route_ok') else 'NO '}" + ("" if routes_only else
            f" answer {'ok ' if row.get('passed') else 'NO '} {row['seconds']:>6}s {row.get('worker') or ''} {'; '.join(row.get('failed') or [])}"))
    out = {"brain": brain, "at": int(time.time()), "tasks": len(rows), "route_ok": sum(1 for r in rows if r.get("route_ok")), "rows": rows}
    if not routes_only:
        out["passed"] = sum(1 for r in rows if r.get("passed"))
        out["passed_without_images"] = sum(1 for r in rows if r.get("passed") and r["category"] != "image")
        out["by_category"] = {c: f"{sum(1 for r in rows if r['category'] == c and r.get('passed'))}/{sum(1 for r in rows if r['category'] == c)}"
                              for c in dict.fromkeys(r["category"] for r in rows)}
        out["seconds"] = round(sum(r["seconds"] for r in rows), 1)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--brain", default="auto")
    ap.add_argument("--url", default="http://127.0.0.1:8770")
    ap.add_argument("--only", default="")
    ap.add_argument("--routes", action="store_true")
    ap.add_argument("--skip-images", action="store_true")
    ap.add_argument("--rest", type=float, default=20, help="seconds to rest between tasks")
    a = ap.parse_args(argv)
    conf = json.loads(Path(os.environ.get("GEEG_CONF") or r"C:\Geeg\laptop.json").read_text(encoding="utf-8"))
    tasks = json.loads(TASKS.read_text(encoding="utf-8"))["tasks"]
    if a.only:
        tasks = [t for t in tasks if t["id"] in a.only.split(",")]
    if a.skip_images:
        tasks = [t for t in tasks if t["category"] != "image"]
    import heavy
    with heavy.Turn("benchmark30", who="bench") as turn:      # the laptop load rule: one heavy job at a time
        if not turn and not a.routes:
            print("Not started:", heavy.other(who="bench") or heavy.waiter("bench") or heavy.room() or "the lock could not be taken")
            return 2
        out = run(Client(a.url, conf["token"]), tasks, a.brain, a.routes, rest=a.rest)
    name = f"benchmark30-{'routes' if a.routes else re.sub(r'[^A-Za-z0-9]+', '', a.brain)}-{time.strftime('%Y%m%d-%H%M%S')}.json"
    (HERE / "results" / name).write_text(json.dumps(out, indent=1), encoding="utf-8")
    line = {k: v for k, v in out.items() if k != "rows"}
    with open(HERE / "results" / "benchmark30-scores.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(line) + "\n")
    print(json.dumps(line))
    return 0


if __name__ == "__main__":
    sys.exit(main())
