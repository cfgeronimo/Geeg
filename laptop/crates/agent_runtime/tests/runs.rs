//! The agent loop with the fake model (`docs/TEST_PLAN.md`, section 5, Gate 5): a checkpoint after
//! each step, going on after a restart, cancel between steps, the turn limit, spend past a cap,
//! compaction keeping the full steps, a missing model, and the conversation kept append-only.

use geeg_agent_runtime::{
    Host, Limits, RunState, RunStatus, SpendDecision, StepOutcome, StepRecord, TodoItem,
    ToolOutcome, prompts, step,
};
use geeg_model_gateway::{
    Delta, FakeModel, Message, ModelError, ModelGateway, ModelReply, ModelRequest, Price,
    PriceTable, Role, RoleSetting, Scripted, Stop, ToolCall, ToolSpec, Usage, default_role,
};
use geeg_protocol::types::{Millis, TaskId};
use serde_json::{Value, json};
use uuid::Uuid;

/// A host that records everything, with the fake model behind it.
struct TestHost {
    model: FakeModel,
    prices: PriceTable,
    now: Millis,
    cancel_after_steps: Option<u32>,
    spend: Box<dyn FnMut(Role, u64) -> SpendDecision>,
    tool: Box<dyn FnMut(&ToolCall) -> ToolOutcome>,
    checkpoints: Vec<(RunState, StepRecord)>,
    tools_called: Vec<String>,
    spent: Vec<(Role, u64)>,
    deltas: usize,
}

impl TestHost {
    fn new(model: FakeModel) -> TestHost {
        TestHost {
            model,
            prices: PriceTable::anthropic_2026_12_18(),
            now: 1_000_000,
            cancel_after_steps: None,
            spend: Box::new(|_, _| SpendDecision::Go),
            tool: Box::new(|call| ToolOutcome::Done {
                content: format!("{} done", call.name),
                is_error: false,
            }),
            checkpoints: Vec::new(),
            tools_called: Vec::new(),
            spent: Vec::new(),
            deltas: 0,
        }
    }

    fn kinds(&self) -> Vec<String> {
        self.checkpoints
            .iter()
            .map(|(_, step)| step.kind.clone())
            .collect()
    }
}

impl Host for TestHost {
    fn now(&self) -> Millis {
        self.now
    }

    fn cancelled(&self) -> bool {
        self.cancel_after_steps
            .is_some_and(|steps| self.checkpoints.len() as u32 >= steps)
    }

    fn setting(&self, role: Role) -> (RoleSetting, bool) {
        (default_role(role), true)
    }

    fn price(&self, model: &str) -> Option<Price> {
        self.prices.price(model).cloned()
    }

    fn spend(
        &mut self,
        _run: &RunState,
        role: Role,
        _setting: &RoleSetting,
        estimate: u64,
    ) -> SpendDecision {
        (self.spend)(role, estimate)
    }

    fn model(
        &mut self,
        _run: &RunState,
        _role: Role,
        request: &ModelRequest,
        on_delta: &mut dyn FnMut(Delta),
    ) -> Result<ModelReply, ModelError> {
        self.model.call(request, on_delta, &|| false)
    }

    fn spent(&mut self, _run: &RunState, role: Role, _reply: &ModelReply, cost: u64) {
        self.spent.push((role, cost));
    }

    fn tool(&mut self, _run: &RunState, call: &ToolCall) -> ToolOutcome {
        self.tools_called.push(call.name.clone());
        (self.tool)(call)
    }

    fn checkpoint(&mut self, run: &RunState, step: &StepRecord) -> Result<(), String> {
        self.checkpoints.push((run.clone(), step.clone()));
        Ok(())
    }

    fn delta(&mut self, _run: &RunState, _delta: &Delta) {
        self.deltas += 1;
    }
}

fn spec(name: &str) -> ToolSpec {
    ToolSpec {
        name: name.to_string(),
        description: format!("The {name} tool."),
        input_schema: json!({ "type": "object", "properties": {} }),
    }
}

