//! The artifact store: files in a folder, each named by the SHA-256 of its content
//! (`docs/ARCHITECTURE.md`, section 5; `docs/PROTOCOL.md`, section 11).
//!
//! An artifact arrives in parts, in order. The part that holds the last byte makes the store hash
//! the whole file: if the hash is the name, the file is kept; if not, it is deleted. Nothing here
//! decides who may send what: the core does, and gives the limit with each part.

use std::collections::BTreeSet;
use std::fmt;
use std::fs::{self, File, OpenOptions};
use std::io::{Read, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::time::SystemTime;

use sha2::{Digest, Sha256};

/// The most bytes one read hands back.
pub const MAX_READ: u64 = 4 * 1024 * 1024;

/// How much of an artifact the store holds.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Held {
    pub sha256: String,
    pub received_bytes: u64,
    pub complete: bool,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum ArtifactError {
    /// The name is not 64 lowercase hexadecimal characters.
    BadName,
    /// The artifact is larger than the limit.
    TooLarge { limit: u64 },
    /// The part does not start where the store's copy ends. The sender goes on from `Held`.
    WrongOffset(Held),
    /// The part runs past the size the sender gave, or the sizes disagree.
    BadRange,
    /// The whole file's hash is not its name. The file was deleted.
    HashMismatch,
    /// Another part of the same artifact is being written. Try again.
    Busy,
    /// The store has no complete artifact by that name.
    NotFound,
    Io {
        what: &'static str,
        kind: std::io::ErrorKind,
    },
}

impl fmt::Display for ArtifactError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            ArtifactError::BadName => f.write_str("an artifact's name is its SHA-256 in lowercase"),
            ArtifactError::TooLarge { limit } => {
                write!(f, "the artifact is larger than {limit} bytes")
            }
            ArtifactError::WrongOffset(held) => write!(
                f,
                "the part does not follow the {} bytes the laptop holds",
                held.received_bytes
            ),
            ArtifactError::BadRange => f.write_str("the part does not fit the artifact's size"),
            ArtifactError::HashMismatch => f.write_str("the artifact's content is not its name"),
            ArtifactError::Busy => f.write_str("another part of this artifact is being written"),
            ArtifactError::NotFound => f.write_str("there is no such artifact"),
            ArtifactError::Io { what, kind } => write!(f, "could not {what}: {kind}"),
        }
    }
}

impl std::error::Error for ArtifactError {}

fn io(what: &'static str) -> impl Fn(std::io::Error) -> ArtifactError {
    move |error| ArtifactError::Io {
        what,
        kind: error.kind(),
    }
}

/// SHA-256 in lowercase hexadecimal.
pub fn sha256_hex(bytes: &[u8]) -> String {
    hex(&Sha256::digest(bytes))
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|byte| format!("{byte:02x}")).collect()
}

fn check_name(sha: &str) -> Result<(), ArtifactError> {
    let ok = sha.len() == 64
        && sha
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b));
    if ok {
        Ok(())
    } else {
        Err(ArtifactError::BadName)
    }
}

/// The folder of artifacts. It is safe to share between threads.
pub struct ArtifactStore {
    complete: PathBuf,
    partial: PathBuf,
    /// The artifacts a part is being written to right now.
    busy: Mutex<BTreeSet<String>>,
}

impl fmt::Debug for ArtifactStore {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("ArtifactStore")
            .field("complete", &self.complete)
            .finish_non_exhaustive()
    }
}

/// Holds an artifact for one writer, and lets it go when dropped.
struct Claim<'a> {
    store: &'a ArtifactStore,
    sha: String,
}

impl Drop for Claim<'_> {
    fn drop(&mut self) {
        self.store
            .busy
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
            .remove(&self.sha);
    }
}

impl ArtifactStore {
    /// Opens the folder, making it on the first start.
    pub fn open(root: &Path) -> Result<ArtifactStore, ArtifactError> {
        let complete = root.join("complete");
        let partial = root.join("partial");
        fs::create_dir_all(&complete).map_err(io("make the artifact folder"))?;
        fs::create_dir_all(&partial).map_err(io("make the artifact folder"))?;
        Ok(ArtifactStore {
            complete,
            partial,
            busy: Mutex::new(BTreeSet::new()),
        })
    }

    fn complete_path(&self, sha: &str) -> PathBuf {
        self.complete.join(sha)
    }

    fn partial_path(&self, sha: &str) -> PathBuf {
        self.partial.join(format!("{sha}.part"))
    }

