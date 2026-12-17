"""Research trial: does trafilatura (plus ranking) make phone research leaner? (cfg Dec 16 23:34Z, speed research
Part 2 item 10.)

Same questions, one phone, three arms:
  none          no web: the phone answers from what it knows
  plain         webgate /evidence with today's cleaned page text (trafilatura switched off for this arm)
  trafilatura   webgate /evidence with trafilatura's extract() (needs `pip install trafilatura`, cfg's yes 23:06Z)

For each answer it records tokens read (prompt_n), time (web + prompt + writing), right or wrong against a key,
and whether it cited a source [n]. The questions are general facts with stable answers: nothing personal goes to
the phone, and the phone only gets webgate's marked public text.

Runs on the laptop, in-process with webgate.py (its fetch and URL rules apply; no phone ever connects out). Takes
heavy.lock one question at a time (about a minute each) and waits while someone else holds it. Run it only when no batch or quick check is running.

  py research_trial.py --phone P7 [--arms none,plain,trafilatura] [--cases cases.jsonl] [--webgate-dir DIR]
Writes D:\\Geeg\\trials\\research-<time>.json and prints the summary table.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
GEEG_ROOT = Path(os.environ.get("GEEG_ROOT", r"C:\Geeg"))
OUT_ROOT = Path(os.environ.get("GEEG_TRIALS", r"D:\Geeg\trials"))
ARMS = ("none", "plain", "trafilatura")

# general questions with stable answers; "any" = a right answer contains one of these (case-insensitive)
CASES = [
    {"q": "Which HTTP status code means Too Many Requests?", "any": ["429"]},
    {"q": "What is the default TCP port of PostgreSQL?", "any": ["5432"]},
    {"q": "In which Python version was the match statement (structural pattern matching) added?", "any": ["3.10"]},
    {"q": "What maximum line length does PEP 8 recommend for code?", "any": ["79"]},
    {"q": "In what year was Rust 1.0 released?", "any": ["2015"]},
    {"q": "Which chemical element has atomic number 26?", "any": ["iron", "fe"]},
    {"q": "In what year was the Hubble Space Telescope launched?", "any": ["1990"]},
    {"q": "Who created the Linux kernel?", "any": ["torvalds"]},
    {"q": "What does the SQLite VACUUM command do?", "any": ["rebuild", "repack", "reclaim", "free space", "unused space"]},
    {"q": "What is the default port of the Redis server?", "any": ["6379"]},
    {"q": "Which Python standard library module provides the lru_cache decorator?", "any": ["functools"]},
    {"q": "What year was the first version of the Git version control system released?", "any": ["2005"]},
]

SYSTEM = "You answer questions briefly. One short sentence."
CITE = re.compile(r"\[\d+\]")


def grade(answer: str, any_of: list[str]) -> bool:
    a = answer.lower()
    return any(re.search(r"(?<![a-z0-9])" + re.escape(k.lower()) + r"(?![a-z0-9])", a) for k in any_of)


def messages(arm: str, q: str, ev: dict | None) -> list[dict]:
    if arm == "none" or not ev:
        return [{"role": "system", "content": SYSTEM}, {"role": "user", "content": q}]
    # stable part first (system line), evidence and question after, so the phone's prompt cache keeps the prefix
    return [{"role": "system", "content": SYSTEM + " " + ev["shape"]},
            {"role": "user", "content": f"Evidence:\n{ev['text']}\n\nQuestion: {q}"}]


def ask_phone(url: str, token: str, msgs: list[dict], opener=urllib.request.urlopen) -> dict:
    body = {"messages": msgs, "max_tokens": 120, "temperature": 0, "cache_prompt": True,
            "chat_template_kwargs": {"enable_thinking": False}}
    req = urllib.request.Request(url.rstrip("/") + "/v1/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
    with opener(req, timeout=300) as r:
        got = json.loads(r.read())
    t = got.get("timings") or {}
    return {"answer": (got["choices"][0]["message"]["content"] or "").strip(),
            "prompt_n": int(t.get("prompt_n", 0)), "prompt_s": float(t.get("prompt_ms", 0)) / 1000,
            "gen_n": int(t.get("predicted_n", 0)), "gen_s": float(t.get("predicted_ms", 0)) / 1000}


def evidence_for(gate, wg, arm: str, q: str) -> tuple[dict | None, float, str]:
    """webgate /evidence for this arm, in-process. Returns (evidence, seconds, note)."""
    if arm == "none":
        return None, 0.0, ""
    real = wg.extract
    if arm == "plain":
        wg.extract = lambda body, cleaned: cleaned              # today's text, no trafilatura
    t0 = time.time()
    try:
        job = "trial-" + os.urandom(8).hex()
        gate.lease({"job": job, "phone": "*", "nonce": os.urandom(16).hex(), "deadline": time.time() + 600,
                    "lane": "practice", "question": q})
        ev = gate.evidence("*", job, q)
        return ev, time.time() - t0, ""
    except Exception as e:  # noqa: BLE001  a refused or failed search is a result, not a crash
        return None, time.time() - t0, f"web failed: {str(e)[:120]}"
    finally:
        wg.extract = real


def summary(rows: list[dict]) -> list[dict]:
    out = []
    for arm in ARMS:
        r = [x for x in rows if x["arm"] == arm and not x.get("skipped")]
        if not r:
            continue
        total = [x["web_s"] + x["prompt_s"] + x["gen_s"] for x in r]
        out.append({"arm": arm, "jobs": len(r), "right": sum(x["right"] for x in r),
                    "cited": sum(x["cited"] for x in r), "not_in_sources": sum(x["not_in_sources"] for x in r),
                    "tokens_read_mean": round(statistics.mean(x["prompt_n"] for x in r)),
                    "evidence_chars_mean": round(statistics.mean(x["evidence_chars"] for x in r)),
                    "seconds_mean": round(statistics.mean(total), 1),
                    "web_s_mean": round(statistics.mean(x["web_s"] for x in r), 1),
                    "prompt_s_mean": round(statistics.mean(x["prompt_s"] for x in r), 1),
                    "gen_s_mean": round(statistics.mean(x["gen_s"] for x in r), 1)})
    return out


def run(phone_url: str, token: str, gate, wg, cases: list[dict], arms: list[str], ask=ask_phone,
        has_trafilatura: bool = True, log=print, hold=None) -> list[dict]:
    """hold(what) -> a context manager around each question's arms (heavy.lock about a minute at a time)."""
    import contextlib
    hold = hold or (lambda what: contextlib.nullcontext())
    rows = []
    for c in cases:
        with hold(c["q"][:40]):
            rows += one_case(phone_url, token, gate, wg, c, arms, ask, has_trafilatura, log)
    return rows


