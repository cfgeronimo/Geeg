//! Approvals: one record on the laptop, shown on two screens, answered once
//! (`docs/PROTOCOL.md`, section 10; ADR 0010).
//!
//! A request is one row. The laptop's screen and the N30 both show it, the first answer wins,
//! and a later answer gets the stored result back. A request that nobody answers in time
//! expires, and an expired request counts as denied.

use geeg_orchestrator::{ApprovalOutcome, Effect, Event};
use geeg_protocol::messages::{
    AnsweredBy, ApprovalAnswer, ApprovalDecision, ApprovalRequest, ApprovalResolved,
    ApprovalResult, ApprovalScope, Frame, Kind, ToolClass,
};
use geeg_protocol::types::{DeviceId, ErrorCode, Millis, ProtocolError, State, TaskId};
use geeg_storage::{ApprovalRow, StorageError, Writer};
use serde::{Deserialize, Serialize};
use serde_json::{Map, Value, json};
use uuid::Uuid;

use crate::engine::{Engine, Note};

/// The largest request the laptop takes, in bytes of JSON. A request is shown to the owner on
/// two screens; one that is larger than this cannot be read there, and would crowd out
/// everything else a phone is sent.
const MAX_REQUEST_BYTES: usize = 64 * 1024;

/// The most messages that wait for one phone. Past this the oldest are dropped: a phone that
/// was away that long asks for a snapshot, which says where everything stands.
const OUTBOX_KEPT: u32 = 500;
use crate::links::Reply;
use crate::view::CoreError;

/// What wants to run, and needs the owner's yes first.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct ApprovalAsk {
    pub task_id: TaskId,
    pub tool: String,
    pub tool_class: ToolClass,
    pub arguments: Map<String, Value>,
    /// What the owner should know before answering: a path outside the workspace, the network.
    pub warnings: Vec<String>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ApprovalState {
    Pending,
    Approved,
    Denied,
    Expired,
}

impl ApprovalState {
    const fn as_str(self) -> &'static str {
        match self {
            ApprovalState::Pending => "pending",
            ApprovalState::Approved => "approved",
            ApprovalState::Denied => "denied",
            ApprovalState::Expired => "expired",
        }
    }

    fn parse(name: &str) -> Option<ApprovalState> {
        [
            ApprovalState::Pending,
            ApprovalState::Approved,
            ApprovalState::Denied,
            ApprovalState::Expired,
        ]
        .into_iter()
        .find(|state| state.as_str() == name)
    }
}

/// One approval request, as the screen shows it.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct ApprovalView {
    pub id: Uuid,
    pub task_id: TaskId,
    pub tool: String,
    pub tool_class: ToolClass,
    /// The tool's arguments, after redaction.
    pub arguments: Map<String, Value>,
    pub warnings: Vec<String>,
    pub state: ApprovalState,
    /// How far the answer reaches. Recorded here; standing grants arrive with the tool registry.
    pub scope: Option<ApprovalScope>,
    /// Which screen answered. `nobody` when the request expired.
    pub answered_by: Option<AnsweredBy>,
    /// Which phone, when a phone answered.
    pub answered_by_device: Option<DeviceId>,
    pub created_at: Millis,
    pub expires_at: Millis,
    pub resolved_at: Option<Millis>,
}

impl ApprovalView {
    pub(crate) fn from_row(row: &ApprovalRow) -> Option<ApprovalView> {
        Some(ApprovalView {
            id: Uuid::parse_str(&row.id).ok()?,
            task_id: TaskId(Uuid::parse_str(&row.task_id).ok()?),
            tool: row.tool.clone(),
            tool_class: ToolClass::parse(&row.tool_class)?,
            arguments: serde_json::from_str(&row.arguments).ok()?,
            warnings: serde_json::from_str(&row.warnings).ok()?,
            state: ApprovalState::parse(&row.state)?,
            scope: match &row.scope {
                Some(scope) => Some(ApprovalScope::parse(scope)?),
                None => None,
            },
            answered_by: match &row.answered_by {
                Some(by) => Some(AnsweredBy::parse(by)?),
                None => None,
            },
            answered_by_device: row.answered_by_device.as_deref().and_then(DeviceId::parse),
            created_at: row.created_at,
            expires_at: row.expires_at,
            resolved_at: row.resolved_at,
        })
    }

