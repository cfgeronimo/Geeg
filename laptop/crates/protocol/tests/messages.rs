//! The message types of Gate 3 against the schemas and the examples in `protocol/v1`.

use std::fs;
use std::path::PathBuf;

use geeg_protocol::messages::{
    AnsweredBy, ApprovalAnswer, ApprovalDecision, ApprovalRequest, ApprovalResolved,
    ApprovalResult, ApprovalScope, Challenge, Frame, Heartbeat, HeartbeatAck, Hello, KeyStorage,
    Kind, Manifest, PairConfirm, PairDone, PairLaptopConfirmed, PairReady, PairStart, Program,
    Proof, SnapshotTask, SyncSnapshot, TaskAccepted, TaskStateBody, TaskSubmit, ToolClass, Unpair,
    Welcome, WelcomeLimits, WireTier, decode_base64, encode_base64,
};
use geeg_protocol::schema::validate_frame;
use geeg_protocol::types::{
    DeviceId, ErrorCode, LeaseId, Origin, ProtocolError, Sensitivity, State, TaskId, TaskKind,
};
use serde::Serialize;
use serde::de::DeserializeOwned;
use serde_json::{Value, json};
use uuid::Uuid;

fn example(name: &str) -> Value {
    let path = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("../../../protocol/v1/examples/valid")
        .join(name);
    let text = fs::read_to_string(&path).unwrap_or_else(|e| panic!("{}: {e}", path.display()));
    serde_json::from_str(&text).unwrap()
}

/// Every key the type wrote must hold what the example held. A key the type does not know may
/// be missing: a receiver ignores it.
fn assert_kept(written: &Value, original: &Value, at: &str) {
    match (written, original) {
        (Value::Object(written), Value::Object(original)) => {
            for (key, value) in written {
                let Some(before) = original.get(key) else {
                    // A default the type fills in, such as an empty list.
                    continue;
                };
                assert_kept(value, before, &format!("{at}.{key}"));
            }
        }
        (Value::Array(written), Value::Array(original)) => {
            assert_eq!(written.len(), original.len(), "{at}");
            for (index, (a, b)) in written.iter().zip(original).enumerate() {
                assert_kept(a, b, &format!("{at}[{index}]"));
            }
        }
        (a, b) => assert_eq!(a, b, "{at}"),
    }
}

/// Reads an example frame as `T`, writes it again, and checks the schema still accepts it.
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
    assert_kept(&written, &original, file);

    let again: T = Frame::from_value(written).unwrap().body_as().unwrap();
    assert_eq!(again, body, "{file}");
    body
}

#[test]
fn every_gate_3_example_reads_into_its_type_and_writes_valid_json() {
    let hello: Hello = round_trip("session.hello.json", Kind::Hello);
    assert_eq!(hello.versions, vec![1]);
    assert_eq!(hello.program, Program::Bridge);

    let challenge: Challenge = round_trip("session.challenge.json", Kind::Challenge);
    assert_eq!(decode_base64(&challenge.nonce).unwrap().len(), 32);

    let proof: Proof = round_trip("session.proof.json", Kind::Proof);
    assert_eq!(proof.manifest["program"], "bridge");

    let welcome: Welcome = round_trip("session.welcome.json", Kind::Welcome);
    assert_eq!(decode_base64(&welcome.session_token).unwrap().len(), 32);

    let start: PairStart = round_trip("pairing.pair-start.json", Kind::PairStart);
    assert!(!decode_base64(&start.public_key).unwrap().is_empty());
    round_trip::<PairReady>("pairing.pair-ready.json", Kind::PairReady);
    round_trip::<PairLaptopConfirmed>(
        "pairing.pair-laptop-confirmed.json",
        Kind::PairLaptopConfirmed,
    );
    let confirm: PairConfirm = round_trip("pairing.pair-confirm.json", Kind::PairConfirm);
    assert_eq!(confirm.keyed_hash.len(), 64);
    let done: PairDone = round_trip("pairing.pair-done.json", Kind::PairDone);
    assert!(matches!(done.tier, WireTier::Personal | WireTier::Worker));
    round_trip::<Unpair>("pairing.unpair.json", Kind::Unpair);

    round_trip::<Heartbeat>("heartbeat.full.json", Kind::Heartbeat);
    let minimal: Heartbeat = round_trip("heartbeat.minimal.json", Kind::Heartbeat);
    assert_eq!(minimal.battery_pct, None);
    round_trip::<HeartbeatAck>("heartbeat.ack.json", Kind::HeartbeatAck);

    let agent: TaskSubmit = round_trip("task-submission.submit-agent.json", Kind::TaskSubmit);
    assert_eq!(agent.kind, TaskKind::Agent);
    let work: TaskSubmit = round_trip("task-submission.submit-work.json", Kind::TaskSubmit);
    assert_eq!(work.kind, TaskKind::Work);
    assert!(work.inputs.is_some());
    round_trip::<TaskAccepted>("task-submission.accepted.json", Kind::TaskAccepted);
    round_trip::<TaskStateBody>("task-messages.state.json", Kind::TaskState);
    let done: TaskStateBody = round_trip("task-messages.state-succeeded.json", Kind::TaskState);
    assert!(done.summary.is_some());

    round_trip::<ApprovalRequest>("approval.request.json", Kind::ApprovalRequest);
    round_trip::<ApprovalAnswer>("approval.answer.json", Kind::ApprovalAnswer);
    round_trip::<ApprovalResolved>("approval.resolved.json", Kind::ApprovalResolved);
    round_trip::<SyncSnapshot>("sync.snapshot.json", Kind::SyncSnapshot);

    let ack = Frame::from_value(example("frame.ack.json")).unwrap();
    assert_eq!(ack.kind(), Some(Kind::Ack));
    assert!(ack.re.is_some());
    let error = Frame::from_value(example("frame.error.json")).unwrap();
    let body: ProtocolError = error.body_as().unwrap();
    assert!(ErrorCode::ALL.contains(&body.code));
}

