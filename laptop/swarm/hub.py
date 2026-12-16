"""The hub: every request to the laptop gets one route and one line in one shared log (finish plan, step 3).

Whatever sends it (the N30, the Desktop page, a worker phone), a request is first routed one of four ways:

  direct  the chosen brain answers (Claude when it is at the helm, else the laptop model, or a named model)
  tool    one tool runs first and its result goes to the brain: calculator, clock, web search, memory,
          project files, or the image maker
  worker  one phone does it alone: small given-text jobs (extract, classify, translate, summarise a pasted
          text) that do not need the brain, so the brain stays free
  swarm   split over the phones, cross-checked and merged: research and comparisons with several parts

The route comes from what the request needs (fresh facts, exact arithmetic, an image, code, a long text),
its kind and size, and which devices are up, free and cool. `Triage` still makes the direct-or-swarm call
(rules first, then one short question to the laptop model); this adds the tool and worker routes, the
product the request wants (answer, document, code, spreadsheet, image) and the device check.
"""
from __future__ import annotations

import ast
import json
import operator
import datetime
import re
import time

import codetools

ROUTES = ("direct", "tool", "worker", "swarm")
PRODUCTS = ("answer", "document", "code", "spreadsheet", "image")

IMAGE = re.compile(r"\b(draw|sketch|paint|illustrat\w+|generate (an? )?(image|picture|photo)|make (me )?(an? )?(image|picture|logo|icon|wallpaper|poster)|"
                   r"(an? )?(image|picture|logo|icon|wallpaper|poster) of)\b", re.I)
SHEET = re.compile(r"\b(spreadsheet|excel|\.xlsx|\.csv|csv file|budget sheet|as a sheet|in a sheet)\b", re.I)
DOC = re.compile(r"\b(write|draft|prepare|put together|create|make)\b.{0,40}\b(report|document|guide|manual|letter|essay|proposal|memo|"
                 r"article|cover letter|resume|handbook|checklist|plan document|blog post|one-pager)\b|\b(as a|in a) (pdf|word doc\w*|markdown file)\b", re.I | re.S)
CODE = re.compile(r"\b(write|build|create|make|code|implement|program)\b.{0,60}(\b(script|program|app|function|class|module|project|cli|"
                  r"command[- ]line tool|library|bot|game|website|web page|api|parser|unit ?tests?)\b|\b\w+\([\w\s,=*:]*\))"
                  r"|\b(write|build|create|make|code|implement)\b.{0,80}\bin (python|javascript|typescript|rust|go|java|c\+\+|c#|bash)\b(?! style)",
                  re.I | re.S)
HELPERS = ("calculator", "clock", "units", "dates", "count")      # tools that run in code and hand the model an exact line
CALC = re.compile(r"^\s*(what(?:'s| is)|calculate|compute|how much is|work out|solve)?\s*[:,]?\s*([-+(]?\s*\d[\d\s.,]*(?:\s*(?:[-+*/x×÷^%]|\*\*|plus|minus|times|"
                  r"multiplied by|divided by|over|to the power of|percent of|% of)\s*[-+(]?\s*\d[\d\s.,)]*)+)\s*\??\s*$", re.I)
CLOCK = re.compile(r"\b(what(?:'s| is) the (time|date)|what time is it|what day is it|today'?s date|what(?:'s| is) today)\b", re.I)
WEB = re.compile(r"\b(latest|news|headline|right now|currently|current (price|version|status|score|weather)|price of|weather|forecast|"
                 r"score of|stock|search (the )?web|look up|look online|google|who won|released yet|release date)\b", re.I)
MEMORY = re.compile(r"\b(what (did|do) (i|you|we) (say|tell|know|decide|remember)|do you remember|remind me what|what(?:'s| is) my\b|"
                    r"what are my\b|from (my|your) memory)\b", re.I)
FILES = re.compile(r"\b(in|from|search|check|find in|look in) (my |the )?(project )?(files?|notes|documents?|docs)\b|\bproject files?\b", re.I)
# Small jobs on a text the request itself carries: a phone can do these alone.
GIVEN = re.compile(r"^\s*(extract|pull out|list|classify|label|tag|categori[sz]e|translate|summari[sz]e|shorten|rewrite|proofread|fix the "
                   r"(spelling|grammar) (in|of)|is this (spam|positive|negative))\b.{0,80}?(:|\bthis\b|\bthe following\b|\bbelow\b)", re.I | re.S)
NAMED = re.compile(r"\b(on|with|use|ask|send (this|it) to) (P[1-9]|L1|C[1-9])\b", re.I)

_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.Pow: operator.pow, ast.Mod: operator.mod, ast.USub: operator.neg, ast.UAdd: operator.pos, ast.FloorDiv: operator.floordiv}
_WORDS = (("multiplied by", "*"), ("divided by", "/"), ("to the power of", "**"), ("percent of", "/100*"), ("% of", "/100*"),
          ("plus", "+"), ("minus", "-"), ("times", "*"), ("over", "/"), ("×", "*"), ("÷", "/"), ("^", "**"))


