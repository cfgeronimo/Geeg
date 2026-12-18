//! The command handlers the web view calls: create, list, read, cancel and decide tasks, and
//! follow the session log. They are plain functions over the runtime, so no window is needed.

use std::fs;
use std::path::PathBuf;
use std::sync::atomic::{AtomicI64, AtomicU32, Ordering};
use std::sync::{Arc, Mutex};

use geeg_core::{Engine, LogEntry, NewTask, Options, Paths, Runtime};
use geeg_harness::commands::{self, AppState, UiError};
use geeg_orchestrator::Decision;
use geeg_protocol::types::State;
use geeg_secrets::Dpapi;

const T0: i64 = 1_800_000_000_000;

fn temp_dir() -> PathBuf {
    static NEXT: AtomicU32 = AtomicU32::new(0);
    let dir = std::env::temp_dir().join(format!(
        "geeg-commands-{}-{}",
        std::process::id(),
        NEXT.fetch_add(1, Ordering::SeqCst)
    ));
    // A folder left by an earlier run that had the same process id must not be reused.
    let _ = fs::remove_dir_all(&dir);
    fs::create_dir_all(&dir).unwrap();
    dir
}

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

fn request(goal: &str) -> NewTask {
    static NEXT: AtomicU32 = AtomicU32::new(0);
    NewTask {
        goal: goal.to_string(),
        idempotency_key: format!("cmd-{}", NEXT.fetch_add(1, Ordering::SeqCst)),
        ..NewTask::default()
    }
}

fn pass(runtime: &Runtime, clock: &AtomicI64, seconds: i64) {
    for _ in 0..seconds {
        clock.fetch_add(1_000, Ordering::SeqCst);
        runtime.tick().unwrap();
    }
}

fn code<T: std::fmt::Debug>(result: Result<T, UiError>) -> String {
    result.expect_err("the command should fail").code
}

#[test]
fn a_created_task_is_listed_and_can_be_read() {
    let (runtime, _) = runtime();
    let created = commands::task_create(&runtime, request("say hello")).unwrap();
    assert!(!created.duplicate);
    let listed = commands::task_list(&runtime).unwrap();
    assert_eq!(listed.len(), 1);
    assert_eq!(listed[0], created.task);
    assert_eq!(
        commands::task_get(&runtime, &created.task.id.to_string())
            .unwrap()
            .goal,
        "say hello"
    );
}

#[test]
fn tasks_are_listed_oldest_first() {
    let (runtime, _) = runtime();
    for goal in ["first", "second", "third"] {
        commands::task_create(&runtime, request(goal)).unwrap();
    }
    let goals: Vec<String> = commands::task_list(&runtime)
        .unwrap()
        .into_iter()
        .map(|t| t.goal)
        .collect();
    assert_eq!(goals, ["first", "second", "third"]);
}

#[test]
fn a_request_that_breaks_a_rule_is_a_bad_request_with_words_for_the_owner() {
    let (runtime, _) = runtime();
    let error = commands::task_create(&runtime, request("   ")).unwrap_err();
    assert_eq!(error.code, "bad_request");
    assert_eq!(error.message, "A task needs a goal.");
    assert!(commands::task_list(&runtime).unwrap().is_empty());
}

#[test]
fn an_id_that_is_no_id_is_a_bad_request_and_an_unknown_one_is_not_found() {
    let (runtime, _) = runtime();
    assert_eq!(
        code(commands::task_get(&runtime, "not-an-id")),
        "bad_request"
    );
    assert_eq!(
        code(commands::task_cancel(&runtime, "../../etc")),
        "bad_request"
    );
    assert_eq!(
        code(commands::task_get(
            &runtime,
            "5f0c7a52-9f1e-4d53-8a35-0c2c1c9b7a11"
        )),
        "not_found"
    );
    assert_eq!(
        code(commands::task_cancel(
            &runtime,
            "5f0c7a52-9f1e-4d53-8a35-0c2c1c9b7a11"
        )),
        "not_found"
    );
}

#[test]
fn a_task_can_be_canceled_once() {
    let (runtime, _) = runtime();
    let id = commands::task_create(&runtime, request("fake:run=60s"))
        .unwrap()
        .task
        .id
        .to_string();
    assert_eq!(
        commands::task_cancel(&runtime, &id).unwrap().state,
        State::Canceled
    );
    let again = commands::task_cancel(&runtime, &id).unwrap_err();
    assert_eq!(again.code, "bad_message");
    assert_eq!(again.message, "The task has already ended.");
}

#[test]
fn the_owner_decides_for_a_blocked_task_and_for_no_other() {
    let (runtime, clock) = runtime();
    let blocked = commands::task_create(
        &runtime,
        NewTask {
            idempotent: Some(false),
            ..request("fake:stall")
        },
    )
    .unwrap()
    .task
    .id
    .to_string();
    let other = commands::task_create(&runtime, request("fake:run=90s"))
        .unwrap()
        .task
        .id
        .to_string();
    pass(&runtime, &clock, 40);
    assert_eq!(
        commands::task_get(&runtime, &blocked).unwrap().state,
        State::Blocked
    );
    assert_eq!(
        code(commands::task_decide(&runtime, &other, Decision::RunAgain)),
        "bad_message"
    );
    let again = commands::task_decide(&runtime, &blocked, Decision::RunAgain).unwrap();
    assert!(matches!(again.state, State::Queued | State::Assigned));
}

