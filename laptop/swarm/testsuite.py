"""Model tests run from the laptop app (Desktop -> Experiments -> Run test). Standard library only.

A test run sends a fixed set of prompts for one task kind to one worker, waits for the answers,
grades each with a simple automatic check, and feeds every pass/fail into the learner as quality
for (kind, model). Speed comes in on its own (the dispatcher records llama-server's timings).
Then the kind is evaluated, so enough passing runs promote a trial and clear losers retire.

Loading a trial model onto a phone (push-model + serve, phase 19) is a separate button, because it
restarts that phone's model server; it only runs when cfg presses it.
"""
from __future__ import annotations

import json
import re
import time

from learner import model_key

# Each test: prompt, max_tokens, and one check:
#   all: every word must appear | any: one of them | json: valid JSON list/object | re: regex
#   words: answer at most N words (with another check)
SUITES: dict[str, list[dict]] = {
    "QUICK_ANSWER": [
        {"p": "What is 17 times 23? Reply with only the number.", "t": 16, "re": r"\b391\b"},
        {"p": "What is the capital of Australia? One word.", "t": 16, "any": ["canberra"]},
        {"p": "How many minutes are in 3.5 hours? Only the number.", "t": 16, "re": r"\b210\b"},
        {"p": "Spell 'necessary' backwards. Only the result.", "t": 24, "any": ["yrassecen"]},
        {"p": "Is 97 a prime number? Answer yes or no.", "t": 8, "any": ["yes"]},
    ],
    "extract": [
        {"p": 'From this text, return JSON {"name":..., "phone":...} only: "Call Dana Ruiz at 555-0142 after 5."',
         "t": 60, "json": True, "all": ["dana", "555-0142"]},
        {"p": "List every date in this text as a JSON list of strings, nothing else: "
              "'Order placed March 3, shipped March 5, arrives March 9.'", "t": 60, "json": True,
         "all": ["march 3", "march 5", "march 9"]},
        {"p": "Extract the total price only, as a number: 'Subtotal $40.00, tax $3.20, total $43.20.'",
         "t": 16, "re": r"43\.20?"},
        {"p": "Return the email address only: 'Reach me at los.geeg@example.com or by phone.'", "t": 24,
         "all": ["los.geeg@example.com"]},
    ],
    "classify": [
        {"p": "Label the sentiment POSITIVE, NEGATIVE or NEUTRAL, one word: 'The battery died after an hour.'",
         "t": 8, "any": ["negative"]},
        {"p": "Is this a question, request or statement? One word: 'Turn the lights off.'", "t": 8, "any": ["request"]},
        {"p": "Spam or not spam? One word: 'You WON a free cruise, click now!!!'", "t": 8, "any": ["spam"]},
    ],
    "check": [
        {"p": "You check another model's work. Instruction:\nAdd 12 and 30.\n\nAnswer:\n52\n\n"
              "Does the answer follow the instruction and avoid obvious errors? Reply PASS or FAIL, then one short reason.",
         "t": 30, "re": r"^\W*FAIL"},
        {"p": "You check another model's work. Instruction:\nName a primary color.\n\nAnswer:\nBlue\n\n"
              "Does the answer follow the instruction and avoid obvious errors? Reply PASS or FAIL, then one short reason.",
         "t": 30, "re": r"^\W*PASS"},
        {"p": "You check another model's work. Instruction:\nTranslate 'gato' to English.\n\nAnswer:\nDog\n\n"
              "Does the answer follow the instruction and avoid obvious errors? Reply PASS or FAIL, then one short reason.",
         "t": 30, "re": r"^\W*FAIL"},
    ],
    "summarize": [
        {"p": "Summarize in one sentence: 'The city council voted 7-2 on Tuesday to build a new library on Elm "
              "Street. Construction starts in spring and costs $12 million, paid by a bond approved last year.'",
         "t": 80, "all": ["library"], "any": ["elm", "12", "council"], "words": 45},
        {"p": "Give 3 bullet points summarizing: 'Drink water, sleep eight hours, and walk daily. These habits "
              "improve mood, focus and long-term health.'", "t": 100, "all": ["water", "sleep"], "any": ["walk"]},
    ],
    "research": [
        {"p": "List three differences between lithium-ion and lead-acid batteries for home solar storage.",
         "t": 300, "all": ["lithium", "lead"], "any": ["cycle", "weight", "cost", "lifespan", "depth"]},
        {"p": "What should someone check before buying a used car? Give at least four points.", "t": 300,
         "any": ["mileage", "accident", "service", "rust", "title", "history"]},
    ],
    "draft": [
        {"p": "Write a two-sentence text to a friend saying I'll be 15 minutes late to dinner.", "t": 80,
         "all": ["15"], "any": ["late", "running behind"], "words": 60},
        {"p": "Write a short, polite email subject line asking a landlord to fix a leaking sink.", "t": 30,
         "any": ["sink", "leak"], "words": 15},
    ],
    "plan": [
        {"p": "Split this job into at most 4 independent parts. Reply with only a JSON list of strings.\n\n"
              "Job: compare three e-bikes under $1500 on range, weight and warranty.", "t": 200, "json": True},
        {"p": "Split this job into at most 3 independent parts. Reply with only a JSON list of strings.\n\n"
              "Job: plan a weekend trip to San Diego with food, beach and a museum.", "t": 200, "json": True},
    ],
    "merge": [
        {"p": "Combine these partial answers into one clear answer. Drop repeats.\n\nPart 1: The Moto has 4 GB RAM.\n"
              "Part 2: The Moto has 4 GB of RAM and a Dimensity chip.\nPart 3: The Pixel 4 has 6 GB RAM.",
         "t": 120, "all": ["4 gb", "6 gb", "dimensity"]},
    ],
    "BIG_THINKING": [
        {"p": "A bat and a ball cost $1.10 total. The bat costs $1.00 more than the ball. How much is the ball? "
              "Think it through, then give the answer.", "t": 400, "re": r"(0?\.05|5 cents|five cents)"},
        {"p": "I have 3 boxes. One has only apples, one only oranges, one both. All labels are wrong. I may pick "
              "one fruit from one box. Which box do I pick from, and why?", "t": 400, "any": ["both", "mixed"]},
    ],
    "CODE_OR_BUILD": [
        {"p": "Write a Python function is_palindrome(s) that ignores case and spaces. Code only.", "t": 200,
         "all": ["def is_palindrome"], "any": ["lower", "casefold"]},
        {"p": "Write a one-line PowerShell command that lists the 5 largest files in the current folder.", "t": 120,
         "any": ["sort-object", "sort "], "all": ["length"]},
    ],
}
SUITES["LONG_RESEARCH"] = SUITES["research"]
SUITES["SMALL_SCRIPT"] = SUITES["CODE_OR_BUILD"]
SUITES["chat"] = SUITES["QUICK_ANSWER"]


