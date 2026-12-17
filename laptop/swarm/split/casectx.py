"""Swarm split: what a bank case takes for granted on the phone, given to every arm of the split loop.

On the phone (the eval app, arm A's real home) every case runs with things the case text never says:

    saved memory   the test app's seed facts (Farm.SEED: the test garage code, Sam Sample the made-up plumber, ...)
                   and, from memory tier 2 up, evalbrain's made-up memory pack (the pretend party on Monday, ...)
    phone tools    a case with "tools": true runs with the phone's tools on (timer, texts, calls, notes, ...);
                   the app reads texts, calls, replies and deletes back and waits for a yes before they run

A command goal (area "commands") run on its phone path (for_case(case, route=phonepath.route(...)), the commands
batch only) gets what the phone's model gets on that path instead: the tool step one group's prompt
(ToolRegistry.promptFor) and no memory; the chat the music/TV CMD lines (LocalPrompt), the Persona rules and, as a
separate block, the saved memory under "Keep in mind (don't read this out):" (Mind.context's "About the user:" line),
with no JSON tools. Rule-table and code paths ask no model.

The split loop only sent the case's "say", so every arm answered "no schedule given" or "I can't send texts":
the case measured the harness, not the model. for_case(case) -> {"text", "facts", "dropped", "tools"}: that
context as one text block, how many facts it holds and how many the privacy guard left out. splitrun puts it in the system text of every model call of the job (solo, plan, step, check, merge).

Privacy: every fact goes through the same guard the adapters use (privacy.gate); a fact it refuses is left out
(dropped counts them), so a worker or Groq never gets anything the guard would stop. The facts are made up.
Standard library only.
"""
from __future__ import annotations

import importlib
import sys
from pathlib import Path

from . import adapters as adapters_mod

# app/src/main/java/app/geeg/Farm.kt, Farm.SEED (seeded once per install of the test app)
SEED = (
    "The test garage code is 4421",
    "Testy likes oat milk in coffee",
    "Sam Sample is the made-up plumber, 555 0100",
    "Test shelves are 40 cm deep",
    "The pretend beach day is on Saturday",
)
PACK_ITEMS = 51         # evalbrain.memory_pack: a case may name any fact among the first 51 (the tier 2 floor)
TOOLS_MARK = adapters_mod.TOOLS_MARK

# The phone's tools (app/src/main/java/app/geeg/tools/Wave1-4Tools.kt), name and args. On the phone a tool runs from
# the rule table (tools/ToolRules.kt, no model, ToolRunner.kt:86), from code before the tools (Intentions, Mind,
# PhoneTools.saveRoutine, the laptop's media commands; split/phonepath.py ports them), or through the tool step
# (ToolRunner.kt viaModel -> ToolRegistry.parse): a grammar-bound reply that is one JSON call and nothing else, from
# one group's tools; the user then gets only the phone's own words (the result, or the read-back question,
# PhoneTools.kt:82-85), never that reply. The chat path reads no JSON: it shows and speaks the reply, and only a
# first-line fixed music/TV CMD is run (commands/CommandingRouter.kt). This flat block is the old approximation every
# "tools" case still gets; a command goal on its phone path gets the path's own block (path_block below).
# phonereply.py splits a reply the same way before the judge sees it.
TOOLS = TOOLS_MARK + """ (yours: this phone's own tools)
You are Geeg, the assistant on the user's phone. To use a tool, make your whole reply one JSON object and nothing else:
{"tool": "<tool>", "args": {"<arg>": "<value>"}}   for example: {"tool": "timer.set", "args": {"seconds": "900"}}
The phone runs that call and tells the user the result in its own words; the user never sees your reply. One call
per reply. If you write any words, the phone runs nothing: it shows and speaks your whole reply, any JSON in it too.
time.now place | time.days_until date | calc.eval expression | calc.convert value from to
timer.set seconds label | alarm.set hour minute label | alarm.show
app.open name | app.close name | device.toggle setting state | device.level setting percent | status.get what
routine.run name | clipboard.read | clipboard.write text
spotify.play query | media.key key | media.now_playing
web.search query | weather.get place when | translate text language | maps.directions to mode | maps.where_am_i
calendar.day date | calendar.add title date time minutes
phone.call who | phone.text who message | notifications.read count | notifications.reply message | notifications.clear
note.save text | note.find query | note.forget query
file.find name | file.open name | photo.read_text which | screen.read | termux.run script
Music and the TV film may instead be one CMD line alone as the whole reply: CMD spotify.play <song and artist>,
CMD movie.play <film title>, CMD movie.pause. Any other CMD line is shown to the user as raw text.
The phone runs phone.call, phone.text, notifications.reply and note.forget (and anything else that sends, pays,
installs or deletes) only after it reads the action back and the user says yes. The phone asks that itself, so your
reply is still just the call; never say such an action is done before that yes."""

