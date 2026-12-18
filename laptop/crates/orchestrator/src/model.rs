//! What the orchestrator is told, what it answers, and what it remembers.

use std::collections::{BTreeMap, BTreeSet};

use geeg_protocol::types::{
    ArtifactRef, DeviceId, Envelope, LeaseId, Millis, ProtocolError, State, TaskId,
};
use serde::{Deserialize, Serialize};

/// The orchestrator's settings. Every number is a default from `docs/ARCHITECTURE.md`, section 8.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Config {
    /// How long a lease lasts when the task does not ask for another length.
    pub lease_ms: Millis,
    /// How often a device sends a heartbeat.
    pub heartbeat_ms: Millis,
    /// What the laptop adds to a lease on its own side, so that the device always gives up first.
    pub lease_grace_ms: Millis,
    /// A device that misses this many heartbeats is offline.
    pub missed_heartbeats: u32,
    /// The most tries a task gets when it does not ask for another number.
    pub max_tries: u32,
    /// The wait after the first failed try. It doubles after each further one.
    pub retry_wait_ms: Millis,
    /// The longest wait between tries.
    pub retry_wait_max_ms: Millis,
}

impl Default for Config {
    fn default() -> Config {
        Config {
            lease_ms: 30_000,
            heartbeat_ms: 10_000,
            lease_grace_ms: 2_000,
            missed_heartbeats: 3,
            max_tries: 3,
            retry_wait_ms: 5_000,
            retry_wait_max_ms: 300_000,
        }
    }
}

/// How far a device is trusted. The owner sets it; a device cannot claim one.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Tier {
    /// The laptop itself.
    Local,
    /// The owner's own phone.
    Personal,
    /// A swarm phone. It receives `work` tasks only, never `personal` ones.
    Worker,
    /// Seen but not paired, or unpaired. It gets no tasks.
    Untrusted,
}

/// What the orchestrator needs to know about a device to route work to it.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct DeviceInfo {
    pub id: DeviceId,
    pub tier: Tier,
    /// Capability names. A capability with a size, such as free storage, carries its number;
    /// one without carries 1.
    pub capabilities: BTreeMap<String, f64>,
    /// How many tasks it runs at once.
    pub slots: u32,
}

/// A device as the orchestrator remembers it.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Device {
    pub info: DeviceInfo,
    pub online: bool,
    pub last_heartbeat_at: Millis,
}

/// The right to run one attempt of a task, for a limited time.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Lease {
    pub id: LeaseId,
    pub device_id: DeviceId,
    pub attempt: u32,
    /// When the laptop stops honouring it, on the laptop's clock.
    pub expires_at: Millis,
    /// False while the offer is out and nobody has claimed it.
    pub claimed: bool,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Outcome {
    Succeeded,
    Failed,
}

/// What a device reports when an attempt ends.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct ResultReport {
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

/// A report the orchestrator kept, with who sent it and when it arrived.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct StoredResult {
    pub device_id: DeviceId,
    pub received_at: Millis,
    pub report: ResultReport,
}

/// One task, with everything the orchestrator tracks about it.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Task {
    pub envelope: Envelope,
    pub state: State,
    /// The order of submission. Among tasks of one priority, the lower number runs first.
    pub seq: u64,
    /// How many offers have been made. An offer's attempt number is this count.
    pub attempt: u32,
    /// How many attempts started.
    pub tries: u32,
    /// Extra tries the owner granted by choosing "run again".
    pub owner_starts: u32,
    pub lease: Option<Lease>,
    /// The task is not offered before this time: the wait between tries. Zero when no wait
    /// is pending.
    pub not_before: Millis,
    /// Devices left out for this task because they declined it or let its offer run out.
    pub left_out: BTreeSet<DeviceId>,
    /// The last error, if the task or its last attempt failed.
    pub error: Option<ProtocolError>,
    /// The result that settled the task.
    pub result: Option<StoredResult>,
    /// For a blocked task: the lease whose outcome is unknown, and a result that came in under
    /// it afterwards, which the owner may accept.
    pub unsettled_lease: Option<Lease>,
    pub late_result: Option<StoredResult>,
    pub updated_at: Millis,
}

/// Why a device will not take an offer.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum DeclineReason {
    Busy,
    Battery,
    Heat,
    Capability,
}

