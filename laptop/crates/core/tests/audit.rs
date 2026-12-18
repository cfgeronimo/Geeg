//! The audit log, the event file, and the fake-key test for the core
//! (`docs/TEST_PLAN.md`, section 6: a fake key fed through every path appears in no log, trace,
//! event, error message or audit row).

use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU32, Ordering};

use geeg_core::{CoreError, Engine, NewTask, Options, Paths};
use geeg_orchestrator::{Decision, Event, Outcome, ResultReport};
use geeg_protocol::types::{Millis, State, TaskId};
use geeg_secrets::Dpapi;
use geeg_storage::AuditRow;
use serde_json::Value;

const T0: Millis = 1_800_000_000_000;

/// A key-shaped string that is no key, put together here so that no file holds it whole.
fn fake_key() -> String {
    format!(
        "sk-{}-{}",
        "ant", "api03-FAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKE0000"
    )
}

fn temp_dir() -> PathBuf {
    static NEXT: AtomicU32 = AtomicU32::new(0);
    let dir = std::env::temp_dir().join(format!(
        "geeg-audit-{}-{}",
        std::process::id(),
        NEXT.fetch_add(1, Ordering::SeqCst)
    ));
    // A folder left by an earlier run that had the same process id must not be reused.
    let _ = fs::remove_dir_all(&dir);
    fs::create_dir_all(&dir).unwrap();
    dir
}

fn open(dir: &Path) -> Engine {
    Engine::open(
        &Paths::in_dir(dir),
        &Dpapi,
        Options {
            fake_device: true,
            ..Options::default()
        },
        T0,
    )
    .unwrap()
}

fn new_task(goal: &str) -> NewTask {
    static NEXT: AtomicU32 = AtomicU32::new(0);
    NewTask {
        goal: goal.to_string(),
        idempotency_key: format!("audit-{}", NEXT.fetch_add(1, Ordering::SeqCst)),
        ..NewTask::default()
    }
}

fn run(engine: &mut Engine, from: Millis, seconds: i64) -> Millis {
    for second in 1..=seconds {
        engine.tick(from + second * 1_000).unwrap();
    }
    from + seconds * 1_000
}

fn audit(engine: &Engine) -> Vec<AuditRow> {
    engine.database().audit_after(0, 100_000).unwrap()
}

fn event_lines(dir: &Path) -> Vec<Value> {
    let text = fs::read_to_string(Paths::in_dir(dir).event_file).unwrap();
    text.lines()
        .map(|line| serde_json::from_str(line).unwrap())
        .collect()
}

#[test]
fn a_key_in_a_task_goal_is_removed_before_anything_is_stored() {
    let dir = temp_dir();
    let mut engine = open(&dir);
    let created = engine
        .create_task(
            T0,
            new_task(&format!("call the service with {} please", fake_key())),
        )
        .unwrap();
    assert_eq!(created.task.goal, "call the service with [redacted] please");
}

#[test]
fn an_idempotency_key_that_looks_like_a_secret_is_refused_without_repeating_it() {
    let dir = temp_dir();
    let mut engine = open(&dir);
    let request = NewTask {
        idempotency_key: fake_key(),
        ..new_task("fine")
    };
    match engine.create_task(T0, request) {
        Err(CoreError::BadRequest(message)) => assert!(!message.contains("FAKEFAKE"), "{message}"),
        other => panic!("expected a refusal, got {other:?}"),
    }
    assert!(engine.tasks().is_empty());
}

