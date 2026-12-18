# ADR 0012: The tester's budget guard and isolation

Status: accepted as the architect's default on 2026-12-18. For the owner's review at the plan gate.

## Context

The handoff (section 10) asks for a tester behind the flag `GEEG_EVAL=1`, with a hard cap of 1.00
USD per run "enforced in the eval bridge", which is Rust. The model calls are made in the Python
sidecar. The tester must never write to the production database, must reach only
`api.anthropic.com`, must use no real phone by default, and must keep keys out of traces.

## Decision

### Starting a run

1. The sidecar is started only by the eval bridge, through the program `geeg-eval` or the tester
   dashboard, and only when `GEEG_EVAL=1`.
2. The key comes from `ANTHROPIC_API_KEY` or from the laptop's secure store. When it comes from the
   store, the bridge passes it to the sidecar over standard input. It is never on a command line,
   in a file, in a trace or in a log.

### The budget

3. The eval bridge keeps a ledger for the run, in micro-dollars.
4. Before every model call the sidecar asks the bridge to reserve the worst case: the estimated
   input tokens plus the call's output limit, at the model's price. After the call it reports the
   real usage and the bridge settles the difference.
5. If a reservation would take the run past 1.00 USD, the bridge refuses it, writes a
   budget-exceeded event, and the run stops and reports the results it has. Nothing is cut short
   silently.
6. One wrapper in the sidecar is the only code that can call the model, and it cannot call without
   a reservation. A test checks that no other module imports the SDK.
7. If the sidecar stops answering, the bridge ends its process.
8. Cost is recorded per scenario and per run. There is no daily cap, as the handoff says.

### Isolation

9. The tester has its own plain SQLite database (ADR 0007). The production database path is never
   opened in this mode, and a test checks that.
10. The sidecar's HTTP client refuses any host except `api.anthropic.com`. DeepEval's own reporting
    is switched off; the exact switch is confirmed at Gate 6.
11. The simulator is the default. A real phone takes part only when a separate flag names it.
12. Traces are JSON Lines. Keys, auth headers and personal data are removed before a line is
    written, and a test feeds a fake key through a run and checks that it appears nowhere.

### How the simulator reaches the real code

13. The sidecar drives `geeg-simhost`, a headless program built from the same orchestrator crate
    as the app, over JSON Lines on standard input and output, with a virtual clock. The fake N30
    and fake workers are a discrete-event simulation in the sidecar.
14. Faults in model output are injected at the `ModelGateway` boundary (ADR 0009), not by editing
    prompts. Faults in devices and the network are injected in the simulation.
15. Every random choice has a seed. Each trace carries the scenario version, the configuration
    hash, the model ids, the seeds and the grader version.

### The optimizer

16. The optimizer proposes changes to configuration only. It writes a diff, a reason and a risk
    note. It applies nothing. A person approves, the change is applied to configuration, and the
    configuration hash is recorded.

## Consequences

- Tester runs are not unit tests, and `app/src/test` keeps its rule about real keys and hosts.
- The tests of the simulator and of the graders use no key and no network, so they can run with
  the rest of the test suite.