def calculate(expr: str) -> str | None:
    """Exact arithmetic for a plain expression ('17 times 23', '15% of 80', '(4+5)*3'). None if it is not one."""
    e = expr.lower().strip().rstrip("?").strip()
    for w, op in _WORDS:
        e = e.replace(w, op)
    e = re.sub(r"(?<=\d)\s*x\s*(?=\d)", "*", e)
    e = re.sub(r"(?<=\d),(?=\d{3}\b)", "", e)
    if not re.fullmatch(r"[\d\s.+\-*/()%]+", e) or len(e) > 120:
        return None

    def ev(n):
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return n.value
        if isinstance(n, ast.BinOp) and type(n.op) in _OPS:
            a, b = ev(n.left), ev(n.right)
            if isinstance(n.op, ast.Pow) and (abs(b) > 64 or abs(a) > 1e6):
                raise ValueError("too big")
            return _OPS[type(n.op)](a, b)
        if isinstance(n, ast.UnaryOp) and type(n.op) in _OPS:
            return _OPS[type(n.op)](ev(n.operand))
        raise ValueError("not arithmetic")
    try:
        v = ev(ast.parse(e, mode="eval").body)
    except (ValueError, SyntaxError, ZeroDivisionError, OverflowError, TypeError):
        return None
    if isinstance(v, float):
        v = round(v, 10)
        if v.is_integer():
            v = int(v)
    return f"{v:,}" if isinstance(v, int) else f"{v:,.10g}"


def product_of(text: str) -> str:
    if IMAGE.search(text):
        return "image"
    if SHEET.search(text):
        return "spreadsheet"
    if CODE.search(text):
        return "code"
    if DOC.search(text):
        return "document"
    return "answer"


