//! The Rust form of the protocol's shared values: ids, task states, errors and the task envelope
//! (`docs/PROTOCOL.md`, sections 7 and 13). Each type writes JSON that its schema accepts.
//!
//! The message types for sessions, pairing and transport arrive with the code that sends them, at
//! Gates 3 and 4.

use std::fmt;

use serde::{Deserialize, Serialize};
use serde_json::{Map, Number, Value};
use uuid::Uuid;

/// Milliseconds. As a time: UTC milliseconds since 1970, on the laptop's clock.
pub type Millis = i64;

/// A task's id, made by the laptop.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(transparent)]
pub struct TaskId(pub Uuid);

impl fmt::Display for TaskId {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        self.0.fmt(f)
    }
}

/// A lease's id.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(transparent)]
pub struct LeaseId(pub Uuid);

impl fmt::Display for LeaseId {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        self.0.fmt(f)
    }
}

/// A device's id: 32 lowercase hexadecimal characters, from its public key.
#[derive(Clone, Debug, PartialEq, Eq, Hash, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(try_from = "String", into = "String")]
pub struct DeviceId(String);

impl DeviceId {
    /// Accepts exactly 32 lowercase hexadecimal characters.
    pub fn parse(text: &str) -> Option<DeviceId> {
        let well_formed = text.len() == 32
            && text
                .bytes()
                .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b));
        well_formed.then(|| DeviceId(text.to_string()))
    }

    /// The id that belongs to a public key in DER form.
    pub fn from_public_key(public_key_der: &[u8]) -> DeviceId {
        DeviceId(crate::pairing::device_id(public_key_der))
    }

    pub fn as_str(&self) -> &str {
        &self.0
    }
}

impl TryFrom<String> for DeviceId {
    type Error = String;

    fn try_from(text: String) -> Result<Self, Self::Error> {
        DeviceId::parse(&text)
            .ok_or_else(|| "a device id is 32 lowercase hexadecimal characters".to_string())
    }
}

impl From<DeviceId> for String {
    fn from(id: DeviceId) -> String {
        id.0
    }
}

impl fmt::Display for DeviceId {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.0)
    }
}

/// Where a task stands (`docs/ARCHITECTURE.md`, section 6).
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum State {
    Created,
    Queued,
    Assigned,
    Running,
    Blocked,
    NeedsApproval,
    Succeeded,
    Failed,
    Canceled,
    Expired,
}

impl State {
    pub const ALL: [State; 10] = [
        State::Created,
        State::Queued,
        State::Assigned,
        State::Running,
        State::Blocked,
        State::NeedsApproval,
        State::Succeeded,
        State::Failed,
        State::Canceled,
        State::Expired,
    ];

    pub const fn as_str(self) -> &'static str {
        match self {
            State::Created => "created",
            State::Queued => "queued",
            State::Assigned => "assigned",
            State::Running => "running",
            State::Blocked => "blocked",
            State::NeedsApproval => "needs_approval",
            State::Succeeded => "succeeded",
            State::Failed => "failed",
            State::Canceled => "canceled",
            State::Expired => "expired",
        }
    }

    /// A task in a terminal state never changes again.
    pub const fn is_terminal(self) -> bool {
        matches!(
            self,
            State::Succeeded | State::Failed | State::Canceled | State::Expired
        )
    }

    pub const fn is_open(self) -> bool {
        !self.is_terminal()
    }
}

impl fmt::Display for State {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.as_str())
    }
}

/// The error codes of `docs/PROTOCOL.md`, section 13.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ErrorCode {
    UnsupportedVersion,
    NotPaired,
    BadMessage,
    NoCapableDevice,
    LeaseExpired,
    LeaseSuperseded,
    Duplicate,
    ApprovalDenied,
    ApprovalExpired,
    ArtifactHashMismatch,
    ArtifactTooLarge,
    BudgetExceeded,
    DeadlineExceeded,
    DependencyFailed,
    PolicyBlocked,
    ModelUnavailable,
    Canceled,
    Internal,
}

impl ErrorCode {
    pub const ALL: [ErrorCode; 18] = [
        ErrorCode::UnsupportedVersion,
        ErrorCode::NotPaired,
        ErrorCode::BadMessage,
        ErrorCode::NoCapableDevice,
        ErrorCode::LeaseExpired,
        ErrorCode::LeaseSuperseded,
        ErrorCode::Duplicate,
        ErrorCode::ApprovalDenied,
        ErrorCode::ApprovalExpired,
        ErrorCode::ArtifactHashMismatch,
        ErrorCode::ArtifactTooLarge,
        ErrorCode::BudgetExceeded,
        ErrorCode::DeadlineExceeded,
        ErrorCode::DependencyFailed,
        ErrorCode::PolicyBlocked,
        ErrorCode::ModelUnavailable,
        ErrorCode::Canceled,
        ErrorCode::Internal,
    ];

