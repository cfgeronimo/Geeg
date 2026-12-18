# Gate 3 report: the N30 bridge

Written 2026-12-18. Gate 3 is the N30 bridge (`docs/PHASE2_SPEC.md`, "Gates"). This report gives
the decision, the evidence and the next step, as `docs/TEST_PLAN.md`, section 8, asks.

## Decision

Gate 3 is met for the laptop and for the phone's side as a library. It is not met for the two
things that need the real N30: the bridge inside an app on the phone, and the check of the
foreground service. Those wait on purpose (ADR 0011, "Amended at Gate 3"): the owner said the
N30's app is being built separately, and that the bridge may be built into it afterwards.

The work is on branch `phase2/gate3-n30-bridge`, on top of Gate 2. Nothing was pushed, nothing
under `app/` changed, and nothing touched the N30, `adb` or the other line's work tree.

| Gate 3 line | Built in | Proved by |
|---|---|---|
| Laptop device registry | `laptop/crates/device_registry`, `core`, `storage` (migration 2) | 30 tests of pairing and the session proof, 119 core tests, 42 storage tests |
| Laptop pairing screen | `laptop/src/devices`, `laptop/src-tauri` | 34 component tests; the built app paired by keyboard with a stand-in phone |
| The listener | `laptop/crates/transport` | 15 tests over real TLS on the loopback address |
| N30 bridge: pairing, heartbeat, tasks, approvals, results | `mobile/devicebridge`, a Kotlin library | 59 tests on the JVM, and 1 against the laptop's real listener |
| N30 bridge: its screens, its Keystore key, its foreground service | Not built | Waits until the bridge goes into the N30's app |
| "The N30 sends a task and the laptop receives it" | Done with the Kotlin bridge on the JVM, and with a stand-in phone on the built app | Not done with the real N30 |
| Tests for pairing, auth, revocation and the offline queue | In Rust, in Kotlin, and over the wire | The counts below |
| Foreground-service behaviour on the real N30 | Not done | Needs the app on the phone, and the owner's yes for an install |

An independent review of the whole branch found one critical and eight important defects. All
nine are fixed, each with a test that failed first, and the check was run again on the fixed
tree. The review is the last section of this report.

## Evidence

All of it is from `scripts\check.ps1 -E2e`, run on 2026-12-18 from 13:44 to 14:05 on the tree that
was then committed as `f3c1972` and `8fe88c5`. Every step passed.

| Step | Result |
|---|---|
| `disk` | Drive C: had 9.7 GB free |
| `guard` | `app/`, `docs/SPEC.md` and `docs/DECISIONS.md` are the same as on `main` |
| `secrets` | No key-shaped string and no 0.5 credential file name in the tree |
| `scripts` | 37 passed, 0 failed |
| `phase1` | 174 run, 0 failed, 0 skipped: the same as `docs/TEST_BASELINE.md`, with the new Gradle module in the build |
| `ui` | 67 passed, 0 failed. The type check and the build pass |
| `fmt`, `clippy` | Clean, with warnings as errors |
| `rust` | 410 passed, 0 failed. One more is not a test: it writes a fixture and runs only when asked |
| `bridge` | 60 run, 0 failed, 0 skipped. One of them is the bridge against the laptop's real listener |
| `e2e` | Five of five steps of the first slice, and seven of seven steps with a stand-in phone |

The Rust tests by crate: core 119, orchestrator 104, storage 42, protocol 31, device registry 30,
the app's commands and web-view policy 29, secrets 23, transport 15, telemetry 13, simhost 4.
Gate 2 ended with 257.

The Kotlin tests: the bridge against a fake laptop 26, what the review found 15, the protocol's
fixed values and examples 10, the pinned certificate and the chat path 8, and the bridge against
the real listener 1.

### The same protocol in two languages

- The fixed pairing values give the same check string, keyed hash and device id in Rust and in
  Kotlin.
- A signature made by OpenSSL over the bytes a phone signs is accepted by the Rust check, and by
  Java's own check in the Kotlin tests.
- Every valid example passes its schema and every invalid one fails, in Rust and in Kotlin: 42
  valid and 69 invalid.