def one_case(phone_url, token, gate, wg, c, arms, ask, has_trafilatura, log) -> list[dict]:
    rows = []
    for arm in arms:
        if arm == "trafilatura" and not has_trafilatura:
            rows.append({"q": c["q"], "arm": arm, "skipped": "trafilatura not installed"})
            continue
        ev, web_s, note = evidence_for(gate, wg, arm, c["q"])
        r = ask(phone_url, token, messages(arm, c["q"], ev))
        row = {"q": c["q"], "arm": arm, "web_s": round(web_s, 2), "note": note,
               "evidence_chars": (ev or {}).get("chars", 0), "sources": len((ev or {}).get("sources", [])),
               **r, "right": grade(r["answer"], c["any"]), "cited": bool(CITE.search(r["answer"])),
               "not_in_sources": "not in the sources" in r["answer"].lower()}
        rows.append(row)
        log(f"{arm:12} {'right' if row['right'] else 'wrong':5} {row['prompt_n']:5} tok  "
            f"{web_s + r['prompt_s'] + r['gen_s']:6.1f} s  {c['q'][:50]}")
    return rows


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--phone", default="P7")
    ap.add_argument("--arms", default=",".join(ARMS))
    ap.add_argument("--cases")
    ap.add_argument("--webgate-dir", default=str(HERE))
    a = ap.parse_args(argv)
    sys.path.insert(0, a.webgate_dir)
    import heavy
    import webgate as wg
    try:
        import mind
        embed = mind.http_embed(os.environ.get("GEEG_EMBED_URL") or "http://127.0.0.1:8092")
    except Exception:  # noqa: BLE001  ranking by words then
        embed = None
    try:
        import trafilatura  # noqa: F401
        has_t = True
    except ImportError:
        has_t = False
    cases = [json.loads(l) for l in Path(a.cases).read_text().splitlines() if l.strip()] if a.cases else CASES
    ident = json.loads((GEEG_ROOT / "workers" / a.phone / "worker.json").read_text())
    url = f"http://127.0.0.1:{18090 + int(a.phone[1:])}"
    import contextlib

    @contextlib.contextmanager
    def hold(what):
        while not heavy.take(f"research trial on {a.phone}: {what}", who="speed thread research_trial"):
            print("waiting for heavy.lock:", heavy.holder())
            time.sleep(30)
        try:
            yield
        finally:
            heavy.release(who="speed thread research_trial")

    rows = run(url, ident["token"], wg.Gate(embed=embed), wg, cases, a.arms.split(","), has_trafilatura=has_t,
               hold=hold)
    table = summary(rows)
    OUT_ROOT.mkdir(parents=True, exist_ok=True)
    out = OUT_ROOT / f"research-{time.strftime('%Y%m%d-%H%M%S')}.json"
    out.write_text(json.dumps({"phone": a.phone, "embed": bool(embed), "trafilatura": has_t, "summary": table,
                               "rows": rows}, indent=2) + "\n")
    for s in table:
        print(json.dumps(s))
    print("saved", out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
