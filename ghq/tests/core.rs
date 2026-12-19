//! Tests for the room core: manifests, the workspace wall, the screen, the model plug and the
//! agent loop. No network and no real model: models are scripted.

use std::path::PathBuf;
use std::sync::Arc;
use std::sync::atomic::{AtomicU64, Ordering};

use ghq::catalog;
use ghq::model::*;
use ghq::office::*;
use ghq::sandbox;
#[cfg(unix)]
use ghq::sandbox::Sandbox;
use ghq::screen::{EventKind, Screen};
use ghq::spec::*;
use ghq::tools::{self, text_protocol};
use ghq::workspace::{PathRefused, Workspace};
use serde_json::json;

fn temp_dir(name: &str) -> PathBuf {
    static N: AtomicU64 = AtomicU64::new(0);
    let dir = std::env::temp_dir().join(format!(
        "ghq-test-{}-{}-{}",
        std::process::id(),
        name,
        N.fetch_add(1, Ordering::SeqCst)
    ));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();
    dir
}

fn clock() -> Clock {
    let t = Arc::new(AtomicU64::new(1_000));
    Arc::new(move || t.fetch_add(10, Ordering::SeqCst))
}

fn room_spec(id: &str) -> AgentSpec {
    catalog::default_rooms()
        .into_iter()
        .chain([catalog::workshop()])
        .find(|r| r.id == id)
        .expect("room")
}

fn build(spec: AgentSpec, model: Box<dyn ModelPort>, name: &str) -> Office {
    let dir = temp_dir(name);
    let ws = Workspace::open(&dir, spec.workspace).unwrap();
    let screen = Screen::open(&ws.private_dir(), 500, 160).unwrap();
    let board = Board::new(screen, model.info().label);
    let sb = sandbox::for_spec(spec.sandbox);
    Office::new(spec, ws, model, sb, board, clock())
}

fn task(id: &str, goal: &str, sensitivity: Sensitivity) -> TaskPacket {
    TaskPacket {
        id: id.into(),
        goal: goal.into(),
        sensitivity,
        source: "test".into(),
        files: vec![],
        data: None,
        room: None,
        specialty: None,
        max_turns: None,
        parent: None,
        depth: 0,
    }
}

// ---- manifests ----

#[test]
fn every_shipped_room_passes_its_check() {
    let rooms = catalog::default_rooms();
    assert_eq!(rooms.len(), 8, "one agent per worker phone");
    for r in &rooms {
        assert!(r.check().is_empty(), "{}: {:?}", r.id, r.check());
    }
    assert!(catalog::workshop_local().check().is_empty());
    assert!(catalog::workshop().check().is_empty());
    let slots: Vec<u8> = rooms
        .iter()
        .filter_map(|r| match r.placement {
            Placement::Worker { slot } => Some(slot),
            Placement::Laptop => None,
        })
        .collect();
    assert_eq!(slots, (1..=8).collect::<Vec<_>>());
}

#[test]
fn a_bad_manifest_lists_every_problem() {
    let mut r = room_spec("forge");
    r.id = "Bad Id".into();
    r.model.max_output_tokens = 99_999;
    r.tools.retain(|g| g.name != "done");
    r.tools.push(ToolGrant::granted("fs.read"));
    r.style.accent = "orange".into();
    let fields: Vec<&str> = r.check().iter().map(|p| p.field).collect();
    for f in ["id", "model.max_output_tokens", "tools", "style.accent"] {
        assert!(fields.contains(&f), "missing {f} in {fields:?}");
    }
}

#[test]
fn manifests_round_trip_through_files() {
    let dir = temp_dir("catalog");
    let written = catalog::write_defaults(&dir).unwrap();
    assert_eq!(written.len(), 13, "8 agents, 2 alternatives, 3 places");
    // A second run writes nothing, so an edited room is never overwritten.
    assert!(catalog::write_defaults(&dir).unwrap().is_empty());
    let (rooms, problems) = catalog::load_dir(&dir);
    assert!(problems.is_empty(), "{problems:?}");
    assert_eq!(rooms, catalog::default_rooms());
    std::fs::write(dir.join("9-broken.json"), "{ not json").unwrap();
    let (rooms, problems) = catalog::load_dir(&dir);
    assert_eq!(rooms.len(), 8);
    assert_eq!(problems.len(), 1);
}

