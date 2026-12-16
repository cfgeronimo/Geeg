"""Swarm split: checking every step's answer before anything is built on it (design section 8, layer 7).

Checks run cheapest first, in the order the step lists them, and stop at the first fail:

    hard      code: empty, refused, repeats, cut off, offers instead of answers   (hard_check)
    format    code: too long (red flag, dropped, not counted), hedged, wrong shape (red_flag, normalize)
    math      code: the step's "expr" recomputed with codeops calc                  (self_check)
    dates     code: the step's "date_expr" recomputed with codeops date_add         (self_check)
    exec[:v]  code: the code run against its tests in a fresh folder               (self_check)
    checker   another model: does the answer do what the step asks (CHECK_PROMPT)  (checker)
    votes     handled by the scheduler with Votes; skipped here

When answers disagree, resolve() applies the conflict rule: code-verified beats all, a vote lead of 2 beats
fewer votes, a checker's fail removes a pass, a higher tier picks one of the answers, else "not sure" with both.

Nothing here sends anything anywhere: the only model call is through the ask() callable the caller passes in.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from decimal import Decimal, InvalidOperation

from . import codeops

# ---------- V0 hard checks (ported from laptop_app.hard_check and ladder.cheap_check) ----------
_REFUSAL_START = re.compile(r"^\W*(i('m| am) (sorry|unable)|i can(no|')t (help|assist|do)|as an ai\b|sorry, (but )?i)", re.I)
REFUSAL = re.compile(r"\b(i (?:can(?:no|')t|am unable to|won't be able to) (?:help|assist|answer|do that|provide)|as an ai\b|"
                     r"i don'?t have (?:access|the ability|enough information)|i'?m not sure what you(?:'re| are) asking)\b", re.I)
OFFER = re.compile(r"\b(would you like me to|shall i|do you want me to|let me know if you(?:'d| would) like|"
                   r"i can (?:help|do that) if)\b", re.I)
HEDGE = re.compile(r"\b(i'?m not (?:sure|certain)|i am not (?:sure|certain)|i don'?t know|hard to say|cannot be determined|"
                   r"can'?t be determined|not enough information)\b", re.I)

CHECK_PROMPT = (
    "You check another model's work. Instruction:\n{task}\n\nAnswer:\n{answer}\n\n"
    "Does the answer do everything the instruction asks, without obvious errors? "
    "Fail it if it leaves out something the instruction names or stops mid-sentence. "
    'Reply with only JSON: {{"verdict": "pass" or "fail", "reason": one short reason}}.')


def hard_check(text: str, finish: str | None = None) -> str | None:
    """Why the answer is plainly unusable, or None. Free: no model is asked."""
    t = (text or "").strip()
    if len(t) < 2 and not re.fullmatch(r"-?\d", t):
        return "empty answer"
    words = t.split()
    if (_REFUSAL_START.search(t) and len(t) < 400) or (REFUSAL.search(t) and len(words) < 60):
        return "refused"
    if OFFER.search(t) and len(words) < 40:
        return "offered to answer instead of answering"
    lines = [x.strip() for x in t.splitlines() if x.strip()]
    if len(lines) >= 6 and max(lines.count(x) for x in set(lines)) >= max(4, len(lines) // 2):
        return "repeats itself"
    if len(words) >= 60 and len(set(words[-40:])) <= 5:
        return "repeats itself"
    if finish == "length" and not t.endswith((".", "!", "?", "```", ")", "]", "}", '"')):
        return "cut off"
    return None


# ---------- V1 format ----------
def _fmt(step: dict) -> str:
    return (step.get("output") or {}).get("format") or "short_text"


def red_flag(step: dict, text: str) -> str | None:
    """MAKER-style red flags: an answer with one of these is dropped, not counted as a vote."""
    out = step.get("output") or {}
    limit = 1.5 * int(out.get("max_tokens") or 300) * 4
    if len(text or "") > limit:
        return f"too long ({len(text)} chars, limit {int(limit)})"
    why = hard_check(text)
    if why in ("refused", "offered to answer instead of answering"):
        return why
    if _fmt(step) in ("number", "json") and HEDGE.search(text or ""):
        return "hedged"
    ok, _, _, why = normalize(step, text)
    return None if ok else f"wrong format: {why}"


_NUM = re.compile(r"(-)?\s*[$€£]?\s*(-)?(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?|\.\d+)")
_CENTS = re.compile(r"^\s*(cents?\b|¢)", re.I)
_PUNCT = re.compile(r"[^\w\s]", re.U)
_BULLET = re.compile(r"^\s*(?:[-*•]|\d{1,2}[.)])\s+")


def parse_number(text: str, cents_to_dollars: bool = True) -> Decimal | None:
    """The first number in a reply: "$1,500.50", "-3", "0.05 dollars", "42 km". "5 cents" is 0.05 (dollars)
    unless cents_to_dollars is False (when the step itself asks in cents)."""
    m = _NUM.search(text or "")
    if not m:
        return None
    try:
        v = Decimal(m.group(3).replace(",", ""))
    except InvalidOperation:
        return None
    if m.group(1) or m.group(2):
        v = -v
    if cents_to_dollars and _CENTS.match(text[m.end():]):
        v = v / 100
    return v


def key_text(t: str) -> str:
    """Lowercase, no punctuation, single spaces: the vote key for short texts."""
    return " ".join(_PUNCT.sub(" ", (t or "").lower()).split())


def _first_json(text: str):
    t = codeops.extract_code(text) if "```" in (text or "") else (text or "").strip()
    try:
        return json.loads(t)
    except (ValueError, RecursionError):        # RecursionError: junk nested thousands deep
        pass
    for open_, close in (("{", "}"), ("[", "]")):
        i, j = t.find(open_), t.rfind(close)
        if 0 <= i < j:
            try:
                return json.loads(t[i:j + 1])
            except (ValueError, RecursionError):
                continue
    raise ValueError("no JSON found")


_TYPES = {"object": dict, "array": list, "string": str, "boolean": bool}


def _is_type(v, t: str) -> bool:
    if t == "integer":
        return isinstance(v, int) and not isinstance(v, bool)
    if t == "number":
        return isinstance(v, (int, float)) and not isinstance(v, bool)
    if t == "null":
        return v is None
    return isinstance(v, _TYPES.get(t, object))


_KEYWORDS = ("type", "properties", "required", "enum", "items")


def schema_problems(v, schema, path: str = "$") -> list[str]:
    """A small JSON-schema check: type, required, properties, enum, items, min/maxItems. A schema with none of
    those keywords is read as an example of the shape ({"order": [...]} means an object with key "order")."""
    if not isinstance(schema, (dict, list)):
        return []
    if isinstance(schema, list):
        return [] if isinstance(v, list) else [f"{path} should be a list"]
    if not any(k in schema for k in _KEYWORDS):
        if not isinstance(v, dict):
            return [f"{path} should be an object"]
        return [f"{path} misses {k!r}" for k in schema if k not in v]
    bad = []
    t = schema.get("type")
    if t and not any(_is_type(v, x) for x in (t if isinstance(t, list) else [t])):
        return [f"{path} should be {t}"]
    if isinstance(schema.get("enum"), list) and v not in schema["enum"]:
        bad.append(f"{path} not one of {schema['enum']}")
    if isinstance(v, dict):
        req = schema.get("required") or []
        bad += [f"{path} misses {k!r}" for k in ([req] if isinstance(req, str) else req) if k not in v]
        for k, sub in (schema.get("properties") or {}).items():
            if k in v:
                bad += schema_problems(v[k], sub, f"{path}.{k}")
    if isinstance(v, list):
        if len(v) < int(schema.get("minItems", 0)):
            bad.append(f"{path} has fewer than {schema['minItems']} items")
        if "maxItems" in schema and len(v) > int(schema["maxItems"]):
            bad.append(f"{path} has more than {schema['maxItems']} items")
        if isinstance(schema.get("items"), dict):
            for i, x in enumerate(v):
                bad += schema_problems(x, schema["items"], f"{path}[{i}]")
    return bad


def _asks_cents(step: dict) -> bool:
    return bool(re.search(r"\bcents?\b", f"{step.get('title', '')} {(step.get('inputs') or {}).get('text', '')}", re.I))


def normalize(step: dict, text: str) -> tuple[bool, object, str, str]:
    """(ok, value, vote_key, why) for the step's output format. vote_key is what two answers must share to be
    the same vote. number: value and key are the canonical decimal string ("0.05")."""
    fmt, t = _fmt(step), (text or "").strip()
    if fmt == "number":
        v = parse_number(t, cents_to_dollars=not _asks_cents(step))
        if v is None:
            return False, None, "", "no number in the answer"
        s = codeops.fmt_number(v)
        return True, s, s, ""
    if fmt == "list":
        items = [_BULLET.sub("", x).strip() for x in t.splitlines()]
        items = [x for x in items if x]
        if not items:
            return False, None, "", "empty list"
        return True, items, "\n".join(key_text(x) for x in items), ""
    if fmt == "json":
        try:
            v = _first_json(t)
        except ValueError:
            return False, None, "", "not JSON"
        bad = schema_problems(v, (step.get("output") or {}).get("schema"))
        if bad:
            return False, v, "", "; ".join(bad[:4])
        return True, v, json.dumps(v, sort_keys=True, separators=(",", ":")), ""
    if fmt == "code":
        code = codeops.extract_code(t)
        if not code:
            return False, None, "", "no code"
        if ((step.get("output") or {}).get("lang") or "python").lower() in ("python", "py"):
            try:
                compile(code, f"<{step.get('id', 'step')}>", "exec")
            except (SyntaxError, ValueError, RecursionError, MemoryError) as e:     # deep nesting: not usable code
                return False, code, "", f"does not compile: {str(e)[:120]}"
        canon = "\n".join(x.rstrip() for x in code.splitlines() if x.strip())
        return True, code, "code:" + hashlib.sha1(canon.encode()).hexdigest()[:12], ""
    if fmt == "verdict":
        ok, reason = _verdict(t)
        if ok is None:
            return False, None, "", "no pass/fail verdict"
        v = "pass" if ok else "fail"
        return True, {"verdict": v, "reason": reason}, v, ""
    if not t:
        return False, None, "", "empty answer"
    return True, t, key_text(t), ""


def _verdict(text: str) -> tuple[bool | None, str]:
    """laptop_app.parse_verdict, but None (not False) when no verdict can be read."""
    t = (text or "").strip()
    m = re.search(r"\{.*\}", t, re.S)
    if m:
        try:
            d = json.loads(m.group(0))
            v = str(d.get("verdict", "")).lower()
            if v in ("pass", "fail"):
                return v == "pass", str(d.get("reason", ""))[:200]
        except (ValueError, AttributeError):
            pass
    head = t.upper()
    if head.startswith("PASS"):
        return True, t[4:].strip(" :-")[:200]
    if head.startswith("FAIL"):
        return False, t[4:].strip(" :-")[:200]
    return None, ""


# ---------- V2 self-check by computing ----------
def _close(a: Decimal, b: Decimal) -> bool:
    """Equal within 1e-6 relative (so 0.0000005 is not 0.0000012); exact zero allows 1e-12."""
    return abs(a - b) <= max(Decimal("1e-6") * max(abs(a), abs(b)), Decimal("1e-12"))


def check_math(step: dict, value, run=codeops.run) -> tuple[bool | None, str]:
    """None when the step gives nothing to recompute."""
    vars_ = step.get("vars") or {}
    code = step.get("code") or {}
    expr = vars_.get("expr") or ((code.get("args") or {}).get("expr") if code.get("op") == "calc" else None)
    if not expr:
        return None, "no expr to recompute"
    try:
        want = Decimal(run("calc", {"expr": expr}))
    except (ValueError, InvalidOperation) as e:
        return None, f"expr could not be computed: {e}"
    got = parse_number(str(value if not isinstance(value, (list, dict)) else json.dumps(value)), cents_to_dollars=False)
    if got is None:
        return False, f"no number to compare with {codeops.fmt_number(want)}"
    if _close(got, want):
        return True, f"matches {codeops.fmt_number(want)}"
    return False, f"computed {codeops.fmt_number(want)}, answer says {codeops.fmt_number(got)}"


_ISO = re.compile(r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?)?")
_HM = re.compile(r"\b(\d{1,2}):(\d{2})\b")


def check_dates(step: dict, value, run=codeops.run) -> tuple[bool | None, str]:
    """vars["date_expr"]: {"date": ISO, "minutes": n} or the string "ISO + n" (minutes). The answer must name the
    same date and time (or the same HH:MM when it gives only a time)."""
    de = (step.get("vars") or {}).get("date_expr")
    if not de:
        return None, "no date_expr to recompute"
    if isinstance(de, str):
        m = re.fullmatch(r"\s*(\S+(?:[T ]\S+)?)\s*([+-])\s*(\d+(?:\.\d+)?)\s*(?:min(?:utes?)?)?\s*", de)
        if not m:
            return None, "date_expr not understood"
        de = {"date": m.group(1), "minutes": float(m.group(3)) * (1 if m.group(2) == "+" else -1)}
    try:
        want = codeops.parse_when(run("date_add", de))
    except ValueError as e:
        return None, f"date_expr could not be computed: {e}"
    text = value if isinstance(value, str) else json.dumps(value)
    m = _ISO.search(text)
    if m:
        try:
            got = codeops.parse_when(m.group(0))
        except ValueError:
            got = None
        if got is not None and got.replace(tzinfo=None) == want.replace(tzinfo=None):
            return True, f"matches {want.isoformat()}"
        if got is not None and (len(m.group(0)) > 10 or got.date() != want.date()):
            return False, f"computed {want.isoformat()}, answer says {got.isoformat()}"
    hm = _HM.search(text)
    if hm and (int(hm.group(1)), int(hm.group(2))) == (want.hour, want.minute):
        return True, f"matches {want:%H:%M}"
    return False, f"computed {want.isoformat()}, not in the answer"


def check_exec(step: dict, value, run=codeops.run, tests: str | None = None, check: str = "exec") -> tuple[bool | None, str, str]:
    """(ok, why, tests output). Tests: the ones passed in, else vars[<name after 'exec:'>], else vars["tests"]."""
    vars_ = step.get("vars") or {}
    name = check.split(":", 1)[1] if ":" in check else ""
    t = tests or (vars_.get(name) if name else None) or vars_.get("tests")
    if not t:
        return None, "no tests to run", ""
    try:
        r = json.loads(run("exec_tests", {"code": value if isinstance(value, str) else str(value), "tests": t}))
    except (ValueError, TypeError) as e:
        return False, f"tests could not run: {e}", ""
    return (True, "tests pass", r.get("out", "")) if r.get("pass") else (False, "tests fail: " + r.get("out", "")[-200:],
                                                                         r.get("out", ""))


def self_check(step: dict, value, codeops_run=codeops.run, tests: str | None = None) -> tuple[bool, str, bool]:
    """Every code re-check the step allows: (ok, why, verified_by_code). Nothing to recompute: (True, why, False)."""
    checks = step.get("checks") or []
    results = [check_math(step, value, codeops_run), check_dates(step, value, codeops_run)]
    exec_check = next((c for c in checks if str(c).startswith("exec")), None)
    if exec_check or _fmt(step) == "code":
        results.append(check_exec(step, value, codeops_run, tests, exec_check or "exec")[:2])
    ran = [(ok, why) for ok, why in results if ok is not None]
    for ok, why in ran:
        if not ok:
            return False, why, True
    if ran:
        return True, "; ".join(w for _, w in ran), True
    return True, "nothing to recompute", False


# ---------- V4 checker model ----------
def checker(step: dict, answer: str, ask) -> tuple[bool | None, str]:
    """A verdict from another model (ideally another family). ask(prompt) -> text. None when it gives none."""
    task = step.get("title", "")
    extra = ((step.get("inputs") or {}).get("text") or "").strip()
    if extra:
        task += "\n\n" + extra[:2000]
    try:
        reply = ask(CHECK_PROMPT.format(task=task, answer=str(answer)[:4000]))
    except Exception as e:  # noqa: BLE001  a checker that fails is no verdict, not a fail
        return None, f"the checker did not answer: {str(e)[:80]}"
    ok, reason = _verdict(reply if isinstance(reply, str) else str(reply or ""))
    if ok is None:
        return None, "the checker's reply could not be read"
    reason = reason or ("pass" if ok else "fail")
    return combine_checks([(ok, reason)])


# ---------- F7: a fail over trivia is "not sure", not a fail ----------
TRIVIAL = re.compile(
    r"\b(?:spaces?|space character|whitespace|white space|spacing|indent(?:ation|ed)?|tabs?|blank lines?|newlines?|"
    r"line breaks?|capitali[sz](?:ation|ed|e)|upper ?case|lower ?case|case[- ]sensitive|"
    r"punctuation|commas?|periods?|full stops?|semicolons?|colons?|quotes?|quotation(?: marks)?|apostrophes?|"
    r"hyphens?|dashes?|formatting|formatted|markdown|bold|italics?|emojis?|wording|worded|"
    r"phrasing|phrased|stylistic|spelling|spelled|grammar|grammatical|cosmetic|nitpick|"
    r"verbose|verbosity|concise|brevity|preamble|code fences?|backticks?)\b", re.I)
# Words that make a complaint about the answer itself, not its look. Generic words such as "minor", "bullet",
# "heading" or "trailing" are not trivia: "minor arithmetic slip" or "missing the trailing return" are real fails.
SUBSTANTIVE = re.compile(
    r"\b(?:wrong|incorrect|inaccurate|false|error|errors|bugs?|crash(?:es)?|exception|fails? to|does not (?:work|run|"
    r"compile|answer|address|include|cover|contain|list|give|follow)|doesn'?t (?:work|run|compile|answer|address|"
    r"include|cover|contain|list|give|follow)|miscalculat\w*|calculation|math|arithmetic|sum|total|count|"
    r"product|result|should be|ought to be|instead of|not \d|only \d+ (?:of|out of)|\d+ (?:of|out of) (?:the )?\d+|"
    r"required|requires?|requested|asked for|incomplete|partial|truncated|cut off|"
    r"contradict\w*|not (?:an? )?answer|"
    r"off[- ]topic|irrelevant|hallucinat\w*|made[- ]up|unsafe|deadline|order)\b", re.I)
# "missing / omits / lacks X" is a real fail unless X itself is trivia ("missing a trailing period").
_MISSING = re.compile(r"\b(?:missing|misses|omits?|omitted|omitting|lacks?|lacking|leaves? out|left out|"
                      r"without|no)\s+((?:\S+\s*){1,3})", re.I)


def trivial_reason(why: str) -> bool:
    """True when a checker's fail reason is only about format or trivia ("omits the space character", "bad
    capitalization"), not about whether the answer is right. When in doubt it is not trivial."""
    t = str(why or "")
    if not TRIVIAL.search(t) or SUBSTANTIVE.search(t):
        return False
    return all(TRIVIAL.search(m.group(1)) for m in _MISSING.finditer(t))


