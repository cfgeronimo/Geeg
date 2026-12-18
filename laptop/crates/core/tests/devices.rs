//! Pairing, signing in, heartbeats and unpairing, as the core sees them
//! (`docs/TEST_PLAN.md`, section 5, Gate 3: "Pairing", "Auth" and "Revocation").

mod common;

use common::{Bench, FINGERPRINT, Phone, error_code, frame, kinds, one};
use geeg_core::{CoreError, PairingStage, Push};
use geeg_orchestrator::Tier;
use geeg_protocol::messages::{
    Challenge, Kind, PairReady, Welcome, WireTier, decode_base64, encode_base64,
};
use serde_json::json;
use uuid::Uuid;

fn start_body(phone: &Phone) -> serde_json::Value {
    json!({ "public_key": encode_base64(&phone.public_key), "manifest": phone.manifest() })
}

// ---- pairing ----

#[test]
fn a_phone_pairs_with_the_code_and_is_stored_with_its_key() {
    let mut bench = Bench::bare();
    let mut phone = Phone::bridge(0x11);
    let done = bench.pair(&mut phone, WireTier::Personal);
    assert_eq!(done.device_id, phone.id);
    assert_eq!(done.display_name, "N30");
    assert_eq!(done.tier, WireTier::Personal);

    assert!(
        bench.engine.pairing(bench.now).is_none(),
        "one code, one use"
    );
    let devices = bench.engine.devices();
    assert_eq!(devices.len(), 1);
    assert_eq!(devices[0].id, phone.id);
    assert_eq!(devices[0].name, "N30");
    assert_eq!(devices[0].tier, Tier::Personal);
    assert_eq!(devices[0].program, "bridge");
    assert_eq!(devices[0].key_storage, "keystore");
    assert!(!devices[0].online, "pairing is not a session");
    assert_eq!(devices[0].paired_at, bench.now);

    let row = bench
        .engine
        .database()
        .device(phone.id.as_str())
        .unwrap()
        .unwrap();
    assert_eq!(row.public_key.as_deref(), Some(phone.public_key.as_slice()));
    let actions = bench.audit_actions();
    assert!(actions.contains(&"pairing.open".to_string()), "{actions:?}");
    assert!(actions.contains(&"device.pair".to_string()), "{actions:?}");
    let pair_row = bench
        .audit()
        .into_iter()
        .find(|row| row.action == "device.pair")
        .unwrap();
    assert_eq!(pair_row.actor, "owner");
    assert_eq!(pair_row.subject.as_deref(), Some(phone.id.as_str()));
}

#[test]
fn the_pairing_view_follows_the_exchange() {
    let mut bench = Bench::bare();
    let mut phone = Phone::bridge(0x11);
    let opened = bench
        .engine
        .open_pairing(bench.now, WireTier::Worker)
        .unwrap();
    assert_eq!(opened.stage, PairingStage::Waiting);
    assert_eq!(opened.code.len(), 8);
    assert_eq!(opened.tier, WireTier::Worker);
    assert_eq!(opened.expires_at, bench.now + 300_000);
    assert_eq!(opened.check_string, None);
    assert_eq!(opened.device_name, None);

    bench.connect(&mut phone);
    bench.send(&phone, "pair.start", start_body(&phone));
    let compare = bench.engine.pairing(bench.now).unwrap();
    assert_eq!(compare.stage, PairingStage::Compare);
    assert_eq!(compare.device_name.as_deref(), Some("N30"));
    assert_eq!(compare.device_model.as_deref(), Some("CPH2513"));
    assert_eq!(compare.check_string, Some(phone.check_string(&opened.code)));

    let confirmed = bench.engine.confirm_pairing(bench.now).unwrap();
    assert_eq!(confirmed.stage, PairingStage::Confirmed);
}

#[test]
fn a_wrong_code_fails_uses_the_code_up_and_stores_nothing() {
    let mut bench = Bench::bare();
    let mut phone = Phone::bridge(0x11);
    let code = bench
        .engine
        .open_pairing(bench.now, WireTier::Personal)
        .unwrap()
        .code;
    bench.connect(&mut phone);
    let ready = bench.send(&phone, "pair.start", start_body(&phone));
    let ready: PairReady = one(&ready, Kind::PairReady).body_as().unwrap();
    bench.engine.confirm_pairing(bench.now).unwrap();

    // The owner mistyped the last character on the phone.
    let mut typed = code.clone();
    typed.pop();
    typed.push(if code.ends_with('2') { '3' } else { '2' });
    let reply = bench.send(
        &phone,
        "pair.confirm",
        json!({ "pairing_id": ready.pairing_id, "keyed_hash": phone.keyed_hash(&typed, ready.pairing_id) }),
    );
    assert_eq!(kinds(&reply), ["error"]);
    assert_eq!(error_code(&reply), "not_paired");
    assert!(reply.close);
    assert!(
        bench.engine.pairing(bench.now).is_none(),
        "the code is used up"
    );
    assert!(bench.engine.devices().is_empty());
    assert!(bench.engine.database().devices().unwrap().is_empty());
    let failed = bench
        .audit()
        .into_iter()
        .find(|row| row.action == "pairing.failed")
        .expect("a failed pairing is audited");
    assert!(failed.detail.contains("wrong_hash"), "{}", failed.detail);

    // The right hash on a new connection comes too late.
    bench.disconnect(&phone);
    bench.connect(&mut phone);
    let late = bench.send(&phone, "pair.start", start_body(&phone));
    assert_eq!(error_code(&late), "not_paired");
    assert!(late.close);
}

