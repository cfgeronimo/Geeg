# First slice: task breakdown

This is the task breakdown for the first vertical slice of Phase 2, for the project manager. The
slice is Gate 2 of the handoff (`docs/ARCHITECT_HANDOFF.md`, section 14): the laptop brain
skeleton.

The owner approved the plan gate on 2026-12-18, and this slice was built that day.
`docs/GATE2_REPORT.md` has the result. The text below is the plan as it was approved.

## 1. What the slice shows when it is done

On the laptop, with no phone involved:

1. The app starts and shows the task board.
2. From the command palette, the owner creates a task.
3. The task moves through `created`, `queued`, `assigned`, `running` and `succeeded`, served by a
   built-in fake device.
4. A task whose fake device stops answering loses its lease and is tried again.
5. The app is stopped in the middle of a task, started again, and the task is still there and
   finishes.

The slice is vertical: it goes from the screen through the Rust core to the encrypted database and
back. It covers every line of Gate 2.

| Gate 2 line in the handoff | Task |
|---|---|
| Tauri app builds and launches | T2 |
| SQLite schema and migrations | T4 |
| Windows DPAPI adapter | T5 |
| Task queue with lifecycle, lease, retry and idempotency | T6, T7 |
| Command palette and task inbox | T8, T9 |
| Tests for queue, lease, retry and idempotency | T6 |

## 2. How the work is split

- The architect designs and builds every task. The project manager does not re-plan the
  architecture (handoff section 17).
- Testing and debugging can be handed to the project manager's testers. Each handoff carries the
  artifact, the failing symptom and the expected behaviour, not the whole repository.
- Each task ends with its tests green and one git commit on a `phase2/` branch.
- Every build and test run goes through the heavy-job wrapper (`docs/TEST_PLAN.md`, section 3).

## 3. What the owner is asked first

| # | Question | Default |
|---|---|---|
| P1 | Is `main` the base for Phase 2, with the 0.5 line left as it is? | Yes (ADR 0005) |
| P2 | May Phase 2 follow the laptop's heavy-job rule, which writes a lock file and a wait marker in `C:\Geeg`? | Not assumed. See below |
| P3 | May Rust, Node.js and the Microsoft C++ build tools be installed on this laptop? | Yes. The build-tools installer needs the owner at the keyboard |

Approving the plan gate accepts the defaults for P1 and P3.

P2 is not assumed. The owner told this work not to change `C:\Geeg`, so the lock is taken only
after a yes. Until then no build and no test run starts, which means T0 cannot start. The
recommended answer is yes: the lock is the only way the farm's own jobs can see a Phase 2 job, and
the rule exists because of the power cuts of 2026-12-16 (`docs/TEST_PLAN.md`, section 3).

Questions for later gates are in `docs/PHASE2_SPEC.md` and ADR 0011. They do not hold up this
slice.

## 4. Tasks

### T0. Phase 1 baseline

- What: run `gradlew testDebugUnitTest` once on `main` at commit `00de91b`, through the heavy-job
  procedure, with `JAVA_HOME` set to JDK 17. Write `docs/TEST_BASELINE.md`. No code changes.
- Depends on: P2.
- Done when: the file records the command, the commit, and how many tests ran, passed, failed and
  were skipped. If the run is not green, work stops and the result is reported.

### T1. Toolchain

- What: check free space on drive C: first. Install Rust through rustup, the Microsoft C++ build
  tools, and Node.js in the version Vite's package says it needs. WebView2 is already installed.
  Write `docs/TOOLCHAIN.md` with every version.
- Depends on: P3.
- Done when: `rustc`, `cargo`, `node` and `npm` print their versions, and those versions are in
  the file.
- Note: 27.7 GB was free on 2026-12-18. What the installs and a first build need was not measured.
  The default is to stop and ask if less than 15 GB is free.

### T2. Skeleton

- What: the Cargo workspace at the repository root, with `rust-toolchain.toml`. The Tauri app in
  `laptop/`, with Tauri pinned exactly: crate 2.12.7, command-line tool 2.12.6, API package
  2.12.5. The React, TypeScript and Vite front end. Empty crates for each component in
  `docs/ARCHITECTURE.md`, section 4. `scripts/heavy.ps1` and `scripts/check.ps1`. New lines in
  `.gitignore` for the Rust and Node build folders.
- Depends on: T1.
- Done when: the Rust build and the front-end build both pass, a window opens, and both lock files
  are committed.

### T3. Protocol schemas

- What: the thirteen schema files of `docs/PROTOCOL.md`, section 16, in `protocol/v1/`. Valid and
  invalid examples for each. Fixed test vectors for the pairing values. The `protocol` crate,
  which loads the schemas and checks messages against them.
- Depends on: T2.
- Done when: a test passes every valid example and fails every invalid one, and the pairing
  vectors give the expected check string and keyed hash.
- Note: writing the schemas is expected to find gaps in `docs/PROTOCOL.md`. Each gap is fixed in
  that document in the same commit.

### T4. Storage

