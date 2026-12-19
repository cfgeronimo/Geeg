//! Gate 7 (`docs/TEST_PLAN.md`, section 5): with tasks in every state, approvals waiting, paired
//! phones, artifacts, grants and memory, the process is killed, not closed, and after a restart
//! everything is as it was. Backup and restore under this Windows account; export and import,
//! there and back; no secret in an export.
//!
//! The kill needs a process of its own. The test runs its own binary again with one test
//! selected, [`probe_builds_everything_and_waits_to_be_killed`], which builds the state, prints
//! what it holds and waits; the test kills it and opens the same folder.

#![allow(clippy::too_many_lines)]

mod common;

use std::io::{BufRead, BufReader};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::Arc;
use std::sync::atomic::{AtomicI64, Ordering};
use std::time::{Duration, Instant};

use common::{FINGERPRINT, Phone, T0, frame, one, submission, temp_dir};
use geeg_agent_runtime::prompts;
use geeg_core::{
    AgentSetup, CoreError, Engine, NewTask, Options, Paths, Reply, Runtime, Staged, check_backup,
    check_export, import_export, restore_backup, stage, take_staged,
};
use geeg_model_gateway::{FakeModel, Message, Scripted};
use geeg_protocol::messages::{
    ApprovalDecision, ApprovalScope, Challenge, Kind, PairReady, TaskAccepted, Welcome, WireTier,
    encode_base64,
};
use geeg_protocol::types::{Millis, State, TaskId, TaskKind};
use geeg_secrets::{Dpapi, InMemoryProtector, Protector, ProviderKeys, Secret};
use serde_json::{Value, json};
use uuid::Uuid;

/// Set for the copy of this binary that plays the app that gets killed.
const PROBE_DIR: &str = "GEEG_HARDENING_PROBE_DIR";

/// A key-shaped value made here, never a real one.
fn fake_key() -> String {
    ["sk-ant-", "api03-", "HaRdEnInGgAtE7", "0123456789abcdef"].concat()
}

/// A model that plans, makes the one call the goal asks for, and then answers.
fn model() -> FakeModel {
    let model = FakeModel::new();
    model.respond_with(|request| {
        let goal = request
            .messages
            .first()
            .map(Message::text)
            .unwrap_or_default();
        Some(if request.system == prompts::PLANNER_SYSTEM {
            Scripted::text("1. Do it\n2. Report")
        } else if request.system == prompts::COMPACTOR_SYSTEM {
            Scripted::text("Done so far.")
        } else if request.messages.len() == 1 && goal.contains("Save the report") {
            Scripted::tools(&[("call-1", "artifact_save", json!({ "path": "report.txt" }))])
        } else if request.messages.len() == 1 && goal.contains("Write a note") {
            Scripted::tools(&[(
                "call-1",
                "fs_write",
                json!({ "path": "note.txt", "content": "a note" }),
            )])
        } else {
            Scripted::text("Finished.")
        })
    });
    model
}

fn options(model: &FakeModel) -> Options {
    Options {
        fake_device: true,
        approval_ms: 7 * 24 * 60 * 60 * 1_000,
        agents: Some(AgentSetup {
            gateway: Arc::new(model.clone()),
            slots: 6,
        }),
        ..Options::default()
    }
}

fn open(
    dir: &Path,
    clock: &Arc<AtomicI64>,
    model: &FakeModel,
    protector: &dyn Protector,
) -> Runtime {
    let mut engine = Engine::open(
        &Paths::in_dir(dir),
        protector,
        options(model),
        clock.load(Ordering::SeqCst),
    )
    .unwrap();
    engine.set_fingerprint(FINGERPRINT);
    let time = clock.clone();
    Runtime::new(engine, move || time.load(Ordering::SeqCst))
}

fn send(engine: &mut Engine, now: Millis, phone: &Phone, kind: &str, body: Value) -> Reply {
    let (_, text) = frame(kind, body);
    engine.link_frame(now, phone.link, &text)
}

/// Pairs a phone from start to finish, as the owner would.
fn pair(engine: &mut Engine, now: Millis, phone: &mut Phone, tier: WireTier) {
    let code = engine.open_pairing(now, tier).unwrap().code;
    phone.link = engine.link_open(now);
    let ready = send(
        engine,
        now,
        phone,
        "pair.start",
        json!({ "public_key": encode_base64(&phone.public_key), "manifest": phone.manifest() }),
    );
    let ready: PairReady = one(&ready, Kind::PairReady).body_as().unwrap();
    engine.confirm_pairing(now).unwrap();
    let done = send(
        engine,
        now,
        phone,
        "pair.confirm",
        json!({ "pairing_id": ready.pairing_id, "keyed_hash": phone.keyed_hash(&code, ready.pairing_id) }),
    );
    assert!(done.close, "the pairing connection ends with pair.done");
    engine.link_closed(now, phone.link);
}

