-- Migration 1: tasks, their attempts, the session log, the audit log and settings
-- (docs/ARCHITECTURE.md, section 5). Times are UTC milliseconds on the laptop's clock.

CREATE TABLE tasks (
    id               TEXT PRIMARY KEY NOT NULL,
    idempotency_key  TEXT NOT NULL,
    origin           TEXT NOT NULL,
    -- The empty text for the laptop itself. A unique index treats NULLs as different values,
    -- and the same key from the same origin must be one task.
    origin_device_id TEXT NOT NULL DEFAULT '',
    parent_task_id   TEXT REFERENCES tasks (id),
    kind             TEXT NOT NULL,
    task_class       TEXT NOT NULL,
    sensitivity      TEXT NOT NULL,
    goal             TEXT NOT NULL,
    priority         INTEGER NOT NULL,
    state            TEXT NOT NULL,
    attempt_count    INTEGER NOT NULL DEFAULT 0,
    -- The envelope, and everything the orchestrator tracks about the task, as JSON.
    envelope         TEXT NOT NULL,
    runtime          TEXT NOT NULL,
    error_code       TEXT,
    error_message    TEXT,
    created_at       INTEGER NOT NULL,
    updated_at       INTEGER NOT NULL
) STRICT;

CREATE UNIQUE INDEX tasks_by_key ON tasks (origin, origin_device_id, idempotency_key);
CREATE INDEX tasks_by_state ON tasks (state, priority DESC, created_at);

CREATE TABLE task_deps (
    task_id    TEXT NOT NULL REFERENCES tasks (id),
    depends_on TEXT NOT NULL REFERENCES tasks (id),
    PRIMARY KEY (task_id, depends_on)
) STRICT, WITHOUT ROWID;

CREATE TABLE attempts (
    task_id       TEXT NOT NULL REFERENCES tasks (id),
    attempt       INTEGER NOT NULL,
    device_id     TEXT,
    lease_id      TEXT,
    offered_at    INTEGER,
    claimed_at    INTEGER,
    ended_at      INTEGER,
    outcome       TEXT,
    error_code    TEXT,
    error_message TEXT,
    result        TEXT,
    PRIMARY KEY (task_id, attempt)
) STRICT, WITHOUT ROWID;

-- The session log. Every state change and run event, in order.
CREATE TABLE events (
    seq     INTEGER PRIMARY KEY AUTOINCREMENT,
    at      INTEGER NOT NULL,
    kind    TEXT NOT NULL,
    task_id TEXT,
    body    TEXT NOT NULL
) STRICT;

CREATE INDEX events_by_task ON events (task_id, seq);

CREATE TABLE audit (
    seq     INTEGER PRIMARY KEY AUTOINCREMENT,
    at      INTEGER NOT NULL,
    actor   TEXT NOT NULL,
    action  TEXT NOT NULL,
    subject TEXT,
    detail  TEXT NOT NULL
) STRICT;

CREATE TABLE settings (
    key        TEXT PRIMARY KEY NOT NULL,
    value      TEXT NOT NULL,
    updated_at INTEGER NOT NULL
) STRICT, WITHOUT ROWID;

CREATE TABLE config_versions (
    id   INTEGER PRIMARY KEY AUTOINCREMENT,
    at   INTEGER NOT NULL,
    hash TEXT NOT NULL,
    body TEXT NOT NULL
) STRICT;

-- Both logs are only ever appended to.
CREATE TRIGGER events_no_update BEFORE UPDATE ON events
BEGIN
    SELECT RAISE(ABORT, 'the session log is append-only');
END;

CREATE TRIGGER events_no_delete BEFORE DELETE ON events
BEGIN
    SELECT RAISE(ABORT, 'the session log is append-only');
END;

CREATE TRIGGER audit_no_update BEFORE UPDATE ON audit
BEGIN
    SELECT RAISE(ABORT, 'the audit log is append-only');
END;

CREATE TRIGGER audit_no_delete BEFORE DELETE ON audit
BEGIN
    SELECT RAISE(ABORT, 'the audit log is append-only');
END;
