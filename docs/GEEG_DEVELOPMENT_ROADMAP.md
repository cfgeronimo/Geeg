# Geeg development roadmap, revised (2026-12-15)

This **adds to** `docs/ROADMAP.md`; it removes and renumbers nothing there. Phase numbers in brackets point at the existing roadmap. Work that is in progress right now keeps its owner and its order; the new items are scheduled around it.

**In progress now (unchanged, not touched by this plan)**
- "Finish phase 1 model router" thread, PR 1 branch `3jzinm`: model benchmark on the N30, then an update with morning briefing [13], where-were-we card [15] and root auto-grant.
- "Build borrowed open-source parts into Geeg" thread, PR 3 branch `keuaw6`: speech-android hearing, power-button assistant, "Hey Geeg" [3], screen control (wave 4).

New work starts on its own branches, after or beside those, and never runs on the N30 while the benchmark is running.

Priority: **P0** do next, **P1** soon, **P2** later, **P3** someday. Complexity: S (≤ 1 day), M (2–4 days), L (a week+).

---

## 1. Critical fixes

| ID | Task | Pri | Benefit | Depends on | Cx | Acceptance | Tests |
|---|---|---|---|---|---|---|---|
| CF1 | Confirm questions lapse after 60 s (C1) | P0 | No call/text on a stray late "yes" | — | S | **Done on this branch** | `SafetyGateTest` (9) |
| CF2 | Tier safety net: `alwaysConfirm` names + registry test (C2) | P0 | Future tools can't skip the yes by mistake | CF1 | S | A tool named `*.send`/`*.delete`/`*.install`/`pay.*` without tier C fails the build's tests | New `ToolRegistryPolicyTest` |
| CF3 | Root shell timeout/destroy, per-command result (H2) | P0 | Root grants report truthfully; no stuck `su` | Root-grant update landed (PR 1 thread) | S | Grants batch finishes or names the failing command; no orphan process | JVM test with fake shell; one manual run on N30 |
| CF4 | Merge PR 1 tip into PR 3 before PR 3 installs (H5) | P0 | One app with both root grants and wake word | PR 3 thread's choice | S | PR 3 contains `57f8c66` or later | PR 3's full suite |
| CF5 | Root grants follow feature switches (H1, see decision D1) | P1 | Off means off, while keeping cfg's auto-grant | CF3, cfg's pick on D1 | S | Accessibility/listener only enabled while their switches are on; every grant logged | Unit test on the grant list per switch state |

## 2. Infrastructure

| ID | Task | Pri | Benefit | Depends on | Cx | Acceptance | Tests |
|---|---|---|---|---|---|---|---|
| IN1 | Memory DB `geeg_memory.db` with migrations (base for C, D, F) | P0 | One local store, safe schema changes | — | M | v1 schema + migration test from empty and from a v0 fixture | Robolectric/JVM SQLite tests |
| IN2 | Tool execution log (B2) | P1 | See what ran, failures, speed | IN1 | S | Every `ToolRunner` execute writes one row; text bodies redacted | Unit test on the logger |
| IN3 | Per-tool timeouts (B1) | P1 | A hung tool can't freeze a turn | — | S | Slow fake tool returns "took too long" after its limit | Unit test |
| IN4 | Task queue on WorkManager (D1) | P1 | Scheduled briefing, reminders, long jobs survive process death | IN1, E3 | M | Queued task runs after app kill + reboot; consequential steps wait for a yes | WorkManager test helpers; manual kill test on N30 |
| IN5 | Wire or hide the seven dormant assist switches (H4) | P2 | Every switch shown does something | — | S | Each switch either in Settings and read by code, or documented as not yet built | Settings tests |

## 3. Memory [extends phase 7 / plan additions B–F]