/// Opens a session: hello, challenge, proof, welcome.
fn sign_in(engine: &mut Engine, now: Millis, phone: &mut Phone) {
    phone.link = engine.link_open(now);
    let reply = send(
        engine,
        now,
        phone,
        "hello",
        json!({ "device_id": phone.id.as_str(), "versions": [1], "program": phone.program, "program_version": "0.1.0" }),
    );
    let challenge: Challenge = one(&reply, Kind::Challenge).body_as().unwrap();
    let signature = phone.proof_for(&challenge);
    let reply = send(
        engine,
        now,
        phone,
        "proof",
        json!({ "signature": signature, "manifest": phone.manifest() }),
    );
    let welcome: Welcome = one(&reply, Kind::Welcome).body_as().unwrap();
    phone.token = Some(welcome.session_token);
}

fn heartbeat(engine: &mut Engine, now: Millis, phone: &Phone, free_slots: u32) {
    send(
        engine,
        now,
        phone,
        "heartbeat",
        json!({ "free_slots": free_slots, "leases": [], "battery_pct": 80, "charging": true, "network": "wifi" }),
    );
}

/// The app with something of everything in it, on a clock the test moves.
struct World {
    dir: PathBuf,
    clock: Arc<AtomicI64>,
    runtime: Runtime,
    worker: Phone,
}

/// The tasks of [`World::build`], one in each state. Not every test reads every one.
#[derive(Debug)]
#[allow(dead_code)]
struct Ids {
    created: TaskId,
    queued: TaskId,
    assigned: TaskId,
    running: TaskId,
    blocked: TaskId,
    needs_approval: TaskId,
    succeeded: TaskId,
    failed: TaskId,
    canceled: TaskId,
    expired: TaskId,
    agent_done: TaskId,
    agent_waiting: TaskId,
}

impl World {
    fn new(dir: PathBuf, protector: &dyn Protector) -> World {
        let clock = Arc::new(AtomicI64::new(T0));
        let model = model();
        let runtime = open(&dir, &clock, &model, protector);
        World {
            dir,
            clock,
            runtime,
            worker: Phone::worker(7),
        }
    }

    fn now(&self) -> Millis {
        self.clock.load(Ordering::SeqCst)
    }

    fn call<T>(&self, work: impl FnOnce(&mut Engine, Millis) -> T) -> T {
        self.runtime.call(work)
    }

    fn create(&self, request: NewTask) -> TaskId {
        self.call(|engine, now| engine.create_task(now, request).unwrap().task.id)
    }

    fn work(&self, goal: &str) -> NewTask {
        NewTask {
            goal: goal.to_string(),
            idempotency_key: Uuid::new_v4().to_string(),
            ..NewTask::default()
        }
    }

    fn agent(&self, goal: &str, class: &str) -> NewTask {
        NewTask {
            kind: Some(TaskKind::Agent),
            task_class: Some(class.to_string()),
            ..self.work(goal)
        }
    }

    /// Moves time on by `step` and lets the threads work until `done` holds.
    fn wait_for(&self, what: &str, step: Millis, done: impl Fn(&Engine) -> bool) {
        let started = Instant::now();
        loop {
            self.clock.fetch_add(step, Ordering::SeqCst);
            self.runtime.tick().unwrap();
            if self.call(|engine, _| done(engine)) {
                return;
            }
            assert!(
                started.elapsed() < Duration::from_secs(60),
                "waited too long for: {what}"
            );
            std::thread::sleep(Duration::from_millis(2));
        }
    }

    fn wait_state(&self, id: TaskId, state: State) {
        self.wait_for(&format!("{id} to be {state:?}"), 200, |engine| {
            engine.task(id).is_some_and(|task| task.state == state)
        });
    }

