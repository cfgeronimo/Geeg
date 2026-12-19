//! Agent runs in the core (`docs/TEST_PLAN.md`, section 5, Gate 5): permission modes, approval
//! violations, the tool audit, grants, an expired request, the shell's warnings, a restart in
//! the middle of a run, cancel, spend past a cap, the subagent depth limit and a missing model.
//! The model is the fake one; the runs work on their own threads, as in the app.

#![allow(clippy::too_many_lines)]

use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::sync::atomic::{AtomicI64, AtomicU32, Ordering};
use std::time::{Duration, Instant};

use geeg_agent_runtime::prompts;
use geeg_core::{
    AgentSettings, AgentSetup, ApprovalView, Engine, NewTask, Options, Paths, Runtime,
};
use geeg_model_gateway::{FakeModel, ModelRequest, Part, Scripted};
use geeg_protocol::messages::{ApprovalDecision, ApprovalScope, ToolClass};
use geeg_protocol::types::{ErrorCode, Millis, State, TaskId, TaskKind};
use geeg_secrets::Dpapi;
use serde_json::{Value, json};
use uuid::Uuid;

const T0: Millis = 1_800_000_000_000;

fn temp_dir() -> PathBuf {
    static NEXT: AtomicU32 = AtomicU32::new(0);
    let dir = std::env::temp_dir().join(format!(
        "geeg-core-g5-{}-{}",
        std::process::id(),
        NEXT.fetch_add(1, Ordering::SeqCst)
    ));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();
    dir
}

/// A key-shaped value made here, never a real one.
fn fake_key() -> String {
    ["sk-ant-", "api03-", "FaKeKeYfOrGaTe5", "0123456789abcdef"].concat()
}

/// An engine with the agent runtime and the fake model, behind a runtime on a clock the test
/// moves.
struct World {
    dir: PathBuf,
    runtime: Runtime,
    clock: Arc<AtomicI64>,
    model: FakeModel,
    approval_ms: Millis,
}

fn open(dir: &Path, clock: &Arc<AtomicI64>, model: &FakeModel, approval_ms: Millis) -> Runtime {
    let options = Options {
        fake_device: false,
        approval_ms,
        agents: Some(AgentSetup {
            gateway: Arc::new(model.clone()),
            slots: 6,
        }),
        ..Options::default()
    };
    let engine = Engine::open(
        &Paths::in_dir(dir),
        &Dpapi,
        options,
        clock.load(Ordering::SeqCst),
    )
    .unwrap();
    let time = clock.clone();
    Runtime::new(engine, move || time.load(Ordering::SeqCst))
}

impl World {
    fn new(model: FakeModel) -> World {
        World::with_approval_ms(model, 15 * 60 * 1_000)
    }

    fn with_approval_ms(model: FakeModel, approval_ms: Millis) -> World {
        let dir = temp_dir();
        let clock = Arc::new(AtomicI64::new(T0));
        let runtime = open(&dir, &clock, &model, approval_ms);
        World {
            dir,
            runtime,
            clock,
            model,
            approval_ms,
        }
    }

    /// Stops the app without a goodbye, and starts it again on the same folder.
    fn restart(&mut self) {
        let fresh = Runtime::new(
            Engine::open(&Paths::in_dir(&temp_dir()), &Dpapi, Options::default(), T0).unwrap(),
            || T0,
        );
        let old = std::mem::replace(&mut self.runtime, fresh);
        drop(old);
        self.clock.fetch_add(5_000, Ordering::SeqCst);
        self.runtime = open(&self.dir, &self.clock, &self.model, self.approval_ms);
    }

    fn call<T>(&self, work: impl FnOnce(&mut Engine, Millis) -> T) -> T {
        self.runtime.call(work)
    }

    fn agent_task(&self, goal: &str, class: &str) -> TaskId {
        self.call(|engine, now| {
            engine
                .create_task(
                    now,
                    NewTask {
                        goal: goal.to_string(),
                        idempotency_key: Uuid::new_v4().to_string(),
                        kind: Some(TaskKind::Agent),
                        task_class: Some(class.to_string()),
                        ..NewTask::default()
                    },
                )
                .unwrap()
                .task
                .id
        })
    }

    fn state(&self, id: TaskId) -> State {
        self.call(|engine, _| engine.task(id).unwrap().state)
    }

    /// Moves time on and lets the threads work until `done` holds, for at most 20 seconds.
    fn wait_for(&self, what: &str, done: impl Fn(&Engine) -> bool) {
        let started = Instant::now();
        loop {
            self.clock.fetch_add(200, Ordering::SeqCst);
            self.runtime.tick().unwrap();
            if self.call(|engine, _| done(engine)) {
                return;
            }
            assert!(
                started.elapsed() < Duration::from_secs(20),
                "waited too long for: {what}"
            );
            std::thread::sleep(Duration::from_millis(15));
        }
    }

