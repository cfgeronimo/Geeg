//! Model-provider keys on the laptop (hard rule 8; ADR 0009, point 10): each is a DPAPI blob in
//! a file of its own, in the app's data folder. Nothing else in the app holds a key at rest.

use std::fs;
use std::path::{Path, PathBuf};
use std::sync::Arc;

use crate::{Protector, Secret, SecretsError};

/// The keys of the providers, one file each.
#[derive(Clone)]
pub struct ProviderKeys {
    dir: PathBuf,
    protector: Arc<dyn Protector>,
}

impl std::fmt::Debug for ProviderKeys {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("ProviderKeys")
            .field("dir", &self.dir)
            .finish_non_exhaustive()
    }
}

/// Whether a text has the shape of a key for this provider. It says nothing of whether the key
/// works; the provider does that.
pub fn looks_like_key(provider: &str, key: &str) -> bool {
    let plain = key.len() >= 20
        && key.len() <= 512
        && key
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, '-' | '_' | '.'));
    plain
        && match provider {
            "anthropic" => key.starts_with("sk-ant-"),
            "openai" | "deepseek" => key.starts_with("sk-"),
            _ => false,
        }
}

impl ProviderKeys {
    pub fn new(dir: &Path, protector: Arc<dyn Protector>) -> ProviderKeys {
        ProviderKeys {
            dir: dir.to_path_buf(),
            protector,
        }
    }

    fn path(&self, provider: &str) -> Result<PathBuf, SecretsError> {
        if provider.is_empty() || !provider.chars().all(|c| c.is_ascii_lowercase()) {
            return Err(SecretsError::BadKeyFile {
                reason: "a provider is named in lowercase letters",
            });
        }
        Ok(self.dir.join(format!("{provider}.key")))
    }

    /// Whether a key is kept for the provider.
    pub fn has(&self, provider: &str) -> bool {
        self.path(provider).is_ok_and(|path| path.is_file())
    }

    /// The provider's key, unwrapped, when one is kept.
    pub fn load(&self, provider: &str) -> Result<Option<Secret>, SecretsError> {
        let path = self.path(provider)?;
        match fs::read(&path) {
            Ok(blob) => self.protector.unprotect(&blob).map(Some),
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(None),
            Err(error) => Err(SecretsError::Io {
                what: "read a provider's key",
                kind: error.kind(),
            }),
        }
    }

    /// Keeps a key for the provider, in place of any it had. Only the wrapped form reaches the
    /// disk, written to a new file that then takes the old one's place.
    pub fn store(&self, provider: &str, key: &Secret) -> Result<(), SecretsError> {
        let path = self.path(provider)?;
        let blob = self.protector.protect(key)?;
        fs::create_dir_all(&self.dir).map_err(|error| SecretsError::Io {
            what: "make the folder of provider keys",
            kind: error.kind(),
        })?;
        let temporary = path.with_extension("key.tmp");
        fs::write(&temporary, &blob).map_err(|error| SecretsError::Io {
            what: "write a provider's key",
            kind: error.kind(),
        })?;
        fs::rename(&temporary, &path).map_err(|error| SecretsError::Io {
            what: "put a provider's key in place",
            kind: error.kind(),
        })
    }

    /// Forgets the provider's key. False when none was kept.
    pub fn remove(&self, provider: &str) -> Result<bool, SecretsError> {
        let path = self.path(provider)?;
        match fs::remove_file(&path) {
            Ok(()) => Ok(true),
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(false),
            Err(error) => Err(SecretsError::Io {
                what: "delete a provider's key",
                kind: error.kind(),
            }),
        }
    }
}
