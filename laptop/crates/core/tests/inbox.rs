//! Tasks the N30 sends, what the laptop sends back, and what happens while the phone is away
//! (`docs/TEST_PLAN.md`, section 5, Gate 3: "Offline queue"; `docs/PROTOCOL.md`, sections 7
//! and 9).

mod common;

use common::{Bench, Phone, error_code, frame, frame_re, frame_with_id, kinds, one, submission};
use geeg_core::Push;
use geeg_protocol::messages::{Frame, Kind, SyncSnapshot, TaskAccepted, TaskStateBody, WireTier};
use geeg_protocol::types::{ErrorCode, Origin, State, TaskId};
use serde_json::json;
use uuid::Uuid;

/// A key-shaped string that is no key, put together here so that no file holds it whole.
fn fake_key() -> String {
    format!(
        "sk-{}-{}",
        "ant", "api03-FAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKE0000"
    )
}

/// A bench with a fake device to run tasks, and a bridge that is paired and signed in.
fn bench_with_bridge() -> (Bench, Phone) {
    let mut bench = Bench::new();
    let mut phone = Phone::bridge(0x11);
    bench.pair(&mut phone, WireTier::Personal);
    bench.sign_in(&mut phone);
    (bench, phone)
}

fn accepted(reply: &geeg_core::Reply) -> TaskAccepted {
    one(reply, Kind::TaskAccepted).body_as().unwrap()
}

fn states(frames: &[Frame]) -> Vec<TaskStateBody> {
    frames
        .iter()
        .filter(|frame| frame.kind() == Some(Kind::TaskState))
        .map(|frame| frame.body_as().unwrap())
        .collect()
}

/// Runs for some seconds with the phone connected, acknowledging what it is sent.
fn run_and_collect(bench: &mut Bench, phone: &mut Phone, seconds: u32) -> Vec<TaskStateBody> {
    let mut seen = states(&bench.deliver_and_ack(phone));
    for second in 0..seconds {
        if second % 5 == 0 {
            bench.heartbeat(phone);
        }
        bench.run(1);
        seen.extend(states(&bench.deliver_and_ack(phone)));
    }
    seen
}

// ---- submitting ----

#[test]
fn a_task_from_the_n30_is_accepted_runs_and_its_states_come_back() {
    let (mut bench, mut phone) = bench_with_bridge();
    let (msg_id, text) = frame("task.submit", submission("n30-1", "say hello fake:run=2s"));
    let reply = bench.send_text(&phone, &text);
    assert_eq!(kinds(&reply), ["task.accepted", "ack"]);
    let first = accepted(&reply);
    assert!(!first.duplicate);
    assert_eq!(first.idempotency_key, "n30-1");
    assert_eq!(one(&reply, Kind::TaskAccepted).re, Some(msg_id));
    assert_eq!(one(&reply, Kind::Ack).re, Some(msg_id));

    let view = bench.task(first.task_id);
    assert_eq!(view.origin, Origin::N30);
    assert_eq!(view.origin_device_id.as_ref(), Some(&phone.id));
    assert_eq!(view.goal, "say hello fake:run=2s");

    assert!(
        bench
            .pushes_for(phone.link)
            .iter()
            .any(|push| matches!(push, Push::Outbox)),
        "the connection is told that something waits for it"
    );
    let seen = run_and_collect(&mut bench, &mut phone, 8);
    assert!(seen.iter().all(|state| state.task_id == first.task_id));
    let order: Vec<State> = seen.iter().map(|state| state.state).collect();
    assert_eq!(order.last(), Some(&State::Succeeded), "{order:?}");
    assert!(order.contains(&State::Running), "{order:?}");
    assert!(
        order.windows(2).all(|pair| pair[0] != pair[1]),
        "no state is sent twice: {order:?}"
    );
    let last = seen.last().unwrap();
    assert_eq!(last.attempt, Some(1));
    assert_eq!(last.error, None);
    assert!(
        last.summary
            .as_deref()
            .is_some_and(|s| s.contains("fake device")),
        "the result's summary comes with the last state: {last:?}"
    );
    assert_eq!(bench.state(first.task_id), State::Succeeded);
}

