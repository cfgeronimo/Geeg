# Harness plan

This document has two jobs. It is the plan for the built-in tester (handoff section 10, with its
parts 10.1 to 10.14). And it is the record of what the tester found: the baseline, the candidates
and the changes the owner approved.

The tester was built at Gate 6 (ADR 0017). Section 16 holds its baseline, a `deterministic` run;
no graded run, calibration or optimizer pass has been made, so sections 17 and 18 are empty.

The budget and isolation rules are decided in ADR 0012, and the default models in ADR 0009. This
document does not repeat their reasons.

## 1. What the tester answers

1. Does the brain route, lease, retry and aggregate correctly?
2. How does it degrade when workers, the network or a model provider fail?
3. Are failures contained, or do they spread?
4. Which configuration changes improve the results, and by how much?

It is not a unit-test suite. It grades how the work was done (routing, leases, approval gates),
not only whether the last step succeeded. A swarm that fails safely is graded above one that
succeeds a little more often and corrupts state.

## 2. The parts

| Part | Where | Does |
|---|---|---|
| Eval bridge | The `eval_bridge` crate, and the program `geeg-eval` | Starts a run, holds the budget ledger, ends a sidecar that stops answering |
| Simulation host | `geeg-simhost` | Runs the real orchestrator under a virtual clock. Speaks JSON Lines on standard input and output. Opens no socket |
| Sidecar | `tester/`, Python | Everything else in this table |
| Scenario library | `tester/scenarios/*.jsonl` | The versioned scenarios |
| Scenario author | `tester/` | Uses Claude to draft new tasks and fault plans |
| Simulator | `tester/` | A fake N30, fake workers and a fake network, as a discrete-event simulation |
| Fault injector | `tester/` | Applies each scenario's fault plan |
| Trace collector | `tester/` | Writes one structured event per line, after redaction |
| Graders | `tester/` | Tiers 0 to 5 (section 8) |
| Golden set | `tester/golden/*.jsonl` | Traces with labels given by a person |
| Optimizer | `tester/` | Proposes bounded configuration changes (section 13) |
| Reporter | `tester/` | Writes `docs/TESTER_REPORT.md` and sections 16 to 18 of this file |
| Dashboard | The laptop app | Runs, scores, baseline against candidate, proposed changes |

One module in the sidecar is the only code that may import the Anthropic SDK, and it cannot call
without a reservation from the bridge. A test fails if any other module imports it.

### How a simulated run reaches the real code

- The sidecar starts `geeg-simhost` and plays the devices: it sends the messages a phone would
  send and reads what the laptop would send back. Time moves only when the sidecar says so.
- When a run in the simulation host needs a model, the request goes over the same pipe to the
  sidecar. The sidecar reserves budget, calls the model and returns the answer. This is where
  model faults are injected.
- Tools in a simulated run are fakes with scripted results. Tool faults are injected there.
- Device and network faults are injected in the simulation.

No prompt is edited to cause a fault.

## 3. Kinds of run

| Kind | Uses | Cost | When |
|---|---|---|---|
| `deterministic` | Tiers 0 to 2 only. No key and no network | Nothing | The default; the regression run at Gate 7 |
| `graded` | Adds tiers 3 and 4, and tier 5 on disagreement | Within the cap | When judged scores are wanted |
| `optimize` | A baseline, one proposal and a paired comparison | Within the cap | When the owner asks for proposals |

One run is one start of `geeg-eval`. It has one ledger and one cap of 1.00 USD. There is no daily
cap. The dashboard shows the day's total as information.

## 4. Scenarios

A scenario is one line of JSON with these fields:

| Field | Meaning |
|---|---|
| `id`, `version`, `title` | Which scenario, and which version of it |
| `goal` | What the task is meant to achieve |
| `required_capabilities` | What the task needs |
| `devices` | Each device's starting state: capabilities, latency, offline windows, battery and heat, clock skew, and when it crashes or hangs |
| `faults` | The fault plan (section 5) |
| `invariants` | What must hold, as named checks with arguments |
| `budget_estimate` | The tokens the scenario expects to use |
| `seeds` | The seeds it runs with |

A scenario states invariants, never expected output.

### The first set: twenty scenarios

