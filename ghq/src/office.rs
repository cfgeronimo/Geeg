//! One room at work (`GHQ.md`, section 8).
//!
//! A task enters a room as one synchronized action: the room takes it only when idle, places its
//! inputs, runs the agent loop to an end, and hands back one outcome. Every step goes on the
//! room's screen in order, with the reason it happened.
//!
//! The loop, per turn:
//! 1. Fit the conversation into the model's context, shortening the oldest tool results first.
//! 2. Ask the model for its next step.
//! 3. Run each tool it asked for, after checking the grant and asking the owner where needed.
//! 4. Write a checkpoint.
//!
//! It ends when the model calls `done`, answers without a tool call, or a limit is reached.

use std::sync::{Arc, Mutex};
use std::time::Duration;

use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::model::{
    Message, ModelError, ModelPort, ModelRequest, Role, StopReason, ToolCall, ToolSpec, Usage,
    estimate_tokens,
};
use crate::sandbox::Sandbox;
use crate::screen::{EventKind, Movement, Screen, ScreenEvent, preview};
use crate::spec::{AgentSpec, Sensitivity, ToolCallStyle, ToolClass};
use crate::tools::{self, Effect, text_protocol};
use crate::workspace::{INBOX, Workspace};

/// A task as it arrives, from any source: the rooms console, Geeg, a script.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct TaskPacket {
    /// Unique per task. The sender picks it, so a repeated send is recognised.
    pub id: String,
    /// What to do, in words.
    pub goal: String,
    /// Must be said by the sender. A worker room takes `work` only.
    pub sensitivity: Sensitivity,
    /// Who sent it, such as `console` or `geeg`. Free text; recorded, never trusted for rights.
    pub source: String,
    /// Files to place in `inbox/` before the agent starts.
    #[serde(default)]
    pub files: Vec<InputFile>,
    /// Any structured data from the sender, placed as `inbox/data.json`.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub data: Option<Value>,
    /// Ask for a room by id.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub room: Option<String>,
    /// Or by the kind of work.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub specialty: Option<String>,
    /// Fewer turns than the room's limit, if the sender wants.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub max_turns: Option<u32>,
    /// The task this one was handed on from, if any. Set by GHQ, not by the sender.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub parent: Option<String>,
    /// How many hand-offs led here. Set by GHQ.
    #[serde(default)]
    pub depth: u8,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct InputFile {
    /// A plain path under `inbox/`, such as `spec.md` or `src/main.rs`.
    pub name: String,
    pub content: String,
}

/// How a task ended.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Status {
    Succeeded,
    Failed,
    /// A limit stopped it: turns or tokens.
    Stopped,
    /// The room would not take it, such as personal words sent to a worker room.
    Refused,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Artifact {
    pub name: String,
    pub sha256: String,
    pub bytes: u64,
}

/// The one result of a task.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Outcome {
    pub task: String,
    pub room: String,
    pub model: String,
    pub status: Status,
    /// The model's summary, or why the task did not succeed.
    pub summary: String,
    pub artifacts: Vec<Artifact>,
    pub turns: u32,
    pub usage: Usage,
    pub started_ms: u64,
    pub ended_ms: u64,
    /// The kind of work, for the pay table: the task's specialty, or the agent's first one.
    #[serde(default)]
    pub kind: String,
    /// Tasks this agent handed to others; GHQ sends them when this task ends.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub handoffs: Vec<TaskPacket>,
}

/// What the room is doing, for its screen and its character's animation.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Activity {
    Idle,
    Starting,
    Thinking,
    Reading,
    Typing,
    Running,
    Waiting,
    Succeeded,
    Failed,
}

impl Activity {
    fn for_tool(name: &str) -> Activity {
        match name {
            "fs.read" | "fs.list" | "fs.search" => Activity::Reading,
            "fs.write" | "fs.edit" | "artifact.save" | "todo.set" => Activity::Typing,
            "shell.run" => Activity::Running,
            _ => Activity::Thinking,
        }
    }
}

/// The part of a room anyone may look at while it works.
#[derive(Clone, Debug, Serialize)]
pub struct OfficeStatus {
    pub activity: Activity,
    pub since_ms: u64,
    pub task: Option<String>,
    pub goal: Option<String>,
    pub source: Option<String>,
    pub turn: u32,
    pub todo: Vec<String>,
    /// The last thing the agent said, short.
    pub said: String,
    pub model: String,
    pub tasks_done: u64,
    pub tasks_failed: u64,
    pub tokens_in: u64,
    pub tokens_out: u64,
    pub last_outcome: Option<Outcome>,
}

