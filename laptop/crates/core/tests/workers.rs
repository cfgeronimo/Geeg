//! Worker phones, as the core sees them (`docs/TEST_PLAN.md`, section 5, Gate 4): offers with a
//! packet, claims, declines, progress, results with artifacts, the action ledger, readings from
//! heartbeats, cancels and the rules for artifacts. No socket is opened.

mod common;

use common::{Bench, Phone, error_code, frame, frame_with_id, kinds, one};
use geeg_core::{ArtifactOp, CoreError, NewTask, Push};
use geeg_orchestrator::Event;
use geeg_protocol::messages::{Frame, Kind, LedgerAck, TaskOffer, WireTier, decode_base64};
use geeg_protocol::types::{ErrorCode, LeaseId, State, TaskId};
use geeg_storage::sha256_hex;
use serde_json::{Value, json};
use uuid::Uuid;

/// A key-shaped string that is no key, put together here so that no file holds it whole.
fn fake_key() -> String {
    format!(
        "sk-{}-{}",
        "ant", "api03-FAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKE0000"
    )
}

/// A bench with no fake device, and one worker phone paired and signed in.
fn bench_with_worker() -> (Bench, Phone) {
    let mut bench = Bench::bare();
    let mut worker = Phone::worker(0x44);
    bench.pair(&mut worker, WireTier::Worker);
    bench.sign_in(&mut worker);
    bench.pushes_for(worker.link);
    (bench, worker)
}

/// Work the owner typed on the laptop and allowed on worker phones.
fn work_task(goal: &str, command: &str, collect: &[&str]) -> NewTask {
    NewTask {
        goal: goal.to_string(),
        idempotency_key: Uuid::new_v4().to_string(),
        worker: true,
        command: Some(command.to_string()),
        collect: collect.iter().map(|name| name.to_string()).collect(),
        ..NewTask::default()
    }
}

/// The offers pushed to a phone's connection.
fn offers(pushes: &[Push]) -> Vec<TaskOffer> {
    pushes
        .iter()
        .filter_map(|push| match push {
            Push::Frame(frame) if frame.kind() == Some(Kind::TaskOffer) => {
                Some(frame.body_as().unwrap())
            }
            _ => None,
        })
        .collect()
}

fn frames_of(pushes: &[Push], kind: Kind) -> Vec<Frame> {
    pushes
        .iter()
        .filter_map(|push| match push {
            Push::Frame(frame) if frame.kind() == Some(kind) => Some(frame.clone()),
            _ => None,
        })
        .collect()
}

/// Creates the task, and returns its id and the offer the worker was sent.
fn offered(bench: &mut Bench, worker: &Phone, task: NewTask) -> (TaskId, TaskOffer) {
    let created = bench.engine.create_task(bench.now, task).unwrap();
    let mut sent = offers(&bench.pushes_for(worker.link));
    assert_eq!(sent.len(), 1, "one offer to the worker");
    (created.task.id, sent.remove(0))
}

fn claim(bench: &mut Bench, worker: &Phone, offer: &TaskOffer) -> geeg_core::Reply {
    bench.send(
        worker,
        "task.claim",
        json!({ "task_id": offer.task_id, "attempt": offer.attempt, "lease_id": offer.lease_id }),
    )
}

fn result_body(offer: &TaskOffer, outcome: &str, artifacts: Value) -> Value {
    let mut body = json!({
        "task_id": offer.task_id,
        "attempt": offer.attempt,
        "lease_id": offer.lease_id,
        "outcome": outcome,
        "exit_code": if outcome == "succeeded" { 0 } else { 1 },
        "summary": "Linux 6.1",
        "artifacts": artifacts,
        "run_ms": 840
    });
    if outcome == "failed" {
        body["error"] = json!({ "code": "internal", "message": "exit 1", "retryable": true });
    }
    body
}

/// Stores an artifact as if the phone had uploaded it, and returns its reference.
fn uploaded(bench: &mut Bench, worker: &Phone, name: &str, content: &[u8]) -> Value {
    let sha = sha256_hex(content);
    let store = bench.engine.artifact_store();
    store
        .write(&sha, 0, content.len() as u64, 1 << 20, content)
        .unwrap();
    bench
        .engine
        .artifact_stored(bench.now, &worker.id, &sha, Some("text/plain"))
        .unwrap();
    json!([{ "name": name, "sha256": sha, "size_bytes": content.len(), "media_type": "text/plain" }])
}

fn token(phone: &Phone) -> Vec<u8> {
    decode_base64(phone.token.as_ref().unwrap()).unwrap()
}

// ---- offers ----

#[test]
fn a_worker_is_offered_work_with_a_packet_and_nothing_more() {
    let (mut bench, worker) = bench_with_worker();
    let mut task = work_task("report the kernel version", "uname -a", &["report.txt"]);
    task.idempotency_key = "laptop-key-7c1e".to_string();
    let (id, offer) = offered(&mut bench, &worker, task);
    assert_eq!(offer.task_id, id);
    assert_eq!(offer.attempt, 1);
    assert_eq!(offer.lease_ms, 30_000);
    assert_eq!(offer.packet.goal, "report the kernel version");
    assert_eq!(
        offer.packet.inputs.args.as_ref().unwrap()["command"],
        json!("uname -a")
    );
    assert_eq!(
        offer
            .packet
            .artifact_policy
            .as_ref()
            .unwrap()
            .required_names,
        ["report.txt"]
    );
    let text = serde_json::to_string(&offer).unwrap();
    assert!(!text.contains("laptop-key-7c1e"), "{text}");
    assert_eq!(bench.state(id), State::Assigned);
}

