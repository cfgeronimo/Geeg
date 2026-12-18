//! The core loop: events stored before they are acted on, recovery on start, replay, and the
//! built-in fake device (`docs/TEST_PLAN.md`, section 5, Gate 2, "Restart").
//!
//! The clock is virtual: every call is given its time. Only the crash test starts a real process.

use std::fs;
use std::io::{BufRead, BufReader};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicU32, Ordering};

use geeg_core::{CoreError, Engine, NewTask, Options, Paths, TaskView};
use geeg_orchestrator::{Decision, Event, Orchestrator, Outcome, ResultReport};
use geeg_protocol::types::{ErrorCode, Millis, Sensitivity, State, TaskId};
use geeg_secrets::Dpapi;

const T0: Millis = 1_800_000_000_000;

fn temp_dir() -> PathBuf {
    static NEXT: AtomicU32 = AtomicU32::new(0);
    let dir = std::env::temp_dir().join(format!(
        "geeg-core-{}-{}",
        std::process::id(),
        NEXT.fetch_add(1, Ordering::SeqCst)
    ));
    // A folder left by an earlier run that had the same process id must not be reused.
    let _ = fs::remove_dir_all(&dir);
    fs::create_dir_all(&dir).unwrap();
    dir
}

fn open(dir: &Path, now: Millis) -> Engine {
    Engine::open(
        &Paths::in_dir(dir),
        &Dpapi,
        Options {
            fake_device: true,
            ..Options::default()
        },
        now,
    )
    .unwrap()
}

fn new_task(goal: &str) -> NewTask {
    static NEXT: AtomicU32 = AtomicU32::new(0);
    NewTask {
        goal: goal.to_string(),
        idempotency_key: format!("test-{}", NEXT.fetch_add(1, Ordering::SeqCst)),
        ..NewTask::default()
    }
}

/// An engine and the clock the test moves.
struct Bench {
    dir: PathBuf,
    engine: Engine,
    now: Millis,
}

impl Bench {
    fn new() -> Bench {
        let dir = temp_dir();
        let engine = open(&dir, T0);
        Bench {
            dir,
            engine,
            now: T0,
        }
    }

    fn create(&mut self, goal: &str) -> TaskId {
        self.engine
            .create_task(self.now, new_task(goal))
            .unwrap()
            .task
            .id
    }

    /// Lets seconds pass, one tick each, as the running app does.
    fn run(&mut self, seconds: u32) {
        for _ in 0..seconds {
            self.now += 1_000;
            self.engine.tick(self.now).unwrap();
        }
    }

    /// Runs until the task is in the state, or fails after the limit.
    fn run_until(&mut self, id: TaskId, state: State, limit_s: u32) {
        for _ in 0..limit_s {
            if self.state(id) == state {
                return;
            }
            self.run(1);
        }
        panic!(
            "task {id} is {} after {limit_s} s, not {state}",
            self.state(id)
        );
    }

    fn view(&self, id: TaskId) -> TaskView {
        self.engine
            .tasks()
            .into_iter()
            .find(|t| t.id == id)
            .unwrap_or_else(|| panic!("no task {id}"))
    }

    fn state(&self, id: TaskId) -> State {
        self.view(id).state
    }

    /// The states the task went through, from the session log.
    fn states_seen(&self, id: TaskId) -> Vec<String> {
        self.engine
            .entries_after(0, 10_000)
            .unwrap()
            .into_iter()
            .filter(|e| e.kind == "task" && e.task_id == Some(id))
            .map(|e| e.body["to"].as_str().unwrap().to_string())
            .collect()
    }

    /// Stops the engine without any goodbye and opens it again later.
    fn restart(&mut self, later_ms: Millis) {
        self.now += later_ms;
        // The old engine must be gone before the new one opens: one data folder, one engine.
        let parked = open(&temp_dir(), self.now);
        drop(std::mem::replace(&mut self.engine, parked));
        self.engine = open(&self.dir, self.now);
    }
}

#[test]
fn a_task_created_on_the_laptop_goes_through_every_state_and_succeeds() {
    let mut bench = Bench::new();
    let id = bench.create("say hello");
    bench.run_until(id, State::Succeeded, 30);
    assert_eq!(
        bench.states_seen(id),
        ["created", "queued", "assigned", "running", "succeeded"]
    );
    let view = bench.view(id);
    assert_eq!((view.attempt, view.tries), (1, 1));
    assert!(view.summary.is_some(), "the result's summary is shown");
    assert!(view.error.is_none());
}

