"""Bake-off candidate (e): the laptop's own model, only through the laptop app's gated queue (POST /handoff, worker L1).

    py laptopbake.py run [--run 20261216-bake-L1]

A 50-case slice: the first 10 single-turn dev cases of each area in bank order (memory-recall and "tests" cases
skipped). One request at a time, thinking off, max 300 tokens, a 60 s rest between requests. Right before every
request the heavy lock is checked: another holder or a fresh waiter means wait (the app's L1 queue takes the lock
itself for the answer, so this program must not hold it while a request runs). Three "busy" answers in a row, or
anything else odd from the laptop, stops the run. Never the model's own port.
"""
from __future__ import annotations

import json
import statistics
import sys
import time
import urllib.parse
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import evalfarm as ef  # noqa: E402
import workerbake as wb  # noqa: E402

DEVICE = "Laptop GTX 1660 Ti"
DEFAULT_MODEL = "Huihui-Qwen3.5-9B-abliterated.Q4_K_M"
REST_S = 60
WAIT_LIMIT_S = 600
LOCK_WAIT_S = 1800


def slice50(cases: list[dict]) -> list[dict]:
    out, n = [], {}
    for c in wb.single_turn(cases, ("dev",)):
        if c.get("tests"):
            continue
        a = c.get("area") or "chat"
        if n.get(a, 0) < 10:
            n[a] = n.get(a, 0) + 1
            out.append(c)
    return out


def lock_free() -> bool:
    """Nobody holds heavy.lock (same rule as the laptop app: dead holders and pre-boot locks are free) and nobody
    else is waiting for it."""
    import heavylock
    return not heavylock.held() and not heavylock.others_waiting("swarm-thread")


def ask(text: str, post, get, token, url: str, clock=time.time) -> tuple[str | None, str | None, str | None]:
    """-> (answer, model, problem); problem "busy" for a refused or busy laptop."""
    code, body = post(url, {"text": text, "worker": "L1", "kind": "QUICK_ANSWER", "max_tokens": 300,
                            "thinking": False, "source": "evalloop"}, token)
    if code in (429, 503):
        return None, None, "busy"
    if code not in (200, 201) or not body.get("id"):
        return None, None, f"handoff {code}"
    hid, state, t0 = str(body["id"]), str(body.get("state") or ""), clock()
    while not body.get("final"):
        if clock() - t0 > WAIT_LIMIT_S:
            return None, None, "no answer in 10 min"
        code, got = get(f"{url}/{urllib.parse.quote(hid)}?" + urllib.parse.urlencode({"since": state, "wait": 25}),
                        token)
        if code != 200:
            return None, None, f"handoff {code}"
        body, state = got, str(got.get("state") or state)
    err = str(body.get("error") or "")
    if "busy" in err.lower():
        return None, None, "busy"
    if err or not body.get("text"):
        return None, None, err[:80] or "no answer"
    ask.usage = body.get("usage") or {}  # token counts of this answer, when the reply has them
    return body["text"], body.get("model"), None


ask.usage = {}


def run(run_id: str, cases: list[dict], post, get, token: str, url: str, root: Path = ef.ROOT, sh=ef._sh,
        push: bool = True, sleep=time.sleep, free=lock_free, log=print, test_phone=None, feed=None) -> dict:
    import evalbrain
    import privacy
    from feed import NoFeed, steer
    feed = feed or NoFeed()
    rows, busy, stopped = [], 0, None
    feed.line("L1", "start", run=run_id, of=len(cases), model=DEFAULT_MODEL)
    skips: set = set()
    for i, c in enumerate(cases):
        s = steer(feed, "L1", c["id"], run_id, skips)
        if s == "stop":
            stopped = "stopped by cfg"
            break
        if s == "skip":
            feed.line("L1", "answer", run=run_id, case=c["id"], ok=False, n=i + 1, of=len(cases), text="skipped by cfg")
            continue
        waited = 0
        while not free():
            if waited >= LOCK_WAIT_S:
                stopped = "the heavy lock stayed taken for 30 min"
                break
            sleep(30)
            waited += 30
        if stopped:
            break
        if privacy.screen(c["say"]):
            continue
        feed.line("L1", "case", run=run_id, case=c["id"], text=c["say"])
        t = time.time()
        ask.usage = {}
        got, model, problem = ask(c["say"], post, get, token, url)
        secs = time.time() - t
        if problem == "busy":
            busy += 1
            if busy >= 3:
                stopped = "the laptop answered busy three times in a row"
                break
        else:
            busy = 0
            if problem and problem.startswith("handoff 5"):
                stopped = f"the laptop app answered {problem}"
                break
        text, err = got or "", problem
        try:
            privacy.gate(text, "evalloop results")
        except privacy.Refused:
            text, err = "", "privacy gate"
        tests_ok = test_phone(c, text) if c.get("tests") and test_phone else None
        fixed, cause = evalbrain.fixed(c, text, tests_ok)
        use = (getattr(ask, "usage", None) or {}) if got else {}
        import swarmtokens
        swarmtokens.call("L1", "bake", c["id"], usage=use, seconds=secs, model=model, run=run_id)
        rows.append({"case": c["id"], "trial": 1, "phone": "L1", "answer": text or None, "ms": int(secs * 1000),
                     "fixed": fixed, "cause": cause or None, "error": err,
                     "model": (model or DEFAULT_MODEL).removesuffix(".gguf"), "device": DEVICE,
                     **{k: int(use[k]) for k in ("prompt_tokens", "completion_tokens") if use.get(k) is not None}})
        log(f"L1 {c['id']}: {fixed} {round(secs, 1)} s")
        feed.line("L1", "answer", run=run_id, case=c["id"], text=text or err or "", ok=fixed == "pass",
                  ms=int(secs * 1000), n=i + 1, of=len(cases), model=model)
        if i < len(cases) - 1:
            sleep(REST_S)
    if stopped:
        feed.line("L1", "error", run=run_id, text=stopped)
    feed.done("L1", run=run_id, n=len(rows), of=len(cases))
    ef.write_results(run_id, rows, root)
    sh([sys.executable, "evalbrain.py", "packet", "--run", run_id], HERE)
    if push:
        repo = root.parent
        sh(["git", "add", f"evalloop/runs/{run_id}"], repo)
        sh(["git", "commit", "-q", "-m", f"Eval loop bake-off {run_id} (laptop model through /handoff)"], repo)
        sh(["git", "push", "-q"], repo)
    ms = [r["ms"] for r in rows if not r["error"]]
    return {"run": run_id, "phone": "L1", "model": rows[0]["model"] if rows else DEFAULT_MODEL,
            "answered": len(ms), "median_s": round(statistics.median(ms) / 1000, 1) if ms else None,
            "pass": sum(r["fixed"] == "pass" for r in rows), "fail": sum(r["fixed"] == "fail" for r in rows),
            "open": sum(r["fixed"] == "open" for r in rows), "stopped": stopped}


def main(argv: list[str]) -> int:
    import argparse
    import teacher
    a = argparse.ArgumentParser()
    a.add_argument("cmd", choices=("run",))
    a.add_argument("--run", default=time.strftime("%Y%m%d") + "-bake-L1")
    a.add_argument("--no-push", action="store_true")
    o = a.parse_args(argv)
    tok = teacher._helm_token()
    if not tok:
        print(json.dumps({"stopped": "no laptop app token"}))
        return 1
    out = run(o.run, slice50(ef.load_bank()), teacher._post, teacher._get, tok, teacher.HANDOFF_URL,
              push=not o.no_push)
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
