//! The worker's parts on their own: its key, what it keeps on the disk, its ledger, and how it
//! runs a task in its folder.

use std::path::PathBuf;
use std::sync::atomic::{AtomicU32, Ordering};

use geeg_protocol::messages::{LedgerEntry, Outcome, Packet, TaskResult};
use geeg_protocol::pairing;
use geeg_protocol::types::{Action, ArtifactPolicy, ErrorCode, Inputs, LeaseId, TaskId, TaskKind};
use geeg_worker::identity::Identity;
use geeg_worker::platform::{Fixed, Platform, heat_level};
use geeg_worker::runner::{self, Job, inside};
use geeg_worker::session::{Beats, refusal_error, renewed_until};
use geeg_worker::store::{Done, Ledger, State};
use p256::ecdsa::signature::Verifier;
use p256::ecdsa::{Signature, VerifyingKey};
use p256::pkcs8::DecodePublicKey;
use serde_json::{Map, json};
use tokio::sync::mpsc;
use uuid::Uuid;

fn temp_dir() -> PathBuf {
    static NEXT: AtomicU32 = AtomicU32::new(0);
    let dir = std::env::temp_dir().join(format!(
        "geeg-worker-units-{}-{}",
        std::process::id(),
        NEXT.fetch_add(1, Ordering::SeqCst)
    ));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();
    dir
}

// ---- the key ----

#[test]
fn the_key_is_made_once_kept_and_signs_what_the_laptop_checks() {
    let dir = temp_dir();
    let path = dir.join("worker.key");
    let first = Identity::load_or_create(&path).unwrap();
    let again = Identity::load_or_create(&path).unwrap();
    assert_eq!(first.device_id(), again.device_id());
    assert_eq!(first.public_key().len(), 91, "the one standard form");
    assert_eq!(
        first.device_id().as_str(),
        pairing::device_id(first.public_key())
    );
    let signature = Signature::from_der(&first.sign(b"challenge")).unwrap();
    let key = VerifyingKey::from_public_key_der(first.public_key()).unwrap();
    assert!(key.verify(b"challenge", &signature).is_ok());
    assert!(
        !format!("{first:?}").contains(&std::fs::read_to_string(&path).unwrap()),
        "the key is never printed"
    );
}

#[test]
fn a_damaged_key_file_is_an_error_and_is_never_replaced() {
    let dir = temp_dir();
    let path = dir.join("worker.key");
    std::fs::write(&path, "not a key").unwrap();
    assert!(Identity::load_or_create(&path).is_err());
    assert_eq!(std::fs::read_to_string(&path).unwrap(), "not a key");
}

// ---- what is kept on the disk ----

fn result(task: u128, attempt: u32) -> TaskResult {
    TaskResult {
        task_id: TaskId(Uuid::from_u128(task)),
        attempt,
        lease_id: LeaseId(Uuid::from_u128(task * 100 + u128::from(attempt))),
        outcome: Outcome::Succeeded,
        exit_code: Some(0),
        summary: "ok".to_string(),
        artifacts: vec![],
        run_ms: 1,
        error: None,
    }
}

#[test]
fn the_state_is_written_whole_and_read_back() {
    let dir = temp_dir();
    let path = dir.join("state.json");
    let mut state = State::load(&path).unwrap();
    assert_eq!(state.next_ledger_seq, 1, "numbers start at 1");
    state.record_done(Done {
        msg_id: Uuid::from_u128(1),
        result: result(1, 1),
    });
    state.save(&path).unwrap();
    assert!(
        !dir.join("state.json.tmp").exists(),
        "the new file took the old one's place"
    );
    let again = State::load(&path).unwrap();
    assert_eq!(again, state);
}

#[test]
fn a_recorded_result_is_found_by_task_and_attempt_and_the_record_is_bounded() {
    let mut state = State::default();
    for task in 1..=250u128 {
        state.record_done(Done {
            msg_id: Uuid::from_u128(task),
            result: result(task, 1),
        });
    }
    assert_eq!(state.done.len(), 200);
    assert!(
        state.done_for(TaskId(Uuid::from_u128(10)), 1).is_none(),
        "the oldest went"
    );
    let newest = state.done_for(TaskId(Uuid::from_u128(250)), 1).unwrap();
    assert_eq!(newest.msg_id, Uuid::from_u128(250));
    // Recording the same attempt again keeps one record, the newer.
    state.record_done(Done {
        msg_id: Uuid::from_u128(999),
        result: result(250, 1),
    });
    assert_eq!(
        state
            .done
            .iter()
            .filter(|d| d.result.task_id == TaskId(Uuid::from_u128(250)))
            .count(),
        1
    );
}

