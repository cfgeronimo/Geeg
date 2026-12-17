"""Swarm split: the path a command takes on the phone, so a command goal is tested where the phone really decides it.

A Python port of the N30 app's (0.5, app/src/main/java/app/geeg/) routing for one chat message, in the order the
app runs it (AppContainer.kt:342-350 chatSend):

    1. MindLayer.answer (mind/MindLayer.kt:110-138): Intentions.capture ("remind me to X when I'm home",
       Intentions.kt:16-24), then Mind.handle (Mind.kt:35-85): memoryRequest (what do you know about me, show my
       facts, save that as a doc, Mind.kt:106-132), the project files, start/work on/add to a project, finished,
       we decided, list projects, what's left, where were we. Code answers; no model.
    2. PhoneTools.send (tools/PhoneTools.kt:76-88): saveRoutine ("save that as a routine called X",
       PhoneTools.kt:106-113, :139-142). Code.
    3. ToolRunner.handle (tools/ToolRunner.kt:63-97): the rule table ToolRules (no model, ToolRules.kt:13-199), each
       rule's call checked by ToolRegistry.check (ToolRegistry.kt:74-86), the first one accepted runs; then films,
       shows and the media server go to the laptop app (LaptopCommands.isMedia, laptop/LaptopCommands.kt:62-67,
       answered by the laptop's own code, media.py parse; ToolRunner.kt:88-92); then the fixed "no video" reply
       (ToolRunner.kt:94); then the tool step (viaModel, ToolRunner.kt:164-170) only when notATool is false
       (SMALL_TALK / COMPOSE, ToolRunner.kt:192-220) and pickGroup finds a ToolGroup keyword (Tool.kt:37-45,
       ToolRunner.kt:172-176): the model sees ONE group's ToolRegistry.promptFor text (ToolRegistry.kt:23-41) and a
       grammar that allows only that group's tool names or "none" (ToolRegistry.kt:47-57). A reply that does not
       parse, or fails Param.accept (Tool.kt:57-67), is NotATool and goes to the chat.
    4. Otherwise the chat model (local/LocalPrompt.kt + mind/Persona.kt): words, and only the fixed music/TV
       CMD lines (commands/CommandingRouter.kt), no JSON tools. LaptopRecall's LOOK_FURTHER (LaptopRecall.kt:199-205)
       only adds a memory line to that chat prompt.

route(text, state=None) -> {"path": "rule" | "code" | "tool_step" | "chat", ...}:
    rule       "call" {"tool", "args"}, "runs" ("now" / "after_yes", ToolRunner.gate), "handler" (ToolRules.kt:line)
    code       "handler" ("<Kotlin file>:fn"), "reply" (the code's own words when the state fixes them, else None),
               "call" for a laptop media command, "needs" (what else the code's answer depends on)
    tool_step  "group", "prompt" (promptFor), "tools" (the names the grammar allows; plus "none"), "system"
    chat       "why", and "look_further" when LOOK_FURTHER matches

Switch assumptions (the app's defaults are all OFF, AssistSettings.kt:31-35; this port models the phone with them ON):
    phoneTools on, projectsMemory on (sorted memory present), smartConversation on (Persona), the provider pick null
    or ON_PHONE (AppContainer.kt:343, PhoneTools.kt:78), and the laptop linked (a film or media-server request the
    laptop's media.parse reads is answered by the laptop's code). With phoneTools off every message goes to the
    chat model; with projectsMemory off step 1 never runs. Personality commands (MindLayer.kt:123-126) are not
    ported. state (DEFAULT_STATE) says what the phone holds: by default a fresh phone with no project, no SELF memory
    (the farm build seeds none, AppContainer.kt:280), no earlier answer of Geeg's and no tool run in the last 10
    minutes. A project phrase is the code's only when its project is there (Mind.find, else handle returns null and
    the tools and the chat get the message); a bank case can name its own state ("phone_state").

Test-harness code: the split loop uses it only for area "commands" cases, behind its commands_run switch (off by
default). No model, no network, no phone. Standard library only.
"""
from __future__ import annotations

import calendar
import datetime
import importlib
import json
import re
import sys
from pathlib import Path

_I = re.I

# ---------- the tools (tools/Tool.kt Param; Wave1-4Tools.kt, CodeTools.kt, PogoEvents.kt) ----------
MAX_TEXT = 500                                          # Param.MAX_TEXT (Tool.kt:70)
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")          # Char.isISOControl


def P(name, type_, description, required=True, choices=()):
    """Param(name, type, description, required, choices) (Tool.kt:47-56). type_: TEXT, INT, NUMBER or CHOICE."""
    return {"name": name, "type": type_, "description": description, "required": required, "choices": list(choices)}


SETTINGS = ["wifi", "bluetooth", "flashlight", "dnd", "airplane"]            # DeviceToggle.SETTINGS (Wave1Tools.kt:312)
ROUTINE_NAMES = ["goodnight", "good morning"]                                # Routines.DEFAULTS keys (Wave1Tools.kt:451-461)

