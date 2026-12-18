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
