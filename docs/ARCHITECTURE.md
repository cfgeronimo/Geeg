# Architecture

This document describes how Phase 2 is built: the programs, what each part owns, the data, and how
a task moves through the system. It follows the handoff (`docs/ARCHITECT_HANDOFF.md`, sections 3,
5, 6, 8, 9 and 12). Where a choice has an ADR, this document states the choice and points to the
ADR for the reasons. The message formats are in `docs/PROTOCOL.md`.

Gate 2 is built (`docs/GATE2_REPORT.md`); the rest is a plan. Numbers given as defaults are
settings. Numbers given as budgets are targets, and section 18 says when each is measured.

## 1. Roles

| Role | Device | Program | Owns |
|---|---|---|---|
| Coordinator | The Windows laptop | Geeg Harness (`app.geeg.harness`) | The session log, planning, dispatch, approvals, the artifact store and the audit log |
| Personal device | The OnePlus Nord N30 | The device bridge, in its own small app (`app.geeg.bridge`) | Sending tasks, answering approvals, receiving results |
| Workers | Eight phones, up to ten by setting | The worker program, inside Termux | Running concrete work and reporting it |

There is one coordinator. Phones never talk to each other, and the laptop never opens a connection
to a phone: every phone connects to the laptop (ADR 0004).

The Phase 1 chat app is not part of this. It keeps working as it does today, and none of its files
change.

## 2. Repository layout

```
app/                    Phase 1 Android app. Not restructured, not edited.
mobile/devicebridge/    Android library: pairing, task inbox, approvals, heartbeat, results.
mobile/bridgehost/      Small Android app that carries the library to a phone.
laptop/src-tauri/       The Tauri program.
laptop/src/             The UI: React and TypeScript.
laptop/crates/          The Rust core's library crates, geeg-simhost and geeg-eval.
swarm-worker/           The worker program for phones.
tester/                 The Python tester.
protocol/v1/            JSON Schemas and example messages.
scripts/                Build and check scripts, including the heavy-job wrapper.
docs/                   These documents.
Cargo.toml              One Cargo workspace for laptop/ and swarm-worker/.
```

`settings.gradle.kts` gains two `include` lines for the new Android modules. Nothing under `app/`
changes (ADR 0011).

Phase 2 never creates `laptop/swarm`, `laptop/geeg-hub`, `evalloop/`, `llama/` or `tools/`. The
unmerged 0.5 line uses those names, and staying clear of them keeps a later merge from colliding
on those paths (ADR 0005).

## 3. The laptop app

### Processes

| Process | When it runs | What it may do |
|---|---|---|
| Rust core | While the app is open | Everything privileged: the database, secrets, files, the shell, the device listener, model calls, MCP clients, the audit log |
| Web view (WebView2) | While a window is open | Draw the UI and call the core's typed commands. Nothing else |
| MCP servers | While enabled | Offer tools. Each is a child process, or a local address the owner listed |
| Tester | Only during a tester run | See section 15 |

Closing the window leaves the core running in the tray, so tasks and device connections continue.
Quitting from the tray stops it.

### The web view is the least trusted part

- It loads only files bundled with the app. Its content policy allows no remote script, and no
  network connection of its own.
- It gets three plugins: dialog, notification and global shortcut. It gets no SQL, file, shell or
  HTTP access (ADR 0003).
- It never receives a key, a raw auth header, or a file path it could open by itself. The command
  that stores a secret is write-only: asking for it back returns only "set" or "not set".

### Commands and channels

Request and response go through Tauri commands. Streams go through Tauri channels. The commands
are grouped: tasks, runs, approvals, devices, pairing, tools, grants, audit, memory, settings,
secrets, backup, tester and palette search.

Run events are stored before they are sent, each with a sequence number. A screen that opens or
reopens reads the stored timeline from the database, then follows the channel from the last number
it read. It never depends on having seen the live stream.

## 4. Components

One library crate per component (ADR 0003).

