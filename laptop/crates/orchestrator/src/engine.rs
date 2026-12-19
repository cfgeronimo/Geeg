//! The state machine itself.
//!
//! `handle` first applies the event, then lets time-based rules run (deadlines, leases, silent
//! devices), then moves tasks through the queue. A `Tick` is only the second and third part.

use std::collections::{BTreeMap, BTreeSet};

use geeg_protocol::types::{
    DeviceId, Envelope, ErrorCode, LeaseId, Millis, OnDenial, ProtocolError, Sensitivity, State,
    TaskId, TaskKind,
};
use serde::{Deserialize, Serialize};
use uuid::Uuid;

use crate::model::{
    ApprovalOutcome, Cause, Config, Decision, Device, DeviceInfo, DeviceStatus, Disposition,
    Effect, Event, Lease, Outcome, ResultReport, StoredResult, Task, Tier, minute_of_day,
};

/// Requirements whose value changes from heartbeat to heartbeat. A device that lacks enough of
/// one now may have enough later, so the task waits for it instead of failing.
const READINGS: [&str; 1] = ["storage_free_mb"];

/// All tasks and devices, and the rules that move them. See the crate's first page.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Orchestrator {
    config: Config,
    tasks: BTreeMap<TaskId, Task>,
    devices: BTreeMap<DeviceId, Device>,
    next_seq: u64,
    /// The wave of real phones that is starting work now, under the power policy.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    wave: Option<Wave>,
    /// When a task that waits for a device's hours, or for the next wave, should be looked at
    /// again. Zero when none waits for a time.
    #[serde(default)]
    recheck_at: Millis,
}

/// The phones that started work in one wave.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
struct Wave {
    started_at: Millis,
    members: BTreeSet<DeviceId>,
    groups: BTreeSet<String>,
}

/// Whether a device that may run a task can take it now.
enum Ready {
    Yes,
    /// Not now. A heartbeat may change that.
    No,
    /// Not before this moment, which no heartbeat changes.
    NotBefore(Millis),
}

/// What routing found for one queued task.
enum Pick {
    Device(DeviceId),
    /// A capable device exists but none is free or connected now.
    Wait,
    /// Every capable device that is connected has declined: offer again after a rest.
    Rest,
    /// No paired device may run the task or has what it needs.
    Nobody,
}

fn refuse(out: &mut Vec<Effect>, message: &str) {
    out.push(Effect::Refused {
        error: ProtocolError::new(ErrorCode::BadMessage, message),
    });
}

impl Orchestrator {
    pub fn new(config: Config) -> Orchestrator {
        Orchestrator {
            config,
            tasks: BTreeMap::new(),
            devices: BTreeMap::new(),
            next_seq: 0,
            wave: None,
            recheck_at: 0,
        }
    }

    /// Rebuilds an orchestrator after a restart, from the stored tasks and the paired devices.
    /// Every device starts offline: devices connect again by themselves.
    pub fn restore(config: Config, tasks: Vec<Task>, devices: Vec<DeviceInfo>) -> Orchestrator {
        let next_seq = tasks.iter().map(|task| task.seq + 1).max().unwrap_or(0);
        let tasks = tasks
            .into_iter()
            .map(|task| (task.envelope.task_id, task))
            .collect();
        let devices = devices
            .into_iter()
            .map(|info| {
                (
                    info.id.clone(),
                    Device {
                        info,
                        online: false,
                        last_heartbeat_at: 0,
                        status: None,
                    },
                )
            })
            .collect();
        Orchestrator {
            config,
            tasks,
            devices,
            next_seq,
            wave: None,
            recheck_at: 0,
        }
    }

    /// Takes one event at the given time and says what must be done about it.
    pub fn handle(&mut self, now: Millis, event: Event) -> Vec<Effect> {
        let mut out = Vec::new();
        match event {
            Event::Submit { tasks } => self.submit(now, tasks, &mut out),
            Event::Cancel { task_id } => self.cancel(now, task_id, &mut out),
            Event::Decide { task_id, decision } => self.decide(now, task_id, decision, &mut out),
            Event::DeviceSeen { device } => self.device_seen(now, device, &mut out),
            Event::DeviceGone { device_id } => self.device_gone(&device_id, &mut out),
            Event::DeviceRemoved { device_id } => {
                if self
                    .devices
                    .remove(&device_id)
                    .is_some_and(|device| device.online)
                {
                    out.push(Effect::DeviceChanged {
                        device_id,
                        online: false,
                    });
                }
            }
            Event::Heartbeat { device_id, leases } => {
                self.heartbeat(now, device_id, leases, &mut out)
            }
            Event::DeviceStatus { device_id, status } => {
                if let Some(device) = self.devices.get_mut(&device_id) {
                    device.status = Some(status);
                }
            }
            Event::Claim {
                device_id,
                task_id,
                lease_id,
                ..
            } => self.claim(now, device_id, task_id, lease_id, &mut out),
            Event::Decline {
                device_id,
                task_id,
                lease_id,
                ..
            } => self.decline(now, device_id, task_id, lease_id, &mut out),
            Event::Result { device_id, report } => self.result(now, device_id, report, &mut out),
            Event::ApprovalNeeded { task_id } => self.approval_needed(now, task_id, &mut out),
            Event::ApprovalResolved { task_id, outcome } => {
                self.approval_resolved(now, task_id, outcome, &mut out)
            }
            Event::Tick => {}
            Event::Restarted => self.restarted(now),
            Event::Imported => self.imported(now, &mut out),
        }
        self.advance(now, &mut out);
        out
    }

