# ADR 0010: Approvals

Status: accepted as the architect's default on 2026-12-18. For the owner's review at the plan gate.

## Context

The handoff (section 5) asks for two approval classes, grants that last once, for the session or
for a task class, an audit record of every approval, and the same decision shown on the N30 and
on the laptop. It rules out auto-review subagents, risk matrices with many classes and a
fail-closed sandbox. The 0.5 line's house rule lists what needs the owner's yes
(`CONFLICT_MAP.md` row E6).

## Decision

### Classes

1. Two classes only. Read-only tools are approved automatically. Side-effect tools need approval.
2. Side-effect means: shell, workspace writes, network, worker control, package installs, Shizuku
   or ADB privilege, destructive actions, spend above a cap (ADR 0009), and an agent's proposal to
   write memory (ADR 0006).
3. The house rule's list maps onto the same class: sends, payments, deletes, model changes and
   downloads, merging into `main`, and anything that leaves home.
4. A tool's class is declared in the tool registry. A tool with no declared class is treated as
   side-effect.

### One record, two screens

5. An approval request is one row in the laptop's database. Its states are pending, then approved,
   denied or expired.
6. The laptop's approval queue and the N30's task inbox both show it. The first answer wins. Both
   screens then show the decision and which surface gave it.
7. An answer from the N30 arrives over its authenticated connection (ADR 0008). If the N30 is
   offline, the laptop can still answer.
8. A request that waits longer than 15 minutes expires, and an expired request counts as denied.
   The time is a setting.

### Grants

9. A grant is for once, for the session, or for a task class. A task-class grant is keyed on the
   tool and the task class, and is listed in the permissions panel, where it can be withdrawn.
10. Every request, answer, grant and withdrawal is written to the audit log, with the tool, its
    arguments (keys and auth headers removed), the task and the surface that answered.

### What a denial does

11. A task waiting for approval is in the state `needs_approval`. On a denial it fails or is
    rerouted, as its approval policy says. The default is to fail with the reason shown.

### Shell

12. Shell commands run from the workspace folder. A command that reaches outside the workspace,
    uses the network or needs raised privileges asks for approval.
13. If a command cannot run under the active policy, the owner is warned and decides. Nothing is
    blocked silently, and nothing runs silently.

## Consequences

- There is no model in the approval path, so approvals cost nothing and behave the same way every
  time.
- Phase 2 work itself follows the same rule: nothing is pushed or merged into `main` without the
  owner's yes.