#[test]
fn worker_rooms_take_work_only() {
    let phone = Placement::Worker { slot: 3 };
    assert!(phone.admits(Sensitivity::Work));
    assert!(!phone.admits(Sensitivity::Personal));
    assert!(Placement::Laptop.admits(Sensitivity::Personal));
}

// ---- workspace ----

#[test]
fn the_workspace_keeps_paths_inside() {
    let dir = temp_dir("ws");
    let ws = Workspace::open(&dir, room_spec("forge").workspace).unwrap();
    assert_eq!(ws.resolve("../x"), Err(PathRefused::LeavesWorkspace));
    assert_eq!(
        ws.resolve("work/../../x"),
        Err(PathRefused::LeavesWorkspace)
    );
    assert_eq!(ws.resolve("/etc/passwd"), Err(PathRefused::Absolute));
    assert_eq!(ws.resolve(".room/screen.jsonl"), Err(PathRefused::Private));
    assert_eq!(ws.resolve(""), Err(PathRefused::Empty));
    assert!(ws.resolve("work/a/b.txt").unwrap().starts_with(ws.root()));
    #[cfg(unix)]
    {
        std::os::unix::fs::symlink("/etc", ws.root().join("work/out")).unwrap();
        assert_eq!(ws.resolve("work/out/passwd"), Err(PathRefused::ThroughLink));
    }
}

#[test]
fn the_workspace_holds_its_limits() {
    let dir = temp_dir("quota");
    let spec = WorkspaceSpec {
        quota_bytes: 1000,
        max_file_bytes: 600,
        max_read_bytes: 256,
    };
    let ws = Workspace::open(&dir, spec).unwrap();
    assert!(ws.write("work/a", &[b'a'; 500]).is_ok());
    let too_big = ws.write("work/b", &[b'b'; 700]).unwrap_err().to_string();
    assert!(too_big.contains("limit for one file"), "{too_big}");
    let over = ws.write("work/c", &[b'c'; 600]).unwrap_err().to_string();
    assert!(over.contains("quota"), "{over}");
    // Replacing a file counts only the difference.
    assert!(ws.write("work/a", &[b'a'; 590]).is_ok());
    let (data, full) = ws.read("work/a").unwrap();
    assert_eq!((data.len(), full), (256, 590));
}

// ---- screen ----

#[test]
fn nothing_moves_without_a_purpose() {
    use ghq::screen::Movement;
    let mut s = Screen::in_memory(3, 40);
    assert!(
        s.record(1, Movement::new(EventKind::ToolCall, "  ", "x"))
            .is_err()
    );
    for i in 0..5 {
        s.record(
            i,
            Movement::new(EventKind::ToolCall, "because", "x").tokens(2),
        )
        .unwrap();
    }
    assert_eq!(s.live().count(), 3, "the live view keeps only the newest");
    assert_eq!(s.last_seq(), 5);
    assert_eq!(s.tokens_total(), 10);
}

#[test]
fn the_screen_log_continues_its_numbering() {
    use ghq::screen::Movement;
    let dir = temp_dir("screen");
    {
        let mut s = Screen::open(&dir, 10, 80).unwrap();
        s.record(1, Movement::new(EventKind::TaskReceived, "a task", "goal"))
            .unwrap();
        s.record(2, Movement::new(EventKind::TaskFinished, "done", "ok"))
            .unwrap();
    }
    let s = Screen::open(&dir, 10, 80).unwrap();
    assert_eq!(s.last_seq(), 2);
    let lines = std::fs::read_to_string(dir.join("screen.jsonl")).unwrap();
    assert_eq!(lines.lines().count(), 2);
}

// ---- tools ----

