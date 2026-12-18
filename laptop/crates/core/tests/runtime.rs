//! The runtime: an engine behind a lock, a tick thread, and followers of the session log.

use std::fs;
use std::path::PathBuf;
use std::sync::atomic::{AtomicI64, AtomicU32, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use geeg_core::{Engine, LogEntry, NewTask, Options, Paths, Runtime, Sink};

/// What a follower has been given so far.
type Seen = Arc<Mutex<Vec<LogEntry>>>;
use geeg_protocol::types::{Millis, State};
use geeg_secrets::Dpapi;

const T0: Millis = 1_800_000_000_000;

fn temp_dir() -> PathBuf {
    static NEXT: AtomicU32 = AtomicU32::new(0);
    let dir = std::env::temp_dir().join(format!(
        "geeg-runtime-{}-{}",
        std::process::id(),
        NEXT.fetch_add(1, Ordering::SeqCst)
    ));
    // A folder left by an earlier run that had the same process id must not be reused.
    let _ = fs::remove_dir_all(&dir);
    fs::create_dir_all(&dir).unwrap();
    dir
}

fn new_task(goal: &str) -> NewTask {
    static NEXT: AtomicU32 = AtomicU32::new(0);
    NewTask {
        goal: goal.to_string(),
        idempotency_key: format!("runtime-{}", NEXT.fetch_add(1, Ordering::SeqCst)),
        ..NewTask::default()
    }
}

/// A runtime whose clock the test sets by hand.
fn runtime() -> (Runtime, Arc<AtomicI64>) {
    let engine = Engine::open(
        &Paths::in_dir(&temp_dir()),
        &Dpapi,
        Options {
            fake_device: true,
            ..Options::default()
        },
        T0,
    )
    .unwrap();
    let clock = Arc::new(AtomicI64::new(T0));
    let read = clock.clone();
    (
        Runtime::new(engine, move || read.load(Ordering::SeqCst)),
        clock,
    )
}

/// A follower that keeps what it is given.
fn collector() -> (Seen, Sink) {
    let seen = Arc::new(Mutex::new(Vec::new()));
    let sink = seen.clone();
    (
        seen,
        Box::new(move |entry: &LogEntry| {
            sink.lock().unwrap().push(entry.clone());
            true
        }),
    )
}

fn pass(runtime: &Runtime, clock: &AtomicI64, seconds: i64) {
    for _ in 0..seconds {
        clock.fetch_add(1_000, Ordering::SeqCst);
        runtime.tick().unwrap();
    }
}

#[test]
fn a_call_runs_on_the_engine_at_the_clocks_time() {
    let (runtime, clock) = runtime();
    clock.store(T0 + 7_000, Ordering::SeqCst);
    let created = runtime
        .call(|engine, now| engine.create_task(now, new_task("say hello")))
        .unwrap();
    assert_eq!(created.task.created_at, T0 + 7_000);
}

#[test]
fn a_follower_gets_what_is_stored_and_then_what_is_new_with_no_gap_and_no_repeat() {
    let (runtime, clock) = runtime();
    runtime
        .call(|engine, now| engine.create_task(now, new_task("say hello")))
        .unwrap();
    pass(&runtime, &clock, 2);
    let (seen, sink) = collector();
    runtime.follow(0, sink).unwrap();
    let at_start = seen.lock().unwrap().len();
    assert!(
        at_start >= 4,
        "the stored entries were not sent: {at_start}"
    );
    pass(&runtime, &clock, 10);
    runtime
        .call(|engine, now| engine.create_task(now, new_task("another")))
        .unwrap();
    pass(&runtime, &clock, 10);

    let seen = seen.lock().unwrap();
    let stored = runtime
        .call(|engine, _| engine.entries_after(0, 100_000))
        .unwrap();
    assert!(seen.len() > at_start, "nothing new arrived");
    assert_eq!(
        *seen, stored,
        "what the follower saw is not the stored timeline"
    );
}

#[test]
fn a_follower_that_starts_from_a_number_gets_only_what_is_after_it() {
    let (runtime, clock) = runtime();
    runtime
        .call(|engine, now| engine.create_task(now, new_task("say hello")))
        .unwrap();
    pass(&runtime, &clock, 10);
    let stored = runtime
        .call(|engine, _| engine.entries_after(0, 100_000))
        .unwrap();
    let from = stored[2].seq;
    let (seen, sink) = collector();
    runtime.follow(from, sink).unwrap();
    assert_eq!(*seen.lock().unwrap(), stored[3..]);
}

#[test]
fn a_follower_that_says_stop_is_not_called_again() {
    let (runtime, clock) = runtime();
    let calls = Arc::new(AtomicU32::new(0));
    let counter = calls.clone();
    runtime
        .call(|engine, now| engine.create_task(now, new_task("say hello")))
        .unwrap();
    runtime
        .follow(
            0,
            Box::new(move |_| {
                counter.fetch_add(1, Ordering::SeqCst);
                false
            }),
        )
        .unwrap();
    pass(&runtime, &clock, 10);
    assert_eq!(calls.load(Ordering::SeqCst), 1);
}

#[test]
fn a_follower_that_was_removed_gets_nothing_more() {
    let (runtime, clock) = runtime();
    let (seen, sink) = collector();
    let id = runtime.follow(0, sink).unwrap();
    runtime.unfollow(id);
    runtime
        .call(|engine, now| engine.create_task(now, new_task("say hello")))
        .unwrap();
    pass(&runtime, &clock, 5);
    assert!(
        seen.lock()
            .unwrap()
            .iter()
            .all(|entry| entry.kind != "task"),
        "a removed follower was still told about tasks"
    );
}

#[test]
fn two_followers_see_the_same_timeline() {
    let (runtime, clock) = runtime();
    let (first, first_sink) = collector();
    let (second, second_sink) = collector();
    runtime.follow(0, first_sink).unwrap();
    runtime
        .call(|engine, now| engine.create_task(now, new_task("say hello")))
        .unwrap();
    pass(&runtime, &clock, 3);
    runtime.follow(0, second_sink).unwrap();
    pass(&runtime, &clock, 5);
    assert_eq!(*first.lock().unwrap(), *second.lock().unwrap());
}

#[test]
fn calls_from_several_threads_each_take_their_turn() {
    let (runtime, _clock) = runtime();
    let (seen, sink) = collector();
    runtime.follow(0, sink).unwrap();
    std::thread::scope(|scope| {
        for thread in 0..4 {
            let runtime = &runtime;
            scope.spawn(move || {
                for n in 0..5 {
                    runtime
                        .call(|engine, now| {
                            engine.create_task(now, new_task(&format!("thread {thread} task {n}")))
                        })
                        .unwrap();
                }
            });
        }
    });
    assert_eq!(runtime.call(|engine, _| engine.tasks().len()), 20);
    let seen = seen.lock().unwrap();
    assert!(
        seen.windows(2).all(|pair| pair[0].seq < pair[1].seq),
        "entries arrived out of order"
    );
}

#[test]
fn the_ticker_moves_tasks_along_with_no_call_from_anyone() {
    let engine = Engine::open(
        &Paths::in_dir(&temp_dir()),
        &Dpapi,
        Options {
            fake_device: true,
            ..Options::default()
        },
        T0,
    )
    .unwrap();
    // Each look at this clock moves it one second on, so the test needs no long real wait.
    let clock = Arc::new(AtomicI64::new(T0));
    let read = clock.clone();
    let runtime = Runtime::new(engine, move || read.fetch_add(1_000, Ordering::SeqCst));
    let id = runtime
        .call(|engine, now| engine.create_task(now, new_task("say hello")))
        .unwrap()
        .task
        .id;
    runtime.start_ticker(Duration::from_millis(5));
    let limit = Instant::now() + Duration::from_secs(20);
    loop {
        if runtime.call(|engine, _| engine.task(id).map(|t| t.state)) == Some(State::Succeeded) {
            break;
        }
        assert!(Instant::now() < limit, "the ticker did not finish the task");
        std::thread::sleep(Duration::from_millis(5));
    }
    runtime.shutdown();
}

#[test]
fn after_shutdown_the_ticker_no_longer_runs() {
    let (runtime, clock) = runtime();
    runtime.start_ticker(Duration::from_millis(2));
    runtime.shutdown();
    let id = runtime
        .call(|engine, now| engine.create_task(now, new_task("say hello")))
        .unwrap()
        .task
        .id;
    clock.fetch_add(60_000, Ordering::SeqCst);
    std::thread::sleep(Duration::from_millis(60));
    assert_eq!(
        runtime.call(|engine, _| engine.task(id).map(|t| t.state)),
        Some(State::Assigned),
        "something still ticked after shutdown"
    );
}

// ---- connections of phones ----

/// A connection that keeps what it is told to do.
fn link_collector() -> (Arc<Mutex<Vec<geeg_core::Push>>>, geeg_core::LinkSink) {
    let seen = Arc::new(Mutex::new(Vec::new()));
    let sink = seen.clone();
    (
        seen,
        Box::new(move |push: geeg_core::Push| {
            sink.lock().unwrap().push(push);
            true
        }),
    )
}

fn pair_start_text() -> String {
    // The P-256 test key of RFC 6979, as in the protocol's examples.
    let public_key = "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEYP7UuiVanTHJYet0xjVtaMBJuJI7Yfps5mliLmDyn7Z5A/4QCLi8maQa6elWKLxk8vGyDC1+n1F3o8KU1EYimQ==";
    serde_json::json!({
        "v": 1,
        "type": "pair.start",
        "msg_id": "5f0c7a52-9f1e-4d53-8a35-0c2c1c9b7a11",
        "body": {
            "public_key": public_key,
            "manifest": {
                "device_id": "5a7a78cca4a0f420d9bc62bb669c3c27",
                "display_name": "N30", "model": "CPH2513", "android_version": "14", "sdk_int": 34,
                "program": "bridge", "app_version": "0.1.0", "key_storage": "keystore",
                "capabilities": { "shell": false },
                "limits": { "concurrent_tasks": 0, "max_artifact_bytes": 0 }
            }
        }
    })
    .to_string()
}

#[test]
fn what_the_engine_wants_done_on_a_connection_reaches_that_connection_only() {
    use geeg_protocol::messages::{Kind, WireTier};
    let (runtime, _) = runtime();
    runtime.call(|engine, _| engine.set_fingerprint([0x5a; 32]));
    let (pairing_seen, pairing_sink) = link_collector();
    let (other_seen, other_sink) = link_collector();
    let pairing_link = runtime.link_open(pairing_sink);
    let other_link = runtime.link_open(other_sink);
    assert_ne!(pairing_link, other_link);

    runtime
        .call(|engine, now| engine.open_pairing(now, WireTier::Personal))
        .unwrap();
    let reply = runtime.link_frame(pairing_link, &pair_start_text());
    assert_eq!(reply.frames[0].kind(), Some(Kind::PairReady));
    assert!(pairing_seen.lock().unwrap().is_empty());

    // The owner confirms on the laptop, from the screen's thread.
    runtime
        .call(|engine, now| engine.confirm_pairing(now))
        .unwrap();
    let pushed = pairing_seen.lock().unwrap().clone();
    assert!(
        matches!(pushed.as_slice(), [geeg_core::Push::Frame(frame)] if frame.kind() == Some(Kind::PairLaptopConfirmed)),
        "{pushed:?}"
    );
    assert!(other_seen.lock().unwrap().is_empty());
}

#[test]
fn a_closed_connection_is_told_nothing_more() {
    use geeg_protocol::messages::WireTier;
    let (runtime, clock) = runtime();
    runtime.call(|engine, _| engine.set_fingerprint([0x5a; 32]));
    let (seen, sink) = link_collector();
    let link = runtime.link_open(sink);
    runtime
        .call(|engine, now| engine.open_pairing(now, WireTier::Personal))
        .unwrap();
    runtime.link_frame(link, &pair_start_text());
    runtime.link_closed(link);
    assert!(
        runtime.call(|engine, now| engine.pairing(now)).is_none(),
        "a pairing ends with its connection"
    );
    clock.fetch_add(1_000, Ordering::SeqCst);
    runtime.tick().unwrap();
    assert!(runtime.link_outbox(link, 0).is_empty());
    assert!(runtime.link_frame(link, &pair_start_text()).close);
    assert!(seen.lock().unwrap().is_empty());
}

#[test]
fn a_connection_that_never_signs_in_is_told_to_close_by_the_tick() {
    let (runtime, clock) = runtime();
    let (seen, sink) = link_collector();
    runtime.link_open(sink);
    clock.fetch_add(9_000, Ordering::SeqCst);
    runtime.tick().unwrap();
    assert!(seen.lock().unwrap().is_empty());
    clock.fetch_add(1_000, Ordering::SeqCst);
    runtime.tick().unwrap();
    assert_eq!(*seen.lock().unwrap(), [geeg_core::Push::Close]);
}
