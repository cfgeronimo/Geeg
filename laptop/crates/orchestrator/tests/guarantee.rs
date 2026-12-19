//! The three-part guarantee, under seeded random events (`docs/ARCHITECTURE.md`, section 8):
//!
//! 1. at most one attempt of a task holds a live lease at any time;
//! 2. at most one result ever settles a task;
//! 3. a task marked not idempotent is never started a second time without the owner.
//!
//! The events are drawn from a small generator with a fixed seed, so a failure names the seed and
//! the step and can be run again. Devices here misbehave on purpose: they claim old leases, answer
//! twice, go silent and come back. An observer that knows nothing of the orchestrator's insides
//! watches the events and the effects and checks the guarantee from the devices' side.

mod common;

use std::collections::{BTreeMap, BTreeSet};

use common::*;
use geeg_orchestrator::*;
use geeg_protocol::types::*;

/// SplitMix64: small, fixed, and good enough to shuffle events.
struct Rng(u64);

impl Rng {
    fn next(&mut self) -> u64 {
        self.0 = self.0.wrapping_add(0x9E37_79B9_7F4A_7C15);
        let mut z = self.0;
        z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
        z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
        z ^ (z >> 31)
    }
    fn below(&mut self, n: u64) -> u64 {
        self.next() % n
    }
    fn chance(&mut self, percent: u64) -> bool {
        self.below(100) < percent
    }
}

/// What a device believes about a lease it was offered. It counts the lease from the laptop's
/// last acknowledgement, and it is done with the lease when its count runs out, when the laptop
/// tells it to stop, or when it has answered.
#[derive(Clone, Debug)]
struct Belief {
    device: DeviceId,
    task: TaskId,
    attempt: u32,
    lease_ms: Millis,
    valid_until: Millis,
    over: bool,
}

/// Every transition `docs/ARCHITECTURE.md`, section 6, allows.
fn allowed(from: Option<State>, to: State) -> bool {
    use State::*;
    match from {
        None => to == Created,
        Some(Created) => matches!(to, Queued | Failed | Canceled | Expired),
        Some(Queued) => matches!(to, Assigned | Failed | Canceled | Expired),
        Some(Assigned) => matches!(to, Running | Queued | Blocked | Canceled | Expired),
        Some(Running) => matches!(
            to,
            NeedsApproval | Blocked | Queued | Succeeded | Failed | Canceled | Expired
        ),
        Some(NeedsApproval) => {
            matches!(to, Running | Blocked | Queued | Failed | Canceled | Expired)
        }
        Some(Blocked) => matches!(to, Queued | Succeeded | Failed | Canceled | Expired),
        Some(Succeeded | Failed | Canceled | Expired) => false,
    }
}

#[derive(Default)]
struct Observer {
    beliefs: BTreeMap<LeaseId, Belief>,
    states: BTreeMap<TaskId, State>,
    settled: BTreeSet<TaskId>,
    /// For a task marked not idempotent: an offer went out that no device declined.
    may_have_started: BTreeSet<TaskId>,
    /// "Run again" decisions the orchestrator accepted and that no offer has used yet.
    owner_allows: BTreeMap<TaskId, u32>,
    offers: u64,
    settlements: u64,
    blocked_seen: u64,
}

