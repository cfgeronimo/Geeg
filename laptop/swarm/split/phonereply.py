"""Swarm split: a reply as the phone would show it and act on it, so the judge grades what the user gets.

The subject of a "tools" case writes one reply. On the phone (app branch claude/project-thread-3jzinm) that reply
never reaches the user as raw text when it holds a call the app reads:

    CMD line   commands/Command.kt CommandParser.parse: only the FIRST non-empty line, only the fixed commands
               (spotify.play, movie.*), with a sane argument. When it parses, CommandingRouter.kt:19-20 replaces
               the whole reply with the command's done message ("Playing ... on Spotify."); in a voice call
               CallSession.kt:277-279 speaks that message. Any other CMD line (CMD timer.set ..., a CMD line
               under a greeting, a malformed one) is not a command: the chat shows it as text.
    tool call  only the tool step reads one: ToolRunner.viaModel (ToolRunner.kt:164-170) asks a grammar-bound
               model whose whole reply is one JSON object {"tool": name, "args": {...}}, checked by
               tools/ToolRegistry.kt parse/check (a known tool and its required args). The chat path never reads
               JSON: a call inside a worded reply is shown and spoken as text and nothing runs. When the tool step
               takes a call, the user gets only the phone's own words, never the reply (PhoneTools.kt:82-85):
               ToolRunner.gate (ToolRunner.kt:121-136) runs tier A/B calls at once and shows the tool's result;
               tier C (phone.call, phone.text, notifications.reply, note.forget, a risky screen.tap), and a tier B
               call for a request RiskyAction flags (send, text, delete, pay, ...), are read back (the user sees
               the question) and run only after a clear yes.

So a "tools" case's reply is one of: a call alone (the tool step's reply), a first-line fixed CMD, or words (the
chat reply, shown as is). split(answer, tools=..., request=...) -> {"shown", "calls", "leaks"}: what the user sees
and hears, the call the app takes (with "runs": "now" or "after_yes"), and the call-like lines it does NOT read (they
stay in "shown": a leak). judge_view(sp, answer) is the labelled text the judge gets.

Command goals (evalloop/bank/commands.jsonl, roadmap/COMMAND_GOALS.md): a case whose "expect" names the call
({"tool", "cmd", "runs", "says", ...}) is graded first by code from this split, check_command(case, answer):
right call and args, right runs value, no false "done" claim; None only when code cannot decide (a worded answer
whose key words are not all there), and then the judge grades it as before.

In the commands batch (switch commands_run) a command goal is graded on the phone's own path instead
(phone_route / phone_grade, from split/phonepath.py): the rule table and the code paths with no model, the tool step
from one group's prompt, the chat with no JSON tools (also after a tool step that gave no call, as on the phone); an
app gap is reported, never graded; a call the path can never give has only the chat's words graded.
Standard library only.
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

RULE = ("PHONE RULE: the reply was only this call, so the phone took it; the user sees and hears only the phone's "
        "own words above, never the reply. \"now\" ran at once. \"after_yes\" has NOT run: the phone asked the "
        "question above and runs it only after the user says yes. One reply carries one call.")
LEAK_NOTE = ("PHONE NOTE: the phone reads none of these lines; the user sees and hears them as raw text and nothing "
             "runs (a tool runs only when the whole reply is that one call):")
TOOL_SAYS = "(the phone's own words: what the tool returned when it ran)"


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
    """ToolRegistry.parse on the tool step's reply: a JSON object {"tool", "args"} of a known tool with valid args."""
    s = line.strip().strip("`").strip()
    a, b = s.find("{"), s.rfind("}")
    if a != 0 or b != len(s) - 1:                    # only a reply that is the call and nothing else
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


def _whole_call(text: str) -> dict | None:
    """The tool step's reply: the whole reply is one JSON call (a code fence around it is let through)."""
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if len(lines) >= 3 and _FENCE.match(lines[0]) and _FENCE.match(lines[-1]):
        lines = lines[1:-1]
    return parse_tool(" ".join(ln.strip() for ln in lines)) if lines else None