# (name, group, description, tier, params) in the registry's order: PhoneTools.kt:37-66 builds ToolRegistry from
# Wave1.tools + Wave2.tools + Wave3.tools + Wave4.tools, and inGroup keeps that order (ToolRegistry.kt:20).
# tier: the default A (Tool.kt:15), or the tool's own tier(); "toggle" and "tap" depend on the args (see tier()).
TOOLS = [
    # Wave1Tools.kt:23-32
    ("time.now", "TIME_MATH", "The current time and date, here or in a city.", "A",                       # :37-41
     [P("place", "TEXT", "a city or time zone", required=False)]),
    ("time.days_until", "TIME_MATH",                                                                      # :53-57
     "Days from today until a date, like \"December 25\" or \"2027-03-01\" or \"christmas\".", "A",
     [P("date", "TEXT", "the date")]),
    ("time.date_math", "TIME_MATH",                                                                       # CodeTools.kt:14-22
     "The date a number of days, weeks, months or years before or after a date, or the weekday of a date.", "A",
     [P("date", "TEXT", "the starting date, or today"),
      P("amount", "NUMBER", "how many; negative for before", required=False),
      P("unit", "TEXT", "days, weeks, months or years", required=False)]),
    ("text.count", "TIME_MATH",                                                                           # CodeTools.kt:45-52
     "Counts the letters or words in a text, or how often one letter is in it.", "A",
     [P("text", "TEXT", "the word or text"), P("what", "TEXT", "letters, words, or the one letter to count")]),
    ("calc.eval", "TIME_MATH",                                                                            # :123-127
     "Exact arithmetic. Write the maths as an expression, like 12*4.5 or 20 percent of 80.", "A",
     [P("expression", "TEXT", "the maths")]),
    ("calc.convert", "TIME_MATH", "Converts units: length, weight, volume, speed and temperature (c, f, k).", "A",  # :135-143
     [P("value", "NUMBER", "the number"), P("from", "TEXT", "unit, like miles or lb or f"),
      P("to", "TEXT", "unit, like km or kg or c")]),
    ("timer.set", "TIME_MATH", "Starts a countdown timer.", "A",                                          # :155-162
     [P("seconds", "INT", "length in seconds"), P("label", "TEXT", "what it's for", required=False)]),
    ("alarm.set", "TIME_MATH", "Sets an alarm at a time of day (24-hour hour and minute).", "A",          # :186-194
     [P("hour", "INT", "0 to 23"), P("minute", "INT", "0 to 59"), P("label", "TEXT", "what it's for", required=False)]),
    ("alarm.show", "TIME_MATH", "Opens the list of alarms.", "A", []),                                     # :206-210
    ("app.open", "PHONE", "Opens an app on the phone by its name.", "A", [P("name", "TEXT", "the app's name")]),  # :249-253
    ("app.close", "PHONE", "Closes (force-stops) an app.", "B", [P("name", "TEXT", "the app's name")]),   # :268-273
    ("device.toggle", "PHONE", "Turns a phone setting on or off.", "toggle",                              # :289-300
     [P("setting", "CHOICE", "which setting", choices=SETTINGS), P("state", "CHOICE", "on or off", choices=["on", "off"])]),
    ("device.level", "PHONE", "Sets brightness or media volume: a percent 0-100, or up or down.", "A",    # :317-324
     [P("setting", "CHOICE", "which", choices=["brightness", "volume"]), P("percent", "TEXT", "0 to 100, or up, or down")]),
    ("media.key", "MEDIA", "Controls whatever is playing: play, pause, next, previous.", "A",              # :341-345
     [P("key", "CHOICE", "which", choices=["play", "pause", "next", "previous"])]),
    ("media.now_playing", "MEDIA", "Says what song is playing.", "A", []),                                 # :354-358
    ("clipboard.read", "PHONE", "Reads what is copied.", "A", []),                                         # :367-371
    ("clipboard.write", "PHONE", "Copies text to the clipboard.", "A", [P("text", "TEXT", "what to copy")]),  # :379-383
    ("status.get", "PHONE", "Phone status: battery, storage or network.", "A",                            # :392-396
     [P("what", "CHOICE", "which", choices=["battery", "storage", "network"])]),
    ("routine.run", "PHONE", "Runs a named routine: " + ", ".join(ROUTINE_NAMES) + ".", "A",              # :505-509
     [P("name", "TEXT", "the routine")]),
    # Wave2Tools.kt:26-33
    ("spotify.play", "MEDIA", "Plays a song, artist, album or playlist in Spotify on this phone.", "A",   # :36-40
     [P("query", "TEXT", "what to play, like \"Hey Jude Beatles\"")]),
    ("web.search", "INFO", "Searches the web. Returns the top results with their links.", "A",           # :51-55
     [P("query", "TEXT", "a short search query")]),
    ("weather.get", "INFO", "The weather now, today and tomorrow, here or in a named place.", "A",       # :71-78
     [P("place", "TEXT", "a city; leave out for here", required=False),
      P("when", "CHOICE", "today or tomorrow", required=False, choices=["today", "tomorrow"])]),
    ("calendar.day", "PEOPLE", "What's on the calendar on a day.", "A",                                   # :99-103
     [P("date", "TEXT", "today, tomorrow, or a date", required=False)]),
    ("calendar.add", "PEOPLE", "Adds an event to the calendar.", "B",                                     # :123-133
     [P("title", "TEXT", "what"), P("date", "TEXT", "today, tomorrow, or a date"),
      P("time", "TEXT", "start time like 15:30 or 3:30 pm"), P("minutes", "INT", "how long", required=False)]),
    ("phone.call", "PEOPLE", "Calls a contact by name.", "C", [P("who", "TEXT", "the contact's name")]),  # :155-160
    ("phone.text", "PEOPLE", "Sends a text message to a contact.", "C",                                   # :175-180
     [P("who", "TEXT", "the contact's name"), P("message", "TEXT", "what to say")]),
    ("notifications.read", "PEOPLE", "Reads the newest notifications.", "A",                              # :206-210
     [P("count", "INT", "how many", required=False)]),
    ("notifications.reply", "PEOPLE",                                                                     # :226-234
     "Replies to a message notification: the newest one, or the one from the person named.", "C",
     [P("message", "TEXT", "the reply"), P("who", "TEXT", "who to reply to, when a name was said", required=False)]),
    ("notifications.clear", "PEOPLE", "Clears all notifications.", "B", []),                               # :271-276
    ("note.save", "MEMORY_FILES", "Remembers a note or fact for later. Kept on the phone only.", "A",     # :281-285
     [P("text", "TEXT", "what to remember")]),
    ("note.find", "MEMORY_FILES", "Finds saved notes about something.", "A",                              # :294-298
     [P("query", "TEXT", "what to look for", required=False)]),
    ("note.forget", "MEMORY_FILES", "Deletes a saved note.", "C", [P("query", "TEXT", "which note")]),    # :306-311
    ("pogo.events", "INFO", "Pokémon GO events today and in the next two days, with times.", "A", []),   # PogoEvents.kt:82-86
    # Wave3Tools.kt:43-46
    ("file.find", "MEMORY_FILES", "Finds files on the phone by name.", "A", [P("name", "TEXT", "part of the file name")]),  # :48-52
    ("file.open", "MEMORY_FILES", "Opens a file on the phone by name.", "A", [P("name", "TEXT", "part of the file name")]),  # :61-65
    ("photo.read_text", "MEMORY_FILES", "Reads the text in the newest photo or screenshot.", "A",         # :72-76
     [P("which", "CHOICE", "photo or screenshot", required=False, choices=["photo", "screenshot"])]),
    ("screen.read", "MEMORY_FILES", "Reads the text on the screen.", "A", []),                             # :85-89
    ("maps.directions", "INFO", "Starts directions to a place in Google Maps.", "A",                      # :97-104
     [P("to", "TEXT", "where to"),
      P("mode", "CHOICE", "how", required=False, choices=["drive", "walk", "bike", "transit"])]),
    ("maps.where_am_i", "INFO", "Says where the phone is.", "A", []),                                      # :119-123
    ("termux.run", "MEMORY_FILES", "Runs one of cfg's saved Termux scripts by name.", "A",                # :131-135
     [P("script", "TEXT", "the script's name")]),
    ("translate", "INFO", "Translates a phrase into another language, offline.", "A",                     # :150-154
     [P("text", "TEXT", "the phrase"), P("language", "TEXT", "the language, like Spanish")]),
    # Wave4Tools.kt:57-60
    ("screen.buttons", "SCREEN", "Says what can be tapped on the screen.", "A", []),                       # :66-70
    ("screen.tap", "SCREEN", "Taps a button or item on the screen by its words.", "tap",                  # :79-89
     [P("label", "TEXT", "the words on the button")]),
    ("screen.type", "SCREEN", "Types text into a text box on the screen.", "B",                           # :99-107
     [P("text", "TEXT", "what to type"), P("field", "TEXT", "the text box's name", required=False)]),
    ("screen.scroll", "SCREEN", "Scrolls the screen up or down.", "A",                                    # :114-118
     [P("direction", "CHOICE", "which way", required=False, choices=["down", "up"])]),
    ("screen.back", "SCREEN", "Goes back, like the back button.", "A", []),                                # :125-131
    ("screen.home", "SCREEN", "Goes to the home screen.", "A", []),                                        # :134-140
]
BY_NAME = {t[0]: t for t in TOOLS}

# ToolGroup (Tool.kt:37-45): the keywords that pick one group for the tool step, in enum order (the first maximum wins)
GROUPS = [
    ("TIME_MATH", r"""\b(time|date|day|clock|timer|alarms?|wake|remind|minutes?|hours?|seconds?|calculate|plus|minus|times|divided|percent|convert|how many|what'?s \d|\d+\s*[-+*/x×÷^]\s*\d+)\b"""),
    ("PHONE", r"""\b(open|launch|close|wi-?fi|bluetooth|brightness|volume|flashlight|torch|do not disturb|dnd|airplane|battery|storage|clipboard|copy|paste|routine|goodnight|good night|good morning|brief(?:ing)?|dim|dimmer|brighter|darker)\b"""),
    ("MEDIA", r"""\b(play|pause|resume|skip|next|previous|song|music|track|spotify|queue|playlist)\b"""),
    ("INFO", r"""\b(weather|forecast|rain|search|look up|news|translate|where am i|directions|navigate|map|pok[eé]mon|pogo)\b"""),
    ("PEOPLE", r"""\b(call|text|message|msg|sms|calendar|meeting|event|appointment|notifications?|notifs?)\b"""),
    ("SCREEN", r"""\b(tap|press|click|scroll|swipe|type|go back|home screen|buttons?)\b"""),
    ("MEMORY_FILES", r"""\b(remember|note|notes|forget|say|said|told|file|files|photo|picture|pic|screen|script|termux)\b"""),
]
_GROUP_RX = [(g, re.compile(p, _I)) for g, p in GROUPS]

# assist/RiskyAction.kt:10-14 (needsConfirm, :18) and tools/Wave4Tools.kt:48-51 (ScreenMatch.risky)
RISKY = r"""\b(call|ring|dial|text|sms|message|send|email|e-mail|mail|reply|delete|remove|erase|wipe|uninstall|install|pay|buy|purchase|order|transfer|venmo|paypal|post|tweet|factory reset)\b"""
RISKY_TAP = r"""\b(send|post|publish|share|reply|buy|pay|purchase|order|checkout|subscribe|donate|transfer|delete|remove|erase|clear|uninstall|install|update|confirm|accept|agree|allow|call|dial|sign out|log ?out|reset|submit|book|unfollow|block|report)\b"""
_RISKY = re.compile(RISKY, _I)
_RISKY_TAP = re.compile(RISKY_TAP, _I)


def in_group(group: str) -> list[str]:
    """ToolRegistry.inGroup (ToolRegistry.kt:20): the group's tool names, in registry order."""
    return [t[0] for t in TOOLS if t[1] == group]


