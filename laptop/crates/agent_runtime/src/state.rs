//! A run's state: everything it needs to go on after a restart. It is written after every step,
//! so it is also the run's checkpoint.

use geeg_model_gateway::{Message, Part, Role, RoleSetting, ToolCall, ToolSpec, Usage};
use geeg_protocol::types::{Millis, TaskId};
use serde::{Deserialize, Serialize};

/// One step of the todo list.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct TodoItem {
    pub text: String,
    pub done: bool,
}

/// What stops a run.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Limits {
    /// The most calls of the run's own model.
    pub max_turns: u32,
    /// When the run must have ended, on the laptop's clock.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub deadline_at: Option<Millis>,
    /// What the run may spend, with its subagents, before the owner is asked.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub budget_micros: Option<u64>,
    /// When the conversation is estimated at more tokens than this, it is compacted.
    pub compact_at_tokens: u64,
}

impl Default for Limits {
    fn default() -> Limits {
        Limits {
            max_turns: 40,
            deadline_at: None,
            budget_micros: None,
            compact_at_tokens: 120_000,
        }
    }
}

/// How a run stands.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "state", rename_all = "snake_case")]
pub enum RunStatus {
    Running,
    /// The model finished. The summary is its final answer.
    Done {
        summary: String,
    },
    /// The run stopped short.
    Failed {
        /// One of the protocol's error codes, by name.
        code: String,
        message: String,
        retryable: bool,
    },
}

impl RunStatus {
    pub fn is_over(&self) -> bool {
        !matches!(self, RunStatus::Running)
    }
}

/// Everything a run is.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct RunState {
    pub run_id: String,
    pub task_id: TaskId,
    pub attempt: u32,
    /// `agent` for a task of its own, `subagent` for a child.
    pub role: Role,
    /// The model it runs on, fixed when it starts.
    pub setting: RoleSetting,
    /// True when no setting was made and the default of ADR 0009 was used.
    pub setting_was_default: bool,
    /// 0 for a task of its own, 1 for its subagent, 2 for theirs.
    pub depth: u32,
    pub task_class: String,
    pub prompt_version: String,
    /// What the run was asked, as its first message said it. A compaction starts from this.
    pub task_text: String,
    /// Fixed for the whole run, as are the tools: the provider binds its thinking to them.
    pub system: String,
    pub tools: Vec<ToolSpec>,
    /// The conversation since the last compaction. Every step is also in the database.
    pub messages: Vec<Message>,
    pub todo: Vec<TodoItem>,
    /// Calls of the run's own model.
    pub turns: u32,
    /// Every model call of the run: its own, the planner's and the compactor's.
    pub usage: Usage,
    pub cost_micros: u64,
    pub compactions: u32,
    /// How many steps were recorded.
    pub steps: u32,
    /// The tool calls of the last reply that are not answered yet.
    #[serde(default)]
    pub pending: Vec<ToolCall>,
    /// The results gathered so far for those calls.
    #[serde(default)]
    pub results: Vec<Part>,
    pub planned: bool,
    /// The memory entries the run was given: their ids, and their titles and texts.
    #[serde(default)]
    pub memory_read: Vec<String>,
    #[serde(default)]
    pub memory_given: Vec<(String, String)>,
    pub limits: Limits,
    pub status: RunStatus,
    pub started_at: Millis,
}

impl RunState {
    /// The final answer, once the run is done.
    pub fn summary(&self) -> Option<&str> {
        match &self.status {
            RunStatus::Done { summary } => Some(summary),
            _ => None,
        }
    }
}

/// One step as it is kept in the database: what the run did, never replaced by a compaction.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct StepRecord {
    pub step: u32,
    pub at: Millis,
    /// `plan`, `model`, `tool`, `tools`, `compaction` or `end`.
    pub kind: String,
    pub body: serde_json::Value,
}