| ID | Task | Pri | Benefit | Depends on | Cx | Acceptance | Tests |
|---|---|---|---|---|---|---|---|
| ME1 | Import conversation + notes into the DB (read-only copy) | P1 | No data lost, old files kept | IN1 | S | Counts match; old files untouched | Fixture import test |
| ME2 | Memory kinds + FTS retrieval + scoring | P1 | Geeg remembers facts across chats | IN1 | M | "What's my sister's name?" answered from a saved fact, ≤ 300 tokens injected | Retrieval ranking tests; the existing memory acceptance test (plan F) |
| ME3 | "Remember / forget" voice commands with tier C forget | P1 | cfg controls memory by voice | ME2, CF2 | S | Forget asks, then deletes rows and FTS rows | Unit + safety tests |
| ME4 | Conversation summaries (idle, charging preferred) | P2 | Long chats stay inside 4096 tokens | ME2, E5 | M | No "too long" errors over a 100-turn chat | Long-chat test with fake engine |
| ME5 | Corrections + preferences boost; duplicates merged | P2 | Learns from "no, I meant …" | ME2 | S | Same fact twice = one row, weight up | Unit tests |
| ME6 | Encrypted local export/restore (on request) | P3 | Phone change without cloud | ME2 | S | Round-trip restores all rows | Unit test |

## 4. Agent intelligence

| ID | Task | Pri | Benefit | Depends on | Cx | Acceptance | Tests |
|---|---|---|---|---|---|---|---|
| AI1 | Grammar + greedy sampling for tool calls (A2) | P0 after benchmark | Valid JSON every time, faster | Benchmark done | M | 100% parseable calls on the 60-request routing set | `RoutingTableTest` + on-phone eval |
| AI2 | Shared prompt prefix for chat and tools (P4) | P1 | Tool calls start in seconds, not ~30 s | AI1 | S | Tool call first token < 8 s on N30 with warm cache | On-phone timing via F1 |
| AI3 | Orchestrator facade used by chat and call (A1) | P1 | Calls can use tools through the same gate | AI1, V1, CF2 | M | "Set a timer for 5 minutes" works in a call; "call Mom" in a call asks first | Orchestrator tests + call safety tests |
| AI4 | ThinkingPolicy wired (A3) | P2 | Better answers to hard questions only | — | S | Commands/chat/calls never think; "compare X and Y" may | Unit test on the policy; native flag test |
| AI5 | Multi-step plans from routines (A4) | P2 | "Get me ready for bed" style chains | IN4, AI3 | M | Plan stops at any tier C step | Plan runner tests |

## 5. Voice [extends phases 3, 4, 12]

| ID | Task | Pri | Benefit | Depends on | Cx | Acceptance | Tests |
|---|---|---|---|---|---|---|---|
| VO1 | Call in a foreground service (H3) | P1 | Call keeps going with the screen off | PR 3 merged | M | 10-min call with screen off, no drop | Manual on N30; service unit tests |
| VO2 | Mic arbiter: wake word ↔ call ↔ hearing test (H5) | P1 | No mic fights or dead wake word | PR 3 merged | S | Wake word pauses in calls, resumes after | Unit test with fake mic owners |
| VO3 | STT A/B with recorded phrases (V3) | P2 | Default engine chosen by numbers | PR 3 hearing test | S | WER + latency table in `docs/` | Script on laptop + N30 run |
| VO4 | Wake-word false-trigger counter (V4) | P2 | Know if "Hey Geeg" fires on TV | PR 3, F1 | S | Count shown in diagnostics | Unit test |
| VO5 | STT/TTS on small cores during calls (P6) | P2 | Model keeps both big cores | Benchmark done | S | Gen tok/s during a call within 10% of idle | On-phone measure |

## 6. Android automation [extends phases 5, 9–10, wave 4]

