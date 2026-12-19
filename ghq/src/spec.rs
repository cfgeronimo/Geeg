//! What a room is, written down: the room's manifest (`GHQ.md`, section 2).
//!
//! A manifest is plain data. It names the room's job, where it runs, which model is plugged in,
//! which tools it has, how big its workspace may grow, how its commands are contained, what its
//! screen keeps, and how it looks. `AgentSpec::check` lists every problem at once, so a bad
//! manifest is refused with all its reasons rather than one at a time.

use serde::{Deserialize, Serialize};

/// Whether a task holds the owner's own words. A worker room takes `work` only.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Sensitivity {
    Personal,
    Work,
}

/// Read-only tools run without asking; side-effect tools ask unless pre-approved.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ToolClass {
    ReadOnly,
    SideEffect,
}

/// The manifest of one room.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct AgentSpec {
    /// Short and stable: lowercase letters, digits and `-`. Used in paths and logs.
    pub id: String,
    /// The name shown on the room's screen.
    pub name: String,
    /// What the room is for, in one sentence. It opens the model's instructions.
    pub purpose: String,
    /// The kinds of work this room takes, such as `coding` or `reasoning`. A task names one.
    pub specialties: Vec<String>,
    pub placement: Placement,
    pub model: ModelBinding,
    pub tools: Vec<ToolGrant>,
    pub workspace: WorkspaceSpec,
    pub sandbox: SandboxSpec,
    pub limits: TaskLimits,
    #[serde(default)]
    pub screen: ScreenSpec,
    pub style: Style,
    /// Who the agent is in the building. Used for its free time, its chat and its character page;
    /// never sent with work, so it costs no tokens on tasks.
    #[serde(default)]
    pub persona: Persona,
}

/// The agent as a person. Edit it in the agent's manifest or on its character page.
#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct Persona {
    /// One or two sentences.
    pub bio: String,
    /// A few words, such as `patient` or `dry humour`.
    pub traits: Vec<String>,
    /// Free-time places it prefers, by kind: `gym`, `library`, `break_room`, `cafeteria`,
    /// `courtyard`, `room`.
    pub likes: Vec<String>,
    /// Lines it says in shared places, in its own voice. Empty uses the building's lines.
    pub lines: Vec<String>,
    /// A small, invented belief of its own (not from any real religion). Character only.
    #[serde(default)]
    pub belief: String,
    /// A small daily ritual that goes with the belief, done in free time.
    #[serde(default)]
    pub ritual: Option<Ritual>,
}

/// A daily ritual: at `hour` of its own day, if it has no work, the agent goes to `place` (a
/// place kind, as in `likes`) and does `action`. Zero tokens.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Ritual {
    pub name: String,
    pub place: String,
    pub hour: u8,
    pub action: String,
}

/// Where the room's agent runs.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "on", rename_all = "snake_case")]
pub enum Placement {
    /// On the laptop.
    Laptop,
    /// On one worker phone, by its slot: 1 to 10 (`P1` to `P10`).
    Worker { slot: u8 },
}

impl Placement {
    /// Which tasks may enter. A worker room never receives the owner's personal words
    /// (house rule: nothing personal to worker phones).
    pub fn admits(&self, sensitivity: Sensitivity) -> bool {
        match self {
            Placement::Laptop => true,
            Placement::Worker { .. } => sensitivity == Sensitivity::Work,
        }
    }

    pub fn label(&self) -> String {
        match self {
            Placement::Laptop => "laptop".to_owned(),
            Placement::Worker { slot } => format!("P{slot}"),
        }
    }
}

/// Which model is plugged into the room, and how to talk to it.
///
/// Nothing here is chosen for the owner at run time: a room runs the model its binding names, or
/// fails with the reason (house rule: no automatic model fallback).
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct ModelBinding {
    pub adapter: AdapterKind,
    /// The model's name as its server knows it, such as `qwen3.5-2b-abliterated-q8_0`.
    pub model: String,
    /// Where the server listens, for adapters that speak HTTP. Empty for the others.
    #[serde(default)]
    pub endpoint: String,
    /// The model's context window, in tokens.
    pub context_tokens: u32,
    /// The most tokens one reply may use.
    pub max_output_tokens: u32,
    /// Sampling temperature, in thousandths (200 is 0.2), so the manifest compares exactly.
    #[serde(default = "default_temperature")]
    pub temperature_milli: u16,
    /// How the model asks for tools.
    pub tool_calls: ToolCallStyle,
    /// Whether the model may think before it answers. Off unless the work is hard (house rule).
    #[serde(default)]
    pub thinking: bool,
    /// The name of an environment variable holding a bearer token for the server, if it needs
    /// one. The token itself is never written in a manifest or on the screen.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub auth_env: Option<String>,
    /// Or: a JSON file on this machine that holds the token, and where in it (a JSON pointer such
    /// as `/swarm_token`). GHQ reads it when it calls; the token is never copied into GHQ's own
    /// files, screen or logs. Used when `auth_env` is unset.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub auth_file: Option<AuthFile>,
    /// Seconds to wait for one reply before the call counts as failed.
    #[serde(default = "default_timeout")]
    pub timeout_seconds: u32,
}