    pub const fn as_str(self) -> &'static str {
        match self {
            ErrorCode::UnsupportedVersion => "unsupported_version",
            ErrorCode::NotPaired => "not_paired",
            ErrorCode::BadMessage => "bad_message",
            ErrorCode::NoCapableDevice => "no_capable_device",
            ErrorCode::LeaseExpired => "lease_expired",
            ErrorCode::LeaseSuperseded => "lease_superseded",
            ErrorCode::Duplicate => "duplicate",
            ErrorCode::ApprovalDenied => "approval_denied",
            ErrorCode::ApprovalExpired => "approval_expired",
            ErrorCode::ArtifactHashMismatch => "artifact_hash_mismatch",
            ErrorCode::ArtifactTooLarge => "artifact_too_large",
            ErrorCode::BudgetExceeded => "budget_exceeded",
            ErrorCode::DeadlineExceeded => "deadline_exceeded",
            ErrorCode::DependencyFailed => "dependency_failed",
            ErrorCode::PolicyBlocked => "policy_blocked",
            ErrorCode::ModelUnavailable => "model_unavailable",
            ErrorCode::Canceled => "canceled",
            ErrorCode::Internal => "internal",
        }
    }

    /// Whether another try can help, when the laptop itself raises the error. A device that
    /// reports an error says so itself, in the error's `retryable` field.
    pub const fn retryable_by_default(self) -> bool {
        matches!(
            self,
            ErrorCode::LeaseExpired | ErrorCode::ArtifactHashMismatch | ErrorCode::Internal
        )
    }
}

impl fmt::Display for ErrorCode {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.as_str())
    }
}

/// An error, as a message body or inside a result. The message is safe to show: it never holds
/// a key or a path outside the workspace.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct ProtocolError {
    pub code: ErrorCode,
    pub message: String,
    pub retryable: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub diagnostics_ref: Option<String>,
}

impl ProtocolError {
    pub fn new(code: ErrorCode, message: impl Into<String>) -> ProtocolError {
        ProtocolError {
            code,
            message: message.into(),
            retryable: code.retryable_by_default(),
            diagnostics_ref: None,
        }
    }
}

impl fmt::Display for ProtocolError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{}: {}", self.code, self.message)
    }
}

impl std::error::Error for ProtocolError {}

/// Who a task came from.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Origin {
    N30,
    Laptop,
    /// Reserved. In version 1 a worker cannot submit a task.
    Worker,
}

/// An `agent` task needs model reasoning and runs only on the laptop. A `work` task is concrete
/// and needs no model.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum TaskKind {
    Agent,
    Work,
}

/// A device of the worker tier receives `work` only.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Sensitivity {
    Personal,
    Work,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Action {
    Shell,
    Script,
    Probe,
}

/// A reference to an artifact, which is named by the SHA-256 of its content.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct ArtifactRef {
    pub name: String,
    pub sha256: String,
    pub size_bytes: u64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub media_type: Option<String>,
}

/// What a `work` task does.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Inputs {
    pub action: Action,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub args: Option<Map<String, Value>>,
    #[serde(default)]
    pub input_artifacts: Vec<ArtifactRef>,
}

/// One narrowing of a task, with the written reason the protocol asks for.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Constraint {
    pub name: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub value: Option<Value>,
    pub reason: String,
}

/// A capability a device must have, with an optional minimum.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Requirement {
    pub name: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub min: Option<Number>,
}

impl Requirement {
    pub fn named(name: impl Into<String>) -> Requirement {
        Requirement {
            name: name.into(),
            min: None,
        }
    }

    pub fn min_value(&self) -> Option<f64> {
        self.min.as_ref().and_then(Number::as_f64)
    }
}

#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct Budget {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub max_micro_dollars: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub max_turns: Option<u32>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub max_seconds: Option<u64>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ApprovalMode {
    Ask,
    ClassGrants,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum OnDenial {
    Fail,
    RouteElsewhere,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct ApprovalPolicy {
    pub mode: ApprovalMode,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub on_denial: Option<OnDenial>,
}

#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct ArtifactPolicy {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub max_bytes: Option<u64>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub required_names: Vec<String>,
}

/// A lease length and heartbeat interval, when a task asks for other than the defaults.
#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct LeaseSpec {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub lease_ms: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub heartbeat_interval_ms: Option<u64>,
}

/// The most tries, and the first wait between them, when a task asks for other than the defaults.
#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct RetrySpec {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub max_tries: Option<u32>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub wait_s: Option<u64>,
}

/// The laptop's record of one task. A worker never receives the envelope: it receives a packet
/// built from it.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Envelope {
    pub task_id: TaskId,
    /// Made by the origin. The same key from the same origin creates nothing new.
    pub idempotency_key: String,
    pub origin: Origin,
    #[serde(default)]
    pub origin_device_id: Option<DeviceId>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub parent_task_id: Option<TaskId>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub correlation_id: Option<Uuid>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub depends_on: Vec<TaskId>,
    pub kind: TaskKind,
    pub task_class: String,
    pub sensitivity: Sensitivity,
    pub goal: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub inputs: Option<Inputs>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub constraints: Vec<Constraint>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub required_capabilities: Vec<Requirement>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub forbidden_capabilities: Vec<String>,
    /// Higher runs first.
    pub priority: i32,
    /// Seconds allowed from acceptance. Never a clock time from a phone.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub deadline_s: Option<u64>,
    /// When the laptop accepted the task, on the laptop's clock.
    pub created_at: Millis,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub budget: Option<Budget>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub approval_policy: Option<ApprovalPolicy>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub artifact_policy: Option<ArtifactPolicy>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub lease: Option<LeaseSpec>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub retry: Option<RetrySpec>,
    /// False when a repeat would do harm.
    pub idempotent: bool,
}
