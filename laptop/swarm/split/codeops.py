"""Swarm split: the exact tools code runs instead of a model (design sections 6 and 8, the "code" adapter).

A step that is plain arithmetic, date sums, ordering errands or running tests needs no model: code does it
exactly and for free. The same tools re-check model answers (verify.self_check). Every op takes a dict of args
and returns one string, so adapters.Code can hand the result back like any model reply.

    run("calc", {"expr": "(1.10 - 1.00) / 2"})                              -> "0.05"
    run("date_add", {"date": "2026-12-16T09:00", "minutes": 90})           -> "2026-12-16T10:30:00"
    run("schedule", {"errands": [...], "start": "09:00", "travel_min": 10}) -> JSON {"order", "times"}
    run("exec_tests", {"code": "...", "tests": "..."})                     -> JSON {"pass", "out"}
    run("extract_code", {"text": "...```python ...```..."})                -> the code inside the first fence
    also "dates" (same as date_add), "sort" and "count", which the planner prompt names.

Bad args raise ValueError (the Code adapter turns that into an AdapterError). Standard library only.
"""
from __future__ import annotations

import ast
import datetime as dt
import itertools
import json
import operator
import os
import re
import secrets
import subprocess
import sys
import tempfile
from decimal import Decimal, localcontext
from pathlib import Path

EXEC_TIMEOUT_S = 20
MAX_ERRANDS = 8
MAX_POWER = 1000            # 10 ** 1000 is fine, 10 ** 100000 is a way to stall the laptop
MAX_EXP = 2000              # results above 10 ** 2000 (e.g. (10 ** 999) ** 999) are refused, not printed
OUT_CHARS = 800


# ---------- calc ----------
def _floordiv(a: Decimal, b: Decimal) -> Decimal:
    """Python's // (rounds down), not Decimal's (rounds toward zero): -7 // 2 is -4."""
    return (a / b).to_integral_value(rounding="ROUND_FLOOR")


def _mod(a: Decimal, b: Decimal) -> Decimal:
    """Python's % (sign of the divisor), not Decimal's: -7 % 3 is 2."""
    return a - b * _floordiv(a, b)


_BIN = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.FloorDiv: _floordiv, ast.Mod: _mod, ast.Pow: operator.pow}
_UNARY = {ast.UAdd: operator.pos, ast.USub: operator.neg}


def _clean_expr(expr: str) -> str:
    e = str(expr or "").strip()
    e = e.replace("×", "*").replace("÷", "/").replace("−", "-").replace("^", "**")
    e = re.sub(r"(?<=\d),(?=\d{3}\b)", "", e)          # 1,500 -> 1500
    e = e.replace("$", "")
    return e


def safe_calc(expr: str) -> Decimal | float:
    """The value of an arithmetic expression: numbers, + - * / // % **, parentheses. Nothing else is allowed
    (no names, no attributes, no calls). Decimal arithmetic, so 1.10 - 1.00 is exactly 0.10."""
    e = _clean_expr(expr)
    if not e:
        raise ValueError("empty expression")
    try:
        tree = ast.parse(e, mode="eval")
    except (SyntaxError, ValueError, RecursionError, MemoryError) as err:      # junk, NUL bytes, deep nesting
        raise ValueError(f"not arithmetic: {str(expr)[:80]!r}") from err
    with localcontext() as ctx:
        ctx.prec, ctx.Emax, ctx.Emin = 40, MAX_EXP, -MAX_EXP
        try:
            return _eval(tree.body)
        except (ArithmeticError, RecursionError) as err:      # every decimal trap, 1/0, overflow, deep nesting
            raise ValueError(f"cannot compute {str(expr)[:80]!r}: {type(err).__name__}") from err


def _eval(node) -> Decimal:
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        return Decimal(str(node.value))
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN:
        a, b = _eval(node.left), _eval(node.right)
        if isinstance(node.op, ast.Pow) and abs(b) > MAX_POWER:
            raise ValueError("power too large")
        return _BIN[type(node.op)](a, b)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY:
        return _UNARY[type(node.op)](_eval(node.operand))
    raise ValueError(f"not allowed in a sum: {type(node).__name__}")


