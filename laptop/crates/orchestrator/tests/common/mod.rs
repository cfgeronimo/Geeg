//! Shared helpers for the orchestrator's tests: a virtual clock, and short ways to build tasks
//! and devices. Nothing here sleeps or reads the real time.
#![allow(dead_code)]

use std::collections::BTreeMap;

use geeg_orchestrator::*;
use geeg_protocol::types::*;
use serde_json::Number;
use uuid::Uuid;

/// The moment every test starts at.
pub const T0: Millis = 1_800_000_000_000;

pub fn task_id(n: u128) -> TaskId {
    TaskId(Uuid::from_u128(n))
}

pub fn device_id(n: u8) -> DeviceId {
    DeviceId::parse(&format!("{n:032x}")).unwrap()
}

/// A task being described. `work(1)` is a plain idempotent task that needs a shell.
pub struct Spec(pub Envelope);

pub fn work(n: u128) -> Spec {
    Spec(Envelope {
        task_id: task_id(n),
        idempotency_key: format!("key-{n}"),
        origin: Origin::Laptop,
        origin_device_id: None,
        parent_task_id: None,
        correlation_id: None,
        depends_on: vec![],
        kind: TaskKind::Work,
        task_class: "test".to_string(),
        sensitivity: Sensitivity::Work,
        goal: format!("task {n}"),
        inputs: Some(Inputs {
            action: Action::Shell,
            args: None,
            input_artifacts: vec![],
        }),
        constraints: vec![],
        required_capabilities: vec![Requirement::named("shell")],
        forbidden_capabilities: vec![],
        priority: 0,
        deadline_s: None,
        created_at: T0,
        budget: None,
        approval_policy: None,
        artifact_policy: None,
        lease: None,
        retry: None,
        idempotent: true,
    })
}

impl Spec {
    pub fn priority(mut self, priority: i32) -> Spec {
        self.0.priority = priority;
        self
    }
    pub fn after(mut self, tasks: &[u128]) -> Spec {
        self.0.depends_on = tasks.iter().map(|n| task_id(*n)).collect();
        self
    }
    pub fn child_of(mut self, parent: u128) -> Spec {
        self.0.parent_task_id = Some(task_id(parent));
        self
    }
    pub fn not_idempotent(mut self) -> Spec {
        self.0.idempotent = false;
        self
    }
    pub fn key(mut self, key: &str) -> Spec {
        self.0.idempotency_key = key.to_string();
        self
    }
    pub fn sent_by_n30(mut self, device: u8) -> Spec {
        self.0.origin = Origin::N30;
        self.0.origin_device_id = Some(device_id(device));
        self
    }
    pub fn deadline_s(mut self, seconds: u64) -> Spec {
        self.0.deadline_s = Some(seconds);
        self
    }
    pub fn personal(mut self) -> Spec {
        self.0.sensitivity = Sensitivity::Personal;
        self
    }
    pub fn agent(mut self) -> Spec {
        self.0.kind = TaskKind::Agent;
        self.0.inputs = None;
        self.0.required_capabilities = vec![];
        self
    }
    pub fn needs(mut self, name: &str, min: Option<f64>) -> Spec {
        self.0.required_capabilities.push(Requirement {
            name: name.to_string(),
            min: min.and_then(Number::from_f64),
        });
        self
    }
    pub fn forbids(mut self, name: &str) -> Spec {
        self.0.forbidden_capabilities.push(name.to_string());
        self
    }
    pub fn tries(mut self, max_tries: u32) -> Spec {
        self.0.retry = Some(RetrySpec {
            max_tries: Some(max_tries),
            wait_s: None,
        });
        self
    }
    pub fn lease_ms(mut self, lease_ms: u64) -> Spec {
        self.0.lease = Some(LeaseSpec {
            lease_ms: Some(lease_ms),
            heartbeat_interval_ms: None,
        });
        self
    }
    pub fn on_denial(mut self, on_denial: OnDenial) -> Spec {
        self.0.approval_policy = Some(ApprovalPolicy {
            mode: ApprovalMode::Ask,
            on_denial: Some(on_denial),
        });
        self
    }
}