| Crate | Owns | Input and output |
|---|---|---|
| `protocol` | Message types, and validation against the schemas in `protocol/v1/` | None |
| `orchestrator` | Task lifecycle, queue, routing, leases, retries, duplicates, dependencies, deadlines, cancellation | None: events in, effects out, clock passed in |
| `agent_runtime` | The agent loop, context building, streaming, checkpoints, compaction, the todo list, run history | Model calls, through one model interface |
| `tool_registry` | MCP clients, built-in tools, tool classes, grants, switching tools on and off | Child processes, local connections |
| `device_registry` | The rules of pairing, the check of a session proof, and what a manifest means for routing | None; `core` calls it |
| `transport` | The TLS listener and its certificate, WebSocket connections, artifact transfer, discovery. It carries frames and decides nothing | Network |
| `storage` | The database, migrations, the artifact store, backup and export | Disk |
| `secrets` | DPAPI | Windows |
| `eval_bridge` | Starting the tester, and the tester's budget ledger | A child process |
| `telemetry` | Structured events, redaction, the optional exporter | Disk; network only if the owner turns the exporter on |
| `core` | The main loop below: it stores each event before anything is done about it, and reads every task back on start. It also holds everything about phones: the open pairing, the paired devices, their sessions and the outbox. Who is let in is decided here and nowhere else | Through `storage`, `secrets` and `telemetry` |

The core's main loop takes events (a message from a device, a tool result, a timer tick, a command
from the UI), passes them to the orchestrator, and carries out the effects it returns: write to
the database, send a message, start a run. Because the orchestrator does nothing itself, the same
code runs under a virtual clock in `geeg-simhost` (ADR 0004).

## 5. Data

One SQLite database, encrypted with SQLCipher. Its key is random, wrapped by DPAPI and kept beside
it (ADR 0007). Schema changes are numbered migrations that run at start.

| Table | Holds |
|---|---|
| `tasks` | One row per task: its envelope, state, parent and attempt count |
| `task_deps` | Which task waits for which |
| `attempts` | One row per try: device, lease, start, end, and the result or error |
| `events` | Every state change and run event, append-only. This is the session log |
| `runs`, `run_steps` | Agent runs and their checkpoints |
| `tool_calls` | Each tool call: tool, class, arguments after redaction, result reference, timing |
| `approvals`, `grants` | Approval requests with their answers, and standing grants |
| `devices` | Paired devices: id, name, tier, public key, where the key is kept, last manifest, last seen |
| `artifacts`, `task_artifacts` | Artifacts by SHA-256, and which task made or used each |
| `memory` | Harness memory, with full-text search |
| `settings`, `config_versions` | Settings, and each saved version with its hash |
| `audit` | The audit log, append-only |
| `spend` | Cost per model call, per run and per day |
| `mcp_servers`, `tools` | Configured servers with their pinned versions, and their tools |

Secrets are not in the database. Provider keys, the listener's private key and the database key
are DPAPI blobs in their own files.

One program at a time uses a data folder. The core holds a lock file there while it runs, and a
second copy of the app says that it is already running.

Artifacts are files in a folder, each named by its SHA-256. The database holds their size, type
and links.

Times are UTC milliseconds from the laptop's clock. Money is whole micro-dollars in a 64-bit
integer, rounded up, as in Phase 1.

Backup copies the encrypted database and the artifact folder; it can be restored only under the
same Windows account. Export writes a separate readable bundle without secrets, and import reads
it back (ADR 0007).

As built at Gate 7 (ADR 0018):

- A backup is a folder `geeg-harness-backup-<UTC time>` in the folder the owner picks: the
  database copied whole while the engine holds its only writing connection, the wrapped database
  key, the certificate and its wrapped key, the providers' wrapped keys, the artifacts, and a
  manifest (`backup.json`) of every file's size and SHA-256, written last.
- An export is a folder `geeg-harness-export-<UTC time>`: `export.jsonl`, a header line with the
  counts of each table's rows and the artifacts' names, then one line for each row, redacted once
  more; and the artifacts. The delivery tables and the search index are left out.