/// A room's screen and status together, shared between the room and its watchers.
pub struct Board {
    pub screen: Screen,
    pub status: OfficeStatus,
}

pub type SharedBoard = Arc<Mutex<Board>>;

impl Board {
    pub fn new(screen: Screen, model: String) -> SharedBoard {
        Arc::new(Mutex::new(Board {
            screen,
            status: OfficeStatus {
                activity: Activity::Idle,
                since_ms: 0,
                task: None,
                goal: None,
                source: None,
                turn: 0,
                todo: Vec::new(),
                said: String::new(),
                model,
                tasks_done: 0,
                tasks_failed: 0,
                tokens_in: 0,
                tokens_out: 0,
                last_outcome: None,
            },
        }))
    }

    pub fn recent(&self, n: usize) -> Vec<ScreenEvent> {
        let all: Vec<&ScreenEvent> = self.screen.live().collect();
        all[all.len().saturating_sub(n)..]
            .iter()
            .map(|e| (*e).clone())
            .collect()
    }
}

/// Asked before a side-effect tool runs, unless the room pre-approved it.
pub trait Approver: Send {
    /// True to allow this one call.
    fn ask(&mut self, room: &str, task: &str, call: &ToolCall) -> bool;
}

/// Denies everything it is asked. The safe default.
pub struct DenyAll;

impl Approver for DenyAll {
    fn ask(&mut self, _room: &str, _task: &str, _call: &ToolCall) -> bool {
        false
    }
}

/// Allows everything. For tests only.
pub struct AllowAll;

impl Approver for AllowAll {
    fn ask(&mut self, _room: &str, _task: &str, _call: &ToolCall) -> bool {
        true
    }
}

pub type Clock = Arc<dyn Fn() -> u64 + Send + Sync>;

pub fn system_clock() -> Clock {
    Arc::new(|| {
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_millis() as u64)
            .unwrap_or(0)
    })
}

/// A room, built from its manifest, with a model plugged in.
pub struct Office {
    spec: AgentSpec,
    workspace: Workspace,
    model: Box<dyn ModelPort>,
    sandbox: Box<dyn Sandbox>,
    board: SharedBoard,
    clock: Clock,
    identity: String,
    last_call: Option<CallReport>,
}

/// What one small call did, for the counts on the character page.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct CallReport {
    pub tokens_in: u64,
    pub tokens_out: u64,
    pub retried: bool,
    pub empty: bool,
    /// The failure's own words, if it failed.
    pub error: Option<String>,
}

/// A day plan as read from the model's reply.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct DayPlan {
    pub plan: Option<String>,
    pub places: Vec<String>,
    /// Place names it gave that are not on the menu.
    pub off_menu: u32,
}

/// Wait before the one retry of a small call.
pub const RETRY_AFTER: Duration = Duration::from_secs(2);

/// An outage that may pass: no answer, or the server's own 5xx.
fn temporary(e: &ModelError) -> bool {
    match e {
        ModelError::Unreachable(_) => true,
        ModelError::Refused(r) => ["500", "502", "503", "504", "loading"]
            .iter()
            .any(|c| r.contains(c)),
        _ => false,
    }
}

impl Office {
    pub fn new(
        spec: AgentSpec,
        workspace: Workspace,
        model: Box<dyn ModelPort>,
        sandbox: Box<dyn Sandbox>,
        board: SharedBoard,
        clock: Clock,
    ) -> Office {
        Office {
            spec,
            workspace,
            model,
            sandbox,
            board,
            clock,
            identity: String::new(),
            last_call: None,
        }
    }

    pub fn spec(&self) -> &AgentSpec {
        &self.spec
    }

    pub fn board(&self) -> SharedBoard {
        self.board.clone()
    }

    pub fn workspace(&self) -> &Workspace {
        &self.workspace
    }

    /// Takes out the plugged model and puts another in. Only between tasks: a room's worker calls
    /// this when no task is running.
    pub fn plug(&mut self, model: Box<dyn ModelPort>, why: &str) -> String {
        let label = model.info().label;
        self.model = model;
        let now = (self.clock)();
        let mut board = self.board.lock().expect("board");
        board.status.model = label.clone();
        let _ = board
            .screen
            .record(now, Movement::new(EventKind::ModelPlugged, why, &label));
        label
    }

    /// The plugged model's label, for counting its calls.
    pub fn model_label(&self) -> String {
        self.model.info().label
    }

    /// "Who I am now", added to every small call until changed (`memory::who_i_am`).
    pub fn set_identity(&mut self, line: String) {
        self.identity = line;
    }

    /// What the last small call did, taken once by the caller for the character page's counts.
    pub fn take_call_report(&mut self) -> Option<CallReport> {
        self.last_call.take()
    }

