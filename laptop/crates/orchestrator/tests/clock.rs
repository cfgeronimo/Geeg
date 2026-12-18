//! Time and replay: the orchestrator depends only on the events and times it is given.

mod common;

use common::*;
use geeg_orchestrator::*;
use geeg_protocol::types::*;

/// A small story with every kind of timer in it.
fn story() -> Vec<(Millis, Event)> {
    let lease = |sim: &Sim, n: u128| sim.lease(n);
    let mut sim = Sim::with(vec![with_slots(worker(1), 2)]);
    let mut events = vec![(
        T0,
        Event::DeviceSeen {
            device: with_slots(worker(1), 2),
        },
    )];
    let mut record = |sim: &mut Sim, at: Millis, event: Event| {
        sim.now = at;
        sim.send(event.clone());
        events.push((at, event));
    };
    record(
        &mut sim,
        T0 + 10,
        Event::Submit {
            tasks: vec![work(1).deadline_s(600).0],
        },
    );
    record(
        &mut sim,
        T0 + 20,
        Event::Submit {
            tasks: vec![work(2).after(&[1]).0, work(3).not_idempotent().0],
        },
    );
    let l1 = lease(&sim, 1);
    record(
        &mut sim,
        T0 + 500,
        Event::Claim {
            device_id: device_id(1),
            task_id: task_id(1),
            attempt: 1,
            lease_id: l1.id,
        },
    );
    record(
        &mut sim,
        T0 + 9_000,
        Event::Heartbeat {
            device_id: device_id(1),
            leases: vec![l1.id],
        },
    );
    record(&mut sim, T0 + 45_000, Event::Tick);
    record(
        &mut sim,
        T0 + 46_000,
        Event::Heartbeat {
            device_id: device_id(1),
            leases: vec![],
        },
    );
    record(&mut sim, T0 + 60_000, Event::Tick);
    record(&mut sim, T0 + 61_000, Event::Restarted);
    record(
        &mut sim,
        T0 + 61_001,
        Event::DeviceSeen {
            device: with_slots(worker(1), 2),
        },
    );
    events
}

fn replay(events: &[(Millis, Event)]) -> (Orchestrator, Vec<Effect>) {
    let mut orch = Orchestrator::new(Config::default());
    let mut effects = Vec::new();
    for (at, event) in events {
        effects.extend(orch.handle(*at, event.clone()));
    }
    (orch, effects)
}

#[test]
fn the_same_events_give_the_same_state_and_the_same_effects() {
    let events = story();
    let (first, first_effects) = replay(&events);
    let (second, second_effects) = replay(&events);
    assert!(first.tasks().count() == 3);
    assert_eq!(first, second);
    assert_eq!(first_effects, second_effects);
}

#[test]
fn the_state_survives_being_written_and_read_back() {
    let (orch, _) = replay(&story());
    let text = serde_json::to_string(&orch).unwrap();
    let back: Orchestrator = serde_json::from_str(&text).unwrap();
    assert_eq!(orch, back);
}

#[test]
fn events_survive_being_written_and_read_back() {
    for (_, event) in story() {
        let text = serde_json::to_string(&event).unwrap();
        assert_eq!(serde_json::from_str::<Event>(&text).unwrap(), event);
    }
}

#[test]
fn a_tick_before_the_next_wakeup_changes_nothing() {
    let mut sim = Sim::with(vec![worker(1)]);
    sim.submit(work(1).deadline_s(600));
    sim.start(1);
    for _ in 0..50 {
        let Some(wakeup) = sim.orch.next_wakeup() else {
            break;
        };
        assert!(
            wakeup > sim.now,
            "a wakeup in the past: nothing would ever settle"
        );
        let before = sim.orch.clone();
        sim.now = wakeup - 1;
        assert!(
            sim.send(Event::Tick).is_empty(),
            "something happened before the wakeup"
        );
        assert_eq!(sim.orch, before);
        sim.now = wakeup;
        sim.send(Event::Tick);
        assert_ne!(sim.orch, before, "nothing happened at the wakeup");
    }
    assert_eq!(
        sim.orch.next_wakeup(),
        None,
        "fifty wakeups later something is still pending"
    );
    assert_eq!(
        sim.state(1),
        State::Expired,
        "the last timer was the deadline"
    );
}