- A restore or an import is checked, staged in `staged.json` with the SHA-256 of what was
  checked, and carried out when the app starts again, with the data folder's lock held, before
  the database opens. What it replaces is moved to `replaced-<UTC time>` in the data folder, never
  deleted. The swap is written down first in `replacing.json`, and one cut off is undone at the
  next start.
- An import makes a new database with a new key; the certificate and the providers' keys stay.
  Nothing imported acts for the owner: its phones must be paired again, its grants are withdrawn,
  its MCP servers are switched off, the tools go back to their default classes, and every task
  that had not ended is canceled.
- An artifact missing from the disk does not stop a backup or an export: it is named as missing.

## 6. A task's life

```
created -> queued -> assigned -> running -> succeeded | failed
                                   |
                                   +-> needs_approval -> running
                                   +-> blocked -> (the owner decides)
any open state -> canceled, or expired when the deadline passes
```

| From | To | Cause |
|---|---|---|
| created | queued | Every task it depends on has succeeded, or it depends on none |
| created | failed | A task it depends on failed or was canceled (`dependency_failed`) |
| queued | assigned | The router chose a device, or the local agent, and issued a lease |
| queued | failed | No paired device has a required capability (`no_capable_device`) |
| assigned | running | The worker claimed the offer |
| assigned | queued | The worker declined, or the lease ran out unclaimed |
| assigned | blocked | The offer of a task marked not idempotent ran out unclaimed: the device may have started it |
| running | needs_approval | A tool call or action waits for the owner |
| needs_approval | running | Approved |
| needs_approval | failed or queued | Denied or expired: fail, or route elsewhere, as the task's policy says. Routed elsewhere, it is offered again only when the first device's lease has run out |
| needs_approval | queued, blocked or failed | Its lease ran out while it waited: treated as for a running task |
| running | blocked | The outcome is unknown and a repeat could do harm, or the run needs the owner for something other than an approval |
| blocked | queued, succeeded, failed or canceled | The owner decided: run it again, accept a result that came late, or cancel it |
| running | queued | The attempt failed or its lease ran out, and tries remain |
| running | blocked | The same, for a task marked not idempotent: another try would be a second start |
| running | succeeded | A result arrived under the current lease, and every artifact it names is stored and verified |
| running | failed | The attempt failed and no tries remain, or the error cannot be retried |
| any open state | canceled | The owner or the parent canceled it |
| any open state | expired | Its deadline passed |

`expired` means the task's deadline passed. A lease running out is different: it ends one attempt,
not the task.

A capability that a paired device has, but only on a phone that is offline, does not fail the
task. The task waits in `queued` until a device returns or the deadline passes.

There are two kinds of task. An `agent` task needs model reasoning and runs only in the laptop's
agent runtime. A `work` task is concrete: a shell command, a script, or a read-only probe. It runs
on a worker phone or on the laptop and needs no model. A task from the N30 usually arrives as an
`agent` task; its run plans the job and creates `work` tasks as children.

Tasks form a graph: a task may have a parent and may depend on other tasks. A fan-out is one
parent with many children. The parent ends when every child has ended, and its result lists which
children failed and which artifacts are missing. A graph with a cycle or a missing dependency is
refused when it is submitted.

## 7. Routing

Routing uses no model (ADR 0004). For each queued task the router:

1. Keeps the devices that have every required capability and no forbidden one.
2. Drops devices whose tier may not see the task. A `worker` device receives `work` tasks only,
   never `personal` ones.
3. Drops devices whose own policy says no: outside allowed hours, battery or heat past the limit,
   or no free slot.
4. Picks the device with the fewest running tasks. The device id breaks a tie.

The laptop sends the chosen device an offer with a lease. The device claims it, or declines with a
reason. A decline returns the task to the queue with that device left out. So does an offer that
nobody claims. When every capable device that is connected has been left out, the list is cleared
and the task is offered again after the first retry wait.

The laptop itself is a device of its own tier, `local`. An `agent` task runs only there, on the
agent runtime, which shows as the capability `agent`. A `personal` device may run any `work` task.
A `worker` device may run a `work` task whose sensitivity is `work`. An `untrusted` device gets
nothing.

