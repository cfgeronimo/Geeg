"""Small exact tools the hub runs in code, so no model has to reason out what a few lines can compute:
unit conversions, date arithmetic and counting. Each takes the request and returns one exact line, or None when the
request is not plainly one of these. (The calculator and the clock live in hub.py.)"""
from __future__ import annotations

import datetime as dt
import re

NUM = r"(-?\d+(?:[.,]\d+)?)"
# unit -> (family, factor to the family's base unit)
UNITS = {}
for fam, table in {
    "length": {"mm": .001, "millimeter": .001, "millimetre": .001, "cm": .01, "centimeter": .01, "centimetre": .01, "m": 1, "meter": 1, "metre": 1,
               "km": 1000, "kilometer": 1000, "kilometre": 1000, "in": .0254, "inch": .0254, "inches": .0254, "ft": .3048, "foot": .3048, "feet": .3048,
               "yd": .9144, "yard": .9144, "mi": 1609.344, "mile": 1609.344},
    "mass": {"mg": 1e-6, "milligram": 1e-6, "g": .001, "gram": .001, "kg": 1, "kilogram": 1, "kilo": 1, "oz": .028349523125, "ounce": .028349523125,
             "lb": .45359237, "lbs": .45359237, "pound": .45359237, "stone": 6.35029318, "tonne": 1000},
    "volume": {"ml": .001, "milliliter": .001, "millilitre": .001, "l": 1, "liter": 1, "litre": 1, "tsp": .00492892159375, "teaspoon": .00492892159375,
               "tbsp": .01478676478125, "tablespoon": .01478676478125, "cup": .2365882365, "pint": .473176473, "quart": .946352946,
               "gal": 3.785411784, "gallon": 3.785411784, "floz": .0295735295625},
    "speed": {"mph": .44704, "kmh": 1 / 3.6, "kph": 1 / 3.6, "km/h": 1 / 3.6, "m/s": 1, "knot": .514444},
    "time": {"second": 1, "sec": 1, "s": 1, "minute": 60, "min": 60, "hour": 3600, "hr": 3600, "h": 3600, "day": 86400, "week": 604800},
    "data": {"kb": 1e3, "mb": 1e6, "gb": 1e9, "tb": 1e12, "kib": 2 ** 10, "mib": 2 ** 20, "gib": 2 ** 30},
}.items():
    for u, f in table.items():
        UNITS[u] = (fam, f)
TEMP = {"c": "c", "celsius": "c", "centigrade": "c", "f": "f", "fahrenheit": "f", "k": "k", "kelvin": "k"}
UNIT = r"(°\s?[cf]|[a-z]+(?:/[a-z]+)?\.?)"
CONVERT = re.compile(rf"^\s*(?:what(?:'s| is)|convert|how (?:much|many|long|far|heavy) is|change)?\s*{NUM}\s*(?:degrees?\s+)?{UNIT}\s+(?:to|in|into|as)\s+(?:degrees?\s+)?{UNIT}\s*\??\s*$", re.I)
HOW_MANY = re.compile(rf"^\s*how many\s+{UNIT}\s+(?:are|is)?\s*(?:there\s+)?in\s+{NUM}\s*{UNIT}\s*\??\s*$", re.I)


def _unit(u: str):
    u = u.lower().strip(". ").replace("°", "").replace(" ", "")
    if u in TEMP:
        return "temp", TEMP[u]
    for cand in (u, u.rstrip("s"), u[:-2] if u.endswith("es") else u):
        if cand in UNITS:
            return UNITS[cand]
    return None


def _fmt(v: float) -> str:
    if abs(v - round(v)) < 1e-9 and abs(v) < 1e15:
        return f"{int(round(v)):,}"
    return f"{v:,.4g}" if abs(v) < 1 else f"{v:,.2f}".rstrip("0").rstrip(".")


def convert(text: str) -> str | None:
    m = CONVERT.match(text)
    if m:
        n, a, b = m.group(1), m.group(2), m.group(3)
    else:
        m = HOW_MANY.match(text)
        if not m:
            return None
        b, n, a = m.group(1), m.group(2), m.group(3)
    ua, ub = _unit(a), _unit(b)
    if not ua or not ub or ua[0] != ub[0]:
        return None
    x = float(n.replace(",", "."))
    if ua[0] == "temp":
        c = {"c": x, "f": (x - 32) * 5 / 9, "k": x - 273.15}[ua[1]]
        v = {"c": c, "f": c * 9 / 5 + 32, "k": c + 273.15}[ub[1]]
        return f"Converter: {n} °{ua[1].upper()} = {v:.1f} °{ub[1].upper()}".replace("°K", "K")
    return f"Converter: {n} {a.strip('.')} = {_fmt(x * ua[1] / ub[1])} {b.strip('.')}"


