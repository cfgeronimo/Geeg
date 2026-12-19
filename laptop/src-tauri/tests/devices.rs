//! The commands for phones: the listener's status, pairing, the device list, unpairing and
//! answering an approval. They are plain functions, so no window is needed.

use std::fs;
use std::path::PathBuf;
use std::sync::atomic::{AtomicI64, AtomicU32, Ordering};
use std::sync::{Arc, Mutex};

use geeg_core::{Engine, NewTask, Options, Paths, Push, Runtime};
use geeg_harness::commands::{self, AppState, ListenerSettings, UiError, bind_for};
use geeg_protocol::messages::{ApprovalDecision, Frame, Kind, PairReady, WireTier};
use geeg_protocol::pairing;
use geeg_protocol::types::State;
use geeg_secrets::{Dpapi, InMemoryProtector};
use geeg_transport::Bind;
use serde_json::{Value, json};

const T0: i64 = 1_800_000_000_000;

/// The P-256 test key of RFC 6979, as in the protocol's examples, and the id that belongs to it.
const PUBLIC_KEY: &str = "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEYP7UuiVanTHJYet0xjVtaMBJuJI7Yfps5mliLmDyn7Z5A/4QCLi8maQa6elWKLxk8vGyDC1+n1F3o8KU1EYimQ==";
const DEVICE_ID: &str = "5a7a78cca4a0f420d9bc62bb669c3c27";

fn temp_dir() -> PathBuf {
    static NEXT: AtomicU32 = AtomicU32::new(0);
    let dir = std::env::temp_dir().join(format!(
        "geeg-device-commands-{}-{}",
        std::process::id(),
        NEXT.fetch_add(1, Ordering::SeqCst)
    ));
    // A folder left by an earlier run that had the same process id must not be reused.
    let _ = fs::remove_dir_all(&dir);
    fs::create_dir_all(&dir).unwrap();
    dir
}

/// An app whose clock the test sets by hand, and the folder its data is in.
fn app() -> (AppState, Arc<AtomicI64>, PathBuf) {
    let dir = temp_dir();
    let engine = Engine::open(
        &Paths::in_dir(&dir),
        &Dpapi,
        Options {
            fake_device: true,
            ..Options::default()
        },
        T0,
    )
    .unwrap();
    let clock = Arc::new(AtomicI64::new(T0));
    let read = clock.clone();
    let runtime = Runtime::new(engine, move || read.load(Ordering::SeqCst));
    (AppState::started(runtime, true), clock, dir)
}

fn pass(runtime: &Runtime, clock: &AtomicI64, seconds: i64) {
    for _ in 0..seconds {
        clock.fetch_add(1_000, Ordering::SeqCst);
        runtime.tick().unwrap();
    }
}

fn code<T: std::fmt::Debug>(result: Result<T, UiError>) -> String {
    result.expect_err("the command should fail").code
}

fn loopback() -> ListenerSettings {
    ListenerSettings {
        port: 0,
        loopback_only: true,
    }
}

