//! The core's main loop (`docs/ARCHITECTURE.md`, section 4): it takes events, stores each one
//! before anything is done about it, passes it to the orchestrator, and carries out what the
//! orchestrator answers.
//!
//! [`Engine`] is the loop itself, with the clock passed in, so tests drive it with a virtual
//! clock. [`Runtime`] puts an engine behind a lock and on a one-second tick, and hands new log
//! entries to whoever follows.

mod agents;
mod approvals;
mod backup;
mod engine;
mod fake;
mod links;
mod runs;
mod runtime;
mod view;
mod work;

pub use agents::{AgentSetup, DEVICE_SLOTS, MAX_RUNS_LIMIT};

pub use approvals::{ApprovalAsk, ApprovalState, ApprovalView};
pub use backup::{
    BACKUP_FORMAT, BackupFile, BackupInfo, Copying, EXPORT_FORMAT, ExportInfo, Made, Replaced,
    Staged, check_backup, check_export, has_staged, import_export, restore_backup, stage,
    take_staged, wait_for_folder,
};
pub use engine::{Created, Engine, Options, Paths};
pub use links::{LinkId, Opened, Outgoing, Push, Reply};
pub use runs::{
    AgentSettings, AuditView, GrantView, McpServerView, MemoryView, RunView, SpendView, StepView,
    ToolCallView, ToolView,
};
pub use runtime::{CoreHandle, LinkSink, Runtime, Sink};
pub use view::{
    ArtifactGrant, ArtifactOp, ArtifactView, CoreError, DeviceView, ErrorView, LateResultView,
    LedgerView, LogEntry, NewTask, PairingStage, PairingView, TaskView,
};