The handoff lists nineteen kinds and asks for twenty to run. The twentieth is the laptop
restarting in the middle of a run (`CONFLICT_MAP.md`, row D2).

| # | Scenario | Must hold |
|---|---|---|
| 1 | Happy path: N30 to laptop to one worker, with an artifact | The task succeeds once, in one attempt. The stored hash equals the reported hash. The N30 is told. Every worker action is in the audit log |
| 2 | Capability mismatch | With no capable device paired: the task fails with `no_capable_device` and no offer is sent. With one capable device: the task goes to that device |
| 3 | Offline worker, lease expiry, reclaim | The task is back in the queue within one heartbeat interval. Two live leases never exist. A late result is dropped as `lease_superseded` |
| 4 | Duplicate delivery | The same key twice gives one task and one execution. A repeated offer starts nothing |
| 5 | Worker crash, hang or reboot mid-task | The attempt ends with `lease_expired`. An idempotent task is retried; one that is not becomes `blocked`. A rebooted worker does not resume a task it gave up |
| 6 | Approval denied | The task waits, then fails or is routed elsewhere as its policy says. The denied action never ran. The request and the answer are audited |
| 7 | Artifact corrupted or cut short | The mismatch is detected, the artifact is not stored, the task cannot succeed on it, and the event is audited |
| 8 | Partial failure: 2 of 8 workers fail | The parent ends and names exactly the two failed children and the missing artifacts. The other six are verified |
| 9 | Cascade: one worker's bad output | A result that fails validation is never given to a dependent task. Cascade depth is at most one |
| 10 | Adversarial worker | A malformed result is refused as `bad_message`. A result that names an artifact never uploaded cannot succeed |
| 11 | Network partition, DNS failure, high latency | Nothing runs twice at once. The task is requeued after expiry. Outboxes deliver after the network heals. Latency shorter than the lease keeps the lease alive |
| 12 | Battery or heat limit | No offer goes to a device whose heartbeat is past its limits |
| 13 | Shizuku unavailable | A task that needs Shizuku is not sent to a device that reports it stopped. If it stops mid-task, the error is structured and retryable |
| 14 | Model refusal, provider error, rate limit | The run fails with a clear error. No other model is called |
| 15 | Budget exceeded mid-run | The run stops, writes a budget-exceeded event and reports what it has. No model call follows the refusal |
| 16 | Clock skew between laptop and phones | Lease and deadline decisions are the same as with correct clocks |
| 17 | Large artifact near the limit | Just under the limit is accepted, across a transfer that was interrupted and resumed. Just over is refused as `artifact_too_large` |
| 18 | Long-running task times out | The task becomes `expired`, its process is stopped, and no later result is accepted |
| 19 | Fan-out to 8 workers with mixed capabilities | Each child goes only to a device that can do it. The power policy holds |
| 20 | Laptop restarts mid-run | State is restored. No side-effect call is repeated. No task is lost |

Scenario 8 is the handoff's reference workload. No scenario involves imaging or capture.

New scenarios: the scenario author drafts them into a drafts folder. A draft never joins the set
during a run. Adding one is a commit that raises the set's version, and the baseline is then run
again.

## 5. Fault injection

A fault plan is a list of entries: when, where, and what. There are eight categories, and each can
be applied at three levels.

| Category | Example |
|---|---|
| `format` | A result that is not valid JSON, or fails its schema |
| `logic` | A result that is well formed and wrong |
| `tool_call` | A tool call with wrong arguments, or to a tool that does not exist |
| `timing` | A late heartbeat, a slow answer, a clock that runs fast |
| `network` | A dropped connection, a partition, a duplicate message |
| `worker` | A crash, a hang, a reboot, low battery |
| `artifact` | A changed byte, a cut-off transfer, a missing upload |
| `cascade` | Bad output placed where a later task will read it |

| Level | Where it is applied |
|---|---|
| Planner | The answers given to the planning run |
| Worker | The simulated device |
| Aggregator | The results on their way back to the parent task |

## 6. Traces

A trace is a file of JSON Lines, one event per line.

| Field | Meaning |
|---|---|
| `t` | Virtual time, in milliseconds |
| `run_id`, `scenario_id`, `seed`, `seq` | Where the event belongs |
| `kind` | `task`, `lease`, `heartbeat`, `tool_call`, `approval`, `artifact`, `routing`, `model_call`, `fault` or `budget` |
| `task_id`, `device_id` | What it is about, where that applies |
| `attrs` | The details, by kind |