/// Pairs the test device frame by frame, as a phone would over the listener.
fn pair_test_device(state: &AppState) {
    let runtime = state.runtime().unwrap();
    runtime.call(|engine, _| engine.set_fingerprint([0x5a; 32]));
    let opened = commands::pairing_open(state, WireTier::Personal).unwrap();
    let pushed: Arc<Mutex<Vec<Push>>> = Arc::new(Mutex::new(Vec::new()));
    let sink = pushed.clone();
    let link = runtime.link_open(Box::new(move |push| {
        sink.lock().unwrap().push(push);
        true
    }));
    let frame = |kind: &str, body: Value| {
        json!({ "v": 1, "type": kind, "msg_id": uuid::Uuid::new_v4().to_string(), "body": body })
            .to_string()
    };
    let manifest = json!({
        "device_id": DEVICE_ID, "display_name": "N30", "model": "CPH2513", "android_version": "14",
        "sdk_int": 34, "program": "bridge", "app_version": "0.1.0", "key_storage": "keystore",
        "capabilities": { "shell": false },
        "limits": { "concurrent_tasks": 0, "max_artifact_bytes": 0 }
    });
    let reply = runtime.link_frame(
        link,
        &frame(
            "pair.start",
            json!({ "public_key": PUBLIC_KEY, "manifest": manifest }),
        ),
    );
    let ready: &Frame = &reply.frames[0];
    assert_eq!(ready.kind(), Some(Kind::PairReady));
    let ready: PairReady = ready.body_as().unwrap();

    let compare = commands::pairing_status(runtime).unwrap();
    let public_key = geeg_protocol::messages::decode_base64(PUBLIC_KEY).unwrap();
    assert_eq!(
        compare.check_string,
        Some(pairing::check_string(
            &[0x5a; 32],
            &public_key,
            &opened.code
        ))
    );
    commands::pairing_confirm(runtime).unwrap();
    let hash = pairing::keyed_hash(
        &[0x5a; 32],
        &public_key,
        &opened.code,
        &ready.pairing_id.to_string(),
    );
    let hash: String = hash.iter().map(|byte| format!("{byte:02x}")).collect();
    let done = runtime.link_frame(
        link,
        &frame(
            "pair.confirm",
            json!({ "pairing_id": ready.pairing_id, "keyed_hash": hash }),
        ),
    );
    assert_eq!(done.frames[0].kind(), Some(Kind::PairDone));
    runtime.link_closed(link);
}

// ---- pairing ----

#[test]
fn opening_a_pairing_gives_the_screen_a_code_to_show() {
    let (state, _, _) = app();
    let runtime = state.runtime().unwrap();
    assert!(commands::device_list(runtime).is_empty());
    assert_eq!(commands::pairing_status(runtime), None);

    let opened = commands::pairing_open(&state, WireTier::Personal).unwrap();
    let shown = serde_json::to_value(&opened).unwrap();
    assert_eq!(shown["code"].as_str().unwrap().len(), 8);
    assert_eq!(shown["stage"], "waiting");
    assert_eq!(shown["tier"], "personal");
    assert_eq!(shown["expires_at"], T0 + 300_000);
    assert!(shown["check_string"].is_null());
    assert_eq!(commands::pairing_status(runtime), Some(opened));

    assert_eq!(
        code(commands::pairing_open(&state, WireTier::Worker)),
        "bad_request"
    );
    assert_eq!(code(commands::pairing_confirm(runtime)), "bad_request");
    commands::pairing_cancel(runtime).unwrap();
    assert_eq!(commands::pairing_status(runtime), None);
    assert_eq!(code(commands::pairing_cancel(runtime)), "bad_request");
}

#[test]
fn a_paired_device_is_listed_and_can_be_unpaired() {
    let (state, _, _) = app();
    let runtime = state.runtime().unwrap();
    pair_test_device(&state);

    let listed = serde_json::to_value(commands::device_list(runtime)).unwrap();
    assert_eq!(listed.as_array().unwrap().len(), 1);
    let device = &listed[0];
    assert_eq!(device["id"], DEVICE_ID);
    assert_eq!(device["name"], "N30");
    assert_eq!(device["tier"], "personal");
    assert_eq!(device["program"], "bridge");
    assert_eq!(device["model"], "CPH2513");
    assert_eq!(device["key_storage"], "keystore");
    assert_eq!(device["online"], false);
    assert_eq!(device["unpaired"], false);
    assert_eq!(device["paired_at"], T0);
    assert!(device["battery_pct"].is_null());

    assert_eq!(
        code(commands::device_unpair(runtime, "N30", None)),
        "bad_request",
        "a name is not an id"
    );
    assert_eq!(
        code(commands::device_unpair(runtime, &"ab".repeat(16), None)),
        "not_found"
    );
    let after = commands::device_unpair(runtime, DEVICE_ID, Some("Sold.".to_string())).unwrap();
    assert_eq!(after.len(), 1);
    assert!(after[0].unpaired);
    assert_eq!(
        code(commands::device_unpair(runtime, DEVICE_ID, None)),
        "not_found",
        "it is already unpaired"
    );
}