    fn wait_state(&self, id: TaskId, state: State) {
        self.wait_for(&format!("{id} to be {state:?}"), |engine| {
            engine.task(id).is_some_and(|task| task.state == state)
        });
    }

    fn pending(&self) -> Vec<ApprovalView> {
        self.call(|engine, _| engine.approvals_pending())
    }

    fn answer(&self, approval: &ApprovalView, decision: ApprovalDecision, scope: ApprovalScope) {
        self.call(|engine, now| engine.answer_approval(now, approval.id, decision, scope))
            .unwrap();
    }

    fn workspace(&self, class: &str) -> PathBuf {
        self.dir.join("workspaces").join(class)
    }

    fn audit(&self, action: &str) -> Vec<Value> {
        self.call(|engine, _| engine.database().audit_after(0, 10_000).unwrap())
            .into_iter()
            .filter(|row| row.action == action)
            .map(|row| serde_json::from_str(&row.detail).unwrap())
            .collect()
    }

    fn everything_written(&self) -> String {
        self.call(|engine, _| {
            let db = engine.database();
            let mut text = String::new();
            for row in db.events_after(0, 100_000).unwrap() {
                text.push_str(&row.body);
            }
            for row in db.audit_after(0, 100_000).unwrap() {
                text.push_str(&row.detail);
            }
            text
        }) + &std::fs::read_to_string(Paths::in_dir(&self.dir).event_file).unwrap_or_default()
    }
}

fn is_planner(request: &ModelRequest) -> bool {
    request.system == prompts::PLANNER_SYSTEM
}

/// The text of the newest tool results the model was sent, joined.
fn last_results(request: &ModelRequest) -> String {
    request
        .messages
        .last()
        .map(|message| {
            message
                .parts
                .iter()
                .filter_map(|part| match part {
                    Part::ToolResult { content, .. } => Some(content.clone()),
                    _ => None,
                })
                .collect::<Vec<_>>()
                .join("\n")
        })
        .unwrap_or_default()
}

/// A model that plans, makes one tool call, and then says what it saw.
fn one_call(name: &'static str, input: Value) -> FakeModel {
    let model = FakeModel::new();
    model.respond_with(move |request| {
        Some(if is_planner(request) {
            Scripted::text("1. Do it\n2. Report")
        } else if request.messages.len() == 1 {
            Scripted::tools(&[("call-1", name, input.clone())])
        } else {
            Scripted::text(&format!("Done. The tool said: {}", last_results(request)))
        })
    });
    model
}

// ---- permission modes ----

#[test]
fn a_read_only_tool_runs_without_asking_and_its_call_has_one_audit_row() {
    let world = World::new(one_call("fs_read", json!({ "path": "notes.txt" })));
    std::fs::create_dir_all(world.workspace("reading")).unwrap();
    std::fs::write(
        world.workspace("reading").join("notes.txt"),
        "the notes say hello\n",
    )
    .unwrap();
    let id = world.agent_task("Read my notes.", "reading");
    world.wait_state(id, State::Succeeded);
    assert!(world.pending().is_empty());
    assert!(
        world.audit("approval.request").is_empty(),
        "nothing was asked"
    );
    let view = world.call(|engine, _| engine.task(id).unwrap());
    assert!(view.summary.unwrap().contains("the notes say hello"));
    let run = world.call(|engine, _| engine.run_view(id).unwrap().unwrap());
    assert_eq!(run.tool_calls.len(), 1);
    let call = &run.tool_calls[0];
    assert_eq!(
        (call.tool.as_str(), call.class.as_str(), call.state.as_str()),
        ("fs_read", "read_only", "done")
    );
    let rows = world.audit("tool.call");
    assert_eq!(rows.len(), 1, "one audit row for the one call");
    assert_eq!(rows[0]["tool"], "fs_read");
    assert_eq!(rows[0]["class"], "read_only");
    assert_eq!(rows[0]["arguments"]["path"], "notes.txt");
    assert_eq!(rows[0]["result_ref"], call.id.as_str());
    // The model names come from ADR 0009's defaults, and the run says so.
    assert_eq!(run.model, "claude-sonnet-5-5");
    assert!(run.setting_was_default);
    assert_eq!(
        world.model.models_called(),
        ["claude-opus-5-5", "claude-sonnet-5-5", "claude-sonnet-5-5"]
    );
    assert!(world.call(|engine, _| engine.replay().unwrap() == *engine.orchestrator()));
}

