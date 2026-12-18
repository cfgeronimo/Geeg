//! The Rust types write what the schemas accept, and read what the examples hold.

use std::fs;
use std::path::PathBuf;

use geeg_protocol::schema::{self, Schema};
use geeg_protocol::types::{Envelope, ErrorCode, ProtocolError, State};
use serde_json::Value;

fn example(name: &str) -> Value {
    let path = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("../../../protocol/v1/examples/valid")
        .join(name);
    serde_json::from_str(&fs::read_to_string(path).unwrap()).unwrap()
}

fn schema_enum(schema: Schema, pointer: &str) -> Vec<String> {
    let doc: Value = serde_json::from_str(schema.source()).unwrap();
    doc.pointer(pointer)
        .unwrap_or_else(|| panic!("{pointer} is not in {}", schema.stem()))
        .as_array()
        .unwrap()
        .iter()
        .map(|v| v.as_str().unwrap().to_string())
        .collect()
}

#[test]
fn the_states_are_the_ten_in_the_schema() {
    let ours: Vec<String> = State::ALL.iter().map(|s| s.as_str().to_string()).collect();
    assert_eq!(ours, schema_enum(Schema::TaskMessages, "/$defs/state/enum"));
    assert_eq!(ours.len(), 10);
}

#[test]
fn a_state_is_written_as_its_schema_name() {
    assert_eq!(
        serde_json::to_value(State::NeedsApproval).unwrap(),
        Value::from("needs_approval")
    );
    assert_eq!(
        serde_json::from_value::<State>(Value::from("canceled")).unwrap(),
        State::Canceled
    );
}

#[test]
fn the_terminal_states_are_succeeded_failed_canceled_and_expired() {
    let terminal: Vec<State> = State::ALL
        .iter()
        .copied()
        .filter(|s| s.is_terminal())
        .collect();
    assert_eq!(
        terminal,
        [
            State::Succeeded,
            State::Failed,
            State::Canceled,
            State::Expired
        ]
    );
}

#[test]
fn the_error_codes_are_the_ones_in_the_schema() {
    let ours: Vec<String> = ErrorCode::ALL
        .iter()
        .map(|c| c.as_str().to_string())
        .collect();
    assert_eq!(ours, schema_enum(Schema::Error, "/properties/code/enum"));
}

#[test]
fn an_error_is_written_in_a_form_the_schema_accepts() {
    let error = ProtocolError::new(ErrorCode::LeaseExpired, "The lease ran out.");
    assert!(error.retryable, "a lease that ran out can be retried");
    let written = serde_json::to_value(&error).unwrap();
    schema::validate(Schema::Error, &written).unwrap();
    assert_eq!(written["code"], "lease_expired");
}

#[test]
fn only_some_errors_can_be_retried() {
    assert!(ErrorCode::LeaseExpired.retryable_by_default());
    assert!(ErrorCode::Internal.retryable_by_default());
    for code in [
        ErrorCode::BadMessage,
        ErrorCode::NoCapableDevice,
        ErrorCode::DependencyFailed,
        ErrorCode::Canceled,
        ErrorCode::PolicyBlocked,
    ] {
        assert!(!code.retryable_by_default(), "{code:?}");
    }
}

#[test]
fn the_full_envelope_example_reads_and_writes_back_unchanged() {
    let original = example("task-envelope.work-full.json");
    let envelope: Envelope = serde_json::from_value(original.clone()).unwrap();
    assert_eq!(serde_json::to_value(&envelope).unwrap(), original);
}

#[test]
fn the_minimal_envelope_example_reads_with_the_defaults() {
    let envelope: Envelope =
        serde_json::from_value(example("task-envelope.agent-minimal.json")).unwrap();
    assert!(envelope.depends_on.is_empty());
    assert!(envelope.required_capabilities.is_empty());
    assert!(envelope.inputs.is_none());
    assert!(envelope.idempotent);
}

#[test]
fn a_written_envelope_passes_the_schema() {
    for name in [
        "task-envelope.work-full.json",
        "task-envelope.agent-minimal.json",
    ] {
        let envelope: Envelope = serde_json::from_value(example(name)).unwrap();
        schema::validate(
            Schema::TaskEnvelope,
            &serde_json::to_value(&envelope).unwrap(),
        )
        .unwrap();
    }
}