#[test]
fn a_task_typed_on_the_laptop_stays_off_worker_phones_unless_the_owner_allows_it() {
    let (mut bench, worker) = bench_with_worker();
    let mut task = work_task("look at my notes", "cat notes.txt", &[]);
    task.worker = false;
    let created = bench.engine.create_task(bench.now, task).unwrap();
    assert!(offers(&bench.pushes_for(worker.link)).is_empty());
    let view = bench.task(created.task.id);
    assert_eq!(view.state, State::Failed);
    assert_eq!(view.error.unwrap().code, ErrorCode::NoCapableDevice);
}

#[test]
fn a_claim_starts_the_task_and_a_result_settles_it() {
    let (mut bench, worker) = bench_with_worker();
    let (id, offer) = offered(
        &mut bench,
        &worker,
        work_task("say hello", "echo hello", &[]),
    );
    let reply = claim(&mut bench, &worker, &offer);
    assert!(reply.frames.is_empty(), "{:?}", kinds(&reply));
    assert_eq!(bench.state(id), State::Running);

    let (msg_id, text) = frame("task.result", result_body(&offer, "succeeded", json!([])));
    let reply = bench.send_text(&worker, &text);
    assert_eq!(kinds(&reply), ["ack"]);
    assert_eq!(reply.frames[0].re, Some(msg_id));
    let view = bench.task(id);
    assert_eq!(view.state, State::Succeeded);
    assert_eq!(view.summary.as_deref(), Some("Linux 6.1"));
    let attempts = bench.engine.database().attempts(&id.to_string()).unwrap();
    assert_eq!(attempts[0].outcome.as_deref(), Some("succeeded"));
    assert_eq!(attempts[0].device_id.as_deref(), Some(worker.id.as_str()));
    assert_eq!(bench.engine.replay().unwrap(), *bench.engine.orchestrator());
}

#[test]
fn a_result_waits_until_every_artifact_it_names_has_arrived() {
    let (mut bench, worker) = bench_with_worker();
    let (id, offer) = offered(
        &mut bench,
        &worker,
        work_task("write a report", "uname -a > report.txt", &["report.txt"]),
    );
    claim(&mut bench, &worker, &offer);
    let content = b"Linux 6.1 aarch64\n";
    let sha = sha256_hex(content);
    let named = json!([{ "name": "report.txt", "sha256": sha, "size_bytes": content.len() }]);
    let (msg_id, text) = frame(
        "task.result",
        result_body(&offer, "succeeded", named.clone()),
    );
    let early = bench.send_text(&worker, &text);
    assert_eq!(error_code(&early), "internal");
    assert_eq!(one(&early, Kind::Error).re, Some(msg_id));
    assert_eq!(one(&early, Kind::Error).body["retryable"], true);
    assert_eq!(bench.state(id), State::Running, "nothing settled yet");

    uploaded(&mut bench, &worker, "report.txt", content);
    let again = bench.send_text(
        &worker,
        &frame_with_id(
            msg_id,
            "task.result",
            result_body(&offer, "succeeded", named),
        ),
    );
    assert_eq!(kinds(&again), ["ack"]);
    assert_eq!(bench.state(id), State::Succeeded);
    let linked = bench
        .engine
        .database()
        .artifacts_for_task(&id.to_string())
        .unwrap();
    assert_eq!(linked.len(), 1);
    assert_eq!(linked[0].name, "report.txt");
    assert_eq!(linked[0].role, "output");
    assert_eq!(linked[0].sha256, sha);
    assert_eq!(bench.engine.task_artifacts(id).unwrap().len(), 1);
}

#[test]
fn a_result_whose_file_never_arrives_is_a_failed_attempt_after_two_minutes() {
    let (mut bench, worker) = bench_with_worker();
    let (id, offer) = offered(
        &mut bench,
        &worker,
        work_task("write a report", "uname -a > report.txt", &["report.txt"]),
    );
    claim(&mut bench, &worker, &offer);
    // A file the phone names and never sends (found by the tester, `s10`).
    let named = json!([{ "name": "report.txt", "sha256": "ab".repeat(32), "size_bytes": 18 }]);
    let (msg_id, text) = frame(
        "task.result",
        result_body(&offer, "succeeded", named.clone()),
    );
    assert_eq!(error_code(&bench.send_text(&worker, &text)), "internal");
    let again = frame_with_id(
        msg_id,
        "task.result",
        result_body(&offer, "succeeded", named),
    );
    // The phone keeps its lease and sends the result again now and then. For two minutes the
    // laptop waits for the file.
    let beat = json!({ "free_slots": 1, "leases": [offer.lease_id] });
    for _ in 0..11 {
        bench.run(10);
        bench.send(&worker, "heartbeat", beat.clone());
        assert_eq!(error_code(&bench.send_text(&worker, &again)), "internal");
        assert_eq!(bench.state(id), State::Running);
    }
    bench.run(10);
    bench.send(&worker, "heartbeat", beat);
    assert_eq!(kinds(&bench.send_text(&worker, &again)), ["ack"]);
    let view = bench.task(id);
    assert!(
        matches!(view.state, State::Queued | State::Assigned),
        "tried again, not held until the deadline: {:?}",
        view.state
    );
    let error = view.error.unwrap();
    assert_eq!(error.code, ErrorCode::BadMessage);
    assert!(error.message.contains("never arrived"), "{}", error.message);
    assert!(
        bench
            .engine
            .database()
            .artifacts_for_task(&id.to_string())
            .unwrap()
            .is_empty()
    );
}