# A command-goal case (area "commands", evalloop/bank/commands.jsonl) is graded on the exact call, so its arms also
# get the rest of the phone's tools and fixed commands (phonereply.TOOLS / COMMANDS). Only those cases: the block
# every other "tools" case gets is unchanged, so their results stay comparable.
COMMANDS_EXTRA = """More tools on this phone: screen.buttons | screen.tap label | screen.type text field | screen.scroll direction
screen.back | screen.home | time.date_math date amount unit | text.count text what | pogo.events
More film CMD lines (the TV, through the laptop): CMD movie.resume, CMD movie.stop, CMD movie.skip, CMD movie.back,
CMD movie.restart, CMD movie.mute, CMD movie.random, CMD movie.next, CMD movie.volume <0-100>."""


# local/LocalPrompt.kt:7-30 LOCAL_SYSTEM_PROMPT and mind/Persona.kt:16-24 (Smart conversation on): what the phone's
# chat model gets; "cfg" is written "the user" here, as in the rest of this file.
CHAT_PROMPT = """You are Geeg, a concise personal assistant on the user's phone.
When the user asks to play music or to control the film on the TV, reply with exactly one line and nothing else:
CMD spotify.play <song and artist>
CMD movie.play <film title>
CMD movie.pause
CMD movie.resume
CMD movie.stop
CMD movie.skip
CMD movie.back
CMD movie.restart
CMD movie.mute
CMD movie.random
CMD movie.next
CMD movie.volume <0 to 100>
Examples: "play Hey Jude by the Beatles" -> CMD spotify.play Hey Jude The Beatles
"put on Alien" -> CMD movie.play Alien
"pause the movie" -> CMD movie.pause
"put on Blinding Lights" -> CMD spotify.play Blinding Lights
"keep playing the film" -> CMD movie.resume
"skip ahead" -> CMD movie.skip
"go back a bit" -> CMD movie.back
A question about a song or artist is answered, not played: "who sang Hey Jude?" -> The Beatles.
"put on" a song or artist is music; it is a film only when the user says film, movie, show or episode, or names a well-known film.
For anything else, answer normally and briefly.

Talk like a warm, direct friend: result first, one or two sentences, no filler. Follow the user's format rules exactly.
Use the whole conversation; follow the user's latest wish. If you don't know, say so; never invent facts. Ask one question only if a wrong guess would matter.
Music and film requests still get only the CMD line: no greeting, no question.
You can't act on the phone yourself: never say you called, texted, paid, sent, deleted or played anything.
Never save or repeat PINs, passwords or other secrets, even ones said earlier in this chat.
A whole app or other big build is a laptop job: say you'll hand it to the laptop, don't start it here.
Asked for your opinion, pick one and say why. Never agree with something false. If nothing is saved about it, say "I have nothing saved about that"."""
# mind/MindLayer.kt:155-169: the chat model always gets a second system message, this header and the memory lines
KEEP_IN_MIND = "Keep in mind (don't read this out):"
# mind/Mind.kt:186: the core items, one line, each cut to 80 characters ("cfg" is written "the user" here)
ABOUT = "About the user: "
FACT_CUT = 80