#[test]
fn the_written_tool_form_parses() {
    let reply = "I will read it.\nCALL fs.read {\"path\": \"inbox/a.txt\"}\n`CALL done {\"summary\":\"ok\"}`\nCALL todo.set not-json";
    let calls = text_protocol::parse(reply, 4);
    assert_eq!(calls.len(), 3);
    assert_eq!(calls[0].name, "fs.read");
    assert_eq!(calls[0].arguments["path"], "inbox/a.txt");
    assert_eq!(calls[0].id, "t4");
    assert_eq!(calls[1].name, "done");
    assert!(calls[2].arguments.get("_unparsed").is_some());
    let teach = text_protocol::instructions(&tools::specs(["fs.read", "done"].into_iter()));
    assert!(teach.contains("CALL <tool> <json>"));
    assert!(
        teach.len() < 400,
        "the teaching text is sent every turn: {} chars",
        teach.len()
    );
}

#[test]
fn edit_needs_text_that_occurs_once() {
    let dir = temp_dir("edit");
    let ws = Workspace::open(&dir, room_spec("forge").workspace).unwrap();
    let sb = sandbox::ProcessSandbox::new(room_spec("forge").sandbox);
    ws.write("work/f.txt", b"a b a").unwrap();
    let twice = tools::run(
        "fs.edit",
        &json!({"path":"work/f.txt","old":"a","new":"c"}),
        &ws,
        &sb,
    );
    assert!(!twice.ok && twice.text.contains("2 times"));
    let once = tools::run(
        "fs.edit",
        &json!({"path":"work/f.txt","old":"b","new":"c"}),
        &ws,
        &sb,
    );
    assert!(once.ok);
    assert_eq!(
        std::fs::read_to_string(ws.root().join("work/f.txt")).unwrap(),
        "a c a"
    );
}

#[cfg(unix)]
#[test]
fn the_process_sandbox_cuts_long_output_and_stops_slow_commands() {
    let dir = temp_dir("sandbox");
    let spec = SandboxSpec {
        kind: SandboxKind::Process,
        wall_seconds: 1,
        max_output_bytes: 300,
        network: NetworkPolicy::Off,
    };
    let sb = sandbox::ProcessSandbox::new(spec);
    let out = sb.run("yes hello | head -c 5000", &dir);
    assert_eq!(out.exit_code, Some(0));
    assert_eq!(out.stdout.len(), 300);
    assert_eq!(out.cut_bytes, 4700);
    let slow = sb.run("sleep 5", &dir);
    assert!(slow.timed_out);
    assert!(slow.millis < 3000);
    // The room program's own secrets do not reach a command.
    // SAFETY of the test: only this test reads this variable.
    let env = sb.run("echo ${GHQ_ANTHROPIC_KEY:-none}", &dir);
    assert_eq!(env.stdout.trim(), "none");
}

#[test]
fn stronger_sandboxes_say_what_is_missing() {
    let mut spec = room_spec("forge").sandbox;
    spec.kind = SandboxKind::Vm;
    let sb = sandbox::for_spec(spec);
    assert!(sb.ready().unwrap_err().contains("hypervisor"));
}

// ---- model adapters ----

struct Canned(serde_json::Value, Vec<(String, serde_json::Value)>);

impl Transport for Canned {
    fn post_json(
        &mut self,
        url: &str,
        _headers: &[(String, String)],
        body: &serde_json::Value,
    ) -> Result<serde_json::Value, ModelError> {
        self.1.push((url.to_owned(), body.clone()));
        Ok(self.0.clone())
    }
}

fn request(messages: Vec<Message>, tools: Vec<ToolSpec>) -> ModelRequest {
    ModelRequest {
        messages,
        tools,
        max_output_tokens: 100,
        temperature_milli: 200,
        thinking: false,
        purpose: "test".into(),
    }
}

