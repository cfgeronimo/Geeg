//! A device's own policy and the laptop's power policy (`docs/ARCHITECTURE.md`, section 7):
//! battery, heat, allowed hours, free slots and free storage as the device reports them, and the
//! waves in which real phones start work. A device that may run a task but cannot right now
//! makes the task wait; it never fails it.

mod common;

use common::*;
use geeg_orchestrator::*;
use geeg_protocol::types::*;

fn status(battery_pct: Option<u8>, charging: Option<bool>) -> DeviceStatus {
    DeviceStatus {
        battery_pct,
        charging,
        ..DeviceStatus::default()
    }
}

fn hours(start: &str, end: &str) -> Hours {
    Hours::parse(start, end).expect("well-formed hours")
}

/// Devices in these tests send no heartbeats and claim nothing, so they are given an hour before
/// they count as silent, and offers an hour before they run out.
fn patient() -> Config {
    Config {
        heartbeat_ms: 60 * 60 * 1_000,
        lease_ms: 60 * 60 * 1_000,
        ..Config::default()
    }
}

fn power() -> Config {
    Config {
        power: Some(PowerPolicy::default()),
        ..patient()
    }
}

#[test]
fn a_device_below_its_battery_floor_gets_no_work_until_it_charges_or_fills() {
    let mut device = worker(1);
    device.policy.battery_min_pct = Some(30);
    let mut sim = Sim::with(vec![device]);
    sim.status(1, status(Some(20), Some(false)));
    let effects = sim.submit(work(1));
    assert!(offers(&effects).is_empty());
    assert_eq!(sim.state(1), State::Queued, "it waits; it does not fail");

    let effects = sim.status(1, status(Some(20), Some(true)));
    assert_eq!(
        offers(&effects),
        [(device_id(1), task_id(1))],
        "a phone on its charger may work"
    );
}

#[test]
fn a_battery_that_fills_again_lets_the_task_go() {
    let mut device = worker(1);
    device.policy.battery_min_pct = Some(30);
    let mut sim = Sim::with(vec![device]);
    sim.status(1, status(Some(10), None));
    sim.submit(work(1));
    assert_eq!(sim.state(1), State::Queued);
    let effects = sim.status(1, status(Some(31), None));
    assert_eq!(offers(&effects), [(device_id(1), task_id(1))]);
}

#[test]
fn work_that_needs_shizuku_waits_while_the_phone_says_shizuku_stopped() {
    // Found by the tester (s13): the manifest says Shizuku is installed; the heartbeat says
    // whether it runs. Routing used only the first.
    let mut sim = Sim::with(vec![
        with_capability(worker(1), "shizuku", 1.0),
        with_capability(worker(2), "shizuku", 1.0),
    ]);
    let stopped = DeviceStatus {
        shizuku_running: Some(false),
        ..DeviceStatus::default()
    };
    sim.status(1, stopped.clone());
    sim.status(2, stopped);
    let effects = sim.submit(work(1).needs("shizuku", None));
    assert!(
        offers(&effects).is_empty(),
        "no phone with Shizuku stopped is offered it"
    );
    assert_eq!(sim.state(1), State::Queued, "it waits; it does not fail");
    let effects = sim.status(
        2,
        DeviceStatus {
            shizuku_running: Some(true),
            ..DeviceStatus::default()
        },
    );
    assert_eq!(offers(&effects), [(device_id(2), task_id(1))]);
}

#[test]
fn a_hot_device_gets_no_work_until_it_cools() {
    let mut device = worker(1);
    device.policy.thermal_max = Some(2);
    let mut sim = Sim::with(vec![device]);
    sim.status(
        1,
        DeviceStatus {
            thermal_level: Some(3),
            ..DeviceStatus::default()
        },
    );
    assert!(offers(&sim.submit(work(1))).is_empty());
    assert_eq!(sim.state(1), State::Queued);
    let effects = sim.status(
        1,
        DeviceStatus {
            thermal_level: Some(2),
            ..DeviceStatus::default()
        },
    );
    assert_eq!(offers(&effects), [(device_id(1), task_id(1))]);
}

#[test]
fn a_device_outside_its_hours_gets_no_work_and_the_task_goes_when_they_begin() {
    // The tests start at 08:00 UTC.
    let mut device = worker(1);
    device.policy.hours = Some(hours("09:00", "17:00"));
    let mut sim = Sim::with_config(patient(), vec![device]);
    assert!(offers(&sim.submit(work(1))).is_empty());
    assert_eq!(sim.state(1), State::Queued);
    let opens = T0 + 60 * 60 * 1_000;
    assert_eq!(
        sim.orch.next_wakeup(),
        Some(opens),
        "the laptop looks again when the hours begin"
    );
    assert!(offers(&sim.pass(60 * 60 * 1_000 - 1)).is_empty());
    assert_eq!(offers(&sim.pass(1)), [(device_id(1), task_id(1))]);
}

