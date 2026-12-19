//! Work on phones (`docs/PROTOCOL.md`, sections 7, 8, 11 and 12): offers and cancels the laptop
//! sends, the claims, declines, progress, results and ledger entries a worker sends back, and
//! who may send or fetch which artifact.
//!
//! The orchestrator decides what happens to a task. This module checks what a phone sent against
//! what the laptop holds, turns it into the orchestrator's events, and answers the phone.

use std::sync::Arc;

use geeg_orchestrator::{Disposition, Effect, Event, Lease, Outcome, Task};
use geeg_protocol::messages::{
    Frame, Kind, LedgerAck, LedgerAppend, TaskCancel, TaskClaim, TaskDecline, TaskOffer,
    TaskProgress, TaskResult, WireTier, packet_of,
};
use geeg_protocol::types::{
    DeviceId, ErrorCode, LeaseId, Millis, Origin, ProtocolError, Sensitivity, State, TaskId,
};
use geeg_storage::{ArtifactRow, ArtifactStore, LedgerRow};
use serde_json::{Value, json};

use crate::engine::Engine;
use crate::links::{NOT_PAIRED, Reply};
use crate::view::{ArtifactGrant, ArtifactOp, ArtifactView, CoreError, LedgerView, LogEntry};

/// The kind of a log row that holds a phone's progress on a task.
const PROGRESS: &str = "progress";

/// Progress on one task is kept at most this often. A phone that reports more often loses
/// nothing that matters: the newest output comes with the next report. The session log is only
/// ever added to, so what a phone can put in it is bounded by this and the sizes below.
const PROGRESS_EVERY_MS: Millis = 5_000;

/// The most characters of a progress note, and of its output (the end of it), that are kept.
const PROGRESS_NOTE_CHARS: usize = 500;
const PROGRESS_OUTPUT_CHARS: usize = 4_096;

/// Unfinished uploads together may hold this much of the disk. Past it a new part waits.
pub(crate) const PARTIAL_BYTES_MAX: u64 = 1024 * 1024 * 1024;

/// The most bytes of artifacts one phone may send in an hour.
pub(crate) const UPLOAD_BYTES_PER_HOUR: u64 = 2 * 1024 * 1024 * 1024;

const HOUR_MS: Millis = 60 * 60 * 1_000;

/// How long a result may name a file the laptop does not hold. A phone sends its files before
/// its result, so one that has not come by then is not coming: the attempt failed, and another
/// may make the file again (found by the tester, `s10`).
pub(crate) const RESULT_WAIT_MS: Millis = 2 * 60 * 1_000;

/// The most progress rows a task's panel is shown.
const PROGRESS_SHOWN: u32 = 50;

fn refused(code: ErrorCode, message: &str) -> CoreError {
    CoreError::Refused(ProtocolError {
        code,
        message: message.to_string(),
        retryable: false,
        diagnostics_ref: None,
    })
}

fn superseded() -> CoreError {
    refused(
        ErrorCode::LeaseSuperseded,
        "The laptop holds no lease of this phone's for that task. Stop it.",
    )
}

/// True when `device_id` holds `lease_id` as the task's current lease.
fn holds(task: Option<&Task>, lease_id: LeaseId, device_id: &DeviceId) -> bool {
    task.and_then(|task| task.lease.as_ref())
        .is_some_and(|lease| lease.id == lease_id && lease.device_id == *device_id)
}

/// The lease a result from `device_id` is acted on under: the task's current lease, or, for a
/// blocked task, the lease in doubt, whose late result the owner may accept. A result under any
/// other lease is recorded and dropped by the orchestrator, and nothing is done for it here.
fn acting_lease<'a>(task: &'a Task, lease_id: LeaseId, device_id: &DeviceId) -> Option<&'a Lease> {
    let matches = |lease: &&Lease| lease.id == lease_id && lease.device_id == *device_id;
    task.lease.as_ref().filter(matches).or_else(|| {
        task.unsettled_lease
            .as_ref()
            .filter(|_| task.state == State::Blocked && task.late_result.is_none())
            .filter(matches)
    })
}

