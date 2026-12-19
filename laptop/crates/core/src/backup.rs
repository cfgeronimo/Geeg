//! Backup and restore, export and import (`docs/ARCHITECTURE.md`, section 5; ADR 0007, points 14
//! to 16; ADR 0018).
//!
//! A backup is a whole copy of the encrypted database, the files beside it that are wrapped by
//! DPAPI or public (the database key, the laptop's certificate and its key, the providers' keys)
//! and the artifacts. Because of DPAPI it can be restored only for this Windows account on this
//! computer. A manifest lists every file with its size and SHA-256.
//!
//! An export is plain JSON Lines of every table's rows, and the artifacts. It holds no key of any
//! kind, and each row passes the redactor once more on its way out. It is portable: it is the way
//! back after the Windows profile is lost.
//!
//! Both are made in two steps. The database part is done inside the engine, so nothing changes
//! while it is copied; the artifacts are copied afterwards, outside the engine's lock, because a
//! complete artifact never changes and the copy of the database names only artifacts that were
//! complete when it was made. An artifact that is no longer on the disk is named as missing and
//! does not stop the rest.
//!
//! A restore or an import replaces what the app holds, so it is done before the engine opens:
//! the app stages it, starts again, and [`take_staged`] carries it out with the data folder's lock
//! held. Nothing is deleted. What was replaced is moved into a folder `replaced-<time>` inside the
//! data folder. The swap of files is written down first in `replacing.json`; a swap that was cut
//! off is undone at the next start, before anything opens the database.
//!
//! An import trusts nothing that would let the export's maker act: its phones must be paired
//! again, its grants are withdrawn, its MCP servers are switched off, the tools go back to their
//! defaults, and every task that had not ended is canceled, so nothing imported goes on by itself.

use std::collections::{BTreeMap, BTreeSet};
use std::fs::{self, File};
use std::io::{BufRead, BufReader, BufWriter, Read, Write};
use std::path::{Component, Path, PathBuf};
use std::time::{Duration, Instant};

use geeg_protocol::types::Millis;
use geeg_secrets::Protector;
use geeg_storage::{Database, EXPORTED_TABLES, ExportRow, MIGRATIONS, StorageError, utc_stamp};
use geeg_telemetry::Redactor;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};

use crate::engine::{Engine, Paths, lock_folder};
use crate::view::CoreError;

pub const BACKUP_FORMAT: &str = "geeg-harness-backup";
pub const EXPORT_FORMAT: &str = "geeg-harness-export";
const FORMAT_VERSION: u64 = 1;

/// The manifest of a backup.
const MANIFEST: &str = "backup.json";
/// The rows of an export.
const EXPORT_FILE: &str = "export.jsonl";
/// What waits to be done at the next start.
const STAGED_FILE: &str = "staged.json";
/// A swap of files under way. Written before the first move, removed after the last. While it is
/// there, no engine opens the data folder.
pub(crate) const JOURNAL_FILE: &str = "replacing.json";

const DATABASE_FILE: &str = "geeg-harness.db";
/// The files beside the database a backup carries. Each is wrapped by DPAPI, or public.
const KEPT_FILES: &[&str] = &[
    "geeg-harness.key",
    "geeg-harness.cert",
    "geeg-harness.tlskey",
];
/// The folder of the providers' keys, each wrapped by DPAPI.
const PROVIDERS: &str = "providers";
const ARTIFACTS: &str = "artifacts";

/// How long a start waits for the old process of a restart to let go of the data folder.
const FOLDER_WAIT: Duration = Duration::from_secs(15);

fn io(what: &'static str) -> impl Fn(std::io::Error) -> CoreError {
    move |error| {
        CoreError::Storage(StorageError::Io {
            what,
            kind: error.kind(),
        })
    }
}

fn refuse(message: impl Into<String>) -> CoreError {
    CoreError::BadRequest(message.into())
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|byte| format!("{byte:02x}")).collect()
}

fn sha256_file(path: &Path) -> Result<(String, u64), CoreError> {
    let mut file = File::open(path).map_err(io("read a file to check it"))?;
    let mut hasher = Sha256::new();
    let mut buffer = vec![0u8; 1 << 16];
    let mut total = 0u64;
    loop {
        let read = file
            .read(&mut buffer)
            .map_err(io("read a file to check it"))?;
        if read == 0 {
            break;
        }
        hasher.update(&buffer[..read]);
        total += read as u64;
    }
    Ok((hex(&hasher.finalize()), total))
}

/// A new folder inside `parent`, named by the prefix and the time, with a number added when the
/// name is taken: two backups, or two restores, in one second each get their own.
fn unique_folder(parent: &Path, prefix: &str, now: Millis) -> Result<PathBuf, CoreError> {
    fs::create_dir_all(parent).map_err(io("make the chosen folder"))?;
    let stamp = utc_stamp(now);
    for n in 1..1000 {
        let name = if n == 1 {
            format!("{prefix}-{stamp}")
        } else {
            format!("{prefix}-{stamp}-{n}")
        };
        let folder = parent.join(name);
        match fs::create_dir(&folder) {
            Ok(()) => return Ok(folder),
            Err(error) if error.kind() == std::io::ErrorKind::AlreadyExists => continue,
            Err(error) => return Err(io("make the folder")(error)),
        }
    }
    Err(refuse(
        "Too many folders of that name already; choose another folder.",
    ))
}

/// A new folder inside the folder the owner chose, for one backup or export.
fn new_folder(parent: &Path, prefix: &str, now: Millis) -> Result<PathBuf, CoreError> {
    if !parent.is_absolute() {
        return Err(refuse("Choose a whole folder path, such as D:\\Backups."));
    }
    unique_folder(parent, prefix, now)
}

