//! Secrets under Windows DPAPI: the database key and, later, provider keys (ADR 0007).
//!
//! A secret lives in the [`Secret`] type, which prints as `[redacted]` and wipes its bytes when
//! it is dropped. Wrapping and unwrapping go through the [`Protector`] interface: [`Dpapi`] on
//! Windows, and [`InMemoryProtector`] for tests.
//!
//! No error in this crate carries a secret, a blob or a path.

use std::fmt;
use std::fs;
use std::io::Write;
use std::path::Path;

use zeroize::Zeroize;

#[cfg(windows)]
mod clipboard;
#[cfg(windows)]
mod dpapi;
mod providers;

#[cfg(windows)]
pub use clipboard::{empty as empty_clipboard, read_text as read_clipboard_text};
#[cfg(windows)]
pub use dpapi::Dpapi;
pub use providers::{ProviderKeys, looks_like_key};

/// A database key is 32 random bytes.
pub const KEY_LENGTH: usize = 32;

/// Bytes that must not reach a log, an error message or the web view.
///
/// It has no `Clone` and no way to write itself out: the only way to the bytes is [`expose`],
/// which is easy to find in a review.
///
/// [`expose`]: Secret::expose
pub struct Secret(Vec<u8>);

impl Secret {
    pub fn new(bytes: Vec<u8>) -> Secret {
        Secret(bytes)
    }

    /// Fresh random bytes from the operating system.
    pub fn random(length: usize) -> Result<Secret, SecretsError> {
        let mut bytes = vec![0u8; length];
        getrandom::fill(&mut bytes).map_err(|_| SecretsError::Random)?;
        Ok(Secret(bytes))
    }

    /// The bytes themselves. Use them for the one call that needs them and let them go.
    pub fn expose(&self) -> &[u8] {
        &self.0
    }

    pub fn len(&self) -> usize {
        self.0.len()
    }

    pub fn is_empty(&self) -> bool {
        self.0.is_empty()
    }
}

impl Drop for Secret {
    fn drop(&mut self) {
        self.0.zeroize();
    }
}

impl fmt::Debug for Secret {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("[redacted]")
    }
}

impl fmt::Display for Secret {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("[redacted]")
    }
}

/// What can go wrong with a secret. It says what failed, never with what.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum SecretsError {
    /// Windows would not wrap the secret. The code is Windows' own.
    Protect { code: i32 },
    /// Windows would not unwrap the blob: it is damaged, or it belongs to another account.
    Unprotect { code: i32 },
    /// The database key file holds something other than one wrapped database key.
    BadKeyFile { reason: &'static str },
    /// A file could not be read or written.
    Io {
        what: &'static str,
        kind: std::io::ErrorKind,
    },
    /// The operating system gave no random bytes.
    Random,
    /// The clipboard could not be read. The code is Windows' own.
    Clipboard { code: i32 },
}

impl fmt::Display for SecretsError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            SecretsError::Protect { code } => {
                write!(f, "Windows could not protect the secret (code {code:#x})")
            }
            SecretsError::Unprotect { code } => {
                write!(
                    f,
                    "Windows could not unprotect the stored secret (code {code:#x}). It is damaged or belongs to another Windows account"
                )
            }
            SecretsError::BadKeyFile { reason } => {
                write!(f, "the database key file is not usable: {reason}")
            }
            SecretsError::Io { what, kind } => write!(f, "could not {what}: {kind}"),
            SecretsError::Random => f.write_str("the operating system gave no random bytes"),
            SecretsError::Clipboard { code } => {
                write!(
                    f,
                    "Windows would not let the clipboard be read (code {code:#x})"
                )
            }
        }
    }
}

impl std::error::Error for SecretsError {}

/// Wraps a secret into a blob that is safe to store, and unwraps it again.
pub trait Protector: Send + Sync {
    fn protect(&self, secret: &Secret) -> Result<Vec<u8>, SecretsError>;
    fn unprotect(&self, blob: &[u8]) -> Result<Secret, SecretsError>;
}

/// A stand-in for DPAPI in tests. It hides the bytes behind a pad that lives only in memory, so
/// a blob can be unwrapped only by the protector that made it. It protects nothing for real.
pub struct InMemoryProtector {
    pad: [u8; 32],
}

