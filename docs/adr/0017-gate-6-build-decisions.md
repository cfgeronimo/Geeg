# ADR 0017: Decisions made while building Gate 6

Status: made by the architect on 2026-12-18, while building the tester. Each is for the owner to
overrule.

## Context

Gate 6 is the tester: the sidecar, the simulator, the scenarios, the metrics and the reports; a
baseline run, a calibration against the owner's labels, and one optimizer pass that applies
nothing (`docs/PHASE2_SPEC.md`, "Gates"; `docs/HARNESS_PLAN.md`; ADR 0012). The owner asked on the
night of 2026-12-18 for the remaining gates to be finished without stopping to ask. No key was
used: the graded and optimize runs, and the calibration, are the owner's.

## Decisions

| Made at | Decision | Why | Cost if it is wrong |
|---|---|---|---|
| Sidecar | The tester is Python's standard library only, on Python 3.12 (`py -3.12`, installed), with `unittest`. DeepEval and pytest are not used | No package can be installed on this laptop without the owner; DeepEval's custom judge and its reporting switch could not be checked offline (HARNESS_PLAN section 14 named this exit); the judged tiers are written on the tester's own model wrapper, so every call passes the ledger | The judged tiers are the tester's own code, not DeepEval's |
| Sidecar | The one module that may call the model, `model.py`, imports Anthropic's Python SDK lazily, at the first real call, and no other module imports it (a test checks). The SDK is not installed here: a graded or optimize run says so and stops before anything is reserved. The plan's pin is `anthropic==2.22.0` | HARNESS_PLAN section 14; ADR 0012, point 6 | The owner installs it before the first graded run |
| Sidecar | The SDK's client is built with the base URL fixed to `https://api.anthropic.com`, no retries, no proxy taken from the environment, and no server-side fallback; `ANTHROPIC_BASE_URL` is refused unless it names that host; `ANTHROPIC_LOG` stops the run | Hard rules 9, 12 and 17; the same as the app's client (ADR 0016) | A network that needs a proxy cannot reach the API |
| Bridge | `geeg-eval` starts the sidecar with `py -3.12 -E -s -m geeg_tester`, from `tester/`, only when `GEEG_EVAL=1`, and sets `GEEG_EVAL_BRIDGE=1` so the sidecar knows the ledger is held. A key from the app's store goes to the sidecar on its standard input, and `ANTHROPIC_API_KEY` is then removed from its environment; a deterministic run is given no key at all | ADR 0012, points 1 and 2 | None |
| Bridge | The ledger refuses a reservation past 1.00 USD and every reservation after a refusal; a request number is used once; a call that cost more than its reservation is recorded as a fault of the estimator. Every ledger event goes to the run's `budget.jsonl` | ADR 0012, points 3 to 8 | None |
| Bridge | The sidecar is ended, with everything it started, when it runs past 30 minutes or says nothing for 5. It sends a `progress` line after every scenario and seed, and again after 50 seconds of silence | ADR 0012, point 7 | A scenario that thinks for more than five minutes in silence is ended |
| Simulator | The sidecar plays the phones, the network and the laptop's core around the real orchestrator in `geeg-simhost`: the simulated worker follows the rules of `swarm-worker`, the laptop's shim those of the core (results, artifacts, approvals). It uses the lease ids the orchestrator gave, never placeholders | The orchestrator's own bookkeeping is what is graded | A rule of the core or the worker that the shim does not copy is not exercised |
| Simulator | Scenario 20 restarts the orchestrator in place: `geeg-simhost` has no command to rebuild one from stored tasks. The database's side of a restart is the core's own kill-and-restart test (Gate 7) | No simulator command was added for it | The tester alone does not prove a restart from the database |
| Simulator | The planning and aggregating agent runs of a scenario are scripted in the sidecar: `geeg-simhost` hosts no agent runtime. Their simulated cost goes through the real wrapper and a local ledger, and costs nothing | A deterministic run asks no model | The agent runtime is graded by its own tests (Gate 5), not by the scenarios |
| Results | A run writes `summary.json` (format `geeg-tester-summary`, version 1), `report.md`, its traces, its own SQLite database `tester.db`, which refuses any path named `geeg-harness.db` or under the app's data folder, and `budget.jsonl`. `geeg-eval` writes each run to `tester/runs/<kind>-<time>/`, which git ignores | ADR 0012, point 9; the dashboard reads these files | None |
| Dashboard | The app reads the runs from the tester's folder, found from where the program is, from `GEEG_TESTER_DIR`, or as the owner picks it, and starts nothing | ADR 0012 allows the dashboard to start a run; reading is enough for Gate 6 | Runs are started from a terminal |
| Baseline | The Gate 6 baseline is a `deterministic` run of the frozen set `v1` (20 scenarios, 5 seeds each), with no key. Its findings are reported as found, not fixed at this gate | Tiers 0 to 2 cost nothing; fixing the core and the worker is hardening, Gate 7 | The baseline holds two known defects |

## Known limits

- No graded run, no optimizer pass and no calibration: they need the owner's key, the SDK and the
  owner's 30 to 50 labels (`tester/golden/` does not exist).
- The simulated worker and laptop are copies of the real rules, read from the code; a rule copied
  wrongly makes a finding that is the tester's, not the system's. Each finding is to be confirmed
  against the real code before it is fixed.

## Consequences

- `docs/HARNESS_PLAN.md` (sections 14 and 16 to 18), `docs/ARCHITECTURE.md` (section 15) and the
  README say what was built; `docs/TESTER_REPORT.md` holds the baseline.
- Overruling a decision here means a change to the code it names, and its tests.
