//! The loop itself: one event at a time, stored before anything is done about it.

use std::collections::{BTreeMap, BTreeSet};
use std::fs::{self, File, OpenOptions};
use std::path::{Path, PathBuf};

use geeg_orchestrator::{
    Cause, Config, Decision, Disposition, Effect, Event, Orchestrator, Outcome, PowerPolicy,
    ResultReport, Task,
};
use geeg_protocol::schema::{self, Schema};
use geeg_protocol::types::{
    Action, ArtifactPolicy, Budget, DeviceId, Envelope, Inputs, LeaseId, Millis, Origin,
    Requirement, Sensitivity, State, TaskId, TaskKind,
};
use std::sync::Arc;

use geeg_secrets::{Protector, load_or_create_key};
use geeg_storage::{
    ArtifactError, ArtifactStore, Database, EventRow, IMPORTED_SETTING, StorageError, TaskRow,
    Writer,
};
use geeg_telemetry::{EventFile, Redactor};
use serde::Serialize;
use serde_json::{Value, json};
use uuid::Uuid;

use crate::agents::{AgentSetup, Agents, Live};
use crate::approvals::{ApprovalView, push_notes};
use crate::fake::{Act, FakeDevice};
use crate::links::{Devices, state_message};
use crate::runs::AgentSettings;
use crate::view::{CoreError, LogEntry, NewTask, TaskView};
use geeg_tool_registry::ToolDef;

/// The kind of a log row that holds an event as it came in. These rows are what a replay reads.
const INPUT: &str = "in";
/// The kind of a log row that holds a task's change of state.
const TASK: &str = "task";
/// The kind of a log row that holds something the laptop sent or recorded.
const OUTPUT: &str = "out";

/// Where the core keeps its files. All of them are in the app's own data folder.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Paths {
    pub database: PathBuf,
    /// The database key, wrapped by DPAPI, beside the database.
    pub key_file: PathBuf,
    /// The local event file, as JSON Lines.
    pub event_file: PathBuf,
    /// Held locked while an engine runs, so that only one does.
    pub lock_file: PathBuf,
    /// The folder of artifacts, each named by its SHA-256.
    pub artifact_dir: PathBuf,
}

impl Paths {
    pub fn in_dir(dir: &Path) -> Paths {
        Paths {
            database: dir.join("geeg-harness.db"),
            key_file: dir.join("geeg-harness.key"),
            event_file: dir.join("logs").join("events.jsonl"),
            lock_file: dir.join("geeg-harness.lock"),
            artifact_dir: dir.join("artifacts"),
        }
    }
}

#[derive(Clone, Debug)]
pub struct Options {
    /// Start the built-in fake device. For debug builds only.
    pub fake_device: bool,
    pub config: Config,
    /// How long an approval request waits for an answer before it expires (ADR 0010).
    pub approval_ms: Millis,
    /// The largest artifact the laptop takes (`docs/PROTOCOL.md`, section 11).
    pub artifact_limit_bytes: u64,
    /// The agent runtime, with the model interface it calls. `None` runs no agent task.
    pub agents: Option<AgentSetup>,
}

impl Default for Options {
    fn default() -> Options {
        Options {
            fake_device: false,
            // Every phone the app sees is a real phone, so the power policy is on (ADR 0004).
            config: Config {
                power: Some(PowerPolicy::default()),
                ..Config::default()
            },
            approval_ms: 15 * 60 * 1_000,
            artifact_limit_bytes: 256 * 1024 * 1024,
            agents: None,
        }
    }
}

/// An unfinished artifact older than this is deleted when the core starts, and every hour.
const PARTIAL_KEPT: std::time::Duration = std::time::Duration::from_secs(24 * 60 * 60);

/// How often unfinished artifacts are swept while the core runs.
const SWEEP_EVERY_MS: Millis = 60 * 60 * 1_000;

/// A message for a phone that must arrive. It is put in the outbox in the same write as the
/// change it tells of, and stays there until the phone acknowledges it.
#[derive(Clone, Debug)]
pub(crate) struct Note {
    pub device_id: DeviceId,
    pub msg_id: String,
    /// The message type, such as `task.state`.
    pub kind: &'static str,
    /// What it is about: a task or an approval.
    pub subject: String,
    pub body: String,
    /// It replaces an older message of the same type about the same subject that still waits.
    pub replace: bool,
}

/// The answer to a request to create a task.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct Created {
    pub task: TaskView,
    /// True when the same request was made before: this is the task from then.
    pub duplicate: bool,
}

