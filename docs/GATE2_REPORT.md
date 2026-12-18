# Gate 2 report: the laptop skeleton

Written 2026-12-18. Gate 2 is the first slice of Phase 2 (`docs/FIRST_SLICE.md`). This report gives
the decision, the evidence and the next step, as `docs/TEST_PLAN.md`, section 8, asks.

## Decision

Gate 2 is met. Every line the handoff lists for it is built and tested, on branch
`phase2/gate2-laptop-skeleton`. Nothing was pushed, and nothing under `app/` changed.

An independent review of the whole branch found two critical and ten important defects. All
twelve are fixed, each with a test that failed first, and the check was run again on the fixed
commit. The review is the last section of this report.

| Gate 2 line | Built in | Proved by |
|---|---|---|
| Tauri app builds and launches | `laptop/src-tauri`, `laptop/src` | The end-to-end run starts the built app and reads its window |
| SQLite schema and migrations | `laptop/crates/storage` | 28 tests: fresh database, reopening, wrong key, migrations once, a failed migration rolled back, a marker string unreadable in the file |
| Windows DPAPI adapter | `laptop/crates/secrets` | 23 tests, with real DPAPI round trips |
| Task queue with lifecycle, lease, retry and idempotency | `laptop/crates/orchestrator`, `laptop/crates/core` | 103 orchestrator tests under a virtual clock, 43 core tests |
| Command palette and task inbox | `laptop/src` | 33 component tests, and the end-to-end run by keyboard |
| Tests for queue, lease, retry and idempotency | `laptop/crates/orchestrator/tests` | `queue.rs` 23, `lease.rs` 21, `retry.rs` 10, `idempotency.rs` 17, and 300 seeded random stories checked for the three-part guarantee |

## Evidence

All of it is from `scripts\check.ps1 -E2e`, run at commit `0321eaf` on 2026-12-18 from 10:06 to
10:11, after the review's fixes. Every step passed. The same check had passed at `b19f205` before
the review.

| Step | Result |
|---|---|
| `guard` | `app/`, `docs/SPEC.md` and `docs/DECISIONS.md` are the same as on `main` |
| `secrets` | No key-shaped string and no 0.5 credential file name in the tree |
| `scripts` | 37 passed, 0 failed: the heavy-job wrapper 25, the secret scan 12 |
| `phase1` | 174 run, 0 failed, 0 skipped: the same as `docs/TEST_BASELINE.md`. The tests were executed again, not taken from the earlier run |
| `ui` | 33 passed, 0 failed. The type check and the build pass |
| `fmt`, `clippy` | Clean, with warnings as errors |
| `rust` | 257 passed, 0 failed. One more is not a test: it writes a fixture and runs only when asked |
| `e2e` | Five of five steps |

The Rust tests by crate: orchestrator 103, core 43, storage 28, protocol 24, secrets 23, the app's
commands and web-view policy 19, telemetry 13, simhost 4.

### The five steps of the slice, on the built app

`scripts/e2e/slice.mjs` starts the built program with a throwaway data folder and drives its window
with key presses. Its screenshots and report are in `.heavy/e2e/`, which is not committed.

| Step | What was seen |
|---|---|
| 1. The app starts and shows the task board | The window, the heading and ten columns |
| 2. A task is created from the command palette | `Ctrl+K`, "new", `Enter`, the goal, `Enter` made a card |
| 3. It moves through the states | created, queued, assigned, running, succeeded, read from the event file |
| 4. A task whose device stops answering is tried again | The lease ran out after 32 seconds, the task was queued again and succeeded on try 2 |
| 5. The app is stopped in the middle of a task | The process was killed while the task ran. After a restart the task was still there, still running, and finished on try 2 |

### Standing tests

| Test | Result |
|---|---|
| The Phase 1 tests pass as in the baseline, and `app/` is unchanged | Passed |
| A fake key fed through every path appears in no log, event, error or audit row | Passed in `secrets`, `telemetry`, `protocol` and `core`. A key pasted into a task's goal is removed before anything is stored |
| Every valid protocol example passes its schema and every invalid one fails, in Rust | Passed: 41 valid, 68 invalid. That each invalid one fails on the rule it was written for was checked by hand once; the test asserts only that it fails |
| The web view's capability file has no SQL, file, shell or HTTP access | Passed. It grants dialog, notification and global shortcut only |

