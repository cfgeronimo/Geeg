# Geeg architecture audit (2026-12-15)

Read-only inspection of the code as it is today. Nothing in the other threads' branches was changed.

**What was inspected**

| Branch | Tip | What it holds |
|---|---|---|
| `main` | `00de91b` | Phase 1 skeleton only (router, providers, chat, settings store). |
| `claude/project-thread-3jzinm` (PR 1, open) | `57f8c66` | Everything built so far: phase 2 phone model, phase 12 call, 12a shared chat, tools waves 1–3, morning briefing, "where were we", root grants, 2-thread model. **This is the real app.** |
| `claude/project-thread-keuaw6` (PR 3, draft) | `93d5ee3` | PR 1 as of `6859131` + speech-android hearing, assistant button, "Hey Geeg" wake word, wave 4 screen tools. It does **not** yet have PR 1's last three commits (root grants, 2 threads). |
| `claude/project-thread-9k0jto` (PR 2, closed) | `9499682` | Merged into PR 1's branch already. |

Status words used below:

- **Verified on phone (reported)**: the repo history or project notes say it ran on the N30. Not re-checked in this audit (the phone is busy with the benchmark).
- **Unit-tested**: JVM tests exist for it. Whether they pass today is in `GEEG_TESTING_MATRIX.md`.
- **Implemented, untested**: code exists, no test covers it.
- **Stubbed / not wired**: code exists but nothing in the running app calls it.
- **Missing**: nothing in the code.

All paths are under `app/src/main/java/app/geeg/` unless they start with another folder.

---

## 1. Shape of the app

One Gradle app module `:app` plus a native module `:llama` (llama.cpp through JNI). Kotlin, Jetpack Compose, minSdk 26, target/compile 35, arm64 only.

```
MainActivity ─ GeegApp (Compose) ─┬─ ChatScreen ── ChatViewModel ──► PhoneTools.send ──► ToolRunner ─(not a tool)─► CommandingRouter ─► ModelRouter ─► OnPhoneClient ─► LlamaEngine (JNI)
                                  ├─ CallScreen ── CallViewModel ──► CallSession ──► SegmentEars / SherpaEars (STT+VAD) ─► PhoneCallBrain ─► LlamaEngine
                                  │                                               └► SherpaMouth (Piper / Kokoro)
                                  └─ SettingsScreen ── SettingsViewModel ──► SettingsStore, AssistSettingsStore, ApiKeyStore (DataStore)
GeegApplication.onCreate ─► RootGrants.grantMissing (su)          AppContainer = hand-built object graph (no DI library)
```

- **Wiring**: `AppContainer.kt` builds everything once. Simple and readable; fine for this size.
- **Routing policy**: `RoutePolicy.PhoneOnly` (`router/RoutePolicy.kt`). Auto = phone model only. Cloud runs only when the person hand-picks a provider in the chat's picker.
- **Conversation**: `conversation/ConversationStore.kt`, one JSON-lines file `files/conversation.jsonl`, shared by chat and call.
- **Settings**: three Preferences DataStores (`geeg_settings`, `geeg_spend`, `geeg_assist`) + `ApiKeyStore` (Keystore-encrypted).
- **Persistence**: one SQLite db exists: `geeg_notes.db` (`tools/AndroidPlatform2.kt:207`, `SqliteNotes`). Nothing else uses SQLite.
- **Backups**: off (`allowBackup=false`, `res/xml/data_extraction_rules.xml` excludes everything). Good for privacy.
- **Network**: HTTPS everywhere; cleartext only to `192.168.1.7` (`res/xml/network_security_config.xml`).

## 2. Capability status