#[test]
fn both_manifest_examples_read_into_the_manifest_type() {
    for file in ["manifest.bridge.json", "manifest.worker.json"] {
        let original = example(file);
        let manifest: Manifest = serde_json::from_value(original.clone()).unwrap();
        let written = serde_json::to_value(&manifest).unwrap();
        geeg_protocol::schema::validate(geeg_protocol::schema::Schema::Manifest, &written)
            .unwrap_or_else(|e| panic!("{file}: {e}"));
        assert_kept(&written, &original, file);
    }
    let bridge: Manifest = serde_json::from_value(example("manifest.bridge.json")).unwrap();
    assert_eq!(bridge.program, Program::Bridge);
    assert_eq!(bridge.key_storage, KeyStorage::Keystore);
    assert!(!bridge.capabilities.shell);
    assert_eq!(bridge.limits.concurrent_tasks, 0);
}

#[test]
fn a_frame_the_laptop_builds_passes_the_frame_schema() {
    let device = DeviceId::parse("5a7a78cca4a0f420d9bc62bb669c3c27").unwrap();
    let task = TaskId(Uuid::from_u128(7));
    let approval = Uuid::from_u128(9);
    let first = Frame::new(
        Kind::Challenge,
        &Challenge {
            nonce: encode_base64(&[7u8; 32]),
            version: 1,
        },
    );
    let frames = vec![
        first.clone(),
        Frame::reply(
            &first,
            Kind::Welcome,
            &Welcome {
                session_token: encode_base64(&[9u8; 32]),
                heartbeat_interval_ms: 10_000,
                lease_ms: 30_000,
                tier: WireTier::Personal,
                limits: WelcomeLimits {
                    max_frame_bytes: 1_048_576,
                    max_artifact_bytes: 0,
                },
            },
        ),
        Frame::new(
            Kind::PairReady,
            &PairReady {
                pairing_id: Uuid::from_u128(3),
            },
        ),
        Frame::new(
            Kind::PairLaptopConfirmed,
            &PairLaptopConfirmed {
                pairing_id: Uuid::from_u128(3),
            },
        ),
        Frame::new(
            Kind::PairDone,
            &PairDone {
                device_id: device.clone(),
                display_name: "N30".to_string(),
                tier: WireTier::Personal,
            },
        ),
        Frame::new(
            Kind::Unpair,
            &Unpair {
                reason: Some("The owner unpaired this device.".to_string()),
            },
        ),
        Frame::new(Kind::Unpair, &Unpair { reason: None }),
        Frame::new(
            Kind::HeartbeatAck,
            &HeartbeatAck {
                renewed: vec![LeaseId(Uuid::from_u128(4))],
                abandon: vec![],
            },
        ),
        Frame::new(
            Kind::TaskAccepted,
            &TaskAccepted {
                task_id: task,
                idempotency_key: "k-1".to_string(),
                duplicate: true,
            },
        ),
        Frame::new(
            Kind::TaskState,
            &TaskStateBody {
                task_id: task,
                state: State::Failed,
                attempt: Some(2),
                error: Some(ProtocolError::new(ErrorCode::NoCapableDevice, "Nobody.")),
                summary: None,
                updated_at: 5,
            },
        ),
        Frame::new(
            Kind::ApprovalRequest,
            &ApprovalRequest {
                approval_id: approval,
                task_id: task,
                tool: "shell".to_string(),
                tool_class: ToolClass::SideEffect,
                arguments: json!({ "command": "dir" }).as_object().unwrap().clone(),
                warnings: vec!["Uses the network.".to_string()],
                expires_at: 900_000,
            },
        ),
        Frame::new(
            Kind::ApprovalResolved,
            &ApprovalResolved {
                approval_id: approval,
                decision: ApprovalResult::Expired,
                scope: None,
                answered_by: AnsweredBy::Nobody,
                resolved_at: 900_001,
            },
        ),
        Frame::new(
            Kind::ApprovalResolved,
            &ApprovalResolved {
                approval_id: approval,
                decision: ApprovalResult::Approved,
                scope: Some(ApprovalScope::Once),
                answered_by: AnsweredBy::N30,
                resolved_at: 12,
            },
        ),
        Frame::new(
            Kind::SyncSnapshot,
            &SyncSnapshot {
                tasks: vec![SnapshotTask {
                    task_id: task,
                    state: State::Running,
                    goal: Some("say hello".to_string()),
                    error: None,
                    summary: Some("Said hello.".to_string()),
                    updated_at: 5,
                }],
                approvals: vec![],
            },
        ),
        Frame::ack(first.msg_id),
        Frame::error(
            Some(first.msg_id),
            &ProtocolError::new(ErrorCode::NotPaired, "This device is not paired."),
        ),
        Frame::error(None, &ProtocolError::new(ErrorCode::BadMessage, "No.")),
    ];
    for frame in frames {
        let value = serde_json::to_value(&frame).unwrap();
        validate_frame(&value).unwrap_or_else(|e| panic!("{}: {e}", frame.kind));
        assert_eq!(frame.v, 1);
    }
    let reply = Frame::reply(&first, Kind::Ack, &json!({}));
    assert_eq!(reply.re, Some(first.msg_id));
    assert_ne!(reply.msg_id, first.msg_id);
}