#[test]
fn a_result_without_an_artifact_the_task_must_produce_is_a_failed_attempt() {
    let (mut bench, worker) = bench_with_worker();
    let (id, offer) = offered(
        &mut bench,
        &worker,
        work_task("write a report", "true", &["report.txt"]),
    );
    claim(&mut bench, &worker, &offer);
    let reply = bench.send(
        &worker,
        "task.result",
        result_body(&offer, "succeeded", json!([])),
    );
    assert_eq!(kinds(&reply), ["ack"]);
    let view = bench.task(id);
    assert_eq!(view.state, State::Queued, "it is tried again");
    assert!(view.error.unwrap().message.contains("report.txt"));
}

#[test]
fn a_result_under_an_old_lease_is_recorded_and_refused() {
    let (mut bench, worker) = bench_with_worker();
    let (id, offer) = offered(
        &mut bench,
        &worker,
        work_task("say hello", "echo hello", &[]),
    );
    claim(&mut bench, &worker, &offer);
    let mut stale = offer.clone();
    stale.lease_id = LeaseId(Uuid::new_v4());
    let reply = bench.send(
        &worker,
        "task.result",
        result_body(&stale, "succeeded", json!([])),
    );
    assert_eq!(error_code(&reply), "lease_superseded");
    assert_eq!(one(&reply, Kind::Error).body["retryable"], false);
    assert_eq!(bench.state(id), State::Running);
    // Recorded: the event that came in is in the session log.
    let stored = bench.engine.database().events_after(0, 10_000).unwrap();
    assert!(
        stored
            .iter()
            .any(|row| row.kind == "in" && row.body.contains(&stale.lease_id.to_string()))
    );
}

#[test]
fn a_repeated_result_is_accepted_once() {
    let (mut bench, worker) = bench_with_worker();
    let (id, offer) = offered(
        &mut bench,
        &worker,
        work_task("say hello", "echo hello", &[]),
    );
    claim(&mut bench, &worker, &offer);
    let (msg_id, text) = frame("task.result", result_body(&offer, "succeeded", json!([])));
    bench.send_text(&worker, &text);
    let again = bench.send_text(&worker, &text);
    assert_eq!(kinds(&again), ["ack"]);
    assert_eq!(again.frames[0].re, Some(msg_id));
    // The same result under a new message id: the lease is over, so it is dropped.
    let other = bench.send(
        &worker,
        "task.result",
        result_body(&offer, "succeeded", json!([])),
    );
    assert_eq!(error_code(&other), "lease_superseded");
    assert_eq!(bench.state(id), State::Succeeded);
    let settled = bench
        .audit()
        .into_iter()
        .filter(|row| row.action == "task.result" && row.detail.contains("settled"))
        .count();
    assert_eq!(settled, 1);
}

#[test]
fn a_decline_sends_the_task_to_another_worker() {
    let (mut bench, first) = bench_with_worker();
    let mut second = Phone::worker(0x55);
    bench.pair(&mut second, WireTier::Worker);
    bench.sign_in(&mut second);
    bench.pushes_for(second.link);
    let created = bench
        .engine
        .create_task(bench.now, work_task("say hello", "echo hello", &[]))
        .unwrap();
    let (holder, other) = if offers(&bench.pushes_for(first.link)).len() == 1 {
        (&first, &second)
    } else {
        (&second, &first)
    };
    let lease = bench
        .engine
        .orchestrator()
        .task(created.task.id)
        .unwrap()
        .lease
        .clone()
        .unwrap();
    let reply = bench.send(
        holder,
        "task.decline",
        json!({ "task_id": created.task.id, "attempt": lease.attempt, "lease_id": lease.id, "reason": "battery", "detail": "Charge is 12 percent." }),
    );
    assert!(reply.frames.is_empty());
    let moved = offers(&bench.pushes_for(other.link));
    assert_eq!(moved.len(), 1);
    assert_eq!(moved[0].task_id, created.task.id);
    assert_eq!(moved[0].attempt, 2);
}

