# Test plan

This document says how Phase 2 is tested: the commands for each module, the rules every test
follows, the tests each gate must add, and how heavy jobs are run on this laptop. It follows the
handoff (`docs/ARCHITECT_HANDOFF.md`, sections 14 and 15).

The plan commit contained documents only. Since then the Phase 1 tests were run for the baseline
(`docs/TEST_BASELINE.md`: 174 run, all passed), and Gate 2's tests were written and run
(`docs/GATE2_REPORT.md`).

## 1. Rules for every test

1. No test uses a real key, and no test calls a real host. Every base address can be injected.
   A test server on the loopback address is not a real host.
2. The orchestrator's tests use a virtual clock. They never sleep.
3. Each change ends with its module's tests green and one git commit.
4. The tester (`tester/`) is not a unit test. Its own tests are: they need no key and no network.
5. `clean` is never run, in any build tool. That is a house rule of this laptop
   (`CONFLICT_MAP.md`, row E8).
6. Nothing under `app/` changes. A check compares `app/`, `docs/SPEC.md` and `docs/DECISIONS.md`
   with `main` at every gate and fails on any difference.

## 2. Commands

| Module | Command | Covers |
|---|---|---|
| `app/` | `gradlew testDebugUnitTest` | The Phase 1 tests, unchanged |
| `mobile/devicebridge/` | `gradlew :mobile:devicebridge:test` | The bridge's JVM tests. With `-Pgeeg.probe=<path>` also the bridge against the laptop's listener; `scripts/check.ps1` passes it, as the step `bridge` |
| The Cargo workspace (`laptop/`, `swarm-worker/`) | `cargo test --workspace` | The Rust core, the worker, `geeg-simhost` |
| The same | `cargo fmt --check` and `cargo clippy --workspace` with warnings as errors | Format and lint |
| `laptop/` UI | `npm test` | Component tests |
| `tester/` | `pytest` | The simulator, the graders, the ledger client |
| The built app | `scripts/check.ps1 -E2e` | By keyboard, on the real window: the five steps of the first slice, and then a stand-in phone that pairs, signs in, sends tasks, has an approval answered and is unpaired |
| Everything | `scripts/check.ps1` | All of the above but the last, in order, through the heavy-job wrapper |

The UI tests use Vitest and React Testing Library. Their versions are pinned at Gate 2, with the
rest of the Node packages.

The `java` on this laptop's PATH is Java 8. The wrapper sets `JAVA_HOME` to the JDK 17 folder for
every Gradle run.

No continuous integration is planned. `main` has no workflow folder, and the checks run on this
laptop through `scripts/check.ps1`.

`scripts/check.ps1` also refuses a commit that contains a string shaped like a provider key, or a
file with one of the names the 0.5 code uses for credentials: `keys.json`, `paid_keys.json`,
`admin.token`, `agent-test.token`, `laptop.json`, `discord.json`, `webgate_tokens.json`,
`worker.json`, `geeg_workers` and `key.dat`. Phase 2 reads none of those files and does not use
those names for its own.

## 3. Heavy jobs on this laptop

The laptop also runs the 0.5 system. Its house rule is that every build or test run is a heavy
job, and only one heavy job runs at a time. The laptop's own record counts eight sudden power cuts
on 2026-12-16 and says they led to this rule (`CONFLICT_MAP.md`, row E2).

Phase 2 follows it. Every Gradle, Cargo and npm build, and every tester run, goes through one
wrapper, `scripts/heavy.ps1`. The wrapper is written at Gate 2 from the procedure in the 0.5
line's `AGENTS.md`:

1. If another job holds a lock less than 45 minutes old, wait for it to clear. While waiting,
   write the wait marker, `heavy.wait`.
2. Wait up to 60 seconds for the laptop model's writing marker, `l1.writing`, to go away. If the
   marker is more than 10 minutes old, report it as stale. Never delete it.
3. Write the lock, `heavy.lock`, with who holds it, what for, when, the process id and the
   process's start time. Then run one job.
4. Stop the Gradle daemon after a Gradle job, also when the job fails.
5. Delete the lock, also when the job fails.

Two more parts of the rule apply. A hold is kept to about ten minutes. And no request goes to the
laptop's own model while a build or test run is going.

Following the rule writes two files in `C:\Geeg`: the lock, and the wait marker while a job
queues. This work was told not to change that folder, so the owner was asked at the plan gate, and
said to go ahead on 2026-12-18. Phase 2 follows the house rule exactly and writes nothing else
there. It is the only way the farm's own jobs can see a Phase 2 job.

A Cargo job that passes its ten-minute hold is stopped and started again after a short rest: Cargo
keeps what it has compiled. The first build of the whole Rust workspace took 146 seconds here. One
job cannot be split: the first build of SQLCipher's OpenSSL, which took 10 minutes 21 seconds in
one hold. It is not repeated while the `target` folder stays.

