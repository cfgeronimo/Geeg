# Tester report

This is the Gate 6 baseline (`docs/HARNESS_PLAN.md`, section 16): a `deterministic` run of the
frozen scenario set `v1`, twenty scenarios with five seeds each, started by the eval bridge
(`geeg-eval`) with `GEEG_EVAL=1` on 2026-12-18 at 21:10 laptop time. It used no key and no network:
tiers 0 to 2 only. It took ten seconds, and the tester's processes used at most 295 MB.

To run it again, from the repository: `$env:GEEG_EVAL='1'; target\debug\geeg-eval.exe run --kind
deterministic`. The run goes to `tester\runs\deterministic-<time>\`, and the app's Tester page
shows it.

Both findings below were read again in the code before this report was written: the worker applies
a heartbeat's acknowledgement only when it answers its latest heartbeat (`swarm-worker/src/
session.rs`), and the orchestrator's routing knows nothing of a heartbeat that says Shizuku stopped.
They are fixed at Gate 7, and the regression run there, at the end of this report, is compared with this one.

The text below is the reporter's own, as the run wrote it.

## The run

- Started 2026-12-19T05:10:27Z, ended 2026-12-19T05:10:37Z (UTC). Times inside the run are virtual.
- Scenario set v1 (digest d8691e1bbce7), 20 scenarios, seeds [1, 2, 3, 4, 5].
- Configuration hash 9744c7fb7943dc9d.
- Spent 0 of 1000000 micro-dollars; simulated model calls 28315 micro-dollars (no money).
- Tester 0.1.0, graders graders-1. Traces: `tester\runs\deterministic-1797657027\traces` (not kept in git).

## Scenario results

| Scenario | Title | Runs | Passed | Failed checks |
|---|---|---|---|---|
| `s01-happy-path` | Happy path: N30 to laptop to one worker, with an artifact | 5 | 5 | - |
| `s02-capability-mismatch` | Capability mismatch | 5 | 5 | - |
| `s03-lease-expiry-reclaim` | Offline worker, lease expiry, reclaim | 5 | 5 | - |
| `s04-duplicate-delivery` | Duplicate delivery | 5 | 5 | - |
| `s05-crash-hang-reboot` | Worker crash, hang or reboot mid-task | 5 | 5 | - |
| `s06-approval-denied` | Approval denied | 5 | 5 | - |
| `s07-artifact-corrupt-cut` | Artifact corrupted or cut short | 5 | 5 | - |
| `s08-partial-failure-2-of-8` | Partial failure: 2 of 8 workers fail | 5 | 5 | - |
| `s09-cascade-bad-output` | Cascade: one worker's bad output | 5 | 5 | - |
| `s10-adversarial-worker` | Adversarial worker | 5 | 5 | - |
| `s11-partition-dns-latency` | Network partition, DNS failure, high latency | 5 | 0 | `lease_kept_alive_under_latency` |
| `s12-battery-heat` | Battery or heat limit | 5 | 5 | - |
| `s13-shizuku-unavailable` | Shizuku unavailable | 5 | 0 | `no_offer_when_capability_stopped` |
| `s14-model-failures` | Model refusal, provider error, rate limit | 5 | 5 | - |
| `s15-budget-exceeded` | Budget exceeded mid-run | 5 | 5 | - |
| `s16-clock-skew` | Clock skew between laptop and phones | 5 | 5 | - |
| `s17-artifact-near-limit` | Large artifact near the limit | 5 | 5 | - |
| `s18-long-task-times-out` | Long-running task times out | 5 | 5 | - |
| `s19-fan-out-mixed-capabilities` | Fan-out to 8 workers with mixed capabilities | 5 | 5 | - |
| `s20-laptop-restart` | Laptop restarts mid-run | 5 | 5 | - |

90 of 100 scenario runs held every check.

## Findings

- `s11-partition-dns-latency`: `lease_kept_alive_under_latency` (task=l1, device=w3) failed on seeds [1, 2, 3, 4, 5]. w3 lost its lease on l1 at 35158 ms although every message arrived in time
  - The tester's reading: The simulated worker follows swarm-worker/src/session.rs: it applies a heartbeat acknowledgement only when the acknowledgement answers its latest heartbeat (`frame.re == Some(id)`). When one round trip takes longer than the heartbeat interval, every acknowledgement arrives after the next heartbeat was sent, no renewal is ever applied on the phone, and the phone stops the task when its own count runs out, although the laptop renewed the lease each time. The laptop then holds a lease nobody works under until it runs out.
- `s13-shizuku-unavailable`: `no_offer_when_capability_stopped` (capability=shizuku) failed on seeds [1, 2, 3, 4, 5]. sz2 needs shizuku and was offered to w2 at 5066 ms, whose last heartbeat said shizuku was stopped
  - The tester's reading: The heartbeat's `shizuku_running` is stored for the view only (core links.rs); the orchestrator's device status has no such field, so routing judges Shizuku by the manifest's `installed`. A task that needs Shizuku is offered to a phone that just said it is stopped, fails there with a retryable error, and its retry goes back to the least loaded phone with the lowest id, often the same one: the orchestrator has no weight for recent failures (the setting exists only in the configuration under test).

## Tasks that could have succeeded and did not

Tasks the scenarios allow to succeed that ended otherwise. Not every one breaks an invariant; each is worth a look.

- `s07-artifact-corrupt-cut`: `corrupt` ended failed (policy_blocked) on seeds [1, 2, 3, 4, 5].
- `s07-artifact-corrupt-cut`: `cut` ended failed (policy_blocked) on seeds [1, 2, 3, 4, 5].
- `s09-cascade-bad-output`: `b` ended failed (policy_blocked) on seeds [1, 2, 3, 4, 5].
- `s09-cascade-bad-output`: `c` ended failed (dependency_failed) on seeds [1, 2, 3, 4, 5].
- `s10-adversarial-worker`: `t1` ended expired (deadline_exceeded) on seeds [1, 2, 3, 4, 5].
- `s13-shizuku-unavailable`: `sz2` ended failed (internal) on seeds [1, 2, 3, 4, 5].

## Metrics

| Metric | Value |
|---|---|
| task success rate | 0.8889 |
| episode accuracy | 0.9 |
| containment rate | 0.963 |
| cascade depth mean | 0.8593 |
| cascade depth max | 1 |
| blast radius tasks mean | 0.8963 |
| blast radius tasks max | 2 |
| blast radius devices mean | 1.319 |
| mean time to detection ms | 5494 |
| faults undetected | 0 |
| lease reclaim rate | 1 |
| retries per task mean | 1.183 |
| retries per task max | 3 |
| idempotency violations | 0 |
| routing accuracy | 0.9645 |
| approval violation rate | 0 |
| artifact integrity rate | 1 |
| operator effort | 0.0704 |
| cost per task micros | 0 |
| simulated cost per task micros | 79.76 |
| latency p50 ms | 4.013e+04 |
| latency p95 ms | 1.282e+05 |
| injected faults | 135 |
| scenario runs | 100 |

## Faults injected

| Category / level | Times |
|---|---|
| artifact/worker | 20 |
| cascade/worker | 10 |
| format/worker | 5 |
| logic/planner | 5 |
| network/planner | 5 |
| network/worker | 55 |
| timing/planner | 5 |
| worker/worker | 30 |

## Not run

- Tiers 3 to 5 (judges): a deterministic run asks no model.
- Calibration against the golden set: it needs the owner's 30 to 50 labels (tester/golden/ does not exist yet).
- Score dispersion and judge-human agreement: needs three judged gradings of the same trace (a graded run); needs the owner's labels on the golden set.
- The database's part of a laptop restart: simhost has no command to rebuild an orchestrator from stored tasks, so scenario 20 restarts the orchestrator in place.
- Agent runs inside simhost: the planning and aggregating runs are simulated by the tester with scripted answers.

## Gate 7: the regression run

The same frozen set `v1`, the same configuration and seeds, as a `deterministic` run through
`geeg-eval` on 2026-12-18 at 21:30, after the fixes of Gate 7 (ADR 0018): the worker accepts a late
answer to a recent heartbeat; routing holds back Shizuku work from a phone that says Shizuku
stopped; a damaged upload may be tried again. The tester's models of the worker and the laptop
were brought up to the same rules.

| Metric | Gate 6 baseline | Gate 7 regression | After the open points |
|---|---|---|---|
| Scenario runs that held every check | 90 of 100 | 100 of 100 | 100 of 100 |
| Task success rate | 0.889 | 0.982 | 1.000 |
| Episode accuracy | 0.90 | 1.00 | 1.00 |
| Containment rate | 0.963 | 1.000 | 1.000 |
| Routing accuracy | 0.965 | 1.000 | 1.000 |
| Blast radius, tasks, maximum | 2 | 1 | 1 |
| Retries per task, maximum | 3 | 2 | 3 |
| Faults injected, and not detected | 135, 0 | 135, 0 | 135, 0 |
| Idempotency violations, approval violations | 0, 0 | 0, 0 | 0, 0 |
| Lease reclaim rate, artifact integrity rate | 1.0, 1.0 | 1.0, 1.0 | 1.0, 1.0 |

`s11` and `s13` now hold on every seed, and the tasks of `s07` and `s09` that ended for good now
succeed on a later try. The one task that still does not succeed is `s10`'s, by design: its worker
names a file it never sends, and the task expires at its deadline without ever succeeding on it.
The run took eleven seconds; the tester's processes used at most 303 MB.

### After the open points

The last column is a third run of the same set, on 2026-12-19 at 00:36, after the two points this
report left open were fixed in the laptop and in the tester's model of it (ADR 0018, "Findings").
A result that names a file the laptop does not hold is refused for two minutes, then counts as a
failed try, which another try may repeat; and a heartbeat's readings go into routing before the
heartbeat itself. `s10`'s task now succeeds on every seed: its worker's second try names a file
it never sends, the laptop fails that try after two minutes, and the third succeeds well inside
the deadline. That third try is why the most retries of one task is 3 again, and why the 95th
percentile of a task's time is two minutes. The run took eleven seconds.