#[test]
fn each_input_is_stored_before_what_it_caused() {
    let mut bench = Bench::new();
    let id = bench.create("say hello");
    let rows = bench.engine.database().events_after(0, 1_000).unwrap();
    let submit = rows
        .iter()
        .position(|r| r.kind == "in" && r.body.contains("\"submit\""))
        .expect("the submission is in the log");
    let first_change = rows
        .iter()
        .position(|r| r.kind == "task" && r.task_id.as_deref() == Some(&id.to_string()))
        .unwrap();
    assert!(
        submit < first_change,
        "the state change is stored before the event that caused it"
    );
    assert!(rows.windows(2).all(|pair| pair[0].seq < pair[1].seq));
}

#[test]
fn a_task_whose_device_stops_answering_loses_its_lease_and_is_tried_again() {
    let mut bench = Bench::new();
    let id = bench.create("fake:stall then finish");
    bench.run_until(id, State::Running, 5);
    bench.run_until(id, State::Queued, 40);
    assert_eq!(
        bench.view(id).error.map(|e| e.code),
        Some(ErrorCode::LeaseExpired)
    );
    bench.run_until(id, State::Succeeded, 30);
    assert_eq!(bench.view(id).attempt, 2);
    assert_eq!(
        bench.states_seen(id),
        [
            "created",
            "queued",
            "assigned",
            "running",
            "queued",
            "assigned",
            "running",
            "succeeded"
        ]
    );
}

#[test]
fn every_try_is_recorded_with_how_it_ended() {
    let mut bench = Bench::new();
    let id = bench.create("fake:stall then finish");
    bench.run_until(id, State::Succeeded, 80);
    let attempts = bench.engine.database().attempts(&id.to_string()).unwrap();
    assert_eq!(attempts.len(), 2);
    assert_eq!(attempts[0].outcome.as_deref(), Some("lease_expired"));
    assert!(attempts[0].claimed_at.is_some() && attempts[0].ended_at.is_some());
    assert_eq!(attempts[1].outcome.as_deref(), Some("succeeded"));
    assert!(
        attempts[1]
            .result
            .as_deref()
            .is_some_and(|r| r.contains("summary"))
    );
}

#[test]
fn a_task_that_fails_for_good_is_failed_and_a_flaky_one_succeeds_on_its_second_try() {
    let mut bench = Bench::new();
    let fails = bench.create("fake:fail");
    let flaky = bench.create("fake:flaky");
    bench.run_until(fails, State::Failed, 30);
    bench.run_until(flaky, State::Succeeded, 60);
    assert_eq!(bench.view(fails).tries, 1);
    assert_eq!(bench.view(flaky).tries, 2);
}

#[test]
fn a_task_marked_not_idempotent_waits_for_the_owner_and_runs_again_on_their_word() {
    let mut bench = Bench::new();
    let id = bench
        .engine
        .create_task(
            bench.now,
            NewTask {
                idempotent: Some(false),
                ..new_task("fake:stall once")
            },
        )
        .unwrap()
        .task
        .id;
    bench.run_until(id, State::Blocked, 60);
    bench.run(60);
    assert_eq!(
        bench.state(id),
        State::Blocked,
        "a blocked task started again by itself"
    );
    bench
        .engine
        .decide(bench.now, id, Decision::RunAgain)
        .unwrap();
    bench.run_until(id, State::Succeeded, 30);
}

#[test]
fn a_running_task_can_be_canceled_and_stays_canceled() {
    let mut bench = Bench::new();
    let id = bench.create("fake:run=20s");
    bench.run_until(id, State::Running, 5);
    assert_eq!(
        bench.engine.cancel_task(bench.now, id).unwrap().state,
        State::Canceled
    );
    bench.run(40);
    assert_eq!(
        bench.state(id),
        State::Canceled,
        "the device's late result changed a canceled task"
    );
    assert!(matches!(
        bench.engine.cancel_task(bench.now, id),
        Err(CoreError::Refused(_))
    ));
}

