# Phase 2 final report

Written on the night of 2026-12-18 to 2026-12-19, at the end of Gate 7. Gate 7 is hardening: backup, export and import; a check of
the Windows UI; a restart-persistence test; a regression run of the frozen evaluation set; and this
report (`docs/PHASE2_SPEC.md`, "Gates"). It gives the decision on Gate 7, where Phase 2 stands
against its acceptance list, and what is left for the owner.

## Decision

Gate 7 is met. Phase 2 is built through its last gate on the laptop's side, and checked there, but
it is not done: three of its sixteen acceptance lines need what only the owner can give, real
phones and the owner's key. Nothing was run on a phone, nothing reached a provider, and nothing was
merged or pushed: that waits for the owner's word.

The work is on stacked branches, each made from the one before. `main` holds Gates 2 and 3, pushed
with the owner's yes.

| Branch | Gate | Last commit | Report |
|---|---|---|---|
| `phase2/gate4-worker-phones` | 4, worker phones | `6dae864` | `docs/GATE4_REPORT.md` |
| `phase2/gate5-agent-runtime` | 5, agent runtime and tools | `04f50af` | `docs/GATE5_REPORT.md` |
| `phase2/gate6-tester` | 6, the tester | `1702536` | `docs/GATE6_REPORT.md` |
| `phase2/gate7-hardening` | 7, hardening | the head of the branch | this report |

Nothing under `app/` changed, and nothing touched the N30, `adb`, the worker phones or the other
line's work tree.

## Gate 7

| Gate 7 line | Built in | Proved by |
|---|---|---|
| Restart persistence | The core's tests | A copy of the app is killed, not closed, with a task in each of the ten states, two agent runs, an artifact, a grant, memory and two phones; the app opened again shows all of it, replays to the same state, and the waiting run goes on |
| Backup and restore | `storage`, `core`, the app, Settings | A backup restored under the same account brings back what it held; a damaged backup, one from another account, or one that names a file outside itself is refused with nothing changed |
| Export and import | The same | An export read into a new folder brings back every row and artifact, under a new key, exactly as they went out, except what an import does not trust: phones, grants, MCP servers and tool settings, and the tasks that had not ended, which are canceled at the first start. No key of any kind is in the export |
| Windows UI | `scripts/e2e/uicheck.mjs` | The nine screens by keyboard, at 100 and 150 percent, against the look rules, with their empty, loading and error states: no problem found; screenshots in `docs/gate7-ui-check/` |
| Regression | `geeg-eval`, `tester/` | The frozen set held every check in 100 of 100 runs, against 90 in the Gate 6 baseline, and after the open points below every task of it succeeds (`docs/TESTER_REPORT.md`) |
| Memory | The keyboard runs | The figures below, against `docs/ARCHITECTURE.md`, section 18 |

Gate 7 also fixed the three defects the tester's baseline found: a worker that lost its lease on
a slow link though the laptop renewed it; Shizuku work sent to a phone that had said Shizuku
stopped; and a damaged upload treated as final where the protocol allows another try (ADR 0018).
Each fix has a test, and the regression run is their proof in the simulation. The two points the
tester's report left open were fixed last: a result that names a file the laptop never receives
now fails its try after two minutes instead of holding the task until its deadline (`s10`), and a
heartbeat's readings reach routing before the heartbeat does. With them every task of the frozen
set succeeds.

### Evidence

From `scripts\check.ps1 -E2e` on commit `40d80bf`, the head of the code, run on 2026-12-18 from
23:33 to 00:21 on 2026-12-19, and its `e2e` step run again on its own from 00:23 to 00:26. Every
step passed. The run took long because other work on the laptop held the lock between the steps.

| Step | Result |
|---|---|
| `disk` | Drive C: had about 82 GB free |
| `guard` | `app/`, `docs/SPEC.md` and `docs/DECISIONS.md` are the same as on `main` |
| `secrets` | No key-shaped string and no 0.5 credential file name in the tree |
| `scripts` | 42 passed, 0 failed |
| `phase1` | 174 run, 0 failed, 0 skipped: the same as `docs/TEST_BASELINE.md` |
| `ui` | 146 passed, 0 failed. The type check and the build pass |
| `fmt`, `clippy` | Clean, with warnings as errors |
| `rust` | 636 passed, 0 failed. Three more are not tests: a diagnostic, a fixture writer, and the copy of the app that the restart test kills |
| `tester` | 113 passed, 0 failed, none skipped |
| `bridge` | 60 run, 0 failed, 0 skipped. One of them is the Kotlin bridge against the real listener |
| `e2e` | The first slice five of five, the stand-in phone seven of seven, the agent task four of four, in the run of its own. In the full run its fifth step timed out (below, "Crashes and slips") |

