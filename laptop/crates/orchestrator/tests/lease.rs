//! Leases: issue, renew by heartbeat, run out, stale results and claims, and restart
//! (`docs/TEST_PLAN.md`, section 5, Gate 2, "Lease").

mod common;

use common::*;
use geeg_orchestrator::*;
use geeg_protocol::types::*;

fn running() -> (Sim, Lease) {
    let mut sim = Sim::with(vec![worker(1)]);
    sim.submit(work(1));
    let lease = sim.start(1);
    (sim, lease)
}

#[test]
fn an_offer_carries_a_lease_of_the_default_length() {
    let mut sim = Sim::with(vec![worker(1)]);
    let effects = sim.submit(work(1));
    let lease = sim.lease(1);
    assert!(effects.contains(&Effect::Offer {
        device_id: device_id(1),
        task_id: task_id(1),
        attempt: 1,
        lease_id: lease.id,
        lease_ms: 30_000
    }));
    assert_eq!(
        lease.expires_at,
        T0 + 30_000 + 2_000,
        "the lease plus the laptop's extra wait"
    );
    assert!(!lease.claimed);
}

#[test]
fn a_task_can_ask_for_a_longer_lease() {
    let mut sim = Sim::with(vec![worker(1)]);
    let effects = sim.submit(work(1).lease_ms(120_000));
    assert!(effects.iter().any(|e| matches!(
        e,
        Effect::Offer {
            lease_ms: 120_000,
            ..
        }
    )));
    assert_eq!(sim.lease(1).expires_at, T0 + 122_000);
}

#[test]
fn a_claim_starts_the_task() {
    let mut sim = Sim::with(vec![worker(1)]);
    sim.submit(work(1));
    let effects = sim.claim(1);
    assert_eq!(changes(&effects, 1), [(State::Running, Cause::Claimed)]);
    assert_eq!(sim.task(1).tries, 1);
    assert!(sim.lease(1).claimed);
}

#[test]
fn a_heartbeat_renews_a_lease() {
    let (mut sim, lease) = running();
    sim.now += 10_000;
    let effects = sim.heartbeat(1);
    assert!(effects.contains(&Effect::HeartbeatAck {
        device_id: device_id(1),
        renewed: vec![lease.id],
        abandon: vec![]
    }));
    assert_eq!(sim.lease(1).expires_at, T0 + 10_000 + 32_000);
}

#[test]
fn a_lease_runs_out_after_its_length_plus_the_laptops_extra_wait() {
    let (mut sim, _) = running();
    sim.pass(31_999);
    assert_eq!(
        sim.state(1),
        State::Running,
        "one millisecond before the end"
    );
    let effects = sim.pass(1);
    assert_eq!(
        changes(&effects, 1).first(),
        Some(&(State::Queued, Cause::LeaseExpired))
    );
    assert_eq!(error_code(sim.task(1)), Some(ErrorCode::LeaseExpired));
}

#[test]
fn a_renewed_lease_runs_out_later() {
    let (mut sim, _) = running();
    sim.now += 20_000;
    sim.heartbeat(1);
    sim.pass(31_999);
    assert_eq!(sim.state(1), State::Running);
    sim.pass(1);
    assert_ne!(sim.state(1), State::Running);
}

#[test]
fn a_task_whose_device_keeps_sending_heartbeats_keeps_running() {
    let (mut sim, _) = running();
    for _ in 0..60 {
        sim.now += 10_000;
        sim.heartbeat(1);
    }
    assert_eq!(sim.state(1), State::Running, "ten minutes on");
}

#[test]
fn an_offer_nobody_claims_returns_to_the_queue() {
    let mut sim = Sim::with(vec![worker(1), worker(2)]);
    sim.submit(work(1));
    sim.now += 20_000;
    sim.heartbeat(2);
    let effects = sim.pass(12_000);
    assert_eq!(
        changes(&effects, 1).first(),
        Some(&(State::Queued, Cause::OfferUnclaimed))
    );
    assert_eq!(sim.task(1).tries, 0, "an offer nobody claimed is not a try");
    assert_eq!(
        offers(&effects),
        [(device_id(2), task_id(1))],
        "it goes to the other device"
    );
}

#[test]
fn the_task_succeeds_on_a_result_under_its_current_lease() {
    let (mut sim, lease) = running();
    let effects = sim.succeed(1);
    assert_eq!(changes(&effects, 1), [(State::Succeeded, Cause::Result)]);
    assert_eq!(dispositions(&effects), [Disposition::Settled]);
    assert_eq!(
        sim.task(1).result.as_ref().map(|r| r.report.lease_id),
        Some(lease.id)
    );
    assert!(sim.task(1).lease.is_none());
}

#[test]
fn a_result_under_an_old_lease_is_recorded_and_dropped() {
    let (mut sim, old) = running();
    sim.pass(32_000);
    sim.now += 5_000;
    sim.heartbeat(1);
    let new = sim.start(1);
    assert_ne!(old.id, new.id);
    let effects = sim.result_under(1, &old, Outcome::Succeeded, None);
    assert_eq!(dispositions(&effects), [Disposition::Dropped]);
    assert_eq!(
        sim.state(1),
        State::Running,
        "the task goes on under its new lease"
    );
    assert_eq!(sim.lease(1).id, new.id);
}