    /// The earliest time at which a `Tick` would change something, if there is one. After any
    /// event at time `now` it is later than `now`.
    pub fn next_wakeup(&self) -> Option<Millis> {
        let deadlines = self
            .tasks
            .values()
            .filter(|task| task.state.is_open())
            .filter_map(deadline);
        let leases = self
            .tasks
            .values()
            .filter_map(|task| task.lease.as_ref())
            .map(|lease| lease.expires_at);
        let waits = self
            .tasks
            .values()
            .filter(|task| task.state == State::Queued && task.not_before > 0)
            .map(|task| task.not_before);
        let silence = self
            .devices
            .values()
            .filter(|device| device.online)
            .map(|device| self.silent_at(device));
        let recheck = (self.recheck_at > 0).then_some(self.recheck_at);
        deadlines
            .chain(leases)
            .chain(waits)
            .chain(silence)
            .chain(recheck)
            .min()
    }

    pub fn config(&self) -> &Config {
        &self.config
    }

    pub fn task(&self, id: TaskId) -> Option<&Task> {
        self.tasks.get(&id)
    }

    pub fn tasks(&self) -> impl Iterator<Item = &Task> {
        self.tasks.values()
    }

    pub fn device(&self, id: &DeviceId) -> Option<&Device> {
        self.devices.get(id)
    }

    pub fn devices(&self) -> impl Iterator<Item = &Device> {
        self.devices.values()
    }

    // ---- events ----

    fn submit(&mut self, now: Millis, envelopes: Vec<Envelope>, out: &mut Vec<Effect>) {
        // A task whose key was seen before is the task that is already there.
        let mut same_as: BTreeMap<TaskId, TaskId> = BTreeMap::new();
        let mut repeats: Vec<(TaskId, String)> = Vec::new();
        let mut fresh: Vec<Envelope> = Vec::new();
        for envelope in envelopes {
            let earlier = self.find_by_key(&envelope).or_else(|| {
                fresh
                    .iter()
                    .find(|e| same_key(e, &envelope))
                    .map(|e| e.task_id)
            });
            match earlier {
                Some(existing) => {
                    same_as.insert(envelope.task_id, existing);
                    repeats.push((existing, envelope.idempotency_key));
                }
                None => fresh.push(envelope),
            }
        }
        for envelope in &mut fresh {
            for dependency in &mut envelope.depends_on {
                if let Some(existing) = same_as.get(dependency) {
                    *dependency = *existing;
                }
            }
            let mut seen = BTreeSet::new();
            envelope
                .depends_on
                .retain(|dependency| seen.insert(*dependency));
            if let Some(existing) = envelope
                .parent_task_id
                .and_then(|parent| same_as.get(&parent))
            {
                envelope.parent_task_id = Some(*existing);
            }
        }

        let ids: BTreeSet<TaskId> = fresh.iter().map(|envelope| envelope.task_id).collect();
        if ids.len() != fresh.len() {
            return refuse(out, "Two tasks in one submission have the same id.");
        }
        for envelope in &fresh {
            if self.tasks.contains_key(&envelope.task_id) {
                return refuse(out, "A task with this id already exists.");
            }
            let known = |id: &TaskId| self.tasks.contains_key(id) || ids.contains(id);
            if !envelope.depends_on.iter().all(known) {
                return refuse(out, "The task depends on a task that does not exist.");
            }
            if envelope
                .parent_task_id
                .is_some_and(|parent| !known(&parent))
            {
                return refuse(out, "The task's parent does not exist.");
            }
        }
        if has_cycle(&fresh) {
            return refuse(out, "The tasks depend on each other in a circle.");
        }

        for (task_id, idempotency_key) in repeats {
            out.push(Effect::Accepted {
                task_id,
                idempotency_key,
                duplicate: true,
            });
        }
        for envelope in fresh {
            let task_id = envelope.task_id;
            out.push(Effect::Accepted {
                task_id,
                idempotency_key: envelope.idempotency_key.clone(),
                duplicate: false,
            });
            out.push(Effect::StateChanged {
                task_id,
                from: None,
                to: State::Created,
                attempt: 0,
                cause: Cause::Submitted,
                error: None,
            });
            let task = Task {
                envelope,
                state: State::Created,
                seq: self.next_seq,
                attempt: 0,
                tries: 0,
                owner_starts: 0,
                lease: None,
                not_before: 0,
                left_out: BTreeSet::new(),
                error: None,
                result: None,
                unsettled_lease: None,
                late_result: None,
                updated_at: now,
            };
            self.next_seq += 1;
            self.tasks.insert(task_id, task);
        }
    }

    fn imported(&mut self, now: Millis, out: &mut Vec<Effect>) {
        let open: Vec<TaskId> = self
            .tasks
            .values()
            .filter(|task| !task.state.is_terminal())
            .map(|task| task.envelope.task_id)
            .collect();
        for id in open {
            // A subagent's task ends with its parent's, so it may have ended by now.
            if self
                .tasks
                .get(&id)
                .is_some_and(|task| !task.state.is_terminal())
            {
                self.finish(now, id, State::Canceled, Cause::Canceled, None, out);
            }
        }
    }

    fn cancel(&mut self, now: Millis, id: TaskId, out: &mut Vec<Effect>) {
        match self.tasks.get(&id).map(|task| task.state) {
            None => refuse(out, "There is no such task."),
            Some(state) if state.is_terminal() => refuse(out, "The task has already ended."),
            Some(_) => self.finish(now, id, State::Canceled, Cause::Canceled, None, out),
        }
    }