/// The last `limit` characters of a text.
fn tail(text: &str, limit: usize) -> String {
    let count = text.chars().count();
    text.chars().skip(count.saturating_sub(limit)).collect()
}

impl Engine {
    // ---- what the laptop sends ----

    /// Sends `task.offer` to the device the orchestrator chose, if it is connected.
    pub(crate) fn send_offer(
        &mut self,
        now: Millis,
        device_id: &DeviceId,
        task_id: TaskId,
        attempt: u32,
        lease_id: LeaseId,
        lease_ms: Millis,
    ) {
        let Some(tier) = self.devices.tier_of(device_id) else {
            // Not a phone: the built-in fake device takes its offers itself.
            return;
        };
        let Some(task) = self.orchestrator.task(task_id) else {
            return;
        };
        // Routing never offers a personal task to a worker phone. If it ever did, the packet
        // stays here: the offer runs out unclaimed, and the record says why.
        if tier == WireTier::Worker && task.envelope.sensitivity == Sensitivity::Personal {
            self.emit(
                now,
                "offer.withheld",
                json!({ "task.id": task_id, "device.id": device_id }),
            );
            return;
        }
        let Some(packet) = packet_of(&task.envelope, now) else {
            return;
        };
        let offer = TaskOffer {
            task_id,
            attempt,
            lease_id,
            lease_ms: u64::try_from(lease_ms).unwrap_or(0),
            packet,
        };
        self.devices
            .push_to(device_id, Frame::new(Kind::TaskOffer, &offer));
    }

    /// Sends `task.cancel` to a device that holds the task, if it is connected. A device that
    /// is not loses its lease anyway.
    pub(crate) fn send_cancel(&mut self, device_id: &DeviceId, task_id: TaskId) {
        if self.devices.tier_of(device_id).is_none() {
            return;
        }
        let cancel = TaskCancel {
            task_id,
            reason: Some("The laptop no longer needs this task. Stop it.".to_string()),
        };
        self.devices
            .push_to(device_id, Frame::new(Kind::TaskCancel, &cancel));
    }

    // ---- what a worker sends ----

    pub(crate) fn on_claim(
        &mut self,
        now: Millis,
        device_id: &DeviceId,
        frame: &Frame,
    ) -> Result<Reply, CoreError> {
        let claim: TaskClaim = frame
            .body_as()
            .map_err(|bad| CoreError::BadRequest(bad.0))?;
        let effects = self.apply(
            now,
            Event::Claim {
                device_id: device_id.clone(),
                task_id: claim.task_id,
                attempt: claim.attempt,
                lease_id: claim.lease_id,
            },
        )?;
        if effects
            .iter()
            .any(|effect| matches!(effect, Effect::ClaimRefused { .. }))
        {
            return Err(superseded());
        }
        Ok(Reply::default())
    }

    pub(crate) fn on_decline(
        &mut self,
        now: Millis,
        device_id: &DeviceId,
        frame: &Frame,
    ) -> Result<Reply, CoreError> {
        let decline: TaskDecline = frame
            .body_as()
            .map_err(|bad| CoreError::BadRequest(bad.0))?;
        let detail = decline
            .detail
            .as_deref()
            .map(|text| self.redactor.redact(text));
        self.apply(
            now,
            Event::Decline {
                device_id: device_id.clone(),
                task_id: decline.task_id,
                attempt: decline.attempt,
                lease_id: decline.lease_id,
                reason: decline.reason,
            },
        )?;
        self.emit(
            now,
            "task.declined",
            json!({ "task.id": decline.task_id, "device.id": device_id, "reason": decline.reason, "detail": detail }),
        );
        Ok(Reply::default())
    }

