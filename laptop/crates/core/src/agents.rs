//! The agent runtime as a device of the laptop (`docs/ARCHITECTURE.md`, sections 9 and 10).
//!
//! To the orchestrator it is one more device: tier local, capability `agent`, two slots by
//! default. It claims the offers of `agent` tasks, sends heartbeats for their leases and reports
//! their results, through the same path as any device. Each run works on a thread of its own and
//! comes back into the engine through a [`CoreHandle`] for everything that touches the database,
//! approvals or grants. Model calls and tool calls happen outside the engine's lock.

use std::collections::BTreeMap;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, MutexGuard};
use std::time::Duration;

use geeg_agent_runtime::{
    Host, RunState, SpendDecision, StepOutcome, StepRecord, ToolOutcome, step,
};
use geeg_model_gateway::{
    Delta, ModelError, ModelGateway, ModelReply, ModelRequest, Price, Role, RoleSetting, ToolCall,
};
use geeg_orchestrator::{DeclineReason, DeviceInfo, Effect, Event, Tier};
use geeg_protocol::types::{DeviceId, LeaseId, Millis, State, TaskId};
use geeg_storage::ArtifactStore;
use geeg_tool_registry::registry::{
    AGENT_COLLECT, AGENT_SPAWN, ARTIFACT_SAVE, FS_LIST, FS_READ, FS_SEARCH, FS_WRITE,
    MEMORY_SEARCH, MEMORY_WRITE, SHELL_RUN, TODO_UPDATE, WORKER_COLLECT, WORKER_DISPATCH,
};
use geeg_tool_registry::{
    McpClient, McpServerConfig, ToolDef, ToolSource, Workspace, fs_tools, shell,
};
use serde_json::Value;

use crate::runtime::CoreHandle;

/// What the app gives the engine for agent runs.
#[derive(Clone)]
pub struct AgentSetup {
    pub gateway: Arc<dyn ModelGateway>,
    /// The most leases the device holds. It is raised to [`DEVICE_SLOTS`] when lower, so that a
    /// run that waits for its subagents never keeps them from starting. How many runs of the
    /// owner's own tasks are active at once is the setting `max_runs`.
    pub slots: u32,
}

/// The most runs of the owner's own tasks the setting allows at once.
pub const MAX_RUNS_LIMIT: u32 = 4;

/// The most subagents one run may have going at once.
pub(crate) const CHILDREN_AT_ONCE: usize = 3;

/// Leases the device may hold: every run the setting allows, each with its subagents and
/// theirs (depth is at most two).
pub const DEVICE_SLOTS: u32 =
    MAX_RUNS_LIMIT * (1 + CHILDREN_AT_ONCE as u32 + (CHILDREN_AT_ONCE * CHILDREN_AT_ONCE) as u32);

impl std::fmt::Debug for AgentSetup {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("AgentSetup")
            .field("slots", &self.slots)
            .finish_non_exhaustive()
    }
}

/// How long a waiting run sleeps before it looks again.
const WAIT_POLL: Duration = Duration::from_millis(200);

/// A run of this device that holds a lease.
pub(crate) struct Live {
    pub attempt: u32,
    pub lease_id: LeaseId,
    pub cancel: Arc<AtomicBool>,
    /// Its thread was started.
    pub started: bool,
}

/// The text of each run's reply while it arrives, for the run view.
pub(crate) type LiveText = Arc<Mutex<BTreeMap<TaskId, String>>>;

/// The MCP servers that run, shared with the runs' threads. One call at a time per server.
#[derive(Default)]
pub(crate) struct McpServers {
    clients: Mutex<BTreeMap<String, Arc<Mutex<McpClient>>>>,
}

impl McpServers {
    fn lock(&self) -> MutexGuard<'_, BTreeMap<String, Arc<Mutex<McpClient>>>> {
        self.clients
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
    }

    pub fn put(&self, name: &str, client: McpClient) {
        let old = self
            .lock()
            .insert(name.to_string(), Arc::new(Mutex::new(client)));
        if let Some(old) = old {
            stop_elsewhere(old);
        }
    }

    pub fn remove(&self, name: &str) {
        let old = self.lock().remove(name);
        if let Some(old) = old {
            stop_elsewhere(old);
        }
    }

    pub fn get(&self, name: &str) -> Option<Arc<Mutex<McpClient>>> {
        self.lock().get(name).cloned()
    }

    pub fn stop_all(&self) {
        let all: Vec<_> = std::mem::take(&mut *self.lock()).into_values().collect();
        for client in all {
            client
                .lock()
                .unwrap_or_else(|poisoned| poisoned.into_inner())
                .stop();
        }
    }
}

