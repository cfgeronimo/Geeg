//! What a tool is, where it comes from, and its class (`docs/ARCHITECTURE.md`, section 10).
//!
//! Every tool has a class: read-only or side-effect. The owner sets it; until then a tool is
//! side-effect, whatever its MCP server says about it. A tool can be switched off.

use geeg_protocol::messages::ToolClass;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

/// Where a tool comes from.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum ToolSource {
    /// Built into the laptop app.
    Builtin,
    /// A tool of an MCP server, by the server's own name for it.
    Mcp { server: String, tool: String },
}

/// One tool, as the registry holds it.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct ToolDef {
    /// The name the model knows it by: letters, digits, `_` and `-`, at most 64.
    pub name: String,
    pub description: String,
    /// A JSON Schema of an object.
    pub input_schema: Value,
    pub class: ToolClass,
    /// True once the owner chose the class. A class nobody chose is the default.
    pub class_set_by_owner: bool,
    pub enabled: bool,
    pub source: ToolSource,
    /// What the tool's MCP server claimed: that it only reads. Shown, never trusted.
    #[serde(default)]
    pub server_says_read_only: bool,
}

pub const FS_READ: &str = "fs_read";
pub const FS_LIST: &str = "fs_list";
pub const FS_SEARCH: &str = "fs_search";
pub const FS_WRITE: &str = "fs_write";
pub const SHELL_RUN: &str = "shell_run";
pub const ARTIFACT_SAVE: &str = "artifact_save";
pub const MEMORY_SEARCH: &str = "memory_search";
pub const MEMORY_WRITE: &str = "memory_write";
pub const TODO_UPDATE: &str = "todo_update";
pub const WORKER_DISPATCH: &str = "worker_dispatch";
pub const WORKER_COLLECT: &str = "worker_collect";
pub const AGENT_SPAWN: &str = "agent_spawn";
pub const AGENT_COLLECT: &str = "agent_collect";

/// The name a spend past a cap is asked for under. It is not a tool the model can call.
pub fn spend_tool(provider: &str) -> String {
    format!("spend_{provider}")
}

fn builtin(name: &str, class: ToolClass, description: &str, schema: Value) -> ToolDef {
    ToolDef {
        name: name.to_string(),
        description: description.to_string(),
        input_schema: schema,
        class,
        class_set_by_owner: false,
        enabled: true,
        source: ToolSource::Builtin,
        server_says_read_only: false,
    }
}

fn object(properties: Value, required: &[&str]) -> Value {
    json!({
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": false,
    })
}