pub struct Engine {
    pub(crate) db: Database,
    pub(crate) orchestrator: Orchestrator,
    pub(crate) config: Config,
    fake: Option<FakeDevice>,
    /// Phones: the open pairing, the paired devices and their connections.
    pub(crate) devices: Devices,
    /// The approval requests nobody has answered yet.
    pub(crate) approvals: BTreeMap<Uuid, ApprovalView>,
    pub(crate) approval_ms: Millis,
    /// What was last written for each task, and whether that was a final state. A task is
    /// written again only when it differs from this.
    written: BTreeMap<TaskId, (String, bool)>,
    /// Log entries made since they were last taken.
    pub(crate) fresh: Vec<LogEntry>,
    pub(crate) stopped: Option<String>,
    /// Removes anything shaped like a key from what is stored and written.
    pub(crate) redactor: Redactor,
    /// The local event file. `None` when it could not be opened or written: telemetry never
    /// stops the core.
    events: Option<EventFile>,
    /// When the engine last saw the time. A long gap means the laptop slept.
    last_seen_at: Millis,
    /// The files of artifacts. Shared with the transport, which writes the bytes.
    pub(crate) artifacts: Arc<ArtifactStore>,
    pub(crate) artifact_limit: u64,
    /// When progress was last kept for each task, so that a chatty phone fills nothing.
    pub(crate) progress_kept_at: BTreeMap<TaskId, Millis>,
    /// The agent runtime, as a device of the laptop.
    pub(crate) agents: Option<Agents>,
    pub(crate) agent_settings: AgentSettings,
    /// The tool registry: the built-in tools and the MCP servers' tools, with their classes.
    pub(crate) tool_defs: BTreeMap<String, ToolDef>,
    /// The app's data folder.
    pub(crate) data_dir: PathBuf,
    /// The artifacts each phone completed lately, with when and how large, for the hourly limit.
    pub(crate) uploads: BTreeMap<DeviceId, Vec<(Millis, u64)>>,
    /// When unfinished uploads were last swept.
    swept_at: Millis,
    /// What each agent run's model call on its way may cost at worst, by run.
    pub(crate) spend_held: BTreeMap<String, crate::runs::SpendHeld>,
    /// When a result was first refused because a file it names had not arrived, by task and
    /// lease. A file that has not come within [`crate::work::RESULT_WAIT_MS`] is not coming.
    pub(crate) result_waits: BTreeMap<(TaskId, LeaseId), Millis>,
    /// Locked for as long as this engine lives. The operating system frees it if the process dies.
    _lock: File,
}

/// A gap between two looks at the clock longer than this means the laptop slept or stood still.
/// The app looks every second.
const SLEEP_GAP_MS: Millis = 15_000;

/// Takes the data folder for this engine alone. Two engines on one database would each run
/// every task, and on a first start each would make its own database key.
pub(crate) fn lock_folder(path: &Path) -> Result<File, CoreError> {
    let failed = |error: std::io::Error| {
        CoreError::Storage(StorageError::Io {
            what: "lock the data folder",
            kind: error.kind(),
        })
    };
    if let Some(folder) = path.parent() {
        fs::create_dir_all(folder).map_err(failed)?;
    }
    let file = OpenOptions::new()
        .create(true)
        .truncate(false)
        .write(true)
        .open(path)
        .map_err(failed)?;
    match file.try_lock() {
        Ok(()) => Ok(file),
        Err(std::fs::TryLockError::WouldBlock) => Err(CoreError::AlreadyRunning),
        Err(std::fs::TryLockError::Error(error)) => Err(failed(error)),
    }
}

/// Who an event came from, for the audit log.
fn actor_of(event: &Event) -> String {
    match event {
        // A task the owner sent from a phone is recorded as coming from that phone.
        Event::Submit { tasks } => tasks
            .first()
            .and_then(|task| task.origin_device_id.as_ref())
            .map_or_else(|| "owner".to_string(), |id| format!("device:{id}")),
        Event::Cancel { .. } | Event::Decide { .. } => "owner".to_string(),
        Event::DeviceSeen { device } => format!("device:{}", device.id),
        Event::DeviceGone { device_id }
        | Event::DeviceRemoved { device_id }
        | Event::Heartbeat { device_id, .. }
        | Event::DeviceStatus { device_id, .. }
        | Event::Claim { device_id, .. }
        | Event::Decline { device_id, .. }
        | Event::Result { device_id, .. } => format!("device:{device_id}"),
        Event::ApprovalNeeded { .. }
        | Event::ApprovalResolved { .. }
        | Event::Tick
        | Event::Restarted => "system".to_string(),
        Event::Imported => "import".to_string(),
    }
}

fn name_of<T: Serialize>(value: &T) -> String {
    match serde_json::to_value(value) {
        Ok(serde_json::Value::String(name)) => name,
        _ => String::new(),
    }
}

fn row_of(task: &Task, runtime: String) -> Result<TaskRow, CoreError> {
    let envelope = &task.envelope;
    Ok(TaskRow {
        id: envelope.task_id.to_string(),
        idempotency_key: envelope.idempotency_key.clone(),
        origin: name_of(&envelope.origin),
        origin_device_id: envelope.origin_device_id.as_ref().map(|id| id.to_string()),
        parent_task_id: envelope.parent_task_id.map(|id| id.to_string()),
        kind: name_of(&envelope.kind),
        task_class: envelope.task_class.clone(),
        sensitivity: name_of(&envelope.sensitivity),
        goal: envelope.goal.clone(),
        priority: envelope.priority,
        state: task.state.as_str().to_string(),
        attempt_count: task.attempt,
        depends_on: envelope
            .depends_on
            .iter()
            .map(|id| id.to_string())
            .collect(),
        envelope: serde_json::to_string(envelope)
            .map_err(|_| CoreError::Corrupt("a task could not be written".to_string()))?,
        runtime,
        error_code: task
            .error
            .as_ref()
            .map(|error| error.code.as_str().to_string()),
        error_message: task.error.as_ref().map(|error| error.message.clone()),
        created_at: envelope.created_at,
        updated_at: task.updated_at,
    })
}

