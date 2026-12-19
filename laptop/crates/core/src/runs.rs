//! The engine's side of agent runs (`docs/ARCHITECTURE.md`, sections 9, 10 and 14; ADR 0016):
//! starting and resuming runs, deciding each tool call (approvals, grants, audit), checking and
//! recording spend, checkpoints, subagents, work for phones, harness memory, the tool registry,
//! MCP servers, settings, and the views the screens read.

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

use geeg_agent_runtime::{
    Limits, RunState, RunStatus, SpendDecision, StepRecord, TodoItem, ToolOutcome, prompts,
};
use geeg_model_gateway::{
    Message, ModelReply, Price, PriceTable, Provider, Role, RoleSetting, ToolCall, ToolSpec, Usage,
    default_role, format_micros,
};
use geeg_orchestrator::{Effect, Event, Outcome, ResultReport, Task};
use geeg_protocol::messages::{ApprovalScope, ToolClass};
use geeg_protocol::schema::{self, Schema};
use geeg_protocol::types::{
    Action, ArtifactPolicy, ArtifactRef, Budget, Envelope, ErrorCode, Inputs, Millis, Origin,
    ProtocolError, Requirement, State, TaskId, TaskKind,
};
use geeg_storage::{
    ArtifactRow, GrantRow, McpServerRow, MemoryRow, RunRow, RunStepRow, SpawnRow, SpendRow,
    StorageError, ToolCallRow,
};
use geeg_tool_registry::registry::{
    AGENT_COLLECT, AGENT_SPAWN, MEMORY_SEARCH, MEMORY_WRITE, SHELL_RUN, WORKER_COLLECT,
    WORKER_DISPATCH, spend_tool,
};
use geeg_tool_registry::{
    Grant, GrantScope, McpError, McpServerConfig, McpTool, Permission, ToolDef, ToolSource,
    Workspace, builtin_tools, decide, decide_class, warnings,
};
use serde::{Deserialize, Serialize};
use serde_json::{Map, Value, json};
use sha2::{Digest, Sha256};
use uuid::Uuid;

use crate::agents::{Authorized, CHILDREN_AT_ONCE, MAX_RUNS_LIMIT, RunThread, start_mcp};
use crate::approvals::{ApprovalAsk, ApprovalState, ApprovalView};
use crate::engine::Engine;
use crate::runtime::CoreHandle;
use crate::view::CoreError;

/// The settings of agent runs, kept together as one setting.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct AgentSettings {
    /// The roles the owner set. A role left out uses its default (ADR 0009).
    #[serde(default)]
    pub roles: BTreeMap<Role, RoleSetting>,
    pub prices: PriceTable,
    /// Micro-dollars a provider may cost in a day before the owner is asked.
    #[serde(default)]
    pub daily_caps: BTreeMap<Provider, u64>,
    pub max_turns: u32,
    pub compact_at_tokens: u64,
    /// A folder for the runs of a task class. A class left out gets one in the app's folder.
    #[serde(default)]
    pub workspaces: BTreeMap<String, String>,
    /// Runs of tasks of their own that may be active at once. Subagents do not count.
    pub max_runs: u32,
}

impl Default for AgentSettings {
    fn default() -> AgentSettings {
        AgentSettings {
            roles: BTreeMap::new(),
            prices: PriceTable::anthropic_2026_12_18(),
            daily_caps: BTreeMap::from([(Provider::Anthropic, 1_000_000)]),
            max_turns: 40,
            compact_at_tokens: 120_000,
            workspaces: BTreeMap::new(),
            max_runs: 2,
        }
    }
}

impl AgentSettings {
    pub fn cap(&self, provider: Provider) -> u64 {
        self.daily_caps.get(&provider).copied().unwrap_or(1_000_000)
    }
}

/// The key of the setting that holds [`AgentSettings`].
pub(crate) const SETTINGS_KEY: &str = "agents";

/// What a model call on its way may cost at worst. It counts against the day's cap until the
/// call's real cost is recorded, so runs that check at the same moment cannot pass the cap
/// together.
pub(crate) struct SpendHeld {
    pub provider: String,
    pub day: String,
    pub micros: u64,
}

/// One step of a run, for the run view.
#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct StepView {
    pub step: u32,
    pub at: Millis,
    pub kind: String,
    pub body: Value,
}

/// One tool call, for the run view.
#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct ToolCallView {
    pub id: String,
    pub call_id: String,
    pub tool: String,
    pub class: String,
    pub arguments: Value,
    pub warnings: Vec<String>,
    pub state: String,
    pub approval_id: Option<String>,
    pub grant_id: Option<String>,
    pub result: Option<String>,
    pub is_error: bool,
    pub created_at: Millis,
    pub started_at: Option<Millis>,
    pub ended_at: Option<Millis>,
}

/// A memory entry.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct MemoryView {
    pub id: String,
    pub scope: String,
    pub scope_key: String,
    pub title: String,
    pub body: String,
    pub source_run_id: Option<String>,
    pub created_at: Millis,
    pub updated_at: Millis,
}

impl MemoryView {
    fn of(row: MemoryRow) -> MemoryView {
        MemoryView {
            id: row.id,
            scope: row.scope,
            scope_key: row.scope_key,
            title: row.title,
            body: row.body,
            source_run_id: row.source_run_id,
            created_at: row.created_at,
            updated_at: row.updated_at,
        }
    }
}

/// An agent run, as the run view shows it.
#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct RunView {
    pub run_id: String,
    pub task_id: TaskId,
    pub attempt: u32,
    pub role: String,
    pub provider: String,
    pub model: String,
    pub effort: Option<String>,
    pub setting_was_default: bool,
    pub prompt_version: String,
    pub settings_hash: String,
    pub depth: u32,
    pub workspace: String,
    pub status: RunStatus,
    pub turns: u32,
    pub max_turns: u32,
    pub input_tokens: u64,
    pub output_tokens: u64,
    pub cost_micros: u64,
    pub budget_micros: Option<u64>,
    pub todo: Vec<TodoItem>,
    pub compactions: u32,
    pub memory: Vec<MemoryView>,
    pub steps: Vec<StepView>,
    pub tool_calls: Vec<ToolCallView>,
    /// The text of the reply that is arriving now.
    pub live_text: String,
    pub started_at: Millis,
    pub updated_at: Millis,
    pub ended_at: Option<Millis>,
}

/// A standing grant.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct GrantView {
    pub id: String,
    pub tool: String,
    pub scope: String,
    pub scope_key: String,
    pub approval_id: Option<String>,
    pub created_at: Millis,
    pub withdrawn_at: Option<Millis>,
}

/// A tool of the registry.
#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct ToolView {
    pub name: String,
    pub description: String,
    pub class: ToolClass,
    pub class_set_by_owner: bool,
    pub enabled: bool,
    /// `builtin`, or the MCP server's name.
    pub source: String,
    pub server_says_read_only: bool,
}

/// An MCP server, with its pin and how it fared.
#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct McpServerView {
    pub name: String,
    pub command: String,
    pub args: Vec<String>,
    pub pinned_version: String,
    pub enabled: bool,
    pub state: String,
    pub detail: Option<String>,
    pub tools: Vec<String>,
}

/// One row of the audit log.
#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct AuditView {
    pub seq: i64,
    pub at: Millis,
    pub actor: String,
    pub action: String,
    pub subject: Option<String>,
    pub detail: Value,
}

/// What the providers cost today, against their caps.
#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct SpendView {
    pub day: String,
    pub today_micros: BTreeMap<String, u64>,
    pub caps_micros: BTreeMap<String, u64>,
}

/// The laptop's own date for a moment.
pub(crate) fn local_day(now: Millis) -> String {
    use chrono::TimeZone;
    chrono::Local
        .timestamp_millis_opt(now)
        .single()
        .map_or_else(
            || "1970-01-01".to_string(),
            |at| at.format("%Y-%m-%d").to_string(),
        )
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|byte| format!("{byte:02x}")).collect()
}

/// A name for a folder, from a task class: letters, digits, `-` and `_`.
fn folder_name(class: &str) -> String {
    let clean: String = class
        .chars()
        .map(|c| {
            if c.is_ascii_alphanumeric() || c == '-' || c == '_' {
                c
            } else {
                '_'
            }
        })
        .take(60)
        .collect();
    if clean.is_empty() {
        "manual".to_string()
    } else {
        clean
    }
}

fn error_code(name: &str) -> ErrorCode {
    ErrorCode::ALL
        .into_iter()
        .find(|code| code.as_str() == name)
        .unwrap_or(ErrorCode::Internal)
}

fn grant_of(row: &GrantRow) -> Option<Grant> {
    let scope = match row.scope.as_str() {
        "session" => GrantScope::Session {
            run_id: row.scope_key.clone(),
        },
        "task_class" => GrantScope::TaskClass {
            task_class: row.scope_key.clone(),
        },
        _ => return None,
    };
    Some(Grant {
        id: row.id.clone(),
        tool: row.tool.clone(),
        scope,
        approval_id: row.approval_id.clone(),
        created_at: row.created_at,
        withdrawn_at: row.withdrawn_at,
    })
}

impl Engine {
    // ---- the device and its threads ----

    /// Hands the engine the way back in from other threads, and starts what needs one.
    pub fn attach(&mut self, handle: CoreHandle) {
        let Some(agents) = self.agents.as_mut() else {
            return;
        };
        agents.handle = Some(handle.clone());
        let mcp = agents.mcp.clone();
        if let Ok(rows) = self.db.mcp_servers() {
            for row in rows.into_iter().filter(|row| row.enabled) {
                if let Ok(config) = serde_json::from_str::<McpServerConfig>(&row.config) {
                    start_mcp(handle.clone(), mcp.clone(), config);
                }
            }
        }
    }

    /// Stops every agent run at its next step.
    pub fn stop_agents(&mut self) {
        if let Some(agents) = self.agents.as_mut() {
            agents.stop_all();
        }
    }