fn new_run(goal: &str) -> RunState {
    let heading = prompts::heading(Role::Agent, goal);
    RunState {
        run_id: Uuid::new_v4().to_string(),
        task_id: TaskId(Uuid::new_v4()),
        attempt: 1,
        role: Role::Agent,
        setting: default_role(Role::Agent),
        setting_was_default: true,
        depth: 0,
        task_class: "manual".to_string(),
        prompt_version: prompts::PROMPT_VERSION.to_string(),
        task_text: goal.to_string(),
        system: prompts::system(Role::Agent, "C:/ws", "manual", 0),
        tools: vec![spec("fs_read"), spec("todo_update")],
        messages: vec![Message::user_text(prompts::first_message(
            &heading,
            &[],
            &[],
        ))],
        todo: Vec::new(),
        turns: 0,
        usage: Usage::default(),
        cost_micros: 0,
        compactions: 0,
        steps: 0,
        pending: Vec::new(),
        results: Vec::new(),
        planned: false,
        memory_read: Vec::new(),
        memory_given: Vec::new(),
        limits: Limits::default(),
        status: RunStatus::Running,
        started_at: 1_000_000,
    }
}

/// Steps until the run finishes or waits, at most 100 times.
fn run_until_settled(run: &mut RunState, host: &mut TestHost) -> StepOutcome {
    for _ in 0..100 {
        match step(run, host) {
            StepOutcome::Continue => {}
            other => return other,
        }
    }
    panic!("the run did not settle");
}

/// Answers by role: the planner a plan, the compactor a summary; the queue answers the agent.
fn by_role(model: &FakeModel) {
    model.respond_with(|request| {
        if request.system == prompts::PLANNER_SYSTEM {
            Some(Scripted::text("1. Read the notes\n2. Answer the owner"))
        } else if request.system == prompts::COMPACTOR_SYSTEM {
            Some(Scripted::text("The notes were read; they say hello."))
        } else {
            None
        }
    });
}

fn status_code(run: &RunState) -> String {
    match &run.status {
        RunStatus::Failed { code, .. } => code.clone(),
        other => panic!("expected a failure, got {other:?}"),
    }
}

#[test]
fn a_run_plans_uses_a_tool_and_finishes_with_a_checkpoint_after_each_step() {
    let model = FakeModel::new();
    model
        .push(Scripted::text("1. Read the notes\n2. Answer the owner"))
        .push(Scripted::tools(&[(
            "c1",
            "fs_read",
            json!({"path": "notes.txt"}),
        )]))
        .push(Scripted::text("The notes say hello."));
    let mut host = TestHost::new(model.clone());
    let mut run = new_run("Read my notes and tell me what they say.");
    assert_eq!(
        run_until_settled(&mut run, &mut host),
        StepOutcome::Finished
    );
    assert_eq!(run.summary(), Some("The notes say hello."));
    assert_eq!(
        host.kinds(),
        ["plan", "model", "tool", "tools", "model", "end"]
    );
    let numbers: Vec<u32> = host.checkpoints.iter().map(|(_, step)| step.step).collect();
    assert_eq!(numbers, [1, 2, 3, 4, 5, 6]);
    // Each checkpoint holds the state as it was after its step.
    let after_tool = &host.checkpoints[2].0;
    assert_eq!(after_tool.results.len(), 1);
    assert_eq!(after_tool.pending.len(), 1);
    assert_eq!(
        run.todo,
        [
            TodoItem {
                text: "Read the notes".into(),
                done: false
            },
            TodoItem {
                text: "Answer the owner".into(),
                done: false
            }
        ]
    );
    assert!(
        run.messages[0]
            .text()
            .contains("A plan to start from:\n1. Read the notes")
    );
    assert_eq!(
        model.models_called(),
        ["claude-opus-5-5", "claude-sonnet-5-5", "claude-sonnet-5-5"]
    );
    assert_eq!(run.turns, 2);
    assert!(run.cost_micros > 0);
    assert_eq!(host.spent.len(), 3);
    assert!(host.deltas > 0, "the replies' text was streamed");
}

#[test]
fn the_conversation_is_only_ever_added_to_and_the_system_and_tools_stay_the_same() {
    let model = FakeModel::new();
    by_role(&model);
    model
        .push(Scripted::tools(&[("c1", "fs_read", json!({}))]))
        .push(Scripted::tools(&[
            ("c2", "fs_read", json!({})),
            ("c3", "todo_update", json!({"items": []})),
        ]))
        .push(Scripted::text("Done."));
    let mut host = TestHost::new(model.clone());
    let mut run = new_run("Check two files.");
    run_until_settled(&mut run, &mut host);
    let agent_calls: Vec<ModelRequest> = model
        .calls()
        .into_iter()
        .filter(|request| request.system != prompts::PLANNER_SYSTEM)
        .collect();
    assert_eq!(agent_calls.len(), 3);
    for pair in agent_calls.windows(2) {
        assert_eq!(pair[0].system, pair[1].system);
        assert_eq!(pair[0].tools, pair[1].tools);
        assert!(
            pair[1].messages.starts_with(&pair[0].messages),
            "a request repeats the one before it, then adds"
        );
    }
    // Both results of one reply went back in one message.
    let last = &agent_calls[2].messages;
    let results = last.last().unwrap();
    assert_eq!(results.parts.len(), 2);
}