### Were the tests able to fail?

Each of these was broken on purpose once, and the tests caught it:

- A task marked not idempotent retried by itself: caught by the seeded guarantee test.
- The laptop gave up a lease five seconds early: caught as two live leases for one task.
- A result under an old lease was accepted: caught.
- Changed tasks were not written to the database: 15 core tests failed.
- Heartbeats were left out of the stored log: the replay test and the crash test failed.
- The capability file and the content policy were loosened: 3 tests failed.

### Measurements

| What | Value |
|---|---|
| The idle app, one window, two finished tasks | 407, 411 and 414 MB in three runs, against a budget of 600 MB. The program itself is 48 MB; the rest is the six WebView2 processes |
| First build of the whole workspace | 146 seconds |
| First build of SQLCipher with its own OpenSSL | 10 minutes 21 seconds, once |
| The full check with the end-to-end run | About 4.5 minutes |
| Free space on drive C: | 16.0 GB, down from 24.3 GB. The `target` folder is 4.6 GB |

The memory figure is from a debug build. A release build was not made.

## Crashes

None. At the time of the final check the heavy-job journal had 188 entries and none unfinished.
The laptop did not lose power, and no job was stopped for running over its time. The laptop's own
model was never called.

Every build and test run took `C:\Geeg\heavy.lock`, as the 0.5 house rule asks, and the 0.5
system's own log shows the Phase 2 jobs between its own. The wrapper writes that lock, and the
wait marker `heavy.wait` while it queues, and nothing else in `C:\Geeg`.

Seven short runs went outside the lock by mistake: one `cargo test --no-run` and six runs of the UI
tests while they were being written, each under 30 seconds. The end-to-end runs were outside the
lock on purpose: they start the app and wait, and build nothing.

## Not run

- The five steps were not done by a person. The script sends real key presses to the real window,
  but nobody looked at it except through its screenshots.
- No release build, and so no measurement of one.
- The Windows UI check at 100 and 150 percent scaling. It is a Gate 7 item.
- No audit of the Rust or Node packages for known flaws. The Node packages were installed without
  running their install scripts.
- The UI was not tried with a screen reader.

## Not built, and why

| Item | Why |
|---|---|
| The tray icon, and keeping the core running when the window closes | Not in the slice. Closing the window stops the app |
| The power policy for real phones (waves of three) | It needs real phones. Gate 4 |
| The provider-key table (`secrets`) | No provider key exists before Gate 5 |
| The exporter for events, and the OpenTelemetry names | Gate 5, as the architecture says |
| Session, pairing and transport message types in Rust | They come with the code that sends them, at Gates 3 and 4. The schemas for all of them are written |
| A release build's fake device | By design. A release build has no device until Gate 3, and says so on every task |
| A control to mark a task as work for the phones | A task typed on the laptop is personal and stays on the laptop. Gate 4 adds the control |

## What the build changed outside the repository

Installed for the user: Rust 1.100.1, Node.js 26.15.1, Strawberry Perl 5.42.3 (portable), and
Visual Studio Build Tools 2022, which is a system install. The user PATH gained two entries and
the user variable `OPENSSL_SRC_PERL` was set. `docs/TOOLCHAIN.md` lists all of it and how to undo
it.

The web view keeps its own profile in `%LOCALAPPDATA%\app.geeg.harness\EBWebView`, made when
the window first opened. The core's own data folder there does not exist yet: every run so far
used a throwaway folder under the temp folder.

## Where the plan was changed

Each of these is a decision made during the build. The owner may overrule any of them. ADR 0013
has every decision, with what it costs if it is wrong; these are the ones that changed a document.