#[test]
fn a_frame_that_fails_its_schema_is_not_read() {
    // A hello without its versions.
    let broken = json!({
        "v": 1, "type": "hello", "msg_id": "5f0c7a52-9f1e-4d53-8a35-0c2c1c9b7a11",
        "body": { "device_id": "5a7a78cca4a0f420d9bc62bb669c3c27", "program": "bridge", "program_version": "1" }
    });
    assert!(Frame::from_value(broken).is_err());
    assert!(Frame::parse("not json").is_err());
    assert!(Frame::parse("[1,2]").is_err());
    // A type that version 1 does not have.
    let unknown = json!({
        "v": 1, "type": "task.steal", "msg_id": "5f0c7a52-9f1e-4d53-8a35-0c2c1c9b7a11", "body": {}
    });
    assert!(Frame::from_value(unknown).is_err());
}

#[test]
fn every_message_type_of_version_1_has_a_name() {
    assert_eq!(Kind::ALL.len(), 30);
    for kind in Kind::ALL {
        assert_eq!(Kind::parse(kind.as_str()), Some(kind));
    }
    assert_eq!(Kind::parse("task.steal"), None);
    assert_eq!(Kind::PairLaptopConfirmed.as_str(), "pair.laptop_confirmed");
    assert_eq!(Kind::HeartbeatAck.as_str(), "heartbeat.ack");
}

#[test]
fn a_submission_becomes_an_envelope_with_the_laptops_own_fields() {
    let frame = Frame::from_value(example("task-submission.submit-work.json")).unwrap();
    let submit: TaskSubmit = frame.body_as().unwrap();
    let device = DeviceId::parse("5a7a78cca4a0f420d9bc62bb669c3c27").unwrap();
    let id = TaskId(Uuid::from_u128(42));
    let envelope = submit.clone().into_envelope(id, device.clone(), 1_000);
    assert_eq!(envelope.task_id, id);
    assert_eq!(envelope.origin, Origin::N30);
    assert_eq!(envelope.origin_device_id, Some(device));
    assert_eq!(envelope.created_at, 1_000);
    assert_eq!(envelope.idempotency_key, submit.idempotency_key);
    assert_eq!(envelope.goal, submit.goal);
    assert_eq!(envelope.priority, submit.priority.unwrap_or(0));
    assert!(envelope.idempotent, "true unless the origin says otherwise");
    let written = serde_json::to_value(&envelope).unwrap();
    geeg_protocol::schema::validate(geeg_protocol::schema::Schema::TaskEnvelope, &written).unwrap();

    let minimal: TaskSubmit = Frame::from_value(example("task-submission.submit-agent.json"))
        .unwrap()
        .body_as()
        .unwrap();
    let envelope = minimal.into_envelope(id, DeviceId::parse(&"ab".repeat(16)).unwrap(), 5);
    assert_eq!(envelope.sensitivity, Sensitivity::Personal);
    assert_eq!(envelope.priority, 0);
    assert!(envelope.depends_on.is_empty());
}

#[test]
fn base64_is_standard_with_padding() {
    assert_eq!(encode_base64(&[0xfb, 0xff]), "+/8=");
    assert_eq!(decode_base64("+/8=").unwrap(), vec![0xfb, 0xff]);
    assert!(
        decode_base64("-_8=").is_none(),
        "the URL alphabet is not used"
    );
    assert!(decode_base64("+/8").is_none(), "padding is required");
    assert_eq!(
        ApprovalAnswer {
            approval_id: Uuid::from_u128(1),
            decision: ApprovalDecision::Deny,
            scope: ApprovalScope::TaskClass,
        }
        .scope,
        ApprovalScope::TaskClass
    );
}