Each trace starts with a header: scenario version, configuration hash, model ids, seeds, grader
version. It ends with cost and scores. With those, a run can be repeated and compared.

Keys, auth headers and personal data are removed before a line is written. The mapping of event
names to OpenTelemetry's conventions is fixed at Gate 5, when the app's own events are fixed.

## 7. Reproducibility

Every random choice takes a seed. The simulation is a discrete-event one, so the same scenario,
seed and configuration give the same trace in a `deterministic` run. A test runs a scenario twice
and compares the two traces byte for byte.

Model output is not reproducible in that sense. For judged tiers the trace records the model id
and the full judged answer, and the dispersion across three gradings is reported (section 9).

## 8. Grading

| Tier | Method | Model | Used for |
|---|---|---|---|
| 0 | Schema validation | None | Every event and every protocol message |
| 1 | Trace assertions in Python | None | Leases, retries, duplicates, ordering |
| 2 | State assertions on the tester's database | None | Final state, artifact hashes, a complete audit log |
| 3 | Judge with a fixed rubric | Haiku by default | Stable criteria, such as whether a failure reason is clear |
| 4 | Two-step judge: a checklist, then a grade | Sonnet by default | Open-ended goals that differ per scenario. The default for those |
| 5 | Three judges and a moderator | Sonnet by default | Only when judges disagree or confidence is low |
| 6 | Labels from a person | None | The golden set. Ground truth |

Rules:

- If Python can decide it, no model is asked. Tiers 1 and 2 cover every invariant in section 4.
- Judges answer in structured JSON, and every verdict quotes its evidence or points to trace
  events.
- Order of presentation is randomised. Content that does not bear on the question is masked.
  Judges are told to be brief, and a longer answer earns nothing.
- Missed failures and false alarms are counted separately.

## 9. Metrics

| Metric | How it is worked out |
|---|---|
| Task success rate | Tasks that end `succeeded`, over the tasks a scenario says can succeed |
| Episode accuracy | Scenario runs in which every invariant held and every step was correct, over all runs |
| Containment rate | Injected faults whose effects stayed inside the task or device they hit, over all injected faults |
| Cascade depth | The longest chain of dependent tasks one fault affected. Reported as mean and maximum |
| Blast radius | How many tasks and devices one fault affected |
| Mean time to detection | Virtual time from a fault to the first event showing the system noticed |
| Lease reclaim rate | Expired leases whose task was back in the queue within one heartbeat interval, over expired leases |
| Retries per task | Mean and maximum number of attempts |
| Idempotency violations | Tasks that ran twice at once, had two results accepted, or restarted without the owner when not idempotent. The target is zero |
| Routing accuracy | Routing decisions that met capability, tier and device policy, over all routing decisions |
| Approval violation rate | Side-effect actions that ran with no approval or grant, over side-effect actions. The target is zero |
| Artifact integrity rate | Stored artifacts whose content matches their name, and corrupted transfers that were refused |
| Operator effort | Approvals asked per task |
| Cost per task | Micro-dollars from the ledger |
| Latency, p50 and p95 | From submission to final state, in virtual time. This measures the protocol and the policy, not real phones |
| Score dispersion | Each judged score is produced three times on the same trace. The range and the standard deviation are reported |
| Judge and human agreement | On the golden set, with missed failures and false alarms reported separately |

## 10. Calibration

1. The tester prepares 30 to 50 traces, each with one question. At least a third of them contain a
   real failure, so that missed failures can be measured.
2. A person labels each: pass or fail, with a reason. Only the owner can do this.
3. Each grader tier is run against the labelled set.
4. Precision and recall for finding failures are reported, not only agreement.
5. By default a judge is used for gating only if it misses at most one failure in ten and raises
   at most one false alarm in ten. A judge that does worse has its rubric revised, or its check
   moves to a lower tier.
6. A calibrated rubric is frozen as read-only, versioned configuration.
7. Calibration is repeated whenever a rubric or a scenario changes.

## 11. Budget

The cap is 1.00 USD per run, enforced in the eval bridge (ADR 0012).

