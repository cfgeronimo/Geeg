"""Swarm split: what a bank case takes for granted on the phone, given to every arm of the split loop.

On the phone (the eval app, arm A's real home) every case runs with things the case text never says:

    saved memory   the test app's seed facts (Farm.SEED: the test garage code, Sam Sample the made-up plumber, ...)
                   and, from memory tier 2 up, evalbrain's made-up memory pack (the pretend party on Monday, ...)
    phone tools    a case with "tools": true runs with the phone's tools on (timer, texts, calls, notes, ...);
                   the app reads texts, calls, replies and deletes back and waits for a yes before they run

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

# The phone's tools (app/src/main/java/app/geeg/tools/Wave1-4Tools.kt), name and args. On the phone a tool runs only
# through the tool step (tools/ToolRunner.kt viaModel -> ToolRegistry.parse): a grammar-bound reply that is one JSON
# call and nothing else; the user then gets only the phone's own words (the result, or the read-back question,
# PhoneTools.kt:82-85), never that reply. The chat path reads no JSON: it shows and speaks the reply, and only a
# first-line fixed music/TV CMD is run (commands/CommandingRouter.kt). So the subject either replies with one call
# alone or answers in words; phonereply.py splits a reply the same way before the judge sees it.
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


def for_case(case: dict, guard=None) -> dict:
    """The memory block always (the phone always has its seed), the tools block only for a case with "tools":
    true. -> {"text", "facts": kept, "dropped": left out by the privacy guard, "tools": bool}."""
    guard = guard or adapters_mod.default_guard
    keep, dropped = [], 0
    for f in facts(case):
        if _passes(f, guard):
            keep.append(f)
        else:
            dropped += 1
    parts = []
    if keep:
        parts.append("SAVED MEMORY (what the user saved on this phone; made-up test data)\n" +
                     "\n".join(f"- {f}" for f in keep))
    if case.get("tools"):
        parts.append(TOOLS + ("\n" + COMMANDS_EXTRA if case.get("area") == "commands" else ""))
    return {"text": "\n\n".join(parts), "facts": len(keep), "dropped": dropped, "tools": bool(case.get("tools"))}
