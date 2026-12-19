//! What the orchestrator is told, what it answers, and what it remembers.

use std::collections::{BTreeMap, BTreeSet};

use geeg_protocol::types::{DeviceId, Envelope, LeaseId, Millis, ProtocolError, State, TaskId};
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
    /// How real phones start work. Off unless set: the app sets it for real phones, and the
    /// simulator sets it per scenario (ADR 0004, point 20).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub power: Option<PowerPolicy>,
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
            power: None,
        }
    }
}

/// The power rule for real phones (`docs/ARCHITECTURE.md`, section 7). It holds for devices of
/// the worker tier only: the laptop and the owner's phone are not started in waves.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct PowerPolicy {
    /// At most this many idle phones start work in one wave.
    pub wave_size: u32,
    /// Waves are at least this far apart.
    pub wave_gap_ms: Millis,
    /// A phone below this charge, and not on its charger, starts no work.
    pub battery_floor_pct: u8,
}

impl Default for PowerPolicy {
    fn default() -> PowerPolicy {
        PowerPolicy {
            wave_size: 3,
            wave_gap_ms: 20_000,
            battery_floor_pct: 40,
        }
    }
}

/// When a device takes work: minutes of the day on the laptop's clock in UTC, from `start_min`
/// up to but not including `end_min`. When the end comes before the start, the hours run past
/// midnight. The same start and end mean the whole day.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Hours {
    pub start_min: u16,
    pub end_min: u16,
}

/// Minutes in a day.
const DAY_MIN: u16 = 24 * 60;

impl Hours {
    /// Reads two times written `HH:MM`, as a manifest gives them.
    pub fn parse(start: &str, end: &str) -> Option<Hours> {
        Some(Hours {
            start_min: minute_of(start)?,
            end_min: minute_of(end)?,
        })
    }

    /// The same hours given in local time with this offset from UTC, as UTC.
    pub fn to_utc(self, utc_offset_min: i32) -> Hours {
        let shift = |minute: u16| {
            let moved = i32::from(minute) - utc_offset_min;
            // In 0..1440 by construction.
            u16::try_from(moved.rem_euclid(i32::from(DAY_MIN))).unwrap_or(0)
        };
        Hours {
            start_min: shift(self.start_min),
            end_min: shift(self.end_min),
        }
    }

    /// Whether the device takes work in this minute of the day.
    pub fn contains(&self, minute: u16) -> bool {
        let (start, end) = (self.start_min, self.end_min);
        match start.cmp(&end) {
            std::cmp::Ordering::Equal => true,
            std::cmp::Ordering::Less => (start..end).contains(&minute),
            std::cmp::Ordering::Greater => minute >= start || minute < end,
        }
    }

    /// The moment the hours next begin, from a moment outside them.
    pub fn next_open(&self, now: Millis) -> Millis {
        let minute = minute_of_day(now);
        let wait = if self.start_min > minute {
            self.start_min - minute
        } else {
            self.start_min + DAY_MIN - minute
        };
        now.saturating_sub(now.rem_euclid(60_000))
            .saturating_add(Millis::from(wait) * 60_000)
    }
}

/// The minute of the day of a moment on the laptop's clock, in UTC.
pub fn minute_of_day(now: Millis) -> u16 {
    u16::try_from(now.div_euclid(60_000).rem_euclid(Millis::from(DAY_MIN))).unwrap_or(0)
}

fn minute_of(text: &str) -> Option<u16> {
    let (hours, minutes) = text.split_once(':')?;
    if hours.len() != 2 || minutes.len() != 2 {
        return None;
    }
    let hours: u16 = hours.parse().ok()?;
    let minutes: u16 = minutes.parse().ok()?;
    (hours < 24 && minutes < 60).then_some(hours * 60 + minutes)
}

/// What a device asks for itself, from its manifest, and the group the owner put it in.
#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct DevicePolicy {
    /// Below this charge, and not on its charger, it takes no work.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub battery_min_pct: Option<u8>,
    /// Above this heat level it takes no work.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub thermal_max: Option<u32>,
    /// When it takes work. Always, when not set.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub hours: Option<Hours>,
    /// Phones of one group start work one at a time: they share a charger, a hub or a shelf.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub group: Option<String>,
}

impl DevicePolicy {
    pub fn is_empty(&self) -> bool {
        *self == DevicePolicy::default()
    }
}

/// What a device last said about itself in a heartbeat. Each reading may be missing: a phone
/// reports what it can.
#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct DeviceStatus {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub battery_pct: Option<u8>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub charging: Option<bool>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub thermal_level: Option<u32>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub storage_free_mb: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub free_slots: Option<u32>,
    /// Whether Shizuku runs now. The manifest says only whether it is installed; a phone whose
    /// heartbeat says it stopped is not offered work that needs it (found by the tester, `s13`).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub shizuku_running: Option<bool>,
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
    #[serde(default, skip_serializing_if = "DevicePolicy::is_empty")]
    pub policy: DevicePolicy,
}

/// A device as the orchestrator remembers it.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Device {
    pub info: DeviceInfo,
    pub online: bool,
    pub last_heartbeat_at: Millis,
    /// What its heartbeats said, since it last connected.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub status: Option<DeviceStatus>,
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

/// How an attempt ended, and what a device reports when it does: the `task.result` message
/// itself, so the two can never drift apart.
pub use geeg_protocol::messages::{Outcome, TaskResult as ResultReport};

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
pub use geeg_protocol::messages::DeclineReason;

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
    /// A device's power, heat, free slots or free storage changed, as its heartbeat says.
    DeviceStatus {
        device_id: DeviceId,
        status: DeviceStatus,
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
    /// The data came from an export. Every task that has not ended is canceled, so nothing
    /// imported goes on by itself.
    Imported,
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
