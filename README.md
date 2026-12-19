# Geeg

Geeg is a personal assistant. This repository holds two things:

- **Phase 1**: the Android chat app in `app/`. Its spec is `docs/SPEC.md`.
- **Phase 2**: Geeg Harness, a laptop app that hands work to a swarm of phones. Its spec is
  `docs/PHASE2_SPEC.md`.

## Phase 2: Geeg Harness

Phase 2 is built gate by gate (`docs/PHASE2_SPEC.md`, "Gates"). Gate 2, the laptop skeleton, the
laptop's half of Gate 3, the N30 bridge, Gate 4, the worker phones, Gate 5, the agent runtime
and its tools, Gate 6, the tester, and Gate 7, hardening, are built. `docs/PHASE2_FINAL_REPORT.md`
says where Phase 2 stands against its acceptance list. Each gate's
report (`docs/GATE2_REPORT.md` and on) says what was built and how it was checked, and what
needs a real phone still.

What runs today on the laptop:

- The app opens a task board with one column for each of the ten task states, and a list view of
  the same tasks.
- A task is created from the command palette (`Ctrl+K`) or with `N`. It is queued, offered to a
  device, run, and ends as succeeded or failed. A task whose device stops answering loses its
  lease and is tried again. Stopping the app in the middle of a task loses nothing.
- Tasks, their tries, the session log and the audit log are in one SQLite database, encrypted with
  SQLCipher. Its key is wrapped by Windows DPAPI.

A task typed on the laptop is marked personal: it is the owner's own words, and it never goes to
a worker phone unless the owner says so, which a later gate adds to the screen.

Phones (Gate 3):

- The Devices page lists the phones that are paired, and "Pair a device" walks through pairing:
  a one-time code to type into the phone, six digits to compare on both screens, and a
  confirmation on each. "Unpair device" deletes the phone's key, after a confirmation that names
  it.
- A paired phone connects over TLS 1.3 to one port of the laptop, 47611. It trusts the laptop's
  certificate by its fingerprint and proves itself by signing a challenge. The listener stays on
  the laptop's own address until the owner first opens pairing; Windows then asks once whether to
  allow it on the network.
- The owner's phone can send tasks, is told how they went, and is shown approval requests. An
  approval is one record: the laptop and the phone both show it, and the first answer wins.

Worker phones (Gate 4):

- A worker phone runs `geeg-worker` inside Termux (`swarm-worker/`). It pairs like the N30, with
  the code and the six digits, then takes the work the laptop offers when it can: a shell
  command, a script, or a read-only look at the phone. Each task runs in a folder of its own;
  the files it names come back to the laptop as artifacts, checked by their SHA-256, and every
  action goes to a ledger on the phone and to the laptop's audit log.
- The laptop routes by what a phone can do and how it is doing: charge, heat, hours, free slots
  and free storage. Real phones start work three at a time, twenty seconds apart, one of a power
  group at a time, and none below 40 percent unless it charges.
- A task typed on the laptop goes to a worker phone only when the owner ticks "A worker phone
  may run it". It can carry a shell command and the names of the files to bring back.
- `geeg-worker pair <laptop address:port> <code>` pairs it; `geeg-worker run` works until it is
  stopped. It was tested against the laptop's real listener on this laptop, and built for 64-bit
  Android; no real phone has run it yet.

Agent tasks (Gate 5):

- An agent task is a goal for a model that works on the laptop with tools: it reads, lists and
  searches files in its workspace, writes files, runs PowerShell commands, keeps artifacts,
  reads and proposes memory, keeps a todo list, sends concrete work to worker phones and starts
  subagents, two deep at most. Each task class has one workspace folder.
- A tool that changes something waits for the owner: the approval can be given once, for the
  rest of the run, or for every run of the task class, and is withdrawn in the Tools screen. A
  request nobody answers in fifteen minutes counts as denied. Every tool call has one row in the
  audit log, with its arguments after redaction.
- Each role (planner, agent, subagent, compactor) has its model and effort in Settings, with the
  defaults of ADR 0009. A model that is not there fails the run, and nothing else is tried.
  Spending past the daily cap (1.00 USD unless changed) or a task's budget asks first.