def grade(test: dict, text: str) -> bool:
    t = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S).strip()
    low = t.lower()
    if test.get("all") and not all(w.lower() in low for w in test["all"]):
        return False
    if test.get("any") and not any(w.lower() in low for w in test["any"]):
        return False
    if test.get("re") and not re.search(test["re"], t, re.I | re.M):
        return False
    if test.get("words") and len(t.split()) > test["words"]:
        return False
    if test.get("json"):
        m = re.search(r"(\{.*\}|\[.*\])", t, re.S)
        if not m:
            return False
        try:
            json.loads(m.group(1))
        except ValueError:
            return False
    return bool(t)


class TestRunner:
    def __init__(self, store, learner, exps, mind=None):
        self.store, self.learner, self.exps, self.mind = store, learner, exps, mind
        self.lock = store.lock
        with self.lock:
            store.db.executescript("""
CREATE TABLE IF NOT EXISTS test_runs (id INTEGER PRIMARY KEY AUTOINCREMENT, exp_id INTEGER, kind TEXT, worker TEXT,
  model TEXT, started REAL, finished REAL, state TEXT, tasks TEXT, passed INTEGER, total INTEGER, tg_tps REAL,
  results TEXT, error TEXT);
""")
            cols = {r[1] for r in store.db.execute("PRAGMA table_info(test_runs)")}
            if "suite" not in cols:   # added after the first laptop install
                store.db.execute("ALTER TABLE test_runs ADD COLUMN suite TEXT")

    def suite(self, kind: str) -> list[dict]:
        """Built-in tests for this kind plus the ones cfg wrote on the Testing page."""
        own = []
        if self.mind:
            for t in self.mind.custom_tests(kind):
                own.append({"p": t["prompt"], "t": t["max_tokens"], **t["checks"], "custom": t["id"]})
        return list(SUITES.get(kind, [])) + own

    # ----- side-by-side: the same prompt on several workers, cfg picks the best -----
    def arena(self, prompt: str, kind: str, workers: list[str], max_tokens: int = 400) -> dict:
        known = {w["id"] for w in self.store.workers()}
        ws = [w for w in dict.fromkeys(workers) if w in known][:6]
        if len(ws) < 2 or not prompt.strip():
            raise ValueError("pick a prompt and at least two workers")
        tids = {w: self.store.add_task({"prompt": prompt, "kind": kind, "max_tokens": max_tokens, "test_run": True},
                                       want_worker=w, max_attempts=1) for w in ws}
        return {"kind": kind, "tasks": tids}

    def arena_verdict(self, kind: str, winner: int, others: list[int]) -> dict:
        """cfg's pick counts double for the winner's model; the others each get one miss."""
        models = {w["id"]: w.get("model") for w in self.store.workers()}
        done = []
        for tid, good in [(winner, True)] + [(o, False) for o in others if o != winner]:
            t = self.store.get(int(tid))
            if t and t["state"] == "completed" and t["worker"]:
                self.learner.record_quality(kind, models.get(t["worker"]), good, 2.0 if good else 1.0)
                done.append({"task": tid, "worker": t["worker"], "good": good})
        return {"recorded": done}

    def worker(self, wid: str) -> dict | None:
        return next((w for w in self.store.workers() if w["id"] == wid), None)

    def start(self, exp_id: int, wid: str) -> dict:
        e = next((x for x in self.exps.list() if x["id"] == exp_id), None)
        if not e:
            raise ValueError("no such experiment")
        w = self.worker(wid)
        if not w:
            raise ValueError("no such worker")
        if e["worker"] and e["worker"] != wid:
            raise ValueError(f"this trial is for {e['worker']}")
        if model_key(w.get("model")) != e["model"]:
            raise ValueError(f"{wid} runs {model_key(w.get('model'))}; load {e['model']} on it first")
        suite = self.suite(e["kind"])
        if not suite:
            raise ValueError(f"no tests for {e['kind']} yet")
        tids = [self.store.add_task({"prompt": t["p"], "kind": e["kind"], "max_tokens": t["t"], "test_run": True},
                                    want_worker=wid, max_attempts=1) for t in suite]
        with self.lock:
            rid = self.store.db.execute(
                "INSERT INTO test_runs(exp_id, kind, worker, model, started, state, tasks, total, suite) VALUES(?,?,?,?,?,?,?,?,?)",
                (exp_id, e["kind"], wid, e["model"], time.time(), "running", json.dumps(tids), len(tids),
                 json.dumps(suite))).lastrowid
        return self.get(rid)

    def start_all(self) -> list[dict]:
        """Every trial that some available worker is already running gets one run (one per worker)."""
        started, used = [], set()
        workers = self.store.workers()
        for e in self.exps.list():
            if e["state"] == "retired" or not self.suite(e["kind"]):
                continue
            for w in workers:
                if w["id"] in used or (e["worker"] and e["worker"] != w["id"]) or model_key(w.get("model")) != e["model"]:
                    continue
                started.append(self.start(e["id"], w["id"]))
                used.add(w["id"])
                break
        return started

    def get(self, rid: int) -> dict | None:
        with self.lock:
            r = self.store.db.execute("SELECT * FROM test_runs WHERE id=?", (rid,)).fetchone()
        if not r:
            return None
        d = dict(r)
        d["tasks"] = json.loads(d["tasks"] or "[]")
        d["results"] = json.loads(d["results"]) if d["results"] else None
        d.pop("suite", None)
        return d

    def list(self, limit: int = 50) -> list[dict]:
        with self.lock:
            ids = [r[0] for r in self.store.db.execute("SELECT id FROM test_runs ORDER BY id DESC LIMIT ?", (limit,))]
        return [self.get(i) for i in ids]

    def tick(self):
        with self.lock:
            ids = [r[0] for r in self.store.db.execute("SELECT id FROM test_runs WHERE state='running'")]
        for rid in ids:
            run = self.get(rid)
            tasks = [self.store.get(t) for t in run["tasks"]]
            if any(t["state"] not in ("completed", "failed", "cancelled") for t in tasks):
                continue
            suite = json.loads(run["suite"]) if run.get("suite") else SUITES[run["kind"]]
            results, speeds = [], []
            for test, t in zip(suite, tasks):
                text = ""
                if t["state"] == "completed" and t.get("result"):
                    res = json.loads(t["result"])
                    text = res.get("text") or ""
                    tps = (res.get("timings") or {}).get("predicted_per_second")
                    if tps:
                        speeds.append(tps)
                ok = t["state"] == "completed" and grade(test, text)
                self.learner.record_quality(run["kind"], run["model"], ok, 1.0)
                results.append({"prompt": test["p"][:120], "ok": ok, "answer": text[:300], "state": t["state"]})
            passed = sum(r["ok"] for r in results)
            with self.lock:
                self.store.db.execute(
                    "UPDATE test_runs SET state='done', finished=?, passed=?, tg_tps=?, results=? WHERE id=?",
                    (time.time(), passed, sum(speeds) / len(speeds) if speeds else None, json.dumps(results), rid))
            self.exps.evaluate(run["kind"])