#[test]
fn following_the_log_gives_entries_with_rising_numbers() {
    let (runtime, clock) = runtime();
    let seen: Arc<Mutex<Vec<LogEntry>>> = Arc::new(Mutex::new(Vec::new()));
    let sink = seen.clone();
    let follower = commands::events_follow(
        &runtime,
        0,
        Box::new(move |entry| {
            sink.lock().unwrap().push(entry.clone());
            true
        }),
    )
    .unwrap();
    let id = commands::task_create(&runtime, request("say hello"))
        .unwrap()
        .task
        .id;
    pass(&runtime, &clock, 6);
    {
        let seen = seen.lock().unwrap();
        let states: Vec<&str> = seen
            .iter()
            .filter(|e| e.kind == "task" && e.task_id == Some(id))
            .map(|e| e.body["to"].as_str().unwrap())
            .collect();
        assert_eq!(
            states,
            ["created", "queued", "assigned", "running", "succeeded"]
        );
        assert!(seen.windows(2).all(|pair| pair[0].seq < pair[1].seq));
    }
    commands::events_unfollow(&runtime, follower);
    let before = seen.lock().unwrap().len();
    commands::task_create(&runtime, request("another")).unwrap();
    assert_eq!(
        seen.lock().unwrap().len(),
        before,
        "a follower that left was still told"
    );
}

#[test]
fn an_error_reaches_the_web_view_as_a_code_and_a_message() {
    let error = UiError {
        code: "bad_request".to_string(),
        message: "A task needs a goal.".to_string(),
    };
    assert_eq!(
        serde_json::to_value(&error).unwrap(),
        serde_json::json!({ "code": "bad_request", "message": "A task needs a goal." })
    );
}

#[test]
fn when_the_core_could_not_start_every_command_says_so() {
    let state = AppState::failed("The database cannot be read with this key.".to_string());
    let status = commands::app_status(&state);
    assert!(!status.ready);
    assert_eq!(
        status.message.as_deref(),
        Some("The database cannot be read with this key.")
    );
    let error = state.runtime().err().expect("there is no runtime");
    assert_eq!(error.code, "not_ready");
    assert_eq!(error.message, "The database cannot be read with this key.");
}

#[test]
fn a_started_core_reports_ready() {
    let (runtime, _) = runtime();
    let state = AppState::started(runtime, true);
    let status = commands::app_status(&state);
    assert!(status.ready && status.fake_device);
    assert_eq!(status.message, None);
    assert!(!status.version.is_empty());
    assert!(state.runtime().is_ok());
}

#[test]
fn the_status_names_the_newest_log_entry_so_the_screen_can_follow_from_there() {
    let (runtime, _) = runtime();
    let created = commands::task_create(&runtime, request("say hello")).unwrap();
    let newest = runtime
        .call(|engine, _| engine.entries_after(0, 100_000))
        .unwrap()
        .last()
        .unwrap()
        .seq;
    let state = AppState::started(runtime, true);
    assert_eq!(commands::app_status(&state).last_seq, newest);
    assert!(newest > 0 && created.task.attempt == 1);
    assert_eq!(
        commands::app_status(&AppState::failed("no".to_string())).last_seq,
        0
    );
}

#[test]
fn a_view_of_a_task_is_written_for_the_web_view_in_plain_names() {
    let (runtime, _) = runtime();
    let created = commands::task_create(&runtime, request("say hello")).unwrap();
    let json = serde_json::to_value(&created).unwrap();
    assert_eq!(json["duplicate"], false);
    assert_eq!(json["task"]["state"], "assigned");
    assert_eq!(json["task"]["goal"], "say hello");
    assert!(json["task"]["id"].is_string());
    assert!(json["task"]["error"].is_null());
}

#[test]
fn after_a_failed_write_the_status_is_not_ready_and_the_list_is_refused() {
    let dir = temp_dir();
    let engine = Engine::open(
        &Paths::in_dir(&dir),
        &Dpapi,
        Options {
            fake_device: true,
            ..Options::default()
        },
        T0,
    )
    .unwrap();
    let runtime = Runtime::new(engine, || T0);
    commands::task_create(&runtime, request("stored")).unwrap();
    // Rename a table from outside, so the next write fails.
    let paths = Paths::in_dir(&dir);
    let key = geeg_secrets::load_or_create_key(&paths.key_file, &Dpapi).unwrap();
    let hex: String = key
        .expose()
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect();
    rusqlite::Connection::open(&paths.database)
        .unwrap()
        .execute_batch(&format!(
            "PRAGMA key = \"x'{hex}'\"; ALTER TABLE events RENAME TO events_gone;"
        ))
        .unwrap();

    assert_eq!(
        code(commands::task_create(&runtime, request("not stored"))),
        "internal"
    );
    assert_eq!(
        code(commands::task_list(&runtime)),
        "stopped",
        "the list would show tasks that were never stored"
    );
    let state = AppState::started(runtime, true);
    let status = commands::app_status(&state);
    assert!(!status.ready);
    assert!(
        status
            .message
            .is_some_and(|message| message.contains("must be started again"))
    );
}
