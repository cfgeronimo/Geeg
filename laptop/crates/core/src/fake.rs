//! The built-in fake device: a worker that lives inside the laptop program.
//!
//! It exists so the first slice can show a task running, failing, stalling and being tried again
//! before any phone is paired. It is switched on in debug builds only. It behaves like a real
//! device as far as the orchestrator can tell: it claims offers, sends heartbeats and reports
//! results, and everything it sends goes through the same path as a phone's messages.
//!
//! Words in a task's goal change what it does:
//!
//! | Word | The fake device |
//! |---|---|
//! | `fake:run=20s` | works for 20 seconds instead of 3 |
//! | `fake:fail` | reports a failure that cannot be retried |
//! | `fake:flaky` | fails the first try with an error that can be retried |
//! | `fake:stall` | claims the first try and then stops answering for it |
//! | `fake:stall-always` | does that on every try |
//! | `fake:decline` | declines the first offer |
//! | `fake:approve` | asks the owner for an approval before it works |

use std::collections::BTreeMap;

use geeg_orchestrator::{
    Cause, DeclineReason, DeviceInfo, Effect, Event, Orchestrator, Outcome, ResultReport, Tier,
};
use geeg_protocol::messages::ToolClass;
use geeg_protocol::types::{DeviceId, ErrorCode, LeaseId, Millis, ProtocolError, State, TaskId};
use serde_json::json;

use crate::approvals::ApprovalAsk;

/// What the fake device does next.
pub(crate) enum Act {
    /// A message to the orchestrator, as a phone would send it.
    Send(Event),
    /// A request for the owner's approval, as a tool call makes it.
    Ask(ApprovalAsk),
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Stall {
    Never,
    FirstTry,
    EveryTry,
}

/// What the goal's words ask the fake device to do.
#[derive(Clone, Copy, Debug)]
struct Plan {
    run_ms: Millis,
    fail: bool,
    flaky: bool,
    stall: Stall,
    decline: bool,
    approve: bool,
}

impl Plan {
    fn from_goal(goal: &str) -> Plan {
        let mut plan = Plan {
            run_ms: 3_000,
            fail: false,
            flaky: false,
            stall: Stall::Never,
            decline: false,
            approve: false,
        };
        for word in goal.split_whitespace() {
            match word {
                "fake:fail" => plan.fail = true,
                "fake:flaky" => plan.flaky = true,
                "fake:stall" => plan.stall = Stall::FirstTry,
                "fake:stall-always" => plan.stall = Stall::EveryTry,
                "fake:decline" => plan.decline = true,
                "fake:approve" => plan.approve = true,
                _ => {
                    let seconds = word
                        .strip_prefix("fake:run=")
                        .and_then(|rest| rest.strip_suffix('s'));
                    if let Some(seconds) = seconds.and_then(|text| text.parse::<u32>().ok()) {
                        plan.run_ms = Millis::from(seconds.min(3_600)) * 1_000;
                    }
                }
            }
        }
        plan
    }
}

/// One try the fake device is working on.
#[derive(Clone, Debug)]
struct Run {
    attempt: u32,
    lease_id: LeaseId,
    started_at: Millis,
    finish_at: Millis,
    plan: Plan,
    /// It claimed the try and then went silent about it.
    stalled: bool,
    /// It has yet to ask the owner, or waits for the answer. It does not work meanwhile.
    approval: Approval,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Approval {
    NotNeeded,
    ToAsk,
    Waiting,
}

pub struct FakeDevice {
    info: DeviceInfo,
    heartbeat_ms: Millis,
    last_heartbeat_at: Option<Millis>,
    inbox: Vec<Effect>,
    runs: BTreeMap<TaskId, Run>,
}

impl FakeDevice {
    pub fn new(heartbeat_ms: Millis) -> FakeDevice {
        let capabilities = BTreeMap::from([("shell".to_string(), 1.0), ("fake".to_string(), 1.0)]);
        let info = DeviceInfo {
            id: DeviceId::from_public_key(b"geeg harness built-in fake device"),
            // It lives in the laptop program, so it may run the owner's own tasks.
            tier: Tier::Local,
            capabilities,
            slots: 2,
            policy: Default::default(),
        };
        FakeDevice {
            info,
            heartbeat_ms,
            last_heartbeat_at: None,
            inbox: Vec::new(),
            runs: BTreeMap::new(),
        }
    }

    pub fn info(&self) -> &DeviceInfo {
        &self.info
    }

    /// Takes what the orchestrator sends to this device, and ignores the rest.
    pub fn receive(&mut self, effect: &Effect) {
        let mine = match effect {
            Effect::Offer { device_id, .. }
            | Effect::CancelSent { device_id, .. }
            | Effect::HeartbeatAck { device_id, .. }
            | Effect::ClaimRefused { device_id, .. } => *device_id == self.info.id,
            // The owner approved what one of its tasks asked for.
            Effect::StateChanged {
                task_id,
                to: State::Running,
                cause: Cause::Approved,
                ..
            } => self.runs.contains_key(task_id),
            _ => false,
        };
        if mine {
            self.inbox.push(effect.clone());
        }
    }