#[test]
fn the_openai_adapter_speaks_chat_completions() {
    let mut binding = room_spec("forge").model;
    binding.tool_calls = ToolCallStyle::Native;
    let answer = json!({
        "choices": [{"finish_reason": "tool_calls", "message": {"content": "", "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "fs.read", "arguments": "{\"path\":\"a\"}"}}]}}],
        "usage": {"prompt_tokens": 50, "completion_tokens": 7, "prompt_tokens_details": {"cached_tokens": 40}}
    });
    let mut port = OpenAiCompatible::new(binding, Canned(answer, vec![]));
    let req = request(
        vec![Message::system("s"), Message::user("u")],
        tools::specs(["fs.read"].into_iter()),
    );
    let reply = port.complete(&req).unwrap();
    assert_eq!(reply.tool_calls[0].name, "fs.read");
    assert_eq!(reply.tool_calls[0].arguments["path"], "a");
    assert_eq!(reply.usage.cached_tokens, 40);
    assert_eq!(reply.stop, StopReason::ToolCalls);
    let body = port.body(&req);
    assert_eq!(body["model"], "default");
    assert_eq!(body["tools"][0]["function"]["name"], "fs.read");
    assert_eq!(body["chat_template_kwargs"]["enable_thinking"], false);
}

#[test]
fn the_openai_adapter_reports_a_server_error() {
    let answer = json!({"error": {"message": "model not loaded"}});
    let mut port = OpenAiCompatible::new(room_spec("forge").model, Canned(answer, vec![]));
    let err = port
        .complete(&request(vec![Message::user("u")], vec![]))
        .unwrap_err();
    assert_eq!(err, ModelError::Refused("model not loaded".into()));
}

#[test]
fn the_anthropic_adapter_groups_tool_results_and_maps_names() {
    let binding = room_spec("workshop").model;
    let port = Anthropic::new(binding, Canned(json!({}), vec![]));
    let call = ToolCall {
        id: "u1".into(),
        name: "fs.read".into(),
        arguments: json!({"path": "a"}),
    };
    let call2 = ToolCall {
        id: "u2".into(),
        ..call.clone()
    };
    let req = request(
        vec![
            Message::system("rules"),
            Message::user("task"),
            Message::assistant("", vec![call, call2]),
            Message::tool("u1", "one"),
            Message::tool("u2", "two"),
        ],
        tools::specs(["fs.read", "done"].into_iter()),
    );
    let body = port.body(&req);
    assert_eq!(body["system"][0]["text"], "rules");
    let msgs = body["messages"].as_array().unwrap();
    assert_eq!(msgs.len(), 3, "two tool results in one user message");
    assert_eq!(msgs[2]["content"][1]["tool_use_id"], "u2");
    assert_eq!(body["tools"][0]["name"], "fs__read");
    let reply = parse_anthropic_reply(&json!({
        "content": [{"type": "text", "text": "ok"}, {"type": "tool_use", "id": "x", "name": "fs__read", "input": {"path": "b"}}],
        "stop_reason": "tool_use",
        "usage": {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 90}
    }))
    .unwrap();
    assert_eq!(reply.tool_calls[0].name, "fs.read");
    assert_eq!(reply.usage.input_tokens, 100);
    assert_eq!(reply.usage.cached_tokens, 90);
}

#[test]
fn a_missing_key_fails_clearly_and_nothing_is_sent() {
    let mut binding = room_spec("workshop").model;
    binding.auth_env = Some("GHQ_TEST_KEY_THAT_IS_NOT_SET".into());
    let mut port = Anthropic::new(binding, Canned(json!({}), vec![]));
    let err = port
        .complete(&request(vec![Message::user("u")], vec![]))
        .unwrap_err();
    assert!(err.to_string().contains("GHQ_TEST_KEY_THAT_IS_NOT_SET"));
}

// ---- the agent loop ----