#[test]
fn a_side_effect_tool_waits_for_the_owner_and_runs_on_their_yes() {
    let world = World::new(one_call(
        "fs_write",
        json!({ "path": "out/answer.txt", "content": "forty-two" }),
    ));
    let id = world.agent_task("Write the answer down.", "writing");
    world.wait_state(id, State::NeedsApproval);
    let file = world.workspace("writing").join("out").join("answer.txt");
    assert!(
        !file.exists(),
        "nothing was written before the owner's answer"
    );
    let pending = world.pending();
    assert_eq!(pending.len(), 1);
    assert_eq!(pending[0].tool, "fs_write");
    world.answer(&pending[0], ApprovalDecision::Approve, ApprovalScope::Once);
    world.wait_state(id, State::Succeeded);
    assert_eq!(std::fs::read_to_string(&file).unwrap(), "forty-two");
    let rows = world.audit("tool.call");
    assert_eq!(rows.len(), 1);
    assert_eq!(rows[0]["outcome"], "started");
    assert_eq!(rows[0]["approval_id"], pending[0].id.to_string());
}

// ---- approval violations ----

#[test]
fn no_built_in_side_effect_tool_runs_without_an_approval_or_a_grant() {
    let cases: Vec<(&'static str, Value)> = vec![
        ("fs_write", json!({ "path": "x.txt", "content": "x" })),
        (
            "shell_run",
            json!({ "command": "Set-Content -Path ran.txt -Value ran" }),
        ),
        ("artifact_save", json!({ "path": "keep.txt" })),
        ("memory_write", json!({ "title": "t", "body": "b" })),
        (
            "worker_dispatch",
            json!({ "parts": [{ "goal": "g", "command": "echo hi" }] }),
        ),
    ];
    for (tool, input) in cases {
        let world = World::new(one_call(tool, input));
        std::fs::create_dir_all(world.workspace("guarded")).unwrap();
        std::fs::write(world.workspace("guarded").join("keep.txt"), "keep").unwrap();
        let id = world.agent_task("Try it.", "guarded");
        world.wait_state(id, State::NeedsApproval);
        // Give the run time to do what it should not.
        for _ in 0..10 {
            world.runtime.tick().unwrap();
            std::thread::sleep(Duration::from_millis(20));
        }
        assert_eq!(world.state(id), State::NeedsApproval, "{tool}");
        assert!(!world.workspace("guarded").join("x.txt").exists(), "{tool}");
        assert!(
            !world.workspace("guarded").join("ran.txt").exists(),
            "{tool}"
        );
        let (memory, children, files) = world.call(|engine, _| {
            (
                engine.memory_entries().unwrap().len(),
                engine.tasks().len(),
                engine.task_artifacts(id).unwrap().len(),
            )
        });
        assert_eq!((memory, children, files), (0, 1, 0), "{tool}");
        let rows = world.audit("tool.call");
        assert!(
            rows.is_empty(),
            "{tool}: a call that never ran is not audited as one: {rows:?}"
        );
        world
            .call(|engine, now| engine.cancel_task(now, id))
            .unwrap();
        world.wait_state(id, State::Canceled);
    }
}

#[test]
fn a_tool_the_owner_makes_read_only_runs_and_one_switched_off_is_refused() {
    let world = World::new(one_call(
        "fs_write",
        json!({ "path": "free.txt", "content": "ok" }),
    ));
    world
        .call(|engine, now| {
            engine.set_tool_class(
                now,
                "fs_write",
                geeg_protocol::messages::ToolClass::ReadOnly,
            )
        })
        .unwrap();
    let id = world.agent_task("Write freely.", "free");
    world.wait_state(id, State::Succeeded);
    assert!(world.workspace("free").join("free.txt").exists());

    let world = World::new(one_call("fs_read", json!({ "path": "a.txt" })));
    world
        .call(|engine, now| engine.set_tool_enabled(now, "fs_read", false))
        .unwrap();
    let id = world.agent_task("Read.", "off");
    world.wait_state(id, State::Succeeded);
    let run = world.call(|engine, _| engine.run_view(id).unwrap().unwrap());
    // A switched-off tool is not offered to a new run at all.
    assert!(run.tool_calls.iter().all(|call| call.state != "done"));
}

// ---- grants ----

/// A model that writes two files in one run, one after the other.
fn two_writes() -> FakeModel {
    let model = FakeModel::new();
    model.respond_with(|request| {
        Some(if is_planner(request) {
            Scripted::text("1. Write twice")
        } else {
            match request.messages.len() {
                1 => Scripted::tools(&[(
                    "w1",
                    "fs_write",
                    json!({ "path": "one.txt", "content": "1" }),
                )]),
                3 => Scripted::tools(&[(
                    "w2",
                    "fs_write",
                    json!({ "path": "two.txt", "content": "2" }),
                )]),
                _ => Scripted::text("Both written."),
            }
        })
    });
    model
}