#[test]
fn a_second_result_for_a_finished_task_is_dropped() {
    let (mut sim, lease) = running();
    sim.succeed(1);
    let effects = sim.result_under(
        1,
        &lease,
        Outcome::Failed,
        Some(ProtocolError::new(ErrorCode::Internal, "late")),
    );
    assert_eq!(dispositions(&effects), [Disposition::Dropped]);
    assert_eq!(sim.state(1), State::Succeeded);
}

#[test]
fn a_result_from_another_device_than_the_lease_holder_is_dropped() {
    let (mut sim, mut lease) = running();
    lease.device_id = device_id(9);
    let effects = sim.result_under(1, &lease, Outcome::Succeeded, None);
    assert_eq!(dispositions(&effects), [Disposition::Dropped]);
    assert_eq!(sim.state(1), State::Running);
}

#[test]
fn a_heartbeat_with_an_old_lease_is_told_to_abandon_it() {
    let (mut sim, old) = running();
    sim.pass(32_000);
    let effects = sim.heartbeat_with(1, vec![old.id]);
    assert!(effects.contains(&Effect::HeartbeatAck {
        device_id: device_id(1),
        renewed: vec![],
        abandon: vec![old.id]
    }));
}

#[test]
fn a_claim_under_an_old_lease_is_refused() {
    let mut sim = Sim::with(vec![worker(1), worker(2)]);
    sim.submit(work(1));
    let old = sim.lease(1);
    sim.now += 20_000;
    sim.heartbeat(2);
    sim.pass(12_000);
    let effects = sim.claim_under(1, &old);
    assert!(effects.contains(&Effect::ClaimRefused {
        device_id: device_id(1),
        task_id: task_id(1),
        lease_id: old.id
    }));
    assert_eq!(
        sim.state(1),
        State::Assigned,
        "still offered to the second device, not started"
    );
}

#[test]
fn a_repeated_claim_changes_nothing() {
    let (mut sim, lease) = running();
    let before = sim.orch.clone();
    let effects = sim.claim_under(1, &lease);
    assert!(effects.is_empty(), "{effects:?}");
    assert_eq!(sim.orch, before);
}

#[test]
fn a_device_that_misses_three_heartbeats_is_offline() {
    let mut sim = Sim::with(vec![worker(1)]);
    assert!(sim.pass(29_999).is_empty());
    let effects = sim.pass(1);
    assert_eq!(
        effects,
        [Effect::DeviceChanged {
            device_id: device_id(1),
            online: false
        }]
    );
    assert!(!sim.orch.device(&device_id(1)).unwrap().online);
}

#[test]
fn a_heartbeat_brings_a_device_back_online() {
    let mut sim = Sim::with(vec![worker(1)]);
    sim.pass(30_000);
    let effects = sim.heartbeat(1);
    assert!(effects.contains(&Effect::DeviceChanged {
        device_id: device_id(1),
        online: true
    }));
}

#[test]
fn after_a_restart_each_live_lease_gets_one_fresh_term() {
    let (mut sim, _) = running();
    sim.now += 100_000;
    let effects = sim.send(Event::Restarted);
    assert_eq!(
        sim.state(1),
        State::Running,
        "the laptop's own downtime is not charged to the worker"
    );
    assert_eq!(sim.lease(1).expires_at, sim.now + 32_000);
    assert!(changes(&effects, 1).is_empty());
    sim.pass(32_000);
    assert_ne!(sim.state(1), State::Running, "one term, not more");
}

#[test]
fn a_restart_forgets_every_connection() {
    let mut sim = Sim::with(vec![worker(1), worker(2)]);
    sim.now += 5_000;
    sim.heartbeat(1);
    sim.now += 60_000;
    sim.send(Event::Restarted);
    for device in sim.orch.devices() {
        assert!(
            !device.online,
            "a device is online before it connected again"
        );
        assert_eq!(
            device.last_heartbeat_at, 0,
            "what was heard before the restart is not kept"
        );
    }
    assert_eq!(sim.orch.next_wakeup(), None);
}

#[test]
fn a_lease_and_a_deadline_too_long_to_count_do_not_break_the_clock() {
    let mut sim = Sim::with(vec![worker(1)]);
    sim.submit(work(1).lease_ms(u64::MAX).deadline_s(u64::MAX));
    assert_eq!(sim.state(1), State::Assigned);
    assert_eq!(sim.lease(1).expires_at, Millis::MAX);
    sim.claim(1);
    assert!(sim.orch.next_wakeup().is_some_and(|at| at > sim.now));
    sim.pass(1_000);
    assert_eq!(sim.state(1), State::Running);
    sim.send(Event::Restarted);
    assert_eq!(sim.lease(1).expires_at, Millis::MAX);
}

#[test]
fn a_wait_between_tries_too_long_to_count_is_the_longest_wait() {
    let mut sim = Sim::with(vec![worker(1)]);
    let mut spec = work(1);
    spec.0.retry = Some(RetrySpec {
        max_tries: Some(3),
        wait_s: Some(u64::MAX),
    });
    sim.submit(spec);
    sim.start(1);
    sim.fail(1, ErrorCode::Internal, true);
    assert_eq!(sim.task(1).not_before, sim.now + 300_000);
}