- Every message the Kotlin bridge sent in its tests was checked against the schemas by the fake
  laptop.

### The bridge against the laptop's real listener

`LaptopEndToEndTest` starts `geeg-listener-probe`, which is the laptop's real core and listener
in a throwaway folder, and runs the Kotlin bridge against it over TLS 1.3 with OkHttp:

1. It pairs. Both sides show the same six digits.
2. It signs in, trusting only the certificate it pinned. The laptop lists it online with the
   battery its heartbeat said.
3. It sends a task. The laptop holds it as a task from that phone, runs it, and the phone gets
   the result's summary.
4. A task asks first. The phone is shown the request, answers, and the laptop's record says the
   phone approved.
5. It goes offline, a task is written meanwhile, and after it is back the laptop holds three
   tasks, not four.
6. A second laptop with another certificate answers at the same address: the bridge shows a pin
   mismatch and says nothing to it.
7. The laptop unpairs it. The phone forgets the pin.

### The seven steps on the built app

`scripts/e2e/bridge.mjs` starts the built program and drives its window by key presses, while a
stand-in phone written in Node speaks to its listener. Screenshots are in `.heavy/e2e-bridge/`,
which is not committed.

| Step | What was seen |
|---|---|
| 1. The devices page with nothing paired | The empty table, and the line that says phones cannot reach the laptop |
| 2. Pairing | An 8-character code on the screen; both sides showed the same six digits; "They match" by keyboard; the laptop stored the phone as personal |
| 3. Signing in | The list showed the phone online with 83%. A connection with a wrong pin was ended |
| 4. A task from the phone | It went assigned, running, succeeded on the phone, with a summary, and stood on the laptop's board. The same key again gave the same task |
| 5. An approval | The phone was shown the request; "Approve once" by keyboard on the laptop; the phone was told "approved by laptop"; the task succeeded |
| 6. Away and back | The phone got one message about the task that finished meanwhile |
| 7. Unpairing | The confirmation named the device and had the focus on Cancel; the phone was told and its connection closed; its next hello got `not_paired` |

### Were the tests able to fail?

Tests were written before the code. Where a first run was green at once, the code was broken on
purpose afterwards. Forty-one such faults were made, and each was caught in the end:

| Where | Faults made on purpose |
|---|---|
| Pairing and the proof | The fingerprint left out of the signed bytes; the laptop's confirmation not checked; any keyed hash accepted; a second phone may take over |
| Storage | A later answer overwrites the first; a replaced message of another type; unpairing keeps the key; any device may acknowledge |
| The core, devices | Any signature accepted; an unpaired device keeps its tier; older states not replaced; a repeat acted on twice; a worker may submit; phones given work; an unknown device challenged; a silent connection left open; no time limit to sign in; a never-seen device restored into routing |
| The core, approvals | An answered request left open; a worker may answer; no expiry; the answering phone told twice; a canceled task leaves its request; arguments not redacted; a worker sees requests; waiting requests forgotten at a restart |
| The listener | The core not told of a closed connection; the outbox never sent; the certificate's key written unwrapped |
| The app's commands | The network before pairing was ever opened; a failed start not kept; an unpaired device dropped from the list |
| The screens | Unpairing without asking; the focus on the destructive button; a finished pairing shown as ended; the laptop confirming by itself; an approval answered without the owner |
| The Kotlin bridge | Any certificate accepted for the pinned one, also over real TLS; the keyed hash sent before the owner confirmed; a repeat under a new id; a refused message kept |

One of these found a weak test and a wrong assumption: writing the certificate's key unwrapped
was not noticed, because the test looked for the name of the P-256 curve and the certificate
library's default key was P-384. The key type is now named in the code, and the test is
stronger.

Tests that failed before their code existed, and so needed no fault: the device registry, the
28 component tests of the new screens, 21 of the bridge's tests (which failed for a real fault,
a message dropped at the moment a connection opened), and every test of the review's findings.

### Measurements