#[test]
fn the_ledger_only_grows_and_a_torn_last_line_is_skipped() {
    let dir = temp_dir();
    let ledger = Ledger::new(dir.join("ledger.jsonl"));
    for seq in 1..=3 {
        ledger
            .append(&LedgerEntry {
                seq,
                task_id: TaskId(Uuid::from_u128(7)),
                attempt: 1,
                action: "shell".to_string(),
                target: format!("step {seq}"),
                duration_ms: 1,
                ok: true,
                at: 5,
            })
            .unwrap();
    }
    // A power cut in the middle of a write.
    use std::io::Write;
    std::fs::OpenOptions::new()
        .append(true)
        .open(dir.join("ledger.jsonl"))
        .unwrap()
        .write_all(b"{\"seq\":4,\"task_")
        .unwrap();
    let after = ledger.after(1, 100).unwrap();
    assert_eq!(after.iter().map(|e| e.seq).collect::<Vec<_>>(), [2, 3]);
    assert_eq!(ledger.after(0, 2).unwrap().len(), 2, "at most the limit");
}

// ---- running a task ----

fn packet(action: Action, args: serde_json::Value, required: &[&str]) -> Packet {
    let args: Map<String, serde_json::Value> = serde_json::from_value(args).unwrap();
    Packet {
        task_id: TaskId(Uuid::from_u128(42)),
        kind: TaskKind::Work,
        task_class: "test".to_string(),
        goal: "test".to_string(),
        inputs: Inputs {
            action,
            args: Some(args),
            input_artifacts: vec![],
        },
        constraints: vec![],
        budget: None,
        artifact_policy: (!required.is_empty()).then(|| ArtifactPolicy {
            max_bytes: None,
            required_names: required.iter().map(|s| s.to_string()).collect(),
        }),
        idempotent: true,
        remaining_s: None,
    }
}

fn run_job(packet: Packet) -> runner::Finished {
    run_job_with(packet, 3_600_000, 1 << 20, temp_dir().join("task"))
}

/// Runs a job whose lease lasts `lease_ms` from now, in `folder`.
fn run_job_with(
    packet: Packet,
    lease_ms: u64,
    max_bytes: u64,
    folder: PathBuf,
) -> runner::Finished {
    let platform = Fixed::desktop();
    let home = folder.parent().unwrap().to_path_buf();
    tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
        .unwrap()
        .block_on(async move {
            let (done, mut finished) = mpsc::unbounded_channel();
            let (_lease_tx, lease) =
                tokio::sync::watch::channel(geeg_worker::clock::boot_ms() + lease_ms);
            let _handle = runner::start(
                Job {
                    task_id: packet.task_id,
                    attempt: 1,
                    lease_id: LeaseId(Uuid::from_u128(1)),
                    packet,
                    folder,
                    facts: platform.facts(),
                    readings: platform.readings(),
                    lease,
                    home,
                    max_artifact_bytes: max_bytes,
                },
                done,
            );
            finished.recv().await.unwrap()
        })
}

#[test]
fn a_task_stops_when_its_lease_runs_out_even_if_nobody_tells_it() {
    let slow = packet(
        Action::Shell,
        json!({ "command": if cfg!(windows) { "ping -n 30 127.0.0.1" } else { "sleep 30" } }),
        &[],
    );
    let started = std::time::Instant::now();
    let finished = run_job_with(slow, 1_000, 1 << 20, temp_dir().join("task"));
    assert!(
        started.elapsed() < std::time::Duration::from_secs(15),
        "{:?}",
        started.elapsed()
    );
    assert_eq!(finished.stopped, Some(runner::Stopped::Told));
}

#[test]
fn a_file_larger_than_the_phone_sends_is_not_collected() {
    let finished = run_job_with(
        packet(
            Action::Shell,
            json!({ "command": writes("big.txt", "far more than eight bytes") }),
            &["big.txt"],
        ),
        3_600_000,
        8,
        temp_dir().join("task"),
    );
    assert_eq!(finished.exit_code, Some(0));
    assert!(finished.made.is_empty());
}

