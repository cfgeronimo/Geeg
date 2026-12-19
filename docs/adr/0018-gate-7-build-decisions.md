# ADR 0018: Decisions made while building Gate 7

Status: made by the architect on 2026-12-18, while hardening the app. Each is for the owner to
overrule.

## Context

Gate 7 is hardening: backup, export and import; a check of the Windows UI; a restart-persistence
test; a regression run of the frozen evaluation set; and the final report (`docs/PHASE2_SPEC.md`,
"Gates"; `docs/TEST_PLAN.md`, Gate 7). ADR 0007, points 14 to 16, set what a backup and an export
are. The owner asked on the night of 2026-12-18 for the remaining gates to be finished without
stopping to ask.

## Decisions

| Made at | Decision | Why | Cost if it is wrong |
|---|---|---|---|
| Backup | A backup is a new folder, `geeg-harness-backup-<UTC time>`, inside the folder the owner picks. It holds a whole copy of the encrypted database, the wrapped database key, the laptop's certificate and its wrapped key, the providers' wrapped keys and every artifact the database names, with a manifest, `backup.json`, that lists each file with its size and SHA-256 | ADR 0007, point 14. The certificate and its key come along so that paired phones still trust the laptop after a restore; every key in it stays wrapped by DPAPI | A backup is as large as the artifacts |
| Backup | The copy of the database is made inside the engine: the write-ahead log is folded into the file and the file is copied while the engine holds the only connection that writes. The artifacts are copied afterwards, outside the engine's lock | Nothing can change between the fold and the copy; a complete artifact never changes, and the copy names only artifacts that were complete when it was made | None |
| Backup | A backup without its manifest is not a backup: the manifest is written last. The backup's audit row is written before the copy, so a restored database shows when its backup was made | A backup cut off part way can never be restored by mistake | An audit row names a backup that then failed |
| Restore | A backup is checked before anything changes: its manifest, every file's size and SHA-256, a schema this app knows, and that this Windows account can unwrap its database key. Only the file names a backup holds are taken | A damaged backup, one from another account, or a manifest that names a file outside the backup is refused with nothing changed | None |
| Restore | A restore replaces the data, so the app checks it, notes it in `staged.json`, and starts again; the restore is carried out before the core opens the database, once the old process has let go of the folder (up to 15 seconds). The note is removed before the restore starts, so a restore that fails is reported once and not tried at every start. The app tells the owner once what it did and where the replaced data went, and the audit log keeps it | The database file cannot be replaced while it is open | The app restarts |
| Restore, import | Nothing is deleted. What a restore or an import replaced is moved into `replaced-<UTC time>` inside the data folder, and the app says where | The owner can always go back by hand | The data folder grows until the owner removes old folders |
| Export | An export is a new folder, `geeg-harness-export-<UTC time>`: `export.jsonl` (a header line with the format, the version, the schema level, the count of each table's rows and the artifacts' names, then one line for each row, `{"table": ..., "row": {...}}`) and the artifacts | ADR 0007, point 15. JSON Lines read in any tool; the counts let an import check that nothing is missing | None |
| Export | Every table is exported except the delivery tables (`outbox`, `seen_messages`), which hold messages on their way that a phone asks for again, and the full-text index of memory, which is rebuilt from `memory`. A test fails when a table is added and neither exported nor left out on purpose | An export must not silently miss new data | None |
| Export | Each row passes the redactor once more on its way out, with the provider keys the app holds registered as secrets | What the tables hold was redacted when it was stored; this is the second line of defence that the test plan's "the export contains no secret" asks for | A value that only looks like a key is blanked in the export |
| Import | An import makes a new database with a new key, from the export's rows in one write, and puts the export's artifacts in place, each checked by its SHA-256. The laptop's certificate and the providers' keys stay as they are: an export carries none | The way back after the Windows profile is lost (ADR 0007, risks) | Phones paired with the lost profile trust its certificate, not this one, and must be paired again |
| Import | An export from an older schema is read into the current one; one from a newer schema is refused | The app's own migrations add columns with defaults | None |
| Restart | The restart test kills the app, it does not close it: the test runs its own binary again with one test selected, which builds a task in each of the ten states, two agent runs (one done, one waiting for the owner), an artifact, a grant, memory entries and two paired phones, prints what it holds, and waits to be killed | `docs/TEST_PLAN.md`, Gate 7, "Restart". A second binary would need its own copy of the phone protocol | None |
| Windows UI | The UI check is scripted over WebView2's debugging port, as the keyboard runs already are: each of the nine screens is reached by keyboard, captured at a device scale of 1 and 1.5, and its styles are checked against the look rules (no gradient, glow, glass or emoji; system fonts; small radii; one accent). The loading states are captured by holding the app's answers back for a moment, and the error state by starting the app on a folder whose key cannot be read | Tauri's WebDriver tool was not checked for this version (`docs/TEST_PLAN.md`). Windows' own scaling setting is not changed: that needs the owner to sign out | The title bar and the system's own dialogs at 150 percent are not in the screenshots |
| Regression | The frozen scenario set runs as a `deterministic` run through `geeg-eval`, and its result is compared with the Gate 6 baseline | `docs/TEST_PLAN.md`, Gate 7, "Regression" | None |
| Findings | The worker accepts the answer to any of its eight latest heartbeats, counted from when that heartbeat left, and a late answer never shortens a lease | The baseline's `s11`: on a link slower than the time between heartbeats, no renewal ever reached the phone | A lease counted from an older heartbeat ends a little sooner on the phone; the laptop's own count is unchanged |
| Findings | Whether Shizuku runs, from each heartbeat, goes to the orchestrator with the other readings and into the log; work that needs Shizuku waits for a phone where it runs, as a hot or flat phone's work does | The baseline's `s13`: work went to a phone that had just said Shizuku stopped, failed there and came back to it | None |
| Findings | The worker reports a file the laptop refused as damaged (`artifact_hash_mismatch`), changed while it went, or refused for now (503) as a retryable failure; too large, or refused for good, stays final | The protocol marks a hash mismatch retryable; the baseline (`s07`, `s09`) ended such tasks for good | A file that is damaged every time is tried up to the task's limit |
| Findings | The tester's models of the worker and the laptop follow the fixed rules. Its graded test no longer depends on a real scenario failing: it adds one held to a bound no run can meet | The models copy the code; a stale model would grade the old system | None |

## Known limits

- Artifact files are copied as they are: they are not encrypted in Phase 2 (ADR 0007, point 13), in a backup or an export.
- An agent's workspace folders are the owner's own files and are in neither a backup nor an export.
- The telemetry event file is in neither: it is local diagnostics.

## Consequences

- `docs/ARCHITECTURE.md` (section 5), `docs/TEST_PLAN.md` (Gate 7) and the README say what was built.
- Overruling a decision here means a change to the code it names, and its tests.
