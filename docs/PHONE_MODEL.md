# How capable is Geeg's phone model? (research of 2026-12-15)

Model: **Huihui-Qwen3.5-4B-abliterated**, Q4_K_M GGUF (~2.7 GB), on the OnePlus N30 (Snapdragon 695,
8 GB RAM). From public data only. The phone is being speed-tested in another thread, so the speeds
here are *estimates* until those measurements land.

## Answer in two sentences

It is good enough to be Geeg's only brain on the phone for everyday chat, short answers, picking the
right fixed command and following clear instructions, as long as Geeg's own code (rules, confirmations,
search gate, shortcuts) does the deciding. It is weak at long multi-step phone control, deep reasoning
and recent facts, and on the N30 it is slow (a few words a second), so replies must stay short and
thinking mode stays off.

## What the numbers say (base Qwen3.5-4B, Qwen's own model card)

| Area | Benchmark | Score | What it means for Geeg |
|---|---|---|---|
| Knowledge | MMLU-Pro / MMLU-Redux | 79.1 / 88.8 | Strong for a 4B; general questions are fine, but it can still be wrong on detail |
| Hard reasoning | GPQA Diamond | 76.2 | Measured with thinking on, which is too slow on the N30 |
| Following instructions | IFEval / IFBench | 89.8 / 59.2 | Simple format rules ("one CMD line") hold well; stacked or unusual rules slip |
| Multi-turn chat | MultiChallenge | 49.0 | Loses track in long or tricky conversations, so keep the context short and let code carry memory |
| Tool calling | BFCL-V4 / TAU2-Bench | 50.3 / 79.9 | Fine at picking one tool from a short list; shaky on complex calls |
| Planning | DeepPlanning / VITA-Bench | 17.6 / 22.0 | Weak at long plans, so code does the planning |
| Phone use | AndroidWorld | 58.6 | Gets just over half of multi-step phone tasks right, which is not reliable enough to act alone |
| Coding | LiveCodeBench v6 | 55.8 | Small scripts are OK; real app code belongs to bigger models |
| Long context | 262k native; LongBench v2 50.0 | | It accepts long input, but the phone can't process it fast |

Source: [Qwen/Qwen3.5-4B](https://huggingface.co/Qwen/Qwen3.5-4B). These scores are mostly in
thinking mode at full precision. Q4 quantisation and non-thinking mode both cost a little.

## What abliteration changes

- Huihui's card says it is Qwen3.5-4B, uncensored by fine-tuning with TRL on a **non-thinking**
  dataset, text only. The vision part and the MTP (speed-up) weights were dropped. It publishes no benchmarks.
  [Model card](https://huggingface.co/huihui-ai/Huihui-Qwen3.5-4B-abliterated)
- A 2025 comparison of abliteration tools on 7–14B models found **small losses**: MMLU usually under
  0.5 points, and maths (GSM8K) 0–5 points. The worst single case lost 19 points.
  [arXiv 2512.13655](https://arxiv.org/html/2512.13655v2). Expect the Huihui 4B to be a little below the
  table above, mainly on maths and careful reasoning. This is *unmeasured*.
- It will not refuse, so Geeg's own confirmations (tier C) are the only brake on risky actions. That
  is already the design.

## Speed on the N30 (*estimates*)

- A Qwen3-4B Q4_K_M on a much faster Galaxy S24 (Snapdragon 8 Gen 3) ran at about **4 tokens/s** in an
  agent loop with long prompts, at 67–120 s per step, and in the background it dropped to 0.2 tokens/s.
  ([RunAnywhere assessment](https://runanywhereai.github.io/runanywhere-sdks/Playground/android-use-agent/ASSESSMENT.html)).
  The same test passed only 2 of 5 phone-control tasks.
- The Snapdragon 695 is slower, so expect roughly **3–8 tokens/s writing** with a short prompt, and
  several seconds to read a long prompt. A 1–2 sentence reply takes about 2–5 s. Thinking mode would
  add tens of seconds, so it stays off.
- Keep Geeg in the foreground (or a foreground service) while it thinks, because background throttling is severe.

## What it can realistically do as the only brain

| Job | Verdict | How Geeg makes it work |
|---|---|---|
| Everyday chat, quick facts | **Yes** | Short replies (`SpokenReply`) and a short context |
| Picking a fixed command (`CMD …`) | **Yes** | Rule table first, model second, `CommandParser` checks |
| Music queue/playlist ideas | **Yes** | The model suggests songs, `PlaylistPlanner` decides |
| Follow-ups, remembering cfg | **Partly** | Code keeps the memory (`QueryRewriter`, `LearningLog`, phone SQLite). Pass in only the few relevant lines |
| Recent facts, news, prices | **No, alone** | `SearchGate` sends these to the web (phase 11) |
| Multi-step phone control | **No, alone** | Fixed actions and learned shortcuts, never free-form tapping |
| Planning, long research, real coding | **Weak** | Short phone version now; laptop later (when cfg expands) |
| Risky actions | **Never alone** | Tier C confirmation in code, whatever the model says |

## Settings to use

- Non-thinking mode (the chat template's `enable_thinking: false`), temperature 0.7, top_p 0.8,
  top_k 20, presence penalty 1.5 (Qwen's non-thinking settings). Use temperature ~0.3 for `CMD` lines.
- Context 4–8k tokens on the phone, not 262k. The prompt cache keeps the fixed system prompt warm.
- Grammar-constrained output (llama.cpp GBNF) for commands and the song-list JSON, so a small model
  can't break the format.

## To check on the N30 (other thread's speed tests)

Tokens/s writing and reading, time to the first word for a 1-sentence reply, memory with the speech
models loaded, and warmth over a 10-minute call.
