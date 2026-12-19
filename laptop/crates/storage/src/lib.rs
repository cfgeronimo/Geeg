//! The encrypted database and its migrations (`docs/ARCHITECTURE.md`, section 5, and ADR 0007).
//!
//! One SQLite file, encrypted with SQLCipher under a raw 32-byte key. Only this crate opens it.
//! Schema changes are numbered migrations that are compiled in, only go forward, and each run in
//! one transaction. The schema level is `PRAGMA user_version`.
//!
//! The artifact store is in [`artifacts`]. What backup and export need from the database, a whole
//! copy of the file and the rows of the tables as JSON, is in [`exchange`].

mod agents;
mod artifacts;
mod exchange;

pub use agents::{
    GrantRow, McpServerRow, MemoryRow, RunRow, RunStepRow, SpawnRow, SpendRow, ToolCallRow,
};
pub use artifacts::{ArtifactError, ArtifactStore, Held, MAX_READ, sha256_hex};
pub use exchange::{Distrusted, EXPORTED_TABLES, ExportRow, IMPORTED_SETTING};

use std::collections::BTreeMap;
use std::fmt;
use std::fmt::Write as _;
use std::fs;
use std::path::{Path, PathBuf};
use std::time::Duration;

use rusqlite::{Connection, OptionalExtension, TransactionBehavior, params};
use zeroize::Zeroize;

/// The key is 32 raw bytes. No password is derived and none is ever asked for.
pub const KEY_LENGTH: usize = 32;

/// How many copies made before migrations are kept.
const COPIES_KEPT: usize = 5;

/// One schema change. Levels start at 1 and go up by one.
#[derive(Clone, Debug)]
pub struct Migration {
    pub level: u32,
    pub name: &'static str,
    pub sql: &'static str,
}

/// Every migration this program knows, in order.
pub const MIGRATIONS: &[Migration] = &[
    Migration {
        level: 1,
        name: "tasks",
        sql: include_str!("../migrations/0001_tasks.sql"),
    },
    Migration {
        level: 2,
        name: "devices",
        sql: include_str!("../migrations/0002_devices.sql"),
    },
    Migration {
        level: 3,
        name: "artifacts",
        sql: include_str!("../migrations/0003_artifacts.sql"),
    },
    Migration {
        level: 4,
        name: "agents",
        sql: include_str!("../migrations/0004_agents.sql"),
    },
];

/// What can go wrong with the database. No error repeats the key or a stored value.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum StorageError {
    /// The key is not 32 bytes.
    BadKey,
    /// The file cannot be read with this key. It is left as it is.
    WrongKey,
    /// The database was written by a newer program. This one does not guess at it.
    TooNew { found: u32, known: u32 },
    /// A migration failed and was rolled back. The database is as it was before.
    MigrationFailed { level: u32, message: String },
    /// SQLite refused something.
    Sqlite { what: &'static str, message: String },
    /// A file could not be read, written or copied.
    Io {
        what: &'static str,
        kind: std::io::ErrorKind,
    },
    /// An export could not be read into the database. Nothing of it was stored.
    Import(String),
}

impl fmt::Display for StorageError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            StorageError::BadKey => f.write_str("the database key is not 32 bytes"),
            StorageError::WrongKey => f.write_str("the database cannot be read with this key"),
            StorageError::TooNew { found, known } => {
                write!(
                    f,
                    "the database is at schema level {found}, and this program knows only up to level {known}"
                )
            }
            StorageError::MigrationFailed { level, message } => {
                write!(f, "migration {level} failed and was rolled back: {message}")
            }
            StorageError::Sqlite { what, message } => write!(f, "could not {what}: {message}"),
            StorageError::Io { what, kind } => write!(f, "could not {what}: {kind}"),
            StorageError::Import(why) => write!(f, "the export cannot be read in: {why}"),
        }
    }
}

impl std::error::Error for StorageError {}

fn sqlite(what: &'static str) -> impl Fn(rusqlite::Error) -> StorageError {
    move |error| StorageError::Sqlite {
        what,
        message: error.to_string(),
    }
}

fn io(what: &'static str) -> impl Fn(std::io::Error) -> StorageError {
    move |error| StorageError::Io {
        what,
        kind: error.kind(),
    }
}

/// One row of `tasks`, with the tasks it depends on.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct TaskRow {
    pub id: String,
    pub idempotency_key: String,
    pub origin: String,
    /// `None` for the laptop itself.
    pub origin_device_id: Option<String>,
    pub parent_task_id: Option<String>,
    pub kind: String,
    pub task_class: String,
    pub sensitivity: String,
    pub goal: String,
    pub priority: i32,
    pub state: String,
    pub attempt_count: u32,
    pub depends_on: Vec<String>,
    /// The envelope as JSON.
    pub envelope: String,
    /// Everything the orchestrator tracks about the task, as JSON.
    pub runtime: String,
    pub error_code: Option<String>,
    pub error_message: Option<String>,
    pub created_at: i64,
    pub updated_at: i64,
}

/// One row of `attempts`: one try of a task.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct AttemptRow {
    pub task_id: String,
    pub attempt: u32,
    pub device_id: Option<String>,
    pub lease_id: Option<String>,
    pub offered_at: Option<i64>,
    pub claimed_at: Option<i64>,
    pub ended_at: Option<i64>,
    pub outcome: Option<String>,
    pub error_code: Option<String>,
    pub error_message: Option<String>,
    /// The result as JSON.
    pub result: Option<String>,
}

/// One row of `events`, the session log.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct EventRow {
    pub seq: i64,
    pub at: i64,
    pub kind: String,
    pub task_id: Option<String>,
    pub body: String,
}

/// One row of `audit`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct AuditRow {
    pub seq: i64,
    pub at: i64,
    pub actor: String,
    pub action: String,
    pub subject: Option<String>,
    pub detail: String,
}

/// One row of `devices`: a phone that was paired.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct DeviceRow {
    pub id: String,
    pub name: String,
    /// `personal` or `worker`. `untrusted` once the device is unpaired.
    pub tier: String,
    /// ECDSA P-256 as DER SubjectPublicKeyInfo. `None` once the device is unpaired.
    pub public_key: Option<Vec<u8>>,
    pub key_storage: String,
    pub program: String,
    /// The last manifest the device sent, as JSON.
    pub manifest: String,
    pub paired_at: i64,
    pub last_seen_at: Option<i64>,
    pub unpaired_at: Option<i64>,
}

/// One row of `approvals`: one request, answered at most once.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ApprovalRow {
    pub id: String,
    pub task_id: String,
    pub tool: String,
    pub tool_class: String,
    /// The tool's arguments as JSON, after redaction.
    pub arguments: String,
    /// A JSON list.
    pub warnings: String,
    /// `pending`, `approved`, `denied` or `expired`.
    pub state: String,
    pub scope: Option<String>,
    /// `laptop`, `n30` or `nobody`.
    pub answered_by: Option<String>,
    pub answered_by_device: Option<String>,
    pub created_at: i64,
    pub expires_at: i64,
    pub resolved_at: Option<i64>,
}