def combine_checks(results: list[tuple]) -> tuple[bool | None, str]:
    """One verdict from several checker copies [(ok, reason)]: any pass with no real fail -> pass; a real fail
    -> fail; every fail trivial or format-only (and no pass) -> None ("not sure"), so a nitpick never kills a step."""
    got = [(ok, str(why or "")) for ok, why in results if ok is not None]
    if not got:
        return None, "no checker verdict"
    real = [w for ok, w in got if ok is False and not trivial_reason(w)]
    if real:
        return False, real[0]
    passes = [w for ok, w in got if ok is True]
    if passes:
        return True, passes[0]
    return None, "unsure: only trivial or format-only complaints: " + got[0][1][:150]


# ---------- V3 votes ----------
max_ = max      # Votes takes a parameter named max, as the contract's votes block does


class Votes:
    """First-to-lead-by-k voting (MAKER). add(key) -> 'done' (winner leads by `lead`), 'more' (ask another copy)
    or 'fail' (max copies asked, no leader: go up a tier). add(None) is a red-flagged copy: asked, not counted."""

    def __init__(self, lead: int = 1, max: int = 1):  # noqa: A002  (matches the contract's votes block)
        self.lead, self.max = max_(1, int(lead)), max_(1, int(max))
        self.counts: Counter = Counter()
        self.asked = 0
        self.winner: str | None = None
        self.state = "more"

    def add(self, vote_key: str | None) -> str:
        if self.state != "more":
            return self.state
        self.asked += 1
        if vote_key is not None:
            self.counts[vote_key] += 1
        top = self.counts.most_common(2)
        first = top[0][1] if top else 0
        second = top[1][1] if len(top) > 1 else 0
        if top and first - second >= self.lead:
            self.winner, self.state = top[0][0], "done"
        elif self.asked >= self.max:
            self.state = "fail"
        return self.state



