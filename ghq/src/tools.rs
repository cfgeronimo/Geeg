//! The room's tools (`ROOMS.md`, section 4).
//!
//! The same small set is in every room, so any model learns it once. Each tool has a class:
//! read-only tools run straight away; side-effect tools ask first unless the owner pre-approved
//! them in the room's manifest. Descriptions are short on purpose: they are sent with every
//! call, so each word costs tokens on every turn.
//!
//! Models without tool support use the written form in `text_protocol`.

use serde_json::{Value, json};
use sha2::{Digest, Sha256};

use crate::model::ToolSpec;
use crate::sandbox::Sandbox;
use crate::spec::ToolClass;
use crate::workspace::{OUT, Workspace};

/// The built-in tools: name, class, and what the model is told.
const BUILTINS: &[(&str, ToolClass, &str)] = &[
    (
        "fs.list",
        ToolClass::ReadOnly,
        "List a folder in the workspace.",
    ),
    (
        "fs.read",
        ToolClass::ReadOnly,
        "Read a text file. Optional from_line and lines pick a part.",
    ),
    (
        "fs.search",
        ToolClass::ReadOnly,
        "Find lines containing text, in a file or folder.",
    ),
    (
        "fs.write",
        ToolClass::SideEffect,
        "Write a whole file in the workspace.",
    ),
    (
        "fs.edit",
        ToolClass::SideEffect,
        "Replace text that occurs exactly once in a file.",
    ),
    (
        "shell.run",
        ToolClass::SideEffect,
        "Run a shell command in work/. Output is cut if long.",
    ),
    (
        "artifact.save",
        ToolClass::SideEffect,
        "Hand back a workspace file as part of the result.",
    ),
    (
        "todo.set",
        ToolClass::ReadOnly,
        "Replace your short step list; shown on the room's screen.",
    ),
    (
        "handoff",
        ToolClass::SideEffect,
        "Give part of the work to another agent, by agent or specialty, with files.",
    ),
    (
        "done",
        ToolClass::ReadOnly,
        "Finish the task with a short summary of the result.",
    ),
];

/// A built-in tool's class, or `None` if there is no such tool.
pub fn builtin_class(name: &str) -> Option<ToolClass> {
    BUILTINS
        .iter()
        .find(|(n, _, _)| *n == name)
        .map(|(_, c, _)| *c)
}

pub fn builtin_names() -> impl Iterator<Item = &'static str> {
    BUILTINS.iter().map(|(n, _, _)| *n)
}

fn parameters(name: &str) -> Value {
    let s = |d: &str| json!({"type": "string", "description": d});
    let n = || json!({"type": "integer", "minimum": 1});
    let (props, required): (Value, Vec<&str>) = match name {
        "fs.list" => (json!({"path": s("folder, default .")}), vec![]),
        "fs.read" => (
            json!({"path": s("file"), "from_line": n(), "lines": n()}),
            vec!["path"],
        ),
        "fs.search" => (
            json!({"text": s("text to find"), "path": s("file or folder, default .")}),
            vec!["text"],
        ),
        "fs.write" => (
            json!({"path": s("file"), "content": s("whole file")}),
            vec!["path", "content"],
        ),
        "fs.edit" => (
            json!({"path": s("file"), "old": s("exact text, once"), "new": s("replacement")}),
            vec!["path", "old", "new"],
        ),
        "shell.run" => (json!({"command": s("command line")}), vec!["command"]),
        "artifact.save" => (
            json!({"path": s("file in the workspace"), "name": s("name in out/, default same")}),
            vec!["path"],
        ),
        "todo.set" => (
            json!({"items": {"type": "array", "items": {"type": "string"}, "maxItems": 12}}),
            vec!["items"],
        ),
        "handoff" => (
            json!({"agent": s("agent id"), "specialty": s("or a kind of work"), "goal": s("what to do"),
                   "files": {"type": "array", "items": {"type": "string"}, "maxItems": 8}}),
            vec!["goal"],
        ),
        "done" => (
            json!({"summary": s("the result, briefly")}),
            vec!["summary"],
        ),
        _ => (json!({}), vec![]),
    };
    json!({"type": "object", "properties": props, "required": required})
}