/// One row of `outbox`: a message for a device that has not acknowledged it yet.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct OutboxRow {
    pub seq: i64,
    pub device_id: String,
    pub msg_id: String,
    /// The message type, such as `task.state`.
    pub kind: String,
    /// What the message is about: a task or an approval.
    pub subject: Option<String>,
    pub body: String,
    pub created_at: i64,
}

/// One row of `artifacts`: one content, named by its hash.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ArtifactRow {
    pub sha256: String,
    pub size_bytes: u64,
    pub media_type: Option<String>,
    /// The device that sent it, or `laptop`.
    pub received_from: String,
    pub created_at: i64,
}

/// An artifact as one task made or used it.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct TaskArtifactRow {
    pub task_id: String,
    pub attempt: u32,
    pub sha256: String,
    pub name: String,
    /// `input` or `output`.
    pub role: String,
    pub size_bytes: u64,
    pub media_type: Option<String>,
}

/// One action a worker phone reported.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct LedgerRow {
    pub device_id: String,
    pub seq: u64,
    pub task_id: String,
    pub attempt: u32,
    pub action: String,
    pub target: String,
    pub duration_ms: u64,
    pub ok: bool,
    /// The phone's own clock. Information only.
    pub at: i64,
    pub received_at: i64,
}

/// The open database. It holds the one connection that writes.
pub struct Database {
    conn: Connection,
    path: PathBuf,
    migrations_run: Vec<u32>,
    backup_made: Option<PathBuf>,
}

impl fmt::Debug for Database {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("Database")
            .field("path", &self.path)
            .finish_non_exhaustive()
    }
}

impl Database {
    /// Opens the database, making it on the first start, and runs any migration it lacks.
    /// `now_ms` only names the copy that is kept before a migration.
    pub fn open(path: &Path, key: &[u8], now_ms: i64) -> Result<Database, StorageError> {
        Database::open_with(path, key, now_ms, MIGRATIONS)
    }

    /// As [`Database::open`], with the list of migrations given. Tests use it to try a later
    /// migration, or one that fails.
    pub fn open_with(
        path: &Path,
        key: &[u8],
        now_ms: i64,
        migrations: &[Migration],
    ) -> Result<Database, StorageError> {
        if key.len() != KEY_LENGTH {
            return Err(StorageError::BadKey);
        }
        if let Some(folder) = path.parent() {
            fs::create_dir_all(folder).map_err(io("make the folder for the database"))?;
        }
        let mut conn = Connection::open(path).map_err(sqlite("open the database file"))?;
        apply_key(&conn, key)?;
        // The first read shows whether the key fits.
        match conn.query_row("SELECT count(*) FROM sqlite_master", [], |row| {
            row.get::<_, i64>(0)
        }) {
            Ok(_) => {}
            Err(error) if is_not_a_database(&error) => return Err(StorageError::WrongKey),
            Err(error) => return Err(sqlite("read the database")(error)),
        }
        conn.busy_timeout(Duration::from_secs(5))
            .map_err(sqlite("set the busy timeout"))?;
        conn.pragma_update(None, "journal_mode", "WAL")
            .map_err(sqlite("switch on write-ahead logging"))?;
        // Full: a commit is on the disk before it is reported. This laptop loses power.
        conn.pragma_update(None, "synchronous", "FULL")
            .map_err(sqlite("set synchronous writes"))?;
        conn.pragma_update(None, "foreign_keys", "ON")
            .map_err(sqlite("switch on foreign keys"))?;

        let current: u32 = conn
            .pragma_query_value(None, "user_version", |row| row.get(0))
            .map_err(sqlite("read the schema level"))?;
        let known = migrations.last().map_or(0, |migration| migration.level);
        if current > known {
            return Err(StorageError::TooNew {
                found: current,
                known,
            });
        }
        let pending: Vec<&Migration> = migrations
            .iter()
            .filter(|migration| migration.level > current)
            .collect();
        let mut backup_made = None;
        if current > 0 && !pending.is_empty() {
            backup_made = Some(copy_before_migration(
                &conn,
                path,
                pending[0].level,
                now_ms,
            )?);
        }
        let mut migrations_run = Vec::new();
        for migration in pending {
            run_migration(&mut conn, migration)?;
            migrations_run.push(migration.level);
        }
        Ok(Database {
            conn,
            path: path.to_path_buf(),
            migrations_run,
            backup_made,
        })
    }

    pub fn path(&self) -> &Path {
        &self.path
    }

    /// The migrations this opening ran. Empty when the database was already up to date.
    pub fn migrations_run(&self) -> &[u32] {
        &self.migrations_run
    }

    /// The copy this opening made before it changed an existing database, if it made one.
    pub fn backup_made(&self) -> Option<&Path> {
        self.backup_made.as_deref()
    }

    pub fn schema_version(&self) -> Result<u32, StorageError> {
        self.conn
            .pragma_query_value(None, "user_version", |row| row.get(0))
            .map_err(sqlite("read the schema level"))
    }

    /// The value of one SQLite setting on this connection, as text. For diagnostics.
    pub fn pragma(&self, name: &str) -> Result<String, StorageError> {
        let value: rusqlite::types::Value = self
            .conn
            .pragma_query_value(None, name, |row| row.get(0))
            .map_err(sqlite("read a database setting"))?;
        Ok(match value {
            rusqlite::types::Value::Null => String::new(),
            rusqlite::types::Value::Integer(number) => number.to_string(),
            rusqlite::types::Value::Real(number) => number.to_string(),
            rusqlite::types::Value::Text(text) => text,
            rusqlite::types::Value::Blob(_) => "(bytes)".to_string(),
        })
    }

    /// The names of the tables. For diagnostics.
    pub fn table_names(&self) -> Result<Vec<String>, StorageError> {
        let what = "list the tables";
        let mut statement = self
            .conn
            .prepare("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")
            .map_err(sqlite(what))?;
        let names = statement
            .query_map([], |row| row.get(0))
            .map_err(sqlite(what))?
            .collect::<Result<Vec<String>, _>>();
        names.map_err(sqlite(what))
    }

    /// Runs several changes as one: all of them are stored, or none.
    pub fn write<T>(
        &mut self,
        work: impl FnOnce(&Writer<'_>) -> Result<T, StorageError>,
    ) -> Result<T, StorageError> {
        let transaction = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)
            .map_err(sqlite("begin a write"))?;
        // Rows of one write may refer to each other in any order: a task and the task it waits
        // for arrive together. What they refer to is checked when the write is committed.
        transaction
            .pragma_update(None, "defer_foreign_keys", "ON")
            .map_err(sqlite("begin a write"))?;
        let value = work(&Writer { conn: &transaction })?;
        transaction.commit().map_err(sqlite("commit a write"))?;
        Ok(value)
    }