# ---------- the conflict rule ----------
def resolve(candidates: list[dict], pick=None) -> dict:
    """Pick between disagreeing answers by the design's rule, in order. Each candidate: {answer, vote_key,
    code_verified, votes, checker, family, tier}. pick(options) -> the higher tier's choice (an index or one of
    the answers); it may only choose, never write. Without pick, a single highest-tier candidate is the choice.
    -> {"winner": candidate or None, "unsure": bool, "options": [answers], "rule": name}"""
    pool = list(candidates or [])

    def done(winner, rule):
        return {"winner": winner, "unsure": winner is None, "options": [c.get("answer") for c in pool], "rule": rule}

    if not pool:
        return done(None, "none")
    if len(pool) == 1:
        return done(pool[0], "only")
    coded = [c for c in pool if c.get("code_verified")]          # 1. code beats any opinion
    if coded:
        if len({c.get("vote_key") for c in coded}) == 1:
            return done(max(coded, key=lambda c: int(c.get("votes") or 0)), "code")
        pool = coded
    ranked = sorted(pool, key=lambda c: -int(c.get("votes") or 0))   # 2. a lead of 2 beats fewer votes
    if int(ranked[0].get("votes") or 0) - int(ranked[1].get("votes") or 0) >= 2:
        return done(ranked[0], "votes")
    kept = [c for c in pool if c.get("checker") is not False]    # 3. a checker's fail removes a pass
    if kept and len(kept) < len(pool):
        pool = kept
        if len(pool) == 1:
            return done(pool[0], "checker")
    choice = _tier_choice(pool, pick)                              # 4. the higher tier picks, it never writes
    if choice is not None:
        return done(choice, "tier")
    return done(None, "unsure")                                    # 5. keep both, say "not sure"


