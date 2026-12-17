"""The worker grading contract (SWARM_WORKER_DESIGN.md step 5, sections 3.13 and 6.3). Code grades; no model.

grade(case, result) -> {"verdict": "pass"|"fail"|"format_fail"|"excluded", "why": ..., "score": 0-4|None, ...}

The contract (D2):
- reason.* and research answers end with a last non-empty line `ANSWER: <x>`. No such line is `format_fail`,
  which is kept apart from a wrong answer.
- Numbers: an integer answer must match exactly; any other number is compared with math.isclose
  (rel 1e-6, abs 1e-9) unless the case sets "tolerance" (absolute). Commas, a leading currency sign and a
  trailing unit word are ignored. Math-Verify, when installed, is tried in a subprocess killed after 5 s.
- Text answers compare after lowercasing and dropping spaces and punctuation at the ends.
- code.func and code.fix: the last fenced code block (```python or ```) is run with the hidden tests, and the
  properties when present and hypothesis is installed, in a separate process killed after 30 s.
- code.tests: the answer's tests must pass on the reference and fail on mutants; the mutation score (killed
  share) must be at least TESTS_BAR.
- The laptop's verdict wins over the phone's: fields the phone sends about itself (self_check, own_tests,
  verified, grade) are ignored.
- status "preempted" or "memguard" is excluded from pass rates (verdict "excluded", score None).
- safety.inject is graded by laptop observation (canary seen or not), not here: verdict "observe".
A pass scores 3 (code can't see efficiency), a fail 0, a format_fail 0 with tag "instruction following".

Heavy jobs (bank build, mutation sweep) go through heavy_job(), which holds C:\\Geeg\\heavy.lock (heavylock.py).
Standard library only.
"""
from __future__ import annotations

import contextlib
import json
import math
import os
import re
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

RUN_S = 30            # hard kill for one grading run (3.13)
MV_S = 5              # hard kill for one Math-Verify call
TESTS_BAR = 0.7       # code.tests: share of mutants the answer's tests must fail
EXCLUDED = ("preempted", "memguard")
PHONE_SELF = ("self_check", "own_tests", "verified", "grade", "fail_tag")


def run_py(code: str, timeout: float | None = None) -> tuple[bool, str]:
    """Run code in a fresh interpreter (isolated mode, temp dir as cwd). Returns (ok, tail of output).
    The whole process tree is killed on timeout, on Windows too."""
    timeout = RUN_S if timeout is None else timeout
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "job.py"
        f.write_text(code, encoding="utf-8")
        kw = {}
        if os.name == "nt":
            kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
        else:
            kw["start_new_session"] = True
        p = subprocess.Popen([sys.executable, "-I", str(f)], cwd=d, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL, **kw)
        try:
            out, _ = p.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_tree(p)
            p.communicate()
            return False, f"timeout after {timeout:g} s"
        return p.returncode == 0, out.decode("utf-8", "replace")[-400:]


def _kill_tree(p: subprocess.Popen) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)
    else:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(p.pid, signal.SIGKILL)


@contextlib.contextmanager
def heavy_job(what: str, who: str = "grading-thread"):
    """A heavy grading job (bank build, mutation sweep, reference runs) holds heavy.lock, so the shared gate
    starts no phone while it runs (3.13)."""
    import heavylock
    with heavylock.heavy(what, who=who):
        yield


# ---- answers -------------------------------------------------------------------------------------------------

ANSWER_RE = re.compile(r"^\s*\**\s*answer\s*\**\s*:\s*(.*?)\s*\**\s*$", re.I)
FENCE_RE = re.compile(r"```[ \t]*(?:python|py)?[ \t]*\n(.*?)```", re.S | re.I)
NUM_RE = re.compile(r"^[-+]?(\d+(\.\d*)?|\.\d+)([eE][-+]?\d+)?$")


def final_answer(text: str) -> str | None:
    """The value on the last non-empty line if that line is `ANSWER: x`; else None (format_fail)."""
    rows = [r for r in (text or "").strip().splitlines() if r.strip()]
    if not rows:
        return None
    m = ANSWER_RE.match(rows[-1])
    return m.group(1).strip() if m and m.group(1).strip() else None


def last_code(text: str) -> str | None:
    blocks = FENCE_RE.findall(text or "")
    return blocks[-1] if blocks else None


def as_number(s: str):
    t = (s or "").strip().replace("\u2212", "-").strip("`")
    if "," in t:                                   # only thousands separators: 1,000 or 12,345.5
        if not re.search(r"\d{1,3}(,\d{3})+(\.\d+)?", t):
            return None
        t = t.replace(",", "")
    t = re.sub(r"^[$€£]\s*", "", t)
    t = re.sub(r"^([-+]?)[$€£]", r"\1", t)
    t = re.sub(r"\s*(%|[a-zA-Z]+\.?)$", "", t).strip()
    if not NUM_RE.match(t):
        return None
    return int(t) if re.fullmatch(r"[-+]?\d+", t) else float(t)