#[test]
fn a_claim_under_a_lease_that_is_not_current_is_refused() {
    let (mut bench, worker) = bench_with_worker();
    let (id, text) = frame(
        "task.claim",
        json!({ "task_id": Uuid::new_v4(), "attempt": 1, "lease_id": Uuid::new_v4() }),
    );
    let reply = bench.send_text(&worker, &text);
    assert_eq!(error_code(&reply), "lease_superseded");
    assert_eq!(one(&reply, Kind::Error).re, Some(id));
    assert!(!reply.close);
}

// ---- progress, cancel and leases ----

#[test]
fn progress_under_the_current_lease_is_kept_and_any_other_is_refused() {
    let (mut bench, worker) = bench_with_worker();
    let (id, offer) = offered(&mut bench, &worker, work_task("count", "seq 1 1000", &[]));
    claim(&mut bench, &worker, &offer);
    let output = format!("1\n2\n3\nkey={}\n", fake_key());
    let reply = bench.send(
        &worker,
        "task.progress",
        json!({ "task_id": id, "attempt": 1, "lease_id": offer.lease_id, "note": "Running.", "output": output }),
    );
    assert!(reply.frames.is_empty());
    let progress = bench.engine.task_progress(id).unwrap();
    assert_eq!(progress.len(), 1);
    assert_eq!(progress[0]["note"], "Running.");
    assert!(
        progress[0]["output"]
            .as_str()
            .unwrap()
            .starts_with("1\n2\n3\n")
    );
    assert!(!bench.everything_written().contains("FAKEFAKE"));

    let stale = bench.send(
        &worker,
        "task.progress",
        json!({ "task_id": id, "attempt": 1, "lease_id": Uuid::new_v4(), "note": "Still here." }),
    );
    assert_eq!(error_code(&stale), "lease_superseded");
}

#[test]
fn a_cancel_from_the_owner_reaches_the_worker() {
    let (mut bench, worker) = bench_with_worker();
    let (id, offer) = offered(&mut bench, &worker, work_task("wait", "sleep 600", &[]));
    claim(&mut bench, &worker, &offer);
    bench.engine.cancel_task(bench.now, id).unwrap();
    let cancels = frames_of(&bench.pushes_for(worker.link), Kind::TaskCancel);
    assert_eq!(cancels.len(), 1);
    assert_eq!(cancels[0].body["task_id"], json!(id));
    assert_eq!(bench.state(id), State::Canceled);
}

#[test]
fn a_heartbeat_renews_the_lease_and_tells_the_worker_to_drop_a_stale_one() {
    let (mut bench, worker) = bench_with_worker();
    let (id, offer) = offered(&mut bench, &worker, work_task("wait", "sleep 60", &[]));
    claim(&mut bench, &worker, &offer);
    let stale = Uuid::new_v4();
    let reply = bench.send(
        &worker,
        "heartbeat",
        json!({ "free_slots": 1, "leases": [offer.lease_id, stale] }),
    );
    let ack = one(&reply, Kind::HeartbeatAck);
    assert_eq!(ack.body["renewed"], json!([offer.lease_id]));
    assert_eq!(ack.body["abandon"], json!([stale]));
    assert_eq!(bench.state(id), State::Running);
}

#[test]
fn a_worker_that_falls_silent_loses_its_lease_and_the_task_goes_back_to_the_queue() {
    let (mut bench, worker) = bench_with_worker();
    let (id, offer) = offered(&mut bench, &worker, work_task("wait", "sleep 600", &[]));
    claim(&mut bench, &worker, &offer);
    // The lease is 30 seconds, and the laptop waits 2 more.
    bench.run(31);
    assert_eq!(bench.state(id), State::Running);
    bench.run(2);
    assert_eq!(
        bench.state(id),
        State::Queued,
        "back within one heartbeat interval"
    );
}

// ---- readings from heartbeats ----

#[test]
fn a_worker_below_the_battery_floor_waits_until_it_charges() {
    let (mut bench, worker) = bench_with_worker();
    bench.send(
        &worker,
        "heartbeat",
        json!({ "free_slots": 2, "leases": [], "battery_pct": 20, "charging": false }),
    );
    let created = bench
        .engine
        .create_task(bench.now, work_task("say hello", "echo hello", &[]))
        .unwrap();
    assert!(offers(&bench.pushes_for(worker.link)).is_empty());
    assert_eq!(bench.state(created.task.id), State::Queued);

    bench.send(
        &worker,
        "heartbeat",
        json!({ "free_slots": 2, "leases": [], "battery_pct": 20, "charging": true }),
    );
    assert_eq!(offers(&bench.pushes_for(worker.link)).len(), 1);
}