#[test]
fn a_task_runs_to_done_with_native_tools() {
    let model = Scripted::new(4096, ToolCallStyle::Native)
        .call("fs.read", json!({"path": "inbox/spec.md"}))
        .call(
            "fs.write",
            json!({"path": "work/answer.txt", "content": "42"}),
        )
        .call("artifact.save", json!({"path": "work/answer.txt"}))
        .call("done", json!({"summary": "the answer is 42"}));
    let mut spec = room_spec("forge");
    spec.model.tool_calls = ToolCallStyle::Native;
    let mut room = build(spec, Box::new(model), "native");
    let mut t = task("t1", "Answer the question in the spec.", Sensitivity::Work);
    t.files.push(InputFile {
        name: "spec.md".into(),
        content: "What is six times seven?".into(),
    });
    let outcome = room.run(&t, &mut DenyAll);
    assert_eq!(outcome.status, Status::Succeeded, "{}", outcome.summary);
    assert_eq!(outcome.summary, "the answer is 42");
    assert_eq!(outcome.turns, 4);
    assert_eq!(outcome.artifacts.len(), 1);
    assert_eq!(outcome.artifacts[0].bytes, 2);
    assert!(room.workspace().root().join("out/answer.txt").exists());
    let board = room.board();
    let board = board.lock().unwrap();
    let events = board.recent(500);
    assert!(events.iter().all(|e| !e.purpose.trim().is_empty()));
    assert!(events.iter().any(|e| e.kind == EventKind::InputPlaced));
    assert!(events.iter().any(|e| e.kind == EventKind::Checkpoint));
    assert_eq!(board.status.activity, Activity::Succeeded);
    assert_eq!(board.status.tasks_done, 1);
    // The tool result for the read reached the model.
    assert!(
        room.workspace()
            .private_dir()
            .join("checkpoint.json")
            .exists()
    );
}

#[test]
fn a_task_runs_with_the_written_tool_form() {
    let model = Scripted::new(2048, ToolCallStyle::Text)
        .say("Let me look.\nCALL fs.list {\"path\": \"inbox\"}")
        .say("CALL done {\"summary\": \"one file\"}");
    let mut room = build(room_spec("garden"), Box::new(model), "text");
    let mut t = task("t2", "How many inputs?", Sensitivity::Work);
    t.files.push(InputFile {
        name: "a.txt".into(),
        content: "x".into(),
    });
    let outcome = room.run(&t, &mut DenyAll);
    assert_eq!(outcome.status, Status::Succeeded, "{}", outcome.summary);
    assert_eq!(outcome.summary, "one file");
}

#[test]
fn the_written_form_puts_results_back_as_one_message() {
    let model = Scripted::new(2048, ToolCallStyle::Text)
        .say("CALL fs.list {}\nCALL todo.set {\"items\": [\"look\", \"answer\"]}")
        .say("Done: nothing to do.");
    let mut room = build(room_spec("garden"), Box::new(model), "text2");
    let outcome = room.run(&task("t3", "Look around.", Sensitivity::Work), &mut DenyAll);
    assert_eq!(outcome.status, Status::Succeeded);
    assert_eq!(
        outcome.summary, "Done: nothing to do.",
        "a plain answer ends the task"
    );
    let board = room.board();
    assert_eq!(board.lock().unwrap().status.todo, vec!["look", "answer"]);
}

#[test]
fn a_personal_task_never_enters_a_worker_room() {
    let model = Scripted::new(4096, ToolCallStyle::Text).say("should not be asked");
    let mut room = build(room_spec("study"), Box::new(model), "personal");
    let outcome = room.run(
        &task("t4", "My diary says…", Sensitivity::Personal),
        &mut AllowAll,
    );
    assert_eq!(outcome.status, Status::Refused);
    assert_eq!(outcome.turns, 0, "the model was never called");
}

#[test]
fn commands_ask_first_and_a_no_is_respected() {
    let model = Scripted::new(4096, ToolCallStyle::Native)
        .call("shell.run", json!({"command": "echo hi > work/x"}))
        .say("I could not run it.");
    let mut spec = room_spec("forge");
    spec.model.tool_calls = ToolCallStyle::Native;
    let mut room = build(spec, Box::new(model), "deny");
    let outcome = room.run(&task("t5", "Run it.", Sensitivity::Work), &mut DenyAll);
    assert_eq!(outcome.status, Status::Succeeded);
    assert!(!room.workspace().root().join("work/x").exists());
    let board = room.board();
    let kinds: Vec<EventKind> = board
        .lock()
        .unwrap()
        .recent(100)
        .iter()
        .map(|e| e.kind)
        .collect();
    assert!(kinds.contains(&EventKind::ApprovalAsked));
    assert!(kinds.contains(&EventKind::ApprovalAnswered));
}