#[test]
fn an_expired_code_fails_and_the_waiting_phone_is_told() {
    let mut bench = Bench::bare();
    let mut phone = Phone::bridge(0x11);
    bench
        .engine
        .open_pairing(bench.now, WireTier::Personal)
        .unwrap();
    bench.connect(&mut phone);
    bench.send(&phone, "pair.start", start_body(&phone));
    bench.pushes_for(phone.link);

    bench.run(299);
    assert!(bench.engine.pairing(bench.now).is_some());
    bench.run(1);
    assert!(bench.engine.pairing(bench.now).is_none());
    let pushes = bench.pushes_for(phone.link);
    assert!(
        matches!(pushes.as_slice(), [Push::Frame(frame), Push::Close] if frame.body["code"] == "not_paired"),
        "{pushes:?}"
    );
    let failed = bench
        .audit()
        .into_iter()
        .find(|row| row.action == "pairing.failed")
        .unwrap();
    assert_eq!(failed.actor, "system");
    assert!(failed.detail.contains("expired"), "{}", failed.detail);
    assert!(bench.engine.devices().is_empty());
}

#[test]
fn a_second_pairing_is_refused_while_one_is_open() {
    let mut bench = Bench::bare();
    let first = bench
        .engine
        .open_pairing(bench.now, WireTier::Personal)
        .unwrap();
    let second = bench.engine.open_pairing(bench.now + 1, WireTier::Worker);
    assert!(
        matches!(second, Err(CoreError::BadRequest(_))),
        "{second:?}"
    );
    assert_eq!(bench.engine.pairing(bench.now).unwrap().code, first.code);

    bench.engine.cancel_pairing(bench.now).unwrap();
    assert!(bench.engine.pairing(bench.now).is_none());
    let third = bench
        .engine
        .open_pairing(bench.now, WireTier::Worker)
        .unwrap();
    assert_ne!(third.code, first.code, "a new code each time");
}

#[test]
fn only_the_connection_that_started_a_pairing_may_finish_it() {
    let mut bench = Bench::bare();
    let mut phone = Phone::bridge(0x11);
    let code = bench
        .engine
        .open_pairing(bench.now, WireTier::Personal)
        .unwrap()
        .code;
    bench.connect(&mut phone);
    let ready = bench.send(&phone, "pair.start", start_body(&phone));
    let ready: PairReady = one(&ready, Kind::PairReady).body_as().unwrap();
    bench.engine.confirm_pairing(bench.now).unwrap();

    // A stranger on the network guesses the pairing id, or just tries.
    let mut stranger = Phone::bridge(0x22);
    bench.connect(&mut stranger);
    let reply = bench.send(
        &stranger,
        "pair.confirm",
        json!({ "pairing_id": ready.pairing_id, "keyed_hash": "0".repeat(64) }),
    );
    assert_eq!(error_code(&reply), "not_paired");
    assert!(reply.close);
    let other_start = {
        bench.disconnect(&stranger);
        bench.connect(&mut stranger);
        bench.send(&stranger, "pair.start", start_body(&stranger))
    };
    assert_eq!(error_code(&other_start), "not_paired");
    assert!(
        bench.engine.pairing(bench.now).is_some(),
        "a stranger cannot close someone else's pairing"
    );

    let done = bench.send(
        &phone,
        "pair.confirm",
        json!({ "pairing_id": ready.pairing_id, "keyed_hash": phone.keyed_hash(&code, ready.pairing_id) }),
    );
    assert_eq!(kinds(&done), ["pair.done"]);
}