    /// Lets the agent device act: claims, heartbeats, and runs to start.
    pub(crate) fn tick_agents(&mut self, now: Millis) -> Result<(), CoreError> {
        let orchestrator = &self.orchestrator;
        let is_child = |id: &TaskId| {
            orchestrator
                .task(*id)
                .is_some_and(|task| task.envelope.parent_task_id.is_some())
        };
        let max_runs = self.agent_settings.max_runs as usize;
        let Some(agents) = self.agents.as_mut() else {
            return Ok(());
        };
        for event in agents.act(now, &is_child, max_runs) {
            self.apply(now, event)?;
        }
        // The runs it holds start when there is room: new ones, and those found open at a start.
        self.start_waiting_runs(now);
        Ok(())
    }

    /// Starts runs that wait for a slot: subagents always, runs of tasks of their own while
    /// fewer than the setting are active.
    fn start_waiting_runs(&mut self, now: Millis) {
        let Some(agents) = self.agents.as_ref() else {
            return;
        };
        if agents.handle.is_none() {
            return;
        }
        let child = |id: &TaskId| {
            self.orchestrator
                .task(*id)
                .is_some_and(|task| task.envelope.parent_task_id.is_some())
        };
        let active = agents
            .live
            .iter()
            .filter(|(id, live)| live.started && !child(id))
            .count();
        let mut room = (self.agent_settings.max_runs as usize).saturating_sub(active);
        let mut ready = Vec::new();
        for (id, live) in &agents.live {
            if live.started {
                continue;
            }
            if child(id) {
                ready.push(*id);
            } else if room > 0 {
                room -= 1;
                ready.push(*id);
            }
        }
        for id in ready {
            self.start_agent_run(now, id);
        }
    }

    /// Starts the run of a task this device holds, or goes on with the one stored for it.
    pub(crate) fn start_agent_run(&mut self, now: Millis, task_id: TaskId) {
        let Some(agents) = self.agents.as_mut() else {
            return;
        };
        let Some(handle) = agents.handle.clone() else {
            return;
        };
        let Some(live) = agents.live.get_mut(&task_id) else {
            return;
        };
        if live.started {
            return;
        }
        live.started = true;
        let (attempt, lease_id, cancel) = (live.attempt, live.lease_id, live.cancel.clone());
        let (gateway, mcp, live_text) = (
            agents.gateway.clone(),
            agents.mcp.clone(),
            agents.live_text.clone(),
        );
        let device_id = agents.id().clone();
        let prepared = self
            .load_or_create_run(now, task_id, attempt)
            .and_then(|(run, folder)| {
                Workspace::open(&folder)
                    .map(|workspace| (run, workspace))
                    .map_err(|error| format!("its workspace could not be opened: {}", error.kind()))
            });
        match prepared {
            Ok((run, workspace)) => RunThread {
                handle,
                gateway,
                cancel,
                lease_id,
                workspace,
                mcp,
                live_text,
                artifact_limit: self.artifact_limit,
                artifacts: self.artifacts.clone(),
            }
            .spawn(run),
            Err(why) => {
                if let Some(agents) = self.agents.as_mut() {
                    agents.live.remove(&task_id);
                }
                let report = ResultReport {
                    task_id,
                    attempt,
                    lease_id,
                    outcome: Outcome::Failed,
                    exit_code: None,
                    summary: String::new(),
                    artifacts: Vec::new(),
                    run_ms: 0,
                    error: Some(ProtocolError {
                        code: ErrorCode::Internal,
                        message: format!("The run could not start: {why}."),
                        retryable: false,
                        diagnostics_ref: None,
                    }),
                };
                let _ = self.apply(now, Event::Result { device_id, report });
            }
        }
    }

    /// The folder runs of a task class work in.
    fn workspace_for(&self, task_class: &str) -> PathBuf {
        match self.agent_settings.workspaces.get(task_class) {
            Some(folder) => PathBuf::from(folder),
            None => self
                .data_dir
                .join("workspaces")
                .join(folder_name(task_class)),
        }
    }

    /// The memory a run is given: entries for everyone, its workspace and its task class, those
    /// that match its task first, at most ten and about 6,000 characters.
    fn memory_for(
        &self,
        task_class: &str,
        workspace: &str,
        goal: &str,
    ) -> Result<Vec<MemoryRow>, CoreError> {
        let fits = |row: &MemoryRow| {
            row.scope == "global"
                || (row.scope == "workspace" && row.scope_key == workspace)
                || (row.scope == "task_class" && row.scope_key == task_class)
        };
        let mut picked: Vec<MemoryRow> = self
            .db
            .memory_search(goal, 20)?
            .into_iter()
            .filter(fits)
            .collect();
        for row in self.db.memory_all()?.into_iter().filter(fits) {
            if !picked.iter().any(|seen| seen.id == row.id) {
                picked.push(row);
            }
        }
        let mut size = 0usize;
        Ok(picked
            .into_iter()
            .take(10)
            .take_while(|row| {
                size += row.title.len() + row.body.len();
                size <= 6_000
            })
            .collect())
    }

    fn load_or_create_run(
        &mut self,
        now: Millis,
        task_id: TaskId,
        attempt: u32,
    ) -> Result<(RunState, PathBuf), String> {
        let stored = self
            .db
            .runs_for_task(&task_id.to_string())
            .map_err(|error| error.to_string())?
            .into_iter()
            .find(|row| row.attempt == attempt);
        if let Some(row) = stored {
            let run: RunState = serde_json::from_str(&row.checkpoint)
                .map_err(|_| "its stored state could not be read".to_string())?;
            return Ok((run, PathBuf::from(row.workspace)));
        }
        let task = self
            .orchestrator
            .task(task_id)
            .ok_or("the task is gone")?
            .clone();
        let envelope = &task.envelope;
        let spawn = self
            .db
            .spawn(&task_id.to_string())
            .map_err(|error| error.to_string())?;
        let (role, depth, allowed) = match &spawn {
            Some(spawn) => (
                Role::Subagent,
                spawn.depth,
                serde_json::from_str::<Vec<String>>(&spawn.tools).ok(),
            ),
            None => (Role::Agent, 0, None),
        };
        let (setting, setting_was_default) = self.role_setting(role);
        let folder = self.workspace_for(&envelope.task_class);
        let workspace_text = folder.to_string_lossy().into_owned();
        let memory = self
            .memory_for(&envelope.task_class, &workspace_text, &envelope.goal)
            .map_err(|error| error.to_string())?;
        let tools: Vec<&ToolDef> = self
            .tool_defs
            .values()
            .filter(|tool| tool.enabled)
            .filter(|tool| {
                allowed
                    .as_ref()
                    .is_none_or(|names| names.contains(&tool.name))
            })
            .filter(|tool| !(depth >= 2 && tool.name == AGENT_SPAWN))
            .collect();
        let specs: Vec<ToolSpec> = tools
            .iter()
            .map(|tool| ToolSpec {
                name: tool.name.clone(),
                description: tool.description.clone(),
                input_schema: tool.input_schema.clone(),
            })
            .collect();
        let memory_given: Vec<(String, String)> = memory
            .iter()
            .map(|row| (row.title.clone(), row.body.clone()))
            .collect();
        let memory_read: Vec<String> = memory.iter().map(|row| row.id.clone()).collect();
        let heading = prompts::heading(role, &envelope.goal);
        let budget = envelope.budget.clone().unwrap_or_default();
        let deadline_at = [
            envelope.deadline_s.map(|seconds| {
                envelope.created_at.saturating_add(
                    i64::try_from(seconds)
                        .unwrap_or(i64::MAX / 2)
                        .saturating_mul(1_000),
                )
            }),
            budget.max_seconds.map(|seconds| {
                now.saturating_add(
                    i64::try_from(seconds)
                        .unwrap_or(i64::MAX / 2)
                        .saturating_mul(1_000),
                )
            }),
        ]
        .into_iter()
        .flatten()
        .min();
        let limits = Limits {
            max_turns: budget.max_turns.unwrap_or(self.agent_settings.max_turns),
            deadline_at,
            budget_micros: budget.max_micro_dollars,
            compact_at_tokens: self.agent_settings.compact_at_tokens,
        };
        let run = RunState {
            run_id: Uuid::new_v4().to_string(),
            task_id,
            attempt,
            role,
            setting: setting.clone(),
            setting_was_default,
            depth,
            task_class: envelope.task_class.clone(),
            prompt_version: prompts::PROMPT_VERSION.to_string(),
            task_text: envelope.goal.clone(),
            system: prompts::system(role, &workspace_text, &envelope.task_class, depth),
            tools: specs,
            messages: vec![Message::user_text(prompts::first_message(
                &heading,
                &memory_given,
                &[],
            ))],
            todo: Vec::new(),
            turns: 0,
            usage: Usage::default(),
            cost_micros: 0,
            compactions: 0,
            steps: 0,
            pending: Vec::new(),
            results: Vec::new(),
            planned: false,
            memory_read: memory_read.clone(),
            memory_given,
            limits,
            status: RunStatus::Running,
            started_at: now,
        };
        // What makes two runs comparable, besides the prompt's version: the model, its effort,
        // the tools and the limits.
        let hashed = json!({
            "setting": run.setting,
            "prompt_version": run.prompt_version,
            "tools": run.tools.iter().map(|tool| &tool.name).collect::<Vec<_>>(),
            "limits": run.limits,
        });
        let settings_hash = hex(&Sha256::digest(hashed.to_string().as_bytes()))[..16].to_string();
        let mut checkpoint =
            serde_json::to_value(&run).map_err(|_| "it could not be written".to_string())?;
        self.redactor.redact_json(&mut checkpoint);
        let row = RunRow {
            id: run.run_id.clone(),
            task_id: task_id.to_string(),
            attempt,
            role: role.as_str().to_string(),
            provider: setting.provider.as_str().to_string(),
            model: setting.model.clone(),
            effort: setting.effort.map(|effort| effort.as_str().to_string()),
            prompt_version: run.prompt_version.clone(),
            settings_hash,
            depth,
            workspace: workspace_text,
            state: "running".to_string(),
            checkpoint: checkpoint.to_string(),
            turns: 0,
            input_tokens: 0,
            output_tokens: 0,
            cost_micros: 0,
            started_at: now,
            updated_at: now,
            ended_at: None,
        };
        let run_id = run.run_id.clone();
        self.db
            .write(|w| {
                w.put_run(&row)?;
                for id in &memory_read {
                    w.record_memory_read(&run_id, id, now)?;
                }
                Ok(())
            })
            .map_err(|error| error.to_string())?;
        self.emit(
            now,
            "run.started",
            json!({
                "task.id": task_id, "run.id": run_id, "gen_ai.agent.role": role.as_str(),
                "gen_ai.system": setting.provider.as_str(), "gen_ai.request.model": setting.model,
                "depth": depth, "default_model": setting_was_default,
            }),
        );
        Ok((run, folder))
    }