/// Stops a client that left the map on a thread of its own: a run may hold it for a call of up
/// to five minutes, and the engine must not wait for that.
fn stop_elsewhere(client: Arc<Mutex<McpClient>>) {
    let _ = std::thread::Builder::new()
        .name("geeg-mcp-stop".to_string())
        .spawn(move || {
            client
                .lock()
                .unwrap_or_else(|poisoned| poisoned.into_inner())
                .stop();
        });
}

pub(crate) struct Agents {
    pub info: DeviceInfo,
    pub gateway: Arc<dyn ModelGateway>,
    heartbeat_ms: Millis,
    last_heartbeat_at: Option<Millis>,
    inbox: Vec<Effect>,
    pub live: BTreeMap<TaskId, Live>,
    pub handle: Option<CoreHandle>,
    pub mcp: Arc<McpServers>,
    pub live_text: LiveText,
}

impl Agents {
    pub fn new(setup: &AgentSetup, heartbeat_ms: Millis) -> Agents {
        let capabilities = BTreeMap::from([("agent".to_string(), 1.0)]);
        Agents {
            info: DeviceInfo {
                id: DeviceId::from_public_key(b"geeg harness agent runtime"),
                tier: Tier::Local,
                capabilities,
                slots: setup.slots.max(DEVICE_SLOTS),
                policy: Default::default(),
            },
            gateway: setup.gateway.clone(),
            heartbeat_ms,
            last_heartbeat_at: None,
            inbox: Vec::new(),
            live: BTreeMap::new(),
            handle: None,
            mcp: Arc::new(McpServers::default()),
            live_text: Arc::new(Mutex::new(BTreeMap::new())),
        }
    }

    pub fn id(&self) -> &DeviceId {
        &self.info.id
    }

    /// Takes what the orchestrator sends to this device, and the changes of its tasks.
    pub fn receive(&mut self, effect: &Effect) {
        let mine = match effect {
            Effect::Offer { device_id, .. }
            | Effect::CancelSent { device_id, .. }
            | Effect::HeartbeatAck { device_id, .. }
            | Effect::ClaimRefused { device_id, .. } => *device_id == self.info.id,
            Effect::StateChanged { task_id, .. } => self.live.contains_key(task_id),
            _ => false,
        };
        if !mine {
            return;
        }
        // A cancel reaches the run at once, not at the next tick: no tool or model call may start
        // for a task that ended.
        let ended = match effect {
            Effect::CancelSent { task_id, .. } => Some(*task_id),
            Effect::StateChanged { task_id, to, .. }
                if !matches!(to, State::Running | State::NeedsApproval | State::Assigned) =>
            {
                Some(*task_id)
            }
            _ => None,
        };
        if let Some(live) = ended.and_then(|task_id| self.live.get(&task_id)) {
            live.cancel.store(true, Ordering::SeqCst);
        }
        self.inbox.push(effect.clone());
    }

    /// Whether the run of this task may still act: it holds the lease, and was not canceled.
    pub fn may_act(&self, task_id: &TaskId, lease_id: &LeaseId) -> bool {
        self.live
            .get(task_id)
            .is_some_and(|live| live.lease_id == *lease_id && !live.cancel.load(Ordering::SeqCst))
    }

    fn end(&mut self, task_id: &TaskId) {
        if let Some(live) = self.live.remove(task_id) {
            live.cancel.store(true, Ordering::SeqCst);
        }
    }

