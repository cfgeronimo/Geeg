# Gate 4 report: worker phones

Written 2026-12-18. Gate 4 is the worker phones (`docs/PHASE2_SPEC.md`, "Gates"). This report
gives the decision, the evidence and the next step, as `docs/TEST_PLAN.md`, section 8, asks.

## Decision

Gate 4 is met for the laptop and for the worker program, `geeg-worker`, run on this laptop
against the laptop's real listener. It is not met on a real phone: no worker phone is named for
Phase 2 (`docs/TEST_PLAN.md`, section 7), so nothing ran inside Termux, and nothing touched a
phone.

The work is on branch `phase2/gate4-worker-phones`, made from Gate 3. It is not merged into
`main` and not pushed: the spec's working rules and ADR 0010 keep both for the owner's word, and
the earlier plan to merge each gate locally was withdrawn (ADR 0015, first row). Nothing under
`app/` changed, and nothing touched the N30, `adb` or the other line's work tree.

| Gate 4 line | Built in | Proved by |
|---|---|---|
| Capability manifest | `protocol`, `device_registry`, `orchestrator` | Routing by capability, tier, readings and policy: 19 tests of the orchestrator's policy, and the manifest tests |
| Claim, heartbeat, result | `core` (`work.rs`), `orchestrator`, `swarm-worker` | 31 core tests of worker phones; 3 end-to-end runs of the worker against the real listener over TLS |
| Artifact upload | `storage` (artifact store), `transport` (HTTPS on the listener's port), `swarm-worker` | 12 storage tests, 4 transport tests over TLS, the end-to-end runs |
| Action ledger | `storage` (append-only table), `core`, `swarm-worker` | Each entry stored once and audited once; the worker's ledger survives a torn line |
| "The laptop routes a task by capability, a worker runs it, the result returns" | All of the above | Done with the real worker program and the real listener on this laptop. Not done on a phone |
| Tests for capability matching, lease expiry, duplicate delivery and artifact integrity | Rust, in four crates | The counts below |
| The eight-worker fan-out with two failures | `simhost` | A case file of the scenario, checked on every run |

Two independent reviews read the whole branch. They found one critical defect, six important
ones and fourteen smaller ones. Every finding is fixed, with a test where a test could show it,
and the full check ran again on the fixed tree. The reviews are the last section of this report.

## Evidence

From `scripts\check.ps1 -E2e`, run on 2026-12-18 from 18:58 to 19:05 on commit `210ddc5`. Every
step passed.

| Step | Result |
|---|---|
| `disk` | Drive C: had about 100 GB free |
| `guard` | `app/`, `docs/SPEC.md` and `docs/DECISIONS.md` are the same as on `main` |
| `secrets` | No key-shaped string and no 0.5 credential file name in the tree |
| `scripts` | 42 passed, 0 failed |
| `phase1` | 174 run, 0 failed, 0 skipped: the same as `docs/TEST_BASELINE.md` |
| `ui` | 76 passed, 0 failed. The type check and the build pass |
| `fmt`, `clippy` | Clean, with warnings as errors |
| `rust` | 507 passed, 0 failed. One more is not a test: it writes a fixture and runs only when asked |
| `bridge` | 60 run, 0 failed, 0 skipped. One of them is the Kotlin bridge against the real listener |
| `e2e` | Five of five steps of the first slice, and seven of seven with a stand-in phone |

The Rust tests by crate: core 150, orchestrator 123, storage 54, protocol 38, device registry 31,
the app's commands and web-view policy 29, secrets 23, the worker 21, transport 19, telemetry 13,
simhost 6. Gate 3 ended with 410.

The worker was also linted for 64-bit Android with warnings as errors, which compiles its code
for a phone (process groups, signals, the clock that counts through sleep). Before the review it
was built for Android in release (14.8 MB, ELF for AArch64).

### The worker against the laptop's real listener

`swarm-worker/tests/end_to_end.rs` starts the laptop's real core and listener in a throwaway
folder and runs the worker against it over TLS 1.3:

1. It pairs with the code and the six digits, and signs in pinning the certificate.
2. A task with a shell command and a file to bring back is offered, claimed, run in its own
   folder, and its file goes up as an artifact; the result settles the task with the artifact
   linked and checked by its SHA-256. An empty file goes up too.
3. Each ledger entry reaches the audit log once, and a repeated offer is answered with the result
   recorded the first time.
4. When the lease runs out, the worker stops the task and every process it started.
5. When the laptop unpairs it, the worker forgets the pin.

### Were the tests able to fail?

Tests were written before or with the code. Where a first run was green at once, the code was
broken on purpose afterwards, and the tests caught it: routing with no group rule and no
exemption for a phone that started in the wave; no artifact check before a result settles; the
ledger audited on repeats; the worker's lease check switched off.

Every fix of the reviews' findings has a test that shows it, except four that only a phone or a
second process can show: the signals, the end of leftovers at start, the group kill after a
normal exit (each does nothing on Windows), and the resend after a failed upload.

### Measurements

| What | Value |
|---|---|
| The idle app, one window, with the listener running | 416.5 MB, against a budget of 600 MB |
| The full check with both keyboard runs | About 7 minutes |
| The worker for Android, release | 14.8 MB |

## Crashes and slips

The laptop did not lose power, no job ran over its time, and the laptop's own model was never
called. Every build and test run took the lock. Other work on the laptop (nine emulators and
their recorders) kept the processor saturated for a while; the UI tests then failed to start
their worker, which is a fixed limit of the test runner. The tests now run in one thread with
thirty seconds each, and every run since passed.

Slips, for the record:

- One full check failed at the format step after the review fixes. It was formatted and run again.
- The Gate 4 plan said each gate would be merged into the local `main`. That contradicted the
  spec; it was withdrawn before anything was merged.

## Not run

- Nothing ran on a real phone: not inside Termux, not through a sleep of the phone, not with
  Shizuku present or absent, not after a reboot. The worker's key is a file, because Termux's
  Keystore add-on could not be checked without a phone (ADR 0015).
- The listener never listened on the network: every test holds it on the laptop's own address.
- Whether a Phase 2 task on a real phone must take the 0.5 line's shared phone lease is still the
  owner's to decide before any real phone is used (ADR 0004).
- No release build of the app. No audit of the packages for known flaws.

## Not built, and why

| Item | Why |
|---|---|
| The power policy's 80 percent bound | Holding a charge below 80 needs control of the charger, which needs root (ADR 0015) |
| Fetching a task's input files on the worker | The laptop allows it; the worker refuses such a task plainly until it does (ADR 0015) |
| The worker in an APK | Termux first, as the spec says; an APK only if reliability needs it |
| Finding the laptop by mDNS | The address is typed at pairing, as for the N30 |

## What the build changed outside the repository

Nothing was installed. Cargo downloaded libraries into its cache, among them the Android target's
standard library (added at Gate 4 with `rustup target add aarch64-linux-android`). The app's real
data folder was not used.

## The reviews

Two reviewers read the branch at `6480770` against the protocol, the architecture and ADR 0015,
without building or running anything: one the laptop's side, one the worker, the agreement
between the two and the screens.

Fixed on the laptop's side:

| Finding | Fix |
|---|---|
| Critical: one `task.result` from any paired phone, naming a task that does not exist and an artifact the laptop holds, failed the database write and stopped the engine until a restart | A result is checked, and its files linked, only under the task's current lease or the lease in doubt of a blocked task |
| A result under a stale lease linked its files to the task anyway | The same: it attaches nothing |
| A late result kept for the owner skipped every check: it could settle a task with a file the laptop never received | Late results are checked like current ones, and the holder of the lease in doubt may send its files |
| After a restart the memory held no wave of starts and a replay did, so the two could route differently | A restart forgets the wave; a device is restored as routing was last told about it |
| Disk use had no bound, and a full disk stops the engine | Uploads name their task; 1 GiB of unfinished uploads at most, swept hourly; 2 GiB a phone an hour; progress every 5 s with the last 4,096 characters; 200 messages at once and 20 a second for a session |
| An upload without `?task_id=` escaped the task's size limit, and a result could settle with a file larger than allowed | An upload names its task; a larger file fails the attempt for good |
| A file stored but not recorded (a crash between the two) was never recorded | The next upload of it records it |
| A personal phone that runs work could not send its files | Any paired tier that holds the lease may send |
| Smaller: an unpaired phone's upload still recorded; HEAD for any task; the attempt taken from the report; a wrong empty upload not audited; a power group change forgot the readings | Each fixed |

Fixed in the worker:

| Finding | Fix |
|---|---|
| Leases went unchecked while the worker reconnected, up to half a minute past a lease | Each task watches its own lease, every half second |
| A task's processes outlived it: after a normal exit, on Ctrl-C or a closed Termux session, and across a restart | The group ends after an exit; every task ends when the worker stops; leftovers carrying the folder's mark end at start |
| One failed upload parked its result for the rest of the session, while the lease was renewed and the task showed as running | The result tries again ten seconds later |
| The ledger: re-read every half second, a torn line could stop it for good, a number could be used twice after a crash | Read only when something is new; torn lines are skipped and ended; numbers start past the highest in the file |
| A link named as a result could hand back the worker's own key | Only plain files inside the task's folder, no larger than the phone sends |
| Smaller: short leases lapsed before their first renewal; input files were silently ignored; hashing held up heartbeats; two workers could share a folder; task folders and output grew without end | Each fixed |

Fixed in the screens: leaving the power-group field by mouse or Tab threw away what was typed;
it now saves, as Enter does, once.

Not changed, by decision: a phone that holds a task's lease can learn by HEAD whether the laptop
holds a file of a given SHA-256. It must know the hash first (ADR 0015).

The reviewers found these sound: artifact names and paths, the hash check, the order of parts,
session tokens, personal data kept off worker phones, the lease checks and duplicates, the
replay's inputs, the ledger, the listener's limits, the worker's pinning and proof, its handling
of names, and the agreement of the two sides on every header and status.

## Open points for the owner

1. **The branches.** Gates 4 and 5 (and later) stay on their own branches, each made from the one
   before. `main` holds Gates 2 and 3. Fast-forwarding `main` and pushing wait for your word.
2. **A worker phone for Phase 2.** Naming one, and deciding whether its tasks take the 0.5 line's
   shared phone lease, opens the checks this report lists as not run.
3. **The worker's key.** It is a file in Termux's folder. Whether Termux's Keystore add-on can
   sign with P-256 is the first thing to check on a phone.

## Next step

Gate 5: the agent runtime and its tools, on branch `phase2/gate5-agent-runtime`.