/// A provider's key file name: lower-case letters, digits, `_` and `-`, then `.key`. Nothing else
/// is copied from or into `providers`, so no device name such as `COM1` is ever opened.
fn plain_provider_file(name: &str) -> bool {
    name.strip_suffix(".key").is_some_and(|stem| {
        !stem.is_empty()
            && stem
                .bytes()
                .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'_' || b == b'-')
    })
}

/// A path inside a backup, as the manifest names it: relative, with plain parts only, and one of
/// the files a backup holds: the database, a kept file, a provider's key or an artifact.
fn plain_relative(text: &str) -> Option<PathBuf> {
    let path = PathBuf::from(text);
    let plain = !text.is_empty()
        && !text.contains(':')
        && !text.contains('\\')
        && path
            .components()
            .all(|part| matches!(part, Component::Normal(_)));
    let parts: Vec<&str> = text.split('/').collect();
    let known = match parts.as_slice() {
        [name] => *name == DATABASE_FILE || KEPT_FILES.contains(name),
        [folder, name] if *folder == PROVIDERS => plain_provider_file(name),
        [folder, name] if *folder == ARTIFACTS => is_sha(name),
        _ => false,
    };
    (plain && known).then_some(path)
}

fn is_sha(text: &str) -> bool {
    text.len() == 64
        && text
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

/// One file of a backup.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct BackupFile {
    /// Relative to the backup's folder, with `/` between parts.
    pub path: String,
    pub bytes: u64,
    pub sha256: String,
}

/// What a backup or an export made.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct Made {
    /// `backup` or `export`.
    pub kind: String,
    pub folder: String,
    pub made_at: Millis,
    pub files: u64,
    pub bytes: u64,
    /// The rows of an export. Zero for a backup.
    pub rows: u64,
    pub artifacts: u64,
    /// Artifacts the database names that were not on the disk, and are not in the copy.
    pub missing_artifacts: Vec<String>,
}

/// A backup or export whose database part is done. [`Copying::finish`] copies the artifacts and
/// writes the manifest, outside the engine.
#[derive(Debug)]
pub struct Copying {
    kind: &'static str,
    folder: PathBuf,
    made_at: Millis,
    schema_version: u32,
    /// The files written so far.
    files: Vec<BackupFile>,
    /// Each artifact to copy: its name and where it is now.
    artifacts: Vec<(String, PathBuf)>,
    /// Artifacts named by the database and not found.
    missing: Vec<String>,
    rows: u64,
}

impl Copying {
    /// Copies the artifacts and writes the manifest. A file that fails leaves the folder as it
    /// is, without a manifest, so it can never be taken for a whole backup. An artifact that
    /// vanished since the database part was done is named as missing.
    pub fn finish(mut self) -> Result<Made, CoreError> {
        let into = self.folder.join(ARTIFACTS);
        fs::create_dir_all(&into).map_err(io("make the folder for artifacts"))?;
        let mut copied = 0u64;
        for (sha, from) in &self.artifacts {
            let to = into.join(sha);
            if let Err(error) = fs::copy(from, &to) {
                if error.kind() == std::io::ErrorKind::NotFound {
                    self.missing.push(sha.clone());
                    continue;
                }
                return Err(io("copy an artifact")(error));
            }
            let (hash, bytes) = sha256_file(&to)?;
            if &hash != sha {
                // Damaged on the disk: it is left out and named, like one that is gone.
                let _ = fs::remove_file(&to);
                self.missing.push(sha.clone());
                continue;
            }
            copied += 1;
            self.files.push(BackupFile {
                path: format!("{ARTIFACTS}/{sha}"),
                bytes,
                sha256: hash,
            });
        }
        self.missing.sort();
        self.missing.dedup();
        if self.kind == "backup" {
            let manifest = json!({
                "format": BACKUP_FORMAT,
                "version": FORMAT_VERSION,
                "made_at": self.made_at,
                "schema_version": self.schema_version,
                "files": self.files,
                "missing_artifacts": self.missing,
            });
            let text = serde_json::to_string_pretty(&manifest)
                .map_err(|_| CoreError::Corrupt("the manifest".to_string()))?;
            write_synced(&self.folder.join(MANIFEST), text.as_bytes())?;
        } else if !self.missing.is_empty() {
            // The export's header named every artifact as present; those that went missing on
            // the way are written beside it, and the import reads both.
            let text = serde_json::to_string_pretty(&json!({ "missing_artifacts": self.missing }))
                .map_err(|_| CoreError::Corrupt("the list of missing artifacts".to_string()))?;
            write_synced(&self.folder.join("missing.json"), text.as_bytes())?;
        }
        Ok(Made {
            kind: self.kind.to_string(),
            folder: self.folder.display().to_string(),
            made_at: self.made_at,
            files: self.files.len() as u64,
            bytes: self.files.iter().map(|file| file.bytes).sum(),
            rows: self.rows,
            artifacts: copied,
            missing_artifacts: self.missing,
        })
    }
}

fn write_synced(path: &Path, bytes: &[u8]) -> Result<(), CoreError> {
    let mut file = File::create(path).map_err(io("write a file"))?;
    file.write_all(bytes).map_err(io("write a file"))?;
    file.sync_all().map_err(io("write a file"))
}