    /// What the device sends now: its answers to offers, and a heartbeat when one is due. The
    /// runs it claimed start when the engine has room for them. A task of the owner's own is
    /// claimed only while fewer than `max_runs` such tasks are held; the others are declined and
    /// offered again after a rest, so they never hold the places subagents need.
    pub fn act(
        &mut self,
        now: Millis,
        is_child: &dyn Fn(&TaskId) -> bool,
        max_runs: usize,
    ) -> Vec<Event> {
        let mut out = Vec::new();
        for effect in std::mem::take(&mut self.inbox) {
            match effect {
                Effect::Offer {
                    task_id,
                    attempt,
                    lease_id,
                    ..
                } => {
                    let full = self.live.len() >= self.info.slots as usize;
                    let own_held = self.live.keys().filter(|id| !is_child(id)).count();
                    let too_many = !is_child(&task_id) && own_held >= max_runs;
                    // Without the runtime there is no thread to run on: the offer is declined
                    // and goes elsewhere or waits.
                    if full || too_many || self.handle.is_none() {
                        out.push(Event::Decline {
                            device_id: self.info.id.clone(),
                            task_id,
                            attempt,
                            lease_id,
                            reason: DeclineReason::Busy,
                        });
                        continue;
                    }
                    self.live.insert(
                        task_id,
                        Live {
                            attempt,
                            lease_id,
                            cancel: Arc::new(AtomicBool::new(false)),
                            started: false,
                        },
                    );
                    out.push(Event::Claim {
                        device_id: self.info.id.clone(),
                        task_id,
                        attempt,
                        lease_id,
                    });
                }
                Effect::CancelSent { task_id, .. } => self.end(&task_id),
                Effect::HeartbeatAck { abandon, .. } => {
                    let gone: Vec<TaskId> = self
                        .live
                        .iter()
                        .filter(|(_, live)| abandon.contains(&live.lease_id))
                        .map(|(task_id, _)| *task_id)
                        .collect();
                    for task_id in gone {
                        self.end(&task_id);
                    }
                }
                Effect::ClaimRefused {
                    task_id, lease_id, ..
                } if self
                    .live
                    .get(&task_id)
                    .is_some_and(|live| live.lease_id == lease_id) =>
                {
                    self.end(&task_id)
                }
                Effect::StateChanged { task_id, to, .. } => {
                    // A task that is no longer running or waiting for the owner has no run.
                    if !matches!(to, State::Running | State::NeedsApproval | State::Assigned) {
                        self.end(&task_id);
                    }
                }
                _ => {}
            }
        }
        if self
            .last_heartbeat_at
            .is_none_or(|at| now - at >= self.heartbeat_ms)
        {
            out.push(Event::Heartbeat {
                device_id: self.info.id.clone(),
                leases: self.live.values().map(|live| live.lease_id).collect(),
            });
            self.last_heartbeat_at = Some(now);
        }
        out
    }

    /// Stops every run at its next step.
    pub fn stop_all(&mut self) {
        for live in self.live.values() {
            live.cancel.store(true, Ordering::SeqCst);
        }
        self.mcp.stop_all();
    }
}

/// What the engine decided about a tool call.
pub(crate) enum Authorized {
    /// Its result is known already: refused, switched off, or read from the database.
    Done(ToolOutcome),
    /// It waits for the owner or for child tasks.
    Wait,
    /// It may run now. `row` is its record.
    Run { row: String, tool: ToolDef },
}

/// Everything a run's thread needs.
pub(crate) struct RunThread {
    pub handle: CoreHandle,
    pub gateway: Arc<dyn ModelGateway>,
    pub cancel: Arc<AtomicBool>,
    pub lease_id: LeaseId,
    pub workspace: Workspace,
    pub mcp: Arc<McpServers>,
    pub live_text: LiveText,
    pub artifact_limit: u64,
    /// The files of artifacts: an artifact is hashed and written here, outside the engine.
    pub artifacts: Arc<ArtifactStore>,
}

impl RunThread {
    /// Starts the run's thread. It ends when the run ends, or is canceled.
    pub fn spawn(self, mut run: RunState) {
        let name = format!("geeg-run-{}", &run.run_id[..8.min(run.run_id.len())]);
        let _ = std::thread::Builder::new().name(name).spawn(move || {
            let mut host = self;
            loop {
                if !host.handle.alive() {
                    // The app is stopping: the state is in the database, and the run goes on
                    // after the next start.
                    return;
                }
                match step(&mut run, &mut host) {
                    StepOutcome::Continue => {}
                    StepOutcome::Waiting => std::thread::sleep(WAIT_POLL),
                    StepOutcome::Finished => break,
                }
            }
            let lease_id = host.lease_id;
            let finished = run.clone();
            host.handle
                .call(move |engine, now| engine.agent_run_ended(now, lease_id, &finished));
            if let Ok(mut texts) = host.live_text.lock() {
                texts.remove(&run.task_id);
            }
        });
    }

