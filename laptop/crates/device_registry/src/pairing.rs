//! Pairing a device, once (`docs/PROTOCOL.md`, section 3; ADR 0008).
//!
//! The [`Desk`] holds the one pairing that may be open. It is told the time and never reads a
//! clock, and it makes neither the code nor the pairing id itself, so tests can fix both.

use std::fmt;

use geeg_protocol::messages::{Manifest, WireTier};
use geeg_protocol::pairing::{self, CODE_ALPHABET, CODE_LENGTH};
use geeg_protocol::types::{DeviceId, Millis};
use serde_json::Value;
use uuid::Uuid;

use crate::manifest::read_manifest;
use crate::proof::check_public_key;

/// A one-time code is valid for five minutes. The whole exchange must end within them.
pub const CODE_LIFETIME_MS: Millis = 300_000;

/// The one-time code the laptop shows and the owner types into the phone. It is never sent.
#[derive(Clone, PartialEq, Eq)]
pub struct Code(String);

impl Code {
    /// A new code from the operating system's random source, every character equally likely.
    pub fn random() -> Code {
        let alphabet = CODE_ALPHABET.as_bytes();
        // The largest multiple of the alphabet's length that fits in a byte. A byte at or above
        // it is thrown away, so no character is more likely than another.
        let limit = (256 / alphabet.len()) * alphabet.len();
        let mut text = String::with_capacity(CODE_LENGTH);
        while text.len() < CODE_LENGTH {
            let mut bytes = [0u8; 16];
            getrandom::fill(&mut bytes).expect("the operating system gives random bytes");
            for byte in bytes {
                if usize::from(byte) < limit && text.len() < CODE_LENGTH {
                    text.push(char::from(alphabet[usize::from(byte) % alphabet.len()]));
                }
            }
        }
        Code(text)
    }

    /// Reads a code: exactly eight characters of the code alphabet.
    pub fn from_text(text: &str) -> Option<Code> {
        let well_formed =
            text.len() == CODE_LENGTH && text.chars().all(|c| CODE_ALPHABET.contains(c));
        well_formed.then(|| Code(text.to_string()))
    }

    pub fn as_str(&self) -> &str {
        &self.0
    }
}

/// The code is on the owner's screen and nowhere else, so it is not printed by accident.
impl fmt::Debug for Code {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("Code(********)")
    }
}

/// How far a pairing has come.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Stage {
    /// The code is shown. No phone has answered yet.
    Waiting,
    /// A phone answered. Both screens show the check string and the owner compares them.
    Compare,
    /// The owner confirmed on the laptop. The phone's keyed hash is awaited.
    Confirmed,
}

/// The phone that answered an open pairing.
#[derive(Clone, Debug, PartialEq)]
pub struct Candidate {
    pub pairing_id: Uuid,
    pub device_id: DeviceId,
    /// The phone's public key as DER SubjectPublicKeyInfo.
    pub public_key: Vec<u8>,
    pub manifest: Manifest,
    /// The manifest as the phone sent it.
    pub manifest_json: Value,
    /// The six digits the owner compares on both screens.
    pub check_string: String,
    /// The fingerprint of the certificate the laptop showed this phone.
    fingerprint: [u8; 32],
}

/// The one pairing that is open.
#[derive(Clone, Debug)]
pub struct Pairing {
    code: Code,
    /// The tier the owner chose for the device.
    pub tier: WireTier,
    pub opened_at: Millis,
    /// From this moment on the code is no longer valid.
    pub expires_at: Millis,
    candidate: Option<Candidate>,
    laptop_confirmed: bool,
}

impl Pairing {
    pub fn stage(&self) -> Stage {
        match (&self.candidate, self.laptop_confirmed) {
            (None, _) => Stage::Waiting,
            (Some(_), false) => Stage::Compare,
            (Some(_), true) => Stage::Confirmed,
        }
    }

    pub fn code(&self) -> &Code {
        &self.code
    }

    pub fn candidate(&self) -> Option<&Candidate> {
        self.candidate.as_ref()
    }
}