MONTHS = {m: i + 1 for i, m in enumerate("january february march april may june july august september october november december".split())}
MONTHS.update({m[:3]: i for m, i in list(MONTHS.items())})
MON = "|".join(sorted(MONTHS, key=len, reverse=True))
DATE = rf"(\d{{4}}-\d{{1,2}}-\d{{1,2}}|(?:{MON})\.?\s+\d{{1,2}}(?:st|nd|rd|th)?(?:,?\s+\d{{4}})?|\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?(?:{MON})\.?(?:,?\s+\d{{4}})?|today|tomorrow|yesterday|christmas|new year'?s day)"
UNTIL = re.compile(rf"\bhow (?:many|long) (days|weeks)?\s*(?:is it |are there |do we have |left )?(?:until|till|to|before)\s+{DATE}\s*\??\s*$", re.I)
SINCE = re.compile(rf"\bhow (?:many|long) (days|weeks)?\s*(?:has it been |have passed |is it )?since\s+{DATE}\s*\??\s*$", re.I)
BETWEEN = re.compile(rf"\bhow many (days|weeks)\s+(?:are there |is it )?(?:between|from)\s+{DATE}\s+(?:and|to|until)\s+{DATE}\s*\??\s*$", re.I)
WEEKDAY = re.compile(rf"\bwhat day(?: of the week)?\s+(?:is|was|will|does)\s+(?:it\s+)?(?:be\s+)?(?:on\s+)?{DATE}(?:\s+(?:be|fall on))?\s*\??\s*$", re.I)
OFFSET = re.compile(r"\bwhat(?:'s| is| was| will be)?\s*(?:the\s+)?(?:date|day)\s+(?:is it\s+|will it be\s+|was it\s+)?(\d{1,4})\s+(day|week|month)s?\s+(from now|from today|ago|after today|before today|later)\s*\??\s*$", re.I)


def _date(s: str, today: dt.date, future: bool = False) -> dt.date | None:
    s = s.lower().strip().replace(",", " ").replace(".", " ")
    if s == "today":
        return today
    if s in ("tomorrow", "yesterday"):
        return today + dt.timedelta(days=1 if s == "tomorrow" else -1)
    try:
        if re.fullmatch(r"\d{4}-\d{1,2}-\d{1,2}", s):
            return dt.date(*[int(x) for x in s.split("-")])
        if s == "christmas":
            mo, day, year = 12, 25, None
        elif s.startswith("new year"):
            mo, day, year = 1, 1, None
        else:
            w = [x for x in re.sub(r"(?<=\d)(st|nd|rd|th)\b", "", s).split() if x != "of"]
            mo = next(MONTHS[x] for x in w if x in MONTHS)
            nums = [int(x) for x in w if x.isdigit()]
            year = next((n for n in nums if n > 31), None)
            day = next(n for n in nums if n <= 31)
        d = dt.date(year or today.year, mo, day)
        if year is None and future and d < today:      # "until March 3" said in December means next year's
            d = dt.date(today.year + 1, mo, day)
        return d
    except (ValueError, StopIteration):
        return None


def _span(days: int, unit: str | None) -> str:
    if (unit or "").lower() == "weeks":
        w, r = divmod(abs(days), 7)
        return f"{w} week{'' if w == 1 else 's'}" + (f" and {r} day{'' if r == 1 else 's'}" if r else "")
    return f"{abs(days):,} day{'' if abs(days) == 1 else 's'}"