/// A value of a row, redacted once more on its way into an export. Text that holds JSON, as the
/// tasks' runtime or a run's checkpoint does, is redacted as JSON, so a cut can never break it.
fn redact_value(redactor: &Redactor, value: Value) -> Value {
    if let Value::String(text) = &value {
        if redactor.is_clean(text) {
            return value;
        }
        let trimmed = text.trim_start();
        if (trimmed.starts_with('{') || trimmed.starts_with('['))
            && let Ok(mut parsed) = serde_json::from_str::<Value>(text)
        {
            redactor.redact_json(&mut parsed);
            return Value::String(parsed.to_string());
        }
    }
    let mut value = value;
    redactor.redact_json(&mut value);
    value
}

fn redact_row(redactor: &Redactor, row: ExportRow) -> ExportRow {
    row.into_iter()
        .map(|(name, value)| (name, redact_value(redactor, value)))
        .collect()
}

impl Engine {
    /// Starts a backup into a new folder inside `parent`: the database, as encrypted as it is,
    /// and the wrapped keys and the certificate beside it. Finish it with [`Copying::finish`].
    pub fn begin_backup(&mut self, now: Millis, parent: &Path) -> Result<Copying, CoreError> {
        self.check_running()?;
        let folder = new_folder(parent, "geeg-harness-backup", now)?;
        // Noted first, so the copy holds its own audit row and a restore shows when it was made.
        self.record(
            now,
            "owner",
            "data.backup",
            None,
            json!({ "folder": folder.display().to_string() }),
        )?;
        let mut files = Vec::new();
        let database = folder.join(DATABASE_FILE);
        self.db.snapshot_to(&database)?;
        let (sha256, bytes) = sha256_file(&database)?;
        files.push(BackupFile {
            path: DATABASE_FILE.to_string(),
            bytes,
            sha256,
        });
        for name in KEPT_FILES {
            let from = self.data_dir.join(name);
            if from.is_file() {
                fs::copy(&from, folder.join(name)).map_err(io("copy a key file"))?;
                let (sha256, bytes) = sha256_file(&folder.join(name))?;
                files.push(BackupFile {
                    path: (*name).to_string(),
                    bytes,
                    sha256,
                });
            }
        }
        let providers = self.data_dir.join(PROVIDERS);
        if providers.is_dir() {
            fs::create_dir_all(folder.join(PROVIDERS)).map_err(io("make a folder"))?;
            let mut names: Vec<String> = fs::read_dir(&providers)
                .map_err(io("list the providers' keys"))?
                .filter_map(Result::ok)
                .map(|entry| entry.file_name().to_string_lossy().into_owned())
                .filter(|name| plain_provider_file(name))
                .filter(|name| providers.join(name).is_file())
                .collect();
            names.sort();
            for name in names {
                let to = folder.join(PROVIDERS).join(&name);
                fs::copy(providers.join(&name), &to).map_err(io("copy a provider's key"))?;
                let (sha256, bytes) = sha256_file(&to)?;
                files.push(BackupFile {
                    path: format!("{PROVIDERS}/{name}"),
                    bytes,
                    sha256,
                });
            }
        }
        let (artifacts, missing) = self.complete_artifacts()?;
        Ok(Copying {
            kind: "backup",
            folder,
            made_at: now,
            schema_version: self.db.schema_version()?,
            files,
            artifacts,
            missing,
            rows: 0,
        })
    }

    /// Starts an export into a new folder inside `parent`: every exported table's rows as JSON
    /// Lines, each row redacted once more. Finish it with [`Copying::finish`].
    pub fn begin_export(&mut self, now: Millis, parent: &Path) -> Result<Copying, CoreError> {
        self.check_running()?;
        let folder = new_folder(parent, "geeg-harness-export", now)?;
        let schema_version = self.db.schema_version()?;
        let (artifacts, missing) = self.complete_artifacts()?;
        // Noted before the rows are read, so the export holds its own audit row. Nothing else
        // writes until this returns, so the counts are the rows that follow.
        self.record(
            now,
            "owner",
            "data.export",
            None,
            json!({ "folder": folder.display().to_string(), "artifacts": artifacts.len(), "missing_artifacts": missing.len() }),
        )?;
        let counts = self.db.table_counts()?;
        let path = folder.join(EXPORT_FILE);
        let mut out = BufWriter::new(File::create(&path).map_err(io("write the export"))?);
        let header = json!({
            "format": EXPORT_FORMAT,
            "version": FORMAT_VERSION,
            "made_at": now,
            "schema_version": schema_version,
            "tables": counts,
            "artifacts": artifacts.iter().map(|(sha, _)| sha).collect::<Vec<_>>(),
            "missing_artifacts": missing,
        });
        writeln!(out, "{header}").map_err(io("write the export"))?;
        let redactor = self.redactor.clone();
        let mut rows = 0u64;
        self.db.export_rows(&mut |table, row| {
            let line = json!({ "table": table, "row": redact_row(&redactor, row) });
            writeln!(out, "{line}").map_err(|error| StorageError::Io {
                what: "write the export",
                kind: error.kind(),
            })?;
            rows += 1;
            Ok(())
        })?;
        let file = out
            .into_inner()
            .map_err(|error| io("write the export")(error.into_error()))?;
        file.sync_all().map_err(io("write the export"))?;
        drop(file);
        let (sha256, bytes) = sha256_file(&path)?;
        Ok(Copying {
            kind: "export",
            folder,
            made_at: now,
            schema_version,
            files: vec![BackupFile {
                path: EXPORT_FILE.to_string(),
                bytes,
                sha256,
            }],
            artifacts,
            missing,
            rows,
        })
    }

    /// Every artifact the database names: those on the disk, with where their file is, and the
    /// names of those that are not.
    fn complete_artifacts(&self) -> Result<Artifacts, CoreError> {
        let mut found = Vec::new();
        let mut missing = Vec::new();
        for sha in self.db.artifact_names()? {
            match self.artifacts.complete_file(&sha) {
                Some(path) => found.push((sha, path)),
                None => missing.push(sha),
            }
        }
        Ok((found, missing))
    }
}