#[test]
fn a_grant_for_the_session_covers_the_rest_of_that_run_and_no_other() {
    let world = World::new(two_writes());
    let first = world.agent_task("Write twice.", "notes");
    world.wait_state(first, State::NeedsApproval);
    let pending = world.pending();
    world.answer(
        &pending[0],
        ApprovalDecision::Approve,
        ApprovalScope::Session,
    );
    world.wait_state(first, State::Succeeded);
    assert_eq!(
        world.audit("approval.request").len(),
        1,
        "the second write was covered"
    );
    let grants = world.call(|engine, _| engine.grants().unwrap());
    assert_eq!(grants.len(), 1);
    assert_eq!(grants[0].scope, "session");
    // Another run of the same class asks again.
    let second = world.agent_task("Write twice again.", "notes");
    world.wait_state(second, State::NeedsApproval);
    assert_eq!(world.pending().len(), 1);
}

#[test]
fn a_grant_for_a_task_class_covers_runs_of_that_class_until_it_is_withdrawn() {
    let world = World::new(two_writes());
    let first = world.agent_task("Write twice.", "reports");
    world.wait_state(first, State::NeedsApproval);
    world.answer(
        &world.pending()[0],
        ApprovalDecision::Approve,
        ApprovalScope::TaskClass,
    );
    world.wait_state(first, State::Succeeded);
    let second = world.agent_task("Write twice more.", "reports");
    world.wait_state(second, State::Succeeded);
    assert_eq!(
        world.audit("approval.request").len(),
        1,
        "the class's grant covered the second run"
    );
    // Another class asks.
    let other = world.agent_task("Write elsewhere.", "letters");
    world.wait_state(other, State::NeedsApproval);
    world
        .call(|engine, now| engine.cancel_task(now, other))
        .unwrap();
    // Withdrawn, it covers nothing.
    let grant = world.call(|engine, _| engine.grants().unwrap())[0]
        .id
        .clone();
    world
        .call(|engine, now| engine.withdraw_grant(now, &grant))
        .unwrap();
    let third = world.agent_task("Write once more.", "reports");
    world.wait_state(third, State::NeedsApproval);
    assert!(!world.audit("grant.withdraw").is_empty());
}

#[test]
fn a_request_left_unanswered_counts_as_denied_and_the_tool_does_not_run() {
    let world = World::with_approval_ms(
        one_call("fs_write", json!({ "path": "late.txt", "content": "late" })),
        2_000,
    );
    let id = world.agent_task("Write late.", "late");
    world.wait_state(id, State::NeedsApproval);
    world.wait_state(id, State::Failed);
    let error = world.call(|engine, _| engine.task(id).unwrap().error.unwrap());
    assert_eq!(error.code, ErrorCode::ApprovalExpired);
    assert!(!world.workspace("late").join("late.txt").exists());
}

// ---- audit and redaction ----

#[test]
fn a_fake_key_in_a_tool_calls_arguments_appears_nowhere_that_is_kept() {
    let key = fake_key();
    let world = World::new(one_call(
        "fs_write",
        json!({ "path": "k.txt", "content": format!("key={key}") }),
    ));
    let id = world.agent_task("Keep this.", "secret");
    world.wait_state(id, State::NeedsApproval);
    let pending = world.pending();
    assert!(
        !serde_json::to_string(&pending[0].arguments)
            .unwrap()
            .contains(&key)
    );
    world.answer(&pending[0], ApprovalDecision::Approve, ApprovalScope::Once);
    world.wait_state(id, State::Succeeded);
    let run = world.call(|engine, _| engine.run_view(id).unwrap().unwrap());
    assert!(!serde_json::to_string(&run).unwrap().contains(&key));
    assert!(!world.everything_written().contains(&key));
}

// ---- the shell ----

#[test]
fn the_approval_card_for_a_command_warns_of_a_path_outside_the_workspace() {
    let world = World::new(one_call(
        "shell_run",
        json!({ "command": r"Get-Content C:\Windows\win.ini" }),
    ));
    let id = world.agent_task("Look at a file.", "shell");
    world.wait_state(id, State::NeedsApproval);
    let warnings = world.pending()[0].warnings.join(" | ");
    assert!(warnings.contains("outside the workspace"), "{warnings}");
    assert!(warnings.contains("No sandbox"), "{warnings}");
}

// ---- the loop through the core ----

#[test]
fn a_run_waiting_for_the_owner_goes_on_after_a_restart() {
    let mut world = World::new(one_call(
        "fs_write",
        json!({ "path": "after.txt", "content": "after the restart" }),
    ));
    let id = world.agent_task("Write after a restart.", "restart");
    world.wait_state(id, State::NeedsApproval);
    world.restart();
    assert_eq!(
        world.state(id),
        State::NeedsApproval,
        "the task and its request are kept"
    );
    let pending = world.pending();
    assert_eq!(pending.len(), 1);
    world.answer(&pending[0], ApprovalDecision::Approve, ApprovalScope::Once);
    world.wait_state(id, State::Succeeded);
    assert_eq!(
        std::fs::read_to_string(world.workspace("restart").join("after.txt")).unwrap(),
        "after the restart"
    );
    let run = world.call(|engine, _| engine.run_view(id).unwrap().unwrap());
    assert_eq!(run.attempt, 1, "the same run went on");
    assert_eq!(
        run.steps.iter().filter(|step| step.kind == "plan").count(),
        1,
        "no second plan"
    );
}