    fn decide(&mut self, now: Millis, id: TaskId, decision: Decision, out: &mut Vec<Effect>) {
        let Some(task) = self.tasks.get_mut(&id) else {
            return refuse(out, "There is no such task.");
        };
        if task.state != State::Blocked {
            return refuse(out, "Only a blocked task waits for a decision.");
        }
        match decision {
            Decision::RunAgain => {
                task.owner_starts += 1;
                // If the lease in doubt has not run out, its device may still be working. The
                // next offer waits until it cannot be.
                let held_until = task
                    .unsettled_lease
                    .take()
                    .map_or(0, |lease| lease.expires_at);
                task.late_result = None;
                task.left_out.clear();
                task.not_before = if held_until > now { held_until } else { 0 };
                self.set_state(now, id, State::Queued, Cause::OwnerRunAgain, None, out);
            }
            Decision::AcceptLateResult => {
                let Some(stored) = task.late_result.take() else {
                    return refuse(
                        out,
                        "No result has arrived for this task since it was blocked.",
                    );
                };
                task.unsettled_lease = None;
                out.push(Effect::ResultRecorded {
                    task_id: id,
                    attempt: stored.report.attempt,
                    lease_id: stored.report.lease_id,
                    device_id: stored.device_id.clone(),
                    disposition: Disposition::Settled,
                });
                let error = failure_of(&stored.report);
                let to = if stored.report.outcome == Outcome::Succeeded {
                    State::Succeeded
                } else {
                    State::Failed
                };
                task.result = Some(stored);
                self.finish(now, id, to, Cause::OwnerAcceptedLateResult, error, out);
            }
            Decision::Cancel => self.finish(now, id, State::Canceled, Cause::Canceled, None, out),
        }
    }

    fn device_seen(&mut self, now: Millis, info: DeviceInfo, out: &mut Vec<Effect>) {
        let device_id = info.id.clone();
        let was_online = self
            .devices
            .get(&device_id)
            .is_some_and(|device| device.online);
        // A new connection: what the device said about itself before is not known to hold.
        self.devices.insert(
            device_id.clone(),
            Device {
                info,
                online: true,
                last_heartbeat_at: now,
                status: None,
            },
        );
        if !was_online {
            out.push(Effect::DeviceChanged {
                device_id,
                online: true,
            });
        }
    }

    fn device_gone(&mut self, device_id: &DeviceId, out: &mut Vec<Effect>) {
        if let Some(device) = self.devices.get_mut(device_id)
            && device.online
        {
            device.online = false;
            out.push(Effect::DeviceChanged {
                device_id: device_id.clone(),
                online: false,
            });
        }
    }

    fn heartbeat(
        &mut self,
        now: Millis,
        device_id: DeviceId,
        leases: Vec<LeaseId>,
        out: &mut Vec<Effect>,
    ) {
        let Some(device) = self.devices.get_mut(&device_id) else {
            // Not paired: it holds nothing the laptop honours.
            out.push(Effect::HeartbeatAck {
                device_id,
                renewed: vec![],
                abandon: leases,
            });
            return;
        };
        device.last_heartbeat_at = now;
        if !device.online {
            device.online = true;
            out.push(Effect::DeviceChanged {
                device_id: device_id.clone(),
                online: true,
            });
        }
        let mut renewed = Vec::new();
        let mut abandon = Vec::new();
        for lease_id in leases {
            let grace = self.config.lease_grace_ms;
            let default_length = self.config.lease_ms;
            let held = self
                .tasks
                .values_mut()
                .find(|task| holds(task, lease_id, &device_id));
            match held {
                Some(task) => {
                    let length = lease_length(&task.envelope, default_length);
                    if let Some(lease) = task.lease.as_mut() {
                        lease.expires_at = lease_end(now, length, grace);
                    }
                    renewed.push(lease_id);
                }
                None => abandon.push(lease_id),
            }
        }
        out.push(Effect::HeartbeatAck {
            device_id,
            renewed,
            abandon,
        });
    }

    fn claim(
        &mut self,
        now: Millis,
        device_id: DeviceId,
        task_id: TaskId,
        lease_id: LeaseId,
        out: &mut Vec<Effect>,
    ) {
        let current = self
            .tasks
            .get(&task_id)
            .is_some_and(|task| holds(task, lease_id, &device_id));
        if !current {
            out.push(Effect::ClaimRefused {
                device_id,
                task_id,
                lease_id,
            });
            return;
        }
        self.start_if_unclaimed(now, task_id, out);
    }

    /// Marks the current lease claimed and the task running. A repeat changes nothing.
    fn start_if_unclaimed(&mut self, now: Millis, id: TaskId, out: &mut Vec<Effect>) {
        let expires_at = lease_end(now, self.lease_ms(id), self.config.lease_grace_ms);
        let task = self
            .tasks
            .get_mut(&id)
            .expect("the caller checked the task");
        let lease = task.lease.as_mut().expect("the caller checked the lease");
        if lease.claimed {
            return;
        }
        lease.claimed = true;
        lease.expires_at = expires_at;
        task.tries += 1;
        self.set_state(now, id, State::Running, Cause::Claimed, None, out);
    }

    fn decline(
        &mut self,
        now: Millis,
        device_id: DeviceId,
        task_id: TaskId,
        lease_id: LeaseId,
        out: &mut Vec<Effect>,
    ) {
        let Some(task) = self.tasks.get_mut(&task_id) else {
            return;
        };
        // Only an offer that nobody has claimed can be declined. Anything else is stale.
        if !holds(task, lease_id, &device_id)
            || task.lease.as_ref().is_some_and(|lease| lease.claimed)
        {
            return;
        }
        task.lease = None;
        task.left_out.insert(device_id);
        self.set_state(now, task_id, State::Queued, Cause::Declined, None, out);
    }

