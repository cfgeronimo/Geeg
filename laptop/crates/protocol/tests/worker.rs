//! The worker's messages of Gate 4 (`docs/PROTOCOL.md`, sections 7, 8, 11 and 12) against the
//! schemas and the examples in `protocol/v1`, and the one function that builds a worker packet.

use std::collections::BTreeSet;
use std::fs;
use std::path::PathBuf;

use geeg_protocol::messages::{
    ArtifactStatus, DeclineReason, Frame, Kind, LedgerAck, LedgerAppend, LedgerEntry, Outcome,
    TaskCancel, TaskClaim, TaskDecline, TaskOffer, TaskProgress, TaskResult, packet_of,
};
use geeg_protocol::schema::{Schema, validate, validate_frame};
use geeg_protocol::types::{
    Action, ApprovalMode, ApprovalPolicy, ArtifactPolicy, ArtifactRef, Budget, Constraint,
    DeviceId, Envelope, ErrorCode, Inputs, LeaseId, LeaseSpec, Origin, ProtocolError, Requirement,
    RetrySpec, Sensitivity, TaskId, TaskKind,
};
use serde::Serialize;
use serde::de::DeserializeOwned;
use serde_json::{Map, Value, json};
use uuid::Uuid;

fn example(name: &str) -> Value {
    let path = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("../../../protocol/v1/examples/valid")
        .join(name);
    let text = fs::read_to_string(&path).unwrap_or_else(|e| panic!("{}: {e}", path.display()));
    serde_json::from_str(&text).unwrap()
}

/// Reads an example frame as `T`, writes it again, and checks that the schema still accepts it
/// and that nothing the example said was lost.
fn round_trip<T: Serialize + DeserializeOwned + PartialEq + std::fmt::Debug>(
    file: &str,
    kind: Kind,
) -> T {
    let original = example(file);
    let frame = Frame::from_value(original.clone()).unwrap_or_else(|e| panic!("{file}: {e}"));
    assert_eq!(frame.kind(), Some(kind), "{file}");
    let body: T = frame.body_as().unwrap_or_else(|e| panic!("{file}: {e}"));
    let mut rebuilt = frame.clone();
    rebuilt.body = serde_json::to_value(&body).unwrap();
    let written = serde_json::to_value(&rebuilt).unwrap();
    validate_frame(&written).unwrap_or_else(|e| panic!("{file} written again: {e}"));
    assert_eq!(
        written["body"], original["body"],
        "{file}: the body changed"
    );
    let again: T = Frame::from_value(written).unwrap().body_as().unwrap();
    assert_eq!(again, body, "{file}");
    body
}

#[test]
fn every_gate_4_example_reads_into_its_type_and_writes_the_same_json() {
    let offer: TaskOffer = round_trip("task-messages.offer.json", Kind::TaskOffer);
    assert_eq!(offer.attempt, 1);
    assert_eq!(offer.packet.kind, TaskKind::Work);
    assert_eq!(offer.packet.remaining_s, Some(540));

    let claim: TaskClaim = round_trip("task-messages.claim.json", Kind::TaskClaim);
    assert_eq!(claim.lease_id, offer.lease_id);

    let decline: TaskDecline = round_trip("task-messages.decline.json", Kind::TaskDecline);
    assert_eq!(decline.reason, DeclineReason::Battery);

    let progress: TaskProgress = round_trip("task-messages.progress.json", Kind::TaskProgress);
    assert_eq!(progress.note.as_deref(), Some("Running."));

    let done: TaskResult = round_trip("task-messages.result-succeeded.json", Kind::TaskResult);
    assert_eq!(done.outcome, Outcome::Succeeded);
    assert_eq!(done.artifacts.len(), 1);

    let failed: TaskResult = round_trip("task-messages.result-failed.json", Kind::TaskResult);
    assert_eq!(failed.outcome, Outcome::Failed);
    assert_eq!(failed.error.map(|e| e.code), Some(ErrorCode::Internal));

    let cancel: TaskCancel = round_trip("task-messages.cancel.json", Kind::TaskCancel);
    assert!(cancel.reason.is_some());

    let append: LedgerAppend = round_trip("ledger.append.json", Kind::LedgerAppend);
    assert_eq!(append.entries[0].seq, 1);

    let ack: LedgerAck = round_trip("ledger.ack.json", Kind::LedgerAck);
    assert_eq!(ack.up_to_seq, 1);
}

