"""Nightly reflection on the laptop model (finish plan 7.4).

Once a night, when the laptop is idle, the local model reads the day's requests and how they went and proposes
at most three lessons and two small trait changes. Nothing is changed here: each one is a suggestion that goes to
the N30 over the memory sync, and the N30 decides. Only the local model is used; nothing leaves the laptop.
"""
from __future__ import annotations

import json
import re
import time

import heavy

TRAITS = ("warmth", "humour", "directness", "curiosity", "patience", "formality", "brevity", "playfulness", "caution", "initiative")
STEP = 0.1                    # the most a trait may move in one day
MAX_LESSONS, MAX_TRAITS = 3, 2
AFTER_HOUR = 3                # local time; not before 03:00
MIN_EVENTS = 5                # a quiet day teaches nothing
NOT_CFG = ("bench", "practice", "test", "checkbench")

SCHEMA = {"type": "object", "additionalProperties": False, "required": ["lessons", "traits"], "properties": {
    "lessons": {"type": "array", "maxItems": MAX_LESSONS, "items": {
        "type": "object", "additionalProperties": False, "required": ["text", "why"],
        "properties": {"text": {"type": "string"}, "why": {"type": "string"}}}},
    "traits": {"type": "array", "maxItems": MAX_TRAITS, "items": {
        "type": "object", "additionalProperties": False, "required": ["name", "delta", "why"],
        "properties": {"name": {"type": "string", "enum": list(TRAITS)}, "delta": {"type": "number"}, "why": {"type": "string"}}}}}}

PROMPT = """You are Geeg's nightly reflection. Below is today's record: what cfg asked, and how each request went.
Find what Geeg should do differently tomorrow.

Give at most {nl} lessons. A lesson is one plain sentence Geeg can act on, about how to help cfg better
(for example "When cfg asks for a plan, give numbered steps."). Only lessons the record supports; none is fine.
Give at most {nt} trait changes from this list: {traits}. delta is +{step} or -{step}. Only when the record
clearly shows cfg wanted more or less of it; none is fine.
How long something took says nothing about cfg's patience or taste: never base a trait on timing alone.
Never repeat private details in a lesson. Reply with JSON only.

Today's record:
{record}"""


def day_record(hub_rows: list[dict], said: list[str], limit: int = 5000) -> tuple[str, int]:
    """The day as short lines, failures first so they survive the cut. -> (text, number of events)."""
    lines = []
    for r in sorted(hub_rows, key=lambda r: (r.get("ok") is not None and bool(r.get("ok")), r.get("at") or 0)):
        how = "ok" if r.get("ok") else "open" if r.get("ok") is None else "FAILED"
        line = f"- [{how}, {r.get('route') or '?'}, {r.get('worker') or '?'}, {r.get('seconds') or '?'} s] {str(r.get('text') or '')[:140]}"
        if r.get("note"):
            line += f" ({str(r['note'])[:100]})"
        lines.append(line)
    lines += [f"- cfg said: {s[:160]}" for s in said]
    text = ""
    for ln in lines:
        if len(text) + len(ln) > limit:
            break
        text += ln + "\n"
    return text.strip(), len(hub_rows) + len(said)


def clean(raw: dict, known: list[str]) -> tuple[list[dict], list[dict]]:
    """Keep only what is within the limits: short new lessons, known traits, one step each."""
    seen = {re.sub(r"\W+", " ", k.lower()).strip() for k in known}
    lessons, traits = [], []
    for l in (raw.get("lessons") or [])[:MAX_LESSONS]:
        text = " ".join(str(l.get("text") or "").split())
        key = re.sub(r"\W+", " ", text.lower()).strip()
        if 12 <= len(text) <= 200 and key not in seen:
            seen.add(key)
            lessons.append({"text": text, "why": " ".join(str(l.get("why") or "").split())[:200]})
    used = set()
    for t in (raw.get("traits") or []):
        name = str(t.get("name") or "").lower()
        try:
            delta = float(t.get("delta") or 0)
        except (TypeError, ValueError):
            continue
        if name in TRAITS and name not in used and delta and len(traits) < MAX_TRAITS:
            used.add(name)
            traits.append({"name": name, "delta": STEP if delta > 0 else -STEP, "why": " ".join(str(t.get("why") or "").split())[:200]})
    return lessons, traits


class Reflection:
    def __init__(self, mind, hub, sync, ask, idle=lambda: True, now=time.time, local=time.localtime):
        """ask(prompt, schema, max_tokens) -> dict from the local model, or None when it is down."""
        self.mind, self.hub, self.sync, self.ask, self.idle, self.now, self.local = mind, hub, sync, ask, idle, now, local

    def due(self) -> bool:
        t = self.local(self.now())
        return t.tm_hour >= AFTER_HOUR and self.mind.setting("reflect_day") != time.strftime("%Y-%m-%d", t)

    def run(self, force: bool = False) -> dict:
        if not force and not self.due():
            return {"ran": False, "why": "not due"}
        if not self.sync or not self.sync.linked():
            return {"ran": False, "why": "no phone linked"}
        if not force and not self.idle():
            return {"ran": False, "why": "busy"}
        since = self.now() - 86400
        # tests, benchmarks and practice runs are not cfg: they teach nothing about what cfg wants
        rows = [r for r in self.hub.recent(400) if (r.get("at") or 0) >= since and (r.get("source") or "") not in NOT_CFG]
        said = [m["content"] for m in self.mind.q("SELECT content FROM message WHERE role='user' AND at>? ORDER BY id DESC LIMIT 60", (since,))]
        record, n = day_record(rows, said)
        day = time.strftime("%Y-%m-%d", self.local(self.now()))
        if n < MIN_EVENTS:
            self.mind.set_setting("reflect_day", day)
            return {"ran": True, "lessons": 0, "traits": 0, "why": "quiet day"}
        with heavy.Turn("nightly reflection") as turn:      # the laptop load rule: one heavy job at a time
            if not turn:
                return {"ran": False, "why": "the laptop is busy with another heavy job, or short of memory"}
            return self._reflect(record, n, day, said)

    def _reflect(self, record: str, n: int, day: str, said: list) -> dict:
        try:
            raw = self.ask(PROMPT.format(nl=MAX_LESSONS, nt=MAX_TRAITS, traits=", ".join(TRAITS), step=STEP, record=record), SCHEMA, 500)
        except Exception as e:
            return {"ran": False, "why": f"the laptop model failed: {str(e)[:120]}"}
        if not isinstance(raw, dict):
            return {"ran": False, "why": "the laptop model is down"}
        known = [s["text"] for s in self.mind.q("SELECT text FROM suggestion ORDER BY id DESC LIMIT 200")]
        known += [m["text"] for m in self.mind.list("LESSON")]
        lessons, traits = clean(raw, known)
        if not said:      # a trait is about how cfg wants to be spoken to: without cfg's own words there is no evidence
            traits = []
        for l in lessons:
            self.sync.suggest("LESSON", l["text"], l["why"] or "nightly reflection")
        for t in traits:
            self.sync.suggest(None, f"{t['name']} {t['delta']:+.1f}", t["why"] or "nightly reflection", kind="trait")
        self.mind.set_setting("reflect_day", day)
        self.mind.set_setting("reflect_last", json.dumps({"at": self.now(), "lessons": lessons, "traits": traits, "events": n}))
        return {"ran": True, "lessons": len(lessons), "traits": len(traits)}

    def status(self) -> dict:
        try:
            last = json.loads(self.mind.setting("reflect_last") or "null")
        except ValueError:
            last = None
        return {"day": self.mind.setting("reflect_day"), "last": last, "due": self.due()}
