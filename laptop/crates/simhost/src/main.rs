//! `geeg-simhost`: a headless host for the orchestrator.
//!
//! It reads one JSON object per line from standard input and writes one per line to standard
//! output. A line is an event with its time, `{"at": 2000, "event": "tick"}`, or a command:
//! `{"at": 2000, "cmd": "state"}` prints every task, and `{"at": 0, "cmd": "config", "config":
//! {...}}`, before any event, sets the orchestrator's settings, such as the power policy for real
//! phones, which a scenario turns on or off. The clock is the `at` of each line,
//! so a script gives the same output every time. The tester drives it at Gate 6.
//!
//! Two words stand in for values a script cannot know in advance: `"lease_id": "$lease"` is the
//! current lease of the event's task, and `"leases": "$held"` is every lease the device holds.

use std::io::{BufRead, Write};

use geeg_orchestrator::{Config, Event, Orchestrator};
use geeg_protocol::types::{DeviceId, TaskId};
use serde_json::{Value, json};

fn main() {
    let stdin = std::io::stdin();
    let mut stdout = std::io::stdout().lock();
    let mut orchestrator = Orchestrator::new(Config::default());
    for (index, line) in stdin.lock().lines().enumerate() {
        let number = index + 1;
        let line = match line {
            Ok(line) => line,
            Err(error) => fail(&mut stdout, number, &error.to_string()),
        };
        if line.trim().is_empty() {
            continue;
        }
        match step(&mut orchestrator, &line) {
            Ok(output) => writeln!(stdout, "{output}").expect("standard output is open"),
            Err(problem) => fail(&mut stdout, number, &problem),
        }
    }
}

fn fail(stdout: &mut impl Write, line: usize, problem: &str) -> ! {
    let _ = writeln!(
        stdout,
        "{}",
        json!({ "error": format!("line {line}: {problem}") })
    );
    std::process::exit(1);
}

/// Takes one input line and gives the output line for it.
fn step(orchestrator: &mut Orchestrator, line: &str) -> Result<Value, String> {
    let mut input: Value =
        serde_json::from_str(line).map_err(|error| format!("not JSON: {error}"))?;
    let at = input
        .get("at")
        .and_then(Value::as_i64)
        .ok_or("no time: every line needs \"at\"")?;
    let fields = input.as_object_mut().ok_or("not a JSON object")?;
    fields.remove("at");

    if let Some(command) = fields.get("cmd").and_then(Value::as_str) {
        if command == "config" {
            if orchestrator.tasks().next().is_some() || orchestrator.devices().next().is_some() {
                return Err("the settings are set before the first event".to_string());
            }
            let config: Config =
                serde_json::from_value(fields.get("config").cloned().unwrap_or_default())
                    .map_err(|error| format!("not settings: {error}"))?;
            *orchestrator = Orchestrator::new(config.clone());
            return Ok(json!({ "at": at, "config": config }));
        }
        if command != "state" {
            return Err(format!("unknown command '{command}'"));
        }
        let mut tasks: Vec<_> = orchestrator.tasks().collect();
        tasks.sort_by_key(|task| task.seq);
        let tasks: Vec<Value> = tasks
            .iter()
            .map(|task| json!({ "task_id": task.envelope.task_id, "state": task.state, "attempt": task.attempt, "tries": task.tries, "device_id": task.lease.as_ref().map(|l| &l.device_id), "error": task.error.as_ref().map(|e| e.code) }))
            .collect();
        return Ok(json!({ "at": at, "tasks": tasks, "next_wakeup": orchestrator.next_wakeup() }));
    }

    fill_in(orchestrator, &mut input)?;
    let event: Event =
        serde_json::from_value(input).map_err(|error| format!("not an event: {error}"))?;
    let effects = orchestrator.handle(at, event);
    Ok(json!({ "at": at, "effects": effects, "next_wakeup": orchestrator.next_wakeup() }))
}

/// Replaces `$lease` and `$held` with the values they stand for.
fn fill_in(orchestrator: &Orchestrator, input: &mut Value) -> Result<(), String> {
    let device: Option<DeviceId> = input
        .get("device_id")
        .and_then(Value::as_str)
        .and_then(DeviceId::parse);
    if input.get("leases").and_then(Value::as_str) == Some("$held") {
        let device = device.ok_or("\"$held\" needs a device_id")?;
        let held: Vec<Value> = orchestrator
            .tasks()
            .filter_map(|task| task.lease.as_ref())
            .filter(|lease| lease.device_id == device)
            .map(|lease| json!(lease.id))
            .collect();
        input["leases"] = Value::Array(held);
    }
    let holder = if input.get("report").is_some() {
        &mut input["report"]
    } else {
        input
    };
    if holder.get("lease_id").and_then(Value::as_str) == Some("$lease") {
        let task_id: TaskId = serde_json::from_value(holder["task_id"].clone())
            .map_err(|_| "\"$lease\" needs a task_id")?;
        let lease = orchestrator
            .task(task_id)
            .and_then(|task| task.lease.as_ref())
            .ok_or("the task has no lease now")?;
        holder["lease_id"] = json!(lease.id);
    }
    Ok(())
}