- The model is Claude, through Anthropic's official Rust SDK. To give the app a key, copy it and
  press "Take the key from the clipboard" in Settings (the clipboard is emptied), or start the
  app with `ANTHROPIC_API_KEY` set and press "Take it from ANTHROPIC_API_KEY". The key is kept
  under DPAPI in `providers\anthropic.key`, never in the web view, a file in the clear or a log.
- A run keeps its state after every step, and goes on after a restart; a command that was
  running when the app stopped is not run again, and the task waits for the owner.
- MCP servers are added in the Tools screen with the exact version each must report; one that
  reports another version is not started.

The tester (Gate 6):

- `tester/` is a Python program (standard library, Python 3.12) that runs the twenty scenarios of
  `docs/HARNESS_PLAN.md` against the real orchestrator in `geeg-simhost`, with simulated phones,
  network faults and a virtual clock, and grades how the work was done: leases, retries, routing,
  approvals, artifacts, containment.
- It is started only by `geeg-eval`, and only with `GEEG_EVAL=1`. A `deterministic` run needs no
  key and costs nothing: `$env:GEEG_EVAL='1'; target\debug\geeg-eval.exe run --kind
  deterministic`. A `graded` or `optimize` run calls Claude within a hard cap of 1.00 USD a run;
  it needs the key and Anthropic's Python SDK (`py -3.12 -m pip install anthropic==2.22.0`), and
  has not been run yet.
- Each run writes `tester\runs\<kind>-<time>\` (summary, report, traces). The Tester page shows the
  runs, their metrics against the baseline, and any proposed change, which it never applies.
  `docs/TESTER_REPORT.md` is the baseline.

Backup, export and restart (Gate 7):

- Settings, "Backup and export": a backup is a copy of everything the app holds, as encrypted as
  it keeps it, restorable only under this Windows account; an export is plain text of every task,
  run, log entry, memory entry and device, with no key, for the day the Windows profile is lost.
  Restoring a backup or importing an export starts the app again; what it held is moved to a
  `replaced-<time>` folder in its data folder, never deleted. Nothing imported acts for you:
  phones pair again, grants are withdrawn, MCP servers are off, unfinished tasks are canceled.
- Killing the app, not closing it, loses nothing: a test kills a copy of the app with a task in
  each of the ten states, two agent runs, phones and memory, and finds all of it again.
- `scripts\e2e\uicheck.mjs` checks the nine screens by keyboard, at 100 and 150 percent, against
  the look rules, with their empty, loading and error states; its last screenshots are in
  `docs\gate7-ui-check\`.

The phone's side is `mobile/devicebridge`, a Kotlin library with no Android code. It is tested
on the JVM and against the laptop's real listener, but it is not in any app on a phone yet: the
N30's app is being built separately, and the bridge goes into it afterwards
(`docs/adr/0011-device-bridge-and-n30-install.md`). Until then nothing here touches the N30.

A debug build starts a built-in fake device that runs the tasks. It counts as part of the
laptop. A release build has none: a task runs once a worker phone that can run it is paired, and
fails with "No paired device can run this task" until then. Words in a task's goal change what the fake device does:
`fake:run=20s`, `fake:fail`, `fake:flaky`, `fake:stall`, `fake:decline`, `fake:approve`
(`laptop/crates/core/src/fake.rs`). A debug build started with `GEEG_HARNESS_FAKE_MODEL=1` runs
agent tasks on a fake model instead of Claude: it lists the workspace and answers, or, when the
goal says `fake:write`, writes a note, which waits for the owner's approval.

### Layout

| Folder | Contents |
|---|---|
| `app/` | The Phase 1 Android app. Phase 2 does not change it |
| `laptop/src-tauri/` | The Tauri program: the window, and the typed commands the web view may call |
| `laptop/src/` | The UI: React and TypeScript |
| `laptop/crates/` | The Rust core: `protocol`, `orchestrator`, `storage`, `secrets`, `telemetry`, `core`, `device_registry`, `transport`, `simhost`, `model_gateway`, `tool_registry`, `agent_runtime`, and `eval_bridge` for the tester |
| `mobile/devicebridge/` | The phone's side of the protocol: a Kotlin library for the JVM. `app/` does not depend on it |
| `swarm-worker/` | The worker for swarm phones, `geeg-worker`: one Rust program for Termux |
| `protocol/v1/` | The JSON Schemas of the protocol between the laptop and the phones, with examples |
| `scripts/` | The check script, the heavy-job wrapper and the end-to-end runs |
| `docs/` | Specs, the architecture, the protocol, decisions (`docs/adr/`) and reports |

### Tools

`docs/TOOLCHAIN.md` lists every tool and version: Rust 1.100.1, Node.js 26.15.1, Visual Studio
Build Tools 2022, and Strawberry Perl for the one-time OpenSSL build.

### Build, run and check

This laptop also runs other work, and has lost power under load. So builds and test runs take
turns through one lock (`docs/TEST_PLAN.md`, section 3). Use the scripts; they take the lock, run
one job and give it back.

```powershell
# Every check: scripts, Phase 1 tests, UI tests and build, format, lint, Rust tests, the
# tester's own tests, and the Kotlin bridge with its end-to-end test against the laptop's listener.
scripts\check.ps1