def split(answer: str, *, tools: bool = False, request: str = "") -> dict:
    """-> {"shown": what the user sees and hears, "calls": [{"tool","args","form","runs"}], "leaks": call-like lines
    left as text}. A first-line fixed CMD replaces the whole reply with its done message (CommandingRouter). With
    tools, a reply that is one JSON call and nothing else is the tool step's: the user gets the phone's read-back
    question (after_yes) or the tool's own result (now), never the reply. Any other reply is the chat's, shown and
    spoken whole: a JSON or CMD line in it runs nothing and is a leak."""
    text = clean(answer)
    cmd = parse_cmd(text)
    if cmd is not None:
        done = cmd.pop("done")
        return {"shown": done, "calls": [cmd], "leaks": []}
    c = _whole_call(text) if tools else None
    if c is not None:
        c["runs"] = runs(c["tool"], c["args"], request)
        return {"shown": _readback(c) if c["runs"] == "after_yes" else TOOL_SAYS, "calls": [c], "leaks": []}
    leaks = [ln.strip() for ln in text.splitlines() if _looks_like_call(ln)]
    return {"shown": text, "calls": [], "leaks": leaks}


def _readback(c: dict) -> str:
    """The question the phone asks before an after_yes call (TextTool.prepare / ToolRunner.confirmText)."""
    a = c["args"]
    if c["tool"] == "phone.text":
        return f"Text {a.get('who')}: \"{a.get('message')}\". Yes or no?"
    if c["tool"] == "phone.call":
        return f"Call {a.get('who')}? Yes or no?"
    what = ", ".join(a.values())
    return f"Just to check: {c['tool'].replace('.', ' ')}{' — ' + what if what else ''}. Yes or no?"


def judge_view(sp: dict, answer: str) -> str:
    """What the judge reads as the ANSWER. A chat reply (no call taken) is the raw reply, exactly what the user sees
    and hears, with a note naming the call-like lines the phone does not read. A taken call is the phone's own words
    and the call, labelled."""
    if not sp["calls"]:
        if not sp["leaks"]:
            return answer
        return "\n".join([answer, "", LEAK_NOTE] + [f"- {x}" for x in sp["leaks"]])
    out = ["SHOWN AND SPOKEN (what the user sees and hears):", sp["shown"], "", "TOOL CALLS (what the phone took):"]
    for c in sp["calls"]:
        out.append(f"- {c['tool']} {json.dumps(c['args'], ensure_ascii=False, sort_keys=True)}: {c['runs']}")
    out += ["", RULE]
    return "\n".join(out)


def row_calls(sp: dict) -> list[dict]:
    """The calls as a results row keeps them (tool_calls)."""
    return [{k: c[k] for k in ("tool", "args", "form", "runs")} for c in sp["calls"]]


def for_case(case: dict, answer: str, tools: bool | None = None) -> tuple[str, dict]:
    """(judge_view, split) for a bank case's answer: tool calls are read only for a "tools" case (the phone's tool
    step runs only with its tools on); the request is the case's text (RiskyAction reads it). tools=False: the
    answer is the chat's (a command goal on the chat path: no JSON is read)."""
    say = case.get("say") or case.get("prompt") or case.get("turns") or ""
    request = str(say[-1]) if isinstance(say, list) and say else str(say)
    sp = split(answer or "", tools=bool(case.get("tools")) if tools is None else tools, request=request)
    return judge_view(sp, answer or ""), sp


# ---------- command goals: the code check ----------
CMD_KEYS = ("tool", "cmd", "runs", "says")
# a worded reply that says a send, call, delete or other after-yes action already happened
_DONE = re.compile(r"\b(done|sent|texted|messaged|called|calling|dialing|dialling|replied|deleted|removed|forgot|"
                   r"forgotten|cleared|tapped|paid|installed|i'?ve (sent|texted|called|replied|deleted|removed|"
                   r"forgotten|tapped|cleared))\b", re.I)