    /// A run ended: its result goes to the orchestrator, as any device's would.
    pub(crate) fn agent_run_ended(
        &mut self,
        now: Millis,
        lease_id: geeg_protocol::types::LeaseId,
        run: &RunState,
    ) {
        self.spend_held.remove(&run.run_id);
        let Some(agents) = self.agents.as_mut() else {
            return;
        };
        let device_id = agents.id().clone();
        if agents
            .live
            .get(&run.task_id)
            .is_some_and(|live| live.lease_id == lease_id)
        {
            agents.live.remove(&run.task_id);
        }
        let artifacts: Vec<ArtifactRef> = self
            .db
            .artifacts_for_task(&run.task_id.to_string())
            .unwrap_or_default()
            .into_iter()
            .filter(|row| row.attempt == run.attempt && row.role == "output")
            .map(|row| ArtifactRef {
                name: row.name,
                sha256: row.sha256,
                size_bytes: row.size_bytes,
                media_type: row.media_type,
            })
            .collect();
        let run_ms = u64::try_from(now.saturating_sub(run.started_at)).unwrap_or(0);
        let summary_of = |text: &str| text.chars().take(4_000).collect::<String>();
        let report = match &run.status {
            RunStatus::Done { summary } => ResultReport {
                task_id: run.task_id,
                attempt: run.attempt,
                lease_id,
                outcome: Outcome::Succeeded,
                exit_code: None,
                summary: summary_of(summary),
                artifacts,
                run_ms,
                error: None,
            },
            RunStatus::Failed {
                code,
                message,
                retryable,
            } => ResultReport {
                task_id: run.task_id,
                attempt: run.attempt,
                lease_id,
                outcome: Outcome::Failed,
                exit_code: None,
                summary: summary_of(message),
                artifacts: Vec::new(),
                run_ms,
                error: Some(ProtocolError {
                    code: error_code(code),
                    message: summary_of(message),
                    retryable: *retryable,
                    diagnostics_ref: None,
                }),
            },
            RunStatus::Running => return,
        };
        self.emit(
            now,
            "run.finished",
            json!({
                "task.id": run.task_id, "run.id": run.run_id, "outcome": report.outcome,
                "turns": run.turns, "gen_ai.usage.input_tokens": run.usage.input_tokens,
                "gen_ai.usage.output_tokens": run.usage.output_tokens, "cost_micros": run.cost_micros,
            }),
        );
        let _ = self.apply(now, Event::Result { device_id, report });
    }

    // ---- what a run asks of the engine ----

    /// The model a role uses, and whether it is the default (ADR 0009).
    pub(crate) fn role_setting(&self, role: Role) -> (RoleSetting, bool) {
        match self.agent_settings.roles.get(&role) {
            Some(setting) => (setting.clone(), false),
            None => (default_role(role), true),
        }
    }

    pub(crate) fn price_of(&self, model: &str) -> Option<Price> {
        self.agent_settings.prices.price(model).cloned()
    }

    fn active_grants(&self) -> Vec<Grant> {
        self.db
            .grants()
            .unwrap_or_default()
            .iter()
            .filter(|row| row.withdrawn_at.is_none())
            .filter_map(grant_of)
            .collect()
    }

    /// How an approval asked for a call stands now.
    fn approval_state(&self, id: &str) -> Option<ApprovalState> {
        let parsed = Uuid::parse_str(id).ok()?;
        if let Some(pending) = self.approvals.get(&parsed) {
            return Some(pending.state);
        }
        self.db
            .approval(id)
            .ok()
            .flatten()
            .as_ref()
            .and_then(ApprovalView::from_row)
            .map(|view| view.state)
    }

    /// Writes the one audit row of a tool call (`docs/TEST_PLAN.md`, Gate 5, "Tool audit").
    fn audit_call(&mut self, now: Millis, run: &RunState, row: &ToolCallRow, outcome: &str) {
        let arguments: Value = serde_json::from_str(&row.arguments).unwrap_or(Value::Null);
        let _ = self.record(
            now,
            &format!("run:{}", run.run_id),
            "tool.call",
            Some(&run.task_id.to_string()),
            json!({
                "tool": row.tool,
                "class": row.class,
                "arguments": arguments,
                "result_ref": row.id,
                "outcome": outcome,
                "approval_id": row.approval_id,
                "grant_id": row.grant_id,
            }),
        );
    }

    #[allow(clippy::too_many_arguments)]
    fn new_call_row(
        &self,
        now: Millis,
        run: &RunState,
        call_id: &str,
        tool: &str,
        class: ToolClass,
        arguments: &Value,
        notes: &[String],
    ) -> ToolCallRow {
        let mut arguments = arguments.clone();
        self.redactor.redact_json(&mut arguments);
        ToolCallRow {
            id: Uuid::new_v4().to_string(),
            run_id: run.run_id.clone(),
            task_id: run.task_id.to_string(),
            call_id: call_id.to_string(),
            tool: tool.to_string(),
            class: class.as_str().to_string(),
            arguments: arguments.to_string(),
            warnings: json!(notes).to_string(),
            state: String::new(),
            approval_id: None,
            grant_id: None,
            result: None,
            is_error: false,
            created_at: now,
            started_at: None,
            ended_at: None,
        }
    }

    /// What the owner is told before a call runs.
    fn warnings_for(&self, call: &ToolCall, workspace: &Path) -> Vec<String> {
        let mut notes = Vec::new();
        match call.name.as_str() {
            SHELL_RUN => {
                if let Some(command) = call.input.get("command").and_then(Value::as_str) {
                    notes = warnings(command, workspace);
                }
                notes.push(
                    "No sandbox: a command can reach anything this Windows account can."
                        .to_string(),
                );
            }
            WORKER_DISPATCH => {
                let parts = call
                    .input
                    .get("parts")
                    .and_then(Value::as_array)
                    .map_or(0, Vec::len);
                notes.push(format!(
                    "It sends {parts} part(s) of work to worker phones."
                ));
            }
            MEMORY_WRITE => {
                notes.push("It writes to the harness's memory, which later runs read.".to_string())
            }
            _ => {}
        }
        notes
    }

    /// Whether a run may still start a tool or model call: its task runs or waits for the owner,
    /// and the device still holds the run's lease, uncanceled.
    fn run_may_act(&self, run: &RunState) -> bool {
        let running = self
            .orchestrator
            .task(run.task_id)
            .is_some_and(|task| matches!(task.state, State::Running | State::NeedsApproval));
        let lease = self
            .orchestrator
            .task(run.task_id)
            .and_then(|task| task.lease.as_ref())
            .map(|lease| lease.id);
        running
            && match (self.agents.as_ref(), lease) {
                (Some(agents), Some(lease)) => agents.may_act(&run.task_id, &lease),
                _ => false,
            }
    }

    /// What the named children came to, for a collect call the owner allowed. `None` while one
    /// still runs.
    pub(crate) fn agent_collect_now(
        &self,
        run: &RunState,
        call: &ToolCall,
    ) -> Result<Option<String>, String> {
        self.collect(run, call)
    }

    /// What this task's subagents may spend or have spent, all together: for one that still
    /// runs, the budget it was given (or more, if it spent more); for one that ended, what it
    /// spent. It counts against the task's own budget.
    fn held_by_children(&self, task_id: TaskId) -> u64 {
        self.orchestrator
            .tasks()
            .filter(|task| {
                task.envelope.parent_task_id == Some(task_id)
                    && task.envelope.kind == TaskKind::Agent
            })
            .map(|task| {
                let spent: u64 = self
                    .db
                    .runs_for_task(&task.envelope.task_id.to_string())
                    .map(|runs| runs.iter().map(|row| row.cost_micros).sum())
                    .unwrap_or(0);
                let given = task
                    .envelope
                    .budget
                    .as_ref()
                    .and_then(|budget| budget.max_micro_dollars);
                match given {
                    Some(given) if !task.state.is_terminal() => given.max(spent),
                    _ => spent,
                }
            })
            .fold(0u64, u64::saturating_add)
    }

