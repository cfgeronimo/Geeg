# ADR 0004: Swarm architecture

Status: accepted as the architect's default on 2026-12-18. For the owner's review at the plan gate.

## Context

The handoff (sections 3, 7 and 8) sets the roles: one laptop coordinator, the N30 as task origin,
and eight worker phones that are "maximized workers". It asks for leases, retries, idempotency and
offline queues. The 0.5 line adds two house rules that protect the phones and the owner's data:
a power rule for starting phones, and a rule that nothing personal reaches a worker phone
(`CONFLICT_MAP.md` rows E3 and E4).

## Decision

### Shape

1. Hub and spoke. The laptop is the only coordinator. Phones never talk to each other.
2. Phones open the connection. The laptop never opens a connection to a phone, so a phone needs
   no inbound port.
3. Three trust tiers. `personal`: the N30, through the device bridge. `worker`: a swarm phone,
   through the worker program. `untrusted`: seen but not paired, or unpaired; it receives nothing.
4. The swarm is eight workers by default and up to ten by setting.

### The worker program

5. The worker is one Rust program for Android (64-bit ARM) that runs inside Termux. It uses the
   same protocol crate as the laptop, so the message formats have one implementation. One build
   with baseline ARMv8-A features covers all the phones.
6. Shizuku is optional. The worker uses it through `rish` when it is present, reports its state in
   the capability manifest, and never assumes it survived a reboot. The worker uses no root.
7. A worker APK is added only if evidence at Gate 4 shows Termux being stopped in the background,
   or a task needing foreground execution.
8. Default policy is the broad tool surface: shell, files, installed package tools, network, long
   scripts and local artifacts. A task narrows it only with a reason written in the task policy.
9. A worker holds no model-provider key. When a task needs model reasoning, the laptop does it and
   sends the worker concrete work.
10. Every worker action goes to an action ledger on the phone (an append-only file) and to the
    laptop's audit log.

### Tasks and scheduling

11. A task may have a parent and may depend on other tasks, so tasks form a graph. A fan-out is one
    parent with many children. The parent ends when every child has ended, and reports which
    children failed and which artifacts are missing. The graph can change as results arrive.
12. The orchestrator is a pure state machine: events in, effects out, and the clock passed in. It
    does no input or output itself. The same crate runs inside the app and inside a headless
    program, `geeg-simhost`, that the tester drives. So the simulator exercises the real scheduling
    code, with a virtual clock.
13. Routing uses no model. It filters by required and forbidden capabilities, then by trust tier
    and sensitivity, then by device policy (allowed hours, battery, heat), then picks the device
    with the fewest running tasks, with the device id as the tie-break. The weights are settings.

### Leases and retries

14. Only the laptop's clock counts. A lease carries a `lease_id` and a time to live. By default a
    worker sends a heartbeat every 10 seconds and a lease lasts 30 seconds.
15. A result is accepted only from the current lease. A late result from an old lease is recorded
    and dropped.
16. A worker that cannot renew its lease stops the task's process.
17. A task says whether it is idempotent. A task that is not, and whose outcome is unknown, is not
    retried automatically: it becomes `blocked` and the owner decides.
18. Duplicates are removed twice: by `idempotency_key` when a task is submitted, and by task id
    and attempt number at the worker.

### Protecting the phones and the owner's data

19. Every envelope is marked `personal` or `work`. A device of the `worker` tier receives `work`
    only. Tasks from the N30 start as `personal`. The packets the laptop sends to workers are built
    by one function that copies only listed fields, never memory or a transcript. One test checks
    this, and it uses no model.
20. Real phones follow a power policy: at most three start work in one wave, starts are 20 seconds
    apart, a listed group of phones may have only one member in a wave, and charge is held between
    40 and 80 percent. It is on by default for real phones and set per scenario in the simulator.
    Every number is a setting.

## Alternatives

- A Python worker script. Rejected: it would be a second implementation of the protocol and the
  lease rules, which then drift apart.
- A worker APK first. Rejected by the handoff: Termux and Shizuku come first.
- Phones coordinating among themselves. Rejected: the handoff sets a hub, and one coordinator is
  far simpler to reason about and to test.

## Consequences

- Building the worker needs the Android target for Rust, either cross-compiled on the laptop or
  built inside Termux. That choice is made at Gate 4.
- Where the worker keeps its identity key is decided at Gate 4 (ADR 0008).
- The phones are rooted today because the 0.5 farm needs it. The Phase 2 worker does not use root,
  and does not start or stop the farm's model server on a phone.
- Each phone already runs Termux with the 0.5 line's own worker agent, started at boot by a root
  script. The Phase 2 worker keeps to its own folder in Termux and does not read, change, start or
  stop that agent or its files. Both share the phone's memory with the model server; what is left
  for Phase 2 tasks is measured at Gate 4.
- One phone, P4, runs Android 9 by its own record. The worker assumes no Android version: it reads
  the version into its manifest. How Shizuku is started on Android 9 is checked at Gate 4.
- The 0.5 line has its own worker plan, in which every program that uses a phone takes a lease
  from one shared gate. Whether a Phase 2 task on a real phone must take that lease is decided at
  Gate 4, with the owner, before any real phone is used.