const STAND_IN_MARK: &[u8] = b"geeg-test-blob:";

impl InMemoryProtector {
    #[allow(clippy::new_without_default)]
    pub fn new() -> InMemoryProtector {
        let mut pad = [0u8; 32];
        getrandom::fill(&mut pad).expect("the operating system gives random bytes");
        InMemoryProtector { pad }
    }

    fn mix(&self, bytes: &[u8]) -> Vec<u8> {
        bytes
            .iter()
            .enumerate()
            .map(|(i, byte)| byte ^ self.pad[i % self.pad.len()] ^ (i as u8).wrapping_mul(31))
            .collect()
    }

    /// A short value that depends on the pad and the content, so a blob from another protector,
    /// or a changed one, is refused.
    fn check(&self, mixed: &[u8]) -> [u8; 4] {
        let mut sum = [0u8; 4];
        for (i, byte) in mixed.iter().chain(self.pad.iter()).enumerate() {
            sum[i % 4] = sum[i % 4].rotate_left(3) ^ byte ^ self.pad[(i * 7) % self.pad.len()];
        }
        sum
    }
}

impl Protector for InMemoryProtector {
    fn protect(&self, secret: &Secret) -> Result<Vec<u8>, SecretsError> {
        let mixed = self.mix(secret.expose());
        let mut blob = STAND_IN_MARK.to_vec();
        blob.extend_from_slice(&self.check(&mixed));
        blob.extend_from_slice(&mixed);
        Ok(blob)
    }

    fn unprotect(&self, blob: &[u8]) -> Result<Secret, SecretsError> {
        let rest = blob
            .strip_prefix(STAND_IN_MARK)
            .ok_or(SecretsError::Unprotect { code: 13 })?;
        if rest.len() < 4 {
            return Err(SecretsError::Unprotect { code: 13 });
        }
        let (check, mixed) = rest.split_at(4);
        if check != self.check(mixed) {
            return Err(SecretsError::Unprotect { code: 13 });
        }
        Ok(Secret(self.mix(mixed)))
    }
}

/// Reads the database key, or makes it on the first start.
///
/// The key is 32 random bytes. Only its wrapped form reaches the disk, in a small file beside the
/// database. A key file that cannot be read is an error and is left as it is: making a new key
/// would leave the database unreadable for good.
pub fn load_or_create_key(path: &Path, protector: &dyn Protector) -> Result<Secret, SecretsError> {
    match fs::read(path) {
        Ok(blob) => {
            let key = protector.unprotect(&blob).map_err(|error| match error {
                SecretsError::Unprotect { .. } => SecretsError::BadKeyFile {
                    reason: "it could not be unprotected under this Windows account",
                },
                other => other,
            })?;
            if key.len() != KEY_LENGTH {
                return Err(SecretsError::BadKeyFile {
                    reason: "it does not hold a key of 32 bytes",
                });
            }
            Ok(key)
        }
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
            let key = Secret::random(KEY_LENGTH)?;
            let blob = protector.protect(&key)?;
            write_new_file(path, &blob)?;
            Ok(key)
        }
        Err(error) => Err(SecretsError::Io {
            what: "read the database key file",
            kind: error.kind(),
        }),
    }
}

/// Writes a file that did not exist: first under a temporary name, then renamed into place, so a
/// crash never leaves half a key file.
fn write_new_file(path: &Path, content: &[u8]) -> Result<(), SecretsError> {
    let io = |what: &'static str| {
        move |error: std::io::Error| SecretsError::Io {
            what,
            kind: error.kind(),
        }
    };
    if let Some(folder) = path.parent() {
        fs::create_dir_all(folder).map_err(io("make the folder for the database key file"))?;
    }
    let mut temporary = path.as_os_str().to_owned();
    temporary.push(".new");
    let temporary = Path::new(&temporary);
    let written = (|| {
        let mut file = fs::File::create(temporary)?;
        file.write_all(content)?;
        file.sync_all()
    })();
    if let Err(error) = written {
        let _ = fs::remove_file(temporary);
        return Err(io("write the database key file")(error));
    }
    fs::rename(temporary, path).map_err(|error| {
        let _ = fs::remove_file(temporary);
        io("put the database key file in place")(error)
    })
}
