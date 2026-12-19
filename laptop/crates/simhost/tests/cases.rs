//! The two cases of the first slice: a happy path, and a lease that runs out. Each is run from
//! its script twice and must give the same output, byte for byte.

use std::fs;
use std::path::PathBuf;
use std::process::{Command, Stdio};

use serde_json::Value;

fn case(name: &str) -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("cases")
        .join(name)
}

/// Runs the host on a script and returns (exit code, standard output).
fn run(script: &str) -> (i32, String) {
    let child = Command::new(env!("CARGO_BIN_EXE_geeg-simhost"))
        .stdin(Stdio::from(fs::File::open(case(script)).unwrap()))
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    let output = child.wait_with_output().unwrap();
    (
        output.status.code().unwrap_or(-1),
        String::from_utf8(output.stdout).unwrap(),
    )
}

fn lines(output: &str) -> Vec<Value> {
    output
        .lines()
        .map(|line| serde_json::from_str(line).unwrap())
        .collect()
}

/// The states one task went through, read from the effects.
fn states(output: &str) -> Vec<String> {
    lines(output)
        .iter()
        .flat_map(|line| line["effects"].as_array().cloned().unwrap_or_default())
        .filter(|effect| effect["effect"] == "state_changed")
        .map(|effect| {
            format!(
                "{}({})",
                effect["to"].as_str().unwrap(),
                effect["cause"].as_str().unwrap()
            )
        })
        .collect()
}

#[test]
fn the_happy_path_gives_the_same_output_twice_and_ends_in_succeeded() {
    let (code, first) = run("happy-path.jsonl");
    let (_, second) = run("happy-path.jsonl");
    assert_eq!(code, 0);
    assert_eq!(first, second);
    assert_eq!(
        states(&first),
        [
            "created(submitted)",
            "queued(dependencies_met)",
            "assigned(offered)",
            "running(claimed)",
            "succeeded(result)"
        ]
    );
    let last = lines(&first).pop().unwrap();
    assert_eq!(last["tasks"][0]["state"], "succeeded");
    assert_eq!(last["tasks"][0]["tries"], 1);
}

#[test]
fn a_lease_that_runs_out_gives_the_same_output_twice_and_the_task_is_tried_again() {
    let (code, first) = run("lease-runs-out.jsonl");
    let (_, second) = run("lease-runs-out.jsonl");
    assert_eq!(code, 0);
    assert_eq!(first, second);
    assert_eq!(
        states(&first),
        [
            "created(submitted)",
            "queued(dependencies_met)",
            "assigned(offered)",
            "running(claimed)",
            "queued(lease_expired)",
            "assigned(offered)",
            "running(claimed)",
            "succeeded(result)"
        ]
    );
    let all = lines(&first);
    let expiry = all
        .iter()
        .find(|line| {
            line["at"] == 34_500 && line["effects"].as_array().is_some_and(|e| !e.is_empty())
        })
        .expect("the lease runs out at 34.5 s");
    assert_eq!(expiry["effects"][0]["cause"], "lease_expired");
    assert!(
        all.iter()
            .any(|line| line["at"] == 34_499
                && line["effects"].as_array().is_some_and(|e| e.is_empty())),
        "one millisecond earlier nothing happens"
    );
    let offers: Vec<&Value> = all
        .iter()
        .flat_map(|line| {
            line["effects"]
                .as_array()
                .unwrap_or(const { &Vec::new() })
                .iter()
        })
        .filter(|e| e["effect"] == "offer")
        .collect();
    assert_eq!(offers.len(), 2);
    assert_ne!(
        offers[0]["device_id"], offers[1]["device_id"],
        "the second try goes to the device that still answers"
    );
    assert_eq!(all.last().unwrap()["tasks"][0]["tries"], 2);
}

#[test]
fn every_output_line_names_the_time_and_the_next_wakeup() {
    let (_, output) = run("happy-path.jsonl");
    for line in lines(&output) {
        assert!(line["at"].is_i64());
        assert!(line.get("next_wakeup").is_some());
    }
}

