# ADR 0003: Laptop stack

Status: accepted as the architect's default on 2026-12-18. For the owner's review at the plan gate.

## Context

The handoff (sections 6 and 13) fixes the stack: Tauri v2 pinned to 2.12.x, a Rust core for
privileged work, React in the web view as the least-trusted layer, SQLite with SQLCipher, Windows
DPAPI, MCP for tools, and a Python tester. It also lists Tauri plugins to use.

The versions below were read from crates.io, npm and PyPI on 2026-12-18. The lockfiles written at
Gate 2 are the pin; this table is what was current that day.

The laptop has 16 GB of memory and already runs the 0.5 system. None of the toolchain is installed
yet (`PROJECT_INVENTORY.md`, section 7).

## Decision

### Name and place

1. The app is called "Geeg Harness", with the identifier `app.geeg.harness`. The 0.5 line already
   has something called the laptop app, and the two must not be confused.
2. Its data lives in its own app data folder under the Windows user profile, never in `C:\Geeg`.
3. Its device listener defaults to port 47611 (ADR 0008).

### Shell and UI

4. Tauri 2.12.x: crate 2.12.7, CLI 2.12.6, API package 2.12.5. Stable Tauri is 2.13.1 and Tauri 3
   is in alpha (3.0.0-alpha.7). Moving to 2.13 later is a one-line change and its own ADR.
5. The UI is React 19 with TypeScript, built by Vite, with npm as the package manager.
6. Request and response go through Tauri commands. Streams of run events go through Tauri
   channels. The web view receives typed data and never a key, a raw auth header or a file path it
   could open by itself.

### What the web view is allowed

7. The web view gets three plugins: dialog (2.8.4), notification (2.8.1) and global-shortcut
   (2.4.1). The tray icon is a feature of Tauri itself, not a plugin.
8. The web view does not get the sql, fs, shell or http plugins, although the handoff lists them.
   The Rust core does that work behind typed commands. Giving the least-trusted layer raw SQL,
   files, a shell and the network would undo the split the handoff asks for.
9. There is no official keychain plugin. The two community ones were last updated in 2024. The
   Rust core calls DPAPI directly (ADR 0007). The stronghold plugin is not used: it needs a
   password, which the handoff rules out.

### The Rust core

10. One Cargo workspace at the repository root. The Rust version is pinned in
    `rust-toolchain.toml` at Gate 2.
11. Library crates, one per component in the handoff: `protocol`, `orchestrator`, `agent_runtime`,
    `tool_registry`, `device_registry`, `transport`, `storage`, `secrets`, `eval_bridge` and
    `telemetry`. The orchestrator does no input or output (ADR 0004).
12. Programs: the Tauri app; `geeg-simhost`, a headless host for the orchestrator that the tester
    drives; `geeg-eval`, which starts a tester run; and the worker (ADR 0004).
13. Main crates, as read on 2026-12-18:

| Need | Crate | Version |
|---|---|---|
| SQLite with SQLCipher | `rusqlite` | 0.44.0 |
| MCP client | `rmcp`, the official MCP Rust SDK | 3.16.0 |
| HTTPS and WebSocket listener | `axum`, `tokio-tungstenite` | 0.8.9, 0.30.0 |
| TLS and the self-signed certificate | `rustls`, `rcgen` | 0.23.49, 0.14.12 |
| Discovery | `mdns-sd` | 0.23.1 |
| DPAPI | `windows` | 0.101.0 |
| P-256 signatures | `p256` | 0.14.0 |
| JSON Schema checks | `jsonschema` | 0.66.1 |
| Structured events | `opentelemetry` | 0.33.1 |

### The tester

14. Python, in its own virtual environment under `tester/`: DeepEval 4.3.7 and the Anthropic SDK
    2.22.0. The laptop has Python 3.15.2 only. If a dependency has no build for 3.15, the tester
    gets an older Python of its own at Gate 6.

### Toolchain to install at Gate 2

15. Rust through `rustup` with the MSVC toolchain, the Microsoft C++ build tools, and Node.js
    (long-term support release). The build-tools installer needs the owner at the keyboard. Drive
    C: had 27.7 GB free, so a disk check comes first.

### Designing for 16 GB

16. The app is one process plus the system web view. It runs no local model, no Docker and no
    database server. Its memory use is measured at Gate 2 and recorded in `docs/TEST_PLAN.md`.

## Amended at Gate 2 (2026-12-18)

- Point 7 first named dialog 2.9.0, the newest release. That release needs Tauri 2.13, and the
  handoff pins Tauri 2.12.x. The pin stands, so the dialog plugin is 2.8.4, the newest release
  that accepts Tauri 2.12.
- `tauri-build` is 2.7.6 and `tauri-plugin` is 2.7.4. They are the releases built against the
  same `tauri-utils` (2.10.4) as Tauri 2.12.7.
- Point 15: the build tools are Visual Studio Build Tools 2022 (17.14), with MSVC 14.44 and the
  Windows SDK 10.0.26100. Rust is 1.100.1 and Node.js is 26.15.1. `docs/TOOLCHAIN.md` has the
  full list.
- The UI packages, as pinned in `laptop/package.json`: React 19.3.1, TypeScript 7.1.2, Vite 8.4.4
  and Vitest 5.1.2.
- A library crate was added to the ten in point 11: `core`, the main loop that feeds events to the
  orchestrator and stores them. `docs/ARCHITECTURE.md`, section 4, describes that loop without
  naming a crate for it; keeping it out of the Tauri program lets it be tested, and lets
  `geeg-simhost` use the same code, without building Tauri.

## Not used

Electron, KDE Connect as the coordination layer, and cloud-only orchestration, all by the handoff.

## Consequences

- The handoff's plugin list is not followed for sql, fs, shell, http and keychain. The reasons are
  in points 8 and 9 and in `CONFLICT_MAP.md` row C1.
- Every privileged action has a typed command with its own input check, which is more code than
  handing the web view a plugin, and far easier to audit.
