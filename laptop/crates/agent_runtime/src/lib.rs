//! The agent loop, context building, checkpoints, compaction, the todo list and run history
//! (`docs/ARCHITECTURE.md`, section 9; ADR 0016).
//!
//! A run is a [`RunState`], moved on one step at a time by [`step`] against a [`Host`]. The
//! state is written after every step, so a run continues from its last step after a restart.
//! The runtime chooses no model: the run names its own, and the host gives the helper roles'.

pub mod prompts;
mod state;
mod step;

pub use state::{Limits, RunState, RunStatus, StepRecord, TodoItem};
pub use step::{Host, SpendDecision, StepOutcome, ToolOutcome, step};