/// The tools as the model is told about them, for the names given.
pub fn specs<'a>(names: impl Iterator<Item = &'a str>) -> Vec<ToolSpec> {
    names
        .filter_map(|name| {
            BUILTINS
                .iter()
                .find(|(n, _, _)| *n == name)
                .map(|(n, _, d)| ToolSpec {
                    name: (*n).to_owned(),
                    description: (*d).to_owned(),
                    parameters: parameters(n),
                })
        })
        .collect()
}

/// What a tool call did.
#[derive(Clone, Debug, PartialEq)]
pub struct ToolOutcome {
    /// What goes back to the model.
    pub text: String,
    /// False when the call failed; the text then says why, so the model can correct itself.
    pub ok: bool,
    /// What happened, for the screen: the path read, the command run.
    pub touched: String,
    /// What the room should do next because of the call.
    pub effect: Effect,
}

#[derive(Clone, Debug, PartialEq)]
pub enum Effect {
    None,
    Todo(Vec<String>),
    Artifact {
        name: String,
        sha256: String,
        bytes: u64,
    },
    Done(String),
    Handoff {
        agent: Option<String>,
        specialty: Option<String>,
        goal: String,
        files: Vec<String>,
    },
}

impl ToolOutcome {
    fn ok(text: String, touched: String) -> ToolOutcome {
        ToolOutcome {
            text,
            ok: true,
            touched,
            effect: Effect::None,
        }
    }

    fn fail(text: impl Into<String>, touched: String) -> ToolOutcome {
        ToolOutcome {
            text: format!("error: {}", text.into()),
            ok: false,
            touched,
            effect: Effect::None,
        }
    }
}

fn arg<'a>(args: &'a Value, key: &str) -> Option<&'a str> {
    args.get(key).and_then(Value::as_str)
}

