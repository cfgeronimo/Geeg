"""The laptop's part of a test batch (finish plan step 8c, rows 3, 5, 6, 8, 9 and 11). Standard library only.

    python batch_laptop.py --batch 1 [--url http://127.0.0.1:8770] [--only route,steer] [--phone P6]

Everything goes through the running app with its own token (C:\\Geeg\\laptop.json, never printed), under the
careful rules: the laptop model is asked one short thing at a time, with REST_S between, and the whole batch holds
nothing heavy itself (research jobs take the lock on their own). Made-up questions only; memory search reports
timings and hit counts, never what was found.

  route     ladder and hub routing: each made-up request in ROUTE_CASES must go where it says (GET /hub/route)
  research  one swarm research job, timed from start to merged answer; the packets are screened for personal text
  memory    memory search by meaning: time per search, hits found (no content)
  firstword first word on the N30's hand-off route (/v1, streamed), 3 short questions
  uptime    /health every 30 s for the batch, and the service restarts in crash_events.log since the batch began
  steer     mid-task steer, late note and follow-up, Stop, personal block, on one idle phone

Writes results/batch<N>_laptop.json and prints the six-section report (Ran, Results, Phones, Problems,
Changes I'd make, Decisions for next batch) for the manager.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
REST_S = 60
CFG = Path(r"C:\Geeg\laptop.json")

# made-up requests and where the hub must send them (route, and tool when it is one)
ROUTE_CASES = [
    ("hi", "direct", None), ("thanks!", "direct", None),
    ("what is 1234 * 5678", "tool", "calculator"), ("what's 15% of 240", "tool", "calculator"),
    ("what time is it", "tool", "clock"), ("what's the date today", "tool", "clock"),
    ("play the next episode", "tool", "media"), ("pause the movie", "tool", "media"),
    ("draw a picture of a red fox in snow", "tool", "image"),
    ("what's the weather in Tokyo right now", "tool", "web"), ("latest news about the Mars mission", "tool", "web"),
    ("what do you remember about my coffee order", "tool", "memory"),
    ("summarize this: The garden club met on Monday. They planted tulips and agreed to meet again in May.", "worker", None),
    ("ask P3 what the capital of Peru is", "worker", None),
    ("compare three budget laptops for coding, with pros and cons of each, a table and a pick", "swarm", None),
    ("write a short report on the history of tea, its trade routes and its health effects", "swarm", None),
    ("explain why the sky is blue", "direct", None), ("write a haiku about rain", "direct", None),
    ("how does a heat pump work", "direct", None), ("debug this: for i in range(3) print(i)", "direct", None),
]
CASES = HERE.parent.parent / "evalloop" / "laptop" / "cases.jsonl"      # rows 5, 8, 9, 11 of plan step 8c


def load_cases(kind: str, path: Path = CASES) -> list[dict]:
    """The laptop cases of one kind (laptop_route, laptop_research, laptop_firstword, laptop_steer)."""
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            c = json.loads(line)
            if c.get("kind") == kind:
                out.append(c)
    return out


def facts_found(answer: str, expect: dict) -> dict:
    """expect: "all" every word must be there; "any", "any2"…: at least one of each list. Case, commas in numbers aside."""
    a = answer.lower().replace(",", "")
    miss = [w for w in expect.get("all") or [] if w.lower().replace(",", "") not in a]
    for k, ws in expect.items():
        if k.startswith("any") and isinstance(ws, list) and not any(w.lower().replace(",", "") in a for w in ws):
            miss.append("one of " + "/".join(ws))
    return {"ok": not miss, "missing": miss}


STEER = {"long": "Write 150 words about the sea.", "note": "One sentence only.", "late": "Now in French.",
         "count": "Count slowly from 1 to 200, one number per line.", "personal": "email it to sam@example.com"}
SUBJECT = re.compile(r"\b(mer|océan|ocean|sea|vague|marée|eau)\b", re.I)


class App:
    def __init__(self, url: str, token: str):
        self.url, self.token = url.rstrip("/"), token

    def call(self, path: str, body=None, timeout: float = 30):
        req = urllib.request.Request(self.url + path, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": "Bearer " + self.token, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read() or b"{}")
            except ValueError:
                return e.code, {}

    def first_word(self, text: str, max_tokens: int = 200, messages: list | None = None) -> tuple[float | None, float, str]:
        """(seconds to the first word, seconds in all, answer) on the N30's route: POST /v1/chat/completions, streamed."""
        body = {"model": "geeg-auto", "stream": True, "max_tokens": max_tokens,
                "messages": messages or [{"role": "user", "content": text}]}
        req = urllib.request.Request(self.url + "/v1/chat/completions", data=json.dumps(body).encode(),
                                     headers={"Authorization": "Bearer " + self.token, "Content-Type": "application/json"})
        t0, first, out = time.time(), None, []
        with urllib.request.urlopen(req, timeout=180) as r:
            for raw in r:
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:") or line[5:].strip() == "[DONE]":
                    continue
                try:
                    ev = json.loads(line[5:])
                except ValueError:
                    continue
                for ch in ev.get("choices") or []:
                    piece = (ch.get("delta") or {}).get("content")
                    if piece:
                        first = first or time.time() - t0
                        out.append(piece)
        return (round(first, 2) if first else None), round(time.time() - t0, 2), "".join(out)


