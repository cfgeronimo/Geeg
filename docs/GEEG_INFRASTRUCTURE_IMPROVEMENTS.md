# Geeg infrastructure improvements (2026-12-15)

Each item says what to change, which files, what it depends on, and the risk. Items are **additive**: they wrap or sit beside today's code and do not reverse cfg's decisions or touch work in progress. Findings referenced as C1, H2 … are in `GEEG_ARCHITECTURE_AUDIT.md`. Order and priority are in `GEEG_DEVELOPMENT_ROADMAP.md`.

Ground rules carried from `ROADMAP.md` and cfg:
- Phone-only, abliterated models only (Qwen3.5-4B Q4_K_M main, Gemma 4 E2B alternative). No cloud unless cfg asks by voice. No automatic model downloads.
- The app, not the model, enforces the confirm rules. One gate: `ToolRunner`.
- Every feature has its own switch; removable by deleting its package + its lines in `AppContainer`.
- Do not change inference settings while the model benchmark runs (owner: "Finish phase 1 model router" thread).
- Coordinate N30 use between threads.

---

## Done on this branch

### I-0 Confirm questions lapse after 60 s (fixes C1)
- **Files**: `tools/ToolRunner.kt` (+ `app/src/test/.../tools/SafetyGateTest.kt`).
- **Change**: a pending tier C call records when it was asked; after `CONFIRM_WINDOW_MILLIS` (60 s) it is dropped and the next utterance is handled as a new request. Constructor unchanged, so `PhoneTools` and existing tests compile as before.
- **Tests**: 9 new tests pin calls, texts, replies and note deletes behind a yes, prove invented args like `confirmed=yes` are dropped, and prove a late yes never runs a lapsed call.
- **Risk**: low. Behaviour only changes when a question is left unanswered for over a minute.

---

## A. Orchestration (agent layer)

Today: `PhoneTools.send` → `ToolRunner.handle` (rule table → group pick → model JSON → gate) → otherwise the chat model. This is already a decent "intent → tool → gate → execute" pipeline. Don't replace it; split it into named stages so the voice call can use the same one.

**A1. `Orchestrator` facade used by both chat and call** (fixes C3)
- New `app/geeg/agent/Orchestrator.kt` with `suspend fun handle(text: String, channel: Channel): Turn`. Stages as small classes: `IntentClassifier` (rules + `ToolGroup` keywords + "is this a question / command / multi-step"), `ToolSelector` (today's `ToolRunner` group logic), `Executor` (today's `gate` + `execute`), `Verifier` (checks `ToolResult.ok`, retries once on a parse failure), `Responder` (short spoken text via `SpokenReply`).
- `PhoneTools.send` and `PhoneCallBrain.reply` both call it. The call gets tools only behind its own switch "Tools in calls" (off).
- **Depends on**: A2 (grammar), I-0. **Risk**: medium; touches the call path, so build after the phase 12 fixes and PR 3 settle.

**A2. Grammar-constrained, greedy tool calls** (fixes §4.5)
- Add an optional `grammar` argument to `LlamaModel.chat` / JNI (`llama_sampler_init_grammar`) and a greedy sampler for tool calls. `PhoneTools.askModel` passes the grammar it already builds.
- **Files**: `llama/src/main/cpp/geeg_llama.cpp`, `llama/.../LlamaNative.kt`, `local/LocalEngine.kt`, `tools/PhoneTools.kt`.
- **Depends on**: benchmark finished (native rebuild). **Risk**: low–medium (native). Expected: near-100% valid JSON, fewer wasted tokens.

