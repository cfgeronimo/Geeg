//! The core's main loop (`docs/ARCHITECTURE.md`, section 4): it takes events, stores each one
//! before anything is done about it, passes it to the orchestrator, and carries out what the
//! orchestrator answers.
//!
//! [`Engine`] is the loop itself, with the clock passed in, so tests drive it with a virtual
//! clock. [`Runtime`] puts an engine behind a lock and on a one-second tick, and hands new log
//! entries to whoever follows.

mod engine;
mod fake;
mod runtime;
mod view;

pub use engine::{Created, Engine, Options, Paths};
pub use runtime::{Runtime, Sink};
pub use view::{CoreError, ErrorView, LateResultView, LogEntry, NewTask, TaskView};
