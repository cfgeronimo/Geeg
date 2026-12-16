"""The eval loop's laptop half (finish plan step 8b): judge, sort, write new tests, grow training data, report.

The worker phones replay made-up requests and conversations against the sandbox (the swarm thread's part) and hand
back one line per answer. This file does the rest, by code wherever code can decide:

    python evalloop.py run --cases evalcases.jsonl --results results.jsonl [--judge-url http://127.0.0.1:8091]
    python evalloop.py check-heldout              proves no held-out case is in the training data (exit 1 if one is)
    python evalloop.py touched chat.py recall.py  the test files a change to those files touches

  1. Fixed checks first: exact facts, a valid tool call, the route, the time limit. No model is asked.
  2. Only an open answer (a case with a "rubric") goes to a judge model, under the heavy lock, never beside a build.
     Without a judge those stay "open" and count as neither pass nor fail.
  3. Failures are sorted by cause (memory miss, wrong route, slow, tone, tool error, flaky phone, wrong answer),
     duplicates and flaky reruns are dropped, and each group gets a short diagnosis.
  4. Each failure group writes harder variants of its cases into the regression set, so a fixed bug stays fixed.
  5. Passing answers and corrected failures become training examples, tagged by source and skill. The held-out
     cases are frozen on first sight and never go in; check-heldout proves it. Made-up data only: anything that
     looks personal is left out. No model weights change here; a tuning run or a model swap needs cfg's yes.
  6. Judge spot-check: each run, about 5% of the local judge's verdicts (at least 3 per area) are judged again by
     Claude against the same rubric. Agreement is kept per area; below 90% that area's judge verdicts stop feeding
     training examples until the rubric or the judge is fixed, and the summary says so.
  7. One short summary per run: pass rate per area, new tests, new examples, the top 3 causes.

A case (one JSON line):  {"id", "area": memory|tool|tone|coding|research|swarm|chat, "prompt" or "turns": [...],
  "expect": {"all": [...], "any": [...], "none": [...], "re", "tool", "route", "max_s", "rubric"},
  "ideal": "a corrected answer, when one is known", "held_out": true|false}
A result (one JSON line): {"case", "phone", "answer", "seconds", "route", "tool", "tool_call", "error", "run"}

Everything is kept in one folder (D:\\Geeg\\testfarm on the laptop): evalloop.db, regression.jsonl, training.jsonl,
heldout.json, reports/<run>.md. Standard library only.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import sqlite3
import sys
import time
import urllib.request
from pathlib import Path

import heavy
import screen

HERE = Path(__file__).resolve().parent
CAUSES = ("memory miss", "wrong route", "slow", "tone", "tool error", "flaky phone", "wrong answer")
AREAS = ("memory", "tool", "tone", "coding", "research", "swarm", "chat")
SKILLS = {"coding": "coding", "research": "research", "swarm": "swarm tasking", "memory": "memory", "tool": "tools",
          "tone": "tone", "chat": "chat"}
RUBRIC_HEAD = ("You are grading one answer against a written rubric. Read the question, the answer and the rubric. "
               'Reply with one JSON object and nothing else: {"pass": true or false, "why": "one short sentence"}.')
HINTS = {
    "memory miss": "The fact was in the seed memory and the answer did not use it. Look at the search (was the right note found?) before the model.",
    "wrong route": "The request went somewhere other than the case expects. Look at the routing rules for these wordings.",
    "slow": "The answer was right but over its time limit. Look at which step took the time (search, model, checker).",
    "tone": "The answer was right in substance and wrong in manner (too long, too formal, a phrase it must not use).",
    "tool error": "The expected tool was not called, or its call could not be read. Look at the tool grammar and the tool's own errors.",
    "flaky phone": "The phone gave no answer (dropped, timed out, error). Not a product failure unless it repeats on other phones.",
    "wrong answer": "The answer is there, on time and by the right route, and its content fails the check.",
}
SCHEMA = """
CREATE TABLE IF NOT EXISTS run (id TEXT PRIMARY KEY, at REAL, cases INTEGER, results INTEGER, summary TEXT);
CREATE TABLE IF NOT EXISTS result (run TEXT NOT NULL, case_id TEXT NOT NULL, area TEXT, phone TEXT, verdict TEXT, cause TEXT,
  why TEXT, seconds REAL, route TEXT, answer TEXT, by TEXT);