#[test]
fn a_pairing_ends_when_its_connection_closes_or_either_side_says_no() {
    // The connection closes.
    let mut bench = Bench::bare();
    let mut phone = Phone::bridge(0x11);
    bench
        .engine
        .open_pairing(bench.now, WireTier::Personal)
        .unwrap();
    bench.connect(&mut phone);
    bench.send(&phone, "pair.start", start_body(&phone));
    bench.disconnect(&phone);
    assert!(bench.engine.pairing(bench.now).is_none());

    // The owner says no on the laptop.
    bench
        .engine
        .open_pairing(bench.now, WireTier::Personal)
        .unwrap();
    bench.connect(&mut phone);
    bench.send(&phone, "pair.start", start_body(&phone));
    bench.pushes_for(phone.link);
    bench.engine.cancel_pairing(bench.now).unwrap();
    let pushes = bench.pushes_for(phone.link);
    assert!(
        matches!(pushes.as_slice(), [Push::Frame(frame), Push::Close] if frame.kind() == Some(Kind::Error)),
        "{pushes:?}"
    );
    assert!(bench.engine.pairing(bench.now).is_none());

    // The owner says no on the phone.
    bench
        .engine
        .open_pairing(bench.now, WireTier::Personal)
        .unwrap();
    bench.connect(&mut phone);
    bench.send(&phone, "pair.start", start_body(&phone));
    let reply = bench.send(
        &phone,
        "error",
        json!({ "code": "canceled", "message": "The owner said no.", "retryable": false }),
    );
    assert!(reply.close);
    assert!(bench.engine.pairing(bench.now).is_none());

    let failures = bench
        .audit()
        .into_iter()
        .filter(|row| row.action == "pairing.failed")
        .count();
    assert_eq!(failures, 3);
    assert!(bench.engine.devices().is_empty());
}

#[test]
fn a_pairing_that_waits_for_a_phone_is_not_ended_by_a_connection_that_says_nothing_useful() {
    let mut bench = Bench::bare();
    let mut phone = Phone::bridge(0x11);
    bench
        .engine
        .open_pairing(bench.now, WireTier::Personal)
        .unwrap();
    bench.connect(&mut phone);
    let mut wrong = start_body(&phone);
    wrong["manifest"]["device_id"] = json!("ab".repeat(16));
    let reply = bench.send(&phone, "pair.start", wrong);
    assert_eq!(error_code(&reply), "not_paired");
    assert!(reply.close);
    bench.disconnect(&phone);
    assert!(bench.engine.pairing(bench.now).is_some());
}

#[test]
fn the_code_and_the_check_string_are_written_nowhere() {
    let mut bench = Bench::bare();
    let mut phone = Phone::bridge(0x11);
    let code = bench
        .engine
        .open_pairing(bench.now, WireTier::Personal)
        .unwrap()
        .code;
    bench.engine.cancel_pairing(bench.now).unwrap();
    let second_code = bench
        .engine
        .open_pairing(bench.now, WireTier::Personal)
        .unwrap()
        .code;
    bench.connect(&mut phone);
    bench.send(&phone, "pair.start", start_body(&phone));
    bench.engine.cancel_pairing(bench.now).unwrap();
    let written = bench.everything_written();
    assert!(!written.contains(&code));
    assert!(!written.contains(&second_code));
    assert!(written.contains("pairing.failed"));
}

#[test]
fn the_listener_is_opened_to_the_network_by_the_first_pairing_and_stays_open() {
    let mut bench = Bench::bare();
    assert!(!bench.engine.listener_exposed());
    bench
        .engine
        .open_pairing(bench.now, WireTier::Personal)
        .unwrap();
    assert!(bench.engine.listener_exposed());
    bench.engine.cancel_pairing(bench.now).unwrap();
    bench.restart(1_000);
    assert!(bench.engine.listener_exposed(), "it is a stored setting");
}

// ---- signing in ----

#[test]
fn a_valid_proof_opens_a_session() {
    let mut bench = Bench::bare();
    let mut phone = Phone::bridge(0x11);
    bench.pair(&mut phone, WireTier::Personal);
    let welcome: Welcome = bench.sign_in(&mut phone);
    assert_eq!(welcome.tier, WireTier::Personal);
    assert_eq!(welcome.heartbeat_interval_ms, 10_000);
    assert_eq!(welcome.lease_ms, 30_000);
    assert_eq!(welcome.limits.max_frame_bytes, 1_048_576);
    assert_eq!(decode_base64(&welcome.session_token).unwrap().len(), 32);

    let device = &bench.engine.devices()[0];
    assert!(device.online);
    assert_eq!(device.last_seen_at, Some(bench.now));
    assert_eq!(
        &bench.engine.replay().unwrap(),
        bench.engine.orchestrator(),
        "what is stored about devices is what is in memory"
    );
}