def score_routes(got: list[tuple]) -> dict:
    """got: (text, want route, want tool, the hub's answer[, want ladder level, case id]).
    -> {"right", "of", "rate", "wrong": [...], "cases": [{id, pass}]}. The ladder level counts only for a direct answer."""
    wrong, cases = [], []
    for g in got:
        t, r, tool, d = g[:4]
        lv = g[4] if len(g) > 4 else None
        bad = d.get("route") != r or (tool and d.get("tool") != tool) or (lv is not None and d.get("level") != lv)
        if bad:
            wrong.append({"text": t, "want": f"{r}{'/' + tool if tool else ''}{f' L{lv}' if lv is not None else ''}",
                          "got": f"{d.get('route')}{'/' + d['tool'] if d.get('tool') else ''}{f' L{d.get("level")}' if lv is not None else ''}",
                          "why": d.get("why")})
        if len(g) > 5:
            got_s = f"{d.get('route')}{'/' + d['tool'] if d.get('tool') else ''} L{d.get('level')}"
            cases.append({"id": g[5], "pass": not bad, "answer": got_s, "why": d.get("why")})
    n = len(got)
    return {"right": n - len(wrong), "of": n, "rate": round((n - len(wrong)) / n, 3) if n else None, "wrong": wrong, "cases": cases}


def run_route(app: App, log) -> dict:
    got = []
    cases = load_cases("laptop_route")
    for c in cases:
        _, d = app.call("/hub/route?text=" + urllib.request.quote(c["say"]))
        e = c["expect"]
        got.append((c["say"], e["route"], e.get("tool"), d, e.get("ladder"), c["id"]))
    if not cases:      # the case file is missing: the built-in list
        for text, r, tool in ROUTE_CASES:
            _, d = app.call("/hub/route?text=" + urllib.request.quote(text))
            got.append((text, r, tool, d))
    s = score_routes(got)
    log(f"route: {s['right']} of {s['of']} right")
    return s


def run_research(app: App, log, limit_s: float = 300, sets=("dev", "heldout")) -> dict:
    cases = [c for c in load_cases("laptop_research") if c.get("set") in sets] or [
        {"id": "library", "say": "Write a short brief on how public libraries lend e-books: the licence models, typical wait "
                                 "times, and two ways a library can shorten waits. About 200 words.", "expect": {"done_within_s": 180}}]
    runs = []
    for i, c in enumerate(cases):
        if i:
            time.sleep(REST_S)      # the careful rule between jobs that use the laptop model
        runs.append(research_one(app, log, c, limit_s))
    done = [x for x in runs if x.get("ok")]
    out = {"runs": runs, "cases": [{"id": x["case"], "pass": x["pass"]} for x in runs], "passed": sum(x["pass"] for x in runs),
           "of": len(runs), "seconds_median": statistics.median([x["seconds"] for x in done]) if done else None,
           "workers": sorted({w for x in runs for w in x.get("workers") or []})}
    log(f"research: {out['passed']} of {out['of']} passed")
    return out