/// The artifacts on the disk, each with its name and file, and the names of those that are not.
type Artifacts = (Vec<(String, PathBuf)>, Vec<String>);

/// What a backup holds, after its manifest and every file were checked.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct BackupInfo {
    pub folder: String,
    pub made_at: Millis,
    pub schema_version: u32,
    pub files: u64,
    pub bytes: u64,
    pub artifacts: u64,
    /// Artifacts that were not on the disk when the backup was made.
    pub missing_artifacts: u64,
}

#[derive(Deserialize)]
struct Manifest {
    format: String,
    version: u64,
    made_at: Millis,
    schema_version: u32,
    files: Vec<BackupFile>,
    #[serde(default)]
    missing_artifacts: Vec<String>,
}

/// A backup that passed every check, with the manifest that was checked and its SHA-256.
struct CheckedBackup {
    info: BackupInfo,
    manifest: Manifest,
    manifest_sha256: String,
}

fn known_schema() -> u32 {
    MIGRATIONS.last().map_or(0, |migration| migration.level)
}

/// Reads and checks a backup: the manifest, a schema this app knows, a key this Windows account
/// can unwrap (checked first, so another account's backup is refused at once), and every file's
/// size and SHA-256.
fn checked_backup(folder: &Path, protector: &dyn Protector) -> Result<CheckedBackup, CoreError> {
    let bytes = fs::read(folder.join(MANIFEST)).map_err(|_| {
        refuse("That folder is not a backup of Geeg Harness: it has no backup.json.")
    })?;
    let manifest_sha256 = hex(&Sha256::digest(&bytes));
    let manifest: Manifest = serde_json::from_slice(&bytes)
        .map_err(|_| refuse("The backup's manifest cannot be read."))?;
    if manifest.format != BACKUP_FORMAT || manifest.version != FORMAT_VERSION {
        return Err(refuse(
            "That folder holds another kind of backup, or a newer one.",
        ));
    }
    if manifest.schema_version > known_schema() {
        return Err(refuse(
            "This backup was made by a newer version of the app.",
        ));
    }
    let mut seen = BTreeSet::new();
    for file in &manifest.files {
        if plain_relative(&file.path).is_none() {
            return Err(refuse(
                "The backup's manifest names a file outside the backup.",
            ));
        }
        if !seen.insert(file.path.to_ascii_lowercase()) {
            return Err(refuse("The backup's manifest names a file twice."));
        }
    }
    if !seen.contains(DATABASE_FILE) || !seen.contains(KEPT_FILES[0]) {
        return Err(refuse(
            "The backup lacks its database or the database's key.",
        ));
    }
    let blob = fs::read(folder.join(KEPT_FILES[0])).map_err(io("read the backup's key"))?;
    let key = protector.unprotect(&blob).map_err(|_| {
        refuse("This backup was made under another Windows account or on another computer, so it cannot be restored here. Import an export instead.")
    })?;
    drop(key);
    for file in &manifest.files {
        let path = plain_relative(&file.path).unwrap_or_default();
        let (sha256, bytes) = sha256_file(&folder.join(&path))
            .map_err(|_| refuse(format!("The backup is missing {}.", file.path)))?;
        if sha256 != file.sha256 || bytes != file.bytes {
            return Err(refuse(format!(
                "{} in the backup was changed or damaged.",
                file.path
            )));
        }
    }
    let artifacts = manifest
        .files
        .iter()
        .filter(|file| file.path.starts_with(&format!("{ARTIFACTS}/")))
        .count() as u64;
    let info = BackupInfo {
        folder: folder.display().to_string(),
        made_at: manifest.made_at,
        schema_version: manifest.schema_version,
        files: manifest.files.len() as u64,
        bytes: manifest.files.iter().map(|file| file.bytes).sum(),
        artifacts,
        missing_artifacts: manifest.missing_artifacts.len() as u64,
    };
    Ok(CheckedBackup {
        info,
        manifest,
        manifest_sha256,
    })
}

/// Checks a backup: its manifest, every file's size and SHA-256, a schema this app knows, and
/// that this Windows account can unwrap its database key. Nothing is changed.
pub fn check_backup(folder: &Path, protector: &dyn Protector) -> Result<BackupInfo, CoreError> {
    checked_backup(folder, protector).map(|checked| checked.info)
}

/// What an export holds, after every line and artifact was checked.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct ExportInfo {
    pub folder: String,
    pub made_at: Millis,
    pub schema_version: u32,
    pub rows: u64,
    pub tables: BTreeMap<String, u64>,
    pub artifacts: u64,
    /// Artifacts its rows name whose files were not on the disk when it was made.
    pub missing_artifacts: u64,
}

struct ExportHeader {
    made_at: Millis,
    schema_version: u32,
    tables: BTreeMap<String, u64>,
    artifacts: Vec<String>,
    missing: Vec<String>,
}

fn sha_list(value: &Value) -> Option<Vec<String>> {
    let list: Vec<String> = serde_json::from_value(value.clone()).ok()?;
    list.iter().all(|sha| is_sha(sha)).then_some(list)
}