/// Why a step of pairing was refused.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum PairingError {
    /// Only one pairing can be open at a time.
    AlreadyOpen,
    NoneOpen,
    /// The five minutes ran out.
    Expired,
    /// Another phone already answered this pairing.
    Taken,
    /// The public key is not a P-256 key in its standard form.
    BadPublicKey,
    /// The manifest is about another device than the key.
    WrongDeviceId,
    BadManifest,
    /// The owner confirmed before any phone showed a check string.
    NotCompared,
    /// The phone sent its keyed hash before the owner confirmed on the laptop.
    NotConfirmed,
    /// The phone named another pairing.
    WrongPairing,
    /// The keyed hash is wrong: the phone does not know the code.
    WrongHash,
}

impl PairingError {
    /// Whether this failure closes the pairing and uses up its code.
    pub fn ends_pairing(&self) -> bool {
        matches!(
            self,
            PairingError::Expired
                | PairingError::NotConfirmed
                | PairingError::WrongPairing
                | PairingError::WrongHash
        )
    }
}

impl fmt::Display for PairingError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(match self {
            PairingError::AlreadyOpen => "A pairing is already open. Finish or cancel it first.",
            PairingError::NoneOpen => "No pairing is open.",
            PairingError::Expired => "The code ran out. Pair again with a new code.",
            PairingError::Taken => "Another device already answered this pairing.",
            PairingError::BadPublicKey => "The device's key could not be read.",
            PairingError::WrongDeviceId => "The device's manifest does not belong to its key.",
            PairingError::BadManifest => "The device's manifest is not valid.",
            PairingError::NotCompared => "No device has answered yet.",
            PairingError::NotConfirmed => {
                "The device confirmed before the laptop did. Pair again with a new code."
            }
            PairingError::WrongPairing => {
                "The device answered another pairing. Pair again with a new code."
            }
            PairingError::WrongHash => {
                "The code typed on the device was wrong. Pair again with a new code."
            }
        })
    }
}

impl std::error::Error for PairingError {}

/// What a finished pairing gives the laptop to store.
#[derive(Clone, Debug, PartialEq)]
pub struct Paired {
    pub device_id: DeviceId,
    pub public_key: Vec<u8>,
    pub tier: WireTier,
    pub manifest: Manifest,
    pub manifest_json: Value,
}

/// Holds the one open pairing.
#[derive(Debug, Default)]
pub struct Desk {
    open: Option<Pairing>,
}

impl Desk {
    /// Opens a pairing with a code the owner is about to see.
    pub fn open(
        &mut self,
        now: Millis,
        tier: WireTier,
        code: Code,
    ) -> Result<&Pairing, PairingError> {
        self.expire(now);
        if self.open.is_some() {
            return Err(PairingError::AlreadyOpen);
        }
        Ok(self.open.insert(Pairing {
            code,
            tier,
            opened_at: now,
            expires_at: now.saturating_add(CODE_LIFETIME_MS),
            candidate: None,
            laptop_confirmed: false,
        }))
    }

    /// The open pairing, if there is one and its time is not up.
    pub fn current(&mut self, now: Millis) -> Option<&Pairing> {
        self.expire(now);
        self.open.as_ref()
    }

    /// Closes the open pairing if its time is up. True when it did.
    pub fn expire(&mut self, now: Millis) -> bool {
        let ran_out = self
            .open
            .as_ref()
            .is_some_and(|pairing| now >= pairing.expires_at);
        if ran_out {
            self.open = None;
        }
        ran_out
    }