// ---- the listener ----

#[test]
fn before_the_listener_is_started_its_status_says_so() {
    let (state, _, _) = app();
    let status = commands::listener_status(&state);
    assert!(!status.running && !status.on_network);
    assert!(status.problem.is_some());
    assert!(status.addresses.is_empty());
    assert_eq!(status.fingerprint, None);
}

#[test]
fn the_listener_starts_on_the_loopback_address_and_says_where_it_is() {
    let (state, _, dir) = app();
    state.start_listener(&dir, &InMemoryProtector::new(), loopback());
    let status = commands::listener_status(&state);
    assert!(status.running, "{:?}", status.problem);
    assert!(!status.on_network);
    assert!(status.held, "the test holds it on the loopback address");
    assert_eq!(status.addresses, ["127.0.0.1"]);
    assert_ne!(status.port, 0, "the port it really got");
    assert_eq!(status.problem, None);
    let fingerprint = status.fingerprint.clone().unwrap();
    assert_eq!(fingerprint.len(), 64);
    assert!(fingerprint.chars().all(|c| c.is_ascii_hexdigit()));

    let json = serde_json::to_value(&status).unwrap();
    assert_eq!(json["running"], true);
    assert_eq!(json["on_network"], false);
    assert!(dir.join("geeg-harness.cert").exists());
}

#[test]
fn a_listener_that_is_held_on_the_loopback_address_stays_there_when_pairing_opens() {
    let (state, _, dir) = app();
    state.start_listener(&dir, &InMemoryProtector::new(), loopback());
    let before = commands::listener_status(&state);
    commands::pairing_open(&state, WireTier::Personal).unwrap();
    assert!(
        state
            .runtime()
            .unwrap()
            .call(|engine, _| engine.listener_exposed())
    );
    let after = commands::listener_status(&state);
    assert!(after.running && !after.on_network);
    assert_eq!(after.port, before.port, "it was not started again");
    assert_eq!(after.fingerprint, before.fingerprint);
}

#[test]
fn the_listener_goes_to_the_network_only_after_the_owner_opened_pairing() {
    let network = ListenerSettings {
        port: 47611,
        loopback_only: false,
    };
    assert_eq!(bind_for(false, &network), Bind::Loopback(47611));
    assert_eq!(bind_for(true, &network), Bind::Network(47611));
    let held = ListenerSettings {
        port: 5000,
        loopback_only: true,
    };
    assert_eq!(bind_for(true, &held), Bind::Loopback(5000));
    assert_eq!(bind_for(false, &held), Bind::Loopback(5000));
}

#[test]
fn a_port_in_use_is_reported_and_the_rest_of_the_app_goes_on() {
    let (state, _, dir) = app();
    let taken = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
    let port = taken.local_addr().unwrap().port();
    state.start_listener(
        &dir,
        &InMemoryProtector::new(),
        ListenerSettings {
            port,
            loopback_only: true,
        },
    );
    let status = commands::listener_status(&state);
    assert!(!status.running);
    let problem = status.problem.expect("the clash is reported");
    assert!(problem.contains(&port.to_string()), "{problem}");
    assert_eq!(status.port, port, "no other port was picked");
    // Tasks still work.
    let runtime = state.runtime().unwrap();
    assert!(commands::task_list(runtime).unwrap().is_empty());
    // Pairing can be opened; the screen shows the problem beside it.
    commands::pairing_open(&state, WireTier::Personal).unwrap();
    assert!(!commands::listener_status(&state).running);
}

// ---- approvals ----