#[test]
fn a_line_that_is_not_an_event_stops_the_run_with_an_error() {
    let dir = std::env::temp_dir().join(format!("geeg-simhost-{}", std::process::id()));
    fs::create_dir_all(&dir).unwrap();
    let script = dir.join("bad.jsonl");
    fs::write(&script, "{\"at\": 1, \"event\": \"tick\"}\n{\"at\": 2, \"event\": \"no_such_event\"}\n{\"at\": 3, \"event\": \"tick\"}\n").unwrap();
    let output = Command::new(env!("CARGO_BIN_EXE_geeg-simhost"))
        .stdin(Stdio::from(fs::File::open(&script).unwrap()))
        .output()
        .unwrap();
    assert_eq!(output.status.code(), Some(1));
    let out = String::from_utf8(output.stdout).unwrap();
    assert_eq!(out.lines().count(), 2, "it stops at the bad line");
    assert!(lines(&out)[1]["error"].as_str().unwrap().contains("line 2"));
}

// ---- the eight-worker fan-out with two failures (Phase 2 acceptance) ----

fn device(n: u32) -> String {
    format!("{:032x}", 0xb0 + n)
}

fn fan_task(n: u32) -> String {
    format!("22222222-2222-4222-8222-{n:012x}")
}

/// The scenario: eight worker phones under the power policy for real phones, eight work tasks
/// of one job, offered in waves of three twenty seconds apart, each part on a phone of its own. Tasks 7 and 8 fail: one with an
/// error that cannot be retried, one that may be retried but has no try left.
fn fan_out() -> String {
    use serde_json::json;
    let mut lines: Vec<(i64, u32, Value)> = Vec::new();
    lines.push((0, 0, json!({ "at": 0, "cmd": "config", "config": {
        "lease_ms": 30000, "heartbeat_ms": 10000, "lease_grace_ms": 2000, "missed_heartbeats": 3,
        "max_tries": 3, "retry_wait_ms": 5000, "retry_wait_max_ms": 300000,
        "power": { "wave_size": 3, "wave_gap_ms": 20000, "battery_floor_pct": 40 }
    }})));
    for n in 1..=8 {
        lines.push((
            1000,
            n,
            json!({ "at": 1000, "event": "device_seen", "device": {
                "id": device(n), "tier": "worker", "capabilities": { "shell": 1.0 }, "slots": 1
            }}),
        ));
    }
    let tasks: Vec<Value> = (1..=8)
        .map(|n| {
            let mut task = json!({
                "task_id": fan_task(n), "idempotency_key": format!("fan-out-{n}"), "origin": "laptop",
                "origin_device_id": null, "correlation_id": "33333333-3333-4333-8333-333333333333",
                "kind": "work", "task_class": "fan_out.part", "sensitivity": "work",
                "goal": format!("Part {n} of eight."),
                "inputs": { "action": "probe", "input_artifacts": [] },
                "required_capabilities": [{ "name": "shell" }], "priority": 0, "created_at": 2000,
                "idempotent": true
            });
            if n >= 7 {
                task["retry"] = json!({ "max_tries": 1 });
            }
            task
        })
        .collect();
    lines.push((
        2000,
        0,
        json!({ "at": 2000, "event": "submit", "tasks": tasks }),
    ));
    for at in [22_000, 42_000] {
        lines.push((at, 0, json!({ "at": at, "event": "tick" })));
    }
    for at in (10_000..=100_000).step_by(10_000) {
        for n in 1..=8 {
            lines.push((at, n, json!({ "at": at, "event": "heartbeat", "device_id": device(n), "leases": "$held" })));
        }
    }
    let waves = [(2_000, 1..=3), (22_000, 4..=6), (42_000, 7..=8)];
    for (start, members) in waves {
        for n in members {
            let claim_at = start + 500;
            lines.push((
                claim_at,
                n,
                json!({ "at": claim_at, "event": "claim", "device_id": device(n),
                "task_id": fan_task(n), "attempt": 1, "lease_id": "$lease" }),
            ));
            // Each part runs long enough that the phones of every wave are still busy when the
            // next wave starts: all eight phones work.
            let done_at = start + 48_000;
            let mut report = json!({ "task_id": fan_task(n), "attempt": 1, "lease_id": "$lease",
                "outcome": "succeeded", "exit_code": 0, "summary": format!("Part {n} done."),
                "artifacts": [], "run_ms": 47_500 });
            if n >= 7 {
                report["outcome"] = json!("failed");
                report["exit_code"] = json!(1);
                report["summary"] = json!("");
                report["error"] = json!({ "code": "internal", "message": "The part failed.", "retryable": n == 8 });
            }
            lines.push((done_at, n, json!({ "at": done_at, "event": "result", "device_id": device(n), "report": report })));
        }
    }
    lines.push((110_000, 0, json!({ "at": 110_000, "cmd": "state" })));
    lines.sort_by_key(|(at, order, _)| (*at, *order));
    let mut text = String::new();
    for (_, _, line) in lines {
        text.push_str(&line.to_string());
        text.push('\n');
    }
    text
}

