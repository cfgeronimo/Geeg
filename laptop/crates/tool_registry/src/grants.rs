//! Grants, and whether a tool call may run now (ADR 0010).
//!
//! A read-only tool runs without asking. A side-effect tool asks, unless a grant covers it. An
//! answer "once" covers the one call it answered and is no grant. A grant for the session covers
//! that tool in that run only; a grant for a task class covers that tool in every run of that
//! class, until the owner withdraws it.

use geeg_protocol::messages::ToolClass;
use serde::{Deserialize, Serialize};

use crate::registry::ToolDef;

/// How far a grant reaches.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "scope", rename_all = "snake_case")]
pub enum GrantScope {
    /// One agent run: the session it was given in.
    Session { run_id: String },
    /// Every run of a task class.
    TaskClass { task_class: String },
}

/// A standing grant.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Grant {
    pub id: String,
    pub tool: String,
    pub scope: GrantScope,
    /// The answer that made it.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub approval_id: Option<String>,
    pub created_at: i64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub withdrawn_at: Option<i64>,
}

impl Grant {
    /// Whether this grant lets `tool` run in the run `run_id`, of the task class `task_class`.
    pub fn covers(&self, tool: &str, run_id: &str, task_class: &str) -> bool {
        self.withdrawn_at.is_none()
            && self.tool == tool
            && match &self.scope {
                GrantScope::Session { run_id: granted } => granted == run_id,
                GrantScope::TaskClass {
                    task_class: granted,
                } => granted == task_class,
            }
    }
}

/// Whether a call may run.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Permission {
    /// It runs: read-only, or covered by the grant named.
    Run { grant: Option<String> },
    /// It waits for the owner's answer.
    Ask,
    /// The tool is switched off.
    Off,
}

/// Decides for one call of `tool` in run `run_id` of task class `task_class`.
pub fn decide(tool: &ToolDef, run_id: &str, task_class: &str, grants: &[Grant]) -> Permission {
    if !tool.enabled {
        return Permission::Off;
    }
    decide_class(tool.class, &tool.name, run_id, task_class, grants)
}

/// The same, for something that is no tool of the registry, such as a spend past a cap.
pub fn decide_class(
    class: ToolClass,
    name: &str,
    run_id: &str,
    task_class: &str,
    grants: &[Grant],
) -> Permission {
    match class {
        ToolClass::ReadOnly => Permission::Run { grant: None },
        ToolClass::SideEffect => grants
            .iter()
            .find(|grant| grant.covers(name, run_id, task_class))
            .map_or(Permission::Ask, |grant| Permission::Run {
                grant: Some(grant.id.clone()),
            }),
    }
}