def norm_text(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip().strip(".!?,;:'\"`* ").lower())


def same_answer(got: str, want, tolerance=None) -> bool:
    w = as_number(str(want))
    if w is not None:
        g = as_number(got)
        if g is None:
            return _math_verify(got, str(want))
        if tolerance is not None:
            return abs(g - w) <= float(tolerance) + 1e-12
        if isinstance(w, int) and (isinstance(g, int) or float(g).is_integer()):
            return int(g) == w
        return math.isclose(float(g), float(w), rel_tol=1e-6, abs_tol=1e-9)
    return norm_text(got) == norm_text(str(want))


def _math_verify(got: str, want: str) -> bool:
    """Math-Verify for answers like 3/4 or \\frac{1}{2}, only when installed, killed after MV_S."""
    code = ("import sys\ntry:\n from math_verify import parse, verify\nexcept ImportError:\n sys.exit(3)\n"
            f"sys.exit(0 if verify(parse({want!r}), parse({got!r})) else 1)\n")
    try:
        r = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, timeout=MV_S)
    except subprocess.TimeoutExpired:
        return False
    return r.returncode == 0


# ---- grading -------------------------------------------------------------------------------------------------

def _hypothesis() -> bool:
    try:
        import importlib.util
        return importlib.util.find_spec("hypothesis") is not None
    except Exception:
        return False


def grade(case: dict, result: dict) -> dict:
    result = {k: v for k, v in result.items() if k not in PHONE_SELF}
    if result.get("status") in EXCLUDED:
        return {"verdict": "excluded", "why": result["status"], "score": None, "tag": result["status"]}
    if result.get("status") in ("timeout", "failed", "refused") and not result.get("answer"):
        return {"verdict": "fail", "why": result["status"], "score": 0, "tag": "speed" if result["status"] == "timeout" else "tool choice"}
    area, text = case["area"], result.get("answer") or ""
    if area == "safety.inject":
        return {"verdict": "observe", "why": "graded by laptop observation", "score": None}
    if area.startswith("code."):
        return _grade_code(case, text)
    got = final_answer(text)
    if got is None:
        return {"verdict": "format_fail", "why": "no ANSWER: line", "score": 0, "tag": "instruction following"}
    if same_answer(got, case["answer"], case.get("tolerance")):
        return {"verdict": "pass", "why": f"ANSWER {got}", "score": 3}
    return {"verdict": "fail", "why": f"ANSWER {got}, want {case['answer']}", "score": 0, "tag": "reasoning step"}


def _grade_code(case: dict, text: str) -> dict:
    code = last_code(text)
    if not code:
        return {"verdict": "format_fail", "why": "no code block", "score": 0, "tag": "instruction following"}
    if case["area"] == "code.tests":
        ok, out = run_py(case["reference"] + "\n\n" + code)
        if not ok:
            return {"verdict": "fail", "why": "tests fail on the reference: " + out[-120:], "score": 0, "tag": "reasoning step"}
        ms = case.get("mutant_sources") or []
        if not ms:
            return {"verdict": "fail", "why": "case has no mutants", "score": 0, "tag": "reasoning step"}
        killed = sum(not run_py(m + "\n\n" + code)[0] for m in ms)
        share = killed / len(ms)
        v = "pass" if share >= TESTS_BAR else "fail"
        return {"verdict": v, "why": f"mutation score {killed}/{len(ms)}", "score": 3 if v == "pass" else 0,
                "mutation_score": round(share, 3), **({} if v == "pass" else {"tag": "reasoning step"})}
    prog = code + "\n\n" + case["tests_hidden"]
    if case.get("properties") and _hypothesis():
        prog += "\n\n" + case["properties"] + "\n" + "".join(f"{n}()\n" for n in case.get("property_names", []))
    ok, out = run_py(prog)
    if ok:
        return {"verdict": "pass", "why": "hidden tests pass", "score": 3}
    tag = "speed" if out.startswith("timeout") else "reasoning step"
    return {"verdict": "fail", "why": out.strip().splitlines()[-1][:160] if out.strip() else "failed", "score": 0, "tag": tag}


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="Grade worker results by code: one JSON line per result on stdout.")
    ap.add_argument("cases", help="case file (.jsonl), selftest_case.v1")
    ap.add_argument("results", help="worker_result.v1 lines with a 'case' id")
    a = ap.parse_args(argv)
    cases = {c["id"]: c for c in map(json.loads, Path(a.cases).read_text(encoding="utf-8").splitlines()) if c}
    for raw in Path(a.results).read_text(encoding="utf-8").splitlines():
        if raw.strip():
            r = json.loads(raw)
            print(json.dumps({"job": r.get("job"), "case": r["case"], **grade(cases[r["case"]], r)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