#[test]
fn the_owner_answers_an_approval_on_the_laptop_and_the_first_answer_stands() {
    let (state, clock, _) = app();
    let runtime = state.runtime().unwrap();
    let created = commands::task_create(
        runtime,
        NewTask {
            goal: "needs a yes fake:approve fake:run=2s".to_string(),
            idempotency_key: "approve-1".to_string(),
            ..NewTask::default()
        },
    )
    .unwrap();
    pass(runtime, &clock, 3);
    let task = commands::task_get(runtime, &created.task.id.to_string()).unwrap();
    assert_eq!(task.state, State::NeedsApproval);

    let waiting = commands::approval_list(runtime);
    assert_eq!(waiting.len(), 1);
    let shown = serde_json::to_value(&waiting[0]).unwrap();
    assert_eq!(shown["task_id"], created.task.id.to_string());
    assert_eq!(shown["state"], "pending");
    assert_eq!(shown["tool"], "shell");
    assert_eq!(shown["tool_class"], "side_effect");
    assert!(shown["arguments"]["command"].is_string());
    assert!(shown["warnings"].is_array());
    let id = shown["id"].as_str().unwrap().to_string();

    assert_eq!(
        code(commands::approval_answer(
            runtime,
            "nope",
            ApprovalDecision::Approve,
            None
        )),
        "bad_request"
    );
    assert_eq!(
        code(commands::approval_answer(
            runtime,
            &uuid::Uuid::new_v4().to_string(),
            ApprovalDecision::Approve,
            None
        )),
        "not_found"
    );

    let answered =
        commands::approval_answer(runtime, &id, ApprovalDecision::Approve, None).unwrap();
    let answered = serde_json::to_value(&answered).unwrap();
    assert_eq!(answered["state"], "approved");
    assert_eq!(answered["scope"], "once");
    assert_eq!(answered["answered_by"], "laptop");
    assert!(commands::approval_list(runtime).is_empty());

    let late = commands::approval_answer(runtime, &id, ApprovalDecision::Deny, None).unwrap();
    assert_eq!(serde_json::to_value(&late).unwrap()["state"], "approved");
    pass(runtime, &clock, 5);
    let task = commands::task_get(runtime, &created.task.id.to_string()).unwrap();
    assert_eq!(task.state, State::Succeeded);
}

#[test]
fn a_task_view_says_where_the_task_came_from() {
    let (state, _, _) = app();
    let runtime = state.runtime().unwrap();
    let created = commands::task_create(
        runtime,
        NewTask {
            goal: "typed here".to_string(),
            idempotency_key: "origin-1".to_string(),
            ..NewTask::default()
        },
    )
    .unwrap();
    let json = serde_json::to_value(&created.task).unwrap();
    assert_eq!(json["origin"], "laptop");
    assert!(json["origin_device_id"].is_null());
}

#[test]
fn the_listener_can_be_started_again_from_inside_the_apps_own_async_runtime() {
    // The commands of the app run on its async runtime. The listener has threads of its own,
    // and stopping them there must not bring the command down: this is what happens the first
    // time the owner opens pairing, when the listener moves to the network.
    let (state, _, dir) = app();
    state.start_listener(&dir, &InMemoryProtector::new(), loopback());
    let before = commands::listener_status(&state);
    assert!(before.running);

    let runtime = tokio::runtime::Builder::new_multi_thread()
        .worker_threads(1)
        .enable_all()
        .build()
        .unwrap();
    let state = Arc::new(state);
    let inside = state.clone();
    runtime
        .block_on(runtime.spawn(async move { inside.restart_listener() }))
        .expect("the restart did not panic");

    let after = commands::listener_status(&state);
    assert!(after.running, "{:?}", after.problem);
    assert_eq!(
        after.fingerprint, before.fingerprint,
        "the same certificate"
    );
    assert_ne!(
        after.port, before.port,
        "a new listener, on a new free port"
    );
}