/// An envelope with every field the laptop knows set, each to a value that can be found again.
fn full_envelope() -> Envelope {
    let mut args = Map::new();
    args.insert("command".to_string(), json!("uname -a"));
    Envelope {
        task_id: TaskId(Uuid::from_u128(0x1111)),
        idempotency_key: "key-of-the-origin-7f3a".to_string(),
        origin: Origin::N30,
        origin_device_id: Some(DeviceId::parse("0123456789abcdef0123456789abcdef").unwrap()),
        parent_task_id: Some(TaskId(Uuid::from_u128(0x2222))),
        correlation_id: Some(Uuid::from_u128(0x3333)),
        depends_on: vec![TaskId(Uuid::from_u128(0x4444))],
        kind: TaskKind::Work,
        task_class: "probe.uname".to_string(),
        sensitivity: Sensitivity::Work,
        goal: "Report the kernel version.".to_string(),
        inputs: Some(Inputs {
            action: Action::Shell,
            args: Some(args),
            input_artifacts: vec![ArtifactRef {
                name: "in.txt".to_string(),
                sha256: "a".repeat(64),
                size_bytes: 3,
                media_type: None,
            }],
        }),
        constraints: vec![Constraint {
            name: "network".to_string(),
            value: Some(json!(false)),
            reason: "It needs no network.".to_string(),
        }],
        required_capabilities: vec![Requirement::named("required-capability-marker")],
        forbidden_capabilities: vec!["forbidden-capability-marker".to_string()],
        priority: 77,
        deadline_s: Some(600),
        created_at: 1_000_000,
        budget: Some(Budget {
            max_micro_dollars: Some(5),
            max_turns: Some(6),
            max_seconds: Some(70),
        }),
        approval_policy: Some(ApprovalPolicy {
            mode: ApprovalMode::Ask,
            on_denial: None,
        }),
        artifact_policy: Some(ArtifactPolicy {
            max_bytes: Some(1024),
            required_names: vec!["report.txt".to_string()],
        }),
        lease: Some(LeaseSpec {
            lease_ms: Some(45_000),
            heartbeat_interval_ms: Some(9_000),
        }),
        retry: Some(RetrySpec {
            max_tries: Some(4),
            wait_s: Some(8),
        }),
        idempotent: false,
    }
}

#[test]
fn a_packet_carries_only_the_listed_fields() {
    let envelope = full_envelope();
    let packet = packet_of(&envelope, 1_060_000).expect("a work task has a packet");
    let written = serde_json::to_value(&packet).unwrap();
    let keys: BTreeSet<&str> = written
        .as_object()
        .unwrap()
        .keys()
        .map(String::as_str)
        .collect();
    let listed: BTreeSet<&str> = [
        "task_id",
        "kind",
        "task_class",
        "goal",
        "inputs",
        "constraints",
        "budget",
        "artifact_policy",
        "idempotent",
        "remaining_s",
    ]
    .into_iter()
    .collect();
    assert!(
        keys.is_subset(&listed),
        "unlisted fields: {:?}",
        keys.difference(&listed)
    );

    // Nothing the worker must not see appears anywhere in it, under any name.
    let text = written.to_string();
    for secret in [
        "key-of-the-origin-7f3a",
        "0123456789abcdef0123456789abcdef",
        "00000000-0000-0000-0000-000000002222",
        "00000000-0000-0000-0000-000000003333",
        "00000000-0000-0000-0000-000000004444",
        "required-capability-marker",
        "forbidden-capability-marker",
        "n30",
        "\"personal\"",
        "45000",
    ] {
        assert!(
            !text.contains(secret),
            "the packet carries {secret}: {text}"
        );
    }
    assert_eq!(packet.kind, TaskKind::Work);
    assert_eq!(packet.goal, envelope.goal);
    assert!(!packet.idempotent);
    // 600 s from 1 000 000 ms, and 60 s of it are gone.
    assert_eq!(packet.remaining_s, Some(540));
}