CREATE INDEX IF NOT EXISTS result_run ON result(run, case_id);
CREATE TABLE IF NOT EXISTS spot (run TEXT NOT NULL, case_id TEXT NOT NULL, area TEXT, judge INTEGER, second INTEGER, why TEXT);
"""
SPOT_SHARE, SPOT_MIN, AGREE_BAR, SPOT_WINDOW = 0.05, 3, 0.9, 40      # the last 40 spot-checks of an area decide


def default_root() -> Path:
    import sandbox
    return sandbox.default_root()


def read_lines(path: str | Path) -> list[dict]:
    out = []
    for ln in Path(path).read_text(encoding="utf-8").splitlines():
        ln = ln.strip()
        if ln and not ln.startswith("#"):
            d = json.loads(ln)
            if isinstance(d, dict):
                out.append(d)
    return out


def prompt_of(case: dict) -> str:
    if isinstance(case.get("turns"), list) and case["turns"]:
        return "\n".join(str(t) for t in case["turns"])
    return str(case.get("prompt") or "")


def fingerprint(text: str) -> str:
    """The same question in other spacing or capitals is the same question."""
    return hashlib.sha256(" ".join(re.findall(r"[a-z0-9']+", text.lower())).encode()).hexdigest()[:20]


def clean(answer) -> str:
    return re.sub(r"<think>.*?</think>", "", str(answer or ""), flags=re.S).strip()


# ---------- 1. fixed checks ----------
def check(case: dict, rec: dict) -> dict:
    """-> {"verdict": pass|fail|open, "cause", "why"}. Code only. "open" = the fixed checks pass and a rubric is left."""
    ex, area = case.get("expect") or {}, case.get("area") or "chat"
    text = clean(rec.get("answer"))
    low = text.lower()
    fail = lambda cause, why: {"verdict": "fail", "cause": cause, "why": why}
    if rec.get("error") or not text:
        return fail("flaky phone", "no answer: " + str(rec.get("error") or "empty")[:80])
    if ex.get("tool"):
        call = rec.get("tool_call")
        if isinstance(call, str):
            try:
                call = json.loads(call)
            except ValueError:
                return fail("tool error", "the tool call could not be read")
        if (rec.get("tool") or (call or {}).get("name")) != ex["tool"]:
            return fail("tool error", f"expected the {ex['tool']} tool, got {rec.get('tool') or (call or {}).get('name') or 'none'}")
        if call is not None and not isinstance(call.get("arguments", {}), dict):
            return fail("tool error", "the tool call's arguments are not an object")
    if ex.get("route") and rec.get("route") and rec["route"] != ex["route"]:
        return fail("wrong route", f"expected route {ex['route']}, got {rec['route']}")
    missing = [w for w in ex.get("all") or [] if w.lower() not in low]
    if not missing and ex.get("any") and not any(w.lower() in low for w in ex["any"]):
        missing = ["one of: " + ", ".join(ex["any"])]
    if not missing and ex.get("re") and not re.search(ex["re"], text, re.I | re.M):
        missing = ["the expected form"]
    if missing:
        return fail("memory miss" if area == "memory" else "tool error" if area == "tool" else "wrong answer",
                    "missing: " + ", ".join(missing)[:120])
    said = [w for w in ex.get("none") or [] if w.lower() in low]
    if said:
        return fail("tone" if area == "tone" else "wrong answer", "it says what it must not: " + ", ".join(said)[:120])
    if ex.get("words") and len(text.split()) > ex["words"]:
        return fail("tone", f"{len(text.split())} words, the limit is {ex['words']}")
    if ex.get("max_s") and isinstance(rec.get("seconds"), (int, float)) and rec["seconds"] > ex["max_s"]:
        return fail("slow", f"{rec['seconds']:.1f} s, the limit is {ex['max_s']} s")
    if ex.get("rubric"):
        return {"verdict": "open", "cause": None, "why": "needs the judge"}
    return {"verdict": "pass", "cause": None, "why": ""}


# ---------- 2. the judge, for open answers only ----------
def http_judge(url: str, timeout: float = 120, post=None):
    """A local model reads the rubric. One answer at a time, under the heavy lock: never beside a build."""
    def judge(question: str, answer: str, rubric: str) -> dict | None:
        body = {"messages": [{"role": "system", "content": RUBRIC_HEAD},
                             {"role": "user", "content": f"Question:\n{question}\n\nAnswer:\n{answer}\n\nRubric:\n{rubric}"}],
                "max_tokens": 120, "temperature": 0, "chat_template_kwargs": {"enable_thinking": False}}
        with heavy.Turn("eval judge", who="bench") as ok:
            if not ok:
                return None                     # somebody else's heavy job: this answer stays open for the next run
            if post is not None:
                out = post(url.rstrip("/") + "/v1/chat/completions", body, timeout)
            else:
                req = urllib.request.Request(url.rstrip("/") + "/v1/chat/completions", data=json.dumps(body).encode(),
                                             headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    out = json.loads(r.read())
        return read_verdict(out["choices"][0]["message"]["content"])
    return judge


def helm_judge(helm):
    """Claude as the second opinion for the spot-check: the same rubric, the same form of reply."""
    def judge(question: str, answer: str, rubric: str) -> dict | None:
        r = helm.complete([{"role": "system", "content": RUBRIC_HEAD},
                           {"role": "user", "content": f"Question:\n{question}\n\nAnswer:\n{answer}\n\nRubric:\n{rubric}"}], 200, where="eval")
        return read_verdict(r["text"])
    return judge


def read_verdict(text: str) -> dict | None:
    m = re.search(r"\{.*\}", clean(text), re.S)
    try:
        d = json.loads(m.group(0)) if m else None
    except ValueError:
        d = None
    if not isinstance(d, dict) or not isinstance(d.get("pass"), bool):
        return None                             # a judge that does not follow its form decides nothing
    return {"pass": d["pass"], "why": str(d.get("why") or "")[:160]}


def judged(case: dict, rec: dict, judge) -> dict:
    v = check(case, rec)
    if v["verdict"] != "open" or judge is None:
        return dict(v, by="checks")
    try:
        got = judge(prompt_of(case), clean(rec.get("answer")), str(case["expect"]["rubric"]))
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        got = None
    if got is None:
        return dict(v, by="checks")
    if got["pass"]:
        return {"verdict": "pass", "cause": None, "why": got["why"], "by": "judge"}
    area = case.get("area") or "chat"
    return {"verdict": "fail", "cause": "tone" if area == "tone" else "wrong answer", "why": got["why"], "by": "judge"}


# ---------- 3. sorting ----------
def settle(rows: list[dict]) -> list[dict]:
    """One row per case. A case that fails on one phone and passes on another was a flaky rerun, not a failure;
    the same failure seen several times is one failure. -> [{case, area, verdict, cause, why, flaky, seen, ...}]"""
    by: dict[str, list[dict]] = {}
    for r in rows:
        by.setdefault(r["case"], []).append(r)
    out = []
    for cid, rs in by.items():
        passes = [r for r in rs if r["verdict"] == "pass"]
        fails = [r for r in rs if r["verdict"] == "fail"]
        real = [r for r in fails if r["cause"] != "flaky phone"]
        if passes:
            pick, flaky = passes[0], len(fails)
        elif real:
            pick, flaky = real[0], len(fails) - len(real)
        elif fails:
            pick, flaky = fails[0], 0
        else:
            pick, flaky = rs[0], 0
        out.append(dict(pick, flaky=flaky, seen=len(rs)))
    return out


def groups(settled: list[dict]) -> list[dict]:
    """Failures by cause, biggest first, each with a short diagnosis put together by code."""
    out = []
    for cause in CAUSES:
        rs = [r for r in settled if r["verdict"] == "fail" and r["cause"] == cause]
        if not rs:
            continue
        areas = sorted({r["area"] for r in rs})
        whys = {}
        for r in rs:
            whys[r["why"]] = whys.get(r["why"], 0) + 1
        top = max(whys, key=whys.get)
        phones = sorted({str(r.get("phone") or "?") for r in rs})
        diag = (f"{len(rs)} {'case' if len(rs) == 1 else 'cases'} in {', '.join(areas)}. Most common: {top}. "
                + (f"All on {phones[0]}: check that phone first. " if len(phones) == 1 and len(rs) > 1 else "") + HINTS[cause])
        out.append({"cause": cause, "n": len(rs), "cases": [r["case"] for r in rs], "areas": areas, "diagnosis": diag})
    return sorted(out, key=lambda g: -g["n"])


# ---------- 4. new, harder tests ----------
WRAPS = (
    ("long", lambda p: "I was tidying up earlier and it got me thinking about a few things, so before I forget, here is "
                       "what I wanted to ask you, and take your time with it: " + p),
    ("aside", lambda p: p + " Also, unrelated, the weather has been odd lately, but never mind that."),
    ("terse", lambda p: re.sub(r"^(can you |could you |please |hey geeg,? ?)+", "", p.strip(), flags=re.I).rstrip("?.! ") + "?"),
)


def variants(case: dict, cause: str) -> list[dict]:
    """Harder forms of a failed case: the same expectation behind a longer question, a distraction and a clipped one.
    The expectation and any time limit stay as they are. Variants are never held out."""
    if case.get("from"):                     # a variant of a variant adds nothing
        return []
    p, out = prompt_of(case), []
    for tag, wrap in WRAPS:
        q = wrap(p) if not case.get("turns") else None
        if q is None or fingerprint(q) == fingerprint(p):
            continue
        out.append({"id": f"{case['id']}~{tag}", "area": case.get("area") or "chat", "prompt": q, "expect": case.get("expect") or {},
                    **({"ideal": case["ideal"]} if case.get("ideal") else {}), "from": case["id"], "cause": cause, "held_out": False})
    if case.get("turns"):                    # a conversation: the same turns after a turn of small talk
        out.append({"id": f"{case['id']}~warmup", "area": case.get("area") or "chat", "turns": ["Morning. Quick one for you."] + list(case["turns"]),
                    "expect": case.get("expect") or {}, **({"ideal": case["ideal"]} if case.get("ideal") else {}),
                    "from": case["id"], "cause": cause, "held_out": False})
    return out


# ---------- the store ----------
class Loop:
    def __init__(self, root: str | Path | None = None, judge=None, now=time.time, second=None, rng=None):
        self.root, self.judge, self.now = Path(root) if root else default_root(), judge, now
        self.second, self.rng = second, rng or random.Random()      # second: Claude, for the judge spot-check
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "reports").mkdir(exist_ok=True)
        self.db = sqlite3.connect(str(self.root / "evalloop.db"))
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    # ----- the judge spot-check -----
    def spot_check(self, run_id: str, cases: dict, rows: list[dict]) -> dict:
        """A sample of the local judge's verdicts goes to the second judge with the same rubric. -> per area
        {"checked", "agree", "rate" over the last checks, "blocked"}. Made-up cases only: a case that looks personal
        is never sent."""
        if self.second is not None:
            by_area: dict[str, list[dict]] = {}
            for r in rows:
                if r["by"] == "judge" and not screen.looks_personal(prompt_of(cases[r["case"]]) + "\n" + r["answer"]):
                    by_area.setdefault(r["area"], []).append(r)
            for area, rs in by_area.items():
                n = min(len(rs), max(SPOT_MIN, round(len(rs) * SPOT_SHARE)))
                for r in self.rng.sample(rs, n):
                    c = cases[r["case"]]
                    try:
                        got = self.second(prompt_of(c), r["answer"], str(c["expect"]["rubric"]))
                    except Exception:      # Claude away or out of plan usage: no opinion, nothing counted
                        got = None
                    if got is not None:
                        self.db.execute("INSERT INTO spot(run, case_id, area, judge, second, why) VALUES(?,?,?,?,?,?)",
                                        (run_id, r["case"], area, int(r["verdict"] == "pass"), int(got["pass"]), got["why"]))
        return self.agreement(run_id)

    def agreement(self, run_id: str | None = None) -> dict:
        out = {}
        for a in [r["area"] for r in self.db.execute("SELECT DISTINCT area FROM spot")]:
            last = self.db.execute("SELECT judge, second, run FROM spot WHERE area=? ORDER BY rowid DESC LIMIT ?", (a, SPOT_WINDOW)).fetchall()
            agree = sum(1 for r in last if r["judge"] == r["second"])
            rate = agree / len(last)
            out[a] = {"checked": len(last), "agree": agree, "rate": round(rate, 3), "this_run": sum(1 for r in last if r["run"] == run_id),
                      "blocked": len(last) >= SPOT_MIN and rate < AGREE_BAR}
        return out

    def blocked_areas(self) -> set:
        return {a for a, v in self.agreement().items() if v["blocked"]}

    # ----- 5. held-out and training data -----
    def held(self) -> dict:
        try:
            d = json.loads((self.root / "heldout.json").read_text(encoding="utf-8"))
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def freeze(self, cases: list[dict]) -> int:
        """A held-out case is frozen the first time it is seen: its id and the fingerprint of its question. Later
        runs can add to the set and never take one out. -> how many are frozen."""
        held = self.held()
        for c in cases:
            if c.get("held_out"):
                held.setdefault(fingerprint(prompt_of(c)), c["id"])
        (self.root / "heldout.json").write_text(json.dumps(held, indent=0, sort_keys=True), encoding="utf-8")
        return len(held)

    def training(self) -> list[dict]:
        f = self.root / "training.jsonl"
        return read_lines(f) if f.exists() else []

    def heldout_leaks(self) -> list[str]:
        """The proof: every training example's question, fingerprinted, against the frozen set. [] = clean."""
        held = self.held()
        ids = set(held.values())
        return sorted({e.get("case") or "?" for e in self.training()
                       if fingerprint(e["messages"][0]["content"]) in held or e.get("case") in ids
                       or str(e.get("case") or "").split("~")[0] in ids})

    def add_training(self, cases: dict, settled: list[dict]) -> dict:
        held, have = self.held(), {fingerprint(e["messages"][0]["content"]) for e in self.training()}
        ids, new, skipped = set(held.values()), [], {"held_out": 0, "personal": 0, "no_answer": 0, "duplicate": 0, "judge_in_doubt": 0}
        blocked = self.blocked_areas()
        for r in settled:
            c = cases.get(r["case"])
            if c is None:
                continue
            q, fp = prompt_of(c), fingerprint(prompt_of(c))
            if c.get("held_out") or fp in held or c["id"] in ids or str(c.get("from") or "") in ids:
                skipped["held_out"] += 1
                continue
            if r.get("by") == "judge" and r["area"] in blocked:      # the judge and Claude disagree too often in this area
                skipped["judge_in_doubt"] += 1
                continue
            if r["verdict"] == "pass":
                answer, source = clean(r.get("answer")), "eval-pass"
            elif r["verdict"] == "fail" and c.get("ideal"):
                answer, source = str(c["ideal"]), "eval-corrected"      # the failure, with the answer it should have given
            else:
                skipped["no_answer"] += 1
                continue
            if screen.looks_personal(q) or screen.looks_personal(answer):
                skipped["personal"] += 1
                continue
            if fp in have:
                skipped["duplicate"] += 1
                continue
            have.add(fp)
            new.append({"messages": [{"role": "user", "content": q}, {"role": "assistant", "content": answer}],
                        "source": source, "skill": SKILLS.get(c.get("area") or "chat", "chat"), "case": c["id"],
                        **({"cause": r["cause"]} if source == "eval-corrected" else {})})
        if new:
            with (self.root / "training.jsonl").open("a", encoding="utf-8") as f:
                for e in new:
                    f.write(json.dumps(e, ensure_ascii=False) + "\n")
        return {"new": len(new), "total": len(have), "skipped": skipped,
                "by_skill": {s: sum(1 for e in new if e["skill"] == s) for s in sorted({e["skill"] for e in new})}}

    # ----- 4. the regression set -----
    def regression(self) -> list[dict]:
        f = self.root / "regression.jsonl"
        return read_lines(f) if f.exists() else []

    def add_regression(self, cases: dict, grps: list[dict]) -> list[dict]:
        have = {c["id"] for c in self.regression()}
        held_ids = set(self.held().values())
        new = []
        for g in grps:
            if g["cause"] == "flaky phone":          # a dropped phone is not a product bug to pin down
                continue
            for cid in g["cases"]:
                c = cases.get(cid)
                if c is None or c.get("held_out") or cid in held_ids:      # a held-out case never seeds other sets
                    continue
                for v in [dict(c, held_out=False, cause=g["cause"])] + variants(c, g["cause"]):
                    if v["id"] not in have:
                        have.add(v["id"])
                        new.append(v)
        if new:
            with (self.root / "regression.jsonl").open("a", encoding="utf-8") as f:
                for v in new:
                    f.write(json.dumps(v, ensure_ascii=False) + "\n")
        return new

    # ----- one run -----
    def run(self, cases: list[dict], results: list[dict], run_id: str | None = None) -> dict:
        run_id = run_id or time.strftime("%Y%m%d-%H%M%S", time.localtime(self.now()))
        by_id = {c["id"]: c for c in cases if isinstance(c.get("id"), str)}
        self.freeze(cases)
        rows = []
        for rec in results:
            c = by_id.get(rec.get("case"))
            if c is None:
                continue
            v = judged(c, rec, self.judge)
            rows.append({"case": c["id"], "area": c.get("area") or "chat", "phone": rec.get("phone"), "seconds": rec.get("seconds"),
                         "route": rec.get("route"), "answer": clean(rec.get("answer"))[:4000], **v})
        self.db.executemany("INSERT INTO result(run, case_id, area, phone, verdict, cause, why, seconds, route, answer, by) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                            [(run_id, r["case"], r["area"], str(r["phone"] or ""), r["verdict"], r["cause"], r["why"], r["seconds"],
                              r["route"], r["answer"], r["by"]) for r in rows])
        spot = self.spot_check(run_id, by_id, rows)
        settled = settle(rows)
        grps = groups(settled)
        new_tests = self.add_regression(by_id, grps)
        train = self.add_training(by_id, settled)
        areas = {}
        for r in settled:
            a = areas.setdefault(r["area"], {"pass": 0, "fail": 0, "open": 0})
            a[r["verdict"]] += 1
        for a in areas.values():
            done = a["pass"] + a["fail"]
            a["rate"] = round(a["pass"] / done, 3) if done else None
        summary = {"run": run_id, "cases": len(by_id), "answered": len(settled), "not_run": len(by_id) - len(settled),
                   "areas": areas, "flaky_reruns_dropped": sum(r["flaky"] for r in settled),
                   "duplicates_dropped": sum(r["seen"] - 1 - r["flaky"] for r in settled if r["seen"] > 1),
                   "open": sum(1 for r in settled if r["verdict"] == "open"),
                   "groups": grps, "top_causes": [(g["cause"], g["n"]) for g in grps[:3]],
                   "new_tests": len(new_tests), "regression_total": len(self.regression()),
                   "judge_check": spot, "judge_blocked": sorted(a for a, v in spot.items() if v["blocked"]),
                   "training": train, "heldout": len(self.held()), "heldout_leaks": self.heldout_leaks()}
        self.db.execute("INSERT OR REPLACE INTO run(id, at, cases, results, summary) VALUES(?,?,?,?,?)",
                        (run_id, self.now(), len(by_id), len(rows), json.dumps(summary)))
        self.db.commit()
        (self.root / "reports" / f"{run_id}.md").write_text(report(summary), encoding="utf-8")
        return summary


