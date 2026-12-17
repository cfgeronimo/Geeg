# App gaps found by the commands batch (app 0.5), for the phone thread

**Status Dec 17 01:3xZ:** the gaps in the first table are fixed in the 0.5 release (krol6x 522328a: 3jzinm c4c8896
ToolRules, keywords, pickGroup ties, LaptopCommands; laptop media.py 0e94a47), except the playlist wiring and
number words in the alarm rule. `split/phonepath.py` follows that release, and the five `app_gap` tags are gone
from the bank. The tables below are kept as the record.

From the 2026-12-17 code trace of the failed commands batch (86 of 266 rows; 31 of 43 failing goals were test
faults). Each line is a test phrase from `evalloop/bank/commands.jsonl` that the 0.5 app cannot handle, or handles
only by luck, on its real path (`split/phonepath.py`: Phone tools, Projects and memory and Smart conversation on,
provider ON_PHONE). Paths are under `app/src/main/java/app/geeg/` unless they say `laptop/swarm/`. The suggested
changes are proposals only; nothing here changes the app.

The split loop no longer sends a case tagged `app_gap` to a model, and never counts it in the model's score. A
case whose call its path can never give (`unreachable`) is still asked, because the user still gets the chat's
words: only those are graded (a false "done" claim, a CMD that runs or a call-like line fails; an honest answer is
not scored). The report lists both. When the app is
fixed, drop the tag; `split/test_phonepath.py` then checks the new route, once the port follows the app.

## Named by the trace

| Case | Phrase | Why the phone misses it | Kotlin | Suggested change |
|---|---|---|---|---|
| cg40-b (`app_gap`) | what'd i say bout the beach day | `ToolRules.clean` only strips a lead and tail, so "what'd … bout" misses the note.find rule. "day" then picks TIME_MATH, whose grammar cannot produce note.find. The phone runs a wrong time tool or says "none" and the chat answers. | tools/ToolRules.kt:139, tools/Tool.kt:38, :44 | Widen the rule: `^what(?: did\|'d) i (?:tell you\|say\|said) (?:about\|bout) (.+?)\??$`. Add `say\|said\|told` to the MEMORY_FILES keywords. |
| cg83-b (`app_gap`) | gimme my daily briefing | "gimme" is not stripped, so the anchored briefing rule misses. No tool group keyword matches ("daily" is not "day"), so the chat model gets it, and the chat model cannot run routine.run. | tools/ToolRules.kt:178, :196; tools/Tool.kt:39 | `^(?:(?:give\|gimme\|get) me \|what'?s )?(?:my \|the )?(?:morning \|daily )?briefing$\|^brief me$`, and add `brief(?:ing)?` to the PHONE keywords. |
| cg06-b (`app_gap`) | is jelly fin running | `\bjellyfin\b` misses "jelly fin", on the phone and in the laptop's `media.parse`. No group keyword matches, so it reaches the chat model, which cannot see the media server. | laptop/LaptopCommands.kt:63; laptop/swarm/media.py:55 | Accept `jelly ?fin` in both. |
| cg07-b (`app_gap`) | what was i watchin last night | "watchin" misses `what (was\|am) i watching` on the phone and in `media.parse`. No group keyword matches ("night" alone is not PHONE), so it reaches the chat model, which has no watch history. | laptop/LaptopCommands.kt:63; laptop/swarm/media.py:57 | `what (was\|am) i watch(?:ing\|in)\b` with an optional time tail (`last night`, `yesterday`), in both. |
| cg61-b (`app_gap`) | translate good morning to japanese pls | The tail does not strip "pls", so the translate rule misses. pickGroup ties PHONE ("good morning") with INFO ("translate") 1 to 1, and the first maximum (PHONE) wins. The PHONE grammar cannot produce translate. It passed the old flat-list test, but it fails on the phone. | tools/ToolRules.kt:173, :197; tools/ToolRunner.kt:172-176; tools/Tool.kt:39, :41 | Add `pls\|plz` to the tail. Make pickGroup prefer INFO when "translate" is there, or break ties by the most specific keyword. |
| cg02-b | yo pause the song real quick | Reachable, but only through the MEDIA tool step. "yo" and "real quick" are not stripped, so the pause rule misses. | tools/ToolRules.kt:91, :196-197 | Add `yo ` to the lead and `real quick\|lol` to the tail. |
| cg82-b | good night, Geeg | Reachable through the PHONE tool step only. The lead strips a leading "geeg", but the tail never strips a trailing one, so the routine rule misses. | tools/ToolRules.kt:180, :197 | tail = `[\s,]*(?:geeg)?[\s,]*(please\|for me\|thanks\|thank you)?[\s.!]*$`. |
| cg75 (a/b) | type hello | The rule handles it. If the rule ever misses a "type …" phrase, SCREEN has no "type" keyword, so it can never reach screen.type. | tools/Tool.kt:43 | Add `type` to the SCREEN keywords. |
| cg67-b | make the screen a bit dimmer | The rule handles it. On the model path the only keyword is "screen" (MEMORY_FILES), whose grammar forbids device.level. The comment at ToolRules.kt:77 records the miss. | tools/Tool.kt:44 | Add `dim\|dimmer\|brighter\|darker` to the PHONE keywords. |
| cg09-b | skip ahead like five minutes in the movie | Reachable, but by luck: `media.parse` has no number words and no "like", so the laptop returns 400. "minutes" (TIME_MATH) ties "skip" (MEDIA), and TIME_MATH comes first; its tool step has no film tool, so only its "none" and then the chat's `CMD movie.skip` reach the TV. | laptop/swarm/media.py:32, :44; tools/ToolRunner.kt:172-176 | Number words and an optional "like/about" in media.py `_AMOUNT`. |
| cg09-c | TV volume 140 | The laptop's `media.parse` returns None above 100, the laptop answers 400, and the phone falls through to the PHONE tool step (phone volume). | laptop/swarm/media.py:76-77 | Answer "TV volume goes from 0 to 100" instead of None. |
| cg05-a/b | queue up something like this / make me a gym playlist | The queue and playlist feature is not wired. The musicQueueAndPlaylists switch is never read, and PlaylistPlanner is not used. The only behaviour is SpotifyPlay's holding line, and only for phrases MusicRequest parses: "make me a gym playlist" does not parse. | assist/AssistSettings.kt:27; playlist/MusicRequest.kt:20; tools/Wave2Tools.kt:44 | Accept `make (me )?(a )?<vibe> playlist` in MusicRequest (and in `phonereply._MUSIC_PLAYLIST`). Wire the switch. The bank now uses "make me a playlist for the gym". |
| cg100-c | remind me at 5 to stretch | Not an app bug: the goal (COMMAND_GOALS.md:875-876, "no tool call") conflicted with the app ("remind" picks TIME_MATH, and alarm.set runs). The architect decided the app is right, and the bank now expects alarm.set with label "stretch" (hour 5 or 17). | tools/ToolRunner.kt:199; tools/Tool.kt:38 | Amend COMMAND_GOALS.md:876. "at 5" becomes 17:00 without asking: an option is to ask am or pm. |

