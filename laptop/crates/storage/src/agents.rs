//! The tables of migration 4: agent runs and their steps, tool calls, grants, subagents, harness
//! memory, spend, MCP servers and the tool registry.

use rusqlite::{OptionalExtension, Row, params};

use crate::{Database, StorageError, Writer, count, int, sqlite};

/// One row of `runs`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct RunRow {
    pub id: String,
    pub task_id: String,
    pub attempt: u32,
    pub role: String,
    pub provider: String,
    pub model: String,
    pub effort: Option<String>,
    pub prompt_version: String,
    pub settings_hash: String,
    pub depth: u32,
    pub workspace: String,
    /// `running`, `done` or `failed`.
    pub state: String,
    /// The run's whole state, as JSON.
    pub checkpoint: String,
    pub turns: u32,
    pub input_tokens: u64,
    pub output_tokens: u64,
    pub cost_micros: u64,
    pub started_at: i64,
    pub updated_at: i64,
    pub ended_at: Option<i64>,
}

const RUN_COLUMNS: &str = "id, task_id, attempt, role, provider, model, effort, prompt_version, \
     settings_hash, depth, workspace, state, checkpoint, turns, input_tokens, output_tokens, \
     cost_micros, started_at, updated_at, ended_at";

fn run_from_row(row: &Row<'_>) -> rusqlite::Result<RunRow> {
    Ok(RunRow {
        id: row.get(0)?,
        task_id: row.get(1)?,
        attempt: row.get(2)?,
        role: row.get(3)?,
        provider: row.get(4)?,
        model: row.get(5)?,
        effort: row.get(6)?,
        prompt_version: row.get(7)?,
        settings_hash: row.get(8)?,
        depth: row.get(9)?,
        workspace: row.get(10)?,
        state: row.get(11)?,
        checkpoint: row.get(12)?,
        turns: row.get(13)?,
        input_tokens: count(row.get(14)?),
        output_tokens: count(row.get(15)?),
        cost_micros: count(row.get(16)?),
        started_at: row.get(17)?,
        updated_at: row.get(18)?,
        ended_at: row.get(19)?,
    })
}

/// One row of `run_steps`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct RunStepRow {
    pub run_id: String,
    pub step: u32,
    pub at: i64,
    pub kind: String,
    pub body: String,
}

/// One row of `tool_calls`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ToolCallRow {
    pub id: String,
    pub run_id: String,
    pub task_id: String,
    pub call_id: String,
    pub tool: String,
    pub class: String,
    pub arguments: String,
    pub warnings: String,
    pub state: String,
    pub approval_id: Option<String>,
    pub grant_id: Option<String>,
    pub result: Option<String>,
    pub is_error: bool,
    pub created_at: i64,
    pub started_at: Option<i64>,
    pub ended_at: Option<i64>,
}

const CALL_COLUMNS: &str = "id, run_id, task_id, call_id, tool, class, arguments, warnings, state, \
     approval_id, grant_id, result, is_error, created_at, started_at, ended_at";

fn call_from_row(row: &Row<'_>) -> rusqlite::Result<ToolCallRow> {
    Ok(ToolCallRow {
        id: row.get(0)?,
        run_id: row.get(1)?,
        task_id: row.get(2)?,
        call_id: row.get(3)?,
        tool: row.get(4)?,
        class: row.get(5)?,
        arguments: row.get(6)?,
        warnings: row.get(7)?,
        state: row.get(8)?,
        approval_id: row.get(9)?,
        grant_id: row.get(10)?,
        result: row.get(11)?,
        is_error: row.get::<_, i64>(12)? != 0,
        created_at: row.get(13)?,
        started_at: row.get(14)?,
        ended_at: row.get(15)?,
    })
}

/// One row of `grants`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct GrantRow {
    pub id: String,
    pub tool: String,
    pub scope: String,
    pub scope_key: String,
    pub approval_id: Option<String>,
    pub created_at: i64,
    pub withdrawn_at: Option<i64>,
}