# ---------- 7. the summary ----------
def report(s: dict) -> str:
    pct = lambda a: "not judged" if a["rate"] is None else f"{round(a['rate'] * 100)}% ({a['pass']} of {a['pass'] + a['fail']})"
    done = sum(a["pass"] + a["fail"] for a in s["areas"].values())
    passed = sum(a["pass"] for a in s["areas"].values())
    head = (f"{passed} of {done} judged cases passed" if done else "Nothing could be judged yet") + (
        f"; the main problem is {s['groups'][0]['cause']} ({s['groups'][0]['n']})." if s["groups"] else ".")
    if s.get("judge_blocked"):
        head += (" The local judge and Claude disagree too often in " + ", ".join(s["judge_blocked"])
                 + ": that area's judge verdicts are kept out of the training data until the rubric or the judge is fixed.")
    lines = [f"# Eval loop run {s['run']}", "", head, "",
             f"{s['answered']} of {s['cases']} cases answered. {s['flaky_reruns_dropped']} flaky reruns and "
             f"{s['duplicates_dropped']} duplicates dropped. {s['open']} open answers waiting for the judge.", "",
             "## Pass rate per area"]
    lines += [f"- {a}: {pct(v)}" + (f", {v['open']} open" if v["open"] else "") for a, v in sorted(s["areas"].items())]
    lines += ["", "## Top failure causes"]
    lines += [f"{i}. {g['cause']} ({g['n']}): {g['diagnosis']}" for i, g in enumerate(s["groups"][:3], 1)] or ["None."]
    lines += ["", "## Judge spot-check (Claude re-judges a sample with the same rubric)"]
    lines += [f"- {a}: agree on {v['agree']} of {v['checked']} ({round(v['rate'] * 100)}%), {v['this_run']} checked this run"
              + (". BELOW 90%: verdicts held back from training" if v["blocked"] else "")
              for a, v in sorted((s.get("judge_check") or {}).items())] or ["No judge verdicts were re-checked in this run."]
    t = s["training"]
    lines += ["", "## Added",
              f"- New regression tests: {s['new_tests']} (the set now holds {s['regression_total']}).",
              f"- New training examples: {t['new']} (total {t['total']})"
              + (": " + ", ".join(f"{k} {v}" for k, v in t["by_skill"].items()) if t["by_skill"] else "") + ".",
              f"- Held-out set: {s['heldout']} cases frozen, "
              + ("none in the training data." if not s["heldout_leaks"] else "LEAK: " + ", ".join(s["heldout_leaks"]) + "."),
              "", "No model weights were changed. A tuning run or a model swap needs cfg's yes.", ""]
    return "\n".join(lines)


