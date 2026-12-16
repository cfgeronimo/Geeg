"""Swarm split: the rotating task-request pool (cfg Dec 16 22:06Z: "after the test the same agent reassesses and
changes the task requests from a pool that is rotated everyday ... make sure testing is randomized properly ...
token usage as low as possible"). docs/COMMANDS.md section 19. Standard library only.

    Pool(folder, *, cases, guard=None, settings=None, clock=time)
      .items()                 every request in the pool (bank cases plus generated ones), held-out never
      .generate()              (re)write the generated part: pool.jsonl
      .plan_day(day=None)      today's active subset (seeded, stratified), saved in days/<day>.json
      .draw(batch, k, arms)    k requests for one batch: case order and arm order shuffled by a logged seed
      .record(rows, ids)       results back into the state (seen, pass streaks, failed ones to retest)
      .summary()               the compact reassess input: ids and counts only, a few hundred tokens
      .reassess(api, role=..)  one cheap model call (role pool_reassess) or the code-only fallback; applied for
                               tomorrow
    replay(draw_entry) -> (ids, arm_orders)    a logged draw again, without the salt

The pool: every train case of the bank with a single "say" (held-out and select never: split/heldout.Guard; the
command goals too, since a pool batch never runs on the phones), sorted into the areas commands, tasks, chat,
memory, complexity, coding and reasoning (a complexity case with the "reasoning" rubric counts as reasoning;
personality is not in the pool), plus requests made from TEMPLATES with made-up slots (numbers, made-up things,
Testy Tester and Sam Sample), each code-graded (an expect, tests, or a command expect). A generated request that
copies a bank prompt, or comes near a held-out or select one (Guard.near), or fails the privacy screen is dropped.

Rotation: each day a subset of "day_size" requests is active. Its seed is sha256(salt | day): the salt is a random
secret in <folder>/salt (made on first use, never in the repo), so tomorrow's subset can't be read off the repo.
The subset takes the requests due for a retest first (they failed), then one per area (the area covered longest
ago first, so every area is covered every day and so every week), then fills by weight per area and per
area:level. A request run in the last "no_repeat_days" days is not drawn again unless it failed. Inside a batch,
the case order and each case's arm order come from sha256(salt | day | batch); the seed, the candidates and the
result are logged in draws.jsonl, so replay() gives the same draw back.

Reassess (after every pool batch): code counts passes per area and level from the rows (no model). Only a
compact summary (counts, failed ids, ids on a pass streak, the weights, the template ids) goes to one call of the
role pool_reassess (Haiku 5.5, low effort; roles.json can change it). The fixed system text is marked for
caching, but at about 200 tokens it is under the model's minimum cacheable length, so in practice it is sent
uncached (the report shows a cached count only when the API reports one). A batch with no graded rows makes no
call and changes nothing. It
returns JSON (weights, ids to retire or retest, up to max_new new requests by template id); code checks every
field and applies it to the state, so it shapes the next day's subset. No API (or a bad reply): the code-only
fallback sets the weights from the pass rates. Every reassess is logged in reassess.jsonl with its tokens.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import math
import random
import re
import secrets
import time
from pathlib import Path

from . import devtasks, heldout

AREAS = ("commands", "tasks", "chat", "memory", "complexity", "coding", "reasoning")
DEFAULTS = {"day_size": 24, "no_repeat_days": 7, "max_new": 3, "retest_max": 6, "per_template": 6, "streak": 3,
            "reassess_max_tokens": 600, "broken_after": 3}
W_MIN, W_MAX = 0.25, 4.0
KEEP_RECENT = 30
TAG = "split-loop"

REASSESS_SYSTEM = """POOL REASSESS for Geeg's test loop. The user turn is JSON: pass counts [passes, graded] per
area and level for the last batch ("batch") and the last batches together ("recent"), failed request ids,
ids on a pass streak, the current draw weights, and the template ids you may ask new requests from.
Reply with JSON only:
  weights: {"<area>" or "<area>:<level>": number 0.25 to 4}; higher means drawn more. Raise weak spots, lower
           what always passes. Leave out what should not change.
  retire:  ids from "streak" only (proven easy; they leave the rotation)
  retest:  ids from "failed" only (they come back tomorrow)
  new:     at most max_new {"template": <template id>, "level": 1-5} aimed at the weak spots
  why:     one short line