#[test]
fn a_run_goes_on_from_its_last_checkpoint_and_does_not_repeat_a_call() {
    let model = FakeModel::new();
    model
        .push(Scripted::text("1. Do it"))
        .push(Scripted::tools(&[
            ("c1", "fs_read", json!({})),
            ("c2", "fs_read", json!({})),
        ]));
    let mut host = TestHost::new(model.clone());
    let mut run = new_run("Look twice.");
    // The plan, the reply, the first of its two tool calls: then the process stops.
    for _ in 0..3 {
        assert_eq!(step(&mut run, &mut host), StepOutcome::Continue);
    }
    let saved = host.checkpoints.last().unwrap().0.clone();
    assert_eq!(host.tools_called, ["fs_read"]);

    // A new process reads the checkpoint and goes on.
    let fresh = FakeModel::new();
    fresh.push(Scripted::text("Looked twice."));
    let mut later = TestHost::new(fresh.clone());
    let mut resumed = saved;
    assert_eq!(
        run_until_settled(&mut resumed, &mut later),
        StepOutcome::Finished
    );
    assert_eq!(
        later.tools_called,
        ["fs_read"],
        "only the call that had no result yet"
    );
    assert_eq!(later.kinds(), ["tool", "tools", "model", "end"]);
    assert_eq!(
        fresh.models_called(),
        ["claude-sonnet-5-5"],
        "no second plan"
    );
    assert_eq!(resumed.summary(), Some("Looked twice."));
}

#[test]
fn a_cancel_is_seen_between_steps() {
    let model = FakeModel::new();
    by_role(&model);
    model.push(Scripted::tools(&[("c1", "fs_read", json!({}))]));
    let mut host = TestHost::new(model.clone());
    host.cancel_after_steps = Some(2);
    let mut run = new_run("Take your time.");
    assert_eq!(
        run_until_settled(&mut run, &mut host),
        StepOutcome::Finished
    );
    assert_eq!(status_code(&run), "canceled");
    assert!(host.tools_called.is_empty(), "nothing ran after the cancel");
    assert_eq!(host.kinds(), ["plan", "model", "end"]);
}

#[test]
fn the_turn_limit_stops_a_run_that_never_finishes() {
    let model = FakeModel::new();
    model.respond_with(|request| {
        Some(if request.system == prompts::PLANNER_SYSTEM {
            Scripted::text("1. Loop")
        } else {
            Scripted::tools(&[("again", "fs_read", json!({}))])
        })
    });
    let mut host = TestHost::new(model.clone());
    let mut run = new_run("Never stop.");
    run.limits.max_turns = 3;
    assert_eq!(
        run_until_settled(&mut run, &mut host),
        StepOutcome::Finished
    );
    assert_eq!(status_code(&run), "budget_exceeded");
    assert_eq!(run.turns, 3);
    assert_eq!(
        model
            .models_called()
            .iter()
            .filter(|m| *m == "claude-sonnet-5-5")
            .count(),
        3
    );
}

#[test]
fn spend_past_a_cap_waits_for_the_owner_and_no_call_is_made_meanwhile() {
    let model = FakeModel::new();
    by_role(&model);
    let mut host = TestHost::new(model.clone());
    let allowed = std::rc::Rc::new(std::cell::Cell::new(false));
    let gate = allowed.clone();
    host.spend = Box::new(move |role, _| {
        if role == Role::Agent && !gate.get() {
            SpendDecision::Waiting
        } else {
            SpendDecision::Go
        }
    });
    let mut run = new_run("Cost something.");
    assert_eq!(run_until_settled(&mut run, &mut host), StepOutcome::Waiting);
    assert_eq!(
        model.models_called(),
        ["claude-opus-5-5"],
        "only the planner, before the cap"
    );
    // The owner said yes.
    allowed.set(true);
    model.push(Scripted::text("Done, at a cost."));
    assert_eq!(
        run_until_settled(&mut run, &mut host),
        StepOutcome::Finished
    );
    assert_eq!(run.summary(), Some("Done, at a cost."));

    // A refusal to spend ends the run.
    let model = FakeModel::new();
    by_role(&model);
    let mut host = TestHost::new(model);
    host.spend = Box::new(|role, _| match role {
        Role::Agent => SpendDecision::Stop {
            code: "budget_exceeded".into(),
            message: "Denied.".into(),
        },
        _ => SpendDecision::Go,
    });
    let mut run = new_run("Cost something.");
    run_until_settled(&mut run, &mut host);
    assert_eq!(status_code(&run), "budget_exceeded");
}