fn read_header(line: &str) -> Result<ExportHeader, CoreError> {
    let bad = || refuse("That folder is not an export of Geeg Harness.");
    let header: Value = serde_json::from_str(line).map_err(|_| bad())?;
    if header["format"] != EXPORT_FORMAT {
        return Err(bad());
    }
    if header["version"].as_u64() != Some(FORMAT_VERSION) {
        return Err(refuse(
            "That export was made by a newer version of the app.",
        ));
    }
    let schema_version = header["schema_version"]
        .as_u64()
        .and_then(|level| u32::try_from(level).ok())
        .ok_or_else(bad)?;
    if schema_version > known_schema() {
        return Err(refuse(
            "That export was made by a newer version of the app.",
        ));
    }
    let tables: BTreeMap<String, u64> =
        serde_json::from_value(header["tables"].clone()).map_err(|_| bad())?;
    let artifacts = sha_list(&header["artifacts"]).ok_or_else(bad)?;
    let missing = if header["missing_artifacts"].is_null() {
        Vec::new()
    } else {
        sha_list(&header["missing_artifacts"]).ok_or_else(bad)?
    };
    Ok(ExportHeader {
        made_at: header["made_at"].as_i64().unwrap_or(0),
        schema_version,
        tables,
        artifacts,
        missing,
    })
}

/// The artifacts of an export that went missing while its files were copied.
fn missing_beside(folder: &Path) -> Result<Vec<String>, CoreError> {
    let Ok(text) = fs::read_to_string(folder.join("missing.json")) else {
        return Ok(Vec::new());
    };
    let value: Value = serde_json::from_str(&text)
        .map_err(|_| refuse("The export's list of missing artifacts cannot be read."))?;
    sha_list(&value["missing_artifacts"])
        .ok_or_else(|| refuse("The export's list of missing artifacts cannot be read."))
}

/// One row line of an export.
fn read_row(line: &str) -> Result<(String, ExportRow), StorageError> {
    let bad = || StorageError::Import("a line of the export cannot be read".to_string());
    let mut value: Value = serde_json::from_str(line).map_err(|_| bad())?;
    let table = value["table"].as_str().ok_or_else(bad)?.to_string();
    match value["row"].take() {
        Value::Object(row) => Ok((table, row)),
        _ => Err(bad()),
    }
}

/// An export whose every line and present artifact was checked, with the artifacts to copy.
struct CheckedExport {
    info: ExportInfo,
    present: Vec<String>,
    export_sha256: String,
}

fn checked_export(folder: &Path) -> Result<CheckedExport, CoreError> {
    let export_path = folder.join(EXPORT_FILE);
    let file = File::open(&export_path).map_err(|_| {
        refuse("That folder is not an export of Geeg Harness: it has no export.jsonl.")
    })?;
    let mut lines = BufReader::new(file).lines();
    let first = lines
        .next()
        .ok_or_else(|| refuse("The export is empty."))?
        .map_err(io("read the export"))?;
    let header = read_header(&first)?;
    let mut counted: BTreeMap<String, u64> = BTreeMap::new();
    let mut named_artifacts = Vec::new();
    for line in lines {
        let line = line.map_err(io("read the export"))?;
        let (table, row) =
            read_row(&line).map_err(|_| refuse("A line of the export cannot be read."))?;
        if !EXPORTED_TABLES.contains(&table.as_str()) {
            return Err(refuse(format!(
                "The export names a table this app does not have: {table}."
            )));
        }
        if table == "artifacts"
            && let Some(sha) = row.get("sha256").and_then(Value::as_str)
        {
            named_artifacts.push(sha.to_string());
        }
        *counted.entry(table).or_default() += 1;
    }
    let declared: BTreeMap<String, u64> = header
        .tables
        .iter()
        .filter(|(_, n)| **n > 0)
        .map(|(t, n)| (t.clone(), *n))
        .collect();
    if counted != declared {
        return Err(refuse(
            "The export is incomplete: its rows do not match its header.",
        ));
    }
    let went_missing = missing_beside(folder)?;
    let missing: BTreeSet<String> = header
        .missing
        .iter()
        .chain(went_missing.iter())
        .cloned()
        .collect();
    let present: Vec<String> = header
        .artifacts
        .iter()
        .filter(|sha| !missing.contains(*sha))
        .cloned()
        .collect();
    named_artifacts.sort();
    let mut listed: Vec<String> = header
        .artifacts
        .iter()
        .chain(header.missing.iter())
        .cloned()
        .collect();
    listed.sort();
    listed.dedup();
    if named_artifacts != listed {
        return Err(refuse("The export's artifacts do not match its rows."));
    }
    for sha in &present {
        let (hash, _) = sha256_file(&folder.join(ARTIFACTS).join(sha))
            .map_err(|_| refuse(format!("The export is missing artifact {sha}.")))?;
        if &hash != sha {
            return Err(refuse(format!(
                "Artifact {sha} in the export was changed or damaged."
            )));
        }
    }
    let (export_sha256, _) = sha256_file(&export_path)?;
    Ok(CheckedExport {
        info: ExportInfo {
            folder: folder.display().to_string(),
            made_at: header.made_at,
            schema_version: header.schema_version,
            rows: counted.values().sum(),
            tables: counted,
            artifacts: present.len() as u64,
            missing_artifacts: missing.len() as u64,
        },
        present,
        export_sha256,
    })
}

/// Checks an export: its header, that every line reads and the counts agree, and that every
/// artifact it holds is there with the right SHA-256. Nothing is changed.
pub fn check_export(folder: &Path) -> Result<ExportInfo, CoreError> {
    checked_export(folder).map(|checked| checked.info)
}

/// What a restore or an import replaced, and where the replaced files are now.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct Replaced {
    /// `restore` or `import`.
    pub kind: String,
    /// The backup or export that was read.
    pub from: String,
    /// The folder inside the data folder that holds what was there before.
    pub moved_aside_to: String,
    /// What an import took away from the rows it brought in, in words. Empty for a restore.
    pub distrusted: Vec<String>,
}