    /// Builds a task in every state the app keeps, two agent runs (one done, one waiting for the
    /// owner), an artifact, a grant, memory entries and two paired phones.
    fn build(&mut self) -> Ids {
        let succeeded = self.create(self.work("fake:run=1s finish"));
        self.wait_state(succeeded, State::Succeeded);
        let failed = self.create(self.work("fake:fail"));
        self.wait_state(failed, State::Failed);
        let canceled = self.create(self.work("fake:run=3600s to be canceled"));
        self.wait_state(canceled, State::Running);
        self.call(|engine, now| engine.cancel_task(now, canceled).unwrap());
        self.wait_state(canceled, State::Canceled);
        let expired = self.create(NewTask {
            deadline_s: Some(3),
            ..self.work("fake:run=3600s past its deadline")
        });
        self.wait_state(expired, State::Expired);
        let blocked = self.create(NewTask {
            idempotent: Some(false),
            ..self.work("fake:stall not safe to repeat")
        });
        self.wait_for("the stalled task to be blocked", 1_000, |engine| {
            engine
                .task(blocked)
                .is_some_and(|task| task.state == State::Blocked)
        });

        // An agent run that saves an artifact once the owner allows it for the class.
        let reports = self.dir.join("workspaces").join("reports");
        std::fs::create_dir_all(&reports).unwrap();
        std::fs::write(reports.join("report.txt"), "the quarterly report").unwrap();
        let agent_done = self.create(self.agent("Save the report.", "reports"));
        self.wait_for("the report's approval", 200, |engine| {
            engine
                .approvals_pending()
                .iter()
                .any(|approval| approval.task_id == agent_done)
        });
        let approval = self.call(|engine, _| {
            engine
                .approvals_pending()
                .into_iter()
                .find(|approval| approval.task_id == agent_done)
                .unwrap()
        });
        self.call(|engine, now| {
            engine
                .answer_approval(
                    now,
                    approval.id,
                    ApprovalDecision::Approve,
                    ApprovalScope::TaskClass,
                )
                .unwrap()
        });
        self.wait_state(agent_done, State::Succeeded);
        // An agent run that waits for the owner.
        let agent_waiting = self.create(self.agent("Write a note.", "notes"));
        self.wait_for("the note's approval", 200, |engine| {
            engine
                .approvals_pending()
                .iter()
                .any(|approval| approval.task_id == agent_waiting)
        });
        self.wait_state(agent_waiting, State::NeedsApproval);

        let needs_approval = self.create(self.work("fake:approve before working"));
        self.wait_state(needs_approval, State::NeedsApproval);
        let running = self.create(self.work("fake:run=3600s still going"));
        self.wait_state(running, State::Running);
        let queued = self.create(self.work("fake:run=1s waits for a slot"));
        for _ in 0..5 {
            self.clock.fetch_add(1_000, Ordering::SeqCst);
            self.runtime.tick().unwrap();
        }
        assert_eq!(
            self.call(|engine, _| engine.task(queued).unwrap().state),
            State::Queued,
            "both slots of the fake device are taken"
        );

        self.call(|engine, now| {
            engine
                .memory_put(
                    now,
                    None,
                    "global",
                    "",
                    "Where reports go",
                    "Under the shared folder",
                )
                .unwrap();
            engine
                .memory_put(
                    now,
                    None,
                    "task_class",
                    "notes",
                    "Notes",
                    "Short, and dated",
                )
                .unwrap();
        });

        // Two phones: a bridge sends a task that waits for another, and a worker is offered one.
        let mut bridge = Phone::bridge(3);
        let mut worker = Phone::worker(7);
        self.call(|engine, now| {
            pair(engine, now, &mut bridge, WireTier::Personal);
            pair(engine, now, &mut worker, WireTier::Worker);
            sign_in(engine, now, &mut bridge);
        });
        let created = self.call(|engine, now| {
            let mut body = submission("waits-for-running", "fake:run=1s after the running one");
            body["depends_on"] = json!([running]);
            let reply = send(engine, now, &bridge, "task.submit", body);
            one(&reply, Kind::TaskAccepted)
                .body_as::<TaskAccepted>()
                .unwrap()
                .task_id
        });
        assert_eq!(
            self.call(|engine, _| engine.task(created).unwrap().state),
            State::Created,
            "a task stays created while the task it depends on runs"
        );
        self.call(|engine, now| {
            sign_in(engine, now, &mut worker);
            heartbeat(engine, now, &worker, 2);
        });
        let assigned = self.create(NewTask {
            worker: true,
            command: Some("echo hi".to_string()),
            ..self.work("for the worker phone")
        });
        let mut tries = 0;
        while self.call(|engine, _| engine.task(assigned).unwrap().state) != State::Assigned {
            tries += 1;
            assert!(tries < 60, "the worker phone was never offered the task");
            self.clock.fetch_add(1_000, Ordering::SeqCst);
            self.call(|engine, now| heartbeat(engine, now, &worker, 2));
            self.runtime.tick().unwrap();
        }
        self.worker = worker;
        Ids {
            created,
            queued,
            assigned,
            running,
            blocked,
            needs_approval,
            succeeded,
            failed,
            canceled,
            expired,
            agent_done,
            agent_waiting,
        }
    }
}

/// Everything the app keeps, as the screens show it, without what lives only in a session: the
/// phones' connections, their last heartbeat, and text arriving from a model.
fn snapshot(engine: &Engine) -> Value {
    let tasks = engine.tasks();
    let devices: Vec<Value> = engine
        .devices()
        .into_iter()
        .map(|device| {
            json!({
                "id": device.id, "name": device.name, "tier": device.tier, "program": device.program,
                "key_storage": device.key_storage, "unpaired": device.unpaired, "paired_at": device.paired_at,
                "power_group": device.power_group, "capabilities": device.capabilities, "slots": device.slots,
            })
        })
        .collect();
    let mut artifacts = Vec::new();
    let mut runs = Vec::new();
    for task in &tasks {
        artifacts.extend(engine.task_artifacts(task.id).unwrap());
        if let Some(run) = engine.run_view(task.id).unwrap() {
            let mut run = serde_json::to_value(run).unwrap();
            run.as_object_mut().unwrap().remove("live_text");
            runs.push(run);
        }
    }
    json!({
        "tasks": tasks,
        "approvals": engine.approvals_pending(),
        "devices": devices,
        "artifacts": artifacts,
        "runs": runs,
        "grants": engine.grants().unwrap(),
        "memory": engine.memory_entries().unwrap(),
    })
}

