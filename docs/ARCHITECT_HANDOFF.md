# GEEG LAPTOP HARNESS — ARCHITECT HANDOFF

Document: docs/ARCHITECT_HANDOFF.md
Audience: Architect (owner of design and implementation)
Secondary audience: Project Manager (consumes task breakdowns at gate boundaries)
Run mode: PLAN_ONLY for the first pass. Switch to EXECUTE after the plan gate is approved.

---

## 1. WHAT THIS IS

A handoff for extending the existing Geeg project with a laptop application that is the orchestration brain and agent harness for a phone swarm. The handoff covers development of everything outside of security. Security is kept to a minimum because the system is local, single-user, and owner-controlled.

Do not re-derive the plan. This document is the plan. Read it, produce the planning artifacts, and execute the gates.

---

## 2. EXISTING SYSTEM (VERIFIED)

Repository root: https://github.com/cfgeronimo/Geeg

Phase 1 is a Kotlin/Compose Android app. It must remain buildable and behaviorally unchanged.

Stack:
- Kotlin 2.0.21, AGP 8.7.3, Gradle 8.10.2, JDK 17.
- compileSdk/targetSdk 35, minSdk 26.
- Jetpack Compose, Material 3, ViewModel + StateFlow, kotlinx-coroutines, kotlinx-serialization-json, DataStore Preferences, OkHttp.
- Manual dependency wiring in AppContainer. No Hilt.
- Single Gradle module `app`, package `app.geeg`.
- Packages: app.geeg.keys, app.geeg.providers, app.geeg.router, app.geeg.settings, app.geeg.spend, app.geeg.ui.
- Tests: JUnit4, kotlinx-coroutines-test, MockWebServer, Robolectric + Compose UI test, run as JVM unit tests via `gradlew testDebugUnitTest`.
- Tests never use real keys and never call real hosts. Base URLs are injectable.
- `openai-java` is pinned to 4.119.0 because 5.x is built with Kotlin 2.4 and cannot be read by the Kotlin 2.0.21 compiler. Do not upgrade it.
- `anthropic-java` is 3.21.0.
- The app has no memory, no voice, no laptop handoff, no accounts and no analytics.

Phase 1 docs to read before writing anything:
- docs/SPEC.md
- docs/DECISIONS.md

---

## 3. MISSION

Build a laptop application that is the brain of operations and agent harness for a phone swarm.

System roles:
- Coordinator: the Windows laptop, running the Tauri application. Owns the session log, planner, task dispatch, approvals, artifact store and audit log.
- Personal assistant and task origin: the OnePlus Nord N30, running the existing Geeg app plus a device bridge. Confirmed Android 14.
- Maximized worker phones: 8 swarm phones. They run a dedicated worker, not the full chat app. No camera, no imaging, no 360 scanning, no AR.
- Human surfaces: laptop app, N30 bridge, any worker local console.

The laptop application must:
1. Receive tasks from the N30.
2. Route tasks to local laptop agents or to worker phones based on capability, load and policy.
3. Run agents with the same harness quality as Claude Code and OpenAI Codex: tools, permissions, approvals, subagents, memory, artifacts, checkpoints, logs and reproducible runs.
4. Provide a built-in tester that uses the Anthropic Console API key to simulate the phone swarm, score workflows and propose harness improvements.
5. Keep Phase 1 buildable and its existing behavior unchanged.

This is not a generic chat app. It is a desktop agent harness and orchestration brain for a phone swarm.

---

## 4. PHASE 1 RULES — SCRAPPED OR AMENDED

Apply these amendments. Do not edit docs/SPEC.md or docs/DECISIONS.md. Add Phase 2 documents alongside them.

Scrapped or amended:
1. "Memory and laptop handoff are out of scope" is scrapped. Memory and laptop handoff are IN scope for Phase 2.
2. "The repo does not install to a phone; no adb, no installDebug, no connected tests" is scoped to the Phase 1 `app/` module and its existing tests. The new `mobile/devicebridge/`, `swarm-worker/` and `laptop/` modules may use adb, installDebug and connected tests for debug builds.
3. "No network call other than the three official provider APIs" is amended. The Geeg device bridge, worker protocol and laptop transport may use the local network and an optional mesh network. Model-provider hosts remain only api.anthropic.com, api.openai.com and api.deepseek.com. No third-party model gateway.
4. The Phase 1 "Out" list stays out for voice, wake word, accounts, analytics and root-required features unless a later ADR adds them.