#[test]
fn the_same_key_again_gives_the_same_task() {
    let (mut bench, phone) = bench_with_bridge();
    let first = accepted(&bench.submit(&phone, "n30-1", "say hello"));
    let again = bench.submit(&phone, "n30-1", "say hello");
    assert_eq!(kinds(&again), ["task.accepted", "ack"]);
    let second = accepted(&again);
    assert_eq!(second.task_id, first.task_id);
    assert!(second.duplicate);
    assert_eq!(bench.engine.tasks().len(), 1);
}

#[test]
fn a_repeated_delivery_gives_one_task() {
    let (mut bench, phone) = bench_with_bridge();
    let id = Uuid::new_v4();
    let text = frame_with_id(id, "task.submit", submission("n30-1", "say hello"));
    let first = accepted(&bench.send_text(&phone, &text));
    for _ in 0..3 {
        let reply = bench.send_text(&phone, &text);
        assert_eq!(kinds(&reply), ["task.accepted", "ack"]);
        let repeat = accepted(&reply);
        assert_eq!(repeat.task_id, first.task_id);
        assert!(repeat.duplicate);
    }
    assert_eq!(bench.engine.tasks().len(), 1);
    assert!(
        bench
            .engine
            .database()
            .message_seen(phone.id.as_str(), &id.to_string())
            .unwrap()
    );
    let creations = bench
        .audit()
        .into_iter()
        .filter(|row| row.action == "task.create")
        .count();
    assert_eq!(
        creations, 1,
        "a repeat of a stored message is not acted on again"
    );
}

#[test]
fn the_same_key_from_another_phone_is_another_task() {
    let (mut bench, phone) = bench_with_bridge();
    let mut other = Phone::bridge(0x22);
    other.name = "Tablet".to_string();
    bench.pair(&mut other, WireTier::Personal);
    bench.sign_in(&mut other);
    let a = accepted(&bench.submit(&phone, "same-key", "from the phone"));
    let b = accepted(&bench.submit(&other, "same-key", "from the tablet"));
    assert_ne!(a.task_id, b.task_id);
    assert!(!b.duplicate);
    assert_eq!(
        bench.task(b.task_id).origin_device_id,
        Some(other.id.clone())
    );
}

#[test]
fn a_worker_cannot_submit_a_task() {
    let mut bench = Bench::new();
    let mut worker = Phone::worker(0x44);
    bench.pair(&mut worker, WireTier::Worker);
    bench.sign_in(&mut worker);
    let (id, text) = frame("task.submit", submission("w-1", "let me in"));
    let reply = bench.send_text(&worker, &text);
    assert_eq!(kinds(&reply), ["error"]);
    assert_eq!(error_code(&reply), "policy_blocked");
    assert_eq!(one(&reply, Kind::Error).re, Some(id));
    assert_eq!(one(&reply, Kind::Error).body["retryable"], false);
    assert!(bench.engine.tasks().is_empty());
    let refused = bench
        .audit()
        .into_iter()
        .find(|row| row.action == "request.refused")
        .expect("the refusal is audited");
    assert_eq!(refused.actor, format!("device:{}", worker.id));
}

#[test]
fn a_submission_the_laptop_cannot_accept_is_answered_with_the_reason() {
    let (mut bench, phone) = bench_with_bridge();
    let mut body = submission("n30-1", "after a task nobody knows");
    body["depends_on"] = json!([Uuid::new_v4()]);
    let reply = bench.send(&phone, "task.submit", body);
    assert_eq!(kinds(&reply), ["error"]);
    assert_eq!(error_code(&reply), "bad_message");
    assert_eq!(one(&reply, Kind::Error).body["retryable"], false);
    assert!(bench.engine.tasks().is_empty());
}

