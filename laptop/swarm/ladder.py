"""Smallest first, checked, then escalate (finish plan, step 3 item 10). Standard library only.

A direct answer starts on the smallest model that has earned it, is checked by another device, and climbs only
when the check fails:

    levels      phone  ->  L1 (the laptop model)  ->  helm (Claude)        (the N30 itself is the level below, on the phone)
    start       the lowest level whose pass rate for this kind is 85% or better over enough tries; before there is
                a record, by difficulty: 0-1 a phone, 2 the laptop model, 3 the top
    check       cheap checks first (empty, a refusal, an offer instead of an answer, the exact tool result missing,
                copied items not in the source), then a short JSON verdict from a different device
    on a fail   once more at the same level on another device, then one level up; every result is recorded, so the
                start levels move down as the small models prove themselves
    time        a budget for the whole climb; when the next step would not fit, it goes straight to the top

The top level on hand is not run here: the caller streams it as before (nothing above it could take over).
"""
from __future__ import annotations

import json
import re
import time

LEVELS = ("phone", "L1", "helm")
PASS_RATE, MIN_TRIES = 0.85, 8
BUDGET_S = 60

HARD = re.compile(r"\b(prove|derive|step by step|trade-?offs?|architecture|design a|strategy|analy[sz]e|in depth|deep dive|debug|refactor|"
                  r"algorithm|optimi[sz]e|legal|contract|diagnos\w+|pros and cons|compare)\b", re.I)
REASON = re.compile(r"\b(why|how (does|do|did|would|should|can)|explain|what (would|should) happen|if .+ then|puzzle|riddle|"
                    r"how (many|much|long|far|old)|calculate|estimate|plan|summari[sz]e|rewrite|translate|write|draft)\b", re.I)
TRIVIAL = re.compile(r"^\s*(hi|hello|hey|thanks|thank you|ok(ay)?|good (morning|night|evening)|yes|no|sure|cool|nice|bye)\b[\s!.?]*$", re.I)
REFUSAL = re.compile(r"\b(i (?:can(?:no|')t|am unable to|won't be able to) (?:help|assist|answer|do that|provide)|as an ai\b|i don'?t have (?:access|the ability|enough information)|"
                     r"i'?m not sure what you(?:'re| are) asking)\b", re.I)
OFFER = re.compile(r"\b(would you like me to|shall i|do you want me to|let me know if you(?:'d| would) like|i can (?:help|do that) if)\b", re.I)

JUDGE = ("You check another assistant's answer. Decide whether it correctly and completely answers the question. "
         "Fail it if it is wrong, answers a different question, leaves out something asked for, contradicts itself, "
         "or only offers to answer. Minor wording does not matter. Reply with JSON only: "
         "{\"pass\": true or false, \"why\": \"one short reason\"}")
JUDGE_FORMAT = {"type": "json_schema", "json_schema": {"name": "verdict", "strict": True, "schema": {
    "type": "object", "properties": {"pass": {"type": "boolean"}, "why": {"type": "string"}}, "required": ["pass", "why"],
    "additionalProperties": False}}}


def difficulty(text: str, kind: str = "", est_parts: int = 1) -> int:
    """0 small talk, 1 a plain fact or a small job on given text, 2 some reasoning or writing, 3 hard."""
    t = (text or "").strip()
    if TRIVIAL.match(t):
        return 0
    n = len(t.split())
    if kind in ("CODE_OR_BUILD", "BIG_THINKING") or est_parts >= 3 or HARD.search(t) or n > 220:
        return 3
    if kind in ("LONG_RESEARCH", "SMALL_SCRIPT") or REASON.search(t) or n > 45:
        return 2
    return 1


ANSWER_TOKENS = {0: 60, 1: 90, 2: 200, 3: 300}      # how long an answer of each difficulty usually is


class CutOff(Exception):
    """The server stopped the answer at the length limit; .args[0] is what it had."""


def cheap_check(question: str, answer: str, exact: str | None = None) -> str | None:
    """What is plainly wrong without asking a model; None when nothing is."""
    a = (answer or "").strip()
    if len(a) < 2:
        return "empty answer"
    if REFUSAL.search(a) and len(a.split()) < 60:
        return "it refused or said it could not answer"
    if OFFER.search(a) and len(a.split()) < 40:
        return "it offered to answer instead of answering"
    if a.rstrip()[-1] not in ".!?)\"'”’*`|:;0123456789%]" and len(a.split()) > 60:
        return "it stops mid-sentence"
    if exact:      # an exact tool result (calculator, clock) must appear as given
        digits = re.sub(r"[,\s]", "", exact.rsplit("=", 1)[-1])
        if digits and digits not in re.sub(r"[,\s]", "", a):
            return "the exact result from the tool is not in the answer"
    m = re.match(r"\s*(extract|pull out|list)\b.{0,60}?:\s*(.+)", question or "", re.I | re.S)
    if m:          # copied items must come from the given text
        src = m.group(2).lower()
        nums = re.findall(r"\d{2,}", a)
        if nums and sum(1 for x in nums if x in src) < len(nums) * 0.6:
            return "it lists things that are not in the given text"
    return None