    fn result(
        &mut self,
        now: Millis,
        device_id: DeviceId,
        report: ResultReport,
        out: &mut Vec<Effect>,
    ) {
        let id = report.task_id;
        let Some(task) = self.tasks.get_mut(&id) else {
            return;
        };
        let recorded = |disposition| Effect::ResultRecorded {
            task_id: id,
            attempt: report.attempt,
            lease_id: report.lease_id,
            device_id: device_id.clone(),
            disposition,
        };
        let stored = StoredResult {
            device_id: device_id.clone(),
            received_at: now,
            report: report.clone(),
        };

        if !holds(task, report.lease_id, &device_id) {
            // An old lease. For a blocked task, the answer under the lease in doubt is kept.
            let in_doubt = task
                .unsettled_lease
                .as_ref()
                .is_some_and(|l| l.id == report.lease_id && l.device_id == device_id);
            if task.state == State::Blocked && in_doubt && task.late_result.is_none() {
                task.late_result = Some(stored);
                out.push(recorded(Disposition::KeptForOwner));
            } else {
                out.push(recorded(Disposition::Dropped));
            }
            return;
        }
        if task.state == State::NeedsApproval && report.outcome == Outcome::Succeeded {
            // A task that waits for the owner's approval cannot have finished its work.
            out.push(recorded(Disposition::Dropped));
            return;
        }

        self.start_if_unclaimed(now, id, out);
        match report.outcome {
            Outcome::Succeeded => {
                let task = self.tasks.get_mut(&id).expect("checked above");
                task.result = Some(stored);
                out.push(recorded(Disposition::Settled));
                self.finish(now, id, State::Succeeded, Cause::Result, None, out);
            }
            Outcome::Failed => {
                let error = failure_of(&report).expect("a failed report has an error");
                let settled = self.attempt_failed(now, id, error, Cause::AttemptFailed, out);
                if settled {
                    self.tasks.get_mut(&id).expect("checked above").result = Some(stored);
                }
                out.push(recorded(if settled {
                    Disposition::Settled
                } else {
                    Disposition::AttemptFailed
                }));
            }
        }
    }

    fn approval_needed(&mut self, now: Millis, id: TaskId, out: &mut Vec<Effect>) {
        if self.tasks.get(&id).map(|task| task.state) != Some(State::Running) {
            return refuse(out, "Only a running task can wait for approval.");
        }
        self.set_state(
            now,
            id,
            State::NeedsApproval,
            Cause::ApprovalNeeded,
            None,
            out,
        );
    }

    fn approval_resolved(
        &mut self,
        now: Millis,
        id: TaskId,
        outcome: ApprovalOutcome,
        out: &mut Vec<Effect>,
    ) {
        if self.tasks.get(&id).map(|task| task.state) != Some(State::NeedsApproval) {
            return refuse(out, "The task is not waiting for approval.");
        }
        let (cause, error) = match outcome {
            ApprovalOutcome::Approved => {
                return self.set_state(now, id, State::Running, Cause::Approved, None, out);
            }
            ApprovalOutcome::Denied => (
                Cause::ApprovalDenied,
                ProtocolError::new(ErrorCode::ApprovalDenied, "The owner denied the approval."),
            ),
            ApprovalOutcome::Expired => (
                Cause::ApprovalExpired,
                ProtocolError::new(
                    ErrorCode::ApprovalExpired,
                    "Nobody answered the approval request in time.",
                ),
            ),
        };
        let max_tries = self.max_tries(id);
        let task = self.tasks.get_mut(&id).expect("checked above");
        let elsewhere = task
            .envelope
            .approval_policy
            .as_ref()
            .and_then(|policy| policy.on_denial)
            == Some(OnDenial::RouteElsewhere);
        if !elsewhere || (task.envelope.idempotent && task.tries >= max_tries) {
            return self.finish(now, id, State::Failed, cause, Some(error), out);
        }
        let lease = task
            .lease
            .take()
            .expect("a task that waits for approval holds a lease");
        out.push(Effect::CancelSent {
            device_id: lease.device_id.clone(),
            task_id: id,
        });
        if task.envelope.idempotent {
            // The first device holds its lease until the cancel reaches it, or until the lease
            // runs out. Only the second is certain, so the next offer waits for that.
            task.not_before = lease.expires_at;
            task.left_out.insert(lease.device_id);
            self.set_state(now, id, State::Queued, cause, Some(error), out);
        } else {
            // It started once. Starting it on another device needs the owner.
            task.unsettled_lease = Some(lease);
            self.set_state(now, id, State::Blocked, cause, Some(error), out);
        }
    }

    fn restarted(&mut self, now: Millis) {
        let grace = self.config.lease_grace_ms;
        let default_length = self.config.lease_ms;
        for task in self.tasks.values_mut() {
            let length = lease_length(&task.envelope, default_length);
            if let Some(lease) = task.lease.as_mut() {
                lease.expires_at = lease_end(now, length, grace);
            }
        }
        // What was known about connections is gone with the old process.
        for device in self.devices.values_mut() {
            device.online = false;
            device.last_heartbeat_at = 0;
            device.status = None;
        }
        // So is the wave of starts: a restored orchestrator has none, and a replay must agree.
        self.wave = None;
        self.recheck_at = 0;
    }

