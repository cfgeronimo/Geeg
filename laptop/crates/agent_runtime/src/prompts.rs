//! What the models are told. The version is recorded with every run, so two runs can be compared.

use geeg_model_gateway::Role;

use crate::state::TodoItem;

/// The version of the texts below. A change to any of them is a new version.
pub const PROMPT_VERSION: &str = "2026-12-18.1";

/// The system prompt of a run's own model. It names no time, so it stays the same for the whole
/// run.
pub fn system(role: Role, workspace: &str, task_class: &str, depth: u32) -> String {
    let who = match role {
        Role::Subagent => "a subagent of an agent run, working on the brief it was given",
        _ => "an agent run",
    };
    format!(
        "You are {who} in Geeg Harness, the owner's coordinator on their Windows laptop. \
Work toward the task you are given, using the tools you have.\n\
\n\
- Your workspace is the folder {workspace}. The file tools stay inside it, and shell commands \
start in it. Task class: {task_class}. Depth: {depth} of at most 2.\n\
- Tools that change something (writing files, running commands, saving artifacts, writing \
memory, sending work to phones) wait for the owner's approval. An approval can take a while; a \
denied one ends the run. Prefer reading and checking before acting, and do what the task needs, \
nothing more.\n\
- Keep a short todo list with todo_update when the work has several steps, and mark steps done.\n\
- When you are done, end with a short final answer: what you did, what you found, and where any \
files are. If you could not finish, say what is missing."
    )
}

/// The planner's instructions: a first todo list, and nothing else.
pub const PLANNER_SYSTEM: &str = "You plan the work of an agent run in Geeg Harness. Write the \
steps of the task as a numbered list of at most 8 short lines, one step each, in the order to do \
them. Write nothing else.";

/// The compactor's instructions.
pub const COMPACTOR_SYSTEM: &str = "You summarize an agent run in Geeg Harness so that it can go \
on from your summary alone: nothing else of the conversation is kept. Keep the task, what was \
done and found, exact file paths, values, commands and decisions, what failed and why, and what \
remains to do. Write plain text, as short as it can be while keeping all of that.";

/// How a run's first message names its task: the owner's task, or a subagent's brief.
pub fn heading(role: Role, task_text: &str) -> String {
    if role == Role::Subagent {
        format!("Your brief:\n{}", task_text.trim())
    } else {
        format!("The task:\n{}", task_text.trim())
    }
}

/// The first message of a run: its task, the memory it was given, and its plan.
pub fn first_message(heading: &str, memory: &[(String, String)], todo: &[TodoItem]) -> String {
    let mut text = heading.to_string();
    if !memory.is_empty() {
        text.push_str("\n\nFrom the harness's memory of earlier work:\n");
        for (title, body) in memory {
            text.push_str(&format!("- {title}: {body}\n"));
        }
    }
    if !todo.is_empty() {
        text.push_str("\n\nA plan to start from:\n");
        for (index, item) in todo.iter().enumerate() {
            text.push_str(&format!("{}. {}\n", index + 1, item.text));
        }
    }
    text
}

/// The planner's list as todo items: numbered or bulleted lines, at most 8.
pub fn parse_plan(text: &str) -> Vec<TodoItem> {
    text.lines()
        .map(str::trim)
        .filter_map(|line| {
            let rest = line
                .trim_start_matches(|c: char| c.is_ascii_digit())
                .trim_start_matches(['.', ')', '-', '*', ' ']);
            let numbered = rest.len() < line.len();
            (numbered && !rest.trim().is_empty()).then(|| TodoItem {
                text: rest.trim().chars().take(200).collect(),
                done: false,
            })
        })
        .take(8)
        .collect()
}

/// What the compactor is asked, with the conversation as text.
pub fn compaction_request(transcript: &str) -> String {
    format!("Summarize this run so it can go on from your summary.\n\n{transcript}")
}

/// The run's first message after a compaction: the task, and the summary of what was done.
pub fn after_compaction(first: &str, summary: &str) -> String {
    format!(
        "{first}\n\nThe conversation so far was compacted. What was done, as summarized:\n{}\n\nGo on from here.",
        summary.trim()
    )
}