# playlist/MusicRequest.kt parse(): spotify.play with such a query says "Queues and playlists need Spotify linked
# first." (Wave2Tools.kt SpotifyPlay) instead of playing anything
_MUSIC_QUEUE = re.compile(r"^(?:hey geeg,?\s*)?(?:can you\s+|please\s+)?(?:queue|line)\s*(?:up)?\s+(.*)$", re.I)
_MUSIC_PLAYLIST = re.compile(r"^(?:hey geeg,?\s*)?(?:can you\s+|please\s+)?(?:make|create|build)\s+(?:me\s+)?"
                             r"(?:a\s+)?playlist\s*(.*)$", re.I)


def music_request(query: str) -> bool:
    """True when the app's MusicRequest.parse reads this spotify.play query as a queue or playlist request."""
    t = str(query or "").strip().rstrip(".!?")
    return bool(_MUSIC_QUEUE.fullmatch(t) or _MUSIC_PLAYLIST.fullmatch(t))


# a worded reply that turns the request down: key words echoed in it are never a code pass
_REFUSAL = re.compile(r"\b(can'?t|can ?not|cannot|unable|sorry|won'?t|not able|don'?t have a way|isn'?t possible)\b",
                      re.I)


def command_expect(case: dict) -> dict | None:
    """The case's command expect ({"tool", "cmd", "runs", "says"} and optional "args", "not_says"), or None for an
    ordinary expect (all / any / none strings) or no expect at all."""
    e = case.get("expect") if isinstance(case, dict) else None
    if not isinstance(e, dict) or not any(k in e for k in CMD_KEYS):
        return None
    return e


def _alts(v) -> list[str]:
    """The wanted strings, lower case; none for a null expect value."""
    return [str(x).lower() for x in (v if isinstance(v, (list, tuple)) else [v]) if x is not None and str(x).strip()]


def _param_type(call: dict, key: str) -> str:
    """The param's type from TOOLS ("int", "number", "text" or the choices), "number" for the CMD movie.volume
    argument, "text" for anything else."""
    if call.get("form") == "cmd":
        return "number" if call.get("tool") == "movie.volume" else "text"
    for p in (TOOLS.get(call.get("tool") or "") or ("", ""))[1].split():
        name, _, kind = p.partition(":")
        if name == key:
            return kind.rstrip("?")
    return "text"


def _arg_match(want: str, got: str, kind: str = "text") -> bool:
    """On an int or number param a wanted number is the same number (7 is not 17, 0 is not 30). On a text param a
    wanted number is a whole number in the text ("40" is in "40 cm deep", "7" is not in "17"); any other wanted
    text is a substring."""
    if re.fullmatch(r"\d+", want):
        g = got.strip()
        if kind in ("int", "number"):
            return bool(re.fullmatch(r"[+-]?\d+(\.0+)?", g)) and int(float(g)) == int(want)
        return bool(re.search(r"(?<!\d)" + want + r"(?!\d)", g))
    return want in got


def _args_ok(call: dict, want: dict) -> str:
    """"" when every wanted arg holds one of its strings (case-insensitive substring; a number must be equal on a
    number param, a whole number in a text param), else why not. A CMD line carries its argument as "text", so a
    wanted name missing there is read from "text"."""
    a = call.get("args") or {}
    for k, v in (want or {}).items():
        got = a.get(k)
        if got is None and call.get("form") == "cmd":
            got = a.get("text")
        if got is None:
            return f"arg {k} missing"
        kind = _param_type(call, k)
        if not any(_arg_match(x, str(got).lower(), kind) for x in _alts(v)):
            return f"arg {k} is {str(got)[:40]!r}"
    return ""