    /// Runs a tool that the engine allowed, outside its lock.
    fn execute(&self, run: &RunState, call: &ToolCall, tool: &ToolDef) -> (String, bool) {
        let cancel = self.cancel.clone();
        let cancelled = move || cancel.load(Ordering::SeqCst);
        let text = |input: &Value, name: &str| -> Option<String> {
            input.get(name).and_then(Value::as_str).map(str::to_string)
        };
        match &tool.source {
            ToolSource::Mcp { server, tool } => {
                let Some(client) = self.mcp.get(server) else {
                    return (format!("The MCP server {server} does not run now."), true);
                };
                let mut client = client
                    .lock()
                    .unwrap_or_else(|poisoned| poisoned.into_inner());
                match client.call_tool(
                    tool,
                    call.input.clone(),
                    Duration::from_secs(300),
                    &cancelled,
                ) {
                    Ok(result) => (result.text, result.is_error),
                    Err(error) => (format!("The MCP call failed: {error}."), true),
                }
            }
            ToolSource::Builtin => match call.name.as_str() {
                FS_READ | FS_LIST | FS_SEARCH | FS_WRITE => {
                    match fs_tools::run(&self.workspace, &call.name, &call.input) {
                        Ok(text) => (text, false),
                        Err(error) => (error.0, true),
                    }
                }
                SHELL_RUN => {
                    let Some(command) = text(&call.input, "command") else {
                        return ("The input needs a command.".to_string(), true);
                    };
                    let seconds = call
                        .input
                        .get("timeout_s")
                        .and_then(Value::as_u64)
                        .unwrap_or(120)
                        .clamp(1, 900);
                    match shell::run(
                        &command,
                        self.workspace.root(),
                        Duration::from_secs(seconds),
                        &cancelled,
                    ) {
                        Ok(outcome) => (outcome.for_model(), !outcome.succeeded()),
                        Err(error) => (format!("The command could not start: {error}."), true),
                    }
                }
                TODO_UPDATE => {
                    let count = call
                        .input
                        .get("items")
                        .and_then(Value::as_array)
                        .map_or(0, Vec::len);
                    (format!("The todo list has {count} items."), false)
                }
                ARTIFACT_SAVE => {
                    let Some(path) = text(&call.input, "path") else {
                        return ("The input needs a path.".to_string(), true);
                    };
                    let real = match self.workspace.existing(&path) {
                        Ok(real) => real,
                        Err(error) => return (error.to_string(), true),
                    };
                    let size = std::fs::metadata(&real).map_or(0, |meta| meta.len());
                    if size > self.artifact_limit {
                        return (
                            format!(
                                "{path} is larger than an artifact may be ({} bytes).",
                                self.artifact_limit
                            ),
                            true,
                        );
                    }
                    let bytes = match std::fs::read(&real) {
                        Ok(bytes) => bytes,
                        Err(error) => {
                            return (format!("{path} could not be read: {}.", error.kind()), true);
                        }
                    };
                    let name = text(&call.input, "name").unwrap_or_else(|| {
                        real.file_name().map_or_else(
                            || "artifact".to_string(),
                            |name| name.to_string_lossy().into_owned(),
                        )
                    });
                    // Hashed and written here, so the engine is not held up by a large file.
                    let sha = match self.artifacts.put_bytes(&bytes) {
                        Ok(sha) => sha,
                        Err(error) => {
                            return (format!("The artifact could not be kept: {error}."), true);
                        }
                    };
                    let size = bytes.len() as u64;
                    drop(bytes);
                    let run = run.clone();
                    self.handle
                        .call(move |engine, now| {
                            engine.agent_artifact_save(now, &run, &name, &sha, size)
                        })
                        .unwrap_or_else(|| ("The app is stopping.".to_string(), true))
                }
                WORKER_COLLECT | AGENT_COLLECT => {
                    // Only when the owner made collecting a side-effect tool and allowed it:
                    // otherwise the engine answers it without a record. It waits for the
                    // children here, and stops waiting when the run is canceled.
                    loop {
                        let (run, call) = (run.clone(), call.clone());
                        match self
                            .handle
                            .call(move |engine, _| engine.agent_collect_now(&run, &call))
                        {
                            None => return ("The app is stopping.".to_string(), true),
                            Some(Err(message)) => return (message, true),
                            Some(Ok(Some(text))) => return (text, false),
                            Some(Ok(None)) => {}
                        }
                        if cancelled() {
                            return ("The run was canceled.".to_string(), true);
                        }
                        std::thread::sleep(WAIT_POLL);
                    }
                }
                MEMORY_SEARCH | MEMORY_WRITE | WORKER_DISPATCH | AGENT_SPAWN => {
                    let (run, call) = (run.clone(), call.clone());
                    self.handle
                        .call(move |engine, now| engine.agent_engine_tool(now, &run, &call))
                        .unwrap_or_else(|| ("The app is stopping.".to_string(), true))
                }
                other => (format!("There is no tool named {other}."), true),
            },
        }
    }
}

impl Host for RunThread {
    fn now(&self) -> Millis {
        self.handle.now().unwrap_or_default()
    }

