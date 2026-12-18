# Geeg: Phase 2 spec

Phase 2 adds a laptop application, "Geeg Harness". It is the coordinator and agent harness for a
swarm of phones. Phase 1 (`docs/SPEC.md`) stays as it is; this document sits beside it.

The source is `docs/ARCHITECT_HANDOFF.md`. Where this spec differs from the handoff, or from what
already exists, the difference is a row in `CONFLICT_MAP.md` and an ADR in `docs/adr/`.

Status: Gate 2 is built (`docs/GATE2_REPORT.md`). Gates 3 to 7 are a plan.

## Roles

| Role | Device | What it does |
|---|---|---|
| Coordinator | The Windows laptop, running Geeg Harness | Owns the session log, planner, task dispatch, approvals, artifact store and audit log |
| Personal assistant and task origin | The OnePlus Nord N30, with the device bridge | Sends tasks, answers approvals, receives results |
| Workers | Eight swarm phones, up to ten by setting | Run a dedicated worker, not the chat app. They execute concrete work the laptop sends |
| Human surfaces | The laptop app, the N30 bridge, a worker's own console | Where the owner sees and decides things |

## Scope

In:

- The laptop receives tasks from the N30 and from its own command palette.
- It routes each task to a local agent or to a worker phone, by capability, load and policy.
- It runs agents with a full harness: tools, permissions, approvals, subagents, memory, artifacts,
  checkpoints, logs and runs that can be reproduced.
- A shared, versioned protocol between laptop and phones: pairing, capability manifests, task
  envelopes, leases, retries, offline queues and artifact transfer.
- A device bridge on the N30: pairing, task inbox, approval screen, heartbeat, results.
- A worker for the swarm phones, starting with Termux and Shizuku, with no root.
- Memory for the laptop's own agent runs.
- A built-in tester that simulates the swarm, scores the workflows and proposes improvements.
- The laptop UI listed under "Screens" below.

Out:

- Voice, wake word, accounts, analytics and features that need root.
- Camera, imaging, capture, 360 scanning and AR, on any device.
- Automatic model fallback, automatic model routing and automatic effort choice on the laptop.
- Any third-party gateway to a model provider, and model-provider keys on worker phones.
- Signed task envelopes, signed artifacts, a certificate authority, certificate pinning beyond
  the first pairing, auto-review subagents, risk matrices with many classes, a fail-closed
  sandbox, biometric or password prompts, lock screens, and vault encryption for the app UI.
- Native Windows sandboxing, Electron, KDE Connect as the coordination layer, and cloud-only
  orchestration.
- Any change to Phase 1 chat behaviour.
- Merging or changing the 0.5 line, and syncing with the phone's personal memory (ADR 0005,
  ADR 0006).

## Hard rules

Kept from Phase 1, unchanged:

1. API keys on a phone are encrypted with AES-256-GCM under a non-exportable Android Keystore key.
   Only ciphertext and IV reach the disk.
2. A key is never logged, printed, put in an exception message, shown back in full, placed in a
   `toString()`, saved in instance state, or sent anywhere except as the auth header to its own
   provider's official host.
3. No HTTP logging interceptor in any build type.
4. `android:allowBackup="false"`, and the data-extraction rules exclude everything.
5. Official provider APIs only, over HTTPS.
6. Unit tests in `app/src/test` never use real keys and never call real hosts.
7. Types that hold a key override `toString()`.

Added by Phase 2:

8. Laptop provider keys live under Windows DPAPI. They never appear in a plain config file, the
   web view, a log or a crash report.
9. The tester's key comes only from `ANTHROPIC_API_KEY` or the laptop's secure store. It is sent
   only to `api.anthropic.com`, and is never committed or printed.
10. A device's identity key lives in the Android Keystore (ECDSA P-256). The laptop stores device
    public keys only.
11. Worker phones hold no model-provider keys. The N30 is the only phone that may hold one.
12. Model-provider hosts are `api.anthropic.com`, `api.openai.com` and `api.deepseek.com`, and no
    others.