#[test]
fn every_session_gets_its_own_challenge_and_token() {
    let mut bench = Bench::bare();
    let mut phone = Phone::bridge(0x11);
    bench.pair(&mut phone, WireTier::Personal);
    let first = bench.sign_in(&mut phone);
    bench.disconnect(&phone);
    bench.connect(&mut phone);
    let a: Challenge = one(&bench.hello(&phone), Kind::Challenge)
        .body_as()
        .unwrap();
    bench.disconnect(&phone);
    bench.connect(&mut phone);
    let b: Challenge = one(&bench.hello(&phone), Kind::Challenge)
        .body_as()
        .unwrap();
    assert_ne!(a.nonce, b.nonce);
    bench.disconnect(&phone);
    let second = bench.sign_in(&mut phone);
    assert_ne!(first.session_token, second.session_token);
}

#[test]
fn a_signature_from_another_key_is_refused() {
    let mut bench = Bench::bare();
    let mut phone = Phone::bridge(0x11);
    bench.pair(&mut phone, WireTier::Personal);
    bench.connect(&mut phone);
    let challenge: Challenge = one(&bench.hello(&phone), Kind::Challenge)
        .body_as()
        .unwrap();

    let mut thief = Phone::bridge(0x22);
    thief.id = phone.id.clone();
    let reply = bench.send(
        &phone,
        "proof",
        json!({ "signature": thief.proof_for(&challenge), "manifest": phone.manifest() }),
    );
    assert_eq!(kinds(&reply), ["error"]);
    assert_eq!(error_code(&reply), "not_paired");
    assert!(reply.close);
    assert!(!bench.engine.devices()[0].online);
    let refused = bench
        .audit()
        .into_iter()
        .find(|row| row.action == "session.refused")
        .expect("a failed proof for a paired device is audited");
    assert_eq!(refused.subject.as_deref(), Some(phone.id.as_str()));
}

#[test]
fn a_proof_replayed_against_a_new_challenge_is_refused() {
    let mut bench = Bench::bare();
    let mut phone = Phone::bridge(0x11);
    bench.pair(&mut phone, WireTier::Personal);
    bench.connect(&mut phone);
    let old: Challenge = one(&bench.hello(&phone), Kind::Challenge)
        .body_as()
        .unwrap();
    let recorded = phone.proof_for(&old);
    // The recorded proof would have been fine on its own connection.
    bench.disconnect(&phone);

    bench.connect(&mut phone);
    bench.hello(&phone);
    let reply = bench.send(
        &phone,
        "proof",
        json!({ "signature": recorded, "manifest": phone.manifest() }),
    );
    assert_eq!(error_code(&reply), "not_paired");
    assert!(reply.close);
    assert!(!bench.engine.devices()[0].online);
}

#[test]
fn a_proof_signed_for_another_laptop_is_refused() {
    let mut bench = Bench::bare();
    let mut phone = Phone::bridge(0x11);
    bench.pair(&mut phone, WireTier::Personal);
    bench.connect(&mut phone);
    let challenge: Challenge = one(&bench.hello(&phone), Kind::Challenge)
        .body_as()
        .unwrap();
    let nonce: [u8; 32] = decode_base64(&challenge.nonce).unwrap().try_into().unwrap();
    let mut other_laptop = FINGERPRINT;
    other_laptop[0] ^= 1;
    let signature = phone.sign(&geeg_device_registry::proof_message(
        &nonce,
        &other_laptop,
        &phone.id,
        challenge.version,
    ));
    let reply = bench.send(
        &phone,
        "proof",
        json!({ "signature": signature, "manifest": phone.manifest() }),
    );
    assert_eq!(error_code(&reply), "not_paired");
}

#[test]
fn an_unknown_device_gets_not_paired_and_nothing_else() {
    let mut bench = Bench::bare();
    let mut stranger = Phone::bridge(0x33);
    bench.connect(&mut stranger);
    let reply = bench.hello(&stranger);
    assert_eq!(kinds(&reply), ["error"], "one answer, and nothing more");
    assert_eq!(error_code(&reply), "not_paired");
    assert!(reply.close);
    // Whatever it sends afterwards is not answered.
    let after = bench.send(
        &stranger,
        "heartbeat",
        json!({ "free_slots": 0, "leases": [] }),
    );
    assert!(after.frames.is_empty());
    assert!(after.close);
}

#[test]
fn a_device_that_speaks_no_common_version_is_told_so() {
    let mut bench = Bench::bare();
    let mut phone = Phone::bridge(0x11);
    bench.pair(&mut phone, WireTier::Personal);
    bench.connect(&mut phone);
    let reply = bench.send(
        &phone,
        "hello",
        json!({ "device_id": phone.id.as_str(), "versions": [2, 3], "program": "bridge", "program_version": "9" }),
    );
    assert_eq!(error_code(&reply), "unsupported_version");
    assert!(reply.close);
}