#[test]
fn a_tool_the_room_lacks_is_refused_to_the_model() {
    let model = Scripted::new(2048, ToolCallStyle::Native)
        .call("shell.run", json!({"command": "ls"}))
        .say("ok");
    let mut spec = room_spec("garden"); // the garden has no shell
    spec.model.tool_calls = ToolCallStyle::Native;
    let mut room = build(spec, Box::new(model), "lacks");
    let outcome = room.run(&task("t6", "List.", Sensitivity::Work), &mut AllowAll);
    assert_eq!(outcome.status, Status::Succeeded);
    let board = room.board();
    let b = board.lock().unwrap();
    assert!(
        b.recent(50)
            .iter()
            .any(|e| e.preview.contains("not a tool in this room"))
    );
}

#[test]
fn a_model_failure_ends_the_task_without_trying_another_model() {
    let model = Scripted::new(4096, ToolCallStyle::Text)
        .fail(ModelError::Unreachable("connection refused".into()));
    let mut room = build(room_spec("lab"), Box::new(model), "fail");
    let outcome = room.run(&task("t7", "Test it.", Sensitivity::Work), &mut DenyAll);
    assert_eq!(outcome.status, Status::Failed);
    assert!(outcome.summary.contains("connection refused"));
    assert_eq!(outcome.model, "scripted");
}

#[test]
fn an_unplugged_room_says_so() {
    let mut room = build(room_spec("lab"), Box::new(Unplugged), "unplugged");
    let outcome = room.run(&task("t8", "Test it.", Sensitivity::Work), &mut DenyAll);
    assert_eq!(outcome.status, Status::Refused);
    assert!(outcome.summary.contains("no model is plugged"));
}

#[test]
fn the_turn_limit_stops_a_task() {
    let mut model = Scripted::new(4096, ToolCallStyle::Text);
    for _ in 0..5 {
        model = model.say("CALL fs.list {}");
    }
    let mut room = build(room_spec("archive"), Box::new(model), "turns");
    let mut t = task("t9", "Loop.", Sensitivity::Work);
    t.max_turns = Some(3);
    let outcome = room.run(&t, &mut DenyAll);
    assert_eq!(outcome.status, Status::Stopped);
    assert_eq!(outcome.turns, 3);
}

#[test]
fn old_tool_results_are_shortened_to_fit_the_context() {
    let mut spec = room_spec("garden");
    spec.limits.max_tool_result_bytes = 1200;
    let mut model = Scripted::new(2048, ToolCallStyle::Text);
    for _ in 0..6 {
        model = model.say("CALL fs.read {\"path\": \"inbox/big.txt\"}");
    }
    model = model.say("CALL done {\"summary\": \"read it\"}");
    let mut room = build(spec, Box::new(model), "fit");
    let mut t = task("t10", "Read the big file.", Sensitivity::Work);
    t.files.push(InputFile {
        name: "big.txt".into(),
        content: "word ".repeat(400),
    });
    let outcome = room.run(&t, &mut DenyAll);
    assert_eq!(outcome.status, Status::Succeeded, "{}", outcome.summary);
    let board = room.board();
    let b = board.lock().unwrap();
    assert!(
        b.recent(500)
            .iter()
            .any(|e| e.kind == EventKind::Trimmed && e.purpose.contains("context window"))
    );
}

#[test]
fn plugging_a_new_model_is_recorded() {
    let mut room = build(room_spec("dock"), Box::new(Unplugged), "plug");
    let label = room.plug(
        Box::new(
            Scripted::new(2048, ToolCallStyle::Text)
                .labelled("stand-in")
                .say("hi"),
        ),
        "the owner swapped the model",
    );
    assert_eq!(label, "stand-in");
    let outcome = room.run(&task("t11", "Say hi.", Sensitivity::Work), &mut DenyAll);
    assert_eq!(outcome.status, Status::Succeeded);
    assert_eq!(outcome.model, "stand-in");
}

// ---- the agent's own free-time choice ----