#[test]
fn a_key_in_a_submitted_goal_is_removed_and_a_secret_as_the_key_is_refused() {
    let (mut bench, phone) = bench_with_bridge();
    let goal = format!("call the service with {} please", fake_key());
    let task = accepted(&bench.submit(&phone, "n30-1", &goal));
    assert_eq!(
        bench.task(task.task_id).goal,
        "call the service with [redacted] please"
    );

    let reply = bench.submit(&phone, &fake_key(), "fine");
    assert_eq!(error_code(&reply), "bad_message");
    assert!(!one(&reply, Kind::Error).to_text().contains("FAKEFAKE"));
    assert_eq!(bench.engine.tasks().len(), 1);
    assert!(!bench.everything_written().contains("FAKEFAKE"));
}

#[test]
fn work_from_the_n30_goes_to_a_worker_phone_and_the_bridge_takes_none() {
    let mut bench = Bench::bare();
    let mut bridge = Phone::bridge(0x11);
    let mut worker = Phone::worker(0x44);
    bench.pair(&mut bridge, WireTier::Personal);
    bench.pair(&mut worker, WireTier::Worker);
    bench.sign_in(&mut bridge);
    bench.sign_in(&mut worker);
    bench.pushes_for(worker.link);
    bench.pushes_for(bridge.link);

    // Work that a worker phone can run, going by its manifest and its tier.
    let mut body = submission("n30-1", "report the kernel version");
    body["sensitivity"] = json!("work");
    let task = accepted(&bench.send(&bridge, "task.submit", body));
    let offered: Vec<_> = bench
        .pushes_for(worker.link)
        .into_iter()
        .filter(|push| matches!(push, Push::Frame(frame) if frame.kind() == Some(Kind::TaskOffer)))
        .collect();
    assert_eq!(offered.len(), 1, "the worker is offered the task");
    assert_eq!(bench.state(task.task_id), State::Assigned);
    assert!(
        !bench.pushes_for(bridge.link).iter().any(
            |push| matches!(push, Push::Frame(frame) if frame.kind() == Some(Kind::TaskOffer))
        ),
        "the bridge takes no offers"
    );
    let slots: Vec<u32> = bench
        .engine
        .orchestrator()
        .devices()
        .map(|device| device.info.slots)
        .collect();
    assert!(slots.contains(&0) && slots.contains(&2), "{slots:?}");
}

#[test]
fn a_failed_task_reports_its_error_to_the_phone() {
    let (mut bench, mut phone) = bench_with_bridge();
    let task = accepted(&bench.submit(&phone, "n30-1", "break fake:fail fake:run=1s"));
    let seen = run_and_collect(&mut bench, &mut phone, 6);
    let last = seen.last().unwrap();
    assert_eq!(last.task_id, task.task_id);
    assert_eq!(last.state, State::Failed);
    assert_eq!(last.error.as_ref().unwrap().code, ErrorCode::Internal);
    assert_eq!(last.summary, None);
}

// ---- the outbox ----

#[test]
fn states_that_change_while_the_phone_is_away_arrive_once_when_it_is_back() {
    let (mut bench, mut phone) = bench_with_bridge();
    let task = accepted(&bench.submit(&phone, "n30-1", "say hello fake:run=3s"));
    bench.deliver_and_ack(&mut phone);
    bench.disconnect(&phone);

    bench.run(12);
    assert_eq!(bench.state(task.task_id), State::Succeeded);

    bench.sign_in(&mut phone);
    let frames = bench.deliver(&mut phone);
    let waiting = states(&frames);
    assert_eq!(
        waiting.len(),
        1,
        "only the newest state of a task waits: {waiting:?}"
    );
    assert_eq!(waiting[0].state, State::Succeeded);
    assert!(
        frames[0].age_ms.is_some_and(|age| age > 0),
        "the message says how long it waited: {:?}",
        frames[0].age_ms
    );
    assert_eq!(frames[0].sent_at, Some(bench.now));

    let text = frame_re("ack", frames[0].msg_id, json!({}));
    bench.send_text(&phone, &text);
    assert!(bench.deliver(&mut phone).is_empty());
    bench.disconnect(&phone);
    bench.sign_in(&mut phone);
    assert!(
        bench.deliver(&mut phone).is_empty(),
        "an acknowledged message is not sent again"
    );
}