#[test]
fn the_same_idempotency_key_twice_creates_one_task() {
    let mut bench = Bench::new();
    let request = new_task("say hello");
    let first = bench
        .engine
        .create_task(bench.now, request.clone())
        .unwrap();
    let second = bench.engine.create_task(bench.now + 5, request).unwrap();
    assert!(!first.duplicate && second.duplicate);
    assert_eq!(first.task.id, second.task.id);
    assert_eq!(bench.engine.tasks().len(), 1);
}

#[test]
fn a_request_that_breaks_the_rules_is_refused_and_stores_no_task() {
    let mut bench = Bench::new();
    let bad = [
        NewTask {
            goal: "   ".to_string(),
            ..new_task("")
        },
        NewTask {
            goal: "x".repeat(8_001),
            ..new_task("")
        },
        NewTask {
            priority: Some(5_000),
            ..new_task("fine")
        },
        NewTask {
            idempotency_key: String::new(),
            ..new_task("fine")
        },
        NewTask {
            deadline_s: Some(0),
            ..new_task("fine")
        },
    ];
    for request in bad {
        assert!(matches!(
            bench.engine.create_task(bench.now, request),
            Err(CoreError::BadRequest(_))
        ));
    }
    assert!(bench.engine.tasks().is_empty());
}

#[test]
fn without_the_fake_device_a_task_fails_because_no_device_can_run_it() {
    let dir = temp_dir();
    let mut engine = Engine::open(&Paths::in_dir(&dir), &Dpapi, Options::default(), T0).unwrap();
    let created = engine.create_task(T0, new_task("say hello")).unwrap();
    assert_eq!(created.task.state, State::Failed);
    assert_eq!(
        created.task.error.map(|e| e.code),
        Some(ErrorCode::NoCapableDevice)
    );
}

#[test]
fn time_passing_with_nothing_due_stores_nothing() {
    let dir = temp_dir();
    let mut engine = Engine::open(&Paths::in_dir(&dir), &Dpapi, Options::default(), T0).unwrap();
    let before = engine.database().last_event_seq().unwrap();
    for second in 1..=600 {
        engine.tick(T0 + second * 1_000).unwrap();
    }
    assert_eq!(
        engine.database().last_event_seq().unwrap(),
        before,
        "idle ticks were written to the session log"
    );
}

#[test]
fn the_stored_tasks_are_what_the_orchestrator_remembers() {
    let mut bench = Bench::new();
    for goal in [
        "say hello",
        "fake:stall",
        "fake:fail",
        "fake:run=15s",
        "fake:decline",
    ] {
        bench.create(goal);
    }
    for _ in 0..70 {
        bench.run(1);
        let stored: Vec<String> = bench
            .engine
            .database()
            .tasks()
            .unwrap()
            .into_iter()
            .map(|row| row.runtime)
            .collect();
        let mut remembered: Vec<_> = bench.engine.orchestrator().tasks().collect();
        remembered.sort_by_key(|t| t.seq);
        let remembered: Vec<String> = remembered
            .into_iter()
            .map(|t| serde_json::to_string(t).unwrap())
            .collect();
        assert_eq!(stored, remembered, "at {}", bench.now - T0);
    }
}

#[test]
fn a_restart_keeps_every_task_as_it_was() {
    let mut bench = Bench::new();
    let done = bench.create("say hello");
    bench.run_until(done, State::Succeeded, 30);
    let running = bench.create("fake:run=50s");
    let failed = bench.create("fake:fail");
    bench.run_until(failed, State::Failed, 30);
    assert_eq!(bench.state(running), State::Running);
    let before: Vec<(TaskId, State, u32)> = bench
        .engine
        .tasks()
        .into_iter()
        .map(|t| (t.id, t.state, t.attempt))
        .collect();

    bench.restart(120_000);
    let after: Vec<(TaskId, State, u32)> = bench
        .engine
        .tasks()
        .into_iter()
        .map(|t| (t.id, t.state, t.attempt))
        .collect();
    assert_eq!(after, before);
    assert_eq!(
        bench.state(running),
        State::Running,
        "two minutes of downtime are not charged to the worker"
    );
}

#[test]
fn a_task_that_was_running_at_a_restart_still_finishes() {
    let mut bench = Bench::new();
    let id = bench.create("fake:run=50s");
    bench.run_until(id, State::Running, 5);
    bench.restart(10_000);
    // The device forgot the task with the restart: the lease runs out, and the task runs again.
    bench.run_until(id, State::Succeeded, 120);
    assert_eq!(bench.view(id).attempt, 2);
}