fn states(snapshot: &Value) -> Vec<String> {
    let mut states: Vec<String> = snapshot["tasks"]
        .as_array()
        .unwrap()
        .iter()
        .map(|task| task["state"].as_str().unwrap().to_string())
        .collect();
    states.sort();
    states.dedup();
    states
}

/// The copy of this binary that gets killed. It does nothing unless the test started it.
#[test]
#[ignore = "run by the restart test as a process of its own"]
fn probe_builds_everything_and_waits_to_be_killed() {
    let Some(dir) = std::env::var_os(PROBE_DIR) else {
        return;
    };
    let mut world = World::new(PathBuf::from(dir), &Dpapi);
    let ids = world.build();
    let snapshot = world.call(|engine, _| snapshot(engine));
    println!(
        "IDS {}",
        json!({ "running": ids.running, "agent_waiting": ids.agent_waiting, "created": ids.created, "queued": ids.queued, "blocked": ids.blocked })
    );
    println!("CLOCK {}", world.now());
    println!("SNAPSHOT {snapshot}");
    loop {
        std::thread::sleep(Duration::from_secs(1));
    }
}

#[test]
fn the_app_killed_with_something_in_every_state_comes_back_as_it_was() {
    let dir = temp_dir();
    let mut probe = Command::new(std::env::current_exe().unwrap())
        .args([
            "--exact",
            "probe_builds_everything_and_waits_to_be_killed",
            "--ignored",
            "--nocapture",
            "--test-threads=1",
        ])
        .env(PROBE_DIR, &dir)
        .stdout(Stdio::piped())
        .stderr(Stdio::inherit())
        .spawn()
        .expect("the probe starts");
    let mut ids = Value::Null;
    let mut clock: Millis = 0;
    let before: Value;
    let mut lines = BufReader::new(probe.stdout.take().unwrap()).lines();
    loop {
        let line = match lines.next() {
            Some(line) => line.unwrap(),
            None => {
                let _ = probe.kill();
                panic!("the probe ended before it said what it holds");
            }
        };
        // The test runner may print the test's name on the same line, before what the probe says.
        let after = |word: &str| {
            line.find(word)
                .map(|at| line[at + word.len()..].to_string())
        };
        if let Some(rest) = after("IDS ") {
            ids = serde_json::from_str(&rest).unwrap();
        } else if let Some(rest) = after("CLOCK ") {
            clock = rest.trim().parse().unwrap();
        } else if let Some(rest) = after("SNAPSHOT ") {
            before = serde_json::from_str(&rest).unwrap();
            break;
        }
    }
    // Killed, not closed: no destructor runs and the log is not folded into the file.
    probe.kill().expect("the probe is killed");
    probe.wait().unwrap();

    assert_eq!(
        states(&before),
        [
            "assigned",
            "blocked",
            "canceled",
            "created",
            "expired",
            "failed",
            "needs_approval",
            "queued",
            "running",
            "succeeded"
        ],
        "the probe holds a task in every state"
    );
    let clock = Arc::new(AtomicI64::new(clock + 5_000));
    let model = model();
    let runtime = open(&dir, &clock, &model, &Dpapi);
    let after = runtime.call(|engine, _| snapshot(engine));
    assert_eq!(
        after, before,
        "the app came back with something changed or missing"
    );
    assert_eq!(
        runtime.call(|engine, _| engine.replay().unwrap()),
        runtime.call(|engine, _| engine.orchestrator().clone()),
        "what was kept replays to what the app holds"
    );
    assert!(
        model.calls().is_empty(),
        "no model was called again for the run that waits for the owner"
    );

    // And it goes on: the owner allows the waiting note, and the run finishes.
    let waiting: TaskId = serde_json::from_value(ids["agent_waiting"].clone()).unwrap();
    let approval = runtime.call(|engine, _| {
        engine
            .approvals_pending()
            .into_iter()
            .find(|approval| approval.task_id == waiting)
            .expect("the note's approval is still waiting")
    });
    runtime
        .call(|engine, now| {
            engine.answer_approval(
                now,
                approval.id,
                ApprovalDecision::Approve,
                ApprovalScope::Once,
            )
        })
        .unwrap();
    let started = Instant::now();
    while runtime.call(|engine, _| engine.task(waiting).unwrap().state) != State::Succeeded {
        assert!(
            started.elapsed() < Duration::from_secs(30),
            "the note never finished"
        );
        clock.fetch_add(200, Ordering::SeqCst);
        runtime.tick().unwrap();
        std::thread::sleep(Duration::from_millis(5));
    }
    assert_eq!(
        std::fs::read_to_string(dir.join("workspaces").join("notes").join("note.txt")).unwrap(),
        "a note"
    );
}