/// The swap of files under way, as written down before the first move.
#[derive(Debug, Serialize, Deserialize)]
struct Journal {
    kind: String,
    from: String,
    staging: PathBuf,
    aside: PathBuf,
    /// The names in the data folder that are moved aside.
    moving_out: Vec<String>,
    /// The names in the staging folder that are moved in.
    moving_in: Vec<String>,
}

/// Swaps the staged copy in: what is there now goes to `aside`, what is staged takes its place.
/// The journal written first lets [`undo_swap`] put things back if this is cut off.
fn swap(data_dir: &Path, journal: &Journal) -> Result<(), CoreError> {
    let text = serde_json::to_string(journal)
        .map_err(|_| CoreError::Corrupt("the journal of a swap".to_string()))?;
    write_synced(&data_dir.join(JOURNAL_FILE), text.as_bytes())?;
    let moved = (|| -> Result<(), CoreError> {
        for name in &journal.moving_out {
            let from = data_dir.join(name);
            if from.exists() {
                fs::rename(&from, journal.aside.join(name))
                    .map_err(io("move the current data aside"))?;
            }
        }
        for name in &journal.moving_in {
            fs::rename(journal.staging.join(name), data_dir.join(name))
                .map_err(io("move the restored data in"))?;
        }
        Ok(())
    })();
    match moved {
        Ok(()) => {
            let _ = fs::remove_dir(&journal.staging);
            fs::remove_file(data_dir.join(JOURNAL_FILE)).map_err(io("finish the swap"))?;
            Ok(())
        }
        Err(error) => match undo_swap(data_dir, journal) {
            Ok(()) => Err(error),
            Err(_) => Err(refuse(format!(
                "The data could not be swapped, nor put back: what was there is in {}, and the copy that was going in is in {}.",
                journal.aside.display(),
                journal.staging.display()
            ))),
        },
    }
}

/// Puts back what a swap had moved: the new names go back to the staging folder, then the old
/// ones come back from `aside`. Nothing is deleted.
fn undo_swap(data_dir: &Path, journal: &Journal) -> Result<(), CoreError> {
    fs::create_dir_all(&journal.staging).map_err(io("make the staging folder"))?;
    let mut all_back = true;
    for name in &journal.moving_in {
        let here = data_dir.join(name);
        let staged = journal.staging.join(name);
        if here.exists() && !staged.exists() && fs::rename(&here, &staged).is_err() {
            all_back = false;
        }
    }
    for name in &journal.moving_out {
        let aside = journal.aside.join(name);
        let here = data_dir.join(name);
        if aside.exists() && !here.exists() && fs::rename(&aside, &here).is_err() {
            all_back = false;
        }
    }
    if !all_back {
        return Err(refuse("Some files could not be put back."));
    }
    fs::remove_file(data_dir.join(JOURNAL_FILE)).map_err(io("finish putting back"))
}

/// Undoes a swap that was cut off, if there is one. Done at a start before anything opens the
/// database, with the data folder's lock held.
fn recover_swap(data_dir: &Path) -> Option<Result<String, CoreError>> {
    let text = fs::read_to_string(data_dir.join(JOURNAL_FILE)).ok()?;
    let journal: Journal = match serde_json::from_str(&text) {
        Ok(journal) => journal,
        Err(_) => {
            return Some(Err(refuse(format!(
                "A {JOURNAL_FILE} in the data folder cannot be read; nothing was changed."
            ))));
        }
    };
    Some(match undo_swap(data_dir, &journal) {
        Ok(()) => Ok(format!(
            "A {} of {} was cut off before it finished, and has been undone: the app holds what it held before. The copy that was going in is in {}.",
            journal.kind,
            journal.from,
            journal.staging.display()
        )),
        Err(_) => Err(refuse(format!(
            "A {} of {} was cut off before it finished, and could not be undone: what was there is in {}, and the copy that was going in is in {}. The app opens its data folder again once {JOURNAL_FILE} is gone.",
            journal.kind,
            journal.from,
            journal.aside.display(),
            journal.staging.display()
        ))),
    })
}

/// The names in the data folder that hold the database itself.
fn database_names() -> Vec<String> {
    vec![
        DATABASE_FILE.to_string(),
        format!("{DATABASE_FILE}-wal"),
        format!("{DATABASE_FILE}-shm"),
    ]
}

/// Copies a file into the staging folder and makes sure the copy can be written: a backup kept on
/// read-only media gives read-only copies.
fn stage_copy(from: &Path, to: &Path) -> Result<(), CoreError> {
    if let Some(parent) = to.parent() {
        fs::create_dir_all(parent).map_err(io("make the staging folder"))?;
    }
    fs::copy(from, to).map_err(io("copy the backup"))?;
    let mut permissions = fs::metadata(to)
        .map_err(io("copy the backup"))?
        .permissions();
    if permissions.readonly() {
        #[allow(clippy::permissions_set_readonly_false)]
        permissions.set_readonly(false);
        fs::set_permissions(to, permissions).map_err(io("copy the backup"))?;
    }
    Ok(())
}

/// The names a folder holds, at its top.
fn names_in(folder: &Path) -> Result<Vec<String>, CoreError> {
    let mut names: Vec<String> = fs::read_dir(folder)
        .map_err(io("read the staged data"))?
        .filter_map(Result::ok)
        .map(|entry| entry.file_name().to_string_lossy().into_owned())
        .collect();
    names.sort();
    Ok(names)
}