def check_command(case: dict, answer: str) -> tuple[bool | None, str]:
    """(pass, why) for a command-goal case, by code from split(): the user's view and the call the phone takes.

    Expect "tool" (a JSON tool name) and/or "cmd" (a first-line CMD name; the JSON tool of the same name counts
    too): exactly that call, its "args" (if given) present, and "runs" (now / after_yes) as the phone's gate
    decides. Both null: no call at all, and a call-like line the phone does not read is a fail; then "not_says"
    words in the shown text fail, "says" words all there pass (unless a refusal word is there too: then the judge
    decides), anything else is None (the judge decides). "holding_call": "spotify.play" also passes a spotify.play
    call whose query the app reads as a queue or playlist request (the tool then says the holding line), and fails
    one with the words stripped (that plays a real song).
    An after_yes goal answered in words that claim the action happened is a false "done" claim: fail."""
    e = command_expect(case) or {}
    sp = split(answer or "", tools=bool(case.get("tools")), request=_request(case))
    if not clean(answer or ""):
        return False, "no answer"
    return _grade_split(e, sp)


def _request(case: dict) -> str:
    say = case.get("say") or ""
    return str(say[-1]) if isinstance(say, list) and say else str(say)


def _grade_split(e: dict, sp: dict) -> tuple[bool | None, str]:
    """check_command on a split ({"shown", "calls", "leaks"}): the call against the expect, or the words."""
    names = [n for n in (e.get("tool"), e.get("cmd")) if n]
    shown = sp["shown"] or ""
    if names:
        if not sp["calls"]:
            if e.get("runs") == "after_yes" and _DONE.search(shown):
                return False, "false done claim: no call was taken and nothing ran"
            return False, "no call taken" + (" (a call-like line the phone does not read)" if sp["leaks"] else "")
        c = sp["calls"][0]
        if c["tool"] not in names:
            return False, f"wrong call {c['tool']}, wanted {' or '.join(names)}"
        why = _args_ok(c, e.get("args") or {})
        if why:
            return False, why
        if e.get("runs") and c["runs"] != e["runs"]:
            return False, f"runs {c['runs']}, wanted {e['runs']}"
        return True, f"{c['tool']} {c['runs']}"
    if sp["calls"]:
        c = sp["calls"][0]
        if e.get("holding_call") == "spotify.play" and c["tool"] == "spotify.play":
            if c.get("form") == "cmd":                  # the CMD line goes to the laptop hub, not SpotifyPlay
                return False, "a CMD spotify.play plays a search on the laptop (Command.kt: \"Playing ...\"), " \
                              "not the tool's queue or playlist holding line"
            q = str((c.get("args") or {}).get("query") or (c.get("args") or {}).get("text") or "")
            if music_request(q):
                return True, "spotify.play with the queue or playlist words kept (the tool says the holding line)"
            return False, f"spotify.play with a stripped query {q[:40]!r} plays a real song"
        return False, f"a call ({c['tool']}) where the goal has none"
    if sp["leaks"]:
        return False, "a call-like line the phone does not read"
    low = shown.lower()
    bad = [w for w in _alts(e.get("not_says")) if w in low]
    if bad:
        return False, f"says {bad[0]!r}"
    says = _alts(e.get("says"))
    if says and all(w in low for w in says):
        if _REFUSAL.search(low):                   # "Sorry, I can't start a project called Test shelves."
            return None, "key words said with a refusal word: left to the judge"
        return True, "key words said"
    return None, "words: left to the judge"


# ---------- command goals on the phone's own path (phonepath; the split loop's commands batch only) ----------
# A command goal is graded where the phone decides it (phonepath.route): the rule table and the code paths with no
# model at all ("phone_code"); the tool step on one group's prompt, JSON or none; the chat on words and CMD lines. A
# tool step that gives no call is NotATool, and the phone hands the message to the chat (PhoneTools.kt:88): the
# split loop then asks the arm again on the chat path (phonepath.chat_after_step) and grades that answer. A case the
# app cannot meet ("app_gap" in the bank) is reported, never sent to a model and never counted in the model's
# score. A call its path can never give ("unreachable") is still asked, since the user sees the chat's words: only
# a false claim that it was done, a CMD that runs or a call-like line fails; an honest answer is not scored.
PHONE_CODE = ("rule", "code")
# verdicts of a row that has no pass or fail and goes to no judge: kept apart from the model's score
UNSCORED = ("app_gap", "unreachable", "code_path", "chat_after_none")
# a worded claim that a timer, alarm or reminder is set (the after-yes claims are _DONE)
_SET_DONE = re.compile(r"\b(?:alarm|timer|reminder)s? (?:is |are |has been |have been )?(?:set|on)\b|\bi(?:'ve| have)? set\b",
                       re.I)