Gate 6 ended with 611 Rust tests. Gate 7 adds 5 for the database's side of backup and export, 5
for the restart, backup, export and import in the core, 2 for the app's commands, 5 for the
three fixes, and 8 for the fixes from the review.

The UI check (`docs/gate7-ui-check/CHECKLIST.md`) ran on `6c5da08`: no problem at either scale,
on any screen. Since then the screens are the same; only the words of the restore and import
questions changed, which the check does not open.

### Were the tests able to fail?

The tests of Gate 7 were broken on purpose after they first passed: a restart that dropped the
waiting approvals, a backup check that did not compare hashes, and an import into a database that
was not empty. Each was caught; the last only after its test was tightened, since a conflicting
import also fails for another reason. The baseline itself is the evidence for the three fixes: the
same scenarios failed on every seed before them and hold on every seed after.

The fixes from the review were broken the same way, all four in one build: an import that left
the MCP servers on, a start after an import that cancelled nothing, a staged restore that did not
compare the pinned hash, and an engine that opened its folder beside an unresolved swap. Each was
caught by its own test, for the reason it tests; no other test failed. So were the last two fixes:
a wait for a missing file a thousand times longer, and a heartbeat applied before its readings
again. Each new test failed, and no other.

### The review

An independent review read the code of Gates 6 and 7, by reading only, and found four important
defects and eight groups of minor ones; no test covered any of them. Each is fixed with a test,
or kept as a known limit in ADR 0018.