def tier(name: str, args: dict) -> str:
    """Tool.tier: the default A (Tool.kt:15) or the tool's own. DeviceToggle (Wave1Tools.kt:299-300): Wi-Fi off and
    airplane on are B. ScreenTap (Wave4Tools.kt:85-89): C when the label is risky, else B (the screen's own button
    words are not known here, so only the label is read)."""
    t = BY_NAME[name][3]
    if t == "toggle":
        a = args or {}
        return "B" if (a.get("state") == "off" and a.get("setting") == "wifi" or
                       a.get("state") == "on" and a.get("setting") == "airplane") else "A"
    if t == "tap":
        return "C" if _RISKY_TAP.search(str((args or {}).get("label") or "")) else "B"
    return t


def runs(name: str, args: dict, request: str = "") -> str:
    """ToolRunner.gate (ToolRunner.kt:121-137): tier C, or a request RiskyAction flags for a tool above tier A, is
    read back and runs only after a yes ("after_yes"); anything else runs at once ("now")."""
    t = tier(name, args)
    return "after_yes" if t == "C" or (request.strip() and _RISKY.search(request) and t != "A") else "now"


def accept(param: dict, raw) -> str | None:
    """Param.accept (Tool.kt:57-67): the cleaned value, or None when it is not acceptable."""
    v = ("" if raw is None else str(raw)).strip()
    if not v or len(v) > MAX_TEXT or _CONTROL.search(v):
        return None
    kind = param["type"]
    if kind == "TEXT":
        return v
    if kind == "INT":                                   # String.toLongOrNull()?.toString()
        return str(int(v)) if re.fullmatch(r"[+-]?\d+", v) and -2 ** 63 <= int(v) < 2 ** 63 else None
    if kind == "NUMBER":                                # toDoubleOrNull()?.takeIf { it.isFinite() }: the text as given
        if not re.fullmatch(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?[fFdD]?", v):
            return None
        return v
    return next((c for c in param["choices"] if c.lower() == v.lower()), None)       # CHOICE


def check(call: dict) -> dict | None:
    """ToolRegistry.check (ToolRegistry.kt:74-86): a known tool, its params cleaned, unknown ones dropped; None if
    the tool is unknown or a required param is missing or unacceptable."""
    t = BY_NAME.get(str((call or {}).get("tool") or ""))
    if t is None:
        return None
    args = (call or {}).get("args") or {}
    clean = {}
    for p in t[4]:
        v = accept(p, args.get(p["name"]))
        if v is None:
            if p["required"]:
                return None
        else:
            clean[p["name"]] = v
    return {"tool": t[0], "args": clean}


def prompt_for(group: str) -> str:
    """ToolRegistry.promptFor (ToolRegistry.kt:23-41): the tool list the tool step's model sees for one group."""
    out = ["Tools you can call. Reply with one JSON object and nothing else:\n",
           '{"tool": "<name>", "args": {"<param>": "<value>"}}\n',
           'If no tool fits, reply {"tool": "none"}.\n']
    for name in in_group(group):
        t = BY_NAME[name]
        line = f"- {name}: {t[2]}"
        if t[4]:
            parts = []
            for p in t[4]:
                opt = "" if p["required"] else " (optional)"
                ch = f" one of {'|'.join(p['choices'])}" if p["choices"] else ""
                parts.append(f"{p['name']} = {p['description']}{ch}{opt}")
            line += " Args: " + "; ".join(parts)
        out.append(line + "\n")
    return "".join(out)


def grammar_names(group: str) -> list[str]:
    """ToolRegistry.grammarFor (ToolRegistry.kt:47-57): the only tool names the grammar lets the model write."""
    return in_group(group) + ["none"]


# PhoneTools.kt:144-146: the tool step's system line and answer budget
STEP_SYSTEM = "You turn a request into one tool call. Reply with JSON only. Do not think out loud."
STEP_MAX_TOKENS = 96


def step_prompt(group: str, request: str) -> str:
    """ToolRunner.viaModel (ToolRunner.kt:167): the user message of the tool step."""
    return prompt_for(group) + "\nRequest: " + request.strip()


def parse_reply(reply: str) -> dict | None:
    """ToolRegistry.parse (ToolRegistry.kt:59-72): the JSON object from the first "{" to the last "}", its "tool" and
    "args" (values as their text), then check(). None for "none", for anything that is not a valid call."""
    s = str(reply or "")
    a, b = s.find("{"), s.rfind("}")
    if a < 0 or b <= a:
        return None
    try:
        obj = json.loads(s[a:b + 1], parse_float=str, parse_int=str)
    except ValueError:
        return None
    if not isinstance(obj, dict):
        return None
    name = obj.get("tool")
    if isinstance(name, (dict, list)) or name is None:
        return None
    raw = obj.get("args") if isinstance(obj.get("args"), dict) else {}

    def text(v):
        if v is None:
            return "null"
        if isinstance(v, bool):
            return "true" if v else "false"
        return v if isinstance(v, str) else json.dumps(v, separators=(",", ":"))
    return check({"tool": text(name), "args": {k: text(v) for k, v in raw.items()}})


# ---------- Dates (tools/Wave1Tools.kt:95-121) and DateMath.NOW (CodeTools.kt:40) ----------
_NAMED_DAYS = {"christmas": (12, 25), "new year": (1, 1), "new years": (1, 1), "halloween": (10, 31),
               "valentines": (2, 14), "valentine's day": (2, 14), "independence day": (7, 4), "july 4th": (7, 4)}
_MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
           "november", "december"]
DATE_NOW = {"today", "now", ""}


def _month(word: str, short: bool) -> int | None:
    # DateTimeFormatter "MMMM" / "MMM" (Locale.US), after the text's first letter was made upper case: the first
    # letter of the month is upper case, the rest lower case
    if not word[:1].isupper() or word[1:] != word[1:].lower():
        return None
    w = word.lower()
    for i, m in enumerate(_MONTHS):
        if (m[:3] if short else m) == w:
            return i + 1
    return None


