//! Routing among devices, with no model: capability, tier, load, then the device id
//! (`docs/ARCHITECTURE.md`, section 7).

mod common;

use common::*;
use geeg_orchestrator::*;
use geeg_protocol::types::*;

#[test]
fn the_device_with_fewer_running_tasks_is_chosen() {
    let mut sim = Sim::with(vec![with_slots(worker(1), 3), with_slots(worker(2), 3)]);
    let mut chosen = Vec::new();
    for n in 1..=3u128 {
        chosen.push(offers(&sim.submit(work(n)))[0].0.clone());
    }
    assert_eq!(chosen, [device_id(1), device_id(2), device_id(1)]);
}

#[test]
fn the_lower_device_id_breaks_a_tie() {
    let mut sim = Sim::with(vec![worker(7), worker(4), worker(9)]);
    assert_eq!(offers(&sim.submit(work(1))), [(device_id(4), task_id(1))]);
}

#[test]
fn a_device_without_a_required_capability_is_not_chosen() {
    let mut sim = Sim::with(vec![worker(1), with_capability(worker(2), "termux", 1.0)]);
    assert_eq!(
        offers(&sim.submit(work(1).needs("termux", None))),
        [(device_id(2), task_id(1))]
    );
}

#[test]
fn a_minimum_is_respected() {
    let small = with_capability(worker(1), "storage_free_mb", 100.0);
    let large = with_capability(worker(2), "storage_free_mb", 900.0);
    let mut sim = Sim::with(vec![small, large]);
    assert_eq!(
        offers(&sim.submit(work(1).needs("storage_free_mb", Some(500.0)))),
        [(device_id(2), task_id(1))]
    );
}

#[test]
fn a_device_with_a_forbidden_capability_is_not_chosen() {
    let mut sim = Sim::with(vec![with_capability(worker(1), "shizuku", 1.0), worker(2)]);
    assert_eq!(
        offers(&sim.submit(work(1).forbids("shizuku"))),
        [(device_id(2), task_id(1))]
    );
}

#[test]
fn a_worker_never_receives_a_personal_task() {
    let mut sim = Sim::with(vec![worker(1)]);
    let effects = sim.submit(work(1).personal());
    assert!(offers(&effects).is_empty());
    assert_eq!(sim.state(1), State::Failed);
    assert_eq!(error_code(sim.task(1)), Some(ErrorCode::NoCapableDevice));
}

#[test]
fn a_personal_task_goes_to_a_device_of_the_personal_tier() {
    let mut sim = Sim::with(vec![worker(1), with_tier(worker(2), Tier::Personal)]);
    assert_eq!(
        offers(&sim.submit(work(1).personal())),
        [(device_id(2), task_id(1))]
    );
}

#[test]
fn an_untrusted_device_gets_no_tasks() {
    let mut sim = Sim::with(vec![with_tier(worker(1), Tier::Untrusted)]);
    let effects = sim.submit(work(1));
    assert!(offers(&effects).is_empty());
    assert_eq!(error_code(sim.task(1)), Some(ErrorCode::NoCapableDevice));
}

#[test]
fn a_device_with_no_free_slot_is_skipped_and_the_task_waits() {
    let mut sim = Sim::with(vec![worker(1)]);
    sim.submit(work(1));
    let effects = sim.submit(work(2));
    assert!(offers(&effects).is_empty());
    assert_eq!(sim.state(2), State::Queued);
    sim.start(1);
    assert_eq!(
        offers(&sim.succeed(1)),
        [(device_id(1), task_id(2))],
        "the slot came free"
    );
}

#[test]
fn a_decline_returns_the_task_to_the_queue_with_that_device_left_out() {
    let mut sim = Sim::with(vec![worker(1), worker(2)]);
    sim.submit(work(1));
    assert_eq!(sim.lease(1).device_id, device_id(1));
    let effects = sim.decline(1, DeclineReason::Battery);
    assert_eq!(
        changes(&effects, 1),
        [
            (State::Queued, Cause::Declined),
            (State::Assigned, Cause::Offered)
        ]
    );
    assert_eq!(offers(&effects), [(device_id(2), task_id(1))]);
    assert_eq!(sim.task(1).tries, 0, "a declined offer is not a try");
}

#[test]
fn when_every_capable_device_has_declined_the_task_is_offered_again_after_a_wait() {
    let mut sim = Sim::with(vec![worker(1)]);
    sim.submit(work(1));
    let effects = sim.decline(1, DeclineReason::Busy);
    assert!(
        offers(&effects).is_empty(),
        "offered straight back to the device that declined"
    );
    assert_eq!(sim.state(1), State::Queued);
    assert!(offers(&sim.pass(4_999)).is_empty());
    assert_eq!(offers(&sim.pass(1)), [(device_id(1), task_id(1))]);
}

#[test]
fn an_agent_task_runs_only_on_the_laptop() {
    let mut sim = Sim::with(vec![with_capability(worker(1), "agent", 1.0)]);
    sim.submit(work(1).agent());
    assert_eq!(
        error_code(sim.task(1)),
        Some(ErrorCode::NoCapableDevice),
        "a worker may not run an agent task"
    );

    let laptop = with_capability(with_tier(worker(2), Tier::Local), "agent", 1.0);
    sim.seen(laptop);
    assert_eq!(
        offers(&sim.submit(work(2).agent())),
        [(device_id(2), task_id(2))]
    );
}

#[test]
fn a_device_that_went_offline_gets_no_new_offers() {
    let mut sim = Sim::with(vec![worker(1), worker(2)]);
    sim.gone(1);
    assert_eq!(offers(&sim.submit(work(1))), [(device_id(2), task_id(1))]);
}

#[test]
fn an_unpaired_device_no_longer_counts_as_capable() {
    let mut sim = Sim::with(vec![worker(1)]);
    sim.send(Event::DeviceRemoved {
        device_id: device_id(1),
    });
    sim.submit(work(1));
    assert_eq!(error_code(sim.task(1)), Some(ErrorCode::NoCapableDevice));
}

#[test]
fn a_device_that_runs_no_tasks_does_not_count_as_capable() {
    // The N30's bridge sends tasks and answers approvals. It takes none.
    let mut sim = Sim::with(vec![with_slots(worker(1), 0)]);
    let effects = sim.submit(work(1));
    assert!(offers(&effects).is_empty());
    assert_eq!(
        error_code(sim.task(1)),
        Some(ErrorCode::NoCapableDevice),
        "a task must not wait for ever for a device that will never take it"
    );

    let mut sim = Sim::with(vec![with_slots(worker(1), 0), worker(2)]);
    assert_eq!(offers(&sim.submit(work(1))), [(device_id(2), task_id(1))]);
}
