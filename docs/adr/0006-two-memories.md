# ADR 0006: Two memories, the phone's and the laptop's

Status: accepted as the architect's default on 2026-12-18. For the owner's review at the plan gate.

## Context

The handoff puts memory in scope and asks that the laptop UI show "memory context" for a run and
that a restart keeps memory. It does not say what the memory is.

The 0.5 line already has a memory, called the mind. It lives on the N30, which is its only writer;
the 0.5 laptop hub keeps a read copy; and "forget" removes an entry everywhere. It is personal: it
holds what the owner tells the assistant.

## Decision

1. There are two memories with two names.
   - The mind: the 0.5 line's personal memory on the N30. Phase 2 does not read it, import it,
     sync with it or change it.
   - Harness memory: the laptop's working memory for agent runs. It is new, and the laptop owns it.
2. Harness memory is a table in the laptop's database. An entry has an id, a scope, text, a source
   (a run, or the owner), a `personal` or `work` mark, a pinned flag and two timestamps.
3. Scopes are global, workspace and task class.
4. Reading. For each run the context builder picks entries by scope and text match, within a token
   budget. The picked entries are stored with the run, so the run view can show exactly what the
   agent was given and the run can be reproduced.
5. Writing. The owner adds, edits and deletes entries in Settings. An agent may propose an entry;
   that is a side-effect action and needs approval, which can be given once, for the session or
   for a task class.
6. Hand-off. A run ends with a short brief (what was done, what is left). It is stored with the
   run and offered to the next run in the same workspace.
7. Search is plain text search inside SQLite. Phase 2 has no embeddings and no vector search.
8. An entry marked `personal` never goes into a packet for a worker-tier device (ADR 0004).

## Why

- Two owners for one memory would break the 0.5 rule that the N30 is the only writer, and risk the
  owner's data.
- Agent work memory and personal memory are different things: one is about workspaces and tasks,
  the other about the owner's life.

## Consequences

- The phone's assistant and the laptop's agents do not share what they know in Phase 2. A later
  ADR can add a one-way import, in whichever direction the owner wants.
- Text search needs SQLite's full-text extension inside the SQLCipher build. That is confirmed in
  the Gate 2 storage task; if it is missing, search falls back to a plain `LIKE` match.
