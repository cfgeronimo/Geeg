//! Every file in `protocol/v1/examples/valid` passes its schema, and every file in
//! `examples/invalid` fails it. The Android side runs the same files at Gate 3, which keeps the
//! two implementations reading the schemas the same way (`docs/PROTOCOL.md`, section 16).
//!
//! An example is named `<schema>.<case>.json` and is checked against `<schema>.schema.json`.

use std::collections::BTreeSet;
use std::fs;
use std::path::PathBuf;

use geeg_protocol::schema::{self, Schema};
use serde_json::Value;

fn examples_dir(kind: &str) -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("../../../protocol/v1/examples")
        .join(kind)
}

/// Reads every example in a folder as (file name, schema, content).
fn examples(kind: &str) -> Vec<(String, Schema, Value)> {
    let mut found = Vec::new();
    for entry in fs::read_dir(examples_dir(kind)).expect("the examples folder exists") {
        let path = entry.expect("a readable folder entry").path();
        let name = path.file_name().unwrap().to_string_lossy().into_owned();
        let stem = name.split('.').next().unwrap();
        let schema =
            Schema::from_stem(stem).unwrap_or_else(|| panic!("{name}: no schema named '{stem}'"));
        let text = fs::read_to_string(&path).unwrap();
        let value = serde_json::from_str(&text).unwrap_or_else(|e| panic!("{name}: not JSON: {e}"));
        found.push((name, schema, value));
    }
    found.sort_by(|a, b| a.0.cmp(&b.0));
    found
}

#[test]
fn there_are_thirteen_schemas() {
    assert_eq!(Schema::ALL.len(), 13);
    let on_disk = fs::read_dir(examples_dir(".."))
        .unwrap()
        .filter(|e| {
            e.as_ref()
                .unwrap()
                .file_name()
                .to_string_lossy()
                .ends_with(".schema.json")
        })
        .count();
    assert_eq!(
        on_disk, 13,
        "protocol/v1 holds a schema file the crate does not know, or lacks one"
    );
}

#[test]
fn every_valid_example_passes_its_schema() {
    let all = examples("valid");
    assert!(all.len() >= 13, "only {} valid examples", all.len());
    let failures: Vec<String> = all
        .iter()
        .filter_map(|(name, schema, value)| {
            schema::validate(*schema, value)
                .err()
                .map(|e| format!("{name}: {e}"))
        })
        .collect();
    assert!(
        failures.is_empty(),
        "valid examples that failed:\n{}",
        failures.join("\n")
    );
}

#[test]
fn every_invalid_example_fails_its_schema() {
    let all = examples("invalid");
    assert!(all.len() >= 13, "only {} invalid examples", all.len());
    let passed: Vec<&str> = all
        .iter()
        .filter(|(_, schema, value)| schema::validate(*schema, value).is_ok())
        .map(|(name, _, _)| name.as_str())
        .collect();
    assert!(
        passed.is_empty(),
        "invalid examples that passed: {passed:?}"
    );
}

#[test]
fn every_schema_has_a_valid_and_an_invalid_example() {
    for kind in ["valid", "invalid"] {
        let covered: BTreeSet<&str> = examples(kind)
            .iter()
            .map(|(_, schema, _)| schema.stem())
            .collect::<Vec<_>>()
            .into_iter()
            .collect();
        let missing: Vec<&str> = Schema::ALL
            .iter()
            .map(|s| s.stem())
            .filter(|s| !covered.contains(s))
            .collect();
        assert!(
            missing.is_empty(),
            "schemas with no {kind} example: {missing:?}"
        );
    }
}

#[test]
fn a_frame_is_checked_through_to_its_body() {
    let mut frame: Value = serde_json::from_str(
        r#"{"v":1,"type":"heartbeat","msg_id":"5f0c7a52-9f1e-4d53-8a35-0c2c1c9b7a11","body":{"free_slots":1,"leases":[]}}"#,
    )
    .unwrap();
    assert!(schema::validate_frame(&frame).is_ok());
    frame["body"]["free_slots"] = Value::from(-1);
    assert!(schema::validate_frame(&frame).is_err());
}

#[test]
fn a_validation_error_says_where_and_never_repeats_the_value() {
    let secret = format!("sk-{}-{}", "ant", "api03-THISISAFAKEKEYFORTESTS000000");
    let frame = serde_json::json!({
        "v": 1, "type": "task.cancel", "msg_id": "5f0c7a52-9f1e-4d53-8a35-0c2c1c9b7a11",
        "body": { "task_id": secret }
    });
    let error = schema::validate_frame(&frame).unwrap_err().to_string();
    assert!(
        error.contains("/body/task_id"),
        "the error does not say where: {error}"
    );
    assert!(
        !error.contains("THISISAFAKEKEY"),
        "the error repeats the value: {error}"
    );
}
