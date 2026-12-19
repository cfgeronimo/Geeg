-- Migration 4: agent runs and their steps, tool calls, grants, subagents, harness memory with
-- full-text search, spend, MCP servers and tools (docs/ARCHITECTURE.md, section 5; ADR 0016).

-- One run per attempt of an agent task. Its checkpoint is the run's whole state, as JSON,
-- written after every step.
CREATE TABLE runs (
    id             TEXT PRIMARY KEY NOT NULL,
    task_id        TEXT NOT NULL REFERENCES tasks (id),
    attempt        INTEGER NOT NULL,
    role           TEXT NOT NULL,
    provider       TEXT NOT NULL,
    model          TEXT NOT NULL,
    effort         TEXT,
    prompt_version TEXT NOT NULL,
    settings_hash  TEXT NOT NULL,
    depth          INTEGER NOT NULL,
    workspace      TEXT NOT NULL,
    -- running, done or failed
    state          TEXT NOT NULL,
    checkpoint     TEXT NOT NULL,
    turns          INTEGER NOT NULL DEFAULT 0,
    input_tokens   INTEGER NOT NULL DEFAULT 0,
    output_tokens  INTEGER NOT NULL DEFAULT 0,
    cost_micros    INTEGER NOT NULL DEFAULT 0,
    started_at     INTEGER NOT NULL,
    updated_at     INTEGER NOT NULL,
    ended_at       INTEGER,
    UNIQUE (task_id, attempt)
) STRICT;

-- Every step of every run, kept whole: a compaction replaces the conversation, never these.
CREATE TABLE run_steps (
    run_id TEXT NOT NULL REFERENCES runs (id),
    step   INTEGER NOT NULL,
    at     INTEGER NOT NULL,
    kind   TEXT NOT NULL,
    body   TEXT NOT NULL,
    PRIMARY KEY (run_id, step)
) STRICT, WITHOUT ROWID;

CREATE TRIGGER run_steps_no_update BEFORE UPDATE ON run_steps
BEGIN
    SELECT RAISE(ABORT, 'the steps of a run are append-only');
END;

CREATE TRIGGER run_steps_no_delete BEFORE DELETE ON run_steps
BEGIN
    SELECT RAISE(ABORT, 'the steps of a run are append-only');
END;

-- Each tool call, with its arguments and result after redaction.
CREATE TABLE tool_calls (
    id          TEXT PRIMARY KEY NOT NULL,
    run_id      TEXT NOT NULL REFERENCES runs (id),
    task_id     TEXT NOT NULL,
    -- The model's id for the call.
    call_id     TEXT NOT NULL,
    tool        TEXT NOT NULL,
    class       TEXT NOT NULL,
    arguments   TEXT NOT NULL,
    warnings    TEXT NOT NULL DEFAULT '[]',
    -- asked, running, done, failed, denied, off, refused or interrupted
    state       TEXT NOT NULL,
    approval_id TEXT,
    grant_id    TEXT,
    result      TEXT,
    is_error    INTEGER NOT NULL DEFAULT 0,
    created_at  INTEGER NOT NULL,
    started_at  INTEGER,
    ended_at    INTEGER,
    UNIQUE (run_id, call_id)
) STRICT;

CREATE INDEX tool_calls_by_approval ON tool_calls (approval_id);

-- Standing grants: a tool for one run (the session) or for a task class.
CREATE TABLE grants (
    id           TEXT PRIMARY KEY NOT NULL,
    tool         TEXT NOT NULL,
    -- session or task_class
    scope        TEXT NOT NULL,
    scope_key    TEXT NOT NULL,
    approval_id  TEXT,
    created_at   INTEGER NOT NULL,
    withdrawn_at INTEGER
) STRICT;

-- A subagent: the child agent task, the run that started it, its depth, brief and tools.
CREATE TABLE spawns (
    child_task_id TEXT PRIMARY KEY NOT NULL REFERENCES tasks (id),
    parent_run_id TEXT NOT NULL REFERENCES runs (id),
    depth         INTEGER NOT NULL,
    tools         TEXT NOT NULL,
    created_at    INTEGER NOT NULL
) STRICT;

-- The harness's memory of agent work (docs/ARCHITECTURE.md, section 14).
CREATE TABLE memory (
    id            TEXT PRIMARY KEY NOT NULL,
    -- global, workspace or task_class
    scope         TEXT NOT NULL,
    scope_key     TEXT NOT NULL DEFAULT '',
    title         TEXT NOT NULL,
    body          TEXT NOT NULL,
    source_run_id TEXT,
    created_at    INTEGER NOT NULL,
    updated_at    INTEGER NOT NULL
) STRICT;

CREATE VIRTUAL TABLE memory_search USING fts5(id UNINDEXED, title, body);

CREATE TRIGGER memory_search_insert AFTER INSERT ON memory
BEGIN
    INSERT INTO memory_search (id, title, body) VALUES (new.id, new.title, new.body);
END;

CREATE TRIGGER memory_search_update AFTER UPDATE ON memory
BEGIN
    DELETE FROM memory_search WHERE id = old.id;
    INSERT INTO memory_search (id, title, body) VALUES (new.id, new.title, new.body);
END;

CREATE TRIGGER memory_search_delete AFTER DELETE ON memory
BEGIN
    DELETE FROM memory_search WHERE id = old.id;
END;

-- Which entries a run was given.
CREATE TABLE memory_reads (
    run_id    TEXT NOT NULL,
    memory_id TEXT NOT NULL,
    at        INTEGER NOT NULL,
    PRIMARY KEY (run_id, memory_id)
) STRICT, WITHOUT ROWID;

-- The cost of every model call. `day` is the laptop's own date, for the daily caps.
CREATE TABLE spend (
    seq                INTEGER PRIMARY KEY AUTOINCREMENT,
    at                 INTEGER NOT NULL,
    day                TEXT NOT NULL,
    provider           TEXT NOT NULL,
    model              TEXT NOT NULL,
    role               TEXT NOT NULL,
    run_id             TEXT,
    task_id            TEXT,
    input_tokens       INTEGER NOT NULL,
    output_tokens      INTEGER NOT NULL,
    cache_read_tokens  INTEGER NOT NULL,
    cache_write_tokens INTEGER NOT NULL,
    cost_micros        INTEGER NOT NULL
) STRICT;

CREATE INDEX spend_by_day ON spend (provider, day);

-- MCP servers, each pinned to an exact version, and how each last fared.
CREATE TABLE mcp_servers (
    name       TEXT PRIMARY KEY NOT NULL,
    -- The server's command, arguments and pinned version, as JSON.
    config     TEXT NOT NULL,
    enabled    INTEGER NOT NULL DEFAULT 1,
    -- stopped, running, refused or failed
    state      TEXT NOT NULL DEFAULT 'stopped',
    detail     TEXT,
    updated_at INTEGER NOT NULL
) STRICT;

-- The registry's tools, built-in and from MCP servers, each with its class, as JSON.
CREATE TABLE tools (
    name       TEXT PRIMARY KEY NOT NULL,
    def        TEXT NOT NULL,
    updated_at INTEGER NOT NULL
) STRICT;