/// Restores a checked backup. The caller holds the data folder's lock.
fn restore_locked(
    data_dir: &Path,
    folder: &Path,
    checked: &CheckedBackup,
    now: Millis,
) -> Result<Replaced, CoreError> {
    let staging = unique_folder(data_dir, "restoring", now)?;
    let staged = (|| -> Result<(), CoreError> {
        for file in &checked.manifest.files {
            let relative = plain_relative(&file.path).unwrap_or_default();
            // Artifacts live in the store's folder of complete files.
            let target = match relative.strip_prefix(ARTIFACTS) {
                Ok(rest) => staging.join(ARTIFACTS).join("complete").join(rest),
                Err(_) => staging.join(&relative),
            };
            stage_copy(&folder.join(&relative), &target)?;
            let (sha256, _) = sha256_file(&target)?;
            if sha256 != file.sha256 {
                return Err(refuse(format!(
                    "{} in the backup changed while it was copied.",
                    file.path
                )));
            }
        }
        Ok(())
    })();
    if let Err(error) = staged {
        // The half-made copy is the app's own, and goes.
        let _ = fs::remove_dir_all(&staging);
        return Err(error);
    }
    let aside = match unique_folder(data_dir, "replaced", now) {
        Ok(aside) => aside,
        Err(error) => {
            let _ = fs::remove_dir_all(&staging);
            return Err(error);
        }
    };
    let mut moving_out = database_names();
    moving_out.extend(KEPT_FILES.iter().map(|name| (*name).to_string()));
    moving_out.push(PROVIDERS.to_string());
    moving_out.push(ARTIFACTS.to_string());
    let journal = Journal {
        kind: "restore".to_string(),
        from: folder.display().to_string(),
        moving_in: names_in(&staging)?,
        staging,
        aside: aside.clone(),
        moving_out,
    };
    swap(data_dir, &journal)?;
    Ok(Replaced {
        kind: "restore".to_string(),
        from: folder.display().to_string(),
        moved_aside_to: aside.display().to_string(),
        distrusted: Vec::new(),
    })
}

/// Holds the data folder's lock, waiting a little for an old process to let go of it.
fn hold_folder(data_dir: &Path, within: Duration) -> Result<File, CoreError> {
    let started = Instant::now();
    loop {
        match lock_folder(&Paths::in_dir(data_dir).lock_file) {
            Ok(lock) => return Ok(lock),
            Err(CoreError::AlreadyRunning) if started.elapsed() < within => {
                std::thread::sleep(Duration::from_millis(200));
            }
            Err(error) => return Err(error),
        }
    }
}

/// Puts a backup in place of the data folder's contents. No engine may hold the folder. What
/// was there is moved aside, not deleted.
pub fn restore_backup(
    data_dir: &Path,
    folder: &Path,
    protector: &dyn Protector,
    now: Millis,
) -> Result<Replaced, CoreError> {
    let checked = checked_backup(folder, protector)?;
    let _lock = lock_folder(&Paths::in_dir(data_dir).lock_file)?;
    restore_locked(data_dir, folder, &checked, now)
}

/// Imports a checked export. The caller holds the data folder's lock.
fn import_locked(
    data_dir: &Path,
    folder: &Path,
    checked: &CheckedExport,
    protector: &dyn Protector,
    now: Millis,
) -> Result<Replaced, CoreError> {
    let staging = unique_folder(data_dir, "importing", now)?;
    let built = (|| -> Result<Vec<String>, CoreError> {
        let key = geeg_secrets::load_or_create_key(&staging.join(KEPT_FILES[0]), protector)?;
        let mut db = Database::open(&staging.join(DATABASE_FILE), key.expose(), now)?;
        drop(key);
        let file = File::open(folder.join(EXPORT_FILE)).map_err(io("read the export"))?;
        let mut lines = BufReader::new(file).lines().skip(1).map(|line| {
            line.map_err(|error| StorageError::Io {
                what: "read the export",
                kind: error.kind(),
            })
            .and_then(|line| read_row(&line))
        });
        let counts = db.import_rows(&mut lines)?;
        if counts != checked.info.tables {
            return Err(refuse("The export changed while it was read."));
        }
        // What would let the export's maker act is not trusted.
        let distrusted = db.distrust_imported(now)?;
        db.checkpoint()?;
        drop(db);
        let into = staging.join(ARTIFACTS).join("complete");
        fs::create_dir_all(&into).map_err(io("make the folder for artifacts"))?;
        for sha in &checked.present {
            let to = into.join(sha);
            stage_copy(&folder.join(ARTIFACTS).join(sha), &to)?;
            if &sha256_file(&to)?.0 != sha {
                return Err(refuse(format!(
                    "Artifact {sha} changed while it was copied."
                )));
            }
        }
        let mut notes = Vec::new();
        if distrusted.unfinished_tasks > 0 {
            notes.push(format!(
                "{} unfinished task(s) were canceled",
                distrusted.unfinished_tasks
            ));
        }
        if distrusted.devices > 0 {
            notes.push(format!(
                "{} phone(s) must be paired again",
                distrusted.devices
            ));
        }
        if distrusted.grants > 0 {
            notes.push(format!("{} grant(s) were withdrawn", distrusted.grants));
        }
        if distrusted.mcp_servers > 0 {
            notes.push(format!(
                "{} MCP server(s) were switched off",
                distrusted.mcp_servers
            ));
        }
        if distrusted.tool_settings > 0 {
            notes.push("the tools went back to their default classes".to_string());
        }
        Ok(notes)
    })();
    let notes = match built {
        Ok(notes) => notes,
        Err(error) => {
            let _ = fs::remove_dir_all(&staging);
            return Err(error);
        }
    };
    let aside = match unique_folder(data_dir, "replaced", now) {
        Ok(aside) => aside,
        Err(error) => {
            let _ = fs::remove_dir_all(&staging);
            return Err(error);
        }
    };
    let mut moving_out = database_names();
    moving_out.push(KEPT_FILES[0].to_string());
    moving_out.push(ARTIFACTS.to_string());
    let journal = Journal {
        kind: "import".to_string(),
        from: folder.display().to_string(),
        moving_in: names_in(&staging)?,
        staging,
        aside: aside.clone(),
        moving_out,
    };
    swap(data_dir, &journal)?;
    Ok(Replaced {
        kind: "import".to_string(),
        from: folder.display().to_string(),
        moved_aside_to: aside.display().to_string(),
        distrusted: notes,
    })
}

