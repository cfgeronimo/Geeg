//! The loop of a run, one step at a time (`docs/ARCHITECTURE.md`, section 9).
//!
//! A step is one of: the planner's first todo list; one call of the run's own model; one tool
//! call of the last reply; the results of a reply's tool calls going back as one message; or a
//! compaction. After each, the state is written. The loop stops for a limit (turns, budget,
//! deadline, cancel), when the model is done, or while the owner or child tasks are waited for.
//!
//! Everything outside the run goes through a [`Host`]: models, prices and spend, tools with their
//! approvals, and the database. The core is the real host; tests use their own.

use geeg_model_gateway::{
    Delta, Message, ModelError, ModelReply, ModelRequest, Part, Price, Role, RoleSetting, Speaker,
    Stop, ToolCall, estimate_prompt_tokens,
};
use geeg_protocol::types::Millis;
use serde_json::{Value, json};

use crate::prompts;
use crate::state::{RunState, RunStatus, StepRecord};

/// What became of a tool call.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum ToolOutcome {
    /// It ran, or was refused for a reason the model may hear: its result goes back.
    Done { content: String, is_error: bool },
    /// It waits for the owner's answer or for child tasks. Step again when told.
    Waiting,
    /// The run cannot go on, for instance after a denied approval (ADR 0010, point 11).
    EndRun {
        code: String,
        message: String,
        retryable: bool,
    },
}

/// Whether a model call may be made, as far as money goes.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum SpendDecision {
    Go,
    /// Past the task's budget or the provider's daily cap: the owner was asked.
    Waiting,
    Stop {
        code: String,
        message: String,
    },
}

/// What a step came to.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum StepOutcome {
    /// Step again.
    Continue,
    /// Waiting for the owner or for child tasks.
    Waiting,
    /// The run is over; its status says how.
    Finished,
}

/// Everything outside the run.
pub trait Host {
    fn now(&self) -> Millis;
    fn cancelled(&self) -> bool;
    /// The model a helper role uses, and whether it is the default.
    fn setting(&self, role: Role) -> (RoleSetting, bool);
    fn price(&self, model: &str) -> Option<Price>;
    /// Whether a call that may cost `estimate_micros` may go now.
    fn spend(
        &mut self,
        run: &RunState,
        role: Role,
        setting: &RoleSetting,
        estimate_micros: u64,
    ) -> SpendDecision;
    fn model(
        &mut self,
        run: &RunState,
        role: Role,
        request: &ModelRequest,
        on_delta: &mut dyn FnMut(Delta),
    ) -> Result<ModelReply, ModelError>;
    /// Records what a call cost.
    fn spent(&mut self, run: &RunState, role: Role, reply: &ModelReply, cost_micros: u64);
    /// Runs one tool call, asking the owner first where that is needed.
    fn tool(&mut self, run: &RunState, call: &ToolCall) -> ToolOutcome;
    /// Writes the state and the step. An error stops the run where it is.
    fn checkpoint(&mut self, run: &RunState, step: &StepRecord) -> Result<(), String>;
    /// A piece of a reply while it arrives, for the run view.
    fn delta(&mut self, _run: &RunState, _delta: &Delta) {}
}

fn fail(run: &mut RunState, code: &str, message: impl Into<String>, retryable: bool) {
    run.status = RunStatus::Failed {
        code: code.to_string(),
        message: message.into(),
        retryable,
    };
}

/// Records a step and writes the state. When writing fails the run stops, and says so.
fn record(run: &mut RunState, host: &mut dyn Host, kind: &str, body: Value) -> bool {
    run.steps += 1;
    let step = StepRecord {
        step: run.steps,
        at: host.now(),
        kind: kind.to_string(),
        body,
    };
    match host.checkpoint(run, &step) {
        Ok(()) => true,
        Err(why) => {
            fail(
                run,
                "internal",
                format!("The run's state could not be written: {why}"),
                true,
            );
            false
        }
    }
}

