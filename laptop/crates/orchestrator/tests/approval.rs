//! A running task that waits for the owner's approval (`docs/ARCHITECTURE.md`, section 6).

mod common;

use common::*;
use geeg_orchestrator::*;
use geeg_protocol::types::*;

fn waiting(spec: Spec) -> Sim {
    let mut sim = Sim::with(vec![worker(1), worker(2)]);
    sim.submit(spec);
    sim.start(1);
    let effects = sim.send(Event::ApprovalNeeded {
        task_id: task_id(1),
    });
    assert_eq!(
        changes(&effects, 1),
        [(State::NeedsApproval, Cause::ApprovalNeeded)]
    );
    sim
}

fn resolve(sim: &mut Sim, outcome: ApprovalOutcome) -> Vec<Effect> {
    sim.send(Event::ApprovalResolved {
        task_id: task_id(1),
        outcome,
    })
}

#[test]
fn an_approved_task_goes_on_running_under_the_same_lease() {
    let mut sim = waiting(work(1));
    let lease = sim.lease(1);
    let effects = resolve(&mut sim, ApprovalOutcome::Approved);
    assert_eq!(changes(&effects, 1), [(State::Running, Cause::Approved)]);
    assert_eq!(sim.lease(1).id, lease.id);
}

#[test]
fn a_heartbeat_renews_the_lease_of_a_task_that_waits_for_approval() {
    let mut sim = waiting(work(1));
    sim.now += 25_000;
    sim.heartbeat(1);
    sim.pass(10_000);
    assert_eq!(sim.state(1), State::NeedsApproval);
}

#[test]
fn a_denied_approval_fails_the_task_and_tells_the_device() {
    let mut sim = waiting(work(1));
    let effects = resolve(&mut sim, ApprovalOutcome::Denied);
    assert_eq!(
        changes(&effects, 1),
        [(State::Failed, Cause::ApprovalDenied)]
    );
    assert_eq!(error_code(sim.task(1)), Some(ErrorCode::ApprovalDenied));
    assert!(effects.contains(&Effect::CancelSent {
        device_id: device_id(1),
        task_id: task_id(1)
    }));
}

#[test]
fn an_approval_that_expires_counts_as_denied() {
    let mut sim = waiting(work(1));
    let effects = resolve(&mut sim, ApprovalOutcome::Expired);
    assert_eq!(
        changes(&effects, 1),
        [(State::Failed, Cause::ApprovalExpired)]
    );
    assert_eq!(error_code(sim.task(1)), Some(ErrorCode::ApprovalExpired));
}

#[test]
fn a_denied_approval_routes_the_task_elsewhere_only_when_the_old_lease_has_run_out() {
    let mut sim = waiting(work(1).on_denial(OnDenial::RouteElsewhere));
    let old = sim.lease(1);
    let effects = resolve(&mut sim, ApprovalOutcome::Denied);
    assert_eq!(
        changes(&effects, 1),
        [(State::Queued, Cause::ApprovalDenied)]
    );
    assert!(
        offers(&effects).is_empty(),
        "offered while the first device may still hold its lease"
    );
    sim.now = old.expires_at - 1;
    assert!(offers(&sim.heartbeat(2)).is_empty());
    sim.now = old.expires_at;
    assert_eq!(
        offers(&sim.heartbeat(2)),
        [(device_id(2), task_id(1))],
        "the device it was denied on is left out"
    );
}

#[test]
fn an_approval_for_a_task_that_is_not_running_is_refused() {
    let mut sim = Sim::with(vec![worker(1)]);
    sim.submit(work(1));
    assert!(
        refused(&sim.send(Event::ApprovalNeeded {
            task_id: task_id(1)
        }))
        .is_some()
    );
    assert!(refused(&resolve(&mut sim, ApprovalOutcome::Approved)).is_some());
}