    fn to_row(&self) -> ApprovalRow {
        ApprovalRow {
            id: self.id.to_string(),
            task_id: self.task_id.to_string(),
            tool: self.tool.clone(),
            tool_class: self.tool_class.as_str().to_string(),
            arguments: Value::Object(self.arguments.clone()).to_string(),
            warnings: json!(self.warnings).to_string(),
            state: self.state.as_str().to_string(),
            scope: self.scope.map(|scope| scope.as_str().to_string()),
            answered_by: self.answered_by.map(|by| by.as_str().to_string()),
            answered_by_device: self.answered_by_device.as_ref().map(DeviceId::to_string),
            created_at: self.created_at,
            expires_at: self.expires_at,
            resolved_at: self.resolved_at,
        }
    }

    /// `approval.request`, as a phone is shown it.
    pub(crate) fn request(&self) -> ApprovalRequest {
        ApprovalRequest {
            approval_id: self.id,
            task_id: self.task_id,
            tool: self.tool.clone(),
            tool_class: self.tool_class,
            arguments: self.arguments.clone(),
            warnings: self.warnings.clone(),
            expires_at: self.expires_at,
        }
    }

    /// `approval.resolved`, once the request has ended.
    fn resolved(&self) -> Option<ApprovalResolved> {
        Some(ApprovalResolved {
            approval_id: self.id,
            decision: match self.state {
                ApprovalState::Pending => return None,
                ApprovalState::Approved => ApprovalResult::Approved,
                ApprovalState::Denied => ApprovalResult::Denied,
                ApprovalState::Expired => ApprovalResult::Expired,
            },
            scope: self.scope,
            answered_by: self.answered_by?,
            resolved_at: self.resolved_at?,
        })
    }
}

/// How a request ends.
struct Ending<'a> {
    state: ApprovalState,
    scope: Option<ApprovalScope>,
    by: AnsweredBy,
    /// The phone that answered. It gets the result as its reply, not through its outbox.
    device: Option<&'a DeviceId>,
    /// The audit row's action: an answer, an expiry, or a request closed with its task.
    action: &'static str,
}

impl Engine {
    /// Asks the owner before a side effect of a running task. The task waits in
    /// `needs_approval` until the request is answered or expires.
    pub fn request_approval(
        &mut self,
        now: Millis,
        ask: ApprovalAsk,
    ) -> Result<ApprovalView, CoreError> {
        self.check_running()?;
        let task = self
            .orchestrator
            .task(ask.task_id)
            .ok_or(CoreError::NotFound)?;
        if ask.tool_class == ToolClass::ReadOnly {
            return Err(CoreError::BadRequest(
                "A read-only tool runs without asking.".to_string(),
            ));
        }
        if task.state != State::Running {
            return Err(CoreError::BadRequest(
                "Only a running task can ask for an approval.".to_string(),
            ));
        }
        let actor = task.lease.as_ref().map_or_else(
            || "system".to_string(),
            |lease| format!("device:{}", lease.device_id),
        );
        // Keys and auth headers are taken out before the request is stored, shown or sent.
        let mut arguments = Value::Object(ask.arguments);
        self.redactor.redact_json(&mut arguments);
        let view = ApprovalView {
            id: Uuid::new_v4(),
            task_id: ask.task_id,
            tool: self.redactor.redact(&ask.tool),
            tool_class: ask.tool_class,
            arguments: arguments.as_object().cloned().unwrap_or_default(),
            warnings: ask
                .warnings
                .iter()
                .map(|warning| self.redactor.redact(warning))
                .collect(),
            state: ApprovalState::Pending,
            scope: None,
            answered_by: None,
            answered_by_device: None,
            created_at: now,
            expires_at: now.saturating_add(self.approval_ms),
            resolved_at: None,
        };
        let size = serde_json::to_string(&view.request()).map_or(usize::MAX, |text| text.len());
        if size > MAX_REQUEST_BYTES {
            return Err(CoreError::BadRequest(
                "The request is too large to show to the owner.".to_string(),
            ));
        }
        let row = view.to_row();
        let notes = self.notes_for_personal_devices(
            Kind::ApprovalRequest,
            &view.id.to_string(),
            &view.request(),
            None,
        );
        let subject = view.task_id.to_string();
        let detail = json!({
            "approval_id": view.id,
            "tool": view.tool,
            "tool_class": view.tool_class,
            "arguments": view.arguments,
            "expires_at": view.expires_at,
        })
        .to_string();
        let effects = self.apply_with(
            now,
            Event::ApprovalNeeded {
                task_id: view.task_id,
            },
            |w| {
                w.put_approval(&row)?;
                w.append_audit(now, &actor, "approval.request", Some(&subject), &detail)?;
                push_notes(w, &notes, now)
            },
        )?;
        self.approvals.insert(view.id, view.clone());
        self.notify(&notes);
        self.emit(
            now,
            "approval.requested",
            json!({ "task.id": view.task_id, "approval.id": view.id, "tool": view.tool }),
        );
        if let Some(error) = effects.into_iter().find_map(|effect| match effect {
            Effect::Refused { error } => Some(error),
            _ => None,
        }) {
            // The task did not start to wait after all, so nothing may wait for an answer.
            self.end_approval(
                now,
                view.id,
                Ending {
                    state: ApprovalState::Expired,
                    scope: None,
                    by: AnsweredBy::Nobody,
                    device: None,
                    action: "approval.withdrawn",
                },
            )?;
            return Err(CoreError::Refused(error));
        }
        Ok(view)
    }