def dates(text: str, today: dt.date | None = None) -> str | None:
    today = today or dt.date.today()
    nice = lambda d: d.strftime("%A, %B %d, %Y").replace(" 0", " ")      # noqa: E731
    m = BETWEEN.search(text)
    if m:
        a, b = _date(m.group(2), today), _date(m.group(3), today)
        if a and b:
            if b < a and not re.search(r"\d{4}", m.group(3)):
                b = dt.date(b.year + 1, b.month, b.day)
            return f"Calendar: from {nice(a)} to {nice(b)} is {_span((b - a).days, m.group(1))}"
    m = UNTIL.search(text)
    if m:
        d = _date(m.group(2), today, future=True)
        if d:
            return f"Calendar: today is {nice(today)}; {nice(d)} is {_span((d - today).days, m.group(1))} {'away' if d >= today else 'ago'}"
    m = SINCE.search(text)
    if m:
        d = _date(m.group(2), today)
        if d:
            if d > today and not re.search(r"\d{4}", m.group(2)):
                d = dt.date(d.year - 1, d.month, d.day)
            return f"Calendar: today is {nice(today)}; {nice(d)} was {_span((today - d).days, m.group(1))} ago"
    m = OFFSET.search(text)
    if m:
        n, unit, way = int(m.group(1)), m.group(2).lower(), m.group(3).lower()
        sign = -1 if way in ("ago", "before today") else 1
        if unit == "month":
            mo = today.month - 1 + sign * n
            y, mo = today.year + mo // 12, mo % 12 + 1
            last = (dt.date(y + (mo == 12), mo % 12 + 1, 1) - dt.timedelta(days=1)).day
            d = dt.date(y, mo, min(today.day, last))
        else:
            d = today + dt.timedelta(days=sign * n * (7 if unit == "week" else 1))
        return f"Calendar: today is {nice(today)}; {n} {unit}{'' if n == 1 else 's'} {way} is {nice(d)}"
    m = WEEKDAY.search(text)
    if m:
        d = _date(m.group(1), today, future=not re.search(r"\bwas\b", text, re.I))
        if d:
            return f"Calendar: {d.strftime('%B %d, %Y').replace(' 0', ' ')} is a {d.strftime('%A')}"
    return None


QUOTED = r"[\"“']([^\"”]{1,4000}?)[\"”']"
LETTER = re.compile(r"\bhow many (?:times does (?:the letter )?)?[\"“']?([a-z])[\"”']?(?:'?s)?\s+(?:are |is |appear |occur |show up )?(?:there )?in\s+(?:the word\s+)?[\"“']?([a-z][a-z-]{1,40})[\"”']?\s*\??\s*$", re.I)
COUNT = re.compile(rf"\b(?:how many|count the|number of)\s+(words|letters|characters|sentences|lines)\s+(?:are |is )?(?:there )?(?:in|of)\s*:?\s*{QUOTED}\s*\??\s*$", re.I | re.S)
COUNT_COLON = re.compile(r"^\s*(?:count the|how many)\s+(words|letters|characters|sentences|lines)\s+(?:are )?(?:in )?(?:this|the following|here)[^:\n]{0,20}:\s*(.{1,6000})$", re.I | re.S)
TIMES = re.compile(rf"\bhow many times (?:does|do)\s+(?:the word\s+)?{QUOTED}\s+(?:appear|occur|show up|come up)\s+in\s*:?\s*{QUOTED}\s*\??\s*$", re.I | re.S)


def count(text: str) -> str | None:
    m = LETTER.search(text)
    if m:
        ch, word = m.group(1).lower(), m.group(2)
        n = word.lower().count(ch)
        return f"Counter: the letter \"{ch}\" appears {n} time{'' if n == 1 else 's'} in \"{word}\""
    m = TIMES.search(text)
    if m:
        n = len(re.findall(r"(?<!\w)" + re.escape(m.group(1).lower()) + r"(?!\w)", m.group(2).lower()))
        return f"Counter: \"{m.group(1)}\" appears {n} time{'' if n == 1 else 's'} in the text"
    m = COUNT.search(text) or COUNT_COLON.match(text)
    if m:
        what, body = m.group(1).lower(), m.group(2).strip()
        n = {"words": len(re.findall(r"[\w'’-]+", body)), "letters": sum(c.isalpha() for c in body), "characters": len(body),
             "sentences": len([s for s in re.split(r"(?<=[.!?])\s+", body) if s.strip()]), "lines": len([ln for ln in body.splitlines() if ln.strip()])}[what]
        return f"Counter: the text has {n:,} {what if n != 1 else what[:-1]}"
    return None


TOOLS = {"units": convert, "dates": dates, "count": count}


def which(text: str) -> str | None:
    """The name of the code tool that answers this request exactly, or None."""
    if len(text) > 7000:
        return None
    for name, fn in TOOLS.items():
        try:
            if fn(text) is not None:
                return name
        except Exception:
            continue
    return None