#[test]
fn an_idle_orchestrator_has_no_wakeup() {
    assert_eq!(Orchestrator::new(Config::default()).next_wakeup(), None);
    let mut sim = Sim::with(vec![worker(1)]);
    sim.gone(1);
    sim.submit(work(1));
    assert_eq!(
        sim.orch.next_wakeup(),
        None,
        "a task that waits for an offline device needs no timer"
    );
}

#[test]
fn restore_gives_back_the_same_tasks() {
    let (orch, _) = replay(&story());
    let restored = Orchestrator::restore(
        Config::default(),
        orch.tasks().cloned().collect(),
        vec![worker(1)],
    );
    let tasks = |o: &Orchestrator| o.tasks().cloned().collect::<Vec<Task>>();
    assert_eq!(tasks(&restored), tasks(&orch));
    let device = restored
        .device(&device_id(1))
        .expect("a paired device is known after a restart");
    assert!(!device.online, "devices connect again by themselves");
}

#[test]
fn a_restored_orchestrator_numbers_new_tasks_after_the_old_ones() {
    let (orch, _) = replay(&story());
    let mut restored = Orchestrator::restore(
        Config::default(),
        orch.tasks().cloned().collect(),
        vec![worker(1)],
    );
    restored.handle(
        T0 + 100_000,
        Event::Submit {
            tasks: vec![work(50).0],
        },
    );
    let newest = restored.task(task_id(50)).unwrap().seq;
    assert!(orch.tasks().all(|t| t.seq < newest));
}

#[test]
fn a_restored_task_waits_for_its_paired_device_to_connect() {
    let mut sim = Sim::with(vec![worker(1)]);
    sim.gone(1);
    sim.submit(work(1));
    let mut restored = Orchestrator::restore(
        Config::default(),
        sim.orch.tasks().cloned().collect(),
        vec![worker(1)],
    );
    assert_eq!(restored.task(task_id(1)).unwrap().state, State::Queued);
    restored.handle(T0 + 1_000, Event::Restarted);
    assert_eq!(
        restored.task(task_id(1)).unwrap().state,
        State::Queued,
        "its device is paired but not connected yet: it waits"
    );
    restored.handle(T0 + 2_000, Event::DeviceSeen { device: worker(1) });
    assert_eq!(restored.task(task_id(1)).unwrap().state, State::Assigned);
}

/// A task as the first version stored it. If this stops reading, every database made before the
/// change opens as damaged: add a default for the new field, or a migration.
#[test]
fn a_task_stored_by_the_first_version_still_reads() {
    let path = std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("tests/fixtures/task-runtime-v1.json");
    let text = std::fs::read_to_string(path).expect("the fixture exists; make it with: cargo test -p geeg-orchestrator -- --ignored write_the_task_fixture");
    let tasks: Vec<Task> =
        serde_json::from_str(&text).expect("a task stored by the first version reads");
    assert!(tasks.len() >= 3);
    assert!(tasks.iter().any(|task| task.lease.is_some()));
    assert!(tasks.iter().any(|task| task.result.is_some()));
    assert!(
        tasks
            .iter()
            .any(|task| task.state == State::Blocked && task.unsettled_lease.is_some())
    );
}

#[test]
#[ignore = "writes tests/fixtures/task-runtime-v1.json; run once when the stored form is first fixed"]
fn write_the_task_fixture() {
    let mut sim = Sim::with(vec![with_slots(worker(1), 3)]);
    sim.submit(work(1));
    sim.start(1);
    sim.succeed(1);
    sim.submit(work(2).deadline_s(600).priority(2));
    sim.start(2);
    sim.submit(work(3).not_idempotent());
    sim.start(3);
    sim.now += 20_000;
    sim.heartbeat_with(1, vec![sim.lease(2).id]);
    sim.pass(15_000);
    let mut tasks: Vec<&Task> = sim.orch.tasks().collect();
    tasks.sort_by_key(|task| task.seq);
    let path = std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("tests/fixtures/task-runtime-v1.json");
    std::fs::create_dir_all(path.parent().unwrap()).unwrap();
    std::fs::write(path, serde_json::to_string_pretty(&tasks).unwrap() + "\n").unwrap();
}