/// A worker phone with a shell and one slot.
pub fn worker(n: u8) -> DeviceInfo {
    DeviceInfo {
        id: device_id(n),
        tier: Tier::Worker,
        capabilities: BTreeMap::from([("shell".to_string(), 1.0)]),
        slots: 1,
        policy: DevicePolicy::default(),
    }
}

pub fn with_slots(mut device: DeviceInfo, slots: u32) -> DeviceInfo {
    device.slots = slots;
    device
}

pub fn with_capability(mut device: DeviceInfo, name: &str, value: f64) -> DeviceInfo {
    device.capabilities.insert(name.to_string(), value);
    device
}

pub fn with_tier(mut device: DeviceInfo, tier: Tier) -> DeviceInfo {
    device.tier = tier;
    device
}

/// An orchestrator under a clock the test moves by hand.
pub struct Sim {
    pub orch: Orchestrator,
    pub now: Millis,
}

impl Sim {
    pub fn new() -> Sim {
        Sim {
            orch: Orchestrator::new(Config::default()),
            now: T0,
        }
    }

    /// A simulation with these devices already connected.
    pub fn with(devices: Vec<DeviceInfo>) -> Sim {
        Sim::with_config(Config::default(), devices)
    }

    /// As [`Sim::with`], under other settings.
    pub fn with_config(config: Config, devices: Vec<DeviceInfo>) -> Sim {
        let mut sim = Sim {
            orch: Orchestrator::new(config),
            now: T0,
        };
        for device in devices {
            sim.seen(device);
        }
        sim
    }

    /// What a device's heartbeat said about its power, heat, slots and storage.
    pub fn status(&mut self, device: u8, status: DeviceStatus) -> Vec<Effect> {
        self.send(Event::DeviceStatus {
            device_id: device_id(device),
            status,
        })
    }

    pub fn send(&mut self, event: Event) -> Vec<Effect> {
        self.orch.handle(self.now, event)
    }

    /// Moves the clock forward and lets the orchestrator notice.
    pub fn pass(&mut self, ms: Millis) -> Vec<Effect> {
        self.now += ms;
        self.send(Event::Tick)
    }

    pub fn submit(&mut self, spec: Spec) -> Vec<Effect> {
        self.send(Event::Submit {
            tasks: vec![spec.0],
        })
    }

    pub fn submit_all(&mut self, specs: Vec<Spec>) -> Vec<Effect> {
        self.send(Event::Submit {
            tasks: specs.into_iter().map(|s| s.0).collect(),
        })
    }

    pub fn seen(&mut self, device: DeviceInfo) -> Vec<Effect> {
        self.send(Event::DeviceSeen { device })
    }

    pub fn gone(&mut self, device: u8) -> Vec<Effect> {
        self.send(Event::DeviceGone {
            device_id: device_id(device),
        })
    }

    pub fn cancel(&mut self, n: u128) -> Vec<Effect> {
        self.send(Event::Cancel {
            task_id: task_id(n),
        })
    }

    pub fn decide(&mut self, n: u128, decision: Decision) -> Vec<Effect> {
        self.send(Event::Decide {
            task_id: task_id(n),
            decision,
        })
    }

    pub fn task(&self, n: u128) -> &Task {
        self.orch
            .task(task_id(n))
            .unwrap_or_else(|| panic!("task {n} does not exist"))
    }

    pub fn has(&self, n: u128) -> bool {
        self.orch.task(task_id(n)).is_some()
    }

    pub fn state(&self, n: u128) -> State {
        self.task(n).state
    }

    pub fn lease(&self, n: u128) -> Lease {
        self.task(n)
            .lease
            .clone()
            .unwrap_or_else(|| panic!("task {n} has no lease"))
    }

    /// The device holding the task's lease claims it.
    pub fn claim(&mut self, n: u128) -> Vec<Effect> {
        let lease = self.lease(n);
        self.claim_under(n, &lease)
    }

