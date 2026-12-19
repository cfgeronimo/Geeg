//! What backup and export need from the database (`docs/ARCHITECTURE.md`, section 5; ADR 0007,
//! points 14 to 16): a whole copy of the encrypted file, and the rows of the tables as JSON, out
//! and back in.
//!
//! No secret is in the database: the database key, the laptop's certificate key and the
//! providers' keys are DPAPI blobs in files of their own, and what the tables hold was redacted
//! before it was stored. The tables of delivery (`outbox`, `seen_messages`) are left out of an
//! export: they hold messages on their way, which a phone asks for again. The full-text index of
//! memory is not exported either; it is rebuilt from `memory` as the rows come back in.

use std::collections::BTreeMap;
use std::fs;
use std::path::Path;

use base64::Engine as _;
use base64::engine::general_purpose::STANDARD;
use rusqlite::types::{Value as Sql, ValueRef};
use serde_json::{Map, Value, json};

use crate::{Database, StorageError, io, sqlite};

/// The tables an export holds, parents before the rows that refer to them.
pub const EXPORTED_TABLES: &[&str] = &[
    "settings",
    "config_versions",
    "devices",
    "tasks",
    "task_deps",
    "attempts",
    "events",
    "audit",
    "approvals",
    "artifacts",
    "task_artifacts",
    "ledger",
    "runs",
    "run_steps",
    "tool_calls",
    "grants",
    "spawns",
    "memory",
    "memory_reads",
    "spend",
    "mcp_servers",
    "tools",
];

/// One row as an export holds it: column name to value. A blob is `{"base64": "..."}`.
pub type ExportRow = Map<String, Value>;

fn json_of(value: ValueRef<'_>) -> Value {
    match value {
        ValueRef::Null => Value::Null,
        ValueRef::Integer(number) => json!(number),
        ValueRef::Real(number) => json!(number),
        ValueRef::Text(bytes) => Value::String(String::from_utf8_lossy(bytes).into_owned()),
        ValueRef::Blob(bytes) => json!({ "base64": STANDARD.encode(bytes) }),
    }
}

fn sql_of(value: &Value) -> Result<Sql, &'static str> {
    Ok(match value {
        Value::Null => Sql::Null,
        Value::Bool(flag) => Sql::Integer(i64::from(*flag)),
        Value::Number(number) => match number.as_i64() {
            Some(integer) => Sql::Integer(integer),
            None => Sql::Real(number.as_f64().ok_or("a number out of range")?),
        },
        Value::String(text) => Sql::Text(text.clone()),
        Value::Object(fields) => {
            let encoded = fields
                .get("base64")
                .and_then(Value::as_str)
                .filter(|_| fields.len() == 1)
                .ok_or("an object where a value belongs")?;
            Sql::Blob(
                STANDARD
                    .decode(encoded)
                    .map_err(|_| "a blob that is not base64")?,
            )
        }
        Value::Array(_) => return Err("a list where a value belongs"),
    })
}

/// A column name an import may use: letters, digits and underscores, as every column here is.
fn plain_name(name: &str) -> bool {
    !name.is_empty() && name.chars().all(|c| c.is_ascii_alphanumeric() || c == '_')
}

fn refuse(reason: impl Into<String>) -> StorageError {
    StorageError::Import(reason.into())
}

impl Database {
    /// Copies the whole database, as encrypted as it is, to `dest`, and returns its size. The
    /// write-ahead log is folded into the file first. The caller holds the only connection that
    /// writes, so nothing changes between the two steps and the copy is whole.
    pub fn snapshot_to(&self, dest: &Path) -> Result<u64, StorageError> {
        let busy: i64 = self
            .conn
            .query_row("PRAGMA wal_checkpoint(TRUNCATE)", [], |row| row.get(0))
            .map_err(sqlite("fold the log into the database file"))?;
        if busy != 0 {
            return Err(StorageError::Sqlite {
                what: "fold the log into the database file",
                message: "another connection is reading; try again in a moment".to_string(),
            });
        }
        if let Some(folder) = dest.parent() {
            fs::create_dir_all(folder).map_err(io("make the folder for the copy"))?;
        }
        fs::copy(&self.path, dest).map_err(io("copy the database"))
    }