| ID | Task | Pri | Benefit | Depends on | Cx | Acceptance | Tests |
|---|---|---|---|---|---|---|---|
| AA1 | Wave 4 screen tools merged with tier rules | P1 | Screen control behind confirms | PR 3 thread | — | Owned by PR 3 thread | PR 3 tests |
| AA2 | Assistant intent hygiene (N3) | P2 | Other apps can't drive Geeg by intent extras | PR 3 | S | Extras ignored; only opens a call | Unit test |
| AA3 | Laptop CMD path → `hub.*` tools (B4) | P3 | One gate for everything | Laptop phase (off now) | S | Hub commands appear as tools | Tool tests |

## 7. Proactive capabilities [extends phases 8, 13–15]

| ID | Task | Pri | Benefit | Depends on | Cx | Acceptance | Tests |
|---|---|---|---|---|---|---|---|
| PR1 | Briefing at a set time via task queue | P1 | Spoken briefing without opening the app | IN4, PR 1 briefing | S | Briefing plays at the chosen time; switch off = nothing | Worker test + one morning on N30 |
| PR2 | User reminders ("remind me at 6 to …") | P1 | Basic assistant job | IN4 | S | Fires after reboot | Worker test |
| PR3 | Notification read-out with hands-free replies [14] | P2 | Earbud use | AI3, VO1 | M | Replies always read back + yes | Safety tests |
| PR4 | Calendar summary in briefing | P2 | Day at a glance | PR1 | S | Today's events read in order | Unit test |
| PR5 | Gmail summaries [8] | P3 | Inbox by voice | cfg connects Gmail (needs cfg's yes) | M | Read-only; sending is tier C | Unit + safety tests |
| PR6 | Project monitoring (e.g. GitHub PR status) | P3 | "Any news on Geeg?" | IN4, network permission per service | M | Polls ≤ hourly, only while switch on | Unit tests |

## 8. Performance (after the benchmark owner says done)

| ID | Task | Pri | Benefit | Depends on | Cx | Acceptance | Tests |
|---|---|---|---|---|---|---|---|
| PF1 | Diagnostics recorder + screen (F1, F2) | P1 | Numbers for every other decision | IN1 | M | Screen shows last 24 h; no polling when idle | Unit tests; battery check |
| PF2 | `n_batch` 512, KV `q8_0`, ctx per use | P1 | Less RAM, maybe faster | Benchmark done, PF1 | S | ≥ 300 MB less RSS at equal tok/s and same eval score | `tools/phone-eval` A/B |
| PF3 | Memory estimate before load + idle unload (E2, E4) | P2 | No native OOM, RAM back when idle | E1 | S | Refuses to load with a spoken reason when RAM is short | Unit test with fake meminfo |
| PF4 | Model lock priority (E3) | P2 | Voice never waits behind background work | — | S | Call turn starts within 1 s of a background job | Unit test |
| PF5 | 10-minute sustained thermal test | P2 | Real speed, not first-burst speed | PF1 | S | tok/s and °C over time recorded | On-phone run |
| PF6 | GPU (Adreno 619) trial | P3 | Only if faster | PF5 | M | Adopt only if sustained tok/s beats CPU | On-phone A/B |

## 9. Future integrations

- Laptop step-up [phase 6, routing rules]: stays built and switched off until cfg says expand.
- Cloud by voice only: "ask Claude …" → spoken warning that the conversation leaves the phone → one answer → back to phone. Never automatic.
- Spotify account [plan I]: needs cfg's yes.
- On-device embeddings (ONNX) for memory: after ME2, if FTS recall is not good enough.

---

## Recommended next milestone: "Safe and measurable" (≈ 1 week, beside current work)

1. CF2 tier safety net, CF3 root shell fix (S, S).
2. IN1 memory DB + IN2 tool log + IN3 timeouts (M, S, S).
3. PF1 diagnostics recorder + screen (M).
4. Once the benchmark owner says done: AI1 grammar + AI2 shared prefix (M, S).

Why: every later item (memory, tools in calls, scheduling, tuning) needs a place to store data, a record of what happened, and valid tool calls. None of this touches PR 3 or the benchmark.