Real phones also follow a power policy: at most three start work in one wave, 20 seconds apart,
one member of a listed group per wave, and charge held between 40 and 80 percent. Every number is
a setting (ADR 0004).

As built at Gate 4 (ADR 0015):

- A device's own limits come from its manifest: the charge and the heat at which it takes no
  work, and its hours, which the core turns from the laptop's local time into minutes on the UTC
  clock when the phone signs in. The owner can put a phone in a power group.
- What a heartbeat says about charge, charging, heat, free slots and free storage (to 64 MB)
  reaches the orchestrator as a stored event, `DeviceStatus`, when it changed. A device that may
  run a task but cannot take it now (too little charge and not charging, too hot, outside its
  hours, no free slot, not enough free storage) makes the task wait; it never fails it. A task
  fails as `no_capable_device` only when no paired device could ever run it: free storage is
  judged against the device's whole storage. A reading the device does not report counts as no
  objection, except free storage that a task asks for.
- The power policy holds for devices of the worker tier. An idle phone that is offered work is a
  start; three starts make a wave, and the next wave comes 20 seconds after the first start of
  the last one; a phone of a power group that has started in this wave keeps the others of its
  group waiting. A phone that is already working, or that started in this wave and finished, is
  not a new start. No phone below 40 percent starts work unless it is charging. The 80 percent
  bound is not built: holding a charge below it needs control of the charger, which needs root.
- The orchestrator wakes itself when a device's hours begin or the next wave may start.

## 8. Leases, retries and duplicates

- Only the laptop's clock counts. A phone's clock is never trusted for a deadline or a lease.
- A lease has an id and a time to live. By default a device sends a heartbeat every 10 seconds and
  a lease lasts 30 seconds. A task may ask for a longer lease.
- The worker counts the lease from the moment it sent its last acknowledged heartbeat. The laptop
  counts from the moment it received that heartbeat, plus 2 seconds. So the worker always gives up
  first.
- A worker that cannot renew stops the task's process. When a phone wakes from sleep, the worker
  checks its leases before it does anything else.
- A result is accepted only under the current lease. A result under an old lease is recorded and
  dropped.
- When a lease runs out, a task marked idempotent returns to the queue within one heartbeat
  interval. A task marked not idempotent becomes `blocked`, and the owner decides: run it again,
  accept a result that was recorded late, or cancel it.
- Retries: three tries by default, waiting 5 seconds and then doubling, up to 300 seconds. A try
  is an attempt that started, which means it was claimed. A declined or unclaimed offer is not a
  try. A lease that runs out is a try, and the task waits after it like after any failed try.
- For a task marked not idempotent there is no second try by itself. A failed attempt that could
  be retried, a lease that runs out, and an offer that runs out unclaimed all leave it `blocked`.
  The owner's "run again" allows one more start.
- A result that claims success while the task waits for approval is recorded and dropped.
- A lease's id follows from the task's id and the attempt number, so the same events always give
  the same ids.
- Duplicates are removed twice: by `idempotency_key` when a task is submitted, and by task id and
  attempt number at the worker.
- After the laptop restarts, each lease that was live gets one fresh full term, so the laptop's
  own downtime is not charged to a worker. A sleep counts the same: when the core sees that more
  than 15 seconds passed between two looks at the clock, it treats it as a restart.
- A task is offered to a second device only when the first can no longer hold its lease: the
  device said so itself, by declining or by reporting a result, or the lease ran out on the
  laptop's clock. A cancel that was sent is not enough, because it may not have arrived. This
  also holds when the owner runs a blocked task again.
- Lengths of time in a task are bounded: a deadline of at most a year, a lease of at most a day.
  The code counts times without overflow.

The guarantee: at most one attempt of a task holds a live lease at any time; at most one result is
ever accepted for a task; and a task marked not idempotent is never started a second time without
the owner.

## 9. The agent runtime

There is one run per attempt of an `agent` task. The loop:

1. Build the context: the task, the role's instructions, the harness memory that matches, the todo
   list, earlier steps or their summary, and the tools on offer.