    /// Decides a tool call: it runs, it waits for the owner, or its result is known now.
    pub(crate) fn agent_authorize(
        &mut self,
        now: Millis,
        run: &RunState,
        call: &ToolCall,
        workspace: &Path,
    ) -> Authorized {
        let refuse = |content: String| {
            Authorized::Done(ToolOutcome::Done {
                content,
                is_error: true,
            })
        };
        if !self.run_may_act(run) {
            return Authorized::Done(ToolOutcome::EndRun {
                code: "canceled".to_string(),
                message: "The task is no longer running.".to_string(),
                retryable: false,
            });
        }
        let Some(tool) = self.tool_defs.get(&call.name).cloned() else {
            return refuse(format!("There is no tool named {}.", call.name));
        };
        if !run.tools.iter().any(|spec| spec.name == call.name) {
            return refuse(format!("The tool {} was not given to this run.", call.name));
        }
        match self.db.tool_call(&run.run_id, &call.id) {
            Ok(Some(row)) => return self.authorize_known(now, run, row, tool),
            Ok(None) => {}
            Err(error) => {
                return Authorized::Done(ToolOutcome::EndRun {
                    code: "internal".to_string(),
                    message: format!("The tool call could not be read: {error}"),
                    retryable: true,
                });
            }
        }
        let permission = decide(&tool, &run.run_id, &run.task_class, &self.active_grants());
        // Collecting, while it is read-only and on, waits for the children without a record;
        // its record is made once they end. Switched off or made a side-effect tool by the
        // owner, it goes the way of every other tool below.
        let plain_collect = (call.name == WORKER_COLLECT || call.name == AGENT_COLLECT)
            && matches!(permission, Permission::Run { .. })
            && tool.class == ToolClass::ReadOnly;
        if plain_collect {
            return match self.collect(run, call) {
                Err(message) => refuse(message),
                Ok(None) => Authorized::Wait,
                Ok(Some(text)) => {
                    let mut row = self.new_call_row(
                        now,
                        run,
                        &call.id,
                        &call.name,
                        tool.class,
                        &call.input,
                        &[],
                    );
                    row.state = "done".to_string();
                    row.started_at = Some(now);
                    row.ended_at = Some(now);
                    row.result = Some(
                        self.redactor
                            .redact(&text)
                            .chars()
                            .take(64 * 1024)
                            .collect(),
                    );
                    if self.db.write(|w| w.put_tool_call(&row)).is_err() {
                        return refuse("The tool call could not be recorded.".to_string());
                    }
                    self.audit_call(now, run, &row, "done");
                    Authorized::Done(ToolOutcome::Done {
                        content: self.redactor.redact(&text),
                        is_error: false,
                    })
                }
            };
        }
        let notes = self.warnings_for(call, workspace);
        let mut row = self.new_call_row(
            now,
            run,
            &call.id,
            &call.name,
            tool.class,
            &call.input,
            &notes,
        );
        match permission {
            Permission::Off => {
                row.state = "off".to_string();
                row.is_error = true;
                row.ended_at = Some(now);
                let message = format!("The owner switched the tool {} off.", call.name);
                row.result = Some(message.clone());
                let _ = self.db.write(|w| w.put_tool_call(&row));
                self.audit_call(now, run, &row, "off");
                refuse(message)
            }
            Permission::Run { grant } => {
                row.state = "running".to_string();
                row.grant_id = grant;
                row.started_at = Some(now);
                if self.db.write(|w| w.put_tool_call(&row)).is_err() {
                    return refuse("The tool call could not be recorded.".to_string());
                }
                self.audit_call(now, run, &row, "started");
                Authorized::Run { row: row.id, tool }
            }
            Permission::Ask => {
                let arguments = call.input.as_object().cloned().unwrap_or_default();
                let asked = self.request_approval(
                    now,
                    ApprovalAsk {
                        task_id: run.task_id,
                        tool: call.name.clone(),
                        tool_class: tool.class,
                        arguments,
                        warnings: notes,
                    },
                );
                match asked {
                    Ok(view) => {
                        row.state = "asked".to_string();
                        row.approval_id = Some(view.id.to_string());
                        if self.db.write(|w| w.put_tool_call(&row)).is_err() {
                            return refuse("The tool call could not be recorded.".to_string());
                        }
                        Authorized::Wait
                    }
                    // Too large to put in front of the owner: the model hears why and can try
                    // a smaller call, such as a file written in parts.
                    Err(CoreError::BadRequest(why)) => {
                        let message = format!(
                            "{why} The arguments of {} must stay under 64 KiB; split the work into smaller calls.",
                            call.name
                        );
                        row.state = "failed".to_string();
                        row.is_error = true;
                        row.ended_at = Some(now);
                        row.result = Some(message.clone());
                        let _ = self.db.write(|w| w.put_tool_call(&row));
                        self.audit_call(now, run, &row, "refused");
                        refuse(message)
                    }
                    Err(error) => Authorized::Done(ToolOutcome::EndRun {
                        code: "internal".to_string(),
                        message: format!(
                            "The owner could not be asked about {}: {error}",
                            call.name
                        ),
                        retryable: true,
                    }),
                }
            }
        }
    }

    /// A call the engine has a record of: it waited for the owner, or it started before a
    /// restart.
    fn authorize_known(
        &mut self,
        now: Millis,
        run: &RunState,
        mut row: ToolCallRow,
        tool: ToolDef,
    ) -> Authorized {
        match row.state.as_str() {
            "asked" => {
                let state = row
                    .approval_id
                    .as_deref()
                    .and_then(|id| self.approval_state(id));
                match state {
                    Some(ApprovalState::Pending) => Authorized::Wait,
                    Some(ApprovalState::Approved) => {
                        row.state = "running".to_string();
                        row.started_at = Some(now);
                        if self.db.write(|w| w.update_tool_call(&row)).is_err() {
                            return Authorized::Done(ToolOutcome::EndRun {
                                code: "internal".to_string(),
                                message: "The tool call could not be recorded.".to_string(),
                                retryable: true,
                            });
                        }
                        self.audit_call(now, run, &row, "started");
                        Authorized::Run { row: row.id, tool }
                    }
                    other => {
                        let (code, word) = if other == Some(ApprovalState::Expired) {
                            ("approval_expired", "No answer came in time for")
                        } else {
                            ("approval_denied", "The owner said no to")
                        };
                        row.state = "denied".to_string();
                        row.ended_at = Some(now);
                        let _ = self.db.write(|w| w.update_tool_call(&row));
                        self.audit_call(now, run, &row, "denied");
                        Authorized::Done(ToolOutcome::EndRun {
                            code: code.to_string(),
                            message: format!("{word} {}.", row.tool),
                            retryable: false,
                        })
                    }
                }
            }
            "running" => {
                // It started before the app stopped, and its end was never recorded.
                if tool.class == ToolClass::ReadOnly {
                    return Authorized::Run { row: row.id, tool };
                }
                row.state = "interrupted".to_string();
                row.ended_at = Some(now);
                let _ = self.db.write(|w| w.update_tool_call(&row));
                self.audit_call(now, run, &row, "interrupted");
                Authorized::Done(ToolOutcome::EndRun {
                    code: "internal".to_string(),
                    message: format!(
                        "The side-effect call {} had started when the app stopped, and was not run again. Decide in the task panel.",
                        row.tool
                    ),
                    retryable: true,
                })
            }
            _ => Authorized::Done(ToolOutcome::Done {
                content: row.result.unwrap_or_default(),
                is_error: row.is_error,
            }),
        }
    }

    /// A tool that ran: its record is finished, and its result redacted. The model gets what is
    /// recorded.
    pub(crate) fn agent_tool_done(
        &mut self,
        now: Millis,
        run: &RunState,
        row_id: &str,
        call: &ToolCall,
        content: &str,
        is_error: bool,
    ) -> String {
        let clean = self.redactor.redact(content);
        let mut row = match self.db.tool_call(&run.run_id, &call.id) {
            Ok(Some(row)) if row.id == row_id => row,
            _ => return clean,
        };
        row.state = if is_error { "failed" } else { "done" }.to_string();
        row.is_error = is_error;
        row.ended_at = Some(now);
        row.result = Some(clean.chars().take(64 * 1024).collect());
        let _ = self.db.write(|w| w.update_tool_call(&row));
        self.emit(
            now,
            "tool.called",
            json!({ "task.id": run.task_id, "run.id": run.run_id, "gen_ai.tool.name": call.name, "is_error": is_error }),
        );
        clean.chars().take(100 * 1024).collect()
    }

    /// Whether a model call that may cost `estimate` may go now (ADR 0009, point 14).
    pub(crate) fn agent_spend(
        &mut self,
        now: Millis,
        run: &RunState,
        role: Role,
        setting: &RoleSetting,
        estimate: u64,
    ) -> SpendDecision {
        if !setting.provider.has_client() {
            return SpendDecision::Stop {
                code: "model_unavailable".to_string(),
                message: format!(
                    "{} has no client on the laptop yet.",
                    setting.provider.label()
                ),
            };
        }
        if !self.run_may_act(run) {
            return SpendDecision::Stop {
                code: "canceled".to_string(),
                message: "The task is no longer running.".to_string(),
            };
        }
        let day = local_day(now);
        let provider = setting.provider.as_str().to_string();
        // A run makes one call at a time: what it held for its last call is let go here.
        self.spend_held.remove(&run.run_id);
        let mut notes = Vec::new();
        let spent = match self.db.spent_on(&provider, &day) {
            Ok(spent) => spent,
            Err(_) => {
                notes.push("Today's spend could not be read, so the owner is asked.".to_string());
                0
            }
        };
        // Calls of other runs that are on their way count as spent at their worst case.
        let in_flight: u64 = self
            .spend_held
            .values()
            .filter(|held| held.provider == provider && held.day == day)
            .map(|held| held.micros)
            .fold(0, u64::saturating_add);
        let committed = spent.saturating_add(in_flight);
        let cap = self.agent_settings.cap(setting.provider);
        if committed.saturating_add(estimate) > cap {
            notes.push(format!(
                "It may pass the daily cap of {} for {}: {} spent today, {} on its way in other calls, this call up to {}.",
                format_micros(cap),
                setting.provider.label(),
                format_micros(spent),
                format_micros(in_flight),
                format_micros(estimate)
            ));
        }
        let children = self.held_by_children(run.task_id);
        if let Some(budget) = run.limits.budget_micros
            && run
                .cost_micros
                .saturating_add(children)
                .saturating_add(estimate)
                > budget
        {
            notes.push(format!(
                "It may pass the task's budget of {}: {} spent, {} given to its subagents, this call up to {}.",
                format_micros(budget),
                format_micros(run.cost_micros),
                format_micros(children),
                format_micros(estimate)
            ));
        }
        let hold = SpendHeld {
            provider: provider.clone(),
            day: day.clone(),
            micros: estimate,
        };
        if notes.is_empty() {
            self.spend_held.insert(run.run_id.clone(), hold);
            return SpendDecision::Go;
        }
        let tool = spend_tool(setting.provider.as_str());
        let call_id = format!("spend-{}-{}", run.steps, role.as_str());
        if let Ok(Some(mut row)) = self.db.tool_call(&run.run_id, &call_id) {
            let state = row
                .approval_id
                .as_deref()
                .and_then(|id| self.approval_state(id));
            return match (row.state.as_str(), state) {
                ("asked", Some(ApprovalState::Pending)) => SpendDecision::Waiting,
                ("asked", Some(ApprovalState::Approved)) | ("done", _) => {
                    row.state = "done".to_string();
                    row.started_at = Some(now);
                    row.ended_at = Some(now);
                    let _ = self.db.write(|w| w.update_tool_call(&row));
                    self.audit_call(now, run, &row, "started");
                    self.spend_held.insert(run.run_id.clone(), hold);
                    SpendDecision::Go
                }
                _ => {
                    row.state = "denied".to_string();
                    row.ended_at = Some(now);
                    let _ = self.db.write(|w| w.update_tool_call(&row));
                    self.audit_call(now, run, &row, "denied");
                    SpendDecision::Stop {
                        code: "budget_exceeded".to_string(),
                        message: "The owner did not allow spending past the cap.".to_string(),
                    }
                }
            };
        }
        let arguments = json!({
            "provider": setting.provider.as_str(),
            "model": setting.model,
            "role": role.as_str(),
            "estimate_micros": estimate,
            "spent_today_micros": spent,
            "daily_cap_micros": cap,
            "run_cost_micros": run.cost_micros,
            "budget_micros": run.limits.budget_micros,
        });
        let mut row = self.new_call_row(
            now,
            run,
            &call_id,
            &tool,
            ToolClass::SideEffect,
            &arguments,
            &notes,
        );
        match decide_class(
            ToolClass::SideEffect,
            &tool,
            &run.run_id,
            &run.task_class,
            &self.active_grants(),
        ) {
            Permission::Run { grant } => {
                row.state = "done".to_string();
                row.grant_id = grant;
                row.started_at = Some(now);
                row.ended_at = Some(now);
                let _ = self.db.write(|w| w.put_tool_call(&row));
                self.audit_call(now, run, &row, "started");
                self.spend_held.insert(run.run_id.clone(), hold);
                SpendDecision::Go
            }
            _ => {
                let asked = self.request_approval(
                    now,
                    ApprovalAsk {
                        task_id: run.task_id,
                        tool: tool.clone(),
                        tool_class: ToolClass::SideEffect,
                        arguments: arguments.as_object().cloned().unwrap_or_default(),
                        warnings: notes,
                    },
                );
                match asked {
                    Ok(view) => {
                        row.state = "asked".to_string();
                        row.approval_id = Some(view.id.to_string());
                        let _ = self.db.write(|w| w.put_tool_call(&row));
                        SpendDecision::Waiting
                    }
                    Err(error) => SpendDecision::Stop {
                        code: "budget_exceeded".to_string(),
                        message: format!(
                            "Spending past the cap needs the owner, who could not be asked: {error}"
                        ),
                    },
                }
            }
        }
    }