    /// One small model call outside any task (day plan, reflection, a line in a talk, a check),
    /// shown on the screen with its purpose and counted in the office's tokens like any other
    /// call. A temporary outage (no answer, or a 5xx) is tried once more after `RETRY_AFTER`;
    /// anything else, such as a refused key, is not.
    fn small_call(
        &mut self,
        user: String,
        max_output_tokens: u32,
        purpose: &str,
        label: &str,
    ) -> Result<String, String> {
        let p = &self.spec.persona;
        let mut system = format!(
            "You are {}. {} Traits: {}.",
            self.spec.name,
            p.bio,
            p.traits.join(", ")
        );
        if !self.identity.trim().is_empty() {
            system.push(' ');
            system.push_str(&self.identity);
        }
        system.push_str(" Answer briefly, in the exact form asked.");
        let request = ModelRequest {
            messages: vec![Message::system(system), Message::user(user)],
            tools: Vec::new(),
            max_output_tokens,
            temperature_milli: 700,
            thinking: false,
            purpose: purpose.into(),
        };
        let sending: usize = request.messages.iter().map(Message::weight).sum();
        self.record(
            Movement::new(EventKind::ModelCall, &request.purpose, label)
                .bytes(sending as u64)
                .tokens(estimate_tokens(sending)),
        );
        let mut report = CallReport::default();
        let mut result = self.model.complete(&request);
        if let Err(e) = &result
            && temporary(e)
        {
            report.retried = true;
            self.record(Movement::new(
                EventKind::Waiting,
                "the model did not answer; one more try after a short wait",
                &e.to_string(),
            ));
            std::thread::sleep(RETRY_AFTER);
            result = self.model.complete(&request);
        }
        let reply = match result {
            Ok(r) => r,
            Err(e) => {
                let text = e.to_string();
                report.error = Some(text.clone());
                self.record(Movement::new(EventKind::Error, purpose, &text));
                self.last_call = Some(report);
                return Err(text);
            }
        };
        {
            let mut board = self.board.lock().expect("board");
            board.status.tokens_in += reply.usage.input_tokens;
            board.status.tokens_out += reply.usage.output_tokens;
        }
        self.record(
            Movement::new(EventKind::ModelReply, purpose, &reply.text).tokens(reply.usage.total()),
        );
        report.tokens_in = reply.usage.input_tokens;
        report.tokens_out = reply.usage.output_tokens;
        report.empty = reply.text.trim().is_empty();
        self.last_call = Some(report);
        Ok(reply.text)
    }

    /// The agent plans its own day from what it remembers: one small call, at most once a
    /// building day, never while it has work. It answers with a plan line and place names from
    /// `menu`. Anything off the menu is ignored (and counted), so a bad answer costs nothing but
    /// the call. `memories` are lines the app picked (`memory::recall`, plus one older line).
    pub fn plan_day(&mut self, menu: &[&str], memories: &str) -> Result<DayPlan, String> {
        let remembered = if memories.trim().is_empty() {
            String::new()
        } else {
            format!("What you remember:\n{memories}\n")
        };
        let user = format!(
            "{remembered}Plan your free time today. Places: {}.\nReply in two lines:\nPLAN: one short sentence\nPLACES: up to 4 places in order",
            menu.join(", ")
        );
        let text = self.small_call(
            user,
            48,
            "the agent plans its free time from its memories (once a building day)",
            "day plan",
        )?;
        let places_part = text
            .lines()
            .find_map(|l| {
                l.trim()
                    .strip_prefix("PLACES:")
                    .or_else(|| l.trim().strip_prefix("Places:"))
            })
            .unwrap_or(&text);
        let plan = text
            .lines()
            .any(|l| l.trim().starts_with("PLAN:") || l.trim().starts_with("Plan:"))
            .then(|| crate::memory::parse_plan_line(&text))
            .flatten();
        let places = parse_places(places_part, menu);
        let named = places_part
            .split([',', ';'])
            .filter(|p| !p.trim().is_empty())
            .count();
        Ok(DayPlan {
            off_menu: named.saturating_sub(places.len()) as u32,
            plan,
            places,
        })
    }

    /// The agent thinks over what has happened and keeps up to two insights about itself, each
    /// citing the numbered memories it comes from. An insight that cites a number not on the
    /// list (or none) is dropped as made up. One small call, only when enough has happened.
    /// Returns the kept insights and how many were dropped.
    pub fn reflect(&mut self, numbered: &str, count: usize) -> Result<(Vec<String>, u32), String> {
        let user = format!(
            "Your memories, numbered:\n{numbered}\nWhich two memory numbers matter most, and what do they teach you about yourself or your work? Reply with 1 or 2 lines like:\n3, 5: what you learn"
        );
        let text = self.small_call(
            user,
            60,
            "the agent reflects on its recent memories, citing them (rare; capped per day)",
            "reflection",
        )?;
        Ok(crate::memory::parse_evidenced(&text, count))
    }