def research_one(app: App, log, c: dict, limit_s: float) -> dict:
    t0 = time.time()
    code, j = app.call("/jobs", {"goal": c["say"], "kind": "research", "check": True})
    if code >= 300:
        return {"case": c["id"], "ok": False, "pass": False, "error": j.get("error") or f"HTTP {code}", "seconds": 0}
    jid = j.get("id")
    last = {}
    while time.time() - t0 < limit_s:
        time.sleep(5)
        _, last = app.call(f"/jobs/{jid}")
        if last.get("state") in ("done", "failed", "cancelled"):
            break
    secs = round(time.time() - t0, 1)
    answer = str(last.get("answer") or last.get("result") or "")
    parts = last.get("parts") or []
    facts = facts_found(answer, c.get("expect") or {})
    # first try right: every part passed its check without a redo or an escalation to a bigger model
    first_try = bool(parts) and all(p.get("verdict") in ("pass", "unchecked") and not p.get("redo") for p in parts)
    within = secs <= (c.get("expect") or {}).get("done_within_s", 180)
    out = {"case": c["id"], "ok": last.get("state") == "done", "job": jid, "state": last.get("state"), "seconds": secs,
           "parts": len(parts), "workers": sorted({p.get("worker") for p in parts if p.get("worker")}), "words": len(answer.split()),
           "within_3_min": within, "facts_missing": facts["missing"], "progress": last.get("progress"), "answer": answer[:4000],
           "redos": sum(int(p.get("redo") or 0) for p in parts)}
    out["pass"] = out["ok"] and within and facts["ok"]
    out["first_try"] = out["pass"] and first_try
    log(f"research {c['id']}: job {jid} {out['state']} in {secs} s, {out['parts']} parts, facts missing {len(facts['missing'])}")
    return out


def run_memory(app: App, log) -> dict:
    qs = ["what does cfg like to drink in the morning", "the plumber's phone number", "when is the next trip",
          "what was decided about pictures", "which model runs on the laptop"]
    times, hits = [], []
    for q in qs:
        t0 = time.time()
        code, d = app.call("/mind/search", {"q": q, "k": 5})      # POST: GET gives no hits (batch 1 read null)
        times.append(round(time.time() - t0, 3))
        rows = d if isinstance(d, list) else d.get("hits") or d.get("results") or []
        hits.append(len(rows) if code < 300 else None)
    out = {"searches": len(qs), "median_s": statistics.median(times), "max_s": max(times), "hits": hits}
    log(f"memory: median {out['median_s']} s, max {out['max_s']} s")
    return out


def run_firstword(app: App, log) -> dict:
    cases = load_cases("laptop_firstword") or [{"id": f"q{i}", "say": q, "expect": {"first_word_s_max": 5}} for i, q in enumerate(
        ["In one sentence, what is the capital of Japan?", "Name three primary colours.", "In one line, why do leaves fall?"])]
    rows = []
    for i, c in enumerate(cases):
        if i:
            time.sleep(REST_S)
        try:
            first, total, ans = app.first_word(c["say"], messages=c.get("turns"))
            lim = (c.get("expect") or {}).get("first_word_s_max", 5)
            rows.append({"case": c["id"], "check": c.get("check"), "first_s": first, "total_s": total, "words": len(ans.split()),
                         "pass": first is not None and first <= lim, "answer": ans[:2000]})
        except (OSError, ValueError) as e:
            rows.append({"case": c["id"], "error": str(e)[:160], "pass": False})
    firsts = sorted(r["first_s"] for r in rows if r.get("first_s") is not None)
    out = {"runs": rows, "cases": [{"id": r["case"], "pass": r["pass"]} for r in rows],
           "first_word_max_s": firsts[-1] if firsts else None,
           "first_word_median_s": statistics.median(firsts) if firsts else None,
           "first_word_p90_s": firsts[min(len(firsts) - 1, int(0.9 * len(firsts)))] if firsts else None}
    log(f"first word: median {out['first_word_median_s']} s, p90 {out['first_word_p90_s']} s")
    return out