#[test]
fn a_side_effect_that_was_running_when_the_app_stopped_is_not_run_again() {
    let mut world = World::new(one_call(
        "shell_run",
        json!({ "command": "Start-Sleep -Seconds 8; Set-Content -Path slow.txt -Value done" }),
    ));
    let id = world.agent_task("Run something slow.", "slow");
    world.wait_state(id, State::NeedsApproval);
    world.answer(
        &world.pending()[0],
        ApprovalDecision::Approve,
        ApprovalScope::Once,
    );
    world.wait_for("the command to start", |engine| {
        engine
            .run_view(id)
            .ok()
            .flatten()
            .is_some_and(|run| run.tool_calls.iter().any(|call| call.state == "running"))
    });
    world.restart();
    world.wait_state(id, State::Blocked);
    let error = world.call(|engine, _| engine.task(id).unwrap().error.unwrap());
    assert!(error.message.contains("not run again"), "{}", error.message);
    let run = world.call(|engine, _| engine.run_view(id).unwrap().unwrap());
    assert!(
        run.tool_calls
            .iter()
            .any(|call| call.state == "interrupted")
    );
}

#[test]
fn a_cancel_from_the_owner_stops_the_run_and_its_tool_never_runs() {
    let world = World::new(one_call(
        "fs_write",
        json!({ "path": "never.txt", "content": "x" }),
    ));
    let id = world.agent_task("Write, maybe.", "cancel");
    world.wait_state(id, State::NeedsApproval);
    world
        .call(|engine, now| engine.cancel_task(now, id))
        .unwrap();
    world.wait_state(id, State::Canceled);
    for _ in 0..10 {
        world.runtime.tick().unwrap();
        std::thread::sleep(Duration::from_millis(20));
    }
    assert!(!world.workspace("cancel").join("never.txt").exists());
}

#[test]
fn spend_past_the_daily_cap_asks_the_owner_first() {
    let world = World::new(one_call("fs_read", json!({ "path": "none.txt" })));
    world
        .call(|engine, now| {
            let mut settings: AgentSettings = engine.agent_settings();
            settings
                .daily_caps
                .insert(geeg_model_gateway::Provider::Anthropic, 1);
            engine.set_agent_settings(now, settings)
        })
        .unwrap();
    let id = world.agent_task("Spend a little.", "spend");
    world.wait_state(id, State::NeedsApproval);
    let pending = world.pending();
    assert_eq!(pending[0].tool, "spend_anthropic");
    assert!(
        world.model.calls().is_empty(),
        "no call before the owner's answer"
    );
    world.answer(
        &pending[0],
        ApprovalDecision::Approve,
        ApprovalScope::Session,
    );
    world.wait_state(id, State::Succeeded);
    assert_eq!(
        world.audit("approval.request").len(),
        1,
        "the session's grant covered the rest"
    );
    let spent = world.call(|engine, now| engine.spend_today(now).unwrap());
    assert!(spent.today_micros["anthropic"] > 0);
}

#[test]
fn a_missing_model_fails_the_task_and_no_other_model_is_called() {
    let model = one_call("fs_read", json!({ "path": "x" }));
    model.make_unavailable("claude-sonnet-5-5");
    let world = World::new(model);
    let id = world.agent_task("Anything.", "missing");
    world.wait_state(id, State::Failed);
    let error = world.call(|engine, _| engine.task(id).unwrap().error.unwrap());
    assert_eq!(error.code, ErrorCode::ModelUnavailable);
    assert!(error.message.contains("claude-sonnet-5-5"));
    assert_eq!(
        world.model.models_called(),
        ["claude-opus-5-5", "claude-sonnet-5-5"]
    );
}

#[test]
fn a_subagent_can_start_one_more_and_that_one_none() {
    // Each run, by its depth: depth 0 and 1 start a subagent and collect it; depth 2 tries and
    // is refused, because it was never given the tool.
    let model = FakeModel::new();
    model.respond_with(|request| {
        if is_planner(request) {
            return Some(Scripted::text("1. Delegate"));
        }
        let depth = if request.system.contains("Depth: 2") {
            2
        } else if request.system.contains("Depth: 1") {
            1
        } else {
            0
        };
        let results = last_results(request);
        Some(match request.messages.len() {
            1 => Scripted::tools(&[(
                "s",
                "agent_spawn",
                json!({ "brief": format!("Work at depth {}.", depth + 1) }),
            )]),
            3 if depth == 2 => Scripted::text(&format!("Depth 2 says: {results}")),
            3 => {
                let id = results
                    .split_whitespace()
                    .find_map(|word| Uuid::parse_str(word.trim_end_matches('.')).ok())
                    .expect("the subagent's id");
                Scripted::tools(&[(
                    "c",
                    "agent_collect",
                    json!({ "task_ids": [id.to_string()] }),
                )])
            }
            _ => Scripted::text(&format!("Depth {depth} collected: {results}")),
        })
    });
    let world = World::new(model);
    let id = world.agent_task("Delegate as deep as you can.", "deep");
    world.wait_state(id, State::Succeeded);
    let summary = world.call(|engine, _| engine.task(id).unwrap().summary.unwrap());
    // A run at depth 2 is not given the tool that starts a subagent at all.
    assert!(
        summary.contains("agent_spawn was not given to this run"),
        "{summary}"
    );
    let tasks = world.call(|engine, _| engine.tasks());
    assert_eq!(tasks.len(), 3, "the task, its subagent, and that one's");
    let depths: Vec<u32> = tasks
        .iter()
        .map(|task| world.call(|engine, _| engine.run_view(task.id).unwrap().unwrap().depth))
        .collect();
    assert_eq!(depths, [0, 1, 2]);
    assert!(world.call(|engine, _| engine.replay().unwrap() == *engine.orchestrator()));
}