/// The tools built into the app, with their default classes. Writing, running a command,
/// keeping an artifact, writing memory and sending work to phones are side effects (ADR 0010).
pub fn builtin_tools() -> Vec<ToolDef> {
    use ToolClass::{ReadOnly, SideEffect};
    vec![
        builtin(
            FS_READ,
            ReadOnly,
            "Reads a text file in the task's workspace. Lines are numbered from 1; give offset and limit to read part of a long file.",
            object(
                json!({
                    "path": { "type": "string", "description": "A path in the workspace, such as notes/todo.md." },
                    "offset": { "type": "integer", "minimum": 1, "description": "The first line to read." },
                    "limit": { "type": "integer", "minimum": 1, "maximum": 5000, "description": "How many lines to read." }
                }),
                &["path"],
            ),
        ),
        builtin(
            FS_LIST,
            ReadOnly,
            "Lists a folder of the task's workspace: each entry with its kind and size.",
            object(
                json!({ "path": { "type": "string", "description": "A folder in the workspace; . for its top." } }),
                &[],
            ),
        ),
        builtin(
            FS_SEARCH,
            ReadOnly,
            "Finds lines that contain a text in the workspace's files. Gives file:line: text for each.",
            object(
                json!({
                    "pattern": { "type": "string", "description": "The text to find, or a regular expression when regex is true." },
                    "path": { "type": "string", "description": "A folder or file to search; the whole workspace if left out." },
                    "regex": { "type": "boolean", "description": "Read pattern as a regular expression." }
                }),
                &["pattern"],
            ),
        ),
        builtin(
            FS_WRITE,
            SideEffect,
            "Writes a text file in the task's workspace, making its folders. It replaces the file unless append is true.",
            object(
                json!({
                    "path": { "type": "string" },
                    "content": { "type": "string" },
                    "append": { "type": "boolean" }
                }),
                &["path", "content"],
            ),
        ),
        builtin(
            SHELL_RUN,
            SideEffect,
            "Runs a PowerShell command in the task's workspace on the laptop and gives its exit code and output. The owner approves each command unless a grant covers it.",
            object(
                json!({
                    "command": { "type": "string" },
                    "timeout_s": { "type": "integer", "minimum": 1, "maximum": 900, "description": "Seconds before the command is stopped; 120 if left out." }
                }),
                &["command"],
            ),
        ),
        builtin(
            ARTIFACT_SAVE,
            SideEffect,
            "Keeps a file of the workspace as an artifact of the task, so the owner sees it with the task's results.",
            object(
                json!({
                    "path": { "type": "string" },
                    "name": { "type": "string", "description": "The name the artifact is shown under; the file's name if left out." }
                }),
                &["path"],
            ),
        ),
        builtin(
            MEMORY_SEARCH,
            ReadOnly,
            "Searches the harness's memory of earlier agent work, and gives the entries that match.",
            object(json!({ "query": { "type": "string" } }), &["query"]),
        ),
        builtin(
            MEMORY_WRITE,
            SideEffect,
            "Proposes an entry for the harness's memory, for later runs to read. The owner approves it.",
            object(
                json!({
                    "title": { "type": "string" },
                    "body": { "type": "string" },
                    "scope": { "type": "string", "enum": ["global", "workspace", "task_class"], "description": "Who reads it: every run, runs in this workspace, or runs of this task class. task_class if left out." }
                }),
                &["title", "body"],
            ),
        ),
        builtin(
            TODO_UPDATE,
            ReadOnly,
            "Replaces the run's todo list: the steps of the work, each done or not. The owner sees it in the run view.",
            object(
                json!({
                    "items": {
                        "type": "array",
                        "maxItems": 30,
                        "items": object(json!({ "text": { "type": "string" }, "done": { "type": "boolean" } }), &["text", "done"])
                    }
                }),
                &["items"],
            ),
        ),
        builtin(
            WORKER_DISPATCH,
            SideEffect,
            "Sends concrete work to worker phones: one child task per part, each a shell command and the files to bring back. Gives the tasks' ids; collect them with worker_collect.",
            object(
                json!({
                    "parts": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 10,
                        "items": object(
                            json!({
                                "goal": { "type": "string" },
                                "command": { "type": "string" },
                                "collect": { "type": "array", "items": { "type": "string" }, "maxItems": 10 }
                            }),
                            &["goal", "command"],
                        )
                    }
                }),
                &["parts"],
            ),
        ),
        builtin(
            WORKER_COLLECT,
            ReadOnly,
            "Waits until the named child tasks end, and gives how each went: its state, summary, error and files.",
            object(
                json!({ "task_ids": { "type": "array", "items": { "type": "string" }, "minItems": 1, "maxItems": 20 } }),
                &["task_ids"],
            ),
        ),
        builtin(
            AGENT_SPAWN,
            ReadOnly,
            "Starts a subagent: a child agent task with a written brief, a narrower set of tools and a share of this run's budget. Gives its task id; collect it with agent_collect.",
            object(
                json!({
                    "brief": { "type": "string", "description": "Everything the subagent must know: it sees nothing else of this run." },
                    "tools": { "type": "array", "items": { "type": "string" }, "description": "The tools it may use, a part of this run's own; read-only tools if left out." },
                    "budget_share": { "type": "number", "exclusiveMinimum": 0, "maximum": 1, "description": "The part of this run's remaining budget it may spend; 0.5 if left out." }
                }),
                &["brief"],
            ),
        ),
        builtin(
            AGENT_COLLECT,
            ReadOnly,
            "Waits until the named subagents end, and gives each one's final answer.",
            object(
                json!({ "task_ids": { "type": "array", "items": { "type": "string" }, "minItems": 1, "maxItems": 10 } }),
                &["task_ids"],
            ),
        ),
    ]
}

/// True for a name the model's API takes: 1 to 64 letters, digits, `_` and `-`.
pub fn is_valid_name(name: &str) -> bool {
    (1..=64).contains(&name.len())
        && name
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || c == '_' || c == '-')
}

/// The name an MCP server's tool gets: `mcp__{server}__{tool}`, with any other character made
/// `_`, and cut to 64. `None` when nothing usable is left.
pub fn mcp_name(server: &str, tool: &str) -> Option<String> {
    let clean = |text: &str| -> String {
        text.chars()
            .map(|c| {
                if c.is_ascii_alphanumeric() || c == '_' || c == '-' {
                    c
                } else {
                    '_'
                }
            })
            .collect()
    };
    let (server, tool) = (clean(server), clean(tool));
    if server.is_empty() || tool.is_empty() {
        return None;
    }
    let name: String = format!("mcp__{server}__{tool}").chars().take(64).collect();
    is_valid_name(&name).then_some(name)
}

impl ToolDef {
    /// An MCP server's tool, as first seen: side-effect and on, whatever the server says.
    pub fn from_mcp(
        server: &str,
        tool: &str,
        description: &str,
        input_schema: Value,
        server_says_read_only: bool,
    ) -> Option<ToolDef> {
        Some(ToolDef {
            name: mcp_name(server, tool)?,
            description: description.chars().take(2_000).collect(),
            input_schema: if input_schema.is_object() {
                input_schema
            } else {
                json!({ "type": "object", "properties": {} })
            },
            class: ToolClass::SideEffect,
            class_set_by_owner: false,
            enabled: true,
            source: ToolSource::Mcp {
                server: server.to_string(),
                tool: tool.to_string(),
            },
            server_says_read_only,
        })
    }
}