    /// The owner's answer on the laptop. The first answer wins: a later one gets the stored
    /// result back, whichever screen gave it.
    pub fn answer_approval(
        &mut self,
        now: Millis,
        id: Uuid,
        decision: ApprovalDecision,
        scope: ApprovalScope,
    ) -> Result<ApprovalView, CoreError> {
        self.sweep(now);
        self.end_approval(
            now,
            id,
            Ending {
                state: state_of(decision),
                scope: Some(scope),
                by: AnsweredBy::Laptop,
                device: None,
                action: "approval.answer",
            },
        )
    }

    /// The requests nobody has answered yet, oldest first.
    pub fn approvals_pending(&self) -> Vec<ApprovalView> {
        let mut pending: Vec<ApprovalView> = self.approvals.values().cloned().collect();
        pending.sort_by_key(|approval| (approval.created_at, approval.id));
        pending
    }

    /// The newest requests, answered or not, newest first.
    pub fn approvals(&self, limit: u32) -> Result<Vec<ApprovalView>, CoreError> {
        Ok(self
            .db
            .approvals(limit)?
            .iter()
            .filter_map(ApprovalView::from_row)
            .collect())
    }

    /// Expires the requests whose time is up.
    pub(crate) fn expire_approvals(&mut self, now: Millis) {
        let due: Vec<Uuid> = self
            .approvals
            .values()
            .filter(|approval| now >= approval.expires_at)
            .map(|approval| approval.id)
            .collect();
        for id in due {
            let _ = self.end_approval(
                now,
                id,
                Ending {
                    state: ApprovalState::Expired,
                    scope: None,
                    by: AnsweredBy::Nobody,
                    device: None,
                    action: "approval.expired",
                },
            );
        }
    }