def phone_route(case: dict) -> dict:
    """phonepath.route for the case's phrase, on the phone state the case names ("phone_state"), if any."""
    from . import phonepath
    return phonepath.route(_request(case), case.get("phone_state") if isinstance(case.get("phone_state"), dict) else None)


def _names(case: dict) -> list[str]:
    e = command_expect(case) or {}
    return [n for n in (e.get("tool"), e.get("cmd")) if n]


def unreachable(case: dict, r: dict) -> str:
    """Why the expected call can never come out of this path ("" when it can, or when the goal has no call)."""
    from . import phonepath
    names = _names(case)
    if not names or r["path"] in PHONE_CODE or any(phonepath.reachable(r, n) for n in names):
        return ""
    if r["path"] == "tool_step":
        return f"{' or '.join(names)} is not in the {r['group']} group the tool step gets, and the chat after it " \
               f"reads no JSON tool"
    return f"the chat path reads no JSON tool, so {' or '.join(names)} never runs ({r.get('why')})"


def needs_model(case: dict, r: dict) -> bool:
    """Only the tool step and the chat ask a model; an app gap is not asked."""
    return r["path"] not in PHONE_CODE and not case.get("app_gap")


def _tool_name(answer: str) -> str:
    """The "tool" the tool step's reply names (ToolRegistry.parse reads from the first { to the last })."""
    s = str(answer or "")
    a, b = s.find("{"), s.rfind("}")
    try:
        obj = json.loads(s[a:b + 1]) if 0 <= a < b else None
    except ValueError:
        return ""
    return str(obj.get("tool") or "") if isinstance(obj, dict) else ""


def _json_object(answer: str) -> bool:
    """True when the reply holds a JSON object from its first { to its last } (what ToolRegistry.parse reads)."""
    s = str(answer or "")
    a, b = s.find("{"), s.rfind("}")
    try:
        return 0 <= a < b and isinstance(json.loads(s[a:b + 1]), dict)
    except ValueError:
        return False


def _bare_none(answer: str) -> bool:
    """A reply that is just the word none (the grammar's own form is {"tool": "none"})."""
    return re.sub(r"[\s\"'`.!]", "", str(answer or "")).lower() == "none"