#[test]
fn a_heartbeat_routes_with_the_readings_it_brings() {
    let (mut bench, worker) = bench_with_worker();
    bench.send(
        &worker,
        "heartbeat",
        json!({ "free_slots": 2, "leases": [], "battery_pct": 80, "charging": false }),
    );
    let (id, offer) = offered(
        &mut bench,
        &worker,
        work_task("say hello", "echo hello", &[]),
    );
    // The only phone declines, so the task rests a few seconds before it is offered again.
    bench.send(
        &worker,
        "task.decline",
        json!({ "task_id": id, "attempt": offer.attempt, "lease_id": offer.lease_id, "reason": "busy" }),
    );
    assert_eq!(bench.state(id), State::Queued);
    // The next thing the laptop hears, after the rest, is a heartbeat: the phone is low now.
    bench.now += 6_000;
    bench.send(
        &worker,
        "heartbeat",
        json!({ "free_slots": 2, "leases": [], "battery_pct": 10, "charging": false }),
    );
    assert!(
        offers(&bench.pushes_for(worker.link)).is_empty(),
        "offered on the readings of the heartbeat before"
    );
    assert_eq!(bench.state(id), State::Queued);
    let order: Vec<&str> = bench
        .engine
        .database()
        .events_after(0, 10_000)
        .unwrap()
        .into_iter()
        .filter(|row| row.kind == "in")
        .filter_map(|row| match serde_json::from_str(&row.body).unwrap() {
            Event::Heartbeat { .. } => Some("heartbeat"),
            Event::DeviceStatus { .. } => Some("readings"),
            _ => None,
        })
        .collect();
    assert_eq!(order[order.len() - 2..], ["readings", "heartbeat"]);
    assert_eq!(bench.engine.replay().unwrap(), *bench.engine.orchestrator());
}

#[test]
fn a_reading_that_did_not_change_is_not_stored_again() {
    let (mut bench, worker) = bench_with_worker();
    for _ in 0..3 {
        bench.send(
            &worker,
            "heartbeat",
            json!({ "free_slots": 2, "leases": [], "battery_pct": 80, "storage_free_mb": 9000 }),
        );
    }
    // Free storage is kept to 64 megabytes, so a few megabytes more or less are no change.
    bench.send(
        &worker,
        "heartbeat",
        json!({ "free_slots": 2, "leases": [], "battery_pct": 80, "storage_free_mb": 9010 }),
    );
    let stored: Vec<Event> = bench
        .engine
        .database()
        .events_after(0, 10_000)
        .unwrap()
        .into_iter()
        .filter(|row| row.kind == "in")
        .map(|row| serde_json::from_str(&row.body).unwrap())
        .filter(|event| matches!(event, Event::DeviceStatus { .. }))
        .collect();
    assert_eq!(stored.len(), 1, "{stored:?}");
}

#[test]
fn the_devices_page_shows_what_a_worker_reports_and_what_it_runs() {
    let (mut bench, worker) = bench_with_worker();
    bench.send(
        &worker,
        "heartbeat",
        json!({ "free_slots": 1, "leases": [], "battery_pct": 64, "charging": false, "thermal_level": 1, "storage_free_mb": 5000, "shizuku_running": false }),
    );
    let (id, offer) = offered(&mut bench, &worker, work_task("wait", "sleep 60", &[]));
    claim(&mut bench, &worker, &offer);
    let view = bench
        .engine
        .devices()
        .into_iter()
        .find(|d| d.id == worker.id)
        .unwrap();
    assert_eq!(view.battery_pct, Some(64));
    assert_eq!(view.thermal_level, Some(1));
    assert_eq!(view.storage_free_mb, Some(5000));
    assert_eq!(view.free_slots, Some(1));
    assert_eq!(view.slots, 2);
    assert_eq!(view.running, [id]);
    assert!(view.capabilities.contains(&"shell".to_string()));
    assert_eq!(view.last_heartbeat_at, Some(bench.now));
}

// ---- the ledger ----

#[test]
fn every_ledger_entry_reaches_the_audit_log_once() {
    let (mut bench, worker) = bench_with_worker();
    let (id, offer) = offered(
        &mut bench,
        &worker,
        work_task("say hello", "echo hello", &[]),
    );
    claim(&mut bench, &worker, &offer);
    let entries = json!({ "entries": [
        { "seq": 1, "task_id": id, "attempt": 1, "action": "shell", "target": "echo hello", "duration_ms": 12, "ok": true, "at": 1 },
        { "seq": 2, "task_id": id, "attempt": 1, "action": "file.write", "target": format!("token {}", fake_key()), "duration_ms": 1, "ok": true, "at": 2 }
    ]});
    let (msg_id, text) = frame("ledger.append", entries.clone());
    let reply = bench.send_text(&worker, &text);
    let ack: LedgerAck = one(&reply, Kind::LedgerAck).body_as().unwrap();
    assert_eq!(ack.up_to_seq, 2);
    assert_eq!(one(&reply, Kind::LedgerAck).re, Some(msg_id));
    // Sent again under another message id, as after a reconnect.
    bench.send(&worker, "ledger.append", entries);
    let rows: Vec<_> = bench
        .audit()
        .into_iter()
        .filter(|row| row.action == "worker.action")
        .collect();
    assert_eq!(rows.len(), 2);
    assert_eq!(rows[0].actor, format!("device:{}", worker.id));
    assert_eq!(rows[0].subject.as_deref(), Some(id.to_string().as_str()));
    assert_eq!(bench.engine.task_ledger(id).unwrap().len(), 2);
    assert!(!bench.everything_written().contains("FAKEFAKE"));
}

