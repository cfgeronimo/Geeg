//! Duplicates, and tasks that must not be started twice (`docs/TEST_PLAN.md`, section 5, Gate 2,
//! "Idempotency").

mod common;

use common::*;
use geeg_orchestrator::*;
use geeg_protocol::types::*;

/// A task marked not idempotent, running, whose lease has just run out.
fn blocked() -> (Sim, Lease) {
    let mut sim = Sim::with(vec![worker(1)]);
    sim.submit(work(1).not_idempotent());
    let lease = sim.start(1);
    sim.pass(32_000);
    assert_eq!(sim.state(1), State::Blocked);
    (sim, lease)
}

#[test]
fn the_same_key_twice_gives_one_task() {
    let mut sim = Sim::with(vec![worker(1)]);
    sim.submit(work(1).key("once"));
    let effects = sim.submit(work(2).key("once"));
    assert_eq!(
        effects,
        [Effect::Accepted {
            task_id: task_id(1),
            idempotency_key: "once".to_string(),
            duplicate: true
        }]
    );
    assert!(!sim.has(2));
    assert_eq!(sim.orch.tasks().count(), 1);
}

#[test]
fn the_same_key_from_another_origin_is_another_task() {
    let mut sim = Sim::with(vec![with_slots(worker(1), 4)]);
    sim.submit(work(1).key("k"));
    sim.submit(work(2).key("k").sent_by_n30(5));
    sim.submit(work(3).key("k").sent_by_n30(6));
    let again = sim.submit(work(4).key("k").sent_by_n30(5));
    assert_eq!(sim.orch.tasks().count(), 3);
    assert!(again.contains(&Effect::Accepted {
        task_id: task_id(2),
        idempotency_key: "k".to_string(),
        duplicate: true
    }));
}

#[test]
fn a_repeated_task_inside_a_graph_is_not_added_again() {
    let mut sim = Sim::with(vec![with_slots(worker(1), 4)]);
    sim.submit(work(1).key("root"));
    let effects = sim.submit_all(vec![work(8).key("root"), work(9).after(&[8])]);
    assert!(!sim.has(8));
    assert!(effects.contains(&Effect::Accepted {
        task_id: task_id(1),
        idempotency_key: "root".to_string(),
        duplicate: true
    }));
    assert_eq!(
        sim.task(9).envelope.depends_on,
        [task_id(1)],
        "it waits for the task that was already there"
    );
}

#[test]
fn a_lease_that_runs_out_on_a_task_marked_not_idempotent_gives_blocked() {
    let mut sim = Sim::with(vec![worker(1)]);
    sim.submit(work(1).not_idempotent());
    sim.start(1);
    let effects = sim.pass(32_000);
    assert_eq!(
        changes(&effects, 1),
        [(State::Blocked, Cause::LeaseExpired)]
    );
    assert_eq!(error_code(sim.task(1)), Some(ErrorCode::LeaseExpired));
}

#[test]
fn a_blocked_task_is_not_offered_again() {
    let (mut sim, _) = blocked();
    for _ in 0..40 {
        sim.now += 10_000;
        assert!(offers(&sim.heartbeat(1)).is_empty());
    }
    assert_eq!(sim.state(1), State::Blocked);
    assert_eq!(sim.task(1).tries, 1);
}

#[test]
fn the_owner_can_run_a_blocked_task_again() {
    let (mut sim, old) = blocked();
    sim.heartbeat(1);
    let effects = sim.decide(1, Decision::RunAgain);
    assert_eq!(
        changes(&effects, 1),
        [
            (State::Queued, Cause::OwnerRunAgain),
            (State::Assigned, Cause::Offered)
        ]
    );
    assert_ne!(sim.lease(1).id, old.id);
    sim.start(1);
    sim.succeed(1);
    assert_eq!(sim.state(1), State::Succeeded);
}

#[test]
fn the_owner_can_run_a_blocked_task_again_even_when_its_tries_are_used_up() {
    let mut sim = Sim::with(vec![worker(1)]);
    sim.submit(work(1).not_idempotent().tries(1));
    sim.start(1);
    sim.pass(32_000);
    sim.heartbeat(1);
    sim.decide(1, Decision::RunAgain);
    assert_eq!(sim.state(1), State::Assigned);
}