    pub fn claim_under(&mut self, n: u128, lease: &Lease) -> Vec<Effect> {
        self.send(Event::Claim {
            device_id: lease.device_id.clone(),
            task_id: task_id(n),
            attempt: lease.attempt,
            lease_id: lease.id,
        })
    }

    pub fn decline(&mut self, n: u128, reason: DeclineReason) -> Vec<Effect> {
        let lease = self.lease(n);
        self.send(Event::Decline {
            device_id: lease.device_id,
            task_id: task_id(n),
            attempt: lease.attempt,
            lease_id: lease.id,
            reason,
        })
    }

    /// A heartbeat from a device, listing every lease it holds that was claimed.
    pub fn heartbeat(&mut self, device: u8) -> Vec<Effect> {
        let id = device_id(device);
        let leases = self
            .orch
            .tasks()
            .filter_map(|t| t.lease.as_ref())
            .filter(|l| l.device_id == id && l.claimed)
            .map(|l| l.id)
            .collect();
        self.send(Event::Heartbeat {
            device_id: id,
            leases,
        })
    }

    pub fn heartbeat_with(&mut self, device: u8, leases: Vec<LeaseId>) -> Vec<Effect> {
        self.send(Event::Heartbeat {
            device_id: device_id(device),
            leases,
        })
    }

    pub fn succeed(&mut self, n: u128) -> Vec<Effect> {
        let lease = self.lease(n);
        self.result_under(n, &lease, Outcome::Succeeded, None)
    }

    pub fn fail(&mut self, n: u128, code: ErrorCode, retryable: bool) -> Vec<Effect> {
        let lease = self.lease(n);
        let error = ProtocolError {
            code,
            message: "the attempt failed".to_string(),
            retryable,
            diagnostics_ref: None,
        };
        self.result_under(n, &lease, Outcome::Failed, Some(error))
    }

    pub fn result_under(
        &mut self,
        n: u128,
        lease: &Lease,
        outcome: Outcome,
        error: Option<ProtocolError>,
    ) -> Vec<Effect> {
        let report = ResultReport {
            task_id: task_id(n),
            attempt: lease.attempt,
            lease_id: lease.id,
            outcome,
            exit_code: Some(if outcome == Outcome::Succeeded { 0 } else { 1 }),
            summary: "done".to_string(),
            artifacts: vec![],
            run_ms: 10,
            error,
        };
        self.send(Event::Result {
            device_id: lease.device_id.clone(),
            report,
        })
    }

    /// Offers the task, has it claimed, and returns the lease it runs under.
    pub fn start(&mut self, n: u128) -> Lease {
        assert_eq!(self.state(n), State::Assigned, "task {n} has no offer out");
        self.claim(n);
        assert_eq!(self.state(n), State::Running);
        self.lease(n)
    }
}

/// The offers among some effects, as (device, task).
pub fn offers(effects: &[Effect]) -> Vec<(DeviceId, TaskId)> {
    effects
        .iter()
        .filter_map(|e| match e {
            Effect::Offer {
                device_id, task_id, ..
            } => Some((device_id.clone(), *task_id)),
            _ => None,
        })
        .collect()
}

/// The state changes of one task among some effects, as (to, cause).
pub fn changes(effects: &[Effect], n: u128) -> Vec<(State, Cause)> {
    effects
        .iter()
        .filter_map(|e| match e {
            Effect::StateChanged {
                task_id, to, cause, ..
            } if *task_id == task_id_of(n) => Some((*to, *cause)),
            _ => None,
        })
        .collect()
}

fn task_id_of(n: u128) -> TaskId {
    task_id(n)
}

pub fn refused(effects: &[Effect]) -> Option<&ProtocolError> {
    effects.iter().find_map(|e| match e {
        Effect::Refused { error } => Some(error),
        _ => None,
    })
}

pub fn dispositions(effects: &[Effect]) -> Vec<Disposition> {
    effects
        .iter()
        .filter_map(|e| match e {
            Effect::ResultRecorded { disposition, .. } => Some(*disposition),
            _ => None,
        })
        .collect()
}

pub fn error_code(task: &Task) -> Option<ErrorCode> {
    task.error.as_ref().map(|e| e.code)
}
