//! The frame, and every message body of version 1: sessions, pairing, heartbeats, submissions,
//! the worker's messages (offer, claim, decline, progress, result, cancel, the ledger),
//! approvals and the snapshot (`docs/PROTOCOL.md`, sections 2 to 14). Each type writes JSON that
//! its schema accepts.

use std::fmt;

use base64::Engine as _;
use base64::engine::general_purpose::STANDARD;
use serde::de::DeserializeOwned;
use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};
use uuid::Uuid;

use crate::schema::{Invalid, validate_frame};
use crate::types::{
    ApprovalPolicy, ArtifactPolicy, ArtifactRef, Budget, Constraint, DeviceId, Envelope, Inputs,
    LeaseId, LeaseSpec, Millis, Origin, ProtocolError, Requirement, RetrySpec, Sensitivity, State,
    TaskId, TaskKind,
};

/// The version of the protocol this code speaks.
pub const VERSION: u32 = 1;

/// The largest frame, in bytes, unless the laptop's settings say otherwise.
pub const MAX_FRAME_BYTES: usize = 1_048_576;

/// Standard base64 with padding, as every binary value in a message is written.
pub fn encode_base64(bytes: &[u8]) -> String {
    STANDARD.encode(bytes)
}

/// Reads standard base64 with padding. `None` for anything else.
pub fn decode_base64(text: &str) -> Option<Vec<u8>> {
    STANDARD.decode(text).ok()
}

/// The thirty message types of version 1.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum Kind {
    Hello,
    Challenge,
    Proof,
    Welcome,
    PairStart,
    PairReady,
    PairLaptopConfirmed,
    PairConfirm,
    PairDone,
    Unpair,
    Heartbeat,
    HeartbeatAck,
    TaskSubmit,
    TaskAccepted,
    TaskOffer,
    TaskClaim,
    TaskDecline,
    TaskProgress,
    TaskResult,
    TaskCancel,
    TaskState,
    ApprovalRequest,
    ApprovalAnswer,
    ApprovalResolved,
    LedgerAppend,
    LedgerAck,
    SyncRequest,
    SyncSnapshot,
    Ack,
    Error,
}

impl Kind {
    pub const ALL: [Kind; 30] = [
        Kind::Hello,
        Kind::Challenge,
        Kind::Proof,
        Kind::Welcome,
        Kind::PairStart,
        Kind::PairReady,
        Kind::PairLaptopConfirmed,
        Kind::PairConfirm,
        Kind::PairDone,
        Kind::Unpair,
        Kind::Heartbeat,
        Kind::HeartbeatAck,
        Kind::TaskSubmit,
        Kind::TaskAccepted,
        Kind::TaskOffer,
        Kind::TaskClaim,
        Kind::TaskDecline,
        Kind::TaskProgress,
        Kind::TaskResult,
        Kind::TaskCancel,
        Kind::TaskState,
        Kind::ApprovalRequest,
        Kind::ApprovalAnswer,
        Kind::ApprovalResolved,
        Kind::LedgerAppend,
        Kind::LedgerAck,
        Kind::SyncRequest,
        Kind::SyncSnapshot,
        Kind::Ack,
        Kind::Error,
    ];

    pub const fn as_str(self) -> &'static str {
        match self {
            Kind::Hello => "hello",
            Kind::Challenge => "challenge",
            Kind::Proof => "proof",
            Kind::Welcome => "welcome",
            Kind::PairStart => "pair.start",
            Kind::PairReady => "pair.ready",
            Kind::PairLaptopConfirmed => "pair.laptop_confirmed",
            Kind::PairConfirm => "pair.confirm",
            Kind::PairDone => "pair.done",
            Kind::Unpair => "unpair",
            Kind::Heartbeat => "heartbeat",
            Kind::HeartbeatAck => "heartbeat.ack",
            Kind::TaskSubmit => "task.submit",
            Kind::TaskAccepted => "task.accepted",
            Kind::TaskOffer => "task.offer",
            Kind::TaskClaim => "task.claim",
            Kind::TaskDecline => "task.decline",
            Kind::TaskProgress => "task.progress",
            Kind::TaskResult => "task.result",
            Kind::TaskCancel => "task.cancel",
            Kind::TaskState => "task.state",
            Kind::ApprovalRequest => "approval.request",
            Kind::ApprovalAnswer => "approval.answer",
            Kind::ApprovalResolved => "approval.resolved",
            Kind::LedgerAppend => "ledger.append",
            Kind::LedgerAck => "ledger.ack",
            Kind::SyncRequest => "sync.request",
            Kind::SyncSnapshot => "sync.snapshot",
            Kind::Ack => "ack",
            Kind::Error => "error",
        }
    }

    pub fn parse(name: &str) -> Option<Kind> {
        Kind::ALL.into_iter().find(|kind| kind.as_str() == name)
    }
}