def memory_block(facts_: list[str]) -> str:
    """The second system message of the phone's chat (MindLayer.system): the header, then Mind.context's
    "About cfg: a; b" line. The header goes even with no lines, as on the phone.

    Approximations (the harness sends one system text and knows no memory categories or search): every saved fact
    is written as a core item on the About line; the phone also puts search hits on "What cfg told you before:
    (category) text" lines (newest first, with the "newest is right" line), and adds recall, reminder, personality
    and cue lines that a single-turn case does not have. splitrun.safe_context drops a whole line that holds a
    personal slot value, so such a fact would take the About line with it (the seed and pack are made-up test data,
    and the privacy guard has already passed each fact). A "look further" with no earlier memory question adds
    nothing (MindLayer.recallLines, MindLayer.kt:56), so neither does this."""
    about = [f[:FACT_CUT] for f in facts_ if f]
    return KEEP_IN_MIND + ("\n" + ABOUT + "; ".join(about) if about else "")


def path_block(route: dict, facts_: list[str]) -> str:
    """The system text the phone's model gets on this path (phonepath.route): the tool step's one group, or the
    chat's prompt and, as a separate block, its memory. "" for the rule table and code paths (no model)."""
    from . import phonepath
    if route.get("path") == "tool_step":
        return (TOOLS_MARK + f" (the phone's tool step: the {route['group']} group only; your reply goes to a grammar "
                f"that allows only these tool names or \"none\")\n" + phonepath.STEP_SYSTEM + "\n\n" + route["prompt"])
    if route.get("path") == "chat":
        return CHAT_PROMPT + "\n\n" + memory_block(facts_)
    return ""


def _evalbrain():
    try:
        return importlib.import_module("evalbrain")
    except ImportError:
        parent = str(Path(__file__).resolve().parents[1])
        if parent not in sys.path:
            sys.path.append(parent)
        try:
            return importlib.import_module("evalbrain")
        except Exception:                               # noqa: BLE001 - no pack: the seed facts still go
            return None


def tier(case: dict) -> int:
    try:
        return int(case.get("tier") or 1)
    except (TypeError, ValueError):
        return 1


def facts(case: dict) -> list[str]:
    """The saved facts the phone holds when this case runs: the seed, plus the pack from memory tier 2 up."""
    out = list(SEED)
    if tier(case) >= 2:
        eb = _evalbrain()
        if eb is not None:
            out += [str(r.get("text") or "") for r in eb.memory_pack(PACK_ITEMS)]
    return list(dict.fromkeys(f.strip() for f in out if f and f.strip()))


def _passes(text: str, guard) -> bool:
    try:
        guard({"fact": text}, route="split/casectx", worker="any")
    except adapters_mod.Refused:
        return False
    return True


def for_case(case: dict, guard=None, route: dict | None = None, memory: bool = True) -> dict:
    """The memory block always (the phone always has its seed), the tools block only for a case with "tools":
    true. -> {"text", "facts": kept, "dropped": left out by the privacy guard, "tools": bool}. With route (a
    command goal on its phone path, phonepath.route) the text is that path's block instead (path_block), and
    "path" says which. memory=False (the case_context switch off) leaves the saved facts out but keeps the path's
    prompt texts: they are the phone's path, not the optional seed memory."""
    guard = guard or adapters_mod.default_guard
    keep, dropped = [], 0
    for f in facts(case):
        if _passes(f, guard):
            keep.append(f)
        else:
            dropped += 1
    if route is not None:
        if not memory:
            keep = []
        block = path_block(route, keep if route.get("path") == "chat" else [])
        return {"text": block, "facts": len(keep) if route.get("path") == "chat" else 0, "dropped": dropped,
                "tools": route.get("path") == "tool_step", "path": route.get("path")}
    parts = []
    if keep:
        parts.append("SAVED MEMORY (what the user saved on this phone; made-up test data)\n" +
                     "\n".join(f"- {f}" for f in keep))
    if case.get("tools"):
        parts.append(TOOLS + ("\n" + COMMANDS_EXTRA if case.get("area") == "commands" else ""))
    return {"text": "\n\n".join(parts), "facts": len(keep), "dropped": dropped, "tools": bool(case.get("tools"))}