    /// A phone answered: `pair.start`. The laptop works out the check string to show.
    ///
    /// A start that cannot be read leaves the pairing open, so a stranger on the network cannot
    /// close it with nonsense. `pairing_id` is used only when this is the first start.
    pub fn start(
        &mut self,
        now: Millis,
        fingerprint: &[u8; 32],
        public_key_der: &[u8],
        manifest: &Value,
        pairing_id: Uuid,
    ) -> Result<&Candidate, PairingError> {
        let pairing = self.live(now)?;
        if !check_public_key(public_key_der) {
            return Err(PairingError::BadPublicKey);
        }
        let read = read_manifest(manifest).map_err(|_| PairingError::BadManifest)?;
        let device_id = DeviceId::from_public_key(public_key_der);
        if read.device_id != device_id {
            return Err(PairingError::WrongDeviceId);
        }
        match &pairing.candidate {
            Some(first) if first.public_key != public_key_der => Err(PairingError::Taken),
            // The same phone sent its start again: it gets the pairing it already has.
            Some(_) => Ok(pairing.candidate.as_ref().expect("checked just above")),
            None => {
                let check_string =
                    pairing::check_string(fingerprint, public_key_der, pairing.code.as_str());
                Ok(pairing.candidate.insert(Candidate {
                    pairing_id,
                    device_id,
                    public_key: public_key_der.to_vec(),
                    manifest: read,
                    manifest_json: manifest.clone(),
                    check_string,
                    fingerprint: *fingerprint,
                }))
            }
        }
    }

    /// The owner says on the laptop that the two check strings match. Returns the pairing id to
    /// send in `pair.laptop_confirmed`.
    pub fn confirm_on_laptop(&mut self, now: Millis) -> Result<Uuid, PairingError> {
        let pairing = self.live(now)?;
        let Some(candidate) = &pairing.candidate else {
            return Err(PairingError::NotCompared);
        };
        pairing.laptop_confirmed = true;
        Ok(candidate.pairing_id)
    }

    /// The phone's `pair.confirm`. Right or wrong, it closes the pairing: a code is for one use.
    pub fn finish(
        &mut self,
        now: Millis,
        pairing_id: Uuid,
        keyed_hash_hex: &str,
    ) -> Result<Paired, PairingError> {
        self.live(now)?;
        let pairing = self.open.take().expect("live() found it");
        let Some(candidate) = pairing.candidate else {
            return Err(PairingError::NotConfirmed);
        };
        if !pairing.laptop_confirmed {
            return Err(PairingError::NotConfirmed);
        }
        if candidate.pairing_id != pairing_id {
            return Err(PairingError::WrongPairing);
        }
        let expected = pairing::keyed_hash(
            &candidate.fingerprint,
            &candidate.public_key,
            pairing.code.as_str(),
            &candidate.pairing_id.to_string(),
        );
        if !same_bytes(&expected, &from_hex(keyed_hash_hex)) {
            return Err(PairingError::WrongHash);
        }
        Ok(Paired {
            device_id: candidate.device_id,
            public_key: candidate.public_key,
            tier: pairing.tier,
            manifest: candidate.manifest,
            manifest_json: candidate.manifest_json,
        })
    }

    /// Closes the open pairing: a "no" on either screen, or its connection went away. True when
    /// there was one.
    pub fn cancel(&mut self) -> bool {
        self.open.take().is_some()
    }

    /// The open pairing, or why there is none.
    fn live(&mut self, now: Millis) -> Result<&mut Pairing, PairingError> {
        if self.expire(now) {
            return Err(PairingError::Expired);
        }
        self.open.as_mut().ok_or(PairingError::NoneOpen)
    }
}

/// Reads lowercase or uppercase hexadecimal. Anything else gives no bytes, which match nothing.
fn from_hex(text: &str) -> Vec<u8> {
    if !text.len().is_multiple_of(2) || !text.bytes().all(|b| b.is_ascii_hexdigit()) {
        return Vec::new();
    }
    (0..text.len())
        .step_by(2)
        .filter_map(|at| u8::from_str_radix(&text[at..at + 2], 16).ok())
        .collect()
}

/// Compares without stopping at the first difference, so the time taken says nothing about
/// how much of a guess was right.
fn same_bytes(expected: &[u8; 32], given: &[u8]) -> bool {
    if given.len() != expected.len() {
        return false;
    }
    expected
        .iter()
        .zip(given)
        .fold(0u8, |difference, (a, b)| difference | (a ^ b))
        == 0
}