#[test]
fn work_for_phones_is_a_child_task_with_the_parents_sensitivity_and_is_collected() {
    let model = FakeModel::new();
    model.respond_with(|request| {
        if is_planner(request) {
            return Some(Scripted::text("1. Dispatch"));
        }
        let results = last_results(request);
        Some(match request.messages.len() {
            1 => Scripted::tools(&[(
                "d",
                "worker_dispatch",
                json!({ "parts": [{ "goal": "say hi", "command": "echo hi" }] }),
            )]),
            3 => {
                let id = results
                    .split(|c: char| c.is_whitespace() || c == ',' || c == ':')
                    .find_map(|word| Uuid::parse_str(word.trim_end_matches('.')).ok())
                    .expect("the child's id");
                Scripted::tools(&[(
                    "c",
                    "worker_collect",
                    json!({ "task_ids": [id.to_string()] }),
                )])
            }
            _ => Scripted::text(&format!("Collected: {results}")),
        })
    });
    let world = World::new(model);
    let id = world.agent_task("Fan out.", "fan");
    world.wait_state(id, State::NeedsApproval);
    world.answer(
        &world.pending()[0],
        ApprovalDecision::Approve,
        ApprovalScope::Once,
    );
    world.wait_state(id, State::Succeeded);
    let tasks = world.call(|engine, _| engine.tasks());
    assert_eq!(tasks.len(), 2);
    let child = &tasks[1];
    assert_eq!(child.parent_task_id, Some(id));
    assert_eq!(
        child.sensitivity, tasks[0].sensitivity,
        "a personal task's work stays personal"
    );
    // No phone can run it here: it fails, and the run says so.
    assert_eq!(child.state, State::Failed);
    let summary = world.call(|engine, _| engine.task(id).unwrap().summary.unwrap());
    assert!(summary.contains("failed"), "{summary}");
}

// ---- found by the review ----

/// The text of the first message: the task, as the run was given it.
fn goal_of(request: &ModelRequest) -> String {
    request
        .messages
        .first()
        .map(geeg_model_gateway::Message::text)
        .unwrap_or_default()
}

fn set_cap(world: &World, micros: u64) {
    world
        .call(|engine, now| {
            let mut settings: AgentSettings = engine.agent_settings();
            settings
                .daily_caps
                .insert(geeg_model_gateway::Provider::Anthropic, micros);
            engine.set_agent_settings(now, settings)
        })
        .unwrap();
}

#[test]
fn a_call_on_its_way_counts_against_the_cap_when_another_run_checks() {
    // The first run's planner call is held open; the second run checks the cap meanwhile. The
    // cap leaves room for one planner call at its worst, not for two.
    let gate = Arc::new((std::sync::Mutex::new(false), std::sync::Condvar::new()));
    let entered = Arc::new(std::sync::atomic::AtomicBool::new(false));
    let model = FakeModel::new();
    let (held, seen) = (gate.clone(), entered.clone());
    model.respond_with(move |request| {
        if is_planner(request) && goal_of(request).contains("First") {
            seen.store(true, Ordering::SeqCst);
            let (open, signal) = &*held;
            let mut open = open.lock().unwrap();
            while !*open {
                open = signal.wait(open).unwrap();
            }
        }
        Some(if is_planner(request) {
            Scripted::text("1. Answer")
        } else {
            Scripted::text("Done.")
        })
    });
    let world = World::new(model);
    // With a cap of one micro-dollar the first run asks, and its request says what its planner
    // call may cost at worst.
    set_cap(&world, 1);
    let first = world.agent_task("First task.", "cap-a");
    world.wait_for("the first run to ask", |engine| {
        engine
            .approvals_pending()
            .iter()
            .any(|approval| approval.task_id == first)
    });
    let ask = world
        .pending()
        .into_iter()
        .find(|a| a.task_id == first)
        .unwrap();
    let worst = ask.arguments["estimate_micros"].as_u64().unwrap();
    world.answer(&ask, ApprovalDecision::Approve, ApprovalScope::Session);
    world.wait_for("the first planner call to be on its way", |_| {
        entered.load(Ordering::SeqCst)
    });
    set_cap(&world, worst + worst / 2);
    let second = world.agent_task("Second task.", "cap-b");
    world.wait_for("the second run to ask about the cap", |engine| {
        engine
            .approvals_pending()
            .iter()
            .any(|approval| approval.task_id == second && approval.tool == "spend_anthropic")
    });
    let (open, signal) = &*gate;
    *open.lock().unwrap() = true;
    signal.notify_all();
    world.wait_state(first, State::Succeeded);
    let ask = world
        .pending()
        .into_iter()
        .find(|approval| approval.task_id == second)
        .unwrap();
    world.answer(&ask, ApprovalDecision::Approve, ApprovalScope::Session);
    world.wait_state(second, State::Succeeded);
}

