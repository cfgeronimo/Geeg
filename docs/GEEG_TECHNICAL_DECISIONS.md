# Geeg technical decisions (audit, 2026-12-15)

Decisions from the architecture audit. Where the audit brief disagrees with something cfg already decided, cfg's earlier decision stands and the clash is written down here; nothing is reversed. The older log is `docs/DECISIONS.md`.

---

## D1. Root auto-grant of every permission vs. "no silent permission escalation"

- **cfg's standing decision (Dec 15, 11:23Z):** Geeg holds every permission possible, granted and kept through root by the app itself, with no manual Settings steps. Built in `RootGrants.kt` (PR 1 branch).
- **Brief (Dec 15, this thread):** never grant unrestricted access without a documented reason; no silent escalation; disabled features stay disabled.
- **What the code does:** on every start it grants all declared runtime permissions, all-files access, write-settings, overlay, battery exemptions, and turns on the notification listener and accessibility service, whatever the feature switches say.
- **Options:**
  1. *Keep as is* (cfg's current decision). Simple; the phone is cfg's, rooted, single user.
  2. *Grant follows switches* (recommended): keep auto-grant, but enable the accessibility service and notification listener only while a feature that needs them is on; log each grant; a Settings switch "Root: grant permissions automatically" (default on). Satisfies both: no taps needed, and off still means off.
  3. *Ask once per permission* with a Settings explanation. Contradicts cfg's no-manual-steps rule.
- **Decision (cfg picked option 2, Dec 15 11:59Z):** grant follows switches. Built on PR 4: runtime permissions, all files, write settings, overlay and battery exemptions are still granted on every start; the notification listener and the accessibility service are turned on only while "Phone tools" is on, and turned off through root when it is switched off. Each command runs as its own `su` call and its result is logged (tag `GeegRoot`). When PR 3's screen tools and wake word land, their switches join this list.
- **Documented reasons per access** (needed whichever option): mic = calls/wake word; contacts/phone/SMS = call and text tools (always confirmed); calendar = briefing/calendar tools; location = weather/maps; camera/media = photo text; all files = file find/open; notifications = read-outs/replies; accessibility = screen read/control; write settings = brightness; battery exemption = wake word and scheduled briefing.

## D2. Standing go-ahead to push app updates vs. "do not push or install without explicit authorisation"

- **cfg's standing decision (Dec 15, 11:04Z):** keep building and push app updates to the N30 whenever tests pass; model swaps still need a yes.
- **Brief:** install only when the device is available and deployment is explicitly authorised; don't push commits or merge without authorisation.
- **Decision:** the standing go-ahead is the explicit authorisation for app updates. This thread still installs nothing: the N30 belongs to the benchmark/update thread right now, and this branch is docs + one small fix that should ride along with that thread's next update, not a separate install. Commits are pushed to this thread's own branch only (the project's normal workflow); nothing is merged.

## D3. Confirm window: 60 seconds

- **Problem:** a tier C read-back had no expiry (C1).
- **Options:** 15 s (too short for a busy person on a call), 60 s, until-next-utterance only, never expire (old).
- **Decision:** 60 s and, after that, the next utterance is handled as a fresh request. Long enough to think, short enough that a later unrelated "yeah" cannot place a call. Constant `ToolRunner.CONFIRM_WINDOW_MILLIS`.
- **Implementation choice:** the clock is a settable `internal` property, not a constructor argument, so the trailing-lambda constructor that `PhoneTools` and tests use keeps compiling unchanged.

## D4. Keep the cloud SDKs in the build

- **Options:** remove `anthropic-java` / `openai-java` (smaller, less attack surface) or keep.
- **Decision:** keep. Phone-only is enforced by `RoutePolicy.PhoneOnly`, cfg may ask for a cloud model by voice, and removing providers would undo PR 1 work. Revisit if APK size or startup matters.

## D5. Memory store: plain SQLite + FTS4, not Room, not embeddings (yet)

- **Options:** Room; SQLDelight; plain `SQLiteOpenHelper`; vector DB / embeddings.
- **Decision:** plain `SQLiteOpenHelper` with hand-written migrations and FTS4. Matches `SqliteNotes`, no annotation processing or new Gradle plugin (lower build risk on the laptop), FTS4 ships with Android's SQLite. Embeddings need a second ONNX model competing for the same two cores; add later behind a switch if keyword recall is not good enough.

## D6. One safety gate

- **Decision:** `ToolRunner.gate` is the only place that decides whether to ask. The call, routines, scheduled tasks, learned shortcuts and future hub commands all go through it (AI3, AI5, AA3). No second execution path, ever. Tier comes from the tool's code, never from model output; unknown args are dropped before the gate.

## D7. Task queue: WorkManager + exact alarms, not a long-running service

- **Options:** a foreground service that never stops; WorkManager; AlarmManager only.
- **Decision:** WorkManager for persistence and retries, `setExactAndAllowWhileIdle` for spoken-time events (briefing, reminders). A permanent service costs battery and still dies under OnePlus battery management. Tasks save their step so a killed process restarts the step, not the whole job.

## D8. Inference tuning waits for the benchmark

- **Decision:** no change to `n_batch`, KV type, context size, threads, sampler or GPU until the benchmark owner says it is done. Proposals are in `GEEG_INFRASTRUCTURE_IMPROVEMENTS.md` §P and roadmap §8, each to be A/B'd for 10 minutes sustained.

## D9. GPU stays off by default

- **Reason:** llama.cpp's OpenCL/Vulkan paths on Adreno 6xx are often slower than 2 big Cortex-A78 cores for a 4B Q4 model and add driver risk. Adopt only if a sustained benchmark (PF6) beats CPU.

## D10. Voice call tools wait for a foreground service and the orchestrator

- **Reason:** tools in a call need both a call that survives screen-off (VO1) and the shared gate (AI3). Until then the call stays talk-only, which is the safe state.