impl fmt::Display for Kind {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.as_str())
    }
}

/// Why a frame could not be read. The text is safe to send back: it never quotes the frame.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct BadFrame(pub String);

impl fmt::Display for BadFrame {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.0)
    }
}

impl std::error::Error for BadFrame {}

impl From<Invalid> for BadFrame {
    fn from(invalid: Invalid) -> BadFrame {
        BadFrame(format!("The message {invalid}."))
    }
}

/// One WebSocket message (`docs/PROTOCOL.md`, section 2).
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Frame {
    pub v: u32,
    /// The message type, as text. [`Frame::kind`] gives it as a [`Kind`].
    #[serde(rename = "type")]
    pub kind: String,
    pub msg_id: Uuid,
    /// The `msg_id` this message answers.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub re: Option<Uuid>,
    /// The sender's clock. Information only.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub sent_at: Option<Millis>,
    /// How long the message waited in the sender's outbox.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub age_ms: Option<Millis>,
    pub body: Value,
}

impl Frame {
    /// A new message with a fresh id.
    pub fn new<T: Serialize>(kind: Kind, body: &T) -> Frame {
        Frame::with_id(Uuid::new_v4(), kind, body)
    }

    /// A message with a given id: one that is stored and may be sent again.
    pub fn with_id<T: Serialize>(msg_id: Uuid, kind: Kind, body: &T) -> Frame {
        Frame {
            v: VERSION,
            kind: kind.as_str().to_string(),
            msg_id,
            re: None,
            sent_at: None,
            age_ms: None,
            // A body is always a struct of this module or a JSON object.
            body: serde_json::to_value(body).unwrap_or_else(|_| Value::Object(Map::new())),
        }
    }

    /// An answer to `to`.
    pub fn reply<T: Serialize>(to: &Frame, kind: Kind, body: &T) -> Frame {
        let mut frame = Frame::new(kind, body);
        frame.re = Some(to.msg_id);
        frame
    }

    /// Says that the message `re` arrived and is stored.
    pub fn ack(re: Uuid) -> Frame {
        let mut frame = Frame::new(Kind::Ack, &Map::<String, Value>::new());
        frame.re = Some(re);
        frame
    }

    pub fn error(re: Option<Uuid>, error: &ProtocolError) -> Frame {
        let mut frame = Frame::new(Kind::Error, error);
        frame.re = re;
        frame
    }

    /// Reads one frame from text and checks it against the frame schema, body included.
    pub fn parse(text: &str) -> Result<Frame, BadFrame> {
        let value: Value = serde_json::from_str(text)
            .map_err(|_| BadFrame("The message is not JSON.".to_string()))?;
        Frame::from_value(value)
    }

    /// As [`Frame::parse`], from JSON already read.
    pub fn from_value(value: Value) -> Result<Frame, BadFrame> {
        validate_frame(&value)?;
        serde_json::from_value(value)
            .map_err(|_| BadFrame("The message could not be read.".to_string()))
    }

    /// The message type. `None` only for a frame that was built by hand with a type version 1
    /// does not have: a frame that was read has passed the schema.
    pub fn kind(&self) -> Option<Kind> {
        Kind::parse(&self.kind)
    }

    /// The body as one of the types of this module.
    pub fn body_as<T: DeserializeOwned>(&self) -> Result<T, BadFrame> {
        serde_json::from_value(self.body.clone())
            .map_err(|_| BadFrame("The message's content could not be read.".to_string()))
    }

    pub fn to_text(&self) -> String {
        serde_json::to_string(self).unwrap_or_default()
    }
}

// ---- sessions ----

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Program {
    Bridge,
    Worker,
}

impl Program {
    pub const fn as_str(self) -> &'static str {
        match self {
            Program::Bridge => "bridge",
            Program::Worker => "worker",
        }
    }
}

