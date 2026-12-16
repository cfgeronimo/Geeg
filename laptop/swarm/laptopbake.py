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


def lock_free(path: Path = Path(r"C:\Geeg\heavy.lock"), wait: Path = Path(r"C:\Geeg\heavy.wait")) -> bool:
    now = time.time()
    try:
        if path.exists() and now - json.loads(path.read_text()).get("at", path.stat().st_mtime) < 45 * 60:
            return False
    except (ValueError, OSError):
        if path.exists() and now - path.stat().st_mtime < 45 * 60:
            return False
    return not (wait.exists() and now - wait.stat().st_mtime < 15 * 60)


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
    return body["text"], body.get("model"), None


def run(run_id: str, cases: list[dict], post, get, token: str, url: str, root: Path = ef.ROOT, sh=ef._sh,
        push: bool = True, sleep=time.sleep, free=lock_free, log=print, test_phone=None) -> dict:
    import evalbrain
    import privacy
    rows, busy, stopped = [], 0, None
    for i, c in enumerate(cases):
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
        t = time.time()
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
        rows.append({"case": c["id"], "trial": 1, "phone": "L1", "answer": text or None, "ms": int(secs * 1000),
                     "fixed": fixed, "cause": cause or None, "error": err,
                     "model": (model or DEFAULT_MODEL).removesuffix(".gguf"), "device": DEVICE})
        log(f"L1 {c['id']}: {fixed} {round(secs, 1)} s")
        if i < len(cases) - 1:
            sleep(REST_S)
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
