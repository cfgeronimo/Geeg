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

## Q4_0 and Gemma 4 E2B, measured 2026-12-15 (afternoon)

Same N30, Thermal Status 0, 2 threads, llama.cpp b13298 built with the app's flags
(armv8.2-a+dotprod+fp16). Speed from llama-bench (`-p 128 -n 64 -r 3`); quality from
`tools/phone-eval` with llama-server (`-c 4096 -t 2 -np 1 -cram 0 --jinja`, thinking off), one run
per model. Files from mradermacher's imatrix repos, checksums matched.

| Model file | Size | Read tok/s | Write tok/s | Command first word (median) | Peak RSS | Commands | Instructions | Reasoning | Multi-step | Memory |
|---|---|---|---|---|---|---|---|---|---|---|
| Qwen3.5 4B Q4_K_M (before) | 2.71 GB | 13.2 | 4.2 | 1.5 s | ~3.7 GB | 18/20 | 7/10 | 5/10 | 3/5 | 3/3 |
| Qwen3.5 4B i1-Q4_0 | 2.55 GB | 16.3 | 4.6 | 1.4 s | 3.2 GB | 19/20 | 6/10 | 6/10 | 3/5 | 3/3 |
| **Gemma 4 E2B i1-Q4_0** | 3.36 GB | **50.5** | **7.6** | **0.4 s** | 3.0 GB | **19/20** | **10/10** | 4/10 | **5/5** | 3/3 |

Same Gemma file with Geeg's "Smart conversation" prompt (`--persona`, the exact text from
`PersonaExportTest`): commands 19/20, instructions 8/10, reasoning **2/10**, multi-step 5/5,
memory 3/3, first word 0.5 s. With the persona the model answers "number only" questions with a
bare wrong number more often; maths stays with the calculator tool.

**Decision:** Gemma 4 E2B Q4_0 is Geeg's phone model (`PhoneModel.DEFAULT`, selected in Settings on
the N30). Each model now prefers its Q4_0 file and falls back to the Q4_K_M file, which stays on the
phone until cfg has tried the new one.

Found while switching: llama.cpp b13298's built-in templates don't know Gemma 4's `<|turn>` format,
so the app fell back to ChatML and Gemma wrote its plan and a `</think>` into the chat. The native
formatter now renders Gemma 4's own format with thinking off (llama-server's evals were not
affected: they use the model's own Jinja template).