    /// How many rows each exported table holds.
    pub fn table_counts(&self) -> Result<BTreeMap<String, u64>, StorageError> {
        let mut counts = BTreeMap::new();
        for table in EXPORTED_TABLES {
            let count: i64 = self
                .conn
                .query_row(&format!("SELECT COUNT(*) FROM {table}"), [], |row| {
                    row.get(0)
                })
                .map_err(sqlite("count the rows of a table"))?;
            counts.insert((*table).to_string(), u64::try_from(count).unwrap_or(0));
        }
        Ok(counts)
    }

    /// Hands every row of every exported table to `each`, table by table in the order of
    /// [`EXPORTED_TABLES`], and each table's rows in the order they were stored.
    pub fn export_rows(
        &self,
        each: &mut dyn FnMut(&str, ExportRow) -> Result<(), StorageError>,
    ) -> Result<(), StorageError> {
        let what = "read a table for the export";
        for table in EXPORTED_TABLES {
            let mut statement = self
                .conn
                .prepare(&format!("SELECT * FROM {table}"))
                .map_err(sqlite(what))?;
            let columns: Vec<String> = statement
                .column_names()
                .map(str::to_string)
                .collect();
            let mut rows = statement.query([]).map_err(sqlite(what))?;
            while let Some(row) = rows.next().map_err(sqlite(what))? {
                let mut fields = Map::new();
                for (index, name) in columns.iter().enumerate() {
                    fields.insert(
                        name.clone(),
                        json_of(row.get_ref(index).map_err(sqlite(what))?),
                    );
                }
                each(table, fields)?;
            }
        }
        Ok(())
    }

    /// True when no exported table holds a row: a database made a moment ago.
    pub fn is_empty(&self) -> Result<bool, StorageError> {
        Ok(self.table_counts()?.values().all(|count| *count == 0))
    }

    /// Puts exported rows into this database, which must be empty, all in one write: every row
    /// goes in, or none does. Returns how many rows went into each table.
    pub fn import_rows(
        &mut self,
        rows: &mut dyn Iterator<Item = Result<(String, ExportRow), StorageError>>,
    ) -> Result<BTreeMap<String, u64>, StorageError> {
        if !self.is_empty()? {
            return Err(refuse("an export goes into an empty database only"));
        }
        self.write(|w| {
            let mut counts: BTreeMap<String, u64> = BTreeMap::new();
            for row in rows {
                let (table, fields) = row?;
                let Some(table) = EXPORTED_TABLES.iter().find(|known| **known == table) else {
                    return Err(refuse(format!(
                        "the export names a table this app does not have: {table}"
                    )));
                };
                if fields.is_empty() {
                    return Err(refuse(format!("a row of {table} is empty")));
                }
                if let Some(name) = fields.keys().find(|name| !plain_name(name)) {
                    return Err(refuse(format!(
                        "a column of {table} has a name that is not plain: {name}"
                    )));
                }
                let values: Vec<Sql> = fields
                    .values()
                    .map(sql_of)
                    .collect::<Result<_, _>>()
                    .map_err(|why| refuse(format!("a row of {table} holds {why}")))?;
                let names: Vec<&str> = fields.keys().map(String::as_str).collect();
                let marks: Vec<String> = (1..=names.len()).map(|n| format!("?{n}")).collect();
                let sql = format!(
                    "INSERT INTO {table} ({}) VALUES ({})",
                    names.join(", "),
                    marks.join(", ")
                );
                w.conn
                    .execute(&sql, rusqlite::params_from_iter(values.iter()))
                    .map_err(|error| {
                        refuse(format!("a row of {table} could not be stored: {error}"))
                    })?;
                *counts.entry((*table).to_string()).or_default() += 1;
            }
            Ok(counts)
        })
    }
}