| What | Value |
|---|---|
| The idle app, one window, with the listener running | 416.5 MB, against a budget of 600 MB |
| The listener's tests over real sockets, run nine times in all | All passed each time, in 2.3 seconds |
| The bridge against the real listener | 4.6 seconds |
| The full check with both keyboard runs | About 25 minutes, most of it waiting for its turn at the lock |
| Free space on drive C: after the work | 8.4 GB. The `target` folder is 4.6 GB |

## Crashes, and one near miss

The laptop did not lose power, and no job was stopped for running over its time. The heavy-job
journal has 226 jobs for both gates and none unfinished. The laptop's own model was never
called. Every build and test run took the lock; the other line's builds ran between them.

**Drive C: filled up.** During the last check a build stopped with "no space on device": the
drive had 0 GB free. The cause on this side was Cargo, which keeps a full copy of each
workspace crate's build for every state of its source and never removes the old ones: 8 GB
after one day. Other work on the laptop uses the same drive, so this was not the only cause,
but it was this build that hit the limit.

What was done: the old output of the workspace's own crates was removed, which gave 9.7 GB back
without rebuilding the slow libraries. The incremental cache is switched off.
`scripts\prune-target.ps1` removes that old output on request, and `scripts\check.ps1` now
starts with a step that runs it when under 8 GB are free and stops when under 4 GB are left.
The drive was full for some minutes. Whether another program on the laptop failed in that time
was not checked.

Corrected after this report, on the same day: `scripts\prune-target.ps1` had a fault that the
gate's last check could not show, because the drive had room and the step did not run it. The
script removed the output and then ended as a failure, since Cargo writes its summary to the
error stream; the check's first step would have failed each time it had to make room. It now
goes by Cargo's exit code, and `scripts\tests\prune-target.tests.ps1` holds it to that with a
stand-in for Cargo.

Other slips, for the record:

- Three edits made through a script put control characters into files. All were found, two by
  a failing run and one by a scan, and every file changed at this gate was scanned afterwards.
- Source files were edited while the first full check was running, and it failed at the format
  step. It was run again.
- Nine older storage tests failed once because a temp folder left by an earlier run was reused.
  Test folders are now cleared before use.

## Not run

- Nothing was done on the real N30: no pairing by hand, no foreground service.
- **The listener never listened on the network.** Every test and both keyboard runs hold it on
  the laptop's own address, so that no test makes Windows ask about the network. The first time
  the owner opens pairing, the listener moves to the network: that move was never run. The part
  of it that could be tested without the network, starting the listener again from inside the
  app, was tested, and found a fault that is fixed.
- No release build.
- The Windows UI check at 100 and 150 percent scaling, and a screen reader.
- No audit of the Rust, Node or Gradle packages for known flaws.

## Not built, and why

| Item | Why |
|---|---|
| The bridge's Android parts: Keystore key, screens, notifications, foreground service | They go into the N30's app, which another line of work is building |
| Finding the laptop by mDNS or a UDP probe | It needs the phone. For now the laptop's address is shown, to be typed |
| Artifacts over HTTPS, and the use of the session token | Gate 4 |
| Work for phones: offers, claims, results | Gate 4. Until then every phone is registered as taking no tasks |
| Grants that last for a session or a task class; the approval queue as its own screen | Gate 5, with the tools. The scope of an answer is recorded |
| A release build's source of approval requests | None exists before Gate 5. In a debug build the fake device asks, when a goal says `fake:approve` |

## What the build changed outside the repository

Nothing was installed. Gradle and Cargo downloaded libraries into their own caches. No firewall
rule was asked for. The app's real data folder was not used: every run used a throwaway folder.

## Where the plan was changed

ADR 0014 has every decision, with what it costs if it is wrong. The ones that changed a
document:

| Change | Where it is recorded |
|---|---|
| The bridge is a plain Kotlin library now, and goes into the N30's app afterwards | ADR 0011, "Amended at Gate 3" |
| The core, not the transport, holds everything about phones | `docs/ARCHITECTURE.md`, sections 4 and 11 |
| The bytes a phone signs, the WebSocket's path, and the rules of the pairing exchange | `docs/PROTOCOL.md`, sections 2 to 4 |
| What ends a message: an `ack`, or an `error` that is not retryable | `docs/PROTOCOL.md`, section 2 |
| An optional `summary` on `task.state` and in the snapshot | `docs/PROTOCOL.md`, section 7, and the schemas |
| The outbox: only a task's newest state, at most 500 messages for a phone | `docs/PROTOCOL.md`, section 9 |
| Approvals: who is told, a closed request, the 64 KiB limit | `docs/PROTOCOL.md`, section 10 |
| The bridge's tests are `gradlew :mobile:devicebridge:test`, and the check has a `bridge` step | `docs/TEST_PLAN.md`, sections 2 and 5 |