#[test]
fn the_fan_out_case_file_is_the_scenario_as_written_here() {
    let path = case("fan-out-eight-workers.jsonl");
    if std::env::var_os("GEEG_WRITE_CASES").is_some() {
        fs::write(&path, fan_out()).unwrap();
    }
    let stored = fs::read_to_string(&path)
        .unwrap_or_default()
        .replace("\r\n", "\n");
    // Line by line, as JSON: the order of keys inside a line depends on a feature of serde_json
    // that any crate of the workspace may switch on, and means nothing to the simulation host.
    let parse = |text: &str| -> Vec<Value> {
        text.lines()
            .map(|line| serde_json::from_str(line).expect("each line of the case is JSON"))
            .collect()
    };
    assert_eq!(
        parse(&stored),
        parse(&fan_out()),
        "the case file differs from the scenario: run the test once with GEEG_WRITE_CASES=1"
    );
}

#[test]
fn eight_workers_take_eight_parts_in_waves_and_two_fail() {
    let (code, first) = run("fan-out-eight-workers.jsonl");
    let (_, second) = run("fan-out-eight-workers.jsonl");
    assert_eq!(code, 0, "{first}");
    assert_eq!(first, second, "the same scenario gives the same trace");
    let all = lines(&first);
    // Offers by the time they were made: three waves, twenty seconds apart.
    let mut waves: Vec<(i64, usize)> = Vec::new();
    for line in &all {
        let offers = line["effects"].as_array().map_or(0, |effects| {
            effects.iter().filter(|e| e["effect"] == "offer").count()
        });
        if offers > 0 {
            waves.push((line["at"].as_i64().unwrap(), offers));
        }
    }
    assert_eq!(waves, [(2_000, 3), (22_000, 3), (42_000, 2)]);
    let state = all.last().unwrap();
    let states: Vec<&str> = state["tasks"]
        .as_array()
        .unwrap()
        .iter()
        .map(|task| task["state"].as_str().unwrap())
        .collect();
    assert_eq!(states.iter().filter(|s| **s == "succeeded").count(), 6);
    assert_eq!(states.iter().filter(|s| **s == "failed").count(), 2);
    assert_eq!(
        &states[6..],
        ["failed", "failed"],
        "parts 7 and 8 are the two failures"
    );
    // Each part ran on a phone of its own.
    let mut phones: Vec<String> = all
        .iter()
        .flat_map(|line| line["effects"].as_array().cloned().unwrap_or_default())
        .filter(|e| e["effect"] == "offer")
        .map(|e| e["device_id"].as_str().unwrap().to_string())
        .collect();
    phones.sort();
    phones.dedup();
    assert_eq!(phones.len(), 8);
}
