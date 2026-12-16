"""Front-door triage: answer directly, or split the job across the swarm (brief item 2).

One short call on the laptop model (thinking off, 80 tokens, a JSON schema) decides
`{kind, mode: "direct"|"swarm", needs_web, needs_confirm, est_parts}`. It is skipped when the plain
rules are sure, cached by the normalised text in swarm.db, and falls back to the rules when the
laptop model is down. The default is always `direct`: measured on the laptop, the 9B alone answered an
ordinary question in 9 s and was right, while the swarm took 99 s and made things up. The swarm is used
only for research, compare and summarise-many jobs with at least two independent parts, and never for
a kind where the learner has seen the swarm keep losing to the laptop model alone.
"""
from __future__ import annotations

import json
import re
import time

SWARM_KINDS = ("LONG_RESEARCH", "BIG_THINKING")
# The N30's tier C rule: these ask first.
# Only when the request asks for the action itself ("delete my…", "…and then email it"), not when a question
# merely mentions one ("which one should I buy").
CONFIRM = re.compile(r"(^|[.;!?]\s*|\b(and|then|please|can you|could you|go ahead and)\s+)"
                     r"(call|phone|dial|text|sms|message|e-?mail|send|delete|remove|erase|wipe|pay|buy|order|purchase|"
                     r"transfer|install|uninstall)\b", re.I)
WEB = re.compile(r"\b(today|tonight|latest|news|current|right now|price of|weather|score|search (the )?web|look up)\b", re.I)
SURE_LEN = 80
MANY = re.compile(r"\b(compare|versus|vs\.?|each of|for each|all of these|these (\w+ )?(articles|files|documents|options)|"
                  r"pros and cons of .+ and |summari[sz]e (these|all|each))\b", re.I)
SCHEMA = {"type": "object", "additionalProperties": False,
          "required": ["kind", "mode", "needs_web", "needs_confirm", "est_parts"],
          "properties": {"kind": {"type": "string"}, "mode": {"type": "string", "enum": ["direct", "swarm"]},
                         "needs_web": {"type": "boolean"}, "needs_confirm": {"type": "boolean"},
                         "est_parts": {"type": "integer", "minimum": 1, "maximum": 6}}}
PROMPT = ("Sort this request for an assistant. Reply with JSON only.\n"
          "kind: one of {kinds}.\n"
          "mode: \"swarm\" only if the request is research, a comparison or a summary of several things AND it splits into "
          "2 or more parts that can be worked on separately; otherwise \"direct\".\n"
          "needs_web: true if it needs fresh facts from the internet.\n"
          "needs_confirm: true if it would call, text, mail, delete, spend money or install something.\n"
          "est_parts: how many separate parts (1 if direct).\n\nRequest: {text}")


def norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())[:500]


class Triage:
    def __init__(self, db, lock, classify, kinds, ask=None, rules=None, l1_only=None):
        """ask(prompt, schema) -> dict or None (the laptop model); l1_only(kind) -> True when the swarm keeps losing."""
        self.db, self.lock, self.classify, self.kinds = db, lock, classify, list(kinds)
        self.ask, self.rules, self.l1_only = ask, rules or [], l1_only or (lambda kind: False)
        with lock:
            db.execute("CREATE TABLE IF NOT EXISTS triage (key TEXT PRIMARY KEY, verdict TEXT NOT NULL, at REAL NOT NULL)")

    def by_rule(self, text: str) -> dict:
        kind = self.classify(text)
        many = bool(MANY.search(text))
        return {"kind": kind, "mode": "swarm" if many and kind in SWARM_KINDS and len(text) > 80 else "direct",
                "needs_web": bool(WEB.search(text)), "needs_confirm": bool(CONFIRM.search(text)),
                "est_parts": 2 if many else 1}

    def sure(self, text: str) -> bool:
        """A short message that matches at most one kind rule and has no sign of several parts."""
        hits = sum(1 for _, pat in self.rules if re.search(pat, text, re.I))
        return len(text) <= SURE_LEN and hits <= 1 and not MANY.search(text)

    def _finish(self, v: dict, by: str) -> dict:
        if v["mode"] == "swarm" and (v["est_parts"] < 2 or v["kind"] not in SWARM_KINDS or self.l1_only(v["kind"])):
            v["mode"] = "direct"
        return {**v, "by": by}

    def decide(self, text: str) -> dict:
        text = (text or "").strip()
        rule = self.by_rule(text)
        if self.sure(text):
            return self._finish(rule, "rule")
        key = norm(text)
        with self.lock:
            row = self.db.execute("SELECT verdict FROM triage WHERE key=?", (key,)).fetchone()
        if row:
            try:
                return self._finish(json.loads(row[0]), "cache")
            except ValueError:
                pass
        got = None
        if self.ask:
            try:
                got = self.ask(PROMPT.format(kinds=", ".join(self.kinds), text=text[:1500]), SCHEMA)
            except Exception:
                got = None
        if not isinstance(got, dict) or got.get("mode") not in ("direct", "swarm"):
            return self._finish(rule, "fallback")
        # the rules name the kind when they matched something; the model's kind only fills in when they did not
        named = any(re.search(pat, text, re.I) for _, pat in self.rules)
        parts = max(1, min(6, int(got.get("est_parts") or 1)))
        v = {"kind": rule["kind"] if named or got.get("kind") not in self.kinds else got["kind"],
             # the small model counts parts better than it names the mode: several parts on a compare-style request is a swarm job
             "mode": "swarm" if got["mode"] == "swarm" or (parts >= 2 and MANY.search(text)) else "direct",
             "needs_web": bool(got.get("needs_web")) or rule["needs_web"],
             # the rules win on "ask first": a model saying no must not skip a confirmation
             "needs_confirm": bool(got.get("needs_confirm")) or rule["needs_confirm"],
             "est_parts": parts}
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO triage (key, verdict, at) VALUES (?,?,?)", (key, json.dumps(v), time.time()))
        return self._finish(v, "model")
