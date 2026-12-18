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