/// Where a token is kept in a JSON file (see `ModelBinding::auth_file`).
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct AuthFile {
    pub path: String,
    /// A JSON pointer, `/key` or `/outer/inner`.
    pub pointer: String,
}

fn default_timeout() -> u32 {
    180
}

fn default_temperature() -> u16 {
    200
}

/// The ways a room can reach a model. Each is an adapter behind one trait, `ModelPort`.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AdapterKind {
    /// The OpenAI chat-completions shape: llama.cpp's `llama-server`, Ollama, LM Studio, vLLM.
    OpenaiCompatible,
    /// Anthropic's Messages API (Claude). The key comes from the environment variable named in
    /// `auth_env` and goes only to Anthropic's host.
    Anthropic,
    /// A model gateway that holds any provider key, so the room never sees one (the Claude API
    /// key on the laptop, for example).
    Gateway,
    /// A scripted stand-in, for tests and the simulator.
    Scripted,
}

/// How a model asks for a tool.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ToolCallStyle {
    /// The server's own tool-call fields.
    Native,
    /// A short written form in the reply, for models without tool support (`tools::text_protocol`).
    Text,
}

/// One tool the room has.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct ToolGrant {
    /// A built-in tool's name, such as `fs.read`.
    pub name: String,
    /// Run without asking even though the tool has side effects. Only the owner writes this.
    #[serde(default)]
    pub pre_approved: bool,
}

impl ToolGrant {
    pub fn ask(name: &str) -> ToolGrant {
        ToolGrant {
            name: name.to_owned(),
            pre_approved: false,
        }
    }

    pub fn granted(name: &str) -> ToolGrant {
        ToolGrant {
            name: name.to_owned(),
            pre_approved: true,
        }
    }
}

/// How much the room's workspace may hold.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct WorkspaceSpec {
    /// All files in the workspace together.
    pub quota_bytes: u64,
    /// One file written by a tool.
    pub max_file_bytes: u64,
    /// The most bytes one read hands to the model. Longer reads are cut and say so.
    pub max_read_bytes: u32,
}

/// How a room's commands are contained.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct SandboxSpec {
    pub kind: SandboxKind,
    /// A command is stopped after this long.
    pub wall_seconds: u32,
    /// Output kept from one command; the rest is cut and the cut is reported.
    pub max_output_bytes: u32,
    pub network: NetworkPolicy,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum SandboxKind {
    /// A child process started in the workspace with a scrubbed environment. Always available.
    Process,
    /// A container that sees only the workspace. Needs a container runtime on the device.
    Container,
    /// A virtual machine per room, which the owner can open and watch. Needs a hypervisor.
    Vm,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum NetworkPolicy {
    /// No network for commands. The process sandbox cannot enforce this, so it records it and
    /// treats every command as a side effect .
    Off,
    /// Only through the laptop's checked web proxy.
    Proxy,
}

/// When a room stops a task.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct TaskLimits {
    /// Model turns per task.
    pub max_turns: u32,
    /// Tokens in and out, all turns together.
    pub max_total_tokens: u64,
    /// The most bytes of one tool result put back into the context.
    pub max_tool_result_bytes: u32,
}

/// What the room's screen keeps.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct ScreenSpec {
    /// Events held in memory for the live view. Every event is also in the room's log file.
    pub live_events: u32,
    /// Characters of a model reply or tool result shown on one line of the screen.
    pub preview_chars: u32,
}

impl Default for ScreenSpec {
    fn default() -> ScreenSpec {
        ScreenSpec {
            live_events: 200,
            preview_chars: 160,
        }
    }
}

/// The room's own look. Data only: the UI reads it, the agent never sees it, and it costs no
/// tokens.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Style {
    /// The art style's name, such as `blueprint`.
    pub theme: String,
    /// Colours as `#rrggbb`.
    pub background: String,
    pub surface: String,
    pub accent: String,
    pub text: String,
    /// One character drawn on the room's door.
    pub glyph: String,
    /// One line describing the look, for whoever draws the screen.
    pub motif: String,
}

/// One problem with a manifest.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct SpecProblem {
    pub field: &'static str,
    pub reason: String,
}

impl std::fmt::Display for SpecProblem {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{}: {}", self.field, self.reason)
    }
}

impl AgentSpec {
    /// Every problem with the manifest. Empty means the room can be built.
    pub fn check(&self) -> Vec<SpecProblem> {
        let mut problems = Vec::new();
        let mut bad = |field: &'static str, reason: String| {
            problems.push(SpecProblem { field, reason });
        };