Preserved from Phase 1 (do not weaken without an ADR):
1. API keys encrypted with AES-256-GCM using a non-exportable Android Keystore key. Only ciphertext + IV written to disk.
2. A key is never logged, printed, put in an exception message, shown back in full, placed in a toString(), saved in instance state, or sent anywhere except as the auth header to its own provider's official host.
3. No HTTP logging interceptor in any build type.
4. android:allowBackup="false" and data-extraction rules exclude everything.
5. Official APIs only. HTTPS only. No third-party gateways or shims.
6. Unit tests in `app/src/test` never use real keys and never call real hosts.
7. Types that hold a key override toString().

---

## 5. SECURITY MODEL (MINIMAL)

This is a personal, single-user, local system. The owner controls every device, is on their own network, and is the only approver. Security is sized to keep keys safe and to make agent actions visible and reversible. Do not build enterprise-style controls.

Keep in force:
- All Phase 1 key-handling rules listed above.
- Laptop provider keys live in Windows DPAPI. Never in plaintext config, the frontend, logs or crash reports.
- The tester key comes only from ANTHROPIC_API_KEY or the OS secure store. Never committed, never printed, never sent anywhere except api.anthropic.com.
- Device identity keys live in Android Keystore. The laptop stores device public keys, not device private keys.
- Worker phones do not hold model-provider API keys. The N30 is the only phone that may hold one for personal-assistant use.
- Every tool call and every worker action is written to an audit log.

Pairing:
- Laptop issues a one-time pairing code. The phone enters it. Both sides confirm a short authentication string.
- First pairing pins the device identity (trust on first use). Subsequent connections verify against the pinned identity.
- ECDSA P-256 identity in Android Keystore. Do not request Ed25519 on Android.
- TLS with a self-signed laptop certificate. No CA infrastructure.
- "Unpair device" in settings revokes trust. Audit the event.

Transport:
- LAN direct with mDNS or UDP discovery.
- Optional Tailscale/WireGuard mesh for remote devices.
- Optional self-hosted relay behind a flag.
- No cloud dependency by default.
- Task envelopes and artifacts are authenticated over TLS. Artifacts are hash-verified for integrity.

Shell execution:
- Agent shell commands run from the workspace directory. Filesystem access is limited to the workspace by default.
- Commands that need access outside the workspace, network, or elevated privileges require approval.
- Optional Docker backend if Docker Desktop is installed. Detect and report it.
- Do not build native Windows sandboxing (AppContainer, Job Objects, helper re-exec).
- If a command cannot run under the active policy, warn the operator and let them decide.

Approvals:
- Two classes: read-only and side-effect.
- Read-only tools auto-approve.
- Side-effect tools (shell, workspace write, network, worker control, package install, Shizuku/ADB privilege, destructive actions, spend above cap) require approval.
- Approvals can be granted once, for the session, or for a task class. Record every approval in the audit log.
- The N30 task inbox must be able to approve or deny. The laptop UI must show the same decision.

Do not build in Phase 2:
- Signed task envelopes.
- Signed artifacts.
- Certificate authority infrastructure.
- Pinned certificates beyond TOFU pairing.
- Auto-review subagents.
- Multi-class risk matrices.
- Fail-closed sandbox behavior.
- Biometric, password or OS credential prompts.
- Passcode lock screens or vault encryption for the app UI.

---

## 6. TARGET ARCHITECTURE

Hardware:
- Laptop: Windows 10 or 11, i7 9th gen, GTX 1660 Ti 6GB, 16GB RAM. Design for 16GB. Do not assume a GPU is required.
- N30: OnePlus Nord N30, Android 14, 8GB RAM. Read the capability manifest at pairing. Do not hardcode Android 15 behavior.
- Swarm: 8 worker phones. Configurable up to 10.

Laptop stack:
- Tauri v2, pinned to 2.12.x. Tauri 3 is alpha.
- Rust core owns privileged work: orchestration, SQLite, OS secure store, filesystem, shell, device transport, MCP client manager, audit log.
- React WebView is the least-trusted layer: UI, command palette, task board, run timeline, approvals, device panel, settings, tester dashboard.
- IPC uses Tauri commands for request/response and Tauri channels for streaming run events.
- SQLite with SQLCipher at rest. Provide migrations and backup/export.

Monorepo layout:
- `app/` — existing Phase 1 Android app. Do not restructure.
- `mobile/devicebridge/` — new Android module added to the app build: pairing, task inbox, approval UI, heartbeat, result receiving. Additive; must not become a dependency of the chat path.
- `laptop/` — Tauri application and Rust core.
- `swarm-worker/` — worker for swarm phones. Start with Termux + Shizuku. Add a minimal worker APK only if needed for reliability or foreground execution. No root required.
- `tester/` — Python evaluation sidecar, invoked by the Rust core as a subprocess. Do not put eval code in the Rust core or in `app/src/test`.
- `protocol/` — shared versioned JSON Schemas. Both Android and Rust validate against these.
- `docs/`, `scripts/`.

