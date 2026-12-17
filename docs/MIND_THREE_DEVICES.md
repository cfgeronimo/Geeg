# Geeg's mind across the N30, the laptop and the swarm
Draft of Dec 15, 9:20 PM Pacific, for cfg to look over. **cfg approved it on Dec 15 at 9:17 PM ("Approve and build it"). A new voice model still needs
cfg's yes.** It replaces the build prompt in GEEG_END_GOAL_AND_BUILD_PROMPT.md part 3 and builds on
MIND_SPEC.md.

## In short
There's one mind in three places. The **N30 is the master**: it holds the memory, the personality,
your voice samples and every approval. The **laptop is the thinker**: it keeps a synced copy of the
memory, does the deep nightly reflection and trains your voice model, then hands the results back to
the N30 to accept. The **worker phones are the hands**: they get only the bit of context a job
needs, they never hold anything personal, and they forget it when the job ends. Geeg sounds and
behaves the same whether the N30, the 9B or Opus is answering.

## What already exists (on the N30, Dec 15)
- Built: M3 sorted memory, a M1 base playbook and M4 conversation cues (c744c1b), plus the seed
  memory, nightly code-only reflection, lessons, "remind me when" and saved routines.
- Not built: M2 personality that grows, M5 voice training, and anything shared with the laptop or
  the workers.

## Each part: where it runs, and how it's shared
| Part | N30 (master) | Laptop (thinker) | Worker phones (hands) |
|---|---|---|---|
| **M3 Memory** | geeg_memory.db is the one true copy. Every add, edit and "forget" happens here first. | A read copy, synced over USB or Wi-Fi: changes go out within a minute, and a "forget" deletes it there too. Builds a search-by-meaning index for its copy. | No personal memory. A job gets a small context packet (only the items it needs), which is deleted when the job ends. Each phone keeps its own **work memory** (see below). |
| **M1 Know-how** (playbook) | One playbook file in the repo, trimmed to about 400 tokens for the 4B. | The same file in full, used by prompts.py in each model's profile (Opus, 9B, cloud). | Only the workflow section the job needs (coding, research, checking). |
| **M4 Cues** (time, call or chat, rushed, the question just asked, today's small talk) | Worked out here, because this is where you talk. | Sent as one line with every hand-off, so a laptop answer has the same tone and follows on correctly. | Not sent. Workers don't talk to you. |
| **M2 Personality** (about 10 traits with limits) | Traits stored here. Changes are applied here: at most ±0.1 a day, every change logged, and "reset your personality" undoes it. | Its nightly reflection (9B, local) reads the day's chats and suggests trait changes and lessons. Nothing changes until the N30 accepts the suggestion within the limits. The same trait line goes into laptop prompts. | Not sent. |
| **Reflection and lessons** | A fast code-only reflection runs here every night, even if the laptop is off. Lessons about you live only here. | The deeper reflection runs when the laptop is on, and results go back as suggestions. Lessons about routing and models ("the 9B is good at X") stay on the laptop's learner. | Scorecards and logs feed the laptop's learner, never the N30's memory. |
| **M5 Your voice** | Word fixes learned from your corrections, the voice-sample screen, and the samples (kept on the phone; copied to the laptop only for training, then deleted there). | The Moonshine fine-tune on the GTX 1660 Ti, plus the WER test on 20 held-back samples. | None. |
| **Approvals** | Sends, payments, deletes and model swaps are always asked here. | Never approves anything itself. It queues the request and the N30 asks. | Never. |

## Work memory on each worker phone (cfg, 9:26 PM: "so it is better for coding")
- **What it holds:** work knowledge only:
  - past fixes;
  - errors and how they were solved;
  - code patterns and snippets that worked;
  - notes on the projects the phone worked on;
  - its own scorecard lessons ("tests need --no-cache here").
  Never anything about cfg or other people.
- **How it's kept:** a small SQLite file on each phone (/data/geeg/work_memory.db, with keyword search,
  capped at about 5,000 items, oldest and least-used trimmed first). The phone's agent looks up its
  work memory before a coding job, and saves what worked after the tests pass.
- **How it's shared:** the laptop holds the combined copy (work_memory in swarm.db). After each job, the
  phone sends its new items to the laptop. When a job goes out, the laptop adds the top matching items
  from all phones to the packet, so one phone's fix helps the others.
- **Safety:** every item passes a personal-info filter (names, numbers, addresses, message text)
  before it is saved or synced. The "no personal items on workers" test covers work memory too.
  "Wipe work memory" clears a phone or all of them.

## Rules that hold the three together
- **One writer.** Only the N30 writes memory and personality. The laptop and the workers only suggest.
- **Least context.** Each device gets the smallest packet that does the job: workers get no
  personal items, and Opus and cloud models get only the items that turn needs (as today). Groq and
  other free cloud models get none.
- **Same voice everywhere.** Every model gets the same persona, trait line and cue line, through its
  own profile, so switching models doesn't change who Geeg is.
- **Works alone.** If the laptop is off, the N30 keeps its full mind and the sync catches up later.
- **Undoable.** Every sync, trait change and voice model has a log and an undo. A new voice model is
  a model swap, so it needs cfg's yes.

## Build order (fits GEEG_FINISH_PLAN.md as step 7)
1. Memory sync N30 ↔ laptop (this is also step 3, item 8).
2. Shared playbook and profiles: one file, trimmed per device.
3. The cue line in every hand-off packet.
4. M2 personality on the N30, with the laptop's reflection suggestions.
5. M5 voice: word fixes and the sample screen (needs about 10 minutes of cfg's time), then the
   laptop fine-tune, kept only if WER drops (and with cfg's yes for the swap).

## Done when
- The same question about you gets the same facts from the N30 alone, from the 9B and from Opus.
- Something forgotten on the phone is gone from the laptop within a minute.
- A worker's job packet holds no personal items (an automated test checks this).
- The personality line is identical on all routes, and changes stay within the limits and are logged.
- The phone eval doesn't drop: commands at least 18/20, reasoning above 5/10, multi-step above 3/5.
- A new voice model is kept only with a lower WER, a speed at or under 0.1 s per second of audio, and
  cfg's yes.