    /// One line in a talk with another agent: at most 24 tokens out.
    pub fn say(&mut self, prompt: &str) -> Result<String, String> {
        let text = self.small_call(
            prompt.to_owned(),
            24,
            "the agent says one line in a short talk with another agent (capped per day)",
            "talk",
        )?;
        let line = text
            .lines()
            .map(|l| {
                l.trim()
                    .trim_start_matches("SAY:")
                    .trim()
                    .trim_matches('"')
                    .trim()
            })
            .find(|l| !l.is_empty())
            .unwrap_or("")
            .to_owned();
        if line.is_empty() {
            return Err("the model said nothing".into());
        }
        Ok(crate::screen::preview(&line, 140))
    }

    /// A menu choice or a short free answer (`choice`): the prompt as the app built it, at most
    /// `max_tokens` out. `kind` names it on the screen.
    pub fn ask(&mut self, prompt: &str, max_tokens: u32, kind: &str) -> Result<String, String> {
        let purpose = format!(
            "the agent answers a {kind} choice from a short menu (counted in its daily calls)"
        );
        let text = self.small_call(prompt.to_owned(), max_tokens.clamp(8, 96), &purpose, kind)?;
        if text.trim().is_empty() {
            return Err("the model said nothing".into());
        }
        Ok(text.trim().to_owned())
    }

    /// Does the model answer at all? One question, at most 8 tokens out.
    pub fn probe(&mut self) -> Result<String, String> {
        let text = self.small_call(
            "Reply with the single word OK.".into(),
            8,
            "check that the model answers (at start, after a model change, after a failed call)",
            "check",
        )?;
        if text.trim().is_empty() {
            return Err("the model answered with nothing".into());
        }
        Ok(crate::screen::preview(text.trim(), 40))
    }

    /// Puts a line on the screen from outside the task loop, such as waiting for a turn.
    pub fn note(&self, kind: EventKind, purpose: &str, preview_text: &str) {
        if kind == EventKind::Waiting {
            self.set_activity(Activity::Waiting);
        }
        self.record(Movement::new(kind, purpose, preview_text));
    }

    /// Records a new binding in the office's own copy of the manifest, before `plug`.
    pub fn set_binding(&mut self, binding: crate::spec::ModelBinding) {
        self.spec.model = binding;
    }

    fn record(&self, m: Movement<'_>) {
        let now = (self.clock)();
        let mut board = self.board.lock().expect("board");
        if board.screen.record(now, m).is_err() {
            // Unreachable by construction: every call below passes a purpose. Kept loud in tests.
            debug_assert!(false, "a screen event was recorded without a purpose");
        }
    }

    fn set_activity(&self, activity: Activity) {
        let now = (self.clock)();
        let mut board = self.board.lock().expect("board");
        if board.status.activity != activity {
            board.status.activity = activity;
            board.status.since_ms = now;
        }
    }

    fn granted(&self, name: &str) -> Option<(ToolClass, bool)> {
        let grant = self.spec.tools.iter().find(|g| g.name == name)?;
        Some((tools::builtin_class(name)?, grant.pre_approved))
    }

    fn tool_specs(&self) -> Vec<ToolSpec> {
        tools::specs(self.spec.tools.iter().map(|g| g.name.as_str()))
    }

    /// The instructions: the room's purpose, the rules that save turns, the folder layout, and
    /// the written tool form when the model needs it. Nothing about the room's look.
    fn instructions(&self, tool_specs: &[ToolSpec], style: ToolCallStyle) -> String {
        let mut s = format!(
            "You are {}, working in your office. {}\n\
             Work only in the workspace: inbox/ holds the task's files (read-only for you), \
             work/ is yours, out/ is for results. Paths are relative.\n\
             Be brief. Read only what you need. One step per tool call. \
             When finished, call done with a short summary.\n",
            self.spec.name, self.spec.purpose
        );
        if style == ToolCallStyle::Text {
            s.push_str(&text_protocol::instructions(tool_specs));
        }
        s
    }

