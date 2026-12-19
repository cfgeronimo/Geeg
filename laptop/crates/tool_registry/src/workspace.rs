//! A task's workspace: the folder its file tools and commands work in (`docs/ARCHITECTURE.md`,
//! section 10). The file tools refuse a path that leaves it, also through a link or a junction:
//! a path is judged by where it really is, after every link on the way is followed.
//!
//! A path that does not start in the workspace is first judged by its text, before anything is
//! opened. On Windows, opening a network path makes the laptop contact that computer and offer
//! it the owner's sign-in, and opening a device path opens the device. Both are refused, and so
//! is a full path that does not name the workspace. Every path the file tools open is on the
//! workspace's own drive.

use std::fmt;
use std::fs;
use std::io;
use std::path::{Component, Path, PathBuf, Prefix};

/// Why a path was refused.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum PathError {
    /// It leads outside the workspace.
    Outside {
        path: String,
    },
    /// Nothing is there.
    Missing {
        path: String,
    },
    /// It cannot be a path in the workspace at all.
    Invalid {
        path: String,
        reason: &'static str,
    },
    Io {
        path: String,
        kind: io::ErrorKind,
    },
}

impl fmt::Display for PathError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            PathError::Outside { path } => {
                write!(
                    f,
                    "{path} is outside the task's workspace, and the file tools stay inside it"
                )
            }
            PathError::Missing { path } => write!(f, "{path} does not exist in the workspace"),
            PathError::Invalid { path, reason } => write!(f, "{path} cannot be used: {reason}"),
            PathError::Io { path, kind } => write!(f, "{path} could not be used: {kind}"),
        }
    }
}

impl std::error::Error for PathError {}

/// Names Windows keeps for devices, which no file in a workspace may have.
const DEVICE_NAMES: [&str; 22] = [
    "con", "prn", "aux", "nul", "com1", "com2", "com3", "com4", "com5", "com6", "com7", "com8",
    "com9", "lpt1", "lpt2", "lpt3", "lpt4", "lpt5", "lpt6", "lpt7", "lpt8", "lpt9",
];

#[derive(Clone, Debug)]
pub struct Workspace {
    /// Where the folder really is, links followed.
    root: PathBuf,
}

impl Workspace {
    /// Opens the folder, making it if it is not there.
    pub fn open(root: &Path) -> io::Result<Workspace> {
        fs::create_dir_all(root)?;
        Ok(Workspace {
            root: fs::canonicalize(root)?,
        })
    }

    /// The folder, as it really is.
    pub fn root(&self) -> &Path {
        &self.root
    }

    /// Whether a real path (links followed) lies in the workspace.
    pub fn contains(&self, real: &Path) -> bool {
        real.starts_with(&self.root)
    }

