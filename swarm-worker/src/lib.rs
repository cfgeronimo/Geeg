//! The worker for swarm phones (`docs/ARCHITECTURE.md`, section 13; ADR 0004).
//!
//! One program inside Termux. It connects to the laptop it is paired with, says what the phone
//! can do, takes the work it is offered when the phone can do it, runs each task in a folder of
//! its own, sends the files a task names back as artifacts, and writes every action to a ledger
//! file that only grows. It listens on no port, holds no model-provider key, uses no root, and
//! keeps to its own folder.

pub mod clock;
pub mod http;
pub mod identity;
pub mod platform;
pub mod runner;
pub mod session;
pub mod store;
pub mod tls;

pub use session::{Worker, WorkerError, WorkerOptions};