class Hub:
    ready = None            # precompute.Ready.answer once the laptop app wires it: today's plan, open tasks, recent decisions
    media_parse = None      # media.parse once the laptop app wires it: films, music and HomeHub commands need no model
    def __init__(self, db, lock, triage=None, devices=None, fits=None, now=time.time):
        """triage: Triage (direct or swarm). devices() -> [{id, up, busy, hot, held, size_b}] for the phones.
        fits(kind, device) -> bool: big enough for that kind."""
        self.db, self.lock, self.triage, self.now = db, lock, triage, now
        self.devices = devices or (lambda: [])
        self.fits = fits or (lambda kind, d: True)
        with lock:
            db.execute("CREATE TABLE IF NOT EXISTS hub_log (id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL, source TEXT, text TEXT, "
                       "route TEXT, tool TEXT, product TEXT, kind TEXT, worker TEXT, model TEXT, seconds REAL, ok INTEGER, ref TEXT, note TEXT)")

    # ---------- routing ----------
    def usable(self, kind: str | None = None) -> list[dict]:
        return [d for d in self.devices() if d.get("up") and not d.get("hot") and not d.get("held")
                and (kind is None or self.fits(kind, d))]

    def route(self, text: str, picked: str = "auto") -> dict:
        """picked: what cfg chose in the picker ('auto', 'helm', 'swarm', a device id…). A choice by name wins.
        "level" is where the smallest-first ladder starts a direct answer (0 small talk … 3 hard): benchmark row 9."""
        import ladder
        text = (text or "").strip()
        t = self.triage.decide(text) if self.triage else {"kind": "QUICK_ANSWER", "mode": "direct", "needs_web": False,
                                                          "needs_confirm": False, "est_parts": 1, "by": "rule"}
        d = self._route(text, picked, t)
        d.setdefault("level", ladder.difficulty(text, t["kind"], t.get("est_parts") or 1))
        return d

    def _route(self, text: str, picked: str, t: dict) -> dict:
        product = product_of(text)
        needs = [n for n, on in (("image", product == "image"), ("code", product == "code"), ("web", bool(WEB.search(text)) or t["needs_web"]),
                                 ("long_context", len(text) > 6000)) if on]
        d = {"route": "direct", "tool": None, "product": product, "kind": t["kind"], "needs": needs, "target": None,
             "needs_confirm": t["needs_confirm"], "est_parts": t["est_parts"], "by": t["by"], "why": "the brain answers"}
        named = NAMED.search(text)
        if picked not in ("auto", "", None):      # cfg chose who answers: only the no-model helpers still run first
            chosen = "swarm" if picked == "swarm" else "worker" if re.fullmatch(r"P\d+", str(picked)) else "direct"
            self._tool(d, text, only_helpers=True)
            d.update(route=chosen, target=picked if chosen == "worker" else None, why="picked by name")
            return d
        if named and named.group(3).upper().startswith("P"):
            return {**d, "route": "worker", "target": named.group(3).upper(), "why": "the request names that phone"}
        if self._tool(d, text):
            return d
        if product == "answer" and GIVEN.search(text) and len(text) <= 5000:
            free = self.usable("extract")
            if free:
                return {**d, "route": "worker", "kind": "extract" if not re.match(r"\s*(summari|shorten)", text, re.I) else "summarize",
                        "why": "a small job on a given text: one phone can do it"}
            d["why"] = "a phone could do this, but none is free and cool"
            return d
        if t["mode"] == "swarm" and product in ("answer", "document"):
            if len(self.usable()) >= 2:
                return {**d, "route": "swarm", "why": f"about {t['est_parts']} separate parts"}
            d["why"] = "it would split, but fewer than two phones are free and cool"
        return d

    def _tool(self, d: dict, text: str, only_helpers: bool = False) -> bool:
        """Sets d['tool'] when exactly one tool should run first. Helpers (calculator, clock) also run for a named model."""
        m = CALC.match(text)
        if m and calculate(m.group(2)) is not None:
            d.update(route="tool", tool="calculator", why="exact arithmetic")
        elif codetools.which(text):      # before the clock: "what day is March 3" is date arithmetic, not the time now
            d.update(route="tool", tool=codetools.which(text), why="computed in code, exactly")
        elif CLOCK.search(text) and len(text) < 80:
            d.update(route="tool", tool="clock", why="the laptop's clock knows")
        elif self.media_parse is not None and self.media_parse(text):
            d.update(route="tool", tool="media", product="answer", why="a film, music or media server command")
        elif only_helpers:
            return False
        elif self.ready is not None and self.ready(text):
            d.update(route="tool", tool="ready", product="answer", why="kept ready from the laptop's own records")
        elif d["product"] == "image":
            d.update(route="tool", tool="image", why="it asks for a picture")
        elif MEMORY.search(text):
            d.update(route="tool", tool="memory", why="it asks what Geeg remembers")
        elif FILES.search(text):
            d.update(route="tool", tool="files", why="it asks about project files")
        elif "web" in d["needs"] and d["product"] == "answer" and d["est_parts"] < 2:
            d.update(route="tool", tool="web", why="it needs fresh facts")
        return d["tool"] is not None

    # ---------- tools that need no model ----------
    def run_helper(self, tool: str, text: str) -> str | None:
        if tool == "calculator":
            m = CALC.match(text)
            v = calculate(m.group(2)) if m else None
            return f"Calculator: {m.group(2).strip()} = {v}" if v is not None else None
        if tool == "clock":
            return "Laptop clock: " + time.strftime("%A, %B %d, %Y, %I:%M %p", time.localtime(self.now()))
        if tool == "dates":
            return codetools.dates(text, datetime.date.fromtimestamp(self.now()))
        if tool in codetools.TOOLS:
            return codetools.TOOLS[tool](text)
        return None

    # ---------- the one log ----------
    def log(self, source: str, text: str, decision: dict | None = None, **f) -> int:
        d = decision or {}
        row = {"at": self.now(), "source": source, "text": (text or "")[:500], "route": d.get("route"), "tool": d.get("tool"),
               "product": d.get("product"), "kind": d.get("kind"), "worker": None, "model": None, "seconds": None, "ok": None,
               "ref": None, "note": d.get("why")}
        row.update({k: v for k, v in f.items() if k in row})
        with self.lock:
            return self.db.execute(f"INSERT INTO hub_log ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                                   tuple(row.values())).lastrowid

    def finish(self, hid: int, **f):
        keep = {k: v for k, v in f.items() if k in ("worker", "model", "seconds", "ok", "ref", "note", "route", "tool")}
        if not keep or not hid:
            return
        if "ok" in keep:
            keep["ok"] = int(bool(keep["ok"]))
        with self.lock:
            self.db.execute(f"UPDATE hub_log SET {', '.join(k + '=?' for k in keep)} WHERE id=?", (*keep.values(), hid))

    def settle(self, view) -> int:
        """Close the log lines of queued work. view(ref) -> {"final", "worker", "text", "error"} or None."""
        with self.lock:
            open_ = self.db.execute("SELECT id, ref, at FROM hub_log WHERE ok IS NULL AND (ref GLOB 't[0-9]*' OR ref GLOB 'j[0-9]*') "
                                    "AND at>?", (self.now() - 86400,)).fetchall()
        n = 0
        for hid, ref, at in open_:
            v = view(ref)
            if v and v.get("final"):
                self.finish(hid, worker=v.get("worker") or ("Swarm" if ref[0] == "j" else None), seconds=round(self.now() - at, 1),
                            ok=v.get("text") is not None, **({"note": str(v["error"])[:200]} if v.get("error") else {}))
                n += 1
        return n

    def recent(self, limit: int = 100, source: str | None = None) -> list[dict]:
        cols = ("id", "at", "source", "text", "route", "tool", "product", "kind", "worker", "model", "seconds", "ok", "ref", "note")
        sql = f"SELECT {', '.join(cols)} FROM hub_log " + ("WHERE source=? " if source else "") + "ORDER BY id DESC LIMIT ?"
        with self.lock:
            return [dict(zip(cols, r)) for r in self.db.execute(sql, ((source, limit) if source else (limit,)))]

    def summary(self) -> dict:
        with self.lock:
            rows = self.db.execute("SELECT route, COUNT(*), AVG(seconds), SUM(ok) FROM hub_log WHERE at>? GROUP BY route",
                                   (self.now() - 86400,)).fetchall()
        return {r[0] or "?": {"n": r[1], "avg_s": round(r[2], 1) if r[2] is not None else None, "ok": r[3] or 0} for r in rows}