#[test]
fn a_state_that_was_not_acknowledged_is_sent_again_on_the_next_connection() {
    let (mut bench, mut phone) = bench_with_bridge();
    bench.submit(&phone, "n30-1", "wait fake:run=300s");
    bench.run_with(&phone, 2);
    let first = bench.deliver(&mut phone);
    assert_eq!(first.len(), 1);
    assert!(
        bench.deliver(&mut phone).is_empty(),
        "not twice on one connection"
    );

    bench.disconnect(&phone);
    bench.sign_in(&mut phone);
    let again = bench.deliver(&mut phone);
    assert_eq!(again.len(), 1);
    assert_eq!(
        again[0].msg_id, first[0].msg_id,
        "the same message, repeated"
    );
    assert_eq!(again[0].body, first[0].body);
}

#[test]
fn one_phone_cannot_acknowledge_another_phones_message() {
    let (mut bench, mut phone) = bench_with_bridge();
    let mut other = Phone::bridge(0x22);
    bench.pair(&mut other, WireTier::Personal);
    bench.sign_in(&mut other);
    bench.submit(&phone, "n30-1", "wait fake:run=300s");
    bench.run(1);
    let mine = bench.deliver(&mut phone);
    assert_eq!(mine.len(), 1);
    assert!(
        bench.deliver(&mut other).is_empty(),
        "it is not the other phone's task"
    );

    let text = frame_re("ack", mine[0].msg_id, json!({}));
    bench.send_text(&other, &text);
    bench.disconnect(&phone);
    bench.sign_in(&mut phone);
    assert_eq!(bench.deliver(&mut phone).len(), 1, "it still waits");
}

#[test]
fn nothing_waits_for_a_phone_that_was_unpaired() {
    let (mut bench, mut phone) = bench_with_bridge();
    let task = accepted(&bench.submit(&phone, "n30-1", "say hello fake:run=2s"));
    bench
        .engine
        .unpair_device(bench.now, &phone.id, None)
        .unwrap();
    bench.disconnect(&phone);
    bench.run(10);
    assert_eq!(
        bench.state(task.task_id),
        State::Succeeded,
        "the task itself goes on"
    );
    assert!(
        bench
            .engine
            .database()
            .outbox_for(phone.id.as_str(), 0, 10)
            .unwrap()
            .is_empty()
    );
    assert!(bench.deliver(&mut phone).is_empty());
}

// ---- the snapshot ----

#[test]
fn a_snapshot_lists_the_phones_own_tasks_and_no_others() {
    let (mut bench, mut phone) = bench_with_bridge();
    let mut other = Phone::bridge(0x22);
    bench.pair(&mut other, WireTier::Personal);
    bench.sign_in(&mut other);

    bench
        .engine
        .create_task(
            bench.now,
            geeg_core::NewTask {
                goal: "typed on the laptop".to_string(),
                idempotency_key: "laptop-1".to_string(),
                ..geeg_core::NewTask::default()
            },
        )
        .unwrap();
    let done = accepted(&bench.submit(&phone, "n30-1", "say hello fake:run=1s"));
    bench.submit(&other, "tablet-1", "from the tablet");
    for _ in 0..6 {
        bench.heartbeat(&phone);
        bench.heartbeat(&other);
        bench.run(1);
    }
    let running = accepted(&bench.submit(&phone, "n30-2", "wait fake:run=300s"));
    bench.run(2);

    let (id, text) = frame("sync.request", json!({}));
    let reply = bench.send_text(&phone, &text);
    assert_eq!(kinds(&reply), ["sync.snapshot"]);
    assert_eq!(one(&reply, Kind::SyncSnapshot).re, Some(id));
    let snapshot: SyncSnapshot = one(&reply, Kind::SyncSnapshot).body_as().unwrap();
    let ids: Vec<TaskId> = snapshot.tasks.iter().map(|task| task.task_id).collect();
    assert_eq!(
        ids,
        [running.task_id, done.task_id],
        "its own tasks, the one that changed last first"
    );
    assert_eq!(snapshot.tasks[0].state, State::Running);
    assert_eq!(
        snapshot.tasks[0].goal.as_deref(),
        Some("wait fake:run=300s")
    );
    assert_eq!(snapshot.tasks[1].state, State::Succeeded);
    assert!(snapshot.tasks[1].summary.is_some());
    assert!(snapshot.approvals.is_empty());
    bench.deliver(&mut phone);
}

