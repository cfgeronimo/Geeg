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
//! complete when it was made.
//!
//! A restore or an import replaces what the app holds, so it is done before the engine opens:
//! the app stages it, starts again, and [`take_staged`] carries it out. Nothing is deleted. What
//! was replaced is moved into a folder `replaced-<time>` inside the data folder.

use std::collections::BTreeMap;
use std::fs::{self, File};
use std::io::{BufRead, BufReader, BufWriter, Read, Write};
use std::path::{Component, Path, PathBuf};

use geeg_protocol::types::Millis;
use geeg_secrets::Protector;
use geeg_storage::{Database, EXPORTED_TABLES, ExportRow, MIGRATIONS, StorageError, utc_stamp};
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
    let hex = hasher
        .finalize()
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect();
    Ok((hex, total))
}

/// A new folder inside `parent` for one backup or export, named by the time.
fn new_folder(parent: &Path, prefix: &str, now: Millis) -> Result<PathBuf, CoreError> {
    if !parent.is_absolute() {
        return Err(refuse("Choose a whole folder path, such as D:\\Backups."));
    }
    fs::create_dir_all(parent).map_err(io("make the chosen folder"))?;
    let stamp = utc_stamp(now);
    for n in 1..100 {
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
        [folder, name] if *folder == PROVIDERS => name.ends_with(".key"),
        [folder, name] if *folder == ARTIFACTS => is_sha(name),
        _ => false,
    };
    (plain && known).then_some(path)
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
    rows: u64,
}

impl Copying {
    /// Copies the artifacts and writes the manifest. A file that fails leaves the folder as it
    /// is, without a manifest, so it can never be taken for a whole backup.
    pub fn finish(mut self) -> Result<Made, CoreError> {
        let into = self.folder.join(ARTIFACTS);
        fs::create_dir_all(&into).map_err(io("make the folder for artifacts"))?;
        for (sha, from) in &self.artifacts {
            let to = into.join(sha);
            fs::copy(from, &to).map_err(io("copy an artifact"))?;
            let (hash, bytes) = sha256_file(&to)?;
            if &hash != sha {
                return Err(CoreError::Corrupt(format!(
                    "artifact {sha} does not match its name"
                )));
            }
            self.files.push(BackupFile {
                path: format!("{ARTIFACTS}/{sha}"),
                bytes,
                sha256: hash,
            });
        }
        if self.kind == "backup" {
            let manifest = json!({
                "format": BACKUP_FORMAT,
                "version": FORMAT_VERSION,
                "made_at": self.made_at,
                "schema_version": self.schema_version,
                "files": self.files,
            });
            let text = serde_json::to_string_pretty(&manifest)
                .map_err(|_| CoreError::Corrupt("the manifest".to_string()))?;
            write_synced(&self.folder.join(MANIFEST), text.as_bytes())?;
        }
        Ok(Made {
            kind: self.kind.to_string(),
            folder: self.folder.display().to_string(),
            made_at: self.made_at,
            files: self.files.len() as u64,
            bytes: self.files.iter().map(|file| file.bytes).sum(),
            rows: self.rows,
            artifacts: self.artifacts.len() as u64,
        })
    }
}

fn write_synced(path: &Path, bytes: &[u8]) -> Result<(), CoreError> {
    let mut file = File::create(path).map_err(io("write a file"))?;
    file.write_all(bytes).map_err(io("write a file"))?;
    file.sync_all().map_err(io("write a file"))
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
                .filter(|entry| entry.path().is_file())
                .map(|entry| entry.file_name().to_string_lossy().into_owned())
                .filter(|name| name.ends_with(".key"))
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
        let artifacts = self.complete_artifacts()?;
        Ok(Copying {
            kind: "backup",
            folder,
            made_at: now,
            schema_version: self.db.schema_version()?,
            files,
            artifacts,
            rows: 0,
        })
    }

    /// Starts an export into a new folder inside `parent`: every exported table's rows as JSON
    /// Lines, each row redacted once more. Finish it with [`Copying::finish`].
    pub fn begin_export(&mut self, now: Millis, parent: &Path) -> Result<Copying, CoreError> {
        self.check_running()?;
        let folder = new_folder(parent, "geeg-harness-export", now)?;
        let schema_version = self.db.schema_version()?;
        let artifacts = self.complete_artifacts()?;
        // Noted before the rows are read, so the export holds its own audit row. Nothing else
        // writes until this returns, so the counts are the rows that follow.
        self.record(
            now,
            "owner",
            "data.export",
            None,
            json!({ "folder": folder.display().to_string(), "artifacts": artifacts.len() }),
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
        });
        writeln!(out, "{header}").map_err(io("write the export"))?;
        let redactor = self.redactor.clone();
        let mut rows = 0u64;
        self.db.export_rows(&mut |table, row| {
            let mut row = Value::Object(row);
            redactor.redact_json(&mut row);
            let line = json!({ "table": table, "row": row });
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
            rows,
        })
    }

    /// Every artifact the database names, with where its file is.
    fn complete_artifacts(&self) -> Result<Vec<(String, PathBuf)>, CoreError> {
        let mut found = Vec::new();
        let mut missing = Vec::new();
        for sha in self.db.artifact_names()? {
            match self.artifacts.complete_file(&sha) {
                Some(path) => found.push((sha, path)),
                None => missing.push(sha),
            }
        }
        if !missing.is_empty() {
            return Err(CoreError::Corrupt(format!(
                "{} artifact(s) the database names are not on the disk, such as {}",
                missing.len(),
                missing[0]
            )));
        }
        Ok(found)
    }
}

