"""Swarm split: the always-on testing loop on cfg's Claude API dev credit (docs/SWARM_SPLIT_DESIGN.md section 11,
cfg's order of Dec 16: "create the testing loop that it can constantly do as test runs on different models").

In plain words, over and over:

    1. pick the next run from the matrix: a model mix (profile in split/adapters.json: the mixes, and one
       subject_<model> profile per test subject in split/models.py) x arms (A, B, C, D) x a slice of the bank (one
       area's level 4-5 cases, or the regression cases in evalloop/failures.jsonl). Never-run and long-unrun
       combos come first, weighted toward areas that pass least and slices where the model mixes disagree.
       Deterministic for a given history.
    2. check the API is usable. There is no spending cap of ours (cfg's order: maximize use); a paid run is
       refused only when the claudeapi module is missing, its ledger can't be read or says nothing is left, after
       a "credit_out" (BudgetExhausted) until the next day, or for 15 minutes after a "rate_limited" stop.
       Groq-only runs cost $0 and always may go (Groq pacing as in splitarms).
    3. run it with splitarms.run_arms (rows in <runs-dir>/<run>/split_results.jsonl, the same rows as the batch
       loop, plus "profile" and "combo"), then read the real spend from claudeapi.spent("split-loop") (metered for
       the reports) and correct that combo's per-case estimate (EWMA).
    4. write one line to <runs-dir>/loop_history.jsonl and sleep (120 s by default).

Safety: C:\\Geeg\\split\\loop.stop ends the loop; loop.pause holds it; a heavy.lock held by someone else whose
'what' names a batch or a bake holds it too (API and Groq runs use no GPU, so other heavy jobs don't). If claudeapi
raises BudgetExhausted (credit or its ledger cap) mid-run, the paid run stops cleanly (finished rows and the
history line, stopped "credit_out", are kept), paid runs pause, and the free Groq-only runs go on; the loop
reports and never crashes on it. RateLimited: the run stops ("rate_limited") and paid runs back off. While
l1.off is there, the live-device mix's L1 is the l1_standin role (Haiku 5.5), never the laptop 9B model directly. Nothing
personal: the bank is made-up data and every API call still goes through the adapters' privacy guard. This loop
never changes the bank, rubrics, rules or code.

CLI:
    python -m split.devloop --once [--dry]                 one run, then the report
    python -m split.devloop --loop [--matrix default|api|groq|subjects] [--dry]
    python -m split.devloop --report [--since 2026-12-16]
--dry: offline (fakeclaude + splitarms' scripted adapters), fake money, a temp runs folder unless --runs-dir.
Standard library only.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
import time
from pathlib import Path

from . import adapters as adapters_mod
from . import models, splitarms, splitrun

TAG = "split-loop"
HISTORY = "loop_history.jsonl"
PROFILES = ("claude_haiku_all", "claude_mix", "groq_then_claude", "local_live_api_plan")
SUBJECT_PROFILES = tuple(models.subject_profile(m) for m in models.SUBJECTS)
GROQ_ONLY_FROM = "groq_then_claude"
# No money caps (cfg). max_runs_day 0 = no limit on runs either.
DEFAULTS = {"max_runs_day": 0, "sleep_s": 120.0, "cases_per_run": 3, "ewma_alpha": 0.3, "batch": False,
            "chain_api_share": 0.5, "with_devices": False, "budget_s": 300.0, "rpm": 9.0,
            "rate_backoff_s": 900.0}
LOCK_STALE_S = 45 * 60              # heavylock.STALE_S
TIE_POINTS = 5.0                    # a cheaper mix within 5 points of a pricier one "ties" it
TIE_MIN_N = 3                       # graded cases each side before a tie is worth asking about

# $ per 1M tokens (in, out), from split/models.py. Message Batches are half price (batch flag).
PRICES = {m: models.price(m) for m in models.MODELS}
BATCH_DISCOUNT = 0.5
# Calls per case per arm, by role (split runs: about three steps, each checked, plus plan and merge).
CALLS = {"A": {"worker": 1}, "B": {"L1": 1}, "C": {"helm": 1, "worker": 3, "X1": 3, "L1": 2},
         "D": {"L1": 3, "worker": 3, "X1": 3}}
# Average tokens per call (in, out) by role; Opus's out includes its thinking (it can't be turned off).
TOKENS = {"worker": (900, 300), "L1": (1200, 400), "X1": (700, 60), "helm": (1500, 1500)}
ROLE_IDS = {"worker": ("V1", "P1"), "L1": ("L1",), "X1": ("X1",), "helm": ("helm",)}


class StopRun(BaseException):
    """Ends a run between cases (BaseException, so splitarms' per-case `except Exception` lets it through)."""


# ---------- time ----------
def day_of(t: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(t))


def iso(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(t))


# ---------- config and prices ----------
def read_config(path=None) -> dict:
    return json.loads(Path(path or adapters_mod.DEFAULT_CONFIG).read_text(encoding="utf-8"))


def _entry(prof: dict, aid: str) -> dict | None:
    t = prof.get("templates") or {}
    for e in prof.get("adapters") or []:
        if e.get("id") == aid:
            return {**t.get(e["use"], {}), **e} if "use" in e else dict(e)
    return None


def _member(prof: dict, m: dict) -> dict:
    return {**(prof.get("templates") or {}).get(m.get("use"), {}), **m}


def role_models(prof: dict, *, chain_share: float = 0.5) -> dict:
    """{role: (api model or None, share of calls that reach it)} for worker, L1, X1 and helm. A chain whose first
    member is free gets chain_share (the EWMA corrects it from real spend)."""
    out = {}
    for role, ids in ROLE_IDS.items():
        e = next((x for x in (_entry(prof, i) for i in ids) if x), None)
        model, share = None, 0.0
        if e and e.get("type") == "claude_api":
            model, share = e.get("model"), 1.0
        elif e and e.get("type") == "chain":
            ms = [_member(prof, m) for m in e.get("members") or []]
            api = [m for m in ms if m.get("type") == "claude_api"]
            if api:
                model = api[-1].get("model")
                share = 1.0 if ms[0].get("type") == "claude_api" else chain_share
        out[role] = (model, share)
    return out


def uses_api(prof: dict) -> bool:
    return any(m for m, s in role_models(prof).values() if m and s > 0)


def call_usd(model: str | None, tin: int, tout: int, batch: bool = False) -> float:
    return models.cost_usd(model, tin, tout, batch=batch)


def arm_case_usd(prof: dict, arm: str, *, batch: bool = False, chain_share: float = 0.5) -> float:
    """The price-table cost of one case in one arm."""
    rm = role_models(prof, chain_share=chain_share)
    usd = 0.0
    for role, n in CALLS[arm].items():
        model, share = rm.get(role, (None, 0.0))
        usd += n * share * call_usd(model, *TOKENS[role], batch=batch)
    return usd


# ---------- the matrix ----------
def failure_ids(path=None) -> list[str]:
    """Case ids named in evalloop/failures.jsonl ("cases" lists and "regression" comma lists)."""
    f = Path(path) if path else splitarms.EVALLOOP / "failures.jsonl"
    ids: list[str] = []
    try:
        lines = f.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for line in lines:
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if not isinstance(d, dict):
            continue
        got = list(d.get("cases") or []) + [x.strip() for x in str(d.get("regression") or "").split(",")]
        for x in got:
            if isinstance(x, str) and x and x not in ids:
                ids.append(x)
    return ids


def combo(profile: str, arms, slice_: str, *, groq_only: bool = False, needs_devices: bool = False) -> dict:
    arms = "".join(arms)
    label = profile + ("+groq-only" if groq_only else "")
    return {"key": f"{label}|{arms}|{slice_}", "label": label, "profile": profile, "arms": arms, "slice": slice_,
            "groq_only": groq_only, "needs_devices": needs_devices}


def build_matrix(cases: list[dict], *, name: str = "default", config: dict | None = None,
                 regression_ids=()) -> list[dict]:
    """default: every API mix and every subject_<model> profile x arms ABCD x each level 4-5 area (and
    'regression'), plus Groq-only runs (groq_then_claude without its API members, arms ABD: no paid planner).
    api: without the Groq-only runs. groq: only them. subjects: only the subject profiles."""
    config = config or read_config()
    profs = config.get("profiles") or {}
    areas = sorted({str(c.get("area")) for c in cases if c.get("level") in (4, 5) and c.get("area")})
    have = {c.get("id") for c in cases}
    slices = [f"area:{a}" for a in areas] + (["regression"] if any(i in have for i in regression_ids) else [])
    out = []
    for s in slices:
        if name in ("default", "api"):
            for p in PROFILES:
                if p in profs:
                    out.append(combo(p, "ABCD", s, needs_devices=bool(profs[p].get("needs_devices"))))
        if name in ("default", "api", "subjects"):
            for p in SUBJECT_PROFILES:
                if p in profs:
                    out.append(combo(p, "ABCD", s))
        if name in ("default", "groq") and GROQ_ONLY_FROM in profs:
            out.append(combo(GROQ_ONLY_FROM, "ABD", s, groq_only=True))
    if not out:
        raise ValueError(f"matrix {name!r} is empty (names: default, api, groq, subjects)")
    return out


def slice_cases(all_cases: list[dict], slice_: str, regression_ids=()) -> list[dict]:
    if slice_ == "regression":
        ids = list(regression_ids)
        return sorted((c for c in all_cases if c.get("id") in ids), key=lambda c: ids.index(c["id"]))
    area = slice_.split(":", 1)[1]
    return [c for c in all_cases if c.get("area") == area and c.get("level") in (4, 5)]


def pick_cases(pool: list[dict], runs_before: int, k: int) -> list[dict]:
    """k cases, rotating through the slice run after run (deterministic)."""
    if not pool:
        return []
    k = min(k, len(pool))
    start = (runs_before * k) % len(pool)
    return [pool[(start + i) % len(pool)] for i in range(k)]


# ---------- history ----------
def read_history(runs_dir) -> list[dict]:
    f = Path(runs_dir) / HISTORY
    out = []
    try:
        lines = f.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for line in lines:
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if isinstance(d, dict):
            out.append(d)
    return out


def append_history(runs_dir, entry: dict) -> None:
    f = Path(runs_dir) / HISTORY
    f.parent.mkdir(parents=True, exist_ok=True)
    with f.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _passes(entry: dict) -> tuple[int, int]:
    n = p = 0
    for a in (entry.get("arms_pass") or {}).values():
        n += int(a.get("n") or 0)
        p += int(a.get("passes") or 0)
    return n, p


def slice_rates(history: list[dict]) -> dict:
    """{slice: pass rate 0..1 over every run of that slice}."""
    tot: dict = {}
    for e in history:
        n, p = _passes(e)
        t = tot.setdefault(e.get("slice"), [0, 0])
        t[0] += n
        t[1] += p
    return {s: p / n for s, (n, p) in tot.items() if n}


def disagreement(history: list[dict]) -> dict:
    """{slice: max - min pass rate (0..1) across model mixes}: where the mixes disagree, more runs tell more."""
    per: dict = {}
    for e in history:
        n, p = _passes(e)
        t = per.setdefault(e.get("slice"), {}).setdefault(e.get("label") or e.get("profile"), [0, 0])
        t[0] += n
        t[1] += p
    out = {}
    for s, labels in per.items():
        rates = [p / n for n, p in labels.values() if n]
        out[s] = (max(rates) - min(rates)) if len(rates) > 1 else 0.0
    return out


def pick_next(matrix: list[dict], history: list[dict], *, now: float, afford=None) -> dict | None:
    """The next combo: score = (1/(1+runs) + staleness) x (1 + weakness) x (1 + disagreement); ties go to the
    earlier combo in the matrix. staleness = hours since its last run / 24 (capped at 1; never run = 1),
    weakness = 1 - the slice's pass rate (unknown = 0.5). Combos afford() refuses are skipped."""
    runs, last = {}, {}
    for e in history:
        k = e.get("combo")
        runs[k] = runs.get(k, 0) + 1
        last[k] = max(last.get(k, 0.0), float(e.get("t_end") or 0))
    rates, dis = slice_rates(history), disagreement(history)
    best, best_score = None, None
    for c in matrix:
        if afford is not None and not afford(c):
            continue
        k = c["key"]
        stale = 1.0 if k not in last else min(max(0.0, now - last[k]) / 86400.0, 1.0)
        weak = 1.0 - rates.get(c["slice"], 0.5)
        score = round((1.0 / (1 + runs.get(k, 0)) + stale) * (1 + weak) * (1 + dis.get(c["slice"], 0.0)), 9)
        if best_score is None or score > best_score:
            best, best_score = c, score
    return best


# ---------- money ----------
def per_case_usd(c: dict, history: list[dict], config: dict, cfg: dict) -> float:
    """One case across the combo's arms: the price table, corrected by an EWMA of real cost per case."""
    if c.get("groq_only"):
        return 0.0
    prof = config["profiles"][c["profile"]]
    v = sum(arm_case_usd(prof, a, batch=cfg["batch"], chain_share=cfg["chain_api_share"]) for a in c["arms"])
    alpha = float(cfg["ewma_alpha"])
    for e in history:
        if e.get("combo") == c["key"] and not e.get("dry") and int(e.get("n_cases") or 0) > 0 and not e.get("stopped"):
            v = alpha * float(e.get("cost_usd") or 0.0) / int(e["n_cases"]) + (1 - alpha) * v
    return v


class Pacer:
    """Whether a paid run may start. No spending cap of ours: only "is the API usable?". api: the claudeapi module
    (or a stand-in), or None when it isn't installed."""

    def __init__(self, cfg: dict, api, *, dry: bool = False):
        self.cfg, self.api, self.dry = cfg, api, dry

    def today_spent(self, history: list[dict], now: float) -> float:
        d = day_of(now)
        return sum(float(e.get("cost_usd") or 0) for e in history if e.get("day") == d and bool(e.get("dry")) == self.dry)

    def total_spent(self, history: list[dict]) -> float:
        if self.api is not None:
            try:
                return float(self.api.spent(None))
            except Exception:                           # noqa: BLE001 - ledger unreadable: our own history
                pass
        return sum(float(e.get("cost_usd") or 0) for e in history if bool(e.get("dry")) == self.dry)

    def remaining(self) -> dict | None:
        """claudeapi.remaining(TAG) as a dict (only for reports and the usable check), or None if unreadable."""
        if self.api is None:
            return None
        try:
            r = self.api.remaining(TAG)
        except Exception:                               # noqa: BLE001
            return None
        return r if isinstance(r, dict) else {"total": float(r)}

    def held_back(self, history: list[dict], now: float) -> str | None:
        """A recent credit_out (until the next day) or rate_limited stop (rate_backoff_s) holds paid runs back."""
        today = day_of(now)
        for e in reversed(history):
            st = e.get("stopped") or ""
            if st == "credit_out" and e.get("day") == today:
                return "the Claude API credit (or claudeapi's ledger cap) ran out today (credit_out)"
            if st == "rate_limited" and now - float(e.get("t_end") or 0) < float(self.cfg["rate_backoff_s"]):
                return "backing off after a Claude API rate limit (rate_limited)"
        return None

    def can_start(self, est: float, history: list[dict], now: float) -> tuple[bool, str]:
        if est <= 0:
            return True, "free run"
        if self.api is None:
            return False, "the claudeapi module is not installed"
        held = self.held_back(history, now)
        if held:
            return False, held
        try:                                            # no paid run on a guess: the shared ledger must be readable
            float(self.api.spent(None))
            room = self.api.remaining(TAG)
        except Exception as e:                          # noqa: BLE001
            return False, f"the Claude API spend ledger can't be read ({type(e).__name__})"
        room = room if isinstance(room, dict) else {"total": room}
        out = [k for k, v in room.items() if v is not None and float(v) <= 0]
        if out:
            return False, f"claudeapi says nothing is left ({', '.join(out)})"
        return True, "ok"


class Meter:
    """The claudeapi module as one run sees it: every call tagged split-loop and counted (metering only, no cap).
    `exhausted` says why the API stopped answering: "credit_out" (BudgetExhausted) or "rate_limited"."""

    def __init__(self, api, tag: str = TAG):
        self._api, self.tag = api, tag
        self.used, self.calls, self.tokens_in, self.tokens_out = 0.0, 0, 0, 0
        self.exhausted: str | None = None
        self.BudgetExhausted = getattr(api, "BudgetExhausted", None) or _BudgetExhausted
        self.RateLimited = getattr(api, "RateLimited", None) or _RateLimited

    def complete(self, prompt, **kw):
        kw["tag"] = self.tag
        try:
            r = self._api.complete(prompt, **kw)
        except Exception as e:
            if isinstance(e, self.BudgetExhausted) or type(e).__name__ == "BudgetExhausted":
                self.exhausted = "credit_out"
            elif isinstance(e, self.RateLimited) or type(e).__name__ == "RateLimited":
                self.exhausted = self.exhausted or "rate_limited"
            raise
        self.calls += 1
        self.used += float((r or {}).get("cost_usd") or 0.0)
        self.tokens_in += int((r or {}).get("tokens_in") or 0)
        self.tokens_out += int((r or {}).get("tokens_out") or 0)
        return r

    def __getattr__(self, name):
        return getattr(self._api, name)


class _BudgetExhausted(RuntimeError):
    pass


_BudgetExhausted.__name__ = "BudgetExhausted"


class _RateLimited(RuntimeError):
    pass


_RateLimited.__name__ = "RateLimited"


def load_api():
    """The real claudeapi module, or None (and a reason) when it isn't installed yet."""
    try:
        return adapters_mod.load_claudeapi(), ""
    except adapters_mod.AdapterError as e:
        return None, str(e)


# ---------- adapters for one combo ----------
def _paid(a) -> bool:
    return getattr(a, "cost", "") == "paid_dev" or isinstance(a, adapters_mod.ClaudeApi)


def groq_only(ads: dict) -> dict:
    """The profile without its Claude API members: chains keep their free members, API-only adapters go."""
    out = {}
    for k, a in ads.items():
        if isinstance(a, adapters_mod.Chain):
            free = [m for m in a.members if not _paid(m)]
            if not free:
                continue
            a.members[:] = free
            out[k] = a
        elif not _paid(a):
            out[k] = a
    return out


def dry_ads(c: dict, config_path, meter) -> dict:
    """Offline adapters for a combo. API members answer through the fake (so the money path runs); everything
    else is splitarms' scripted Fake of the same id."""
    ads = splitarms.dry_adapters()
    if c.get("groq_only"):
        ads.pop("helm", None)
        return ads
    real = adapters_mod.load(config_path, c["profile"], api=meter)
    for k, a in real.items():
        if isinstance(a, adapters_mod.Chain):
            api = [m for m in a.members if isinstance(m, adapters_mod.ClaudeApi)]
            if api:
                m = api[-1]
                m.id, m.size_b, m.roles, m._simulated = k, a.size_b, set(a.roles), True
                ads[k] = m
        elif isinstance(a, adapters_mod.ClaudeApi):
            ads[k] = a
    return ads


def l1_standin(ads: dict, meter) -> dict:
    """While l1.off is there, a LaptopGate L1 becomes the l1_standin role (Haiku 5.5 through the API, simulated):
    the laptop model's own server is never called, and l1.off is left alone."""
    a = ads.get("L1")
    if isinstance(a, adapters_mod.LaptopGate) and adapters_mod.l1_off() and meter is not None:
        r = models.role("l1_standin")
        ads["L1"] = adapters_mod.ClaudeApi("L1", r["model"], effort=r["effort"], tag=TAG, api=meter, dev_ok=True,
                                           family=models.MODELS[r["model"]]["family"], size_b=a.size_b,
                                           roles=set(a.roles), simulated=True, stand_in_for="the 9B laptop model")
    return ads


def live_ads(c: dict, config_path, meter, rpm: float) -> dict:
    ads = adapters_mod.load(config_path, c["profile"], api=meter)
    if c.get("groq_only"):
        ads = groq_only(ads)
    ads = l1_standin(ads, meter)
    splitarms.pace(ads, splitarms.Pacer(rpm))
    return ads


def groq_ready(ads: dict) -> bool:
    """Every chain still has a member with quota today."""
    return all(a.current() is not None for a in ads.values() if isinstance(a, adapters_mod.Chain))


# ---------- the loop ----------
class DevLoop:
    def __init__(self, *, runs_dir, cases: list[dict], matrix: list[dict], config: dict, api=None, cfg: dict | None = None,
                 dry: bool = False, config_path=None, regression_ids=(), geeg_root=None, clock=time.time,
                 sleep=time.sleep, log=print, task_runner=None, job_root=None, ads_for=None):
        self.runs_dir, self.cases, self.matrix, self.config = Path(runs_dir), cases, matrix, config
        self.cfg = {**DEFAULTS, **(cfg or {})}
        self.api, self.dry, self.config_path = api, dry, config_path
        self.regression_ids = list(regression_ids)
        root = Path(geeg_root) if geeg_root else adapters_mod.root()
        self.stop_file, self.pause_file = root / "split" / "loop.stop", root / "split" / "loop.pause"
        self.lock_file = root / "heavy.lock"
        self.clock, self.sleep, self.log = clock, sleep, log or (lambda *a: None)
        self.task_runner = task_runner or splitrun.run_task
        self.job_root = job_root
        self.ads_for = ads_for
        self.pacer = Pacer(self.cfg, api, dry=dry)

    # ----- gates -----
    def stop_requested(self) -> bool:
        return self.stop_file.exists()

    def blocked(self) -> str | None:
        """Why the loop must wait now, or None."""
        if self.pause_file.exists():
            return "loop.pause is there"
        try:
            d = json.loads(self.lock_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(d, dict) or d.get("who") == "devloop":
            return None
        if self.clock() - float(d.get("at") or 0) > LOCK_STALE_S:
            return None
        what = str(d.get("what") or "")
        if re.search(r"(?i)batch|bake", what):
            return f"heavy.lock: {d.get('who')} is running {what[:60]}"
        return None

    def history(self) -> list[dict]:
        return [e for e in read_history(self.runs_dir) if bool(e.get("dry")) == self.dry]

    def runs_today(self, history: list[dict]) -> int:
        d = day_of(self.clock())
        return sum(1 for e in history if e.get("day") == d)

    # ----- choosing -----
    def available(self, c: dict) -> bool:
        if c.get("needs_devices") and not self.cfg["with_devices"]:
            return False
        if c["profile"] not in (self.config.get("profiles") or {}):
            return False
        return bool(slice_cases(self.cases, c["slice"], self.regression_ids))

    def plan(self, history: list[dict]) -> tuple[dict | None, float, list[dict], str]:
        """(combo, estimate, cases, why) for the next run; combo None when nothing can run now."""
        now = self.clock()
        k = int(self.cfg["cases_per_run"])
        why: dict = {}

        def afford(c):
            if not self.available(c):
                return False
            n = min(k, len(slice_cases(self.cases, c["slice"], self.regression_ids)))
            ok, w = self.pacer.can_start(per_case_usd(c, history, self.config, self.cfg) * n, history, now)
            if not ok:
                why[c["key"]] = w
            return ok

        c = pick_next(self.matrix, history, now=now, afford=afford)
        if c is None:
            return None, 0.0, [], "; ".join(sorted(set(why.values()))) or "nothing in the matrix can run"
        runs_before = sum(1 for e in history if e.get("combo") == c["key"])
        cases = pick_cases(slice_cases(self.cases, c["slice"], self.regression_ids), runs_before, k)
        return c, per_case_usd(c, history, self.config, self.cfg) * len(cases), cases, "ok"

    # ----- one run -----
    def adapters_for(self, c: dict, meter) -> dict:
        if self.ads_for is not None:
            return self.ads_for(c, meter)
        if self.dry:
            return dry_ads(c, self.config_path, meter)
        return live_ads(c, self.config_path, meter, float(self.cfg["rpm"]))

    def run(self, c: dict, cases: list[dict], est: float, history: list[dict]) -> dict:
        now = self.clock()
        run_id = time.strftime("%Y%m%d-%H%M%S", time.localtime(now)) + "-loop-" + re.sub(r"[^\w.-]+", "-", c["label"])
        meter = None
        before = None
        if not c.get("groq_only") and self.api is not None:
            meter = Meter(self.api)
            try:
                before = float(self.api.spent(TAG))
            except Exception:                           # noqa: BLE001
                before = None
        ads = self.adapters_for(c, meter)
        if c.get("groq_only") and not self.dry and not groq_ready(ads):
            return {"skipped": "Groq is used up for today"}
        stopped = None

        def runner(text, ads_, **kw):
            if meter is not None and meter.exhausted:
                raise StopRun(meter.exhausted)
            if self.stop_requested():
                raise StopRun("stop file")
            rep = self.task_runner(text, ads_, **kw)
            if meter is not None and meter.exhausted:        # the API stopped inside this case: don't keep its row
                raise StopRun(meter.exhausted)
            return rep

        self.log(f"devloop: run {run_id}: {c['label']} arms {c['arms']} on {c['slice']} "
                 f"({_n(len(cases), 'case')}, estimate ${est:.3f})")
        try:
            splitarms.run_arms(cases, ads, run=run_id, arms=tuple(c["arms"]), runs_dir=self.runs_dir,
                               budget_s=float(self.cfg["budget_s"]), runner=runner,
                               job_root=self.job_root or (self.runs_dir / "jobs" if self.dry else None), log=None)
        except StopRun as e:
            stopped = str(e)
        rows = self._tag_rows(run_id, c)
        summary = splitarms.summarize(rows, run=run_id)
        splitarms.write_summary(summary, self.runs_dir)
        cost = meter.used if meter is not None else 0.0
        if before is not None:
            try:
                cost = max(0.0, float(self.api.spent(TAG)) - before)
            except Exception:                           # noqa: BLE001 - keep the meter's count
                pass
        prof = self.config["profiles"][c["profile"]]
        shares = {a: arm_case_usd(prof, a, batch=self.cfg["batch"], chain_share=self.cfg["chain_api_share"])
                  for a in c["arms"]} if not c.get("groq_only") else {a: 0.0 for a in c["arms"]}
        tot_share = sum(shares.values()) or 1.0
        n_cases = len({r.get("case") for r in rows})
        end = self.clock()
        entry = {"run": run_id, "combo": c["key"], "label": c["label"], "profile": c["profile"], "arms": c["arms"],
                 "slice": c["slice"], "groq_only": bool(c.get("groq_only")), "cases": [x.get("id") for x in cases],
                 "n_cases": n_cases, "rows": len(rows),
                 "arms_pass": {a: {k: s.get(k) for k in ("n", "passes", "rate", "by_level", "by_area")}
                               for a, s in summary["arms"].items()},
                 "cost_usd": round(cost, 6), "est_usd": round(est, 6),
                 "arm_cost_usd": {a: round(cost * shares[a] / tot_share, 6) for a in c["arms"]},
                 "calls": meter.calls if meter else 0,
                 "tokens": {"api_in": meter.tokens_in if meter else 0, "api_out": meter.tokens_out if meter else 0,
                            "by_source": {a: s.get("tokens") for a, s in summary["arms"].items()}},
                 "started": iso(now), "ended": iso(end), "t_end": round(end, 3), "day": day_of(now),
                 "stopped": stopped, "dry": self.dry, "simulated_rows": summary["simulated_rows"]}
        append_history(self.runs_dir, entry)
        self.log(f"devloop: done {run_id}: " + ", ".join(f"{a} {s['passes']}/{s['n']}" for a, s in
                                                         entry["arms_pass"].items()) +
                 f", ${entry['cost_usd']:.4f}" + (f", stopped: {stopped}" if stopped else ""))
        return entry

    def _tag_rows(self, run_id: str, c: dict) -> list[dict]:
        f = self.runs_dir / run_id / splitarms.RESULTS
        rows = []
        try:
            lines = f.read_text(encoding="utf-8").splitlines()
        except OSError:
            lines = []
        for line in lines:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            r.update(profile=c["label"], combo=c["key"])
            rows.append(r)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
        return rows

    # ----- the loop -----
    def once(self) -> dict:
        """One step: {"status": ran|stopped|paused|day_limit|nothing|credit_out|rate_limited|skipped, ...}.
        credit_out / rate_limited: the paid run stopped early; the loop goes on (free runs, later paid ones)."""
        if self.stop_requested():
            return {"status": "stopped", "why": "loop.stop is there"}
        b = self.blocked()
        if b:
            return {"status": "paused", "why": b}
        history = self.history()
        if int(self.cfg["max_runs_day"] or 0) and self.runs_today(history) >= int(self.cfg["max_runs_day"]):
            return {"status": "day_limit", "why": f"{self.cfg['max_runs_day']} runs today"}
        c, est, cases, why = self.plan(history)
        if c is None:
            return {"status": "nothing", "why": why}
        entry = self.run(c, cases, est, history)
        if entry.get("skipped"):
            return {"status": "skipped", "why": entry["skipped"]}
        st = entry.get("stopped") or ""
        if st == "credit_out":
            self.log("devloop: credit_out: claudeapi raised BudgetExhausted; paid runs pause, free runs go on")
            return {"status": "credit_out", "why": "the Claude API credit (or claudeapi's ledger cap) ran out",
                    "entry": entry}
        if st == "rate_limited":
            return {"status": "rate_limited", "why": "the Claude API kept answering 429; backing off", "entry": entry}
        if st == "stop file":
            return {"status": "stopped", "why": "loop.stop is there", "entry": entry}
        return {"status": "ran", "entry": entry}

    def loop(self, max_steps: int | None = None) -> dict:
        steps, last = 0, {"status": "nothing"}
        while max_steps is None or steps < max_steps:
            steps += 1
            last = self.once()
            if last["status"] == "stopped":
                self.log(f"devloop: ending: {last['why']}")
                return last
            if last["status"] != "ran":
                self.log(f"devloop: waiting: {last['why']}")
            self.sleep(float(self.cfg["sleep_s"]))
        return last


# ---------- the report (cfg's layout: verdict first, plain words) ----------
def _agg(history: list[dict]) -> dict:
    """{(label, arm): {"n", "passes", "areas": {area: [n, p]}, "levels": {lvl: [n, p]}, "cost", "cases"}}."""
    out: dict = {}
    for e in history:
        for arm, s in (e.get("arms_pass") or {}).items():
            d = out.setdefault((e.get("label") or e.get("profile"), arm),
                               {"n": 0, "passes": 0, "areas": {}, "levels": {}, "cost": 0.0, "cases": 0})
            d["n"] += int(s.get("n") or 0)
            d["passes"] += int(s.get("passes") or 0)
            d["cost"] += float((e.get("arm_cost_usd") or {}).get(arm) or 0.0)
            d["cases"] += int(e.get("n_cases") or 0)
            for key, into in (("by_area", "areas"), ("by_level", "levels")):
                for k, r in (s.get(key) or {}).items():
                    t = d[into].setdefault(str(k), [0, 0])
                    t[0] += int(r.get("n") or 0)
                    t[1] += int(r.get("passes") or 0)
    return out


def _n(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _pct(n: int, p: int) -> str:
    return f"{p}/{n} ({round(100.0 * p / n)}%)" if n else "no graded cases"


def best_per_area(agg: dict) -> dict:
    """{area: [(rate, -cost_per_case, label, arm, n, cost_per_case), ...] best first}."""
    by: dict = {}
    for (label, arm), d in agg.items():
        cpc = d["cost"] / d["cases"] if d["cases"] else 0.0
        for area, (n, p) in d["areas"].items():
            if n:
                by.setdefault(area, []).append((round(100.0 * p / n, 1), -cpc, label, arm, n, cpc))
    return {a: sorted(v, reverse=True) for a, v in by.items()}


def ties(best: dict) -> list[dict]:
    """Per area: among the mixes within TIE_POINTS of the best rate (each with TIE_MIN_N graded cases), the
    cheapest costs under 80% of the priciest: worth asking cfg whether the pricier one is needed."""
    out = []
    for area, opts in sorted(best.items()):
        opts = [o for o in opts if o[4] >= TIE_MIN_N]
        if len(opts) < 2:
            continue
        near = [o for o in opts if opts[0][0] - o[0] <= TIE_POINTS]
        cheap = min(near, key=lambda o: (o[5], -o[0], o[2], o[3]))
        pricey = max(near, key=lambda o: (o[5], o[0], o[2], o[3]))
        if cheap is not pricey and cheap[5] < pricey[5] * 0.8:
            out.append({"area": area, "cheap": cheap, "pricey": pricey})
    return out


def _left_text(remaining) -> str:
    """claudeapi.remaining() for the report: what its ledger still allows (its own caps; we set none)."""
    if remaining is None:
        return ""
    if not isinstance(remaining, dict):
        remaining = {"total": remaining}
    if not remaining:
        return ", the claudeapi ledger has no cap set"
    return ", claudeapi ledger left: " + ", ".join(f"{k} ${float(v):.2f}" for k, v in sorted(remaining.items()))


def report_lines(history: list[dict], since: str | None = None, *, today: str | None = None,
                 spent_total: float | None = None, remaining=None) -> list[str]:
    """The loop's report: verdict line, pass rates per mix and arm (by area and level), money, the best mix per
    area so far, then Workflow-and-architecture questions where a cheaper mix ties a pricier one."""
    today = today or time.strftime("%Y-%m-%d")
    hist = [e for e in history if not since or str(e.get("started") or "") >= since]
    dry = bool(hist) and all(e.get("dry") for e in hist)
    money_hist = [e for e in history if bool(e.get("dry")) == dry]
    spent_today = sum(float(e.get("cost_usd") or 0) for e in money_hist if e.get("day") == today)
    total = spent_total if spent_total is not None else sum(float(e.get("cost_usd") or 0) for e in money_hist)
    credit_out = sum(1 for e in hist if e.get("stopped") == "credit_out")
    money = (f"${spent_today:.2f} spent today, ${total:.2f} in all (no cap of ours){_left_text(remaining)}"
             + (f"; {credit_out} run(s) stopped on credit_out" if credit_out else "")
             + (" (dry run: fake money)" if dry else ""))
    if not hist:
        return [f"Verdict: no test runs yet{' since ' + since if since else ''}. {money}."]
    agg = _agg(hist)
    best = best_per_area(agg)
    split_leads = sum(1 for opts in best.values() if opts and opts[0][3] in ("C", "D"))
    stopped = [e for e in hist if e.get("stopped")]
    cases = sum(int(e.get("n_cases") or 0) for e in hist)
    lines = [f"Verdict: {_n(len(hist), 'test run')}{' since ' + since if since else ''} ({_n(cases, 'case')}). Split (arm C or D) "
             f"is best in {split_leads} of {len(best)} areas. {money}."
             + (f" {len(stopped)} run(s) stopped early." if stopped else "")]
    lines.append("Pass rates (mix, arm: all; by area; by level):")
    for (label, arm) in sorted(agg):
        d = agg[(label, arm)]
        areas = ", ".join(f"{a} {_pct(n, p)}" for a, (n, p) in sorted(d["areas"].items()))
        levels = ", ".join(f"L{lv} {_pct(n, p)}" for lv, (n, p) in sorted(d["levels"].items()))
        lines.append(f"  {label} {arm}: {_pct(d['n'], d['passes'])}; {areas or '-'}; {levels or '-'}")
    lines.append(f"Money: {money}.")
    lines.append("Best mix per area so far:")
    for area, opts in sorted(best.items()):
        r, _, label, arm, n, cpc = opts[0]
        lines.append(f"  {area}: {label} arm {arm}, {r:g}% of {n} graded, about ${cpc:.4f} a case")
    t = ties(best)
    lines.append("Workflow and architecture questions:")
    if not t:
        lines.append("  none yet (no cheaper mix ties a pricier one with enough cases)")
    for i, q in enumerate(t, 1):
        c, p = q["cheap"], q["pricey"]
        lines.append(f"  Q{i}. {q['area']}: {c[2]} arm {c[3]} ({c[0]:g}%, ${c[5]:.4f} a case, {c[4]} graded) ties "
                     f"{p[2]} arm {p[3]} ({p[0]:g}%, ${p[5]:.4f} a case, {p[4]} graded). Options: (a) test "
                     f"{q['area']} with the cheaper mix from now on and drop the pricier one from the matrix; "
                     f"(b) run 3 more batches of both before deciding; (c) keep both.")
    return lines


# ---------- CLI ----------
def _dry_responder(req: dict) -> str:
    return splitarms._dry_laptop(req.get("prompt") or "")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m split.devloop", description="Always-on split testing loop.")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--once", action="store_true")
    g.add_argument("--loop", action="store_true")
    g.add_argument("--report", action="store_true")
    ap.add_argument("--dry", action="store_true", help="offline: fakeclaude and scripted adapters, fake money")
    ap.add_argument("--max-runs-day", type=int, default=DEFAULTS["max_runs_day"])
    ap.add_argument("--sleep", type=float, default=DEFAULTS["sleep_s"])
    ap.add_argument("--cases-per-run", type=int, default=DEFAULTS["cases_per_run"])
    ap.add_argument("--matrix", default="default", help="default | api | groq | subjects")
    ap.add_argument("--with-devices", action="store_true", help="include local_live_api_plan (live phones)")
    ap.add_argument("--batch", action="store_true", help="price estimates at the Message Batches half price")
    ap.add_argument("--rpm", type=float, default=DEFAULTS["rpm"])
    ap.add_argument("--config", default=None)
    ap.add_argument("--bank", default=str(splitarms.BANK))
    ap.add_argument("--failures", default=None)
    ap.add_argument("--runs-dir", default=None, help=r"default C:\Geeg\split\loop (dry: a temp folder)")
    ap.add_argument("--since", default=None)
    ap.add_argument("--max-steps", type=int, default=None, help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    runs_dir = Path(a.runs_dir) if a.runs_dir else (Path(tempfile.mkdtemp(prefix="geeg-devloop-dry-")) if a.dry
                                                     else adapters_mod.root() / "split" / "loop")
    cfg = {"max_runs_day": a.max_runs_day,
           "sleep_s": a.sleep, "cases_per_run": a.cases_per_run, "with_devices": a.with_devices, "batch": a.batch,
           "rpm": a.rpm}
    if a.report:
        api, _ = (None, "") if a.dry else load_api()
        rem = Pacer(DEFAULTS, api).remaining() if api is not None else None
        print("\n".join(report_lines(read_history(runs_dir), a.since, remaining=rem)))
        return 0
    config = read_config(a.config)
    cases = splitarms.load_cases(a.bank, levels=())
    reg = failure_ids(a.failures)
    matrix = build_matrix(cases, name=a.matrix, config=config, regression_ids=reg)
    if a.dry:
        from .fakeclaude import FakeClaudeApi
        api, why = FakeClaudeApi(_dry_responder, budget_usd=None), ""
    else:
        api, why = load_api()
        if api is None:
            print(f"devloop: {why}; only free (Groq-only) runs can go")
    dl = DevLoop(runs_dir=runs_dir, cases=cases, matrix=matrix, config=config, api=api, cfg=cfg, dry=a.dry,
                 config_path=a.config, regression_ids=reg)
    print(f"devloop: {len(matrix)} combos, runs in {runs_dir}")
    res = dl.once() if a.once else dl.loop(a.max_steps)
    print(f"devloop: {res['status']}" + (f" ({res['why']})" if res.get("why") else ""))
    rem = dl.pacer.remaining()
    print("\n".join(report_lines(dl.history(), a.since, remaining=rem)))
    return 0 if res["status"] in ("ran", "nothing", "day_limit", "stopped", "credit_out", "rate_limited") else 3


if __name__ == "__main__":
    sys.exit(main())