def judge(ask, question: str, answer: str) -> tuple[bool | None, str]:
    """A short verdict from another model. ask(messages, max_tokens, response_format) -> text. None: no usable verdict."""
    try:
        out = ask([{"role": "system", "content": JUDGE},
                   {"role": "user", "content": f"Question:\n{question[:3000]}\n\nAnswer to check:\n{answer[:5000]}"}], 80, JUDGE_FORMAT) or ""
    except Exception as e:
        return None, "the checker did not answer: " + str(e)[:80]
    m = re.search(r"\{.*\}", out, re.S)
    try:
        v = json.loads(m.group(0)) if m else None
    except ValueError:
        v = None
    if not isinstance(v, dict) or not isinstance(v.get("pass"), bool):
        low = out.lower()
        if re.search(r'"pass"\s*:\s*true', low):
            return True, ""
        if re.search(r'"pass"\s*:\s*false', low):
            return False, "failed the check"
        return None, "the checker's reply could not be read"
    return v["pass"], str(v.get("why") or "")[:160]


class Ladder:
    def __init__(self, learner, now=time.time):
        self.learner, self.now = learner, now

    def proven(self, kind: str, model: str | None, tokens: float | None = None) -> bool | None:
        """True: this model has earned this kind (at this prompt length, once that has its own record).
        False: it has a record and has not. None: too few tries to say."""
        ok, bad = self.learner.quality(kind, model, tokens)
        if ok + bad < self.learner.knob("ladder_min", MIN_TRIES):
            return None
        return ok / (ok + bad) >= self.learner.knob("ladder_pass", PASS_RATE)

    def start(self, kind: str, diff: int, models: dict, tokens: float | None = None) -> int:
        """Index into the levels on hand (models: {level: model name}, lowest first) where this request starts."""
        have = [lv for lv in LEVELS if lv in models]
        if not have:
            return 0
        for i, lv in enumerate(have):
            p = self.proven(kind, models[lv], tokens)
            if p is True:
                return i
            if p is None:      # no record yet: go by difficulty
                cold = {"phone": 1, "L1": 2, "helm": 3}[lv]
                if diff <= cold:
                    return i
        return len(have) - 1

    def climb(self, question: str, kind: str, diff: int, rungs: list, exact: str | None = None, budget: float = BUDGET_S,
              on_step=None, start: int | None = None, tokens: float | None = None) -> dict:
        """rungs, lowest first: [{"level", "model", "label", "ask", "expect_s", "retry": ask on another device or None,
        "retry_label", "check": checker ask or None, "check_label"}]. The last rung is the top and is not run here.
        -> {"text" (None: the caller runs rung `top`), "top", "by", "model", "level", "checked_by", "climbs": [...]}"""
        step = on_step or (lambda s, w=None: None)
        t0, climbs = self.now(), []
        models = {r["level"]: r["model"] for r in rungs}
        i = self.start(kind, diff, models, tokens) if start is None else start
        top = len(rungs) - 1
        while i < top:
            r = rungs[i]
            tries = [(r["label"], r["ask"])] + ([(r.get("retry_label") or r["label"], r["retry"])] if r.get("retry") else [])
            fast = self.learner.knob("fail_fast", 1)
            for n_try, (label, ask) in enumerate(tries):
                if n_try and fast and climbs and climbs[-1]["result"] == "fail":
                    # fail fast (speed research item 9): a retry at the same level rarely rescues an answer past
                    # the model's ability, so a failed answer goes up a level; only a device error gets the retry
                    climbs.append({"level": r["level"], "by": label, "result": "skipped", "why": "failed once: up a level"})
                    break
                if self.now() - t0 + (r.get("expect_s") or 0) > budget:
                    climbs.append({"level": r["level"], "by": label, "result": "skipped", "why": "no time left for this level"})
                    return {"text": None, "top": top, "climbs": climbs}
                step("Answering" if not climbs else "Trying again", label)
                try:
                    text = (ask(question) or "").strip()
                except CutOff:
                    self.learner.record_quality(kind, r["model"], False, tokens=tokens)
                    climbs.append({"level": r["level"], "by": label, "result": "fail", "why": "cut off at the length limit"})
                    continue
                except Exception as e:
                    climbs.append({"level": r["level"], "by": label, "result": "error", "why": str(e)[:120]})
                    continue
                why = cheap_check(question, text, exact)
                checked_by, ok = "", why is None
                if ok and r.get("check"):
                    step("Checking the answer", r.get("check_label"))
                    verdict, jwhy = judge(r["check"], question, text)
                    checked_by = r.get("check_label") or ""
                    if verdict is False:
                        ok, why = False, jwhy or "failed the check"
                    elif verdict is None:
                        checked_by = ""      # no verdict: the cheap checks stand
                self.learner.record_quality(kind, r["model"], ok, tokens=tokens)
                climbs.append({"level": r["level"], "by": label, "result": "pass" if ok else "fail", **({"why": why} if why else {}),
                               **({"checked_by": checked_by} if checked_by else {})})
                if ok:
                    return {"text": text, "by": label, "model": r["model"], "level": r["level"], "checked_by": checked_by,
                            "climbs": climbs, "seconds": round(self.now() - t0, 1)}
            i += 1
        return {"text": None, "top": top, "climbs": climbs}


def say(climbs: list) -> str:
    """One line for the hub log: who tried, what the check said, where it went."""
    return "; ".join(f"{c['by']} {c['result']}" + (f" ({c['why']})" if c.get("why") else "") + (f", checked by {c['checked_by']}" if c.get("checked_by") else "")
                     for c in climbs)[:200]