    pub fn task(&self, id: &str) -> Result<Option<TaskRow>, StorageError> {
        let what = "read a task";
        let row = self
            .conn
            .query_row(
                &format!("SELECT {TASK_COLUMNS} FROM tasks WHERE id = ?1"),
                params![id],
                task_from_row,
            )
            .optional()
            .map_err(sqlite(what))?;
        let Some(mut row) = row else { return Ok(None) };
        let mut statement = self
            .conn
            .prepare("SELECT depends_on FROM task_deps WHERE task_id = ?1 ORDER BY depends_on")
            .map_err(sqlite(what))?;
        row.depends_on = statement
            .query_map(params![id], |r| r.get(0))
            .map_err(sqlite(what))?
            .collect::<Result<_, _>>()
            .map_err(sqlite(what))?;
        Ok(Some(row))
    }

    /// Every task, oldest first.
    pub fn tasks(&self) -> Result<Vec<TaskRow>, StorageError> {
        let what = "read the tasks";
        let mut dependencies: BTreeMap<String, Vec<String>> = BTreeMap::new();
        let mut statement = self
            .conn
            .prepare("SELECT task_id, depends_on FROM task_deps ORDER BY task_id, depends_on")
            .map_err(sqlite(what))?;
        let pairs = statement
            .query_map([], |row| {
                Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?))
            })
            .map_err(sqlite(what))?;
        for pair in pairs {
            let (task_id, depends_on) = pair.map_err(sqlite(what))?;
            dependencies.entry(task_id).or_default().push(depends_on);
        }
        let mut statement = self
            .conn
            .prepare(&format!(
                "SELECT {TASK_COLUMNS} FROM tasks ORDER BY created_at, rowid"
            ))
            .map_err(sqlite(what))?;
        let rows = statement
            .query_map([], task_from_row)
            .map_err(sqlite(what))?;
        let mut tasks = Vec::new();
        for row in rows {
            let mut row = row.map_err(sqlite(what))?;
            row.depends_on = dependencies.remove(&row.id).unwrap_or_default();
            tasks.push(row);
        }
        Ok(tasks)
    }

    pub fn attempts(&self, task_id: &str) -> Result<Vec<AttemptRow>, StorageError> {
        let what = "read the attempts of a task";
        let mut statement = self
            .conn
            .prepare(
                "SELECT task_id, attempt, device_id, lease_id, offered_at, claimed_at, ended_at, outcome, error_code, error_message, result \
                 FROM attempts WHERE task_id = ?1 ORDER BY attempt",
            )
            .map_err(sqlite(what))?;
        let rows = statement
            .query_map(params![task_id], |row| {
                Ok(AttemptRow {
                    task_id: row.get(0)?,
                    attempt: row.get(1)?,
                    device_id: row.get(2)?,
                    lease_id: row.get(3)?,
                    offered_at: row.get(4)?,
                    claimed_at: row.get(5)?,
                    ended_at: row.get(6)?,
                    outcome: row.get(7)?,
                    error_code: row.get(8)?,
                    error_message: row.get(9)?,
                    result: row.get(10)?,
                })
            })
            .map_err(sqlite(what))?;
        rows.collect::<Result<_, _>>().map_err(sqlite(what))
    }

    /// Events with a number above `seq`, in order, at most `limit` of them.
    pub fn events_after(&self, seq: i64, limit: u32) -> Result<Vec<EventRow>, StorageError> {
        let what = "read the session log";
        let mut statement = self.conn.prepare("SELECT seq, at, kind, task_id, body FROM events WHERE seq > ?1 ORDER BY seq LIMIT ?2").map_err(sqlite(what))?;
        let rows = statement
            .query_map(params![seq, limit], |row| {
                Ok(EventRow {
                    seq: row.get(0)?,
                    at: row.get(1)?,
                    kind: row.get(2)?,
                    task_id: row.get(3)?,
                    body: row.get(4)?,
                })
            })
            .map_err(sqlite(what))?;
        rows.collect::<Result<_, _>>().map_err(sqlite(what))
    }

    /// As [`Database::events_after`], leaving out one kind of event. The limit counts the events
    /// returned.
    pub fn events_after_without(
        &self,
        seq: i64,
        kind: &str,
        limit: u32,
    ) -> Result<Vec<EventRow>, StorageError> {
        let what = "read the session log";
        let mut statement = self
            .conn
            .prepare("SELECT seq, at, kind, task_id, body FROM events WHERE seq > ?1 AND kind <> ?2 ORDER BY seq LIMIT ?3")
            .map_err(sqlite(what))?;
        let rows = statement
            .query_map(params![seq, kind, limit], |row| {
                Ok(EventRow {
                    seq: row.get(0)?,
                    at: row.get(1)?,
                    kind: row.get(2)?,
                    task_id: row.get(3)?,
                    body: row.get(4)?,
                })
            })
            .map_err(sqlite(what))?;
        rows.collect::<Result<_, _>>().map_err(sqlite(what))
    }

    /// The number of the newest event, or 0 when there is none.
    pub fn last_event_seq(&self) -> Result<i64, StorageError> {
        self.conn
            .query_row("SELECT coalesce(max(seq), 0) FROM events", [], |row| {
                row.get(0)
            })
            .map_err(sqlite("read the session log"))
    }

    /// Audit rows with a number above `seq`, in order, at most `limit` of them.
    pub fn audit_after(&self, seq: i64, limit: u32) -> Result<Vec<AuditRow>, StorageError> {
        let what = "read the audit log";
        let mut statement = self.conn.prepare("SELECT seq, at, actor, action, subject, detail FROM audit WHERE seq > ?1 ORDER BY seq LIMIT ?2").map_err(sqlite(what))?;
        let rows = statement
            .query_map(params![seq, limit], |row| {
                Ok(AuditRow {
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

    pub fn setting(&self, key: &str) -> Result<Option<String>, StorageError> {
        self.conn
            .query_row(
                "SELECT value FROM settings WHERE key = ?1",
                params![key],
                |row| row.get(0),
            )
            .optional()
            .map_err(sqlite("read a setting"))
    }

    pub fn device(&self, id: &str) -> Result<Option<DeviceRow>, StorageError> {
        self.conn
            .query_row(
                &format!("SELECT {DEVICE_COLUMNS} FROM devices WHERE id = ?1"),
                params![id],
                device_from_row,
            )
            .optional()
            .map_err(sqlite("read a device"))
    }

    /// Every device that was ever paired, in the order of their ids.
    pub fn devices(&self) -> Result<Vec<DeviceRow>, StorageError> {
        let what = "read the devices";
        let mut statement = self
            .conn
            .prepare(&format!("SELECT {DEVICE_COLUMNS} FROM devices ORDER BY id"))
            .map_err(sqlite(what))?;
        let rows = statement
            .query_map([], device_from_row)
            .map_err(sqlite(what))?;
        rows.collect::<Result<_, _>>().map_err(sqlite(what))
    }

    pub fn approval(&self, id: &str) -> Result<Option<ApprovalRow>, StorageError> {
        self.conn
            .query_row(
                &format!("SELECT {APPROVAL_COLUMNS} FROM approvals WHERE id = ?1"),
                params![id],
                approval_from_row,
            )
            .optional()
            .map_err(sqlite("read an approval"))
    }

    /// The requests nobody has answered yet, oldest first.
    pub fn approvals_pending(&self) -> Result<Vec<ApprovalRow>, StorageError> {
        self.approvals_where("WHERE state = 'pending' ORDER BY created_at, id", params![])
    }

    /// The newest requests, answered or not, newest first.
    pub fn approvals(&self, limit: u32) -> Result<Vec<ApprovalRow>, StorageError> {
        self.approvals_where("ORDER BY created_at DESC, id DESC LIMIT ?1", params![limit])
    }

    /// Every request made for one task, oldest first.
    pub fn approvals_for_task(&self, task_id: &str) -> Result<Vec<ApprovalRow>, StorageError> {
        self.approvals_where(
            "WHERE task_id = ?1 ORDER BY created_at, id",
            params![task_id],
        )
    }

    fn approvals_where(
        &self,
        rest: &str,
        values: &[&dyn rusqlite::ToSql],
    ) -> Result<Vec<ApprovalRow>, StorageError> {
        let what = "read the approvals";
        let mut statement = self
            .conn
            .prepare(&format!("SELECT {APPROVAL_COLUMNS} FROM approvals {rest}"))
            .map_err(sqlite(what))?;
        let rows = statement
            .query_map(values, approval_from_row)
            .map_err(sqlite(what))?;
        rows.collect::<Result<_, _>>().map_err(sqlite(what))
    }

    /// The messages a device has not acknowledged and that have a number above `after_seq`,
    /// oldest first.
    pub fn outbox_for(
        &self,
        device_id: &str,
        after_seq: i64,
        limit: u32,
    ) -> Result<Vec<OutboxRow>, StorageError> {
        let what = "read the outbox";
        let mut statement = self
            .conn
            .prepare(
                "SELECT seq, device_id, msg_id, type, subject, body, created_at FROM outbox \
                 WHERE device_id = ?1 AND seq > ?2 ORDER BY seq LIMIT ?3",
            )
            .map_err(sqlite(what))?;
        let rows = statement
            .query_map(params![device_id, after_seq, limit], |row| {
                Ok(OutboxRow {
                    seq: row.get(0)?,
                    device_id: row.get(1)?,
                    msg_id: row.get(2)?,
                    kind: row.get(3)?,
                    subject: row.get(4)?,
                    body: row.get(5)?,
                    created_at: row.get(6)?,
                })
            })
            .map_err(sqlite(what))?;
        rows.collect::<Result<_, _>>().map_err(sqlite(what))
    }

    /// The newest `limit` rows of one kind about one task, oldest first.
    pub fn task_events(
        &self,
        task_id: &str,
        kind: &str,
        limit: u32,
    ) -> Result<Vec<EventRow>, StorageError> {
        let what = "read a task's log";
        let mut statement = self
            .conn
            .prepare(
                "SELECT seq, at, kind, task_id, body FROM events WHERE task_id = ?1 AND kind = ?2 \
                 ORDER BY seq DESC LIMIT ?3",
            )
            .map_err(sqlite(what))?;
        let rows = statement
            .query_map(params![task_id, kind, limit], |row| {
                Ok(EventRow {
                    seq: row.get(0)?,
                    at: row.get(1)?,
                    kind: row.get(2)?,
                    task_id: row.get(3)?,
                    body: row.get(4)?,
                })
            })
            .map_err(sqlite(what))?;
        let mut rows: Vec<EventRow> = rows.collect::<Result<_, _>>().map_err(sqlite(what))?;
        rows.reverse();
        Ok(rows)
    }

    pub fn artifact(&self, sha256: &str) -> Result<Option<ArtifactRow>, StorageError> {
        self.conn
            .query_row(
                "SELECT sha256, size_bytes, media_type, received_from, created_at FROM artifacts WHERE sha256 = ?1",
                params![sha256],
                |row| {
                    Ok(ArtifactRow {
                        sha256: row.get(0)?,
                        size_bytes: count(row.get(1)?),
                        media_type: row.get(2)?,
                        received_from: row.get(3)?,
                        created_at: row.get(4)?,
                    })
                },
            )
            .optional()
            .map_err(sqlite("read an artifact"))
    }

    /// The artifacts one task made or used, by attempt, role and name.
    pub fn artifacts_for_task(&self, task_id: &str) -> Result<Vec<TaskArtifactRow>, StorageError> {
        let what = "read a task's artifacts";
        let mut statement = self
            .conn
            .prepare(
                "SELECT l.task_id, l.attempt, l.sha256, l.name, l.role, a.size_bytes, a.media_type \
                 FROM task_artifacts l JOIN artifacts a ON a.sha256 = l.sha256 \
                 WHERE l.task_id = ?1 ORDER BY l.attempt, l.role, l.name",
            )
            .map_err(sqlite(what))?;
        let rows = statement
            .query_map(params![task_id], |row| {
                Ok(TaskArtifactRow {
                    task_id: row.get(0)?,
                    attempt: row.get(1)?,
                    sha256: row.get(2)?,
                    name: row.get(3)?,
                    role: row.get(4)?,
                    size_bytes: count(row.get(5)?),
                    media_type: row.get(6)?,
                })
            })
            .map_err(sqlite(what))?;
        rows.collect::<Result<_, _>>().map_err(sqlite(what))
    }

    /// The names of every artifact the database records, in order.
    pub fn artifact_names(&self) -> Result<Vec<String>, StorageError> {
        let what = "read the artifacts";
        let mut statement = self
            .conn
            .prepare("SELECT sha256 FROM artifacts ORDER BY sha256")
            .map_err(sqlite(what))?;
        let rows = statement
            .query_map([], |row| row.get(0))
            .map_err(sqlite(what))?;
        rows.collect::<Result<_, _>>().map_err(sqlite(what))
    }

    /// Whether this artifact belongs to this task, in either role.
    pub fn task_has_artifact(&self, task_id: &str, sha256: &str) -> Result<bool, StorageError> {
        self.conn
            .query_row(
                "SELECT 1 FROM task_artifacts WHERE task_id = ?1 AND sha256 = ?2 LIMIT 1",
                params![task_id, sha256],
                |_| Ok(()),
            )
            .optional()
            .map(|found| found.is_some())
            .map_err(sqlite("read a task's artifacts"))
    }

    /// The actions worker phones reported for one task, by device and number.
    pub fn ledger_for_task(&self, task_id: &str) -> Result<Vec<LedgerRow>, StorageError> {
        let what = "read the ledger";
        let mut statement = self
            .conn
            .prepare(
                "SELECT device_id, seq, task_id, attempt, action, target, duration_ms, ok, at, received_at \
                 FROM ledger WHERE task_id = ?1 ORDER BY device_id, seq",
            )
            .map_err(sqlite(what))?;
        let rows = statement
            .query_map(params![task_id], |row| {
                Ok(LedgerRow {
                    device_id: row.get(0)?,
                    seq: count(row.get(1)?),
                    task_id: row.get(2)?,
                    attempt: row.get(3)?,
                    action: row.get(4)?,
                    target: row.get(5)?,
                    duration_ms: count(row.get(6)?),
                    ok: row.get(7)?,
                    at: row.get(8)?,
                    received_at: row.get(9)?,
                })
            })
            .map_err(sqlite(what))?;
        rows.collect::<Result<_, _>>().map_err(sqlite(what))
    }

    /// The highest ledger number stored for a device. Zero when none is.
    pub fn ledger_high(&self, device_id: &str) -> Result<u64, StorageError> {
        self.conn
            .query_row(
                "SELECT COALESCE(MAX(seq), 0) FROM ledger WHERE device_id = ?1",
                params![device_id],
                |row| row.get::<_, i64>(0).map(count),
            )
            .map_err(sqlite("read the ledger"))
    }

    /// The power group of every device that has one, by device.
    pub fn power_groups(&self) -> Result<BTreeMap<String, String>, StorageError> {
        let what = "read the power groups";
        let mut statement = self
            .conn
            .prepare("SELECT id, power_group FROM devices WHERE power_group IS NOT NULL")
            .map_err(sqlite(what))?;
        let rows = statement
            .query_map([], |row| Ok((row.get(0)?, row.get(1)?)))
            .map_err(sqlite(what))?;
        rows.collect::<Result<_, _>>().map_err(sqlite(what))
    }

    /// What routing was last told about each device, as JSON, by device.
    pub fn routings(&self) -> Result<BTreeMap<String, String>, StorageError> {
        let what = "read what routing was told about devices";
        let mut statement = self
            .conn
            .prepare("SELECT id, routing FROM devices WHERE routing IS NOT NULL")
            .map_err(sqlite(what))?;
        let rows = statement
            .query_map([], |row| Ok((row.get(0)?, row.get(1)?)))
            .map_err(sqlite(what))?;
        rows.collect::<Result<_, _>>().map_err(sqlite(what))
    }

    /// Whether a message with this id from this device was stored before.
    pub fn message_seen(&self, device_id: &str, msg_id: &str) -> Result<bool, StorageError> {
        self.conn
            .query_row(
                "SELECT 1 FROM seen_messages WHERE device_id = ?1 AND msg_id = ?2",
                params![device_id, msg_id],
                |_| Ok(()),
            )
            .optional()
            .map(|found| found.is_some())
            .map_err(sqlite("read the seen messages"))
    }
}

/// The changes one [`Database::write`] may make.
pub struct Writer<'a> {
    conn: &'a Connection,
}

impl Writer<'_> {
    /// Stores a task, or updates the one with the same id. Its dependencies are stored with it.
    pub fn put_task(&self, task: &TaskRow) -> Result<(), StorageError> {
        let what = "store a task";
        self.conn
            .execute(
                "INSERT INTO tasks (id, idempotency_key, origin, origin_device_id, parent_task_id, kind, task_class, sensitivity, goal, \
                 priority, state, attempt_count, envelope, runtime, error_code, error_message, created_at, updated_at) \
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12, ?13, ?14, ?15, ?16, ?17, ?18) \
                 ON CONFLICT (id) DO UPDATE SET \
                 idempotency_key = excluded.idempotency_key, origin = excluded.origin, origin_device_id = excluded.origin_device_id, \
                 parent_task_id = excluded.parent_task_id, kind = excluded.kind, task_class = excluded.task_class, \
                 sensitivity = excluded.sensitivity, goal = excluded.goal, priority = excluded.priority, state = excluded.state, \
                 attempt_count = excluded.attempt_count, envelope = excluded.envelope, runtime = excluded.runtime, \
                 error_code = excluded.error_code, error_message = excluded.error_message, updated_at = excluded.updated_at",
                params![
                    task.id,
                    task.idempotency_key,
                    task.origin,
                    task.origin_device_id.as_deref().unwrap_or(""),
                    task.parent_task_id,
                    task.kind,
                    task.task_class,
                    task.sensitivity,
                    task.goal,
                    task.priority,
                    task.state,
                    task.attempt_count,
                    task.envelope,
                    task.runtime,
                    task.error_code,
                    task.error_message,
                    task.created_at,
                    task.updated_at,
                ],
            )
            .map_err(sqlite(what))?;
        self.conn
            .execute("DELETE FROM task_deps WHERE task_id = ?1", params![task.id])
            .map_err(sqlite(what))?;
        for dependency in &task.depends_on {
            self.conn
                .execute(
                    "INSERT INTO task_deps (task_id, depends_on) VALUES (?1, ?2)",
                    params![task.id, dependency],
                )
                .map_err(sqlite(what))?;
        }
        Ok(())
    }

    /// Stores one try of a task, or updates it. A try is known by its task and its number.
    pub fn put_attempt(&self, attempt: &AttemptRow) -> Result<(), StorageError> {
        self.conn
            .execute(
                "INSERT INTO attempts (task_id, attempt, device_id, lease_id, offered_at, claimed_at, ended_at, outcome, error_code, error_message, result) \
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11) \
                 ON CONFLICT (task_id, attempt) DO UPDATE SET \
                 device_id = excluded.device_id, lease_id = excluded.lease_id, offered_at = excluded.offered_at, claimed_at = excluded.claimed_at, \
                 ended_at = excluded.ended_at, outcome = excluded.outcome, error_code = excluded.error_code, error_message = excluded.error_message, \
                 result = excluded.result",
                params![
                    attempt.task_id,
                    attempt.attempt,
                    attempt.device_id,
                    attempt.lease_id,
                    attempt.offered_at,
                    attempt.claimed_at,
                    attempt.ended_at,
                    attempt.outcome,
                    attempt.error_code,
                    attempt.error_message,
                    attempt.result,
                ],
            )
            .map_err(sqlite("store an attempt"))?;
        Ok(())
    }

    /// Records that a task was offered to a device: the start of one try.
    pub fn start_attempt(
        &self,
        task_id: &str,
        attempt: u32,
        device_id: &str,
        lease_id: &str,
        offered_at: i64,
    ) -> Result<(), StorageError> {
        self.conn
            .execute(
                "INSERT INTO attempts (task_id, attempt, device_id, lease_id, offered_at) VALUES (?1, ?2, ?3, ?4, ?5)                  ON CONFLICT (task_id, attempt) DO NOTHING",
                params![task_id, attempt, device_id, lease_id, offered_at],
            )
            .map_err(sqlite("store an attempt"))?;
        Ok(())
    }

    /// Records when the device claimed the offer. A repeat changes nothing.
    pub fn claim_attempt(&self, task_id: &str, attempt: u32, at: i64) -> Result<(), StorageError> {
        self.conn
            .execute(
                "UPDATE attempts SET claimed_at = ?3 WHERE task_id = ?1 AND attempt = ?2 AND claimed_at IS NULL",
                params![task_id, attempt, at],
            )
            .map_err(sqlite("store a claim"))?;
        Ok(())
    }

    /// Records how a try ended. A try ends once: a repeat changes nothing.
    #[allow(clippy::too_many_arguments)]
    pub fn end_attempt(
        &self,
        task_id: &str,
        attempt: u32,
        at: i64,
        outcome: &str,
        error_code: Option<&str>,
        error_message: Option<&str>,
        result: Option<&str>,
    ) -> Result<(), StorageError> {
        self.conn
            .execute(
                "UPDATE attempts SET ended_at = ?3, outcome = ?4, error_code = ?5, error_message = ?6, result = ?7                  WHERE task_id = ?1 AND attempt = ?2 AND ended_at IS NULL",
                params![task_id, attempt, at, outcome, error_code, error_message, result],
            )
            .map_err(sqlite("store the end of an attempt"))?;
        Ok(())
    }

    /// Appends to the session log and returns the new event's number.
    pub fn append_event(
        &self,
        at: i64,
        kind: &str,
        task_id: Option<&str>,
        body: &str,
    ) -> Result<i64, StorageError> {
        self.conn
            .execute(
                "INSERT INTO events (at, kind, task_id, body) VALUES (?1, ?2, ?3, ?4)",
                params![at, kind, task_id, body],
            )
            .map_err(sqlite("append to the session log"))?;
        Ok(self.conn.last_insert_rowid())
    }

    /// Appends to the audit log and returns the new row's number.
    pub fn append_audit(
        &self,
        at: i64,
        actor: &str,
        action: &str,
        subject: Option<&str>,
        detail: &str,
    ) -> Result<i64, StorageError> {
        self.conn
            .execute("INSERT INTO audit (at, actor, action, subject, detail) VALUES (?1, ?2, ?3, ?4, ?5)", params![at, actor, action, subject, detail])
            .map_err(sqlite("append to the audit log"))?;
        Ok(self.conn.last_insert_rowid())
    }

    /// Stores a paired device, or pairs again the one with the same id.
    pub fn put_device(&self, device: &DeviceRow) -> Result<(), StorageError> {
        self.conn
            .execute(
                "INSERT INTO devices (id, name, tier, public_key, key_storage, program, manifest, paired_at, last_seen_at, unpaired_at) \
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10) \
                 ON CONFLICT (id) DO UPDATE SET name = excluded.name, tier = excluded.tier, public_key = excluded.public_key, \
                 key_storage = excluded.key_storage, program = excluded.program, manifest = excluded.manifest, \
                 paired_at = excluded.paired_at, last_seen_at = excluded.last_seen_at, unpaired_at = excluded.unpaired_at",
                params![
                    device.id,
                    device.name,
                    device.tier,
                    device.public_key,
                    device.key_storage,
                    device.program,
                    device.manifest,
                    device.paired_at,
                    device.last_seen_at,
                    device.unpaired_at,
                ],
            )
            .map_err(sqlite("store a device"))?;
        Ok(())
    }

    /// Notes that a session of the device opened or closed.
    pub fn touch_device(&self, id: &str, at: i64) -> Result<(), StorageError> {
        self.conn
            .execute(
                "UPDATE devices SET last_seen_at = ?2 WHERE id = ?1",
                params![id, at],
            )
            .map_err(sqlite("store when a device was seen"))?;
        Ok(())
    }

    /// Unpairs a device: its key is deleted, it becomes `untrusted`, and nothing waits for it
    /// any more. Its name stays, for the record. False when it was not paired.
    pub fn unpair_device(&self, id: &str, at: i64) -> Result<bool, StorageError> {
        let what = "unpair a device";
        let changed = self
            .conn
            .execute(
                "UPDATE devices SET public_key = NULL, tier = 'untrusted', unpaired_at = ?2 \
                 WHERE id = ?1 AND unpaired_at IS NULL",
                params![id, at],
            )
            .map_err(sqlite(what))?;
        if changed > 0 {
            self.conn
                .execute("DELETE FROM outbox WHERE device_id = ?1", params![id])
                .map_err(sqlite(what))?;
        }
        Ok(changed > 0)
    }

    pub fn put_approval(&self, approval: &ApprovalRow) -> Result<(), StorageError> {
        self.conn
            .execute(
                "INSERT INTO approvals (id, task_id, tool, tool_class, arguments, warnings, state, scope, answered_by, \
                 answered_by_device, created_at, expires_at, resolved_at) \
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12, ?13)",
                params![
                    approval.id,
                    approval.task_id,
                    approval.tool,
                    approval.tool_class,
                    approval.arguments,
                    approval.warnings,
                    approval.state,
                    approval.scope,
                    approval.answered_by,
                    approval.answered_by_device,
                    approval.created_at,
                    approval.expires_at,
                    approval.resolved_at,
                ],
            )
            .map_err(sqlite("store an approval"))?;
        Ok(())
    }

    /// Answers a request that is still pending. False when it was answered before, or does not
    /// exist: the first answer wins and a later one changes nothing.
    pub fn resolve_approval(
        &self,
        id: &str,
        state: &str,
        scope: Option<&str>,
        answered_by: &str,
        answered_by_device: Option<&str>,
        at: i64,
    ) -> Result<bool, StorageError> {
        let changed = self
            .conn
            .execute(
                "UPDATE approvals SET state = ?2, scope = ?3, answered_by = ?4, answered_by_device = ?5, resolved_at = ?6 \
                 WHERE id = ?1 AND state = 'pending'",
                params![id, state, scope, answered_by, answered_by_device, at],
            )
            .map_err(sqlite("store the answer to an approval"))?;
        Ok(changed > 0)
    }

    /// Puts a message for a device into the outbox and returns its number. With `replace`, an
    /// older message of the same type about the same subject, still waiting for the same
    /// device, is taken out: only the newest state of a task needs to arrive.
    #[allow(clippy::too_many_arguments)]
    pub fn push_outbox(
        &self,
        device_id: &str,
        msg_id: &str,
        kind: &str,
        subject: Option<&str>,
        body: &str,
        at: i64,
        replace: bool,
    ) -> Result<i64, StorageError> {
        let what = "store a message for a device";
        if replace && let Some(subject) = subject {
            self.conn
                .execute(
                    "DELETE FROM outbox WHERE device_id = ?1 AND type = ?2 AND subject = ?3",
                    params![device_id, kind, subject],
                )
                .map_err(sqlite(what))?;
        }
        self.conn
            .execute(
                "INSERT INTO outbox (device_id, msg_id, type, subject, body, created_at) VALUES (?1, ?2, ?3, ?4, ?5, ?6)",
                params![device_id, msg_id, kind, subject, body, at],
            )
            .map_err(sqlite(what))?;
        Ok(self.conn.last_insert_rowid())
    }

    /// Takes every waiting message of one type about one subject out of the outbox, for all
    /// devices, and says how many. A request that is over must not be shown to a phone that
    /// had not received it yet.
    pub fn drop_outbox(&self, kind: &str, subject: &str) -> Result<usize, StorageError> {
        self.conn
            .execute(
                "DELETE FROM outbox WHERE type = ?1 AND subject = ?2",
                params![kind, subject],
            )
            .map_err(sqlite("take messages out of the outbox"))
    }

    /// Keeps only the newest `keep` messages that wait for a device, and says how many were
    /// dropped. A phone that stays away must not make the outbox grow for ever.
    pub fn trim_outbox(&self, device_id: &str, keep: u32) -> Result<usize, StorageError> {
        self.conn
            .execute(
                "DELETE FROM outbox WHERE device_id = ?1 AND seq NOT IN                  (SELECT seq FROM outbox WHERE device_id = ?1 ORDER BY seq DESC LIMIT ?2)",
                params![device_id, keep],
            )
            .map_err(sqlite("cut the outbox"))
    }

    /// Takes an acknowledged message out of the outbox. False when it was not there.
    pub fn ack_outbox(&self, device_id: &str, msg_id: &str) -> Result<bool, StorageError> {
        let changed = self
            .conn
            .execute(
                "DELETE FROM outbox WHERE device_id = ?1 AND msg_id = ?2",
                params![device_id, msg_id],
            )
            .map_err(sqlite("take a message out of the outbox"))?;
        Ok(changed > 0)
    }

    /// Notes that a message from a device was stored. False when it was noted before: the
    /// message is a repeat.
    pub fn mark_seen(
        &self,
        device_id: &str,
        msg_id: &str,
        kind: &str,
        at: i64,
    ) -> Result<bool, StorageError> {
        let changed = self
            .conn
            .execute(
                "INSERT OR IGNORE INTO seen_messages (device_id, msg_id, type, received_at) VALUES (?1, ?2, ?3, ?4)",
                params![device_id, msg_id, kind, at],
            )
            .map_err(sqlite("note a message as seen"))?;
        Ok(changed > 0)
    }

    /// Forgets the messages seen before `at`, and says how many.
    pub fn forget_seen_before(&self, at: i64) -> Result<usize, StorageError> {
        self.conn
            .execute(
                "DELETE FROM seen_messages WHERE received_at < ?1",
                params![at],
            )
            .map_err(sqlite("forget old messages"))
    }

    /// Stores an artifact's record. False when the same content was stored before: the first
    /// record stays.
    pub fn put_artifact(&self, artifact: &ArtifactRow) -> Result<bool, StorageError> {
        let changed = self
            .conn
            .execute(
                "INSERT OR IGNORE INTO artifacts (sha256, size_bytes, media_type, received_from, created_at) \
                 VALUES (?1, ?2, ?3, ?4, ?5)",
                params![
                    artifact.sha256,
                    int(artifact.size_bytes),
                    artifact.media_type,
                    artifact.received_from,
                    artifact.created_at,
                ],
            )
            .map_err(sqlite("store an artifact"))?;
        Ok(changed > 0)
    }

    /// Notes that a task made (`output`) or was given (`input`) an artifact under a name. A
    /// repeat changes nothing.
    pub fn link_artifact(
        &self,
        task_id: &str,
        attempt: u32,
        sha256: &str,
        name: &str,
        role: &str,
    ) -> Result<(), StorageError> {
        self.conn
            .execute(
                "INSERT OR IGNORE INTO task_artifacts (task_id, attempt, role, name, sha256) VALUES (?1, ?2, ?3, ?4, ?5)",
                params![task_id, attempt, role, name, sha256],
            )
            .map_err(sqlite("link an artifact to a task"))?;
        Ok(())
    }

    /// Stores one entry of a phone's ledger. False when that device's entry with that number
    /// was stored before.
    pub fn append_ledger(&self, entry: &LedgerRow) -> Result<bool, StorageError> {
        let changed = self
            .conn
            .execute(
                "INSERT OR IGNORE INTO ledger (device_id, seq, task_id, attempt, action, target, duration_ms, ok, at, received_at) \
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10)",
                params![
                    entry.device_id,
                    int(entry.seq),
                    entry.task_id,
                    entry.attempt,
                    entry.action,
                    entry.target,
                    int(entry.duration_ms),
                    entry.ok,
                    entry.at,
                    entry.received_at,
                ],
            )
            .map_err(sqlite("store a ledger entry"))?;
        Ok(changed > 0)
    }

    /// Puts a device in a power group, or takes it out with `None`.
    pub fn set_power_group(
        &self,
        device_id: &str,
        group: Option<&str>,
    ) -> Result<(), StorageError> {
        self.conn
            .execute(
                "UPDATE devices SET power_group = ?2 WHERE id = ?1",
                params![device_id, group],
            )
            .map_err(sqlite("store a power group"))?;
        Ok(())
    }

    /// Keeps what routing was told about a device. A device with no row, such as the built-in
    /// fake device, is left as it is.
    pub fn set_device_routing(&self, device_id: &str, routing: &str) -> Result<(), StorageError> {
        self.conn
            .execute(
                "UPDATE devices SET routing = ?2 WHERE id = ?1",
                params![device_id, routing],
            )
            .map_err(sqlite("store what routing was told about a device"))?;
        Ok(())
    }

    pub fn put_setting(&self, key: &str, value: &str, at: i64) -> Result<(), StorageError> {
        self.conn
            .execute(
                "INSERT INTO settings (key, value, updated_at) VALUES (?1, ?2, ?3) \
                 ON CONFLICT (key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                params![key, value, at],
            )
            .map_err(sqlite("store a setting"))?;
        Ok(())
    }

    pub fn remove_setting(&self, key: &str) -> Result<(), StorageError> {
        self.conn
            .execute("DELETE FROM settings WHERE key = ?1", params![key])
            .map_err(sqlite("remove a setting"))?;
        Ok(())
    }
}

const DEVICE_COLUMNS: &str = "id, name, tier, public_key, key_storage, program, manifest, paired_at, last_seen_at, unpaired_at";

fn device_from_row(row: &rusqlite::Row<'_>) -> rusqlite::Result<DeviceRow> {
    Ok(DeviceRow {
        id: row.get(0)?,
        name: row.get(1)?,
        tier: row.get(2)?,
        public_key: row.get(3)?,
        key_storage: row.get(4)?,
        program: row.get(5)?,
        manifest: row.get(6)?,
        paired_at: row.get(7)?,
        last_seen_at: row.get(8)?,
        unpaired_at: row.get(9)?,
    })
}

const APPROVAL_COLUMNS: &str = "id, task_id, tool, tool_class, arguments, warnings, state, scope, answered_by, answered_by_device, \
                                created_at, expires_at, resolved_at";

fn approval_from_row(row: &rusqlite::Row<'_>) -> rusqlite::Result<ApprovalRow> {
    Ok(ApprovalRow {
        id: row.get(0)?,
        task_id: row.get(1)?,
        tool: row.get(2)?,
        tool_class: row.get(3)?,
        arguments: row.get(4)?,
        warnings: row.get(5)?,
        state: row.get(6)?,
        scope: row.get(7)?,
        answered_by: row.get(8)?,
        answered_by_device: row.get(9)?,
        created_at: row.get(10)?,
        expires_at: row.get(11)?,
        resolved_at: row.get(12)?,
    })
}

const TASK_COLUMNS: &str = "id, idempotency_key, origin, origin_device_id, parent_task_id, kind, task_class, sensitivity, goal, priority, state, \
                            attempt_count, envelope, runtime, error_code, error_message, created_at, updated_at";

fn task_from_row(row: &rusqlite::Row<'_>) -> rusqlite::Result<TaskRow> {
    let origin_device_id: String = row.get(3)?;
    Ok(TaskRow {
        id: row.get(0)?,
        idempotency_key: row.get(1)?,
        origin: row.get(2)?,
        origin_device_id: (!origin_device_id.is_empty()).then_some(origin_device_id),
        parent_task_id: row.get(4)?,
        kind: row.get(5)?,
        task_class: row.get(6)?,
        sensitivity: row.get(7)?,
        goal: row.get(8)?,
        priority: row.get(9)?,
        state: row.get(10)?,
        attempt_count: row.get(11)?,
        depends_on: Vec::new(),
        envelope: row.get(12)?,
        runtime: row.get(13)?,
        error_code: row.get(14)?,
        error_message: row.get(15)?,
        created_at: row.get(16)?,
        updated_at: row.get(17)?,
    })
}

/// Gives the connection its key. The statement holds the key, so it is wiped afterwards, and an
/// error here never carries SQLite's own message, which could quote the statement.
fn apply_key(conn: &Connection, key: &[u8]) -> Result<(), StorageError> {
    let mut statement = String::with_capacity(24 + key.len() * 2);
    statement.push_str("PRAGMA key = \"x'");
    for byte in key {
        let _ = write!(statement, "{byte:02x}");
    }
    statement.push_str("'\";");
    let result = conn.execute_batch(&statement);
    statement.zeroize();
    result.map_err(|_| StorageError::Sqlite {
        what: "set the database key",
        message: "SQLite refused the key statement".to_string(),
    })
}

fn is_not_a_database(error: &rusqlite::Error) -> bool {
    matches!(error, rusqlite::Error::SqliteFailure(failure, _) if failure.code == rusqlite::ErrorCode::NotADatabase)
}

/// Runs one migration in one transaction. If any statement fails, nothing of it stays.
fn run_migration(conn: &mut Connection, migration: &Migration) -> Result<(), StorageError> {
    let failed = |error: rusqlite::Error| StorageError::MigrationFailed {
        level: migration.level,
        message: error.to_string(),
    };
    let transaction = conn
        .transaction_with_behavior(TransactionBehavior::Immediate)
        .map_err(failed)?;
    transaction.execute_batch(migration.sql).map_err(failed)?;
    transaction
        .pragma_update(None, "user_version", migration.level)
        .map_err(failed)?;
    transaction.commit().map_err(failed)
}

/// Copies the database file to a dated file beside it, before a migration changes it, and keeps
/// the five newest copies. The copy is as encrypted as the database.
fn copy_before_migration(
    conn: &Connection,
    path: &Path,
    level: u32,
    now_ms: i64,
) -> Result<PathBuf, StorageError> {
    // Fold the write-ahead log into the main file, so that one file is the whole database.
    conn.query_row("PRAGMA wal_checkpoint(TRUNCATE)", [], |_| Ok(()))
        .map_err(sqlite("prepare the database for copying"))?;
    let file_name = path
        .file_name()
        .map(|name| name.to_string_lossy().into_owned())
        .unwrap_or_else(|| "database".to_string());
    let prefix = format!("{file_name}.before-migration-");
    let folder = path.parent().unwrap_or_else(|| Path::new("."));
    let copy = folder.join(format!("{prefix}{level:04}.{}.bak", utc_stamp(now_ms)));
    fs::copy(path, &copy).map_err(io("copy the database before a migration"))?;

    let mut copies: Vec<PathBuf> = fs::read_dir(folder)
        .map_err(io("list the copies of the database"))?
        .filter_map(Result::ok)
        .map(|entry| entry.path())
        .filter(|candidate| {
            candidate.file_name().is_some_and(|name| {
                let name = name.to_string_lossy();
                name.starts_with(&prefix) && name.ends_with(".bak")
            })
        })
        .collect();
    copies.sort();
    let surplus = copies.len().saturating_sub(COPIES_KEPT);
    for old in copies.into_iter().take(surplus) {
        fs::remove_file(old).map_err(io("remove an old copy of the database"))?;
    }
    Ok(copy)
}

/// A UTC time as `yyyymmddThhmmssZ`, from milliseconds since 1970.
pub fn utc_stamp(ms: i64) -> String {
    let seconds = ms.div_euclid(1000);
    let days = seconds.div_euclid(86_400);
    let of_day = seconds.rem_euclid(86_400);
    // Days to a calendar date, after Howard Hinnant's civil_from_days.
    let z = days + 719_468;
    let era = z.div_euclid(146_097);
    let day_of_era = z.rem_euclid(146_097);
    let year_of_era =
        (day_of_era - day_of_era / 1_460 + day_of_era / 36_524 - day_of_era / 146_096) / 365;
    let day_of_year = day_of_era - (365 * year_of_era + year_of_era / 4 - year_of_era / 100);
    let month_part = (5 * day_of_year + 2) / 153;
    let day = day_of_year - (153 * month_part + 2) / 5 + 1;
    let month = if month_part < 10 {
        month_part + 3
    } else {
        month_part - 9
    };
    let year = year_of_era + era * 400 + i64::from(month <= 2);
    format!(
        "{year:04}{month:02}{day:02}T{:02}{:02}{:02}Z",
        of_day / 3600,
        of_day % 3600 / 60,
        of_day % 60
    )
}

/// A count as SQLite stores it. Nothing this program counts comes near the largest it holds.
fn int(value: u64) -> i64 {
    i64::try_from(value).unwrap_or(i64::MAX)
}

/// A count read back. A negative one cannot have been written by this program.
fn count(value: i64) -> u64 {
    u64::try_from(value).unwrap_or(0)
}

#[cfg(test)]
mod tests {
    use super::utc_stamp;

    #[test]
    fn a_time_is_stamped_in_utc() {
        assert_eq!(utc_stamp(0), "19700101T000000Z");
        assert_eq!(utc_stamp(1_800_000_000_000), "20270115T080000Z");
        assert_eq!(
            utc_stamp(951_782_400_000),
            "20000229T000000Z",
            "a leap day in a century year"
        );
        assert_eq!(
            utc_stamp(1_709_251_199_999),
            "20240229T235959Z",
            "the last second of a leap day"
        );
        assert_eq!(utc_stamp(1_735_689_600_000), "20250101T000000Z");
    }
}