/// Opens a world, builds everything, and lets the engine go.
fn built(protector: &dyn Protector) -> (PathBuf, Value, Ids) {
    let dir = temp_dir();
    let mut world = World::new(dir.clone(), protector);
    let ids = world.build();
    let snapshot = world.call(|engine, _| snapshot(engine));
    drop(world);
    (dir, snapshot, ids)
}

/// The engine of a world built before, opened again in a runtime of its own.
fn reopen(dir: &Path, protector: &dyn Protector) -> (Runtime, Arc<AtomicI64>) {
    let clock = Arc::new(AtomicI64::new(T0 + 3_600_000));
    let runtime = open(dir, &clock, &model(), protector);
    (runtime, clock)
}

fn files_under(dir: &Path) -> Vec<PathBuf> {
    let mut found = Vec::new();
    for entry in std::fs::read_dir(dir).unwrap() {
        let path = entry.unwrap().path();
        if path.is_dir() {
            found.extend(files_under(&path));
        } else {
            found.push(path);
        }
    }
    found.sort();
    found
}

#[test]
fn a_backup_restored_under_the_same_account_brings_back_what_it_held() {
    let (dir, at_backup, ids) = built(&Dpapi);
    let backups = temp_dir();
    let (runtime, _clock) = reopen(&dir, &Dpapi);
    let copying = runtime
        .call(|engine, now| engine.begin_backup(now, &backups))
        .unwrap();
    let made = copying.finish().unwrap();
    assert_eq!(made.kind, "backup");
    assert_eq!(made.artifacts, 1);
    let folder = PathBuf::from(&made.folder);
    let info = check_backup(&folder, &Dpapi).unwrap();
    assert_eq!(info.artifacts, 1);
    // Changes after the backup: a new task and an entry less.
    let later = runtime.call(|engine, now| {
        let memory = engine.memory_entries().unwrap();
        engine.memory_delete(now, &memory[0].id).unwrap();
        engine
            .create_task(
                now,
                NewTask {
                    goal: "fake:run=1s after the backup".to_string(),
                    idempotency_key: "after".to_string(),
                    ..NewTask::default()
                },
            )
            .unwrap()
            .task
            .id
    });
    // A restore needs the folder to itself.
    assert!(matches!(
        restore_backup(&dir, &folder, &Dpapi, T0),
        Err(CoreError::AlreadyRunning)
    ));
    drop(runtime);
    let replaced = restore_backup(&dir, &folder, &Dpapi, T0 + 7_200_000).unwrap();
    assert!(
        Path::new(&replaced.moved_aside_to)
            .join("geeg-harness.db")
            .is_file()
    );
    let (runtime, _clock) = reopen(&dir, &Dpapi);
    runtime.call(|engine, _| {
        assert!(
            engine.task(later).is_none(),
            "the task made after the backup is gone"
        );
        assert_eq!(
            snapshot(engine),
            at_backup,
            "the restore differs from the backup"
        );
        assert!(engine.task(ids.agent_done).is_some());
        let audit = engine.database().audit_after(0, 100_000).unwrap();
        assert!(audit.iter().any(|row| row.action == "data.backup"));
    });
    // The artifact came back with its bytes.
    let artifact = &at_backup["artifacts"][0];
    let store = runtime.artifact_store();
    let sha = artifact["sha256"].as_str().unwrap();
    assert_eq!(
        store.read(sha, 0, 1 << 20).unwrap(),
        b"the quarterly report"
    );
}

#[test]
fn a_damaged_or_foreign_backup_is_refused_before_anything_changes() {
    let (dir, _, _) = built(&Dpapi);
    let backups = temp_dir();
    let (runtime, _clock) = reopen(&dir, &Dpapi);
    let made = runtime
        .call(|engine, now| engine.begin_backup(now, &backups))
        .unwrap()
        .finish()
        .unwrap();
    drop(runtime);
    let folder = PathBuf::from(&made.folder);

    // Another account: its DPAPI cannot unwrap the key.
    let other = InMemoryProtector::new();
    assert!(matches!(
        check_backup(&folder, &other),
        Err(CoreError::BadRequest(_))
    ));

    // A changed artifact.
    let artifact = files_under(&folder.join("artifacts"))[0].clone();
    let original = std::fs::read(&artifact).unwrap();
    std::fs::write(&artifact, b"changed").unwrap();
    assert!(matches!(
        check_backup(&folder, &Dpapi),
        Err(CoreError::BadRequest(_))
    ));
    let before = files_under(&dir);
    assert!(restore_backup(&dir, &folder, &Dpapi, T0).is_err());
    assert_eq!(
        files_under(&dir),
        before,
        "a refused restore changes nothing"
    );
    std::fs::write(&artifact, original).unwrap();
    check_backup(&folder, &Dpapi).unwrap();

    // A manifest that names a file outside the backup, or one a backup never holds.
    let manifest_path = folder.join("backup.json");
    let manifest = std::fs::read_to_string(&manifest_path).unwrap();
    for name in ["../outside.db", "geeg-harness.lock", "C:/Windows/win.ini"] {
        let mut changed: Value = serde_json::from_str(&manifest).unwrap();
        changed["files"][0]["path"] = json!(name);
        std::fs::write(&manifest_path, changed.to_string()).unwrap();
        assert!(
            matches!(check_backup(&folder, &Dpapi), Err(CoreError::BadRequest(_))),
            "{name} was taken"
        );
    }
}