#[test]
fn a_link_named_as_a_result_is_not_collected() {
    let folder = temp_dir().join("task");
    std::fs::create_dir_all(&folder).unwrap();
    let secret = folder.parent().unwrap().join("worker.key");
    std::fs::write(&secret, "not for the laptop").unwrap();
    #[cfg(windows)]
    let linked = std::os::windows::fs::symlink_file(&secret, folder.join("report.txt"));
    #[cfg(unix)]
    let linked = std::os::unix::fs::symlink(&secret, folder.join("report.txt"));
    if linked.is_err() {
        // Windows lets only some accounts make links; where it does not, nothing can be planted.
        eprintln!("no link could be made here: {linked:?}");
        return;
    }
    let finished = run_job_with(
        packet(
            Action::Shell,
            json!({ "command": "exit 0" }),
            &["report.txt"],
        ),
        3_600_000,
        1 << 20,
        folder,
    );
    assert!(finished.made.is_empty(), "{:?}", finished.made);
}

fn writes(name: &str, line: &str) -> String {
    if cfg!(windows) {
        format!("echo {line}> {name}")
    } else {
        format!("echo '{line}' > {name}")
    }
}

#[test]
fn a_shell_task_runs_in_its_folder_and_the_files_it_names_are_hashed() {
    let finished = run_job(packet(
        Action::Shell,
        json!({ "command": writes("out.txt", "hello"), "collect": ["missing.txt"] }),
        &["out.txt"],
    ));
    assert_eq!(finished.exit_code, Some(0));
    assert!(finished.error.is_none());
    assert_eq!(
        finished.made.len(),
        1,
        "a file that is not there is left out"
    );
    let made = &finished.made[0];
    assert_eq!(made.name, "out.txt");
    let bytes = std::fs::read(&made.path).unwrap();
    assert_eq!(made.size_bytes, bytes.len() as u64);
    let (hash, _) = runner::hash_file(&made.path).unwrap();
    assert_eq!(made.sha256, hash);
}

#[test]
fn a_command_that_fails_is_a_failed_attempt_that_may_be_tried_again() {
    let finished = run_job(packet(Action::Shell, json!({ "command": "exit 3" }), &[]));
    assert_eq!(finished.exit_code, Some(3));
    let error = finished.error.unwrap();
    assert_eq!(error.code, ErrorCode::Internal);
    assert!(error.retryable);
    assert!(error.message.contains('3'));
}

#[test]
fn a_shell_task_without_a_command_fails_for_good() {
    let finished = run_job(packet(Action::Shell, json!({}), &[]));
    let error = finished.error.unwrap();
    assert_eq!(error.code, ErrorCode::BadMessage);
    assert!(!error.retryable);
}

#[test]
fn a_task_that_runs_out_of_time_is_stopped() {
    let mut slow = packet(
        Action::Shell,
        json!({ "command": if cfg!(windows) { "ping -n 30 127.0.0.1" } else { "sleep 30" } }),
        &[],
    );
    slow.remaining_s = Some(1);
    let started = std::time::Instant::now();
    let finished = run_job(slow);
    assert!(started.elapsed() < std::time::Duration::from_secs(15));
    assert_eq!(finished.error.unwrap().code, ErrorCode::DeadlineExceeded);
}

#[test]
fn a_probe_reads_the_phone_and_starts_no_program() {
    let finished = run_job(packet(Action::Probe, json!({ "probe": "device" }), &[]));
    assert_eq!(finished.exit_code, Some(0));
    let report: serde_json::Value = serde_json::from_str(&finished.summary).unwrap();
    assert_eq!(report["model"], "desktop");
    assert!(finished.what.starts_with("probe"));
}

#[test]
fn a_name_cannot_leave_the_tasks_folder() {
    let folder = PathBuf::from("tasks");
    assert!(inside(&folder, "out.txt").is_some());
    assert!(inside(&folder, "out/report.txt").is_some());
    for bad in [
        "../state.json",
        "/etc/passwd",
        "a/../../b",
        "C:\\x",
        "",
        "a//b",
        "./x",
    ] {
        assert!(inside(&folder, bad).is_none(), "{bad}");
    }
}

#[test]
fn heat_is_read_from_the_battery_on_androids_scale() {
    assert_eq!(heat_level(30.0), 0);
    assert_eq!(heat_level(41.0), 1);
    assert_eq!(heat_level(44.5), 2);
    assert_eq!(heat_level(47.0), 3);
    assert_eq!(heat_level(55.0), 4);
}

fn entry(seq: u64) -> LedgerEntry {
    LedgerEntry {
        seq,
        task_id: TaskId(Uuid::from_u128(9)),
        attempt: 1,
        action: "task.exit".to_string(),
        target: "exit 0: echo é".to_string(),
        duration_ms: 5,
        ok: true,
        at: 1_000,
    }
}