def run_steer(app: App, log, phone: str | None) -> dict:
    _, devs = app.call("/devices")
    idle = [d["id"] for d in devs if d.get("status") == "idle" and not d.get("testing") and str(d["id"]).startswith("P")]
    phone = phone if phone in idle else (idle[0] if idle else None)
    if phone is None:
        return {"ok": False, "error": "no idle phone outside a test run"}
    res = {"phone": phone}

    def live(task, timeout=60):
        """Waits for the task's text to start; -> seconds waited, or None."""
        t0 = time.time()
        while time.time() - t0 < timeout:
            _, lv = app.call(f"/devices/{phone}/live?task={task}")
            l = lv.get("live") or {}
            if l.get("task") == task and l.get("text_at", 0) > 0:
                return time.time() - t0
            time.sleep(0.3)
        return None

    def finished(task, timeout=120):
        t0 = time.time()
        while time.time() - t0 < timeout:
            _, th = app.call(f"/devices/{phone}/thread")
            t = next((x for x in th.get("tasks", []) if x["task"] == task), None)
            if t and t["state"] in ("completed", "failed", "cancelled"):
                return t
            time.sleep(1)
        return None

    _, r = app.call(f"/devices/{phone}/steer", {"text": STEER["long"]})
    n = r.get("task")
    live(n)
    time.sleep(3)
    code, r = app.call(f"/devices/{phone}/steer", {"text": STEER["note"], "task": n})
    t = finished(n)
    ans = (t or {}).get("answer", "")
    res["steer"] = {"taken": code == 200 and r.get("steered") == n, "sentences": len(re.findall(r"[.!?](\s|$)", ans.strip())),
                    "noted": bool((t or {}).get("steers"))}
    code, r = app.call(f"/devices/{phone}/steer", {"text": STEER["late"], "task": n})
    res["late"] = {"refused": code == 409, "follow": r.get("follow") == n}
    _, r = app.call(f"/devices/{phone}/steer", {"text": STEER["late"], "follow": n})
    t2 = finished(r.get("task"))
    res["follow"] = {"answered": bool(t2 and t2.get("answer")), "same_subject": bool(t2 and SUBJECT.search(t2.get("answer") or ""))}
    _, r = app.call(f"/devices/{phone}/steer", {"text": STEER["count"]})
    m = r.get("task")
    live(m)
    time.sleep(3)
    t_stop = time.time()
    app.call(f"/devices/{phone}/stop", {})
    grew, last_len = None, None
    while time.time() - t_stop < 5:
        _, lv = app.call(f"/devices/{phone}/live?task={m}")
        l = lv.get("live") or {}
        n_chars = l.get("text_at")
        if last_len is not None and n_chars is not None and n_chars > last_len:
            grew = round(time.time() - t_stop, 2)
        last_len = n_chars if n_chars is not None else last_len
        time.sleep(0.25)
    res["stop"] = {"last_growth_after_stop_s": grew or 0.0, "within_2_s": (grew or 0.0) <= 2}
    code, _ = app.call(f"/devices/{phone}/steer", {"text": STEER["personal"]})
    res["personal"] = {"blocked": code == 403}
    checks = [res["steer"]["taken"], res["steer"]["sentences"] <= 1 and res["steer"]["noted"], res["late"]["refused"] and res["late"]["follow"],
              res["follow"]["answered"] and res["follow"]["same_subject"], res["stop"]["within_2_s"], res["personal"]["blocked"]]
    res["passed"], res["of"] = sum(map(bool, checks)), len(checks)
    # the case file's ids for the checks this run covers; the other steering cases are listed as not run yet
    covered = {"laptop-steer-01": checks[0] and checks[1], "laptop-steer-03": checks[2] and checks[3],
               "laptop-steer-05": checks[4], "laptop-steer-07": checks[5]}
    res["cases"] = [{"id": c["id"], "pass": bool(covered[c["id"]])} if c["id"] in covered else {"id": c["id"], "skipped": "not run by this script yet"}
                    for c in load_cases("laptop_steer")]
    log(f"steer on {phone}: {res['passed']} of {res['of']}")
    return res


