# ADR 0007: Storage and the database key

Status: accepted as the architect's default on 2026-12-18. For the owner's review at the plan gate.

## Context

The handoff asks for SQLite with SQLCipher, with migrations, backup and export; for laptop secrets
under Windows DPAPI; and for no password, biometric or operating-system credential prompt. A
restart must keep tasks, memory, devices and artifacts.

Checked on 2026-12-18: the official Tauri SQL plugin (2.7.0) has features for MySQL, PostgreSQL and
SQLite only, with no SQLCipher option, and it runs SQL from the web view. The `rusqlite` crate
(0.44.0) can be built with SQLCipher bundled.

## Decision

### The database

1. Only the Rust core opens the database. It uses `rusqlite` built with bundled SQLCipher. The web
   view never runs SQL; it calls typed commands.
2. The data lives in the app data folder of `app.geeg.harness`, under the Windows user profile.
   Never in `C:\Geeg`, and never in the repository.
3. One connection writes, owned by the storage component. Reads use their own connections.
   Write-ahead logging and foreign keys are on.

### Keys

4. The database key is 32 random bytes made on first start. It is wrapped by Windows DPAPI for the
   current user and kept in a small file beside the database. No password is ever asked for.
5. Each provider key is wrapped by DPAPI on its own and stored as a blob in a `secrets` table. The
   plain value exists only in the Rust core's memory, for the moment a request is built.
6. DPAPI ties the data to this Windows account on this machine. A program running as the same
   user could ask Windows to unwrap it. That fits the handoff's model: one owner, their own laptop.

### Migrations

7. Migrations are numbered SQL files compiled into the app. They only go forward. Each runs in one
   transaction, and the schema level is kept in `PRAGMA user_version`.
8. Before a migration runs, the database file is copied to a dated file. The five newest copies
   are kept.
9. If a migration fails it is rolled back, and the app opens in a read-only state that says what
   happened. It does not guess.
10. A migration that would destroy data needs its own ADR and the owner's yes.

### Artifacts

11. Artifacts are files named by their SHA-256, written under a temporary name and then renamed.
    The database holds the hash, size, type, task and origin device of each.
12. A result is never silently overwritten. A new version is a new artifact. The task's pointer to
    its current result changes, and the audit log records who changed it.
13. Artifact files are not encrypted in Phase 2. They sit under the user profile. Encrypting them
    with the database key is a later ADR if the owner wants it.

### Backup, export, import

14. Backup: a consistent copy of the encrypted database, the wrapped key file and the artifact
    folder. Because of DPAPI it can be restored only for this Windows account on this machine.
15. Export: plain JSON Lines of tasks, runs, events, the audit log, devices (public keys only),
    memory and settings, plus the artifacts, with no secrets. It is portable. The UI says that it
    is plain text before writing it.
16. Import reads an export.

### The tester

17. The tester has its own database: a separate, plain SQLite file in its own folder. With
    `GEEG_EVAL=1` the storage component is given that path only, and a test checks that the
    production path is never opened in that mode.

## Risks

- Building SQLCipher on Windows. One build option compiles OpenSSL from source, which needs Perl
  and a C toolchain; the other needs an OpenSSL already installed. The first storage task of Gate 2
  proves the build on this laptop before anything depends on it. If neither option builds, that is
  the evidence for a new ADR. The fallback would be plain SQLite with field encryption under the
  same wrapped key, and it is not taken without that ADR.
- Losing the Windows profile loses the database key. The plain export is the protection, and the
  backup screen says so.
- Text search in memory needs SQLite's full-text extension in this build (ADR 0006).