/// Ends the run with its status, and records it.
fn end(run: &mut RunState, host: &mut dyn Host) -> StepOutcome {
    let body = json!({ "status": run.status });
    record(run, host, "end", body);
    StepOutcome::Finished
}

/// Does the next step of the run.
pub fn step(run: &mut RunState, host: &mut dyn Host) -> StepOutcome {
    if run.status.is_over() {
        return StepOutcome::Finished;
    }
    if host.cancelled() {
        fail(run, "canceled", "The run was canceled.", false);
        return end(run, host);
    }
    if run.limits.deadline_at.is_some_and(|at| host.now() >= at) {
        fail(run, "deadline_exceeded", "The run ran out of time.", false);
        return end(run, host);
    }
    if !run.pending.is_empty() {
        return tool_step(run, host);
    }
    if !run.planned {
        return plan_step(run, host);
    }
    if run.turns >= run.limits.max_turns {
        fail(
            run,
            "budget_exceeded",
            format!(
                "The run reached its limit of {} model calls.",
                run.limits.max_turns
            ),
            false,
        );
        return end(run, host);
    }
    let request = request_of(run);
    if run.messages.len() > 1 && estimate_prompt_tokens(&request) > run.limits.compact_at_tokens {
        return compaction_step(run, host);
    }
    model_step(run, host, request)
}

fn request_of(run: &RunState) -> ModelRequest {
    ModelRequest {
        provider: run.setting.provider,
        model: run.setting.model.clone(),
        effort: run.setting.effort,
        max_tokens: run.setting.max_tokens,
        system: run.system.clone(),
        messages: run.messages.clone(),
        tools: run.tools.clone(),
    }
}

/// Asks the host about money, then calls the model. `None` when the run must wait or stop; the
/// status says which.
fn call(
    run: &mut RunState,
    host: &mut dyn Host,
    role: Role,
    setting: &RoleSetting,
    request: &ModelRequest,
) -> Result<ModelReply, StepOutcome> {
    let Some(price) = host.price(&setting.model) else {
        fail(
            run,
            "model_unavailable",
            format!(
                "No price is set for the model {}, so its spend cannot be checked. Set one in Settings.",
                setting.model
            ),
            false,
        );
        return Err(end(run, host));
    };
    match host.spend(run, role, setting, price.worst_case_micros(request)) {
        SpendDecision::Go => {}
        SpendDecision::Waiting => return Err(StepOutcome::Waiting),
        SpendDecision::Stop { code, message } => {
            fail(run, &code, message, false);
            return Err(end(run, host));
        }
    }
    let snapshot = run.clone();
    let mut pieces: Vec<Delta> = Vec::new();
    let reply = host.model(&snapshot, role, request, &mut |delta| pieces.push(delta));
    for piece in &pieces {
        host.delta(&snapshot, piece);
    }
    match reply {
        Ok(reply) => {
            let cost = price.cost_micros(&reply.usage);
            run.usage.add(&reply.usage);
            run.cost_micros = run.cost_micros.saturating_add(cost);
            host.spent(run, role, &reply, cost);
            Ok(reply)
        }
        Err(error) => {
            let (code, retryable) = match &error {
                // A model that is not there fails the run, and nothing else is tried (hard
                // rule 17).
                ModelError::Unavailable { .. } | ModelError::NoClient { .. } => {
                    ("model_unavailable", false)
                }
                ModelError::Cancelled => ("canceled", false),
                ModelError::NoKey { .. } | ModelError::Auth { .. } => ("policy_blocked", false),
                other if other.retryable() => ("internal", true),
                _ => ("internal", false),
            };
            let role_name = role.as_str();
            fail(
                run,
                code,
                format!("The {role_name} model {}: {error}", setting.model),
                retryable,
            );
            Err(end(run, host))
        }
    }
}