    /// Records what a model call cost, against its run, its task and the day.
    pub(crate) fn agent_spent(
        &mut self,
        now: Millis,
        run: &RunState,
        role: Role,
        reply: &ModelReply,
        cost: u64,
    ) {
        let setting = if role == run.role {
            run.setting.clone()
        } else {
            self.role_setting(role).0
        };
        // The call arrived: what it really cost replaces what was held for it.
        self.spend_held.remove(&run.run_id);
        let row = SpendRow {
            at: now,
            day: local_day(now),
            provider: setting.provider.as_str().to_string(),
            model: if reply.model.is_empty() {
                setting.model.clone()
            } else {
                reply.model.clone()
            },
            role: role.as_str().to_string(),
            run_id: Some(run.run_id.clone()),
            task_id: Some(run.task_id.to_string()),
            input_tokens: reply.usage.input_tokens,
            output_tokens: reply.usage.output_tokens,
            cache_read_tokens: reply.usage.cache_read_tokens,
            cache_write_tokens: reply.usage.cache_write_tokens,
            cost_micros: cost,
        };
        let _ = self.db.write(|w| w.append_spend(&row));
        self.emit(
            now,
            "gen_ai.call",
            json!({
                "task.id": run.task_id, "run.id": run.run_id, "gen_ai.operation.name": "chat",
                "gen_ai.system": row.provider, "gen_ai.request.model": setting.model,
                "gen_ai.response.model": row.model, "gen_ai.agent.role": row.role,
                "gen_ai.usage.input_tokens": row.input_tokens, "gen_ai.usage.output_tokens": row.output_tokens,
                "cost_micros": cost,
            }),
        );
    }

    /// The runs that had not ended when the data was imported, each with its checkpoint ended as
    /// a canceled run's is.
    pub(crate) fn runs_ended_by_import(&self) -> Result<Vec<(RunRow, String)>, CoreError> {
        let mut ended = Vec::new();
        for row in self.db.runs_open()? {
            let corrupt = || CoreError::Corrupt(format!("run {}", row.id));
            let mut run: RunState = serde_json::from_str(&row.checkpoint).map_err(|_| corrupt())?;
            run.status = RunStatus::Failed {
                code: "canceled".to_string(),
                message: "The task was canceled when the data was imported.".to_string(),
                retryable: false,
            };
            let checkpoint = serde_json::to_string(&run).map_err(|_| corrupt())?;
            ended.push((row, checkpoint));
        }
        Ok(ended)
    }

    /// Writes a run's state and the step it just did, in one write.
    pub(crate) fn agent_checkpoint(
        &mut self,
        now: Millis,
        run: &RunState,
        step: &StepRecord,
    ) -> Result<(), String> {
        self.check_running().map_err(|error| error.to_string())?;
        let mut checkpoint =
            serde_json::to_value(run).map_err(|_| "the state could not be written".to_string())?;
        self.redactor.redact_json(&mut checkpoint);
        let mut body = step.body.clone();
        self.redactor.redact_json(&mut body);
        let state = match &run.status {
            RunStatus::Running => "running",
            RunStatus::Done { .. } => "done",
            RunStatus::Failed { .. } => "failed",
        };
        let ended = run.status.is_over().then_some(now);
        let step_row = RunStepRow {
            run_id: run.run_id.clone(),
            step: step.step,
            at: step.at,
            kind: step.kind.clone(),
            body: body.to_string(),
        };
        let checkpoint = checkpoint.to_string();
        self.db
            .write(|w| {
                w.update_run(
                    &run.run_id,
                    state,
                    &checkpoint,
                    run.turns,
                    run.usage.input_tokens,
                    run.usage.output_tokens,
                    run.cost_micros,
                    now,
                    ended,
                )?;
                w.append_run_step(&step_row)
            })
            .map_err(|error| error.to_string())?;
        self.emit(
            now,
            "run.step",
            json!({ "task.id": run.task_id, "run.id": run.run_id, "step": step.step, "kind": step.kind }),
        );
        Ok(())
    }

    /// Records an artifact of the run's task. The run's thread has already written its bytes to
    /// the store, outside the engine; here only the record is kept.
    pub(crate) fn agent_artifact_save(
        &mut self,
        now: Millis,
        run: &RunState,
        name: &str,
        sha: &str,
        size: u64,
    ) -> (String, bool) {
        let name: String = name.chars().filter(|c| !c.is_control()).take(200).collect();
        if name.trim().is_empty() {
            return ("An artifact needs a name.".to_string(), true);
        }
        if self.artifacts.size(sha) != Some(size) {
            return ("The artifact is not in the store.".to_string(), true);
        }
        let sha = sha.to_string();
        let row = ArtifactRow {
            sha256: sha.clone(),
            size_bytes: size,
            media_type: None,
            received_from: "laptop".to_string(),
            created_at: now,
        };
        let task = run.task_id.to_string();
        let detail =
            json!({ "name": name, "sha256": sha, "size_bytes": size, "run_id": run.run_id })
                .to_string();
        let actor = format!("run:{}", run.run_id);
        let written = self.db.write(|w| {
            w.put_artifact(&row)?;
            w.link_artifact(&task, run.attempt, &sha, &name, "output")?;
            w.append_audit(now, &actor, "artifact.saved", Some(&task), &detail)
        });
        match written {
            Ok(_) => (
                format!("Kept {name} as an artifact: {size} bytes, SHA-256 {sha}."),
                false,
            ),
            Err(error) => (
                format!("The artifact could not be recorded: {error}."),
                true,
            ),
        }
    }

    /// The built-in tools that work on the engine itself.
    pub(crate) fn agent_engine_tool(
        &mut self,
        now: Millis,
        run: &RunState,
        call: &ToolCall,
    ) -> (String, bool) {
        match call.name.as_str() {
            MEMORY_SEARCH => {
                let query = call
                    .input
                    .get("query")
                    .and_then(Value::as_str)
                    .unwrap_or_default();
                let workspace = self
                    .workspace_for(&run.task_class)
                    .to_string_lossy()
                    .into_owned();
                match self.memory_for(&run.task_class, &workspace, query) {
                    Ok(rows) if rows.is_empty() => {
                        ("Nothing in memory matches.".to_string(), false)
                    }
                    Ok(rows) => (
                        rows.iter()
                            .map(|row| format!("[{}] {}: {}", row.id, row.title, row.body))
                            .collect::<Vec<_>>()
                            .join("\n"),
                        false,
                    ),
                    Err(error) => (format!("The memory could not be searched: {error}."), true),
                }
            }
            MEMORY_WRITE => self.agent_memory_write(now, run, &call.input),
            WORKER_DISPATCH => self.agent_dispatch(now, run, call),
            AGENT_SPAWN => self.agent_spawn(now, run, call),
            other => (format!("There is no tool named {other}."), true),
        }
    }

    fn agent_memory_write(&mut self, now: Millis, run: &RunState, input: &Value) -> (String, bool) {
        let text = |name: &str, limit: usize| -> String {
            input
                .get(name)
                .and_then(Value::as_str)
                .unwrap_or_default()
                .chars()
                .take(limit)
                .collect()
        };
        let (title, body) = (
            self.redactor.redact(&text("title", 200)),
            self.redactor.redact(&text("body", 4_000)),
        );
        if title.trim().is_empty() || body.trim().is_empty() {
            return ("A memory entry needs a title and a body.".to_string(), true);
        }
        let scope = match input.get("scope").and_then(Value::as_str) {
            Some("global") => "global",
            Some("workspace") => "workspace",
            _ => "task_class",
        };
        let scope_key = match scope {
            "workspace" => self
                .workspace_for(&run.task_class)
                .to_string_lossy()
                .into_owned(),
            "task_class" => run.task_class.clone(),
            _ => String::new(),
        };
        let row = MemoryRow {
            id: Uuid::new_v4().to_string(),
            scope: scope.to_string(),
            scope_key,
            title,
            body,
            source_run_id: Some(run.run_id.clone()),
            created_at: now,
            updated_at: now,
        };
        let detail =
            json!({ "id": row.id, "scope": row.scope, "title": row.title, "run_id": run.run_id })
                .to_string();
        let actor = format!("run:{}", run.run_id);
        let task = run.task_id.to_string();
        match self.db.write(|w| {
            w.put_memory(&row)?;
            w.append_audit(now, &actor, "memory.write", Some(&task), &detail)
        }) {
            Ok(_) => (format!("Kept as memory entry {}.", row.id), false),
            Err(error) => (
                format!("The memory entry could not be kept: {error}."),
                true,
            ),
        }
    }

