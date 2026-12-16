"""One screen for everything that leaves the laptop for a worker phone or a free hosted model.

Worker phones and hosted models get nothing personal. Memory, files and earlier personal turns are kept back where
the request is built (chat.py); this screen is the last look at the text itself, used by every sender: a chat turn
answered by a phone, a check, a practice run, a job part. It catches an email address, a phone number, a street
address and the names cfg's memory knows. It cannot catch a private sentence without any of those, which is why the
senders keep personal context out by construction first.

The name list is rebuilt at each memory sync from the PERSON items and stays on the laptop (C:\\Geeg\\deny_names.txt,
one name per line; the swarm coordinator reads the same file).
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE = re.compile(r"(?<![\w.])(?:\+?\d{1,3}[ .-]?)?(?:\(\d{3}\)|\d{3})[ .-]\d{3}[ .-]\d{4}(?!\d)")
STREET = re.compile(r"\b\d{1,5}\s+(?:[A-Z][\w'.-]*\s+){1,3}(?:Street|St|Avenue|Ave|Road|Rd|Boulevard|Blvd|Drive|Dr|Lane|Ln|Way|Court|Ct|Place|Pl|Terrace|Circle)\b\.?")
WORD = re.compile(r"[A-Z][a-zA-Z'’-]{2,}")
# capitalised words in a PERSON item that are not the person's name
NOT_NAMES = {w.lower() for w in (
    "The This That These Those There Their They She Her Hers His Him Who Whom Whose What When Where Why How And But For Not With From "
    "Cfg Los Geeg Boss You Your Our Mom Mum Dad Mother Father Sister Brother Wife Husband Son Daughter Friend Uncle Aunt Cousin Partner "
    "Monday Tuesday Wednesday Thursday Friday Saturday Sunday January February March April May June July August September October "
    "November December Christmas Birthday Works Lives Likes Loves Has Was Will Can Call Calls Called Name Named Phone Email Address "
    "Street Avenue Road Google Android Spotify Claude Pokémon Pokemon Apple Windows English Spanish Doctor Boss Team Work Home").split()}
# names that are also everyday words: these only count with their capital letter
ALSO_WORDS = {"will", "mark", "rose", "may", "june", "april", "grace", "hope", "bill", "art", "pat", "sue", "jack", "rich", "dawn", "joy",
              "faith", "frank", "grant", "lane", "page", "penny", "ray", "rob", "summer", "sunny", "chase", "dean", "drew", "max", "miles"}
_cache: dict = {"at": None, "names": []}


class Kept(RuntimeError):
    """The text stays on the laptop: it looks personal."""


def path() -> Path:
    if os.environ.get("GEEG_DENY_NAMES"):
        return Path(os.environ["GEEG_DENY_NAMES"])
    if sys.platform == "win32" and "unittest" not in sys.modules:
        return Path(r"C:\Geeg\deny_names.txt")
    import tempfile
    return Path(tempfile.gettempdir()) / f"geeg-deny-names-{os.getpid()}.txt"


def names(p: Path | None = None) -> list[str]:
    p = p or path()
    try:
        at = p.stat().st_mtime
    except OSError:
        return []
    if _cache["at"] != (str(p), at):
        try:
            got = [ln.strip() for ln in p.read_text(encoding="utf-8").splitlines() if len(ln.strip()) >= 3]
        except OSError:
            got = []
        _cache.update(at=(str(p), at), names=got)
    return _cache["names"]


def names_from(items: list[str]) -> list[str]:
    """The names in PERSON memory items: capitalised words that are not ordinary sentence words."""
    out = {}
    for text in items:
        for w in WORD.findall(text or ""):
            w = w.rstrip("'’-")
            if w.endswith(("'s", "’s")):
                w = w[:-2]
            if len(w) >= 3 and w.lower() not in NOT_NAMES:
                out.setdefault(w.lower(), w)
    return sorted(out.values(), key=str.lower)


# in SELF and FACT items only a word that is plainly a name counts: a capitalised word in every fact would stop too much
NAMED = re.compile(r"\b(?:name is|named|called|known as|I am|I'm|lives? (?:in|on|at)|moved to|from|works? (?:at|for)|born in|"
                   r"(?:wife|husband|partner|mother|mom|mum|father|dad|sister|brother|son|daughter|friend|boss|landlord|doctor|dentist|neighbou?r)"
                   r"(?: is|,)?)\s+(?:(?:Dr|Mr|Mrs|Ms|Miss)\.?\s+)?((?:[A-Z][a-zA-Z'’-]{2,}\s?){1,3})")


def names_named(items: list[str]) -> list[str]:
    out = []
    for text in items:
        for m in NAMED.finditer(text or ""):
            out += names_from([m.group(1)])
    return out


def write_names(mind, p: Path | None = None) -> int:
    """Rebuilds the list from the memory: every name in a PERSON item, and names, places and contacts that a SELF or
    FACT item introduces ("my name is ...", "lives in ...", "my dentist ..."). "cfg" and "los" are placeholders and
    stay out. -> how many names. The file never leaves the laptop."""
    p = p or path()
    rows = mind.q("SELECT text FROM memory WHERE forgotten=0 AND category='PERSON'")
    other = mind.q("SELECT text FROM memory WHERE forgotten=0 AND category IN ('SELF','FACT')")
    got = sorted({n.lower(): n for n in names_from([r["text"] for r in rows]) + names_named([r["text"] for r in other])}.values(), key=str.lower)
    try:
        old = p.read_text(encoding="utf-8") if p.exists() else None
        new = "\n".join(got) + ("\n" if got else "")
        if old != new:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(new, encoding="utf-8")
    except OSError:
        return 0
    return len(got)


def looks_personal(text: str, deny: list[str] | None = None) -> str | None:
    """None, or what was found, in plain words (never the found text itself)."""
    text = text or ""
    if EMAIL.search(text):
        return "an email address"
    if PHONE.search(text):
        return "a phone number"
    if STREET.search(text):
        return "a street address"
    for n in (names() if deny is None else deny):
        flags = 0 if n.lower() in ALSO_WORDS else re.I
        if re.search(r"(?<![\w])" + re.escape(n) + r"(?![\w])", text, flags):
            return "a name from your memory"
    return None


def check_messages(msgs: list, deny: list[str] | None = None) -> str | None:
    """The same for a list of chat messages. System text is the app's own wording and is not screened."""
    for m in msgs or []:
        if isinstance(m, dict) and m.get("role") != "system" and isinstance(m.get("content"), str):
            why = looks_personal(m["content"], deny)
            if why:
                return why
    return None


def request_text(req: dict) -> str:
    """Everything in a queued task that a worker would read."""
    parts = [str(req.get("prompt") or "")]
    parts += [m["content"] for m in req.get("messages") or [] if isinstance(m, dict) and m.get("role") != "system" and isinstance(m.get("content"), str)]
    spec = req.get("spec") if isinstance(req.get("spec"), dict) else {}
    parts.append(str(spec.get("goal") or ""))
    parts += [f"{cx.get('title') or ''}\n{cx.get('text') or ''}" for cx in spec.get("context") or [] if isinstance(cx, dict)]
    parts += [str(x) for x in spec.get("constraints") or []]
    return "\n".join(p for p in parts if p)