#[test]
fn an_export_imported_into_a_new_folder_brings_back_everything_and_holds_no_secret() {
    let (dir, at_export, ids) = built(&Dpapi);
    // A provider's key in the store, and the same value pasted where a goal or an entry goes.
    let keys = ProviderKeys::new(&dir.join("providers"), Arc::new(Dpapi));
    keys.store("anthropic", &Secret::new(fake_key().into_bytes()))
        .unwrap();
    let (runtime, _clock) = reopen(&dir, &Dpapi);
    runtime.call(|engine, now| {
        engine.add_secret(&fake_key());
        engine
            .memory_put(
                now,
                None,
                "global",
                "",
                "Pasted by mistake",
                &format!("the key is {}", fake_key()),
            )
            .unwrap();
    });
    let exports = temp_dir();
    let made = runtime
        .call(|engine, now| engine.begin_export(now, &exports))
        .unwrap()
        .finish()
        .unwrap();
    let at_export_now = runtime.call(|engine, _| snapshot(engine));
    drop(runtime);
    let folder = PathBuf::from(&made.folder);

    // No secret: no key file of any kind, no stored key, no database key.
    let files = files_under(&folder);
    assert!(
        files.iter().all(|file| {
            let name = file.file_name().unwrap().to_string_lossy().to_string();
            name == "export.jsonl" || file.parent().unwrap().ends_with("artifacts")
        }),
        "{files:?}"
    );
    let text = std::fs::read_to_string(folder.join("export.jsonl")).unwrap();
    assert!(!text.contains(&fake_key()), "the export holds a key");
    let database_key = Dpapi
        .unprotect(&std::fs::read(dir.join("geeg-harness.key")).unwrap())
        .unwrap();
    let hex: String = database_key
        .expose()
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect();
    assert!(
        !text.to_lowercase().contains(&hex),
        "the export holds the database key"
    );
    assert!(!text.contains(&encode_base64(database_key.expose())));
    let info = check_export(&folder).unwrap();
    assert_eq!(info.artifacts, 1);
    assert_eq!(info.rows, made.rows);

    // Into a new folder, as after the Windows profile was lost: another key, the same data.
    let fresh = temp_dir();
    let replaced = import_export(&fresh, &folder, &Dpapi, T0 + 7_200_000).unwrap();
    assert_eq!(replaced.kind, "import");
    assert_ne!(
        std::fs::read(fresh.join("geeg-harness.key")).unwrap(),
        std::fs::read(dir.join("geeg-harness.key")).unwrap(),
        "the new folder has a key of its own"
    );
    // There and back: before anything else touches it, the new database holds exactly the rows
    // of the export.
    {
        let key = Dpapi
            .unprotect(&std::fs::read(fresh.join("geeg-harness.key")).unwrap())
            .unwrap();
        let db =
            geeg_storage::Database::open(&fresh.join("geeg-harness.db"), key.expose(), T0).unwrap();
        let mut back = Vec::new();
        db.export_rows(&mut |table, row| {
            back.push(json!({ "table": table, "row": row }));
            Ok(())
        })
        .unwrap();
        let exported: Vec<Value> = text
            .lines()
            .skip(1)
            .map(|line| serde_json::from_str(line).unwrap())
            .collect();
        // What an import does not trust is compared apart, and so is the note it leaves for the
        // engine's next start.
        let distrusted = ["devices", "grants", "mcp_servers", "tools"];
        let is_note = |row: &Value| {
            row["table"] == "settings" && row["row"]["key"] == geeg_storage::IMPORTED_SETTING
        };
        let kept = |rows: &[Value]| -> Vec<Value> {
            rows.iter()
                .filter(|row| !distrusted.contains(&row["table"].as_str().unwrap()))
                .filter(|row| !is_note(row))
                .cloned()
                .collect()
        };
        assert_eq!(
            kept(&back),
            kept(&exported),
            "the imported rows differ from the exported ones"
        );
        assert!(back.iter().any(is_note), "the note for the next start");
        for row in back.iter().filter(|row| row["table"] == "devices") {
            assert!(row["row"]["public_key"].is_null(), "{row}");
            assert_eq!(row["row"]["tier"], "untrusted");
        }
        assert!(
            back.iter()
                .filter(|row| row["table"] == "grants")
                .all(|row| !row["row"]["withdrawn_at"].is_null())
        );
        assert!(back.iter().all(|row| row["table"] != "tools"));
    }
    let notes = replaced.distrusted.join("; ");
    assert!(notes.contains("2 phone(s) must be paired again"), "{notes}");
    assert!(notes.contains("1 grant(s) were withdrawn"), "{notes}");
    let (runtime, _clock) = reopen(&fresh, &Dpapi);
    let imported = runtime.call(|engine, _| snapshot(engine));
    for part in ["artifacts", "memory"] {
        assert_eq!(
            imported[part], at_export_now[part],
            "the import differs from what was exported in its {part}"
        );
    }
    // Every task comes back. One that had ended is as it was; one that had not was canceled
    // before anything could route or resume it, so nothing imported goes on by itself.
    let ended = ["succeeded", "failed", "canceled", "expired"];
    let (went, came) = (
        at_export_now["tasks"].as_array().unwrap(),
        imported["tasks"].as_array().unwrap(),
    );
    assert_eq!(came.len(), went.len());
    let mut unfinished = 0;
    for task in went {
        let back = came
            .iter()
            .find(|back| back["id"] == task["id"])
            .expect("every task comes back");
        if ended.contains(&task["state"].as_str().unwrap()) {
            assert_eq!(back["state"], task["state"], "{back}");
        } else {
            unfinished += 1;
            assert_eq!(back["state"], "canceled", "{back}");
        }
    }
    assert!(
        unfinished >= 6,
        "the built folder has a task in every state"
    );
    assert!(
        notes.contains(&format!("{unfinished} unfinished task(s) were canceled")),
        "{notes}"
    );
    assert_eq!(imported["approvals"], json!([]), "no approval waits");
    let runs = imported["runs"].as_array().unwrap();
    assert_eq!(runs.len(), at_export_now["runs"].as_array().unwrap().len());
    assert!(
        runs.iter().all(|run| run["status"]["state"] != "running"),
        "no run goes on: {runs:?}"
    );
    // The phones are there, to be paired again; the grants are there, withdrawn.
    let ids_of = |value: &Value| -> Vec<Value> {
        value
            .as_array()
            .unwrap()
            .iter()
            .map(|item| item["id"].clone())
            .collect()
    };
    assert_eq!(
        ids_of(&imported["devices"]),
        ids_of(&at_export_now["devices"])
    );
    assert!(
        imported["devices"]
            .as_array()
            .unwrap()
            .iter()
            .all(|device| device["unpaired"] == true)
    );
    assert_eq!(
        ids_of(&imported["grants"]),
        ids_of(&at_export_now["grants"])
    );
    assert!(
        imported["grants"]
            .as_array()
            .unwrap()
            .iter()
            .all(|grant| !grant["withdrawn_at"].is_null())
    );
    assert!(states(&at_export).len() == 10 && ids.agent_done != ids.agent_waiting);
}