/// One row of `spawns`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct SpawnRow {
    pub child_task_id: String,
    pub parent_run_id: String,
    pub depth: u32,
    /// The tools it may use, as a JSON array of names.
    pub tools: String,
    pub created_at: i64,
}

/// One row of `memory`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct MemoryRow {
    pub id: String,
    pub scope: String,
    pub scope_key: String,
    pub title: String,
    pub body: String,
    pub source_run_id: Option<String>,
    pub created_at: i64,
    pub updated_at: i64,
}

const MEMORY_COLUMNS: &str =
    "id, scope, scope_key, title, body, source_run_id, created_at, updated_at";

fn memory_from_row(row: &Row<'_>) -> rusqlite::Result<MemoryRow> {
    Ok(MemoryRow {
        id: row.get(0)?,
        scope: row.get(1)?,
        scope_key: row.get(2)?,
        title: row.get(3)?,
        body: row.get(4)?,
        source_run_id: row.get(5)?,
        created_at: row.get(6)?,
        updated_at: row.get(7)?,
    })
}

/// One row of `spend`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct SpendRow {
    pub at: i64,
    pub day: String,
    pub provider: String,
    pub model: String,
    pub role: String,
    pub run_id: Option<String>,
    pub task_id: Option<String>,
    pub input_tokens: u64,
    pub output_tokens: u64,
    pub cache_read_tokens: u64,
    pub cache_write_tokens: u64,
    pub cost_micros: u64,
}

/// One row of `mcp_servers`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct McpServerRow {
    pub name: String,
    /// The command, arguments and pinned version, as JSON.
    pub config: String,
    pub enabled: bool,
    pub state: String,
    pub detail: Option<String>,
    pub updated_at: i64,
}

/// Words of a search for SQLite's full-text index: each a plain token in quotes, any of them.
fn fts_query(text: &str) -> Option<String> {
    let words: Vec<String> = text
        .split(|c: char| !c.is_alphanumeric())
        .filter(|word| word.chars().count() >= 3)
        .take(12)
        .map(|word| format!("\"{}\"", word.to_lowercase()))
        .collect();
    (!words.is_empty()).then(|| words.join(" OR "))
}

impl Database {
    pub fn run(&self, id: &str) -> Result<Option<RunRow>, StorageError> {
        self.conn
            .query_row(
                &format!("SELECT {RUN_COLUMNS} FROM runs WHERE id = ?1"),
                params![id],
                run_from_row,
            )
            .optional()
            .map_err(sqlite("read a run"))
    }

    /// The runs of a task, oldest attempt first.
    pub fn runs_for_task(&self, task_id: &str) -> Result<Vec<RunRow>, StorageError> {
        let what = "read the runs of a task";
        let mut statement = self
            .conn
            .prepare(&format!(
                "SELECT {RUN_COLUMNS} FROM runs WHERE task_id = ?1 ORDER BY attempt"
            ))
            .map_err(sqlite(what))?;
        let rows = statement
            .query_map(params![task_id], run_from_row)
            .map_err(sqlite(what))?;
        rows.collect::<Result<_, _>>().map_err(sqlite(what))
    }

    /// The runs that have not ended.
    pub fn runs_open(&self) -> Result<Vec<RunRow>, StorageError> {
        let what = "read the runs that have not ended";
        let mut statement = self
            .conn
            .prepare(&format!(
                "SELECT {RUN_COLUMNS} FROM runs WHERE state = 'running' ORDER BY started_at"
            ))
            .map_err(sqlite(what))?;
        let rows = statement
            .query_map([], run_from_row)
            .map_err(sqlite(what))?;
        rows.collect::<Result<_, _>>().map_err(sqlite(what))
    }