/// A tier as a message carries it. A device is never told it is `untrusted`: it is told
/// `not_paired`.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum WireTier {
    Personal,
    Worker,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Hello {
    pub device_id: DeviceId,
    /// Every protocol version the sender speaks.
    pub versions: Vec<u32>,
    pub program: Program,
    pub program_version: String,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Challenge {
    /// 32 random bytes, in base64.
    pub nonce: String,
    /// The version the laptop chose.
    pub version: u32,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Proof {
    /// ECDSA P-256 with SHA-256, in DER form, in base64.
    pub signature: String,
    /// The device's manifest as it sent it. [`Manifest`] reads it.
    pub manifest: Value,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct WelcomeLimits {
    pub max_frame_bytes: u64,
    pub max_artifact_bytes: u64,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Welcome {
    /// 32 random bytes, in base64. An auth header: never logged.
    pub session_token: String,
    pub heartbeat_interval_ms: u64,
    pub lease_ms: u64,
    pub tier: WireTier,
    pub limits: WelcomeLimits,
}

// ---- pairing ----

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct PairStart {
    /// The phone's ECDSA P-256 public key as DER SubjectPublicKeyInfo, in base64.
    pub public_key: String,
    pub manifest: Value,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct PairReady {
    pub pairing_id: Uuid,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct PairLaptopConfirmed {
    pub pairing_id: Uuid,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct PairConfirm {
    pub pairing_id: Uuid,
    /// HMAC-SHA-256 of the exchange, keyed from the code, in hexadecimal.
    pub keyed_hash: String,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct PairDone {
    pub device_id: DeviceId,
    pub display_name: String,
    pub tier: WireTier,
}

#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct Unpair {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub reason: Option<String>,
}

// ---- the manifest ----

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum KeyStorage {
    Keystore,
    File,
}

impl KeyStorage {
    pub const fn as_str(self) -> &'static str {
        match self {
            KeyStorage::Keystore => "keystore",
            KeyStorage::File => "file",
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Network {
    Wifi,
    Ethernet,
    Cellular,
    Mesh,
    /// Only in a heartbeat: no network in use now.
    None,
}

impl Network {
    pub const fn as_str(self) -> &'static str {
        match self {
            Network::Wifi => "wifi",
            Network::Ethernet => "ethernet",
            Network::Cellular => "cellular",
            Network::Mesh => "mesh",
            Network::None => "none",
        }
    }
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Compute {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub cpu_abi: Option<String>,
    pub cores: u32,
    pub memory_mb: u64,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct StorageSize {
    pub total_mb: u64,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Termux {
    pub present: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub api: Option<bool>,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Shizuku {
    pub installed: bool,
}

#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct BatteryReports {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub reports_charge: Option<bool>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub reports_temperature: Option<bool>,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Display {
    pub present: bool,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Capabilities {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub compute: Option<Compute>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub storage: Option<StorageSize>,
    /// Whether it can run shell commands.
    pub shell: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub termux: Option<Termux>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub shizuku: Option<Shizuku>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub network: Vec<Network>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub battery: Option<BatteryReports>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub display: Option<Display>,
    /// Names of sensors, never a camera.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub sensors: Vec<String>,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct AllowedHours {
    pub start: String,
    pub end: String,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Limits {
    /// How many tasks at once.
    pub concurrent_tasks: u32,
    pub max_artifact_bytes: u64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub battery_min_pct: Option<u8>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub thermal_max: Option<u32>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub allowed_hours: Option<AllowedHours>,
}

/// How a device describes itself (`docs/PROTOCOL.md`, section 5). It never says its own tier.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Manifest {
    pub device_id: DeviceId,
    pub display_name: String,
    pub model: String,
    pub android_version: String,
    pub sdk_int: u32,
    pub program: Program,
    pub app_version: String,
    pub key_storage: KeyStorage,
    pub capabilities: Capabilities,
    pub limits: Limits,
}

// ---- heartbeat ----

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Heartbeat {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub battery_pct: Option<u8>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub charging: Option<bool>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub battery_temp_c: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub thermal_level: Option<u32>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub storage_free_mb: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub network: Option<Network>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub shizuku_running: Option<bool>,
    /// How many more tasks it can take.
    pub free_slots: u32,
    /// The lease of every task it is running. Listing one asks to renew it.
    pub leases: Vec<LeaseId>,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct HeartbeatAck {
    pub renewed: Vec<LeaseId>,
    /// Leases the device must give up.
    pub abandon: Vec<LeaseId>,
}

// ---- tasks ----

/// What the N30 sends to ask for a task: the envelope's fields that the origin chooses.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct TaskSubmit {
    pub idempotency_key: String,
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
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub priority: Option<i32>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub deadline_s: Option<u64>,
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
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub idempotent: Option<bool>,
}

impl TaskSubmit {
    /// The laptop's record of the task: it adds the id, who sent it and when it was accepted,
    /// and fills in the defaults.
    pub fn into_envelope(self, task_id: TaskId, from: DeviceId, accepted_at: Millis) -> Envelope {
        Envelope {
            task_id,
            idempotency_key: self.idempotency_key,
            origin: Origin::N30,
            origin_device_id: Some(from),
            parent_task_id: self.parent_task_id,
            correlation_id: self.correlation_id,
            depends_on: self.depends_on,
            kind: self.kind,
            task_class: self.task_class,
            sensitivity: self.sensitivity,
            goal: self.goal,
            inputs: self.inputs,
            constraints: self.constraints,
            required_capabilities: self.required_capabilities,
            forbidden_capabilities: self.forbidden_capabilities,
            priority: self.priority.unwrap_or(0),
            deadline_s: self.deadline_s,
            created_at: accepted_at,
            budget: self.budget,
            approval_policy: self.approval_policy,
            artifact_policy: self.artifact_policy,
            lease: self.lease,
            retry: self.retry,
            idempotent: self.idempotent.unwrap_or(true),
        }
    }
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct TaskAccepted {
    pub task_id: TaskId,
    pub idempotency_key: String,
    /// True when the same key was submitted before: this is the task from then.
    #[serde(default)]
    pub duplicate: bool,
}

/// `task.state`: sent to the N30 when one of its tasks changes state.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct TaskStateBody {
    pub task_id: TaskId,
    pub state: State,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub attempt: Option<u32>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub error: Option<ProtocolError>,
    /// The summary of the result that settled the task. Sent with `succeeded`.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub summary: Option<String>,
    pub updated_at: Millis,
}

// ---- running a task on a device ----

/// What a worker receives about a task. [`packet_of`] builds it, and nothing else does.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Packet {
    pub task_id: TaskId,
    /// Always `work`: an agent task runs only on the laptop.
    pub kind: TaskKind,
    pub task_class: String,
    pub goal: String,
    pub inputs: Inputs,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub constraints: Vec<Constraint>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub budget: Option<Budget>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub artifact_policy: Option<ArtifactPolicy>,
    pub idempotent: bool,
    /// Seconds left before the task's deadline, on the laptop's clock. `None` without a deadline.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub remaining_s: Option<u64>,
}

/// The packet for a task, at the time `now` on the laptop's clock. It copies only the listed
/// fields of the envelope (`docs/PROTOCOL.md`, section 7): never who sent the task, its key, its
/// place in a larger job, its routing or anything else the laptop keeps. `None` for a task that
/// is not `work`, or that says nothing about what to do.
pub fn packet_of(envelope: &Envelope, now: Millis) -> Option<Packet> {
    if envelope.kind != TaskKind::Work {
        return None;
    }
    let inputs = envelope.inputs.clone()?;
    let remaining_s = envelope.deadline_s.map(|seconds| {
        let length = Millis::try_from(seconds)
            .unwrap_or(Millis::MAX)
            .saturating_mul(1_000);
        let left = envelope
            .created_at
            .saturating_add(length)
            .saturating_sub(now)
            .max(0);
        // Part of a second left counts as none.
        u64::try_from(left / 1_000).unwrap_or(0)
    });
    Some(Packet {
        task_id: envelope.task_id,
        kind: TaskKind::Work,
        task_class: envelope.task_class.clone(),
        goal: envelope.goal.clone(),
        inputs,
        constraints: envelope.constraints.clone(),
        budget: envelope.budget.clone(),
        artifact_policy: envelope.artifact_policy.clone(),
        idempotent: envelope.idempotent,
        remaining_s,
    })
}

/// `task.offer`: the packet, the attempt and a lease.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct TaskOffer {
    pub task_id: TaskId,
    pub attempt: u32,
    pub lease_id: LeaseId,
    pub lease_ms: u64,
    pub packet: Packet,
}

/// `task.claim`: the device has started the task.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct TaskClaim {
    pub task_id: TaskId,
    pub attempt: u32,
    pub lease_id: LeaseId,
}

/// Why a device will not take an offer.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum DeclineReason {
    Busy,
    Battery,
    Heat,
    Capability,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct TaskDecline {
    pub task_id: TaskId,
    pub attempt: u32,
    pub lease_id: LeaseId,
    pub reason: DeclineReason,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub detail: Option<String>,
}

/// `task.progress`: a short note, and output so far.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct TaskProgress {
    pub task_id: TaskId,
    pub attempt: u32,
    pub lease_id: LeaseId,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub note: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub output: Option<String>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Outcome {
    Succeeded,
    Failed,
}

/// `task.result`: how an attempt ended, under the lease it ran under.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct TaskResult {
    pub task_id: TaskId,
    pub attempt: u32,
    pub lease_id: LeaseId,
    pub outcome: Outcome,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub exit_code: Option<i32>,
    pub summary: String,
    #[serde(default)]
    pub artifacts: Vec<ArtifactRef>,
    pub run_ms: u64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub error: Option<ProtocolError>,
}

/// `task.cancel`: stop this task.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct TaskCancel {
    pub task_id: TaskId,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub reason: Option<String>,
}

// ---- the action ledger ----

/// One action a worker took, as its ledger file holds it.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct LedgerEntry {
    pub seq: u64,
    pub task_id: TaskId,
    pub attempt: u32,
    pub action: String,
    pub target: String,
    pub duration_ms: u64,
    pub ok: bool,
    /// The phone's own time. Information only.
    pub at: Millis,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct LedgerAppend {
    pub entries: Vec<LedgerEntry>,
}

/// Every entry up to this number is stored on the laptop.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct LedgerAck {
    pub up_to_seq: u64,
}

// ---- artifacts ----

/// The answer to `HEAD` and `PUT` on an artifact: how many bytes the receiver holds.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct ArtifactStatus {
    pub sha256: String,
    pub received_bytes: u64,
    pub complete: bool,
}

// ---- approvals ----

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ToolClass {
    ReadOnly,
    SideEffect,
}

impl ToolClass {
    pub const fn as_str(self) -> &'static str {
        match self {
            ToolClass::ReadOnly => "read_only",
            ToolClass::SideEffect => "side_effect",
        }
    }

    pub fn parse(name: &str) -> Option<ToolClass> {
        [ToolClass::ReadOnly, ToolClass::SideEffect]
            .into_iter()
            .find(|class| class.as_str() == name)
    }
}

/// What the owner may answer.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ApprovalDecision {
    Approve,
    Deny,
}

/// How far an answer reaches.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ApprovalScope {
    Once,
    Session,
    TaskClass,
}

impl ApprovalScope {
    pub const fn as_str(self) -> &'static str {
        match self {
            ApprovalScope::Once => "once",
            ApprovalScope::Session => "session",
            ApprovalScope::TaskClass => "task_class",
        }
    }

    pub fn parse(name: &str) -> Option<ApprovalScope> {
        [
            ApprovalScope::Once,
            ApprovalScope::Session,
            ApprovalScope::TaskClass,
        ]
        .into_iter()
        .find(|scope| scope.as_str() == name)
    }
}

/// How a request ended.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ApprovalResult {
    Approved,
    Denied,
    Expired,
}