#[test]
fn replaying_the_stored_events_gives_the_same_state() {
    let mut bench = Bench::new();
    for goal in [
        "say hello",
        "fake:stall",
        "fake:flaky",
        "fake:run=40s",
        "fake:decline",
    ] {
        bench.create(goal);
    }
    bench.run(25);
    bench.restart(30_000);
    let late = bench.create("after the restart");
    bench.run(90);
    assert_eq!(bench.state(late), State::Succeeded);
    let replayed: Orchestrator = bench.engine.replay().unwrap();
    assert_eq!(&replayed, bench.engine.orchestrator());
    assert!(
        bench.engine.database().last_event_seq().unwrap() > 50,
        "the story was too short to mean much"
    );
}

#[test]
fn new_entries_are_handed_out_once_and_in_order() {
    let mut bench = Bench::new();
    bench.engine.take_new_entries();
    let id = bench.create("say hello");
    let first = bench.engine.take_new_entries();
    assert!(
        first
            .iter()
            .any(|e| e.kind == "task" && e.task_id == Some(id))
    );
    assert!(first.windows(2).all(|pair| pair[0].seq < pair[1].seq));
    assert!(
        first.iter().all(|e| e.kind != "in"),
        "raw inputs are not sent to the screen"
    );
    assert!(bench.engine.take_new_entries().is_empty());
    let last = first.last().unwrap().seq;
    bench.run(5);
    let stored_since = bench.engine.entries_after(last, 1_000).unwrap();
    assert_eq!(
        bench.engine.take_new_entries(),
        stored_since,
        "the stored timeline and the live one differ"
    );
}

#[test]
fn the_database_file_holds_no_task_text_in_the_clear() {
    let marker = "MARKER-core-5c1e-plain-words-of-a-goal";
    let mut bench = Bench::new();
    let id = bench.create(marker);
    bench.run_until(id, State::Succeeded, 30);
    let mut raw = Vec::new();
    for entry in fs::read_dir(&bench.dir).unwrap() {
        let path = entry.unwrap().path();
        if path.is_file() && path.file_name().unwrap().to_string_lossy().contains(".db") {
            raw.extend(fs::read(path).unwrap());
        }
    }
    assert!(raw.len() > 4_096);
    assert!(!raw.windows(marker.len()).any(|w| w == marker.as_bytes()));
}

/// The crash test: a real process is stopped by the operating system in the middle of a task.
#[test]
fn a_process_stopped_in_the_middle_of_a_task_leaves_it_to_finish_after_a_restart() {
    let dir = temp_dir();
    let mut probe = Command::new(env!("CARGO_BIN_EXE_geeg-core-probe"))
        .arg(&dir)
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .expect("the probe starts");
    let mut line = String::new();
    BufReader::new(probe.stdout.take().unwrap())
        .read_line(&mut line)
        .unwrap();
    let id: TaskId = serde_json::from_str(&format!(
        "\"{}\"",
        line.trim()
            .strip_prefix("RUNNING ")
            .expect("the probe reports a running task")
    ))
    .unwrap();
    probe.kill().expect("the probe is stopped");
    probe.wait().unwrap();

    let started = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap()
        .as_millis() as Millis;
    let mut bench = Bench {
        engine: open(&dir, started + 1_000),
        dir,
        now: started + 1_000,
    };
    assert_eq!(
        bench.state(id),
        State::Running,
        "the task that was running when the process died is gone or changed"
    );
    bench.run_until(id, State::Succeeded, 120);
    assert_eq!(bench.view(id).attempt, 2);
    assert_eq!(&bench.engine.replay().unwrap(), bench.engine.orchestrator());
}

#[test]
fn a_second_engine_on_the_same_data_folder_is_refused() {
    let bench = Bench::new();
    let second = Engine::open(&Paths::in_dir(&bench.dir), &Dpapi, Options::default(), T0);
    assert!(
        matches!(second, Err(CoreError::AlreadyRunning)),
        "two engines would each run every task"
    );
    let dir = bench.dir.clone();
    drop(bench);
    assert!(
        Engine::open(&Paths::in_dir(&dir), &Dpapi, Options::default(), T0 + 1).is_ok(),
        "the folder stays locked after the engine is gone"
    );
}