    /// Runs one task to its end.
    pub fn run(&mut self, packet: &TaskPacket, approver: &mut dyn Approver) -> Outcome {
        let started_ms = (self.clock)();
        let model_label = self.model.info().label;
        let mut outcome = Outcome {
            task: packet.id.clone(),
            room: self.spec.id.clone(),
            model: model_label.clone(),
            status: Status::Failed,
            summary: String::new(),
            artifacts: Vec::new(),
            turns: 0,
            usage: Usage::default(),
            started_ms,
            ended_ms: started_ms,
            kind: packet
                .specialty
                .clone()
                .or_else(|| self.spec.specialties.first().cloned())
                .unwrap_or_default(),
            handoffs: Vec::new(),
        };
        {
            let mut board = self.board.lock().expect("board");
            board.screen.set_task(Some(packet.id.clone()));
            let st = &mut board.status;
            st.task = Some(packet.id.clone());
            st.goal = Some(preview(&packet.goal, 200));
            st.source = Some(packet.source.clone());
            st.turn = 0;
            st.todo.clear();
            st.said.clear();
        }
        self.set_activity(Activity::Starting);
        self.record(
            Movement::new(
                EventKind::TaskReceived,
                &format!("task from {} for this room to do", packet.source),
                &packet.goal,
            )
            .bytes(packet.goal.len() as u64),
        );

        let result = self.work(packet, approver, &mut outcome);
        if let Err((status, reason)) = result {
            outcome.status = status;
            outcome.summary = reason;
        }
        outcome.ended_ms = (self.clock)();
        let end_activity = if outcome.status == Status::Succeeded {
            Activity::Succeeded
        } else {
            Activity::Failed
        };
        self.set_activity(end_activity);
        self.record(
            Movement::new(
                EventKind::TaskFinished,
                "hand the outcome back to the sender",
                &format!("{:?}: {}", outcome.status, outcome.summary),
            )
            .tokens(0),
        );
        {
            let mut board = self.board.lock().expect("board");
            let st = &mut board.status;
            if outcome.status == Status::Succeeded {
                st.tasks_done += 1;
            } else {
                st.tasks_failed += 1;
            }
            st.last_outcome = Some(outcome.clone());
            board.screen.set_task(None);
        }
        outcome
    }