## 4. The Phase 1 baseline

Before any Phase 2 code is written, the Phase 1 tests are run once on `main`, at commit `00de91b`,
through the wrapper. The result goes into `docs/TEST_BASELINE.md`: the command, the commit, the
number of tests run, and how many passed, failed or were skipped.

That file is what "Phase 1 tests still pass" is measured against at every later gate: the same
tests, all still passing.

If the baseline is not green on a clean `main`, that is reported before anything else is built. It
is not fixed inside `app/` without the owner's approval.

## 5. Tests each gate adds

The first line of each gate is what the handoff requires. The rest is what the design needs.

### Gate 2: laptop brain skeleton

Required: tests for queue, lease, retry and idempotency.

| Area | Tests |
|---|---|
| Queue | Order by priority, then by age. A task waits in `created` until what it depends on has succeeded. A failed dependency fails the task. A graph with a cycle is refused. Cancel takes a task out |
| Lease | Issue, renew by heartbeat, run out after the lease plus the laptop's extra wait. An offer nobody claims returns to the queue. A result under an old lease is recorded and dropped |
| Retry | Tries are counted. The wait starts at 5 seconds and doubles up to 300. An error that cannot be retried fails at once. No tries left means `failed` |
| Idempotency | The same key twice gives one task. A lease that runs out on a task marked not idempotent gives `blocked`, not a second start |
| The guarantee | Seeded random sequences of events never give two live leases for one task, two accepted results, or a second start without the owner |
| Storage | A fresh database, reopening it, a wrong key failing cleanly, migrations running once, and a marker string that cannot be read in the file |
| Secrets | A round trip through DPAPI. The stored blob differs from the secret. The type that holds a secret prints as redacted |
| Restart | The process is stopped in the middle of a task, and the state comes back. Replaying the stored events gives the same state |
| Web view | The capability file grants dialog, notification and global shortcut, and nothing else |
| UI | The palette opens by keyboard. The board shows every state. The empty, loading and error states render |

### Gate 3: N30 bridge

Required: tests for pairing, auth, revocation and the offline queue; an end-to-end test in which
the N30 sends a task and the laptop receives it; Android 14 foreground-service behaviour confirmed
on the real N30.

| Area | Tests |
|---|---|
| Pairing | The fixed vectors give the same check string and keyed hash in Rust and in Kotlin. A wrong code fails and uses the code up. An expired code fails. A second pairing is refused while one is open. A changed certificate or key changes the check string |
| Auth | A valid proof is accepted. A signature from another key is refused. A proof replayed against a new challenge is refused. An unknown device gets `not_paired` and nothing else. On the phone, a certificate that does not match the pin ends the connection |
| Revocation | Unpairing deletes the key, closes the session and writes an audit row. The next `hello` is refused. The device's leases run out and its tasks return to the queue |
| Offline queue | A task submitted offline arrives once after reconnecting. A repeated delivery gives one task. An approval answer sent late gets the stored result back |
| Chat path | A test fails if any chat package imports the bridge |
| End to end, automated | The laptop's listener is started on the loopback address with a throwaway database, and the bridge's protocol client runs against it from a JVM test. This stage is run by `scripts/check.ps1`, not by `gradlew testDebugUnitTest` |
| End to end, on the phone | The real N30 pairs, sends a task, and the laptop shows it. Done by hand, with the owner, and recorded in the gate report |
| Foreground service | Checked on the real N30, with the Android version read from the phone |

The Android Keystore does not exist in a JVM test. The bridge's identity key sits behind an
interface, and JVM tests use a P-256 key held in memory. The Keystore itself is exercised on the
phone.

As built at Gate 3 (ADR 0011, "Amended at Gate 3"; ADR 0014):

- The bridge is a plain Kotlin library, so its tests are `gradlew :mobile:devicebridge:test`,
  not `testDebugUnitTest`. The Phase 1 command and its count are unchanged.
- "End to end, automated" has two runs. The Kotlin bridge runs against `geeg-listener-probe`, the
  laptop's real core and listener in a throwaway folder; `scripts/check.ps1` fails if that test
  was skipped. And the built app is driven by keyboard while a stand-in phone, written in Node,
  works with it over TLS, which shows the laptop's own screens.
- The two rows that need the real N30, "End to end, on the phone" and "Foreground service",
  are not done. They wait until the bridge is inside an app on the phone.

### Gate 4: worker phones

Required: tests for capability matching, lease expiry, duplicate delivery and artifact integrity.

