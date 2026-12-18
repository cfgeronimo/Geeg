//! The core's main loop (`docs/ARCHITECTURE.md`, section 4): it takes events, stores each one
//! before anything is done about it, passes it to the orchestrator, and carries out what the
//! orchestrator answers.
//!
//! [`Engine`] is the loop itself, with the clock passed in, so tests drive it with a virtual
//! clock. [`Runtime`] puts an engine behind a lock and on a one-second tick, and hands new log
//! entries to whoever follows.

mod approvals;
mod engine;
mod fake;
mod links;
mod runtime;
mod view;

pub use approvals::{ApprovalAsk, ApprovalState, ApprovalView};
pub use engine::{Created, Engine, Options, Paths};
pub use links::{LinkId, Opened, Outgoing, Push, Reply};
pub use runtime::{LinkSink, Runtime, Sink};
pub use view::{
    CoreError, DeviceView, ErrorView, LateResultView, LogEntry, NewTask, PairingStage, PairingView,
    TaskView,
};