#[test]
fn a_fake_key_fed_through_the_core_appears_in_no_file_no_row_and_no_error() {
    let dir = temp_dir();
    let key = fake_key();
    let mut engine = open(&dir);
    let mut printed: Vec<String> = Vec::new();

    let done = engine
        .create_task(T0, new_task(&format!("use {key} to say hello")))
        .unwrap()
        .task
        .id;
    let stalls = engine
        .create_task(
            T0,
            NewTask {
                idempotent: Some(false),
                ..new_task(&format!("fake:stall with {key}"))
            },
        )
        .unwrap()
        .task
        .id;
    let canceled = engine
        .create_task(T0, new_task(&format!("fake:run=60s {key}")))
        .unwrap()
        .task
        .id;
    let mut now = run(&mut engine, T0, 45);
    engine.cancel_task(now, canceled).unwrap();
    engine.decide(now, stalls, Decision::RunAgain).unwrap();
    now = run(&mut engine, now, 20);
    assert_eq!(engine.task(done).unwrap().state, State::Succeeded);
    assert_eq!(engine.task(stalls).unwrap().state, State::Succeeded);

    // Requests that are refused, each carrying the key.
    let refusals = [
        engine.create_task(
            now,
            NewTask {
                goal: format!("{key} {}", "x".repeat(8_100)),
                ..new_task("")
            },
        ),
        engine.create_task(
            now,
            NewTask {
                idempotency_key: key.clone(),
                ..new_task("fine")
            },
        ),
        engine.create_task(
            now,
            NewTask {
                priority: Some(9_999),
                ..new_task(&key)
            },
        ),
    ];
    for refusal in refusals {
        let error = refusal.expect_err("the request breaks a rule");
        printed.push(format!("{error} / {error:?}"));
    }
    printed.push(format!("{:?}", engine.tasks()));
    printed.push(format!("{:?}", engine.entries_after(0, 100_000).unwrap()));

    let db = engine.database();
    for row in audit(&engine) {
        printed.push(format!("{row:?}"));
    }
    for row in db.events_after(0, 100_000).unwrap() {
        printed.push(row.body);
    }
    for row in db.tasks().unwrap() {
        printed.push(format!("{row:?}"));
    }
    for task in [done, stalls, canceled] {
        printed.push(format!("{:?}", db.attempts(&task.to_string()).unwrap()));
    }
    printed.push(
        String::from_utf8_lossy(&fs::read(Paths::in_dir(&dir).event_file).unwrap()).into_owned(),
    );

    assert!(
        printed.len() > 50,
        "too little was checked: {}",
        printed.len()
    );
    for text in &printed {
        assert!(
            !text.contains(&key),
            "the key is in: {}",
            &text[..text.len().min(300)]
        );
        assert!(
            !text.contains("FAKEFAKE"),
            "part of the key is in: {}",
            &text[..text.len().min(300)]
        );
    }
    assert!(
        printed.iter().any(|text| text.contains("[redacted]")),
        "nothing was redacted: the key never went in"
    );
}

#[test]
fn the_audit_log_says_who_did_what_to_which_task() {
    let dir = temp_dir();
    let mut engine = open(&dir);
    let id = engine
        .create_task(T0, new_task("fake:run=30s"))
        .unwrap()
        .task
        .id;
    let now = run(&mut engine, T0, 3);
    engine.cancel_task(now, id).unwrap();
    let rows = audit(&engine);
    let of_task: Vec<(&str, &str)> = rows
        .iter()
        .filter(|r| r.subject.as_deref() == Some(&id.to_string()))
        .map(|r| (r.actor.as_str(), r.action.as_str()))
        .collect();
    assert_eq!(of_task.first(), Some(&("owner", "task.create")));
    assert!(of_task.contains(&("owner", "task.cancel")));
    assert!(
        of_task
            .iter()
            .any(|(actor, action)| actor.starts_with("device:") && *action == "task.state"),
        "the claim by the device is not audited: {of_task:?}"
    );
    let last: Value = serde_json::from_str(
        &rows
            .iter()
            .rev()
            .find(|r| r.action == "task.state")
            .unwrap()
            .detail,
    )
    .unwrap();
    assert_eq!(
        (last["to"].as_str(), last["cause"].as_str()),
        (Some("canceled"), Some("canceled"))
    );
}

#[test]
fn a_result_and_an_owners_decision_are_audited() {
    let dir = temp_dir();
    let mut engine = open(&dir);
    let id = engine
        .create_task(
            T0,
            NewTask {
                idempotent: Some(false),
                ..new_task("fake:stall")
            },
        )
        .unwrap()
        .task
        .id;
    let now = run(&mut engine, T0, 40);
    engine.decide(now, id, Decision::RunAgain).unwrap();
    run(&mut engine, now, 10);
    let rows = audit(&engine);
    let decide = rows
        .iter()
        .find(|r| r.action == "task.decide")
        .expect("the decision is audited");
    assert_eq!(decide.actor, "owner");
    assert!(decide.detail.contains("run_again"));
    let result = rows
        .iter()
        .find(|r| r.action == "task.result")
        .expect("the result is audited");
    assert!(result.actor.starts_with("device:"));
    assert!(result.detail.contains("settled"));
}

#[test]
fn a_refused_request_is_audited() {
    let dir = temp_dir();
    let mut engine = open(&dir);
    let id = engine
        .create_task(T0, new_task("say hello"))
        .unwrap()
        .task
        .id;
    let now = run(&mut engine, T0, 10);
    assert!(
        engine.cancel_task(now, id).is_err(),
        "a finished task cannot be canceled"
    );
    let refused = audit(&engine)
        .into_iter()
        .find(|r| r.action == "request.refused")
        .expect("the refusal is audited");
    assert_eq!(refused.actor, "owner");
}