2. Call the role's model, streaming its output to the run view.
3. For each tool call the model asks for: look up the tool's class and any grant, ask for approval
   if one is needed, run the tool, and record the call and its result.
4. Write a checkpoint.
5. Repeat until the model finishes or a limit stops the run: turns, budget, deadline or cancel.

| Part | How it works |
|---|---|
| Checkpoints | Written after every step, so a run continues from its last one after a restart |
| Compaction | When the context nears the model's limit, older steps are replaced by a summary written by the compactor role. The full steps stay in the database |
| Todo list | A short list of steps the run keeps and updates, shown in the run view |
| Run history | Each run records its model, effort, prompt version, settings hash, tokens and cost, so two runs can be compared |
| Cancel | Checked between steps, and passed down to a running shell command and to child tasks |
| Subagents | A subagent is a child `agent` task with a written brief, a narrower set of tools and a share of the parent's budget. Depth is at most two. By default at most two agent runs are active on the laptop at once |
| Workers | The tool `worker.dispatch` creates child `work` tasks, and `worker.collect` gathers their results. Dispatch is a side-effect tool |

Models are set by hand (handoff section 9, ADR 0009). Each role (planner, agent, compactor and
subagent) has an explicit model and effort in Settings. A model that is not available fails the
run with a clear error. Nothing is substituted, routed or inferred. The Phase 1 chat router is not
used here.

Model calls go through one interface in the core. It has a real implementation, and a fake one for
tests and for `geeg-simhost`. Spend is checked before each call: a task has a budget, and each
provider has a daily cap, 1.00 USD by default. Going past either needs an approval.

As built at Gate 5 (ADR 0016):

- The agent runtime is a device of the laptop (tier local, capability `agent`). It claims agent
  tasks and runs each on a thread of its own; the thread comes back into the engine for every
  decision through a handle that does not keep the engine alive, and calls models and tools
  outside the engine's lock. It claims a task of the owner's own only while fewer than the
  setting (two, four at most) are held, and declines the rest until a place frees; subagents are
  always claimed and start at once, three at most for a run. A call on its way holds its worst
  case against the day's cap, and subagents' budgets come out of what their task has left.
- The loop is `geeg-agent-runtime`: a plan (for a task of its own), then model calls and tool
  calls, the results of one reply going back together, and simple compaction (the conversation
  becomes one message with the task and a summary; the steps stay in `run_steps`). The system
  prompt and the tools are fixed for a run, and assistant turns go back exactly as the provider
  sent them.
- The model interface is `geeg-model-gateway`: neutral types, a fake model, prices, and the
  Anthropic client on the official Rust SDK, pinned, with the key from the store at each call
  and the host fixed. No fallback to another model is ever asked for.
- Each run records its model, effort, the prompt's version, a hash of its settings, its tokens
  and its cost (`runs`), every step (`run_steps`), every tool call (`tool_calls`), what it was
  given from memory (`memory_reads`) and each call's cost (`spend`).
- The run view reads the text of a reply in progress about once a second.

## 10. Tools, the shell and approvals

### Tool registry

- Tools come from MCP servers and from a small built-in set: read, list and search files in the
  workspace; write a file in the workspace; run a shell command; save an artifact; read and write
  harness memory; dispatch to workers.
- Each MCP server is pinned to an exact version. A server whose version differs from its pin is
  not started, and the owner is told.
- Every tool has a class: read-only or side-effect. The owner sets it, and it defaults to
  side-effect. A server's own claim that a tool is read-only is not trusted.
- A tool can be switched off. Every call is written to the audit log.

### Shell

- A command starts in the task's workspace folder. The file tools refuse a path that leaves the
  workspace, including through a link.
- A shell command can still reach outside the workspace, because Phase 2 builds no sandbox. So
  every shell command is a side-effect call and needs an approval or a grant. The approval card
  warns when a command names a path outside the workspace, uses the network, or asks for
  elevation.
- If Docker is installed, commands can run in a container that sees only the workspace. The app
  detects Docker and reports it. It is not installed on this laptop today.
- When a command cannot run under the active policy, the owner is warned and decides.

### Approvals