    /// Keeps a phone's progress on a task it holds, as a row of the session log.
    pub(crate) fn on_progress(
        &mut self,
        now: Millis,
        device_id: &DeviceId,
        frame: &Frame,
    ) -> Result<Reply, CoreError> {
        let progress: TaskProgress = frame
            .body_as()
            .map_err(|bad| CoreError::BadRequest(bad.0))?;
        if !holds(
            self.orchestrator.task(progress.task_id),
            progress.lease_id,
            device_id,
        ) {
            return Err(superseded());
        }
        let last = self.progress_kept_at.get(&progress.task_id).copied();
        if last.is_some_and(|at| now.saturating_sub(at) < PROGRESS_EVERY_MS) {
            return Ok(Reply::default());
        }
        self.check_running()?;
        let mut body = json!({
            "task_id": progress.task_id,
            "attempt": progress.attempt,
            "device_id": device_id,
            "note": progress.note.as_deref().map(|note| note.chars().take(PROGRESS_NOTE_CHARS).collect::<String>()),
            "output": progress.output.as_deref().map(|output| tail(output, PROGRESS_OUTPUT_CHARS)),
        });
        self.redactor.redact_json(&mut body);
        let text = body.to_string();
        let task = progress.task_id.to_string();
        let seq = self
            .db
            .write(|w| w.append_event(now, PROGRESS, Some(&task), &text))?;
        self.progress_kept_at.insert(progress.task_id, now);
        self.fresh.push(LogEntry {
            seq,
            at: now,
            kind: PROGRESS.to_string(),
            task_id: Some(progress.task_id),
            body,
        });
        Ok(Reply::default())
    }