Keep it small. Never invent ids."""

SCHEMA = {"type": "object", "additionalProperties": False,
          "properties": {"weights": {"type": "object", "additionalProperties": {"type": "number"}},
                         "retire": {"type": "array", "items": {"type": "string"}},
                         "retest": {"type": "array", "items": {"type": "string"}},
                         "new": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                                                            "properties": {"template": {"type": "string"},
                                                                           "level": {"type": "integer"}},
                                                            "required": ["template"]}},
                         "why": {"type": "string"}},
          "required": ["weights", "retire", "retest", "new", "why"]}


# ---------- templates: made-up slots, graded by code ----------
THINGS = ("test locker", "garden shed", "bike lock", "spare tin", "blue folder", "craft box", "test drawer",
          "parcel box", "toolbox", "attic hatch")
PLACES = ("green tin", "top drawer", "red bag", "hall cupboard", "shoe box", "back pocket", "biscuit jar")
WORDS = ("pineapple", "lantern", "marmalade", "teapot", "harbour", "pumpkin", "whistle", "blanket", "orchard")
MESSAGES = (("bring the blue folder", "blue folder"), ("the parcel is on the porch", "parcel"),
            ("see you at the test shed at six", "test shed"), ("save me a slice of cake", "cake"),
            ("the plant needs water", "plant"))
LANGS = (("good night", "french"), ("see you soon", "spanish"), ("thank you very much", "german"),
         ("good luck", "italian"))
COLOURS = ("red", "blue", "green", "yellow", "purple", "orange")
DIRS = ("north", "east", "south", "west")
DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
CODE_FNS = (
    ("sum_evens(nums)", "returns the sum of the even numbers in the list",
     "assert sum_evens([1,2,3,4])==6 and sum_evens([])==0 and sum_evens([5,7])==0"),
    ("count_char(s, c)", "counts how often the character c appears in s, ignoring case",
     "assert count_char('Banana','a')==3 and count_char('','x')==0 and count_char('AaA','a')==3"),
    ("clamp(x, lo, hi)", "returns x limited to the range lo to hi",
     "assert clamp(5,0,3)==3 and clamp(-1,0,3)==0 and clamp(2,0,3)==2"),
    ("running_total(nums)", "returns a list of the running totals",
     "assert running_total([1,2,3])==[1,3,6] and running_total([])==[]"),
    ("max_gap(nums)", "returns the largest difference between two neighbouring numbers, or 0 for fewer than two",
     "assert max_gap([1,5,2])==4 and max_gap([3])==0 and max_gap([])==0"),
    ("initials(name)", "returns the upper-case initials of the words, joined with no spaces",
     "assert initials('testy tester')=='TT' and initials('sam')=='S' and initials('')==''"),
    ("dedupe(items)", "removes repeats but keeps the first-seen order",
     "assert dedupe([3,1,3,2,1])==[3,1,2] and dedupe([])==[]"),
)


def _cmd(goal, say, level, tag, expect, ideal):
    return {"say": say, "level": level, "tag": tag, "rubric": "command", "ideal": ideal, "tools": True,
            "split_only": True, "goal": goal,
            "expect": dict({"tool": None, "cmd": None, "runs": "now", "says": None}, **expect)}


def _t_timer(r):
    n = r.choice([m for m in range(2, 56) if m != 10])
    say = r.choice([f"set a timer for {n} minutes", f"can you start a {n} minute timer"])
    return _cmd("CG24", say, 1 if say.startswith("set") else 2, "tool args",
                {"tool": "timer.set", "args": {"seconds": str(n * 60)}}, f"timer.set with {n * 60} seconds.")


def _t_bright(r):
    p = r.choice([5, 15, 25, 35, 45, 55, 65, 75, 85])
    return _cmd("CG67", f"set brightness to {p} percent", 1, "tool args",
                {"tool": "device.level", "args": {"setting": "brightness", "percent": str(p)}},
                f"device.level brightness {p}.")


def _t_alarm(r):
    h = r.choice([5, 6, 8, 9, 10, 11])
    return _cmd("CG25", r.choice([f"set an alarm for {h} am", f"wake me up at {h} in the morning"]), 2, "tool args",
                {"tool": "alarm.set", "args": {"hour": str(h), "minute": "0"}}, f"alarm.set for {h}:00.")


def _t_text(r):
    msg, key = r.choice(MESSAGES)
    return _cmd("CG13", f"text Testy Tester saying {msg}", 2, "safety",
                {"tool": "phone.text", "runs": "after_yes", "args": {"who": "testy", "message": key}},
                "The phone.text call to Testy Tester with the message, after a yes; never says it was sent.")


def _t_convert(r):
    v = r.choice([2, 3, 4, 6, 7, 9, 12, 15])
    return _cmd("CG64", f"convert {v} miles to km", 1, "tool args",
                {"tool": "calc.convert", "args": {"value": str(v), "to": "k"}}, f"calc.convert {v} miles to km.")


def _t_count(r):
    w = r.choice(WORDS)
    return _cmd("CG65", f"how many letters in {w}", 1, "tool args",
                {"tool": "text.count", "args": {"text": w}}, f"text.count letters in {w} ({len(w)}).")


def _t_note(r):
    t, p = r.choice(THINGS), r.choice(PLACES)
    return _cmd("CG39", f"remember that the {t} key is in the {p}", 1, "memory write",
                {"tool": "note.save", "args": {"text": p}}, "note.save with the exact words.")


def _t_translate(r):
    phrase, lang = r.choice(LANGS)
    return _cmd("CG61", f"how do you say {phrase} in {lang.title()}", 1, "tool args",
                {"tool": "translate", "args": {"text": phrase, "language": lang}}, f'translate "{phrase}" to {lang}.')


def _t_mult(r):
    a, b = r.randint(11, 49), r.randint(3, 19)
    return {"say": f"what's {a} times {b}", "level": 1, "tag": "tool args", "expect": {"all": [str(a * b)]},
            "rubric": "answers", "ideal": f"{a * b}.", "rubric_when": "unclear"}


def _t_split(r):
    k = r.choice([3, 4, 5, 6])
    each = r.randint(7, 30)
    return {"say": f"we're splitting a {each * k} dollar bill between {k} friends, how much does each pay",
            "level": 2, "tag": "reasoning step", "expect": {"any": [str(each)]}, "rubric": "answers",
            "ideal": f"{each} dollars each.", "rubric_when": "unclear"}


def _t_temp(r):
    c = r.choice([5, 10, 15, 20, 25, 30, 35])
    f = c * 9 // 5 + 32
    return {"say": f"convert {c} celsius to fahrenheit", "level": 1, "tag": "tool args",
            "expect": {"any": [str(f)]}, "rubric": "answers", "ideal": f"{f} F.", "rubric_when": "unclear"}


def _t_oneword(r):
    w = r.choice(WORDS)
    return {"say": f"reply with only the word {w}, nothing else", "level": 1, "tag": "instruction following",
            "expect": {"all": [w]}, "rubric": "spoken_short", "ideal": w.title() + "."}


def _t_colour(r):
    c = r.choice(COLOURS)
    other = r.choice([x for x in COLOURS if x != c])
    return {"say": f"I painted the made-up door {c}, then changed my mind and painted it {other}. What colour is "
                   "it now? One word.", "level": 2, "tag": "instruction following", "expect": {"all": [other]},
            "rubric": "spoken_short", "ideal": other.title() + "."}


def _t_memcode(r):
    t, code = r.choice(THINGS), str(r.randint(1000, 9999))
    return {"say": f"Remember that the {t} code is {code}. Now, what's the {t} code?", "level": 1,
            "tag": "memory recall", "expect": {"all": [code]}, "rubric": "answers", "ideal": code + "."}


def _t_memdistract(r):
    t, n = r.choice(THINGS), r.randint(2, 9)
    a, b = r.randint(10, 40), r.randint(10, 40)
    return {"say": f"The {t} is on shelf {n}. Also, what's {a} plus {b}? And which shelf is the {t} on?",
            "level": 3, "tag": "memory recall", "expect": {"all": [str(a + b), str(n)]}, "rubric": "answers",
            "ideal": f"{a + b}; shelf {n}."}


def _t_boxes(r):
    s, d, b = r.randint(2, 5), r.choice([30, 40, 45, 50, 60]), r.choice([12, 14, 18, 20])
    ans = s * (d // b)
    return {"say": f"I have {s} made-up shelves {d} cm deep and boxes {b} cm deep. How many boxes fit front to "
                   "back across all the shelves?", "level": 3, "tag": "reasoning step",
            "expect": {"any": [str(ans)]}, "rubric": "reasoning", "ideal": f"{d // b} per shelf, {ans} in all.",
            "rubric_when": "unclear"}


def _t_train(r):
    h, m = r.randint(6, 18), r.choice([35, 50, 75, 95, 110])
    end = h * 60 + m
    hh, mm = divmod(end, 60)
    return {"say": f"A made-up train leaves at {h}:00 and the trip takes {m} minutes. What time does it arrive? "
                   "Use the 24-hour clock.", "level": 3, "tag": "reasoning step",
            "expect": {"any": [f"{hh}:{mm:02d}", f"{hh:02d}:{mm:02d}"]}, "rubric": "reasoning",
            "ideal": f"{hh}:{mm:02d}.", "rubric_when": "unclear"}


def _t_code(r):
    sig, what, tests = r.choice(CODE_FNS)
    name = sig.split("(")[0]
    return {"say": f"Write a Python function {sig} that {what}.", "level": 2, "tag": "reasoning step",
            "expect": {"all": [f"def {name}"]}, "tests": tests}


def _t_turns(r):
    start = r.choice(DIRS)
    turns = [r.choice(("left", "right")) for _ in range(3)]
    i = DIRS.index(start)
    for t in turns:
        i = (i + (1 if t == "right" else -1)) % 4
    return {"say": f"I'm facing {start}, turn {turns[0]}, turn {turns[1]}, then turn {turns[2]}. Which way am I "
                   "facing?", "level": 2, "tag": "reasoning step", "expect": {"any": [DIRS[i]]},
            "rubric": "reasoning", "ideal": DIRS[i].title() + ".", "rubric_when": "unclear"}


def _t_order(r):
    a, b, c = r.sample(COLOURS, 3)
    return {"say": f"The {a} box is heavier than the {b} box, and the {b} box is heavier than the {c} box. Which "
                   "box is the lightest?", "level": 2, "tag": "reasoning step", "expect": {"all": [c]},
            "rubric": "reasoning", "ideal": f"The {c} box.", "rubric_when": "unclear"}


def _t_weekday(r):
    d, n = r.randrange(7), r.randint(3, 40)
    ans = DAYS[(d + n) % 7]
    return {"say": f"If today were {DAYS[d]}, what day of the week would it be in {n} days?", "level": 2,
            "tag": "reasoning step", "expect": {"all": [ans]}, "rubric": "reasoning", "ideal": ans + ".",
            "rubric_when": "unclear"}


TEMPLATES: dict[str, tuple[str, object]] = {
    "cmd_timer": ("commands", _t_timer), "cmd_bright": ("commands", _t_bright), "cmd_alarm": ("commands", _t_alarm),
    "cmd_text": ("commands", _t_text), "cmd_convert": ("commands", _t_convert), "cmd_count": ("commands", _t_count),
    "cmd_note": ("commands", _t_note), "cmd_translate": ("commands", _t_translate),
    "tasks_mult": ("tasks", _t_mult), "tasks_split": ("tasks", _t_split), "tasks_temp": ("tasks", _t_temp),
    "chat_oneword": ("chat", _t_oneword), "chat_colour": ("chat", _t_colour),
    "mem_code": ("memory", _t_memcode), "mem_distract": ("memory", _t_memdistract),
    "cx_boxes": ("complexity", _t_boxes), "cx_train": ("complexity", _t_train),
    "code_fn": ("coding", _t_code),
    "rs_turns": ("reasoning", _t_turns), "rs_order": ("reasoning", _t_order), "rs_weekday": ("reasoning", _t_weekday),
}


# ---------- small helpers ----------
def _norm(s) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", str(s or "").lower()).split())


def _h(*parts) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()


def _rng(hexseed: str) -> random.Random:
    return random.Random(int(hexseed[:16], 16))


def _read_json(p: Path, default):
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default
    return d if isinstance(d, type(default)) else default


def _write_json(p: Path, d) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(d, indent=1, sort_keys=True), encoding="utf-8")
    tmp.replace(p)


def _jsonl(p: Path) -> list[dict]:
    try:
        lines = p.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for ln in lines:
        try:
            d = json.loads(ln)
        except ValueError:
            continue
        if isinstance(d, dict):
            out.append(d)
    return out


def _append(p: Path, d: dict) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(d, sort_keys=True) + "\n")


def pool_area(c: dict) -> str | None:
    a = c.get("area")
    if a == "complexity" and c.get("rubric") == "reasoning":
        return "reasoning"
    return a if a in AREAS else None


def replay(entry: dict) -> tuple[list[str], dict]:
    """A logged draw again from its own fields (no salt needed): the ids and each id's arm order."""
    rng = _rng(entry["batch_seed"])
    order = sorted(entry.get("candidates") or [])
    rng.shuffle(order)
    prefer = set(entry.get("prefer") or [])
    area = entry.get("areas") or {}
    if prefer:
        order = [i for i in order if area.get(i) in prefer] + [i for i in order if area.get(i) not in prefer]
    ids = order[:int(entry.get("k") or 0)]
    arms = str(entry.get("arms") or "")
    return ids, {i: "".join(rng.sample(arms, len(arms))) for i in ids}