    // ---- time and the queue ----

    fn advance(&mut self, now: Millis, out: &mut Vec<Effect>) {
        // Routing finds out again what waits for a time.
        self.recheck_at = 0;
        self.expire_deadlines(now, out);
        self.expire_leases(now, out);
        self.mark_silent_devices(now, out);
        loop {
            let before = out.len();
            self.settle_dependents(now, out);
            self.route(now, out);
            if out.len() == before {
                break;
            }
        }
    }

    fn expire_deadlines(&mut self, now: Millis, out: &mut Vec<Effect>) {
        let due: Vec<TaskId> = self
            .tasks
            .values()
            .filter(|task| task.state.is_open() && deadline(task).is_some_and(|at| at <= now))
            .map(|task| task.envelope.task_id)
            .collect();
        for id in due {
            if self.tasks[&id].state.is_open() {
                let error =
                    ProtocolError::new(ErrorCode::DeadlineExceeded, "The task's deadline passed.");
                self.finish(
                    now,
                    id,
                    State::Expired,
                    Cause::DeadlinePassed,
                    Some(error),
                    out,
                );
            }
        }
    }

    fn expire_leases(&mut self, now: Millis, out: &mut Vec<Effect>) {
        let due: Vec<TaskId> = self
            .tasks
            .values()
            .filter(|task| {
                task.lease
                    .as_ref()
                    .is_some_and(|lease| lease.expires_at <= now)
            })
            .map(|task| task.envelope.task_id)
            .collect();
        for id in due {
            let Some(task) = self.tasks.get_mut(&id) else {
                continue;
            };
            let Some(lease) = task.lease.clone() else {
                continue;
            };
            if lease.claimed {
                let error = ProtocolError::new(ErrorCode::LeaseExpired, "The lease ran out.");
                self.attempt_failed(now, id, error, Cause::LeaseExpired, out);
            } else if task.envelope.idempotent {
                task.lease = None;
                task.left_out.insert(lease.device_id);
                self.set_state(now, id, State::Queued, Cause::OfferUnclaimed, None, out);
            } else {
                // Nobody claimed the offer, but the device may have started. A repeat could do harm.
                task.lease = None;
                task.unsettled_lease = Some(lease);
                let error = ProtocolError::new(
                    ErrorCode::LeaseExpired,
                    "The offer ran out, and the device may have started the task.",
                );
                self.set_state(
                    now,
                    id,
                    State::Blocked,
                    Cause::OfferUnclaimed,
                    Some(error),
                    out,
                );
            }
        }
    }

    fn mark_silent_devices(&mut self, now: Millis, out: &mut Vec<Effect>) {
        let limit = self
            .config
            .heartbeat_ms
            .saturating_mul(Millis::from(self.config.missed_heartbeats));
        for device in self.devices.values_mut() {
            if device.online && now.saturating_sub(device.last_heartbeat_at) >= limit {
                device.online = false;
                out.push(Effect::DeviceChanged {
                    device_id: device.info.id.clone(),
                    online: false,
                });
            }
        }
    }

    /// Moves `created` tasks on: to the queue when all they depend on has succeeded, or to
    /// `failed` when something they depend on ended any other way.
    fn settle_dependents(&mut self, now: Millis, out: &mut Vec<Effect>) {
        loop {
            let mut moved = false;
            let waiting: Vec<TaskId> = self
                .tasks
                .values()
                .filter(|task| task.state == State::Created)
                .map(|task| task.envelope.task_id)
                .collect();
            for id in waiting {
                if self.tasks[&id].state != State::Created {
                    continue;
                }
                let states: Vec<State> = self.tasks[&id]
                    .envelope
                    .depends_on
                    .iter()
                    .filter_map(|d| self.tasks.get(d))
                    .map(|d| d.state)
                    .collect();
                if states
                    .iter()
                    .any(|state| state.is_terminal() && *state != State::Succeeded)
                {
                    let error = ProtocolError::new(
                        ErrorCode::DependencyFailed,
                        "A task this one waited for did not succeed.",
                    );
                    self.finish(
                        now,
                        id,
                        State::Failed,
                        Cause::DependencyFailed,
                        Some(error),
                        out,
                    );
                    moved = true;
                } else if states.iter().all(|state| *state == State::Succeeded) {
                    self.set_state(now, id, State::Queued, Cause::DependenciesMet, None, out);
                    moved = true;
                }
            }
            if !moved {
                break;
            }
        }
    }

    /// Offers queued tasks to devices: higher priority first, then the older task.
    fn route(&mut self, now: Millis, out: &mut Vec<Effect>) {
        let mut queue: Vec<(i32, u64, TaskId)> = self
            .tasks
            .values()
            .filter(|task| task.state == State::Queued && task.not_before <= now)
            .map(|task| (-task.envelope.priority, task.seq, task.envelope.task_id))
            .collect();
        queue.sort();
        let mut load: BTreeMap<DeviceId, u32> = BTreeMap::new();
        for lease in self.tasks.values().filter_map(|task| task.lease.as_ref()) {
            *load.entry(lease.device_id.clone()).or_default() += 1;
        }
        for (_, _, id) in queue {
            let Some(task) = self.tasks.get_mut(&id) else {
                continue;
            };
            if task.state != State::Queued {
                continue;
            }
            task.not_before = 0;
            match self.pick(now, id, &load) {
                Pick::Device(device_id) => {
                    let running = load.get(&device_id).copied().unwrap_or(0);
                    self.join_wave(now, &device_id, running);
                    *load.entry(device_id.clone()).or_default() += 1;
                    self.offer(now, id, device_id, out);
                }
                Pick::Wait => {}
                Pick::Rest => {
                    let task = self.tasks.get_mut(&id).expect("checked above");
                    task.left_out.clear();
                    task.not_before = now + self.config.retry_wait_ms;
                }
                Pick::Nobody => {
                    let error = ProtocolError::new(
                        ErrorCode::NoCapableDevice,
                        "No paired device can run this task.",
                    );
                    self.finish(
                        now,
                        id,
                        State::Failed,
                        Cause::NoCapableDevice,
                        Some(error),
                        out,
                    );
                }
            }
        }
    }

