# Gate 6 report: the tester

Written 2026-12-18. Gate 6 is the tester: the sidecar, the simulator, the scenarios, the metrics
and the reports; a baseline run, a calibration against the owner's labels, and one optimizer pass
that applies nothing (`docs/PHASE2_SPEC.md`, "Gates"). This report gives the decision, the
evidence and the next step, as `docs/TEST_PLAN.md`, section 8, asks.

## Decision

Gate 6 is met for everything that needs no key: the simulator, the twenty scenarios, the fault
injector, the graders of tiers 0 to 2, the metrics, the reports, the budget ledger, the isolation
rules, the dashboard, and the baseline, a `deterministic` run of the frozen set. It is not met for
what needs the owner: no real run within the 1.00 USD cap was made (it needs the key and
Anthropic's Python SDK), so there is no graded run, no optimizer pass, and no calibration, which
also needs the owner's 30 to 50 labels.

The work is on branch `phase2/gate6-tester`, made from Gate 5. It is not merged into `main` and not
pushed (the spec's working rules, ADR 0010). Nothing under `app/` changed, and nothing touched the
N30, `adb`, the worker phones or the other line's work tree.

| Gate 6 line | Built in | Proved by |
|---|---|---|
| Sidecar | `tester/` (Python 3.12, standard library) | 113 tests, run by the check's new `tester` step with the simulation host required |
| Simulator | `tester/` around `geeg-simhost` | The same scenario, seed and configuration give the same trace, byte for byte, over all twenty |
| Scenarios | `tester/scenarios/v1.jsonl` | The twenty of `docs/HARNESS_PLAN.md`, section 4, each checked by invariants, never by expected output |
| Fault injection | `tester/` | One fault of each of the eight categories at each of the three levels, each visible in its trace |
| Metrics and reports | `tester/` | Each metric checked on traces with known answers; the reporter wrote `docs/TESTER_REPORT.md` |
| The 1.00 USD cap | `eval_bridge` (Rust) and the one model wrapper | 8 ledger and bridge tests; a refused reservation stops the run and no call follows it; scenario 15 |
| Isolation | `tester/`, `eval_bridge` | The SDK is imported by one module; the production database is never opened; any host but `api.anthropic.com` is refused; a fake key appears in no trace |
| Dashboard | The app's Tester page | 21 UI tests and 4 tests of the app's commands |
| Baseline | `geeg-eval run --kind deterministic` | 90 of 100 scenario runs held every check, in ten seconds, for 0 USD |
| Real run, calibration, optimizer pass | Not run | They need the owner's key, the SDK and the owner's labels |

## Evidence

From `scripts\check.ps1 -E2e`, run on 2026-12-18 from 21:17 to 21:24 on commit `0b30f1f`. Every
step passed.

| Step | Result |
|---|---|
| `disk` | Drive C: had about 96 GB free |
| `guard` | `app/`, `docs/SPEC.md` and `docs/DECISIONS.md` are the same as on `main` |
| `secrets` | No key-shaped string and no 0.5 credential file name in the tree |
| `scripts` | 42 passed, 0 failed |
| `phase1` | 174 run, 0 failed, 0 skipped: the same as `docs/TEST_BASELINE.md` |
| `ui` | 133 passed, 0 failed. The type check and the build pass |
| `fmt`, `clippy` | Clean, with warnings as errors |
| `rust` | 611 passed, 0 failed. Two more are not tests, run only when asked |
| `tester` | 113 passed, 0 failed, none skipped, with the simulation host required |
| `bridge` | 60 run, 0 failed, 0 skipped. One of them is the Kotlin bridge against the real listener |
| `e2e` | The first slice five of five, the stand-in phone seven of seven, the agent task four of four |

Gate 5 ended with 599 Rust tests; Gate 6 adds 8 for the bridge and its ledger and 4 for the app's
side of the dashboard.

### The baseline

The deterministic run of the frozen set `v1` (20 scenarios, seeds 1 to 5), started by `geeg-eval`
with `GEEG_EVAL=1` and no key: 90 of 100 scenario runs held every check; 135 faults were injected
and every one was detected; no task ran twice; no approval was skipped; every artifact was checked.
`docs/TESTER_REPORT.md` has the run, and `docs/HARNESS_PLAN.md`, section 16, its numbers.

The two scenarios that failed did so on every seed, and both are defects of the system, read again
in the code:

1. **A worker loses its lease under high latency** (`s11`). The worker applies a heartbeat's
   acknowledgement only when it answers its latest heartbeat. When a round trip takes longer than
   the time between heartbeats, no renewal is ever applied on the phone, and it stops the task
   while the laptop goes on renewing a lease nobody works under.
2. **Shizuku work goes to a phone that says Shizuku stopped** (`s13`). The heartbeat's
   `shizuku_running` is shown on the screen only; routing knows nothing of it, so the task fails
   there, and its retry goes back to the same phone.

Both are fixed at Gate 7, where the same frozen set runs again.

Four more observations held every check but are worth the owner's look: a corrupted or cut upload
ends its task for good where the protocol says it may be retried (`s07`, `s09`); a worker whose
result names a file it never sent holds its task until the deadline (`s10`).

### Were the tests able to fail?

The tester's own tests were written with it: each grader has a trace that passes it and one that
fails it, and the isolation tests feed a fake key and the production database's name through a run.
The two findings above are the baseline's own evidence that the graders catch real defects.

### Measurements

| What | Value |
|---|---|
| The baseline run | 10 seconds; the tester's processes at most 295 MB, against a budget of 1 GB |
| The idle app, one window, with the listener running | 423.3 MB, against a budget of 600 MB |
| The full check with the three keyboard runs | About 7.5 minutes |

## Not run

- **A real run within the cap.** To make one: install the SDK (`py -3.12 -m pip install
  anthropic==2.22.0`), set `ANTHROPIC_API_KEY` (or let `geeg-eval --key-store <the app's data
  folder>\providers` read the app's key), and run `$env:GEEG_EVAL='1'; target\debug\geeg-eval.exe run
  --kind graded`. It stops at 1.00 USD; each ledger event is in the run's `budget.jsonl`.
- **The optimizer pass:** the same, with `--kind optimize`. It writes proposals and applies none.
- **The calibration:** it needs 30 to 50 traces labelled by the owner in `tester/golden/`.
- The simulated worker and laptop are copies of the real rules, read from the code: a finding is to
  be confirmed in the code before it is fixed, as the two above were.

## Open points for the owner

1. **The branches.** Gates 4 to 6 stay on their own branches, each made from the one before.
   `main` holds Gates 2 and 3. Fast-forwarding `main` and pushing wait for your word.
2. **The real run and the labels.** A graded run costs at most 1.00 USD; the labels are 30 to 50
   traces marked by you.

## Next step

Gate 7: hardening, on branch `phase2/gate7-hardening`, including the fixes of the two findings.