#[test]
fn the_event_file_has_a_line_for_each_state_change() {
    let dir = temp_dir();
    let mut engine = open(&dir);
    let id = engine
        .create_task(T0, new_task("say hello"))
        .unwrap()
        .task
        .id;
    run(&mut engine, T0, 10);
    let lines = event_lines(&dir);
    let states: Vec<&str> = lines
        .iter()
        .filter(|l| l["name"] == "task.state_changed" && l["task.id"] == id.to_string())
        .map(|l| l["to"].as_str().unwrap())
        .collect();
    assert_eq!(
        states,
        ["created", "queued", "assigned", "running", "succeeded"]
    );
    assert!(
        lines
            .iter()
            .all(|l| l["ts"].is_i64() && l["name"].is_string())
    );
    assert!(lines.iter().any(|l| l["name"] == "core.started"));
}

#[test]
fn every_state_change_in_the_log_has_its_audit_row() {
    let dir = temp_dir();
    let mut engine = open(&dir);
    for goal in ["say hello", "fake:flaky", "fake:fail", "fake:decline"] {
        engine.create_task(T0, new_task(goal)).unwrap();
    }
    run(&mut engine, T0, 40);
    let changes = engine
        .entries_after(0, 100_000)
        .unwrap()
        .into_iter()
        .filter(|e| e.kind == "task")
        .count();
    let audited = audit(&engine)
        .into_iter()
        .filter(|r| r.action == "task.state")
        .count();
    assert!(changes > 15);
    assert_eq!(audited, changes);
    let _: Option<TaskId> = None;
}

#[test]
fn a_key_in_a_devices_result_is_removed_before_it_is_stored() {
    let dir = temp_dir();
    let key = fake_key();
    let mut engine = open(&dir);
    let id = engine
        .create_task(T0, new_task("fake:run=60s"))
        .unwrap()
        .task
        .id;
    run(&mut engine, T0, 2);
    let lease = engine
        .orchestrator()
        .task(id)
        .unwrap()
        .lease
        .clone()
        .expect("the task is running");
    let error = geeg_protocol::types::ProtocolError {
        code: geeg_protocol::types::ErrorCode::Internal,
        message: format!("failed with {key}"),
        retryable: false,
        diagnostics_ref: None,
    };
    let report = ResultReport {
        task_id: id,
        attempt: lease.attempt,
        lease_id: lease.id,
        outcome: Outcome::Failed,
        exit_code: Some(1),
        summary: format!("the token was {key}"),
        artifacts: vec![],
        run_ms: 5,
        error: Some(error),
    };
    engine
        .receive(
            T0 + 3_000,
            Event::Result {
                device_id: lease.device_id,
                report,
            },
        )
        .unwrap();

    let task = engine.task(id).unwrap();
    assert_eq!(task.state, State::Failed);
    assert_eq!(
        task.error.as_ref().map(|e| e.message.as_str()),
        Some("failed with [redacted]")
    );
    let db = engine.database();
    let mut stored: Vec<String> = db
        .events_after(0, 100_000)
        .unwrap()
        .into_iter()
        .map(|row| row.body)
        .collect();
    stored.extend(
        db.tasks()
            .unwrap()
            .into_iter()
            .map(|row| format!("{row:?}")),
    );
    stored.push(format!("{:?}", db.attempts(&id.to_string()).unwrap()));
    stored.extend(audit(&engine).into_iter().map(|row| format!("{row:?}")));
    stored.push(
        String::from_utf8_lossy(&fs::read(Paths::in_dir(&dir).event_file).unwrap()).into_owned(),
    );
    for text in &stored {
        assert!(
            !text.contains("FAKEFAKE"),
            "the key is stored: {}",
            &text[..text.len().min(300)]
        );
    }
    assert_eq!(
        &engine.replay().unwrap(),
        engine.orchestrator(),
        "what was stored is what was acted on"
    );
}

#[test]
fn a_change_made_by_a_timer_is_audited_as_the_systems_not_the_owners() {
    let dir = temp_dir();
    let mut engine = open(&dir);
    let old = engine
        .create_task(
            T0,
            NewTask {
                deadline_s: Some(5),
                ..new_task("fake:run=600s")
            },
        )
        .unwrap()
        .task
        .id;
    // No tick in between: the owner's next request is the event that notices the deadline.
    engine
        .create_task(T0 + 10_000, new_task("say hello"))
        .unwrap();
    assert_eq!(engine.task(old).unwrap().state, State::Expired);
    let rows = audit(&engine);
    let expiry = rows
        .iter()
        .find(|r| {
            r.subject.as_deref() == Some(&old.to_string()) && r.detail.contains("\"expired\"")
        })
        .expect("the expiry is audited");
    assert_eq!(expiry.actor, "system");
    let offered = rows
        .iter()
        .find(|r| r.action == "task.state" && r.detail.contains("\"offered\""))
        .unwrap();
    assert_eq!(
        offered.actor, "system",
        "the laptop offers tasks, not the owner"
    );
}
