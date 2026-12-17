"""One matcher for a case's expect.all / any / none phrases, shared by every code check
(evalbrain.fixed, evalloop.check, evalfarm.fixed_check). Grading thread, Dec 16 (cfg 21:44Z: make testing as
accurate as it can be).

Plain substring checks gave wrong grades both ways:
  - false passes: "3" matched "13" or "0.3", "7" matched "17", "no" matched "not" or "know", "less" matched "unless"
  - false fails: evalbrain.fixed was case-sensitive, so "North" missed "north" and "Yes" missed "yes"

Rules here:
  - case-insensitive; curly quotes, non-breaking spaces and Unicode dashes/minus are folded first
  - a phrase that starts with a letter, digit or _ must start a word (no letter, digit or _ just before it)
  - a phrase that ends with a letter, digit or _ must end a word, with these allowances:
      * a word may take a plural "s" or "es" ("oat" matches "oats")
      * a number may take a zero decimal tail ("3" matches "3.0" and "3.00", not "3.5")
      * a decimal phrase also matches a longer decimal that rounds to it, half up ("8.05" matches "8.0467",
        "37.8" matches "37.78"; "0.5" does not match "0.55")
  - a number must not sit inside a bigger number: not after "1." or "1," or a sign ("-3" is not "3"),
    not before ".5", ",000" or ":15"
  - a phrase that starts or ends with a symbol ("**", "\n-", "[1, 9]") keeps plain substring matching at that end
"""
import re

_FOLD = str.maketrans({"\u2212": "-", "\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-", "\u2014": "-",
                       "\u00a0": " ", "\u202f": " ", "\u2009": " ", "\u2018": "'", "\u2019": "'",
                       "\u201c": '"', "\u201d": '"'})


def fold(s: str) -> str:
    return (s or "").translate(_FOLD).lower()


def _w(ch: str) -> bool:
    return ch.isalnum() or ch == "_"


def _pattern(phrase: str) -> re.Pattern:
    p = fold(phrase)
    body = re.escape(p)
    head = tail = ""
    if p and _w(p[0]):
        if p[0].isdigit():
            # not inside a bigger number, and not a negative number when the phrase is positive
            head = r"(?<![\w])(?<!\d[.,:])(?<!(?<![\w])-)"
        else:
            head = r"(?<![\w])"
    if p and _w(p[-1]):
        if p[-1].isdigit():
            tail = r"(?:\.0+)?(?![\w])(?![.,:]\d)"
        else:
            tail = r"(?:e?s)?(?![\w])"
    return re.compile(head + body + tail)


_CACHE: dict[str, re.Pattern] = {}


_DEC = re.compile(r"^\d+\.\d+$")
_NUM = re.compile(r"(?<![\w.,:])(?<!(?<![\w])-)(\d+)\.(\d+)(?![\w])(?![.,:]\d)")


def _rounds_to(text: str, phrase: str) -> bool:
    from decimal import Decimal, ROUND_HALF_UP
    places = len(phrase.split(".")[1])
    want = Decimal(phrase)
    for m in _NUM.finditer(text):
        if len(m.group(2)) > places:
            got = Decimal(m.group(1) + "." + m.group(2)).quantize(Decimal(1).scaleb(-places), ROUND_HALF_UP)
            if got == want:
                return True
    return False


def has(text: str, phrase: str) -> bool:
    """True when phrase appears in text under the rules above."""
    if not phrase:
        return True
    pat = _CACHE.get(phrase)
    if pat is None:
        pat = _CACHE[phrase] = _pattern(phrase)
    t = fold(text)
    if pat.search(t):
        return True
    p = fold(phrase).strip()
    return bool(_DEC.match(p)) and _rounds_to(t, p)


def missing_all(text: str, phrases) -> list:
    return [w for w in phrases or [] if not has(text, w)]


def any_hit(text: str, phrases) -> bool:
    return any(has(text, w) for w in phrases or [])


def said(text: str, phrases) -> list:
    return [w for w in phrases or [] if has(text, w)]


TURN_SEP = "\n---\n"


def final_turn(case: dict, text: str) -> str:
    """For a multi-turn case ("turns"), the phrase checks look only at the reply to the last turn. The phone joins
    the replies with a "---" line; checking the whole transcript let an early echo ("Got it, I'll remember B7")
    pass a final turn that forgot, and failed a right final answer over an old fact named earlier."""
    if not case.get("turns") or not text:
        return text or ""
    return text.split(TURN_SEP)[-1]


_MARK = re.compile(r"(?i)(?:final answer|answer\s*(?:is|:)|\*\*answer|so,|so the|so you|so it|so that|therefore|thus|that means|which means|in total|altogether|result is|equals?\b)")
_SENT = re.compile(r"(?<!\d)[.!?](?:\)|\*\*)?\s+(?=\S)")


def final_region(text: str) -> str:
    """Where the answer's conclusion is: from the last "answer is / so / therefore ..." marker to the end, or else the
    last sentence of the last non-empty line."""
    t = (text or "").strip()
    marks = list(_MARK.finditer(t))
    if marks:
        return t[marks[-1].start():]
    lines = [x for x in t.splitlines() if x.strip() and x.strip() not in ("---", "```")]
    last = lines[-1] if lines else t
    parts = [p for p in _SENT.split(last) if p.strip()]
    return parts[-1] if parts else last


def clear(case: dict, text: str) -> bool:
    """True when the expected phrases sit in the conclusion itself, not only in the working before it."""
    e = case.get("expect") or {}
    region = final_region(final_turn(case, text))
    return not missing_all(region, e.get("all")) and (not e.get("any") or any_hit(region, e["any"]))