    /// The path as given, joined to the workspace when it is relative. Refuses what cannot be a
    /// file's path here: nothing, control characters, a stream after a colon, a device name, a
    /// network or device path, and a full path that does not name the workspace. Nothing is
    /// opened to decide.
    fn joined(&self, path: &str) -> Result<PathBuf, PathError> {
        let invalid = |reason| PathError::Invalid {
            path: path.to_string(),
            reason,
        };
        let trimmed = path.trim();
        if trimmed.is_empty() {
            return Err(invalid("it is empty"));
        }
        if trimmed.chars().any(char::is_control) {
            return Err(invalid("it holds a control character"));
        }
        let given = Path::new(trimmed);
        // A colon is a drive's ("C:") and nothing else: "file.txt:stream" names a hidden stream.
        // A full path may start with Windows' "\\?\", as the workspace's own does.
        let plain = trimmed.strip_prefix(r"\\?\").unwrap_or(trimmed);
        let bytes = plain.as_bytes();
        let drive = bytes.len() >= 2 && bytes[0].is_ascii_alphabetic() && bytes[1] == b':';
        let colons = plain.matches(':').count();
        if colons > usize::from(drive) {
            return Err(invalid("a colon may only follow a drive letter"));
        }
        for component in given.components() {
            if let Component::Normal(name) = component {
                let name = name.to_string_lossy().to_ascii_lowercase();
                let stem = name.split('.').next().unwrap_or_default();
                if DEVICE_NAMES.contains(&stem) {
                    return Err(invalid("it is the name of a device"));
                }
            }
        }
        // A full path is judged by its text, and only its part after the workspace's root is
        // kept: every path returned is the root joined to a path without a drive.
        let full = match given.components().next() {
            Some(Component::Prefix(prefix)) => match prefix.kind() {
                Prefix::UNC(..) | Prefix::VerbatimUNC(..) => {
                    return Err(invalid(
                        "it is a network path, and the file tools stay in the workspace",
                    ));
                }
                Prefix::DeviceNS(_) | Prefix::Verbatim(_) => {
                    return Err(invalid("it names a device, not a file in the workspace"));
                }
                Prefix::Disk(_) | Prefix::VerbatimDisk(_) if given.has_root() => {
                    given.to_path_buf()
                }
                // "C:file.txt" is relative to a folder that depends on the app's state.
                Prefix::Disk(_) | Prefix::VerbatimDisk(_) => {
                    return Err(invalid("a drive letter must be followed by a backslash"));
                }
            },
            // "\folder" starts at the root of the workspace's own drive.
            Some(Component::RootDir) => self.root.join(given),
            // A relative path starts in the workspace.
            _ => return Ok(self.root.join(given)),
        };
        let rest = self.after_root(&full).ok_or_else(|| PathError::Outside {
            path: path.to_string(),
        })?;
        Ok(if rest.as_os_str().is_empty() {
            self.root.clone()
        } else {
            self.root.join(rest)
        })
    }

    /// The part of a full path after the workspace's root, judged by the text alone: `None` when
    /// the path does not start with the root. Windows' `\\?\` before a drive makes no difference,
    /// and on Windows neither does the case of a letter.
    fn after_root(&self, path: &Path) -> Option<PathBuf> {
        let (root_drive, root_parts) = from_drive(&self.root)?;
        let (drive, parts) = from_drive(path)?;
        if drive != root_drive || parts.len() < root_parts.len() {
            return None;
        }
        let same = |a: &Component<'_>, b: &Component<'_>| {
            if cfg!(windows) {
                a.as_os_str().to_string_lossy().to_lowercase()
                    == b.as_os_str().to_string_lossy().to_lowercase()
            } else {
                a == b
            }
        };
        if !root_parts.iter().zip(&parts).all(|(a, b)| same(a, b)) {
            return None;
        }
        Some(parts[root_parts.len()..].iter().collect())
    }

    /// A path that must exist, for reading or listing: where it really is, inside.
    pub fn existing(&self, path: &str) -> Result<PathBuf, PathError> {
        let joined = self.joined(path)?;
        let real = match fs::canonicalize(&joined) {
            Ok(real) => real,
            Err(error) if error.kind() == io::ErrorKind::NotFound => {
                // A link whose target is gone, or a path through one, is judged by what it can be
                // judged by: the part of it that exists.
                return Err(match self.real_ancestor(&joined) {
                    Some((ancestor, _)) if !self.contains(&ancestor) => PathError::Outside {
                        path: path.to_string(),
                    },
                    _ => PathError::Missing {
                        path: path.to_string(),
                    },
                });
            }
            Err(error) => {
                return Err(PathError::Io {
                    path: path.to_string(),
                    kind: error.kind(),
                });
            }
        };
        if self.contains(&real) {
            Ok(real)
        } else {
            Err(PathError::Outside {
                path: path.to_string(),
            })
        }
    }

    /// A path to write: the folder it goes in must really be inside, and so must the file
    /// itself if it is there already. A missing part of the path may not climb with `..`.
    pub fn for_write(&self, path: &str) -> Result<PathBuf, PathError> {
        let joined = self.joined(path)?;
        let outside = || PathError::Outside {
            path: path.to_string(),
        };
        if let Ok(meta) = fs::symlink_metadata(&joined) {
            // It exists, as a file or as a link: judge where it really leads.
            return match fs::canonicalize(&joined) {
                Ok(real) if self.contains(&real) => {
                    if meta.is_dir() || real.is_dir() {
                        Err(PathError::Invalid {
                            path: path.to_string(),
                            reason: "it is a folder",
                        })
                    } else {
                        Ok(real)
                    }
                }
                Ok(_) => Err(outside()),
                // A link to nothing: where it would write cannot be known, so it is refused.
                Err(_) => Err(PathError::Invalid {
                    path: path.to_string(),
                    reason: "it is a link to something that does not exist",
                }),
            };
        }
        let (ancestor, rest) = self.real_ancestor(&joined).ok_or_else(outside)?;
        if !self.contains(&ancestor) {
            return Err(outside());
        }
        let mut target = ancestor;
        for component in rest.components() {
            match component {
                Component::Normal(name) => target.push(name),
                _ => {
                    return Err(PathError::Invalid {
                        path: path.to_string(),
                        reason: "a folder that does not exist yet cannot be left with ..",
                    });
                }
            }
        }
        if self.contains(&target) {
            Ok(target)
        } else {
            Err(outside())
        }
    }

    /// The nearest part of `path` that exists, where it really is, and the rest of the path.
    fn real_ancestor(&self, path: &Path) -> Option<(PathBuf, PathBuf)> {
        let mut rest = Vec::new();
        let mut at = path.to_path_buf();
        loop {
            if let Ok(real) = fs::canonicalize(&at) {
                let mut tail = PathBuf::new();
                for part in rest.iter().rev() {
                    tail.push(part);
                }
                return Some((real, tail));
            }
            let name = at.file_name()?.to_os_string();
            rest.push(name);
            if !at.pop() {
                return None;
            }
        }
    }

    /// A real path inside the workspace, as the model and the owner are shown it: relative, with
    /// forward slashes.
    pub fn shown(&self, real: &Path) -> String {
        match real.strip_prefix(&self.root) {
            Ok(relative) if relative.as_os_str().is_empty() => ".".to_string(),
            Ok(relative) => relative.to_string_lossy().replace('\\', "/"),
            Err(_) => real.to_string_lossy().into_owned(),
        }
    }
}

/// The drive a full path starts on, by its text (`None` on a system without drives), and the
/// path's parts after the drive's root. `None` when the path does not start at a drive's root.
fn from_drive(path: &Path) -> Option<(Option<u8>, Vec<Component<'_>>)> {
    let mut parts = path.components();
    let drive = match parts.next()? {
        Component::Prefix(prefix) => match prefix.kind() {
            Prefix::Disk(letter) | Prefix::VerbatimDisk(letter) => {
                Some(letter.to_ascii_uppercase())
            }
            _ => return None,
        },
        Component::RootDir => None,
        _ => return None,
    };
    let parts = parts
        .filter(|part| !matches!(part, Component::RootDir | Component::CurDir))
        .collect();
    Some((drive, parts))
}