impl ApprovalResult {
    pub const fn as_str(self) -> &'static str {
        match self {
            ApprovalResult::Approved => "approved",
            ApprovalResult::Denied => "denied",
            ApprovalResult::Expired => "expired",
        }
    }

    pub fn parse(name: &str) -> Option<ApprovalResult> {
        [
            ApprovalResult::Approved,
            ApprovalResult::Denied,
            ApprovalResult::Expired,
        ]
        .into_iter()
        .find(|result| result.as_str() == name)
    }
}

/// Which screen gave the answer.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AnsweredBy {
    Laptop,
    N30,
    /// The request expired.
    Nobody,
}

impl AnsweredBy {
    pub const fn as_str(self) -> &'static str {
        match self {
            AnsweredBy::Laptop => "laptop",
            AnsweredBy::N30 => "n30",
            AnsweredBy::Nobody => "nobody",
        }
    }

    pub fn parse(name: &str) -> Option<AnsweredBy> {
        [AnsweredBy::Laptop, AnsweredBy::N30, AnsweredBy::Nobody]
            .into_iter()
            .find(|by| by.as_str() == name)
    }
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct ApprovalRequest {
    pub approval_id: Uuid,
    pub task_id: TaskId,
    pub tool: String,
    pub tool_class: ToolClass,
    /// The tool's arguments, after redaction.
    pub arguments: Map<String, Value>,
    pub warnings: Vec<String>,
    /// When the request expires, on the laptop's clock.
    pub expires_at: Millis,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct ApprovalAnswer {
    pub approval_id: Uuid,
    pub decision: ApprovalDecision,
    pub scope: ApprovalScope,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct ApprovalResolved {
    pub approval_id: Uuid,
    pub decision: ApprovalResult,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub scope: Option<ApprovalScope>,
    pub answered_by: AnsweredBy,
    pub resolved_at: Millis,
}

// ---- the snapshot ----

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct SnapshotTask {
    pub task_id: TaskId,
    pub state: State,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub goal: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub error: Option<ProtocolError>,
    /// The summary of the result that settled the task.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub summary: Option<String>,
    pub updated_at: Millis,
}

/// `sync.snapshot`: where the device's tasks stand, and the approvals that are waiting.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct SyncSnapshot {
    pub tasks: Vec<SnapshotTask>,
    pub approvals: Vec<ApprovalRequest>,
}
