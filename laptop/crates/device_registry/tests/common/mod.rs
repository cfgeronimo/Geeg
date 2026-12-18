//! Shared by the tests: fixed keys, the examples, and a manifest for any key.
#![allow(dead_code)]

use std::fs;
use std::path::PathBuf;

use geeg_protocol::messages::decode_base64;
use geeg_protocol::pairing;
use p256::ecdsa::signature::Signer;
use p256::ecdsa::{Signature, SigningKey};
use p256::pkcs8::EncodePublicKey;
use serde_json::Value;

pub fn examples() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../../protocol/v1/examples")
}

pub fn json(relative: &str) -> Value {
    let path = examples().join(relative);
    let text = fs::read_to_string(&path).unwrap_or_else(|e| panic!("{}: {e}", path.display()));
    serde_json::from_str(&text).unwrap()
}

pub fn hex(text: &str) -> Vec<u8> {
    (0..text.len())
        .step_by(2)
        .map(|at| u8::from_str_radix(&text[at..at + 2], 16).unwrap())
        .collect()
}

pub fn hex32(text: &str) -> [u8; 32] {
    hex(text).try_into().unwrap()
}

pub fn to_hex(bytes: &[u8]) -> String {
    bytes.iter().map(|byte| format!("{byte:02x}")).collect()
}

/// A test key. The same seed gives the same key.
pub fn key(seed: u8) -> SigningKey {
    SigningKey::from_slice(&[seed; 32]).unwrap()
}

/// The key's public half as DER SubjectPublicKeyInfo.
pub fn public_der(key: &SigningKey) -> Vec<u8> {
    key.verifying_key()
        .to_public_key_der()
        .unwrap()
        .as_bytes()
        .to_vec()
}

pub fn sign(key: &SigningKey, message: &[u8]) -> Vec<u8> {
    let signature: Signature = key.sign(message);
    signature.to_der().as_bytes().to_vec()
}

/// The bridge example's manifest, for the device that owns `public_key`.
pub fn manifest_for(public_key: &[u8]) -> Value {
    let mut manifest = json("valid/manifest.bridge.json");
    manifest["device_id"] = Value::String(pairing::device_id(public_key));
    manifest
}

/// The first pairing vector: fingerprint, public key, code, pairing id, check string, keyed hash.
pub struct Vector {
    pub fingerprint: [u8; 32],
    pub public_key: Vec<u8>,
    pub code: String,
    pub pairing_id: String,
    pub check_string: String,
    pub keyed_hash: String,
}

pub fn vector(index: usize) -> Vector {
    let file = json("pairing-vectors.json");
    let v = &file["vectors"][index];
    Vector {
        fingerprint: hex32(v["fingerprint"].as_str().unwrap()),
        public_key: decode_base64(v["public_key"].as_str().unwrap()).unwrap(),
        code: v["code"].as_str().unwrap().to_string(),
        pairing_id: v["pairing_id"].as_str().unwrap().to_string(),
        check_string: v["check_string"].as_str().unwrap().to_string(),
        keyed_hash: v["keyed_hash"].as_str().unwrap().to_string(),
    }
}
