//! The worker's identity: an ECDSA P-256 key (ADR 0008, point 23).
//!
//! The key is kept in a file in the worker's own folder, which only Termux's user can read. The
//! Android Keystore through Termux's API add-on would hold it better; whether that add-on can
//! make P-256 signatures was to be checked on a real phone at Gate 4, and no phone was named for
//! Phase 2 yet. The manifest says `file`, and the laptop shows it.

use std::fmt;
use std::fs;
use std::io;
use std::path::Path;

use geeg_protocol::types::DeviceId;
use p256::ecdsa::signature::Signer;
use p256::ecdsa::{Signature, SigningKey};
use p256::pkcs8::EncodePublicKey;

pub struct Identity {
    key: SigningKey,
    public_key: Vec<u8>,
    device_id: DeviceId,
}

impl fmt::Debug for Identity {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "Identity({}, key ********)", self.device_id)
    }
}

fn invalid(what: &str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, what.to_string())
}

impl Identity {
    /// Reads the key, or makes one on the first start. A key file that cannot be read is an
    /// error and is never replaced: a new key would be a new device, unknown to the laptop.
    pub fn load_or_create(path: &Path) -> io::Result<Identity> {
        let key = match fs::read_to_string(path) {
            Ok(text) => {
                let bytes =
                    decode_hex(text.trim()).ok_or_else(|| invalid("the key file is damaged"))?;
                SigningKey::from_slice(&bytes).map_err(|_| invalid("the key file is damaged"))?
            }
            Err(error) if error.kind() == io::ErrorKind::NotFound => {
                let key = new_key()?;
                write_private(path, &encode_hex(&key.to_bytes()))?;
                key
            }
            Err(error) => return Err(error),
        };
        let public_key = key
            .verifying_key()
            .to_public_key_der()
            .map_err(|_| invalid("the public key could not be written"))?
            .as_bytes()
            .to_vec();
        let device_id = DeviceId::from_public_key(&public_key);
        Ok(Identity {
            key,
            public_key,
            device_id,
        })
    }

    /// The public key as DER SubjectPublicKeyInfo, the point uncompressed: 91 bytes.
    pub fn public_key(&self) -> &[u8] {
        &self.public_key
    }

    pub fn device_id(&self) -> &DeviceId {
        &self.device_id
    }

    /// An ECDSA P-256 signature with SHA-256, in DER form.
    pub fn sign(&self, message: &[u8]) -> Vec<u8> {
        let signature: Signature = self.key.sign(message);
        signature.to_der().as_bytes().to_vec()
    }
}

fn new_key() -> io::Result<SigningKey> {
    // A random 32-byte string is a valid P-256 key in all but a vanishing share of cases.
    for _ in 0..16 {
        let mut bytes = [0u8; 32];
        getrandom::fill(&mut bytes).map_err(|_| invalid("no random bytes from the system"))?;
        if let Ok(key) = SigningKey::from_slice(&bytes) {
            return Ok(key);
        }
    }
    Err(invalid("no key could be made"))
}

/// Writes a file only this user can read.
fn write_private(path: &Path, text: &str) -> io::Result<()> {
    if let Some(folder) = path.parent() {
        fs::create_dir_all(folder)?;
    }
    let temporary = path.with_extension("tmp");
    fs::write(&temporary, text)?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        fs::set_permissions(&temporary, fs::Permissions::from_mode(0o600))?;
    }
    fs::rename(&temporary, path)
}

pub fn encode_hex(bytes: &[u8]) -> String {
    bytes.iter().map(|byte| format!("{byte:02x}")).collect()
}

pub fn decode_hex(text: &str) -> Option<Vec<u8>> {
    if !text.len().is_multiple_of(2) {
        return None;
    }
    (0..text.len())
        .step_by(2)
        .map(|at| u8::from_str_radix(text.get(at..at + 2)?, 16).ok())
        .collect()
}
