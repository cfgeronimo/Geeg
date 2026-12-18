//! The values both sides compute while pairing (`docs/PROTOCOL.md`, section 3).
//!
//! The one-time code and the pairing id go into the hashes as their ASCII text. Fixed vectors for
//! every function are in `protocol/v1/examples/pairing-vectors.json`.

use hmac::{Hmac, KeyInit, Mac};
use sha2::{Digest, Sha256};

/// The characters a one-time code is made of: digits and capitals without 0, 1, I, L and O.
pub const CODE_ALPHABET: &str = "23456789ABCDEFGHJKMNPQRSTUVWXYZ";

/// A one-time code is eight characters.
pub const CODE_LENGTH: usize = 8;

/// The fingerprint of the laptop's certificate: SHA-256 of its DER form.
pub fn fingerprint(certificate_der: &[u8]) -> [u8; 32] {
    Sha256::digest(certificate_der).into()
}

/// The six digits the owner compares on both screens.
///
/// SHA-256 of `geeg-pair-v1`, a zero byte, the fingerprint, the public key and the code. The
/// first four bytes, read as an unsigned big-endian number, modulo 1,000,000.
pub fn check_string(fingerprint: &[u8; 32], public_key_der: &[u8], code: &str) -> String {
    let mut hash = Sha256::new();
    hash.update(b"geeg-pair-v1");
    hash.update([0u8]);
    hash.update(fingerprint);
    hash.update(public_key_der);
    hash.update(code.as_bytes());
    let digest: [u8; 32] = hash.finalize().into();
    let number = u32::from_be_bytes([digest[0], digest[1], digest[2], digest[3]]);
    format!("{:06}", number % 1_000_000)
}

/// What the phone sends in `pair.confirm`, after the owner has seen matching check strings.
///
/// HMAC-SHA-256 over `geeg-pair-confirm-v1`, a zero byte, the fingerprint, the public key and the
/// pairing id. The key is SHA-256 of `geeg-pair-key-v1`, a zero byte and the code.
pub fn keyed_hash(
    fingerprint: &[u8; 32],
    public_key_der: &[u8],
    code: &str,
    pairing_id: &str,
) -> [u8; 32] {
    let mut key = Sha256::new();
    key.update(b"geeg-pair-key-v1");
    key.update([0u8]);
    key.update(code.as_bytes());
    let key: [u8; 32] = key.finalize().into();

    let mut mac = Hmac::<Sha256>::new_from_slice(&key).expect("HMAC takes a key of any length");
    mac.update(b"geeg-pair-confirm-v1");
    mac.update(&[0u8]);
    mac.update(fingerprint);
    mac.update(public_key_der);
    mac.update(pairing_id.as_bytes());
    mac.finalize().into_bytes().into()
}

/// A device's id: the first 16 bytes of SHA-256 of its public key, as 32 hexadecimal characters.
pub fn device_id(public_key_der: &[u8]) -> String {
    let digest: [u8; 32] = Sha256::digest(public_key_der).into();
    digest[..16]
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect()
}