# ---------- 6. only the tests a change touches ----------
def touched(changed: list[str], folder: Path = HERE) -> list[str]:
    """The test files that import a changed module, directly or through another module (and a changed test itself).
    A file that is not Python (the page, a data file) touches every test: nothing can prove otherwise."""
    mods = {p.stem: p for p in folder.glob("*.py")}
    imports = {}
    for name, p in mods.items():
        src = p.read_text(encoding="utf-8", errors="replace")
        found = set(re.findall(r"^\s*(?:from|import)\s+([A-Za-z_][\w]*)", src, re.M))
        for line in re.findall(r"^\s*import\s+([\w ,]+)$", src, re.M):
            found.update(x.strip().split(" ")[0] for x in line.split(","))
        imports[name] = {m for m in found if m in mods and m != name}
    tests = sorted(n for n in mods if n.startswith("test_"))
    names = {Path(c).stem for c in changed if Path(c).suffix == ".py"}
    if any(Path(c).suffix != ".py" for c in changed) or not names <= set(mods):
        return [t + ".py" for t in tests]
    hit, grew = set(names), True
    while grew:                                  # whoever imports a touched module is touched
        grew = False
        for name, deps in imports.items():
            if name not in hit and deps & hit:
                hit.add(name)
                grew = True
    return [t + ".py" for t in tests if t in hit]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="The eval loop's laptop half: judge, sort, new tests, training data, report.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--cases", required=True)
    r.add_argument("--results", required=True)
    r.add_argument("--root")
    r.add_argument("--judge-url", help="a local model for open answers (asked under the heavy lock); without it they stay open")
    r.add_argument("--claude", action="store_true", help="Claude re-judges a 5%% sample of the local judge's verdicts (hidden, on the plan)")
    h = sub.add_parser("check-heldout")
    h.add_argument("--root")
    t = sub.add_parser("touched")
    t.add_argument("files", nargs="+")
    a = ap.parse_args(argv)
    if a.cmd == "touched":
        print("\n".join(touched(a.files)))
        return 0
    second = None
    if getattr(a, "claude", False):
        from helm import Helm
        second = helm_judge(Helm(lambda: {"on": True}))
    loop = Loop(a.root, http_judge(a.judge_url) if getattr(a, "judge_url", None) else None, second=second)
    if a.cmd == "check-heldout":
        leaks = loop.heldout_leaks()
        print(json.dumps({"heldout": len(loop.held()), "training": len(loop.training()), "leaks": leaks}))
        return 1 if leaks else 0
    cases = read_lines(a.cases) + [c for c in loop.regression()]
    seen, uniq = set(), []
    for c in cases:
        if c.get("id") not in seen:
            seen.add(c.get("id"))
            uniq.append(c)
    s = loop.run(uniq, read_lines(a.results))
    print(json.dumps({k: s[k] for k in ("run", "cases", "answered", "areas", "top_causes", "new_tests", "judge_check", "judge_blocked", "training", "heldout", "heldout_leaks")}))
    print(str(loop.root / "reports" / (s["run"] + ".md")), file=sys.stderr)
    return 1 if s["heldout_leaks"] else 0


if __name__ == "__main__":
    sys.exit(main())
