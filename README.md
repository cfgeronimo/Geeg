# Geeg

Geeg is a personal assistant. This repository holds two things:

- **Phase 1**: the Android chat app in `app/`. Its spec is `docs/SPEC.md`.
- **Phase 2**: Geeg Harness, a laptop app that hands work to a swarm of phones. Its spec is
  `docs/PHASE2_SPEC.md`.

## Phase 2: Geeg Harness

Phase 2 is built gate by gate (`docs/PHASE2_SPEC.md`, "Gates"). Gate 2, the laptop skeleton, is
built. `docs/GATE2_REPORT.md` says what was built and how it was checked.

What runs today, on the laptop alone, with no phone:

- The app opens a task board with one column for each of the ten task states, and a list view of
  the same tasks.
- A task is created from the command palette (`Ctrl+K`) or with `N`. It is queued, offered to a
  device, run, and ends as succeeded or failed. A task whose device stops answering loses its
  lease and is tried again. Stopping the app in the middle of a task loses nothing.
- Tasks, their tries, the session log and the audit log are in one SQLite database, encrypted with
  SQLCipher. Its key is wrapped by Windows DPAPI.

A task typed on the laptop is marked personal: it is the owner's own words, and it never goes to
a worker phone unless the owner says so, which a later gate adds to the screen.

No phone is paired yet, so a debug build starts a built-in fake device that runs the tasks. It
counts as part of the laptop. A
release build has none, and every task fails with "No paired device can run this task" until
Gate 3 and Gate 4 bring real devices. Words in a task's goal change what the fake device does:
`fake:run=20s`, `fake:fail`, `fake:flaky`, `fake:stall`, `fake:decline`, `fake:approve`
(`laptop/crates/core/src/fake.rs`).

### Layout

| Folder | Contents |
|---|---|
| `app/` | The Phase 1 Android app. Phase 2 does not change it |
| `laptop/src-tauri/` | The Tauri program: the window, and the typed commands the web view may call |
| `laptop/src/` | The UI: React and TypeScript |
| `laptop/crates/` | The Rust core: `protocol`, `orchestrator`, `storage`, `secrets`, `telemetry`, `core`, `simhost`, and empty crates for later gates |
| `protocol/v1/` | The JSON Schemas of the protocol between the laptop and the phones, with examples |
| `scripts/` | The check script, the heavy-job wrapper and the end-to-end run |
| `docs/` | Specs, the architecture, the protocol, decisions (`docs/adr/`) and reports |

### Tools

`docs/TOOLCHAIN.md` lists every tool and version: Rust 1.100.1, Node.js 26.15.1, Visual Studio
Build Tools 2022, and Strawberry Perl for the one-time OpenSSL build.

### Build, run and check

This laptop also runs other work, and has lost power under load. So builds and test runs take
turns through one lock (`docs/TEST_PLAN.md`, section 3). Use the scripts; they take the lock, run
one job and give it back.

```powershell
# Every check: scripts, Phase 1 tests, UI tests and build, format, lint, Rust tests.
scripts\check.ps1

# The same, and then the built app driven by keyboard through the five steps of the slice.
scripts\check.ps1 -E2e

# One Cargo command under the lock.
scripts\cargo-heavy.ps1 'test -p geeg-orchestrator'

# Build and start the app (a debug build, with the fake device).
cd laptop; npm ci --ignore-scripts; npm run build; cd ..
scripts\cargo-heavy.ps1 'build -p geeg-harness'
target\debug\geeg-harness.exe
```

Never run `clean`: the first build of SQLCipher's OpenSSL takes about ten minutes.

### Where the app keeps its data

| Build | Folder |
|---|---|
| Release | `%LOCALAPPDATA%\app.geeg.harness` |
| Debug | `%LOCALAPPDATA%\app.geeg.harness\dev`, or the folder named in `GEEG_HARNESS_DATA_DIR` |

In it: `geeg-harness.db` (encrypted), `geeg-harness.key` (the database key, wrapped by DPAPI for
this Windows account) and `logs\events.jsonl`. Nothing is written to `C:\Geeg` except the
heavy-job lock while a build or test runs.

### Keys in the app

| Key | Does |
|---|---|
| `Ctrl+K` | Opens the command palette |
| `N` | New task |
| `/` | Search |
| Arrow keys | Move among the cards on the board |
| `Enter` | Opens the task under the focus |
| `Esc` | Closes the palette, a dialog or the task panel |