    /// Keeps the devices that may run the task and have what it needs, then those that can take
    /// it now, then picks the one with the fewest tasks. The device id breaks a tie.
    fn pick(&mut self, now: Millis, id: TaskId, load: &BTreeMap<DeviceId, u32>) -> Pick {
        let task = &self.tasks[&id];
        let mut capable = false;
        let mut declined_only = true;
        let mut connected = false;
        let mut best: Option<(u32, &DeviceId)> = None;
        let mut recheck: Option<Millis> = None;
        for device in self
            .devices
            .values()
            .filter(|device| may_run(&device.info, &task.envelope))
        {
            capable = true;
            if !device.online {
                continue;
            }
            connected = true;
            if task.left_out.contains(&device.info.id) {
                continue;
            }
            declined_only = false;
            let running = load.get(&device.info.id).copied().unwrap_or(0);
            if running >= device.info.slots {
                continue;
            }
            match self.ready(now, device, &task.envelope, running) {
                Ready::Yes => {}
                Ready::No => continue,
                Ready::NotBefore(at) => {
                    recheck = Some(recheck.map_or(at, |earlier| earlier.min(at)));
                    continue;
                }
            }
            if best.is_none_or(|(least, _)| running < least) {
                best = Some((running, &device.info.id));
            }
        }
        let pick = match best {
            Some((_, device_id)) => Pick::Device(device_id.clone()),
            None if !capable => Pick::Nobody,
            None if connected && declined_only => Pick::Rest,
            None => Pick::Wait,
        };
        if let (Pick::Wait, Some(at)) = (&pick, recheck) {
            self.recheck_at = if self.recheck_at == 0 {
                at
            } else {
                self.recheck_at.min(at)
            };
        }
        pick
    }

    /// Whether a device that may run the task can take it now: its own policy, what its last
    /// heartbeat said, and the power policy for real phones.
    fn ready(&self, now: Millis, device: &Device, envelope: &Envelope, running: u32) -> Ready {
        let info = &device.info;
        let status = device.status.as_ref();
        let power = self.config.power.filter(|_| info.tier == Tier::Worker);

        if status.and_then(|s| s.free_slots) == Some(0) {
            return Ready::No;
        }
        let floor = info
            .policy
            .battery_min_pct
            .into_iter()
            .chain(power.map(|p| p.battery_floor_pct))
            .max();
        if let (Some(floor), Some(charge)) = (floor, status.and_then(|s| s.battery_pct))
            && charge < floor
            && status.and_then(|s| s.charging) != Some(true)
        {
            return Ready::No;
        }
        if let (Some(limit), Some(level)) = (
            info.policy.thermal_max,
            status.and_then(|s| s.thermal_level),
        ) && level > limit
        {
            return Ready::No;
        }
        // Installed is not running: Shizuku that the phone says stopped cannot serve the task.
        if status.and_then(|s| s.shizuku_running) == Some(false)
            && envelope
                .required_capabilities
                .iter()
                .any(|need| need.name == "shizuku")
        {
            return Ready::No;
        }
        for need in &envelope.required_capabilities {
            if !READINGS.contains(&need.name.as_str()) {
                continue;
            }
            let Some(min) = need.min_value() else {
                continue;
            };
            match reading(info, status, &need.name) {
                Some(value) if value >= min => {}
                _ => return Ready::No,
            }
        }
        if let Some(hours) = info.policy.hours
            && !hours.contains(minute_of_day(now))
        {
            return Ready::NotBefore(hours.next_open(now));
        }
        // A phone that is working already is awake: another task for it is not a start.
        if let Some(power) = power
            && running == 0
            && let Some(wave) = self.current_wave(now)
            && !wave.members.contains(&info.id)
        {
            let group_taken = info
                .policy
                .group
                .as_ref()
                .is_some_and(|group| wave.groups.contains(group));
            let full = u32::try_from(wave.members.len()).unwrap_or(u32::MAX) >= power.wave_size;
            if full || group_taken {
                return Ready::NotBefore(wave.started_at.saturating_add(power.wave_gap_ms));
            }
        }
        Ready::Yes
    }

    /// The wave of real phones that is still starting, if one is.
    fn current_wave(&self, now: Millis) -> Option<&Wave> {
        let gap = self.config.power?.wave_gap_ms;
        self.wave
            .as_ref()
            .filter(|wave| wave.started_at.saturating_add(gap) > now)
    }

    /// Counts an idle real phone that is about to be given work into the wave of starts.
    fn join_wave(&mut self, now: Millis, device_id: &DeviceId, running: u32) {
        let Some(device) = self.devices.get(device_id) else {
            return;
        };
        if self.config.power.is_none() || device.info.tier != Tier::Worker || running > 0 {
            return;
        }
        let group = device.info.policy.group.clone();
        if self.current_wave(now).is_none() {
            self.wave = Some(Wave {
                started_at: now,
                members: BTreeSet::new(),
                groups: BTreeSet::new(),
            });
        }
        if let Some(wave) = self.wave.as_mut() {
            wave.members.insert(device_id.clone());
            wave.groups.extend(group);
        }
    }