| Area | Status | Evidence |
|---|---|---|
| Model router + spend guard + provider clients | Unit-tested; verified on phone (reported, phase 1) | `router/`, `spend/`, `providers/`; tests in `app/src/test/.../router`, `spend`, `providers` |
| Phone-only routing (no hidden cloud) | Unit-tested | `RoutePolicy.PhoneOnly`, `PhoneOnlyPolicyTest` |
| On-phone model (llama.cpp, CPU, 2 fast-core threads) | Verified on phone (reported); thread rule unit-tested | `local/LocalEngine.kt`, `llama/src/main/cpp/geeg_llama.cpp`, `FastCoreThreadsTest`, `tools/phone-eval/results/` |
| Prompt prefix cache (KV snapshot of earlier turns) | Implemented, untested on JVM (native) | `geeg_llama.cpp` ~L205–235 |
| Streaming chat + shared chat/call history (12a) | Unit-tested | `ui/chat/ChatViewModel.kt`, `SharedChatTest` |
| "Where were we" card (15) | Unit-tested | `ChatViewModel`, `SharedChatTest` |
| Live voice call: VAD, STT, TTS, barge-in (12) | Verified on phone (reported, cfg's live call); logic unit-tested | `call/CallSession.kt`, `SegmentEars.kt`, `SherpaEars.kt`, `SherpaMouth.kt`, `CallSessionTest`, `SentenceChunkerTest` |
| STT engines | Implemented: streaming Zipformer (`SherpaEars`) and VAD-segmented offline Moonshine/Parakeet (`SegmentEars`) | `call/CallModels.kt` |
| speech-android hearing (A/B switch), hearing test | PR 3 only; implemented, partly tested | PR 3 `call/SoniqoEars.kt`, `HearingTest.kt` |
| Phone tools waves 1–3 (38 actions), rule table, groups of 5–8 | Unit-tested; switch **off** by default | `tools/`, `Wave1Test`–`Wave3Test`, `RoutingTableTest` |
| Wave 4 screen tools (accessibility) | PR 3 only; unit-tested logic | PR 3 `tools/Wave4Tools.kt` |
| Confirm gate (tier C read-back) | Unit-tested; **gap: no expiry** (fixed on this branch, see §5) | `tools/ToolRunner.kt`, `assist/RiskyAction.kt` |
| Morning briefing + Pokémon GO events (13) | Unit-tested (events parsing); briefing = a routine of 4 tool calls | `tools/PogoEvents.kt`, `Wave1Tools.kt` routines |
| Notifications read/reply (14) | Implemented as tools; unit-tested with fakes | `Wave2Tools.kt` `NotificationsRead/Reply` |
| Root grants of all declared permissions on each start | Implemented, untested | `RootGrants.kt`, `GeegApplication.kt` |
| "Hey Geeg" wake word | PR 3 only; foreground mic service | PR 3 `wakeword/WakeWordService.kt` |
| Long-press power / assistant button | PR 3 only (`ACTION_ASSIST`, `VOICE_COMMAND`) | PR 3 `AndroidManifest.xml` |
| Laptop hub commands (CMD lines) | Unit-tested; laptop side `laptop/geeg-hub` | `commands/`, `laptop/geeg-hub/test_geeg_hub.py` |
| Assist helpers: short spoken replies, conversation style, learning log, query rewrite, task placement | **Stubbed / not wired**: their switches are stored but not in the Settings screen, and no code reads them (only `phoneTools` is live) | `assist/*.kt`; only `SearchGate` and `AnswerCache` are used (by `Wave2Tools.kt`) |
| ThinkingPolicy (thinking only for hard questions) | **Not wired**; native code always closes the think block for Qwen | `tools/ThinkingPolicy.kt` (no callers), `geeg_llama.cpp` (`<think>\n\n</think>` always appended) |
| Persistent memory (personal, project, skills, corrections) | **Missing** (only notes table + conversation file) | — |
| Task queue / background jobs | **Missing**. WorkManager is a dependency (PR 3 build file) but has no workers | — |
| Diagnostics screen | **Missing**. Timings only go to logcat (`CallLog`, `GeegCall` tag) | `call/CallLog.kt` |
| Gmail, Calendar summaries | Calendar read/add tools exist; Gmail missing | `Wave2Tools.kt` |

## 3. Dependency inventory

From `app/build.gradle.kts` and `gradle/libs.versions.toml`:

- Compose BOM, Material 3, activity-compose, lifecycle (viewmodel/runtime), DataStore Preferences.
- kotlinx-coroutines, kotlinx-serialization-json, OkHttp.
- `anthropic-java`, `openai-java` SDKs (cloud providers; unused under PhoneOnly unless hand-picked).
- ML Kit text recognition (on-device OCR).
- sherpa-onnx AAR (STT, VAD, TTS; local file `sherpaAar`), speech-android AAR (PR 3, `soniqoAar`, patched copy).
- WorkManager runtime (PR 3; unused).
- `:llama` — llama.cpp pinned build (b13298), CPU only, `GGML_CPU_ARM_ARCH=armv8.2-a+dotprod+fp16`, OpenMP off (`llama/src/main/cpp/CMakeLists.txt`).

Risk: two cloud SDKs ship in an app that is phone-only by rule. They add size and attack surface but no traffic unless picked. Keep (cfg can still ask for cloud by voice later), but see D4 in `GEEG_TECHNICAL_DECISIONS.md`.

## 4. Performance

Measured (repo, `tools/phone-eval/results/2026-12-15-llama-bench-3-dotprod.txt`): Qwen3.5-4B Q4_K_M on the N30, 2 threads pinned to the fast cores: **prompt 13.5 tok/s, generation 4.2 tok/s**; 4 threads half as fast.

Bottlenecks found in the code:

1. **Prompt reading dominates.** At 13.5 tok/s a 400-token tool prompt costs ~30 s before the first JSON token. The tool path (`PhoneTools.askModel`) uses a different system prompt from chat, so it does not share the single KV snapshot (`geeg_llama.cpp` `snapTokens`) and each switch between chat and tools throws the snapshot away.
2. **`n_batch = n_ctx = 4096`** (`geeg_llama.cpp` L89–90) sizes the compute buffer for a 4096-token batch. A smaller batch (512) normally cuts RAM by a few hundred MB with little speed loss on CPU. Needs a benchmark, not a guess.
3. **KV snapshot copies the whole sequence state each turn** (`llama_state_seq_get_data`): a full copy of the KV cache in RAM, every turn. Fine at short contexts, costly near 4096.
4. **History overflow throws** ("The conversation is too long") instead of trimming (`geeg_llama.cpp` ~L198). Chat trims by characters in `OnPhoneClient`, the call by 10 turns; there is no token-aware trim or summary.
5. **Tool calls sample at temperature 0.7 with no grammar.** `ToolRegistry.grammarFor` builds a GBNF grammar, but `PhoneTools.askModel` ignores it and the JNI has no grammar parameter. JSON validity relies on the parser + retries that don't exist.
6. **No GPU.** `n_gpu_layers = 0`. Correct default: Adreno 619 Vulkan/OpenCL in llama.cpp is often slower than 2 big cores for 4B Q4; only a benchmark can change this.
7. **One model lock for everything** (`LlamaEngine.lock`): a long chat answer blocks a tool call and the call brain. No priority for voice.

Do not change inference settings until the benchmark owner ("Finish phase 1 model router" thread) says the benchmark is done. Recommendations are in `GEEG_INFRASTRUCTURE_IMPROVEMENTS.md` §E/§P.

## 5. Reliability and safety findings

Critical (C) = can cause a wrong consequential action or data loss. High (H) = breaks a promised feature. Medium (M).

| # | Sev | Finding | Where |
|---|---|---|---|
| C1 | C | A tier C read-back never expired. "Call Mom?" left unanswered stayed pending; a "yeah" minutes later (to anything) placed the call. **Fixed on this branch**: 60 s window, tests. | `tools/ToolRunner.kt` |
| C2 | C | Tier A tools skip the confirm even when the request has risky words (`gate`: `RiskyAction... && tier != A`). Safe today because no A tool sends, deletes, pays or installs, but nothing stops a future A tool from doing so. Needs a registry check test per new tool. | `tools/ToolRunner.kt` `gate` |
| C3 | C | The voice call has **no tool path and no confirm gate**: `PhoneCallBrain` goes straight to the model. Today that is safe (it can't act), but the moment tools are added to calls they must go through `ToolRunner`, never a second path. | `call/PhoneCallBrain.kt` |
| C4 | C | The laptop CMD path (`CommandingRouter`) runs a command whenever a local model's answer contains a CMD line. Commands are media only today (no confirm needed), but the path bypasses `ToolRunner`'s tiers. Under PhoneOnly the laptop hub is still reachable on home Wi-Fi. | `commands/CommandingRouter.kt` |
| H1 | H | `RootGrants` grants every runtime permission and turns on the accessibility service and notification listener on **every start, whatever the feature switches say**. A feature switched off still holds its access, and an accessibility service cfg turned off in Android Settings is turned back on at next launch. cfg asked for this (Dec 15); it clashes with the brief's "no silent escalation / disabled stays disabled". Not reversed: see D1. | `RootGrants.kt` |
| H2 | H | `RootShell.run` waits 5 s; `RootGrants` chains ~30 commands in one `su` call, which can exceed 5 s. The result is then "failed" while the shell keeps running (process is not destroyed). | `tools/AndroidPlatform.kt` L28–34 |
| H3 | H | The voice call lives in an Activity's ViewModel, not a foreground service. Screen off or switching apps can stop the mic. Roadmap phase 12 planned "one foreground service". | `call/CallViewModel.kt` |
| H4 | M | Seven of the eight assist switches (short replies, style, learning, search gate, answer cache, music, task routing) are stored but not shown in Settings and not read by any code; only "Phone tools" is live. The helpers are dormant, not broken. The search gate and answer cache run inside the weather/search tools whatever their switch says. | `assist/AssistSettings.kt`, `ui/settings/SettingsViewModel.kt` L66 |
| H5 | H | PR 3 and PR 1 have diverged (PR 3 lacks root grants and the 2-thread fix). Wake word service + call both open the mic; nothing arbitrates. | PR 3 `wakeword/WakeWordService.kt` |
| M1 | M | Conversation file is append-only JSONL with no size cap, no rotation, no delete, no migration. Fine now, a problem for "memory". | `conversation/ConversationStore.kt` |
| M2 | M | `SqliteNotes.onUpgrade` is empty: the first schema change will lose or break notes. | `tools/AndroidPlatform2.kt` L212 |
| M3 | M | `ThinkingPolicy` is unused and Qwen's think block is always closed in native code, so "thinking for hard questions" cannot happen. | `tools/ThinkingPolicy.kt`, `geeg_llama.cpp` |
| M4 | M | No diagnostics beyond logcat; nothing records tool failures or latency over time. | `call/CallLog.kt` |
| M5 | M | `TermuxRun` is tier A. It only runs saved scripts with plain names (good), but a saved script can do anything (install, delete). Scripts are cfg's own; document that the gate trusts them. | `tools/Wave3Tools.kt` L131 |

## 6. Security notes

- Good: keys in Android Keystore; backups off; cleartext only to the laptop IP; su commands are fixed strings, package names regex-checked (`RootShell.forceStop`), Termux script names regex-checked; tool args length/charset-checked (`Param.accept`); unknown model args dropped (`ToolRegistry.check`).
- Exported components: notification listener and accessibility service are exported but protected by their `BIND_*` permissions (correct). The assistant activity (PR 3) answers `ACTION_ASSIST`/`VOICE_COMMAND` from any app: it should only open a call, never act on intent extras.
- `allowAccessibility` appends Geeg's service to the enabled list each start (H1).
- The laptop hub token is the "LAPTOP" key; traffic is plain HTTP on the LAN.

## 7. Redundant or overlapping systems

- Two confirm systems: `Tier` in tools and `RiskyAction` word list. Keep both, but the gate should be the only place that decides (it is today).
- Two "routers": `ModelRouter`+`CommandingRouter` and `ToolRunner`/`ToolRules`. The CMD-line path is the older design; tools replace it on the phone.
- Three STT paths (Zipformer streaming, Moonshine/Parakeet segmented, speech-android in PR 3). Intended as A/B; needs one hearing test that picks the winner with numbers.
- `ConversationStore` (JSONL) and `SqliteNotes` (SQLite): two stores for memory-like data.

## 8. Missing infrastructure

1. A SQLite memory database with migrations (the brief's seven categories).
2. A tool execution log (what ran, args, tier, result, ms), local only.
3. A diagnostics recorder + screen.
4. A persistent task queue (WorkManager) for briefings, reminders and long tasks.
5. Mic arbitration between wake word, call and hearing test.
6. Grammar-constrained tool calls in the JNI.
7. Token-aware context trimming and conversation summaries.

See `GEEG_INFRASTRUCTURE_IMPROVEMENTS.md` for how to add each without disturbing current work, and `GEEG_DEVELOPMENT_ROADMAP.md` for order.