## The review

Two reviewers read the branch at `64978b5` against the protocol, the ADRs and the test plan,
without building or running anything: one the Rust side, one the Kotlin library, the agreement
between the two languages, and the screens.

Fixed, each with a test that failed before the fix:

| Finding | Fix |
|---|---|
| Critical: the phone stored the laptop's fingerprint on `pair.done` without having confirmed. Whoever answered the phone's first message could be pinned without the owner comparing the digits | `pair.done` counts only as the answer to the phone's own `pair.confirm`, for the phone's own id |
| A pairing stayed held by a connection the laptop itself had closed, so no phone could answer it | A pairing ends with its connection, whoever closes it |
| Connections that said nothing could hold every place of the listener and keep the phones out | Ten seconds for the handshake and ten more to ask for the WebSocket |
| A state that arrived before `task.accepted` made a second task on the phone | The two are merged |
| The phone showed "online" on a dead connection, and waited for ever on a laptop that did not answer | Silence for two and a half heartbeats ends the session; 15 seconds to become a session |
| A bad address typed at pairing left the bridge stuck | It is refused; a connection that cannot start counts as failed |
| Two calls the bridge used exist only from Android 13 | Replaced. The bridge needs Android 10 for TLS 1.3, and says so |
| A message answered with a retryable error waited for the next reconnect | Sent again after 5 seconds |
| Found by a test written for it, not by the review: stopping the listener on the app's async threads brought the command down. It would have struck the first time pairing was opened | The listener is started and stopped on a thread of its own |

Also fixed, from the smaller findings: pairing a phone a second time; the audit log under a
flood of failed proofs; an outbox without bounds, and stale requests in it; message ids forgotten
only at start; a snapshot that did not count its approvals; no listener at all after a failed
move; the host called while the bridge held its state; tasks sent while unpaired; a fixed five
seconds between tries; state kept for ever on the phone; a failed second pairing shown as
paired; a late answer shown as nothing; a command of the palette that lost its target; a
phone's own claim shown as fact; steps and digits a screen reader could not follow; a keyboard
run that would have failed on a slow day.

Not changed, by decision: someone on the network can still delay a pairing by answering first.
They cannot finish one. The owner sees a device that is not the phone in hand, and says no
(`docs/PROTOCOL.md`, section 3).

The reviewers found the following sound: the proof and its bytes, the secrecy of the code, who
may do what, the first answer winning, the outbox's order, the certificate's handling, the
agreement of the two languages on every message, and that no input from the network can make
the Rust code panic.

The known limits and the defects left are in ADR 0014.

## Open points for the owner

1. **The branches.** Gate 2 and Gate 3 are local branches. Nothing is pushed or merged. The
   choice is still open: merge into `main` here, push and open a pull request, or leave them.
2. **The bridge into the N30's app.** The library is ready to be used by it. That step needs the
   other line's app to have settled, and the owner's yes before anything is installed on the
   N30.
3. **The first real pairing** will make Windows ask once whether Geeg Harness may use the
   network. That is expected. It is also the first time the listener leaves the laptop's own
   address, which no test did.
4. **Drive C:.** It is close to full, and several lines of work share it. Moving this
   workspace's build output to drive D: would take it out of the way; it means one long build.
5. A release build still shows "No paired device can run this task" for every task, now until
   Gate 4.

## Next step

Either of two, in the owner's order:

- Put the bridge into the N30's app: the Keystore key behind the existing interface, three
  screens, the foreground service, and then pairing by hand with the real phone.
- Gate 4 on the laptop: offers, claims and results for worker phones, artifacts over the same
  listener, and the action ledger.