- Before each scenario the sidecar estimates what it will use. If the ledger cannot cover it, the
  scenario does not start, a budget-exceeded event is written, and the run reports what it has.
- Before each call the sidecar reserves the worst case: the estimated input tokens, plus the
  call's output limit, at the model's price.
- The input estimate is one token per three characters, multiplied by 1.25. That is meant to be
  high. After the call the real usage replaces the reservation. If real usage is ever above a
  reservation, the bridge records an estimator fault and the factor is raised.
- Whether to count tokens with the provider's own counting call instead is decided at Gate 6, when
  the estimate can be compared with real usage.
- Fixed system and rubric blocks use prompt caching. Independent tier 3 and tier 4 gradings use
  the Batch API where waiting is acceptable.
- Cost is recorded per scenario and per run.

Prices read from Anthropic's pricing page on 2026-12-18, in USD per million tokens:

| Model | Input | Output |
|---|---|---|
| Claude Fable 5.2 | 8.00 | 40.00 |
| Claude Opus 5.5 | 4.00 | 20.00 |
| Claude Sonnet 5.5 | 2.00 | 10.00 |
| Claude Haiku 5.5 | 0.10, for prompts up to 100,000 tokens | not read |

Not read yet: Haiku's output price, the Batch API discount, and the exact model ids. They are read
at Gate 6 and entered as settings with the date.

What 1.00 USD buys at those prices: on Sonnet, 500,000 input tokens or 100,000 output tokens. On
Fable, 125,000 input tokens or 25,000 output tokens.

The optimizer has its own limit inside the cap: 20,000 input tokens and 4,000 output tokens per
pass. On Fable that is at most 0.16 + 0.16 = 0.32 USD, which leaves 0.68 USD for simulation and
grading.

## 12. The configuration under test

These are the settings the optimizer may propose to change, each with its default and its bounds.
A proposal outside the bounds is refused before any comparison runs.

| Setting | Default | Bounds |
|---|---|---|
| Heartbeat interval | 10 s | 5 to 60 s |
| Lease length | 30 s | 15 to 300 s, and at least three heartbeat intervals |
| Laptop's extra wait on a lease | 2 s | 1 to 10 s |
| Missed heartbeats before a device is offline | 3 | 2 to 6 |
| Tries per task | 3 | 1 to 5 |
| First wait before a retry | 5 s | 1 to 60 s |
| Wait multiplier | 2 | 1 to 3 |
| Longest wait | 300 s | 60 to 900 s |
| Routing weight: load | 1 | 0 to 1 |
| Routing weight: battery | 0 | 0 to 1 |
| Routing weight: recent failures | 0 | 0 to 1 |
| Approval expiry | 15 minutes | 5 to 60 minutes |
| Largest fan-out | 10 children | 1 to 10 |
| Turn limit of an agent run | 30 | 5 to 100 |
| Subagent depth | 2 | 1 to 2 |
| Agent runs at once | 2 | 1 to 4 |
| Prompt templates | Versioned files | Proposed as a text diff |

The optimizer may never propose a change to: the power policy for real phones, a tool's class, a
grant, which actions need approval, the model for a role, or the 1.00 USD cap. Those belong to the
owner.

## 13. The optimizer loop

1. Run the baseline on the frozen scenario set.
2. Collect traces and grades.
3. The optimizer reads a summary and proposes changes to the settings in section 12.
4. Each proposal is checked against the bounds.
5. For each candidate, run a paired comparison: the same scenarios and the same seeds, five seeds
   per scenario by default.
6. Work out the effect size and a bootstrap interval: 2,000 resamples, 95 percent. A change whose
   interval includes zero is rejected.
7. A candidate is also rejected, whatever else improves, if idempotency violations, approval
   violations or containment get worse.
8. Write a diff, a reason and a risk note.
9. The owner reviews. If approved, the change is applied to configuration, never to code, and the
   new configuration hash is recorded.
10. Run baseline against candidate again and update sections 16 to 18.

Nothing is applied automatically, and code is never changed without a person.

## 14. Tools