13. Every tool call and every worker action is written to the audit log.
14. Read-only tools are approved automatically. Side-effect tools need the owner's approval:
    shell, workspace writes, network, worker control, package installs, Shizuku or ADB privilege,
    destructive actions, and spend above a cap. Every approval is audited.
15. Phones open the connection to the laptop. A worker accepts task envelopes only from the laptop
    it is paired with, and accepts no unsolicited inbound commands.
16. Nothing marked personal is sent to a device of the worker tier.
17. If a configured model is unavailable, the run fails with a clear error. Nothing is substituted.
18. The tester never writes to the production database, uses no real phone unless a flag says so,
    and never applies a change by itself.
19. In `app/`: Kotlin 2.0.21, AGP 8.7.3, Gradle 8.10.2, JDK 17, compileSdk and targetSdk 35 and
    minSdk 26 do not change. `openai-java` stays at 4.119.0. No Hilt. Chat behaviour, provider
    clients, key storage, the router and the spend guard do not change without an ADR and the
    owner's approval.
20. Phase 2 work does not change the 0.5 line or `C:\Geeg`, and installs nothing on the N30
    without the owner's yes.

## Layout

| Folder | Contents | New |
|---|---|---|
| `app/` | The Phase 1 Android app. Not restructured | no |
| `mobile/devicebridge/` | Android library module: pairing, task inbox, approval screen, heartbeat, result receiving. The chat path never depends on it | yes |
| `mobile/bridgehost/` | A small Android app that carries the bridge onto a phone under its own package id (ADR 0011) | yes |
| `laptop/` | Geeg Harness: the Tauri application (`laptop/src-tauri`, `laptop/src`) and its Rust core | yes |
| `swarm-worker/` | The worker for swarm phones | yes |
| `tester/` | The Python evaluation sidecar. No evaluation code goes in the Rust core or in `app/src/test` | yes |
| `protocol/` | Shared, versioned JSON Schemas. Both the Android and the Rust side validate against them | yes |
| `docs/`, `scripts/` | Documents and helper scripts | `scripts/` is new |

## Stack

| Part | Choice |
|---|---|
| Laptop shell | Tauri v2, pinned to 2.12.x |
| Privileged work | A Rust core: orchestration, SQLite, secrets, files, shell, device transport, MCP clients, audit log |
| Laptop UI | React in the web view, the least-trusted layer. Commands for request and response, channels for streams of run events |
| Storage | SQLite with SQLCipher, with migrations and backup and export |
| Secrets | Windows DPAPI |
| Tools | MCP, with pinned server versions |
| Worker | Termux and Shizuku first. A worker APK only if reliability needs it |
| Tester | Python, DeepEval, local JSONL traces |
| Remote access | LAN first. Tailscale or WireGuard optional. A self-hosted relay behind a flag |

Exact versions and the reasons are in ADR 0003 and ADR 0007.

## Security model

Security is sized for one owner on their own network: keep keys safe, and make every agent action
visible and reversible.

- Pairing: the laptop shows a one-time code, the phone enters it, and both sides confirm a short
  string. The first pairing pins each side's identity. "Unpair device" revokes it and is audited.
- Transport: TLS with a self-signed laptop certificate. No certificate authority.
- Shell: commands run from the workspace folder. Anything outside the workspace, on the network or
  with raised privileges needs approval. If a command cannot run under the active policy, the
  owner is warned and decides. Docker is an optional backend when it is installed.
- Approvals: two classes, read-only and side-effect. An approval can be given once, for the
  session, or for a task class. The N30 and the laptop show the same decision.

Details are in `docs/ARCHITECTURE.md`, `docs/PROTOCOL.md`, ADR 0008 and ADR 0010.

## Models

Model and effort are explicit settings per role, changed by hand. There is no fallback and no
routing in the laptop runtime. The Phase 1 chat router stays as it is, for phone chat only. The
default for each role is in ADR 0009.

## Tester