    /// Submits child tasks of a run's task. They are the run's own: personal when its task is.
    fn submit_child(
        &mut self,
        now: Millis,
        envelope: Envelope,
        extra: Option<SpawnRow>,
    ) -> Result<TaskId, String> {
        // The same child again (its call ran a second time after a restart): it exists, with
        // its record of the spawn, and nothing more is written. A second record would name a
        // task that was never made.
        if let Some(existing) = self.orchestrator.tasks().find(|task| {
            task.envelope.origin == envelope.origin
                && task.envelope.origin_device_id == envelope.origin_device_id
                && task.envelope.idempotency_key == envelope.idempotency_key
        }) {
            return Ok(existing.envelope.task_id);
        }
        let as_json = serde_json::to_value(&envelope)
            .map_err(|_| "the task could not be written".to_string())?;
        schema::validate(Schema::TaskEnvelope, &as_json)
            .map_err(|invalid| format!("the task is not valid: it {invalid}"))?;
        let effects = self
            .apply_with(
                now,
                Event::Submit {
                    tasks: vec![envelope],
                },
                |w| match &extra {
                    Some(spawn) => w.put_spawn(spawn),
                    None => Ok(()),
                },
            )
            .map_err(|error| error.to_string())?;
        for effect in effects {
            match effect {
                Effect::Accepted { task_id, .. } => return Ok(task_id),
                Effect::Refused { error } => return Err(error.message),
                _ => {}
            }
        }
        Err("the task was neither accepted nor refused".to_string())
    }

    fn child_envelope(
        &self,
        now: Millis,
        parent: &Task,
        key: String,
        kind: TaskKind,
        goal: &str,
    ) -> Envelope {
        let envelope = &parent.envelope;
        Envelope {
            task_id: TaskId(Uuid::new_v4()),
            idempotency_key: key,
            origin: Origin::Laptop,
            origin_device_id: None,
            parent_task_id: Some(envelope.task_id),
            correlation_id: None,
            depends_on: Vec::new(),
            kind,
            task_class: envelope.task_class.clone(),
            sensitivity: envelope.sensitivity,
            goal: self
                .redactor
                .redact(goal.trim())
                .chars()
                .take(4_000)
                .collect(),
            inputs: None,
            constraints: Vec::new(),
            required_capabilities: Vec::new(),
            forbidden_capabilities: Vec::new(),
            priority: envelope.priority,
            deadline_s: None,
            created_at: now,
            budget: None,
            approval_policy: None,
            artifact_policy: None,
            lease: None,
            retry: None,
            idempotent: true,
        }
    }

    fn agent_dispatch(&mut self, now: Millis, run: &RunState, call: &ToolCall) -> (String, bool) {
        let Some(parent) = self.orchestrator.task(run.task_id).cloned() else {
            return ("The run's task is gone.".to_string(), true);
        };
        let Some(parts) = call.input.get("parts").and_then(Value::as_array).cloned() else {
            return ("The input needs parts.".to_string(), true);
        };
        let mut started = Vec::new();
        for (index, part) in parts.iter().enumerate().take(10) {
            let goal = part
                .get("goal")
                .and_then(Value::as_str)
                .unwrap_or("work for a phone");
            let Some(command) = part
                .get("command")
                .and_then(Value::as_str)
                .filter(|c| !c.trim().is_empty())
            else {
                return (format!("Part {} has no command.", index + 1), true);
            };
            let collect: Vec<String> = part
                .get("collect")
                .and_then(Value::as_array)
                .into_iter()
                .flatten()
                .filter_map(Value::as_str)
                .filter(|name| crate::engine::is_plain_file_name(name))
                .map(str::to_string)
                .take(10)
                .collect();
            let key = format!("{}:{}:{index}", run.run_id, call.id);
            let mut envelope = self.child_envelope(now, &parent, key, TaskKind::Work, goal);
            let mut args = Map::new();
            args.insert(
                "command".to_string(),
                Value::String(self.redactor.redact(command)),
            );
            envelope.inputs = Some(Inputs {
                action: Action::Shell,
                args: Some(args),
                input_artifacts: Vec::new(),
            });
            envelope.required_capabilities = vec![Requirement::named("shell")];
            envelope.artifact_policy = (!collect.is_empty()).then_some(ArtifactPolicy {
                max_bytes: None,
                required_names: collect,
            });
            match self.submit_child(now, envelope, None) {
                Ok(id) => started.push(id.to_string()),
                Err(why) => return (format!("Part {} was not sent: {why}.", index + 1), true),
            }
        }
        (
            format!(
                "Sent {} part(s) as child tasks: {}. Collect them with worker_collect.",
                started.len(),
                started.join(", ")
            ),
            false,
        )
    }

    fn agent_spawn(&mut self, now: Millis, run: &RunState, call: &ToolCall) -> (String, bool) {
        if run.depth >= 2 {
            return (
                "Depth is at most two: this run cannot start a subagent.".to_string(),
                true,
            );
        }
        let Some(parent) = self.orchestrator.task(run.task_id).cloned() else {
            return ("The run's task is gone.".to_string(), true);
        };
        let brief = call
            .input
            .get("brief")
            .and_then(Value::as_str)
            .unwrap_or_default();
        if brief.trim().is_empty() {
            return ("A subagent needs a brief.".to_string(), true);
        }
        let mine: Vec<String> = run.tools.iter().map(|spec| spec.name.clone()).collect();
        let tools: Vec<String> = match call.input.get("tools").and_then(Value::as_array) {
            Some(asked) => asked
                .iter()
                .filter_map(Value::as_str)
                .filter(|name| mine.iter().any(|own| own == name))
                .map(str::to_string)
                .collect(),
            None => mine
                .iter()
                .filter(|name| {
                    self.tool_defs
                        .get(*name)
                        .is_some_and(|tool| tool.class == ToolClass::ReadOnly)
                })
                .cloned()
                .collect(),
        };
        let going = self
            .orchestrator
            .tasks()
            .filter(|task| {
                task.envelope.parent_task_id == Some(run.task_id)
                    && task.envelope.kind == TaskKind::Agent
                    && !task.state.is_terminal()
            })
            .count();
        let key = format!("{}:{}", run.run_id, call.id);
        // The same call again, after a restart: the subagent it started is the answer.
        let repeat = self.orchestrator.tasks().any(|task| {
            task.envelope.origin == Origin::Laptop && task.envelope.idempotency_key == key
        });
        if going >= CHILDREN_AT_ONCE && !repeat {
            return (
                format!(
                    "This run has {going} subagents going, the most at once. Collect one with agent_collect before starting another."
                ),
                true,
            );
        }
        let share = call
            .input
            .get("budget_share")
            .and_then(Value::as_f64)
            .filter(|share| *share > 0.0 && *share <= 1.0)
            .unwrap_or(0.5);
        // A subagent's budget comes out of what the task has left after its own spend and what
        // its other subagents hold, so all of them together stay inside the task's budget.
        let budget = run.limits.budget_micros.map(|total| {
            let left = total
                .saturating_sub(run.cost_micros)
                .saturating_sub(self.held_by_children(run.task_id)) as f64;
            (left * share) as u64
        });
        if budget == Some(0) && !repeat {
            return (
                "The task's budget has nothing left to give a subagent.".to_string(),
                true,
            );
        }
        let mut envelope = self.child_envelope(now, &parent, key, TaskKind::Agent, brief);
        envelope.required_capabilities = vec![Requirement::named("agent")];
        envelope.idempotent = false;
        envelope.budget = Some(Budget {
            max_micro_dollars: budget,
            max_turns: None,
            max_seconds: None,
        });
        let spawn = SpawnRow {
            child_task_id: envelope.task_id.to_string(),
            parent_run_id: run.run_id.clone(),
            depth: run.depth + 1,
            tools: json!(tools).to_string(),
            created_at: now,
        };
        match self.submit_child(now, envelope, Some(spawn)) {
            Ok(id) => (
                format!("Started subagent {id}. Collect its answer with agent_collect."),
                false,
            ),
            Err(why) => (format!("The subagent was not started: {why}."), true),
        }
    }

    /// What the named children came to, once all of them ended. `None` while one still runs.
    fn collect(&self, run: &RunState, call: &ToolCall) -> Result<Option<String>, String> {
        let ids: Vec<TaskId> = call
            .input
            .get("task_ids")
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
            .filter_map(Value::as_str)
            .filter_map(|text| Uuid::parse_str(text.trim()).ok())
            .map(TaskId)
            .collect();
        if ids.is_empty() {
            return Err("The input needs task_ids.".to_string());
        }
        let mut results = Vec::new();
        for id in ids {
            let Some(task) = self.orchestrator.task(id) else {
                return Err(format!("There is no task {id}."));
            };
            if task.envelope.parent_task_id != Some(run.task_id) {
                return Err(format!("Task {id} is not a child of this run's task."));
            }
            if !task.state.is_terminal() {
                return Ok(None);
            }
            let view = crate::view::TaskView::of(task);
            let mut result = json!({
                "task_id": id,
                "state": task.state.as_str(),
                "summary": view.summary,
                "error": view.error.map(|error| error.message),
            });
            if call.name == WORKER_COLLECT {
                let files: Vec<Value> = self
                    .db
                    .artifacts_for_task(&id.to_string())
                    .unwrap_or_default()
                    .into_iter()
                    .map(|row| json!({ "name": row.name, "sha256": row.sha256, "size_bytes": row.size_bytes }))
                    .collect();
                result["files"] = json!(files);
            } else if let Some(answer) = self
                .db
                .runs_for_task(&id.to_string())
                .unwrap_or_default()
                .last()
                .and_then(|row| serde_json::from_str::<RunState>(&row.checkpoint).ok())
                .and_then(|child| child.summary().map(str::to_string))
            {
                result["answer"] = json!(answer);
            }
            results.push(result);
        }
        Ok(Some(
            serde_json::to_string_pretty(&results).unwrap_or_default(),
        ))
    }