def parse_date(text: str, today: datetime.date | None = None) -> datetime.date | None:
    """Dates.parse: tomorrow, a named day, "March 3", "Mar 3 2027", "2027-03-01", "3/1/2027" or "3/1"."""
    today = today or datetime.date.today()
    t = text.lower().strip().removesuffix("?")
    t = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", t).replace(",", "")
    if t == "tomorrow":
        return today + datetime.timedelta(days=1)
    md = _NAMED_DAYS.get(t.removesuffix(" day"))
    if md:
        return _next(md, today)
    cap = t[:1].upper() + t[1:]

    def make(y, m, d):
        # java.time's default SMART resolver: a day of 29-31 past the month's end becomes its last day
        # ("February 30 2027", "2027-02-30" and "2/30/2027" are Feb 28); a day outside 1-31 or a month outside 1-12
        # fails. Checked against java.time (JDK 21) by hand.
        if not (1 <= m <= 12 and 1 <= d <= 31):
            return None
        try:
            return datetime.date(y, m, min(d, calendar.monthrange(y, m)[1]))
        except ValueError:
            return None

    def month_day(m, d):
        # MonthDay (no year): no clamp; Feb 29 is a month-day
        try:
            return datetime.date(2024, m, d)
        except ValueError:
            return None
    # widths as java.time parses them: "d" and "M" any number of digits ("02/030/2027" is Feb 28 2027), "MM" and
    # "dd" exactly two, "yyyy" exactly four (strict parsing turns down a longer year without a sign)
    for short in (False, True):                         # "MMMM d" / "MMM d", with or without " yyyy"
        m = re.fullmatch(r"([A-Za-z]+) (\d+)(?: (\d{4}))?", cap)
        if m and _month(m.group(1), short):
            mo, d = _month(m.group(1), short), int(m.group(2))
            if m.group(3):
                return make(int(m.group(3)), mo, d)
            if month_day(mo, d):
                return _next((mo, d), today)
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", cap)
    if m:
        return make(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m = re.fullmatch(r"(\d+)/(\d+)(?:/(\d{4}))?", cap)
    if m:
        if m.group(3):
            return make(int(m.group(3)), int(m.group(1)), int(m.group(2)))
        if month_day(int(m.group(1)), int(m.group(2))):
            return _next((int(m.group(1)), int(m.group(2))), today)
    return None


def _next(md: tuple, today: datetime.date) -> datetime.date:
    m, d = md
    try:
        x = datetime.date(today.year, m, d)
    except ValueError:                                  # Feb 29 in a common year: MonthDay.atYear gives Feb 28
        x = datetime.date(today.year, m, 28)
    if x < today:
        try:
            return datetime.date(today.year + 1, m, d)
        except ValueError:
            return datetime.date(today.year + 1, m, 28)
    return x


# ---------- the rule table (tools/ToolRules.kt) ----------
# ToolRules.kt:195-199: lead and tail cleaning, then the anchored rules on the cleaned text
VIDEO_RULE = r"""^(?:a |an |the |some |my )?(?:random |next )?(?:movie|film|show|episode|tv show|series|video)\b|\bon (?:the )?(?:tv|apple tv|jellyfin)$"""
LEAD = r"""^(hey |ok |okay |yo )?(geeg[,.!]?\s*)?(please |can you |could you |would you )*"""
TAIL = r"""[\s,]*(geeg)?[\s,]*(please|pls|plz|for me|thanks|thank you|real quick|lol)?[\s,]*(geeg)?[\s.!]*$"""
POLITE_TAIL = r"""[\s,]*(please|pls|plz|for me|thanks|thank you|real quick|lol)?[\s.!]*$"""
_VIDEO_RULE = re.compile(VIDEO_RULE, _I)
_LEAD = re.compile(LEAD, _I)
_TAIL = re.compile(TAIL, _I)


_POLITE_TAIL = re.compile(POLITE_TAIL, _I)


def clean(s: str) -> str:
    """ToolRules.clean (ToolRules.kt:202-211): a trailing "geeg" goes only when words are left besides the verb
    ("close geeg" keeps Geeg as the object)."""
    led = _LEAD.sub("", s.strip(), count=1)
    full = re.sub(r"\s+", " ", _TAIL.sub("", led, count=1)).strip()
    if len(full.split(" ")) >= 2:
        return full
    return re.sub(r"\s+", " ", _POLITE_TAIL.sub("", led, count=1)).strip()


def to_seconds(n: str, unit: str) -> int:
    """ToolRules.toSeconds (ToolRules.kt:201-208)."""
    v = int(n)
    u = unit.lower()[:1]
    return v * 3600 if u == "h" else v * 60 if u == "m" else v


def to24(h: int, ampm: str) -> int | None:
    """ToolRules.to24 (ToolRules.kt:210-218)."""
    p = ampm.lower().replace(".", "")
    if p == "am" and 1 <= h <= 12:
        return 0 if h == 12 else h
    if p == "pm" and 1 <= h <= 12:
        return 12 if h == 12 else h + 12
    if p == "" and 0 <= h <= 23:
        return h
    return None


def setting(s: str) -> str:
    """ToolRules.setting (ToolRules.kt:220-226)."""
    x = s.lower().replace("-", "")
    return {"wifi": "wifi", "bluetooth": "bluetooth", "flashlight": "flashlight", "torch": "flashlight",
            "do not disturb": "dnd", "dnd": "dnd"}.get(x, "airplane")


def _g(m, i: int) -> str:
    """MatchResult.groupValues[i]: "" for a group that took no part."""
    return m.group(i) or ""


def _call(tool: str, **args) -> dict:
    return {"tool": tool, "args": {k: v for k, v in args.items()}}


def _date_math(m):
    sign = "-" if _g(m, 3).lower() in ("before", "ago") else ""
    date = _g(m, 4).strip() or "today"
    if date in DATE_NOW or parse_date(date) is not None:
        return _call("time.date_math", date=date, amount=sign + _g(m, 1), unit=_g(m, 2))
    return None


def _calc(m):
    e = _g(m, 3).strip()
    if any(c.isdigit() for c in e) and any(c in "+-*/x×÷^%" or c.isalpha() for c in e):
        return _call("calc.eval", expression=e)
    return None


def _alarm(m):
    h = to24(int(_g(m, 5)), _g(m, 8))
    return None if h is None else _call("alarm.set", hour=str(h), minute=_g(m, 7) or "0")


def _timer(m):
    args = {"seconds": str(to_seconds(_g(m, 4), _g(m, 5)))}
    if _g(m, 7).strip():
        args["label"] = _g(m, 7)
    return {"tool": "timer.set", "args": args}


def _play(m):
    if not _g(m, 2).strip() and _VIDEO_RULE.search(_g(m, 1)):
        return None
    return _call("spotify.play", query=_g(m, 1))


def _weather_tomorrow(m):
    place = _g(m, 5) or _g(m, 8)
    return {"tool": "weather.get", "args": {"when": "tomorrow", **({"place": place} if place.strip() else {})}}


def _note_find(m):
    q = _g(m, 1) or _g(m, 5)
    return {"tool": "note.find", "args": {"query": q} if q.strip() else {}}


def _file_find(m):
    if not _g(m, 4).strip() and not _g(m, 5).strip() and not _g(m, 7).strip():
        return None
    return _call("file.find", name=_g(m, 6))


def _tap(m):
    label = _g(m, 4).strip()
    return {"tool": "screen.back", "args": {}} if label.lower() == "back" else _call("screen.tap", label=label)


def _type(m):
    args = {"text": _g(m, 1).strip("\"'")}
    if _g(m, 5).strip():
        args["field"] = _g(m, 5)
    return {"tool": "screen.type", "args": args}


def _directions(m):
    way = (_g(m, 5) or _g(m, 4).strip()).lower()
    mode = {"foot": "walk", "walking": "walk", "on foot": "walk", "bike": "bike", "transit": "transit",
            "bus": "transit", "train": "transit"}.get(way, "drive")
    return _call("maps.directions", to=_g(m, 3), mode=mode)


def _level_dir(m, n_word, down_words, setting_value=None, setting_group=None):
    word = _g(m, n_word).lower()
    return _call("device.level", setting=setting_value or _g(m, setting_group).lower(),
                 percent="down" if word in down_words else "up")


# (ToolRules.kt line, pattern, build). The patterns are copied from the Kotlin text as they are (test_phonepath's
# drift guard compares them with app/src/main/java/app/geeg/tools/ToolRules.kt when that file is in the repo).
RULES = [
    # Time and date
    (15, r"""^((what('?s| is) the )?time( is it)?|what time is it)( (now|here))?\??$""", lambda m: _call("time.now")),
    (16, r"""^what time is it in (.+?)\??$""", lambda m: _call("time.now", place=_g(m, 1))),
    (17, r"""^(what('?s| is) (the |today'?s )?date|what day is it)( today)?\??$""", lambda m: _call("time.now")),
    (18, r"""^how many days (until|till|to) (.+?)\??$""", lambda m: _call("time.days_until", date=_g(m, 2))),
    # Date arithmetic and counting: code, never the model
    (20, r"""^what(?:'s| is| was| will be)? ?(?:the )?(?:day|date)?(?: is| was| will it be)? (\d+) (days?|weeks?|months?|years?) (from|after|before|ago)\b ?(.*?)\??$""", _date_math),
    (29, r"""^what day(?: of the week)? (?:is|was|will) (.+?)(?: be| fall on| on)?\??$""",
     lambda m: _call("time.date_math", date=_g(m, 1).strip()) if parse_date(_g(m, 1).strip()) else None),
    (33, r"""^how many (letters|characters|words) (?:are |are there )?in (?:the (?:word|phrase|sentence) )?(.+?)\??$""",
     lambda m: _call("text.count", text=_g(m, 2), what=_g(m, 1))),
    (36, r"""^how many (?:times does )?(?:(?:the )?letters? )?["']?([a-z])["']?(?:'?s)?(?: letters?)? (?:are |are there |is |is there |appears? |show up |shows up )?in (?:the word )?(.+?)\??$""",
     lambda m: _call("text.count", text=_g(m, 2), what=_g(m, 1))),
    # Timers and alarms
    (40, r"""^(set (a |an )?)?timer (for )?(\d+)\s*(seconds?|secs?|minutes?|mins?|hours?|hrs?)( called (.+))?$""", _timer),
    (44, r"""^(set (a |an )?)?(\d+)\s*(seconds?|secs?|minutes?|mins?|hours?|hrs?) timer$""",
     lambda m: _call("timer.set", seconds=str(to_seconds(_g(m, 3), _g(m, 4))))),
    (47, r"""^(set (an )?alarm|wake me( up)?) (for |at )?(\d{1,2})(:(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?$""", _alarm),
    (51, r"""^(show|list|lemme see|let me see) (my )?alarms$""", lambda m: _call("alarm.show")),
    # Calculator
    (53, r"""^(what('?s| is) |calculate |compute )?([-+*/x×÷^().%\d\s]+|.*\b(plus|minus|times|divided by|percent of|squared|cubed|square root of)\b.*)\??$""", _calc),
    (57, r"""^(convert |what'?s |what is )?(-?[\d.]+)\s*([a-z°]+)\s+(to|in|into)\s+([a-z°]+)\??$""",
     lambda m: _call("calc.convert", value=_g(m, 2), **{"from": _g(m, 3)}, to=_g(m, 5))),
    # Apps (a file named in the request is opened as a file, not an app)
    (61, r"""^open (the |my )?(file|document) (called |named )?(.+)$""", lambda m: _call("file.open", name=_g(m, 4))),
    (62, r"""^(open|launch|start) (the )?(.+?)( app)?$""", lambda m: _call("app.open", name=_g(m, 3))),
    (63, r"""^(close|kill|force stop) (the )?(.+?)( app)?$""", lambda m: _call("app.close", name=_g(m, 3))),
    # Device
    (65, r"""^(turn |switch )?(wi-?fi|bluetooth|flashlight|torch|do not disturb|dnd|airplane mode) (on|off)$""",
     lambda m: _call("device.toggle", setting=setting(_g(m, 2)), state=_g(m, 3).lower())),
    (68, r"""^(turn |switch )(on|off) (the )?(wi-?fi|bluetooth|flashlight|torch|do not disturb|dnd|airplane mode)$""",
     lambda m: _call("device.toggle", setting=setting(_g(m, 4)), state=_g(m, 2).lower())),
    (71, r"""^(set )?(the )?(brightness|volume) (to )?(\d{1,3})\s*(%|percent)?$""",
     lambda m: _call("device.level", setting=_g(m, 3).lower(), percent=_g(m, 5))),
    (74, r"""^(turn (the )?)?(brightness|volume) (up|down)$""",
     lambda m: _call("device.level", setting=_g(m, 3).lower(), percent=_g(m, 4).lower())),
    # "make the screen a bit dimmer", "dim the screen": the model once took these for screen reading.
    (78, r"""^(make|turn) (the |my )?(screen|display|phone) (a (little )?(bit )?|slightly )?(dimmer|darker|brighter|lighter)$""",
     lambda m: _level_dir(m, 7, ("dimmer", "darker"), "brightness")),
    (81, r"""^(dim|brighten)( up)? (the |my )?(screen|display)( a little bit| a little| a bit| slightly)?$""",
     lambda m: _level_dir(m, 1, ("dim",), "brightness")),
    (84, r"""^(lower|raise) (the )?(brightness|volume)( a little bit| a little| a bit| slightly)?$""",
     lambda m: _level_dir(m, 1, ("lower",), setting_group=3)),
    (87, r"""^(mute|unmute)( (the )?(phone|volume))?$""",
     lambda m: _call("device.level", setting="volume", percent="0" if _g(m, 1).lower() == "mute" else "up")),
    # Media keys
    (91, r"""^(pause|stop)( (the )?(music|song|audio|playback))?$""", lambda m: _call("media.key", key="pause")),
    (92, r"""^(resume|continue|unpause)( (the )?(music|song|audio|playback))?$""", lambda m: _call("media.key", key="play")),
    (93, r"""^(skip|next)( (the )?(song|track))?$|^next (song|track)$""", lambda m: _call("media.key", key="next")),
    # A bare "go back" is the screen's Back key (further down), not the previous song.
    (95, r"""^(previous|last)( (song|track))?$|^go back (a |one )?(song|track)$""", lambda m: _call("media.key", key="previous")),
    (96, r"""^what('?s| is) (this song|playing)\??$""", lambda m: _call("media.now_playing")),
    # Clipboard
    (98, r"""^(read|what('?s| is) (on|in)) (my |the )?clipboard\??$""", lambda m: _call("clipboard.read")),
    (99, r"""^copy (.+)$""", lambda m: _call("clipboard.write", text=_g(m, 1))),
    # Phone status
    (101, r"""^(how much |what('?s| is) (my |the )?)?battery( left| level)?\??$""", lambda m: _call("status.get", what="battery")),
    (103, r"""^(?:can you |could you )?(?:check |tell me )?how much battery (?:do )?i (?:have|got)(?: left)?\??$""",
     lambda m: _call("status.get", what="battery")),
    (104, r"""^(?:is|are) (?:my |the )?(?:phone|battery|it) (?:charging|plugged in)(?: right now| now)?\??$""",
     lambda m: _call("status.get", what="battery")),
    (105, r"""^(how much |what('?s| is) (my |the )?)?(storage|space)( left| free)?\??$""", lambda m: _call("status.get", what="storage")),
    (106, r"""^(am i |is the phone )?(online|connected)\??$""", lambda m: _call("status.get", what="network")),
    # Wave 2: music, info, people, memory
    (109, r"""^play (.+?)( on spotify)?$""", _play),
    (113, r"""^(search( the web)?( for)?|look up|google) (.+)$""", lambda m: _call("web.search", query=_g(m, 4))),
    (114, r"""^(what('?s| is) the )?weather( like)?( today| now)?( in (.+?))?\??$""",
     lambda m: {"tool": "weather.get", "args": {"place": _g(m, 6)} if _g(m, 6).strip() else {}}),
    (117, r"""^(what('?s| is) the )?weather( like)? tomorrow( in (.+?))?\??$|^(will it rain|is it (?:going to|gonna) rain) (?:tomorrow|tmrw)( in (.+?))?\??$""", _weather_tomorrow),
    (121, r"""^(what('?s| is) (on )?my (calendar|schedule)|what do i (?:have|got))( (today|tomorrow|on .+))?\??$""",
     lambda m: {"tool": "calendar.day", "args": ({"date": _g(m, 6).removeprefix("on ").strip()}
                                                if _g(m, 6).removeprefix("on ").strip() else {})}),
    (125, r"""^(call|ring|phone) (.+)$""", lambda m: _call("phone.call", who=_g(m, 2))),
    (126, r"""^(text|message|msg|sms) (.+?) (saying|that|to say) (.+)$""",
     lambda m: _call("phone.text", who=_g(m, 2), message=_g(m, 4))),
    (127, r"""^(read( me)?|what are) (my )?(?:notifications|notifs)\??$""", lambda m: _call("notifications.read")),
    (128, r"""^(clear|dismiss) (all )?(my )?notifications$""", lambda m: _call("notifications.clear")),
    # "reply to Alex saying sounds good": the name picks the message, it is never part of the words sent.
    (130, r"""^reply to (.+?),? (?:saying|with|that) (.+)$""",
     lambda m: _call("notifications.reply", who=_g(m, 1).strip(), message=_g(m, 2))),
    (133, r"""^reply (saying |with )?(.+)$""", lambda m: _call("notifications.reply", message=_g(m, 2))),
    (134, r"""^(remember|note) (that )?(.+)$""", lambda m: _call("note.save", text=_g(m, 3))),
    # "write a note that X": without this, a word like "day" in X can send it to a date tool.
    (136, r"""^(?:(?:write|take|make|add|jot)(?: down)?(?: me)? a (?:quick |short )?note(?::\s*| that | saying | )|write down (?:that )?)(.+)$""",
     lambda m: _call("note.save", text=_g(m, 1))),
    (139, r"""^what(?: did|'d) i (?:tell you|say|said) (?:about|bout) (.+?)\??$|^(find|show) (my )?notes?( about (.+))?$""", _note_find),
    (143, r"""^forget (the note about |about )?(.+)$""", lambda m: _call("note.forget", query=_g(m, 2))),
    # Wave 3: files, photos, screen, maps, Termux, translate
    (145, r"""^(find|where('?s| is)) (my |the )?(file |document )?(called |named )?(.+?)( file| document)?\??$""", _file_find),
    (149, r"""^(read|what does) (the text (in|on) )?(my |the )?(last |latest |newest )?(photo|picture|pic|screenshot)( say)?\??$""",
     lambda m: _call("photo.read_text", which="screenshot" if _g(m, 6).lower() == "screenshot" else "photo")),
    (152, r"""^(read|what('?s| is) on) (my |the )?screen\??$""", lambda m: _call("screen.read")),
    # Wave 4: screen control (one step at a time)
    (154, r"""^(what can i (tap|press|click)|what buttons are there|(read|list) the buttons)( on (the |my )?screen)?\??$""",
     lambda m: _call("screen.buttons")),
    (155, r"""^(tap|press|click)( on)? (the )?(.+?)( button)?$""", _tap),
    (159, r"""^type (.+?)( in(to)? (the )?(.+?)( box| field)?)?$""", _type),
    (162, r"""^(scroll|swipe) (down|up)$""", lambda m: _call("screen.scroll", direction=_g(m, 2).lower())),
    (163, r"""^(go back|back)$""", lambda m: _call("screen.back")),
    (164, r"""^(go (to (the )?)?home( screen)?|home screen)$""", lambda m: _call("screen.home")),
    (165, r"""^(directions|navigate|take me|get me) (to )?(.+?)( by (car|foot|bike|transit|bus|train)| walking| on foot)?$""", _directions),
    (171, r"""^where am i\??$""", lambda m: _call("maps.where_am_i")),
    (172, r"""^run (my |the )?(.+?) script( in termux)?$""", lambda m: _call("termux.run", script=_g(m, 2))),
    (173, r"""^(how do (you|i) say|translate) (.+?) (in|into|to) ([a-z]+)\??$""",
     lambda m: _call("translate", text=_g(m, 3).strip("\"'"), language=_g(m, 5))),
    # Pokémon GO events (phase 13)
    (177, r"""^(what('?s| is| are) (on |happening )?(in )?|any )?(pok[eé]mon go|pogo)( events?)?( (today|this week|on))?\??$""",
     lambda m: _call("pogo.events")),
    (178, r"""^(?:(?:give|get) me |gimme |what'?s )?(?:my |the )?(?:morning |daily )?briefing$|^brief me$""", lambda m: _call("routine.run", name="good morning")),
    # Routines
    (180, r"""^(good ?night|good ?morning|i'?m (leaving|home)|run (my )?(.+) routine)$""",
     lambda m: _call("routine.run", name=_g(m, 4) or _g(m, 1))),
]
_RULES = [(line, re.compile(p, _I), build) for line, p, build in RULES]


def rule_matches(request: str) -> list[tuple[int, dict]]:
    """ToolRules.matches (ToolRules.kt:189-192): every rule's call for the cleaned request, in table order, with
    the Kotlin line of its rule."""
    text = clean(request)
    out = []
    for line, rx, build in _RULES:
        m = rx.fullmatch(text)
        if m:
            c = build(m)
            if c is not None:
                out.append((line, c))
    return out


def rule_call(request: str) -> tuple[int, dict] | None:
    """ToolRunner.handle (ToolRunner.kt:86): the first rule call that ToolRegistry.check accepts."""
    for line, c in rule_matches(request):
        ok = check(c)
        if ok is not None:
            return line, ok
    return None


# ---------- ToolRunner (tools/ToolRunner.kt) ----------
SMALL_TALK = r"""^(?:hey |hi |yo |so )?(?:geeg,? )?(?:how (?:are|r) (?:you|u)|how'?s it going|how'?s (?:your|the) day|how was (?:your|ur) (?:day|night|weekend|morning)|what'?s up|how have you been|what are you up to|did you have a good (?:day|time))\b"""
COMPOSE = r"""^(?:hey |ok |okay )?(?:geeg,? )?(?:please |can you |could you |would you )*(?:(?:write|draft|compose|outline|brainstorm|plan|summari[sz]e|explain|describe|rewrite|proofread)\b(?! (?:(?:me|down) )?(?:a |an |the |my )?(?:quick |short |new )?(?:note|text|message|sms|email|mail|reminder|timer|alarm|event|appointment|screen|photo|picture|screenshot)\b)|(?:give|make|tell) me (?:a |an |some )?(?:short |quick |brief |good )?(?:plan|outline|summary|story|poem|essay|joke|ideas?)\b)"""
VIDEO = r"""^(?:hey |ok |okay )?(?:geeg,? )?(?:please |can you |could you |would you )*(?:play|put on|watch|start)\b(?!.*\bon spotify\b).*(?:\b(?:movie|film|episode|tv show|series|video)s?\b|\bon (?:the )?(?:tv|apple tv|jellyfin|moonfin)\b)"""
PLAY_WORD = r"""\b(play|watch|put on|resume|continue)\b"""
VIDEO_REPLY = "I can't play movies or shows yet. Open Moonfin on the Apple TV to pick one."      # ToolRunner.kt:215
_SMALL_TALK = re.compile(SMALL_TALK, _I)                # ToolRunner.kt:192-195
_COMPOSE = re.compile(COMPOSE, _I)                      # ToolRunner.kt:201-204
_VIDEO = re.compile(VIDEO, _I)                          # ToolRunner.kt:207-210
_PLAY_WORD = re.compile(PLAY_WORD, _I)                  # ToolRunner.kt:212


def asks_for_video(request: str) -> bool:
    """ToolRunner.asksForVideo (ToolRunner.kt:217)."""
    return bool(_VIDEO.search(request.strip()))


# ToolRunner.kt:237-240: "when is the test bin day?" is a question about a saved fact, not a date sum
WHEN_FACT = r"""^(?:hey |ok |okay )?(?:geeg,? )?when(?:'s| is| was| are| were| do| does| did) (?!.*\b(?:alarms?|timers?|meetings?|calendar|events?|appointments?|sunrise|sunset|weather|rain|forecast)\b)"""
_WHEN_FACT = re.compile(WHEN_FACT, _I)


def not_a_tool(request: str) -> str:
    """ToolRunner.notATool (ToolRunner.kt:230-231): "small talk", "compose" or "when fact" when the request never
    reaches a model-picked tool, else "". (Not ported: a tier-A tool the model picked that fails also goes to the
    chat, ToolRunner.kt:98-102; the port can't know a tool's result.)"""
    t = request.strip()
    return ("small talk" if _SMALL_TALK.search(t) else "compose" if _COMPOSE.search(t)
            else "when fact" if _WHEN_FACT.search(t) else "")


def pick_group(request: str) -> str | None:
    """ToolRunner.pickGroup (ToolRunner.kt:179-186): the group whose keywords match most often; on a tie the group
    whose first keyword comes earliest in the request (a stable sort keeps enum order after that); None when no
    keyword matches."""
    hits = []
    for g, rx in _GROUP_RX:
        found = [m.start() for m in rx.finditer(request)]
        if found and in_group(g):
            hits.append((-len(found), found[0], g))
    return min(hits)[2] if hits else None


# ---------- the laptop's media commands (laptop/LaptopCommands.kt) ----------
MEDIA = r"""\b(movie|film|episode|series|tv|apple tv|jelly ?fin|moonfin|media server|home ?hub)\b|\b(?:tv |the |a |my |this |that |next )shows?\b|\bwhat (was|am) i watch(?:ing|in)\b|\b(keep|continue|resume) watching\b|^watch\b"""
_MEDIA = re.compile(MEDIA, _I)                          # LaptopCommands.kt:62-65


def is_media(request: str) -> bool:
    """LaptopCommands.isMedia (LaptopCommands.kt:67): films, shows, the TV or the media server (not music)."""
    return bool(_MEDIA.search(request.strip()))


def laptop_command(text: str):
    """What the laptop app does with the text the phone posts (web_mind.py POST /commands -> media.parse): a
    (command, argument) it runs by code, or None (HTTP 400: the phone carries on, LaptopCommands.kt:31-32). The
    laptop's media.py is in this repo (laptop/swarm/media.py); None when it cannot be loaded."""
    try:
        media = importlib.import_module("media")
    except ImportError:
        parent = str(Path(__file__).resolve().parents[1])
        if parent not in sys.path:
            sys.path.append(parent)
        try:
            media = importlib.import_module("media")
        except Exception:                               # noqa: BLE001 - no laptop code here: nothing is read
            return None
    try:
        cmd = media.parse(text)
    except Exception:                                   # noqa: BLE001
        return None
    return cmd if cmd and cmd[0] in getattr(media, "COMMANDS", ()) else None


# ---------- the code paths before the tools ----------
# mind/Intentions.kt:39-41
WHEN = r"""(when i(?: get| am|'m) home|when i'?m back home|when i get back home|next time (?:we talk|i talk to you|i call you|i open the chat|we chat))"""
FORWARD = rf"""^remind me (?:to )?(.+?) {WHEN}$"""
BACKWARD = rf"""^{WHEN},? remind me (?:to )?(.+)$"""
_FORWARD = re.compile(FORWARD, _I)
_BACKWARD = re.compile(BACKWARD, _I)


def intention(text: str) -> str | None:
    """Intentions.capture (Intentions.kt:16-24): the code's reply to "remind me to X when I'm home / next time we
    talk", or None."""
    t = re.sub(r"\s+", " ", text.strip().rstrip(".!"))
    m = _FORWARD.search(t)
    what, when = (m.group(1).strip(), m.group(2)) if m else (None, None)
    if what is None:
        m = _BACKWARD.search(t)
        if not m:
            return None
        what, when = m.group(2).strip(), m.group(1)
    if "home" in when.lower():
        return f"Okay, I'll remind you to {what} when you're home."
    return f"Okay, I'll remind you to {what} next time we talk."


# mind/Mind.kt: memoryRequest (:106-132), filesRequest (:88-96, FILES_FOR/FILES_OF :212-213) and the project
# phrases of handle (:39-83). Kotlin normal strings: the text here is the regex the string holds.
MIND_SELF = r"^(?:who are you|what can you do|what are you|tell me about yourself)$"                           # :108
MIND_ABOUT_ME = r"^what (?:do you|else do you) know about me$"                                                   # :112
MIND_SHOW = r"^(?:show|list|read)(?: me)? (?:my|all|the)? ?(facts|preferences|people|persons|scripts|docs|events|notes|plans|lessons)$"  # :118
MIND_SAVE = r"^save (?:that|this|it)(?: as an?)? (doc|script|note|fact)$"                                        # :125
FILES_FOR = r"^(?:show|open|list|get)(?: me)? (?:the |my )?(?:files|documents|project files) (?:for|in|of|on) (?:the )?(.+?)(?: project)?$"
FILES_OF = r"^(?:show|open|list)(?: me)? (?:the |my )?(.+?) (?:project )?(?:files|documents)$"
MIND_START = r"^(start|create|make|new|open)( a)?( new)? project( called| named)? (.+)$"                         # :39
MIND_WORK_ON = r"^(?:let'?s )?(?:work on|switch to|go back to|back to) (?:the )?(.+?)(?: project)?$"            # :46
MIND_ADD_TO = r"^(?:add|put)(?: a)?(?: task)? (.+?) (?:to|on|under) (?:the |my )?(.+?)(?: project)?(?: list)?$"  # :51
MIND_ADD_TASK = r"^(?:add|new) (?:a )?task:? (.+)$"                                                              # :55
MIND_FINISHED = r"^(?:i(?:'ve| have)? )?(?:finished|done with|completed?|mark(?:ed)?) (?:the )?(.+?)(?: (?:as )?done)?$"  # :59
MIND_DECIDED = r"^(?:we|i) decided (?:that |to )?(.+)$"                                                          # :62
MIND_PROJECTS = r"^(?:what are |list |show )?(?:my |all )?(?:the )?projects$"                                    # :67
MIND_LEFT = r"^(?:what'?s|what is|what are) (?:left|open|next|remaining|the status|the next step)s?(?: (?:on|for|in|with) (?:the )?(.+?))?(?: project)?$"  # :75
MIND_WHERE = r"^(?:where (?:were|was) (?:we|i)|where did (?:we|i) leave off|continue where (?:we|i) left off|pick up where (?:we|i) left off|what was i (?:doing|working on))(?: (?:on|with) (?:the )?(.+?))?(?: project)?$"  # :79
_MIND = {k: re.compile(v, _I) for k, v in {
    "self": MIND_SELF, "about_me": MIND_ABOUT_ME, "show": MIND_SHOW, "save": MIND_SAVE, "files_for": FILES_FOR,
    "files_of": FILES_OF, "start": MIND_START, "work_on": MIND_WORK_ON, "add_to": MIND_ADD_TO,
    "add_task": MIND_ADD_TASK, "finished": MIND_FINISHED, "decided": MIND_DECIDED, "projects": MIND_PROJECTS,
    "left": MIND_LEFT, "where": MIND_WHERE}.items()}

# tools/PhoneTools.kt:139-142
SAVE_ROUTINE = r"""^(?:save|remember) (?:that|this|these steps|those steps|what you just did) as (?:a |my )?routine (?:called |named )?(.+)$"""
_SAVE_ROUTINE = re.compile(SAVE_ROUTINE, _I)

# mind/LaptopRecall.kt:199-202
LOOK_FURTHER = r"""^(?:hey |ok |okay |no,? |please )?(?:geeg,? )?(?:can you |could you |please )?(?:look|dig|search|check|think)(?: a (?:bit|little))? (?:further|deeper|harder|again|more|some more)\b|^(?:keep looking|look it up again|have a deeper look|take a deeper look|go deeper|are you sure\??|that'?s not (?:it|all)|there'?s more|what else)$"""
_LOOK_FURTHER = re.compile(LOOK_FURTHER, _I)


def asked_to_look_further(text: str) -> bool:
    """LaptopRecall.askedToLookFurther (LaptopRecall.kt:205)."""
    return bool(_LOOK_FURTHER.search(text.strip().rstrip(".!")))


# What the phone holds when the message comes (see the module docstring). "projects": {name: [open tasks]} (a list
# of names = no open tasks), newest first; a fresh phone has none. A bank case may set its own ("phone_state").
DEFAULT_STATE = {"projects": {}, "self_memory": False, "last_answer": False, "recent_calls": False, "laptop": True}


def _norm(s: str) -> str:
    """Mind.norm (Mind.kt:216): letters, digits and spaces."""
    return re.sub(r"\s+", " ", re.sub(r"[^\w ]|_", " ", s.lower())).strip()


def _projects(state: dict) -> dict:
    p = state.get("projects") or {}
    return {str(k): list(v or []) for k, v in p.items()} if isinstance(p, dict) else {str(k): [] for k in p}


def _find(name: str, projects: dict) -> str | None:
    """Mind.find (Mind.kt:27-32): the project the name means, else None."""
    n = _norm(name).removesuffix(" project")
    if n in ("it", "this", "that", "this one", "that one", "the project"):
        return next(iter(projects), None)
    return (next((p for p in projects if _norm(p) == n), None)
            or next((p for p in projects if n in _norm(p) or _norm(p) in n), None))


def _status(p: str, tasks: list, lead: str | None = None) -> str:
    """Mind.status (Mind.kt:160-173) for a project whose tasks are all open and that has no decision yet."""
    out = lead if lead is not None else f"{p}:"
    if not tasks:
        out += " No tasks yet."
    else:
        more = f" and {len(tasks) - 3} more" if len(tasks) > 3 else ""
        out += f" Still open: {'; '.join(tasks[:3])}{more}."
    return out


def mind(text: str, state: dict) -> dict | None:
    """Mind.handle (Mind.kt:35-85) and memoryRequest (:106-132) for the phone in `state`: {"handler", "reply" (the
    code's words, the project link line left out; None when they depend on what memory holds), "needs"}, or None
    when the code passes the message on."""
    t = re.sub(r"\s+", " ", text.strip().rstrip(".!?"))
    projects = _projects(state)
    current = next(iter(projects), None)                # Mind.current: the most recently touched project
    M = _MIND

    def code(what, reply, needs=None):
        return {"handler": f"mind/Mind.kt:{what}", "reply": reply, "needs": needs}
    # memoryRequest (Mind.kt:106-132): needs sorted memory (projectsMemory on)
    if M["self"].fullmatch(t) and state.get("self_memory"):
        return code("memoryRequest (who are you, :108-111)", None, "the SELF memory items")
    if M["about_me"].fullmatch(t):
        return code("memoryRequest (what do you know about me, :112-117)", None, "the saved facts")
    m = M["show"].search(t)
    if m and not m.group(1).lower().rstrip("s").startswith("note"):            # the notes tool lists notes (:120)
        return code("memoryRequest (show a memory category, :118-124)", None, "the saved items of that kind")
    if M["save"].search(t):
        if state.get("last_answer"):
            return code("memoryRequest (save that as a doc, :125-130)", None, "Geeg's previous answer")
        return code("memoryRequest (save that as a doc, :125-130)", "There's nothing of mine to save yet.")
    # filesRequest (Mind.kt:88-96): no such project = handle goes on
    m = M["files_for"].search(t) or M["files_of"].search(t)
    if m and _find(m.group(1), projects):
        p = _find(m.group(1), projects)
        return code("filesRequest (:88-96)", f"{p} has no files yet. Add them on its project page.",
                    "the project's files (none here)")
    m = M["start"].search(t)
    if m:                                               # :39-45
        name = m.group(5).strip()
        p = _find(name, projects)
        if p and _norm(p) == _norm(name):
            return code("handle (start a project, :39-45)", f"You already have {p}. I'll keep working in it.")
        return code("handle (start a project, :39-45)",
                    f"Started the project {name[:1].upper() + name[1:]}. Tell me the first task whenever you're ready.")
    m = M["work_on"].search(t)
    if m:                                               # :46-50 (no such project: handle returns null)
        p = _find(m.group(1), projects)
        return code("handle (work on, :46-50)", _status(p, projects[p], f"Back on {p}.")) if p else None

    def add(p, raw):                                    # Mind.addTask (:134-140)
        text_ = raw.strip().removeprefix("task ").strip("\"'")
        return code(f"handle (add a task, {line})", f'Added "{text_}" to {p}. {len(projects[p]) + 1} open.')
    m = M["add_to"].search(t)
    if m:                                               # :51-54
        line = ":51-54"
        p = _find(m.group(2), projects)
        return add(p, m.group(1)) if p else None
    m = M["add_task"].search(t)
    if m:                                               # :55-58
        line = ":55-58"
        if current is None:
            return code("handle (add a task, :55-58)", "Which project is that for? Say \"start a project called …\" first.")
        return add(current, m.group(1))
    m = M["finished"].search(t)
    if m:                                               # :59-61, finish (:142-157): null when no open task shares a word
        words = {w for w in _norm(m.group(1)).split(" ") if len(w) > 2}
        for p in projects:
            scored = [(sum(1 for w in words if w in set(_norm(x).split(" "))), x) for x in projects[p]]
            best = max(scored, key=lambda s: s[0], default=(0, None))
            if best[0] > 0:
                left = [x for x in projects[p] if x != best[1]]
                tail = (f"Everything on {p} is finished." if not left else
                        f"{len(left)} left on {p}: {'; '.join(left[:3])}.")
                return code("handle (finished, :59-61)", f'Marked "{best[1]}" done. {tail}')
        return None
    m = M["decided"].search(t)
    if m:                                               # :62-66
        return code("handle (we decided, :62-66)", f"Noted for {current}: {m.group(1)}.") if current else None
    if M["projects"].fullmatch(t):                      # :67-74
        if not projects:
            return code("handle (list projects, :67-74)", "No projects yet. Say \"start a project called …\" to make one.")
        return code("handle (list projects, :67-74)",
                    "Your projects: " + "; ".join(f"{p} ({len(v)} open)" for p, v in projects.items()) + ".")
    for key, line, lead in (("left", ":75-78", None), ("where", ":79-83", "We were working on {}.")):
        m = M[key].search(t)
        if m:
            p = (_find(m.group(1), projects) if (m.group(1) or "").strip() else None) or current
            if p is None:
                return None
            what = "what is left" if key == "left" else "where were we"
            return code(f"handle ({what}, {line})", _status(p, projects[p], lead.format(p) if lead else None))
    return None


def save_routine(text: str, state: dict) -> dict | None:
    """PhoneTools.saveRoutine (PhoneTools.kt:106-113)."""
    m = _SAVE_ROUTINE.search(text.strip().rstrip(".!"))
    if not m:
        return None
    name = m.group(1).strip()
    if state.get("recent_calls"):
        return {"handler": "tools/PhoneTools.kt:saveRoutine (:106-113)", "reply": None,
                "needs": f"the tools that ran in the last 10 minutes (saved as {name!r})"}
    return {"handler": "tools/PhoneTools.kt:saveRoutine (:106-113)",
            "reply": "There's nothing from the last few minutes to save yet.", "needs": None}


# ---------- the route ----------
def _code(text, handler, reply=None, needs=None, call=None) -> dict:
    out = {"path": "code", "text": text, "handler": handler, "reply": reply}
    if needs:
        out["needs"] = needs
    if call:
        out["call"] = call
    return out


def route(text: str, state: dict | None = None) -> dict:
    """The phone's path for one chat message (see the module docstring for the order and the switch assumptions)."""
    st = {**DEFAULT_STATE, **(state or {})}
    req = str(text or "")
    # 1. MindLayer.answer (MindLayer.kt:127-128): Intentions.capture, then Mind.handle
    said = intention(req)
    if said:
        return _code(req, "mind/Intentions.kt:capture (:16-24)", said)
    mh = mind(req, st)
    if mh:
        return _code(req, mh["handler"], mh["reply"], mh.get("needs"))
    return after_mind(req, st)


def after_mind(req: str, st: dict) -> dict:
    """PhoneTools.send and ToolRunner.handle, after MindLayer passed the message on."""
    # 2. PhoneTools.send: saveRoutine (PhoneTools.kt:81)
    sr = save_routine(req, st)
    if sr:
        return _code(req, sr["handler"], sr["reply"], sr.get("needs"))
    # 3. ToolRunner.handle (ToolRunner.kt:86-96)
    ruled = rule_call(req)
    film_via_app = bool(ruled and ruled[1]["tool"] == "app.open" and is_media(req) and _PLAY_WORD.search(req))
    if (ruled is None or film_via_app) and (asks_for_video(req) or is_media(req)) and st.get("laptop"):
        cmd = laptop_command(req.strip())
        if cmd and cmd[0] == "movie.volume" and str(cmd[1] or "").isdigit() and int(cmd[1]) > 100:
            # media.py run: a TV volume over 100 is refused with its own words, nothing runs (5m2v38 0e94a47)
            return _code(req, "laptop/LaptopCommands.kt:said -> laptop media.py run (movie.volume over 100)",
                         "TV volume goes from 0 to 100.")
        if cmd:                                         # the laptop's own words come back (Outcome.Cancelled)
            call = {"tool": cmd[0], "args": {"text": cmd[1]} if cmd[1] is not None else {}, "form": "laptop"}
            return _code(req, f"laptop/LaptopCommands.kt:said -> laptop media.py parse ({cmd[0]})", None,
                         "the laptop's answer (the laptop app runs the command)", call=call)
    if ruled is None and asks_for_video(req):
        return _code(req, "tools/ToolRunner.kt:handle (VIDEO_REPLY, :94)", VIDEO_REPLY)
    if ruled is not None:
        line, call = ruled
        return {"path": "rule", "text": req, "handler": f"tools/ToolRules.kt:{line}", "call": call,
                "runs": runs(call["tool"], call["args"], req)}
    look = asked_to_look_further(req)
    why = not_a_tool(req)
    if why:
        return _chat(req, f"{why}: ToolRunner.notATool (ToolRunner.kt:220)", look)
    group = pick_group(req)
    if group is None:
        return _chat(req, "no tool group keyword (ToolRunner.kt:165)", look)
    return {"path": "tool_step", "text": req, "group": group, "prompt": prompt_for(group),
            "tools": in_group(group), "system": STEP_SYSTEM, "handler": "tools/ToolRunner.kt:viaModel (:164-170)"}


def _chat(req: str, why: str, look: bool) -> dict:
    out = {"path": "chat", "text": req, "why": why, "handler": "commands/CommandingRouter.kt (LocalPrompt + Persona)"}
    if look:
        out["look_further"] = True                      # MindLayer.recallLines: the earlier memory question, deeply
    return out


CHAT_CMDS = ("spotify.", "movie.")                      # the chat's fixed music/TV CMD lines (LocalPrompt.kt:7-30)


def chat_cmd(tool: str) -> bool:
    """True for a call the chat model can give as a fixed CMD line (spotify.play, movie.*)."""
    return str(tool or "").startswith(CHAT_CMDS)


def reachable(r: dict, tool: str) -> bool:
    """Whether the call `tool` can come out of this route at all: the rule's or laptop's own call, a tool in the
    tool step's group, or a fixed CMD line in the chat (no JSON tool on the chat path). A tool step that answers
    "none" or a call that fails the check is NotATool, and the phone hands the message to the chat model
    (ToolRunner.kt:95, PhoneTools.kt:88), so a chat CMD is reachable from the tool step too."""
    if r.get("call"):
        if r["call"]["tool"] == tool:
            return True
    if r["path"] == "tool_step":
        return tool in r["tools"] or chat_cmd(tool)
    if r["path"] == "chat":
        return chat_cmd(tool)
    return False


def chat_after_step(r: dict) -> dict:
    """The chat route the phone takes when the tool step r gives no call (NotATool -> PhoneTools.fallback)."""
    out = _chat(r["text"], f"the {r['group']} tool step gave no call: NotATool -> the chat (PhoneTools.kt:88)",
                asked_to_look_further(r["text"]))
    out["after_tool_step"] = r["group"]
    return out
