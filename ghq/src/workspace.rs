//! The room's workspace: one folder the agent may read and write, and nothing outside it
//! (`ROOMS.md`, section 5).
//!
//! Layout, the same in every room so a model learns it once:
//!
//! | Folder | Holds | Who writes it |
//! |---|---|---|
//! | `inbox/` | The task's input files | The room, when a task arrives. The agent may read them |
//! | `work/` | The agent's own files | The agent |
//! | `out/` | Files handed back as the result | The agent, through `artifact.save` |
//! | `.room/` | The screen log and checkpoints | The room only. The agent can neither read nor write it |

use std::fs;
use std::io;
use std::path::{Component, Path, PathBuf};

use crate::spec::WorkspaceSpec;

pub const INBOX: &str = "inbox";
pub const WORK: &str = "work";
pub const OUT: &str = "out";
pub const ROOM: &str = ".room";

/// Why a path or a write was refused. Each reason is shown to the model, so it can correct itself.
#[derive(Debug, PartialEq, Eq)]
pub enum PathRefused {
    Empty,
    Absolute,
    LeavesWorkspace,
    Private,
    ThroughLink,
    TooBig { bytes: u64, limit: u64 },
    OverQuota { used: u64, adding: u64, quota: u64 },
}

impl std::fmt::Display for PathRefused {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            PathRefused::Empty => write!(f, "the path is empty"),
            PathRefused::Absolute => {
                write!(
                    f,
                    "use a path relative to the workspace, such as work/notes.md"
                )
            }
            PathRefused::LeavesWorkspace => write!(f, "the path leaves the workspace"),
            PathRefused::Private => write!(f, ".room/ belongs to the room and is not readable"),
            PathRefused::ThroughLink => write!(f, "the path goes through a link"),
            PathRefused::TooBig { bytes, limit } => {
                write!(
                    f,
                    "{bytes} bytes is over the {limit}-byte limit for one file"
                )
            }
            PathRefused::OverQuota {
                used,
                adding,
                quota,
            } => write!(
                f,
                "the workspace holds {used} bytes; adding {adding} passes its {quota}-byte quota"
            ),
        }
    }
}

#[derive(Debug)]
pub enum WorkspaceError {
    Refused(PathRefused),
    Io(io::Error),
}

impl std::fmt::Display for WorkspaceError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            WorkspaceError::Refused(r) => write!(f, "{r}"),
            WorkspaceError::Io(e) => write!(f, "{e}"),
        }
    }
}

impl From<io::Error> for WorkspaceError {
    fn from(e: io::Error) -> Self {
        WorkspaceError::Io(e)
    }
}

impl From<PathRefused> for WorkspaceError {
    fn from(r: PathRefused) -> Self {
        WorkspaceError::Refused(r)
    }
}

/// One room's folder.
#[derive(Clone, Debug)]
pub struct Workspace {
    root: PathBuf,
    spec: WorkspaceSpec,
}

impl Workspace {
    /// Opens the folder, making it and its four parts if they are missing. Nothing in it is
    /// deleted.
    pub fn open(root: &Path, spec: WorkspaceSpec) -> io::Result<Workspace> {
        for part in [INBOX, WORK, OUT, ROOM] {
            fs::create_dir_all(root.join(part))?;
        }
        let root = root.canonicalize()?;
        Ok(Workspace { root, spec })
    }

    pub fn root(&self) -> &Path {
        &self.root
    }

    pub fn spec(&self) -> WorkspaceSpec {
        self.spec
    }

    /// The room's own folder, which the agent cannot reach.
    pub fn private_dir(&self) -> PathBuf {
        self.root.join(ROOM)
    }