#[test]
fn only_a_worker_keeps_a_ledger() {
    let mut bench = Bench::bare();
    let mut bridge = Phone::bridge(0x11);
    bench.pair(&mut bridge, WireTier::Personal);
    bench.sign_in(&mut bridge);
    let reply = bench.send(
        &bridge,
        "ledger.append",
        json!({ "entries": [{ "seq": 1, "task_id": Uuid::new_v4(), "attempt": 1, "action": "x", "target": "", "duration_ms": 1, "ok": true, "at": 1 }] }),
    );
    assert_eq!(error_code(&reply), "policy_blocked");
}

// ---- who may send and fetch artifacts ----

#[test]
fn a_worker_may_send_artifacts_only_while_it_holds_a_lease() {
    let (mut bench, worker) = bench_with_worker();
    let sha = sha256_hex(b"out");
    let idle =
        bench
            .engine
            .artifact_access(bench.now, &token(&worker), &sha, ArtifactOp::Put, None);
    assert!(matches!(idle, Err(CoreError::Refused(_))), "{idle:?}");

    let (id, offer) = offered(&mut bench, &worker, work_task("write", "true", &[]));
    claim(&mut bench, &worker, &offer);
    let grant = bench
        .engine
        .artifact_access(bench.now, &token(&worker), &sha, ArtifactOp::Put, Some(id))
        .unwrap();
    assert_eq!(grant.device_id, worker.id);
    // The phone's own limit is the smallest here.
    assert_eq!(grant.limit_bytes, 1_000_000);

    let unknown = bench
        .engine
        .artifact_access(bench.now, &[9u8; 32], &sha, ArtifactOp::Head, None);
    assert!(matches!(unknown, Err(CoreError::Refused(e)) if e.code == ErrorCode::NotPaired));
}

#[test]
fn the_phone_that_sent_a_task_may_fetch_its_artifacts_and_no_other_phone_may() {
    let mut bench = Bench::bare();
    let mut worker = Phone::worker(0x44);
    let mut bridge = Phone::bridge(0x11);
    let mut tablet = Phone::bridge(0x22);
    bench.pair(&mut worker, WireTier::Worker);
    bench.pair(&mut bridge, WireTier::Personal);
    bench.pair(&mut tablet, WireTier::Personal);
    bench.sign_in(&mut worker);
    bench.sign_in(&mut bridge);
    bench.sign_in(&mut tablet);
    bench.pushes_for(worker.link);

    let mut body = common::submission("n30-7", "write a report");
    body["sensitivity"] = json!("work");
    body["inputs"] = json!({ "action": "shell", "args": { "command": "uname -a > report.txt" }, "input_artifacts": [] });
    body["artifact_policy"] = json!({ "required_names": ["report.txt"] });
    let accepted = bench.send(&bridge, "task.submit", body);
    let task_id: TaskId = one(&accepted, Kind::TaskAccepted)
        .body_as::<Value>()
        .unwrap()["task_id"]
        .as_str()
        .map(|id| TaskId(Uuid::parse_str(id).unwrap()))
        .unwrap();
    let offer = offers(&bench.pushes_for(worker.link)).remove(0);
    claim(&mut bench, &worker, &offer);
    let named = uploaded(&mut bench, &worker, "report.txt", b"Linux 6.1\n");
    let reply = bench.send(
        &worker,
        "task.result",
        result_body(&offer, "succeeded", named.clone()),
    );
    assert_eq!(kinds(&reply), ["ack"]);
    assert_eq!(bench.state(task_id), State::Succeeded);
    let sha = named[0]["sha256"].as_str().unwrap();

    assert!(
        bench
            .engine
            .artifact_access(bench.now, &token(&bridge), sha, ArtifactOp::Get, None)
            .is_ok()
    );
    let other =
        bench
            .engine
            .artifact_access(bench.now, &token(&tablet), sha, ArtifactOp::Get, None);
    assert!(matches!(other, Err(CoreError::Refused(_))), "{other:?}");
    let put = bench
        .engine
        .artifact_access(bench.now, &token(&bridge), sha, ArtifactOp::Put, None);
    assert!(
        matches!(put, Err(CoreError::Refused(_))),
        "a bridge sends no artifacts"
    );
}

#[test]
fn a_token_stops_working_when_its_session_closes() {
    let (mut bench, worker) = bench_with_worker();
    let (id, offer) = offered(&mut bench, &worker, work_task("write", "true", &[]));
    claim(&mut bench, &worker, &offer);
    let sha = sha256_hex(b"x");
    let t = token(&worker);
    assert!(
        bench
            .engine
            .artifact_access(bench.now, &t, &sha, ArtifactOp::Put, Some(id))
            .is_ok()
    );
    bench.disconnect(&worker);
    let after = bench
        .engine
        .artifact_access(bench.now, &t, &sha, ArtifactOp::Put, Some(id));
    assert!(matches!(after, Err(CoreError::Refused(e)) if e.code == ErrorCode::NotPaired));
}

#[test]
fn an_artifact_whose_hash_was_wrong_is_audited() {
    let (mut bench, worker) = bench_with_worker();
    bench
        .engine
        .artifact_refused(bench.now, &worker.id, &"c".repeat(64), "hash_mismatch")
        .unwrap();
    let row = bench
        .audit()
        .into_iter()
        .find(|row| row.action == "artifact.refused")
        .unwrap();
    assert_eq!(row.actor, format!("device:{}", worker.id));
    assert!(row.detail.contains("hash_mismatch"));
}