/// What the owner decides for a blocked task.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Decision {
    RunAgain,
    AcceptLateResult,
    Cancel,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ApprovalOutcome {
    Approved,
    Denied,
    Expired,
}

/// Everything that can happen to the orchestrator. The time of each event is passed beside it.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(tag = "event", rename_all = "snake_case")]
pub enum Event {
    /// One task, or several that may depend on each other. All are accepted or none.
    Submit {
        tasks: Vec<Envelope>,
    },
    Cancel {
        task_id: TaskId,
    },
    /// The owner's decision for a blocked task.
    Decide {
        task_id: TaskId,
        decision: Decision,
    },
    /// A device connected, or its manifest or tier changed.
    DeviceSeen {
        device: DeviceInfo,
    },
    /// A device's connection closed.
    DeviceGone {
        device_id: DeviceId,
    },
    /// A device was unpaired.
    DeviceRemoved {
        device_id: DeviceId,
    },
    Heartbeat {
        device_id: DeviceId,
        leases: Vec<LeaseId>,
    },
    Claim {
        device_id: DeviceId,
        task_id: TaskId,
        attempt: u32,
        lease_id: LeaseId,
    },
    Decline {
        device_id: DeviceId,
        task_id: TaskId,
        attempt: u32,
        lease_id: LeaseId,
        reason: DeclineReason,
    },
    Result {
        device_id: DeviceId,
        report: ResultReport,
    },
    /// A running task waits for the owner's approval.
    ApprovalNeeded {
        task_id: TaskId,
    },
    ApprovalResolved {
        task_id: TaskId,
        outcome: ApprovalOutcome,
    },
    /// Time passed. Nothing else happened.
    Tick,
    /// The laptop started again. Every live lease gets one fresh full term.
    Restarted,
}

/// Why a task changed state.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Cause {
    Submitted,
    DependenciesMet,
    DependencyFailed,
    Offered,
    Claimed,
    Declined,
    OfferUnclaimed,
    LeaseExpired,
    AttemptFailed,
    Result,
    NoCapableDevice,
    Canceled,
    ParentEnded,
    DeadlinePassed,
    ApprovalNeeded,
    Approved,
    ApprovalDenied,
    ApprovalExpired,
    OwnerRunAgain,
    OwnerAcceptedLateResult,
}

/// What became of a result a device reported.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Disposition {
    /// It came under the current lease and settled the task.
    Settled,
    /// It came under the current lease; the attempt failed and the task goes on.
    AttemptFailed,
    /// It came under an old lease. It is recorded and dropped.
    Dropped,
    /// It came under the lease of a blocked task. It is kept for the owner to accept.
    KeptForOwner,
}

/// What the orchestrator asks its host to do or to record.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(tag = "effect", rename_all = "snake_case")]
pub enum Effect {
    /// A submitted task was accepted, or was a repeat of one accepted before.
    Accepted {
        task_id: TaskId,
        idempotency_key: String,
        duplicate: bool,
    },
    /// A request was refused. Nothing changed.
    Refused {
        error: ProtocolError,
    },
    StateChanged {
        task_id: TaskId,
        from: Option<State>,
        to: State,
        attempt: u32,
        cause: Cause,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        error: Option<ProtocolError>,
    },
    /// Send `task.offer` to a device.
    Offer {
        device_id: DeviceId,
        task_id: TaskId,
        attempt: u32,
        lease_id: LeaseId,
        lease_ms: Millis,
    },
    /// Send `task.cancel` to a device.
    CancelSent {
        device_id: DeviceId,
        task_id: TaskId,
    },
    /// Answer a heartbeat.
    HeartbeatAck {
        device_id: DeviceId,
        renewed: Vec<LeaseId>,
        abandon: Vec<LeaseId>,
    },
    /// A claim came under a lease that is not current. Tell the device to give it up.
    ClaimRefused {
        device_id: DeviceId,
        task_id: TaskId,
        lease_id: LeaseId,
    },
    ResultRecorded {
        task_id: TaskId,
        attempt: u32,
        lease_id: LeaseId,
        device_id: DeviceId,
        disposition: Disposition,
    },
    DeviceChanged {
        device_id: DeviceId,
        online: bool,
    },
}