    /// A result. It settles nothing until every artifact it names is stored and has its size.
    pub(crate) fn on_result(
        &mut self,
        now: Millis,
        device_id: &DeviceId,
        frame: &Frame,
    ) -> Result<Reply, CoreError> {
        let mut report: TaskResult = frame
            .body_as()
            .map_err(|bad| CoreError::BadRequest(bad.0))?;
        let (device, msg_id) = (device_id.to_string(), frame.msg_id.to_string());
        // A repeat of a result that was stored is answered from what is stored: it ended the
        // message then, and it does now.
        if self.db.message_seen(&device, &msg_id)? {
            return Ok(Reply::one(Frame::ack(frame.msg_id)));
        }
        // Only a result under the task's current lease, or a late one the owner may accept, is
        // checked and gets its artifacts linked. Any other is recorded and dropped, so it can
        // attach nothing to any task.
        let mut linked = Vec::new();
        let acting = self
            .orchestrator
            .task(report.task_id)
            .and_then(|task| Some((task, acting_lease(task, report.lease_id, device_id)?)));
        if let Some((task, lease)) = acting {
            // The attempt is the lease's, whatever the report says.
            report.attempt = lease.attempt;
            let policy = task.envelope.artifact_policy.clone().unwrap_or_default();
            let mut absent = None;
            for artifact in &report.artifacts {
                let recorded = self.db.artifact(&artifact.sha256)?.is_some();
                if !recorded || self.artifacts.size(&artifact.sha256) != Some(artifact.size_bytes) {
                    absent = Some(artifact.name.clone());
                    break;
                }
            }
            let waiting = (report.task_id, lease.id);
            if let Some(name) = absent {
                // A wait older than an hour belongs to no result that can still come.
                self.result_waits
                    .retain(|_, since| now.saturating_sub(*since) < HOUR_MS);
                let since = *self.result_waits.entry(waiting).or_insert(now);
                if now.saturating_sub(since) < RESULT_WAIT_MS {
                    return Err(CoreError::Refused(ProtocolError {
                        code: ErrorCode::Internal,
                        message: "An artifact the result names has not arrived yet. Send it, then the result again.".to_string(),
                        retryable: true,
                        diagnostics_ref: None,
                    }));
                }
                // It never came. The attempt failed, and another may make the file again; a
                // result that failed already keeps its own reason.
                if report.outcome == Outcome::Succeeded {
                    report.outcome = Outcome::Failed;
                    report.error = Some(ProtocolError {
                        code: ErrorCode::BadMessage,
                        message: format!("The result names a file that never arrived: {name}."),
                        retryable: true,
                        diagnostics_ref: None,
                    });
                }
            }
            self.result_waits.remove(&waiting);
            let missing: Vec<String> = policy
                .required_names
                .iter()
                .filter(|name| !report.artifacts.iter().any(|a| a.name == **name))
                .cloned()
                .collect();
            let too_large: Vec<String> = report
                .artifacts
                .iter()
                .filter(|artifact| {
                    policy
                        .max_bytes
                        .is_some_and(|max| artifact.size_bytes > max)
                })
                .map(|artifact| artifact.name.clone())
                .collect();
            if report.outcome == Outcome::Succeeded && !too_large.is_empty() {
                // Larger than the task allows: the work is not accepted, and the same work will
                // make the same files again.
                report.outcome = Outcome::Failed;
                report.error = Some(ProtocolError {
                    code: ErrorCode::ArtifactTooLarge,
                    message: format!(
                        "The result has files larger than the task allows: {}.",
                        too_large.join(", ")
                    ),
                    retryable: false,
                    diagnostics_ref: None,
                });
            } else if report.outcome == Outcome::Succeeded && !missing.is_empty() {
                // What was asked for did not come: the attempt did not do its work.
                report.outcome = Outcome::Failed;
                report.error = Some(ProtocolError {
                    code: ErrorCode::BadMessage,
                    message: format!(
                        "The result lacks what the task must produce: {}.",
                        missing.join(", ")
                    ),
                    retryable: true,
                    diagnostics_ref: None,
                });
            }
            if report.outcome == Outcome::Succeeded {
                linked = report
                    .artifacts
                    .iter()
                    .map(|artifact| (artifact.sha256.clone(), artifact.name.clone()))
                    .collect();
            }
        }
        let (task_id, attempt) = (report.task_id.to_string(), report.attempt);
        let effects = self.apply_with(
            now,
            Event::Result {
                device_id: device_id.clone(),
                report,
            },
            |w| {
                w.mark_seen(&device, &msg_id, "task.result", now)?;
                for (sha, name) in &linked {
                    w.link_artifact(&task_id, attempt, sha, name, "output")?;
                }
                Ok(())
            },
        )?;
        let disposition = effects.iter().find_map(|effect| match effect {
            Effect::ResultRecorded { disposition, .. } => Some(*disposition),
            _ => None,
        });
        match disposition {
            Some(Disposition::Settled | Disposition::AttemptFailed | Disposition::KeptForOwner) => {
                Ok(Reply::one(Frame::ack(frame.msg_id)))
            }
            // Recorded, and dropped: it came under a lease that is not the task's now.
            Some(Disposition::Dropped) | None => Err(superseded()),
        }
    }

    /// Ledger entries from a worker: each is stored once, and copied into the audit log once.
    pub(crate) fn on_ledger(
        &mut self,
        now: Millis,
        device_id: &DeviceId,
        frame: &Frame,
    ) -> Result<Reply, CoreError> {
        if self.devices.tier_of(device_id) != Some(WireTier::Worker) {
            return Err(refused(
                ErrorCode::PolicyBlocked,
                "Only a worker phone keeps an action ledger.",
            ));
        }
        let append: LedgerAppend = frame
            .body_as()
            .map_err(|bad| CoreError::BadRequest(bad.0))?;
        self.check_running()?;
        let rows: Vec<LedgerRow> = append
            .entries
            .iter()
            .map(|entry| LedgerRow {
                device_id: device_id.to_string(),
                seq: entry.seq,
                task_id: entry.task_id.to_string(),
                attempt: entry.attempt,
                action: self.redactor.redact(&entry.action),
                target: self.redactor.redact(&entry.target),
                duration_ms: entry.duration_ms,
                ok: entry.ok,
                at: entry.at,
                received_at: now,
            })
            .collect();
        let actor = format!("device:{device_id}");
        self.db.write(|w| {
            for row in &rows {
                if w.append_ledger(row)? {
                    let detail = json!({
                        "seq": row.seq,
                        "attempt": row.attempt,
                        "action": row.action,
                        "target": row.target,
                        "duration_ms": row.duration_ms,
                        "ok": row.ok,
                        "at": row.at,
                    })
                    .to_string();
                    w.append_audit(now, &actor, "worker.action", Some(&row.task_id), &detail)?;
                }
            }
            Ok(())
        })?;
        let up_to_seq = rows.iter().map(|row| row.seq).max().unwrap_or(0);
        Ok(Reply::one(Frame::reply(
            frame,
            Kind::LedgerAck,
            &LedgerAck { up_to_seq },
        )))
    }