    /// Turns a path the model wrote into a real path inside the workspace, or says why not.
    ///
    /// Refused: absolute paths, any `..`, `.room/`, and any part of the path that is a link,
    /// so a link cannot lead out of the workspace.
    pub fn resolve(&self, relative: &str) -> Result<PathBuf, PathRefused> {
        let relative = relative.trim().replace('\\', "/");
        if relative.is_empty() || relative == "." {
            return if relative.is_empty() {
                Err(PathRefused::Empty)
            } else {
                Ok(self.root.clone())
            };
        }
        let path = Path::new(&relative);
        let mut out = self.root.clone();
        let mut first = true;
        for component in path.components() {
            match component {
                Component::Normal(part) => {
                    if first && part == ROOM {
                        return Err(PathRefused::Private);
                    }
                    first = false;
                    out.push(part);
                    if let Ok(meta) = fs::symlink_metadata(&out)
                        && meta.file_type().is_symlink()
                    {
                        return Err(PathRefused::ThroughLink);
                    }
                }
                Component::CurDir => {}
                Component::ParentDir => return Err(PathRefused::LeavesWorkspace),
                Component::RootDir | Component::Prefix(_) => return Err(PathRefused::Absolute),
            }
        }
        Ok(out)
    }

    /// Bytes held by every file in the workspace except the room's own folder.
    pub fn used_bytes(&self) -> u64 {
        fn walk(dir: &Path, skip: &Path) -> u64 {
            let Ok(entries) = fs::read_dir(dir) else {
                return 0;
            };
            entries
                .flatten()
                .map(|e| {
                    let p = e.path();
                    match e.file_type() {
                        Ok(t) if t.is_dir() && p != skip => walk(&p, skip),
                        Ok(t) if t.is_file() => e.metadata().map(|m| m.len()).unwrap_or(0),
                        _ => 0,
                    }
                })
                .sum()
        }
        walk(&self.root, &self.private_dir())
    }

    /// Writes a file for the agent, within the per-file limit and the quota. Folders on the way
    /// are made.
    pub fn write(&self, relative: &str, content: &[u8]) -> Result<PathBuf, WorkspaceError> {
        let path = self.resolve(relative)?;
        let bytes = content.len() as u64;
        if bytes > self.spec.max_file_bytes {
            return Err(PathRefused::TooBig {
                bytes,
                limit: self.spec.max_file_bytes,
            }
            .into());
        }
        let replacing = fs::metadata(&path).map(|m| m.len()).unwrap_or(0);
        let used = self.used_bytes().saturating_sub(replacing);
        if used + bytes > self.spec.quota_bytes {
            return Err(PathRefused::OverQuota {
                used,
                adding: bytes,
                quota: self.spec.quota_bytes,
            }
            .into());
        }
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent)?;
        }
        fs::write(&path, content)?;
        Ok(path)
    }

    /// Reads a file, giving back at most `max_read_bytes` of it and the file's full size.
    pub fn read(&self, relative: &str) -> Result<(Vec<u8>, u64), WorkspaceError> {
        let path = self.resolve(relative)?;
        let data = fs::read(&path)?;
        let full = data.len() as u64;
        let keep = data.len().min(self.spec.max_read_bytes as usize);
        Ok((data[..keep].to_vec(), full))
    }

    /// Reads a whole file, up to the per-file limit, for copying it on (a hand-off).
    pub fn read_full(&self, relative: &str) -> Result<(Vec<u8>, u64), WorkspaceError> {
        let path = self.resolve(relative)?;
        let full = fs::metadata(&path)?.len();
        if full > self.spec.max_file_bytes {
            return Err(PathRefused::TooBig {
                bytes: full,
                limit: self.spec.max_file_bytes,
            }
            .into());
        }
        Ok((fs::read(&path)?, full))
    }

    /// Writes a file the room itself places, such as a task's input. Not counted against the
    /// agent's per-file limit, but still kept inside the workspace.
    pub fn place(&self, relative: &str, content: &[u8]) -> Result<PathBuf, WorkspaceError> {
        let path = self.resolve(relative)?;
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent)?;
        }
        fs::write(&path, content)?;
        Ok(path)
    }
}