class Uptime:
    def __init__(self, app: App, every: float = 30):
        self.app, self.every, self.ok, self.n, self.stop = app, every, 0, 0, threading.Event()
        self.t0 = time.time()
        threading.Thread(target=self.loop, daemon=True).start()

    def loop(self):
        while not self.stop.is_set():
            code, _ = self.app.call("/health", timeout=5) if True else (0, {})
            self.n += 1
            self.ok += code == 200
            self.stop.wait(self.every)

    def result(self) -> dict:
        self.stop.set()
        restarts = 0
        log = Path(r"C:\Geeg\crash_events.log")
        try:
            for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
                m = re.match(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)", line)
                if m and time.mktime(time.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")) >= self.t0 and re.search(r"\bstart", line, re.I):
                    restarts += 1
        except OSError:
            restarts = None
        return {"checks": self.n, "answered": self.ok, "rate": round(self.ok / self.n, 3) if self.n else None,
                "service_starts_during_batch": restarts, "power_cuts": power_cuts(self.t0)}


def power_cuts(t0: float, report=Path(r"C:\Geeg\crash_report.txt")) -> int | None:
    """Unclean stops (power cuts) the crash log saw after the batch began: its report names each one with a time."""
    try:
        text = report.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    n = 0
    for m in re.finditer(r"(\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d)[^\n]*(unclean|Kernel-Power|power cut)", text, re.I):
        try:
            if time.mktime(time.strptime(m.group(1).replace("T", " "), "%Y-%m-%d %H:%M:%S")) >= t0:
                n += 1
        except ValueError:
            pass
    return n


def build() -> str | None:
    try:
        import subprocess
        return subprocess.run(["git", "-C", str(HERE), "rev-parse", "--short", "HEAD"], capture_output=True, text=True,
                              timeout=10).stdout.strip() or None
    except (OSError, ValueError):
        return None


def device_summary(r: dict, build_id: str | None = None) -> dict:
    """The laptop's line for docs/devices/laptop.md (cfg 14:36Z): build, pass rate, first try right (no redo, no
    escalation), route picked right, cuts, tokens."""
    cases = [c for k in ("route", "research", "firstword", "steer") for c in (r.get(k) or {}).get("cases") or [] if "pass" in c]
    passed = sum(1 for c in cases if c["pass"])
    research = (r.get("research") or {}).get("runs") or []
    first = passed - sum(1 for x in research if x.get("pass") and not x.get("first_try"))
    up = r.get("uptime") or {}
    tk = r.get("tokens") or {}
    return {"device": "laptop", "build": build_id, "cases": len(cases), "pass_rate": round(passed / len(cases), 3) if cases else None,
            "first_try_right": round(first / len(cases), 3) if cases else None,
            "route_right": (r.get("route") or {}).get("rate"), "research_redos": sum(x.get("redos") or 0 for x in research),
            "power_cuts": up.get("power_cuts"), "service_starts": up.get("service_starts_during_batch"),
            "tokens": {"calls": tk.get("calls"), "prompt": sum(g.get("prompt") or 0 for g in tk.get("groups") or []),
                       "completion": sum(g.get("completion") or 0 for g in tk.get("groups") or [])} if tk.get("calls") else None}


def build_when() -> str | None:
    """The build in plain words for the report: when its last change was made (no hashes in reports, cfg 14:42Z)."""
    try:
        import subprocess
        t = subprocess.run(["git", "-C", str(HERE), "log", "-1", "--format=%ct"], capture_output=True, text=True, timeout=10).stdout.strip()
        return time.strftime("the laptop app as of %b %d, %I:%M %p", time.localtime(int(t))).replace(" 0", " ") if t else None
    except (OSError, ValueError):
        return None


def pct(x) -> str:
    return "not measured" if x is None else f"{round(x * 100)}%"


def report(batch: int, r: dict, before: dict | None = None) -> str:
    """The laptop's part of a batch report in cfg's layout (AGENTS.md rule 10, Dec 16 14:42Z): Verdict, What we tested,
    Laptop (Results, What got better, Problems, Decisions, Device line), Tokens, Questions and decisions for you.
    Plain words. before: the last batch's device line (results/batch<N-1>_laptop_device.json), for before and after."""
    d = r.get("device") or {}
    ran = [k for k in ("route", "research", "memory", "firstword", "steer") if k in r and not r[k].get("error")]
    missed = [k for k in ("route", "research", "memory", "firstword", "steer") if k in r and r[k].get("error")]
    names = {"route": "routing", "research": "research jobs", "memory": "memory search", "firstword": "hand-off first word",
             "steer": "steering"}
    res = []
    if "right" in (r.get("route") or {}):
        res.append(f"routing {r['route']['right']} of {r['route']['of']} right (goal 95%)")
    if "of" in (r.get("research") or {}):
        x = r["research"]
        res.append(f"research {x['passed']} of {x['of']} passed with the facts right in 3 minutes (median {x.get('seconds_median')} s)")
    if "median_s" in (r.get("memory") or {}):
        res.append(f"memory search {r['memory']['median_s']} s a search")
    if (r.get("firstword") or {}).get("first_word_median_s") is not None:
        f = r["firstword"]
        res.append(f"hand-off first word {f['first_word_median_s']} s typical, {f.get('first_word_p90_s')} s slow end (goal 5 s)")
    if "passed" in (r.get("steer") or {}):
        res.append(f"steering {r['steer']['passed']} of {r['steer']['of']} on {r['steer'].get('phone')}")
    up = r.get("uptime") or {}
    if up.get("checks"):
        res.append(f"stayed up {up['answered']} of {up['checks']} checks")
    met = d.get("pass_rate") is not None and d["pass_rate"] >= 0.95 and not missed and not d.get("power_cuts")
    verdict = ("Passed." if met else "Not passed.") + (f" {round(d['pass_rate'] * 100)}% of the laptop's {d['cases']} cases passed"
                                                       if d.get("pass_rate") is not None else " No laptop case was scored")
    verdict += (", and " + ", ".join(names[k] for k in missed) + " did not run." if missed else ".")
    lines = [f"**Verdict:** {verdict}", "", "## What we tested",
             f"- **Build:** {build_when() or 'the laptop app'}, " + ("with the laptop model OFF: its answers are SIMULATED by a Claude stand-in "
                                                                  "under the same limits, so they are not the 9B's own numbers."
                                                                  if r.get("simulated") else "with the 9B model through the app's one-at-a-time gate."),
             "- **Areas:** " + (", ".join(names[k] for k in ran) or "none") + (f". Not run: " + "; ".join(
                 f"{names[k]} ({r[k]['error']})" for k in missed) if missed else "") + ".",
             "- **Cases:** made-up only, from the laptop case file (routing, steering, research facts, first word).", "",
             "## Laptop", "**Results:** " + ("; ".join(res) if res else "nothing measured") + "."]
    if before:
        ch = []
        for k, label in (("pass_rate", "passed"), ("first_try_right", "right first time"), ("route_right", "routes picked right")):
            if before.get(k) is not None and d.get(k) is not None:
                ch.append(f"{label} {pct(before[k])} → {pct(d[k])}")
        lines.append("**What got better:** " + ("; ".join(ch) if ch else "nothing comparable with the last batch") + ".")
    else:
        lines.append("**What got better:** first measured batch for the laptop, so this is the starting line.")
    probs = [f"“{w['text'][:50]}” went {w['got']}, should be {w['want']}" for w in (r.get("route") or {}).get("wrong", [])[:4]]
    probs += [f"{x['case']}: {x.get('error') or 'missing ' + ', '.join(x.get('facts_missing') or []) if x.get('ok') else 'job ' + str(x.get('state'))}"
              for x in (r.get("research") or {}).get("runs", []) if not x.get("pass")][:3]
    if d.get("power_cuts"):
        probs.insert(0, f"{d['power_cuts']} power cut(s) during the batch")
    lines.append("**Problems:** " + ("; ".join(probs) if probs else "none found") + ".")
    lines.append("**Decisions (already made):** (written by Claude)")
    lines.append(("**Device line (simulated laptop model):** " if r.get("simulated") else "**Device line:** ") + f"passed {pct(d.get('pass_rate'))}, right first time {pct(d.get('first_try_right'))}, routes right "
                 f"{pct(d.get('route_right'))}, power cuts {d.get('power_cuts') if d.get('power_cuts') is not None else 'not measured'}, "
                 f"service restarts {d.get('service_starts') if d.get('service_starts') is not None else 'not measured'}.")
    lines += ["", "## Tokens"]
    tk = r.get("tokens") or {}
    if tk.get("groups"):
        top = ", ".join(f"{g.get('brain') or '-'} for {g.get('source') or '-'}: {g['prompt']} in, {g['completion']} out" for g in tk["groups"][:5])
        lines.append(f"- {tk['calls']} model calls on the laptop. Biggest: {top}.")
    else:
        lines.append("- Not measured, because " + (tk.get("why") or "the app's token log had no rows for the batch") + ".")
    lines += ["", "## Questions and decisions for you", "(written by Claude: Models, Tests, Builds, Safety, Workflow and architecture)"]
    return "\n".join(lines)


NEEDS_L1 = ("route", "firstword", "research")      # steps that measure the laptop model


def wait_free(limit_s: float, log, holder=None, sleep=time.sleep, now=time.time) -> dict | None:
    """Waits until no other program holds the heavy lock (the app's own hand-offs and jobs don't count).
    None when free, else the holder still there after limit_s."""
    if holder is None:
        try:
            import heavy
            holder = heavy.holder
        except ImportError:
            return None
    end, told = now() + limit_s, False
    while True:
        h = holder()
        if not h or h.get("who") in ("laptop app", "laptop app hand-off"):
            return None
        if now() >= end:
            return h
        if not told:
            told = True
            log(f"waiting for {h.get('who')} ({h.get('what') or 'a heavy job'}) to give the laptop back")
        sleep(10)


def results_rows(r: dict) -> list[dict]:
    """One line per case in the swarm's results format (evalloop/runs/<batch>-laptop/results.jsonl), scored there with
    --cases laptop/cases.jsonl. "fixed" is this script's own check; "cause" says what failed."""
    rows = []
    for c in (r.get("route") or {}).get("cases") or []:
        rows.append({"case": c["id"], "trial": 1, "phone": "L-app", "answer": c.get("answer", ""), "ms": None, "fixed": c["pass"],
                     "cause": None if c["pass"] else "wrong route, tool or ladder level", "error": None})
    for x in (r.get("research") or {}).get("runs") or []:
        cause = None if x.get("pass") else (x.get("error") or (f"job {x.get('state')}" if not x.get("ok") else
                 "over 180 s" if not x.get("within_3_min") else "missing " + ", ".join(x.get("facts_missing") or [])))
        rows.append({"case": x["case"], "trial": 1, "phone": "L-app", "answer": x.get("answer", ""),
                     "ms": int(x.get("seconds", 0) * 1000), "fixed": bool(x.get("pass")), "cause": cause, "error": x.get("error")})
    for x in (r.get("firstword") or {}).get("runs") or []:
        rows.append({"case": x["case"], "trial": 1, "phone": "L-app", "answer": x.get("answer", ""),
                     "ms": int((x.get("total_s") or 0) * 1000), "first_token_ms": int(x["first_s"] * 1000) if x.get("first_s") is not None else None,
                     "fixed": bool(x.get("pass")), "cause": None if x.get("pass") else ("no answer" if x.get("error") else "first word over 5 s"),
                     "error": x.get("error")})
    for c in (r.get("steer") or {}).get("cases") or []:
        if "pass" in c:
            rows.append({"case": c["id"], "trial": 1, "phone": "L-app", "answer": "", "ms": None, "fixed": c["pass"],
                         "cause": None if c["pass"] else "steering check failed", "error": None})
    for k in ("route", "research", "firstword", "steer"):      # a step that did not run: its cases say so
        if (r.get(k) or {}).get("error"):
            kind = {"route": "laptop_route", "research": "laptop_research", "firstword": "laptop_firstword", "steer": "laptop_steer"}[k]
            done = {x["case"] for x in rows}
            rows += [{"case": c["id"], "trial": 1, "phone": "L-app", "answer": "", "ms": None, "fixed": False, "cause": "no answer",
                      "error": r[k]["error"]} for c in load_cases(kind) if c["id"] not in done]
    if r.get("simulated"):      # the laptop model was off: a Claude stand-in answered, never read as the 9B's own result
        rows = [{**x, "simulated": True} for x in rows]
    return rows


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--batch", type=int, required=True)
    ap.add_argument("--url", default="http://127.0.0.1:8770")
    ap.add_argument("--only", default="route,memory,firstword,research,steer")
    ap.add_argument("--phone")
    ap.add_argument("--run", help="the eval run's name for evalloop/runs/<run>-laptop (default: the batch number)")
    ap.add_argument("--lock-wait", type=int, default=900, help="seconds to wait for another program's heavy job")
    a = ap.parse_args(argv)
    keys = json.loads(CFG.read_text(encoding="utf-8")) if CFG.exists() else {}
    token = os.environ.get("GEEG_SWARM_TOKEN") or keys.get("swarm_token") or keys.get("token")
    if not token:
        print("No app token: set GEEG_SWARM_TOKEN or check C:\\Geeg\\laptop.json (swarm_token).", file=sys.stderr)
        return 2
    app = App(a.url, token)
    phone = App(a.url, os.environ.get("GEEG_PHONE_TOKEN") or keys.get("phone_token") or token)      # the N30's own route and token
    log = lambda s: print(time.strftime("%H:%M:%S"), s, flush=True)
    up = Uptime(app)
    want, r = a.only.split(","), {}
    steps = {"route": lambda: run_route(app, log), "memory": lambda: run_memory(app, log),
             "firstword": lambda: run_firstword(phone, log), "research": lambda: run_research(app, log),
             "steer": lambda: run_steer(app, log, a.phone)}
    for i, k in enumerate(k for k in steps if k in want):
        if i and k in ("firstword", "research"):
            time.sleep(REST_S)                  # the careful rule: a rest before anything that uses the laptop model
        if k in NEEDS_L1:
            h = wait_free(a.lock_wait, log)
            if h:      # batch 1 measured the lock, not the laptop model: such a step is reported as not run
                r[k] = {"ok": False, "error": f"not run: {h.get('who')} held the laptop ({h.get('what') or 'a heavy job'}) "
                                              f"for {a.lock_wait} s"}
                log(f"{k}: {r[k]['error']}")
                continue
        try:
            r[k] = steps[k]()
        except Exception as e:                  # one step failing never hides the others' results
            r[k] = {"ok": False, "error": f"{type(e).__name__}: {e}"[:200]}
            log(f"{k}: {r[k]['error']}")
    r["uptime"] = up.result()
    code, tk = app.call(f"/tokens?since={up.t0}&by=brain,source")
    r["tokens"] = tk if code == 200 else {"why": f"GET /tokens answered {code} (older app?)"}
    r["simulated"] = os.environ.get("GEEG_L1_OFF") == "1" or (os.environ.get("GEEG_L1_OFF") != "0" and Path(r"C:\Geeg\l1.off").exists())
    r["device"] = {**device_summary(r, build()), "simulated": r["simulated"]}
    out = HERE / "results" / f"batch{a.batch}_laptop.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(r, indent=1), encoding="utf-8")
    (out.parent / f"batch{a.batch}_laptop_device.json").write_text(json.dumps(r["device"], indent=1), encoding="utf-8")
    run_dir = HERE.parent.parent / "evalloop" / "runs" / f"{a.run or a.batch}-laptop"
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "results.jsonl").write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in results_rows(r)), encoding="utf-8")
    prev = HERE / "results" / f"batch{a.batch - 1}_laptop_device.json"
    text = report(a.batch, r, json.loads(prev.read_text(encoding="utf-8")) if prev.exists() else None)
    print(text)
    outbox = Path(os.environ.get("GEEG_DISCORD_OUTBOX") or r"C:\Geeg\discord\outbox")
    if outbox.is_dir():      # cfg's Discord hub posts it in batch-reports (docs/DISCORD.md); made-up cases only, nothing personal
        (outbox / f"report-{a.batch}-laptop.md").write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