impl Observer {
    fn observe(
        &mut self,
        context: &str,
        now: Millis,
        orch: &Orchestrator,
        event: &Event,
        effects: &[Effect],
    ) {
        let was_refused = effects.iter().any(|e| matches!(e, Effect::Refused { .. }));
        match event {
            Event::Decline {
                task_id,
                lease_id,
                device_id,
                ..
            } => {
                if let Some(belief) = self.beliefs.get_mut(lease_id)
                    && belief.device == *device_id
                {
                    // Only a decline of the offer that is out says the task never started.
                    let newest = self
                        .beliefs
                        .values()
                        .filter(|b| b.task == *task_id)
                        .map(|b| b.attempt)
                        .max();
                    let belief = self.beliefs.get_mut(lease_id).unwrap();
                    if !belief.over
                        && Some(belief.attempt) == newest
                        && self.states.get(task_id) == Some(&State::Assigned)
                    {
                        self.may_have_started.remove(task_id);
                    }
                    belief.over = true;
                }
            }
            Event::Result { report, device_id } => {
                if let Some(belief) = self.beliefs.get_mut(&report.lease_id)
                    && belief.device == *device_id
                {
                    belief.over = true;
                }
            }
            Event::Decide {
                task_id,
                decision: Decision::RunAgain,
            } if !was_refused => {
                *self.owner_allows.entry(*task_id).or_default() += 1;
            }
            _ => {}
        }

        for effect in effects {
            match effect {
                Effect::StateChanged {
                    task_id, from, to, ..
                } => {
                    assert_eq!(
                        *from,
                        self.states.get(task_id).copied(),
                        "{context}: a change from a state the task was not in: {effect:?}"
                    );
                    assert!(
                        allowed(*from, *to),
                        "{context}: a transition the architecture does not allow: {effect:?}"
                    );
                    self.states.insert(*task_id, *to);
                    if *to == State::Blocked {
                        self.blocked_seen += 1;
                    }
                }
                Effect::Offer {
                    device_id,
                    task_id,
                    attempt,
                    lease_id,
                    lease_ms,
                } => {
                    self.offers += 1;
                    for (other, belief) in &self.beliefs {
                        let live =
                            belief.task == *task_id && !belief.over && belief.valid_until > now;
                        assert!(
                            !live,
                            "{context}: two live leases for one task: {other} is still held while {lease_id} is offered"
                        );
                    }
                    let task = orch.task(*task_id).expect("an offered task exists");
                    if !task.envelope.idempotent && self.may_have_started.contains(task_id) {
                        let allowance = self.owner_allows.entry(*task_id).or_default();
                        assert!(
                            *allowance > 0,
                            "{context}: a task marked not idempotent was started again without the owner"
                        );
                        *allowance -= 1;
                    }
                    self.may_have_started.insert(*task_id);
                    let device = orch
                        .device(device_id)
                        .expect("an offer goes to a known device");
                    assert!(
                        device.online,
                        "{context}: an offer to a device that is offline"
                    );
                    assert_ne!(
                        device.info.tier,
                        Tier::Untrusted,
                        "{context}: an offer to an untrusted device"
                    );
                    if device.info.tier == Tier::Worker {
                        assert_eq!(
                            task.envelope.sensitivity,
                            Sensitivity::Work,
                            "{context}: a personal task offered to a worker"
                        );
                    }
                    let belief = Belief {
                        device: device_id.clone(),
                        task: *task_id,
                        attempt: *attempt,
                        lease_ms: *lease_ms,
                        valid_until: now + lease_ms,
                        over: false,
                    };
                    assert!(
                        self.beliefs.insert(*lease_id, belief).is_none(),
                        "{context}: a lease id was used twice"
                    );
                }
                Effect::HeartbeatAck {
                    device_id,
                    renewed,
                    abandon,
                } => {
                    for lease in renewed {
                        let belief = self
                            .beliefs
                            .get_mut(lease)
                            .expect("a renewed lease was offered once");
                        assert_eq!(
                            belief.device, *device_id,
                            "{context}: a lease renewed for a device that does not hold it"
                        );
                        // A device that asks to renew still holds the lease, whatever it sent before.
                        belief.over = false;
                        belief.valid_until = now + belief.lease_ms;
                    }
                    // Being told to abandon, a cancel and a refused claim are messages that may
                    // never arrive. The device is done only when it says so or its count runs out.
                    let _ = abandon;
                }
                Effect::ResultRecorded {
                    task_id,
                    disposition: Disposition::Settled,
                    ..
                } => {
                    self.settlements += 1;
                    assert!(
                        self.settled.insert(*task_id),
                        "{context}: a second result settled one task"
                    );
                }
                _ => {}
            }
        }

        // The orchestrator's own view must agree with what its effects said.
        let mut held: BTreeMap<DeviceId, u32> = BTreeMap::new();
        for task in orch.tasks() {
            let id = task.envelope.task_id;
            assert_eq!(
                Some(&task.state),
                self.states.get(&id),
                "{context}: task {id} changed state without saying so"
            );
            let leased = matches!(
                task.state,
                State::Assigned | State::Running | State::NeedsApproval
            );
            assert_eq!(
                task.lease.is_some(),
                leased,
                "{context}: task {id} is {} and its lease is {:?}",
                task.state,
                task.lease
            );
            if let Some(lease) = &task.lease {
                *held.entry(lease.device_id.clone()).or_default() += 1;
            }
        }
        for (device, count) in held {
            if let Some(known) = orch.device(&device) {
                assert!(
                    count <= known.info.slots,
                    "{context}: device {device} holds {count} tasks in {} slots",
                    known.info.slots
                );
            }
        }
    }
}

/// Four devices, three of them with a policy of their own, so that routing has to wait for a
/// battery, a cooler phone, the next wave or the hours to begin.
fn devices() -> Vec<DeviceInfo> {
    let mut first = worker(1);
    first.policy.battery_min_pct = Some(30);
    let mut second = with_slots(worker(2), 2);
    second.policy.thermal_max = Some(3);
    second.policy.group = Some("shelf".to_string());
    second.policy.hours = Hours::parse("06:00", "23:00");
    let mut third = with_capability(worker(3), "termux", 1.0);
    third.policy.group = Some("shelf".to_string());
    vec![first, second, third, with_tier(worker(4), Tier::Personal)]
}

