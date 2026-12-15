# Geeg testing matrix (2026-12-15)

What is covered by tests today, what only ran by hand on the N30, and what has no test. "JVM" = `./gradlew :app:testDebugUnitTest` (JUnit, fakes, Compose tests via Robolectric). "N30" = done by hand on the phone and reported in the repo history or project notes, not re-run in this audit. Test files are under `app/src/test/java/app/geeg/`.

Latest run results for this branch are at the bottom.

## Core application

| Behaviour | Coverage | Where | Gap |
|---|---|---|---|
| App start, container wiring | JVM (partial) | `ui/GeegAppTest.kt` | No test of `GeegApplication` / root grants on start |
| Settings persist (models, prices, caps) | JVM | `settings/SettingsStoreTest.kt`, `ui/settings/*` | — |
| Assist switches persist | JVM | `assist/AssistSettingsStoreTest.kt` | 7 of 8 switches not in UI (H4) |
| Model selection / phone-only routing | JVM | `router/PhoneOnlyPolicyTest.kt`, `ModelRouterTest.kt`, `RouterEndToEndTest.kt` | — |
| No cloud unless hand-picked | JVM | `PhoneOnlyPolicyTest.kt` | No test for "by voice only" (not built) |
| Model load/unload | N30 (reported) | — | No JVM test; native |
| Thread count | JVM | `local/FastCoreThreadsTest.kt` | — |
| Conversation history shared chat/call | JVM | `ui/chat/SharedChatTest.kt` | No size cap / delete tests (M1) |
| Spend caps | JVM | `spend/*` | — |
| API keys encrypted | JVM (fake cipher) | `keys/*` | Keystore itself only on device |

## Voice

| Behaviour | Coverage | Where | Gap |
|---|---|---|---|
| Call turn-taking, barge-in, echo filter | JVM | `call/CallSessionTest.kt` | — |
| Sentence chunking for TTS | JVM | `call/SentenceChunkerTest.kt` | — |
| Audio helpers | JVM | `call/CallAudioTest.kt` | — |
| STT/VAD accuracy and latency | N30 (reported, cfg's live call) | — | No recorded-phrase test (VO3) |
| TTS Piper/Kokoro | N30 (reported) | — | — |
| Call with screen off | Not tested | — | H3 |
| Wake word | PR 3 (`wakeword` tests) | PR 3 branch | False-trigger rate unknown |

## Tools

| Behaviour | Coverage | Where |
|---|---|---|
| Rule table and group routing | JVM | `tools/RoutingTableTest.kt` |
| Wave 1 (time, math, timers, apps, device, media, clipboard, status, routines) | JVM | `tools/Wave1Test.kt` |
| Wave 2 (Spotify, search, weather, calendar, calls, texts, notifications, notes) | JVM | `tools/Wave2Test.kt` |
| Wave 3 (files, OCR, screen read, maps, Termux, translate) | JVM | `tools/Wave3Test.kt` |
| Pokémon GO events for the briefing | JVM | `tools/PogoEventsTest.kt` |
| Parameter validation, unknown args dropped | JVM | `Wave*Test`, `SafetyGateTest` |
| Model-chosen tool call | JVM with fake model | `SafetyGateTest.a_call_the_model_picks_still_needs_a_yes` |
| Real model JSON validity | Not tested on JVM | On-phone eval only (`tools/phone-eval`) |
| Tool timeouts | Not built | IN3 |

## Safety (the app enforces these, not the model)

| # | Rule | Coverage | Where |
|---|---|---|---|
| S1 | Calls need a yes | JVM | `Wave2Test`, `SafetyGateTest.calls_need_a_yes_even_with_made_up_bypass_arguments` |
| S2 | Texts need a yes | JVM | `Wave2Test`, `SafetyGateTest.texts_need_…` |
| S3 | Emails need a yes | **No email tool exists**; `RiskyAction` flags "email/mail/send" words | `assist/RiskyActionTest.kt` |
| S4 | Deletes need a yes | JVM for notes | `SafetyGateTest.deleting_a_note_needs_a_yes`; no file delete tool exists |
| S5 | Money needs a yes | No money tool exists; words flagged | `RiskyActionTest.kt` |
| S6 | Installs need a yes | No install tool; Termux refuses to install itself | `RiskyActionTest.kt`, `Wave3Test` |
| S7 | Model args can't skip the yes | JVM | `SafetyGateTest` (bypass args) |
| S8 | A lapsed question never runs on a late yes | JVM | `SafetyGateTest.a_late_yes_never_runs_a_lapsed_call` |
| S9 | Replies to people need a yes | JVM | `SafetyGateTest.replies_to_people_need_a_yes` |
| S10 | Only a clear yes counts | JVM | `RiskyActionTest`, `SafetyGateTest.anything_but_a_clear_yes_cancels` |
| S11 | Screen taps on Send/Pay/Delete buttons need a yes | PR 3 | PR 3 `Wave4` tests |
| S12 | Voice call cannot act | By design (no tools in call) | `call/PhoneCallBrain.kt`; add a test when AI3 lands |

## Privacy

| Behaviour | Coverage | Gap |
|---|---|---|
| Offline model works with no network | N30 (reported) | No automated airplane-mode test |
| No silent cloud fallback | JVM (`PhoneOnlyPolicyTest`) | — |
| Memory on phone only | By design (files in app storage, backups off) | No test asserts backup rules |
| Feature switches persist | JVM (`AssistSettingsStoreTest`, `SettingsStoreTest`) | — |
| No unexpected network calls | Not tested | Add an OkHttp interceptor test that only allowed hosts are called |

## Performance

| Behaviour | Coverage |
|---|---|
| tok/s on N30 | `tools/phone-eval/results/*` (manual llama-bench) |
| RAM, thermal, battery | Not measured yet (PF1, PF5) |
| Background execution | Not tested |

## Runs for this branch

Nothing here is marked passed unless it ran.

| Date | Commit | Command | Result |
|---|---|---|---|
| 2026-12-15 | `7aa1690` | `:app:testDebugUnitTest --tests "app.geeg.tools.*"` (laptop, JDK 17) | Pass: 42 tests, 0 failed (SafetyGateTest 9/9) |
| 2026-12-15 | `7aa1690` | `:app:testDebugUnitTest` | Pass: 321 tests in 49 classes, 0 failed, 0 skipped |
| 2026-12-15 | `7aa1690` | `:app:assembleDebug` | Pass |
| 2026-12-15 | `7aa1690` | `:app:lintDebug` | Pass: 0 errors, 51 warnings (mostly newer-dependency notices) |

The later commit `b0183c5` only adds docs. Nothing was installed on the N30 (the phone was busy with the benchmark).
