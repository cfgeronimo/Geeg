# Geeg's mind: base knowledge, growing personality, organised memory, cfg's voice

cfg asked for this on 2026-12-15 at 20:33Z. It is written down before any building starts, so it
can be checked against the roadmap. Everything stays on the phone and local, and uses open-source
parts only. It builds on `app.geeg.mind` (projects and memory, already installed). Each part gets
its own Settings switch, off by default. No result counts as done until it is measured on the N30.

## M1 Base knowledge: how to talk and how to work through a task
- A short "playbook" lives in `assets/mind/playbook.md`, at most about 400 tokens. The N30 reads
  about 13 tokens a second, so it has to stay small. It covers:
  - telling a question from an idea, a request or a correction;
  - planning a task as goal, then steps, then a check, then reporting back;
  - when to ask and when to assume something;
  - how to say "I don't know".
- Extra playbook sections cover workflows: planning a project, debugging something, buying
  something, writing a message, researching. Only the one that fits the request is added, chosen by
  keywords. The others stay out of the prompt.
- Test: the existing phone eval, with a new "reasoning and multi-step" set. Pass means it beats
  today's 5/10 reasoning and 3/5 multi-step without breaking the 18/20 command score.

## M2 A base personality that grows over time
- The base personality is the current Persona: warm, direct, light humour, names cfg/los.
- A trait file `mind_traits` is kept in SQLite. It holds about 10 traits, each with a weight from 0
  to 1. Examples: brevity, humour, how often to ask follow-ups, formality, and favourite topics.
- The traits change only from clear signals. Examples: cfg says "shorter", "that was funny", or
  "stop asking", or cfg cuts Geeg off often (barge-ins). Each trait moves at most ±0.1 a day and
  has limits it can't go past. Every change is logged, and "reset your personality" undoes it.
- The traits turn into one line of the context message, for example "Keep it very short; humour
  welcome". The cached prompt start stays the same.
- Tests: JVM tests for the update rules and the limits, plus "what have you learned about me?"
  reading the log back.

## M3 Memory sorted into categories
- One SQLite database, `geeg_memory.db`, holds all memory. The existing notes and projects move in,
  and old rows are copied, never deleted. The categories are:
  - fact (about cfg)
  - preference
  - person
  - project, task and decision (already built)
  - script (Termux scripts and routines, stored with their text)
  - doc (how-tos and saved answers)
  - event
- The category is set by rules first ("remember that …" is a fact; "save this script" is a script).
  The model labels a new item only when the rules don't decide, and only off the critical path.
- Search uses SQLite FTS5 keywords, and the results are ranked by category, how recent the item is,
  and how often it was used. Search by meaning (on-device embeddings) is a later option, added only
  if it can be measured to fit in memory beside the 4B model.
- Voice and chat commands: "what do you know about me", "show my scripts", "forget …" (this asks
  first), and "save this as a doc".
- Tests: storing and finding items in each category, the migration keeping every old row, and a
  confirm for every delete.

## M4 Tools for a better feel in conversation
- Each turn reads a few cheap signals, run by code and not the model:
  - time of day;
  - the last topic;
  - whether cfg sounds rushed (short turns, many barge-ins);
  - whether cfg is in the call or the chat;
  - open tasks.
  These give one line of context.
- Follow-up memory: when Geeg asks a question, it remembers it, so "yes" or "the second one" in the
  next turn is read correctly.
- Small talk is kept. Geeg remembers what cfg mentioned ("I'm tired", "I've got the gym later") for
  the day and may bring it up once.
- Tests: the context line for set inputs, and that a follow-up is read correctly.

## M5 Understanding cfg's voice
Ordered cheapest first. Each step is measured as word error rate (WER) on cfg's own test recordings
before the next one starts.
1. **Personal word fixes.** These extend `CallWords.fixName`. A list of corrections is learned when
   cfg corrects Geeg ("I said Jellyfin, not jelly fin"). Runs on the phone and is instant.
2. **Voice sample screen.** cfg reads about 100 prompted sentences, about 10 minutes in total. The
   sentences come from Geeg's own commands and from the CC0 sentences of Mozilla Common Voice. The
   recordings are stored on the phone. 20 of them are kept apart to measure WER.
3. **Fine-tune on the laptop.** Moonshine base is fine-tuned on cfg's samples, plus open data with a
   similar accent if needed (Common Voice). This uses Moonshine's published customisation and
   fine-tuning path and the GTX 1660 Ti (6 GB). The result is exported to ONNX int8 for sherpa-onnx.
   Before this step, check that the fine-tune scripts fit in 6 GB and that sherpa loads the export.
4. **Hotword lists**, for "Geeg" and the names of cfg's apps and people. In sherpa-onnx these work
   only with transducer models, so this applies only if a Zipformer is used again. Not with
   Moonshine.
- Rule: keep the new model only if its WER on the 20 held-back samples is lower and its speed per
  second of audio stays at or under 0.1 s on the N30. Otherwise go back to the old one.

## Where this sits in the roadmap and what it waits on
- This comes after the phase 12 conversational call (installed Dec 15) and before the worker-phone
  swarm (PR 5). It does not overlap with phase 14 (notifications) or the "Safe and measurable"
  milestone. M3 is that milestone's "one local memory database", so the two are built as one.
- Build order: M3, then M1, then M4, then M2, then M5 step 1 and the step 2 screen, then M5 step 3
  (needs cfg's time to record samples).
- Not included: cloud models, sending anything off the phone, and training the language model itself.
  The 4B model isn't retrained. It is steered by the playbook and memory.