    // ---- artifacts ----

    /// The files of artifacts. The transport writes and reads the bytes, outside the engine.
    pub fn artifact_store(&self) -> Arc<ArtifactStore> {
        self.artifacts.clone()
    }

    /// Whether the phone whose session has `token` may do `op` on the artifact `sha256`, and
    /// how large an artifact it may send. A worker sends artifacts for tasks it holds a lease
    /// on, and fetches their inputs; a personal phone fetches the artifacts of its own tasks.
    pub fn artifact_access(
        &mut self,
        now: Millis,
        token: &[u8],
        sha256: &str,
        op: ArtifactOp,
        task: Option<TaskId>,
    ) -> Result<ArtifactGrant, CoreError> {
        let device_id = self
            .devices
            .device_by_token(token)
            .ok_or_else(|| refused(ErrorCode::NotPaired, NOT_PAIRED))?;
        let tier = self
            .devices
            .tier_of(&device_id)
            .ok_or_else(|| refused(ErrorCode::NotPaired, NOT_PAIRED))?;
        let phone_limit = self
            .devices
            .manifest_of(&device_id)
            .map_or(0, |manifest| manifest.limits.max_artifact_bytes);
        if op == ArtifactOp::Put && task.is_none() {
            return Err(refused(
                ErrorCode::BadMessage,
                "An upload names its task with ?task_id=.",
            ));
        }
        let may_send = self.may_send(&device_id, task);
        let may_fetch = self.may_fetch(&device_id, tier, sha256)?;
        let allowed = match op {
            ArtifactOp::Put => may_send,
            ArtifactOp::Get => may_fetch,
            ArtifactOp::Head => may_send || may_fetch,
        };
        if !allowed {
            return Err(refused(
                ErrorCode::PolicyBlocked,
                "This phone may not send or fetch that artifact now.",
            ));
        }
        let task_limit = task
            .and_then(|id| self.orchestrator.task(id))
            .and_then(|task| task.envelope.artifact_policy.as_ref())
            .and_then(|policy| policy.max_bytes)
            .unwrap_or(u64::MAX);
        let mut limit_bytes = self.artifact_limit.min(phone_limit).min(task_limit);
        if op == ArtifactOp::Put {
            // Transfers nobody finishes, and a phone that sends without end, must not fill the
            // disk: the database stops when a write fails.
            if self.artifacts.partial_bytes() >= PARTIAL_BYTES_MAX {
                return Err(CoreError::Refused(ProtocolError {
                    code: ErrorCode::Internal,
                    message: "The laptop holds too many unfinished uploads. Try again later."
                        .to_string(),
                    retryable: true,
                    diagnostics_ref: None,
                }));
            }
            let left = UPLOAD_BYTES_PER_HOUR.saturating_sub(self.uploaded_in_hour(&device_id, now));
            if left == 0 {
                return Err(CoreError::Refused(ProtocolError {
                    code: ErrorCode::Internal,
                    message: "This phone sent as much as it may in an hour. Try again later."
                        .to_string(),
                    retryable: true,
                    diagnostics_ref: None,
                }));
            }
            limit_bytes = limit_bytes.min(left);
        }
        Ok(ArtifactGrant {
            device_id,
            limit_bytes,
        })
    }