def fmt_number(v: Decimal | float | int, places: int = 12) -> str:
    """A number written plainly: no exponent, no float noise, no trailing zeros ("0.05", "1500", "-2.5")."""
    d = v if isinstance(v, Decimal) else Decimal(str(v))
    if not d.is_finite():
        raise ValueError("not a finite number")
    with localcontext() as ctx:
        ctx.prec = 60
        d = d.quantize(Decimal(1).scaleb(-places)) if d.as_tuple().exponent < -places else d
    s = format(d, "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def calc(args: dict) -> str:
    return fmt_number(safe_calc(args.get("expr", "")))


# ---------- dates ----------
def parse_when(s: str) -> dt.datetime:
    t = str(s or "").strip().replace("Z", "+00:00")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", t):
        return dt.datetime.fromisoformat(t + "T00:00")
    return dt.datetime.fromisoformat(t.replace(" ", "T", 1))


def date_add(args: dict) -> str:
    """args: date (ISO date or datetime), minutes (may be negative), optional days. Returns an ISO datetime."""
    try:
        when = parse_when(args.get("date") or args.get("datetime") or "")
        mins = float(args.get("minutes") or 0) + 1440 * float(args.get("days") or 0)
    except (ValueError, TypeError) as err:
        raise ValueError(f"date_add needs an ISO date and minutes: {err}") from err
    return (when + dt.timedelta(minutes=mins)).isoformat()


# ---------- schedule ----------
def _hm(s: str) -> int:
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", str(s or ""))
    if not m or int(m.group(1)) > 24 or int(m.group(2)) > 59:
        raise ValueError(f"time must be HH:MM, got {s!r}")
    return int(m.group(1)) * 60 + int(m.group(2))


def _clock(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _walk(order: list[dict], start: int, travel: int):
    """Times for one order. Returns (times, late names, finish). Late errands are still placed, as early as they
    can be, so an infeasible order can be compared with others by how many errands miss."""
    t, times, late = start, [], []
    for i, e in enumerate(order):
        if i:
            t += travel
        if e.get("_start") is not None:
            if t > e["_start"]:
                late.append(e["name"])
            else:
                t = e["_start"]
        end = t + e["_min"]
        if e.get("_deadline") is not None and end > e["_deadline"]:
            late.append(e["name"])
        times.append({"name": e["name"], "start": _clock(t), "end": _clock(end)})
        t = end
    return times, late, t


def schedule(args: dict) -> str:
    """Brute force every order of up to 8 errands; the earliest-finishing one that keeps every fixed start and
    deadline wins (first in input order on a tie). None fits: {"error": "no order fits", "late": [...]}."""
    raw = args.get("errands") or []
    if not raw:
        raise ValueError("schedule needs errands")
    if len(raw) > MAX_ERRANDS:
        raise ValueError(f"at most {MAX_ERRANDS} errands")
    es = []
    for e in raw:
        if not isinstance(e, dict):
            raise ValueError(f"each errand must be an object, got {str(e)[:40]!r}")
        mins = e.get("minutes")
        try:
            mins = int(round(float(30 if mins is None or mins == "" else mins)))
            travel = int(float(args.get("travel_min") or 0))
        except (TypeError, ValueError) as err:
            raise ValueError(f"minutes must be numbers: {err}") from err
        if mins < 0:
            raise ValueError("minutes cannot be negative")
        es.append({"name": str(e.get("name") or "?"), "_min": mins,
                   "_start": _hm(e["start"]) if e.get("start") else None,
                   "_deadline": _hm(e["deadline"]) if e.get("deadline") else None})
    start = _hm(args.get("start") or "09:00")
    best, least_bad = None, None
    for perm in itertools.permutations(es):
        times, late, finish = _walk(list(perm), start, travel)
        if not late:
            if best is None or finish < best[0]:
                best = (finish, perm, times)
        elif least_bad is None or (len(late), finish) < least_bad[0]:
            least_bad = ((len(late), finish), late)
    if best is None:
        return json.dumps({"error": "no order fits", "late": least_bad[1]})
    return json.dumps({"order": [e["name"] for e in best[1]], "times": best[2]})


# ---------- code ----------
_FENCE = re.compile(r"```[ \t]*([\w+#.-]*)[ \t]*\r?\n(.*?)(?:```|\Z)", re.S)


def extract_code(text: str) -> str:
    """The first fenced code block (an unclosed fence, as in a cut-off reply, runs to the end), else the whole
    text stripped."""
    m = _FENCE.search(text or "")
    return m.group(2).strip("\n").rstrip() if m else (text or "").strip()


_RUNNER = r'''
import inspect, sys, types, unittest
here, token = sys.argv[1], sys.stdin.readline().strip()
sys.path.insert(0, here)
import solution
ns = dict(vars(solution))
ns["__name__"] = "__splittests__"
code = open(here + "/tests_src.py", encoding="utf-8").read()
exec(compile(code, "tests_src.py", "exec"), ns)
suite = unittest.TestSuite()
for v in list(ns.values()):
    if isinstance(v, type) and issubclass(v, unittest.TestCase) and v is not unittest.TestCase:
        suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(v))
plain = [v for k, v in ns.items() if k.startswith("test") and inspect.isfunction(v)
         and not inspect.signature(v).parameters]
if not plain and not suite.countTestCases() and "assert" not in code:
    print("no tests found")
    sys.exit(3)
for f in plain:
    f()
    print("ok", f.__name__)
if suite.countTestCases():
    r = unittest.TextTestRunner(stream=sys.stdout, verbosity=1).run(suite)
    if not r.wasSuccessful():
        sys.exit(1)
print("passed")
print(token)
'''


def exec_tests(args: dict) -> str:
    """Run the code against its tests in a fresh temp folder with 'python -I' (no user site, no env vars).
    Tests may be unittest classes, test_* functions, or plain asserts; the code's names are already in scope
    and 'from solution import x' also works. Returns JSON {"pass": bool, "out": last 800 chars}.
    Tests with no test in them fail. Passing also needs the runner's one-time token on stdout, so code that
    exits early with status 0 (sys.exit(0), os._exit(0)) cannot pass without running the tests."""
    code, tests = extract_code(args.get("code") or ""), extract_code(args.get("tests") or "")
    timeout = min(float(args.get("timeout_s") or EXEC_TIMEOUT_S), EXEC_TIMEOUT_S)
    token = secrets.token_hex(16)
    with tempfile.TemporaryDirectory(prefix="geeg-split-", ignore_cleanup_errors=True) as d:   # Windows: files may stay locked
        Path(d, "solution.py").write_text(code + "\n", encoding="utf-8")
        Path(d, "tests_src.py").write_text(tests + "\n", encoding="utf-8")
        Path(d, "runner.py").write_text(_RUNNER, encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if k.upper() in ("SYSTEMROOT", "PATH", "TEMP", "TMP", "TMPDIR")}
        try:
            p = subprocess.run([sys.executable, "-I", str(Path(d, "runner.py")), d], cwd=d, env=env, input=token + "\n",
                               capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace")
        except subprocess.TimeoutExpired:
            return json.dumps({"pass": False, "out": f"timeout after {timeout:g} s"})
        stdout = p.stdout or ""
        ok = p.returncode == 0 and stdout.rstrip().endswith(token)
        out = (stdout.replace(token, "") + (p.stderr or "")).replace(d, ".")
        if p.returncode == 0 and not ok:
            out += "\nexited before the tests finished"
        return json.dumps({"pass": ok, "out": out[-OUT_CHARS:]})


# ---------- small extras the planner prompt names ----------
def sort_items(args: dict) -> str:
    items = list(args.get("items") or [])
    try:
        out = sorted(items, key=lambda x: (Decimal(str(x)) if re.fullmatch(r"-?\d+(\.\d+)?", str(x)) else str(x).lower()),
                     reverse=bool(args.get("reverse")))
    except TypeError:
        out = sorted(items, key=lambda x: str(x).lower(), reverse=bool(args.get("reverse")))
    return json.dumps(out)


def count(args: dict) -> str:
    if "items" in args:
        items = list(args.get("items") or [])
        return str(sum(1 for x in items if x == args["of"]) if "of" in args else len(items))
    text, of = str(args.get("text") or ""), args.get("of")
    if of:
        return str(len(re.findall(re.escape(str(of)), text, re.I)))
    return str(len(text.split()))


OPS = {"calc": calc, "date_add": date_add, "dates": date_add, "schedule": schedule, "exec_tests": exec_tests,
       "extract_code": lambda a: extract_code(a.get("text") or ""), "sort": sort_items, "count": count}


def run(op: str, args: dict | None = None) -> str:
    """One op by name. Unknown op or bad args: ValueError."""
    f = OPS.get(op)
    if f is None:
        raise ValueError(f"unknown op {op!r}; known: {', '.join(sorted(OPS))}")
    return f(dict(args or {}))