    fn work(
        &mut self,
        packet: &TaskPacket,
        approver: &mut dyn Approver,
        outcome: &mut Outcome,
    ) -> Result<(), (Status, String)> {
        if !self.spec.placement.admits(packet.sensitivity) {
            return Err((
                Status::Refused,
                format!(
                    "{} is a worker room and takes work tasks only; this task is marked personal",
                    self.spec.placement.label()
                ),
            ));
        }
        if packet.goal.trim().is_empty() {
            return Err((Status::Refused, "the task has no goal".into()));
        }
        if let Err(problem) = self.sandbox.ready()
            && self.granted("shell.run").is_some()
        {
            // The room still works without commands; the model is told when it tries one.
            self.record(Movement::new(
                EventKind::Error,
                "warn that commands cannot run in this room yet",
                &problem,
            ));
        }

        let inbox = self.place_inputs(packet)?;
        let info = self.model.info();
        let style = info.tool_calls;
        let tool_specs = self.tool_specs();
        let system = self.instructions(&tool_specs, style);
        let mut task_text = format!("Task: {}", packet.goal.trim());
        if !inbox.is_empty() {
            task_text.push_str("\nFiles in inbox/: ");
            task_text.push_str(&inbox.join(", "));
        }
        let mut messages = vec![Message::system(system), Message::user(task_text)];
        let native_tools = if style == ToolCallStyle::Native {
            tool_specs.clone()
        } else {
            Vec::new()
        };
        let tools_chars: usize = native_tools
            .iter()
            .map(|t| t.name.len() + t.description.len() + t.parameters.to_string().len())
            .sum();
        self.record(
            Movement::new(
                EventKind::ContextBuilt,
                "give the model its instructions, the task and the tool list, once",
                &format!(
                    "{} instruction chars, {} task chars, {} tools ({} chars of tool schema)",
                    messages[0].content.len(),
                    messages[1].content.len(),
                    tool_specs.len(),
                    tools_chars
                ),
            )
            .bytes((messages[0].weight() + messages[1].weight() + tools_chars) as u64),
        );

        let limits = self.spec.limits;
        let max_turns = packet
            .max_turns
            .map_or(limits.max_turns, |t| t.min(limits.max_turns));
        let window = u64::from(info.context_tokens.max(self.spec.model.context_tokens));
        let reply_room = u64::from(self.spec.model.max_output_tokens);
        // A margin for the estimate's error: one tenth of the window.
        let budget = window.saturating_sub(reply_room + window / 10);
        let mut next_text_id = 0usize;

        for turn in 1..=max_turns {
            outcome.turns = turn;
            self.board.lock().expect("board").status.turn = turn;

            self.fit(&mut messages, budget, estimate_tokens(tools_chars))?;
            let request = ModelRequest {
                messages: messages.clone(),
                tools: native_tools.clone(),
                max_output_tokens: self.spec.model.max_output_tokens,
                temperature_milli: self.spec.model.temperature_milli,
                thinking: self.spec.model.thinking,
                purpose: format!("turn {turn}: ask for the next step"),
            };
            let sending: usize = request.messages.iter().map(Message::weight).sum();
            self.set_activity(Activity::Thinking);
            self.record(
                Movement::new(
                    EventKind::ModelCall,
                    &request.purpose,
                    &format!("{} messages to {}", request.messages.len(), info.label),
                )
                .bytes(sending as u64)
                .tokens(estimate_tokens(sending + tools_chars)),
            );
            let reply = self.model.complete(&request).map_err(|e| {
                let reason = e.to_string();
                self.record(Movement::new(
                    EventKind::Error,
                    "the model call failed; the task ends here (no other model is tried)",
                    &reason,
                ));
                let status = if e == ModelError::NotPlugged {
                    Status::Refused
                } else {
                    Status::Failed
                };
                (status, reason)
            })?;
            outcome.usage.input_tokens += reply.usage.input_tokens;
            outcome.usage.output_tokens += reply.usage.output_tokens;
            outcome.usage.cached_tokens += reply.usage.cached_tokens;
            outcome.usage.estimated |= reply.usage.estimated;
            {
                let mut board = self.board.lock().expect("board");
                board.status.tokens_in += reply.usage.input_tokens;
                board.status.tokens_out += reply.usage.output_tokens;
                if !reply.text.trim().is_empty() {
                    board.status.said = preview(reply.text.trim(), 200);
                }
            }
            self.record(
                Movement::new(
                    EventKind::ModelReply,
                    "the model's next step",
                    if reply.text.trim().is_empty() {
                        "(tool call)"
                    } else {
                        reply.text.trim()
                    },
                )
                .bytes(reply.text.len() as u64)
                .tokens(reply.usage.total()),
            );

            let calls = match style {
                ToolCallStyle::Native => reply.tool_calls.clone(),
                ToolCallStyle::Text => {
                    let calls = text_protocol::parse(&reply.text, next_text_id);
                    next_text_id += calls.len();
                    calls
                }
            };
            if calls.is_empty() {
                // An answer without a tool call is taken as the result: asking the model to call
                // `done` as well would spend a turn to say the same thing.
                let text = reply.text.trim();
                if text.is_empty() {
                    if reply.stop == StopReason::Length {
                        return Err((
                            Status::Failed,
                            "the reply hit the output limit before saying anything".into(),
                        ));
                    }
                    return Err((Status::Failed, "the model gave an empty answer".into()));
                }
                outcome.status = Status::Succeeded;
                outcome.summary = text.to_owned();
                return Ok(());
            }

            if style == ToolCallStyle::Native {
                messages.push(Message::assistant(reply.text.clone(), calls.clone()));
            } else {
                messages.push(Message::assistant(reply.text.clone(), Vec::new()));
            }
            let reason = first_line(&reply.text);
            let mut text_results = Vec::new();
            let mut finished = None;
            for call in &calls {
                let (text, effect) = self.call_tool(packet, call, &reason, approver);
                match effect {
                    Effect::Todo(items) => self.board.lock().expect("board").status.todo = items,
                    Effect::Artifact {
                        name,
                        sha256,
                        bytes,
                    } => {
                        outcome.artifacts.retain(|a| a.name != name);
                        outcome.artifacts.push(Artifact {
                            name,
                            sha256,
                            bytes,
                        });
                    }
                    Effect::Done(summary) => finished = Some(summary),
                    Effect::Handoff {
                        agent,
                        specialty,
                        goal,
                        files,
                    } => {
                        let packet = self.handoff_packet(
                            packet,
                            outcome.handoffs.len(),
                            agent,
                            specialty,
                            goal,
                            &files,
                        );
                        outcome.handoffs.push(packet);
                    }
                    Effect::None => {}
                }
                match style {
                    ToolCallStyle::Native => messages.push(Message::tool(&call.id, text)),
                    ToolCallStyle::Text => {
                        text_results.push(text_protocol::result(&call.name, &text));
                    }
                }
            }
            if !text_results.is_empty() {
                messages.push(Message::user(text_results.join("\n")));
            }
            self.checkpoint(packet, turn, &messages, outcome);
            if let Some(summary) = finished {
                outcome.status = Status::Succeeded;
                outcome.summary = summary;
                return Ok(());
            }
            if outcome.usage.total() >= limits.max_total_tokens {
                return Err((
                    Status::Stopped,
                    format!(
                        "stopped at the room's token limit ({} tokens)",
                        limits.max_total_tokens
                    ),
                ));
            }
        }
        Err((
            Status::Stopped,
            format!("stopped after {max_turns} turns without calling done"),
        ))
    }