/// The task an event is about, for the log's task column.
fn task_of_event(event: &Event) -> Option<TaskId> {
    match event {
        Event::Submit { tasks } if tasks.len() == 1 => Some(tasks[0].task_id),
        Event::Cancel { task_id }
        | Event::Decide { task_id, .. }
        | Event::Claim { task_id, .. }
        | Event::Decline { task_id, .. }
        | Event::ApprovalNeeded { task_id }
        | Event::ApprovalResolved { task_id, .. } => Some(*task_id),
        Event::Result { report, .. } => Some(report.task_id),
        _ => None,
    }
}

fn entry_of(row: EventRow) -> LogEntry {
    LogEntry {
        seq: row.seq,
        at: row.at,
        kind: row.kind,
        task_id: row
            .task_id
            .and_then(|id| Uuid::parse_str(&id).ok())
            .map(TaskId),
        body: serde_json::from_str(&row.body).unwrap_or(serde_json::Value::Null),
    }
}

impl Engine {
    /// Opens the database, brings back every task, and tells the orchestrator that the laptop
    /// started. On the very first start it makes the database and its key.
    pub fn open(
        paths: &Paths,
        protector: &dyn Protector,
        options: Options,
        now: Millis,
    ) -> Result<Engine, CoreError> {
        let lock = lock_folder(&paths.lock_file)?;
        // A restore or an import was cut off and could not be undone. Opening now would make a
        // new key, or an empty database, beside files that are half moved.
        if let Some(dir) = paths.database.parent()
            && dir.join(crate::backup::JOURNAL_FILE).exists()
        {
            return Err(CoreError::BadRequest(format!(
                "A restore or an import was cut off and could not be undone, so the data folder is not opened. {} in it names where each file went.",
                crate::backup::JOURNAL_FILE
            )));
        }
        let key = load_or_create_key(&paths.key_file, protector)?;
        let mut db = Database::open(&paths.database, key.expose(), now)?;
        drop(key);
        let artifacts = ArtifactStore::open(&paths.artifact_dir).map_err(|error| match error {
            ArtifactError::Io { what, kind } => CoreError::Storage(StorageError::Io { what, kind }),
            other => CoreError::Corrupt(other.to_string()),
        })?;
        // A transfer nobody finished within a day is not coming back.
        if let Some(before) = std::time::SystemTime::now().checked_sub(PARTIAL_KEPT) {
            artifacts.sweep(before);
        }
        let devices = Devices::load(&mut db, now)?;
        let mut approvals = BTreeMap::new();
        for row in db.approvals_pending()? {
            let approval = ApprovalView::from_row(&row)
                .ok_or_else(|| CoreError::Corrupt(format!("approval {}", row.id)))?;
            approvals.insert(approval.id, approval);
        }

        let mut tasks = Vec::new();
        let mut written = BTreeMap::new();
        for row in db.tasks()? {
            let task: Task = serde_json::from_str(&row.runtime)
                .map_err(|_| CoreError::Corrupt(format!("task {}", row.id)))?;
            written.insert(
                task.envelope.task_id,
                (row.runtime, task.state.is_terminal()),
            );
            tasks.push(task);
        }
        let fake = options
            .fake_device
            .then(|| FakeDevice::new(options.config.heartbeat_ms));
        let agent_settings = Engine::load_agent_settings(&db)?;
        let tool_defs = Engine::load_tools(&db)?;
        // The data was just imported from an export: nothing in it goes on by itself.
        let imported = db.setting(IMPORTED_SETTING)?.is_some();
        let mut agents = options
            .agents
            .as_ref()
            .map(|setup| Agents::new(setup, options.config.heartbeat_ms));
        // The runs that held a lease when the app stopped go on, from their last step, once the
        // runtime can carry their threads.
        if !imported && let Some(agents) = agents.as_mut() {
            for task in &tasks {
                let held = task.lease.as_ref().filter(|lease| {
                    lease.device_id == *agents.id()
                        && lease.claimed
                        && matches!(task.state, State::Running | State::NeedsApproval)
                });
                if let Some(lease) = held {
                    agents.live.insert(
                        task.envelope.task_id,
                        Live {
                            attempt: lease.attempt,
                            lease_id: lease.id,
                            cancel: Default::default(),
                            started: false,
                        },
                    );
                }
            }
        }
        let known = fake
            .iter()
            .map(|device| device.info().clone())
            .chain(agents.iter().map(|agents| agents.info.clone()))
            .chain(devices.seen_before())
            .collect();
        let orchestrator = Orchestrator::restore(options.config.clone(), tasks, known);
        let redactor = Redactor::new();
        let events = EventFile::open(&paths.event_file, redactor.clone()).ok();
        let mut engine = Engine {
            db,
            orchestrator,
            config: options.config,
            fake,
            agents,
            agent_settings,
            tool_defs,
            data_dir: paths
                .database
                .parent()
                .map_or_else(|| PathBuf::from("."), Path::to_path_buf),
            devices,
            approvals,
            approval_ms: options.approval_ms,
            written,
            fresh: Vec::new(),
            stopped: None,
            redactor,
            events,
            last_seen_at: now,
            artifacts: Arc::new(artifacts),
            artifact_limit: options.artifact_limit_bytes,
            progress_kept_at: BTreeMap::new(),
            uploads: BTreeMap::new(),
            swept_at: now,
            spend_held: BTreeMap::new(),
            result_waits: BTreeMap::new(),
            _lock: lock,
        };
        let task_count = engine.written.len();
        engine.emit(
            now,
            "core.started",
            json!({ "tasks": task_count, "fake_device": engine.fake.is_some() }),
        );

        // After an import every task that had not ended is canceled, in one event and before
        // anything is routed, and the runs of those tasks end as a canceled run ends.
        if imported {
            let ended = engine.runs_ended_by_import()?;
            engine.apply_with(now, Event::Imported, |w| {
                for (row, checkpoint) in &ended {
                    w.update_run(
                        &row.id,
                        "failed",
                        checkpoint,
                        row.turns,
                        row.input_tokens,
                        row.output_tokens,
                        row.cost_micros,
                        now,
                        Some(now),
                    )?;
                }
                w.remove_setting(IMPORTED_SETTING)
            })?;
        }
        engine.apply(now, Event::Restarted)?;
        if let Some(device) = engine.fake.as_ref().map(|fake| fake.info().clone()) {
            engine.apply(now, Event::DeviceSeen { device })?;
        }
        if let Some(device) = engine.agents.as_ref().map(|agents| agents.info.clone()) {
            engine.apply(now, Event::DeviceSeen { device })?;
        }
        Ok(engine)
    }

