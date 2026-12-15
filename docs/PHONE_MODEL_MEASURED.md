# Phone model, measured on the N30 (Dec 15, 2026)

Companion to `docs/PHONE_MODEL.md` (published numbers). Model: Huihui-Qwen3.5-4B-abliterated Q4_K_M,
cfg's own file, read in place on the OnePlus N30 (Snapdragon 695), non-thinking mode, Qwen's
non-thinking settings. Suite: `tools/phone-eval/` (fixed checks); raw results in `tools/phone-eval/results/`.

## Speed

| Setting | Reads (prompt) | Writes (answer) |
|---|---|---|
| 2 threads, the two fast cores (now the app's setting) | 10–14 tokens/s | 4.1–4.3 tokens/s (about 3.5 words/s) |
| 4 threads (the app's old setting) | about half of that | about half of that |

- First word of a short command reply: **about 1.5 s** once the system prompt is cached.
- Reading a 180-token system prompt cold takes **about 13 s**, so the app loads the model and reads
  its prompt when a call starts, and reuses it every turn (phase 12 fixes).
- A 120-word answer takes about 40 s to write. Replies must stay short.
- Model memory: 3.6–4.0 GB resident; 1.7–2.1 GB left free on the phone. Thermal status stayed 0
  with 2 threads.
- Do not lock the model in memory (mlock): Android froze and restarted its system UI once.

## Quality, measured vs published

| Area | Measured on the N30 | Published (base Qwen3.5-4B, mostly thinking on) |
|---|---|---|
| Picking Geeg's command | **18/20** | BFCL-V4 50.3 / TAU2 79.9 (tool calling) |
| Following instructions | **7/10** | IFEval 89.8, IFBench 59.2 |
| Arithmetic and reasoning, thinking off | **5/10** | GPQA 76.2 (thinking on) |
| Multi-step tasks | **3/5** | DeepPlanning 17.6 |
| Memory recall in context (3 facts after 4 turns) | **3/3** | — |
| Multi-turn conversation (recall after 5 turns) | **pass** | MultiChallenge 49.0 |

Misses worth knowing:
- Commands: "put on Blinding Lights" went to the TV instead of Spotify; "keep playing the film"
  started a new film instead of resuming. Both now have examples in the prompt.
- Instructions: exact word counts, "no letter e" and "capital letters only" slip.
- Reasoning with thinking off: two-step arithmetic and time maths are unreliable (5/10), e.g. a
  train time and a UTC conversion. Geeg's code does maths (calculator tool) and time zones
  (Pokémon GO briefing) itself, and thinking mode is kept for harder questions only.

## Verdict

Good enough as Geeg's only brain for chat, command picking and remembering the conversation, at
about 3.5 words a second. Not to be trusted for arithmetic or exact formats without code checking
it. Next tuning steps: a smaller or faster quantisation (Q4_0 with ARM repacking), and Gemma 4 E2B
for comparison (a model swap on the phone is cfg's call).