#[test]
fn an_offer_the_laptop_builds_passes_the_schema() {
    let envelope = full_envelope();
    let offer = TaskOffer {
        task_id: envelope.task_id,
        attempt: 2,
        lease_id: LeaseId(Uuid::from_u128(0x5555)),
        lease_ms: 45_000,
        packet: packet_of(&envelope, 1_000_000).unwrap(),
    };
    let frame = Frame::new(Kind::TaskOffer, &offer);
    validate_frame(&serde_json::to_value(&frame).unwrap()).unwrap();
}

#[test]
fn an_agent_task_or_one_without_inputs_has_no_packet() {
    let mut agent = full_envelope();
    agent.kind = TaskKind::Agent;
    assert!(packet_of(&agent, 1_000_000).is_none());

    let mut bare = full_envelope();
    bare.inputs = None;
    assert!(packet_of(&bare, 1_000_000).is_none());
}

#[test]
fn the_time_left_counts_down_to_zero_and_never_below() {
    let envelope = full_envelope();
    assert_eq!(
        packet_of(&envelope, 1_000_000).unwrap().remaining_s,
        Some(600)
    );
    // Part of a second left counts as none: a worker must not start on time it does not have.
    assert_eq!(
        packet_of(&envelope, 1_599_500).unwrap().remaining_s,
        Some(0)
    );
    assert_eq!(
        packet_of(&envelope, 9_000_000).unwrap().remaining_s,
        Some(0)
    );

    let mut open_ended = full_envelope();
    open_ended.deadline_s = None;
    assert_eq!(packet_of(&open_ended, 5).unwrap().remaining_s, None);
}

#[test]
fn every_worker_message_the_worker_builds_passes_the_schema() {
    let task_id = TaskId(Uuid::from_u128(9));
    let lease_id = LeaseId(Uuid::from_u128(10));
    let frames = [
        Frame::new(
            Kind::TaskClaim,
            &TaskClaim {
                task_id,
                attempt: 1,
                lease_id,
            },
        ),
        Frame::new(
            Kind::TaskDecline,
            &TaskDecline {
                task_id,
                attempt: 1,
                lease_id,
                reason: DeclineReason::Heat,
                detail: None,
            },
        ),
        Frame::new(
            Kind::TaskProgress,
            &TaskProgress {
                task_id,
                attempt: 1,
                lease_id,
                note: None,
                output: Some("so far".to_string()),
            },
        ),
        Frame::new(
            Kind::TaskResult,
            &TaskResult {
                task_id,
                attempt: 1,
                lease_id,
                outcome: Outcome::Failed,
                exit_code: Some(2),
                summary: String::new(),
                artifacts: Vec::new(),
                run_ms: 5,
                error: Some(ProtocolError::new(ErrorCode::Internal, "It failed.")),
            },
        ),
        Frame::new(
            Kind::TaskCancel,
            &TaskCancel {
                task_id,
                reason: None,
            },
        ),
        Frame::new(
            Kind::LedgerAppend,
            &LedgerAppend {
                entries: vec![LedgerEntry {
                    seq: 3,
                    task_id,
                    attempt: 1,
                    action: "file.write".to_string(),
                    target: "out.txt".to_string(),
                    duration_ms: 2,
                    ok: true,
                    at: 1_797_578_400_900,
                }],
            },
        ),
        Frame::new(Kind::LedgerAck, &LedgerAck { up_to_seq: 3 }),
    ];
    for frame in frames {
        validate_frame(&serde_json::to_value(&frame).unwrap())
            .unwrap_or_else(|e| panic!("{}: {e}", frame.kind));
    }
}

#[test]
fn an_artifact_status_passes_its_schema() {
    let status = ArtifactStatus {
        sha256: "b".repeat(64),
        received_bytes: 10,
        complete: false,
    };
    let written = serde_json::to_value(&status).unwrap();
    // The status is a definition inside the artifact schema, so its shape is checked by hand
    // against that definition's required fields.
    for key in ["sha256", "received_bytes", "complete"] {
        assert!(written.get(key).is_some(), "{key}");
    }
    // A reference to an artifact is checked by the schema itself.
    let reference = ArtifactRef {
        name: "report.txt".to_string(),
        sha256: "c".repeat(64),
        size_bytes: 1,
        media_type: Some("text/plain".to_string()),
    };
    validate(Schema::Artifact, &serde_json::to_value(&reference).unwrap()).unwrap();
}