#[test]
fn a_staged_restore_is_carried_out_once_at_the_next_start() {
    let (dir, _, _) = built(&Dpapi);
    let backups = temp_dir();
    let (runtime, _clock) = reopen(&dir, &Dpapi);
    let made = runtime
        .call(|engine, now| engine.begin_backup(now, &backups))
        .unwrap()
        .finish()
        .unwrap();
    stage(
        &dir,
        &Staged::Restore {
            folder: PathBuf::from(&made.folder),
            checked: None,
        },
        &Dpapi,
    )
    .unwrap();
    drop(runtime);
    let done = take_staged(&dir, &Dpapi, T0 + 9_000_000).expect("a restore was staged");
    assert_eq!(done.unwrap().kind, "restore");
    assert!(
        take_staged(&dir, &Dpapi, T0 + 9_000_001).is_none(),
        "it is done once"
    );

    // A staged import of something that is not an export is refused when it is staged.
    let not_an_export = temp_dir();
    assert!(
        stage(
            &dir,
            &Staged::Import {
                folder: not_an_export,
                checked: None,
            },
            &Dpapi
        )
        .is_err()
    );
    assert!(take_staged(&dir, &Dpapi, T0 + 9_000_002).is_none());
}

#[test]
fn a_backup_changed_after_it_was_staged_is_not_restored() {
    let (dir, _, _) = built(&Dpapi);
    let backups = temp_dir();
    let (runtime, _clock) = reopen(&dir, &Dpapi);
    let made = runtime
        .call(|engine, now| engine.begin_backup(now, &backups))
        .unwrap()
        .finish()
        .unwrap();
    let folder = PathBuf::from(&made.folder);
    stage(
        &dir,
        &Staged::Restore {
            folder: folder.clone(),
            checked: None,
        },
        &Dpapi,
    )
    .unwrap();
    drop(runtime);
    // The manifest is rewritten after the check: same files, another text.
    let manifest = std::fs::read_to_string(folder.join("backup.json")).unwrap();
    std::fs::write(folder.join("backup.json"), format!("{manifest}\n")).unwrap();
    // The note is used once, so it goes; nothing else in the folder may change.
    let mut before = files_under(&dir);
    before.retain(|path| path.file_name() != Some(std::ffi::OsStr::new("staged.json")));
    let refused = take_staged(&dir, &Dpapi, T0 + 9_000_000).expect("a restore was staged");
    assert!(
        matches!(refused, Err(CoreError::BadRequest(why)) if why.contains("changed after it was checked"))
    );
    assert_eq!(files_under(&dir), before, "nothing was swapped");
    assert!(
        take_staged(&dir, &Dpapi, T0 + 9_000_001).is_none(),
        "it is reported once"
    );
}