    /// `approval.answer` from a phone.
    pub(crate) fn on_approval_answer(
        &mut self,
        now: Millis,
        device_id: &DeviceId,
        frame: &Frame,
    ) -> Result<Reply, CoreError> {
        if !self.devices.is_personal(device_id) {
            // Only a personal device may answer. A worker's answer is refused and audited.
            let error = ProtocolError::new(
                ErrorCode::PolicyBlocked,
                "Only the owner's own phone can answer an approval.",
            );
            self.record(
                now,
                &format!("device:{device_id}"),
                "request.refused",
                None,
                json!({ "code": error.code, "message": error.message, "type": "approval.answer" }),
            )?;
            return Err(CoreError::Refused(error));
        }
        let answer: ApprovalAnswer = frame
            .body_as()
            .map_err(|bad| CoreError::BadRequest(bad.0))?;
        let view = self
            .end_approval(
                now,
                answer.approval_id,
                Ending {
                    state: state_of(answer.decision),
                    scope: Some(answer.scope),
                    by: AnsweredBy::N30,
                    device: Some(device_id),
                    action: "approval.answer",
                },
            )
            .map_err(|error| match error {
                CoreError::NoSuchApproval => CoreError::BadRequest(error.to_string()),
                other => other,
            })?;
        let (device, msg_id) = (device_id.to_string(), frame.msg_id.to_string());
        let _ = self
            .db
            .write(|w| w.mark_seen(&device, &msg_id, "approval.answer", now));
        let resolved = view.resolved().ok_or_else(|| {
            CoreError::Corrupt("an approval that was answered and is still pending".to_string())
        })?;
        Ok(Reply::of(vec![
            // Whoever was first, the phone gets the result that is stored.
            Frame::reply(frame, Kind::ApprovalResolved, &resolved),
            Frame::ack(frame.msg_id),
        ]))
    }

    /// Ends a request if it still waits, and returns it as it is stored. A request that ended
    /// before is returned unchanged: the first answer stands.
    fn end_approval(
        &mut self,
        now: Millis,
        id: Uuid,
        ending: Ending<'_>,
    ) -> Result<ApprovalView, CoreError> {
        self.check_running()?;
        let Some(pending) = self.approvals.get(&id).cloned() else {
            return self
                .db
                .approval(&id.to_string())?
                .as_ref()
                .and_then(ApprovalView::from_row)
                .ok_or(CoreError::NoSuchApproval);
        };
        let done = ApprovalView {
            state: ending.state,
            scope: ending.scope,
            answered_by: Some(ending.by),
            answered_by_device: ending.device.cloned(),
            resolved_at: Some(now),
            ..pending
        };
        let resolved = done
            .resolved()
            .ok_or_else(|| CoreError::Corrupt("a request cannot end as pending".to_string()))?;
        let notes = self.notes_for_personal_devices(
            Kind::ApprovalResolved,
            &id.to_string(),
            &resolved,
            ending.device,
        );
        let actor = match (ending.by, ending.device) {
            (AnsweredBy::Laptop, _) => "owner".to_string(),
            (AnsweredBy::N30, Some(device)) => format!("device:{device}"),
            _ => "system".to_string(),
        };
        let mut detail = json!({
            "approval_id": id,
            "tool": done.tool,
            "tool_class": done.tool_class,
            "arguments": done.arguments,
            "decision": done.state.as_str(),
            "scope": done.scope,
            "surface": ending.by.as_str(),
        });
        self.redactor.redact_json(&mut detail);
        let detail = detail.to_string();
        let (row_id, subject) = (id.to_string(), done.task_id.to_string());
        let device = ending.device.map(DeviceId::to_string);
        let write = |w: &Writer<'_>| -> Result<(), StorageError> {
            w.resolve_approval(
                &row_id,
                done.state.as_str(),
                done.scope.map(|scope| scope.as_str()),
                ending.by.as_str(),
                device.as_deref(),
                now,
            )?;
            w.append_audit(now, &actor, ending.action, Some(&subject), &detail)?;
            // A phone that has not been sent the request yet is not shown one that is over.
            w.drop_outbox(Kind::ApprovalRequest.as_str(), &row_id)?;
            push_notes(w, &notes, now)
        };
        let waits = self
            .orchestrator
            .task(done.task_id)
            .is_some_and(|task| task.state == State::NeedsApproval);
        if waits {
            let outcome = match done.state {
                ApprovalState::Approved => ApprovalOutcome::Approved,
                ApprovalState::Denied => ApprovalOutcome::Denied,
                _ => ApprovalOutcome::Expired,
            };
            self.apply_with(
                now,
                Event::ApprovalResolved {
                    task_id: done.task_id,
                    outcome,
                },
                write,
            )?;
        } else {
            // The task ended another way. Only the record is closed.
            self.db.write(write)?;
        }
        self.approvals.remove(&id);
        self.notify(&notes);
        // An answer for the session or a task class stands for later calls too.
        self.grant_from_answer(now, &done);
        self.emit(
            now,
            "approval.resolved",
            json!({ "task.id": done.task_id, "approval.id": id, "decision": done.state.as_str(), "surface": ending.by.as_str() }),
        );
        Ok(done)
    }

    /// What closes the requests of tasks that stopped waiting for another reason than an
    /// answer: a cancel, a deadline, a lease that ran out. It is written with the change itself.
    pub(crate) fn withdrawals(&self, effects: &[Effect], now: Millis) -> Vec<Withdrawal> {
        use geeg_orchestrator::Cause;
        let mut out = Vec::new();
        for effect in effects {
            let Effect::StateChanged {
                task_id,
                from: Some(State::NeedsApproval),
                cause,
                ..
            } = effect
            else {
                continue;
            };
            if matches!(
                cause,
                Cause::Approved | Cause::ApprovalDenied | Cause::ApprovalExpired
            ) {
                continue;
            }
            for pending in self
                .approvals
                .values()
                .filter(|approval| approval.task_id == *task_id)
            {
                let done = ApprovalView {
                    state: ApprovalState::Expired,
                    answered_by: Some(AnsweredBy::Nobody),
                    resolved_at: Some(now),
                    ..pending.clone()
                };
                let Some(resolved) = done.resolved() else {
                    continue;
                };
                out.push(Withdrawal {
                    id: done.id,
                    task_id: done.task_id,
                    notes: self.notes_for_personal_devices(
                        Kind::ApprovalResolved,
                        &done.id.to_string(),
                        &resolved,
                        None,
                    ),
                    detail: json!({ "approval_id": done.id, "tool": done.tool, "cause": cause })
                        .to_string(),
                });
            }
        }
        out
    }

    /// One message of this kind for every paired personal device, except `skip`.
    fn notes_for_personal_devices<T: Serialize>(
        &self,
        kind: Kind,
        subject: &str,
        body: &T,
        skip: Option<&DeviceId>,
    ) -> Vec<Note> {
        let Ok(body) = serde_json::to_string(body) else {
            return Vec::new();
        };
        self.devices
            .personal()
            .into_iter()
            .filter(|device_id| Some(device_id) != skip)
            .map(|device_id| Note {
                device_id,
                msg_id: Uuid::new_v4().to_string(),
                kind: kind.as_str(),
                subject: subject.to_string(),
                body: body.clone(),
                replace: false,
            })
            .collect()
    }

    fn notify(&mut self, notes: &[Note]) {
        for note in notes {
            self.devices.outbox_changed(&note.device_id);
        }
    }
}

