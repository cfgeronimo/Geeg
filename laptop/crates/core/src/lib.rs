//! The core's main loop (`docs/ARCHITECTURE.md`, section 4): it takes events, stores each one
//! before anything is done about it, passes it to the orchestrator, and carries out what the
//! orchestrator answers.
//!
//! [`Engine`] is the loop itself, with the clock passed in, so tests drive it with a virtual
//! clock.

mod engine;
mod fake;
mod view;

pub use engine::{Created, Engine, Options, Paths};
pub use view::{CoreError, ErrorView, LogEntry, NewTask, TaskView};