    fn offer(&mut self, now: Millis, id: TaskId, device_id: DeviceId, out: &mut Vec<Effect>) {
        let lease_ms = self.lease_ms(id);
        let expires_at = lease_end(now, lease_ms, self.config.lease_grace_ms);
        let task = self
            .tasks
            .get_mut(&id)
            .expect("the caller checked the task");
        task.attempt += 1;
        let attempt = task.attempt;
        // The lease id follows from the task and the attempt, so replaying events gives the same ids.
        let lease_id = LeaseId(Uuid::new_v5(
            &id.0,
            format!("geeg-lease:{attempt}").as_bytes(),
        ));
        task.lease = Some(Lease {
            id: lease_id,
            device_id: device_id.clone(),
            attempt,
            expires_at,
            claimed: false,
        });
        self.set_state(now, id, State::Assigned, Cause::Offered, None, out);
        out.push(Effect::Offer {
            device_id,
            task_id: id,
            attempt,
            lease_id,
            lease_ms,
        });
    }

    // ---- shared steps ----

    /// An attempt that started has ended badly. Returns true when that settled the task.
    fn attempt_failed(
        &mut self,
        now: Millis,
        id: TaskId,
        error: ProtocolError,
        cause: Cause,
        out: &mut Vec<Effect>,
    ) -> bool {
        let max_tries = self.max_tries(id);
        let wait = self.wait_after_try(id);
        let task = self
            .tasks
            .get_mut(&id)
            .expect("the caller checked the task");
        if !error.retryable {
            self.finish(now, id, State::Failed, cause, Some(error), out);
            return true;
        }
        if !task.envelope.idempotent {
            // A retry would be a second start. Only the owner may allow that.
            task.unsettled_lease = task.lease.take().map(|mut lease| {
                if cause == Cause::AttemptFailed {
                    // The device reported the end itself: it no longer holds the lease.
                    lease.expires_at = lease.expires_at.min(now);
                }
                lease
            });
            self.set_state(now, id, State::Blocked, cause, Some(error), out);
            return false;
        }
        if task.tries < max_tries {
            task.lease = None;
            task.not_before = now + wait;
            self.set_state(now, id, State::Queued, cause, Some(error), out);
            return false;
        }
        self.finish(now, id, State::Failed, cause, Some(error), out);
        true
    }

    /// Ends a task for good. Its children are canceled unless it succeeded.
    fn finish(
        &mut self,
        now: Millis,
        id: TaskId,
        to: State,
        cause: Cause,
        error: Option<ProtocolError>,
        out: &mut Vec<Effect>,
    ) {
        // The device is told to stop, unless it reported the end itself or its lease ran out.
        let tell_device = !matches!(
            cause,
            Cause::Result | Cause::AttemptFailed | Cause::LeaseExpired
        );
        let task = self
            .tasks
            .get_mut(&id)
            .expect("the caller checked the task");
        if let Some(lease) = task.lease.take()
            && tell_device
        {
            out.push(Effect::CancelSent {
                device_id: lease.device_id,
                task_id: id,
            });
        }
        task.not_before = 0;
        if to == State::Succeeded {
            task.error = None;
        }
        self.set_state(now, id, to, cause, error, out);
        if to == State::Succeeded {
            return;
        }
        let children: Vec<TaskId> = self
            .tasks
            .values()
            .filter(|child| child.envelope.parent_task_id == Some(id) && child.state.is_open())
            .map(|child| child.envelope.task_id)
            .collect();
        for child in children {
            if self.tasks[&child].state.is_open() {
                self.finish(now, child, State::Canceled, Cause::ParentEnded, None, out);
            }
        }
    }

    fn set_state(
        &mut self,
        now: Millis,
        id: TaskId,
        to: State,
        cause: Cause,
        error: Option<ProtocolError>,
        out: &mut Vec<Effect>,
    ) {
        let task = self
            .tasks
            .get_mut(&id)
            .expect("the caller checked the task");
        let from = task.state;
        task.state = to;
        task.updated_at = now;
        if error.is_some() {
            task.error.clone_from(&error);
        }
        out.push(Effect::StateChanged {
            task_id: id,
            from: Some(from),
            to,
            attempt: task.attempt,
            cause,
            error,
        });
    }

    fn find_by_key(&self, envelope: &Envelope) -> Option<TaskId> {
        self.tasks
            .values()
            .find(|task| same_key(&task.envelope, envelope))
            .map(|task| task.envelope.task_id)
    }

    fn lease_ms(&self, id: TaskId) -> Millis {
        lease_length(&self.tasks[&id].envelope, self.config.lease_ms)
    }

    fn max_tries(&self, id: TaskId) -> u32 {
        let task = &self.tasks[&id];
        let asked = task
            .envelope
            .retry
            .as_ref()
            .and_then(|retry| retry.max_tries);
        asked.unwrap_or(self.config.max_tries) + task.owner_starts
    }

    /// The wait after the try that just ended: the first wait, doubled for each try before it,
    /// and never longer than the longest wait.
    fn wait_after_try(&self, id: TaskId) -> Millis {
        let task = &self.tasks[&id];
        let first = task
            .envelope
            .retry
            .as_ref()
            .and_then(|retry| retry.wait_s)
            .map_or(self.config.retry_wait_ms, |s| {
                millis(s).saturating_mul(1000)
            });
        let doublings = task.tries.saturating_sub(1).min(32);
        first
            .saturating_mul(1 << doublings)
            .min(self.config.retry_wait_max_ms)
    }