# The same, and then the built app driven by keyboard: the five steps of the first slice, and a
# stand-in phone that pairs, sends tasks and is unpaired, and an agent task with the fake model.
scripts\check.ps1 -E2e

# One step, or a few.
scripts\check.ps1 -Only bridge

# One Cargo command under the lock.
scripts\cargo-heavy.ps1 'test -p geeg-orchestrator'

# Build and start the app (a debug build, with the fake device).
cd laptop; npm ci --ignore-scripts; npm run build; cd ..
scripts\cargo-heavy.ps1 'build -p geeg-harness'
target\debug\geeg-harness.exe
```

The worker for phones is built for 64-bit Android with the NDK's compiler (Rust's target
`aarch64-linux-android`, added with `rustup target add aarch64-linux-android`):

```powershell
$ndk = 'C:\Android\sdk\ndk\27.0.12077973\toolchains\llvm\prebuilt\windows-x86_64\bin'
$env:CARGO_TARGET_AARCH64_LINUX_ANDROID_LINKER = "$ndk\aarch64-linux-android26-clang.cmd"
$env:CC_aarch64_linux_android = "$ndk\aarch64-linux-android26-clang.cmd"
$env:AR_aarch64_linux_android = "$ndk\llvm-ar.exe"
scripts\cargo-heavy.ps1 'build -p geeg-worker --release --target aarch64-linux-android' -Minutes 20
# target\aarch64-linux-android\release\geeg-worker is the program to copy into Termux.
```

Never run `clean`: the first build of SQLCipher's OpenSSL takes about ten minutes. Cargo keeps
every old build of this workspace's crates, which filled drive C: once. `scripts\prune-target.ps1`
removes that old output and keeps the slow libraries; the check runs it by itself when the drive
is short of room, and stops rather than fill it.

### Where the app keeps its data

| Build | Folder |
|---|---|
| Release | `%LOCALAPPDATA%\app.geeg.harness` |
| Debug | `%LOCALAPPDATA%\app.geeg.harness\dev`, or the folder named in `GEEG_HARNESS_DATA_DIR` |

In it: `geeg-harness.db` (encrypted), `geeg-harness.key` (the database key, wrapped by DPAPI for
this Windows account), `geeg-harness.cert` (the laptop's certificate, which phones pin),
`geeg-harness.tlskey` (its key, wrapped by DPAPI) and `logs\events.jsonl`. Nothing is written to
`C:\Geeg` except the heavy-job lock while a build or test runs.

Deleting `geeg-harness.cert` unpairs every phone: each would have to be paired again.

A debug build reads two more variables, which the end-to-end runs set: `GEEG_HARNESS_PORT`
(another port for phones) and `GEEG_HARNESS_LOOPBACK_ONLY=1` (never go on the network).

### Keys in the app

| Key | Does |
|---|---|
| `Ctrl+K` | Opens the command palette: "Show the devices", "Pair a device", and the rest |
| `N` | New task |
| `/` | Search, on the tasks and on the devices |
| Arrow keys | Move among the cards on the board |
| `Enter` | Opens the task under the focus |
| `Esc` | Closes the palette, a dialog or the task panel |