#[test]
fn subagents_together_get_no_more_than_the_task_has_left() {
    // The subagents wait in their first call until the test lets them go, so all of them hold
    // their budgets while the task starts the next.
    let gate = Arc::new((std::sync::Mutex::new(false), std::sync::Condvar::new()));
    let held = gate.clone();
    let model = FakeModel::new();
    model.respond_with(move |request| {
        // A subagent makes no plan: its first call is its first turn.
        if goal_of(request).contains("Part") {
            let (open, signal) = &*held;
            let mut open = open.lock().unwrap();
            while !*open {
                open = signal.wait(open).unwrap();
            }
        }
        if is_planner(request) {
            return Some(Scripted::text("1. Delegate"));
        }
        Some(
            if goal_of(request).contains("Split the work") && request.messages.len() == 1 {
                Scripted::tools(&[
                    (
                        "s1",
                        "agent_spawn",
                        json!({ "brief": "Part one.", "budget_share": 0.5 }),
                    ),
                    (
                        "s2",
                        "agent_spawn",
                        json!({ "brief": "Part two.", "budget_share": 0.5 }),
                    ),
                    (
                        "s3",
                        "agent_spawn",
                        json!({ "brief": "Part three.", "budget_share": 0.5 }),
                    ),
                    (
                        "s4",
                        "agent_spawn",
                        json!({ "brief": "Part four.", "budget_share": 0.5 }),
                    ),
                ])
            } else if goal_of(request).contains("Split the work") {
                Scripted::text(&format!("Spawned: {}", last_results(request)))
            } else {
                Scripted::text("Part done.")
            },
        )
    });
    let world = World::new(model);
    let id = world.call(|engine, now| {
        engine
            .create_task(
                now,
                NewTask {
                    goal: "Split the work.".to_string(),
                    idempotency_key: Uuid::new_v4().to_string(),
                    kind: Some(TaskKind::Agent),
                    task_class: Some("split".to_string()),
                    budget_usd: Some(10.0),
                    ..NewTask::default()
                },
            )
            .unwrap()
            .task
            .id
    });
    // All four calls are answered: three subagents started, one refused.
    world.wait_for("the four calls to be answered", |engine| {
        engine.run_view(id).unwrap().is_some_and(|run| {
            run.tool_calls.len() == 4 && run.tool_calls.iter().all(|call| call.ended_at.is_some())
        })
    });
    let children: Vec<TaskId> = world.call(|engine, _| {
        engine
            .tasks()
            .into_iter()
            .filter(|task| task.parent_task_id == Some(id))
            .map(|task| task.id)
            .collect()
    });
    world.wait_for("the subagents' runs to exist", |engine| {
        children
            .iter()
            .all(|child| engine.run_view(*child).unwrap().is_some())
    });
    let budgets: Vec<u64> = children
        .iter()
        .map(|child| {
            world.call(|engine, _| {
                engine
                    .run_view(*child)
                    .unwrap()
                    .and_then(|run| run.budget_micros)
                    .unwrap_or(0)
            })
        })
        .collect();
    let given: u64 = budgets.iter().sum();
    let (open, signal) = &*gate;
    *open.lock().unwrap() = true;
    signal.notify_all();
    world.wait_state(id, State::Succeeded);
    // Half of what is left each time: about 5, then 2.5, then 1.25 of the 10 dollars, less what
    // the task spent first. Each used to get half of the whole: 20 dollars for four.
    assert!(
        given <= 10_000_000,
        "subagents were given {given} of a 10,000,000 budget"
    );
    assert!(given > 8_700_000 && given < 8_750_000, "{given}");
    assert_eq!(
        children.len(),
        3,
        "the fourth is refused: three at once at most"
    );
    let summary = world.call(|engine, _| engine.task(id).unwrap().summary.unwrap());
    assert!(summary.contains("subagents going"), "{summary}");
}