| Area | Tests |
|---|---|
| Capability matching | Required and forbidden capabilities, and minimums. No `personal` task reaches a worker. Hours, battery, heat and free slots are respected. No capable device paired fails the task. A capable device that is offline makes it wait |
| Lease expiry | A worker that cannot renew stops the task's process. A worker waking from sleep checks its leases first. The laptop requeues within one heartbeat interval |
| Duplicate delivery | A repeated offer returns the recorded result and starts nothing. A repeated result is accepted once |
| Artifact integrity | Upload, resume after a break, a wrong hash refused and audited, an oversized artifact refused, a download verified |
| Action ledger | Every action has an entry. Each entry reaches the audit log once. The file is only appended to |
| Worker packet | It carries only the listed fields |
| On a real phone | The worker runs inside Termux. Its clock is checked through a period of sleep (`docs/PROTOCOL.md`, section 8). It is tried with Shizuku present and absent, and after a reboot |

As built at Gate 4 (ADR 0015):

- Capability matching, readings and the power policy are orchestrator tests
  (`laptop/crates/orchestrator/tests/policy.rs`), and the seeded random test of the guarantee
  now also runs with device policies, readings that change and, for odd seeds, the power policy.
- The laptop's side of offers, claims, results, progress, the ledger and who may send or fetch
  an artifact are core tests (`laptop/crates/core/tests/workers.rs`), frame by frame.
- Artifact integrity over the wire is a listener test (`laptop/crates/transport/tests/
  artifacts.rs`): parts, going on after a break, a wrong hash refused and audited, a size limit,
  a missing or wrong token.
- The worker is tested on Windows against the laptop's real core and listener in one process,
  over real TLS (`swarm-worker/tests/end_to_end.rs`): pairing, a task routed to the worker and
  its file coming back checked, the ledger in the audit log once, the replay equal to memory, a
  lease that runs out stopping the task's processes, unpairing. Its own parts have unit tests.
- The eight-worker fan-out with two failures is a simulator case
  (`laptop/crates/simhost/cases/fan-out-eight-workers.jsonl`), run twice for the same trace.
- The worker is built for `aarch64-linux-android` with the NDK; the row "On a real phone" is
  not done: no worker phone is named for Phase 2.

### Gate 5: agent runtime and tools

Required: tests for permission modes, approval violations and tool audit.

| Area | Tests |
|---|---|
| Permission modes | A read-only tool runs without asking. A side-effect tool asks. Grants for once, for the session and for a task class each cover what their name says and nothing more. A request left for 15 minutes counts as denied |
| Approval violations | Every built-in side-effect tool, and an MCP tool with the default class, is shown not to run without an approval or a grant. A tool whose server calls it read-only is still side-effect until the owner says otherwise. An answer from a worker phone is refused |
| Tool audit | Each call has one audit row with its tool, class, redacted arguments and result reference. A fake key placed in the arguments appears nowhere |
| Shell | A command starts in the workspace. The file tools refuse a path outside it, including through a link. The warnings for outside paths, network use and elevation appear |
| Agent loop, with the fake model | A checkpoint after each step. Resuming after a restart. Cancel between steps. The turn limit. Spend past a cap asks for approval. Compaction keeps the full steps in the database. The subagent depth limit |
| Models | A missing model fails the run, and no other model is called |
| MCP | A server whose version differs from its pin is not started |
| Real provider | One run against the real host, by hand, with the owner's key, recorded in the gate report. It is not a unit test |

As built at Gate 5 (ADR 0016):

- Permission modes, grants, the classes of the built-in tools and of MCP tools, the workspace's
  borders (a junction to outside included), the file tools, the shell (its folder, exit code,
  time limit, cancel, scrubbed environment) and the approval card's warnings, and MCP servers
  pinned to a version, are tool-registry tests (`laptop/crates/tool_registry/tests/tools.rs`),
  with a stand-in MCP server (`geeg-fake-mcp`).
- The agent loop with the fake model is an agent-runtime test (`laptop/crates/agent_runtime/
  tests/runs.rs`): a checkpoint after each step, going on from a checkpoint without repeating a
  call, cancel, the turn limit, spend past a cap, compaction keeping the full steps, a missing
  model, the conversation only ever added to with the system prompt and tools unchanged.
- The same through the core, with runs on their own threads as in the app, is a core test
  (`laptop/crates/core/tests/agents.rs`): a read-only tool without asking and with one audit
  row; a side-effect tool waiting and running on the owner's yes; no built-in side-effect tool
  running without an approval or a grant; grants for the session and for a task class, and one
  withdrawn; a request left unanswered counting as denied; a fake key in the arguments appearing
  nowhere kept; a run waiting for the owner going on after a restart; a side-effect call
  interrupted by a stop not run again; cancel; spend past the daily cap; a missing model; the
  subagent depth limit; work for phones as child tasks.
- The model client is tested against the official SDK's own test double, so the SDK's code runs
  and nothing leaves the laptop (`laptop/crates/model_gateway/tests/gateway.rs`).