    /// The bytes of artifacts this phone completed in the last hour.
    fn uploaded_in_hour(&mut self, device_id: &DeviceId, now: Millis) -> u64 {
        let Some(sent) = self.uploads.get_mut(device_id) else {
            return 0;
        };
        sent.retain(|(at, _)| now.saturating_sub(*at) < HOUR_MS);
        sent.iter()
            .map(|(_, bytes)| *bytes)
            .fold(0, u64::saturating_add)
    }

    /// A phone may send an artifact for the task it names while it holds that task's claimed
    /// lease, or the lease in doubt of a blocked task, whose late result may name files. Any
    /// paired tier: a personal phone that runs work sends its files too.
    fn may_send(&self, device_id: &DeviceId, task: Option<TaskId>) -> bool {
        let Some(task) = task.and_then(|id| self.orchestrator.task(id)) else {
            return false;
        };
        let current = task
            .lease
            .as_ref()
            .is_some_and(|lease| lease.device_id == *device_id && lease.claimed);
        let in_doubt = task.state == State::Blocked
            && task.late_result.is_none()
            && task
                .unsettled_lease
                .as_ref()
                .is_some_and(|lease| lease.device_id == *device_id);
        current || in_doubt
    }

    fn may_fetch(
        &self,
        device_id: &DeviceId,
        tier: WireTier,
        sha256: &str,
    ) -> Result<bool, CoreError> {
        let is_input = |task: &Task| {
            task.envelope.inputs.as_ref().is_some_and(|inputs| {
                inputs
                    .input_artifacts
                    .iter()
                    .any(|artifact| artifact.sha256 == sha256)
            })
        };
        // Any phone that holds a task's lease fetches that task's inputs.
        let holder = self.orchestrator.tasks().any(|task| {
            task.lease
                .as_ref()
                .is_some_and(|lease| lease.device_id == *device_id)
                && is_input(task)
        });
        if holder {
            return Ok(true);
        }
        match tier {
            WireTier::Worker => Ok(false),
            WireTier::Personal => {
                for task in self.orchestrator.tasks().filter(|task| {
                    task.envelope.origin == Origin::N30
                        && task.envelope.origin_device_id.as_ref() == Some(device_id)
                }) {
                    if is_input(task)
                        || self
                            .db
                            .task_has_artifact(&task.envelope.task_id.to_string(), sha256)?
                    {
                        return Ok(true);
                    }
                }
                Ok(false)
            }
        }
    }

    /// The transport stored a complete artifact from a phone: its record is kept, and audited.
    pub fn artifact_stored(
        &mut self,
        now: Millis,
        device_id: &DeviceId,
        sha256: &str,
        media_type: Option<&str>,
    ) -> Result<(), CoreError> {
        self.check_running()?;
        // A phone unpaired while its upload ran gets nothing recorded under its name.
        if self.devices.tier_of(device_id).is_none() {
            return Err(refused(ErrorCode::NotPaired, NOT_PAIRED));
        }
        let Some(size_bytes) = self.artifacts.size(sha256) else {
            return Err(CoreError::BadRequest(
                "The artifact is not complete.".to_string(),
            ));
        };
        let row = ArtifactRow {
            sha256: sha256.to_string(),
            size_bytes,
            media_type: media_type
                .map(|text| text.chars().take(100).collect())
                .filter(|text: &String| !text.is_empty()),
            received_from: device_id.to_string(),
            created_at: now,
        };
        let actor = format!("device:{device_id}");
        let detail = json!({ "size_bytes": size_bytes }).to_string();
        let fresh = self.db.write(|w| {
            let fresh = w.put_artifact(&row)?;
            if fresh {
                w.append_audit(now, &actor, "artifact.received", Some(sha256), &detail)?;
            }
            Ok(fresh)
        })?;
        if fresh {
            self.uploads
                .entry(device_id.clone())
                .or_default()
                .push((now, size_bytes));
        }
        self.emit(
            now,
            "artifact.received",
            json!({ "artifact.sha256": sha256, "device.id": device_id, "size_bytes": size_bytes }),
        );
        Ok(())
    }