#[test]
fn an_agent_plans_its_free_time_from_its_memories_in_one_small_call() {
    let menu = ghq::hq::FREE_TIME_MENU;
    let model = Scripted::new(4096, ToolCallStyle::Text)
        .say("PLAN: lift, then read.\nPLACES: Library first, then the gym. Maybe break room.");
    let mut office = build(room_spec("study"), Box::new(model), "free-time");
    let day = office
        .plan_day(menu, "- finished a hard parser task")
        .unwrap();
    assert_eq!(day.plan.as_deref(), Some("lift, then read."));
    assert_eq!(
        day.places,
        vec!["library", "gym", "break_room"],
        "in the order the agent named them"
    );
    let model = Scripted::new(4096, ToolCallStyle::Text).say("PLAN: out.\nPLACES: moon, gym, mars");
    let mut office = build(room_spec("study"), Box::new(model), "free-time-off");
    let day = office.plan_day(menu, "").unwrap();
    assert_eq!(
        (day.places.len(), day.off_menu),
        (1, 2),
        "two names were not on the menu"
    );
    let model = Scripted::new(4096, ToolCallStyle::Text).say("I would rather sleep.");
    let mut office = build(room_spec("study"), Box::new(model), "free-time-none");
    let day = office.plan_day(menu, "").unwrap();
    assert!(
        day.plan.is_none() && day.places.is_empty(),
        "nothing usable, routine stays"
    );
    // A reflection keeps at most two insights, each citing memories that are on the list.
    let model = Scripted::new(4096, ToolCallStyle::Text).say(
        "1, 2: I do best on short tasks.\n- 3: I should read more.\n9: A made-up one.\nno evidence for this one",
    );
    let mut office = build(room_spec("study"), Box::new(model), "reflect");
    let (kept, dropped) = office.reflect("1. a\n2. b\n3. c", 3).unwrap();
    assert_eq!(
        kept,
        vec!["I do best on short tasks.", "I should read more."]
    );
    assert_eq!(dropped, 2);
    let menu = ghq::hq::FREE_TIME_MENU;
    assert_eq!(
        parse_places("my room, then the break-room, then my room", menu),
        vec!["room", "break_room"]
    );
    assert_eq!(
        parse_places("gymnastics", menu),
        Vec::<String>::new(),
        "whole words only"
    );
}

/// Fails once as if the server were down, then answers; keeps every system prompt it saw.
struct Flaky {
    failed: bool,
    systems: Arc<std::sync::Mutex<Vec<String>>>,
}

impl ModelPort for Flaky {
    fn info(&self) -> ModelInfo {
        ModelInfo {
            label: "flaky".into(),
            context_tokens: 4096,
            tool_calls: ToolCallStyle::Text,
        }
    }
    fn complete(&mut self, request: &ModelRequest) -> Result<ModelReply, ModelError> {
        self.systems
            .lock()
            .unwrap()
            .push(request.messages[0].content.clone());
        if !self.failed {
            self.failed = true;
            return Err(ModelError::Unreachable("timed out".into()));
        }
        Ok(ModelReply {
            text: "OK".into(),
            tool_calls: vec![],
            usage: Usage {
                input_tokens: 30,
                output_tokens: 1,
                cached_tokens: 0,
                estimated: false,
            },
            stop: StopReason::Finished,
        })
    }
}

#[test]
fn every_small_call_carries_who_i_am_and_a_passing_outage_is_tried_once_more() {
    let systems = Arc::new(std::sync::Mutex::new(Vec::new()));
    let model = Flaky {
        failed: false,
        systems: systems.clone(),
    };
    let mut office = build(room_spec("forge"), Box::new(model), "identity");
    office.set_identity("You have learned: I like short jobs.".into());
    assert_eq!(office.probe().unwrap(), "OK");
    let seen = systems.lock().unwrap();
    assert_eq!(seen.len(), 2, "one failure, one retry");
    assert!(seen.iter().all(|s| s.contains("I like short jobs.")));
    let report = office.take_call_report().unwrap();
    assert!(report.retried && report.error.is_none());
    assert_eq!((report.tokens_in, report.tokens_out), (30, 1));
    assert!(office.take_call_report().is_none(), "taken once");
}