- Two classes. Read-only tools run without asking. Side-effect tools ask: shell, workspace writes,
  network, worker control, package installs, Shizuku or ADB privilege, destructive actions, and
  spend past a cap.
- An approval can be given once, for the session, or for a task class.
- There is one approval record, on the laptop. The laptop's approval queue and the N30's inbox
  both show it, the first answer wins, and both then show the same result (ADR 0010).
- A request that waits 15 minutes expires, and an expired request counts as denied.
- Every request, answer and grant is written to the audit log.

As built at Gate 5 (ADR 0016):

- The built-in tools are `fs_read`, `fs_list`, `fs_search`, `fs_write`, `shell_run`,
  `artifact_save`, `memory_search`, `memory_write`, `todo_update`, `worker_dispatch`,
  `worker_collect`, `agent_spawn` and `agent_collect`. The side effects are `fs_write`,
  `shell_run`, `artifact_save`, `memory_write` and `worker_dispatch`.
- A spend past a cap is asked for as `spend_anthropic`, with the amounts as its arguments.
- Each tool call has one `tool.call` audit row, written when its fate is decided.
- The MCP client is small and written here; a server whose version is not its pin is stopped at
  once and shown as refused. The shell is Windows PowerShell with a scrubbed environment.
- The workspace of a task class is the folder Settings names for it, or
  `<data folder>\workspaces\<class>`.

## 11. Devices and transport

- One listener serves everything a device needs: HTTPS and WebSocket on one port, 47611 by
  default, TLS 1.3 only. It stays on the loopback address until the owner first opens pairing
  (ADR 0008).
- The laptop's certificate is self-signed, with a P-256 key, and made once on the first start.
  A device trusts only the fingerprint it learned at pairing. The certificate is the file
  `geeg-harness.cert` in the data folder, and its key, wrapped by DPAPI, is
  `geeg-harness.tlskey`. A certificate whose key cannot be read is never replaced by itself: a
  new one would unpair every phone, so the app reports it and the owner decides.
- The listener is built without TLS 1.2. A phone opens its WebSocket at `/v1/session`; no other
  path is served yet.
- A device finds the laptop by trying, in order: the last address that worked, mDNS, a UDP probe,
  an address typed by hand, and a mesh address if the owner set one. A relay is behind a flag, and
  only its interface is built.
- Pairing uses a one-time code and a six-digit check string that the owner compares on both
  screens. After that, a device proves itself on every connection by signing a challenge with its
  P-256 key.
- The registry keeps, for each device: its id, name, tier, public key, last manifest, online state
  and last heartbeat. The owner sets the tier at pairing; a device cannot claim one.
- A device is offline when its connection closes or three heartbeats are missed.
- Unpairing deletes the device's public key, closes its connection and is audited.
- The orchestrator learns of a device when it first signs in, through a stored event, so
  replaying the log still gives the same state. A device that takes no tasks, such as the N30's
  bridge, does not count as able to run one.
- Gate 3 sent no offers to phones. Since Gate 4 a worker phone takes offers, up to the tasks at
  once its manifest names; the bridge still takes none.
- Artifacts travel over HTTPS on the same port (`docs/PROTOCOL.md`, section 11). The core says
  who may send or fetch which artifact; the listener moves the bytes between the connection and
  the artifact store, outside the core's lock. A connection carries one request and is closed
  when nothing moves on it for ten seconds.

## 12. The device bridge on the N30

`mobile/devicebridge` is an Android library with its own screens, service and storage. It is built
with the Phase 1 toolchain, which does not change.

| Part | Does |
|---|---|
| Identity | An ECDSA P-256 key in the Android Keystore, under its own alias, not exportable |
| Pairing | Code entry and the check string |
| Connection | One TLS WebSocket to the laptop, trusting exactly one pinned certificate |
| Outbox | Tasks and approval answers wait here until the laptop acknowledges them |
| Inbox | Tasks sent, their states, and their results |
| Approvals | Approve or deny, with a local notification |
| Status | Connection state, and the manifest the phone reports |

Rules:

- The chat path never depends on the bridge. A test fails if a chat package imports it (ADR 0011).
- The bridge has its own HTTP client. The chat app's provider clients are not touched.
- Notifications are local. There is no cloud push.
- A foreground service runs only while the owner has "stay connected" switched on. Its type and
  its behaviour on Android 14 are checked on the real N30 at Gate 3, using runtime checks and no
  Android 15 API.
- The bridge holds no provider key. The N30's own keys stay in the chat app.

It reaches the N30 as its own app, `app.geeg.bridge`, beside the Geeg app already installed, and
only after the owner confirms (ADR 0011).

As built at Gate 3: `mobile/devicebridge` is a plain Kotlin library with no Android code. It has
the identity behind an interface, pairing, the connection with its pin, the outbox, the inbox and
the approvals, and it owns no thread: its host calls `tick()`. The Keystore identity, the
screens, the notifications and the foreground service are not built. They are added when the
bridge goes into the N30's app, which another line of work is building (ADR 0011, "Amended at
Gate 3"). The bridge needs Android 10 or later, because TLS 1.3 is not there before it; the N30
runs Android 14.

## 13. The worker

One Rust program inside Termux, using the same `protocol` crate as the laptop (ADR 0004).

- It connects to the laptop, reports its manifest and waits for offers. It accepts work only from
  the laptop it is paired with, and it listens on no port.
- Each task runs in its own folder. Output is captured, and the files a task names become
  artifacts.
- The default tool surface is broad: shell, files, installed package tools, network and long
  scripts. A task narrows it only with a written reason.
- Every action goes to an append-only ledger file on the phone, and on to the laptop's audit log.
- Results, ledger entries and artifact uploads wait in an outbox while the laptop is unreachable.
- Shizuku is optional. It is used through `rish` when present and never assumed to survive a
  reboot.
- No root and no provider key. The worker does not start or stop anything that belongs to the 0.5
  farm.

As built at Gate 4: `swarm-worker/` is the program `geeg-worker`, built for `aarch64-linux-
android` with the Android NDK on this laptop, and tested on Windows against the laptop's real
core and listener. Its commands are `pair`, `run`, `status` and `forget`. It keeps everything in
one folder (`~/.geeg-worker` unless told otherwise): its key, `state.json` (the pin, the
results the laptop has not acknowledged, the results recorded per task and attempt), the
ledger file and one folder per task and attempt. Its key is a file of that folder, and its
manifest says so: whether Termux's Keystore add-on can sign with P-256 needs a phone to check.
It reads the battery through Termux's API add-on, free space from the file system, heat from the
battery's temperature, and Shizuku through `rish`. A task that loses its lease, is canceled or
runs out of time is stopped with every process it started. No real phone ran it yet: no worker
phone is named for Phase 2.

## 14. Harness memory

This is the laptop's memory of agent work. It is separate from the phone's personal memory, and
Phase 2 does not sync the two (ADR 0006).

- An entry has a scope: global, one workspace, or one task class.
- A run reads the entries that match its task, and the run view shows which ones it read.
- A run can write an entry, and can end with a short brief of what was done. Writing memory is a
  tool call, so it is recorded in the audit log.
- The owner can read, edit and delete every entry in Settings.

As built at Gate 5: entries are rows of `memory`, searched with SQLite's full-text index. A run is
given the entries for everyone, its workspace and its task class, those that match its task
first, at most ten and about 6,000 characters. `memory_write` is a side effect, so the owner
approves each entry an agent proposes.

## 15. The tester

The tester is a Python program in `tester/`. Only `eval_bridge` starts it, and only when
`GEEG_EVAL=1`. It drives `geeg-simhost`, which runs the real orchestrator with simulated devices
and a virtual clock. It writes to its own database, never the app's. The budget ledger is in
`eval_bridge`: 1.00 USD per run. The details are in `docs/HARNESS_PLAN.md` and ADR 0012.

Gates 4 and 5 must emit the trace events the tester reads. They are the structured events
described in section 16.

As built at Gate 6 (ADR 0017):