#[test]
fn hours_that_wrap_past_midnight_hold_on_both_sides_of_it() {
    let night = hours("22:00", "09:00");
    // 08:00 is inside, 09:00 is outside, 23:30 is inside.
    assert!(night.contains(8 * 60));
    assert!(!night.contains(9 * 60));
    assert!(night.contains(23 * 60 + 30));
    assert!(!night.contains(12 * 60));
    // The same start and end mean the whole day.
    assert!(hours("06:00", "06:00").contains(3 * 60));
    assert!(Hours::parse("25:00", "06:00").is_none());
    assert!(Hours::parse("6", "07:00").is_none());
}

#[test]
fn a_device_that_reports_no_free_slot_gets_no_offer() {
    let mut sim = Sim::with(vec![with_slots(worker(1), 2)]);
    sim.status(
        1,
        DeviceStatus {
            free_slots: Some(0),
            ..DeviceStatus::default()
        },
    );
    assert!(offers(&sim.submit(work(1))).is_empty());
    let effects = sim.status(
        1,
        DeviceStatus {
            free_slots: Some(1),
            ..DeviceStatus::default()
        },
    );
    assert_eq!(offers(&effects), [(device_id(1), task_id(1))]);
}

#[test]
fn too_little_free_storage_now_makes_the_task_wait_not_fail() {
    let device = with_capability(worker(1), "storage_total_mb", 4_000.0);
    let mut sim = Sim::with(vec![device]);
    sim.status(
        1,
        DeviceStatus {
            storage_free_mb: Some(100),
            ..DeviceStatus::default()
        },
    );
    let effects = sim.submit(work(1).needs("storage_free_mb", Some(500.0)));
    assert!(offers(&effects).is_empty());
    assert_eq!(sim.state(1), State::Queued, "the space may come free");
    let effects = sim.status(
        1,
        DeviceStatus {
            storage_free_mb: Some(640),
            ..DeviceStatus::default()
        },
    );
    assert_eq!(offers(&effects), [(device_id(1), task_id(1))]);
}

#[test]
fn a_device_whose_whole_storage_is_too_small_can_never_run_the_task() {
    let device = with_capability(worker(1), "storage_total_mb", 200.0);
    let mut sim = Sim::with(vec![device]);
    sim.submit(work(1).needs("storage_free_mb", Some(500.0)));
    assert_eq!(sim.state(1), State::Failed);
    assert_eq!(error_code(sim.task(1)), Some(ErrorCode::NoCapableDevice));
}

#[test]
fn free_storage_that_is_not_known_yet_makes_the_task_wait_for_the_first_heartbeat() {
    let device = with_capability(worker(1), "storage_total_mb", 4_000.0);
    let mut sim = Sim::with(vec![device]);
    assert!(offers(&sim.submit(work(1).needs("storage_free_mb", Some(500.0)))).is_empty());
    assert_eq!(sim.state(1), State::Queued);
    let effects = sim.status(
        1,
        DeviceStatus {
            storage_free_mb: Some(1_000),
            ..DeviceStatus::default()
        },
    );
    assert_eq!(offers(&effects), [(device_id(1), task_id(1))]);
}

#[test]
fn without_the_power_policy_every_idle_phone_starts_at_once() {
    let mut sim = Sim::with((1..=5).map(worker).collect());
    let effects = sim.submit_all((1..=5).map(work).collect());
    assert_eq!(offers(&effects).len(), 5);
}

#[test]
fn real_phones_start_work_three_at_a_time_twenty_seconds_apart() {
    let mut sim = Sim::with_config(power(), (1..=7).map(worker).collect());
    let effects = sim.submit_all((1..=7).map(work).collect());
    assert_eq!(offers(&effects).len(), 3, "the first wave");
    assert_eq!(sim.orch.next_wakeup(), Some(T0 + 20_000));
    assert!(offers(&sim.pass(19_999)).is_empty());
    assert_eq!(offers(&sim.pass(1)).len(), 3, "the second wave");
    assert_eq!(offers(&sim.pass(20_000)).len(), 1, "the third");
}