    /// Creates a task from the laptop. The same idempotency key again gives the same task.
    pub fn create_task(&mut self, now: Millis, request: NewTask) -> Result<Created, CoreError> {
        // A key pasted into a task is taken out here, before anything is stored or sent.
        let goal = self.redactor.redact(request.goal.trim());
        if goal.is_empty() {
            return Err(CoreError::BadRequest("A task needs a goal.".to_string()));
        }
        if !self.redactor.is_clean(&request.idempotency_key) {
            return Err(CoreError::BadRequest(
                "The idempotency key looks like a secret. Use a plain id.".to_string(),
            ));
        }
        let command = request
            .command
            .as_deref()
            .map(str::trim)
            .filter(|command| !command.is_empty())
            .map(|command| self.redactor.redact(command));
        let inputs = match &command {
            Some(command) => {
                let mut args = serde_json::Map::new();
                args.insert("command".to_string(), Value::String(command.clone()));
                Inputs {
                    action: Action::Shell,
                    args: Some(args),
                    input_artifacts: Vec::new(),
                }
            }
            None => Inputs {
                action: Action::Probe,
                args: None,
                input_artifacts: Vec::new(),
            },
        };
        let mut collect = Vec::new();
        for name in &request.collect {
            let name = name.trim();
            if name.is_empty() {
                continue;
            }
            if !is_plain_file_name(name) {
                return Err(CoreError::BadRequest(format!(
                    "\"{name}\" is not a file in the task's own folder. Use a name such as report.txt or out/report.txt."
                )));
            }
            if !collect.iter().any(|seen: &String| seen == name) {
                collect.push(name.to_string());
            }
        }
        let artifact_policy = (!collect.is_empty()).then_some(ArtifactPolicy {
            max_bytes: None,
            required_names: collect,
        });
        // An agent task is a goal for the agent runtime: no command, no files of its own.
        let kind = request.kind.unwrap_or(TaskKind::Work);
        let agent = kind == TaskKind::Agent;
        if agent && (command.is_some() || artifact_policy.is_some()) {
            return Err(CoreError::BadRequest(
                "An agent task has a goal only: the agent decides what to run.".to_string(),
            ));
        }
        let task_class = match request.task_class.as_deref().map(str::trim) {
            None | Some("") => "manual".to_string(),
            Some(class)
                if class.len() <= 64
                    && class
                        .chars()
                        .all(|c| c.is_ascii_alphanumeric() || matches!(c, '-' | '_' | '.')) =>
            {
                class.to_string()
            }
            Some(_) => {
                return Err(CoreError::BadRequest(
                    "A task class is up to 64 letters, digits, -, _ and .".to_string(),
                ));
            }
        };
        let budget =
            (agent && (request.budget_usd.is_some() || request.max_turns.is_some())).then(|| {
                Budget {
                    max_micro_dollars: request
                        .budget_usd
                        .filter(|usd| usd.is_finite() && *usd > 0.0)
                        .map(|usd| (usd * 1_000_000.0).ceil() as u64),
                    max_turns: request.max_turns.filter(|turns| *turns > 0),
                    max_seconds: None,
                }
            });
        let envelope = Envelope {
            task_id: TaskId(Uuid::new_v4()),
            idempotency_key: request.idempotency_key,
            origin: Origin::Laptop,
            origin_device_id: None,
            parent_task_id: None,
            correlation_id: None,
            depends_on: Vec::new(),
            kind,
            task_class,
            // The owner's own words. They go to a worker phone only when the owner says so.
            sensitivity: if request.worker {
                Sensitivity::Work
            } else {
                Sensitivity::Personal
            },
            goal,
            inputs: (!agent).then_some(inputs),
            constraints: Vec::new(),
            required_capabilities: vec![Requirement::named(if agent { "agent" } else { "shell" })],
            forbidden_capabilities: Vec::new(),
            priority: request.priority.unwrap_or(0),
            deadline_s: request.deadline_s,
            created_at: now,
            budget,
            approval_policy: None,
            artifact_policy,
            lease: None,
            retry: None,
            // A run with side effects must not start again by itself (`docs/ARCHITECTURE.md`,
            // section 19): the owner decides.
            idempotent: request.idempotent.unwrap_or(!agent),
        };
        let as_json = serde_json::to_value(&envelope)
            .map_err(|_| CoreError::BadRequest("The task could not be read.".to_string()))?;
        if let Err(invalid) = schema::validate(Schema::TaskEnvelope, &as_json) {
            return Err(CoreError::BadRequest(format!(
                "The task is not valid: it {invalid}."
            )));
        }
        for effect in self.apply(
            now,
            Event::Submit {
                tasks: vec![envelope],
            },
        )? {
            match effect {
                Effect::Accepted {
                    task_id, duplicate, ..
                } => {
                    let task = self.orchestrator.task(task_id).ok_or(CoreError::NotFound)?;
                    return Ok(Created {
                        task: TaskView::of(task),
                        duplicate,
                    });
                }
                Effect::Refused { error } => return Err(CoreError::Refused(error)),
                _ => {}
            }
        }
        Err(CoreError::Corrupt(
            "the submission was neither accepted nor refused".to_string(),
        ))
    }