/// Makes a new database from an export, with a new key, in place of the data folder's database
/// and artifacts. No engine may hold the folder. The laptop's certificate and the providers' keys
/// stay as they are: an export carries none. What was there is moved aside, not deleted.
pub fn import_export(
    data_dir: &Path,
    folder: &Path,
    protector: &dyn Protector,
    now: Millis,
) -> Result<Replaced, CoreError> {
    let checked = checked_export(folder)?;
    let _lock = lock_folder(&Paths::in_dir(data_dir).lock_file)?;
    import_locked(data_dir, folder, &checked, protector, now)
}

/// Waits until no engine holds the data folder, for at most `within`. A restarting app starts
/// its new process before the old one has quite gone; the old one lets go when it exits.
pub fn wait_for_folder(data_dir: &Path, within: Duration) -> bool {
    hold_folder(data_dir, within).is_ok()
}

/// A restore or an import that waits for the next start, with the SHA-256 of what was checked:
/// a backup or export changed since is not carried out.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum Staged {
    Restore {
        folder: PathBuf,
        #[serde(default)]
        checked: Option<String>,
    },
    Import {
        folder: PathBuf,
        #[serde(default)]
        checked: Option<String>,
    },
}

/// Whether a restore or an import waits for this start, or one was cut off.
pub fn has_staged(data_dir: &Path) -> bool {
    data_dir.join(STAGED_FILE).is_file() || data_dir.join(JOURNAL_FILE).is_file()
}

/// Checks a backup or export now, and leaves it to be carried out at the next start.
pub fn stage(data_dir: &Path, staged: &Staged, protector: &dyn Protector) -> Result<(), CoreError> {
    let pinned = match staged {
        Staged::Restore { folder, .. } => Staged::Restore {
            folder: folder.clone(),
            checked: Some(checked_backup(folder, protector)?.manifest_sha256),
        },
        Staged::Import { folder, .. } => Staged::Import {
            folder: folder.clone(),
            checked: Some(checked_export(folder)?.export_sha256),
        },
    };
    let text = serde_json::to_string(&pinned)
        .map_err(|_| CoreError::Corrupt("the staged step".to_string()))?;
    fs::create_dir_all(data_dir).map_err(io("make the data folder"))?;
    write_synced(&data_dir.join(STAGED_FILE), text.as_bytes())
}

/// Carries out what [`stage`] left, if anything, once it holds the data folder's lock: an old
/// process of a restart may still hold it for a moment. A swap that was cut off is undone first.
/// The note is removed before the step starts, so a step that fails is reported once and not
/// tried at every start; while the folder cannot be had, the note stays for the next start.
pub fn take_staged(
    data_dir: &Path,
    protector: &dyn Protector,
    now: Millis,
) -> Option<Result<Replaced, CoreError>> {
    if !has_staged(data_dir) {
        return None;
    }
    let _lock = match hold_folder(data_dir, FOLDER_WAIT) {
        Ok(lock) => lock,
        Err(_) => {
            return Some(Err(refuse(
                "Another copy of the app holds the data folder, so the restore or import waits for the next start.",
            )));
        }
    };
    if let Some(recovered) = recover_swap(data_dir) {
        // A cut-off swap is reported as a step that did not happen; what was staged after it
        // is left for the next start.
        return Some(Err(match recovered {
            Ok(message) => refuse(message),
            Err(error) => error,
        }));
    }
    let path = data_dir.join(STAGED_FILE);
    let text = fs::read_to_string(&path).ok()?;
    if let Err(error) = fs::remove_file(&path) {
        return Some(Err(io("remove the staged step")(error)));
    }
    let staged: Staged = match serde_json::from_str(&text) {
        Ok(staged) => staged,
        Err(_) => {
            return Some(Err(refuse(
                "The staged restore or import could not be read.",
            )));
        }
    };
    let changed =
        || refuse("The backup or export changed after it was checked, so it was not used.");
    Some(match staged {
        Staged::Restore { folder, checked } => {
            checked_backup(&folder, protector).and_then(|now_checked| {
                if checked.is_some_and(|pinned| pinned != now_checked.manifest_sha256) {
                    return Err(changed());
                }
                restore_locked(data_dir, &folder, &now_checked, now)
            })
        }
        Staged::Import { folder, checked } => checked_export(&folder).and_then(|now_checked| {
            if checked.is_some_and(|pinned| pinned != now_checked.export_sha256) {
                return Err(changed());
            }
            import_locked(data_dir, &folder, &now_checked, protector, now)
        }),
    })
}

impl Engine {
    /// Notes in the audit log that the data was replaced by a restore or an import.
    pub fn note_replaced(&mut self, now: Millis, replaced: &Replaced) -> Result<(), CoreError> {
        self.record(
            now,
            "owner",
            &format!("data.{}", replaced.kind),
            None,
            json!({ "from": replaced.from, "moved_aside_to": replaced.moved_aside_to, "distrusted": replaced.distrusted }),
        )
    }
}
