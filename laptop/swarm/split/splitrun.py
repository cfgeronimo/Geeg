"""Swarm split: the orchestrator that runs one task end to end (docs/SWARM_SPLIT_DESIGN.md sections 1, 12, 14).

In plain words, for one request:

    intake   score it and cut out the personal words (intake.make_card; the slot map stays here)
    plan     the planner model (L1, or helm/Opus in arm C) makes a plan.v1; code checks it (plan.make)
    run      the scheduler hands each step to a device; each answer is checked by code first, then by votes and
             a checker model of another family (verify.verify_step); code-able steps run in codeops
    merge    the laptop model joins the verified answers in short calls (merge.merge, at most 400 tokens a call)
    check    a last check of the merged answer (hard check, the case's tests, a checker verdict); a low score or
             a failed check falls back to the laptop answering solo
    deliver  the personal words go back in, only in the returned answer (intake.fill)

The four arms of the test loop use the same entry point: A one small worker answers alone, B the laptop (L1)
answers alone, C helm plans + workers + L1 merge, D L1 plans + workers + L1 merge.

Rules kept here: helm (Opus) only ever plans; it never answers, checks or merges. Paid adapters are refused
unless the caller passes allow_paid=True (cfg picked one). Personal words never go into a step, a prompt or the
job folder. Every adapter call is a job.jsonl event with its tokens per source; helm tokens are kept apart.

resume(job_dir, adapters) finishes a job whose job.jsonl has no "done" event, keeping the steps already verified.

CLI:  python -m split.splitrun "task text" --profile groq_haiku --arm D --names Sam --budget 300 [--json] [--dry]
Standard library only.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import secrets
import sys
import tempfile
import threading
import time
from pathlib import Path

from . import adapters as adapters_mod
from . import codeops, contract, intake, merge, plan, registry, scheduler, splitlog, verify

ARMS = ("A", "B", "C", "D")
SOLO_TOKENS = 1000                 # one solo answer (arms A and B, and the fallback)
PLAN_TOKENS = 1500                 # the planner's JSON plan
MERGE_TOKENS = 400                 # per merge call (design section 9)
CHECK_TOKENS = 150                 # a checker verdict
PICK_TOKENS = 20                   # the higher tier picking between answers
SOLO_SYSTEM = "Answer the request directly and completely. No preamble."
TAGS = ("plan", "step", "vote", "check", "merge", "route", "time", "privacy")
CHARS_PER_TOKEN = 4                # rough size of a token, for cutting a step's context to limits.ctx_tokens
CUT = " [cut]"
CUT_GROW = 2                       # F9: a reply stopped by its length is asked once more with this much more room
MAX_ROOM = 2000                    # the contract's largest max_tokens for one call
NO_CONTEXT = ("code",)             # purposes that never get the case context (casectx) in their system text


class PaidRefused(ValueError):
    """A paid adapter was named for a role, but cfg did not pick a paid model for this task."""


class HelmRole(ValueError):
    """helm (Opus) was named for something other than planning."""


# ---------- small helpers ----------
def is_helm(a) -> bool:
    """helm is Opus on cfg's plan: it plans and steers, nothing else."""
    return a is not None and (a.id == "helm" or getattr(a, "stand_in_for", "") == "opus"
                              or str(getattr(a, "model", "")).lower() == "opus")


def family_of(a) -> str:
    """The family that would answer now (a Chain's current member)."""
    return str(getattr(a, "family_now", None) or getattr(a, "family", "") or "")


def default_job_dir(job: str) -> Path:
    """C:\\Geeg\\split\\jobs\\<job> on the laptop (or under GEEG_ROOT), a temp folder elsewhere."""
    if os.environ.get("GEEG_ROOT") or os.name == "nt":
        return adapters_mod.root() / "split" / "jobs" / job
    return Path(tempfile.gettempdir()) / "geeg-split" / "jobs" / job


def new_job_id() -> str:
    return "j-" + time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)


def answer_text(value) -> str:
    """A verified value as the text later steps and the merge see."""
    if isinstance(value, (dict, list)) and not (isinstance(value, list) and all(isinstance(x, str) for x in value)):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        return "\n".join(value)
    return "" if value is None else str(value)


def fit_context(answers: dict, room: int) -> dict:
    """Earlier answers cut so they fit in `room` characters together, longest first (design 7: a step gets only
    the outputs of its deps, cut to limits.ctx_tokens). Short answers are kept whole while there is room."""
    room = max(0, int(room))
    lens = sorted(len(v) for v in answers.values())
    if sum(lens) <= room:
        return dict(answers)
    lo, hi = 0, lens[-1]                    # the largest cap c with sum(min(len, c)) <= room
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if sum(min(n, mid) for n in lens) <= room:
            lo = mid
        else:
            hi = mid - 1
    return {k: v if len(v) <= lo else v[:max(0, lo - len(CUT))] + CUT for k, v in answers.items()}