fn plan_step(run: &mut RunState, host: &mut dyn Host) -> StepOutcome {
    // Only a task of its own gets a plan; a subagent works from its brief.
    if run.role != Role::Agent || run.depth > 0 {
        run.planned = true;
        return StepOutcome::Continue;
    }
    let (setting, default) = host.setting(Role::Planner);
    let request = ModelRequest {
        provider: setting.provider,
        model: setting.model.clone(),
        effort: setting.effort,
        max_tokens: setting.max_tokens.min(4_000),
        system: prompts::PLANNER_SYSTEM.to_string(),
        messages: vec![Message::user_text(run.task_text.clone())],
        tools: Vec::new(),
    };
    let reply = match call(run, host, Role::Planner, &setting, &request) {
        Ok(reply) => reply,
        Err(outcome) => return outcome,
    };
    let text = reply.message.text();
    run.todo = prompts::parse_plan(&text);
    run.planned = true;
    // The plan goes into the run's first message, which no model has seen yet.
    let first = prompts::first_message(&task_heading(run), &run.memory_given, &run.todo);
    match run.messages.first_mut() {
        Some(message) => *message = Message::user_text(first),
        None => run.messages.push(Message::user_text(first)),
    }
    let body = json!({
        "model": reply.model,
        "default": default,
        "todo": run.todo,
        "usage": reply.usage,
    });
    if record(run, host, "plan", body) {
        StepOutcome::Continue
    } else {
        end(run, host)
    }
}

/// How the run's first message names its task.
fn task_heading(run: &RunState) -> String {
    prompts::heading(run.role, &run.task_text)
}

fn model_step(run: &mut RunState, host: &mut dyn Host, request: ModelRequest) -> StepOutcome {
    let setting = run.setting.clone();
    let reply = match call(run, host, run.role, &setting, &request) {
        Ok(reply) => reply,
        Err(outcome) => return outcome,
    };
    run.turns += 1;
    let calls = reply.message.tool_calls();
    run.messages.push(reply.message.clone());
    let body = json!({
        "turn": run.turns,
        "model": reply.model,
        "text": reply.message.text(),
        "thinking": reply.message.parts.iter().filter_map(|part| match part {
            Part::Thinking { text } => Some(text.clone()),
            _ => None,
        }).collect::<Vec<_>>(),
        "tool_calls": calls,
        "stop": reply.stop,
        "usage": reply.usage,
    });
    match reply.stop {
        Stop::ToolUse if !calls.is_empty() => {
            run.pending = calls;
            run.results = Vec::new();
        }
        Stop::EndTurn | Stop::ToolUse => {
            run.status = RunStatus::Done {
                summary: reply.message.text(),
            };
        }
        Stop::MaxTokens => fail(
            run,
            "internal",
            format!(
                "The reply was cut off at {} tokens. Raise the role's limit in Settings.",
                setting.max_tokens
            ),
            false,
        ),
        Stop::Refusal {
            category,
            explanation,
        } => fail(
            run,
            "policy_blocked",
            format!(
                "The model declined{}{}.",
                category.map(|c| format!(" ({c})")).unwrap_or_default(),
                explanation.map(|e| format!(": {e}")).unwrap_or_default()
            ),
            false,
        ),
        Stop::ContextFull => fail(
            run,
            "internal",
            "The conversation no longer fits the model's context.",
            false,
        ),
        Stop::Other { reason } => fail(
            run,
            "internal",
            format!("The reply ended with {reason}."),
            true,
        ),
    }
    if !record(run, host, "model", body) {
        return end(run, host);
    }
    if run.status.is_over() {
        return end(run, host);
    }
    StepOutcome::Continue
}

