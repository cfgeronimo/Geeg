-- Migration 2: paired devices, approvals, and the messages that must arrive
-- (docs/ARCHITECTURE.md, section 5; docs/PROTOCOL.md, sections 9, 10 and 14).

CREATE TABLE devices (
    -- The first 16 bytes of SHA-256 of the public key, as 32 hexadecimal characters.
    id           TEXT PRIMARY KEY NOT NULL,
    name         TEXT NOT NULL,
    -- personal or worker, as the owner chose. untrusted once the device is unpaired.
    tier         TEXT NOT NULL,
    -- ECDSA P-256, as DER SubjectPublicKeyInfo. NULL once the device is unpaired: unpairing
    -- deletes the key.
    public_key   BLOB,
    -- keystore or file: where the device says it keeps its private key.
    key_storage  TEXT NOT NULL,
    -- bridge or worker.
    program      TEXT NOT NULL,
    -- The last manifest the device sent, as JSON.
    manifest     TEXT NOT NULL,
    paired_at    INTEGER NOT NULL,
    -- When a session of the device last opened or closed.
    last_seen_at INTEGER,
    unpaired_at  INTEGER
) STRICT;

-- One row per approval request. It is answered once: the first answer wins.
CREATE TABLE approvals (
    id                 TEXT PRIMARY KEY NOT NULL,
    task_id            TEXT NOT NULL REFERENCES tasks (id),
    tool               TEXT NOT NULL,
    -- read_only or side_effect.
    tool_class         TEXT NOT NULL,
    -- The tool's arguments as JSON, after redaction.
    arguments          TEXT NOT NULL,
    -- A JSON list of the warnings shown with the request.
    warnings           TEXT NOT NULL,
    -- pending, approved, denied or expired.
    state              TEXT NOT NULL,
    -- once, session or task_class.
    scope              TEXT,
    -- laptop, n30 or nobody.
    answered_by        TEXT,
    -- Which device, when a phone answered.
    answered_by_device TEXT,
    created_at         INTEGER NOT NULL,
    expires_at         INTEGER NOT NULL,
    resolved_at        INTEGER
) STRICT;

CREATE INDEX approvals_by_state ON approvals (state, created_at);
CREATE INDEX approvals_by_task ON approvals (task_id);

-- Messages for a device that must arrive. A row stays until the device acknowledges it.
CREATE TABLE outbox (
    seq        INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id  TEXT NOT NULL REFERENCES devices (id),
    msg_id     TEXT NOT NULL UNIQUE,
    type       TEXT NOT NULL,
    -- What the message is about: a task or an approval.
    subject    TEXT,
    body       TEXT NOT NULL,
    created_at INTEGER NOT NULL
) STRICT;

CREATE INDEX outbox_by_device ON outbox (device_id, seq);

-- The id of every message from a device that was stored, so that a repeat is not acted on twice.
CREATE TABLE seen_messages (
    device_id   TEXT NOT NULL,
    msg_id      TEXT NOT NULL,
    type        TEXT NOT NULL,
    received_at INTEGER NOT NULL,
    PRIMARY KEY (device_id, msg_id)
) STRICT, WITHOUT ROWID;

CREATE INDEX seen_messages_by_time ON seen_messages (received_at);