    pub fn cancel_task(&mut self, now: Millis, id: TaskId) -> Result<TaskView, CoreError> {
        self.request(now, id, Event::Cancel { task_id: id })
    }

    /// The owner's decision for a blocked task.
    pub fn decide(
        &mut self,
        now: Millis,
        id: TaskId,
        decision: Decision,
    ) -> Result<TaskView, CoreError> {
        self.request(
            now,
            id,
            Event::Decide {
                task_id: id,
                decision,
            },
        )
    }

    fn request(&mut self, now: Millis, id: TaskId, event: Event) -> Result<TaskView, CoreError> {
        if self.orchestrator.task(id).is_none() {
            return Err(CoreError::NotFound);
        }
        let effects = self.apply(now, event)?;
        if let Some(error) = effects.into_iter().find_map(|effect| match effect {
            Effect::Refused { error } => Some(error),
            _ => None,
        }) {
            return Err(CoreError::Refused(error));
        }
        self.orchestrator
            .task(id)
            .map(TaskView::of)
            .ok_or(CoreError::NotFound)
    }

    /// Lets time pass: the orchestrator's timers, when one is due, and the fake device.
    pub fn tick(&mut self, now: Millis) -> Result<(), CoreError> {
        // After a sleep every lease would look run out. The laptop's own downtime is not charged
        // to a device, so a long gap counts as a restart: each live lease gets a fresh term.
        let slept = now.saturating_sub(self.last_seen_at) > SLEEP_GAP_MS;
        self.last_seen_at = now;
        self.sweep(now);
        // Unfinished uploads older than a day are deleted every hour, not only at a start.
        if now.saturating_sub(self.swept_at) >= SWEEP_EVERY_MS {
            self.swept_at = now;
            if let Some(before) = std::time::SystemTime::now().checked_sub(PARTIAL_KEPT) {
                self.artifacts.sweep(before);
            }
        }
        if slept {
            self.apply(now, Event::Restarted)?;
            if let Some(device) = self.fake.as_ref().map(|fake| fake.info().clone()) {
                self.apply(now, Event::DeviceSeen { device })?;
            }
            if let Some(device) = self.agents.as_ref().map(|agents| agents.info.clone()) {
                self.apply(now, Event::DeviceSeen { device })?;
            }
        }
        if self.orchestrator.next_wakeup().is_some_and(|at| at <= now) {
            self.apply(now, Event::Tick)?;
        }
        if let Some(fake) = self.fake.as_mut() {
            for act in fake.act(now, &self.orchestrator) {
                match act {
                    Act::Send(event) => {
                        self.apply(now, event)?;
                    }
                    // A request the task can no longer make, because it ended meanwhile, is
                    // simply not made.
                    Act::Ask(ask) => {
                        if let Err(error @ (CoreError::Storage(_) | CoreError::Stopped(_))) =
                            self.request_approval(now, ask)
                        {
                            return Err(error);
                        }
                    }
                }
            }
        }
        self.tick_agents(now)?;
        Ok(())
    }

    /// Takes a message from a device. The transport calls this at Gate 3.
    pub fn receive(&mut self, now: Millis, event: Event) -> Result<(), CoreError> {
        self.apply(now, event).map(|_| ())
    }

    /// Why the engine stopped taking work, if it did. Only a restart clears it.
    pub fn stopped(&self) -> Option<&str> {
        self.stopped.as_deref()
    }

    /// Every task, oldest first.
    pub fn tasks(&self) -> Vec<TaskView> {
        let mut tasks: Vec<&Task> = self.orchestrator.tasks().collect();
        tasks.sort_by_key(|task| task.seq);
        tasks.into_iter().map(TaskView::of).collect()
    }

