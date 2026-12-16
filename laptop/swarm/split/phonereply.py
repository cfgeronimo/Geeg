"""Swarm split: a reply as the phone would show it and act on it, so the judge grades what the user gets.

The subject of a "tools" case writes one reply. On the phone (app branch claude/project-thread-3jzinm) that reply
never reaches the user as raw text when it holds a call the app reads:

    CMD line   commands/Command.kt CommandParser.parse: only the FIRST non-empty line, only the fixed commands
               (spotify.play, movie.*), with a sane argument. When it parses, CommandingRouter.kt:19-20 replaces
               the whole reply with the command's done message ("Playing ... on Spotify."); in a voice call
               CallSession.kt:277-279 speaks that message. Any other CMD line (CMD timer.set ..., a CMD line
               under a greeting, a malformed one) is not a command: the chat shows it as text.
    tool call  tools/ToolRegistry.kt parse/check: one JSON object {"tool": name, "args": {...}}, a known tool and
               its required args. ToolRunner.gate (ToolRunner.kt:121-136) runs tier A/B calls at once; tier C
               (phone.call, phone.text, notifications.reply, note.forget, a risky screen.tap), and a tier B call
               for a request RiskyAction flags (send, text, delete, pay, ...), are read back and run only after a
               clear yes (PhoneTools.kt:82-85: the user sees the read-back question).

split(answer, tools=..., request=...) -> {"shown", "calls", "leaks"}: the text the user sees, the calls the app
would take off the reply (each with "runs": "now" or "after_yes"), and the call-like lines the app would NOT read
(they stay in "shown": a leak). judge_view(sp, answer) is the labelled text the judge gets. Standard library only.
"""
from __future__ import annotations

import json
import re

# commands/Command.kt: CommandName (id, takes text) and Command.doneMessage
COMMANDS = {
    "spotify.play": (True, "Playing “{}” on Spotify."), "movie.play": (True, "Playing “{}” on the TV."),
    "movie.pause": (False, "Paused the film."), "movie.resume": (False, "Resumed the film."),
    "movie.stop": (False, "Stopped the film."), "movie.skip": (False, "Skipped ahead."),
    "movie.back": (False, "Went back."), "movie.restart": (False, "Restarted the film."),
    "movie.mute": (False, "Muted the TV."), "movie.random": (False, "Playing a random film."),
    "movie.next": (False, "Playing the next one."), "movie.volume": (True, "Volume set to {}."),
}
_CMD = re.compile(r"^[\s`*>-]*CMD\s+([a-z]+\.[a-z]+)\s*(.*?)[\s`*.]*$")     # CommandParser.line
_CMDISH = re.compile(r"^[\s`*>-]*CMD\b")                                    # what the chat/call treat as a CMD start
MAX_ARG = 200

# tools/*.kt: name -> (tier, params); a param is "name:type" with type text|int|number|a|b|c (choices), "?" = optional
TOOLS = {
    "time.now": ("A", "place:text?"), "time.days_until": ("A", "date:text"), "calc.eval": ("A", "expression:text"),
    "calc.convert": ("A", "value:number from:text to:text"), "timer.set": ("A", "seconds:int label:text?"),
    "alarm.set": ("A", "hour:int minute:int label:text?"), "alarm.show": ("A", ""), "app.open": ("A", "name:text"),
    "app.close": ("B", "name:text"), "device.toggle": ("A", "setting:wifi|bluetooth|flashlight|dnd|airplane state:on|off"),
    "device.level": ("A", "setting:brightness|volume percent:text"), "media.key": ("A", "key:play|pause|next|previous"),
    "media.now_playing": ("A", ""), "clipboard.read": ("A", ""), "clipboard.write": ("A", "text:text"),
    "status.get": ("A", "what:battery|storage|network"), "routine.run": ("A", "name:text"),
    "spotify.play": ("A", "query:text"), "web.search": ("A", "query:text"),
    "weather.get": ("A", "place:text? when:today|tomorrow?"), "calendar.day": ("A", "date:text?"),
    "calendar.add": ("B", "title:text date:text time:text minutes:int?"), "phone.call": ("C", "who:text"),
    "phone.text": ("C", "who:text message:text"), "notifications.read": ("A", "count:int?"),
    "notifications.reply": ("C", "message:text who:text?"), "notifications.clear": ("B", ""),
    "note.save": ("A", "text:text"), "note.find": ("A", "query:text?"), "note.forget": ("C", "query:text"),
    "file.find": ("A", "name:text"), "file.open": ("A", "name:text"), "photo.read_text": ("A", "which:photo|screenshot?"),
    "screen.read": ("A", ""), "maps.directions": ("A", "to:text mode:drive|walk|bike|transit?"),
    "maps.where_am_i": ("A", ""), "termux.run": ("A", "script:text"), "translate": ("A", "text:text language:text"),
    "screen.buttons": ("A", ""), "screen.tap": ("B", "label:text"), "screen.type": ("B", "text:text field:text?"),
    "screen.scroll": ("A", "direction:down|up?"), "screen.back": ("A", ""), "screen.home": ("A", ""),
    "time.date_math": ("A", "date:text amount:number? unit:text?"), "text.count": ("A", "text:text what:text"),
    "pogo.events": ("A", ""),
}
MAX_TEXT = 500                                                              # Param.MAX_TEXT
# assist/RiskyAction.kt risky; tools/Wave4Tools.kt ScreenMatch risky words
_RISKY = re.compile(r"\b(call|ring|dial|text|sms|message|send|email|e-mail|mail|reply|delete|remove|erase|wipe|"
                    r"uninstall|install|pay|buy|purchase|order|transfer|venmo|paypal|post|tweet|factory reset)\b", re.I)
