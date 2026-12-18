//! The encrypted database and its migrations (`docs/ARCHITECTURE.md`, section 5, and ADR 0007).
//!
//! One SQLite file, encrypted with SQLCipher under a raw 32-byte key. Only this crate opens it.
//! Schema changes are numbered migrations that are compiled in, only go forward, and each run in
//! one transaction. The schema level is `PRAGMA user_version`.
//!
//! The artifact store, backup and export arrive at later gates.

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
pub const MIGRATIONS: &[Migration] = &[Migration {
    level: 1,
    name: "tasks",
    sql: include_str!("../migrations/0001_tasks.sql"),
}];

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
fn utc_stamp(ms: i64) -> String {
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