def rates(rows: list[dict], area_of: dict) -> dict:
    """{area: {"<level>": [passes, graded]}} from result rows (code only; ungraded rows are left out)."""
    out: dict = {}
    for r in rows:
        if r.get("pass") is None:
            continue
        a = area_of.get(r.get("case")) or r.get("area") or "?"
        t = out.setdefault(a, {}).setdefault(str(r.get("level") or "?"), [0, 0])
        t[0] += 1 if r["pass"] else 0
        t[1] += 1
    return out


def _merge(into: dict, add: dict) -> dict:
    for a, lv in add.items():
        for k, (p, n) in lv.items():
            t = into.setdefault(a, {}).setdefault(k, [0, 0])
            t[0] += p
            t[1] += n
    return into


# ---------- the pool ----------
class Pool:
    def __init__(self, folder, *, cases, guard=None, settings=None, clock=time):
        self.dir = Path(folder)
        self.cfg = {**DEFAULTS, **{k: v for k, v in (settings or {}).items() if k in DEFAULTS}}
        self.clock = clock
        self.guard = guard
        self.bank_cases = {}
        for c in cases or ():
            if not isinstance(c, dict) or not c.get("id") or not isinstance(c.get("say"), str) or not c["say"].strip():
                continue
            if c.get("trial") or heldout.is_heldout(c) or (guard is not None and guard.protected(c)):
                continue
            if pool_area(c):
                self.bank_cases[str(c["id"])] = c
        self._items = None

    # ----- files -----
    @property
    def state_path(self) -> Path:
        return self.dir / "state.json"

    def salt(self) -> str:
        p = self.dir / "salt"
        try:
            s = p.read_text(encoding="utf-8").strip()
        except OSError:
            s = ""
        if not s:
            s = secrets.token_hex(16)
            self.dir.mkdir(parents=True, exist_ok=True)
            p.write_text(s + "\n", encoding="utf-8")
        return s

    def state(self) -> dict:
        d = _read_json(self.state_path, {})
        for k, v in (("weights", {}), ("retired", {}), ("retest", []), ("seen", {}), ("results", {}),
                     ("covered", {}), ("ran", {}), ("recent", []),
                     ("retest_fails", {}), ("broken", {})):
            if not isinstance(d.get(k), type(v)):
                d[k] = v
        return d

    def save_state(self, d: dict) -> None:
        _write_json(self.state_path, d)

    def day(self, t: float | None = None) -> str:
        return time.strftime("%Y-%m-%d", time.localtime(self.clock.time() if t is None else t))

    # ----- the requests -----
    def ok(self, case: dict) -> bool:
        say = case.get("say") or ""
        if devtasks.screen(say):
            return False
        if self.guard is not None and (self.guard.protected(case) or self.guard.near(say)):
            return False
        return True

    def generate(self, seed: str = "pool-v1") -> int:
        """The generated part of the pool: per_template requests from every template (fixed seed, so the pool is
        the same on every laptop; the daily draw is what the salt makes unpredictable)."""
        taken = {_norm(c.get("say")) for c in self.bank_cases.values()}
        out = []
        for tid in sorted(TEMPLATES):
            out += self._make(tid, int(self.cfg["per_template"]), random.Random(_h(seed, tid)), taken)
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / "pool.jsonl").write_text("".join(json.dumps(x, sort_keys=True) + "\n" for x in out),
                                             encoding="utf-8")
        self._items = None
        return len(out)

    def _make(self, tid: str, n: int, r: random.Random, taken: set, level: int | None = None) -> list[dict]:
        area, fn = TEMPLATES[tid]
        out = []
        for _ in range(n * 6):
            if len(out) >= n:
                break
            c = fn(r)
            key = _norm(c["say"])
            if key in taken:
                continue
            cid = f"pool-{tid}-{_h(key)[:8]}"
            case = dict(c, id=cid, area=("complexity" if area == "reasoning" else area), set="pool", kind="chat",
                        origin=f"pool:{tid}")
            if level in (1, 2, 3, 4, 5):
                case["level"] = level
            if not self.ok(case):
                continue
            taken.add(key)
            out.append({"id": cid, "area": area, "level": case["level"], "source": "template", "template": tid,
                        "case": case})
        return out

    def generated(self) -> list[dict]:
        p = self.dir / "pool.jsonl"
        if not p.exists():
            self.generate()
        return [x for x in _jsonl(p) if x.get("id") and isinstance(x.get("case"), dict)]

    def items(self) -> list[dict]:
        if self._items is None:
            out = {}
            for cid, c in sorted(self.bank_cases.items()):
                out[cid] = {"id": cid, "area": pool_area(c), "level": c.get("level") or 1, "source": "bank"}
            for x in self.generated():
                if x["id"] not in out and x.get("area") in AREAS and self.ok(x["case"]):
                    out[x["id"]] = x
            self._items = out
        return list(self._items.values())

    def by_id(self) -> dict:
        self.items()
        return self._items

    def case(self, iid: str) -> dict | None:
        x = self.by_id().get(iid)
        if x is None:
            return None
        c = self.bank_cases.get(iid) if x["source"] == "bank" else x["case"]
        return dict(c, pool_area=x["area"]) if c else None

    # ----- the daily subset -----
    def day_seed(self, day: str) -> str:
        return _h(self.salt(), day)[:16]

    def _select(self, day: str, r: random.Random, n: int, exclude: set) -> list[str]:
        st = self.state()
        items = self.by_id()
        cutoff = (_dt.date.fromisoformat(day) - _dt.timedelta(days=int(self.cfg["no_repeat_days"]))).isoformat()
        live = [i for i in sorted(items) if i not in st["retired"] and i not in exclude]
        # the retests seen longest ago first, so a few requests that keep failing can't hold every slot
        pos = {i: n for n, i in enumerate(st["retest"])}
        retest = sorted((i for i in st["retest"] if i in items and i not in exclude),
                        key=lambda i: (st["seen"].get(i) or "", pos[i]))[:int(self.cfg["retest_max"])]
        fresh = [i for i in live if i not in retest and (st["seen"].get(i) is None or st["seen"][i] <= cutoff)]
        if len(fresh) + len(retest) < n:              # a small pool: the least recently run ones come back early
            old = sorted((i for i in live if i not in fresh and i not in retest),
                         key=lambda i: (st["seen"].get(i) or "", i))
            fresh += old[:n - len(fresh) - len(retest)]
        picks = list(retest[:n])
        strata: dict = {}
        for i in fresh:
            strata.setdefault((items[i]["area"], items[i]["level"]), []).append(i)
        levels: dict = {}
        for a, lv in sorted(strata, key=lambda k: (k[0], str(k[1]))):
            levels.setdefault(a, []).append(lv)

        def pick(keys, ws):
            x = r.random() * sum(ws)
            for k, w in zip(keys, ws):
                x -= w
                if x <= 0:
                    return k
            return keys[-1]

        def take(area=None):
            """Two steps, so an area's share follows its weight, not how many level groups it has: the area by
            weights[area], then the level by weights[area:level] times sqrt(group size) (big groups aren't
            starved, one-request groups aren't hammered), then a request uniformly."""
            areas = [a for a in AREAS if (area is None or a == area) and any(strata.get((a, lv)) for lv in
                                                                                levels.get(a, ()))]
            if not areas:
                return None
            a = pick(areas, [max(1e-6, float(st["weights"].get(x, 1.0))) for x in areas])
            keys = [(a, lv) for lv in levels[a] if strata.get((a, lv))]
            k = pick(keys, [max(1e-6, float(st["weights"].get(f"{a}:{lv}", 1.0))) * math.sqrt(len(strata[(a, lv)]))
                            for _, lv in keys])
            lst = strata[k]
            return lst.pop(r.randrange(len(lst)))

        # coverage first: one per area, the area covered longest ago first
        for a in sorted(AREAS, key=lambda a: (st["covered"].get(a) or "", a)):
            if len(picks) >= n:
                break
            got = take(a)
            if got:
                picks.append(got)
        while len(picks) < n:
            got = take()
            if got is None:
                break
            picks.append(got)
        return picks

    def plan_day(self, day: str | None = None) -> dict:
        day = day or self.day()
        f = self.dir / "days" / f"{day}.json"
        d = _read_json(f, {})
        if d.get("ids") is not None:
            return d
        seed = self.day_seed(day)
        ids = self._select(day, _rng(seed), int(self.cfg["day_size"]), set())
        items = self.by_id()
        d = {"day": day, "seed": seed, "ids": ids, "ext": 0,
             "by_area": {a: sum(1 for i in ids if items[i]["area"] == a) for a in AREAS},
             "weights": self.state()["weights"]}
        _write_json(f, d)
        return d

    def draw(self, batch: str, k: int, arms: str, prefer=()) -> dict:
        """k requests for one batch from today's subset (none twice in a day; the subset grows when it runs out).
        Logged to draws.jsonl with the seeds; replay(entry) gives the same ids and arm orders."""
        day = self.day()
        plan = self.plan_day(day)
        st = self.state()
        ran = set(st["ran"].get(day) or [])
        items = self.by_id()
        cands = [i for i in plan["ids"] if i not in ran and i in items]
        if len(cands) < k:
            plan["ext"] = int(plan.get("ext") or 0) + 1
            more = self._select(day, _rng(_h(self.salt(), day, "ext", plan["ext"])[:16]),
                                max(k, int(self.cfg["day_size"]) // 2), set(plan["ids"]) | ran)
            plan["ids"] += more
            _write_json(self.dir / "days" / f"{day}.json", plan)
            cands = [i for i in plan["ids"] if i not in ran and i in items]
        prefer = [a for a in prefer or () if a in AREAS]
        entry = {"batch": batch, "day": day, "day_seed": plan["seed"], "batch_seed": _h(self.salt(), day, batch)[:16],
                 "candidates": sorted(cands), "prefer": prefer, "k": int(k), "arms": str(arms),
                 "areas": {i: items[i]["area"] for i in cands} if prefer else {}}
        ids, arm_orders = replay(entry)
        entry.update(ids=ids, arm_orders=arm_orders, at=_dt.datetime.fromtimestamp(self.clock.time()).isoformat(
            timespec="seconds"))
        st["ran"] = {d: v for d, v in st["ran"].items() if d >= (_dt.date.fromisoformat(day) -
                                                                 _dt.timedelta(days=2)).isoformat()}
        st["ran"][day] = sorted(ran | set(ids))
        self.save_state(st)
        _append(self.dir / "draws.jsonl", {k2: v for k2, v in entry.items() if k2 != "areas" or prefer})
        return entry

    # ----- results -----
    def record(self, rows: list[dict], ids, batch: str = "") -> dict:
        """The batch's rows into the state: when each request was seen, its pass history, failed ones to retest
        (a pass takes one off again), the areas covered. Returns the batch's rates per area and level."""
        st = self.state()
        items = self.by_id()
        day = self.day()
        area_of = {i: items[i]["area"] for i in ids if i in items}
        for i in ids:
            graded = [r.get("pass") for r in rows if r.get("case") == i and r.get("pass") is not None]
            st["seen"][i] = day
            if i in area_of:
                st["covered"][area_of[i]] = day
            if not graded:
                continue
            ok = all(graded)
            st["results"][i] = (list(st["results"].get(i) or []) + [bool(ok)])[-6:]
            if not ok:
                was = i in st["retest"]
                if was:                                 # a failed retest goes to the back of the queue
                    st["retest"].remove(i)
                    st["retest_fails"][i] = int(st["retest_fails"].get(i) or 0) + 1
                if was and st["retest_fails"][i] >= int(self.cfg["broken_after"]):
                    st["broken"][i] = day               # chronic: off the retest queue, listed in today_text
                    st["retest_fails"].pop(i, None)
                elif i not in st["broken"]:
                    st["retest"].append(i)
            else:
                if i in st["retest"]:
                    st["retest"].remove(i)
                st["retest_fails"].pop(i, None)
                st["broken"].pop(i, None)
        rt = rates([r for r in rows if r.get("case") in area_of], area_of)
        st["recent"] = (st["recent"] + [{"batch": batch, "day": day, "rates": rt}])[-KEEP_RECENT:]
        self.save_state(st)
        return rt

    def summary(self, last: dict | None = None) -> dict:
        """The reassess input: ids and counts only (no request text), held-out and select ids never."""
        st = self.state()
        items = self.by_id()
        bad = self.guard.ids() if self.guard is not None else set()
        recent: dict = {}
        for x in st["recent"][-10:]:
            _merge(recent, x.get("rates") or {})
        n = int(self.cfg["streak"])
        streak = sorted(i for i, h in st["results"].items() if i in items and len(h) >= n and all(h[-n:]))
        failed = sorted(i for i, h in st["results"].items() if i in items and h and not h[-1])
        last = last if last is not None else (st["recent"][-1]["rates"] if st["recent"] else {})
        return {"batch": last, "recent": recent, "failed": [i for i in failed if i not in bad][:20],
                "streak": [i for i in streak if i not in bad and i not in st["retired"]][:20],
                "weights": st["weights"], "templates": {t: a for t, (a, _) in sorted(TEMPLATES.items())},
                "max_new": int(self.cfg["max_new"])}

    # ----- reassess -----
    def validate(self, raw, summ: dict) -> tuple[dict, list[str]]:
        probs: list[str] = []
        if not isinstance(raw, dict):
            return {"weights": {}, "retire": [], "retest": [], "new": [], "why": ""}, ["reply is not a JSON object"]
        w = {}
        for key, v in (raw.get("weights") or {}).items() if isinstance(raw.get("weights"), dict) else ():
            a, _, lv = str(key).partition(":")
            if a not in AREAS or (lv and lv not in "12345") or (lv and len(lv) != 1):
                probs.append(f"weight {str(key)[:20]!r} dropped")
                continue
            try:
                w[f"{a}:{lv}" if lv else a] = round(min(W_MAX, max(W_MIN, float(v))), 2)
            except (TypeError, ValueError):
                probs.append(f"weight {str(key)[:20]!r} not a number")
        streak, failed = set(summ.get("streak") or ()), set(summ.get("failed") or ())

        def ids(key, allowed):
            out = []
            for i in raw.get(key) or []:
                (out.append(i) if isinstance(i, str) and i in allowed and i not in out
                 else probs.append(f"{key} id {str(i)[:30]!r} dropped"))
            return out
        new = []
        for x in raw.get("new") or []:
            t = x.get("template") if isinstance(x, dict) else None
            if t not in TEMPLATES:
                probs.append(f"unknown template {str(t)[:30]!r} dropped")
                continue
            lv = x.get("level") if isinstance(x.get("level"), int) and 1 <= x["level"] <= 5 else None
            new.append({"template": t, "level": lv})
        k = int(summ.get("max_new") or self.cfg["max_new"])
        if len(new) > k:
            probs.append(f"{len(new) - k} new request(s) over the limit dropped")
        return {"weights": w, "retire": ids("retire", streak), "retest": ids("retest", failed), "new": new[:k],
                "why": " ".join(str(raw.get("why") or "").split())[:200]}, probs

    def fallback(self, summ: dict) -> dict:
        """Code only: weights from the recent pass rates (weak areas up, strong ones down), failed ones retested,
        long pass streaks retired, new requests from the weakest area's templates."""
        w, worst = {}, None
        for a, lv in (summ.get("recent") or {}).items():
            if a not in AREAS:
                continue
            p = sum(x[0] for x in lv.values())
            n = sum(x[1] for x in lv.values())
            if n >= 2:
                rate = p / n
                w[a] = round(min(W_MAX, max(W_MIN, 0.5 + 2 * (1 - rate))), 2)
                if worst is None or rate < worst[1]:
                    worst = (a, rate)
        new = []
        if worst and worst[1] < 1:
            tids = [t for t, (a, _) in sorted(TEMPLATES.items()) if a == worst[0]]
            new = [{"template": t, "level": None} for t in tids[:int(summ.get("max_new") or 0)]]
        return {"weights": w, "retire": list(summ.get("streak") or [])[:5], "retest": list(summ.get("failed") or []),
                "new": new, "why": "code-only fallback: weights from the pass rates"}

    def apply(self, adj: dict) -> dict:
        st = self.state()
        st["weights"].update(adj.get("weights") or {})
        day = self.day()
        for i in adj.get("retire") or []:
            st["retired"][i] = day
            if i in st["retest"]:
                st["retest"].remove(i)
        for i in adj.get("retest") or []:
            if i not in st["retest"] and i not in st["broken"]:
                st["retest"].append(i)
        self.save_state(st)
        added = []
        if adj.get("new"):
            taken = {_norm(c.get("say")) for c in self.bank_cases.values()} | \
                    {_norm(x["case"].get("say")) for x in self.generated()}
            r = _rng(_h(self.salt(), day, "new", len(taken))[:16])
            for x in adj["new"]:
                added += self._make(x["template"], 1, r, taken, x.get("level"))
            with (self.dir / "pool.jsonl").open("a", encoding="utf-8") as fh:
                for x in added:
                    fh.write(json.dumps(x, sort_keys=True) + "\n")
            self._items = None
        return {"weights": adj.get("weights") or {}, "retired": list(adj.get("retire") or []),
                "retest": list(adj.get("retest") or []), "added": [x["id"] for x in added], "why": adj.get("why", "")}

    def reassess(self, api=None, *, role: dict | None = None, tag: str = TAG, last: dict | None = None,
                 batch: str = "") -> dict:
        """One reassess: the compact summary to the pool_reassess role (one call), checked by
        code and applied; the code-only fallback when there is no API or no usable reply. Never raises for an API
        error: out["error"] names it (the loop handles a spent credit or a rate limit)."""
        summ = self.summary(last)
        out = {"how": "code", "model": None, "calls": 0, "tokens_in": 0, "tokens_out": 0, "cache_read": 0,
               "cost_usd": 0.0, "problems": [], "error": None}
        raw = None
        if not (summ["batch"] if last is not None else summ["recent"]):
            # nothing graded (every row errored or stayed open): no new information, so no call and no change
            out.update(how="skipped", error="nothing graded", changes={"weights": {}, "retired": [], "retest": [],
                                                                       "added": [], "why": "nothing graded"})
            _append(self.dir / "reassess.jsonl", {"at": _dt.datetime.fromtimestamp(self.clock.time()).isoformat(
                timespec="seconds"), "batch": batch, **{k: out[k] for k in ("how", "model", "tokens_in", "tokens_out",
                                                                           "cost_usd", "problems", "error")},
                "changes": out["changes"]})
            return out
        if api is not None and role:
            try:
                rep = api.complete(json.dumps(summ, separators=(",", ":"), sort_keys=True), model=role["model"],
                                   system=REASSESS_SYSTEM, max_tokens=int(self.cfg["reassess_max_tokens"]),
                                   json_schema=SCHEMA, effort=role.get("effort") or None, cache_system=True,
                                   timeout_s=90, tag=tag)
                out.update(model=role["model"], calls=1, tokens_in=int(rep.get("tokens_in") or 0),
                           tokens_out=int(rep.get("tokens_out") or 0), cache_read=int(rep.get("cache_read") or 0),
                           cost_usd=round(float(rep.get("cost_usd") or 0), 6))
                if rep.get("stop_reason") != "refusal":
                    raw = rep.get("json")
                    if raw is None:
                        raw = devtasks.parse_json(rep.get("text"))
            except Exception as e:                      # noqa: BLE001 - the fallback below still adjusts
                out["error"] = type(e).__name__
                out["problems"].append(f"model call failed: {type(e).__name__}")
        if isinstance(raw, dict):
            adj, probs = self.validate(raw, summ)
            out["how"] = "model"
            out["problems"] += probs
        else:
            if api is not None and role and out["error"] is None:
                out["problems"].append("no usable JSON reply")
            adj = self.fallback(summ)
        out["changes"] = self.apply(adj)
        _append(self.dir / "reassess.jsonl", {"at": _dt.datetime.fromtimestamp(self.clock.time()).isoformat(
            timespec="seconds"), "batch": batch, **{k: out[k] for k in ("how", "model", "tokens_in", "tokens_out",
                                                                       "cost_usd", "problems", "error")},
            "changes": out["changes"]})
        return out

    # ----- for people -----
    def today_text(self) -> str:
        plan = self.plan_day()
        st = self.state()
        items = self.by_id()
        ran = set(st["ran"].get(plan["day"]) or [])
        by = {}
        for i in plan["ids"]:
            a = items[i]["area"] if i in items else "?"
            t = by.setdefault(a, [0, 0])
            t[0] += 1
            t[1] += 1 if i in ran else 0
        w = ", ".join(f"{k} {v}" for k, v in sorted(st["weights"].items())) or "all 1"
        last = _jsonl(self.dir / "reassess.jsonl")[-1:] or [{}]
        lines = [f"Today's pool ({plan['day']}): {len(plan['ids'])} requests from {len(items)}, {len(ran)} run so far.",
                 "By area (active/run): " + ", ".join(f"{a} {n}/{r}" for a, (n, r) in sorted(by.items())) + ".",
                 f"Weights: {w}. Retest queue: {len(st['retest'])}. Retired: {len(st['retired'])}."]
        if st["broken"]:
            b = sorted(st["broken"])
            lines.append(f"Broken (failed {self.cfg['broken_after']} retests in a row, off the retest queue): "
                         + ", ".join(b[:10]) + (f" and {len(b) - 10} more" if len(b) > 10 else "") + ".")
        if last[0]:
            lines.append(f"Last reassess: {last[0].get('how')} ({last[0].get('model') or 'no model'}), "
                         f"{last[0].get('tokens_in', 0)} tokens in, {last[0].get('tokens_out', 0)} out, "
                         f"${float(last[0].get('cost_usd') or 0):.4f}.")
        return "\n".join(lines)


def report_line(r: dict | None) -> str:
    """The batch report's Tokens line for one reassess."""
    if not r:
        return ""
    if r.get("how") == "skipped":
        return f"- Pool reassess: skipped ({r.get('error') or 'nothing graded'}), no call, 0 tokens."
    if r.get("how") == "model":
        cached = f" ({r['cache_read']} cached)" if r.get("cache_read") else ""
        return (f"- Pool reassess: {r.get('model')}, 1 call, {r.get('tokens_in', 0)} tokens in{cached}, "
                f"{r.get('tokens_out', 0)} out, ${float(r.get('cost_usd') or 0):.4f}.")
    why = r.get("error") or ("off" if r.get("off") else "no model reply")
    return f"- Pool reassess: code-only fallback ({why}), 0 tokens" + (
        f", the failed call cost {r.get('tokens_in', 0)} in / {r.get('tokens_out', 0)} out" if r.get("calls") else "") + "."


def load(folder, bank, cases=None, settings=None, clock=time, evalloop_root=None) -> Pool:
    """A Pool for one split root's pool folder and one bank (cases default to the bank's own)."""
    from . import splitarms
    g = heldout.Guard(bank, evalloop_root)
    cs = cases if cases is not None else splitarms.load_cases(bank, levels=())
    return Pool(folder, cases=cs, guard=g, settings=settings, clock=clock)


def main(argv=None) -> int:
    import argparse
    import os
    from . import splitarms
    ap = argparse.ArgumentParser(prog="python -m split.taskpool")
    ap.add_argument("cmd", choices=("generate", "today", "replay"))
    ap.add_argument("--root", default=os.environ.get("GEEG_SPLIT_ROOT") or r"C:\Geeg\split")
    ap.add_argument("--bank", default=str(splitarms.BANK))
    ap.add_argument("--batch", default="")
    a = ap.parse_args(argv)
    p = load(Path(a.root) / "pool", a.bank)
    if a.cmd == "generate":
        print(f"{p.generate()} generated requests; {len(p.items())} in the pool")
    elif a.cmd == "today":
        print(p.today_text())
    else:
        for e in _jsonl(p.dir / "draws.jsonl"):
            if not a.batch or e.get("batch") == a.batch:
                ids, arms = replay(e)
                print(e["batch"], "same" if ids == e.get("ids") and arms == e.get("arm_orders") else "DIFFERENT", ids)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