#[test]
fn nothing_is_taken_from_a_connection_before_it_has_signed_in() {
    let mut bench = Bench::bare();
    let mut phone = Phone::bridge(0x11);
    bench.pair(&mut phone, WireTier::Personal);
    for (kind, body) in [
        ("heartbeat", json!({ "free_slots": 0, "leases": [] })),
        ("task.submit", common::submission("k-1", "say hello")),
        ("sync.request", json!({})),
        ("unpair", json!({})),
    ] {
        bench.connect(&mut phone);
        let reply = bench.send(&phone, kind, body);
        assert_eq!(error_code(&reply), "bad_message", "{kind}");
        assert!(reply.close, "{kind}");
    }
    // The same after hello, before the proof.
    bench.connect(&mut phone);
    bench.hello(&phone);
    let reply = bench.send(
        &phone,
        "task.submit",
        common::submission("k-1", "say hello"),
    );
    assert!(reply.close);
    assert!(bench.engine.tasks().is_empty());
    assert!(!bench.engine.devices()[0].online);
    assert!(bench.engine.devices().iter().all(|d| !d.unpaired));
}

#[test]
fn text_that_is_not_a_frame_is_answered_with_bad_message() {
    let mut bench = Bench::bare();
    let mut phone = Phone::bridge(0x11);
    bench.pair(&mut phone, WireTier::Personal);
    bench.connect(&mut phone);
    let reply = bench.send_text(&phone, "{ not json");
    assert_eq!(error_code(&reply), "bad_message");
    assert!(reply.close, "an unknown connection gets one try");

    bench.sign_in(&mut phone);
    let id = Uuid::new_v4();
    let broken = json!({ "v": 1, "type": "heartbeat", "msg_id": id.to_string(), "body": { "leases": "none" } });
    let reply = bench.send_text(&phone, &broken.to_string());
    assert_eq!(error_code(&reply), "bad_message");
    assert_eq!(
        one(&reply, Kind::Error).re,
        Some(id),
        "the answer names the message"
    );
    assert!(!reply.close, "a session survives one bad message");
    assert!(!bench.heartbeat(&phone).frames.is_empty());
}

#[test]
fn a_proof_with_a_manifest_about_another_device_is_refused() {
    let mut bench = Bench::bare();
    let mut phone = Phone::bridge(0x11);
    bench.pair(&mut phone, WireTier::Personal);
    bench.connect(&mut phone);
    let challenge: Challenge = one(&bench.hello(&phone), Kind::Challenge)
        .body_as()
        .unwrap();
    let mut manifest = phone.manifest();
    manifest["device_id"] = json!("ab".repeat(16));
    let reply = bench.send(
        &phone,
        "proof",
        json!({ "signature": phone.proof_for(&challenge), "manifest": manifest }),
    );
    assert_eq!(error_code(&reply), "bad_message");
    assert!(reply.close);
    assert!(!bench.engine.devices()[0].online);
}

#[test]
fn a_connection_that_does_not_sign_in_is_closed_after_ten_seconds() {
    let mut bench = Bench::bare();
    let mut phone = Phone::bridge(0x11);
    bench.pair(&mut phone, WireTier::Personal);
    bench.connect(&mut phone);
    bench.hello(&phone);
    bench.run(9);
    assert!(bench.pushes_for(phone.link).is_empty());
    bench.run(1);
    assert!(matches!(
        bench.pushes_for(phone.link).as_slice(),
        [Push::Close]
    ));
    let reply = bench.send(
        &phone,
        "proof",
        json!({ "signature": "AAAA", "manifest": phone.manifest() }),
    );
    assert!(reply.close && reply.frames.is_empty());
}

#[test]
fn a_new_session_of_the_same_device_replaces_the_old_one() {
    let mut bench = Bench::bare();
    let mut phone = Phone::bridge(0x11);
    bench.pair(&mut phone, WireTier::Personal);
    bench.sign_in(&mut phone);
    let old_link = phone.link;
    bench.sign_in(&mut phone);
    assert_ne!(phone.link, old_link);
    assert!(matches!(
        bench.pushes_for(old_link).as_slice(),
        [Push::Close]
    ));
    assert!(bench.engine.devices()[0].online);
    // The old connection closing afterwards does not take the device offline.
    bench.engine.link_closed(bench.now, old_link);
    assert!(bench.engine.devices()[0].online);
    assert!(!bench.heartbeat(&phone).frames.is_empty());
}

#[test]
fn the_session_token_is_written_nowhere() {
    let mut bench = Bench::bare();
    let mut phone = Phone::bridge(0x11);
    bench.pair(&mut phone, WireTier::Personal);
    let welcome = bench.sign_in(&mut phone);
    bench.heartbeat(&phone);
    bench.disconnect(&phone);
    let written = bench.everything_written();
    assert!(!written.contains(&welcome.session_token));
    assert!(
        written.contains(phone.id.as_str()),
        "the search does find what is there"
    );
}

