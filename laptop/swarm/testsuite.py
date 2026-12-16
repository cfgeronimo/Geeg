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


CHECK_KEYS = ("all", "any", "re", "words", "json")


def clean_test(t: dict) -> dict:
    """A test cfg writes in Geeg Desktop: prompt, max tokens, and at least one check."""
    p = str(t.get("p") or t.get("prompt") or "").strip()
    if not p:
        raise ValueError("write the prompt")
    out = {"p": p[:4000], "t": max(8, min(4096, int(t.get("t") or t.get("max_tokens") or 256)))}
    for k in ("all", "any"):
        v = t.get(k)
        if isinstance(v, str):
            v = [x.strip() for x in v.split(",")]
        if v:
            out[k] = [str(x) for x in v if str(x).strip()][:20]
    if t.get("re"):
        re.compile(str(t["re"]))
        out["re"] = str(t["re"])
    if t.get("words"):
        out["words"] = int(t["words"])
    if t.get("json"):
        out["json"] = True
    if not any(k in out for k in CHECK_KEYS):
        raise ValueError("add a check: words that must appear, a pattern, a word limit or JSON")
    return out


class TestRunner:
    def __init__(self, store, learner, exps):
        self.store, self.learner, self.exps = store, learner, exps
        self.lock = store.lock
        with self.lock:
            store.db.executescript("""
CREATE TABLE IF NOT EXISTS test_runs (id INTEGER PRIMARY KEY AUTOINCREMENT, exp_id INTEGER, kind TEXT, worker TEXT,
  model TEXT, started REAL, finished REAL, state TEXT, tasks TEXT, passed INTEGER, total INTEGER, tg_tps REAL,
  results TEXT, error TEXT);
CREATE TABLE IF NOT EXISTS custom_tests (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, test TEXT NOT NULL,
  created REAL);
""")
            cols = {r[1] for r in store.db.execute("PRAGMA table_info(test_runs)")}
            if "suite" not in cols:
                store.db.execute("ALTER TABLE test_runs ADD COLUMN suite TEXT")

    # ---------- cfg's own tests ----------
    def custom(self, kind: str | None = None) -> list[dict]:
        with self.lock:
            rows = (self.store.db.execute("SELECT * FROM custom_tests WHERE kind=? ORDER BY id", (kind,)) if kind
                    else self.store.db.execute("SELECT * FROM custom_tests ORDER BY kind, id")).fetchall()
        return [dict(id=r["id"], kind=r["kind"], custom=True, **json.loads(r["test"])) for r in rows]

    def add_custom(self, kind: str, test: dict) -> dict:
        t = clean_test(test)
        with self.lock:
            tid = self.store.db.execute("INSERT INTO custom_tests(kind, test, created) VALUES(?,?,?)",
                                        (kind, json.dumps(t), time.time())).lastrowid
        return dict(id=tid, kind=kind, custom=True, **t)

    def delete_custom(self, tid: int) -> bool:
        with self.lock:
            return self.store.db.execute("DELETE FROM custom_tests WHERE id=?", (tid,)).rowcount == 1

    def suite(self, kind: str) -> list[dict]:
        return list(SUITES.get(kind, [])) + [{k: v for k, v in t.items() if k not in ("id", "kind", "custom")}
                                              for t in self.custom(kind)]

    def suites(self) -> dict:
        kinds = set(SUITES) | {t["kind"] for t in self.custom()}
        return {k: {"built_in": [dict(t) for t in SUITES.get(k, [])], "custom": self.custom(k)} for k in sorted(kinds)}

    def quick(self, kind: str, wid: str) -> dict:
        """Test whatever model a worker runs now, for one kind: makes the trial if it is new."""
        w = self.worker(wid)
        if not w or not w.get("model"):
            raise ValueError(f"{wid} has no model loaded")
        e = self.exps.add(kind, model_key(w["model"]), None, "added by a quick test")
        return self.start(e["id"], wid)

    def compare(self, prompt: str, workers: list[str], max_tokens: int = 400, thinking: bool = False) -> list[dict]:
        """The same prompt on several workers at once, for a side-by-side look. Not graded."""
        if not prompt.strip():
            raise ValueError("write a prompt")
        out = []
        for wid in workers[:9]:
            if not self.worker(wid):
                continue
            tid = self.store.add_task({"prompt": prompt, "kind": "chat", "max_tokens": max_tokens, "test_run": True,
                                       "thinking": thinking}, want_worker=wid, max_attempts=1)
            out.append({"worker": wid, "task": tid})
        return out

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
            raise ValueError(f"no tests for {e['kind']} yet; add one under Testing")
        tids = [self.store.add_task({"prompt": t["p"], "kind": e["kind"], "max_tokens": t["t"], "test_run": True},
                                    want_worker=wid, max_attempts=1) for t in suite]
        with self.lock:
            rid = self.store.db.execute(
                "INSERT INTO test_runs(exp_id, kind, worker, model, started, state, tasks, total, suite) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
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
        d["suite"] = json.loads(d["suite"]) if d.get("suite") else None
        if d["state"] == "running":
            done = sum(1 for t in d["tasks"] if (self.store.get(t) or {}).get("state") in ("completed", "failed", "cancelled"))
            d["progress"] = f"{done}/{len(d['tasks'])}"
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
            suite = run["suite"] or SUITES[run["kind"]]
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
                results.append({"prompt": test["p"][:300], "ok": ok, "answer": text[:1500], "state": t["state"],
                                "check": {k: test[k] for k in CHECK_KEYS if k in test}})
            passed = sum(r["ok"] for r in results)
            with self.lock:
                self.store.db.execute(
                    "UPDATE test_runs SET state='done', finished=?, passed=?, tg_tps=?, results=? WHERE id=?",
                    (time.time(), passed, sum(speeds) / len(speeds) if speeds else None, json.dumps(results), rid))
            self.exps.evaluate(run["kind"])