def _screen():
    p = getattr(adapters_mod, "_privacy", None)
    return getattr(p, "screen", None) if p is not None else None


def smallest_worker(ads: dict, allow_paid: bool = False):
    """Arm A's worker: the smallest model that takes steps (a phone, or a phone stand-in like V1)."""
    pool = [a for a in ads.values() if "step" in a.roles and a.size_b > 0 and not is_helm(a)
            and (a.cost != "paid" or allow_paid)]
    return min(pool, key=lambda a: (a.size_b, a.id)) if pool else None


def build_registry(ads: dict, allow_paid: bool = False) -> registry.Registry:
    """A registry with every usable adapter switched on. (The laptop app passes its own, calibrated registry;
    this one is for tests, the CLI and the arms loop.)"""
    reg = registry.Registry(devices=registry.from_adapters(list(ads.values())))
    for dev in reg.devices:
        reg.activate(dev, picked=allow_paid)
    return reg


class PhoneGate:
    """Only phones go through the power gate (waves.Gate). The laptop model, cloud stand-ins and code don't
    draw phone power, so they are not held back by it."""

    def __init__(self, gate, ads: dict):
        self.gate, self.ads = gate, ads

    def slot(self, dev: str):
        a = self.ads.get(dev)
        if a is not None and getattr(a, "phone", False) and self.gate is not None:
            return self.gate.slot(dev)
        return contextlib.nullcontext()


