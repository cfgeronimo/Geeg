"""Checks for cases written by the teacher or the case writer (SWARM_WORKER_DESIGN.md step 19, `case_gen`).

    python casegen.py check NEW.jsonl [--heldout C:\\Geeg\\worker_heldout]   -> accepted / refused with reasons

A generated case is accepted only if:
1. its split is train or select (never heldout or final);
2. it runs its reference: code cases pass their hidden tests; a reasoning case carries a reference program
   whose printed output equals its answer;
3. code.func and code.fix cases pass the mutation check (hidden tests fail at least 8 of 10 mutants);
4. a blank answer fails it;
5. it is not a near copy of any held-out or final case, judged by code: the prompt and code are normalised
   (identifiers renamed in order of appearance, numbers and capitalised names replaced, case and spacing
   dropped) and compared; a match ratio of NEAR or more is refused. So renaming variables does not get a
   held-out item into training.
The held-out files are read here by code only; no model sees them. Standard library only.
"""
from __future__ import annotations

import argparse
import difflib
import io
import json
import keyword
import re
import sys
import tokenize
from pathlib import Path

import workerbank as wb
import workergrade as wg

NEAR = 0.85
CODE_BLOCK = re.compile(r"```(?:python)?\n(.*?)```", re.S)


def norm_code(src: str) -> str:
    names: dict[str, str] = {}
    out = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(src).readline):
            if tok.type == tokenize.NAME and not keyword.iskeyword(tok.string) and tok.string not in dir(__builtins__):
                out.append(names.setdefault(tok.string, f"v{len(names)}"))
            elif tok.type == tokenize.NUMBER:
                out.append("N")
            elif tok.type == tokenize.STRING:
                out.append("S")
            elif tok.type in (tokenize.OP, tokenize.NAME):
                out.append(tok.string)
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return re.sub(r"\s+", " ", src)
    return " ".join(out)


def norm_text(text: str) -> str:
    t = CODE_BLOCK.sub(lambda m: " " + norm_code(m.group(1)) + " ", text or "")
    t = re.sub(r"\b[A-Z][a-z]+\b", "P", t)
    t = re.sub(r"\d+(\.\d+)?", "N", t)
    t = re.sub(r"\b[a-z]+_[a-z_]+\b", "F", t)            # snake_case function names
    return re.sub(r"\s+", " ", t.lower()).strip()


def fingerprint(c: dict) -> str:
    return norm_text(c.get("prompt", "")) + " || " + norm_code(c.get("reference") or "")


def too_close(c: dict, secret: list[dict]) -> str | None:
    fp = fingerprint(c)
    for h in secret:
        r = difflib.SequenceMatcher(None, fp, fingerprint(h), autojunk=False).ratio()
        if r >= NEAR:
            return f"too close to a held-out case ({r:.2f})"
    return None


def check(c: dict, secret: list[dict]) -> list[str]:
    bad = []
    if c.get("split") not in ("train", "select"):
        bad.append("split must be train or select")
    area = c.get("area", "")
    if area.startswith("code."):
        if not c.get("reference"):
            bad.append("no reference")
        elif area in ("code.func", "code.fix"):
            if not c.get("tests_hidden") or not wg.run_py(c["reference"] + "\n" + c["tests_hidden"], timeout=10)[0]:
                bad.append("reference fails its hidden tests")
            else:
                killed, total, _ = wb.mutant_check(c["reference"], c["tests_hidden"], c.get("seed", 0))
                c["mutants_killed_by_hidden"], c["mutants"] = killed, total
                if total < wb.MUTANTS or killed < wb.MUTANT_BAR:
                    bad.append(f"mutation check {killed}/{total}")
            if wg.grade(c, {"answer": "```python\npass\n```"})["verdict"] == "pass":
                bad.append("a blank answer passes")
    elif area.startswith("reason."):
        ref = c.get("reference")
        if not ref:
            bad.append("no reference program")
        else:
            ok, out = wg.run_py(ref, timeout=10)
            if not ok or not wg.same_answer(out.strip(), c.get("answer"), c.get("tolerance")):
                bad.append("reference output does not match the answer")
        if wg.grade(c, {"answer": "ANSWER: "})["verdict"] == "pass":
            bad.append("a blank answer passes")
    else:
        bad.append(f"area {area!r} is not generated")
    if not bad and (why := too_close(c, secret)):
        bad.append(why)
    return bad


def load_secret(d: Path) -> list[dict]:
    out = []
    for name in ("heldout.jsonl", "final.jsonl"):
        p = d / name
        if p.exists():
            out += [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Check teacher and case-writer cases before they join train or select.")
    ap.add_argument("cmd", choices=("check",))
    ap.add_argument("file")
    ap.add_argument("--heldout", default=str(wb.HELDOUT_DIR))
    a = ap.parse_args(argv)
    secret = load_secret(Path(a.heldout))
    res = {"accepted": [], "refused": {}}
    for raw in Path(a.file).read_text(encoding="utf-8").splitlines():
        if raw.strip():
            c = json.loads(raw)
            b = check(c, secret)
            (res["refused"].__setitem__(c.get("id", "?"), b) if b else res["accepted"].append(c.get("id")))
    print(json.dumps(res, indent=1))
    return 0 if not res["refused"] else 1


if __name__ == "__main__":
    sys.exit(main())