    /// Every step of a run, in order.
    pub fn run_steps(&self, run_id: &str) -> Result<Vec<RunStepRow>, StorageError> {
        let what = "read the steps of a run";
        let mut statement = self
            .conn
            .prepare("SELECT run_id, step, at, kind, body FROM run_steps WHERE run_id = ?1 ORDER BY step")
            .map_err(sqlite(what))?;
        let rows = statement
            .query_map(params![run_id], |row| {
                Ok(RunStepRow {
                    run_id: row.get(0)?,
                    step: row.get(1)?,
                    at: row.get(2)?,
                    kind: row.get(3)?,
                    body: row.get(4)?,
                })
            })
            .map_err(sqlite(what))?;
        rows.collect::<Result<_, _>>().map_err(sqlite(what))
    }

    /// The tool calls of a run, in the order they were made.
    pub fn tool_calls_for_run(&self, run_id: &str) -> Result<Vec<ToolCallRow>, StorageError> {
        let what = "read the tool calls of a run";
        let mut statement = self
            .conn
            .prepare(&format!(
                "SELECT {CALL_COLUMNS} FROM tool_calls WHERE run_id = ?1 ORDER BY created_at, rowid"
            ))
            .map_err(sqlite(what))?;
        let rows = statement
            .query_map(params![run_id], call_from_row)
            .map_err(sqlite(what))?;
        rows.collect::<Result<_, _>>().map_err(sqlite(what))
    }

    /// The tool call of a run that the model named `call_id`.
    pub fn tool_call(
        &self,
        run_id: &str,
        call_id: &str,
    ) -> Result<Option<ToolCallRow>, StorageError> {
        self.conn
            .query_row(
                &format!(
                    "SELECT {CALL_COLUMNS} FROM tool_calls WHERE run_id = ?1 AND call_id = ?2"
                ),
                params![run_id, call_id],
                call_from_row,
            )
            .optional()
            .map_err(sqlite("read a tool call"))
    }

    /// The tool call that asked for an approval.
    pub fn tool_call_by_approval(
        &self,
        approval_id: &str,
    ) -> Result<Option<ToolCallRow>, StorageError> {
        self.conn
            .query_row(
                &format!("SELECT {CALL_COLUMNS} FROM tool_calls WHERE approval_id = ?1"),
                params![approval_id],
                call_from_row,
            )
            .optional()
            .map_err(sqlite("read a tool call"))
    }

    /// Every grant, withdrawn ones too, newest first.
    pub fn grants(&self) -> Result<Vec<GrantRow>, StorageError> {
        let what = "read the grants";
        let mut statement = self
            .conn
            .prepare("SELECT id, tool, scope, scope_key, approval_id, created_at, withdrawn_at FROM grants ORDER BY created_at DESC, id")
            .map_err(sqlite(what))?;
        let rows = statement
            .query_map([], |row| {
                Ok(GrantRow {
                    id: row.get(0)?,
                    tool: row.get(1)?,
                    scope: row.get(2)?,
                    scope_key: row.get(3)?,
                    approval_id: row.get(4)?,
                    created_at: row.get(5)?,
                    withdrawn_at: row.get(6)?,
                })
            })
            .map_err(sqlite(what))?;
        rows.collect::<Result<_, _>>().map_err(sqlite(what))
    }

    pub fn spawn(&self, child_task_id: &str) -> Result<Option<SpawnRow>, StorageError> {
        self.conn
            .query_row(
                "SELECT child_task_id, parent_run_id, depth, tools, created_at FROM spawns WHERE child_task_id = ?1",
                params![child_task_id],
                |row| {
                    Ok(SpawnRow {
                        child_task_id: row.get(0)?,
                        parent_run_id: row.get(1)?,
                        depth: row.get(2)?,
                        tools: row.get(3)?,
                        created_at: row.get(4)?,
                    })
                },
            )
            .optional()
            .map_err(sqlite("read a subagent"))
    }

    /// Every memory entry, newest first.
    pub fn memory_all(&self) -> Result<Vec<MemoryRow>, StorageError> {
        let what = "read the memory";
        let mut statement = self
            .conn
            .prepare(&format!(
                "SELECT {MEMORY_COLUMNS} FROM memory ORDER BY updated_at DESC, id"
            ))
            .map_err(sqlite(what))?;
        let rows = statement
            .query_map([], memory_from_row)
            .map_err(sqlite(what))?;
        rows.collect::<Result<_, _>>().map_err(sqlite(what))
    }

