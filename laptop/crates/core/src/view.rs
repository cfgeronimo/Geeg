//! What the core shows and accepts: the types that cross to the screen, and its errors.

use std::fmt;

use geeg_orchestrator::{Outcome, Task, Tier};
use geeg_protocol::messages::WireTier;
use geeg_protocol::types::{
    DeviceId, ErrorCode, Millis, Origin, ProtocolError, Sensitivity, State, TaskId, TaskKind,
};
use geeg_secrets::SecretsError;
use geeg_storage::StorageError;
use serde::{Deserialize, Serialize};
use serde_json::Value;

/// A task the owner asks for from the laptop.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct NewTask {
    /// What is wanted, in words.
    pub goal: String,
    /// Made by the screen, once for each thing the owner asked. Sending it again creates nothing.
    pub idempotency_key: String,
    /// Higher runs first. Zero when left out.
    #[serde(default)]
    pub priority: Option<i32>,
    /// False when a repeat would do harm. True when left out.
    #[serde(default)]
    pub idempotent: Option<bool>,
    /// Seconds the task may take from now.
    #[serde(default)]
    pub deadline_s: Option<u64>,
    /// The owner allows a worker phone to run it. A task typed on the laptop is the owner's own
    /// words: without this it never leaves the laptop's own devices.
    #[serde(default)]
    pub worker: bool,
    /// A shell command to run. Without one the task is a read-only probe.
    #[serde(default)]
    pub command: Option<String>,
    /// Files the task must produce, by their names in its folder. Each comes back as an artifact.
    #[serde(default)]
    pub collect: Vec<String>,
    /// `agent` for a goal the agent runtime works on with its tools; `work`, when left out, for
    /// a command a device runs.
    #[serde(default)]
    pub kind: Option<TaskKind>,
    /// The kind of task, in the owner's words. Runs of one class share a workspace, memory and
    /// grants. `manual` when left out.
    #[serde(default)]
    pub task_class: Option<String>,
    /// What an agent task may spend, in US dollars, before the owner is asked.
    #[serde(default)]
    pub budget_usd: Option<f64>,
    /// The most model calls an agent task may make.
    #[serde(default)]
    pub max_turns: Option<u32>,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct ErrorView {
    pub code: ErrorCode,
    pub message: String,
}

/// A result that arrived for a blocked task, as the screen shows it.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct LateResultView {
    pub outcome: Outcome,
    pub summary: String,
}

/// One task as the screen shows it.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct TaskView {
    pub id: TaskId,
    pub goal: String,
    pub state: State,
    pub priority: i32,
    pub kind: TaskKind,
    pub task_class: String,
    pub sensitivity: Sensitivity,
    /// Where the task came from: typed on the laptop, or sent from the owner's phone.
    pub origin: Origin,
    /// The phone that sent it.
    pub origin_device_id: Option<DeviceId>,
    pub idempotent: bool,
    /// How many times the task was offered to a device.
    pub attempt: u32,
    /// How many tries started.
    pub tries: u32,
    /// The device that holds the task now.
    pub device_id: Option<DeviceId>,
    /// The last error, if the task or its last try failed.
    pub error: Option<ErrorView>,
    /// The summary of the result that settled the task.
    pub summary: Option<String>,
    /// For a blocked task: the result that came in after its lease was in doubt, which the
    /// owner can accept.
    pub late_result: Option<LateResultView>,
    /// The task waits until this time before its next try.
    pub retry_at: Option<Millis>,
    pub depends_on: Vec<TaskId>,
    pub parent_task_id: Option<TaskId>,
    pub deadline_at: Option<Millis>,
    pub created_at: Millis,
    pub updated_at: Millis,
}

impl TaskView {
    pub fn of(task: &Task) -> TaskView {
        let envelope = &task.envelope;
        TaskView {
            id: envelope.task_id,
            goal: envelope.goal.clone(),
            state: task.state,
            priority: envelope.priority,
            kind: envelope.kind,
            task_class: envelope.task_class.clone(),
            sensitivity: envelope.sensitivity,
            origin: envelope.origin,
            origin_device_id: envelope.origin_device_id.clone(),
            idempotent: envelope.idempotent,
            attempt: task.attempt,
            tries: task.tries,
            device_id: task.lease.as_ref().map(|lease| lease.device_id.clone()),
            error: task.error.as_ref().map(|error| ErrorView {
                code: error.code,
                message: error.message.clone(),
            }),
            summary: task
                .result
                .as_ref()
                .map(|result| result.report.summary.clone()),
            late_result: task.late_result.as_ref().map(|late| LateResultView {
                outcome: late.report.outcome,
                summary: late.report.summary.clone(),
            }),
            retry_at: (task.state == State::Queued && task.not_before > 0)
                .then_some(task.not_before),
            depends_on: envelope.depends_on.clone(),
            parent_task_id: envelope.parent_task_id,
            deadline_at: envelope.deadline_s.map(|seconds| {
                let length = Millis::try_from(seconds)
                    .unwrap_or(Millis::MAX)
                    .saturating_mul(1_000);
                envelope.created_at.saturating_add(length)
            }),
            created_at: envelope.created_at,
            updated_at: task.updated_at,
        }
    }
}