/// What a backup holds, after its manifest and every file were checked.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct BackupInfo {
    pub folder: String,
    pub made_at: Millis,
    pub schema_version: u32,
    pub files: u64,
    pub bytes: u64,
    pub artifacts: u64,
}

#[derive(Deserialize)]
struct Manifest {
    format: String,
    version: u64,
    made_at: Millis,
    schema_version: u32,
    files: Vec<BackupFile>,
}

fn known_schema() -> u32 {
    MIGRATIONS.last().map_or(0, |migration| migration.level)
}

/// Checks a backup: its manifest, every file's size and SHA-256, a schema this app knows, and
/// that this Windows account can unwrap its database key. Nothing is changed.
pub fn check_backup(folder: &Path, protector: &dyn Protector) -> Result<BackupInfo, CoreError> {
    let text = fs::read_to_string(folder.join(MANIFEST)).map_err(|_| {
        refuse("That folder is not a backup of Geeg Harness: it has no backup.json.")
    })?;
    let manifest: Manifest =
        serde_json::from_str(&text).map_err(|_| refuse("The backup's manifest cannot be read."))?;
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
    let mut has_database = false;
    let mut has_key = false;
    for file in &manifest.files {
        let path = plain_relative(&file.path)
            .ok_or_else(|| refuse("The backup's manifest names a file outside the backup."))?;
        let (sha256, bytes) = sha256_file(&folder.join(&path))
            .map_err(|_| refuse(format!("The backup is missing {}.", file.path)))?;
        if sha256 != file.sha256 || bytes != file.bytes {
            return Err(refuse(format!(
                "{} in the backup was changed or damaged.",
                file.path
            )));
        }
        has_database |= file.path == DATABASE_FILE;
        has_key |= file.path == KEPT_FILES[0];
    }
    if !has_database || !has_key {
        return Err(refuse(
            "The backup lacks its database or the database's key.",
        ));
    }
    let blob = fs::read(folder.join(KEPT_FILES[0])).map_err(io("read the backup's key"))?;
    let key = protector.unprotect(&blob).map_err(|_| {
        refuse("This backup was made under another Windows account or on another computer, so it cannot be restored here. Import an export instead.")
    })?;
    drop(key);
    let artifacts = manifest
        .files
        .iter()
        .filter(|file| file.path.starts_with(&format!("{ARTIFACTS}/")))
        .count() as u64;
    Ok(BackupInfo {
        folder: folder.display().to_string(),
        made_at: manifest.made_at,
        schema_version: manifest.schema_version,
        files: manifest.files.len() as u64,
        bytes: manifest.files.iter().map(|file| file.bytes).sum(),
        artifacts,
    })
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
}

struct ExportHeader {
    made_at: Millis,
    schema_version: u32,
    tables: BTreeMap<String, u64>,
    artifacts: Vec<String>,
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
    let artifacts: Vec<String> =
        serde_json::from_value(header["artifacts"].clone()).map_err(|_| bad())?;
    if artifacts.iter().any(|sha| !is_sha(sha)) {
        return Err(bad());
    }
    Ok(ExportHeader {
        made_at: header["made_at"].as_i64().unwrap_or(0),
        schema_version,
        tables,
        artifacts,
    })
}

