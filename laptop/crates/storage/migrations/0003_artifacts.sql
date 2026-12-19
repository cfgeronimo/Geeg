-- Migration 3: artifacts, which task made or used each, the action ledger of worker phones, and
-- the power group the owner puts a phone in (docs/ARCHITECTURE.md, sections 5, 7 and 13;
-- docs/PROTOCOL.md, sections 11 and 12).

-- One row per content. The file itself is in the artifact folder, named by the same hash.
CREATE TABLE artifacts (
    sha256        TEXT PRIMARY KEY NOT NULL,
    size_bytes    INTEGER NOT NULL,
    media_type    TEXT,
    -- The device that sent it, or 'laptop'.
    received_from TEXT NOT NULL,
    created_at    INTEGER NOT NULL
) STRICT;

-- Which task made an artifact (output) or was given it (input), under which name and attempt.
CREATE TABLE task_artifacts (
    task_id TEXT NOT NULL REFERENCES tasks (id),
    attempt INTEGER NOT NULL,
    role    TEXT NOT NULL,
    name    TEXT NOT NULL,
    sha256  TEXT NOT NULL REFERENCES artifacts (sha256),
    PRIMARY KEY (task_id, attempt, role, name)
) STRICT, WITHOUT ROWID;

CREATE INDEX task_artifacts_by_sha ON task_artifacts (sha256);

-- Every action a worker phone reported, as its own ledger file holds it. A device's numbers are
-- its own; a repeat is stored once. The task is the one the phone named: it is not checked
-- here, so that a phone's record is kept whatever it says.
CREATE TABLE ledger (
    device_id   TEXT NOT NULL REFERENCES devices (id),
    seq         INTEGER NOT NULL,
    task_id     TEXT NOT NULL,
    attempt     INTEGER NOT NULL,
    action      TEXT NOT NULL,
    target      TEXT NOT NULL,
    duration_ms INTEGER NOT NULL,
    ok          INTEGER NOT NULL,
    -- The phone's own clock. Information only.
    at          INTEGER NOT NULL,
    received_at INTEGER NOT NULL,
    PRIMARY KEY (device_id, seq)
) STRICT, WITHOUT ROWID;

CREATE INDEX ledger_by_task ON ledger (task_id, device_id, seq);

CREATE TRIGGER ledger_no_update BEFORE UPDATE ON ledger
BEGIN
    SELECT RAISE(ABORT, 'the ledger is append-only');
END;

CREATE TRIGGER ledger_no_delete BEFORE DELETE ON ledger
BEGIN
    SELECT RAISE(ABORT, 'the ledger is append-only');
END;

-- Phones of one group start work one at a time (docs/ARCHITECTURE.md, section 7). The owner
-- sets it; pairing again keeps it.
ALTER TABLE devices ADD COLUMN power_group TEXT;

-- What routing was last told about the device, as the JSON of the DeviceSeen event that told it.
-- After a restart the core restores exactly this, so the memory equals a replay of the log.
ALTER TABLE devices ADD COLUMN routing TEXT;