    fn silent_at(&self, device: &Device) -> Millis {
        let limit = self
            .config
            .heartbeat_ms
            .saturating_mul(Millis::from(self.config.missed_heartbeats));
        device.last_heartbeat_at.saturating_add(limit)
    }
}

/// A count from a message as a time. A count too large to be a time is the longest time.
fn millis(count: u64) -> Millis {
    Millis::try_from(count).unwrap_or(Millis::MAX)
}

/// When the laptop stops honouring a lease: its length and the laptop's extra wait from now.
fn lease_end(now: Millis, length: Millis, grace: Millis) -> Millis {
    now.saturating_add(length).saturating_add(grace)
}

/// The moment a task's deadline passes, on the laptop's clock.
fn deadline(task: &Task) -> Option<Millis> {
    task.envelope.deadline_s.map(|seconds| {
        task.envelope
            .created_at
            .saturating_add(millis(seconds).saturating_mul(1000))
    })
}

fn lease_length(envelope: &Envelope, default_length: Millis) -> Millis {
    envelope
        .lease
        .as_ref()
        .and_then(|lease| lease.lease_ms)
        .map_or(default_length, millis)
}

/// True when this lease is the task's current one and this device holds it.
fn holds(task: &Task, lease_id: LeaseId, device_id: &DeviceId) -> bool {
    task.lease
        .as_ref()
        .is_some_and(|lease| lease.id == lease_id && lease.device_id == *device_id)
}

fn same_key(a: &Envelope, b: &Envelope) -> bool {
    a.idempotency_key == b.idempotency_key
        && a.origin == b.origin
        && a.origin_device_id == b.origin_device_id
}

fn failure_of(report: &ResultReport) -> Option<ProtocolError> {
    match report.outcome {
        Outcome::Succeeded => None,
        Outcome::Failed => Some(
            report
                .error
                .clone()
                .unwrap_or_else(|| ProtocolError::new(ErrorCode::Internal, "The attempt failed.")),
        ),
    }
}

/// Whether a device may see the task and has what it needs. Load and connection are not part
/// of this.
fn may_run(device: &DeviceInfo, envelope: &Envelope) -> bool {
    // A device that takes no tasks at all, such as the N30's bridge, can run none. Without
    // this a task would wait for ever for a device that will never take it.
    if device.slots == 0 {
        return false;
    }
    let tier_allows = match device.tier {
        Tier::Untrusted => false,
        Tier::Local => true,
        Tier::Personal => envelope.kind == TaskKind::Work,
        Tier::Worker => {
            envelope.kind == TaskKind::Work && envelope.sensitivity == Sensitivity::Work
        }
    };
    if !tier_allows {
        return false;
    }
    // An agent task runs in the laptop's agent runtime, which says so with this capability.
    if envelope.kind == TaskKind::Agent && !device.capabilities.contains_key("agent") {
        return false;
    }
    let has_all = envelope.required_capabilities.iter().all(|need| {
        // For a reading that changes, what counts here is the most the device could ever have.
        let most = if READINGS.contains(&need.name.as_str()) {
            device
                .capabilities
                .get(&need.name)
                .or_else(|| device.capabilities.get(ceiling_of(&need.name)))
        } else {
            device.capabilities.get(&need.name)
        };
        most.is_some_and(|value| need.min_value().is_none_or(|min| *value >= min))
    });
    let has_forbidden = envelope
        .forbidden_capabilities
        .iter()
        .any(|name| device.capabilities.contains_key(name));
    has_all && !has_forbidden
}

/// The capability that bounds a reading: free storage can never be more than all of it.
fn ceiling_of(reading: &str) -> &'static str {
    match reading {
        "storage_free_mb" => "storage_total_mb",
        _ => "",
    }
}

/// A reading's value now: what the last heartbeat said, or else what the device listed as a
/// capability. `None` when neither is known yet.
fn reading(info: &DeviceInfo, status: Option<&DeviceStatus>, name: &str) -> Option<f64> {
    let reported = match name {
        // A size in megabytes stays exact as a float far beyond any phone's storage.
        "storage_free_mb" => status.and_then(|s| s.storage_free_mb).map(|mb| mb as f64),
        _ => None,
    };
    reported.or_else(|| info.capabilities.get(name).copied())
}

/// True when the tasks of one submission depend on each other in a circle.
fn has_cycle(envelopes: &[Envelope]) -> bool {
    let edges: BTreeMap<TaskId, &[TaskId]> = envelopes
        .iter()
        .map(|e| (e.task_id, e.depends_on.as_slice()))
        .collect();
    // 1 = being visited, 2 = finished.
    let mut mark: BTreeMap<TaskId, u8> = BTreeMap::new();
    fn visit(
        id: TaskId,
        edges: &BTreeMap<TaskId, &[TaskId]>,
        mark: &mut BTreeMap<TaskId, u8>,
    ) -> bool {
        match mark.get(&id) {
            Some(1) => return true,
            Some(_) => return false,
            None => {}
        }
        let Some(next) = edges.get(&id) else {
            return false;
        };
        mark.insert(id, 1);
        if next
            .iter()
            .any(|dependency| visit(*dependency, edges, mark))
        {
            return true;
        }
        mark.insert(id, 2);
        false
    }
    envelopes
        .iter()
        .any(|envelope| visit(envelope.task_id, &edges, &mut mark))
}