| Change | Where it is recorded |
|---|---|
| The dialog plugin is 2.8.4, not 2.9.0, which needs Tauri 2.13 | ADR 0003, "Amended at Gate 2" |
| An eleventh library crate, `core`, holds the main loop | ADR 0003, "Amended at Gate 2" |
| A task marked not idempotent is blocked whenever another try would be a second start | `docs/ARCHITECTURE.md`, sections 6 and 8 |
| The code alphabet, and how the code and the pairing id enter the pairing hashes | `docs/PROTOCOL.md`, section 3 |
| `frame.schema.json` is the one entry point, and a message of an unknown type is refused | `docs/PROTOCOL.md`, sections 2 and 16 |
| Recovery reads the tasks table; replaying the log is a check, not the way back | This report. The replay is tested equal to memory after every story |
| The app's data is in the local app data folder, not the roaming one | `README.md` |

## The review

A fresh reviewer read every source file of the branch at `aaf4e5a` against the plan, the spec and
the 0.5 line's lock tools. Its verdict was "ready with fixes". It found no sequence of events
that breaks the task guarantee inside one orchestrator.

Fixed, in commit `0321eaf`, each with a test that failed before the fix:

| Finding | Fix |
|---|---|
| Critical: a build could outlive its lock if the wrapper was stopped or killed | The job runs in a Windows job object and ends with the wrapper. The wrapper also stops the job before it gives the lock back, and keeps the lock if it cannot |
| Critical: two copies of the app on one data folder would each run every task | The core locks its data folder. A second copy says it is already running |
| The wrapper could delete a lock another job took in the same moment | It replaces a dead lock only if it is still the file it judged |
| A submission of several tasks that refer to each other could stop the core | References between rows are checked when the write is committed |
| A deadline or lease of any length was accepted, and could overflow | The schema bounds them, and times are counted without overflow |
| A task routed elsewhere after a denied approval was offered before the first device's lease was over | It waits for that lease to run out. The same holds when the owner runs a blocked task again. The seeded test now walks these paths |
| After a failed write the core stopped without saying so | The status says so, the task list is refused, and the page shows why |
| A sleep of the laptop ran every lease out | A long gap between two looks at the clock counts as a restart |
| Only the owner's goal was redacted, not what a device reports | Every event is redacted before it is acted on |
| The task panel lost the keyboard after an action | The focus goes to Close |
| A blocked task's panel put the focus on "Run again" and did not show a late result | The focus starts on Close, and a late result is shown with its outcome and summary |
| The check counted Phase 1 results from an earlier run | It runs the tests again |
| An audit row named the owner for a change a timer made | Changes made by the laptop's own rules are audited as the system's |
| A command from the palette lost the focus it set; a late answer could replace a newer task state | Both fixed |

Changed on the reviewer's advice: a task typed on the laptop is now personal by default, so the
owner's own words cannot reach a worker phone unless the owner says so.

Left as they are, each for a later gate or the owner's word. None changes what Gate 2 shows. The
full list of seventeen is in ADR 0013; the main ones:

- A result's attempt number is the device's own, and an accepted late result is not written to
  the table of tries.
- A device that was unpaired is still honoured for the lease it holds, until that runs out.
- The event file's second redaction pass can break a line in rare input, and the header pattern
  misses some forms of auth header. Keys of the `sk-` shape are caught in every form.
- A missing key file beside an existing database makes a new key and then reports a wrong key.
- The test stand-in for DPAPI is exported from the production crate.
- The debug-only override of the data folder accepts any path.
- Smaller points in the wrapper, the secret scan and the UI: wait markers carry no process id;
  files over 5 MB are not scanned; a card's "try" number counts offers; `Ctrl+K` discards an open
  new-task dialog.

## Open points for the owner

0. The heavy-job lock. The owner said "Execute" and to go on while avoiding crashes, and this
   work took that as leave to write `C:\Geeg\heavy.lock`. The reviewer points out that it is not
   a yes in so many words. Please confirm it, or say no and no further build runs.
1. The log keeps every heartbeat. With eight phones that is about 70,000 rows a day. Gate 7 needs
   a rule for how long they are kept.
2. A release build shows "No paired device can run this task" for every task until Gate 3. If the
   owner wants to try the app before then, it has to be a debug build.
3. Gate 3 needs the owner's yes before anything is installed on the N30 (ADR 0011).

## Next step

Gate 3: the N30 bridge. Pairing, the device registry, the TLS listener on port 47611, heartbeat,
the task inbox and the approval screen. It starts with the transport and pairing code on the
laptop, tested against the pairing vectors that already exist.