// ---- heartbeats and being online ----

#[test]
fn a_heartbeat_is_acknowledged_and_shows_on_the_device() {
    let mut bench = Bench::bare();
    let mut phone = Phone::bridge(0x11);
    bench.pair(&mut phone, WireTier::Personal);
    bench.sign_in(&mut phone);
    let reply = bench.heartbeat(&phone);
    assert_eq!(kinds(&reply), ["heartbeat.ack"]);
    assert_eq!(one(&reply, Kind::HeartbeatAck).body["renewed"], json!([]));
    let device = &bench.engine.devices()[0];
    assert_eq!(device.battery_pct, Some(71));
    assert_eq!(device.charging, Some(true));
    assert_eq!(device.network.as_deref(), Some("wifi"));

    // A lease the laptop does not know is to be abandoned.
    let lease = Uuid::new_v4();
    let reply = bench.send(
        &phone,
        "heartbeat",
        json!({ "free_slots": 0, "leases": [lease] }),
    );
    assert_eq!(
        one(&reply, Kind::HeartbeatAck).body["abandon"],
        json!([lease])
    );
}

#[test]
fn a_device_is_offline_when_its_connection_closes() {
    let mut bench = Bench::bare();
    let mut phone = Phone::bridge(0x11);
    bench.pair(&mut phone, WireTier::Personal);
    bench.sign_in(&mut phone);
    bench.run(3);
    bench.disconnect(&phone);
    let device = &bench.engine.devices()[0];
    assert!(!device.online);
    assert_eq!(device.last_seen_at, Some(bench.now));
    assert_eq!(
        device.battery_pct, None,
        "what a heartbeat said is not kept past the session"
    );
    assert_eq!(&bench.engine.replay().unwrap(), bench.engine.orchestrator());
}

#[test]
fn a_device_is_offline_after_three_missed_heartbeats_and_its_connection_is_closed() {
    let mut bench = Bench::bare();
    let mut phone = Phone::bridge(0x11);
    bench.pair(&mut phone, WireTier::Personal);
    bench.sign_in(&mut phone);
    bench.run_with(&phone, 20);
    bench.heartbeat(&phone);
    assert!(bench.engine.devices()[0].online);
    bench.pushes_for(phone.link);

    bench.run(29);
    assert!(bench.engine.devices()[0].online);
    bench.run(2);
    assert!(!bench.engine.devices()[0].online);
    assert!(matches!(
        bench.pushes_for(phone.link).as_slice(),
        [Push::Close]
    ));
    let late = bench.heartbeat(&phone);
    assert!(
        late.close && late.frames.is_empty(),
        "the old connection is finished"
    );
}

#[test]
fn a_workers_own_messages_are_not_taken_yet() {
    let mut bench = Bench::bare();
    let mut worker = Phone::worker(0x44);
    bench.pair(&mut worker, WireTier::Worker);
    bench.sign_in(&mut worker);
    let (id, text) = frame(
        "task.claim",
        json!({ "task_id": Uuid::new_v4(), "attempt": 1, "lease_id": Uuid::new_v4() }),
    );
    let reply = bench.send_text(&worker, &text);
    assert_eq!(error_code(&reply), "policy_blocked");
    assert_eq!(one(&reply, Kind::Error).re, Some(id));
    assert!(!reply.close);
    // A message only the laptop sends is a mistake from a phone.
    let reply = bench.send(
        &worker,
        "sync.snapshot",
        json!({ "tasks": [], "approvals": [] }),
    );
    assert_eq!(error_code(&reply), "bad_message");
}

// ---- unpairing ----

#[test]
fn unpairing_on_the_laptop_deletes_the_key_closes_the_session_and_is_audited() {
    let mut bench = Bench::bare();
    let mut phone = Phone::bridge(0x11);
    bench.pair(&mut phone, WireTier::Personal);
    bench.sign_in(&mut phone);
    bench.pushes_for(phone.link);

    bench
        .engine
        .unpair_device(bench.now, &phone.id, Some("The phone was sold."))
        .unwrap();
    let pushes = bench.pushes_for(phone.link);
    assert!(
        matches!(pushes.as_slice(), [Push::Frame(frame), Push::Close] if frame.kind() == Some(Kind::Unpair) && frame.body["reason"] == "The phone was sold."),
        "{pushes:?}"
    );
    let row = bench
        .engine
        .database()
        .device(phone.id.as_str())
        .unwrap()
        .unwrap();
    assert_eq!(row.public_key, None, "the key is deleted");
    assert_eq!(row.tier, "untrusted");
    let listed = bench.engine.devices();
    assert!(listed[0].unpaired && !listed[0].online);
    assert_eq!(listed[0].tier, Tier::Untrusted);

    let audit = bench
        .audit()
        .into_iter()
        .find(|row| row.action == "device.unpair")
        .expect("unpairing is audited");
    assert_eq!(audit.actor, "owner");
    assert_eq!(audit.subject.as_deref(), Some(phone.id.as_str()));
    assert!(audit.detail.contains("The phone was sold."));

    // The next hello is refused, with a signature that used to be good.
    bench.connect(&mut phone);
    let reply = bench.hello(&phone);
    assert_eq!(kinds(&reply), ["error"]);
    assert_eq!(error_code(&reply), "not_paired");
    assert!(reply.close);
    assert_eq!(&bench.engine.replay().unwrap(), bench.engine.orchestrator());

    let again = bench.engine.unpair_device(bench.now, &phone.id, None);
    assert!(matches!(again, Err(CoreError::NoSuchDevice)), "{again:?}");
}