/// A phone that is or was paired, as the screen shows it.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct DeviceView {
    pub id: DeviceId,
    pub name: String,
    /// `personal` or `worker`, as the owner chose. `untrusted` once the device is unpaired.
    pub tier: Tier,
    /// `bridge` or `worker`.
    pub program: String,
    pub model: String,
    pub android_version: String,
    pub app_version: String,
    /// `keystore` or `file`: where the device says it keeps its key.
    pub key_storage: String,
    /// It has a session open now.
    pub online: bool,
    pub unpaired: bool,
    pub paired_at: Millis,
    /// When a session of the device last opened or closed.
    pub last_seen_at: Option<Millis>,
    /// From the last heartbeat of the open session.
    pub battery_pct: Option<u8>,
    pub charging: Option<bool>,
    pub network: Option<String>,
    pub thermal_level: Option<u32>,
    pub storage_free_mb: Option<u64>,
    pub free_slots: Option<u32>,
    pub shizuku_running: Option<bool>,
    /// When the open session's last heartbeat arrived.
    pub last_heartbeat_at: Option<Millis>,
    /// How many tasks it runs at once. Zero for a bridge.
    pub slots: u32,
    /// What it can do, by the names routing uses.
    pub capabilities: Vec<String>,
    /// The tasks it holds a lease on now.
    pub running: Vec<TaskId>,
    /// The power group the owner put it in.
    pub power_group: Option<String>,
}

/// An artifact one task made or was given.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct ArtifactView {
    pub task_id: TaskId,
    pub attempt: u32,
    /// `input` or `output`.
    pub role: String,
    pub name: String,
    pub sha256: String,
    pub size_bytes: u64,
    pub media_type: Option<String>,
}

/// One action a worker phone reported.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct LedgerView {
    pub device_id: DeviceId,
    pub seq: u64,
    pub attempt: u32,
    pub action: String,
    pub target: String,
    pub duration_ms: u64,
    pub ok: bool,
    /// The phone's own clock. Information only.
    pub at: Millis,
    pub received_at: Millis,
}

/// What a request for an artifact wants to do.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ArtifactOp {
    /// Ask how much of it the laptop holds.
    Head,
    /// Send part of it.
    Put,
    /// Fetch part of it.
    Get,
}

/// What a phone may do with an artifact, once the core has said yes.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ArtifactGrant {
    pub device_id: DeviceId,
    /// The largest artifact it may send.
    pub limit_bytes: u64,
}

/// How far the open pairing has come.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum PairingStage {
    /// The code is shown. No phone has answered yet.
    Waiting,
    /// A phone answered. Both screens show the check string.
    Compare,
    /// The owner confirmed here. The phone's confirmation is awaited.
    Confirmed,
}

/// The open pairing, as the screen shows it. The code is on this screen and nowhere else.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct PairingView {
    pub code: String,
    pub tier: WireTier,
    pub stage: PairingStage,
    pub expires_at: Millis,
    /// The six digits to compare with the phone's.
    pub check_string: Option<String>,
    pub device_id: Option<DeviceId>,
    pub device_name: Option<String>,
    pub device_model: Option<String>,
}

/// One line of the session log, as the screen follows it. Raw inputs are not among them.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct LogEntry {
    pub seq: i64,
    pub at: Millis,
    /// `task` for a state change, `out` for something the laptop sent or recorded.
    pub kind: String,
    pub task_id: Option<TaskId>,
    pub body: Value,
}

/// What can go wrong in the core. Every message is safe to show.
#[derive(Clone, Debug, PartialEq)]
pub enum CoreError {
    /// The request itself is wrong. Nothing was stored.
    BadRequest(String),
    /// The orchestrator refused the request. Nothing changed.
    Refused(ProtocolError),
    NotFound,
    /// There is no paired device with this id.
    NoSuchDevice,
    /// There is no approval request with this id.
    NoSuchApproval,
    /// Another Geeg Harness already runs on this data folder.
    AlreadyRunning,
    Storage(StorageError),
    Secrets(SecretsError),
    /// Something stored cannot be read back.
    Corrupt(String),
    /// A write failed earlier. The core does nothing more until it is started again.
    Stopped(String),
}

impl fmt::Display for CoreError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            CoreError::BadRequest(message) => f.write_str(message),
            CoreError::Refused(error) => f.write_str(&error.message),
            CoreError::NotFound => f.write_str("There is no such task."),
            CoreError::NoSuchDevice => f.write_str("There is no such paired device."),
            CoreError::NoSuchApproval => f.write_str("There is no such approval request."),
            CoreError::AlreadyRunning => {
                f.write_str("Geeg Harness is already running. Use the window that is open.")
            }
            CoreError::Storage(error) => write!(f, "The database failed: {error}."),
            CoreError::Secrets(error) => write!(f, "The secret store failed: {error}."),
            CoreError::Corrupt(what) => write!(f, "Stored data cannot be read: {what}."),
            CoreError::Stopped(why) => write!(
                f,
                "Geeg Harness stopped taking work after an error and must be started again. {why}"
            ),
        }
    }
}

impl std::error::Error for CoreError {}

impl From<StorageError> for CoreError {
    fn from(error: StorageError) -> CoreError {
        CoreError::Storage(error)
    }
}

impl From<SecretsError> for CoreError {
    fn from(error: SecretsError) -> CoreError {
        CoreError::Secrets(error)
    }
}