- "An answer from a worker phone is refused" is the Gate 3 approvals test.
- The row "Real provider" is not done: it needs the owner's key.

### Gate 6: tester

Required: tests for the simulator and the scoring. The tester itself is not a unit test.

| Area | Tests |
|---|---|
| Simulator | The same scenario, seed and configuration give the same trace, byte for byte. One fault of each category at each level shows in its trace |
| Graders | Each tier 1 and tier 2 check has one trace that passes it and one that fails it |
| Ledger | With a fake model: reserve, settle, and refusal at the cap. No call follows a refusal |
| Isolation | Only one module imports the SDK. The production database is never opened. Any host but `api.anthropic.com` is refused. A fake key appears in no trace |
| Statistics | The bootstrap interval is checked on data with a known answer |

Then the real run, which is not a unit test: the baseline, the calibration against the owner's
labels, and one optimizer pass that applies nothing (`docs/HARNESS_PLAN.md`).

### Gate 7: hardening

Required: a restart persistence test; backup, export and import; a Windows UI check; the final
report.

| Area | Tests |
|---|---|
| Restart | With tasks in every state, approvals waiting, a paired device, artifacts and memory entries: the process is killed, not closed, and after a restart everything is as it was |
| Backup | Backup and restore under the same Windows account. Export and import, there and back. The export contains no secret |
| Windows UI | A checklist over the nine screens: a pass with the keyboard only, the empty, loading and error states, and the look rules of handoff section 12, at 100 and 150 percent scaling. Screenshots are kept with the report |
| Regression | The frozen scenario set, as a `deterministic` run |
| Memory | The running app against the budgets in `docs/ARCHITECTURE.md`, section 18 |

How much of the Windows UI check can be scripted is decided at Gate 7. Tauri's WebDriver tool was
not checked for this version, so the plan does not rely on it.

As built at Gate 7 (ADR 0018):

- Restart: `laptop/crates/core/tests/hardening.rs` runs its own test binary as the app, which
  builds a task in each of the ten states, two agent runs (one finished with an artifact and a
  grant, one waiting for the owner), memory entries and two paired phones, and is killed. The
  reopened app shows the same tasks, approvals, devices, artifacts, runs, grants and memory; its
  log replays to the same state; the waiting run goes on when approved.
- Backup, export and import: the same file, and `laptop/crates/storage/tests/exchange.rs` (a whole
  encrypted snapshot; every row out and back; nothing stored from a bad row; the list of exported
  tables), and the app's commands in `laptop/src-tauri/tests/data.rs`.
- Windows UI: `scripts/e2e/uicheck.mjs`, over WebView2's debugging port. Each screen is reached by
  keyboard and captured at a device scale of 1 (1280 x 800) and 1.5 (1280 x 680, a 1920 x 1080
  screen at 150 percent); a Tab pass checks every stop shows the focus; every element's computed
  style is checked against the look rules; empty, loading and error states are captured. Windows'
  own scaling setting is not changed, so the title bar and the system dialogs are not covered.
- Memory: `scripts/e2e/agents.mjs` measures the app idle and with an agent run waiting for the
  owner.
- Regression: the frozen set as a `deterministic` run through `geeg-eval`, against the Gate 6
  baseline.

## 6. Standing tests

These run at every gate from the one that introduces them.

| Test | From |
|---|---|
| The Phase 1 tests pass as in the baseline, and `app/` is unchanged | Gate 2 |
| A fake key fed through every path appears in no log, trace, event, error message or audit row | Gate 2 |
| Every file in `protocol/v1/examples/valid` passes its schema and every file in `examples/invalid` fails, in Rust | Gate 2 |
| The same, in Kotlin | Gate 3 |
| The web view's capability file has no SQL, file, shell or HTTP access | Gate 2 |
| No chat package imports the bridge | Gate 3 |
| A worker packet carries only listed fields, and no `personal` task reaches a worker | Gate 4 |
| A missing model fails the run and nothing else is called | Gate 5 |
| The tester's mode never opens the production database | Gate 6 |

## 7. Real phones

- Connected tests and installs are for the new modules only. `app/` keeps the Phase 1 rule: no
  adb, no install, no connected tests.
- Nothing is installed on the N30 without the owner's yes. The laptop's house rule gives the N30
  to one thread of work, and Phase 2 is not that thread (`CONFLICT_MAP.md`, section E).
- A worker phone is used only when the owner has named it for Phase 2.
- Phase 2 uses the `adb` program the farm already uses and never starts a second adb server.
- When several real phones start work, the power policy applies (`docs/ARCHITECTURE.md`,
  section 7).

## 8. What a gate report shows

Each gate ends with a short report: the decision, the evidence and the next step. The evidence is
the commands that were run, the commit they ran on, and the counts of tests passed, failed and
skipped. A test that was not run is listed as not run.