#[test]
fn a_phone_can_unpair_itself() {
    let mut bench = Bench::bare();
    let mut phone = Phone::bridge(0x11);
    bench.pair(&mut phone, WireTier::Personal);
    bench.sign_in(&mut phone);
    let (id, text) = frame("unpair", json!({ "reason": "Reset by the owner." }));
    let reply = bench.send_text(&phone, &text);
    assert_eq!(kinds(&reply), ["ack"]);
    assert_eq!(one(&reply, Kind::Ack).re, Some(id));
    assert!(reply.close);
    let audit = bench
        .audit()
        .into_iter()
        .find(|row| row.action == "device.unpair")
        .unwrap();
    assert_eq!(audit.actor, format!("device:{}", phone.id));
    assert!(bench.engine.devices()[0].unpaired);

    bench.connect(&mut phone);
    assert_eq!(error_code(&bench.hello(&phone)), "not_paired");
}

#[test]
fn an_unpaired_phone_can_be_paired_again_with_a_new_code() {
    let mut bench = Bench::bare();
    let mut phone = Phone::bridge(0x11);
    bench.pair(&mut phone, WireTier::Personal);
    bench.sign_in(&mut phone);
    bench
        .engine
        .unpair_device(bench.now, &phone.id, None)
        .unwrap();
    bench.disconnect(&phone);

    bench.pair(&mut phone, WireTier::Worker);
    let welcome = bench.sign_in(&mut phone);
    assert_eq!(
        welcome.tier,
        WireTier::Worker,
        "the tier is the owner's new choice"
    );
    let devices = bench.engine.devices();
    assert_eq!(devices.len(), 1);
    assert!(!devices[0].unpaired && devices[0].online);
    assert_eq!(&bench.engine.replay().unwrap(), bench.engine.orchestrator());
}

#[test]
fn paired_devices_are_still_paired_after_a_restart_and_start_offline() {
    let mut bench = Bench::bare();
    let mut phone = Phone::bridge(0x11);
    let mut never_seen = Phone::worker(0x44);
    bench.pair(&mut phone, WireTier::Personal);
    bench.pair(&mut never_seen, WireTier::Worker);
    bench.sign_in(&mut phone);
    bench.run_with(&phone, 3);

    bench.restart(5_000);
    let devices = bench.engine.devices();
    assert_eq!(devices.len(), 2);
    assert!(
        devices
            .iter()
            .all(|device| !device.online && !device.unpaired)
    );
    assert_eq!(&bench.engine.replay().unwrap(), bench.engine.orchestrator());

    let welcome = bench.sign_in(&mut phone);
    assert_eq!(welcome.tier, WireTier::Personal);
    bench.sign_in(&mut never_seen);
    assert!(bench.engine.devices().iter().all(|device| device.online));
    assert_eq!(&bench.engine.replay().unwrap(), bench.engine.orchestrator());
}

// ---- found by the review ----

#[test]
fn a_pairing_whose_connection_the_laptop_closes_is_over_and_the_next_one_works() {
    let mut bench = Bench::bare();
    let mut phone = Phone::bridge(0x11);
    bench
        .engine
        .open_pairing(bench.now, WireTier::Personal)
        .unwrap();
    bench.connect(&mut phone);
    bench.send(&phone, "pair.start", start_body(&phone));
    // The phone then sends something a pairing connection may not send. The laptop closes it.
    let reply = bench.send(
        &phone,
        "heartbeat",
        json!({ "free_slots": 0, "leases": [] }),
    );
    assert_eq!(error_code(&reply), "bad_message");
    assert!(reply.close);
    assert!(
        bench.engine.pairing(bench.now).is_none(),
        "a pairing ends with its connection, also when the laptop is the one to close it"
    );
    assert!(
        bench
            .audit_actions()
            .contains(&"pairing.failed".to_string())
    );
    bench.disconnect(&phone);

    // Nothing is left behind: the same phone pairs with a new code.
    let done = bench.pair(&mut phone, WireTier::Personal);
    assert_eq!(done.device_id, phone.id);
}

