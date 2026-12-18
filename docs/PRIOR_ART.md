# Prior art

Six projects were read before the architecture and the protocol were written. This document maps
each borrowed pattern to the Geeg module that receives it, as the handoff asks (section 11).

Rule: patterns only. No code from any of these projects was copied, and none was read for reuse.
Only their README, design and architecture pages were read.

## How to read this

All six were located on 2026-12-18. For each, one page was read in part: its first and last
sections. So "seen" below means the pattern was on the part that was read. "Not seen" means it was
not in that part; it may still be elsewhere in the project. A pattern marked "not seen" is taken
from the handoff's own description of the project, not from the project's page.

| Project | Where | Licence | Page read |
|---|---|---|---|
| spectyn-mesh | github.com/markl-a/spectyn-mesh | Apache 2.0 | `docs/ARCHITECTURE.md`, "as built", v0.6.0: 4,200 of 11,191 characters |
| Covey | github.com/afzlwtu-2/covey | GPL-3.0 | README: 3,500 of 57,706 characters |
| gofer | github.com/inhere/gofer | MIT | README: 4,500 of 16,323 characters |
| lectern | github.com/JeremiahM37/lectern | not recorded | `DESIGN.md`: 4,000 of 34,486 characters |
| parallel-root | github.com/aadarwal/parallel-root | MIT | README, first and last parts |
| UFO3 / UFO Galaxy | github.com/microsoft/UFO | not recorded | The documentation's section list and the abstract of arXiv 2511.11332 |

Covey's licence is GPL-3.0, so for that project the rule against copying code matters in practice,
not only in principle.

## 1. spectyn-mesh

One Rust program that is a command line tool, a daemon and a mesh peer. Machines form a private
mesh and tasks are sent to the best-suited node.

| Pattern borrowed | Seen on its page | Geeg module |
|---|---|---|
| Role taxonomy: Coordinator, Full Agent, Lite Agent, Thin Client | no | `device_registry`: the trust tiers `personal`, `worker` and `untrusted`, and the roles in `docs/PHASE2_SPEC.md` |
| Hub-and-spoke swarm | yes (a hub with mesh peers, swarm fan-out) | `orchestrator`, `transport` (ADR 0004) |
| Capability manifests and routing by capability | yes (tasks routed to the best-suited node, by node capabilities) | `device_registry` (manifest), `orchestrator` (routing) |
| Sealed task envelopes and receipt chains | no | `protocol`: one fixed envelope schema, and one result receipt per attempt, kept in the audit log. Without signatures, which the handoff rules out |
| Phone workers that pull work and report | no | `swarm-worker`: claim, heartbeat, result |

Also seen, and matching what the handoff already asks of the agent runtime: a tool-calling loop
with a bound on rounds, stall detection, context compaction, sessions kept as JSON Lines, and cost
tracked per turn and in total.

Not borrowed: its coordinator and worker contract and its data formats. Also not borrowed: its
shared cluster secret for authenticating tasks (Geeg gives each device its own identity key), its
signed transcripts, and its approvals with risk tiers (Geeg has two classes).

## 2. Covey

A private peer network for file transfer, remote desktop and a terminal across Android phones,
Termux and Linux machines. It has no Windows version.

| Pattern borrowed | Seen on its page | Geeg module |
|---|---|---|
| Trust by identity, not by network position | yes (a "cryptographically verified peer network") | `device_registry`: a pinned public key per device |
| Mutual TLS | yes (TLS 1.3 with mutual TLS) | `transport`: both ends prove who they are. Geeg does it with a pinned server certificate and a signed challenge (ADR 0008) |
| Single-use pairing invitations | no | `device_registry`: a pairing code valid for one use and five minutes |
| Direct connection first, then a mesh, then a self-hosted relay | in part (direct LAN and an optional self-hosted relay were seen; Tailscale and WireGuard were not) | `transport`: the order devices try addresses in |
| Resumable, hash-checked transfer | in part (checking was seen; resuming was not) | `storage` (artifact store), `transport` (artifact transfer by byte range) |
| Android tiers: standard, Shizuku, root | yes | `swarm-worker`: the `shizuku` capability in the manifest. Geeg uses the standard and Shizuku tiers only |

Not borrowed: Ed25519 identities. Geeg uses ECDSA P-256, which the Android Keystore supports on
every phone in the swarm. Also not borrowed: its XXH64 check. XXH64 is a fast checksum, not a
collision-resistant hash, and Geeg names artifacts by their hash, so Geeg uses SHA-256. Also not
borrowed: the root tier, file sync, remote desktop and vaults.

## 3. gofer

A self-hosted control plane that runs coding agents on more than one machine: a small server and
workers.

| Pattern borrowed | Seen on its page | Geeg module |
|---|---|---|
| One server, many workers | yes | `orchestrator` |
| Workers dial in, so no inbound port is opened | yes | `transport`, `swarm-worker`: phones open the connection (ADR 0004, ADR 0008) |
| The connection is a WebSocket | no (the word was not in the part read) | `transport` |
| Jobs with logs and retries | yes | `orchestrator` (lifecycle, retries), `telemetry` |
| Resume, timeouts and recovery after a reconnect | no | `orchestrator` (leases, deadlines), and the phones' store-and-forward queue |
| Token use and cost per job | no | `agent_runtime` and the model interface: cost recorded per run and per task (ADR 0009) |
| Credentials per job, and redaction | no | `secrets`, `telemetry`. In Geeg a worker holds no provider key at all, so this becomes redaction of the audit log and of traces |
| Approval by a person before work is accepted | yes (a job stops at review; accept, or reject with a reason) | Approvals (ADR 0010) |
| Memory kept with the work, and hand-off briefs | in part (memory was seen; hand-off briefs were not) | Harness memory and the brief at the end of a run (ADR 0006) |