// ---- what the review of Gate 4 found ----

#[test]
fn a_result_for_a_task_that_does_not_exist_stops_nothing() {
    let (mut bench, worker) = bench_with_worker();
    let (_, offer) = offered(&mut bench, &worker, work_task("write", "true", &[]));
    claim(&mut bench, &worker, &offer);
    let artifacts = uploaded(&mut bench, &worker, "out.txt", b"held already");
    let mut body = result_body(&offer, "succeeded", artifacts);
    body["task_id"] = json!(Uuid::new_v4());
    let reply = bench.send(&worker, "task.result", body);
    assert_eq!(error_code(&reply), "lease_superseded");
    assert_eq!(bench.engine.stopped(), None, "the engine still takes work");
    let created = bench
        .engine
        .create_task(bench.now, work_task("next", "true", &[]));
    assert!(created.is_ok(), "{created:?}");
}

#[test]
fn a_result_under_a_lease_that_is_not_current_attaches_nothing() {
    let (mut bench, worker) = bench_with_worker();
    let (id, offer) = offered(&mut bench, &worker, work_task("write", "true", &[]));
    claim(&mut bench, &worker, &offer);
    let artifacts = uploaded(&mut bench, &worker, "out.txt", b"not for this task");
    let mut body = result_body(&offer, "succeeded", artifacts);
    body["lease_id"] = json!(Uuid::new_v4());
    let reply = bench.send(&worker, "task.result", body);
    assert_eq!(error_code(&reply), "lease_superseded");
    assert!(bench.engine.task_artifacts(id).unwrap().is_empty());
    assert_eq!(bench.state(id), State::Running);
}

#[test]
fn a_late_result_is_checked_like_a_current_one_and_its_files_may_be_sent() {
    let (mut bench, worker) = bench_with_worker();
    let mut task = work_task("write a report", "uname -a > report.txt", &["report.txt"]);
    task.idempotent = Some(false);
    let (id, offer) = offered(&mut bench, &worker, task);
    claim(&mut bench, &worker, &offer);
    // Succeeded, without the file it must make: a failed try, and a task that may not simply
    // run again is blocked for the owner.
    let reply = bench.send(
        &worker,
        "task.result",
        result_body(&offer, "succeeded", json!([])),
    );
    assert_eq!(kinds(&reply), ["ack"]);
    assert_eq!(bench.state(id), State::Blocked);

    // A late result that names a file the laptop never got is not kept.
    let content = b"Linux 6.1\n";
    let sha = sha256_hex(content);
    let named = json!([{ "name": "report.txt", "sha256": sha, "size_bytes": content.len() }]);
    let reply = bench.send(
        &worker,
        "task.result",
        result_body(&offer, "succeeded", named.clone()),
    );
    assert_eq!(error_code(&reply), "internal");
    // The holder of the lease in doubt may send the file, for that task.
    let grant =
        bench
            .engine
            .artifact_access(bench.now, &token(&worker), &sha, ArtifactOp::Put, Some(id));
    assert!(grant.is_ok(), "{grant:?}");
    uploaded(&mut bench, &worker, "report.txt", content);
    let reply = bench.send(
        &worker,
        "task.result",
        result_body(&offer, "succeeded", named),
    );
    assert_eq!(kinds(&reply), ["ack"]);
    bench
        .engine
        .decide(bench.now, id, geeg_orchestrator::Decision::AcceptLateResult)
        .unwrap();
    assert_eq!(bench.state(id), State::Succeeded);
    let files = bench.engine.task_artifacts(id).unwrap();
    assert_eq!(files.len(), 1);
    assert_eq!(files[0].name, "report.txt");
    assert_eq!(bench.engine.replay().unwrap(), *bench.engine.orchestrator());
}

#[test]
fn a_restart_after_a_wave_of_starts_keeps_the_memory_equal_to_a_replay() {
    let (mut bench, worker) = bench_with_worker();
    let (_, offer) = offered(
        &mut bench,
        &worker,
        work_task("say hello", "echo hello", &[]),
    );
    claim(&mut bench, &worker, &offer);
    bench.restart(5_000);
    assert_eq!(bench.engine.replay().unwrap(), *bench.engine.orchestrator());
    let mut worker = worker;
    bench.connect(&mut worker);
    bench.sign_in(&mut worker);
    assert_eq!(bench.engine.replay().unwrap(), *bench.engine.orchestrator());
}

#[test]
fn an_upload_names_its_task() {
    let (mut bench, worker) = bench_with_worker();
    let (_, offer) = offered(&mut bench, &worker, work_task("write", "true", &[]));
    claim(&mut bench, &worker, &offer);
    let sha = sha256_hex(b"out");
    let anonymous =
        bench
            .engine
            .artifact_access(bench.now, &token(&worker), &sha, ArtifactOp::Put, None);
    assert!(
        matches!(&anonymous, Err(CoreError::Refused(e)) if e.code == ErrorCode::BadMessage),
        "{anonymous:?}"
    );
}