    pub fn task(&self, id: TaskId) -> Option<TaskView> {
        self.orchestrator.task(id).map(TaskView::of)
    }

    /// The stored log entries with a number above `seq`, without the raw inputs.
    pub fn entries_after(&self, seq: i64, limit: u32) -> Result<Vec<LogEntry>, CoreError> {
        Ok(self
            .db
            .events_after_without(seq, INPUT, limit)?
            .into_iter()
            .map(entry_of)
            .collect())
    }

    /// The log entries made since this was last called, in order.
    pub fn take_new_entries(&mut self) -> Vec<LogEntry> {
        std::mem::take(&mut self.fresh)
    }

    pub fn orchestrator(&self) -> &Orchestrator {
        &self.orchestrator
    }

    pub fn database(&self) -> &Database {
        &self.db
    }

    /// Builds an orchestrator from nothing but the stored inputs. It must come out equal to the
    /// one in memory: that is the check that the log is complete.
    pub fn replay(&self) -> Result<Orchestrator, CoreError> {
        let mut replayed = Orchestrator::new(self.config.clone());
        let mut after = 0;
        loop {
            let rows = self.db.events_after(after, 1_000)?;
            let Some(last) = rows.last() else { break };
            after = last.seq;
            for row in rows.iter().filter(|row| row.kind == INPUT) {
                let event: Event = serde_json::from_str(&row.body)
                    .map_err(|_| CoreError::Corrupt(format!("log entry {}", row.seq)))?;
                replayed.handle(row.at, event);
            }
        }
        Ok(replayed)
    }

    /// Writes one line to the event file. A failure switches the file off and nothing else.
    pub(crate) fn emit(&mut self, now: Millis, name: &str, fields: Value) {
        if let Some(file) = self.events.as_mut()
            && file.write(now, name, fields).is_err()
        {
            self.events = None;
        }
    }

    /// Stores the event, lets the orchestrator answer it, and stores what the answer changed,
    /// all as one write. Only then is anything sent to a device.
    pub(crate) fn apply(&mut self, now: Millis, event: Event) -> Result<Vec<Effect>, CoreError> {
        self.apply_with(now, event, |_| Ok(()))
    }