#[test]
fn a_second_start_the_holder_cannot_use_ends_its_pairing_cleanly() {
    let mut bench = Bench::bare();
    let mut phone = Phone::bridge(0x11);
    bench
        .engine
        .open_pairing(bench.now, WireTier::Personal)
        .unwrap();
    bench.connect(&mut phone);
    bench.send(&phone, "pair.start", start_body(&phone));
    let mut wrong = start_body(&phone);
    wrong["manifest"]["device_id"] = json!("ab".repeat(16));
    let reply = bench.send(&phone, "pair.start", wrong);
    assert!(reply.close);
    assert!(bench.engine.pairing(bench.now).is_none());
    // The owner can open pairing again at once.
    bench
        .engine
        .open_pairing(bench.now, WireTier::Personal)
        .unwrap();
}

#[test]
fn pairing_a_phone_again_closes_its_old_session_and_the_new_choice_holds() {
    let mut bench = Bench::bare();
    let mut phone = Phone::bridge(0x11);
    bench.pair(&mut phone, WireTier::Personal);
    bench.sign_in(&mut phone);
    let old_link = phone.link;
    bench.pushes_for(old_link);

    // The owner pairs the same phone again, this time as a worker, without unpairing first.
    bench.pair(&mut phone, WireTier::Worker);
    assert!(
        bench
            .pushes_for(old_link)
            .iter()
            .any(|push| matches!(push, Push::Close)),
        "the session under the old choice is closed"
    );
    let listed = bench.engine.devices();
    assert_eq!(listed.len(), 1);
    assert_eq!(listed[0].tier, Tier::Worker);
    assert!(!listed[0].online);
    assert_eq!(&bench.engine.replay().unwrap(), bench.engine.orchestrator());

    bench.restart(5_000);
    assert_eq!(
        &bench.engine.replay().unwrap(),
        bench.engine.orchestrator(),
        "what is restored is what the stored events give"
    );
    let welcome = bench.sign_in(&mut phone);
    assert_eq!(welcome.tier, WireTier::Worker);
    assert_eq!(&bench.engine.replay().unwrap(), bench.engine.orchestrator());
}

#[test]
fn a_flood_of_bad_proofs_writes_one_audit_row_a_minute() {
    let mut bench = Bench::bare();
    let mut phone = Phone::bridge(0x11);
    bench.pair(&mut phone, WireTier::Personal);
    let mut thief = Phone::bridge(0x22);
    thief.id = phone.id.clone();
    let refused = |bench: &Bench| {
        bench
            .audit()
            .into_iter()
            .filter(|row| row.action == "session.refused")
            .count()
    };
    let mut attempt = |bench: &mut Bench| {
        bench.connect(&mut phone);
        let challenge: Challenge = one(&bench.hello(&phone), Kind::Challenge)
            .body_as()
            .unwrap();
        let reply = bench.send(
            &phone,
            "proof",
            json!({ "signature": thief.proof_for(&challenge), "manifest": phone.manifest() }),
        );
        assert_eq!(error_code(&reply), "not_paired");
        bench.disconnect(&phone);
    };
    for _ in 0..5 {
        attempt(&mut bench);
        bench.now += 1_000;
    }
    assert_eq!(
        refused(&bench),
        1,
        "one row says it; the rest would only fill the log"
    );
    bench.now += 60_000;
    attempt(&mut bench);
    assert_eq!(refused(&bench), 2);
}

#[test]
fn message_ids_older_than_a_week_are_forgotten_while_the_app_runs() {
    let mut bench = Bench::new();
    let mut phone = Phone::bridge(0x11);
    bench.pair(&mut phone, WireTier::Personal);
    bench.sign_in(&mut phone);
    let (id, text) = frame(
        "task.submit",
        common::submission("n30-1", "say hello fake:run=1s"),
    );
    bench.send_text(&phone, &text);
    let seen = |bench: &Bench| {
        bench
            .engine
            .database()
            .message_seen(phone.id.as_str(), &id.to_string())
            .unwrap()
    };
    assert!(seen(&bench));
    // Six days on, it is still remembered.
    bench.now += 6 * 24 * 3_600_000;
    bench.engine.tick(bench.now).unwrap();
    bench.now += 3_600_000;
    bench.engine.tick(bench.now).unwrap();
    assert!(seen(&bench));
    // After a week it is not, without a restart in between.
    bench.now += 2 * 24 * 3_600_000;
    bench.engine.tick(bench.now).unwrap();
    bench.now += 3_600_000;
    bench.engine.tick(bench.now).unwrap();
    assert!(!seen(&bench));
}