Core laptop components:
- `orchestrator`: task lifecycle, queue, scheduler, leases, retries, idempotency, dependencies, deadlines, cancellation.
- `agent_runtime`: agent loop, context builder, streaming, checkpoints, context compaction, todo tracking, run history.
- `tool_registry`: MCP client manager, tool permissions, enable/disable, audit log.
- `device_registry`: pairing, auth, heartbeat, capability manifests, online/offline state, trust tier.
- `transport`: LAN discovery and direct WebSocket/HTTPS. Optional Tailscale/WireGuard mesh. Optional self-hosted relay behind a flag.
- `storage`: SQLite SQLCipher, migrations, artifact store, backup/export.
- `secrets`: Windows DPAPI adapter.
- `eval_bridge`: feature-flagged bridge to the tester sidecar.
- `telemetry`: structured logs and OpenTelemetry-compatible events. Never include key material or raw auth headers.

---

## 7. SHARED PROTOCOL

Design a versioned protocol. Write docs/PROTOCOL.md and protocol/*.schema.json.

Pairing:
- Laptop issues a one-time pairing code. Phone enters it. Both sides confirm a short authentication string.
- P-256 identity in Android Keystore.
- TLS with self-signed laptop certificate. Trust on first use.
- Unpair from settings revokes trust and is audited.

Device capability manifest:
- device_id, display_name, model, android_version, app_version.
- capabilities: compute, storage, shell, shizuku, termux, network, battery, display, sensors.
- Do not include imaging or capture capabilities in Phase 2.
- limits: concurrent tasks, max artifact size, thermal/battery policy, allowed hours.
- trust tier: personal, worker, untrusted.

Task envelope:
- task_id, idempotency_key, origin (n30 | laptop | worker), parent_task_id, correlation_id.
- goal, inputs, constraints, required_capabilities, forbidden_capabilities.
- priority, deadline, budget, approval_policy, artifact_policy.
- lease requirements and retry policy.

Task lifecycle:
created -> queued -> assigned (lease) -> running -> blocked | needs_approval -> succeeded | failed | canceled | expired.

Lease and retry:
- A worker claims a task with a lease_id and expires_at.
- Heartbeats renew the lease. Expired leases return the task to the queue.
- Retries are idempotent. Deduplicate on idempotency_key.
- A worker that fails returns a structured error: code, safe message, retryable, diagnostics_ref.

Offline behavior:
- Phones keep a store-and-forward queue.
- Duplicate delivery is expected and handled by idempotency.
- Artifact sync is resumable and hash-verified.
- Artifacts are content-addressed. Text results use explicit merge or last-writer-wins with an audit note. Never silently overwrite.

Transport order:
1. LAN direct, with mDNS or UDP discovery.
2. Tailscale/WireGuard mesh.
3. Optional self-hosted relay only if enabled.
Do not use KDE Connect as the coordination layer.

---

## 8. WORKER EXECUTION POLICY

The swarm phones are maximized workers. Do not cripple them with a default action allowlist.

- Default to the broadest tool surface that produces correct results: shell, filesystem, installed package tooling, network, long-running scripts, and local artifacts.
- Narrow the policy per task only when narrowing improves correctness, safety or reproducibility. Record why in the task policy.
- Workers accept only task envelopes from the paired laptop. They do not accept unsolicited inbound commands.
- Workers have no model-provider API keys. If a task needs model reasoning, the laptop orchestrates it and sends concrete work to the worker.
- Every worker action is written to an action ledger and an audit log.
- Workers run as the app user. No root required. Shizuku is optional for shell-level capabilities. Do not assume Shizuku survives reboot.
- If a worker APK is added, it uses a foreground service only where Android 14 requires it, with the correct foreground-service type and permission. The Termux worker is the first path.

---

## 9. MODEL CONFIGURATION (MANUAL)

Do not implement automatic model fallback, automatic model routing, or automatic effort inference.

- Model and effort per role are explicit settings in the laptop app.
- The operator changes them manually.
- If a configured model is unavailable, fail the run with a clear error and let the operator fix the setting. Do not silently substitute.
- The existing Geeg chat router remains for Phase 1 chat. Do not extend it into the laptop agent runtime.
- If a role is not configured, use a documented default and record it in an ADR. Do not infer it at runtime.

---

## 10. BUILT-IN TESTER

Create a first-class, feature-flagged tester. Feature flag: GEEG_EVAL=1. It must be isolated from production task data and from Phase 1 unit tests.

Components:
- Tester Orchestrator: runs a scenario suite.
- Scenario Author: uses Claude to generate synthetic tasks and fault injections.
- Simulator: deterministic fake N30 and fake worker phones with configurable latency, offline windows, capability sets and failures.
- Grader: deterministic assertions plus Claude-as-judge with structured JSON rubrics.
- Optimizer: uses Claude to propose changes to routing policy, retry policy, task decomposition, prompts and harness plan. It runs before/after evaluations and produces a diff. It never auto-applies changes.
- Reporter: writes TESTER_REPORT.md and HARNESS_PLAN.md.

Stack:
- Start with DeepEval and local JSONL traces plus a Tauri dashboard.
- Langfuse is optional later. Do not require Docker, Postgres or ClickHouse for the first tester. The laptop has 16GB RAM.
- Optional: Promptfoo for red-team/CI suites; Inspect AI for safety-focused evaluations.
- Use the Anthropic SDK for Claude calls. Read the key only from ANTHROPIC_API_KEY or the OS secure store.

Budget:
- Hard cap: $1.00 per run. No daily cap.
- Enforce in the eval bridge: estimate input tokens, check remaining run budget, refuse the call if it would exceed, and write a budget-exceeded event to the report. Do not silently truncate.
- Use prompt caching for fixed system prompt blocks.
- Use the Batch API for non-interactive scoring and dataset work.
- Use Haiku or Sonnet for simulation and grading. Reserve Fable for the optimizer pass.
- Redact key material and auth headers from every trace.
- Network allowlist for the tester: api.anthropic.com only.
- Use a separate Anthropic Console key for the tester if available. If only one key exists, use it with the $1.00 hard cap.

Scenarios:
- Happy path: N30 sends a task, laptop routes to one worker, result and artifact return.
- Capability mismatch: required capability missing; router chooses the correct device or fails with a clear reason.
- Offline worker: task queued, lease expires, task reclaimed.
- Duplicate delivery: same idempotency key arrives twice; only one execution occurs.
- Lease expiry and crash recovery.
- Approval denied: task blocks, then fails or reroutes according to policy.
- Artifact corruption: hash mismatch detected and rejected.
- Partial failure: 2 of 8 workers fail during an 8-worker fan-out; report which artifacts are missing.
- Model refusal or provider failure.
- Budget exceeded: tester stops and reports.

Reference workload:
- Laptop fans out N independent tool tasks to 8 workers. It coordinates leases, collects artifacts, verifies hashes, and reports missing results when 2 workers fail.
- No imaging, capture or 360 workload in Phase 2.

Note: sub-sections 10.1 to 10.14 below were section 21 of the original handoff (the tester eval harness section), which said that all of it should be added to step 10. They were moved here unchanged apart from their numbers: 21.x became 10.x. The closing START NOW section was renumbered from 22 to 21.

### 10.1 Purpose

The tester is a closed-loop evaluation and optimization harness for the phone-swarm orchestration brain. It is not a unit-test suite. It answers four questions:

1. Does the brain route, lease, retry and aggregate correctly?
2. How does it degrade when workers, network or model providers fail?
3. Are failures contained, or do they cascade?
4. Which configuration changes improve outcomes, and by how much?

### 10.2 Design principles

1. Two-layer stack. A code-first framework gates correctness (DeepEval, pytest-style). A self-hostable trace layer holds datasets and runs. Start with DeepEval + local JSONL. Langfuse is optional later; do not require Docker, Postgres or ClickHouse for v1.
2. Simplest grader that fits. Deterministic Python checks for anything traceable. Fixed yes/no or 1–5 rubrics for judgment. Two-step judge only when each scenario has its own goal. Multi-judge debate only for high-stakes ambiguity.
3. Calibrate against humans. Build a golden set with human labels. Measure missed failures and false alarms separately. Do not trust a judge that has not been calibrated.
4. Process-aware, not just end-state. Grade routing decisions, lease handling and approval gates, not only final success.
5. Containment matters more than success rate. A swarm that succeeds 70% and fails safely is better than one that succeeds 75% and corrupts state.
6. Budget is a first-class constraint. $1.00 per run hard cap. Estimate before calling. Stop and report; never silently truncate.
7. Isolation. Separate database, feature flag, network allowlist, no real devices by default, redact auth headers.
8. Reproducibility. Seed every random choice. Store scenario version, config hash and model IDs with every trace.

### 10.3 Components

Scenario library — versioned JSONL. Each scenario: id, version, goal, required_capabilities, initial device state, fault plan, expected invariants, budget estimate.

Simulator — deterministic fake N30 and fake worker phones. Configurable latency, offline windows, capability sets, battery/thermal limits, clock skew, crash/hang behavior. Discrete-event simulation of message passing.

Fault injector — declarative fault plans applied at planner, worker and aggregator levels. Categories: format, logic, tool_call, timing, network, worker, artifact, cascade. Inject via a transparent proxy at the model/tool boundary, not by editing prompts.

Trace collector — structured events for every task, lease, heartbeat, tool call, approval, artifact and routing decision. JSONL, OpenTelemetry-compatible.

Grader tiers — see 10.5.

Optimizer — Fable proposes changes; Sonnet grades; bootstrap CI checks significance; human approves. Never auto-applies.

Reporter — TESTER_REPORT.md, HARNESS_PLAN.md, JSONL datasets, dashboard.

### 10.4 Scenario taxonomy

Must cover at least:
- Happy path (N30 → laptop → 1 worker → artifact)
- Capability mismatch (no worker has required capability)
- Offline worker / lease expiry / reclaim
- Duplicate delivery / idempotency replay
- Worker crash mid-task / hang / reboot
- Approval denied → block → fail or reroute
- Artifact corruption / truncation / hash mismatch
- Partial failure (2 of 8 workers fail)
- Cascade failure (one worker's bad output propagates)
- Adversarial worker (malformed or hallucinated result)
- Network partition / DNS failure / high latency
- Battery/thermal throttle
- Shizuku unavailable
- Model refusal / provider 5xx / rate limit
- Budget exceeded mid-run
- Clock skew between laptop and phones
- Large artifact near size limit
- Long-running task timeout
- 8-worker fan-out with mixed capabilities

Each scenario defines expected invariants, not expected outputs. Example: "if a lease expires, the task returns to queued within one heartbeat interval and no duplicate execution occurs."

### 10.5 Grading tiers

| Tier | Method | Cost | Use |
|---|---|---|---|
| 0 | Schema validation | Free | Every event |
| 1 | Trace assertions (Python) | Free | Leases, retries, idempotency, ordering |
| 2 | State assertions (SQLite) | Free | Final DB state, artifact hashes, audit completeness |
| 3 | Fixed-rubric LLM judge | Cheap model | Stable criteria |
| 4 | Two-step judge (checklist → grade) | Cheap model | Per-scenario open-ended goals |
| 5 | Multi-judge panel (3 judges + moderator) | Medium | High-stakes ambiguity; judge disagreement |
| 6 | Human calibration set | Human | Golden labels; judge validation |

Rules:
- Tier 1–2 must cover every deterministic invariant. If Python can decide it, do not use an LLM.
- Tier 3 judges use structured JSON output with evidence fields.
- Tier 4 is the default for open-ended task grading.
- Tier 5 is reserved for disagreement or low confidence.
- Tier 6 labels are ground truth. Re-calibrate whenever a rubric changes.

Judge hygiene:
- Randomize presentation order to reduce position bias.
- Mask irrelevant content.
- Instruct conciseness; do not reward verbosity.
- Require evidence quotes or trace references.
- Score dispersion across reruns is a stability metric.
- Count missed failures and false alarms separately.

### 10.6 Metrics

Core:
- Task success rate
- Episode accuracy (all steps correct)
- Containment rate
- Cascade depth
- Blast radius
- Mean time-to-detection
- Lease reclaim rate
- Retry count per task
- Idempotency violations
- Routing accuracy
- Approval violation rate
- Artifact integrity rate
- Operator effort (approvals per task)
- Cost per task
- p50/p95 latency
- Score dispersion across 3 reruns
- Judge–human agreement on golden set

### 10.7 Optimizer loop

1. Run baseline on frozen eval set.
2. Collect traces and grades.
3. Optimizer (Fable) proposes bounded changes: routing weights, retry policy, lease timeouts, task decomposition rules, prompt templates, approval thresholds.
4. For each candidate, run a paired comparison on the same scenarios with the same seeds.
5. Compute effect size and bootstrap CI. Reject non-significant changes.
6. Produce a diff, rationale and risk note.
7. Human reviews and approves.
8. Apply to configuration, not code. Record the config hash.
9. Re-run baseline vs candidate. Update HARNESS_PLAN.md.
10. Never auto-apply. Never change code without a human.

### 10.8 Budget

- Hard cap $1.00 per run. No daily cap.
- Before each scenario, estimate input tokens from scenario size and expected turns. Refuse if remaining budget is insufficient.
- Use prompt caching for fixed system and rubric blocks.
- Use Batch API for independent Tier 3–4 grading where latency is acceptable.
- Route: simulation and Tier 3–4 grading to Haiku or Sonnet; optimizer to Fable, token-capped.
- On budget exceeded: stop, write a budget-exceeded event, report partial results. Do not silently truncate.
- Record cost per scenario and per run.

### 10.9 Isolation

- Separate SQLite DB or schema. Never write to the production task DB.
- Feature flag GEEG_EVAL=1.
- Network allowlist: api.anthropic.com only.
- No real N30 or worker phones unless explicitly enabled by a flag. Default: simulator only.
- Redact auth headers, keys and personal data from traces.
- Tester runs are not unit tests. `app/src/test` keeps the original no-real-hosts rule.

### 10.10 Calibration workflow

1. Author 30–50 golden scenarios with human labels.
2. Run each grader tier against the golden set.
3. Measure precision and recall for failure detection, not just agreement.
4. If a judge misses failures or raises false alarms above threshold, revise the rubric or move the check to a lower tier.
5. Freeze calibrated metrics as read-only, versioned config.
6. Re-calibrate when scenarios or rubrics change.

### 10.11 Closed-loop workflow

Author → simulate → collect → grade → compare → propose → review → apply config → re-run → report.

Every loop iteration records: scenario version, config hash, model IDs, seeds, grader version, cost, scores, diff.

### 10.12 Deliverables

- tester/ Python sidecar with DeepEval + JSONL traces.
- tester/scenarios/*.jsonl
- tester/golden/*.jsonl (human labels)
- docs/TESTER_REPORT.md
- docs/HARNESS_PLAN.md (baseline, candidates, approved changes)
- Tauri tester dashboard: runs, scores, baseline vs candidate, proposed changes.

### 10.13 Integration with delivery gates

- Gate 4 (workers) and Gate 5 (agent runtime) must expose trace events the tester can consume.
- Gate 6 is the tester gate: baseline run, golden calibration, optimizer dry run.
- Gate 7 includes a regression run of the frozen eval set.

### 10.14 Acceptance criteria for the tester

- Simulator runs the 20-scenario taxonomy deterministically with seeds.
- Fault injector injects all 8 categories at planner, worker and aggregator levels.
- Tier 0–2 graders run with zero LLM cost.
- Tier 3–4 graders produce structured JSON with evidence.
- Golden set exists with human labels; judge precision and recall are reported.
- Optimizer produces a diff and does not auto-apply.
- $1.00 cap is enforced and budget-exceeded is reported.
- No production DB writes.
- No auth headers in traces.
- Tester report and dashboard are populated from a real run.

---

## 11. PRIOR ART — BORROW PATTERNS ONLY

Read these six reference projects before writing docs/ARCHITECTURE.md and docs/PROTOCOL.md. Produce docs/PRIOR_ART.md mapping each borrowed pattern to a Geeg module.

Rule: borrow patterns only. Never copy code from these projects. No license review is needed because no code is reused.

1. spectyn-mesh
   - Borrow: Coordinator / Full Agent / Lite Agent / Thin Client taxonomy; hub-and-spoke swarm; capability manifests; sealed task envelopes and receipt chains; phone-worker pull/report.
   - Do not borrow: its coordinator/worker contract or data formats.

2. Covey
   - Borrow: identity-based trust, mutual TLS, single-use pairing invitations, direct-first transport with Tailscale/WireGuard/self-hosted relay fallback, resumable hash-verified artifact transfer, Android standard/Shizuku/root tiers.
   - Do not borrow: its Ed25519 identity choice. Geeg uses ECDSA P-256 for Android Keystore compatibility.

3. gofer
   - Borrow: one server, many workers; workers dial in over WebSocket; no inbound port; jobs with logs, retries, resume, timeouts, token usage and cost; reconnect recovery; per-job credentials and redaction; human approval gates; repo-local memory and handoff briefs.
   - Do not borrow: Git-worktree or SSH-machine assumptions for phone workers.

4. lectern
   - Borrow: mobile-first task board and approval flow; live task timeline; per-task isolation; session handoff and memory; phone approve/deny with push notifications.
   - Do not borrow: SSH/tmux/Proxmox target model or its web UI.

5. parallel-root
   - Borrow: phone-side CLI shape inside Termux; Shizuku at shell UID; action ledger; controller-to-phone socket forwarding; multiple agents on one device.
   - Do not borrow: mandatory virtual displays or mandatory Shizuku.

6. UFO3 / UFO Galaxy
   - Borrow: TaskConstellation DAG model, TaskStars, TaskStarLines; dynamic re-planning as results arrive; device registry, heartbeat and WebSocket routing; fault recovery and event-driven scheduling across Windows, Linux and Android.
   - Do not borrow: its Python agent framework or 73K-line implementation. Use the task model only.

docs/PRIOR_ART.md must record, per source: project name, pattern borrowed, Geeg module receiving the pattern, pattern not borrowed.

---

## 12. UI REQUIREMENTS

The laptop UI must not look like a generic AI chat wrapper:
- No purple gradients, glowing orbs, glassmorphism, robot icons, emoji, marketing hero copy or oversized rounded cards.
- Dense, professional desktop UI. System fonts. Neutral palette with one accent color. 1px borders. Clear hierarchy.
- Keyboard-first navigation. Command palette. Panels, tables, timelines, audit logs.
- Real empty, loading and error states.

Required screens:
- Command palette.
- Task inbox and task board with status columns.
- Agent run view: tool timeline, approval gates, logs, artifacts, memory context, checkpoints.
- Device/worker panel: N30 and each worker, online state, capabilities, battery, current task, last heartbeat.
- Tool registry and permissions panel.
- Approval queue.
- Audit log.
- Settings: providers, secrets, devices, memory, tester config, model per role.
- Tester dashboard: runs, scores, baseline vs candidate, proposed changes.

---

## 13. TOOL AND COMPATIBILITY DECISIONS

Use:
- Tauri v2 plugins for sql, keychain, fs, shell, dialog, notification, tray, global-shortcut and http.
- MCP for tool integration. Pin MCP server versions.
- Tailscale or WireGuard for remote mesh. Optional; LAN-first.
- Termux + Shizuku for worker phone control. No root required.
- DeepEval and JSONL traces for the tester. Langfuse optional.
- Android Keystore for phone identities and existing API keys.
- Windows DPAPI for laptop secrets.

Reference but do not copy:
- Claude Agent SDK patterns: subagents, hooks, permission modes, MCP, skills, sessions, memory files.
- OpenAI Codex patterns: approval policy, managed network policy, OS keychain credentials, OpenTelemetry-style agent logs.
- OpenHands, SWE-agent, Aider, Goose: harness comparison only.

Do not use:
- Electron.
- KDE Connect as the task coordination layer.
- Cloud-only orchestration.
- Root-only features.
- A generic chat UI.
- A second provider client implementation on the laptop if an existing SDK or adapter can be reused.
- Any third-party gateway or shim to a model provider.
- Model-provider API keys on worker phones.
- Automatic model fallback or automatic model routing in the laptop runtime.

Compatibility rules for the existing Android app:
- Do not change Kotlin 2.0.21, AGP 8.7.3, Gradle 8.10.2, JDK 17, compileSdk/targetSdk 35, or minSdk 26.
- Do not upgrade `openai-java` past 4.119.0.
- Keep manual AppContainer wiring. Do not introduce Hilt.
- The new device bridge must compile with the same toolchain and pass `gradlew testDebugUnitTest`.
- Do not change Phase 1 chat behavior, provider clients, key storage, router or spend guard without an ADR and explicit approval.
- The device bridge is additive. It must not become a dependency of the chat path.
- The N30 is Android 14. Use runtime checks for foreground-service behavior. Do not assume Android 15 APIs.

---

## 14. DELIVERY PLAN

Gate 0 — Read and inventory:
- Read docs/SPEC.md, docs/DECISIONS.md, the Gradle files, and the existing source tree.
- Produce PROJECT_INVENTORY.md.

Gate 1 — Plan and conflict resolution:
- Produce docs/PHASE2_SPEC.md, ADRs, CONFLICT_MAP.md, ARCHITECTURE.md, PROTOCOL.md, HARNESS_PLAN.md, TEST_PLAN.md and PRIOR_ART.md.
- Produce the first vertical slice task breakdown for the project manager.
- Stop here if RUN MODE is PLAN_ONLY.

Gate 2 — Laptop brain skeleton:
- Tauri app builds and launches.
- SQLite schema and migrations.
- Windows DPAPI adapter.
- Task queue with lifecycle, lease, retry and idempotency.
- Command palette and task inbox.
- Tests for queue, lease, retry and idempotency.

Gate 3 — N30 bridge:
- Device bridge in the Android app: pairing, heartbeat, task inbox, approval UI, result receiver.
- Laptop device registry and pairing UI.
- End-to-end test: N30 sends a task; laptop receives it.
- Tests for pairing, auth, revocation and offline queue.
- Confirm Android 14 foreground-service behavior on the actual N30.

Gate 4 — Worker phones:
- Termux + Shizuku worker first.
- Capability manifest, claim, heartbeat, result, artifact upload, action ledger.
- Laptop routes a task by capability; worker executes; result returns.
- Workers use the broad default tool surface. Per-task narrowing only where justified.
- Tests for capability matching, lease expiry, duplicate delivery and artifact integrity.

Gate 5 — Agent runtime and tools:
- Agent loop, context builder, checkpoints, streaming, cancellation.
- MCP tool registry, permissions and audit log.
- Workspace-scoped shell with optional Docker backend.
- Approval queue with two-class approvals.
- Tests for permission modes, approval violations and tool audit.

Gate 6 — Tester:
- Tester sidecar, simulator, scenarios, metrics, reports.
- Baseline run and proposed optimizations.
- Feature flag, $1.00 per-run cap and budget guard.
- No camera or imaging scenarios.
- Tests for the simulator and scoring. The tester itself is not a unit test.

Gate 7 — Hardening:
- Restart persistence test.
- Backup/export/import.
- Windows UI check.
- Final report.

---

## 15. ACCEPTANCE CRITERIA

- I can pair the N30 and at least one worker phone.
- The N30 can send a task to the laptop brain.
- The laptop brain queues, routes and runs the task through a local agent or a worker phone.
- Tool calls require approvals where configured.
- I can see run logs, artifacts, memory and task status in the desktop UI.
- Failed tasks retry or fail cleanly with visible reasons.
- Restarting the app preserves tasks, memory, devices and artifacts.
- The built-in tester can run simulated worker-swarm workflows using my Anthropic Console API key and produce a scored optimization report without leaking the key.
- The 8-worker fan-out with 2 failures is represented and simulated.
- The UI does not look like a generic AI dashboard or chat wrapper.
- Phase 1 tests still pass.
- No Phase 1 key-handling rule was weakened without an ADR.
- No existing working component in the Android app was replaced or deleted without approval.
- Worker phones hold no provider API keys.
- No camera, imaging or 360 workflow exists in Phase 2.
- No automatic model fallback exists. A missing model fails clearly.

---

## 16. WORKING CONTRACT (NO STEERING)

- Work in gates. At each gate, produce the artifact and continue unless a blocking question exists.
- Your first response must be a plan and the artifact list, not a question.
- Ask at most 5 blocking questions total. Each question must include a default. If no blocking question exists, say "No blocking questions" and proceed.
- A question is blocking only if it involves: a Phase 1 key-handling change, a destructive data migration, spend above the $1.00 per-run cap, an external account or service requirement, or a choice that cannot be reversed without data loss.
- Every other ambiguity: choose the default, write an ADR, and continue.
- Do not ask me to choose a stack. The stack is decided unless an ADR proves it unworkable.
- Do not stop at "here is a plan" when RUN MODE is EXECUTE.
- Do not report a problem and leave it. Diagnose it, fix it if it is not a real blocker, and continue.
- If a tool or API is unavailable, implement an adapter and a fake, and continue.
- Keep a decision log. Every non-obvious choice becomes an ADR.

---

## 17. HANDOFF CONTRACT

- The Architect does all design and implementation work. Handoff to the project manager or another agent is for testing and debugging only.
- The project manager receives task breakdowns at gate boundaries and does not re-plan the architecture.
- Do not delegate architecture, security or protocol decisions.
- If a debugging handoff needs context, provide the relevant artifact, the failing symptom and the expected behavior. Do not send the whole repository.

---

## 18. EFFORT AND SUBAGENT DISCIPLINE

- Use max effort for architecture, protocol and conflict resolution.
- For clear-scope implementation, use high or xhigh. Do not run the whole session at max.
- Spawn subagents deliberately: architect, protocol, Android, eval, UI. Each returns a written artifact. You integrate.
- Do not spawn more subagents than the task needs.
- Keep the user informed with short progress notes at gate boundaries, not every step.
- Finish the whole task. Do not stop early or offer to continue.
- Final reports must be easy to follow: decision, evidence, next step.

---

## 19. ARTIFACTS TO PRODUCE

Planning:
- PROJECT_INVENTORY.md
- CONFLICT_MAP.md
- docs/PHASE2_SPEC.md
- docs/adr/0001-phase-2-scope.md
- docs/adr/0002-no-adb-rule-scope.md
- docs/adr/0003-laptop-stack.md
- docs/adr/0004-swarm-architecture.md
- docs/ARCHITECTURE.md
- docs/PROTOCOL.md
- docs/HARNESS_PLAN.md
- docs/TEST_PLAN.md
- docs/PRIOR_ART.md

Implementation:
- laptop/ Tauri application and Rust core.
- mobile/devicebridge/ Android device bridge module.
- swarm-worker/ Termux + Shizuku worker, optional worker APK.
- tester/ Python eval sidecar with DeepEval and JSONL traces.
- protocol/ shared JSON Schemas.
- Tests for each module.
- README updates.

Tester:
- docs/TESTER_REPORT.md
- docs/HARNESS_PLAN.md (updated with baseline and candidate results)
- eval dataset file in a documented format.

---

## 20. START NOW

Begin with Gate 0 and Gate 1. Produce PROJECT_INVENTORY.md and CONFLICT_MAP.md first. Then produce docs/PHASE2_SPEC.md, the ADRs and docs/PRIOR_ART.md. If RUN MODE is PLAN_ONLY, stop after the plan artifacts and the first-slice task breakdown. If RUN MODE is EXECUTE, continue to Gate 2.

---

## 21. START NOW

Begin with Gate 0 and Gate 1. Produce PROJECT_INVENTORY.md and CONFLICT_MAP.md first. Then produce docs/PHASE2_SPEC.md, the ADRs and docs/PRIOR_ART.md. If RUN MODE is PLAN_ONLY, stop after the plan artifacts and the first-slice task breakdown. If RUN MODE is EXECUTE, continue to Gate 2.