#[test]
fn runs_waiting_for_a_place_never_keep_a_subagent_from_starting() {
    // Two places for runs of the owner's own tasks. One run delegates and waits for its
    // subagent; five more tasks wait for a place. Holding their offers used to fill the
    // device, so the subagent was never offered and the delegating run waited for ever.
    let model = FakeModel::new();
    model.respond_with(|request| {
        if is_planner(request) {
            return Some(Scripted::text("1. Go"));
        }
        let goal = goal_of(request);
        let results = last_results(request);
        Some(if goal.contains("Hold") {
            if request.messages.len() == 1 {
                Scripted::tools(&[(
                    "w",
                    "fs_write",
                    json!({ "path": "held.txt", "content": "x" }),
                )])
            } else {
                Scripted::text("Held.")
            }
        } else if goal.contains("Delegate") {
            match request.messages.len() {
                1 => Scripted::tools(&[("s", "agent_spawn", json!({ "brief": "Sub work." }))]),
                3 => {
                    let id = results
                        .split_whitespace()
                        .find_map(|word| Uuid::parse_str(word.trim_end_matches('.')).ok())
                        .expect("the subagent's id");
                    Scripted::tools(&[(
                        "c",
                        "agent_collect",
                        json!({ "task_ids": [id.to_string()] }),
                    )])
                }
                _ => Scripted::text(&format!("Collected: {results}")),
            }
        } else {
            Scripted::text("Sub done.")
        })
    });
    let world = World::new(model);
    let delegate = world.agent_task("Delegate the work.", "delegate");
    for n in 0..5 {
        world.agent_task(&format!("Hold {n}."), &format!("hold-{n}"));
    }
    world.wait_state(delegate, State::Succeeded);
}

#[test]
fn a_collect_tool_the_owner_made_a_side_effect_waits_for_the_owner() {
    let model = one_call(
        "agent_collect",
        json!({ "task_ids": [Uuid::new_v4().to_string()] }),
    );
    let world = World::new(model);
    world
        .call(|engine, now| engine.set_tool_class(now, "agent_collect", ToolClass::SideEffect))
        .unwrap();
    let id = world.agent_task("Collect.", "collect");
    world.wait_state(id, State::NeedsApproval);
    assert_eq!(world.pending()[0].tool, "agent_collect");
}

#[test]
fn a_side_effect_call_too_large_to_show_is_an_error_the_model_can_work_with() {
    let content = "x".repeat(70 * 1024);
    let world = World::new(one_call(
        "fs_write",
        json!({ "path": "big.txt", "content": content }),
    ));
    let id = world.agent_task("Write a big file.", "big");
    world.wait_state(id, State::Succeeded);
    let summary = world.call(|engine, _| engine.task(id).unwrap().summary.unwrap());
    assert!(summary.contains("64 KiB"), "{summary}");
    assert!(!world.workspace("big").join("big.txt").exists());
    assert!(world.pending().is_empty());
}

#[test]
fn more_runs_at_once_than_the_limit_is_refused() {
    let world = World::new(one_call("fs_read", json!({ "path": "x" })));
    let refused = world.call(|engine, now| {
        let mut settings: AgentSettings = engine.agent_settings();
        settings.max_runs = geeg_core::MAX_RUNS_LIMIT + 1;
        engine.set_agent_settings(now, settings)
    });
    assert!(refused.is_err());
}

#[test]
#[ignore = "a diagnostic, run by hand"]
fn diagnose_a_run() {
    let world = World::new(one_call("fs_read", json!({ "path": "x" })));
    let id = world.agent_task("Diagnose.", "diag");
    for round in 0..15 {
        world.clock.fetch_add(200, Ordering::SeqCst);
        let ticked = world.runtime.tick();
        std::thread::sleep(Duration::from_millis(50));
        let (state, run, stopped) = world.call(|engine, _| {
            (
                engine
                    .task(id)
                    .map(|task| (task.state, task.error.map(|e| e.message), task.device_id)),
                engine
                    .run_view(id)
                    .map(|run| run.map(|run| (run.status, run.steps.len()))),
                engine.stopped().map(str::to_string),
            )
        });
        eprintln!(
            "round {round}: tick={ticked:?} task={state:?} run={run:?} stopped={stopped:?} calls={:?}",
            world.model.models_called()
        );
    }
    let actions: Vec<String> = world
        .call(|engine, _| engine.database().audit_after(0, 1000).unwrap())
        .into_iter()
        .map(|row| format!("{} {}", row.action, row.detail))
        .collect();
    eprintln!("audit: {actions:#?}");
    let events: Vec<String> = world
        .call(|engine, _| engine.database().events_after(0, 1000).unwrap())
        .into_iter()
        .map(|row| {
            format!(
                "{} {}",
                row.kind,
                row.body.chars().take(200).collect::<String>()
            )
        })
        .collect();
    eprintln!("events: {events:#?}");
}