fn is_sha(text: &str) -> bool {
    text.len() == 64
        && text
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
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

/// Checks an export: its header, that every line reads and the counts agree, and that every
/// artifact is there with the right SHA-256. Nothing is changed.
pub fn check_export(folder: &Path) -> Result<ExportInfo, CoreError> {
    let file = File::open(folder.join(EXPORT_FILE)).map_err(|_| {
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
    named_artifacts.sort();
    let mut listed = header.artifacts.clone();
    listed.sort();
    if named_artifacts != listed {
        return Err(refuse("The export's artifacts do not match its rows."));
    }
    for sha in &listed {
        let (hash, _) = sha256_file(&folder.join(ARTIFACTS).join(sha))
            .map_err(|_| refuse(format!("The export is missing artifact {sha}.")))?;
        if &hash != sha {
            return Err(refuse(format!(
                "Artifact {sha} in the export was changed or damaged."
            )));
        }
    }
    Ok(ExportInfo {
        folder: folder.display().to_string(),
        made_at: header.made_at,
        schema_version: header.schema_version,
        rows: counted.values().sum(),
        tables: counted,
        artifacts: listed.len() as u64,
    })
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
}

/// Moves `names` (files or folders in `dir`) into `aside`, those that exist. On a failure, what
/// was moved is put back.
fn move_aside(dir: &Path, aside: &Path, names: &[&str]) -> Result<Vec<String>, CoreError> {
    fs::create_dir_all(aside).map_err(io("make the folder for what is replaced"))?;
    let mut moved: Vec<String> = Vec::new();
    for name in names {
        let from = dir.join(name);
        if !from.exists() {
            continue;
        }
        if let Err(error) = fs::rename(&from, aside.join(name)) {
            for back in &moved {
                let _ = fs::rename(aside.join(back), dir.join(back));
            }
            return Err(io("move the current data aside")(error));
        }
        moved.push((*name).to_string());
    }
    Ok(moved)
}

/// Moves every entry of `staging` into `dir`, then removes `staging`.
fn move_in(staging: &Path, dir: &Path) -> Result<(), CoreError> {
    for entry in fs::read_dir(staging).map_err(io("read the staged data"))? {
        let entry = entry.map_err(io("read the staged data"))?;
        fs::rename(entry.path(), dir.join(entry.file_name()))
            .map_err(io("move the restored data in"))?;
    }
    fs::remove_dir(staging).map_err(io("remove the staging folder"))
}

/// The names in the data folder that hold the database itself.
fn database_names() -> Vec<String> {
    vec![
        DATABASE_FILE.to_string(),
        format!("{DATABASE_FILE}-wal"),
        format!("{DATABASE_FILE}-shm"),
    ]
}

/// Puts a backup in place of the data folder's contents. No engine may hold the folder. What
/// was there is moved aside, not deleted.
pub fn restore_backup(
    data_dir: &Path,
    folder: &Path,
    protector: &dyn Protector,
    now: Millis,
) -> Result<Replaced, CoreError> {
    check_backup(folder, protector)?;
    let manifest: Manifest = serde_json::from_str(
        &fs::read_to_string(folder.join(MANIFEST)).map_err(io("read the backup's manifest"))?,
    )
    .map_err(|_| refuse("The backup's manifest cannot be read."))?;
    let _lock = lock_folder(&Paths::in_dir(data_dir).lock_file)?;
    let stamp = utc_stamp(now);
    let staging = data_dir.join(format!("restoring-{stamp}"));
    let _ = fs::remove_dir_all(&staging);
    for file in &manifest.files {
        let relative = plain_relative(&file.path)
            .ok_or_else(|| refuse("The backup's manifest names a file outside the backup."))?;
        // Artifacts live in the store's folder of complete files.
        let target = match relative.strip_prefix(ARTIFACTS) {
            Ok(rest) => staging.join(ARTIFACTS).join("complete").join(rest),
            Err(_) => staging.join(&relative),
        };
        if let Some(parent) = target.parent() {
            fs::create_dir_all(parent).map_err(io("make the staging folder"))?;
        }
        fs::copy(folder.join(&relative), &target).map_err(io("copy the backup"))?;
        let (sha256, _) = sha256_file(&target)?;
        if sha256 != file.sha256 {
            let _ = fs::remove_dir_all(&staging);
            return Err(refuse(format!(
                "{} in the backup changed while it was copied.",
                file.path
            )));
        }
    }
    let aside = data_dir.join(format!("replaced-{stamp}"));
    let mut names = database_names();
    names.extend(KEPT_FILES.iter().map(|name| (*name).to_string()));
    names.push(PROVIDERS.to_string());
    names.push(ARTIFACTS.to_string());
    let names: Vec<&str> = names.iter().map(String::as_str).collect();
    let moved = move_aside(data_dir, &aside, &names)?;
    if let Err(error) = move_in(&staging, data_dir) {
        // Put back what was there; the staged copy stays for a look.
        for name in &moved {
            let _ = fs::remove_dir_all(data_dir.join(name));
            let _ = fs::remove_file(data_dir.join(name));
            let _ = fs::rename(aside.join(name), data_dir.join(name));
        }
        return Err(error);
    }
    Ok(Replaced {
        kind: "restore".to_string(),
        from: folder.display().to_string(),
        moved_aside_to: aside.display().to_string(),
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
    let info = check_export(folder)?;
    let _lock = lock_folder(&Paths::in_dir(data_dir).lock_file)?;
    let stamp = utc_stamp(now);
    let staging = data_dir.join(format!("importing-{stamp}"));
    let _ = fs::remove_dir_all(&staging);
    fs::create_dir_all(&staging).map_err(io("make the staging folder"))?;
    let built = (|| -> Result<(), CoreError> {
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
        if counts != info.tables {
            return Err(refuse("The export changed while it was read."));
        }
        drop(db);
        let into = staging.join(ARTIFACTS).join("complete");
        fs::create_dir_all(&into).map_err(io("make the folder for artifacts"))?;
        let mut header_line = String::new();
        BufReader::new(File::open(folder.join(EXPORT_FILE)).map_err(io("read the export"))?)
            .read_line(&mut header_line)
            .map_err(io("read the export"))?;
        for sha in read_header(header_line.trim_end())?.artifacts {
            let to = into.join(&sha);
            fs::copy(folder.join(ARTIFACTS).join(&sha), &to).map_err(io("copy an artifact"))?;
            if sha256_file(&to)?.0 != sha {
                return Err(refuse(format!(
                    "Artifact {sha} changed while it was copied."
                )));
            }
        }
        Ok(())
    })();
    if let Err(error) = built {
        let _ = fs::remove_dir_all(&staging);
        return Err(error);
    }
    let aside = data_dir.join(format!("replaced-{stamp}"));
    let mut names = database_names();
    names.push(KEPT_FILES[0].to_string());
    names.push(ARTIFACTS.to_string());
    let names: Vec<&str> = names.iter().map(String::as_str).collect();
    let moved = move_aside(data_dir, &aside, &names)?;
    if let Err(error) = move_in(&staging, data_dir) {
        for name in &moved {
            let _ = fs::remove_dir_all(data_dir.join(name));
            let _ = fs::remove_file(data_dir.join(name));
            let _ = fs::rename(aside.join(name), data_dir.join(name));
        }
        return Err(error);
    }
    Ok(Replaced {
        kind: "import".to_string(),
        from: folder.display().to_string(),
        moved_aside_to: aside.display().to_string(),
    })
}

/// Waits until no engine holds the data folder, for at most `within`. A restarting app starts
/// its new process before the old one has quite gone; the old one lets go when it exits.
pub fn wait_for_folder(data_dir: &Path, within: std::time::Duration) -> bool {
    let started = std::time::Instant::now();
    loop {
        match lock_folder(&Paths::in_dir(data_dir).lock_file) {
            Ok(lock) => {
                drop(lock);
                return true;
            }
            Err(CoreError::AlreadyRunning) if started.elapsed() < within => {
                std::thread::sleep(std::time::Duration::from_millis(200));
            }
            Err(_) => return false,
        }
    }
}

/// A restore or an import that waits for the next start.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum Staged {
    Restore { folder: PathBuf },
    Import { folder: PathBuf },
}

/// Checks a backup or export now, and leaves it to be carried out at the next start.
pub fn stage(data_dir: &Path, staged: &Staged, protector: &dyn Protector) -> Result<(), CoreError> {
    match staged {
        Staged::Restore { folder } => {
            check_backup(folder, protector)?;
        }
        Staged::Import { folder } => {
            check_export(folder)?;
        }
    }
    let text = serde_json::to_string(staged)
        .map_err(|_| CoreError::Corrupt("the staged step".to_string()))?;
    fs::create_dir_all(data_dir).map_err(io("make the data folder"))?;
    write_synced(&data_dir.join(STAGED_FILE), text.as_bytes())
}

/// Carries out what [`stage`] left, if anything. The note is removed first, so a step that fails
/// is not tried at every start: the app shows the error and opens the data as it is.
pub fn take_staged(
    data_dir: &Path,
    protector: &dyn Protector,
    now: Millis,
) -> Option<Result<Replaced, CoreError>> {
    let path = data_dir.join(STAGED_FILE);
    let text = fs::read_to_string(&path).ok()?;
    let removed = fs::remove_file(&path);
    if let Err(error) = removed {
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
    Some(match staged {
        Staged::Restore { folder } => restore_backup(data_dir, &folder, protector, now),
        Staged::Import { folder } => import_export(data_dir, &folder, protector, now),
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
            json!({ "from": replaced.from, "moved_aside_to": replaced.moved_aside_to }),
        )
    }
}