#[test]
fn a_ledger_line_a_power_cut_left_unfinished_breaks_nothing() {
    let path = temp_dir().join("ledger.jsonl");
    let ledger = Ledger::new(path.clone());
    ledger.append(&entry(1)).unwrap();
    // The end of a write a power cut stopped, cut inside a two-byte character.
    let mut torn = serde_json::to_vec(&entry(2)).unwrap();
    let cut = torn.iter().position(|byte| *byte == 0xC3).unwrap() + 1;
    torn.truncate(cut);
    let mut bytes = std::fs::read(&path).unwrap();
    bytes.extend_from_slice(&torn);
    std::fs::write(&path, bytes).unwrap();
    ledger.append(&entry(3)).unwrap();
    let read: Vec<u64> = ledger.after(0, 10).unwrap().iter().map(|e| e.seq).collect();
    assert_eq!(
        read,
        vec![1, 3],
        "the torn line is skipped, the next entry is whole"
    );
    assert_eq!(ledger.highest_seq().unwrap(), 3);
}

#[test]
fn a_ledger_number_is_not_used_twice_after_a_crash() {
    let home = temp_dir();
    std::fs::create_dir_all(&home).unwrap();
    // The entry reached the ledger; the state that counts numbers did not.
    Ledger::new(home.join("ledger.jsonl"))
        .append(&entry(7))
        .unwrap();
    State {
        next_ledger_seq: 3,
        ..State::default()
    }
    .save(&home.join("state.json"))
    .unwrap();
    let worker = geeg_worker::session::Worker::open(
        &home,
        std::sync::Arc::new(Fixed::desktop()),
        geeg_worker::session::WorkerOptions::default(),
    )
    .unwrap();
    assert_eq!(worker.state().next_ledger_seq, 8);
}

#[test]
fn two_workers_cannot_share_a_folder() {
    let home = geeg_worker::store::Home::open(&temp_dir()).unwrap();
    let first = home.lock().unwrap();
    assert!(home.lock().is_err());
    drop(first);
    assert!(home.lock().is_ok());
}

#[test]
fn a_late_acknowledgement_still_renews_from_when_its_own_heartbeat_left() {
    // Found by the tester (s11): with a round trip longer than the time between heartbeats, every
    // answer arrived after the next heartbeat had left, and the worker applied none of them.
    let mut beats = Beats::default();
    let (first, second, third) = (
        uuid::Uuid::new_v4(),
        uuid::Uuid::new_v4(),
        uuid::Uuid::new_v4(),
    );
    beats.sent(first, 1_000);
    beats.sent(second, 11_000);
    beats.sent(third, 21_000);
    assert_eq!(beats.last_sent_at(), Some(21_000));
    assert_eq!(
        beats.answered(Some(first)),
        Some(1_000),
        "an older heartbeat's answer counts"
    );
    assert_eq!(
        beats.answered(Some(uuid::Uuid::new_v4())),
        None,
        "an answer to nothing sent does not"
    );
    assert_eq!(beats.answered(None), None);
    // Only the recent ones are kept.
    for n in 0..8 {
        beats.sent(uuid::Uuid::new_v4(), 30_000 + n);
    }
    assert_eq!(beats.answered(Some(first)), None);
}

#[test]
fn a_late_answer_never_shortens_a_lease() {
    // Valid until 41 s after a renewal answering the heartbeat of 11 s; the late answer to the
    // heartbeat of 1 s would make it 31 s, and does not.
    assert_eq!(renewed_until(41_000, 1_000, 30_000), 41_000);
    assert_eq!(renewed_until(41_000, 21_000, 30_000), 51_000);
}
#[test]
fn a_damaged_upload_may_be_tried_again_and_one_too_large_may_not() {
    // Found by the tester (s07, s09): every refusal was reported as final.
    let damaged = refusal_error(409, "artifact_hash_mismatch", "out.txt");
    assert_eq!(damaged.code, ErrorCode::ArtifactHashMismatch);
    assert!(damaged.retryable);
    assert!(
        refusal_error(0, "changed", "out.txt").retryable,
        "the file changed while it went"
    );
    assert!(
        refusal_error(503, "internal", "out.txt").retryable,
        "refused for now"
    );
    let large = refusal_error(413, "artifact_too_large", "out.txt");
    assert_eq!(large.code, ErrorCode::ArtifactTooLarge);
    assert!(!large.retryable);
    let blocked = refusal_error(400, "bad_message", "out.txt");
    assert_eq!(blocked.code, ErrorCode::PolicyBlocked);
    assert!(!blocked.retryable);
}