    /// The transport refused an artifact: its hash was not its name, or it was too large.
    pub fn artifact_refused(
        &mut self,
        now: Millis,
        device_id: &DeviceId,
        sha256: &str,
        reason: &str,
    ) -> Result<(), CoreError> {
        self.emit(
            now,
            "artifact.refused",
            json!({ "artifact.sha256": sha256, "device.id": device_id, "reason": reason }),
        );
        self.record(
            now,
            &format!("device:{device_id}"),
            "artifact.refused",
            Some(sha256),
            json!({ "reason": reason }),
        )
    }

    // ---- for the screen ----

    /// The artifacts a task made or was given.
    pub fn task_artifacts(&self, id: TaskId) -> Result<Vec<ArtifactView>, CoreError> {
        Ok(self
            .db
            .artifacts_for_task(&id.to_string())?
            .into_iter()
            .map(|row| ArtifactView {
                task_id: id,
                attempt: row.attempt,
                role: row.role,
                name: row.name,
                sha256: row.sha256,
                size_bytes: row.size_bytes,
                media_type: row.media_type,
            })
            .collect())
    }

    /// The actions worker phones reported for a task.
    pub fn task_ledger(&self, id: TaskId) -> Result<Vec<LedgerView>, CoreError> {
        let mut views = Vec::new();
        for row in self.db.ledger_for_task(&id.to_string())? {
            let Some(device_id) = DeviceId::parse(&row.device_id) else {
                continue;
            };
            views.push(LedgerView {
                device_id,
                seq: row.seq,
                attempt: row.attempt,
                action: row.action,
                target: row.target,
                duration_ms: row.duration_ms,
                ok: row.ok,
                at: row.at,
                received_at: row.received_at,
            });
        }
        Ok(views)
    }

    /// What phones reported while they ran a task: the newest reports, oldest first.
    pub fn task_progress(&self, id: TaskId) -> Result<Vec<Value>, CoreError> {
        Ok(self
            .db
            .task_events(&id.to_string(), PROGRESS, PROGRESS_SHOWN)?
            .into_iter()
            .filter_map(|row| {
                let mut body: Value = serde_json::from_str(&row.body).ok()?;
                body["at"] = json!(row.at);
                Some(body)
            })
            .collect())
    }

    /// Puts a phone in a power group, or takes it out of one. Phones of one group start work
    /// one at a time (`docs/ARCHITECTURE.md`, section 7).
    pub fn set_power_group(
        &mut self,
        now: Millis,
        device_id: &DeviceId,
        group: Option<&str>,
    ) -> Result<(), CoreError> {
        self.check_running()?;
        if self.devices.tier_of(device_id).is_none() {
            return Err(CoreError::NoSuchDevice);
        }
        let group = group
            .map(|text| self.redactor.redact(text.trim()))
            .filter(|text| !text.is_empty());
        let id = device_id.to_string();
        let detail = json!({ "group": group }).to_string();
        self.db.write(|w| {
            w.set_power_group(&id, group.as_deref())?;
            w.append_audit(now, "owner", "device.power_group", Some(&id), &detail)
                .map(|_| ())
        })?;
        self.devices.set_group(device_id, group);
        // A phone that is connected is routed under its new group from now on. Telling routing
        // about it again forgets its readings, so they are told again too.
        let online = self
            .orchestrator
            .device(device_id)
            .filter(|device| device.online);
        let readings = online.and_then(|device| device.status.clone());
        if let Some(info) = self.devices.routing_of(device_id)
            && online.is_some()
        {
            self.apply(now, Event::DeviceSeen { device: info })?;
            if let Some(status) = readings {
                self.apply(
                    now,
                    Event::DeviceStatus {
                        device_id: device_id.clone(),
                        status,
                    },
                )?;
            }
        }
        Ok(())
    }
}