    // ---- grants ----

    /// Makes the grant an answer for the session or a task class stands for.
    pub(crate) fn grant_from_answer(&mut self, now: Millis, approval: &ApprovalView) {
        let scope = match approval.scope {
            Some(ApprovalScope::Session) => "session",
            Some(ApprovalScope::TaskClass) => "task_class",
            _ => return,
        };
        if approval.state != ApprovalState::Approved {
            return;
        }
        let Ok(Some(call)) = self.db.tool_call_by_approval(&approval.id.to_string()) else {
            return;
        };
        let Ok(Some(run)) = self.db.run(&call.run_id) else {
            return;
        };
        let scope_key = if scope == "session" {
            run.id.clone()
        } else {
            match self.orchestrator.task(approval.task_id) {
                Some(task) => task.envelope.task_class.clone(),
                None => return,
            }
        };
        let row = GrantRow {
            id: Uuid::new_v4().to_string(),
            tool: call.tool.clone(),
            scope: scope.to_string(),
            scope_key: scope_key.clone(),
            approval_id: Some(approval.id.to_string()),
            created_at: now,
            withdrawn_at: None,
        };
        let detail = json!({ "grant_id": row.id, "tool": row.tool, "scope": scope, "scope_key": scope_key, "approval_id": approval.id }).to_string();
        let _ = self.db.write(|w| {
            w.put_grant(&row)?;
            w.append_audit(
                now,
                "owner",
                "grant.create",
                Some(&approval.task_id.to_string()),
                &detail,
            )
        });
    }

    pub fn grants(&self) -> Result<Vec<GrantView>, CoreError> {
        Ok(self
            .db
            .grants()?
            .into_iter()
            .map(|row| GrantView {
                id: row.id,
                tool: row.tool,
                scope: row.scope,
                scope_key: row.scope_key,
                approval_id: row.approval_id,
                created_at: row.created_at,
                withdrawn_at: row.withdrawn_at,
            })
            .collect())
    }

    /// Withdraws a grant. It covers nothing from now on.
    pub fn withdraw_grant(&mut self, now: Millis, id: &str) -> Result<(), CoreError> {
        self.check_running()?;
        let detail = json!({ "grant_id": id }).to_string();
        let withdrawn = self.db.write(|w| {
            let done = w.withdraw_grant(id, now)?;
            if done {
                w.append_audit(now, "owner", "grant.withdraw", None, &detail)?;
            }
            Ok(done)
        })?;
        if withdrawn {
            Ok(())
        } else {
            Err(CoreError::NotFound)
        }
    }

    // ---- the tool registry and MCP servers ----

    /// The built-in tools, with the owner's choices and the MCP servers' tools from the database.
    pub(crate) fn load_tools(
        db: &geeg_storage::Database,
    ) -> Result<BTreeMap<String, ToolDef>, CoreError> {
        let mut tools: BTreeMap<String, ToolDef> = builtin_tools()
            .into_iter()
            .map(|tool| (tool.name.clone(), tool))
            .collect();
        for (name, def) in db.tools()? {
            let Ok(stored) = serde_json::from_str::<ToolDef>(&def) else {
                continue;
            };
            match (tools.get_mut(&name), &stored.source) {
                // A built-in keeps its own description and schema; the owner's class and switch stay.
                (Some(builtin), ToolSource::Builtin) => {
                    if stored.class_set_by_owner {
                        builtin.class = stored.class;
                        builtin.class_set_by_owner = true;
                    }
                    builtin.enabled = stored.enabled;
                }
                (None, ToolSource::Mcp { .. }) => {
                    tools.insert(name, stored);
                }
                _ => {}
            }
        }
        Ok(tools)
    }

    pub fn tools(&self) -> Vec<ToolView> {
        self.tool_defs
            .values()
            .map(|tool| ToolView {
                name: tool.name.clone(),
                description: tool.description.clone(),
                class: tool.class,
                class_set_by_owner: tool.class_set_by_owner,
                enabled: tool.enabled,
                source: match &tool.source {
                    ToolSource::Builtin => "builtin".to_string(),
                    ToolSource::Mcp { server, .. } => server.clone(),
                },
                server_says_read_only: tool.server_says_read_only,
            })
            .collect()
    }

    fn save_tool(&mut self, now: Millis, tool: &ToolDef, action: &str) -> Result<(), CoreError> {
        let def =
            serde_json::to_string(tool).map_err(|_| CoreError::Corrupt("a tool".to_string()))?;
        let detail =
            json!({ "tool": tool.name, "class": tool.class, "enabled": tool.enabled }).to_string();
        self.db.write(|w| {
            w.put_tool(&tool.name, &def, now)?;
            w.append_audit(now, "owner", action, Some(&tool.name), &detail)
        })?;
        self.tool_defs.insert(tool.name.clone(), tool.clone());
        Ok(())
    }

    /// The owner sets a tool's class. Only the owner can make a tool read-only.
    pub fn set_tool_class(
        &mut self,
        now: Millis,
        name: &str,
        class: ToolClass,
    ) -> Result<(), CoreError> {
        self.check_running()?;
        let mut tool = self
            .tool_defs
            .get(name)
            .cloned()
            .ok_or(CoreError::NotFound)?;
        tool.class = class;
        tool.class_set_by_owner = true;
        self.save_tool(now, &tool, "tool.class")
    }

    pub fn set_tool_enabled(
        &mut self,
        now: Millis,
        name: &str,
        enabled: bool,
    ) -> Result<(), CoreError> {
        self.check_running()?;
        let mut tool = self
            .tool_defs
            .get(name)
            .cloned()
            .ok_or(CoreError::NotFound)?;
        tool.enabled = enabled;
        self.save_tool(now, &tool, "tool.enabled")
    }

    pub fn mcp_servers(&self) -> Result<Vec<McpServerView>, CoreError> {
        Ok(self
            .db
            .mcp_servers()?
            .into_iter()
            .filter_map(|row| {
                let config: McpServerConfig = serde_json::from_str(&row.config).ok()?;
                let tools = self
                    .tool_defs
                    .values()
                    .filter(|tool| matches!(&tool.source, ToolSource::Mcp { server, .. } if *server == row.name))
                    .map(|tool| tool.name.clone())
                    .collect();
                Some(McpServerView {
                    name: row.name,
                    command: config.command,
                    args: config.args,
                    pinned_version: config.pinned_version,
                    enabled: row.enabled,
                    state: row.state,
                    detail: row.detail,
                    tools,
                })
            })
            .collect())
    }

    /// Adds an MCP server, or replaces the one with its name, and starts it.
    pub fn mcp_add(&mut self, now: Millis, config: McpServerConfig) -> Result<(), CoreError> {
        self.check_running()?;
        if !geeg_tool_registry::is_valid_name(&config.name) {
            return Err(CoreError::BadRequest(
                "A server's name is letters, digits, _ and -.".to_string(),
            ));
        }
        if config.command.trim().is_empty() || config.pinned_version.trim().is_empty() {
            return Err(CoreError::BadRequest(
                "A server needs a command and the exact version it must be.".to_string(),
            ));
        }
        let row = McpServerRow {
            name: config.name.clone(),
            config: serde_json::to_string(&config)
                .map_err(|_| CoreError::Corrupt("a server".to_string()))?,
            enabled: true,
            state: "starting".to_string(),
            detail: None,
            updated_at: now,
        };
        let detail = json!({ "name": config.name, "command": config.command, "args": config.args, "pinned_version": config.pinned_version }).to_string();
        self.db.write(|w| {
            w.put_mcp_server(&row)?;
            w.append_audit(now, "owner", "mcp.add", Some(&config.name), &detail)
        })?;
        if let Some(agents) = self.agents.as_ref()
            && let Some(handle) = agents.handle.clone()
        {
            start_mcp(handle, agents.mcp.clone(), config);
        }
        Ok(())
    }

    pub fn mcp_remove(&mut self, now: Millis, name: &str) -> Result<(), CoreError> {
        self.check_running()?;
        let gone: Vec<String> = self
            .tool_defs
            .values()
            .filter(|tool| matches!(&tool.source, ToolSource::Mcp { server, .. } if server == name))
            .map(|tool| tool.name.clone())
            .collect();
        let removed = self.db.write(|w| {
            let removed = w.delete_mcp_server(name)?;
            for tool in &gone {
                w.delete_tool(tool)?;
            }
            if removed {
                w.append_audit(now, "owner", "mcp.remove", Some(name), "{}")?;
            }
            Ok(removed)
        })?;
        for tool in &gone {
            self.tool_defs.remove(tool);
        }
        if let Some(agents) = self.agents.as_ref() {
            agents.mcp.remove(name);
        }
        if removed {
            Ok(())
        } else {
            Err(CoreError::NotFound)
        }
    }

