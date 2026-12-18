//! Pairing, device keys and manifests (`docs/ARCHITECTURE.md`, section 11). Nothing here reads a
//! clock, a socket or a file: the core calls these functions and keeps what they return.

mod manifest;
mod pairing;
mod proof;

pub use manifest::{ManifestError, device_info, read_manifest, wire_tier};
pub use pairing::{CODE_LIFETIME_MS, Candidate, Code, Desk, Paired, Pairing, PairingError, Stage};
pub use proof::{check_public_key, choose_version, proof_message, verify_proof};
