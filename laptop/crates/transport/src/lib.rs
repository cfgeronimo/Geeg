//! The TLS listener and its certificate (`docs/ARCHITECTURE.md`, section 11; ADR 0008).
//!
//! The transport carries frames and bytes and decides nothing: every message of a phone goes to
//! the core as text, and what the core answers goes back. Artifacts travel over HTTPS on the same
//! port, once the core has said who may send or fetch which. Discovery arrives later.

mod artifacts;
mod identity;
mod listener;

use std::fmt;

pub use artifacts::{ARTIFACT_PATH, REQUEST_MAX};
pub use identity::Identity;
pub use listener::{Bind, DEFAULT_PORT, Limits, Listener, SESSION_PATH};

/// What can go wrong with the listener. No message repeats a key.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum TransportError {
    /// Another program has the port. The listener does not pick another one by itself.
    PortTaken {
        port: u16,
    },
    /// The certificate is there, but its key is missing or cannot be unwrapped under this
    /// Windows account. Phones paired with it cannot be served.
    KeyUnreadable,
    Tls(String),
    Io {
        what: &'static str,
        kind: std::io::ErrorKind,
    },
}

impl fmt::Display for TransportError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            TransportError::PortTaken { port } => write!(
                f,
                "Port {port} is in use by another program. Phones cannot connect until it is free."
            ),
            TransportError::KeyUnreadable => f.write_str(
                "The key of this laptop's certificate cannot be read under this Windows account. \
                 Phones cannot connect.",
            ),
            TransportError::Tls(what) => write!(f, "The secure listener could not start: {what}."),
            TransportError::Io { what, kind } => write!(f, "Could not {what}: {kind}."),
        }
    }
}

impl std::error::Error for TransportError {}