#[test]
fn a_snapshot_fits_in_one_frame() {
    let mut bench = Bench::bare();
    let mut phone = Phone::bridge(0x11);
    bench.pair(&mut phone, WireTier::Personal);
    bench.sign_in(&mut phone);
    let long_goal = "words ".repeat(1_300);
    let mut newest = None;
    for index in 0..160 {
        bench.now += 1;
        let reply = bench.submit(&phone, &format!("n30-{index}"), &long_goal);
        newest = Some(accepted(&reply).task_id);
    }
    let reply = bench.send(&phone, "sync.request", json!({}));
    let frame = one(&reply, Kind::SyncSnapshot);
    let size = frame.to_text().len();
    assert!(size <= 1_048_576, "the snapshot is {size} bytes");
    let snapshot: SyncSnapshot = frame.body_as().unwrap();
    assert!(snapshot.tasks.len() > 20 && snapshot.tasks.len() < 160);
    assert_eq!(
        Some(snapshot.tasks[0].task_id),
        newest,
        "the newest tasks are the ones kept"
    );
}

// ---- restarts ----

#[test]
fn what_waits_for_a_phone_survives_a_restart() {
    let (mut bench, mut phone) = bench_with_bridge();
    let task = accepted(&bench.submit(&phone, "n30-1", "say hello fake:run=2s"));
    bench.disconnect(&phone);
    bench.run(8);
    assert_eq!(bench.state(task.task_id), State::Succeeded);

    bench.restart(60_000);
    bench.sign_in(&mut phone);
    let waiting = states(&bench.deliver_and_ack(&mut phone));
    assert_eq!(waiting.len(), 1);
    assert_eq!(waiting[0].task_id, task.task_id);
    assert_eq!(waiting[0].state, State::Succeeded);
    assert_eq!(&bench.engine.replay().unwrap(), bench.engine.orchestrator());
}

#[test]
fn a_repeat_after_a_restart_is_still_one_task() {
    let (mut bench, mut phone) = bench_with_bridge();
    let id = Uuid::new_v4();
    let text = frame_with_id(id, "task.submit", submission("n30-1", "say hello"));
    let first = accepted(&bench.send_text(&phone, &text));
    bench.restart(5_000);
    bench.sign_in(&mut phone);
    let repeat = accepted(&bench.send_text(&phone, &text));
    assert_eq!(repeat.task_id, first.task_id);
    assert!(repeat.duplicate);
    assert_eq!(bench.engine.tasks().len(), 1);
}

// ---- found by the review ----

#[test]
fn what_waits_for_a_phone_that_stays_away_is_bounded() {
    let mut bench = Bench::bare();
    let mut phone = Phone::bridge(0x11);
    bench.pair(&mut phone, WireTier::Personal);
    bench.sign_in(&mut phone);
    // Each of these fails at once, with no device to run it, and leaves one state to send. They
    // come 40 ms apart, within what a session may send in a second.
    for index in 0..560 {
        bench.now += 40;
        bench.submit(&phone, &format!("n30-{index}"), "nobody can run this");
    }
    let waiting = bench
        .engine
        .database()
        .outbox_for(phone.id.as_str(), 0, 10_000)
        .unwrap();
    assert_eq!(
        waiting.len(),
        500,
        "the oldest are dropped; the snapshot says where every task stands"
    );
    let newest: TaskStateBody = serde_json::from_str(&waiting.last().unwrap().body).unwrap();
    assert_eq!(
        newest.task_id,
        bench.engine.tasks().last().unwrap().id,
        "the newest are the ones kept"
    );
}
