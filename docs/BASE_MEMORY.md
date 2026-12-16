# Geeg's base memory (starter pack v1, 2026-12-15)

cfg asked on 2026-12-15 at 20:44Z for "base memory … for growth and learning new things", organised into its memory and drawn from open sources. The pack is in `app/src/live/assets/mind/seed_v1.tsv` (packed into the live builds only, never the farm build). It is loaded once into `geeg_memory.db` and marked `seed`. Seed items rank like everything else, and cfg can forget any of them by voice.

| Group | Category | What it gives Geeg |
|---|---|---|
| Who Geeg is | `self` (new) | What it is, what it can do, its limits and its rules. Answers "who are you" and "what can you do". |
| About cfg | fact, preference | Names, time zone, media setup and taste in answers, taken from what cfg has told us. The top items are always given to the model as core memory (the Letta/MemGPT core-memory idea). |
| How to learn and think | doc | Short how-tos for learning, checking sources, review, explaining, tasks, fixing, deciding, planning, estimating, writing, asking and honesty. They're found by keyword when a request fits. |

Where the know-how comes from. These are public, well-known methods, rewritten in our own words, with no copied text:
- **Memory design:** Generative Agents (memory stream, reflection): https://arxiv.org/pdf/2304.03442v2. Letta/MemGPT (core memory plus archive): https://github.com/ifuryst/letta
- **How to learn:** the Feynman technique (explain simply), spaced repetition / the Leitner system (review after a day, a week, a month), and source checks such as lateral reading and the CRAAP test (who, how recent, a second source, purpose).
- **Commonsense if-then knowledge for later:** ATOMIC 2020 (https://github.com/allenai/comet-atomic-2020/, https://arxiv.org/abs/2010.05953v2) and ConceptNet. Both are too big for the phone as they are. They are only useful as a lookup if a small subset turns out to help in the eval.

Next, for learning new facts offline (not built yet):
- **Kiwix ZIM:** Simple English Wikipedia, read on the phone (https://github.com/kiwix/kiwix-android). A "look it up" tool would search the ZIM and save the useful parts as `doc` items. Before building it, check the ZIM size against the N30's free storage, and check that libkiwix's Android bindings work next to llama.cpp.
- **Nightly reflection:** turn the day's notes into 1 to 3 lasting facts (Generative Agents).

Rules: no cloud, nothing leaves the phone, and old notes are never deleted. Seed items can be replaced in a v2 pack, which needs a database version bump.

## v2 additions (2026-12-15, cfg picked "A now, B to D after")
seed_v2.tsv adds 7 DOC items: checking an answer (Chain-of-Verification), stepping back (step-back
prompting), solving with numbers (Plan-and-Solve), researching, Fermi estimates, the goal behind the
ask, when to suggest (Proactive Agent). The playbook gains "Numbers", "Why/how" and "Research"
sections; the persona gains one line (check facts once, at most one suggestion). Loaded at
geeg_memory.db v3. Kept only if the phone eval holds. Next: B lessons learned (with nightly reflection),
C "remind me when…" triggers, D reusable workflows in LearningLog. Research: BASE_MEMORY_RESEARCH_thinking.md
in project files.

## B — lessons learned (2026-12-15)
New category `lesson`. With "Projects and memory" on, code writes a one-line lesson when cfg corrects
Geeg ("no, I said …", "that's wrong", "actually …") or a tool fails for a request. Lessons are found by
keyword like any memory. Once a day (first message of the day) a code-only reflection merges identical
lessons and drops unused lessons older than 30 days; cfg's own items are never touched. A model-written
summary ("turn the day into lasting facts") is left for later, off the critical path.

## C — "remind me when …" (2026-12-15)
"Remind me to X when I get home" / "next time we talk, remind me to X" become `plan` items. They are
brought up once: "home" = the phone is on Wi-Fi at cfg's next message; "next time we talk" = the next
message at least 2 min later. With Smart conversation the model says it first; on code answers it is
appended. No background trigger yet (a Wi-Fi-connect notification is a later option). "show my plans".

## D — reusable workflows (2026-12-15)
"Save that as a routine called movie night" turns the tools that worked in the last 10 minutes (up to
6) into cfg's own routine, kept in files/routines.tsv; "run my movie night routine" replays it through
the same safety gate (tier C steps still ask). Built on the existing Routines tool rather than PR 2's
LearningLog, which is not wired into the app; no second store.