        if self.id.is_empty()
            || self.id.len() > 40
            || !self
                .id
                .chars()
                .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '-')
        {
            bad(
                "id",
                "use 1 to 40 lowercase letters, digits or dashes".to_owned(),
            );
        }
        if self.name.trim().is_empty() {
            bad("name", "a room needs a name".to_owned());
        }
        if self.purpose.trim().is_empty() {
            bad(
                "purpose",
                "say in one sentence what the room is for".to_owned(),
            );
        }
        if self.specialties.is_empty() {
            bad("specialties", "name at least one kind of work".to_owned());
        }
        if let Placement::Worker { slot } = self.placement
            && !(1..=10).contains(&slot)
        {
            bad("placement", format!("worker slot {slot} is not 1 to 10"));
        }

        let m = &self.model;
        if m.model.trim().is_empty() {
            bad("model.model", "name the model to plug in".to_owned());
        }
        if matches!(
            m.adapter,
            AdapterKind::OpenaiCompatible | AdapterKind::Anthropic | AdapterKind::Gateway
        ) && !(m.endpoint.starts_with("http://") || m.endpoint.starts_with("https://"))
        {
            bad(
                "model.endpoint",
                "this adapter needs an http(s) address".to_owned(),
            );
        }
        if m.context_tokens < 512 {
            bad(
                "model.context_tokens",
                "a context under 512 tokens cannot hold the room's instructions".to_owned(),
            );
        }
        if m.max_output_tokens == 0 || m.max_output_tokens >= m.context_tokens {
            bad(
                "model.max_output_tokens",
                "must be above 0 and below the context window".to_owned(),
            );
        }
        if m.adapter == AdapterKind::Anthropic && m.auth_env.is_none() {
            bad(
                "model.auth_env",
                "name the environment variable that holds the key".to_owned(),
            );
        }
        if m.temperature_milli > 2000 {
            bad("model.temperature_milli", "must be 0 to 2000".to_owned());
        }

        if self.tools.is_empty() {
            bad("tools", "a room needs at least `done`".to_owned());
        }
        let mut seen = std::collections::BTreeSet::new();
        for grant in &self.tools {
            match crate::tools::builtin_class(&grant.name) {
                None => bad("tools", format!("`{}` is not a built-in tool", grant.name)),
                Some(ToolClass::ReadOnly) if grant.pre_approved => bad(
                    "tools",
                    format!("`{}` is read-only and needs no pre-approval", grant.name),
                ),
                Some(_) => {}
            }
            if !seen.insert(grant.name.as_str()) {
                bad("tools", format!("`{}` is listed twice", grant.name));
            }
        }
        if !seen.contains("done") {
            bad(
                "tools",
                "`done` is required: it is how a task ends with a result".to_owned(),
            );
        }

        let w = &self.workspace;
        if w.max_file_bytes == 0 || w.max_file_bytes > w.quota_bytes {
            bad(
                "workspace.max_file_bytes",
                "must be above 0 and within the quota".to_owned(),
            );
        }
        if w.max_read_bytes < 256 {
            bad(
                "workspace.max_read_bytes",
                "under 256 bytes a read is not useful".to_owned(),
            );
        }

        let s = &self.sandbox;
        if s.wall_seconds == 0 || s.wall_seconds > 3600 {
            bad("sandbox.wall_seconds", "must be 1 to 3600".to_owned());
        }
        if s.max_output_bytes < 256 {
            bad(
                "sandbox.max_output_bytes",
                "must be at least 256".to_owned(),
            );
        }

        let l = &self.limits;
        if l.max_turns == 0 || l.max_turns > 200 {
            bad("limits.max_turns", "must be 1 to 200".to_owned());
        }
        if l.max_total_tokens < u64::from(m.context_tokens) {
            bad(
                "limits.max_total_tokens",
                "must allow at least one full context".to_owned(),
            );
        }
        if l.max_tool_result_bytes < 256 {
            bad(
                "limits.max_tool_result_bytes",
                "must be at least 256".to_owned(),
            );
        }

        if self.screen.live_events == 0 {
            bad("screen.live_events", "keep at least one event".to_owned());
        }

        let st = &self.style;
        for (field, value) in [
            ("style.background", &st.background),
            ("style.surface", &st.surface),
            ("style.accent", &st.accent),
            ("style.text", &st.text),
        ] {
            if !is_hex_colour(value) {
                bad(field, format!("`{value}` is not a #rrggbb colour"));
            }
        }
        if st.glyph.chars().count() != 1 {
            bad("style.glyph", "use exactly one character".to_owned());
        }
        if st.theme.trim().is_empty() {
            bad("style.theme", "name the art style".to_owned());
        }

        problems
    }
}

fn is_hex_colour(value: &str) -> bool {
    value.len() == 7 && value.starts_with('#') && value[1..].chars().all(|c| c.is_ascii_hexdigit())
}