/// Runs one built-in tool. The caller has already checked the grant and any approval.
pub fn run(name: &str, args: &Value, ws: &Workspace, sandbox: &dyn Sandbox) -> ToolOutcome {
    if let Some(raw) = args.get("_unparsed").and_then(Value::as_str) {
        return ToolOutcome::fail(
            format!(
                "the arguments were not JSON: {}",
                crate::screen::preview(raw, 80)
            ),
            name.to_owned(),
        );
    }
    match name {
        "fs.list" => list(ws, arg(args, "path").unwrap_or(".")),
        "fs.read" => read(ws, args),
        "fs.search" => search(ws, args),
        "fs.write" => {
            let (Some(path), Some(content)) = (arg(args, "path"), arg(args, "content")) else {
                return ToolOutcome::fail("needs path and content", "fs.write".into());
            };
            match ws.write(path, content.as_bytes()) {
                Ok(_) => ToolOutcome::ok(
                    format!("wrote {path} ({} bytes)", content.len()),
                    path.to_owned(),
                ),
                Err(e) => ToolOutcome::fail(e.to_string(), path.to_owned()),
            }
        }
        "fs.edit" => edit(ws, args),
        "shell.run" => {
            let Some(command) = arg(args, "command") else {
                return ToolOutcome::fail("needs command", "shell.run".into());
            };
            let output = sandbox.run(command, &ws.root().join(crate::workspace::WORK));
            let ok = output.exit_code == Some(0);
            ToolOutcome {
                text: output.for_model(),
                ok,
                touched: command.to_owned(),
                effect: Effect::None,
            }
        }
        "artifact.save" => artifact(ws, args),
        "todo.set" => {
            let items: Vec<String> = args
                .get("items")
                .and_then(Value::as_array)
                .map(|a| {
                    a.iter()
                        .filter_map(Value::as_str)
                        .take(12)
                        .map(|s| crate::screen::preview(s, 100))
                        .collect()
                })
                .unwrap_or_default();
            ToolOutcome {
                text: format!("{} steps set", items.len()),
                ok: true,
                touched: "todo".into(),
                effect: Effect::Todo(items),
            }
        }
        "handoff" => {
            let goal = arg(args, "goal").unwrap_or("").trim().to_owned();
            let agent = arg(args, "agent")
                .map(str::to_owned)
                .filter(|s| !s.is_empty());
            let specialty = arg(args, "specialty")
                .map(str::to_owned)
                .filter(|s| !s.is_empty());
            if goal.is_empty() || (agent.is_none() && specialty.is_none()) {
                return ToolOutcome::fail("needs goal, and agent or specialty", "handoff".into());
            }
            let files: Vec<String> = args
                .get("files")
                .and_then(Value::as_array)
                .map(|a| {
                    a.iter()
                        .filter_map(Value::as_str)
                        .take(8)
                        .map(str::to_owned)
                        .collect()
                })
                .unwrap_or_default();
            for f in &files {
                if let Err(e) = ws.resolve(f) {
                    return ToolOutcome::fail(format!("{f}: {e}"), "handoff".into());
                }
            }
            let to = agent.clone().or(specialty.clone()).unwrap_or_default();
            ToolOutcome {
                text: format!("handed to {to}; it starts when this task ends"),
                ok: true,
                touched: format!("handoff → {to}"),
                effect: Effect::Handoff {
                    agent,
                    specialty,
                    goal,
                    files,
                },
            }
        }
        "done" => {
            let summary = arg(args, "summary").unwrap_or("").trim().to_owned();
            if summary.is_empty() {
                return ToolOutcome::fail("say what the result is in summary", "done".into());
            }
            ToolOutcome {
                text: "finished".into(),
                ok: true,
                touched: "done".into(),
                effect: Effect::Done(summary),
            }
        }
        other => ToolOutcome::fail(format!("no tool named {other}"), other.to_owned()),
    }
}

fn list(ws: &Workspace, path: &str) -> ToolOutcome {
    let dir = match ws.resolve(path) {
        Ok(d) => d,
        Err(e) => return ToolOutcome::fail(e.to_string(), path.to_owned()),
    };
    let entries = match std::fs::read_dir(&dir) {
        Ok(e) => e,
        Err(e) => return ToolOutcome::fail(e.to_string(), path.to_owned()),
    };
    let mut lines: Vec<String> = entries
        .flatten()
        .filter(|e| e.path() != ws.private_dir())
        .map(|e| {
            let name = e.file_name().to_string_lossy().into_owned();
            match e.metadata() {
                Ok(m) if m.is_dir() => format!("{name}/"),
                Ok(m) => format!("{name} {}", m.len()),
                Err(_) => name,
            }
        })
        .collect();
    lines.sort();
    if lines.is_empty() {
        lines.push("(empty)".into());
    }
    ToolOutcome::ok(lines.join("\n"), path.to_owned())
}

fn read(ws: &Workspace, args: &Value) -> ToolOutcome {
    let Some(path) = arg(args, "path") else {
        return ToolOutcome::fail("needs path", "fs.read".into());
    };
    let from = args.get("from_line").and_then(Value::as_u64);
    let count = args.get("lines").and_then(Value::as_u64);
    if from.is_none() && count.is_none() {
        return match ws.read(path) {
            Ok((data, full)) => {
                let mut text = String::from_utf8_lossy(&data).into_owned();
                if full > data.len() as u64 {
                    text.push_str(&format!(
                        "\n[file is {full} bytes; showed {}. Use from_line and lines for more]",
                        data.len()
                    ));
                }
                ToolOutcome::ok(text, path.to_owned())
            }
            Err(e) => ToolOutcome::fail(e.to_string(), path.to_owned()),
        };
    }
    let full = match ws.resolve(path).map(std::fs::read) {
        Ok(Ok(d)) => d,
        Ok(Err(e)) => return ToolOutcome::fail(e.to_string(), path.to_owned()),
        Err(e) => return ToolOutcome::fail(e.to_string(), path.to_owned()),
    };
    let text = String::from_utf8_lossy(&full);
    let start = from.unwrap_or(1).max(1) as usize;
    let take = count.unwrap_or(200) as usize;
    let max = ws.spec().max_read_bytes as usize;
    let mut out = String::new();
    let mut total_lines = 0;
    for (i, line) in text.lines().enumerate() {
        total_lines = i + 1;
        if i + 1 >= start && i + 1 < start + take && out.len() + line.len() < max {
            out.push_str(&format!("{}: {line}\n", i + 1));
        }
    }
    out.push_str(&format!("[{total_lines} lines in the file]"));
    ToolOutcome::ok(out, format!("{path}:{start}"))
}