#[test]
fn a_listed_group_has_one_member_in_a_wave() {
    let grouped = |n: u8| {
        let mut device = worker(n);
        device.policy.group = Some("hub-a".to_string());
        device
    };
    let mut sim = Sim::with_config(power(), vec![grouped(1), grouped(2), worker(3)]);
    let effects = sim.submit_all((1..=3).map(work).collect());
    let mut started: Vec<DeviceId> = offers(&effects).into_iter().map(|(d, _)| d).collect();
    started.sort();
    assert_eq!(started, [device_id(1), device_id(3)]);
    assert_eq!(offers(&sim.pass(20_000)), [(device_id(2), task_id(3))]);
}

#[test]
fn a_phone_that_is_already_working_does_not_count_as_a_start() {
    let mut sim = Sim::with_config(
        power(),
        vec![with_slots(worker(1), 2), worker(2), worker(3), worker(4)],
    );
    let effects = sim.submit_all((1..=3).map(work).collect());
    assert_eq!(offers(&effects).len(), 3, "phones 1 to 3 start");
    // The wave is full, but phone 1 is awake already: a second task for it is no start.
    let effects = sim.submit(work(4));
    assert_eq!(offers(&effects), [(device_id(1), task_id(4))]);
}

#[test]
fn the_power_policy_keeps_real_phones_above_forty_percent_unless_they_charge() {
    let mut sim = Sim::with_config(power(), vec![worker(1)]);
    sim.status(1, status(Some(39), Some(false)));
    assert!(offers(&sim.submit(work(1))).is_empty());
    assert_eq!(
        offers(&sim.status(1, status(Some(39), Some(true)))),
        [(device_id(1), task_id(1))]
    );
}

#[test]
fn the_power_policy_does_not_hold_back_the_laptop_itself() {
    let mut sim = Sim::with_config(
        power(),
        (1..=5).map(|n| with_tier(worker(n), Tier::Local)).collect(),
    );
    assert_eq!(
        offers(&sim.submit_all((1..=5).map(work).collect())).len(),
        5
    );
}

#[test]
fn a_status_that_did_not_change_changes_nothing() {
    let mut sim = Sim::with(vec![worker(1)]);
    sim.status(1, status(Some(80), None));
    let before = sim.orch.clone();
    let effects = sim.status(1, status(Some(80), None));
    assert!(effects.is_empty());
    assert_eq!(sim.orch, before);
}

#[test]
fn a_status_from_a_device_the_laptop_does_not_know_is_ignored() {
    let mut sim = Sim::new();
    let effects = sim.status(9, status(Some(80), None));
    assert!(effects.is_empty());
    assert!(sim.orch.device(&device_id(9)).is_none());
}

#[test]
fn a_device_and_an_event_stored_before_gate_4_still_read() {
    // The form a device took in the stored events of Gate 3: no policy, no status.
    let device: DeviceInfo = serde_json::from_value(serde_json::json!({
        "id": "00000000000000000000000000000001",
        "tier": "worker",
        "capabilities": { "shell": 1.0 },
        "slots": 1
    }))
    .unwrap();
    assert_eq!(device.policy, DevicePolicy::default());
    let event: Event = serde_json::from_value(serde_json::json!({
        "event": "device_seen",
        "device": {
            "id": "00000000000000000000000000000001",
            "tier": "worker",
            "capabilities": { "shell": 1.0 },
            "slots": 1
        }
    }))
    .unwrap();
    assert!(matches!(event, Event::DeviceSeen { .. }));
    let config: Config = serde_json::from_value(serde_json::json!({
        "lease_ms": 30000, "heartbeat_ms": 10000, "lease_grace_ms": 2000,
        "missed_heartbeats": 3, "max_tries": 3, "retry_wait_ms": 5000,
        "retry_wait_max_ms": 300000
    }))
    .unwrap();
    assert_eq!(config.power, None);
}

#[test]
fn a_phone_that_started_in_this_wave_and_finished_may_take_more_in_it() {
    let mut sim = Sim::with_config(power(), (1..=4).map(worker).collect());
    let effects = sim.submit_all((1..=3).map(work).collect());
    assert_eq!(offers(&effects).len(), 3);
    sim.start(1);
    let effects = sim.succeed(1);
    assert!(offers(&effects).is_empty());
    // The wave is full, and phone 4 waits for the next one. Phone 1 started in this wave and
    // is still awake: a new task for it is not a fourth start.
    let effects = sim.submit(work(4));
    assert_eq!(offers(&effects), [(device_id(1), task_id(4))]);
}