    /// As [`Engine::apply`], with more to store in the same write: what belongs to the event
    /// but is not the orchestrator's, such as a device's row or an audit row.
    pub(crate) fn apply_with(
        &mut self,
        now: Millis,
        event: Event,
        extra: impl FnOnce(&Writer<'_>) -> Result<(), StorageError>,
    ) -> Result<Vec<Effect>, CoreError> {
        if let Some(why) = &self.stopped {
            return Err(CoreError::Stopped(why.clone()));
        }
        // Anything shaped like a key is taken out of the event itself, whoever sent it. What is
        // stored is then exactly what is acted on, so a replay still gives the same state.
        let unreadable = || CoreError::Corrupt("an event could not be written".to_string());
        let mut as_json = serde_json::to_value(&event).map_err(|_| unreadable())?;
        self.redactor.redact_json(&mut as_json);
        let body = as_json.to_string();
        let event: Event = serde_json::from_value(as_json).map_err(|_| unreadable())?;
        let about = task_of_event(&event).map(|id| id.to_string());
        let report = match &event {
            Event::Result { report, .. } => Some(report.clone()),
            _ => None,
        };
        let actor = actor_of(&event);
        // What routing is told about a device is kept with it, so a restart restores exactly
        // what a replay of the log gives.
        let routing = match &event {
            Event::DeviceSeen { device } => serde_json::to_string(device)
                .ok()
                .map(|json| (device.id.to_string(), json)),
            _ => None,
        };
        // What the owner asked for, beyond what the effects already say.
        let asked = match &event {
            Event::Cancel { .. } => Some(("task.cancel", json!({}))),
            Event::Decide { decision, .. } => {
                Some(("task.decide", json!({ "decision": decision })))
            }
            _ => None,
        };
        let effects = self.orchestrator.handle(now, event);

        // Which tasks differ from what is stored. A task in a final state never changes again.
        let mut touched: BTreeSet<TaskId> = BTreeSet::new();
        for effect in &effects {
            if let Effect::StateChanged { task_id, .. } | Effect::Offer { task_id, .. } = effect {
                touched.insert(*task_id);
            }
        }
        let mut changed: Vec<(TaskId, TaskRow, bool)> = Vec::new();
        for task in self.orchestrator.tasks() {
            let id = task.envelope.task_id;
            let stored = self.written.get(&id);
            if stored.is_some_and(|(_, final_state)| *final_state) && !touched.contains(&id) {
                continue;
            }
            let runtime = serde_json::to_string(task)
                .map_err(|_| CoreError::Corrupt("a task could not be written".to_string()))?;
            if stored.is_none_or(|(text, _)| *text != runtime) {
                changed.push((id, row_of(task, runtime)?, task.state.is_terminal()));
            }
        }

        // What the phone that sent a task is told about it. It waits in the outbox until the
        // phone acknowledges it, so it is stored in the same write as the change itself.
        let mut notes: Vec<Note> = Vec::new();
        for effect in &effects {
            if let Effect::StateChanged { task_id, .. } = effect
                && let Some(task) = self.orchestrator.task(*task_id)
                && let Some(device_id) = self.devices.origin_of(task)
                && let Some(message) = state_message(task, effect, now)
                && let Ok(body) = serde_json::to_string(&message)
            {
                notes.push(Note {
                    device_id,
                    msg_id: Uuid::new_v4().to_string(),
                    kind: "task.state",
                    subject: task_id.to_string(),
                    body,
                    // A newer state of the same task replaces one that still waits.
                    replace: true,
                });
            }
        }
        // A task that waited for an approval and ended another way closes its request.
        let withdrawn = self.withdrawals(&effects, now);

        let redactor = self.redactor.clone();
        let written = self.db.write(|w| {
            w.append_event(now, INPUT, about.as_deref(), &body)?;
            if let Some((device_id, json)) = &routing {
                w.set_device_routing(device_id, json)?;
            }
            // Tasks first: an attempt row refers to its task.
            for (_, row, _) in &changed {
                w.put_task(row)?;
            }
            let mut entries = Vec::new();
            if let Some((action, detail)) = &asked {
                w.append_audit(now, &actor, action, about.as_deref(), &detail.to_string())?;
            }
            for effect in &effects {
                store_effect(w, now, effect, report.as_ref(), &mut entries)?;
                if let Some((who, action, subject, mut detail)) =
                    audit_of(effect, &actor, about.as_deref(), report.as_ref())
                {
                    redactor.redact_json(&mut detail);
                    w.append_audit(now, &who, action, subject.as_deref(), &detail.to_string())?;
                }
            }
            push_notes(w, &notes, now)?;
            for withdrawal in &withdrawn {
                withdrawal.write(w, now)?;
            }
            extra(w)?;
            Ok(entries)
        });
        let entries = match written {
            Ok(entries) => entries,
            Err(error) => {
                // Memory is now ahead of the disk. Nothing more is done until a restart reads
                // the disk again.
                self.stopped = Some(format!("A write to the database failed: {error}."));
                return Err(error.into());
            }
        };
        for (id, row, final_state) in changed {
            self.written.insert(id, (row.runtime, final_state));
        }
        self.fresh.extend(entries);
        for effect in &effects {
            if let Some((name, fields)) = event_line_of(effect) {
                self.emit(now, name, fields);
            }
        }
        if let Some(fake) = self.fake.as_mut() {
            for effect in &effects {
                fake.receive(effect);
            }
        }
        if let Some(agents) = self.agents.as_mut() {
            for effect in &effects {
                agents.receive(effect);
            }
        }
        for withdrawal in &withdrawn {
            self.approvals.remove(&withdrawal.id);
        }
        for note in notes
            .iter()
            .chain(withdrawn.iter().flat_map(|withdrawal| &withdrawal.notes))
        {
            self.devices.outbox_changed(&note.device_id);
        }
        for effect in &effects {
            match effect {
                // Three heartbeats were missed: the connection is finished, and the phone opens
                // a new one when it can.
                Effect::DeviceChanged {
                    device_id,
                    online: false,
                } => self.devices.went_silent(device_id),
                // Offers and cancels go to a phone that is connected now, and only then: an
                // offer that cannot be delivered runs out like one nobody claimed.
                Effect::Offer {
                    device_id,
                    task_id,
                    attempt,
                    lease_id,
                    lease_ms,
                } => self.send_offer(now, device_id, *task_id, *attempt, *lease_id, *lease_ms),
                Effect::CancelSent { device_id, task_id } => self.send_cancel(device_id, *task_id),
                _ => {}
            }
        }
        Ok(effects)
    }
}

/// A file named relative to a task's own folder, which cannot leave it.
pub(crate) fn is_plain_file_name(name: &str) -> bool {
    !name.is_empty()
        && name.len() <= 200
        && !name.starts_with(['/', '\\'])
        && !name.contains(':')
        && name
            .split(['/', '\\'])
            .all(|part| !part.is_empty() && part != "." && part != "..")
        && !name.chars().any(char::is_control)
}

/// Writes what one effect means for the log and for the record of tries.
fn store_effect(
    w: &Writer<'_>,
    now: Millis,
    effect: &Effect,
    report: Option<&ResultReport>,
    entries: &mut Vec<LogEntry>,
) -> Result<(), geeg_storage::StorageError> {
    let mut log = |kind: &str, task_id: Option<TaskId>| -> Result<(), geeg_storage::StorageError> {
        let body = serde_json::to_value(effect).unwrap_or(serde_json::Value::Null);
        let seq = w.append_event(
            now,
            kind,
            task_id.map(|id| id.to_string()).as_deref(),
            &body.to_string(),
        )?;
        entries.push(LogEntry {
            seq,
            at: now,
            kind: kind.to_string(),
            task_id,
            body,
        });
        Ok(())
    };
    match effect {
        Effect::StateChanged {
            task_id,
            to,
            attempt,
            cause,
            error,
            ..
        } => {
            log(TASK, Some(*task_id))?;
            let id = task_id.to_string();
            if *to == State::Running && *cause == Cause::Claimed {
                w.claim_attempt(&id, *attempt, now)?;
            }
            // A try that ends without a result ends here. One that ends with a result is
            // closed when the result is recorded.
            let ends_the_try = matches!(
                cause,
                Cause::Declined
                    | Cause::OfferUnclaimed
                    | Cause::LeaseExpired
                    | Cause::Canceled
                    | Cause::ParentEnded
                    | Cause::DeadlinePassed
                    | Cause::ApprovalDenied
                    | Cause::ApprovalExpired
            );
            if ends_the_try && *attempt > 0 {
                let code = error.as_ref().map(|e| e.code.as_str());
                let message = error.as_ref().map(|e| e.message.as_str());
                w.end_attempt(&id, *attempt, now, &name_of(cause), code, message, None)?;
            }
        }
        Effect::Offer {
            device_id,
            task_id,
            attempt,
            lease_id,
            ..
        } => {
            log(OUTPUT, Some(*task_id))?;
            w.start_attempt(
                &task_id.to_string(),
                *attempt,
                device_id.as_str(),
                &lease_id.to_string(),
                now,
            )?;
        }
        Effect::ResultRecorded {
            task_id,
            attempt,
            disposition,
            ..
        } => {
            log(OUTPUT, Some(*task_id))?;
            if matches!(
                disposition,
                Disposition::Settled | Disposition::AttemptFailed
            ) && let Some(report) = report
            {
                let outcome = if report.outcome == Outcome::Succeeded {
                    "succeeded"
                } else {
                    "failed"
                };
                let code = report.error.as_ref().map(|e| e.code.as_str());
                let message = report.error.as_ref().map(|e| e.message.as_str());
                let result = serde_json::to_string(report).ok();
                w.end_attempt(
                    &task_id.to_string(),
                    *attempt,
                    now,
                    outcome,
                    code,
                    message,
                    result.as_deref(),
                )?;
            }
        }
        Effect::CancelSent { task_id, .. } | Effect::ClaimRefused { task_id, .. } => {
            log(OUTPUT, Some(*task_id))?
        }
        Effect::DeviceChanged { .. } => log(OUTPUT, None)?,
        Effect::Accepted { .. } | Effect::Refused { .. } | Effect::HeartbeatAck { .. } => {}
    }
    Ok(())
}

/// The audit row an effect calls for: who, what, about which task, and the detail.
fn audit_of(
    effect: &Effect,
    actor: &str,
    about: Option<&str>,
    report: Option<&ResultReport>,
) -> Option<(String, &'static str, Option<String>, Value)> {
    match effect {
        Effect::Accepted {
            task_id, duplicate, ..
        } => Some((
            actor.to_string(),
            "task.create",
            Some(task_id.to_string()),
            json!({ "duplicate": duplicate }),
        )),
        Effect::Refused { error } => Some((
            actor.to_string(),
            "request.refused",
            about.map(str::to_string),
            json!({ "code": error.code, "message": error.message }),
        )),
        Effect::StateChanged {
            task_id,
            from,
            to,
            attempt,
            cause,
            error,
        } => Some((
            // A change the laptop's own rules made is the system's, whoever's message set the
            // rules going. A deadline that passes is not the doing of the next person to ask.
            match cause {
                Cause::Submitted
                | Cause::Canceled
                | Cause::ParentEnded
                | Cause::OwnerRunAgain
                | Cause::OwnerAcceptedLateResult
                | Cause::Claimed
                | Cause::Declined
                | Cause::Result
                | Cause::AttemptFailed => actor.to_string(),
                _ => "system".to_string(),
            },
            "task.state",
            Some(task_id.to_string()),
            json!({ "from": from, "to": to, "cause": cause, "attempt": attempt, "error_code": error.as_ref().map(|e| e.code) }),
        )),
        Effect::ResultRecorded {
            task_id,
            attempt,
            device_id,
            disposition,
            ..
        } => Some((
            format!("device:{device_id}"),
            "task.result",
            Some(task_id.to_string()),
            json!({ "attempt": attempt, "disposition": disposition, "outcome": report.map(|r| r.outcome) }),
        )),
        _ => None,
    }
}

/// The line an effect writes to the event file.
fn event_line_of(effect: &Effect) -> Option<(&'static str, Value)> {
    match effect {
        Effect::StateChanged {
            task_id,
            from,
            to,
            attempt,
            cause,
            error,
        } => Some((
            "task.state_changed",
            json!({ "task.id": task_id, "from": from, "to": to, "cause": cause, "attempt": attempt, "error.code": error.as_ref().map(|e| e.code) }),
        )),
        Effect::Offer {
            device_id,
            task_id,
            attempt,
            lease_ms,
            ..
        } => Some((
            "task.offered",
            json!({ "task.id": task_id, "device.id": device_id, "attempt": attempt, "lease_ms": lease_ms }),
        )),
        Effect::ResultRecorded {
            task_id,
            attempt,
            device_id,
            disposition,
            ..
        } => Some((
            "task.result_recorded",
            json!({ "task.id": task_id, "device.id": device_id, "attempt": attempt, "disposition": disposition }),
        )),
        Effect::CancelSent { device_id, task_id } => Some((
            "task.cancel_sent",
            json!({ "task.id": task_id, "device.id": device_id }),
        )),
        Effect::DeviceChanged { device_id, online } => Some((
            "device.changed",
            json!({ "device.id": device_id, "online": online }),
        )),
        _ => None,
    }
}