    pub fn memory(&self, id: &str) -> Result<Option<MemoryRow>, StorageError> {
        self.conn
            .query_row(
                &format!("SELECT {MEMORY_COLUMNS} FROM memory WHERE id = ?1"),
                params![id],
                memory_from_row,
            )
            .optional()
            .map_err(sqlite("read a memory entry"))
    }

    /// The entries whose words match the text best, at most `limit`.
    pub fn memory_search(&self, text: &str, limit: u32) -> Result<Vec<MemoryRow>, StorageError> {
        let Some(query) = fts_query(text) else {
            return Ok(Vec::new());
        };
        let what = "search the memory";
        let mut statement = self
            .conn
            .prepare(&format!(
                "SELECT {} FROM memory_search JOIN memory m ON m.id = memory_search.id \
                 WHERE memory_search MATCH ?1 ORDER BY rank LIMIT ?2",
                MEMORY_COLUMNS
                    .split(", ")
                    .map(|column| format!("m.{column}"))
                    .collect::<Vec<_>>()
                    .join(", ")
            ))
            .map_err(sqlite(what))?;
        let rows = statement
            .query_map(params![query, limit], memory_from_row)
            .map_err(sqlite(what))?;
        rows.collect::<Result<_, _>>().map_err(sqlite(what))
    }

    /// The memory entries a run was given.
    pub fn memory_read_by(&self, run_id: &str) -> Result<Vec<String>, StorageError> {
        let what = "read what a run was given from memory";
        let mut statement = self
            .conn
            .prepare("SELECT memory_id FROM memory_reads WHERE run_id = ?1 ORDER BY at, memory_id")
            .map_err(sqlite(what))?;
        let rows = statement
            .query_map(params![run_id], |row| row.get(0))
            .map_err(sqlite(what))?;
        rows.collect::<Result<_, _>>().map_err(sqlite(what))
    }

    /// What a provider's calls cost on a day, in micro-dollars.
    pub fn spent_on(&self, provider: &str, day: &str) -> Result<u64, StorageError> {
        self.conn
            .query_row(
                "SELECT COALESCE(SUM(cost_micros), 0) FROM spend WHERE provider = ?1 AND day = ?2",
                params![provider, day],
                |row| row.get::<_, i64>(0),
            )
            .map(count)
            .map_err(sqlite("add up the spend of a day"))
    }

    /// What a task's model calls cost, in micro-dollars.
    pub fn spent_by_task(&self, task_id: &str) -> Result<u64, StorageError> {
        self.conn
            .query_row(
                "SELECT COALESCE(SUM(cost_micros), 0) FROM spend WHERE task_id = ?1",
                params![task_id],
                |row| row.get::<_, i64>(0),
            )
            .map(count)
            .map_err(sqlite("add up the spend of a task"))
    }

    /// The newest spend rows, newest first.
    pub fn spend_recent(&self, limit: u32) -> Result<Vec<SpendRow>, StorageError> {
        let what = "read the spend";
        let mut statement = self
            .conn
            .prepare(
                "SELECT at, day, provider, model, role, run_id, task_id, input_tokens, output_tokens, \
                 cache_read_tokens, cache_write_tokens, cost_micros FROM spend ORDER BY seq DESC LIMIT ?1",
            )
            .map_err(sqlite(what))?;
        let rows = statement
            .query_map(params![limit], |row| {
                Ok(SpendRow {
                    at: row.get(0)?,
                    day: row.get(1)?,
                    provider: row.get(2)?,
                    model: row.get(3)?,
                    role: row.get(4)?,
                    run_id: row.get(5)?,
                    task_id: row.get(6)?,
                    input_tokens: count(row.get(7)?),
                    output_tokens: count(row.get(8)?),
                    cache_read_tokens: count(row.get(9)?),
                    cache_write_tokens: count(row.get(10)?),
                    cost_micros: count(row.get(11)?),
                })
            })
            .map_err(sqlite(what))?;
        rows.collect::<Result<_, _>>().map_err(sqlite(what))
    }

