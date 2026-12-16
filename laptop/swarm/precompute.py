"""Ready answers: three questions cfg asks often are answered from the laptop's own records, by code, with no model.

  "what's my plan today"        the PLAN and EVENT memory items that name today
  "what are my open tasks"      the open tasks of every project
  "what did I decide recently"  the project decisions of the last 14 days

Nothing is guessed: when the records hold nothing for the question, there is no ready answer and the question goes
to a model as before. The text is put together again when the day or the records change, and kept in between, so a
question costs one small read. These answers are cfg's own records: they are given on the laptop and to the N30
only, never to a worker phone or a hosted model.
"""
from __future__ import annotations

import datetime
import re
import time

PLAN = re.compile(r"\b(what(?:'s| is| are)? ?(?:my|the|our) (?:plans?|schedule|agenda)(?: for)? (?:today|the day)"
                  r"|what(?:'s| is) (?:on|planned|happening)(?: for)? today|what (?:am i|are we) doing today"
                  r"|what do i have (?:on |planned |going on )?today|today'?s (?:plans?|schedule|agenda))\b", re.I)
TASKS = re.compile(r"\b(what(?:'s| is| are)? ?(?:my|the|our) (?:open |remaining |unfinished )?(?:tasks?|to-?dos?|to-?do list)"
                   r"|what(?:'s| is) (?:left|still) (?:to do|open)|what do i (?:still )?(?:have|need) to do"
                   r"|(?:list|show|read)(?: me)? (?:my|the|our) (?:open )?(?:tasks?|to-?dos?))\b", re.I)
DECISIONS = re.compile(r"\b(what (?:did|have) (?:i|we) decided?(?: on)? (?:recently|lately|this week|so far)"
                       r"|(?:my|our|the) (?:recent|latest|last) decisions?|recent decisions?"
                       r"|what (?:were|are) (?:my|our|the) (?:recent |latest |last )?decisions)\b", re.I)
KINDS = (("plan", PLAN), ("tasks", TASKS), ("decisions", DECISIONS))
DAYS, MAX_LINES, MAX_LEN = 14, 12, 90      # short enough to be read aloud


def which(text: str) -> str | None:
    """-> "plan", "tasks", "decisions" or None. Only a short, plain question counts: a longer one wants more than a list."""
    t = (text or "").strip()
    if not t or len(t) > 90:
        return None
    return next((k for k, rx in KINDS if rx.search(t)), None)


def _names_today(text: str, day: datetime.date) -> bool:
    low = text.lower()
    month, short = day.strftime("%B").lower(), day.strftime("%b").lower()
    return bool(re.search(r"\btoday\b|\btonight\b|\bthis (morning|afternoon|evening)\b", low)
                or re.search(rf"\b{day.strftime('%A').lower()}\b", low) and not re.search(r"\b(next|last|every) \w+day\b", low)
                or re.search(rf"\b({month}|{short})\.? {day.day}(st|nd|rd|th)?\b", low)
                or day.isoformat() in low or f"{day.month}/{day.day}" in low)


def _short(t: str) -> str:
    t = " ".join(t.split())
    return t if len(t) <= MAX_LEN else t[:MAX_LEN - 1].rstrip() + "…"


def _more(n: int, word: str) -> str:
    return f" And {n - MAX_LINES} more {word}." if n > MAX_LINES else ""


class Ready:
    def __init__(self, mind, now=time.time):
        self.mind, self.now = mind, now
        self._kept: dict[str, tuple] = {}

    def _stamp(self, kind: str, day: datetime.date) -> tuple:
        if kind == "plan":
            r = self.mind.q("SELECT COUNT(*) AS n, COALESCE(MAX(updated), 0) AS u FROM memory WHERE forgotten=0 AND superseded IS NULL AND category IN ('PLAN','EVENT')")[0]
        elif kind == "tasks":
            r = self.mind.q("SELECT COUNT(*) AS n, COALESCE(MAX(updated), 0) AS u FROM task")[0]
        else:
            r = self.mind.q("SELECT COUNT(*) AS n, COALESCE(MAX(at), 0) AS u FROM decision")[0]
        return (day.isoformat(), r["n"], r["u"])

    def answer(self, text: str) -> str | None:
        kind = which(text)
        return self.get(kind) if kind else None

    def get(self, kind: str) -> str | None:
        day = datetime.date.fromtimestamp(self.now())
        stamp = self._stamp(kind, day)
        kept = self._kept.get(kind)
        if kept and kept[0] == stamp:
            return kept[1]
        out = getattr(self, "_" + kind)(day)
        self._kept[kind] = (stamp, out)
        return out

    def refresh(self) -> dict:
        """Puts all three together again (the nightly run calls this, so the first question of the day is as quick
        as the rest). -> which ones have an answer."""
        self._kept.clear()
        return {k: self.get(k) is not None for k, _ in KINDS}

    def card(self) -> dict:
        """The today card for the phone and the Desktop: the three ready answers (None where the records hold nothing)."""
        day = datetime.date.fromtimestamp(self.now())
        return {"day": day.isoformat(), **{k: self.get(k) for k, _ in KINDS}}

    def _plan(self, day):
        rows = self.mind.q("SELECT text, created, updated FROM memory WHERE forgotten=0 AND superseded IS NULL AND category IN ('PLAN','EVENT') ORDER BY updated DESC")
        said_on = lambda r: datetime.date.fromtimestamp(r["created"] or r["updated"] or 0)
        hits = []
        for r in rows:
            low = r["text"].lower()
            rel = re.search(r"\btoday\b|\btonight\b|\bthis (morning|afternoon|evening)\b", low)
            if _names_today(r["text"], day) and (not rel or said_on(r) == day):      # "today", said last week, was that day
                hits.append(r["text"])
            elif re.search(r"\btomorrow\b", low) and said_on(r) == day - datetime.timedelta(days=1):
                hits.append(r["text"])
        if not hits:
            return None
        lines = [f"- {_short(t)}" for t in hits[:MAX_LINES]]
        return f"For today, {day.strftime('%A, %B')} {day.day}, I have {len(hits)} {'thing' if len(hits) == 1 else 'things'} noted:\n" \
               + "\n".join(lines) + _more(len(hits), "in memory")

    def _tasks(self, day):
        rows = self.mind.q("SELECT t.text AS text, p.name AS project FROM task t JOIN project p ON p.id=t.project WHERE t.done=0 "
                           "ORDER BY p.updated DESC, t.id")
        if not rows:
            return None
        lines, last = [], None
        for r in rows[:MAX_LINES]:
            if r["project"] != last:
                lines.append(f"{r['project']}:")
                last = r["project"]
            lines.append(f"- {_short(r['text'])}")
        n = len(rows)
        return f"You have {n} open {'task' if n == 1 else 'tasks'}.\n" + "\n".join(lines) + _more(n, "on the Projects page")

    def _decisions(self, day):
        since = self.now() - DAYS * 86400
        rows = self.mind.q("SELECT d.text AS text, d.at AS at, p.name AS project FROM decision d JOIN project p ON p.id=d.project "
                           "WHERE d.at>=? ORDER BY d.at DESC", (since,))
        if not rows:
            return None
        lines = []
        for r in rows[:MAX_LINES]:
            d = datetime.date.fromtimestamp(r["at"])
            lines.append(f"- {d.strftime('%b')} {d.day}, {r['project']}: {_short(r['text'])}")
        n = len(rows)
        return f"In the last {DAYS} days you decided {n} {'thing' if n == 1 else 'things'}.\n" + "\n".join(lines) + _more(n, "on the Projects page")