    /// A task for another agent, carrying copies of the files named. Sensitivity, parent and
    /// depth are set by GHQ when it sends it.
    fn handoff_packet(
        &self,
        parent: &TaskPacket,
        n: usize,
        agent: Option<String>,
        specialty: Option<String>,
        goal: String,
        files: &[String],
    ) -> TaskPacket {
        let files = files
            .iter()
            .filter_map(|path| {
                let (data, _) = self.workspace.read_full(path).ok()?;
                let name = path.rsplit('/').next().unwrap_or(path).to_owned();
                Some(InputFile {
                    name,
                    content: String::from_utf8_lossy(&data).into_owned(),
                })
            })
            .collect();
        TaskPacket {
            id: format!("{}-h{}", parent.id, n + 1),
            goal,
            sensitivity: parent.sensitivity,
            source: format!("handoff:{}", self.spec.id),
            files,
            data: None,
            room: agent,
            specialty,
            max_turns: None,
            parent: Some(parent.id.clone()),
            depth: parent.depth + 1,
        }
    }

    fn place_inputs(&self, packet: &TaskPacket) -> Result<Vec<String>, (Status, String)> {
        let mut placed = Vec::new();
        for file in &packet.files {
            let rel = format!("{INBOX}/{}", file.name);
            self.workspace
                .place(&rel, file.content.as_bytes())
                .map_err(|e| (Status::Refused, format!("input {}: {e}", file.name)))?;
            self.record(
                Movement::new(
                    EventKind::InputPlaced,
                    "put the sender's file where the agent can read it",
                    &rel,
                )
                .bytes(file.content.len() as u64),
            );
            placed.push(format!("{} ({} bytes)", file.name, file.content.len()));
        }
        if let Some(data) = &packet.data {
            let text = serde_json::to_string_pretty(data).unwrap_or_default();
            let rel = format!("{INBOX}/data.json");
            self.workspace
                .place(&rel, text.as_bytes())
                .map_err(|e| (Status::Refused, format!("input data: {e}")))?;
            self.record(
                Movement::new(
                    EventKind::InputPlaced,
                    "put the sender's structured data where the agent can read it",
                    &rel,
                )
                .bytes(text.len() as u64),
            );
            placed.push(format!("data.json ({} bytes)", text.len()));
        }
        Ok(placed)
    }

    fn call_tool(
        &mut self,
        packet: &TaskPacket,
        call: &ToolCall,
        reason: &str,
        approver: &mut dyn Approver,
    ) -> (String, Effect) {
        let purpose = if reason.is_empty() {
            format!("the model's step: {}", call.name)
        } else {
            format!("the model's step: {}", preview(reason, 100))
        };
        let args_text = call.arguments.to_string();
        self.record(
            Movement::new(
                EventKind::ToolCall,
                &purpose,
                &format!("{} {}", call.name, args_text),
            )
            .bytes(args_text.len() as u64),
        );
        let Some((class, pre_approved)) = self.granted(&call.name) else {
            let text = format!(
                "error: {} is not a tool in this room. Tools: {}",
                call.name,
                self.spec
                    .tools
                    .iter()
                    .map(|g| g.name.as_str())
                    .collect::<Vec<_>>()
                    .join(", ")
            );
            self.record(Movement::new(
                EventKind::ToolResult,
                "tell the model the tool does not exist here",
                &text,
            ));
            return (text, Effect::None);
        };
        if class == ToolClass::SideEffect && !pre_approved {
            self.set_activity(Activity::Waiting);
            self.record(Movement::new(
                EventKind::ApprovalAsked,
                "a side-effect tool needs the owner's yes",
                &format!("{} {}", call.name, preview(&args_text, 120)),
            ));
            let yes = approver.ask(&self.spec.id, &packet.id, call);
            self.record(Movement::new(
                EventKind::ApprovalAnswered,
                "the owner's answer decides whether the tool runs",
                if yes { "approved" } else { "denied" },
            ));
            if !yes {
                let text =
                    "error: the owner denied this call. Try another way or finish.".to_owned();
                return (text, Effect::None);
            }
        }
        self.set_activity(Activity::for_tool(&call.name));
        let result = tools::run(&call.name, &call.arguments, &self.workspace, &*self.sandbox);
        let (text, cut) = cut(
            &result.text,
            self.spec.limits.max_tool_result_bytes as usize,
        );
        let what = format!(
            "{} → {}",
            result.touched,
            if result.ok { "ok" } else { "failed" }
        );
        self.record(
            Movement::new(
                EventKind::ToolResult,
                "give the model what the tool found or did",
                &format!("{what}: {}", text),
            )
            .bytes(text.len() as u64),
        );
        if cut > 0 {
            self.record(Movement::new(
                EventKind::Trimmed,
                "keep a long tool result from filling the model's context",
                &format!("{cut} bytes of {} left out", call.name),
            ));
        }
        (text, result.effect)
    }