fn search(ws: &Workspace, args: &Value) -> ToolOutcome {
    let Some(needle) = arg(args, "text").filter(|t| !t.is_empty()) else {
        return ToolOutcome::fail("needs text", "fs.search".into());
    };
    let path = arg(args, "path").unwrap_or(".");
    let start = match ws.resolve(path) {
        Ok(p) => p,
        Err(e) => return ToolOutcome::fail(e.to_string(), path.to_owned()),
    };
    const MAX_HITS: usize = 40;
    let mut hits = Vec::new();
    let mut stack = vec![start];
    let skip = ws.private_dir();
    while let Some(p) = stack.pop() {
        if hits.len() >= MAX_HITS {
            break;
        }
        if p == skip {
            continue;
        }
        let Ok(meta) = std::fs::symlink_metadata(&p) else {
            continue;
        };
        if meta.is_dir() {
            if let Ok(entries) = std::fs::read_dir(&p) {
                let mut kids: Vec<_> = entries.flatten().map(|e| e.path()).collect();
                kids.sort();
                kids.reverse();
                stack.extend(kids);
            }
        } else if meta.is_file()
            && meta.len() <= 2 * 1024 * 1024
            && let Ok(text) = std::fs::read_to_string(&p)
        {
            let rel = p
                .strip_prefix(ws.root())
                .map(|r| r.to_string_lossy().replace('\\', "/"))
                .unwrap_or_default();
            for (i, line) in text.lines().enumerate() {
                if line.contains(needle) {
                    hits.push(format!(
                        "{rel}:{}: {}",
                        i + 1,
                        crate::screen::preview(line.trim(), 120)
                    ));
                    if hits.len() >= MAX_HITS {
                        break;
                    }
                }
            }
        }
    }
    let mut text = if hits.is_empty() {
        "no matches".to_owned()
    } else {
        hits.join("\n")
    };
    if hits.len() >= MAX_HITS {
        text.push_str(&format!(
            "\n[stopped at {MAX_HITS} matches; narrow the search]"
        ));
    }
    ToolOutcome::ok(text, format!("{path} ~ {needle}"))
}

fn edit(ws: &Workspace, args: &Value) -> ToolOutcome {
    let (Some(path), Some(old), Some(new)) =
        (arg(args, "path"), arg(args, "old"), arg(args, "new"))
    else {
        return ToolOutcome::fail("needs path, old and new", "fs.edit".into());
    };
    if old.is_empty() {
        return ToolOutcome::fail("old must not be empty", path.to_owned());
    }
    let current = match ws.resolve(path).map(std::fs::read_to_string) {
        Ok(Ok(t)) => t,
        Ok(Err(e)) => return ToolOutcome::fail(e.to_string(), path.to_owned()),
        Err(e) => return ToolOutcome::fail(e.to_string(), path.to_owned()),
    };
    match current.matches(old).count() {
        0 => ToolOutcome::fail("old text not found; read the file first", path.to_owned()),
        1 => {
            let updated = current.replacen(old, new, 1);
            match ws.write(path, updated.as_bytes()) {
                Ok(_) => ToolOutcome::ok(format!("edited {path}"), path.to_owned()),
                Err(e) => ToolOutcome::fail(e.to_string(), path.to_owned()),
            }
        }
        n => ToolOutcome::fail(
            format!("old text occurs {n} times; include more around it"),
            path.to_owned(),
        ),
    }
}