| Finding | What was done |
|---|---|
| Important: an import trusted every row. A crafted export could start a program at the next start (an MCP server switched on), let shell commands run without asking (a tool's class), add a phone that answers approvals, or resume an agent task with the owner's key | An import now unpairs every phone, withdraws every grant, switches every MCP server off, drops the tools' settings, and cancels every task that had not ended, through the engine, so the log records it. The question before the import and the notice after it say so |
| Important: a restore or an import cut off by a crash could leave the data folder without its database or its key, and the next start then made an empty one | The swap is written down first in `replacing.json`; one that fails is undone at once, one cut off is undone at the next start, before the database opens |
| Important: a failed restore left its partial copy in the data folder, which on a full disk kept the app from starting | Every failure before the swap removes the half-made folder |
| Important: one missing or damaged artifact stopped every backup and every export | It is left out and named, in the manifest or the export, and the owner is told how many |
| The restore read the manifest again after its check, and the restart used whatever the folder held by then | The checked manifest is used, and its SHA-256 is pinned in `staged.json`: a backup or an export changed after its check is not used |
| The export's second redaction could cut JSON stored in a column, so the imported app could not open | A column that holds JSON is redacted as JSON |
| A staged restore could be lost when the old process held the folder | The lock is taken first; if it cannot be, the note stays for the next start |
| Restore details: copies from read-only media, two backups in the same second, a slow refusal of another account's backup, odd provider file names, phones unpaired since the backup trusted again | Copies are made writable, every folder gets a free name, the key is checked before any file is hashed, provider names must be plain; the question before a restore names the phones unpaired since the backup |
| Backup and export hold the engine's lock while they copy | A known limit: a few seconds for a large database |
| The tester's bridge: its silence limit could not fire, a graded run without a key hung for five minutes, a line had no length limit | A repeated progress line is not a sign of life, a run without a key is refused before it starts, a line is capped at 1 MiB. The spending cap counts what the sidecar reports: a known limit, behind the provider's own |
| The Tester page: a report cut through a character vanished, a release build looked for runs anywhere above the app, nothing capped the runs read | The cut ends on a whole character, only debug builds search, the newest 200 runs are read |
| The worker: a branch for a refusal with 503 could never run, and its test proved nothing | Removed; a 503 is retried as a failed connection is, as before |

### Measurements

| What | Value | Budget |
|---|---|---|
| The idle app, one window, with the listener running | 406.7 MB (424.4 MB in the full run, with other work on the laptop) | 600 MB |
| An agent run waiting for the owner | at most 83 MB more (340.7 MB with the board just open, 423.1 MB with the run waiting, the run's panel and dialog included) | 150 MB a run |
| The tester, during a run | at most 303 MB | 1 GB |
| The full check with the three keyboard runs | About 9 minutes when nothing else runs | |

## Phase 2 against its acceptance list

| Line | Where it stands |
|---|---|
| The N30 and at least one worker phone can be paired | Built and tested against the laptop's real listener on this laptop: the Kotlin bridge (Gate 3) and the worker program (Gate 4). Not done on a phone: the N30 install waits for the owner (ADR 0011), and no worker phone is named for Phase 2 |
| The N30 can send a task to the laptop | The same: a stand-in phone does it in every full check |
| The laptop queues, routes and runs the task through a local agent or a worker phone | Met on the laptop: the agent runtime (Gate 5) and the worker program against the real listener (Gate 4) |
| Tool calls need approval where configured | Met: side-effect tools, MCP tools by default, and spend past a cap ask; grants for once, the run or a task class |
| Run logs, artifacts, memory and task status are visible in the laptop UI | Met: the task board and panel with the run view, the Approvals, Devices, Tools, Audit, Tester and Settings pages |
| Failed tasks retry or fail cleanly, with visible reasons | Met: leases, retries, blocked tasks for the owner, and every error shown with its code |
| Restarting the app keeps tasks, memory, devices and artifacts | Met: the kill-and-restart test of Gate 7 |
| The tester runs simulated swarm workflows with the owner's key and produces a scored optimization report without leaking the key | Built, and tested with fake clients and a fake key. Not run with the real key: it needs the key and Anthropic's Python SDK (`docs/GATE6_REPORT.md`, "Not run") |
| The eight-worker fan-out with two failures is represented and simulated | Met: scenario `s08`, and `geeg-simhost`'s own case file |
| The UI does not look like a generic AI dashboard or chat wrapper | Met by the look rules, checked on every element at two scales; the owner's eye is the last word |
| Phase 1 tests still pass | Met: 174 of 174, as in `docs/TEST_BASELINE.md`. One run was disturbed by another program on the laptop and passed when run again ("Crashes and slips") |
| No Phase 1 key-handling rule was weakened without an ADR | Met: `app/` is unchanged, checked by every full check |
| No working part of the Android app was replaced or deleted without approval | Met: the same |
| Worker phones hold no provider keys | Met: the worker program has no key and is sent none; personal tasks never reach a worker |
| No camera, imaging or 360 workflow exists | Met |
| No automatic model fallback exists; a missing model fails clearly | Met: tested in the app's client and the tester's; no fallback is sent |

## What is left for the owner

1. **The branches.** Gates 4 to 7 are on their branches, unmerged and unpushed. Fast-forwarding
   `main` to `phase2/gate7-hardening` takes all of them; nothing happens without your word.
2. **A real run against the provider.** One agent task with your key (`docs/GATE5_REPORT.md`, "Not
   run"), and one graded tester run within its 1.00 USD cap (`docs/GATE6_REPORT.md`).
3. **The tester's labels.** 30 to 50 traces marked by you, for the calibration.
4. **Phones.** The N30 install of the bridge (ADR 0011), and a worker phone named for Phase 2, with
   your answer on whether its tasks take the 0.5 line's shared phone lease (ADR 0004).
5. **Known limits** of backup, restore and import, for you to accept or overrule (ADR 0018, "Known
   limits"): a backup or an export holds the engine for the seconds it copies; a restore trusts
   again the phones unpaired since its backup, and says so; the tester's cap counts the costs its
   sidecar reports.

## Crashes and slips

The laptop did not lose power, and the laptop's own model was never called. Every build, test and
tester run took the lock; the keyboard runs, which drive the built app, do not take it, as since
Gate 2. One job ran over its time, the Phase 1 tests below. Slips, for the record:

- A full check of Gate 5 failed at the Rust step: the Anthropic SDK turns on a feature of
  `serde_json` that keeps keys in the order they were written, and a simulator test compared text.
  The test now compares JSON.
- A full check of Gate 6 failed at the format step after a scripted edit; it was formatted and run
  again.
- The first dry run of the UI check flagged Tab's wrap past the last control as a lost focus, and
  held the app's answers back in a way the app's page does not allow; both were fixed in the
  script, which then found nothing.
- Two of the tester's own tests leaned on things that changed: a scenario that the fixes made pass,
  and a line-ending conversion done twice after git rewrote the file. Both tests were made
  independent of them.
- The first full check of the review fixes failed in `phase1`, which `app/` alone decides and which
  is unchanged: one Phase 1 test read a request that was not its own, and the Gradle daemon was
  sent something that was not Gradle's (a letter `G`, as an HTTP request begins), then hung until
  the wrapper stopped it. Another program on the laptop was sending HTTP to local ports. The next
  run passed it, 174 of 174.
- In that next run the fifth step of the first keyboard run timed out: it waits up to 120 seconds
  for a task to finish after the app is killed, and the keyboard runs do not take the lock, so
  another line's emulator build ran beside it. Run again on its own a minute later, the step took
  60 seconds and passed.
- A first version of the import's cancels used an engine on the new database and cancelled the
  tasks one by one; its test showed that the routing between two cancels failed the others as
  having no device. It became one event, applied before any routing.
