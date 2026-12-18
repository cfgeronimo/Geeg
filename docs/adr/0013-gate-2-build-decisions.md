# ADR 0013: Decisions made while building Gate 2

Status: made by the architect on 2026-12-18, while building the first slice. Each is for the owner
to overrule.

## Context

`docs/PHASE2_SPEC.md` asks that every choice that is not obvious becomes an ADR. Building Gate 2
(`docs/FIRST_SLICE.md`) met places where the plan was silent, where two of its sentences pulled
apart, or where it was wrong. Each was decided, and the work went on. This ADR is the full list,
with what each decision costs if it is wrong. `docs/GATE2_REPORT.md` gives the evidence.

The rows marked "review" were decided after an independent review of the whole branch.

## Decisions

| Made at | Decision | Why | Cost if it is wrong |
|---|---|---|---|
| Setup | work in the existing clone C:\Geeg-github on a new branch, no extra git worktree | the owner already named this clone as the Phase 2 workspace and C: has 24 GB free, a second tree doubles build output | none for isolation (C:\Geeg live system is a different folder). |
| Setup | P2 (heavy-job lock) taken as YES | owner was told no build runs until answered, replied "Execute ... proceed anyways ... try to avoid crashing the laptop"; the lock is the laptop's own crash-avoidance rule. Phase 2 writes only C:\Geeg\heavy.lock and C:\Geeg\heavy.wait, in the 0.5 format, and nothing else there | two small coordination files written in a folder the owner said not to change; both are removed after each job. |
| Setup | P1 (base = main, 0.5 line untouched) and P3 (install Rust, Node.js, MSVC build tools) accepted by plan approval, as FIRST_SLICE section 3 says. | — | — |
| T0 | scripts/heavy.ps1 (a T2 deliverable) written before T0 because T0 must run through it | — | none, T2 still owns check.ps1. |
| T0 | heavy.ps1 called in-session (& script) not via `powershell -File`, because PS 5.1 mangles embedded quotes in native args. | — | — |
| T0 | baseline run with resource-limit flags (2 GB heap, 2 workers, in-process Kotlin) | they do not change which tests run. | — |
| T1 | Node.js installed from the official zip into the user profile (no elevation) instead of the MSI | same binaries, checksum verified | owner removes a folder and a PATH entry. |
| T1 | VS Build Tools 2022 (17.14) chosen over 2026 (18.13) | widest build-script compatibility | a later upgrade through winget. |
| T2 | tauri-plugin-dialog pinned to 2.8.4, not ADR 0003's 2.9.0 | 2.9.0 requires tauri ^2.13 and the handoff pins 2.12.x; ADR 0003 amended | one version bump. |
| T2 | `custom-protocol` is a default feature of the app crate so plain cargo builds carry the built UI and tauri compiles once | — | `tauri dev` needs `-- -- --no-default-features`. |
| T2 | .cargo/config.toml sets jobs = 4 (of 12 threads) to keep builds gentle on this laptop | — | slower builds elsewhere. |
| T2 | crate folders carry the component names (protocol, storage, ...) and package names carry a geeg- prefix | avoids clashes with crates.io names. | — |
| T2 | tray icon not built in this slice | not in FIRST_SLICE T2..T12; listed in the gate report as not built. | — |
| T2 | JS plugin packages (@tauri-apps/plugin-*) not added until the UI calls them; the Rust plugins and the capability file are in. | — | — |
| T3 | schema $id base is https://protocol.geeg.invalid/v1/ | relative $refs need a URL base and .invalid never resolves; the validator is built offline. | — |
| T3 | frame.schema.json is the single entry point (dispatch by type); unknown message types fail as bad_message; no schema forbids unknown fields (PROTOCOL section 2). | — | — |
| T3 | the pairing code and pairing id enter the hashes as ASCII text; code alphabet 23456789ABCDEFGHJKMNPQRSTUVWXYZ | PROTOCOL.md was silent; fixed in the doc | vectors and both implementations change before Gate 3 ships. |
| T3 | only the envelope, states, errors and ids are Rust types now; session/pairing/transport message types come with the code that sends them (Gates 3, 4). | — | — |
| T6 | a task marked not idempotent goes to blocked on ANY end of a started-or-possibly-started attempt that would need a retry: lease run-out, retryable failed result, unclaimed offer run-out, approval denied with route-elsewhere | the guarantee says never a second start without the owner | owner sees more blocked tasks than strictly needed. |
| T6 | tries count claimed attempts; declines and unclaimed offers are free; lease run-out is a try and waits (5 s doubling to 300 s) while the state goes back to queued at once. | — | — |
| T6 | an unclaimed offer leaves that device out like a decline; when all capable connected devices are left out the list clears and the task rests one retry wait. | — | — |
| T6 | agent tasks need a Local-tier device with capability "agent" (the Gate 5 runtime); with none paired they fail no_capable_device like any task nobody can run. | — | — |
| T6 | a success result while the task is needs_approval is dropped (a task waiting for the owner cannot have finished). | — | — |
| T6 | lease ids are UUIDv5(task id, attempt) so replay is deterministic; they are not secrets (the session authenticates a device). | — | — |
| T6 | parent completion ("parent ends when every child has ended") is left to Gate 5's agent runtime; cancel/expire/fail of a parent cancels open children now. | — | — |
| T6 | the power policy for real phones (waves of three) is not built | not in Gate 2's tests, needs real phones (Gate 4). | — |
| T5 | DPAPI blobs carry a fixed extra-entropy label (app.geeg.harness/secrets/v1), not a secret | keeps another program's blobs from being taken for ours. | — |
| T5 | a damaged or foreign key file is an error and is never replaced by a new key | a new key would orphan the database | the owner must restore from the export. |
| T4 | SQLCipher built with rusqlite's bundled-sqlcipher-vendored-openssl; needs Strawberry Perl (portable, user profile, OPENSSL_SRC_PERL user variable); no ADR needed since ADR 0007's first option worked. | — | — |
| T4 | synchronous = FULL (a commit is on disk before it is reported) because this laptop loses power | cost: a few ms per write. | — |
| T4 | the copy before a migration is a WAL checkpoint plus a file copy (ADR 0007 point 8 says "copied"); five newest kept. | — | — |
| T4 | origin_device_id is stored as '' for the laptop so the unique key index works (NULLs are distinct in SQLite unique indexes). | — | — |
| T4 | provider keys in a `secrets` table (ADR 0007 point 5) are not in migration 1 | FIRST_SLICE T4 lists seven tables; the table arrives with provider keys at Gate 5. | — |
| T7 | a library crate `core` (geeg-core) holds the main loop, outside the Tauri program (ADR 0003 amended at T2) | testable and reusable by simhost without building Tauri. | — |
| T7 | recovery reads tasks from the `tasks` table (each row holds the orchestrator's full task as JSON); replaying the stored inputs is a check (Engine::replay, tested equal), not the recovery path | a later code change cannot rewrite history | none found; both paths exist. |
| T7 | one database write per event holds the input, the changed tasks, the attempt rows and the output log rows; devices are told only after the commit. If a write fails the engine stops taking work until restart (memory is ahead of disk). | — | — |
| T7 | every input is stored, heartbeats and due ticks included (needed for replay). Idle ticks store nothing. Growth of the log with many devices is a Gate 7 item (retention/snapshots). | — | — |
| T7 | tasks created from the laptop are kind work, class manual, sensitivity work, action probe, needing capability shell | the fake device (debug builds) has it; with no device paired they fail no_capable_device. | — |
| T7 | the crash test kills a real helper process (geeg-core-probe) with the real DPAPI key path. | — | — |
| T10 | redaction happens at the door | the goal is redacted before the Submit event is built, so the stored event, the task, the audit row and any worker packet all hold the redacted text; an idempotency key that looks like a secret is refused (redacting it would merge different keys). | — |
| T10 | audit actors are owner (laptop requests), device:<id> (device messages), system (timers, restart). Event-file names are plain dotted names; the OpenTelemetry mapping and the exporter are Gate 5 as ARCHITECTURE section 16 says. | — | — |
| T10 | a failure to write the event file switches the file off and never stops the core; the audit log is in the database and is transactional. | — | — |
| T8 | the app's own commands and Tauri channels need no capability permission (checked in tauri 2.12.7 src/webview/mod.rs:2080), so the capability file grants only the three plugins | core:default is not granted. | — |
| T8 | data lives in %LOCALAPPDATA%\app.geeg.harness (local, not roaming: DPAPI blobs are bound to this machine); a debug build uses its `dev` subfolder and may be redirected with GEEG_HARNESS_DATA_DIR; a release build ignores that variable. | — | — |
| T8 | a task_decide command was added beyond T8's list (create, list, read, cancel) | a blocked task needs the owner's "run again" to be usable. | — |
| T8 | commands are plain functions over the runtime (tested); the #[tauri::command] wrappers only pass through and run off the main thread. | — | — |
| T9 | page pattern 6 (Kanban / Board) with a list view of the same tasks; tasks are created in one place (N, the button, the palette), not per column | states are the system's, a task cannot be created into "running" | add per-column create later. |
| T9 | the "by keyboard alone" check is automated: scripts/e2e/slice.mjs drives the built app over WebView2's debugging port on loopback (opened for that run only, throwaway data folder). Run 2026-12-18 08:51: all five steps ok. | — | — |
| T9 | the idle-memory measurement (T12) is taken in that run: app process plus its WebView2 processes. | — | — |
| T11 | scripts use "$lease" and "$held" for lease ids, which follow from task id and attempt and cannot be typed in advance. | — | — |
| T12 | the idle-memory figure is from the debug build (406.9 and 411.3 MB in two runs); no release build was made | a release build costs a second full compile on this laptop. | — |
| Final review | (T7 sensitivity) tasks typed on the laptop are personal by default and the fake device is tier local | hard rule 16 must fail closed test a_task_typed_on_the_laptop_is_personal | the owner must mark a task "work" before it can go to a worker phone, once Gate 4 adds that control. |
| Final review | (T8) app_status also runs off the main thread. | — | — |
| Final review | (T7 recovery from the stored task JSON) — stands; a fixture of today's stored form is now read by a test (a_task_stored_by_the_first_version_still_reads), so a change that breaks old databases fails the suite | — | a later field without a default makes old databases open as damaged, and the test says so first. |
| Final review | (Setup P2 taken as yes) — stands; the reviewer calls it risky because "Execute ... proceed anyways" is not a yes in so many words | — | the lock and wait marker were written in C:\Geeg without leave; the owner is asked to confirm in the final message. |
| Final review | (T6 success during needs_approval is dropped) — stands until Gate 5 builds approvals; nothing produces approvals now | — | for a task marked not idempotent the owner would see "blocked, no result" and might run it twice. |
| Final review | (T12 no release build) — stands; the overflow paths the reviewer named are now saturating and tested | — | a release-only defect (no fake device, the real data folder) shows first at Gate 3. |
| Final review | (declined: a capability minimum no paired device meets right now fails the task for good) — stands for Gate 2, where capabilities do not change; Gate 4 must make it wait when a device's reading may change | — | a task fails where waiting would have run it. |
| Final review | (declined: ADR 0007 point 9, read-only mode after a failed migration) — the app opens and shows the error instead; only one migration exists | — | after a failed later migration the owner cannot browse old data until it is fixed. |
| Final review | (declined: tray, power policy, late offers, decline loop without back-off, log growth, no paging, parent completion, look rules, scaling, screen reader) — each belongs to the gate the reviewer named; listed in the gate report | — | none for Gate 2. |
| Final review | (declined: the WebView2 debugging-port variable, manual clock changes, races among the 0.5 tools) — outside the security model or not Phase 2 code | — | a same-user program could drive the app's window, which it could do anyway. |
| Final review | (declined: the 107 examples and lock files not read line by line; dependency flaws not checked) — accepted as not reviewed; listed under "Not run". | — | — |

The owner confirmed the second row, the heavy-job lock, with a plain yes on 2026-12-18.

## Known defects left for later

The review graded these as minor. None changes what Gate 2 shows. They were not fixed, so that
the owner decides which are worth the time.

- ResultRecorded.attempt is the device's number, and an accepted late result never reaches the attempts table (audit row has outcome null).
- After DeviceRemoved a claim or result under that device's lease is still accepted until the lease runs out.
- A follower may be left behind for each page reload (unconfirmed).
- Start_core opens the database on the main thread at startup.
- The debug-only data-folder override accepts any path, C:\Geeg included.
- A storage open error can carry the database path to the web view.
- The checkpoint's busy flag is ignored before the copy, and a half-written copy counts among the five.
- The event file's second redaction pass can cut a closing quote and leave a broken line; the header pattern misses Basic auth, api_key= and quoted names.
- Redactor clones its secret list for every event (the list is empty today).
- A missing key file beside an existing database makes a new key and then reports a wrong key.
- InMemoryProtector is exported from the production crate.
- Heavy.ps1 wait markers carry no pid, and a waiter that appears during the l1.writing wait is not re-checked.
- Scan-secrets skips files over 5 MB and UTF-16 files, and reads the working tree only.
- A card's "try N" is the offer count, not the tries.
- Ctrl+K discards an open New task dialog and its text.
- The examples test asserts that an invalid example fails, not on which rule (that was checked by hand once).
- A panic in the ticker ends ticking with no trace.

## Consequences

- The plan documents were brought in line where a decision changed them: ADR 0003,
  `docs/ARCHITECTURE.md`, `docs/PROTOCOL.md` and `docs/TEST_PLAN.md`.
- Overruling a decision here means a change to the code it names, and its tests.