**A3. Thinking only when it earns it** (fixes M3)
- Wire `ThinkingPolicy` into `OnPhoneClient`: pass a `think: Boolean` to native; only append the empty `<think></think>` block when `think` is false. Default false; true for research and "explain/plan/compare" questions, never for commands, tools, chat or calls (cfg's rule).
- **Risk**: low; default keeps today's behaviour.

**A4. Multi-step plans, later**
- A plan is a list of `ToolCall`s run through the same gate (routines already do this: `RoutineRun`). Generalise routines into `Plan` objects stored in the task queue (D1). Any tier C step stops the plan and asks.

## B. Tool architecture

The registry is already typed (`Tool`, `Param`, `Tier`, `ToolGroup`), validates args, and shows 5–8 tools per group. Keep that. Add:

**B1. Per-tool timeout** — wrap `tool.run` in `withTimeout(tool.timeoutMillis)` (default 10 s, network tools 15 s). In `ToolRunner.execute`. Low risk.

**B2. Tool execution log** (local) — new `agent/ToolLog` table in the memory DB (C1): time, tool, args (redacted for `phone.text` message bodies), tier, confirmed?, ok, ms, error class. Feeds diagnostics (F) and the learning log. Switch: "Keep a tool log" (on; local only).

**B3. Tier safety net** (fixes C2) — `ToolRegistry` init check: a tool whose name or description matches send/call/delete/pay/install words must declare tier C, else a unit test fails. Plus an `alwaysConfirm` set (`phone.call`, `phone.text`, `notifications.reply`, `note.forget`, future `mail.send`, `file.delete`, `app.install`, `pay.*`) that the gate checks by name, independent of `tier()`.

**B4. Fold the laptop CMD path into tools** (fixes C4) — when the laptop phase returns, expose movie/spotify hub commands as `hub.*` tools so they pass the same gate; keep `CommandingRouter` until then.

## C. Persistent memory (SQLite)

**C1. `geeg_memory.db` with Room-free `SQLiteOpenHelper` and real migrations**
- One database, tables: `memory(id, kind, project, text, source, created, updated, expires, weight, hash)`, `memory_fts` (FTS4 virtual table over `text`), `conversation(id, conv, role, text, channel, at)`, `summary(conv, text, upto_id)`, `task(...)` (D1), `tool_log(...)` (B2).
- `kind` = PERSONAL, CONVERSATION, PROJECT, KNOWLEDGE, TASK, SKILL, CORRECTION (the brief's seven).
- **Retrieval**: FTS4 `MATCH` + score = bm25-like rank × recency decay × `weight` (corrections ×2). Top 5, ≤ 300 tokens, into the system prompt. No embeddings at first (a 4B model on 2 cores can't spare it); an ONNX embedder (RIN pattern, see `similar-projects` notes) is a later switch.
- **Duplicates**: `hash` of normalised text; same hash → update `updated`/`weight` instead of insert.
- **Expiry**: KNOWLEDGE from web 7 days, TASK 90 days, others never unless deleted.
- **Summaries**: after 20 turns, the phone model writes a 3-sentence summary of the oldest unsummarised turns (thinking off, idle only, charging preferred).
- **Delete**: "forget …" → tier C read-back, then delete rows + FTS rows. "Forget everything" → tier C, wipes the db.
- **Backup/restore**: export to an encrypted file in app storage on request only (no cloud); restore asks first.
- **Project isolation**: `project` column; queries filter by the active project.
- **Migration from today**: import `conversation.jsonl` and `geeg_notes.db` once, read-only, keep the old files until cfg says delete. `ConversationStore` keeps its API and gains a DB-backed implementation behind a switch.
- **Files**: new `app/geeg/memory/` package; `AppContainer` lines. **Risk**: medium; additive.
- Memory never leaves the phone; it is only put into prompts for the phone model (or a cloud model cfg named by voice, after a spoken warning).

## D. Task execution

**D1. Persistent task queue on WorkManager**
- `task` table (C1) + one `TaskWorker`. Fields: kind, priority, status (queued/running/waiting_yes/done/failed/cancelled), attempts, next_run, payload JSON, result.
- Uses: morning briefing (daily `PeriodicWorkRequest` + exact alarm for the spoken time), reminders, summaries, long research.
- **Limits to plan around**: WorkManager periodic work runs at ≥ 15 min intervals and may be deferred by Doze; exact times need `AlarmManager.setExactAndAllowWhileIdle` (Geeg already gets alarm/battery exemptions via root). OnePlus battery management can still kill the process; work survives process death because it's persisted, but a running model call does not resume mid-answer: the task restarts from its last saved step.
- Consequential steps set status `waiting_yes` and post a notification; nothing consequential runs from the background without a spoken or tapped yes.
- Model use from the queue takes a low-priority turn on the model lock (E3) so it never blocks a conversation.

## E. Model management

**E1. `ModelCatalog`** — the allowed models (Huihui Qwen3.5-4B abliterated Q4_K_M, Gemma 4 E2B abliterated) with file names, size, expected RAM, context limit, chat template quirks (Qwen think block). Selection only from the catalog; availability = file present + readable + size matches. No downloads. Extends `local/PhoneModel.kt`.

**E2. Memory estimate before load** — read `/proc/meminfo` MemAvailable; refuse to load if model size + KV (ctx × layers × …) + 500 MB margin doesn't fit, with a spoken reason, instead of a native OOM.

**E3. Priority on the model lock** — replace the single `Mutex` with a small priority queue: voice > chat > tools > background. A background job yields between turns.

**E4. Idle unload** — unload after N minutes idle (switch, default 10 min) to give RAM back; keep warm while a call is open.

**E5. Token-aware trimming** — count tokens (JNI `llama_tokenize`) and drop oldest turns or replace them with the C1 summary instead of throwing "too long".

## P. Performance (only after the benchmark owner says done)

Candidates to A/B with `tools/phone-eval` on the N30, one at a time, sustained over 10 minutes (not just first tokens/s), logging temperature from `/sys/class/thermal`:
1. `n_batch` 4096 → 512 (RAM), `n_ubatch` 512.
2. KV cache `q8_0` for K and V (RAM, maybe speed); check quality on the fixed-check suite.
3. Context 4096 → 3072 for calls.
4. One shared system prompt prefix for chat and tools so the KV snapshot is reused (biggest latency win for tool calls).
5. GPU (OpenCL/Vulkan on Adreno 619): test, expect slower; keep CPU unless numbers say otherwise.
6. Run STT/TTS on the small cores (thread affinity) so they don't steal the 2 big cores from the model during a call.

## V. Voice

- **V1. Call in a foreground service** (fixes H3): move `CallSession` ownership from `CallViewModel` to a `CallService` with `foregroundServiceType="microphone"`; the screen binds to it. Do this after PR 3 merges (PR 3 adds the wake-word service and the assistant button that opens calls).
- **V2. Mic arbiter** (fixes H5): one `MicOwner` object; wake word pauses while a call or hearing test owns the mic, resumes after.
- **V3. Hearing A/B with numbers**: PR 3's hearing test + a fixed set of 20 recorded phrases, word error rate and latency per engine (Zipformer, Moonshine, Parakeet, speech-android). Pick the default from data.
- **V4. Wake-word false-trigger log**: count triggers per hour while no one speaks; alert if > 1/h.

## N. Android integration

- **N1. Root grants follow switches** (addresses H1 without reversing cfg's decision): keep `RootGrants` granting everything Geeg *uses*, but grant the accessibility service and notification listener only while their features' switches are on, and log every grant to the diagnostics log. Present as a Settings switch "Root: grant permissions automatically" (on, cfg's choice). See D1 in `GEEG_TECHNICAL_DECISIONS.md`.
- **N2. Root shell hardening** (fixes H2): per-command `su` calls or a longer timeout for the grant batch; `destroy()` on timeout; return the failing command.
- **N3. Assistant intent hygiene**: the `ACTION_ASSIST` activity opens a call only; ignore extras.

## F. Diagnostics

- **F1. `Diagnostics` recorder**: in-memory ring buffer + daily rollup row in the memory DB: model load ms, prompt tok/s, gen tok/s, first-word ms, STT ms, TTS first-audio ms, tool ms and failures, battery %/h, temperature, RAM available, DB errors, service up/down. Event-driven (recorded when things happen), plus one sample per minute only while a call or model run is active. No polling when idle.
- **F2. Diagnostics screen** in Settings: last 24 h, per-tool failure rate, slowest steps. Switch "Diagnostics" (on, local only). Export as a text file on request.

## Dependencies between items

```
I-0 ─► B3 ─► A1 ◄─ A2 ◄─ (benchmark done)
C1 ─► B2 ─► F1 ─► F2
C1 ─► D1 ─► (briefing on schedule, reminders, summaries)
E3 ─► D1 (background model use)
PR 3 merged ─► V1, V2 ─► A1 for calls
```