#[test]
fn a_result_that_comes_late_for_a_blocked_task_is_kept_for_the_owner() {
    let (mut sim, old) = blocked();
    let effects = sim.result_under(1, &old, Outcome::Succeeded, None);
    assert_eq!(dispositions(&effects), [Disposition::KeptForOwner]);
    assert_eq!(
        sim.state(1),
        State::Blocked,
        "only the owner settles a blocked task"
    );
}

#[test]
fn the_owner_can_accept_a_result_that_came_late() {
    let (mut sim, old) = blocked();
    sim.result_under(1, &old, Outcome::Succeeded, None);
    let effects = sim.decide(1, Decision::AcceptLateResult);
    assert_eq!(
        changes(&effects, 1),
        [(State::Succeeded, Cause::OwnerAcceptedLateResult)]
    );
    assert_eq!(
        sim.task(1).result.as_ref().map(|r| r.report.lease_id),
        Some(old.id)
    );
}

#[test]
fn accepting_a_late_result_that_never_came_is_refused() {
    let (mut sim, _) = blocked();
    let effects = sim.decide(1, Decision::AcceptLateResult);
    assert!(refused(&effects).is_some());
    assert_eq!(sim.state(1), State::Blocked);
}

#[test]
fn the_owner_can_cancel_a_blocked_task() {
    let (mut sim, _) = blocked();
    sim.decide(1, Decision::Cancel);
    assert_eq!(sim.state(1), State::Canceled);
}

#[test]
fn a_decision_for_a_task_that_is_not_blocked_is_refused() {
    let mut sim = Sim::with(vec![worker(1)]);
    sim.submit(work(1));
    let effects = sim.decide(1, Decision::RunAgain);
    assert!(refused(&effects).is_some());
    assert_eq!(sim.state(1), State::Assigned);
}

#[test]
fn a_failed_attempt_of_a_task_marked_not_idempotent_waits_for_the_owner() {
    let mut sim = Sim::with(vec![worker(1)]);
    sim.submit(work(1).not_idempotent());
    sim.start(1);
    let effects = sim.fail(1, ErrorCode::Internal, true);
    assert_eq!(
        changes(&effects, 1),
        [(State::Blocked, Cause::AttemptFailed)],
        "a retry would be a second start"
    );
}

#[test]
fn an_unclaimed_offer_of_a_task_marked_not_idempotent_gives_blocked() {
    let mut sim = Sim::with(vec![worker(1), worker(2)]);
    sim.submit(work(1).not_idempotent());
    sim.now += 20_000;
    sim.heartbeat(2);
    let effects = sim.pass(12_000);
    assert_eq!(
        changes(&effects, 1),
        [(State::Blocked, Cause::OfferUnclaimed)],
        "the device may have started it"
    );
    assert!(offers(&effects).is_empty());
}

#[test]
fn a_declined_offer_of_a_task_marked_not_idempotent_is_offered_elsewhere() {
    let mut sim = Sim::with(vec![worker(1), worker(2)]);
    sim.submit(work(1).not_idempotent());
    let effects = sim.decline(1, DeclineReason::Busy);
    assert_eq!(
        offers(&effects),
        [(device_id(2), task_id(1))],
        "a decline means it never started"
    );
}

#[test]
fn a_task_marked_not_idempotent_that_fails_for_good_is_failed_not_blocked() {
    let mut sim = Sim::with(vec![worker(1)]);
    sim.submit(work(1).not_idempotent());
    sim.start(1);
    sim.fail(1, ErrorCode::PolicyBlocked, false);
    assert_eq!(sim.state(1), State::Failed);
}

#[test]
fn running_a_blocked_task_again_waits_for_the_lease_in_doubt_to_run_out() {
    let mut sim = Sim::with(vec![worker(1), worker(2)]);
    sim.submit(work(1).not_idempotent().on_denial(OnDenial::RouteElsewhere));
    let old = sim.start(1);
    sim.send(Event::ApprovalNeeded {
        task_id: task_id(1),
    });
    sim.send(Event::ApprovalResolved {
        task_id: task_id(1),
        outcome: ApprovalOutcome::Denied,
    });
    assert_eq!(sim.state(1), State::Blocked);
    let effects = sim.decide(1, Decision::RunAgain);
    assert!(
        offers(&effects).is_empty(),
        "offered while the first device may still hold its lease"
    );
    sim.now = old.expires_at;
    assert_eq!(offers(&sim.heartbeat(2)).len(), 1);
}