- What: opening and creating the SQLCipher database. A migration runner. The first migration:
  `tasks`, `task_deps`, `attempts`, `events`, `audit`, `settings` and `config_versions`.
- Depends on: T2.
- Done when: tests pass for a fresh database, reopening it, a wrong key failing cleanly,
  migrations running once, and a marker string that cannot be read in the file.
- Risk: building SQLCipher on Windows is the slice's main build risk. It was not tried, and it may
  need extra build tools. If it cannot be built, that is recorded in a new ADR before anything
  else is used.

### T5. Secrets

- What: the DPAPI adapter behind an interface, with an in-memory fake for tests. The database key,
  made on first start and wrapped by DPAPI. A type for secrets whose printed form is redacted.
- Depends on: T2.
- Done when: tests pass for a round trip through DPAPI, the stored blob differing from the secret,
  and the first fake-key test: a fake key fed through the code appears in no log or error.

### T6. Orchestrator

- What: the task state machine as plain code with no input or output: `docs/ARCHITECTURE.md`,
  sections 6 to 8. States, dependencies, the queue, routing among fake devices, leases, retries,
  duplicates and cancel.
- Depends on: T3.
- Done when: the Gate 2 tests in `docs/TEST_PLAN.md`, section 5, pass with a virtual clock: queue,
  lease, retry, idempotency, and the three-part guarantee under seeded random events.

### T7. Core loop and persistence

- What: the loop that feeds events to the orchestrator and stores each event before acting on it.
  A one-second tick. Recovery on start. A built-in fake device, in debug builds only.
- Depends on: T4, T5, T6.
- Done when: tests pass for a process stopped in the middle of a task, and for replaying the
  stored events to the same state.

### T8. Commands and the event channel

- What: Tauri commands to create, list, read and cancel tasks. A channel that streams task events
  with sequence numbers. The web view's capability file and content policy.
- Depends on: T7.
- Done when: the command handlers have tests, and a test fails if the capability file grants
  anything beyond dialog, notification and global shortcut.

### T9. The first screens

- What: the app shell, the command palette, and the task inbox and board with one column per
  state. Real empty, loading and error states. The look rules of handoff section 12: system fonts,
  a neutral palette with one accent colour, 1 px borders, keyboard first.
- Depends on: T8.
- Done when: component tests pass, and the five steps in section 1 work by keyboard alone.

### T10. Telemetry and audit, first version

- What: structured events as JSON Lines, passed through redaction before they are written. Audit
  rows for task events.
- Depends on: T7.
- Done when: the fake-key test covers the event file and the audit table.

### T11. Simulation host, minimal

- What: `geeg-simhost`, driving the orchestrator over standard input and output with a virtual
  clock, for two cases: a happy path and a lease that runs out.
- Depends on: T6.
- Done when: both cases run from a script and give the same output twice.
- Note: this task may move to Gate 6 if the slice runs long. Nothing else in the slice needs it.

### T12. Slice check and report

- What: everything through `scripts/check.ps1`. The idle app measured against the 600 MB budget in
  `docs/ARCHITECTURE.md`, section 18. A Phase 2 section in the root `README.md`. The gate report.
- Depends on: all the others.
- Done when: the report gives the decision, the evidence and the next step, and lists any test
  that was not run as not run.

## 5. Order

```
P2 -> T0
P3 -> T1 -> T2 -> T3 -> T6 -> T7 -> T8 -> T9 -> T12
               -> T4 -------^     -> T10
               -> T5 -------^
                     T6 -> T11
```

T3, T4 and T5 do not depend on each other. Only one heavy job runs at a time on this laptop, so
they are still built one after another.

## 6. What the testers check

- The five steps in section 1, by hand, on the built app.
- That `app/`, `docs/SPEC.md` and `docs/DECISIONS.md` are unchanged from `main`.
- That the Phase 1 tests give the same result as `docs/TEST_BASELINE.md`.
- That the database file, the event file and the app's log contain no key and no readable task
  text. For the database, a search for a known task title in the raw file finds nothing.

## 7. Not in this slice

Pairing and any real phone (Gate 3). The worker (Gate 4). The agent runtime, model calls, MCP
tools, the shell and approvals (Gate 5). The tester (Gate 6). Backup, export and import (Gate 7).

The slice therefore needs no provider key, no network and no phone.

## 8. Open risks

| Risk | What happens |
|---|---|
| The Phase 1 baseline is not green on a clean `main` | Reported at once. Nothing in `app/` is changed without the owner |
| Disk space runs short during T1 or T2 | Stop and ask. `clean` is not an option on this laptop |
| SQLCipher will not build on Windows | A new ADR before anything else is used (T4) |
| The idle app is over 600 MB | Reported in the gate report with the measurement. The budget is a target, not yet a measured fact |
| A Phase 2 heavy job and a farm job collide | Prevented by the lock, if P2 is answered yes |
| The first build of the Rust app takes longer than the ten-minute hold the house rule allows | Not measured. It is run once, at a time the owner names, with the farm idle (`docs/TEST_PLAN.md`, section 3) |
