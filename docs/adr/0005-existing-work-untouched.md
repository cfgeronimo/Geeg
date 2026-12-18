# ADR 0005: Existing work is left untouched

Status: the architect's default on 2026-12-18. This is the first decision for the owner to confirm
at the plan gate.

## Context

The handoff describes the existing system as the Phase 1 app on `main`. That is true of `main`.
It leaves out a much larger body of work: the unmerged 0.5 line, about 700 commits on `claude/*`
branches (`PROJECT_INVENTORY.md`, sections 4 to 6). The 0.5 line already has memory, voice, a
laptop hub, a swarm coordinator and an evaluation loop. It is running today on this laptop, on the
N30 and on the eight phones, and it holds the owner's data.

Its own rules say there is one plan (`docs/FINISH_PLAN.md`) and that no work is started on the
side. The handoff says the handoff is the plan.

## Decision

1. Phase 2 follows the handoff and branches from `main`.
2. Phase 2 work does not merge, rebase, edit, close or stop the 0.5 line. Pull requests #1, #7
   and #9 stay as they are.
3. `C:\Geeg`, where the 0.5 line runs, is not written to. Its key and token files are never read.
   Its processes are not started or stopped, and its ports are not used. The one open point is the
   heavy-job lock file (`CONFLICT_MAP.md` row E2), which waits for the owner's answer.
4. New code goes only into new paths. Phase 2 never creates `laptop/swarm`, `laptop/geeg-hub`,
   `evalloop/`, `llama/` or `tools/`, which the 0.5 line uses. Its own laptop app lives in
   `laptop/src-tauri` and `laptop/src`. A later merge of the two lines then has no file collisions
   in code. Both lines will have changed `.gitignore`, which is a small conflict to settle by hand.
5. The Phase 2 runtime does not use the 0.5 line's local model servers, and does not use Discord,
   which is an outside host that the Phase 2 network rule does not allow.
6. Real phones are used late and one at a time: the simulator first, then one worker phone that
   the owner names (Gate 4), and the N30 only as ADR 0011 says.
7. The 0.5 house rules that protect this laptop and the phones are followed while that system is
   installed (`CONFLICT_MAP.md` section E).

## Why

- The handoff is explicit: `main` is the base, and Phase 1 must stay as it is.
- The 0.5 line is live and holds the owner's memory data. Changing it carries a real risk of loss.
- Merging about 146,000 added lines into `main` is a project of its own, and not one the handoff
  asks for.

## The other choice

Plan Phase 2 on top of the 0.5 line and reuse its coordinator, evaluation loop and hub. That would
avoid building a second coordinator. It would also change the stack the handoff fixes (the 0.5
laptop code is Python, not Tauri and Rust), so it needs a new handoff, not an ADR.

## Consequences

- For a while two laptop apps and two coordinators exist side by side, and the eight phones are
  shared between them.
- Some of what Phase 2 builds already exists in another form in the 0.5 line. Phase 2 does not
  copy it. Because it is the owner's own code, a later ADR may reuse parts of it.