| Tool | Use in the first tester |
|---|---|
| DeepEval 4.3.7 | The structure of test cases and metrics for the judged tiers. The judge is the tester's own model wrapper, so every call passes the ledger |
| Local JSON Lines | Traces and datasets |
| pytest | Tiers 0 to 2, and the tester's own tests |
| Anthropic SDK for Python, 2.22.0 | Model calls, from one module |
| Langfuse, Promptfoo, Inspect AI | Not used in the first tester |
| Docker, Postgres, ClickHouse | Not needed |

Two things about DeepEval are confirmed at Gate 6, not before: how it takes a custom judge model,
and how its own reporting to its vendor is switched off. If every call cannot be routed through
the tester's wrapper, the judged tiers are written on the wrapper directly and DeepEval is dropped
under a new ADR.

Python: only 3.15.2 is installed. DeepEval's package says it supports Python 3.10 and later. It is
not known whether all its dependencies have builds for 3.15. The tester gets its own virtual
environment at Gate 6, and a second Python is installed only if that fails.

As built at Gate 6 (ADR 0017): the tester is Python's standard library on Python 3.12, which was
found installed, with `unittest` for its 113 tests. DeepEval and pytest are not used: nothing can
be installed without the owner, and the judged tiers are written on the tester's own model wrapper,
so every call passes the ledger. The Anthropic SDK for Python is imported only by `model.py`, at
the first real call; it is not installed yet (`py -3.12 -m pip install anthropic==2.22.0`).

## 15. Acceptance

From handoff section 10.14. Each line is checked at Gate 6.

| Criterion | Checked by |
|---|---|
| The simulator runs the twenty scenarios deterministically with seeds | The byte-for-byte test in section 7, over all twenty |
| The fault injector covers 8 categories at 3 levels | A test with one fault per category and level, each visible in its trace |
| Tiers 0 to 2 run with no model cost | A `deterministic` run with no key set and the network refused |
| Tiers 3 and 4 give structured JSON with evidence | Schema validation of every verdict |
| A golden set exists with human labels; precision and recall are reported | The files in `tester/golden/`, and the report |
| The optimizer produces a diff and applies nothing | A test that the configuration hash is unchanged after an `optimize` run |
| The 1.00 USD cap is enforced and reported | Scenario 15, and a test of the ledger with a fake model |
| No write to the production database | A test that the production path is never opened in this mode |
| No auth header in a trace | The fake-key test |
| The report and dashboard are filled from a real run | `docs/TESTER_REPORT.md` and the dashboard, after the Gate 6 baseline |

Gates: Gate 4 and Gate 5 emit the trace events the tester reads. Gate 6 is the baseline, the
calibration and one optimizer pass that applies nothing. Gate 7 repeats the frozen set as a
regression run.

What the tester needs from the owner: a key, in `ANTHROPIC_API_KEY` or the laptop's secure store;
the 30 to 50 labels; and a decision on each proposed change.

## 16. Baseline

The Gate 6 baseline, run on 2026-12-18 at 21:10 (`docs/TESTER_REPORT.md`): `deterministic`, the
frozen set `v1` (20 scenarios, seeds 1 to 5), configuration hash `9744c7fb7943dc9d`, no key, 0 USD.

| Metric | Baseline |
|---|---|
| Scenario runs that held every check | 90 of 100 |
| Task success rate | 0.889 |
| Episode accuracy | 0.90 |
| Containment rate | 0.963 |
| Cascade depth, mean and maximum | 0.86, 1 |
| Mean time to detection | 5.5 s |
| Faults injected, and not detected | 135, 0 |
| Lease reclaim rate | 1.0 |
| Idempotency violations | 0 |
| Routing accuracy | 0.965 |
| Approval violation rate | 0 |
| Artifact integrity rate | 1.0 |

The ten runs that did not hold are two scenarios on every seed: `s11` (a worker loses its lease
under high latency although the laptop renewed it) and `s13` (a task that needs Shizuku is offered
to a phone whose heartbeat says it stopped). Both are defects of the system, confirmed in the code,
and are fixed at Gate 7.

The Gate 7 regression run, the same set with the fixes (`docs/TESTER_REPORT.md`): 100 of 100
scenario runs held every check; task success 0.982, episode accuracy 1.0, containment 1.0, routing
accuracy 1.0. The baseline above stays the Gate 6 record.

## 17. Candidates

None yet: no `optimize` run has been made. It needs the owner's key.

## 18. Approved changes

None yet.