#[test]
fn a_result_with_a_file_larger_than_the_task_allows_fails_for_good() {
    let (mut bench, worker) = bench_with_worker();
    let mut body = common::submission("n30-big", "write a small report");
    body["sensitivity"] = json!("work");
    body["inputs"] =
        json!({ "action": "shell", "args": { "command": "true" }, "input_artifacts": [] });
    body["artifact_policy"] = json!({ "max_bytes": 4 });
    let mut bridge = Phone::bridge(0x11);
    bench.pair(&mut bridge, WireTier::Personal);
    bench.sign_in(&mut bridge);
    let accepted = bench.send(&bridge, "task.submit", body);
    let id: TaskId = one(&accepted, Kind::TaskAccepted)
        .body_as::<Value>()
        .unwrap()["task_id"]
        .as_str()
        .and_then(|text| Uuid::parse_str(text).ok())
        .map(TaskId)
        .unwrap();
    let offer = offers(&bench.pushes_for(worker.link)).remove(0);
    claim(&mut bench, &worker, &offer);
    let artifacts = uploaded(&mut bench, &worker, "out.txt", b"far more than four bytes");
    let reply = bench.send(
        &worker,
        "task.result",
        result_body(&offer, "succeeded", artifacts),
    );
    assert_eq!(kinds(&reply), ["ack"]);
    let view = bench.task(id);
    assert_eq!(view.state, State::Failed);
    assert_eq!(view.error.unwrap().code, ErrorCode::ArtifactTooLarge);
    assert!(bench.engine.task_artifacts(id).unwrap().is_empty());
}

#[test]
fn setting_a_power_group_keeps_what_the_phone_last_reported() {
    let (mut bench, worker) = bench_with_worker();
    bench.heartbeat(&worker);
    let before = bench
        .engine
        .orchestrator()
        .device(&worker.id)
        .unwrap()
        .status
        .clone();
    assert!(before.is_some());
    bench
        .engine
        .set_power_group(bench.now, &worker.id, Some("shelf"))
        .unwrap();
    let after = bench.engine.orchestrator().device(&worker.id).unwrap();
    assert_eq!(after.status, before);
    assert_eq!(after.info.policy.group.as_deref(), Some("shelf"));
    assert_eq!(bench.engine.replay().unwrap(), *bench.engine.orchestrator());
}

#[test]
fn progress_keeps_the_end_of_a_long_output() {
    let (mut bench, worker) = bench_with_worker();
    let (id, offer) = offered(&mut bench, &worker, work_task("build", "make", &[]));
    claim(&mut bench, &worker, &offer);
    let output = format!("{}THE END", "x".repeat(10_000));
    bench.send(
        &worker,
        "task.progress",
        json!({ "task_id": offer.task_id, "attempt": offer.attempt, "lease_id": offer.lease_id, "note": "n".repeat(400), "output": output }),
    );
    let kept = bench.engine.task_progress(id).unwrap();
    assert_eq!(kept.len(), 1);
    let output = kept[0]["output"].as_str().unwrap();
    assert_eq!(output.chars().count(), 4_096);
    assert!(output.ends_with("THE END"));
    // The schema already holds a note to 500 characters.
    assert_eq!(kept[0]["note"].as_str().unwrap().chars().count(), 400);
}

#[test]
fn a_phone_that_sends_too_fast_is_told_to_slow_down() {
    let (mut bench, worker) = bench_with_worker();
    let mut slowed = 0;
    for _ in 0..260 {
        let reply = bench.heartbeat(&worker);
        if kinds(&reply).iter().any(|kind| kind == "error") {
            assert_eq!(error_code(&reply), "internal");
            slowed += 1;
        }
    }
    assert!(slowed >= 50, "only {slowed} of 260 were turned away");
    // A second later it may send again.
    bench.now += 1_000;
    let reply = bench.heartbeat(&worker);
    assert!(
        !kinds(&reply).iter().any(|kind| kind == "error"),
        "{:?}",
        kinds(&reply)
    );
}

#[test]
fn whether_shizuku_runs_reaches_routing_and_the_log() {
    // Found by the tester (s13): the heartbeat's reading was kept for the screen only.
    let (mut bench, worker) = bench_with_worker();
    bench.send(
        &worker,
        "heartbeat",
        json!({ "free_slots": 1, "leases": [], "shizuku_running": false }),
    );
    let status = bench
        .engine
        .orchestrator()
        .device(&worker.id)
        .and_then(|device| device.status.clone())
        .unwrap();
    assert_eq!(status.shizuku_running, Some(false));
    let stored: Vec<Event> = bench
        .engine
        .database()
        .events_after(0, 10_000)
        .unwrap()
        .into_iter()
        .filter(|row| row.kind == "in")
        .map(|row| serde_json::from_str(&row.body).unwrap())
        .filter(|event| matches!(event, Event::DeviceStatus { status, .. } if status.shizuku_running == Some(false)))
        .collect();
    assert_eq!(stored.len(), 1, "a replay sees it too");
}