#[test]
fn compaction_replaces_the_conversation_with_a_summary_and_keeps_the_full_steps() {
    let model = FakeModel::new();
    by_role(&model);
    model
        .push(Scripted::Reply {
            parts: vec![
                geeg_model_gateway::Part::Text {
                    text: "A long look at the notes.".repeat(40),
                },
                geeg_model_gateway::Part::ToolCall {
                    id: "c1".into(),
                    name: "fs_read".into(),
                    input: json!({}),
                },
            ],
            stop: Stop::ToolUse,
            usage: Usage {
                input_tokens: 10,
                output_tokens: 10,
                ..Usage::default()
            },
        })
        .push(Scripted::text("Done after the summary."));
    let mut host = TestHost::new(model.clone());
    let mut run = new_run("Read a lot.");
    run.limits.compact_at_tokens = 300;
    assert_eq!(
        run_until_settled(&mut run, &mut host),
        StepOutcome::Finished
    );
    assert_eq!(
        host.kinds(),
        [
            "plan",
            "model",
            "tool",
            "tools",
            "compaction",
            "model",
            "end"
        ]
    );
    assert_eq!(run.compactions, 1);
    let (_, compaction) = &host.checkpoints[4];
    assert_eq!(compaction.body["replaced_messages"], 3);
    assert_eq!(
        compaction.body["summary"],
        "The notes were read; they say hello."
    );
    // The steps before it are kept as they were.
    let (_, first_model) = &host.checkpoints[1];
    assert!(
        first_model.body["text"]
            .as_str()
            .unwrap()
            .starts_with("A long look")
    );
    // The run went on from one message: the task and the summary.
    let last_request = model.calls().last().unwrap().clone();
    assert_eq!(last_request.messages.len(), 1);
    let text = last_request.messages[0].text();
    assert!(
        text.contains("The task:\nRead a lot.") && text.contains("they say hello"),
        "{text}"
    );
    assert!(
        model
            .calls()
            .iter()
            .any(|request| request.model == "claude-haiku-5-5"),
        "the compactor's model"
    );
}

#[test]
fn a_missing_model_fails_the_run_and_no_other_model_is_called() {
    let model = FakeModel::new();
    by_role(&model);
    model.make_unavailable("claude-sonnet-5-5");
    let mut host = TestHost::new(model.clone());
    let mut run = new_run("Anything.");
    assert_eq!(
        run_until_settled(&mut run, &mut host),
        StepOutcome::Finished
    );
    match &run.status {
        RunStatus::Failed {
            code,
            message,
            retryable,
        } => {
            assert_eq!(code, "model_unavailable");
            assert!(!retryable);
            assert!(
                message.contains("claude-sonnet-5-5") && message.contains("Nothing else was tried"),
                "{message}"
            );
        }
        other => panic!("{other:?}"),
    }
    assert_eq!(
        model.models_called(),
        ["claude-opus-5-5", "claude-sonnet-5-5"]
    );

    // The planner's model missing stops the run before anything else.
    let model = FakeModel::new();
    model.make_unavailable("claude-opus-5-5");
    let mut host = TestHost::new(model.clone());
    let mut run = new_run("Anything.");
    run_until_settled(&mut run, &mut host);
    assert_eq!(status_code(&run), "model_unavailable");
    assert_eq!(model.models_called(), ["claude-opus-5-5"]);
}

#[test]
fn a_model_with_no_price_is_not_called() {
    let model = FakeModel::new();
    by_role(&model);
    let mut host = TestHost::new(model.clone());
    let mut run = new_run("Anything.");
    run.setting.model = "claude-unpriced-1".to_string();
    run.planned = true;
    run_until_settled(&mut run, &mut host);
    assert_eq!(status_code(&run), "model_unavailable");
    assert!(model.calls().is_empty());
}