#[test]
fn a_swap_cut_off_halfway_is_undone_at_the_next_start() {
    // As a restore leaves the folder when the laptop loses power between two moves: the old
    // database is aside, the new one is in place, and the old key is still here.
    let dir = temp_dir();
    let (aside, staging) = (dir.join("replaced-x"), dir.join("restoring-x"));
    std::fs::create_dir_all(&aside).unwrap();
    std::fs::create_dir_all(&staging).unwrap();
    std::fs::write(aside.join("geeg-harness.db"), "old database").unwrap();
    std::fs::write(dir.join("geeg-harness.db"), "new database").unwrap();
    std::fs::write(dir.join("geeg-harness.key"), "old key").unwrap();
    std::fs::write(staging.join("geeg-harness.key"), "new key").unwrap();
    let journal = json!({
        "kind": "restore", "from": "D:\\Backups\\b", "staging": staging, "aside": aside,
        "moving_out": ["geeg-harness.db", "geeg-harness.key"],
        "moving_in": ["geeg-harness.db", "geeg-harness.key"],
    });
    std::fs::write(dir.join("replacing.json"), journal.to_string()).unwrap();
    let undone = take_staged(&dir, &Dpapi, T0).expect("a cut-off swap is found");
    assert!(matches!(undone, Err(CoreError::BadRequest(why)) if why.contains("has been undone")));
    assert_eq!(
        std::fs::read_to_string(dir.join("geeg-harness.db")).unwrap(),
        "old database"
    );
    assert_eq!(
        std::fs::read_to_string(dir.join("geeg-harness.key")).unwrap(),
        "old key"
    );
    assert_eq!(
        std::fs::read_to_string(staging.join("geeg-harness.db")).unwrap(),
        "new database"
    );
    assert!(!dir.join("replacing.json").exists());
    assert!(take_staged(&dir, &Dpapi, T0).is_none(), "it is undone once");
}

#[test]
fn an_artifact_missing_from_the_disk_is_named_and_stops_nothing() {
    let (dir, at_backup, _) = built(&Dpapi);
    let sha = at_backup["artifacts"][0]["sha256"]
        .as_str()
        .unwrap()
        .to_string();
    std::fs::remove_file(dir.join("artifacts").join("complete").join(&sha)).unwrap();
    let out = temp_dir();
    let (runtime, _clock) = reopen(&dir, &Dpapi);
    let backup = runtime
        .call(|engine, now| engine.begin_backup(now, &out))
        .unwrap()
        .finish()
        .unwrap();
    assert_eq!(backup.missing_artifacts, std::slice::from_ref(&sha));
    assert_eq!(
        check_backup(Path::new(&backup.folder), &Dpapi)
            .unwrap()
            .missing_artifacts,
        1
    );
    let export = runtime
        .call(|engine, now| engine.begin_export(now, &out))
        .unwrap()
        .finish()
        .unwrap();
    assert_eq!(export.missing_artifacts, [sha]);
    let info = check_export(Path::new(&export.folder)).unwrap();
    assert_eq!((info.artifacts, info.missing_artifacts), (0, 1));
    drop(runtime);
    let fresh = temp_dir();
    import_export(&fresh, Path::new(&export.folder), &Dpapi, T0 + 7_200_000).unwrap();
}

#[test]
fn a_swap_that_cannot_be_undone_keeps_the_data_folder_shut() {
    let (dir, _, _) = built(&Dpapi);
    std::fs::write(dir.join("replacing.json"), "not a journal").unwrap();
    let before = files_under(&dir);
    let refused = take_staged(&dir, &Dpapi, T0 + 9_000_000).expect("the journal is seen");
    assert!(matches!(refused, Err(CoreError::BadRequest(why)) if why.contains("cannot be read")));
    assert_eq!(files_under(&dir), before, "nothing was moved");
    // No engine opens the folder, so none makes a key or a database beside half-moved files.
    let opened = Engine::open(
        &Paths::in_dir(&dir),
        &Dpapi,
        Options::default(),
        T0 + 9_000_001,
    );
    assert!(
        matches!(opened, Err(CoreError::BadRequest(why)) if why.contains("replacing.json")),
        "the folder was opened"
    );
    assert_eq!(files_under(&dir), before);
}