/// A request to close together with the change that ended its task.
pub(crate) struct Withdrawal {
    pub id: Uuid,
    pub task_id: TaskId,
    pub notes: Vec<Note>,
    pub detail: String,
}

impl Withdrawal {
    pub(crate) fn write(&self, w: &Writer<'_>, now: Millis) -> Result<(), StorageError> {
        w.resolve_approval(&self.id.to_string(), "expired", None, "nobody", None, now)?;
        w.append_audit(
            now,
            "system",
            "approval.withdrawn",
            Some(&self.task_id.to_string()),
            &self.detail,
        )?;
        w.drop_outbox(Kind::ApprovalRequest.as_str(), &self.id.to_string())?;
        push_notes(w, &self.notes, now)
    }
}

pub(crate) fn push_notes(w: &Writer<'_>, notes: &[Note], now: Millis) -> Result<(), StorageError> {
    for note in notes {
        w.push_outbox(
            note.device_id.as_str(),
            &note.msg_id,
            note.kind,
            Some(&note.subject),
            &note.body,
            now,
            note.replace,
        )?;
    }
    let mut devices: Vec<&str> = notes.iter().map(|note| note.device_id.as_str()).collect();
    devices.sort_unstable();
    devices.dedup();
    for device in devices {
        w.trim_outbox(device, OUTBOX_KEPT)?;
    }
    Ok(())
}

fn state_of(decision: ApprovalDecision) -> ApprovalState {
    match decision {
        ApprovalDecision::Approve => ApprovalState::Approved,
        ApprovalDecision::Deny => ApprovalState::Denied,
    }
}