    fn cancelled(&self) -> bool {
        self.cancel.load(Ordering::SeqCst) || !self.handle.alive()
    }

    fn setting(&self, role: Role) -> (RoleSetting, bool) {
        self.handle
            .call(move |engine, _| engine.role_setting(role))
            .unwrap_or_else(|| (geeg_model_gateway::default_role(role), true))
    }

    fn price(&self, model: &str) -> Option<Price> {
        let model = model.to_string();
        self.handle
            .call(move |engine, _| engine.price_of(&model))
            .flatten()
    }

    fn spend(
        &mut self,
        run: &RunState,
        role: Role,
        setting: &RoleSetting,
        estimate: u64,
    ) -> SpendDecision {
        let (run, setting) = (run.clone(), setting.clone());
        self.handle
            .call(move |engine, now| engine.agent_spend(now, &run, role, &setting, estimate))
            .unwrap_or(SpendDecision::Stop {
                code: "canceled".to_string(),
                message: "The app is stopping.".to_string(),
            })
    }

    fn model(
        &mut self,
        run: &RunState,
        _role: Role,
        request: &ModelRequest,
        on_delta: &mut dyn FnMut(Delta),
    ) -> Result<ModelReply, ModelError> {
        let cancel = self.cancel.clone();
        let handle = self.handle.clone();
        let texts = self.live_text.clone();
        let task_id = run.task_id;
        if let Ok(mut map) = texts.lock() {
            map.insert(task_id, String::new());
        }
        self.gateway.call(
            request,
            &mut |delta| {
                if let (Delta::Text(text), Ok(mut map)) = (&delta, texts.lock()) {
                    let entry = map.entry(task_id).or_default();
                    if entry.len() < 256 * 1024 {
                        entry.push_str(text);
                    }
                }
                on_delta(delta);
            },
            &move || cancel.load(Ordering::SeqCst) || !handle.alive(),
        )
    }

    fn spent(&mut self, run: &RunState, role: Role, reply: &ModelReply, cost: u64) {
        let (run, reply) = (run.clone(), reply.clone());
        self.handle
            .call(move |engine, now| engine.agent_spent(now, &run, role, &reply, cost));
    }

    fn tool(&mut self, run: &RunState, call: &ToolCall) -> ToolOutcome {
        let workspace = self.workspace.root().to_path_buf();
        let decided = {
            let (run, call) = (run.clone(), call.clone());
            self.handle
                .call(move |engine, now| engine.agent_authorize(now, &run, &call, &workspace))
        };
        match decided {
            None => ToolOutcome::EndRun {
                code: "canceled".to_string(),
                message: "The app is stopping.".to_string(),
                retryable: true,
            },
            Some(Authorized::Done(outcome)) => outcome,
            Some(Authorized::Wait) => ToolOutcome::Waiting,
            Some(Authorized::Run { row, tool }) => {
                let (content, is_error) = self.execute(run, call, &tool);
                let (run, call) = (run.clone(), call.clone());
                let kept = self.handle.call(move |engine, now| {
                    engine.agent_tool_done(now, &run, &row, &call, &content, is_error)
                });
                match kept {
                    Some(content) => ToolOutcome::Done { content, is_error },
                    None => ToolOutcome::EndRun {
                        code: "canceled".to_string(),
                        message: "The app is stopping.".to_string(),
                        retryable: true,
                    },
                }
            }
        }
    }

    fn checkpoint(&mut self, run: &RunState, step: &StepRecord) -> Result<(), String> {
        let (run, step) = (run.clone(), step.clone());
        self.handle
            .call(move |engine, now| engine.agent_checkpoint(now, &run, &step))
            .unwrap_or_else(|| Err("the app is stopping".to_string()))
    }
}

/// Starts an MCP server outside the engine's lock, and tells the engine how it went.
pub(crate) fn start_mcp(handle: CoreHandle, mcp: Arc<McpServers>, config: McpServerConfig) {
    let _ = std::thread::Builder::new()
        .name(format!("geeg-mcp-{}", config.name))
        .spawn(move || {
            let started = McpClient::start(&config, Duration::from_secs(30));
            let outcome = match started {
                Ok(mut client) => match client.list_tools(Duration::from_secs(30)) {
                    Ok(tools) => {
                        mcp.put(&config.name, client);
                        Ok(tools)
                    }
                    Err(error) => {
                        client.stop();
                        Err(error)
                    }
                },
                Err(error) => Err(error),
            };
            handle.call(move |engine, now| engine.mcp_started(now, &config, outcome));
        });
}
