//! Retries: counting tries, the wait between them, and errors that cannot be retried
//! (`docs/TEST_PLAN.md`, section 5, Gate 2, "Retry").

mod common;

use common::*;
use geeg_orchestrator::*;
use geeg_protocol::types::*;

/// Runs one attempt that fails with an error that can be retried, and returns the effects.
fn fail_once(sim: &mut Sim) -> Vec<Effect> {
    sim.start(1);
    sim.fail(1, ErrorCode::Internal, true)
}

/// How long the task waits before its next offer, found by moving the clock. The device sends a
/// heartbeat at each step, as a live device does, so it is online when the wait is over.
fn wait_until_offered(sim: &mut Sim) -> Millis {
    let from = sim.now;
    sim.now = sim.task(1).not_before - 1;
    assert!(
        offers(&sim.heartbeat(1)).is_empty(),
        "offered before its wait was over"
    );
    sim.now += 1;
    assert_eq!(
        offers(&sim.heartbeat(1)).len(),
        1,
        "not offered when its wait was over"
    );
    sim.now - from
}

#[test]
fn a_failed_attempt_is_tried_again_after_five_seconds() {
    let mut sim = Sim::with(vec![worker(1)]);
    sim.submit(work(1));
    let effects = fail_once(&mut sim);
    assert_eq!(
        changes(&effects, 1),
        [(State::Queued, Cause::AttemptFailed)]
    );
    assert_eq!(dispositions(&effects), [Disposition::AttemptFailed]);
    assert_eq!(wait_until_offered(&mut sim), 5_000);
}

#[test]
fn the_wait_doubles_with_each_failed_try() {
    let mut sim = Sim::with(vec![worker(1)]);
    sim.submit(work(1).tries(6));
    let mut waits = Vec::new();
    for _ in 0..5 {
        fail_once(&mut sim);
        waits.push(wait_until_offered(&mut sim));
    }
    assert_eq!(waits, [5_000, 10_000, 20_000, 40_000, 80_000]);
}

#[test]
fn the_wait_never_passes_three_hundred_seconds() {
    let mut sim = Sim::with(vec![worker(1)]);
    sim.submit(work(1).tries(12));
    let mut waits = Vec::new();
    for _ in 0..10 {
        fail_once(&mut sim);
        waits.push(wait_until_offered(&mut sim));
    }
    assert_eq!(&waits[5..], [160_000, 300_000, 300_000, 300_000, 300_000]);
}

#[test]
fn tries_are_counted() {
    let mut sim = Sim::with(vec![worker(1)]);
    sim.submit(work(1));
    assert_eq!(sim.task(1).tries, 0);
    fail_once(&mut sim);
    assert_eq!(sim.task(1).tries, 1);
    wait_until_offered(&mut sim);
    fail_once(&mut sim);
    assert_eq!(sim.task(1).tries, 2);
}

#[test]
fn an_error_that_cannot_be_retried_fails_the_task_at_once() {
    let mut sim = Sim::with(vec![worker(1)]);
    sim.submit(work(1));
    sim.start(1);
    let effects = sim.fail(1, ErrorCode::PolicyBlocked, false);
    assert_eq!(
        changes(&effects, 1),
        [(State::Failed, Cause::AttemptFailed)]
    );
    assert_eq!(dispositions(&effects), [Disposition::Settled]);
    assert_eq!(error_code(sim.task(1)), Some(ErrorCode::PolicyBlocked));
    assert_eq!(sim.task(1).tries, 1);
}

#[test]
fn no_tries_left_means_failed() {
    let mut sim = Sim::with(vec![worker(1)]);
    sim.submit(work(1));
    fail_once(&mut sim);
    wait_until_offered(&mut sim);
    fail_once(&mut sim);
    wait_until_offered(&mut sim);
    let effects = fail_once(&mut sim);
    assert_eq!(
        changes(&effects, 1),
        [(State::Failed, Cause::AttemptFailed)]
    );
    assert_eq!(sim.task(1).tries, 3);
    assert!(
        offers(&sim.pass(3_600_000)).is_empty(),
        "a failed task was offered again"
    );
}

#[test]
fn a_task_can_ask_for_more_tries() {
    let mut sim = Sim::with(vec![worker(1)]);
    sim.submit(work(1).tries(5));
    for _ in 0..4 {
        fail_once(&mut sim);
        assert_eq!(sim.state(1), State::Queued);
        wait_until_offered(&mut sim);
    }
    fail_once(&mut sim);
    assert_eq!(sim.state(1), State::Failed);
}

#[test]
fn a_lease_that_runs_out_counts_as_a_try_and_waits_like_one() {
    let mut sim = Sim::with(vec![worker(1)]);
    sim.submit(work(1));
    sim.start(1);
    sim.pass(32_000);
    assert_eq!((sim.state(1), sim.task(1).tries), (State::Queued, 1));
    assert_eq!(wait_until_offered(&mut sim), 5_000);
}

#[test]
fn a_lease_that_runs_out_with_no_tries_left_fails_the_task() {
    let mut sim = Sim::with(vec![worker(1)]);
    sim.submit(work(1).tries(1));
    sim.start(1);
    let effects = sim.pass(32_000);
    assert_eq!(changes(&effects, 1), [(State::Failed, Cause::LeaseExpired)]);
    assert_eq!(error_code(sim.task(1)), Some(ErrorCode::LeaseExpired));
}

#[test]
fn a_task_that_succeeds_on_its_second_try_succeeds() {
    let mut sim = Sim::with(vec![worker(1)]);
    sim.submit(work(1));
    fail_once(&mut sim);
    wait_until_offered(&mut sim);
    sim.start(1);
    sim.succeed(1);
    assert_eq!(sim.state(1), State::Succeeded);
    assert!(
        sim.task(1).error.is_none(),
        "the error of the failed try was kept on a task that succeeded"
    );
}