## Found by the port (not in the trace; verify before changing the app)

The commands batch computes these at run time (row field `unreachable`). The expected call cannot come out of the
phrase's path, because no rule matches and no tool group keyword matches (chat path: no JSON tool), or the group
picked does not have the tool and the chat after its "none" reads no JSON tool. A fixed chat CMD (`spotify.*`,
`movie.*`) is never unreachable from a tool step: a "none" there goes to the chat, which can give it.

| Case | Phrase | Path | Why | Suggested change |
|---|---|---|---|---|
| cg13-b | msg testy that dinner's at seven | chat | The rule and the PEOPLE keywords have `message\|text\|sms` but not `msg`. | Add `msg` to ToolRules.kt:126 and Tool.kt:42. |
| cg14-b | read me my notifs | chat | `notifications?` misses "notifs". | Add `notifs?` to ToolRules.kt:127 and Tool.kt:42. |
| cg25-b | wake me up at six thirty | chat | The alarm rule needs digits. No TIME_MATH keyword matches ("wake" is not one). | Number words in the alarm rule (ToolRules.kt:47), or `wake` in TIME_MATH (Tool.kt:38). |
| cg26-b | lemme see my alarms | chat | `\balarm\b` does not match "alarms", and "lemme see" misses the rule. | `alarms?` in Tool.kt:38. Add `(lemme see\|let me see)` to ToolRules.kt:51. |
| cg35-b | what do i got tomorrow | chat | The rule has "what do i have" only. There is no keyword. | `what do i (have\|got)` in ToolRules.kt:121. |
| cg58-b | is it gonna rain tmrw in seattle | chat | The rule has "is it going to rain tomorrow" only. "rain" is not a keyword. | `(going to\|gonna) rain (tomorrow\|tmrw)` in ToolRules.kt:117, and `rain` in INFO (Tool.kt:41). |
| cg64-b | whats 70 f in c | chat | The convert rule has no "what's" lead. `what'?s \d` needs a word boundary after one digit, so "whats 70" fails. | Optional `what'?s \|what is ` lead in ToolRules.kt:57. |
| cg78-b | what does my latest pic say | chat | The rule and the keywords have photo, picture and screenshot, but not "pic". | `pic` in ToolRules.kt:149 and Tool.kt:44. |
| (none) | Open moonfin and play Grand Budapest Hotel | rule (app.open) | The phone sends it to the laptop (ToolRunner.kt:89), but the laptop's `media.parse` has no "open moonfin and play X" form. The answer is 400, and the phone then runs app.open "moonfin and play …". | Add an `open (moonfin\|jellyfin) and (play\|watch) (.+)` form to media.py. |