/// One random task. Later tasks may depend on earlier ones.
fn random_task(rng: &mut Rng, n: u128) -> Spec {
    let mut spec = work(n).priority(rng.below(5) as i32 - 2);
    if rng.chance(35) {
        spec = spec.not_idempotent();
    }
    if n > 1 && rng.chance(25) {
        spec = spec.after(&[1 + rng.below(n as u64 - 1) as u128]);
    }
    if rng.chance(15) {
        spec = spec.deadline_s(30 + rng.below(600));
    }
    if rng.chance(20) {
        spec = spec.tries(1 + rng.below(4) as u32);
    }
    if rng.chance(15) {
        spec = spec.needs("termux", None);
    }
    if rng.chance(10) {
        spec = spec.personal();
    }
    if rng.chance(40) {
        spec = spec.on_denial(OnDenial::RouteElsewhere);
    }
    spec
}

/// Runs one seeded story and returns the final state and what the observer counted.
fn run(seed: u64, steps: usize) -> (Orchestrator, Observer) {
    let mut rng = Rng(seed);
    // Odd seeds run under the power policy for real phones.
    let config = Config {
        power: (seed % 2 == 1).then(PowerPolicy::default),
        ..Config::default()
    };
    let mut orch = Orchestrator::new(config);
    let mut observer = Observer::default();
    let mut now = T0;
    let mut next_task: u128 = 1;
    // Every lease any device was ever offered, so devices can also use old ones.
    let mut seen_leases: Vec<(DeviceId, TaskId, u32, LeaseId)> = Vec::new();
    let all_devices = devices();

    let step = |orch: &mut Orchestrator,
                observer: &mut Observer,
                now: Millis,
                event: Event,
                i: usize,
                seen: &mut Vec<(DeviceId, TaskId, u32, LeaseId)>| {
        let context = format!("seed {seed}, step {i}, {event:?}");
        let effects = orch.handle(now, event.clone());
        for effect in &effects {
            if let Effect::Offer {
                device_id,
                task_id,
                attempt,
                lease_id,
                ..
            } = effect
            {
                seen.push((device_id.clone(), *task_id, *attempt, *lease_id));
            }
        }
        observer.observe(&context, now, orch, &event, &effects);
    };

    for device in &all_devices {
        step(
            &mut orch,
            &mut observer,
            now,
            Event::DeviceSeen {
                device: device.clone(),
            },
            0,
            &mut seen_leases,
        );
    }

    for i in 1..=steps {
        let any_lease = if seen_leases.is_empty() {
            None
        } else {
            Some(seen_leases[rng.below(seen_leases.len() as u64) as usize].clone())
        };
        // Devices mostly act on recent leases, sometimes on old ones.
        let recent_lease = if seen_leases.is_empty() || rng.chance(20) {
            any_lease.clone()
        } else {
            let window = seen_leases.len().min(4);
            Some(seen_leases[seen_leases.len() - 1 - rng.below(window as u64) as usize].clone())
        };
        let some_task = task_id(1 + rng.below(next_task.max(2) as u64 - 1) as u128);
        let some_device = all_devices[rng.below(all_devices.len() as u64) as usize].clone();

        let event = match rng.below(100) {
            0..=11 => {
                let spec = random_task(&mut rng, next_task);
                next_task += 1;
                Event::Submit {
                    tasks: vec![spec.0],
                }
            }
            12..=31 => {
                now += rng.below(15_000) as Millis;
                Event::Tick
            }
            45..=49 => {
                // What a heartbeat said about power, heat, slots and storage.
                now += rng.below(3_000) as Millis;
                Event::DeviceStatus {
                    device_id: some_device.id.clone(),
                    status: DeviceStatus {
                        battery_pct: rng.chance(80).then(|| rng.below(101) as u8),
                        charging: rng.chance(70).then(|| rng.chance(50)),
                        thermal_level: rng.chance(60).then(|| rng.below(6) as u32),
                        storage_free_mb: rng.chance(50).then(|| rng.below(10_000)),
                        free_slots: rng.chance(60).then(|| rng.below(3) as u32),
                        shizuku_running: rng.chance(30).then(|| rng.chance(50)),
                    },
                }
            }
            32..=44 => {
                // A heartbeat that lists some of the leases this device was ever offered.
                let leases = seen_leases
                    .iter()
                    .filter(|l| l.0 == some_device.id && rng.chance(70))
                    .map(|l| l.3)
                    .collect();
                now += rng.below(3_000) as Millis;
                Event::Heartbeat {
                    device_id: some_device.id.clone(),
                    leases,
                }
            }
            50..=64 => match recent_lease {
                Some((device, task, attempt, lease)) => Event::Claim {
                    device_id: device,
                    task_id: task,
                    attempt,
                    lease_id: lease,
                },
                None => Event::Tick,
            },
            65..=68 => match recent_lease {
                Some((device, task, attempt, lease)) => Event::Decline {
                    device_id: device,
                    task_id: task,
                    attempt,
                    lease_id: lease,
                    reason: DeclineReason::Busy,
                },
                None => Event::Tick,
            },
            69..=83 => match recent_lease {
                Some((device, task, attempt, lease)) => {
                    let failed = rng.chance(45);
                    let error = failed.then(|| ProtocolError {
                        code: ErrorCode::Internal,
                        message: "it failed".to_string(),
                        retryable: rng.chance(60),
                        diagnostics_ref: None,
                    });
                    // Now and then the wrong device answers.
                    let device = if rng.chance(4) {
                        some_device.id.clone()
                    } else {
                        device
                    };
                    Event::Result {
                        device_id: device,
                        report: ResultReport {
                            task_id: task,
                            attempt,
                            lease_id: lease,
                            outcome: if failed {
                                Outcome::Failed
                            } else {
                                Outcome::Succeeded
                            },
                            exit_code: None,
                            summary: String::new(),
                            artifacts: vec![],
                            run_ms: 1,
                            error,
                        },
                    }
                }
                None => Event::Tick,
            },
            84..=86 => Event::Cancel { task_id: some_task },
            87..=90 => {
                let decision = [
                    Decision::RunAgain,
                    Decision::AcceptLateResult,
                    Decision::Cancel,
                ][rng.below(3) as usize];
                Event::Decide {
                    task_id: some_task,
                    decision,
                }
            }
            91..=92 => Event::DeviceGone {
                device_id: some_device.id.clone(),
            },
            93..=95 => Event::DeviceSeen {
                device: some_device.clone(),
            },
            96 => {
                now += rng.below(120_000) as Millis;
                Event::Restarted
            }
            // Approvals go to tasks that can take them, or they would almost never happen.
            97 | 98 => {
                let mut in_state = |wanted: State| -> Option<TaskId> {
                    let found: Vec<TaskId> = observer
                        .states
                        .iter()
                        .filter(|(_, state)| **state == wanted)
                        .map(|(id, _)| *id)
                        .collect();
                    (!found.is_empty()).then(|| found[rng.below(found.len() as u64) as usize])
                };
                if let Some(task_id) = in_state(State::NeedsApproval) {
                    let outcome = [
                        ApprovalOutcome::Approved,
                        ApprovalOutcome::Denied,
                        ApprovalOutcome::Expired,
                    ][rng.below(3) as usize];
                    Event::ApprovalResolved { task_id, outcome }
                } else if let Some(task_id) = in_state(State::Running) {
                    Event::ApprovalNeeded { task_id }
                } else {
                    Event::ApprovalNeeded { task_id: some_task }
                }
            }
            _ => Event::DeviceRemoved {
                device_id: some_device.id.clone(),
            },
        };
        step(&mut orch, &mut observer, now, event, i, &mut seen_leases);
    }
    (orch, observer)
}