    fn claim(&self, sha: &str) -> Result<Claim<'_>, ArtifactError> {
        let mut busy = self
            .busy
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner());
        if !busy.insert(sha.to_string()) {
            return Err(ArtifactError::Busy);
        }
        Ok(Claim {
            store: self,
            sha: sha.to_string(),
        })
    }

    /// How much of the artifact the store holds.
    pub fn status(&self, sha: &str) -> Result<Held, ArtifactError> {
        check_name(sha)?;
        if let Ok(meta) = fs::metadata(self.complete_path(sha)) {
            return Ok(Held {
                sha256: sha.to_string(),
                received_bytes: meta.len(),
                complete: true,
            });
        }
        let received_bytes = fs::metadata(self.partial_path(sha)).map_or(0, |meta| meta.len());
        Ok(Held {
            sha256: sha.to_string(),
            received_bytes,
            complete: false,
        })
    }

    /// The file of a complete artifact, for a backup or an export to copy.
    pub fn complete_file(&self, sha: &str) -> Option<PathBuf> {
        check_name(sha).ok()?;
        let path = self.complete_path(sha);
        path.is_file().then_some(path)
    }

    /// The size of a complete artifact.
    pub fn size(&self, sha: &str) -> Option<u64> {
        self.status(sha)
            .ok()
            .filter(|held| held.complete)
            .map(|held| held.received_bytes)
    }

    /// Adds `bytes` at `offset` to an artifact of `total` bytes, of which at most `limit` are
    /// allowed. The part that completes the artifact checks its hash.
    pub fn write(
        &self,
        sha: &str,
        offset: u64,
        total: u64,
        limit: u64,
        bytes: &[u8],
    ) -> Result<Held, ArtifactError> {
        check_name(sha)?;
        if total > limit {
            return Err(ArtifactError::TooLarge { limit });
        }
        let _claim = self.claim(sha)?;
        let held = self.status(sha)?;
        if held.complete {
            // The same content again: there is nothing to add.
            return if held.received_bytes == total {
                Ok(held)
            } else {
                Err(ArtifactError::BadRange)
            };
        }
        if offset != held.received_bytes {
            return Err(ArtifactError::WrongOffset(held));
        }
        let end = offset
            .checked_add(bytes.len() as u64)
            .ok_or(ArtifactError::BadRange)?;
        if end > total {
            return Err(ArtifactError::BadRange);
        }
        let path = self.partial_path(sha);
        let mut file = OpenOptions::new()
            .create(true)
            .append(true)
            .open(&path)
            .map_err(io("open a part of an artifact"))?;
        file.write_all(bytes)
            .map_err(io("write a part of an artifact"))?;
        if end < total {
            return Ok(Held {
                sha256: sha.to_string(),
                received_bytes: end,
                complete: false,
            });
        }
        file.sync_all().map_err(io("write an artifact to disk"))?;
        drop(file);
        if hash_of(&path)? != sha {
            fs::remove_file(&path).map_err(io("delete a wrong artifact"))?;
            return Err(ArtifactError::HashMismatch);
        }
        fs::rename(&path, self.complete_path(sha)).map_err(io("keep an artifact"))?;
        Ok(Held {
            sha256: sha.to_string(),
            received_bytes: total,
            complete: true,
        })
    }

    /// Stores bytes the laptop made itself, and returns their name.
    pub fn put_bytes(&self, bytes: &[u8]) -> Result<String, ArtifactError> {
        let sha = sha256_hex(bytes);
        let total = bytes.len() as u64;
        self.write(&sha, 0, total, total, bytes)?;
        Ok(sha)
    }

    /// Up to `len` bytes of a complete artifact from `start`, and never more than [`MAX_READ`].
    pub fn read(&self, sha: &str, start: u64, len: u64) -> Result<Vec<u8>, ArtifactError> {
        check_name(sha)?;
        let mut file = File::open(self.complete_path(sha)).map_err(|_| ArtifactError::NotFound)?;
        file.seek(SeekFrom::Start(start))
            .map_err(io("read an artifact"))?;
        let mut bytes = Vec::new();
        file.take(len.min(MAX_READ))
            .read_to_end(&mut bytes)
            .map_err(io("read an artifact"))?;
        Ok(bytes)
    }

    /// The bytes held in unfinished parts, all together. The laptop stops taking new parts when
    /// they pass a limit, so transfers nobody finishes cannot fill the disk.
    pub fn partial_bytes(&self) -> u64 {
        let Ok(entries) = fs::read_dir(&self.partial) else {
            return 0;
        };
        entries
            .filter_map(Result::ok)
            .filter_map(|entry| entry.metadata().ok())
            .map(|meta| meta.len())
            .fold(0u64, u64::saturating_add)
    }

    /// Deletes the unfinished parts last written before `before`, and says how many. A transfer
    /// nobody finished must not stay on the disk for ever.
    pub fn sweep(&self, before: SystemTime) -> usize {
        let Ok(entries) = fs::read_dir(&self.partial) else {
            return 0;
        };
        let mut removed = 0;
        for entry in entries.filter_map(Result::ok) {
            let old = entry
                .metadata()
                .and_then(|meta| meta.modified())
                .is_ok_and(|at| at < before);
            if old && fs::remove_file(entry.path()).is_ok() {
                removed += 1;
            }
        }
        removed
    }
}

fn hash_of(path: &Path) -> Result<String, ArtifactError> {
    let mut file = File::open(path).map_err(io("read an artifact"))?;
    let mut hasher = Sha256::new();
    let mut buffer = vec![0u8; 64 * 1024];
    loop {
        let read = file.read(&mut buffer).map_err(io("read an artifact"))?;
        if read == 0 {
            break;
        }
        hasher.update(&buffer[..read]);
    }
    Ok(hex(&hasher.finalize()))
}