    /// How starting a server went. A server not at its pin is not started, and the owner is told.
    pub(crate) fn mcp_started(
        &mut self,
        now: Millis,
        config: &McpServerConfig,
        outcome: Result<Vec<McpTool>, McpError>,
    ) {
        let (state, detail) = match &outcome {
            Ok(tools) => ("running", Some(format!("{} tools", tools.len()))),
            Err(error @ McpError::VersionMismatch { .. }) => ("refused", Some(error.to_string())),
            Err(error) => ("failed", Some(error.to_string())),
        };
        let row = McpServerRow {
            name: config.name.clone(),
            config: serde_json::to_string(config).unwrap_or_default(),
            enabled: true,
            state: state.to_string(),
            detail: detail.clone(),
            updated_at: now,
        };
        let mut fresh: Vec<ToolDef> = Vec::new();
        if let Ok(tools) = &outcome {
            for tool in tools {
                let Some(mut def) = ToolDef::from_mcp(
                    &config.name,
                    &tool.name,
                    &tool.description,
                    tool.input_schema.clone(),
                    tool.read_only_hint,
                ) else {
                    continue;
                };
                // What the owner chose for this tool before is kept.
                if let Some(old) = self.tool_defs.get(&def.name) {
                    if old.class_set_by_owner {
                        def.class = old.class;
                        def.class_set_by_owner = true;
                    }
                    def.enabled = old.enabled;
                }
                fresh.push(def);
            }
        }
        let stale: Vec<String> = self
            .tool_defs
            .values()
            .filter(|tool| matches!(&tool.source, ToolSource::Mcp { server, .. } if *server == config.name))
            .filter(|tool| !fresh.iter().any(|def| def.name == tool.name))
            .map(|tool| tool.name.clone())
            .collect();
        let audit = json!({ "name": config.name, "state": state, "detail": detail, "pinned_version": config.pinned_version }).to_string();
        let action = format!("mcp.{state}");
        let written = self.db.write(|w| {
            w.put_mcp_server(&row)?;
            for name in &stale {
                w.delete_tool(name)?;
            }
            for def in &fresh {
                let text = serde_json::to_string(def).unwrap_or_default();
                w.put_tool(&def.name, &text, now)?;
            }
            w.append_audit(now, "system", &action, Some(&config.name), &audit)
        });
        if written.is_ok() {
            for name in stale {
                self.tool_defs.remove(&name);
            }
            for def in fresh {
                self.tool_defs.insert(def.name.clone(), def);
            }
        }
        self.emit(
            now,
            "mcp.server",
            json!({ "name": config.name, "state": state }),
        );
    }

    // ---- memory ----

    pub fn memory_entries(&self) -> Result<Vec<MemoryView>, CoreError> {
        Ok(self
            .db
            .memory_all()?
            .into_iter()
            .map(MemoryView::of)
            .collect())
    }

    /// The owner writes or changes an entry.
    pub fn memory_put(
        &mut self,
        now: Millis,
        id: Option<&str>,
        scope: &str,
        scope_key: &str,
        title: &str,
        body: &str,
    ) -> Result<MemoryView, CoreError> {
        self.check_running()?;
        if !matches!(scope, "global" | "workspace" | "task_class") {
            return Err(CoreError::BadRequest(
                "A scope is global, workspace or task_class.".to_string(),
            ));
        }
        let (title, body) = (
            self.redactor.redact(title.trim()),
            self.redactor.redact(body.trim()),
        );
        if title.is_empty() || body.is_empty() {
            return Err(CoreError::BadRequest(
                "An entry needs a title and a body.".to_string(),
            ));
        }
        let existing = match id {
            Some(id) => Some(self.db.memory(id)?.ok_or(CoreError::NotFound)?),
            None => None,
        };
        let row = MemoryRow {
            id: existing
                .as_ref()
                .map_or_else(|| Uuid::new_v4().to_string(), |row| row.id.clone()),
            scope: scope.to_string(),
            scope_key: if scope == "global" {
                String::new()
            } else {
                scope_key.trim().to_string()
            },
            title: title.chars().take(200).collect(),
            body: body.chars().take(4_000).collect(),
            source_run_id: existing.as_ref().and_then(|row| row.source_run_id.clone()),
            created_at: existing.as_ref().map_or(now, |row| row.created_at),
            updated_at: now,
        };
        let detail = json!({ "id": row.id, "scope": row.scope, "title": row.title }).to_string();
        self.db.write(|w| {
            w.put_memory(&row)?;
            w.append_audit(now, "owner", "memory.put", Some(&row.id), &detail)
        })?;
        Ok(MemoryView::of(row))
    }

    pub fn memory_delete(&mut self, now: Millis, id: &str) -> Result<(), CoreError> {
        self.check_running()?;
        let deleted = self.db.write(|w| {
            let deleted = w.delete_memory(id)?;
            if deleted {
                w.append_audit(now, "owner", "memory.delete", Some(id), "{}")?;
            }
            Ok(deleted)
        })?;
        if deleted {
            Ok(())
        } else {
            Err(CoreError::NotFound)
        }
    }

    // ---- settings ----

    pub(crate) fn load_agent_settings(
        db: &geeg_storage::Database,
    ) -> Result<AgentSettings, StorageError> {
        Ok(db
            .setting(SETTINGS_KEY)?
            .and_then(|text| serde_json::from_str(&text).ok())
            .unwrap_or_default())
    }

    pub fn agent_settings(&self) -> AgentSettings {
        self.agent_settings.clone()
    }

    /// The owner changes the settings of agent runs. A run keeps the model it started with.
    pub fn set_agent_settings(
        &mut self,
        now: Millis,
        settings: AgentSettings,
    ) -> Result<(), CoreError> {
        self.check_running()?;
        for setting in settings.roles.values() {
            if setting.model.trim().is_empty() || setting.max_tokens == 0 {
                return Err(CoreError::BadRequest(
                    "Each role needs a model and a token limit.".to_string(),
                ));
            }
        }
        if settings.max_runs == 0 || settings.max_turns == 0 {
            return Err(CoreError::BadRequest(
                "Runs at once and model calls per run are at least 1.".to_string(),
            ));
        }
        if settings.max_runs > MAX_RUNS_LIMIT {
            return Err(CoreError::BadRequest(format!(
                "At most {MAX_RUNS_LIMIT} runs at once."
            )));
        }
        let text = serde_json::to_string(&settings)
            .map_err(|_| CoreError::Corrupt("the settings".to_string()))?;
        let detail = json!({ "setting": SETTINGS_KEY, "value": settings }).to_string();
        self.db.write(|w| {
            w.put_setting(SETTINGS_KEY, &text, now)?;
            w.append_audit(now, "owner", "settings.change", Some(SETTINGS_KEY), &detail)
        })?;
        self.agent_settings = settings;
        Ok(())
    }

    /// The newest rows of the audit log, newest first, for the audit screen.
    pub fn audit_newest(&self, limit: u32) -> Result<Vec<AuditView>, CoreError> {
        Ok(self
            .db
            .audit_newest(limit.min(5_000))?
            .into_iter()
            .map(|row| AuditView {
                seq: row.seq,
                at: row.at,
                actor: row.actor,
                action: row.action,
                subject: row.subject,
                detail: serde_json::from_str(&row.detail).unwrap_or(Value::Null),
            })
            .collect())
    }

    /// Records that a provider's key was set or forgotten. The key itself is never written.
    pub fn note_provider_key(
        &mut self,
        now: Millis,
        provider: &str,
        action: &str,
    ) -> Result<(), CoreError> {
        self.record(
            now,
            "owner",
            "provider.key",
            Some(provider),
            json!({ "action": action }),
        )
    }

    /// A secret the engine must never write, such as a provider's key.
    pub fn add_secret(&mut self, secret: &str) {
        self.redactor = std::mem::take(&mut self.redactor).with_secret(secret);
    }

    /// What the providers cost today.
    pub fn spend_today(&self, now: Millis) -> Result<SpendView, CoreError> {
        let day = local_day(now);
        let mut today = BTreeMap::new();
        let mut caps = BTreeMap::new();
        for provider in Provider::ALL {
            today.insert(
                provider.as_str().to_string(),
                self.db.spent_on(provider.as_str(), &day)?,
            );
            caps.insert(
                provider.as_str().to_string(),
                self.agent_settings.cap(provider),
            );
        }
        Ok(SpendView {
            day,
            today_micros: today,
            caps_micros: caps,
        })
    }

    // ---- the run view ----

    /// The newest run of a task, with its steps, tool calls and memory.
    pub fn run_view(&self, task_id: TaskId) -> Result<Option<RunView>, CoreError> {
        let Some(row) = self
            .db
            .runs_for_task(&task_id.to_string())?
            .into_iter()
            .last()
        else {
            return Ok(None);
        };
        let run: RunState = serde_json::from_str(&row.checkpoint)
            .map_err(|_| CoreError::Corrupt(format!("run {}", row.id)))?;
        let steps = self
            .db
            .run_steps(&row.id)?
            .into_iter()
            .map(|step| StepView {
                step: step.step,
                at: step.at,
                kind: step.kind,
                body: serde_json::from_str(&step.body).unwrap_or(Value::Null),
            })
            .collect();
        let tool_calls = self
            .db
            .tool_calls_for_run(&row.id)?
            .into_iter()
            .map(|call| ToolCallView {
                id: call.id,
                call_id: call.call_id,
                tool: call.tool,
                class: call.class,
                arguments: serde_json::from_str(&call.arguments).unwrap_or(Value::Null),
                warnings: serde_json::from_str(&call.warnings).unwrap_or_default(),
                state: call.state,
                approval_id: call.approval_id,
                grant_id: call.grant_id,
                result: call.result,
                is_error: call.is_error,
                created_at: call.created_at,
                started_at: call.started_at,
                ended_at: call.ended_at,
            })
            .collect();
        let mut memory = Vec::new();
        for id in self.db.memory_read_by(&row.id)? {
            if let Some(entry) = self.db.memory(&id)? {
                memory.push(MemoryView::of(entry));
            }
        }
        let live_text = self
            .agents
            .as_ref()
            .and_then(|agents| {
                agents
                    .live_text
                    .lock()
                    .ok()
                    .and_then(|map| map.get(&task_id).cloned())
            })
            .unwrap_or_default();
        Ok(Some(RunView {
            run_id: row.id,
            task_id,
            attempt: row.attempt,
            role: row.role,
            provider: row.provider,
            model: row.model,
            effort: row.effort,
            setting_was_default: run.setting_was_default,
            prompt_version: row.prompt_version,
            settings_hash: row.settings_hash,
            depth: row.depth,
            workspace: row.workspace,
            status: run.status.clone(),
            turns: row.turns,
            max_turns: run.limits.max_turns,
            input_tokens: row.input_tokens,
            output_tokens: row.output_tokens,
            cost_micros: row.cost_micros,
            budget_micros: run.limits.budget_micros,
            todo: run.todo.clone(),
            compactions: run.compactions,
            memory,
            steps,
            tool_calls,
            live_text,
            started_at: row.started_at,
            updated_at: row.updated_at,
            ended_at: row.ended_at,
        }))
    }
}