#[test]
fn a_tool_call_that_waits_holds_the_run_and_a_denied_one_ends_it() {
    let model = FakeModel::new();
    by_role(&model);
    model
        .push(Scripted::tools(&[(
            "c1",
            "fs_write",
            json!({"path": "a.txt", "content": "x"}),
        )]))
        .push(Scripted::text("Written."));
    let mut host = TestHost::new(model.clone());
    let answered = std::rc::Rc::new(std::cell::Cell::new(false));
    let seen = answered.clone();
    host.tool = Box::new(move |_| {
        if seen.get() {
            ToolOutcome::Done {
                content: "wrote 1 byte".into(),
                is_error: false,
            }
        } else {
            ToolOutcome::Waiting
        }
    });
    let mut run = new_run("Write a file.");
    assert_eq!(run_until_settled(&mut run, &mut host), StepOutcome::Waiting);
    assert_eq!(model.queued(), 1, "the next reply was not asked for");
    answered.set(true);
    assert_eq!(
        run_until_settled(&mut run, &mut host),
        StepOutcome::Finished
    );
    assert_eq!(run.summary(), Some("Written."));

    let model = FakeModel::new();
    by_role(&model);
    model.push(Scripted::tools(&[(
        "c1",
        "shell_run",
        json!({"command": "echo"}),
    )]));
    let mut host = TestHost::new(model);
    host.tool = Box::new(|_| ToolOutcome::EndRun {
        code: "approval_denied".into(),
        message: "The owner said no to shell_run.".into(),
        retryable: false,
    });
    let mut run = new_run("Run a command.");
    run_until_settled(&mut run, &mut host);
    assert_eq!(status_code(&run), "approval_denied");
}

#[test]
fn a_reply_cut_off_or_declined_ends_the_run_with_the_reason() {
    for (stop, code, words) in [
        (Stop::MaxTokens, "internal", "cut off"),
        (
            Stop::Refusal {
                category: Some("cyber".into()),
                explanation: None,
            },
            "policy_blocked",
            "(cyber)",
        ),
    ] {
        let model = FakeModel::new();
        by_role(&model);
        model.push(Scripted::Reply {
            parts: vec![geeg_model_gateway::Part::Text {
                text: "partial".into(),
            }],
            stop,
            usage: Usage::default(),
        });
        let mut host = TestHost::new(model);
        let mut run = new_run("Anything.");
        run_until_settled(&mut run, &mut host);
        match &run.status {
            RunStatus::Failed {
                code: got,
                message,
                retryable,
            } => {
                assert_eq!(got, code);
                assert!(message.contains(words), "{message}");
                assert!(!retryable);
            }
            other => panic!("{other:?}"),
        }
    }
}

#[test]
fn a_run_past_its_deadline_stops() {
    let model = FakeModel::new();
    by_role(&model);
    let mut host = TestHost::new(model.clone());
    let mut run = new_run("Anything.");
    run.limits.deadline_at = Some(host.now);
    run_until_settled(&mut run, &mut host);
    assert_eq!(status_code(&run), "deadline_exceeded");
    assert!(model.calls().is_empty());
}

#[test]
fn the_todo_list_follows_todo_update_and_a_subagent_makes_no_plan() {
    let model = FakeModel::new();
    model
        .push(Scripted::tools(&[(
            "t1",
            "todo_update",
            json!({"items": [{"text": "Read", "done": true}, {"text": "Report", "done": false}]}),
        )]))
        .push(Scripted::text("Reported."));
    let mut host = TestHost::new(model.clone());
    let mut run = new_run("Report.");
    run.role = Role::Subagent;
    run.depth = 1;
    run.setting = default_role(Role::Subagent);
    run_until_settled(&mut run, &mut host);
    assert_eq!(run.todo.len(), 2);
    assert!(run.todo[0].done && !run.todo[1].done);
    assert!(
        !model
            .calls()
            .iter()
            .any(|request| request.system == prompts::PLANNER_SYSTEM),
        "a subagent works from its brief"
    );
    let parsed: Vec<String> = prompts::parse_plan("Here:\n1. a\n2) b\n- c\n* d\nplain")
        .into_iter()
        .map(|item| item.text)
        .collect();
    assert_eq!(parsed, ["a", "b", "c", "d"]);
    let _: Value = json!(null);
}