    /// Shortens the oldest tool results until the conversation fits. The instructions, the task
    /// and the newest exchange are never shortened. Fails when even that does not fit.
    fn fit(
        &self,
        messages: &mut [Message],
        budget: u64,
        tools_tokens: u64,
    ) -> Result<(), (Status, String)> {
        let size = |m: &[Message]| {
            estimate_tokens(m.iter().map(Message::weight).sum::<usize>()) + tools_tokens
        };
        if size(messages) <= budget {
            return Ok(());
        }
        let protect_from = messages.len().saturating_sub(2);
        let mut saved = 0usize;
        for i in 2..protect_from {
            if size(messages) <= budget {
                break;
            }
            let m = &mut messages[i];
            let is_result =
                m.role == Role::Tool || (m.role == Role::User && m.content.starts_with("RESULT "));
            if is_result && m.content.len() > 120 {
                let before = m.content.len();
                let head: String = m.content.chars().take(80).collect();
                m.content = format!("{head}… [older result shortened; repeat the call if needed]");
                saved += before.saturating_sub(m.content.len());
            }
        }
        if saved > 0 {
            self.record(
                Movement::new(
                    EventKind::Trimmed,
                    "make the conversation fit the model's context window",
                    &format!("shortened older tool results by {saved} chars"),
                )
                .bytes(saved as u64),
            );
        }
        if size(messages) <= budget {
            Ok(())
        } else {
            Err((
                Status::Stopped,
                "the conversation no longer fits the model's context window".into(),
            ))
        }
    }

    fn checkpoint(&self, packet: &TaskPacket, turn: u32, messages: &[Message], outcome: &Outcome) {
        #[derive(Serialize)]
        struct Checkpoint<'a> {
            task: &'a TaskPacket,
            turn: u32,
            messages: &'a [Message],
            usage: Usage,
            artifacts: &'a [Artifact],
        }
        let cp = Checkpoint {
            task: packet,
            turn,
            messages,
            usage: outcome.usage,
            artifacts: &outcome.artifacts,
        };
        let path = self.workspace.private_dir().join("checkpoint.json");
        if let Ok(text) = serde_json::to_vec(&cp)
            && std::fs::write(&path, &text).is_ok()
        {
            self.record(
                Movement::new(
                    EventKind::Checkpoint,
                    "save progress so the task can be read back after a restart",
                    &format!("turn {turn}"),
                )
                .bytes(text.len() as u64),
            );
        }
    }
}

fn first_line(text: &str) -> String {
    text.lines()
        .map(str::trim)
        .find(|l| !l.is_empty() && !l.starts_with("CALL "))
        .unwrap_or("")
        .to_owned()
}

/// At most `max` bytes, cut on a character boundary, with the number of bytes left out.
fn cut(text: &str, max: usize) -> (String, usize) {
    if text.len() <= max {
        return (text.to_owned(), 0);
    }
    let mut end = max;
    while !text.is_char_boundary(end) {
        end -= 1;
    }
    let left = text.len() - end;
    (format!("{}\n[{left} more bytes cut]", &text[..end]), left)
}

/// Reads the places a reply names, in the order named, whole words only: "break room" is the
/// break room and not also the agent's room. The longest match wins at each word; repeats and
/// anything off the menu are dropped; at most four.
pub fn parse_places(reply: &str, menu: &[&str]) -> Vec<String> {
    let lower = reply.to_ascii_lowercase();
    let words: Vec<&str> = lower
        .split(|c: char| !c.is_ascii_alphanumeric())
        .filter(|w| !w.is_empty())
        .collect();
    let mut picks: Vec<String> = Vec::new();
    let mut i = 0;
    while i < words.len() && picks.len() < 4 {
        let hit = menu
            .iter()
            .map(|m| (m, m.split('_').count()))
            .filter(|(m, n)| i + n <= words.len() && words[i..i + n].join("_") == **m)
            .max_by_key(|(_, n)| *n);
        match hit {
            Some((m, n)) => {
                if !picks.iter().any(|p| p == *m) {
                    picks.push((*m).to_owned());
                }
                i += n;
            }
            None => i += 1,
        }
    }
    picks
}
