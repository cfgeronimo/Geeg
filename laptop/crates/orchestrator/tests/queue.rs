//! The queue: order, dependencies, refusal of bad graphs, cancel and deadlines
//! (`docs/TEST_PLAN.md`, section 5, Gate 2, "Queue").

mod common;

use common::*;
use geeg_orchestrator::*;
use geeg_protocol::types::*;

/// One device that is known but not connected, so tasks wait in the queue.
fn sim_with_an_offline_device() -> Sim {
    let mut sim = Sim::with(vec![worker(1)]);
    sim.gone(1);
    sim
}

#[test]
fn a_task_with_no_dependencies_is_queued_and_offered_at_once() {
    let mut sim = Sim::with(vec![worker(1)]);
    let effects = sim.submit(work(1));
    assert!(effects.contains(&Effect::Accepted {
        task_id: task_id(1),
        idempotency_key: "key-1".to_string(),
        duplicate: false
    }));
    assert_eq!(
        changes(&effects, 1),
        [
            (State::Created, Cause::Submitted),
            (State::Queued, Cause::DependenciesMet),
            (State::Assigned, Cause::Offered)
        ]
    );
    assert_eq!(offers(&effects), [(device_id(1), task_id(1))]);
    assert_eq!(sim.state(1), State::Assigned);
}

#[test]
fn the_queue_runs_the_higher_priority_first() {
    let mut sim = sim_with_an_offline_device();
    sim.submit(work(1).priority(0));
    sim.submit(work(2).priority(5));
    sim.submit(work(3).priority(1));
    let mut order = Vec::new();
    let mut effects = sim.seen(worker(1));
    for _ in 0..3 {
        let (_, task) = offers(&effects)[0].clone();
        order.push(task);
        let n = [1u128, 2, 3]
            .into_iter()
            .find(|n| task_id(*n) == task)
            .unwrap();
        sim.claim(n);
        effects = sim.succeed(n);
    }
    assert_eq!(order, [task_id(2), task_id(3), task_id(1)]);
}

#[test]
fn tasks_of_one_priority_run_oldest_first() {
    let mut sim = sim_with_an_offline_device();
    for n in [3u128, 1, 2] {
        sim.submit(work(n));
    }
    let mut order = Vec::new();
    let mut effects = sim.seen(worker(1));
    for _ in 0..3 {
        let (_, task) = offers(&effects)[0].clone();
        order.push(task);
        let n = [1u128, 2, 3]
            .into_iter()
            .find(|n| task_id(*n) == task)
            .unwrap();
        sim.claim(n);
        effects = sim.succeed(n);
    }
    assert_eq!(
        order,
        [task_id(3), task_id(1), task_id(2)],
        "the order they were submitted in"
    );
}

#[test]
fn a_task_waits_in_created_until_what_it_depends_on_has_succeeded() {
    let mut sim = Sim::with(vec![with_slots(worker(1), 2)]);
    sim.submit(work(1));
    sim.submit(work(2).after(&[1]));
    assert_eq!(sim.state(2), State::Created);
    sim.claim(1);
    assert_eq!(
        sim.state(2),
        State::Created,
        "the dependency is running, not finished"
    );
    let effects = sim.succeed(1);
    assert_eq!(
        changes(&effects, 2),
        [
            (State::Queued, Cause::DependenciesMet),
            (State::Assigned, Cause::Offered)
        ]
    );
}

#[test]
fn a_task_waits_for_every_one_of_its_dependencies() {
    let mut sim = Sim::with(vec![with_slots(worker(1), 3)]);
    sim.submit(work(1));
    sim.submit(work(2));
    sim.submit(work(3).after(&[1, 2]));
    sim.claim(1);
    sim.succeed(1);
    assert_eq!(sim.state(3), State::Created);
    sim.claim(2);
    sim.succeed(2);
    assert_eq!(sim.state(3), State::Assigned);
}

#[test]
fn a_failed_dependency_fails_the_task() {
    let mut sim = Sim::with(vec![worker(1)]);
    sim.submit(work(1));
    sim.submit(work(2).after(&[1]));
    sim.claim(1);
    let effects = sim.fail(1, ErrorCode::Internal, false);
    assert_eq!(
        changes(&effects, 2),
        [(State::Failed, Cause::DependencyFailed)]
    );
    assert_eq!(error_code(sim.task(2)), Some(ErrorCode::DependencyFailed));
}

#[test]
fn a_canceled_dependency_fails_the_task() {
    let mut sim = Sim::with(vec![worker(1)]);
    sim.submit(work(1));
    sim.submit(work(2).after(&[1]));
    sim.cancel(1);
    assert_eq!(sim.state(2), State::Failed);
    assert_eq!(error_code(sim.task(2)), Some(ErrorCode::DependencyFailed));
}

#[test]
fn a_failure_passes_down_a_chain_of_dependencies() {
    let mut sim = Sim::with(vec![worker(1)]);
    sim.submit(work(1));
    sim.submit(work(2).after(&[1]));
    sim.submit(work(3).after(&[2]));
    sim.claim(1);
    sim.fail(1, ErrorCode::Internal, false);
    assert_eq!((sim.state(2), sim.state(3)), (State::Failed, State::Failed));
}

#[test]
fn a_graph_with_a_cycle_is_refused() {
    let mut sim = Sim::with(vec![worker(1)]);
    let effects = sim.submit_all(vec![
        work(1).after(&[2]),
        work(2).after(&[3]),
        work(3).after(&[1]),
    ]);
    assert_eq!(
        refused(&effects).map(|e| e.code),
        Some(ErrorCode::BadMessage)
    );
    assert!(!sim.has(1) && !sim.has(2) && !sim.has(3));
}

