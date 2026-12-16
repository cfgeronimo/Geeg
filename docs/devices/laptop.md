# Laptop: Acer Predator Helios 300 (hub)
Shared knowledge bank, device file (cfg, Dec 16, 14:36Z). The manager thread updates it after every
batch, from the laptop thread's reports, crash_trace.csv, heavy_log.csv and the token log.

## Current state (Dec 16, 14:40Z)
- 192.168.1.7. i7-9750H, GTX 1660 Ti 6 GB, 16 GB RAM, 180 W adapter. Storage is D:\Geeg.
- The Geeg Laptop app runs on :8770 (PR 6, 78015c8 live).
- L1 is the 9B (Qwen3.5 9B abliterated) on :8091, used only through the app's gate. Background
  answers are capped at 400 tokens, with thinking off, a 25 s cut and a 60 s rest.
- EmbeddingGemma runs on :8092. The Opus helm runs through `claude -p`. DeepSeek is opt-in only.
- There's no power cap (cfg 09:31Z). Merges stay short (cfg 12:17Z). Pictures are off.

## Tasking over time
- Dec 15: the swarm coordinator, then the laptop app installed as a service. L1 was added.
- Dec 16 early: the main hub (products, routing ladder, memory sync, media commands, reflection). Opus
  is the main brain while cfg's plan lasts.
- Dec 16, 06:05–10:12Z: 8 sudden power cuts. These led to the heavy.lock rule and the crash trace;
  then GPU-heavy work was linked to the cuts and the last one came during a USB copy. Pictures are off.
- Dec 16 from 09:37Z: test hub. It runs code checks only (the local judge was removed), the sandbox on
  :8779, the token log, phone threads and steering, and dead-lock recovery.
- Dec 16 before batch 2: memory tidy (superseded facts hidden, newest fact first) and the playbook
  path fix.

## Gains per task
"Knowledge" means pass rate and score. "Intuition" means the first-try pass rate (no retry, hand-off or
split) and how often it picked the right tool or route without help. One row per task kind. Each batch
adds its numbers to the right.

| Task kind | First measured | Latest | Knowledge trend | Intuition (first try) |
|---|---|---|---|---|
| steering | n/a | 6/6, Stop under 1 s (batch 1) | first measure | n/a |
| uptime during a batch | 8 cuts on Dec 16 | 26/26 checks, 0 restarts (batch 1) | up | n/a |
| 9B speed | 38 tok/s | 40.5 tok/s with --spec-default (not kept) | flat | n/a |
| research job | swarm 99 s, parts wrong; 9B 9 s, right | stalled on the lock in batch 1 (fixed) | not yet | not measured yet |
| memory search | 0.08 s | 0.016 s median | up | n/a |
| unit tests | 46 (Dec 15) | 346 green (e34a133) | up | n/a |

## Watch next
- Batch 2 laptop cases (routing 30, steering 8, research 5, first word 8), token totals, and no cuts.