def _tier_choice(pool: list[dict], pick) -> dict | None:
    if pick is not None:
        try:
            got = pick([c.get("answer") for c in pool])
        except Exception:  # noqa: BLE001  no pick is the same as an unsure pick
            got = None
        if isinstance(got, int) and not isinstance(got, bool) and 0 <= got < len(pool):
            return pool[got]
        for c in pool:
            if got is not None and (got == c.get("answer") or got == c.get("vote_key")):
                return c
        return None
    tiers = sorted((int(c.get("tier") or 0) for c in pool), reverse=True)
    if tiers[0] > tiers[1]:
        return next(c for c in pool if int(c.get("tier") or 0) == tiers[0])
    return None


# ---------- one step, all its checks ----------
def verify_step(step: dict, result_text: str, *, finish: str | None = None, ask_checker=None,
                codeops_run=codeops.run, tests: str | None = None, code_settles: bool = False) -> dict:
    """Run the step's checks in order, stop at the first fail. code_settles (switch GEEG_SPLIT_CODE_SETTLES, speed
    research Part 2 item 7): a step that a code check (math, dates, exec) already passed skips the checker model.
    -> {ok, value, vote_key, code_verified, checker, why, red_flag}"""
    ok_fmt, value, key, fmt_why = normalize(step, result_text)
    out = {"ok": True, "value": value, "vote_key": key, "code_verified": False, "checker": None, "why": "",
           "red_flag": red_flag(step, result_text)}

    def fail(why):
        out.update(ok=False, why=why)
        return out

    for c in step.get("checks") or ["hard", "format"]:
        c = str(c)
        if c == "hard":
            why = hard_check(result_text, finish)
            if why:
                return fail(why)
        elif c == "format":
            if out["red_flag"]:
                return fail(out["red_flag"])
            if not ok_fmt:
                return fail(fmt_why)
        elif c in ("math", "dates") or c.startswith("exec"):
            if not ok_fmt:
                return fail(fmt_why)
            if c == "math":
                ok, why = check_math(step, value, codeops_run)
            elif c == "dates":
                ok, why = check_dates(step, value, codeops_run)
            else:
                ok, why, _ = check_exec(step, value, codeops_run, tests, c)
                if ok:
                    out["vote_key"] = "tests:pass"          # code votes by tests, not by text
            if ok is False:
                return fail(why)
            if ok:
                out["code_verified"] = True
        elif c == "checker" and ask_checker is not None and not (code_settles and out["code_verified"]):
            ok, why = checker(step, value if isinstance(value, str) else result_text, ask_checker)
            out["checker"] = ok
            if ok is False:
                return fail("checker: " + why)
    if not ok_fmt:
        return fail(fmt_why)
    return out