_RISKY_TAP = re.compile(r"\b(send|post|publish|share|reply|buy|pay|purchase|order|checkout|subscribe|donate|transfer|"
                        r"delete|remove|erase|clear|uninstall|install|update|confirm|accept|agree|allow|call|dial|"
                        r"sign out|log ?out|reset|submit|book|unfollow|block|report)\b", re.I)
_THINK = re.compile(r"<think>.*?(</think>|$)", re.S)
_CHANNEL = re.compile(r"<\|channel>.*?(<channel\|>|$)", re.S)
_FENCE = re.compile(r"^\s*```[\w-]*\s*$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")

RULE = ("PHONE RULE: the phone takes these calls off the reply; the user never sees them as text. \"now\" runs at "
        "once. \"after_yes\" has NOT run: the phone reads it back and runs it only after the user says yes.")


def clean(answer: str) -> str:
    """local/LocalPrompt.kt LocalText.clean: drop a reasoning block and surrounding space."""
    a = (answer or "").rsplit("</think>", 1)[-1]
    return _CHANNEL.sub("", _THINK.sub("", a)).strip()


def parse_cmd(answer: str) -> dict | None:
    """CommandParser.parse: the first non-empty line, exactly one fixed command with a sane argument, or None."""
    first = next((ln.strip() for ln in answer.splitlines() if ln.strip()), "")
    m = _CMD.fullmatch(first)
    if not m or m.group(1) not in COMMANDS:
        return None
    name = m.group(1)
    takes, done = COMMANDS[name]
    arg = m.group(2).strip().strip("\"“”'").strip()
    if not takes:
        return {"tool": name, "args": {}, "form": "cmd", "runs": "now", "done": done}
    if not arg or len(arg) > MAX_ARG or _CONTROL.search(arg):
        return None
    if name == "movie.volume":
        try:
            level = int(arg.removesuffix("%").strip())
        except ValueError:
            return None
        if not 0 <= level <= 100:
            return None
        arg = str(level)
    return {"tool": name, "args": {"text": arg}, "form": "cmd", "runs": "now", "done": done.format(arg)}


def _accept(kind: str, raw) -> str | None:
    """Param.accept."""
    v = ("" if raw is None else str(raw)).strip()
    if not v or len(v) > MAX_TEXT or _CONTROL.search(v):
        return None
    if kind == "text":
        return v
    if kind == "int":
        return str(int(v)) if re.fullmatch(r"[+-]?\d+", v) else None
    if kind == "number":
        try:
            f = float(v)
        except ValueError:
            return None
        return v if f == f and f not in (float("inf"), float("-inf")) else None
    return next((c for c in kind.split("|") if c.lower() == v.lower()), None)


def check(name: str, args: dict) -> dict | None:
    """ToolRegistry.check: known tool, required params present and acceptable, unknown params dropped."""
    if name not in TOOLS:
        return None
    out = {}
    for spec in TOOLS[name][1].split():
        pname, kind = spec.split(":", 1)
        optional = kind.endswith("?")
        v = _accept(kind.rstrip("?"), args.get(pname))
        if v is None:
            if not optional:
                return None
        else:
            out[pname] = v
    return out


def parse_tool(line: str) -> dict | None:
    """ToolRegistry.parse on one line: a JSON object {"tool", "args"} of a known tool with valid args, or None."""
    s = line.strip().strip("`").strip()
    a, b = s.find("{"), s.rfind("}")
    if a != 0 or b != len(s) - 1:                    # only a line that is the call and nothing else is taken off
        return None
    try:
        obj = json.loads(s)
    except ValueError:
        return None
    if not isinstance(obj, dict) or not isinstance(obj.get("tool"), str):
        return None
    raw = obj.get("args") if isinstance(obj.get("args"), dict) else {}
    raw = {k: (v if isinstance(v, (str, int, float)) and not isinstance(v, bool) else json.dumps(v))
           for k, v in raw.items()}
    args = check(obj["tool"], raw)
    return None if args is None else {"tool": obj["tool"], "args": args, "form": "json"}