#[test]
fn seeded_random_events_never_break_the_guarantee() {
    let mut offers = 0;
    let mut settlements = 0;
    let mut blocked = 0;
    for seed in 1..=300u64 {
        let (_, observer) = run(seed, 400);
        offers += observer.offers;
        settlements += observer.settlements;
        blocked += observer.blocked_seen;
    }
    // The stories must be busy enough to mean something.
    assert!(offers > 5_000, "only {offers} offers in 300 stories");
    assert!(
        settlements > 1_000,
        "only {settlements} results settled a task"
    );
    assert!(blocked > 100, "only {blocked} tasks were ever blocked");
}

#[test]
fn a_seeded_story_ends_the_same_way_every_time() {
    let (first, _) = run(7, 400);
    let (second, _) = run(7, 400);
    assert_eq!(first, second);
    assert!(first.tasks().count() > 20);
}

#[test]
fn the_observer_catches_a_second_live_lease() {
    // The observer itself is tested: two offers for one task, with nothing in between, must trip it.
    let mut sim = Sim::with(vec![worker(1), worker(2)]);
    let mut observer = Observer::default();
    let event = Event::Submit {
        tasks: vec![work(1).0],
    };
    let effects = sim.send(event.clone());
    observer.observe("setup", sim.now, &sim.orch, &event, &effects);
    let lease = sim.lease(1);
    let forged = Effect::Offer {
        device_id: device_id(2),
        task_id: task_id(1),
        attempt: 2,
        lease_id: LeaseId(uuid::Uuid::from_u128(99)),
        lease_ms: 30_000,
    };
    let caught = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
        observer.observe(
            "forged",
            sim.now + 1_000,
            &sim.orch,
            &Event::Tick,
            std::slice::from_ref(&forged),
        );
    }));
    assert!(
        caught.is_err(),
        "a second offer while {} was live went unnoticed",
        lease.id
    );
}
