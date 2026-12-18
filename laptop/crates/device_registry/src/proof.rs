//! The proof a device gives to open a session (`docs/PROTOCOL.md`, section 4).

use geeg_protocol::messages::VERSION;
use geeg_protocol::types::DeviceId;
use p256::ecdsa::signature::Verifier;
use p256::ecdsa::{Signature, VerifyingKey};
use p256::pkcs8::{DecodePublicKey, EncodePublicKey};

/// What a proof starts with, so that a signature made for anything else can never pass as one.
const PROOF_LABEL: &[u8] = b"geeg-proof-v1";

/// The bytes a device signs: the label, a zero byte, the challenge, the laptop certificate's
/// fingerprint, the device's id as its 32 ASCII characters, and the version as four bytes,
/// big-endian. Every part has a fixed length, so no two different inputs give the same bytes.
pub fn proof_message(
    nonce: &[u8; 32],
    fingerprint: &[u8; 32],
    device_id: &DeviceId,
    version: u32,
) -> Vec<u8> {
    let mut message = Vec::with_capacity(PROOF_LABEL.len() + 1 + 32 + 32 + 32 + 4);
    message.extend_from_slice(PROOF_LABEL);
    message.push(0);
    message.extend_from_slice(nonce);
    message.extend_from_slice(fingerprint);
    message.extend_from_slice(device_id.as_str().as_bytes());
    message.extend_from_slice(&version.to_be_bytes());
    message
}

/// Reads a P-256 public key from DER SubjectPublicKeyInfo. Only the one standard form is taken,
/// with the point uncompressed: a device's id is a hash of these bytes, so one key must not
/// have two forms.
fn read_key(public_key_der: &[u8]) -> Option<VerifyingKey> {
    let key = VerifyingKey::from_public_key_der(public_key_der).ok()?;
    let standard = key.to_public_key_der().ok()?;
    (standard.as_bytes() == public_key_der).then_some(key)
}

/// Whether the bytes are a P-256 public key in the form the laptop stores.
pub fn check_public_key(public_key_der: &[u8]) -> bool {
    read_key(public_key_der).is_some()
}

/// Checks a session proof: an ECDSA P-256 signature with SHA-256, in DER form, over
/// [`proof_message`], made by the key the laptop stored at pairing.
pub fn verify_proof(
    public_key_der: &[u8],
    nonce: &[u8; 32],
    fingerprint: &[u8; 32],
    device_id: &DeviceId,
    version: u32,
    signature_der: &[u8],
) -> bool {
    let Some(key) = read_key(public_key_der) else {
        return false;
    };
    let Ok(signature) = Signature::from_der(signature_der) else {
        return false;
    };
    let message = proof_message(nonce, fingerprint, device_id, version);
    key.verify(&message, &signature).is_ok()
}

/// The highest version both sides speak, if there is one.
pub fn choose_version(offered: &[u32]) -> Option<u32> {
    offered
        .iter()
        .copied()
        .filter(|version| *version == VERSION)
        .max()
}
