//! Every action an agent can take, each with its place in the design (`ACTIONS.md` is written
//! from this table by `ghq actions`).
//!
//! For each: what starts it, what data moves and why, where it shows, and what it costs. A test
//! checks that every screen event kind and every tool has an action here, so nothing an agent does
//! is left without a defined place.

use serde::Serialize;

use crate::screen::EventKind;

#[derive(Clone, Copy, Debug, Serialize)]
pub struct Action {
    pub name: &'static str,
    pub group: &'static str,
    /// What starts it.
    pub trigger: &'static str,
    /// What data moves, from where to where.
    pub data: &'static str,
    /// Why that data has to move.
    pub why: &'static str,
    /// Where the owner sees it: the screen line, the station, the map.
    pub shows: &'static str,
    /// Model tokens it costs.
    pub cost: &'static str,
    /// The screen event kinds it writes.
    #[serde(skip)]
    pub events: &'static [EventKind],
    /// The tool it is, if it is one.
    pub tool: Option<&'static str>,
}

pub const ACTIONS: &[Action] = &[
    // ---- taking work ----
    Action {
        name: "Take a task",
        group: "Work",
        trigger: "A task arrives from the console, Geeg or any sender (POST /api/tasks)",
        data: "The goal and sender into the office's queue; nothing to the model yet",
        why: "The office must know what to do and who asked",
        shows: "Inbox tray glows; the agent heads to its office; screen: task received",
        cost: "0",
        events: &[EventKind::TaskReceived],
        tool: None,
    },
    Action {
        name: "Wait for a power turn",
        group: "Work",
        trigger: "A phone office starts a task while the power rule is full",
        data: "Nothing",
        why: "At most 3 phones work at once, 20 s apart, one of P1/P2/P4",
        shows: "Screen: waiting for this phone's turn; the agent waits at its door bell",
        cost: "0",
        events: &[EventKind::Waiting],
        tool: None,
    },
    Action {
        name: "Receive input files",
        group: "Work",
        trigger: "The task carries files or data",
        data: "Each file into inbox/; only names and sizes go to the model",
        why: "The model reads a file only if it needs it, so unread files cost nothing",
        shows: "Screen: input placed; inbox tray",
        cost: "0 until read",
        events: &[EventKind::InputPlaced],
        tool: None,
    },
    Action {
        name: "Get briefed",
        group: "Work",
        trigger: "First turn of a task",
        data: "The office's purpose, rules and tool list, once, to the model",
        why: "The model needs its job and tools; nothing about looks or the building is sent",
        shows: "Screen: context built, with the size of each part",
        cost: "About 300–700 tokens, once per turn (cached on Claude)",
        events: &[EventKind::ContextBuilt],
        tool: None,
    },
    Action {
        name: "Think",
        group: "Work",
        trigger: "Each turn",
        data: "The conversation so far to the model; its next step back",
        why: "Only the model decides the next step",
        shows: "Agent at its desk; screen: model call and reply with tokens",
        cost: "The turn's tokens",
        events: &[EventKind::ModelCall, EventKind::ModelReply],
        tool: None,
    },
    Action {
        name: "Keep the context lean",
        group: "Work",
        trigger: "The conversation nears the model's window, or a tool result is long",
        data: "Older tool results are shortened in what is sent; the full text stays in the log",
        why: "Re-sending stale results every turn wastes tokens",
        shows: "Screen: trimmed, with bytes saved",
        cost: "Saves tokens",
        events: &[EventKind::Trimmed],
        tool: None,
    },
    Action {
        name: "Save progress",
        group: "Work",
        trigger: "After every turn",
        data: "The task, conversation and counts into .room/checkpoint.json",
        why: "Work can be read back after a restart",
        shows: "Screen: checkpoint",
        cost: "0",
        events: &[EventKind::Checkpoint],
        tool: None,
    },
    Action {
        name: "Finish",
        group: "Work",
        trigger: "The model calls done, or answers with no tool call",
        data: "The summary and artifact list back to the sender (GET /api/tasks/<id>)",
        why: "The sender gets exactly one outcome",
        shows: "Agent at the outbox; screen: task finished; record grows",
        cost: "0",
        events: &[EventKind::TaskFinished],
        tool: Some("done"),
    },
    Action {
        name: "Fail and say why",
        group: "Work",
        trigger: "The model's server fails, a limit is hit, or the task is refused",
        data: "The reason back to the sender; no other model is tried",
        why: "A missing or failing model must fail clearly, not be swapped behind the owner's back",
        shows: "Screen: error; mood may turn frustrated",
        cost: "0",
        events: &[EventKind::Error],
        tool: None,
    },
    // ---- tools at the stations ----
    Action {
        name: "Look around a folder",
        group: "Stations",
        trigger: "The model calls fs.list",
        data: "Names and sizes in one folder of the office, to the model",
        why: "To find what to read without reading it",
        shows: "Bookshelf",
        cost: "A few tokens per entry",
        events: &[EventKind::ToolCall, EventKind::ToolResult],
        tool: Some("fs.list"),
    },
    Action {
        name: "Read a file",
        group: "Stations",
        trigger: "The model calls fs.read",
        data: "The file, or the lines asked for, up to the office's read limit",
        why: "The model needs the content; the limit keeps one read from flooding the context",
        shows: "Bookshelf; open it to see which files were read",
        cost: "The text read",
        events: &[EventKind::ToolCall, EventKind::ToolResult],
        tool: Some("fs.read"),
    },
    Action {
        name: "Search files",
        group: "Stations",
        trigger: "The model calls fs.search",
        data: "Matching lines only, at most 40",
        why: "Cheaper than reading whole files",
        shows: "Bookshelf",
        cost: "The matches",
        events: &[EventKind::ToolCall, EventKind::ToolResult],
        tool: Some("fs.search"),
    },
    Action {
        name: "Write a file",
        group: "Stations",
        trigger: "The model calls fs.write",
        data: "The file into the office's folder, within its quota",
        why: "Work products live in the office",
        shows: "Computer; open it to see the files",
        cost: "The text written",
        events: &[EventKind::ToolCall, EventKind::ToolResult],
        tool: Some("fs.write"),
    },
    Action {
        name: "Edit a file",
        group: "Stations",
        trigger: "The model calls fs.edit",
        data: "Only the old and new text, not the whole file",
        why: "A small change costs a small message",
        shows: "Computer",
        cost: "The changed text",
        events: &[EventKind::ToolCall, EventKind::ToolResult],
        tool: Some("fs.edit"),
    },
    Action {
        name: "Run a command",
        group: "Stations",
        trigger: "The model calls shell.run",
        data: "The command line to the sandbox; output (cut to the limit) back",
        why: "To build, test and check work",
        shows: "Terminal; open it to see commands and output",
        cost: "The output kept",
        events: &[
            EventKind::ToolCall,
            EventKind::ApprovalAsked,
            EventKind::ApprovalAnswered,
            EventKind::ToolResult,
        ],
        tool: Some("shell.run"),
    },
    Action {
        name: "Hand back a result file",
        group: "Stations",
        trigger: "The model calls artifact.save",
        data: "A copy into out/ with its SHA-256",
        why: "The sender gets named, checkable files",
        shows: "Outbox",
        cost: "A few tokens",
        events: &[EventKind::ToolCall, EventKind::ToolResult],
        tool: Some("artifact.save"),
    },
    Action {
        name: "Keep a step list",
        group: "Stations",
        trigger: "The model calls todo.set",
        data: "Up to 12 short steps, kept by the office",
        why: "The owner sees the plan; the model keeps its place",
        shows: "Whiteboard; character page",
        cost: "The list",
        events: &[EventKind::ToolCall, EventKind::ToolResult],
        tool: Some("todo.set"),
    },
    Action {
        name: "Ask the owner",
        group: "Stations",
        trigger: "A side-effect tool that is not pre-approved",
        data: "The tool and its arguments to the approval queue; yes or no back",
        why: "Side effects need the owner's yes; no answer in 15 minutes is a no",
        shows: "Door bell; the approval card on the console",
        cost: "0",
        events: &[EventKind::ApprovalAsked, EventKind::ApprovalAnswered],
        tool: None,
    },
    // ---- working together ----
    Action {
        name: "Hand work to another agent",
        group: "Together",
        trigger: "The model calls handoff",
        data: "A new task with copies of the named files to the agent or kind of work named, sent when this task ends",
        why: "Each agent does what its office is built for; personal tasks never reach a phone; at most two hand-offs in a row",
        shows: "Outbox, then the other agent's inbox tray; both screens",
        cost: "The receiver's own turns",
        events: &[
            EventKind::ToolCall,
            EventKind::ToolResult,
            EventKind::Handoff,
        ],
        tool: Some("handoff"),
    },
    Action {
        name: "Chat in a shared place",
        group: "Together",
        trigger: "Two idle agents in the same shared place",
        data: "A scripted line, drawn as a speech bubble",
        why: "Life in the building; nothing leaves the program",
        shows: "Speech bubble on the map",
        cost: "0 (no model)",
        events: &[],
        tool: None,
    },
    // ---- the building ----
    Action {
        name: "Walk to the office",
        group: "Building",
        trigger: "A task is queued or running",
        data: "Nothing; the path is worked out by the program",
        why: "The owner sees who is working, and where",
        shows: "The agent walks tile by tile along the corridors",
        cost: "0",
        events: &[],
        tool: None,
    },
    Action {
        name: "Go to the right station",
        group: "Building",
        trigger: "What the model is doing changes (thinking, reading, writing, running, waiting)",
        data: "Nothing",
        why: "The station shows the real activity at that moment",
        shows: "Desk, bookshelf, computer, terminal, door bell, outbox",
        cost: "0",
        events: &[],
        tool: None,
    },
    Action {
        name: "Follow the routine",
        group: "Building",
        trigger: "No task, on the building clock",
        data: "Nothing",
        why: "Idle agents live in the building: gym, library, meals, rest in their own room",
        shows: "The agent at the routine object",
        cost: "0",
        events: &[],
        tool: None,
    },
    Action {
        name: "Stay on duty",
        group: "Building",
        trigger: "Fewer than two agents are working or on duty",
        data: "Nothing",
        why: "Some agents are always at their desks, ready",
        shows: "The agent at its desk, idle",
        cost: "0",
        events: &[],
        tool: None,
    },
    // ---- the agent itself ----
    Action {
        name: "Change model",
        group: "Agent",
        trigger: "The owner plugs another model (POST /api/agents/<id>/plug)",
        data: "The new binding into the manifest file; it takes effect between tasks",
        why: "Any model can be plugged in without touching anything else",
        shows: "Screen: model plugged; character page; record",
        cost: "0",
        events: &[EventKind::ModelPlugged],
        tool: None,
    },
    Action {
        name: "Report status",
        group: "Agent",
        trigger: "The console asks (GET /api/state, a few times a second)",
        data: "Activity, place, task, todo, counts and the newest screen lines",
        why: "The owner watches in real time",
        shows: "The map, the minimap and the character page",
        cost: "0",
        events: &[],
        tool: None,
    },
    Action {
        name: "Grow its record",
        group: "Agent",
        trigger: "A task ends, a model is plugged, a level is reached",
        data: "Counts and one line into data/agents/<id>/record.json",
        why: "Each agent develops over time from what it did",
        shows: "Character page: level, skills, mood, history",
        cost: "0",
        events: &[],
        tool: None,
    },
    Action {
        name: "Check the phone",
        group: "Agent",
        trigger: "Every 30 s, for agents whose model is on a phone",
        data: "One small GET to the model server's /health",
        why: "To show a phone that dropped off before a task is sent to it",
        shows: "Health dot: ok, unreachable",
        cost: "0 tokens; a few bytes",
        events: &[],
        tool: None,
    },
];

/// The table as Markdown, for `ACTIONS.md`.
pub fn markdown() -> String {
    let mut out = String::from(
        "# What each agent can do\n\nWritten by `ghq actions` from `src/actions.rs`. Every action has a trigger, the data it\nmoves and why, where it shows, and what it costs in model tokens.\n",
    );
    let mut group = "";
    for a in ACTIONS {
        if a.group != group {
            group = a.group;
            out.push_str(&format!(
                "\n## {group}\n\n| Action | Starts when | Data that moves | Why | Shows | Tokens |\n|---|---|---|---|---|---|\n"
            ));
        }
        out.push_str(&format!(
            "| {} | {} | {} | {} | {} | {} |\n",
            a.name, a.trigger, a.data, a.why, a.shows, a.cost
        ));
    }
    out
}