#[test]
fn a_task_that_depends_on_itself_is_refused() {
    let mut sim = Sim::with(vec![worker(1)]);
    let effects = sim.submit(work(1).after(&[1]));
    assert!(refused(&effects).is_some());
    assert!(!sim.has(1));
}

#[test]
fn a_dependency_on_a_task_that_does_not_exist_is_refused() {
    let mut sim = Sim::with(vec![worker(1)]);
    let effects = sim.submit(work(1).after(&[99]));
    assert_eq!(
        refused(&effects).map(|e| e.code),
        Some(ErrorCode::BadMessage)
    );
    assert!(!sim.has(1));
}

#[test]
fn a_refused_graph_adds_none_of_its_tasks() {
    let mut sim = Sim::with(vec![worker(1)]);
    let effects = sim.submit_all(vec![work(1), work(2).after(&[99])]);
    assert!(refused(&effects).is_some());
    assert!(!sim.has(1), "the good task of a refused graph was added");
    assert_eq!(
        effects.len(),
        1,
        "a refusal is the only effect: {effects:?}"
    );
}

#[test]
fn a_graph_may_depend_on_tasks_inside_it_in_any_order() {
    let mut sim = Sim::with(vec![worker(1)]);
    let effects = sim.submit_all(vec![work(2).after(&[1]), work(1)]);
    assert!(refused(&effects).is_none());
    assert_eq!(
        (sim.state(1), sim.state(2)),
        (State::Assigned, State::Created)
    );
}

#[test]
fn a_task_id_that_is_already_used_is_refused() {
    let mut sim = Sim::with(vec![worker(1)]);
    sim.submit(work(1));
    let effects = sim.submit(work(1).key("another key"));
    assert_eq!(
        refused(&effects).map(|e| e.code),
        Some(ErrorCode::BadMessage)
    );
}

#[test]
fn cancel_takes_a_queued_task_out() {
    let mut sim = sim_with_an_offline_device();
    sim.submit(work(1));
    assert_eq!(sim.state(1), State::Queued);
    let effects = sim.cancel(1);
    assert_eq!(changes(&effects, 1), [(State::Canceled, Cause::Canceled)]);
    assert!(
        offers(&sim.seen(worker(1))).is_empty(),
        "a canceled task was offered"
    );
}

#[test]
fn cancel_of_a_running_task_tells_the_device() {
    let mut sim = Sim::with(vec![worker(1)]);
    sim.submit(work(1));
    sim.start(1);
    let effects = sim.cancel(1);
    assert!(effects.contains(&Effect::CancelSent {
        device_id: device_id(1),
        task_id: task_id(1)
    }));
    assert_eq!(sim.state(1), State::Canceled);
    assert!(sim.task(1).lease.is_none());
}

#[test]
fn cancel_of_a_parent_cancels_its_children() {
    let mut sim = sim_with_an_offline_device();
    sim.submit(work(1));
    sim.submit(work(2).child_of(1));
    sim.submit(work(3).child_of(2));
    let effects = sim.cancel(1);
    assert_eq!(
        changes(&effects, 2),
        [(State::Canceled, Cause::ParentEnded)]
    );
    assert_eq!(sim.state(3), State::Canceled);
}

#[test]
fn canceling_a_finished_task_is_refused_and_changes_nothing() {
    let mut sim = Sim::with(vec![worker(1)]);
    sim.submit(work(1));
    sim.start(1);
    sim.succeed(1);
    let effects = sim.cancel(1);
    assert!(refused(&effects).is_some());
    assert_eq!(sim.state(1), State::Succeeded);
}

#[test]
fn canceling_a_task_that_does_not_exist_is_refused() {
    let mut sim = Sim::new();
    assert!(refused(&sim.cancel(7)).is_some());
}

#[test]
fn a_task_past_its_deadline_expires() {
    let mut sim = sim_with_an_offline_device();
    sim.submit(work(1).deadline_s(60));
    sim.pass(59_999);
    assert_eq!(sim.state(1), State::Queued);
    let effects = sim.pass(1);
    assert_eq!(
        changes(&effects, 1),
        [(State::Expired, Cause::DeadlinePassed)]
    );
    assert_eq!(error_code(sim.task(1)), Some(ErrorCode::DeadlineExceeded));
}

#[test]
fn a_running_task_past_its_deadline_expires_and_the_device_is_told() {
    let mut sim = Sim::with(vec![worker(1)]);
    sim.submit(work(1).deadline_s(20));
    sim.start(1);
    let effects = sim.pass(20_000);
    assert_eq!(sim.state(1), State::Expired);
    assert!(effects.contains(&Effect::CancelSent {
        device_id: device_id(1),
        task_id: task_id(1)
    }));
}

#[test]
fn a_task_no_paired_device_can_run_fails_at_once() {
    let mut sim = Sim::new();
    let effects = sim.submit(work(1));
    assert_eq!(
        changes(&effects, 1).last(),
        Some(&(State::Failed, Cause::NoCapableDevice))
    );
    assert_eq!(error_code(sim.task(1)), Some(ErrorCode::NoCapableDevice));
}

#[test]
fn a_task_waits_when_its_only_capable_device_is_offline() {
    let mut sim = sim_with_an_offline_device();
    sim.submit(work(1));
    sim.pass(3_600_000);
    assert_eq!(sim.state(1), State::Queued, "an hour later it still waits");
    assert_eq!(offers(&sim.seen(worker(1))), [(device_id(1), task_id(1))]);
}
