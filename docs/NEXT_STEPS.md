# Geeg: what's next, step by step, with sources (rewritten Dec 15, 12:45 PM Pacific)

End goal (unchanged): you talk naturally to Geeg on the N30, which remembers you and runs entirely at
home. Big jobs go to the home swarm. The N30 always holds the memory and the approvals. The two tracks
meet at phase 22 (see GEEG_END_GOAL_AND_BUILD_PROMPT.md).

Every step runs local and open source, has its own Settings switch that starts off, has tests, and
is checked on the N30 before it counts as done.

## Research: what each part borrows
| Part | Open-source reference | What we take from it |
|---|---|---|
| Memory | [Letta / MemGPT](https://github.com/ifuryst/letta): memory blocks the agent edits itself. [Mem0 vs Letta](https://vectorize.io/articles/mem0-vs-letta). [Agent memory compared](https://forum.letta.com/t/agent-memory-letta-vs-mem0-vs-zep-vs-cognee/88) | A small "core memory" (about cfg, about Geeg) that always goes in the prompt, plus a searchable archive. Writes go through code. The model only suggests them. |
| Memory | [Generative Agents](https://arxiv.org/pdf/2304.03442v2): memory stream, retrieval scored on recency + importance + relevance, reflection | Search ranks results by recency, importance and keyword match. A nightly "reflection" turns the day's notes into 1–3 lasting facts. |
| Search by meaning | [EmbeddingGemma](https://developers.googleblog.com/en/introducing-embeddinggemma/) (on-device, small) and sqlite-vec; [NeonLib on Android](https://discuss.ai.google.dev/t/neonlib-on-device-android-document-retrieval-with-embeddinggemma-and-litert/197847) | Later step: only once memory beside the 4B model has been measured. Keywords (SQLite FTS) come first. |
| Personality | [Evolving Agents](https://arxiv.org/html/2404.02718v3): traits that change through experience; [agethos](https://pypi.org/project/agethos/): persona + reflection | Traits that change slowly and have limits, driven by reflection on clear signals, logged and resettable. |
| Your voice | [Moonshine customisation](https://moonshine-voice.readthedocs.io/en/latest/models/domain-customization/): `keyterms` / `keyterm_boost` (no training, streaming models only); LoRA retraining via `moonshine_voice.lora` (~2 h of audio + replay; ~15 min on a big GPU, fits a T4); ONNX export | Step 1: word fixes plus keyterms ("Geeg", Jellyfin, your people and apps). Step 2: Geeg collects your own call audio with its correct transcript, with your OK and kept on the phone, until there is about 1–2 h. Then a LoRA run on the laptop. The new model is kept only if it mishears you less. |
| Hearing paper | [DIY customised ASR for one speaker](https://arxiv.org/pdf/2611.11327) | Evidence that adapting to one person with a small amount of data works |

## Exact order, picking up now
1. **A1 Speed test (now, laptop + N30).** Run `tools/phone-eval` with the two Q4_0 files against
   the current Q4_K_M, at 2 threads, 3 runs each. Keep the winner, with your standing go-ahead
   covering the swap. Done means tokens/s for reading and writing, plus a command score of at
   least 18/20.
2. **A3 + M3 Memory database.**
   - `geeg_memory.db` with core memory (about cfg, about Geeg) and an archive sorted into fact,
     preference, person, script, doc, event and note. Each item has importance and use counts.
   - Old notes are copied in, never moved.
   - FTS keyword search, ranked as in Generative Agents.
   - A tool log, plus a time limit on every tool.
   - Done means JVM tests pass and "what do you know about me" works on the N30.
3. **M1 Playbook + M4 conversation cues.**
   - One base line on working through a task, plus one workflow section chosen by keywords.
   - Cues: time of day, call or chat, you being brief, the question Geeg just asked, today's small
     talk.
   - At most about 150 tokens added. The first system message stays the same.
   - Done means the phone eval beats reasoning 5/10 and multi-step 3/5, and commands stay at
     least 18/20.
4. **A3 diagnostics + faster tool calls.**
   - Measure where the 30 s goes and cut it below 8 s: a smaller tool prompt, grammar, the cached
     prefix.
   - Add a diagnostics screen.
5. **M2 Personality that grows.**
   - About 10 traits with limits, ±0.1 a day at most, changed only from clear signals and the
     nightly reflection.
   - Every change is logged. "Reset your personality" undoes it.
6. **M5a Your voice, part 1.**
   - Word fixes learned from your corrections.
   - Test whether the Moonshine streaming runtime with `keyterms` runs on the N30 and beats the
     current hearing. WER is measured on 20 recordings of you.
7. **A5 Notifications read out, with hands-free replies** (phase 14).
8. **Milestone N30 v1**: test guide, then everything checked on the phone.
9. **M5b Your voice, part 2.**
   - Collecting audio from calls needs your yes, and it stays on the phone.
   - At about 1–2 h, run the LoRA on the laptop. First check that it fits the 6 GB GTX 1660 Ti, and
     use Tiny or Base if it doesn't.
   - Export to ONNX and keep the new model only if WER drops.
10. **Swarm**: phases 17 → 18 → 19 → 20 → 21, then **phase 22, where Geeg and the swarm meet**,
    then 23.

Not done: retraining the 4B language model itself. It is steered by memory and the playbook.
Unknowns to check before building: whether the Moonshine streaming runtime runs on Android next to
llama.cpp; whether LoRA fits in 6 GB of VRAM; and the RAM EmbeddingGemma would need beside the 4B
model.