Not borrowed: git worktrees and machines reached over SSH, as assumptions about phone workers.

## 4. lectern

A self-hosted, mobile-first board that sends coding agents to your own machines.

| Pattern borrowed | Seen on its page | Geeg module |
|---|---|---|
| A task board and approval flow designed for the phone first | yes | `mobile/devicebridge` (task inbox, approval screen), and the laptop's task board |
| A live task timeline | yes | The laptop's run view, fed by channels of structured run events. On reconnect a screen fetches the current state again, and does not replay the stream |
| Each task isolated from the others | yes (each task in its own working copy) | `agent_runtime`: one workspace per task |
| Session hand-off and memory | no | Harness memory and the hand-off brief (ADR 0006) |
| Approve or deny from the phone, with a push notification | yes | `mobile/devicebridge` notifications and the shared approval record (ADR 0010) |

Two details came from its design notes. An approval that waits 15 minutes is denied as "human
unavailable"; Geeg's default expiry is the same figure. And its state is one SQLite file, so a
server restart never loses a running task; that is also the handoff's restart requirement.

Not borrowed: its model of targets (SSH, tmux, Proxmox) and its web UI.

## 5. parallel-root

One command line tool, `phone`, that lets several coding agents drive an Android phone without
root.

| Pattern borrowed | Seen on its page | Geeg module |
|---|---|---|
| The shape of a phone-side tool inside Termux: one program with verbs, one of which reports what the phone can do | yes | `swarm-worker`: one program; its capability report feeds the manifest |
| Shizuku at the shell user, through `rish` | yes | `swarm-worker`: the optional Shizuku capability |
| An action ledger: who, what, how long, and whether it worked | yes | `swarm-worker`'s action ledger, mirrored into the laptop's audit log |
| One forwarded socket between controller and phone, in place of a new session per command | yes (a round trip fell from about 0.45 s to about 0.07 s) | `transport`: one long-lived connection carries every command. In Geeg the phone opens it |
| Several agents on one device | yes | `device_registry`: the limit on concurrent tasks in the manifest; `orchestrator`: several leases per device |

Its page says Shizuku needs Android 11 or later to start without a computer. A worker phone's
manifest reports its Android version, so the laptop can show which phones that affects.

Not borrowed: virtual displays as a requirement, and Shizuku as a requirement. Also not borrowed:
its controller over SSH, which runs on macOS and Linux and not on Windows.

## 6. UFO3 / UFO Galaxy

Microsoft's framework for orchestrating agents across devices. Only its task model is used.

| Pattern borrowed | Seen on its page | Geeg module |
|---|---|---|
| A task graph: a TaskConstellation of TaskStars joined by TaskStarLines | yes | `orchestrator`: tasks with a parent and with dependencies. Geeg's words are task and dependency |
| The graph changes as results arrive | yes | `orchestrator`: adding and cancelling tasks are events through the same state machine; `agent_runtime`: the planner proposes them |
| Checking the graph before it runs | yes | `orchestrator`: a fan-out with a cycle or a missing dependency is refused when it is submitted |
| Device registry, heartbeat and routing over WebSocket | yes | `device_registry`, `transport` |
| Recovery from faults, and scheduling driven by events | yes | `orchestrator`: events in, effects out; leases |
| Locking an assignment safely | yes | `orchestrator`: a result is accepted only from the current lease |
| Common shapes: fan-out, fan-in, pipeline | yes | The reference workload: a fan-out to eight workers |

These were confirmed from the documentation's list of sections and the paper's abstract, not from
reading each page.

Not borrowed: its Python agent framework and its implementation. The task model only.

## Where Geeg departs on purpose

| Seen in the prior art | Geeg does | Why |
|---|---|---|
| Ed25519 identities (spectyn-mesh, Covey) | ECDSA P-256 | The Android Keystore supports it on every phone; the handoff says so |
| XXH64 to check transfers (Covey) | SHA-256 | Artifacts are named by their hash, so the hash must resist collisions |
| A shared cluster secret (spectyn-mesh) | One identity key per device | One phone can be unpaired without touching the others |
| Signed transcripts and envelopes (spectyn-mesh) | TLS and an audit log, no signatures | The handoff rules signing out for Phase 2 |
| Approvals with risk tiers (spectyn-mesh) | Two classes | The handoff rules out risk matrices |
| Root tier (Covey) | No root | The handoff rules out features that need root |
| Git worktrees on the worker (gofer, lectern) | A workspace folder per task | Phones are not development machines |
| Virtual displays (parallel-root) | None | Phase 2 has no display or capture work |

## What was not confirmed on a project's own page

These patterns are in the handoff's description but were not in the part of the page that was
read. They are used because the handoff asks for them, and each is a common pattern in its own
right.

- spectyn-mesh: the four-role taxonomy, sealed task envelopes, receipt chains, and phone workers
  that pull and report.
- Covey: single-use pairing invitations, the Tailscale and WireGuard fallback, and resuming a
  transfer.
- gofer: WebSocket as the connection, token use and cost per job, credentials per job and
  redaction, resume, timeouts, and hand-off briefs.
- lectern: session hand-off and memory.