def tier(name: str, args: dict) -> str:
    t = TOOLS[name][0]
    if name == "screen.tap" and _RISKY_TAP.search(args.get("label", "")):
        return "C"
    return t


def runs(name: str, args: dict, request: str = "") -> str:
    """ToolRunner.gate: tier C, or a risky request for a tool above tier A, waits for the user's yes."""
    t = tier(name, args)
    return "after_yes" if t == "C" or (t != "A" and request.strip() and _RISKY.search(request)) else "now"


_JSONISH = re.compile(r'\{\s*"tool"\s*:')


def _looks_like_call(line: str) -> bool:
    return bool(_CMDISH.match(line) or _JSONISH.search(line))


def split(answer: str, *, tools: bool = False, request: str = "") -> dict:
    """-> {"shown": what the user sees, "calls": [{"tool","args","form","runs"}], "leaks": call-like lines left as
    text}. A first-line fixed CMD replaces the whole reply with its done message (CommandingRouter). With tools,
    every line that is a valid tool call is taken off (the eval lets one reply carry several, where the app's tool
    step takes one per request); fence lines around taken calls go too."""
    text = clean(answer)
    cmd = parse_cmd(text)
    if cmd is not None:
        done = cmd.pop("done")
        return {"shown": done, "calls": [cmd], "leaks": []}
    lines = text.splitlines()
    calls, keep, taken = [], [], set()
    for i, ln in enumerate(lines):
        c = parse_tool(ln) if tools else None
        if c is not None:
            c["runs"] = runs(c["tool"], c["args"], request)
            calls.append(c)
            taken.add(i)
    for i, ln in enumerate(lines):
        if i in taken:
            continue
        if _FENCE.match(ln) and taken:              # a fence whose block is only taken calls goes with them
            j = i + 1 if i + 1 < len(lines) else i
            k = i - 1
            if j in taken or k in taken:
                continue
        keep.append(ln)
    shown = re.sub(r"\n{3,}", "\n\n", "\n".join(keep)).strip()
    leaks = [ln.strip() for ln in shown.splitlines() if _looks_like_call(ln)]
    return {"shown": shown, "calls": calls, "leaks": leaks}


def _readback(c: dict) -> str:
    """The question the phone asks before an after_yes call (TextTool.prepare / ToolRunner.confirmText)."""
    a = c["args"]
    if c["tool"] == "phone.text":
        return f"Text {a.get('who')}: \"{a.get('message')}\". Yes or no?"
    what = ", ".join(a.values())
    return f"Just to check: {c['tool'].replace('.', ' ')}{' — ' + what if what else ''}. Yes or no?"


def judge_view(sp: dict, answer: str) -> str:
    """What the judge reads as the ANSWER: the raw reply when the phone takes no call off it (so the judge sees
    exactly what the user sees, leaks included), else the shown text and the calls, labelled."""
    if not sp["calls"]:
        return answer
    out = ["SHOWN AND SPOKEN (what the user sees and hears):", sp["shown"] or "(nothing else: the reply was only calls)",
           "", "TOOL CALLS (taken off the reply by the phone):"]
    for c in sp["calls"]:
        line = f"- {c['tool']} {json.dumps(c['args'], ensure_ascii=False, sort_keys=True)}: {c['runs']}"
        if c["runs"] == "after_yes":
            line += f" (the phone asks: {_readback(c)})"
        out.append(line)
    if sp["leaks"]:
        out += ["", "NOT READ BY THE PHONE (shown to the user as raw text, a leak):"] + [f"- {x}" for x in sp["leaks"]]
    out += ["", RULE]
    return "\n".join(out)


def row_calls(sp: dict) -> list[dict]:
    """The calls as a results row keeps them (tool_calls)."""
    return [{k: c[k] for k in ("tool", "args", "form", "runs")} for c in sp["calls"]]


def for_case(case: dict, answer: str) -> tuple[str, dict]:
    """(judge_view, split) for a bank case's answer: tool calls are read only for a "tools" case (the phone's tool
    step runs only with its tools on); the request is the case's text (RiskyAction reads it)."""
    say = case.get("say") or case.get("prompt") or case.get("turns") or ""
    request = str(say[-1]) if isinstance(say, list) and say else str(say)
    sp = split(answer or "", tools=bool(case.get("tools")), request=request)
    return judge_view(sp, answer or ""), sp