#[test]
fn a_deadline_too_long_to_count_is_refused_and_a_year_is_allowed() {
    let mut bench = Bench::new();
    let too_long = bench.engine.create_task(
        bench.now,
        NewTask {
            deadline_s: Some(u64::MAX),
            ..new_task("fine")
        },
    );
    assert!(matches!(too_long, Err(CoreError::BadRequest(_))));
    let a_year = bench
        .engine
        .create_task(
            bench.now,
            NewTask {
                deadline_s: Some(31_536_000),
                ..new_task("fine")
            },
        )
        .unwrap();
    assert_eq!(a_year.task.deadline_at, Some(bench.now + 31_536_000_000));
}

#[test]
fn a_task_typed_on_the_laptop_is_personal() {
    let mut bench = Bench::new();
    let id = bench.create("say hello");
    assert_eq!(
        bench.view(id).sensitivity,
        Sensitivity::Personal,
        "the owner's own words must not be open to worker phones by default"
    );
    bench.run_until(id, State::Succeeded, 30);
}

#[test]
fn a_long_sleep_is_not_charged_to_the_device() {
    let mut bench = Bench::new();
    let id = bench.create("fake:run=300s");
    bench.run_until(id, State::Running, 5);
    // The laptop sleeps for two minutes: no tick comes, and then one comes late.
    bench.now += 120_000;
    bench.engine.tick(bench.now).unwrap();
    assert_eq!(
        bench.state(id),
        State::Running,
        "the laptop's own sleep ran the lease out"
    );
    bench.run_until(id, State::Succeeded, 200);
    assert_eq!(
        bench.view(id).attempt,
        1,
        "the task was started again after the sleep"
    );
}

/// Opens the engine's database from outside and renames a table, so the next write fails.
fn break_the_database(dir: &Path) {
    let paths = Paths::in_dir(dir);
    let key = geeg_secrets::load_or_create_key(&paths.key_file, &Dpapi).unwrap();
    let hex: String = key
        .expose()
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect();
    let conn = rusqlite::Connection::open(&paths.database).unwrap();
    conn.execute_batch(&format!(
        "PRAGMA key = \"x'{hex}'\"; ALTER TABLE events RENAME TO events_gone;"
    ))
    .unwrap();
}

#[test]
fn a_failed_write_stops_the_engine_and_it_says_so() {
    let mut bench = Bench::new();
    bench.create("say hello");
    assert_eq!(bench.engine.stopped(), None);
    break_the_database(&bench.dir);
    let first = bench
        .engine
        .create_task(bench.now, new_task("never stored"));
    assert!(matches!(first, Err(CoreError::Storage(_))), "{first:?}");
    assert!(
        bench
            .engine
            .stopped()
            .is_some_and(|why| why.contains("database"))
    );
    assert!(matches!(
        bench.engine.create_task(bench.now, new_task("nor this")),
        Err(CoreError::Stopped(_))
    ));
    assert!(matches!(
        bench.engine.tick(bench.now + 60_000),
        Err(CoreError::Stopped(_))
    ));
}

#[test]
fn the_view_of_a_blocked_task_names_the_late_results_outcome_and_summary() {
    let mut bench = Bench::new();
    let id = bench
        .engine
        .create_task(
            bench.now,
            NewTask {
                idempotent: Some(false),
                ..new_task("fake:stall")
            },
        )
        .unwrap()
        .task
        .id;
    bench.run_until(id, State::Blocked, 60);
    assert_eq!(bench.view(id).late_result, None);
    let doubt = bench
        .engine
        .orchestrator()
        .task(id)
        .unwrap()
        .unsettled_lease
        .clone()
        .expect("the lease in doubt is kept");
    let report = ResultReport {
        task_id: id,
        attempt: doubt.attempt,
        lease_id: doubt.id,
        outcome: Outcome::Succeeded,
        exit_code: Some(0),
        summary: "done after all".to_string(),
        artifacts: vec![],
        run_ms: 5,
        error: None,
    };
    bench
        .engine
        .receive(
            bench.now,
            Event::Result {
                device_id: doubt.device_id,
                report,
            },
        )
        .unwrap();
    let late = bench
        .view(id)
        .late_result
        .expect("the late result is shown");
    assert_eq!(
        (late.outcome, late.summary.as_str()),
        (Outcome::Succeeded, "done after all")
    );
}
