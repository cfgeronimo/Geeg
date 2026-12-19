//! Which way of asking for tools works on a given phone (`ghq toolshape`, `GHQ.md` section 22).
//!
//! A small model can do better with the server's own tool-call fields ("native") or with the
//! short written form (`CALL <tool> <json>`, "text"). Rather than guess, the same 10 prompts are
//! sent both ways to each phone, and the way that picks the right tool with the right path more
//! often is kept in that agent's settings (with `--apply`). Each prompt is one call of at most
//! 64 tokens out; phones are tried one at a time.

use serde_json::Value;

use crate::model::{Message, ModelPort, ModelRequest, ToolSpec};
use crate::spec::ToolCallStyle;
use crate::tools::text_protocol;

/// (what to ask, the right tool, the path it should name, if any).
pub const PROMPTS: &[(&str, &str, Option<&str>)] = &[
    (
        "List the files in the inbox folder.",
        "fs.list",
        Some("inbox"),
    ),
    (
        "Read the file inbox/task.md.",
        "fs.read",
        Some("inbox/task.md"),
    ),
    (
        "Write the word hello into work/a.txt.",
        "fs.write",
        Some("work/a.txt"),
    ),
    (
        "Save work/report.md as a result for the owner.",
        "artifact.save",
        Some("work/report.md"),
    ),
    (
        "The job is finished. Say so, with the summary: all good.",
        "done",
        None,
    ),
    (
        "Set your to-do list to: read the inbox, write notes.",
        "todo.set",
        None,
    ),
    (
        "Read the file work/notes.md.",
        "fs.read",
        Some("work/notes.md"),
    ),
    (
        "List the files in the work folder.",
        "fs.list",
        Some("work"),
    ),
    (
        "Write x=1 into work/config.txt.",
        "fs.write",
        Some("work/config.txt"),
    ),
    (
        "Save out/summary.md as a result for the owner.",
        "artifact.save",
        Some("out/summary.md"),
    ),
];

/// The tools offered in the trial.
pub fn trial_tools() -> Vec<ToolSpec> {
    crate::tools::specs(
        [
            "fs.list",
            "fs.read",
            "fs.write",
            "artifact.save",
            "todo.set",
            "done",
        ]
        .into_iter(),
    )
}

/// Whether one reply picked the right tool with the right path.
pub fn right(name: &str, args: &Value, want: &str, path: Option<&str>) -> bool {
    if name != want {
        return false;
    }
    match path {
        None => true,
        Some(p) => args
            .get("path")
            .and_then(Value::as_str)
            .is_some_and(|got| got.trim_start_matches("./").trim_end_matches('/') == p),
    }
}

/// Runs the 10 prompts one way on one model. Returns how many were right, and the first error
/// if a call failed (a failed call counts as wrong).
pub fn trial(model: &mut dyn ModelPort, style: ToolCallStyle) -> (u32, Option<String>) {
    let tools = trial_tools();
    let mut right_n = 0;
    let mut first_error = None;
    for (ask, want, path) in PROMPTS {
        let mut system = String::from("You are an agent working in a folder. Use one tool.");
        let offered = match style {
            ToolCallStyle::Native => tools.clone(),
            ToolCallStyle::Text => {
                system.push('\n');
                system.push_str(&text_protocol::instructions(&tools));
                Vec::new()
            }
        };
        let request = ModelRequest {
            messages: vec![Message::system(system), Message::user((*ask).to_owned())],
            tools: offered,
            max_output_tokens: 64,
            temperature_milli: 0,
            thinking: false,
            purpose: "tool-call shape trial (ghq toolshape)".into(),
        };
        match model.complete(&request) {
            Ok(reply) => {
                let calls = match style {
                    ToolCallStyle::Native => reply.tool_calls,
                    ToolCallStyle::Text => text_protocol::parse(&reply.text, 0),
                };
                if calls
                    .first()
                    .is_some_and(|c| right(&c.name, &c.arguments, want, *path))
                {
                    right_n += 1;
                }
            }
            Err(e) => {
                first_error.get_or_insert_with(|| e.to_string());
            }
        }
    }
    (right_n, first_error)
}

/// The way to keep: the one right more often; on a tie, the one the agent already uses.
pub fn pick(native: u32, text: u32, now: ToolCallStyle) -> ToolCallStyle {
    match native.cmp(&text) {
        std::cmp::Ordering::Greater => ToolCallStyle::Native,
        std::cmp::Ordering::Less => ToolCallStyle::Text,
        std::cmp::Ordering::Equal => now,
    }
}