fn tool_step(run: &mut RunState, host: &mut dyn Host) -> StepOutcome {
    // Calls already answered are not made again, after a restart too.
    let next = run.pending.iter().find(|call| {
        !run.results
            .iter()
            .any(|result| matches!(result, Part::ToolResult { call_id, .. } if *call_id == call.id))
    });
    let Some(call) = next.cloned() else {
        // Every call is answered: the results go back as one message.
        let results = std::mem::take(&mut run.results);
        let count = results.len();
        run.messages.push(Message {
            speaker: Speaker::User,
            parts: results,
            raw: None,
        });
        run.pending.clear();
        return if record(run, host, "tools", json!({ "results": count })) {
            StepOutcome::Continue
        } else {
            end(run, host)
        };
    };
    match host.tool(run, &call) {
        ToolOutcome::Waiting => StepOutcome::Waiting,
        ToolOutcome::EndRun {
            code,
            message,
            retryable,
        } => {
            fail(run, &code, message, retryable);
            end(run, host)
        }
        ToolOutcome::Done { content, is_error } => {
            let body = json!({
                "call_id": call.id,
                "tool": call.name,
                "is_error": is_error,
                "result": content.chars().take(2_000).collect::<String>(),
            });
            if call.name == geeg_tool_registry_names::TODO_UPDATE
                && !is_error
                && let Some(items) = call.input.get("items").and_then(Value::as_array)
            {
                run.todo = items
                    .iter()
                    .filter_map(|item| {
                        Some(crate::state::TodoItem {
                            text: item.get("text")?.as_str()?.chars().take(200).collect(),
                            done: item.get("done").and_then(Value::as_bool).unwrap_or(false),
                        })
                    })
                    .take(30)
                    .collect();
            }
            run.results.push(Part::ToolResult {
                call_id: call.id.clone(),
                content,
                is_error,
            });
            if record(run, host, "tool", body) {
                StepOutcome::Continue
            } else {
                end(run, host)
            }
        }
    }
}

/// The names of tools the runtime itself looks at.
mod geeg_tool_registry_names {
    pub const TODO_UPDATE: &str = "todo_update";
}

fn compaction_step(run: &mut RunState, host: &mut dyn Host) -> StepOutcome {
    let (setting, default) = host.setting(Role::Compactor);
    let transcript = transcript_of(&run.messages);
    let request = ModelRequest {
        provider: setting.provider,
        model: setting.model.clone(),
        effort: setting.effort,
        max_tokens: setting.max_tokens,
        system: prompts::COMPACTOR_SYSTEM.to_string(),
        messages: vec![Message::user_text(prompts::compaction_request(&transcript))],
        tools: Vec::new(),
    };
    let reply = match call(run, host, Role::Compactor, &setting, &request) {
        Ok(reply) => reply,
        Err(outcome) => return outcome,
    };
    let summary = reply.message.text();
    let replaced = run.messages.len();
    // Simple compaction: the whole conversation becomes one message. Nothing older is sent
    // again, so no thinking is replayed outside the conversation that made it. The full steps
    // stay in the database.
    run.messages = vec![Message::user_text(prompts::after_compaction(
        &task_heading(run),
        &summary,
    ))];
    run.compactions += 1;
    let body = json!({
        "model": reply.model,
        "default": default,
        "replaced_messages": replaced,
        "summary": summary,
        "usage": reply.usage,
    });
    if record(run, host, "compaction", body) {
        StepOutcome::Continue
    } else {
        end(run, host)
    }
}

/// The conversation as plain text, for the compactor.
fn transcript_of(messages: &[Message]) -> String {
    let mut out = String::new();
    for message in messages {
        let who = match message.speaker {
            Speaker::User => "user",
            Speaker::Assistant => "assistant",
        };
        for part in &message.parts {
            match part {
                Part::Text { text } => out.push_str(&format!("[{who}] {text}\n")),
                Part::ToolCall { name, input, .. } => {
                    out.push_str(&format!("[{who} calls {name}] {input}\n"));
                }
                Part::ToolResult {
                    content, is_error, ..
                } => {
                    let shown: String = content.chars().take(4_000).collect();
                    let kind = if *is_error {
                        "tool error"
                    } else {
                        "tool result"
                    };
                    out.push_str(&format!("[{kind}] {shown}\n"));
                }
                Part::Thinking { .. } => {}
            }
        }
    }
    out
}