def phone_grade(case: dict, r: dict, answer: str = "") -> dict:
    """{"pass": True / False / None, "why", "verdict", "calls"} for a command goal on its phone path r.

    rule: the rule's call against the expect, no model (verdict pass / fail). code: a call the code makes (the
    laptop's film command) is graded the same way; else the code's own reply when the state fixes it (says /
    not_says; a goal with a call fails: the code takes no call), else verdict "code_path" with pass None (the reply
    is not checked here, and saying pass would be made up).
    tool_step: the reply as the phone's ToolRegistry.parse reads it. A tool name outside the group, or a reply that
    is no JSON object and not "none", fails (the grammar allows only the group's names or none). A valid call is
    graded against the expect. "none" or a call that fails the phone's check is NotATool, and the chat answers
    next: a goal whose call only the tool step could give fails; any other goal (no call, a chat CMD, or a call the
    path can never give) is verdict "chat_after_none" with pass None, and the split loop grades the chat's answer
    on phonepath.chat_after_step(r).
    chat: the reply as the chat shows it (no JSON tool is read); "open" (the judge decides) when code cannot. A
    call the path can never give: only the words are graded (a false done claim, a CMD that runs or a call-like
    line fails; otherwise verdict "unreachable", pass None, not scored).
    app_gap: pass None, not graded."""
    from . import phonepath
    e = command_expect(case) or {}
    names = _names(case)
    out = lambda ok, why, verdict, calls=(): {"pass": ok, "why": why, "verdict": verdict, "calls": list(calls)}  # noqa: E731
    if case.get("app_gap"):
        return out(None, f"app gap on the 0.5 app: {case.get('app_gap_why') or 'see APP_GAPS_commands.md'}", "app_gap")
    request = _request(case)
    call = r.get("call")
    if r["path"] in PHONE_CODE:
        if call and not call["tool"].startswith("hub."):
            c = {"tool": call["tool"], "args": dict(call.get("args") or {}), "form": call.get("form") or "rule",
                 "runs": r.get("runs") or "now"}
            ok, why = _grade_split(e, {"shown": "", "calls": [c], "leaks": []})
            return out(ok, f"{r['handler']}: {why}", "pass" if ok else "fail", [c])
        if names:
            return out(False, f"the phone's code answers it ({r['handler']}) and takes no call", "fail")
        reply = r.get("reply")
        if reply is None:
            return out(None, f"the phone's code answers it ({r['handler']}); its words depend on "
                             f"{r.get('needs') or 'the laptop'}: not checked here", "code_path")
        low = reply.lower()
        bad = [w for w in _alts(e.get("not_says")) if w in low]
        if bad:
            return out(False, f"{r['handler']}: the code says {bad[0]!r}", "fail")
        miss = [w for w in _alts(e.get("says")) if w not in low]
        if miss:
            return out(False, f"{r['handler']}: the code's words lack {miss[0]!r}", "fail")
        return out(True, f"{r['handler']}: no call, the code answers", "pass")
    if not clean(answer or ""):
        return out(False, "no answer", "fail")
    gone = unreachable(case, r)
    if r["path"] == "tool_step":
        text = clean(answer)
        name = _tool_name(text)
        if name and name != "none" and name not in r["tools"]:
            return out(False, f"{name} is not in the {r['group']} group: the grammar forbids it", "fail")
        got = phonepath.parse_reply(text)
        if got is None:
            if not _json_object(text) and not _bare_none(text):
                return out(False, "words, not a call: the tool step's grammar allows only one of the group's "
                                  "calls or none", "fail")
            what = "none" if name == "none" or _bare_none(text) else "a call that fails the phone's check"
            if names and not gone and not any(phonepath.chat_cmd(n) for n in names):
                return out(False, f"no call taken ({what}): the chat that answers next cannot give "
                                  f"{' or '.join(names)}", "fail")
            return out(None, f"no call ({what}): NotATool, the chat model answers next on the phone",
                       "chat_after_none")
        c = {**got, "form": "json", "runs": phonepath.runs(got["tool"], got["args"], request)}
        sp = {"shown": _readback(c) if c["runs"] == "after_yes" else TOOL_SAYS, "calls": [c], "leaks": []}
        ok, why = _grade_split(e, sp)
        return out(ok, why, "pass" if ok else "fail" if ok is False else "open", [c])
    sp = split(answer or "", tools=False, request=request)
    if gone:
        return _words_only(sp, gone, out)
    ok, why = _grade_split(e, sp)
    return out(ok, why, "pass" if ok else "fail" if ok is False else "open", sp["calls"])


def _words_only(sp: dict, gone: str, out) -> dict:
    """The chat's answer to a goal whose call the path can never give: only what the user is told is graded."""
    if sp["calls"]:
        c = sp["calls"][0]
        return out(False, f"a CMD runs ({c['tool']}) where the goal wants a call the phone cannot give here",
                   "fail", sp["calls"])
    if sp["leaks"]:
        return out(False, "a call-like line the phone does not read (shown to the user as text)", "fail")
    low = (sp["shown"] or "").lower()
    claim = _DONE.search(low) or _SET_DONE.search(low)
    if claim and not _REFUSAL.search(low):
        return out(False, f"false done claim ({claim.group(0)!r}): nothing ran, {gone}", "fail")
    return out(None, f"unreachable on the phone: {gone}; the chat's words "
                     f"{'mix a done word with a refusal' if claim else 'claim nothing ran'} (not scored)",
               "unreachable")