    /// What the device does at this moment: answer what it received, send a heartbeat when one
    /// is due, and report the tries that are finished.
    pub(crate) fn act(&mut self, now: Millis, orchestrator: &Orchestrator) -> Vec<Act> {
        let device_id = self.info.id.clone();
        let mut asks = Vec::new();
        // A task that was claimed on the last turn and needs the owner's yes asks for it now.
        for (task_id, run) in &mut self.runs {
            if run.approval == Approval::ToAsk && !run.stalled {
                run.approval = Approval::Waiting;
                asks.push(Act::Ask(ApprovalAsk {
                    task_id: *task_id,
                    tool: "shell".to_string(),
                    tool_class: ToolClass::SideEffect,
                    arguments: json!({ "command": "echo fake" })
                        .as_object()
                        .cloned()
                        .unwrap_or_default(),
                    warnings: vec![
                        "The fake device asks so that approvals can be tried.".to_string(),
                    ],
                }));
            }
        }
        let mut out = Vec::new();
        for effect in std::mem::take(&mut self.inbox) {
            match effect {
                Effect::Offer {
                    task_id,
                    attempt,
                    lease_id,
                    ..
                } => {
                    let goal = orchestrator
                        .task(task_id)
                        .map(|task| task.envelope.goal.as_str())
                        .unwrap_or("");
                    let plan = Plan::from_goal(goal);
                    if plan.decline && attempt == 1 {
                        out.push(Event::Decline {
                            device_id: device_id.clone(),
                            task_id,
                            attempt,
                            lease_id,
                            reason: DeclineReason::Busy,
                        });
                        continue;
                    }
                    let stalled = match plan.stall {
                        Stall::Never => false,
                        Stall::FirstTry => attempt == 1,
                        Stall::EveryTry => true,
                    };
                    self.runs.insert(
                        task_id,
                        Run {
                            attempt,
                            lease_id,
                            started_at: now,
                            finish_at: now + plan.run_ms,
                            plan,
                            stalled,
                            approval: if plan.approve {
                                Approval::ToAsk
                            } else {
                                Approval::NotNeeded
                            },
                        },
                    );
                    out.push(Event::Claim {
                        device_id: device_id.clone(),
                        task_id,
                        attempt,
                        lease_id,
                    });
                }
                Effect::CancelSent { task_id, .. } => {
                    self.runs.remove(&task_id);
                }
                Effect::StateChanged { task_id, .. } => {
                    // Approved: the work starts now.
                    if let Some(run) = self.runs.get_mut(&task_id) {
                        run.approval = Approval::NotNeeded;
                        run.started_at = now;
                        run.finish_at = now + run.plan.run_ms;
                    }
                }
                Effect::HeartbeatAck { abandon, .. } => {
                    self.runs.retain(|_, run| !abandon.contains(&run.lease_id))
                }
                Effect::ClaimRefused {
                    task_id, lease_id, ..
                } if self
                    .runs
                    .get(&task_id)
                    .is_some_and(|run| run.lease_id == lease_id) =>
                {
                    self.runs.remove(&task_id);
                }
                _ => {}
            }
        }

        if self
            .last_heartbeat_at
            .is_none_or(|at| now - at >= self.heartbeat_ms)
        {
            let leases = self
                .runs
                .values()
                .filter(|run| !run.stalled)
                .map(|run| run.lease_id)
                .collect();
            out.push(Event::Heartbeat {
                device_id: device_id.clone(),
                leases,
            });
            self.last_heartbeat_at = Some(now);
        }

        let finished: Vec<TaskId> = self
            .runs
            .iter()
            .filter(|(_, run)| {
                !run.stalled && run.approval == Approval::NotNeeded && run.finish_at <= now
            })
            .map(|(task_id, _)| *task_id)
            .collect();
        for task_id in finished {
            let run = self.runs.remove(&task_id).expect("it was just listed");
            let failed = run.plan.fail || (run.plan.flaky && run.attempt == 1);
            let error = failed.then(|| ProtocolError {
                code: ErrorCode::Internal,
                message: "The fake device was asked to fail.".to_string(),
                retryable: !run.plan.fail,
                diagnostics_ref: None,
            });
            let seconds = (now - run.started_at) / 1_000;
            out.push(Event::Result {
                device_id: device_id.clone(),
                report: ResultReport {
                    task_id,
                    attempt: run.attempt,
                    lease_id: run.lease_id,
                    outcome: if failed {
                        Outcome::Failed
                    } else {
                        Outcome::Succeeded
                    },
                    exit_code: Some(i32::from(failed)),
                    summary: format!("The fake device worked on this for {seconds} s."),
                    artifacts: Vec::new(),
                    run_ms: (now - run.started_at).max(0) as u64,
                    error,
                },
            });
        }
        out.into_iter().map(Act::Send).chain(asks).collect()
    }
}