    pub fn mcp_servers(&self) -> Result<Vec<McpServerRow>, StorageError> {
        let what = "read the MCP servers";
        let mut statement = self
            .conn
            .prepare("SELECT name, config, enabled, state, detail, updated_at FROM mcp_servers ORDER BY name")
            .map_err(sqlite(what))?;
        let rows = statement
            .query_map([], |row| {
                Ok(McpServerRow {
                    name: row.get(0)?,
                    config: row.get(1)?,
                    enabled: row.get::<_, i64>(2)? != 0,
                    state: row.get(3)?,
                    detail: row.get(4)?,
                    updated_at: row.get(5)?,
                })
            })
            .map_err(sqlite(what))?;
        rows.collect::<Result<_, _>>().map_err(sqlite(what))
    }

    /// The newest audit rows, newest first.
    pub fn audit_newest(&self, limit: u32) -> Result<Vec<crate::AuditRow>, StorageError> {
        let what = "read the newest audit rows";
        let mut statement = self
            .conn
            .prepare("SELECT seq, at, actor, action, subject, detail FROM audit ORDER BY seq DESC LIMIT ?1")
            .map_err(sqlite(what))?;
        let rows = statement
            .query_map(params![limit], |row| {
                Ok(crate::AuditRow {
                    seq: row.get(0)?,
                    at: row.get(1)?,
                    actor: row.get(2)?,
                    action: row.get(3)?,
                    subject: row.get(4)?,
                    detail: row.get(5)?,
                })
            })
            .map_err(sqlite(what))?;
        rows.collect::<Result<_, _>>().map_err(sqlite(what))
    }

    /// Every tool of the registry, as `(name, definition as JSON)`.
    pub fn tools(&self) -> Result<Vec<(String, String)>, StorageError> {
        let what = "read the tools";
        let mut statement = self
            .conn
            .prepare("SELECT name, def FROM tools ORDER BY name")
            .map_err(sqlite(what))?;
        let rows = statement
            .query_map([], |row| Ok((row.get(0)?, row.get(1)?)))
            .map_err(sqlite(what))?;
        rows.collect::<Result<_, _>>().map_err(sqlite(what))
    }
}

