# Tools for the phone model (research of 2026-12-15, no build yet)

For the on-phone Huihui Qwen3.5 4B (Q4_K_M) on the rooted N30, phone only, as cfg asked: as many
tools as possible, with thinking mode on. Speeds and costs marked *estimate* need checking on the N30.

## The answer in two sentences

The 4B can use about 20 tools well if it only **sees 5–8 at a time**: Geeg picks the likely tools
from the request first, then the model fills in the details through a strict format. Thinking mode
always on would turn a 2–5 s reply into roughly 30–90 s on the N30, so the recommendation is
**thinking on a budget**: off for tool calls and quick chat, on (capped at about 256–512 thinking
tokens) only for questions that need reasoning.

## How a small model handles many tools

- **Accuracy drops as the tool list grows.** Small models start picking the wrong tool, or making up
  arguments, once they see more than about 10 tools. Showing only the few relevant ones (tool
  retrieval) brings most of the accuracy back.
  ([Comet: small models, big tool catalogs](https://www.comet.com/site/blog/small-models-big-tool-catalogs/),
  [How many tools should an agent see?](https://arxiv.org/pdf/2605.24660),
  [Dynamic tool retrieval](https://arxiv.org/html/2512.17052v2))
- **Qwen3.5-4B's own scores:** BFCL-V4 50.3 and TAU2-Bench 79.9 ([model card](https://huggingface.co/Qwen/Qwen3.5-4B)).
  It is good at choosing one tool from a short list, and weaker at long chains of calls.
- **Every tool description costs prompt time.** One tool takes about 60–120 tokens. At N30 prompt
  reading speeds (*estimate* 30–80 tokens/s), 20 tools add about 2k tokens, or 25–60 s the first time.
  The prompt cache saves this only when the tool list stays the same. That's another reason to show a
  small, stable set per group.
- **Design used by every tool below:**
  1. A fast rule table catches the obvious requests without the model ("timer 5 minutes", "wifi off").
  2. Otherwise a tiny router (keywords now, a small embedding model later) picks a **tool group**.
  3. The model sees only that group's tools and writes one call, forced to valid JSON by a llama.cpp
     grammar, so a 4B can't break the format.
  4. Code checks the arguments, runs the tool, and applies tier C confirmations (`RiskyAction`).
  5. The model turns the result into 1–2 spoken sentences (`SpokenReply`).

## Thinking mode: what "always on" costs

- Thinking writes hidden reasoning before the answer. For small models that is often **200–1,500
  tokens**, even for easy questions (the "overthinking" problem:
  [OptimalThinkingBench](https://arxiv.org/pdf/2508.13141)).
- At *estimated* 3–8 tokens/s on the N30, that adds **about 30 s to several minutes** before the
  first word, and drains the battery fast. It's far too slow for a live call (phase 12).
- Huihui's version was fine-tuned on **non-thinking** data ([card](https://huggingface.co/huihui-ai/Huihui-Qwen3.5-4B-abliterated)),
  so its thinking may be weaker than the base model's. That's *unmeasured*.
- **Recommendation: a thinking budget.** Qwen3 introduced the idea of capping thinking tokens
  ([Qwen3 report](https://arxiv.org/html/2505.09388v1)); Geeg can stop the thinking block at a cap and
  then make the model answer.
  - Off: tool calls, commands, chat, calls (phase 12).
  - On, 256 tokens (~40–80 s *estimate*): maths, "why/how" questions, comparisons.
  - On, 512+: only when cfg says "think hard about…", with a spoken "thinking, give me a minute".
  - A Settings switch "Always think" is still offered for cfg, with the cost shown beside it.

## The tools

Reliability is for a 4B that sees only its group's tools through a JSON grammar. Offline means it
works with no internet. Cost is extra memory and time beyond the model itself.

| # | Tool | What it does | Reliability for a 4B | Speed / memory | Offline | Notes |
|---|---|---|---|---|---|---|
| 1 | **Time & date** | now, day, time zones, "days until" | Very high (rule table) | Instant, none | Yes | Put the date in every prompt too |
| 2 | **Calculator / units** | maths, unit and currency conversion | High (model writes the expression, code computes) | Instant | Yes (currency needs online rates, cached daily) | Never trust a 4B's own arithmetic |
| 3 | **Timers, alarms, reminders** | Android `AlarmClock` intents, WorkManager | Very high | Instant | Yes | "Delete all alarms" is tier B |
| 4 | **Open / close apps** | launch intents; close by root (`am force-stop`) | High with a fuzzy app-name match | Instant | Yes | **RegiBot**: if it's an app on the N30, open it by name. If it's a laptop program, it waits for the laptop |
| 5 | **Device controls** | Wi-Fi, Bluetooth, brightness, volume, torch, DND, airplane, battery | Very high (rule table) | Instant | Yes | Root for Wi-Fi/airplane; fixed commands only |
| 6 | **Music (Spotify)** | play, pause, skip, queue, playlist | High for play/skip; queue/playlist uses `PlaylistPlanner` | Play is instant; Web API calls need the net | Controls yes, search no | Account link needs cfg's yes |
| 7 | **Media controls** | play/pause/next for any app | Very high | Instant | Yes | `MediaSessionManager` via the notification listener |
| 8 | **Web search** | DuckDuckGo HTML results, top 2–3 pages read | Medium (query writing is fine; `SearchGate` decides when) | 2–6 s plus reading, ~1 MB data | No | Answers name their sources |
| 9 | **Weather** | Open-Meteo (free, no key) | Very high | ~1 s, cached 30 min | No (last cached forecast offline) | Location from the phone |
| 10 | **Notes & memory** | save/find notes and facts in phone SQLite (FTS5) | High for save; medium for "find" (code ranks results) | ms; a few MB | Yes | Phase B memory; `LearningLog` lessons go here too |
| 11 | **Calendar** | read/add events (Android CalendarProvider) | High for read; adding is tier B | Instant | Yes (syncs later) | No Google sign-in needed on the phone |
| 12 | **Contacts, calls, texts** | find contact, call, SMS | High pick; **always tier C** | Instant | Calls/SMS need signal | Read-back and a clear yes |
| 13 | **Notifications** | read out, dismiss, reply | High for reading; replies tier C | Instant | Yes | Notification listener, enabled by root |
| 14 | **Files** | find, open, share, rename in allowed folders | Medium (paths are easy to get wrong, so code resolves them) | Fast | Yes | Deletes tier C; never outside allowed folders |
| 15 | **Camera / photo understanding** | take a photo, describe it, read text in it | OCR: high (ML Kit, on-device). Describing: needs a vision model | OCR <1 s, ~20 MB | Yes | Huihui dropped Qwen's vision part, so describing photos needs a separate small vision model (+1–2 GB, slow); OCR is the cheap win |
| 16 | **Screen reading** | "what's on my screen", read an app's text | Medium | AccessibilityService text dump, instant | Yes | Text, not pixels; cfg enables it once. Acting on screens stays fixed shortcuts (AndroidWorld 58.6 isn't reliable enough) |
| 17 | **Clipboard** | read/write | Very high | Instant | Yes | Read only when asked |
| 18 | **Location & maps** | where am I, directions (opens Maps) | High | GPS a few s | Partly | Directions open Google Maps |
| 19 | **Small scripts (Termux)** | run saved scripts; new ones shown and approved once | Medium for writing; high for running saved ones | Varies | Yes | Termux install needs cfg's yes |
| 20 | **Phone status** | battery, storage, data use, signal | Very high | Instant | Yes | Feeds `TaskPlacement` low-battery rule |
| 21 | **Translate** | phrases | Medium-high (201 languages, small model) | 1–5 s | Yes | ML Kit on-device translation is a faster fallback |
| 22 | **Shortcuts & routines** | "goodnight" = DND + alarm + lights off | High (learned shortcuts) | Instant | Yes | From `LearningLog`; never skip tier C |

Later, laptop or internet only: Gmail (phase 8), HomeHub/Jellyfin, Claude Code, long research.
Those wait for cfg to expand to the laptop.

## Recommended list

**First wave (offline, rule-table-friendly, near-certain to work):** 1 time, 2 calculator, 3 timers
and alarms, 4 open apps (RegiBot included), 5 device controls, 7 media controls, 17 clipboard, 20
phone status, 22 routines.

**Second wave (need the net, or a confirmation):** 6 Spotify, 8 web search, 9 weather, 11 calendar,
12 calls and texts (tier C), 13 notifications, 10 notes and memory.

**Third wave (heavier, or less reliable on a 4B):** 14 files, 15 camera OCR (and a vision model
only if cfg wants photo descriptions), 16 screen reading, 18 maps, 19 Termux, 21 translate.

**Tool groups the model sees (at most ~8 tools each):** *time & maths* (1, 2, 3), *phone* (4, 5, 17,
20, 22), *media* (6, 7), *info* (8, 9, 21, 18), *people* (11, 12, 13), *memory & files* (10, 14, 15, 16, 19).

**Thinking:** budgeted as above, not always on. cfg can still switch "Always think" on in Settings.

Each tool gets its full write-up in COMMANDS.md (the seven parts) before it is built.

## Decided by cfg (2026-12-15): when thinking is on

"Only for harder questions. And when researching." Thinking is **off** for commands, tool calls,
chat and calls, and **on** for harder questions and for research (web search plus reading). This
replaces the "Always think" switch idea above. The budgets above still cap how long it thinks.

## Build status (2026-12-15)

All 22 tool kinds are built in `app.geeg.tools`, as 38 tool actions behind one Settings switch,
**Phone tools**, which is off by default. They run phone-only.

- **Wave 1:** time, days until, calculator, unit conversion, timers, alarms, open and close apps,
  Wi-Fi, Bluetooth, flashlight, Do Not Disturb, airplane mode, brightness, volume, media keys,
  what's playing, clipboard, battery, storage, network, routines ("goodnight", "good morning").
- **Wave 2:** Spotify play (app intent; queue and playlist wait for the Spotify link), web search
  (DuckDuckGo, cached), weather (Open-Meteo, cached 30 min), calendar read and add, calls and texts
  (**always confirm**, never guess between two contacts), notifications read, reply (confirm) and
  clear, notes (SQLite on the phone; forget asks first).
- **Wave 3:** find and open files, reading text in the newest photo or screenshot (ML Kit,
  on-device), reading the screen (accessibility service, read only), directions, "where am I",
  saved Termux scripts by name only, and offline translation by the phone model.
- **How a request runs:** a pending yes or no is answered first. Then the rule table handles most
  everyday phrases with no model. If nothing matches, the phone model sees one group's tools and
  writes a JSON call that code checks. Tier C asks first. Anything that isn't a tool goes to the
  chat model.
- **Root is used only through fixed commands** (`RootShell`): to grant Geeg's own permissions, run
  `svc`, `cmd`, `appops` and `settings` for toggles, and enable the notification listener and the
  screen reader. Nothing built from speech or the model reaches the shell.
- **Not yet:** the llama.cpp JSON grammar (the reply is parsed and checked instead), and the
  thinking budget, because the phone engine has no thinking switch yet and the Huihui model was
  tuned for non-thinking. Photo descriptions (no vision model) and the Spotify account link (needs
  cfg's yes) also wait.