- `geeg-eval` starts `py -3.12 -E -s -m geeg_tester` from `tester/` with `GEEG_EVAL=1` and
  `GEEG_EVAL_BRIDGE=1`, holds the ledger over the sidecar's standard streams, writes every ledger
  event to the run's `budget.jsonl`, and ends a sidecar that runs past 30 minutes or is silent for
  5. A run goes to `tester/runs/<kind>-<time>/`: `summary.json`, `report.md`, traces and
  `tester.db`.
- The sidecar is Python's standard library. It plays the phones, the network and the laptop's core
  around the real orchestrator in `geeg-simhost`; only `model.py` may call a model, through
  Anthropic's Python SDK, and only with a reservation.
- The app's Tester page reads the runs; it starts none.

## 16. Telemetry and the audit log

- Every component emits structured events. Names and fields follow OpenTelemetry's conventions
  where one exists. The exact mapping is fixed at Gate 5.
- Events are written locally as JSON Lines. An exporter to a collector exists, and it is off
  unless the owner sets an address.
- Every event passes a redaction step before it is written. A test feeds a fake key through each
  path and fails if any part of it appears in a log, a trace, an event or an error message.
- The core redacts each event before it is acted on, whoever sent it: the owner's request or a
  device's result. What is stored is then what was acted on.
- The audit log is a table that is only appended to. It records every tool call, every worker
  action, every approval and grant, pairing and unpairing, and each change to settings.
- Crash reports stay on the laptop and pass the same redaction.

## 17. The UI

The rules come from handoff section 12: dense, system fonts, a neutral palette with one accent,
1 pixel borders, keyboard first. No gradients, glows, glass effects, robot icons, emoji, marketing
copy or oversized rounded cards. Every screen has real empty, loading and error states.

The accent is the phone app's clay colour, `#D97757`. The owner may choose another.

| Screen | Shows |
|---|---|
| Command palette | Every action and screen, by keyboard |
| Task inbox and board | Tasks by state, in columns |
| Run view | The tool timeline, approval gates, logs, artifacts, the memory that was read, checkpoints |
| Devices | The N30 and each worker: online state, capabilities, battery, current task, last heartbeat |
| Tools | The registry, tool classes and grants |
| Approval queue | Requests that are waiting |
| Audit log | A table that can be searched |
| Settings | Providers, secrets, devices, memory, tester, model per role |
| Tester | Runs, scores, baseline against candidate, proposed changes |

## 18. Resource budget

The laptop has 16 GB of memory and also runs the 0.5 system. With that system up, 4.7 GB was free
on 2026-12-18. The figures below are limits the design sets for itself. Each is measured at the
gate named, and going over it is a defect.

| Part | Budget | Measured at |
|---|---|---|
| The app with one window, idle | 600 MB | Gate 2: 407 MB, debug build (`docs/GATE2_REPORT.md`) |
| Each active agent run | 150 MB more | Gate 5 |
| The tester, during a run only | 1 GB | Gate 6 |
| Agent runs at once | 2 | A setting |

Builds are heavier than the running app. Cargo, npm and Gradle builds, and tester runs, go through
one wrapper script that follows the laptop's heavy-job rule (`CONFLICT_MAP.md`, row E2).

## 19. Restart

Everything that matters is in the database or the artifact folder, so a restart keeps tasks,
memory, devices and artifacts.

- Tasks keep their state. Live leases get one fresh term (section 8).
- An agent run continues from its last checkpoint. If a side-effect tool call had started and its
  result was never recorded, the run does not repeat it: the task becomes `blocked` and the owner
  decides.
- Approvals that were waiting keep waiting until they expire.
- Devices reconnect by themselves and send what their outboxes hold.

## 20. What is not built

From handoff section 5: signed task envelopes, signed artifacts, a certificate authority,
certificate pinning beyond the first pairing, auto-review subagents, risk matrices, a fail-closed
sandbox, password or biometric prompts, lock screens or vault encryption for the UI, and native
Windows sandboxing.

Also out: voice, wake word, accounts, analytics, anything that needs root, any imaging or capture
work, automatic model fallback or routing, and provider keys on worker phones.