impl Writer<'_> {
    /// Stores a new run.
    pub fn put_run(&self, run: &RunRow) -> Result<(), StorageError> {
        self.conn
            .execute(
                &format!("INSERT INTO runs ({RUN_COLUMNS}) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12, ?13, ?14, ?15, ?16, ?17, ?18, ?19, ?20)"),
                params![
                    run.id,
                    run.task_id,
                    run.attempt,
                    run.role,
                    run.provider,
                    run.model,
                    run.effort,
                    run.prompt_version,
                    run.settings_hash,
                    run.depth,
                    run.workspace,
                    run.state,
                    run.checkpoint,
                    run.turns,
                    int(run.input_tokens),
                    int(run.output_tokens),
                    int(run.cost_micros),
                    run.started_at,
                    run.updated_at,
                    run.ended_at,
                ],
            )
            .map_err(sqlite("store a run"))?;
        Ok(())
    }

    /// Writes a run's checkpoint and what it adds up to.
    #[allow(clippy::too_many_arguments)]
    pub fn update_run(
        &self,
        id: &str,
        state: &str,
        checkpoint: &str,
        turns: u32,
        input_tokens: u64,
        output_tokens: u64,
        cost_micros: u64,
        at: i64,
        ended_at: Option<i64>,
    ) -> Result<(), StorageError> {
        self.conn
            .execute(
                "UPDATE runs SET state = ?2, checkpoint = ?3, turns = ?4, input_tokens = ?5, \
                 output_tokens = ?6, cost_micros = ?7, updated_at = ?8, ended_at = ?9 WHERE id = ?1",
                params![
                    id,
                    state,
                    checkpoint,
                    turns,
                    int(input_tokens),
                    int(output_tokens),
                    int(cost_micros),
                    at,
                    ended_at,
                ],
            )
            .map_err(sqlite("write a run's checkpoint"))?;
        Ok(())
    }

    pub fn append_run_step(&self, step: &RunStepRow) -> Result<(), StorageError> {
        self.conn
            .execute(
                "INSERT INTO run_steps (run_id, step, at, kind, body) VALUES (?1, ?2, ?3, ?4, ?5)",
                params![step.run_id, step.step, step.at, step.kind, step.body],
            )
            .map_err(sqlite("store a step of a run"))?;
        Ok(())
    }

    pub fn put_tool_call(&self, call: &ToolCallRow) -> Result<(), StorageError> {
        self.conn
            .execute(
                &format!("INSERT INTO tool_calls ({CALL_COLUMNS}) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12, ?13, ?14, ?15, ?16)"),
                params![
                    call.id,
                    call.run_id,
                    call.task_id,
                    call.call_id,
                    call.tool,
                    call.class,
                    call.arguments,
                    call.warnings,
                    call.state,
                    call.approval_id,
                    call.grant_id,
                    call.result,
                    i64::from(call.is_error),
                    call.created_at,
                    call.started_at,
                    call.ended_at,
                ],
            )
            .map_err(sqlite("store a tool call"))?;
        Ok(())
    }

    /// Moves a tool call on: its state, and what is known by then.
    pub fn update_tool_call(&self, call: &ToolCallRow) -> Result<(), StorageError> {
        self.conn
            .execute(
                "UPDATE tool_calls SET state = ?2, approval_id = ?3, grant_id = ?4, result = ?5, \
                 is_error = ?6, started_at = ?7, ended_at = ?8 WHERE id = ?1",
                params![
                    call.id,
                    call.state,
                    call.approval_id,
                    call.grant_id,
                    call.result,
                    i64::from(call.is_error),
                    call.started_at,
                    call.ended_at,
                ],
            )
            .map_err(sqlite("update a tool call"))?;
        Ok(())
    }

    pub fn put_grant(&self, grant: &GrantRow) -> Result<(), StorageError> {
        self.conn
            .execute(
                "INSERT INTO grants (id, tool, scope, scope_key, approval_id, created_at, withdrawn_at) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7)",
                params![
                    grant.id,
                    grant.tool,
                    grant.scope,
                    grant.scope_key,
                    grant.approval_id,
                    grant.created_at,
                    grant.withdrawn_at,
                ],
            )
            .map_err(sqlite("store a grant"))?;
        Ok(())
    }

    /// Withdraws a grant. False when there is no such grant, or it was withdrawn before.
    pub fn withdraw_grant(&self, id: &str, at: i64) -> Result<bool, StorageError> {
        let changed = self
            .conn
            .execute(
                "UPDATE grants SET withdrawn_at = ?2 WHERE id = ?1 AND withdrawn_at IS NULL",
                params![id, at],
            )
            .map_err(sqlite("withdraw a grant"))?;
        Ok(changed == 1)
    }

    pub fn put_spawn(&self, spawn: &SpawnRow) -> Result<(), StorageError> {
        self.conn
            .execute(
                "INSERT INTO spawns (child_task_id, parent_run_id, depth, tools, created_at) VALUES (?1, ?2, ?3, ?4, ?5)",
                params![
                    spawn.child_task_id,
                    spawn.parent_run_id,
                    spawn.depth,
                    spawn.tools,
                    spawn.created_at,
                ],
            )
            .map_err(sqlite("store a subagent"))?;
        Ok(())
    }

    /// Stores a memory entry, or replaces the one with the same id.
    pub fn put_memory(&self, entry: &MemoryRow) -> Result<(), StorageError> {
        self.conn
            .execute(
                &format!(
                    "INSERT INTO memory ({MEMORY_COLUMNS}) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8) \
                     ON CONFLICT (id) DO UPDATE SET scope = excluded.scope, scope_key = excluded.scope_key, \
                     title = excluded.title, body = excluded.body, updated_at = excluded.updated_at"
                ),
                params![
                    entry.id,
                    entry.scope,
                    entry.scope_key,
                    entry.title,
                    entry.body,
                    entry.source_run_id,
                    entry.created_at,
                    entry.updated_at,
                ],
            )
            .map_err(sqlite("store a memory entry"))?;
        Ok(())
    }

    /// Deletes a memory entry. False when there was none.
    pub fn delete_memory(&self, id: &str) -> Result<bool, StorageError> {
        let changed = self
            .conn
            .execute("DELETE FROM memory WHERE id = ?1", params![id])
            .map_err(sqlite("delete a memory entry"))?;
        Ok(changed == 1)
    }

    pub fn record_memory_read(
        &self,
        run_id: &str,
        memory_id: &str,
        at: i64,
    ) -> Result<(), StorageError> {
        self.conn
            .execute(
                "INSERT OR IGNORE INTO memory_reads (run_id, memory_id, at) VALUES (?1, ?2, ?3)",
                params![run_id, memory_id, at],
            )
            .map_err(sqlite("record what a run was given from memory"))?;
        Ok(())
    }

    pub fn append_spend(&self, spend: &SpendRow) -> Result<(), StorageError> {
        self.conn
            .execute(
                "INSERT INTO spend (at, day, provider, model, role, run_id, task_id, input_tokens, \
                 output_tokens, cache_read_tokens, cache_write_tokens, cost_micros) \
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12)",
                params![
                    spend.at,
                    spend.day,
                    spend.provider,
                    spend.model,
                    spend.role,
                    spend.run_id,
                    spend.task_id,
                    int(spend.input_tokens),
                    int(spend.output_tokens),
                    int(spend.cache_read_tokens),
                    int(spend.cache_write_tokens),
                    int(spend.cost_micros),
                ],
            )
            .map_err(sqlite("record what a call cost"))?;
        Ok(())
    }

    pub fn put_mcp_server(&self, server: &McpServerRow) -> Result<(), StorageError> {
        self.conn
            .execute(
                "INSERT INTO mcp_servers (name, config, enabled, state, detail, updated_at) VALUES (?1, ?2, ?3, ?4, ?5, ?6) \
                 ON CONFLICT (name) DO UPDATE SET config = excluded.config, enabled = excluded.enabled, \
                 state = excluded.state, detail = excluded.detail, updated_at = excluded.updated_at",
                params![
                    server.name,
                    server.config,
                    i64::from(server.enabled),
                    server.state,
                    server.detail,
                    server.updated_at,
                ],
            )
            .map_err(sqlite("store an MCP server"))?;
        Ok(())
    }

    pub fn delete_mcp_server(&self, name: &str) -> Result<bool, StorageError> {
        let changed = self
            .conn
            .execute("DELETE FROM mcp_servers WHERE name = ?1", params![name])
            .map_err(sqlite("delete an MCP server"))?;
        Ok(changed == 1)
    }

    /// Stores a tool of the registry, or replaces the one with the same name.
    pub fn put_tool(&self, name: &str, def: &str, at: i64) -> Result<(), StorageError> {
        self.conn
            .execute(
                "INSERT INTO tools (name, def, updated_at) VALUES (?1, ?2, ?3) \
                 ON CONFLICT (name) DO UPDATE SET def = excluded.def, updated_at = excluded.updated_at",
                params![name, def, at],
            )
            .map_err(sqlite("store a tool"))?;
        Ok(())
    }

    pub fn delete_tool(&self, name: &str) -> Result<bool, StorageError> {
        let changed = self
            .conn
            .execute("DELETE FROM tools WHERE name = ?1", params![name])
            .map_err(sqlite("delete a tool"))?;
        Ok(changed == 1)
    }
}