A separate, feature-flagged (`GEEG_EVAL=1`) evaluation harness. It simulates the N30 and the
worker phones, injects faults, grades the result in tiers, and proposes configuration changes that
a person must approve. It has a hard cap of 1.00 USD per run. `docs/HARNESS_PLAN.md` holds the
design.

## Screens

Command palette. Task inbox and task board with status columns. Agent run view (tool timeline,
approval gates, logs, artifacts, memory context, checkpoints). Device and worker panel. Tool
registry and permissions. Approval queue. Audit log. Settings (providers, secrets, devices,
memory, tester, model per role). Tester dashboard.

The UI is dense and keyboard-first: system fonts, a neutral palette with one accent colour, 1px
borders, tables, panels and timelines, and real empty, loading and error states. It has no purple
gradients, glowing orbs, glass effects, robot icons, emoji, marketing copy or oversized rounded
cards.

## Gates

| Gate | Delivers | Proved by |
|---|---|---|
| 0 | `PROJECT_INVENTORY.md` | This plan |
| 1 | This spec, the ADRs, `CONFLICT_MAP.md`, architecture, protocol, harness plan, test plan, prior art, and the first-slice task list (`docs/FIRST_SLICE.md`) | This plan |
| 2 | Laptop skeleton: the app builds and launches; database schema and migrations; DPAPI adapter; task queue with lifecycle, lease, retry and idempotency; command palette and task inbox | Tests for queue, lease, retry and idempotency |
| 3 | N30 bridge: pairing, heartbeat, task inbox, approval screen, result receiver; laptop device registry and pairing screen | The N30 sends a task and the laptop receives it. Tests for pairing, auth, revocation and the offline queue. Foreground-service behaviour confirmed on the real N30 |
| 4 | Worker phones: capability manifest, claim, heartbeat, result, artifact upload, action ledger | The laptop routes a task by capability, a worker runs it, the result returns. Tests for capability matching, lease expiry, duplicate delivery and artifact integrity |
| 5 | Agent runtime and tools: agent loop, context builder, checkpoints, streaming, cancellation; MCP tool registry, permissions, audit log; workspace shell; approval queue | Tests for permission modes, approval violations and tool audit |
| 6 | Tester: sidecar, simulator, scenarios, metrics, reports; baseline run, calibration against human labels, optimizer dry run | Tests for the simulator and the scoring. A real run within the 1.00 USD cap |
| 7 | Hardening: backup, export and import; a check of the Windows UI; the final report | A restart-persistence test and a regression run of the frozen evaluation set |

## Acceptance

Phase 2 is done when all of these hold:

- The N30 and at least one worker phone can be paired.
- The N30 can send a task to the laptop.
- The laptop queues, routes and runs the task through a local agent or a worker phone.
- Tool calls need approval where configured.
- Run logs, artifacts, memory and task status are visible in the laptop UI.
- Failed tasks retry or fail cleanly, with visible reasons.
- Restarting the app keeps tasks, memory, devices and artifacts.
- The tester runs simulated swarm workflows with the owner's Anthropic Console key and produces a
  scored optimization report without leaking the key.
- The eight-worker fan-out with two failures is represented and simulated.
- The UI does not look like a generic AI dashboard or chat wrapper.
- Phase 1 tests still pass.
- No Phase 1 key-handling rule was weakened without an ADR.
- No working part of the Android app was replaced or deleted without approval.
- Worker phones hold no provider keys.
- No camera, imaging or 360 workflow exists.
- No automatic model fallback exists; a missing model fails clearly.

## Working rules

- Work goes gate by gate. Each gate ends with its tests passing and its documents updated.
- One change, one commit, on a branch from `main`. Nothing is pushed or merged into `main` without
  the owner's yes.
- Every choice that is not obvious becomes an ADR in `docs/adr/`.
- While the 0.5 system is installed on this laptop, builds and test runs follow its heavy-job rule
  (`CONFLICT_MAP.md` row E2). Never run `clean`.
- `docs/SPEC.md` and `docs/DECISIONS.md` are not edited.