fn artifact(ws: &Workspace, args: &Value) -> ToolOutcome {
    let Some(path) = arg(args, "path") else {
        return ToolOutcome::fail("needs path", "artifact.save".into());
    };
    let source = match ws.resolve(path) {
        Ok(p) => p,
        Err(e) => return ToolOutcome::fail(e.to_string(), path.to_owned()),
    };
    let data = match std::fs::read(&source) {
        Ok(d) => d,
        Err(e) => return ToolOutcome::fail(e.to_string(), path.to_owned()),
    };
    let name = arg(args, "name").map(str::to_owned).unwrap_or_else(|| {
        source
            .file_name()
            .map(|n| n.to_string_lossy().into_owned())
            .unwrap_or_else(|| "result".into())
    });
    if name.contains(['/', '\\']) || name.starts_with('.') {
        return ToolOutcome::fail("name must be a plain file name", path.to_owned());
    }
    let target = format!("{OUT}/{name}");
    let already_there = ws.resolve(&target).ok() == Some(source.clone());
    if !already_there && let Err(e) = ws.write(&target, &data) {
        return ToolOutcome::fail(e.to_string(), path.to_owned());
    }
    let sha256 = hex(&Sha256::digest(&data));
    let bytes = data.len() as u64;
    ToolOutcome {
        text: format!("saved out/{name} ({bytes} bytes)"),
        ok: true,
        touched: target,
        effect: Effect::Artifact {
            name,
            sha256,
            bytes,
        },
    }
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

/// The written tool form, for models that have no tool fields (`ToolCallStyle::Text`).
///
/// The model writes one line per call: `CALL <tool> <json arguments>`. Results come back as a
/// user message starting `RESULT <tool>:`. One line costs few tokens and small models copy it
/// reliably.
pub mod text_protocol {
    use serde_json::Value;

    use crate::model::{ToolCall, ToolSpec};

    /// The part of the instructions that teaches the form. Kept short: it is sent every turn.
    pub fn instructions(tools: &[ToolSpec]) -> String {
        let mut out = String::from(
            "Tools: to use one, write a line `CALL <tool> <json>` and stop. \
             You get `RESULT <tool>: ...` back. End with CALL done.\n",
        );
        for t in tools {
            let props = t
                .parameters
                .get("properties")
                .and_then(Value::as_object)
                .map(|p| p.keys().cloned().collect::<Vec<_>>().join(","))
                .unwrap_or_default();
            out.push_str(&format!("- {} {{{}}}: {}\n", t.name, props, t.description));
        }
        out
    }

    /// The calls written in a reply. Text that is not a call is left for the screen.
    pub fn parse(reply: &str, first_id: usize) -> Vec<ToolCall> {
        let mut calls = Vec::new();
        for line in reply.lines() {
            let line = line.trim().trim_start_matches('`').trim();
            let Some(rest) = line.strip_prefix("CALL ") else {
                continue;
            };
            let rest = rest.trim().trim_end_matches('`');
            let (name, json) = match rest.find(char::is_whitespace) {
                Some(i) => (&rest[..i], rest[i..].trim()),
                None => (rest, "{}"),
            };
            let arguments = if json.is_empty() {
                serde_json::json!({})
            } else {
                serde_json::from_str(json)
                    .unwrap_or_else(|_| serde_json::json!({"_unparsed": json}))
            };
            calls.push(ToolCall {
                id: format!("t{}", first_id + calls.len()),
                name: name.to_owned(),
                arguments,
            });
        }
        calls
    }

    pub fn result(tool: &str, text: &str) -> String {
        format!("RESULT {tool}: {text}")
    }
}