# ---------- one job ----------
class Job:
    def __init__(self, ads: dict, *, arm: str = "D", registry_=None, planner_id: str = "L1", merge_id: str = "L1",
                 checker_id: str | None = None, budget_s: float | None = None, job_id: str | None = None,
                 job_dir=None, expected_answer=None, outbox=None, gate=None, tests: str | None = None,
                 allow_paid: bool = False, context: str = "", clock=time.monotonic):
        arm = (arm or "D").upper()
        if arm not in ARMS:
            raise ValueError(f"arm {arm!r} not one of {ARMS}")
        self.all_ads = ads
        self.allow_paid = allow_paid
        self.ads = {k: a for k, a in ads.items() if a.cost != "paid" or allow_paid}
        self.arm, self.clock = arm, clock
        self.planner_id = "helm" if arm == "C" and planner_id == "L1" else planner_id
        self.merge_id, self.checker_id = merge_id, checker_id
        self.budget_s = float(budget_s or 300)
        self.job = job_id or new_job_id()
        self.dir = Path(job_dir) if job_dir else default_job_dir(self.job)
        self.log = splitlog.JobLog(self.dir, self.job, outbox=outbox)
        self.expected_answer, self.tests = expected_answer, tests
        self.reg = registry_
        self.gate = gate
        self.lock = threading.Lock()
        self.tags: list[str] = []
        self.plan_why = ""                              # why planning gave up, for the fallback line in job.jsonl
        self.simulated = False
        self.copies: dict[str, list[dict]] = {}
        self.verified: dict[str, dict] = {}
        self.answers: dict[str, str] = {}
        self.devices_used: set[str] = set()
        self.privacy_hit = False
        self.secrets: tuple = ()
        self.full_steps: dict[str, dict] = {}
        self.context = str(context or "").strip()      # what the case takes for granted on the phone (casectx)
        self.t0 = clock()
        self.check_roles()

    # ----- roles -----
    def need(self, aid: str, role: str):
        a = self.all_ads.get(aid)
        if a is None:
            return None
        if a.cost == "paid" and not self.allow_paid:
            raise PaidRefused(f"{aid} is a paid model; cfg did not pick it for this task")
        if is_helm(a) and role != "plan":
            raise HelmRole(f"{aid} (Opus) only plans; it may not {role}")
        return a

    def check_roles(self) -> None:
        self.need(self.merge_id, "merge")
        if self.checker_id:
            self.need(self.checker_id, "check")
        if self.arm in ("C", "D"):
            self.need(self.planner_id, "plan")

    def tag(self, t: str) -> None:
        with self.lock:
            if t in TAGS and t not in self.tags:
                self.tags.append(t)

    def left(self) -> float:
        return self.budget_s - (self.clock() - self.t0)

    # ----- every adapter call goes through here -----
    def call(self, a, prompt: str, *, purpose: str, max_tokens: int, step: dict | None = None,
             timeout_s: float = 90, system: str = "", retry_cut: bool = True) -> dict:
        """One adapter call: logged, tokens counted per source (helm apart). Refused marks the job 'privacy'.
        F9: a reply cut off by its length (finish "length") is asked once more with more room."""
        if a.cost == "paid" and not self.allow_paid:
            raise PaidRefused(f"{a.id} is a paid model; cfg did not pick it for this task")
        if is_helm(a) and purpose != "plan":
            raise HelmRole(f"{a.id} (Opus) only plans; asked to {purpose}")
        sid = (step or {}).get("id")
        sent = system
        if self.context and purpose not in NO_CONTEXT and a.id != "code":
            sent = (system + "\n\n" + self.context).strip()
        try:
            self.no_secrets(prompt, sent)
            r = a.complete(prompt, max_tokens=max_tokens, timeout_s=timeout_s, system=sent)
        except adapters_mod.Refused:
            self.privacy_hit = True
            self.tag("privacy")
            self.log.event("refused", device=a.id, purpose=purpose, step=sid)
            raise
        except Exception as e:
            self.log.event("error", device=a.id, purpose=purpose, step=sid, error=f"{type(e).__name__}: {e}"[:300])
            raise
        source = "helm" if is_helm(a) else a.id
        with self.lock:
            self.simulated = self.simulated or bool(r.get("simulated"))
            if purpose == "step":
                self.devices_used.add(a.id)
            self.log.tokens(source, r.get("tokens_in"), r.get("tokens_out"))
        self.log.event("call", device=a.id, purpose=purpose, step=sid, step_kind=(step or {}).get("kind"),
                       model=r.get("model"), seconds=r.get("seconds"), simulated=r.get("simulated"),
                       finish=r.get("finish"))
        if retry_cut and r.get("finish") == "length" and a.id != "code":
            room = self.more_room(a, max_tokens)
            if room > int(max_tokens):
                self.log.event("retry_cut", device=a.id, purpose=purpose, step=sid, max_tokens=room)
                return self.call(a, prompt, purpose=purpose, max_tokens=room, step=step, timeout_s=timeout_s,
                                 system=system, retry_cut=False)
        return r

    @staticmethod
    def more_room(a, max_tokens: int) -> int:
        """The room for the one retry of a cut-off reply: CUT_GROW times as much, within the adapter's caps."""
        try:
            cap = int((a.caps() or {}).get("max_tokens") or MAX_ROOM)
        except Exception:                               # noqa: BLE001 - an adapter without caps: the contract's cap
            cap = MAX_ROOM
        return max(int(max_tokens), min(int(max_tokens) * CUT_GROW, max(cap, int(max_tokens))))

    def no_secrets(self, prompt: str, system: str = "") -> None:
        """Last stop before any model: a personal slot value (kept on the N30) in the text refuses the call."""
        hay = prompt + "\n" + system
        if _has_secret(hay, self.secrets):
            raise adapters_mod.Refused("split: a personal slot value was in the text; nothing was sent")

    # ----- solo (arms A and B, and the fallback) -----
    def solo(self, a, goal: str) -> str:
        if a is None:
            self.tag("route")
            return ""
        try:
            with self.phone_gate().slot(a.id):
                r = self.call(a, goal, purpose="solo", max_tokens=min(SOLO_TOKENS, int(a.caps().get("max_tokens") or
                                                                                    SOLO_TOKENS)),
                              timeout_s=max(30.0, min(300.0, self.left())), system=SOLO_SYSTEM)
        except adapters_mod.Refused:
            return ""
        except Exception:                               # noqa: BLE001 - down or out of quota: an honest empty answer
            self.tag("route")
            return ""
        return r.get("text", "").strip()

    def phone_gate(self) -> PhoneGate:
        """The power gate for phones: the one passed in, else waves' real gate once a phone is in play."""
        if self.gate is None and any(getattr(a, "phone", False) for a in self.ads.values()):
            self.gate = scheduler.default_gate(log=None)
        return PhoneGate(self.gate, self.ads)

    # ----- checker -----
    def checker_for(self, worker_ids=()):
        """A checker of another family than the worker (never helm, never code, never the worker itself)."""
        if self.checker_id:
            a = self.need(self.checker_id, "check")
            return None if a is None or a.id in worker_ids else a
        fams = {family_of(self.ads[w]) for w in worker_ids if w in self.ads}
        pool = [a for a in self.ads.values() if "check" in a.roles and not is_helm(a) and a.family != "code"
                and a.size_b > 0 and a.id not in worker_ids and family_of(a) not in fams]
        return max(pool, key=lambda a: (a.size_b, a.id)) if pool else None

    def ask_fn(self, a, purpose: str, max_tokens: int, step: dict | None = None):
        def ask(prompt, n=None):
            return self.call(a, prompt, purpose=purpose, max_tokens=int(n or max_tokens), step=step).get("text", "")
        return ask

    # ----- executing one copy of a step (called by the scheduler, in a worker thread) -----
    def execute(self, s: dict, device: str, copy: int) -> dict:
        step = self.full_steps.get(s["id"], s)
        if device == "code" or step.get("code_able"):
            return self.run_code(step)
        a = self.ads[device]
        prompt = contract.render(step, self.dep_answers(step))
        self.log.event("start", step=step["id"], step_kind=step["kind"], device=device, copy=copy)
        try:
            r = self.call(a, prompt, purpose="step", step=step, max_tokens=int(step["output"]["max_tokens"]),
                          timeout_s=float(step.get("timeout_s") or 90))
        except adapters_mod.Refused as e:
            return {"ok": False, "answer": "", "vote_key": None, "retryable": False, "why": f"privacy: {e}"}
        chk = self.checker_for([device])
        v = verify.verify_step(step, r.get("text", ""), finish=r.get("finish"),
                               ask_checker=self.ask_fn(chk, "check", CHECK_TOKENS, step) if chk else None,
                               code_settles=os.environ.get("GEEG_SPLIT_CODE_SETTLES") == "1")
        text = answer_text(v["value"]) if v["ok"] else ""
        self.log.event("result", step=step["id"], step_kind=step["kind"], device=device, copy=copy, ok=v["ok"],
                       seconds=r.get("seconds"), why=v["why"], red_flag=v["red_flag"], answer=text[:2000])
        with self.lock:
            self.copies.setdefault(step["id"], []).append(
                {"device": device, "ok": v["ok"], "answer": text, "vote_key": v["vote_key"],
                 "code_verified": v["code_verified"], "checker": v["checker"], "why": v["why"]})
        return {"ok": v["ok"], "answer": text, "vote_key": v["vote_key"] if v["ok"] else None,
                "retryable": not v["ok"], "why": v["why"], "seconds": r.get("seconds"),
                "tokens_out": r.get("tokens_out", 0)}

    def run_code(self, step: dict) -> dict:
        code = step.get("code") or {}
        self.log.event("start", step=step["id"], step_kind=step["kind"], device="code")
        try:
            if "code" in self.ads:
                text = self.call(self.ads["code"], json.dumps({"op": code.get("op"), "args": code.get("args") or {}}),
                                 purpose="code", step=step, max_tokens=1).get("text", "")
            else:
                text = codeops.run(code.get("op"), code.get("args") or {})
        except Exception as e:                          # noqa: BLE001 - bad args: the step fails, not the job
            self.log.event("result", step=step["id"], device="code", ok=False, why=str(e)[:200])
            return {"ok": False, "answer": "", "vote_key": None, "retryable": False, "why": f"code: {e}"}
        why = ""
        try:
            d = json.loads(text)
            if isinstance(d, dict) and d.get("error"):
                why = f"code: {d['error']}"
        except ValueError:
            pass
        ok = not why
        self.log.event("result", step=step["id"], step_kind=step["kind"], device="code", ok=ok, why=why,
                       answer=text[:2000])
        with self.lock:
            self.copies.setdefault(step["id"], []).append(
                {"device": "code", "ok": ok, "answer": text, "vote_key": text, "code_verified": ok, "checker": None,
                 "why": why})
        return {"ok": ok, "answer": text if ok else "", "vote_key": text if ok else None, "retryable": False,
                "why": why}

    def dep_answers(self, step: dict) -> dict:
        """The verified answers of the step's deps, cut to fit its limits.ctx_tokens with room for the reply."""
        with self.lock:
            got = {d: self.answers[d] for d in step.get("deps") or [] if d in self.answers}
        ctx = int((step.get("limits") or {}).get("ctx_tokens") or 2048)
        out_tokens = min(int((step.get("output") or {}).get("max_tokens") or 300), ctx // 2)
        room = (ctx - out_tokens) * CHARS_PER_TOKEN - len(contract.render(step, {})) - len(self.context)
        return fit_context(got, max(400, room))

    def on_step(self, sid: str, status: str, answer) -> None:
        if status != "done":
            return
        with self.lock:
            cs = [c for c in self.copies.get(sid, []) if c["ok"]]
            win = next((c for c in cs if c["answer"] == answer), cs[0] if cs else None)
            key = win["vote_key"] if win else None
            agree = [c for c in cs if c["vote_key"] == key]
            v = {"ok": True, "answer": answer if answer is not None else "", "votes": len(agree),
                 "against": len(cs) - len(agree),
                 "code_verified": any(c["code_verified"] for c in agree),
                 "checker": True if any(c["checker"] is True for c in agree) else
                 (False if any(c["checker"] is False for c in agree) else None),
                 "by": sorted({c["device"] for c in agree})}
            self.verified[sid] = v
            self.answers[sid] = v["answer"]
        self.log.event("step", step=sid, status="pass", verified=v)

    # ----- the no-leader rule (design 8: the higher tier picks, it never writes) -----
    def settle(self, sid: str, why: str) -> None:
        cs = [c for c in self.copies.get(sid, []) if c["ok"]]
        if not cs:
            return
        groups: dict = {}
        for c in cs:
            g = groups.setdefault(c["vote_key"], {"answer": c["answer"], "vote_key": c["vote_key"], "votes": 0,
                                                  "code_verified": False, "checker": None, "tier": 0})
            g["votes"] += 1
            g["code_verified"] = g["code_verified"] or c["code_verified"]
            if c["checker"] is not None:
                g["checker"] = c["checker"] if g["checker"] is None else (g["checker"] and c["checker"])
        pick = self.pick_fn()
        res = verify.resolve(list(groups.values()), pick=pick)
        self.tag("vote")
        w = res["winner"]
        if w:
            v = {"ok": True, "answer": w["answer"], "votes": w["votes"], "against": len(cs) - w["votes"],
                 "code_verified": w["code_verified"], "checker": w["checker"], "rule": res["rule"]}
        else:
            v = {"ok": True, "answer": "", "unsure": True, "options": res["options"], "votes": 0,
                 "rule": res["rule"]}
        self.verified[sid] = v
        self.log.event("vote", step=sid, status="unsure" if v.get("unsure") else "done", why=why, verified=v)

    def pick_fn(self):
        a = self.ads.get(self.merge_id)
        if a is None:
            return None

        def pick(options):
            listed = "\n\n".join(f"[{i}] {str(o)[:600]}" for i, o in enumerate(options, 1))
            text = self.call(a, "Small models gave different answers to the same step. Which one is right? Reply "
                                "with only its number, or 0 if you cannot tell.\n\n" + listed,
                             purpose="pick", max_tokens=PICK_TOKENS).get("text", "")
            digits = "".join(ch for ch in text.strip()[:4] if ch.isdigit())
            n = int(digits) if digits else 0
            return n - 1 if 1 <= n <= len(options) else None
        return pick

    # ----- the split pipeline -----
    def make_plan(self, card: dict, secrets_=()) -> dict | None:
        planner = self.ads.get(self.planner_id) or self.ads.get("L1")
        fallback = self.ads.get("L1") if planner is not None and planner.id != "L1" else None

        def ask(prompt):
            try:
                return self.call(planner, prompt, purpose="plan", max_tokens=PLAN_TOKENS).get("text", "")
            except adapters_mod.Refused:
                raise
            except Exception as e:                      # Opus cap reached: L1 plans (design 12)
                if fallback is None:
                    raise
                self.log.event("plan_fallback", device=planner.id, why=str(e)[:200])
                return self.call(fallback, prompt, purpose="plan", max_tokens=PLAN_TOKENS).get("text", "")

        def est(s):
            if s.get("code_able"):
                return 1.0
            c = self.reg.candidates(s["kind"], s["size"], include_leased=True)
            return min((self.reg.expected_seconds(d, s) for d in c), default=60.0)

        p, events = plan.make(card, ask if planner is not None else None, secrets=secrets_,
                              expected_answer=self.expected_answer, est_seconds=est, screen=_screen(),
                              planner=self.planner_id if planner is not None else "L1")
        for ev in events:
            self.log.event("plan_check", **{k: v for k, v in ev.items() if k != "event"}, what=ev.get("event"))
        self.plan_why = "" if p is not None else plan.why_refused(events)
        return p

    def run_steps(self, p: dict, kept: dict | None = None) -> dict:
        """Schedule the plan's steps that are not already verified (kept from an earlier run)."""
        kept = kept or {}
        self.full_steps = {s["id"]: s for s in p["steps"]}
        for sid, v in kept.items():
            self.verified[sid] = v
            self.answers[sid] = v.get("answer", "")
        todo = []
        for s in p["steps"]:
            if s["id"] in kept:
                continue
            s2 = dict(s)
            s2["deps"] = [d for d in s.get("deps") or [] if d not in kept]
            todo.append(s2)
        if not todo:
            return {"steps": {}, "seconds": 0.0, "timeline": []}
        sch = scheduler.Scheduler(self.reg, gate=self.phone_gate())
        out = sch.run({**p, "steps": todo}, self.execute, budget_s=max(1.0, self.left()), on_step=self.on_step)
        for sid, r in out["steps"].items():
            if r["status"] == "done":
                continue
            why = r.get("why") or ""
            if why == "no leader":
                self.settle(sid, why)
            elif why == "budget":
                self.tag("time")
            elif why.startswith("dep "):
                pass
            elif "privacy" in why:
                self.tag("privacy")
            elif why == "no device":
                self.tag("route")
            else:
                self.tag("step")
            if sid not in self.verified:
                self.log.event("step", step=sid, status="fail", why=why)
        if any(why_dead(t) for t in out.get("timeline") or []):
            self.tag("route")
        return out

    def final_check(self, goal: str, text: str, p: dict | None = None) -> bool | None:
        return self.check_answer(goal, text, p)[0]

    def check_answer(self, goal: str, text: str, p: dict | None = None) -> tuple[bool | None, str]:
        """The last check of the merged answer -> (ok, why). Cheapest first: hard check, the word limit the job
        sets, the case's tests (they decide), the code steps' own tests on the merged code, then a checker that
        sees the job's constraints and acceptance rules. A checker that fails only over trivia is "not sure"."""
        p = p or {"goal": goal}

        def done(ok, why):
            self.log.event("check", status={True: "pass", False: "fail"}.get(ok, "unsure"), why=str(why)[:300])
            return ok, why

        why = verify.hard_check(text)
        if why:
            return done(False, why)
        limit = merge.word_limit(p)
        if limit and merge.prose_words(text) > limit:
            return done(False, f"{merge.prose_words(text)} words; the job allows at most {limit}")
        if self.tests:
            r = json.loads(codeops.run("exec_tests", {"code": codeops.extract_code(text), "tests": self.tests}))
            return done(bool(r.get("pass")), "case tests" + ("" if r.get("pass") else ": " + r.get("out", "")[-600:]))
        own = merge.acceptance_tests(p) if (p.get("merge") or {}).get("style") == "code" else ""
        if own:
            r = json.loads(codeops.run("exec_tests", {"code": codeops.extract_code(text), "tests": own}))
            if not r.get("pass"):
                return done(False, "the steps' tests fail on the merged code: " + r.get("out", "")[-600:])
        merger = self.ads.get(self.merge_id)
        chk = self.checker_for([merger.id] if merger else [])
        if chk is None:
            return (done(True, "the steps' tests pass on the merged code") if own else (None, "no checker"))
        rules = merge.constraints(p) + merge.accept(p)
        task = {"title": goal, "inputs": {"text": ("The whole answer must keep:\n" + "\n".join(f"- {c}" for c in rules))
                                          if rules else ""}}
        ok, why = verify.checker(task, text, self.ask_fn(chk, "check", CHECK_TOKENS))
        return done(ok, why)

    def repair(self, p: dict, text: str, why: str) -> str:
        """F2: one repair pass: the failure goes back to the merge model once. "" when it could not answer."""
        merger = self.ads.get(self.merge_id)
        if merger is None or self.left() <= 0:
            return ""
        n = MAX_ROOM if (p.get("merge") or {}).get("style") == "code" or "```" in text else MERGE_TOKENS
        try:
            fixed = self.call(merger, merge.repair_prompt(p, text, why, n), purpose="merge",
                              max_tokens=n).get("text", "").strip()
        except Exception as e:                          # noqa: BLE001 - no repair: the fallback stays
            self.log.event("repair", status="fail", why=f"{type(e).__name__}: {e}"[:200])
            return ""
        self.log.event("repair", status="done", why=str(why)[:300])
        return fixed

    def split(self, card: dict, p: dict | None, kept: dict | None = None) -> dict:
        """Plan (unless given), run, merge, final check, fallback. -> part of the report."""
        if p is None:
            p = self.make_plan(card, secrets_=self.secrets)
            if p is None:
                self.tag("plan")
                reason = self.plan_why or "no plan"
                self.log.event("fallback", status="fallback", why=f"no valid plan: {reason}"[:700], reason=reason)
                return {"plan": None, "answer": self.solo(self.ads.get(self.merge_id), card["goal"]), "score": None,
                        "fallback": True, "unsure": False}
            p = self.attach_rules(p, card)
            self.log.event("plan", plan=p, steps=len(p["steps"]))
        else:
            p = self.attach_rules(p, card)
        self.run_steps(p, kept)
        merger = self.ads.get(self.merge_id)
        text, merged_ok = "", True
        try:
            if any(merge._usable(v) for v in self.verified.values()):
                m = merge.merge(p, self.verified, self.ask_fn(merger, "merge", MERGE_TOKENS), max_tokens=MERGE_TOKENS)
                text = m["text"]
                self.log.event("merge", status="done", calls=m["calls"], pieces=m["pieces"])
            else:
                merged_ok = False
        except adapters_mod.Refused:
            merged_ok = False
        except Exception as e:                          # noqa: BLE001 - the merge model failed: solo fallback
            merged_ok = False
            self.tag("merge")
            self.log.event("merge", status="fail", why=f"{type(e).__name__}: {e}"[:200])
        final_ok, why = self.check_answer(card["goal"], text, p) if merged_ok else (False, "no merge")
        if final_ok is False and merged_ok and text.strip():
            fixed = self.repair(p, text, why)            # F2: one repair pass before any fallback
            if fixed:
                ok2, why2 = self.check_answer(card["goal"], fixed, p)
                if ok2 is not False:
                    text, final_ok = fixed, ok2
        if final_ok is False and merged_ok:
            self.tag("check")
        sc = merge.score(p, self.verified, card.get("deliverables"), text)
        unsure = any(v.get("unsure") for v in self.verified.values())
        fb = merge.should_fallback(sc, final_ok, self.left())
        if fb:
            if self.left() <= 0:
                self.tag("time")
            if sc < 0.5 and not self.tags:
                self.tag("step")
            self.log.event("fallback", status="fallback", score=sc, why="score, check or time")
            text = self.solo(merger, card["goal"])
        return {"plan": p, "answer": text, "score": sc, "fallback": fb, "unsure": unsure}

    @staticmethod
    def attach_rules(p: dict, card: dict) -> dict:
        """The card's whole-answer constraints travel with the plan to the merge and the final check (F2)."""
        cs = [str(c) for c in (card or {}).get("constraints") or [] if str(c).strip()]
        if cs:
            p = dict(p)
            p["constraints"] = list(dict.fromkeys(list(p.get("constraints") or []) + cs))
        return p

    # ----- the report -----
    def report(self, *, route: str, card: dict | None, part: dict, slots: dict) -> dict:
        totals = {k: {"in": v["in"], "out": v["out"]} for k, v in self.log.totals.items() if k != "helm"}
        helm = self.log.totals.get("helm") or {"in": 0, "out": 0}
        p = part.get("plan")
        steps = {}
        for s in (p or {}).get("steps") or []:
            v = self.verified.get(s["id"])
            steps[s["id"]] = {"status": "done" if v and not v.get("unsure") else ("unsure" if v else "failed"),
                              **({k: v.get(k) for k in ("answer", "votes", "code_verified", "checker", "by")} if v else {})}
        seconds = round(self.clock() - self.t0, 2)
        rep = {"job": self.job, "arm": self.arm, "route": route, "plan": p, "steps": steps,
               "answer": intake.fill(part.get("answer") or "", slots), "score": part.get("score"),
               "unsure": bool(part.get("unsure")) or not (part.get("answer") or "").strip(),
               "fallback": bool(part.get("fallback")), "seconds": seconds, "tokens": totals,
               "helm_tokens": {"in": helm["in"], "out": helm["out"]}, "simulated": self.simulated,
               "explain": merge.explain(p, self.verified, sorted(self.devices_used), seconds) if p else
               ("Answered alone." if self.arm in ("A", "B") else "No plan; the laptop answered alone."),
               "tags": list(self.tags), "needs_yes": list((card or {}).get("needs_yes") or []),
               "job_dir": str(self.dir)}
        safe = {k: v for k, v in rep.items() if k != "answer"}           # the filled answer never goes to disk
        self.log.event("done", status="fallback" if rep["fallback"] else "done", score=rep["score"],
                       steps=len(steps), seconds=seconds, report=safe, answer=part.get("answer") or "")
        return rep


def _has_secret(text: str, secrets_) -> bool:
    return any(v and len(str(v)) >= 2 and re.search(r"(?<!\w)" + re.escape(str(v)) + r"(?!\w)", text, re.I)
               for v in secrets_)


def safe_context(context: str, secrets_) -> str:
    """The case context without any line that holds a personal slot value (those stay on the N30)."""
    return "\n".join(ln for ln in str(context or "").splitlines() if not _has_secret(ln, secrets_)).strip()


def why_dead(ev: dict) -> bool:
    w = str(ev.get("why") or "")
    return ev.get("event") == "result" and ("ConnectionError" in w or "TimeoutError" in w or "URLError" in w)


# ---------- entry points ----------
def run_task(text_or_card, adapters: dict, *, registry=None, names=(), arm: str = "D", planner_id: str = "L1",
             merge_id: str = "L1", checker_id: str | None = None, budget_s: float | None = None, job_dir=None,
             expected_answer=None, outbox=None, gate=None, tests: str | None = None, allow_paid: bool = False,
             slots: dict | None = None, job_id: str | None = None, context: str = "", clock=time.monotonic) -> dict:
    """Run one task in one arm and return the report (see the module docstring). text_or_card: the raw request
    (names are scrubbed here) or an already scrubbed task.v1 card (pass its slot map as slots to fill back).
    context: what the case takes for granted on the phone (split/casectx.py: saved facts, the phone's tools); it
    goes into the system text of every model call of the job, minus any line holding a personal slot value."""
    job = Job(adapters, arm=arm, registry_=registry, planner_id=planner_id, merge_id=merge_id,
              checker_id=checker_id, budget_s=budget_s, job_id=job_id, job_dir=job_dir,
              expected_answer=expected_answer, outbox=outbox, gate=gate, tests=tests, allow_paid=allow_paid,
              clock=clock)
    slots = dict(slots or {})
    if isinstance(text_or_card, dict):
        contract.check_card(text_or_card)
        card = dict(text_or_card)
        goal = card["goal"]
    else:
        goal, found = intake.scrub(str(text_or_card), names)
        slots.update(found)
        card = None
    job.secrets = tuple(slots.values())
    job.context = safe_context(context, job.secrets)
    if job.arm in ("A", "B"):
        route = "SOLO_N30" if job.arm == "A" else "SOLO_LAPTOP"
        job.log.event("job", arm=job.arm, route=route, goal=goal, budget_s=job.budget_s,
                      params=_params(job, tests))
        worker = smallest_worker(job.ads, allow_paid) if job.arm == "A" else job.need("L1", "answer")
        text = job.solo(worker, goal)
        return job.report(route=route, card=card, part={"answer": text}, slots=slots)
    if card is None:
        card = intake.make_card(goal, id=job.job, budget_s=job.budget_s, test_arm=job.arm)
    job.budget_s = float(budget_s or card.get("budget_s") or 300)
    if job.reg is None:
        job.reg = build_registry(job.ads, allow_paid)
    job.log.event("job", arm=job.arm, route=card["route"], card=card, budget_s=job.budget_s,
                  params=_params(job, tests))
    part = job.split(card, None)
    return job.report(route=card["route"], card=card, part=part, slots=slots)


def _params(job: Job, tests) -> dict:
    return {"planner_id": job.planner_id, "merge_id": job.merge_id, "checker_id": job.checker_id,
            "expected_answer": job.expected_answer, "tests": tests, "allow_paid": job.allow_paid,
            **({"context": job.context} if job.context else {})}


def resume(job_dir, adapters: dict, *, slots: dict | None = None, registry=None, outbox=None, gate=None,
           budget_s: float | None = None, clock=time.monotonic) -> dict:
    """Finish a job whose job.jsonl has no "done" event: the same card and plan, the verified steps kept, the
    rest run again. A finished job returns its saved report. The raw request is never saved, so pass the slot
    map (kept on the N30) as slots to get the personal words back in the answer."""
    evs = splitlog.load(job_dir)
    done = next((e for e in reversed(evs) if e.get("kind") == "done"), None)
    first = next((e for e in evs if e.get("kind") == "job"), None)
    if first is None:
        raise ValueError(f"{job_dir}: no job event, nothing to resume")
    if done is not None:
        rep = dict(done.get("report") or {})
        rep["answer"] = intake.fill(done.get("answer") or "", slots or {})
        return rep
    prm = first.get("params") or {}
    job = Job(adapters, arm=first.get("arm", "D"), registry_=registry, planner_id=prm.get("planner_id", "L1"),
              merge_id=prm.get("merge_id", "L1"), checker_id=prm.get("checker_id"),
              budget_s=budget_s or first.get("budget_s"), job_id=first.get("job"), job_dir=job_dir,
              expected_answer=prm.get("expected_answer"), outbox=outbox, gate=gate, tests=prm.get("tests"),
              allow_paid=bool(prm.get("allow_paid")), clock=clock)
    job.secrets = tuple((slots or {}).values())
    job.context = safe_context(prm.get("context") or "", job.secrets)
    job.log.event("resume", events=len(evs))
    if job.arm in ("A", "B") or not first.get("card"):
        goal = first.get("goal") or (first.get("card") or {}).get("goal", "")
        worker = smallest_worker(job.ads, job.allow_paid) if job.arm == "A" else job.need("L1", "answer")
        return job.report(route=first.get("route", "SOLO_LAPTOP"), card=None,
                          part={"answer": job.solo(worker, goal)}, slots=slots or {})
    card = first["card"]
    p = next((e.get("plan") for e in reversed(evs) if e.get("kind") == "plan" and e.get("plan")), None)
    kept = {e["step"]: e["verified"] for e in evs
            if e.get("kind") == "step" and e.get("status") == "pass" and isinstance(e.get("verified"), dict)}
    if job.reg is None:
        job.reg = build_registry(job.ads, job.allow_paid)
    if p is not None:
        job.log.event("plan_kept", steps=len(p["steps"]), kept=sorted(kept))
    part = job.split(card, p, kept)
    return job.report(route=card["route"], card=card, part=part, slots=slots or {})


# ---------- CLI ----------
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m split.splitrun", description="Run one task through the swarm split.")
    ap.add_argument("text")
    ap.add_argument("--profile", default="groq_haiku")
    ap.add_argument("--config", default=None, help="adapters.json (default: the one next to this file)")
    ap.add_argument("--arm", default="D", choices=ARMS)
    ap.add_argument("--names", action="append", default=[], help="personal names to keep private (repeatable)")
    ap.add_argument("--budget", type=float, default=300)
    ap.add_argument("--job-dir", default=None)
    ap.add_argument("--allow-paid", action="store_true", help="cfg picked a paid model for this task")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--dry", action="store_true", help="scripted Fake adapters, offline; the answer is simulated")
    a = ap.parse_args(argv)
    if a.dry:
        from .splitarms import dry_adapters             # here, not at the top: splitarms imports this module
        ads = dry_adapters()
    else:
        ads = adapters_mod.load(a.config, a.profile)
    names = [n.strip() for x in a.names for n in x.split(",") if n.strip()]
    rep = run_task(a.text, ads, names=names, arm=a.arm, budget_s=a.budget, job_dir=a.job_dir,
                   allow_paid=a.allow_paid)
    if a.json:
        print(json.dumps(rep, indent=1, ensure_ascii=False, default=str))
    else:
        print(rep["answer"])
        print()
        print(rep["explain"] + (" (stand-in models: simulated)" if rep["simulated"] else ""))
        if rep["tags"]:
            print("tags: " + ", ".join(rep["tags"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
