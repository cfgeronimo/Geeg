//! A laptop for the bridge's end-to-end test (`docs/TEST_PLAN.md`, section 5, Gate 3, "End to
//! end, automated"). It starts the real core with the fake device and the real listener on the
//! loopback address, in a throwaway data folder, and then does what its standard input asks,
//! one JSON object per line, as the owner would on the laptop's screen. It is not part of the
//! app.
//!
//!   geeg-listener-probe <data folder>
//!
//! It first prints `{"ready":true,"port":…,"fingerprint":"…"}`. Then, for each line:
//!
//! | Line | Answer |
//! |---|---|
//! | `{"cmd":"pair","tier":"personal"}` | `{"code":"…"}` |
//! | `{"cmd":"pairing"}` | `{"pairing":…}`: the open pairing, or null |
//! | `{"cmd":"confirm"}`, `{"cmd":"cancel"}` | `{"ok":true}` |
//! | `{"cmd":"devices"}`, `{"cmd":"tasks"}`, `{"cmd":"approvals"}` | the list |
//! | `{"cmd":"answer","id":"…","decision":"approve"}` | `{"approval":…}` |
//! | `{"cmd":"unpair","id":"…"}` | `{"ok":true}` |
//! | `{"cmd":"quit"}` | nothing: the probe ends |
//!
//! Anything that fails is answered with `{"error":"…"}`.

use std::io::{BufRead, Write};
use std::path::PathBuf;
use std::sync::Arc;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use geeg_core::{Engine, Options, Paths, Runtime};
use geeg_protocol::messages::{ApprovalDecision, ApprovalScope, WireTier};
use geeg_protocol::types::DeviceId;
use geeg_secrets::InMemoryProtector;
use geeg_transport::{Bind, Identity, Listener};
use serde_json::{Value, json};

fn now() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|since| since.as_millis() as i64)
        .unwrap_or(0)
}

/// Does what one line asks.
fn answer(core: &Runtime, ask: &Value) -> Result<Value, String> {
    let text = |name: &str| {
        ask.get(name)
            .and_then(Value::as_str)
            .ok_or_else(|| format!("the line has no \"{name}\""))
    };
    let failed = |error: geeg_core::CoreError| error.to_string();
    match text("cmd")? {
        "pair" => {
            let tier = match text("tier")? {
                "personal" => WireTier::Personal,
                "worker" => WireTier::Worker,
                other => return Err(format!("\"{other}\" is not a tier")),
            };
            let opened = core
                .call(|engine, now| engine.open_pairing(now, tier))
                .map_err(failed)?;
            Ok(json!({ "code": opened.code }))
        }
        "pairing" => Ok(json!({ "pairing": core.call(|engine, now| engine.pairing(now)) })),
        "confirm" => core
            .call(|engine, now| engine.confirm_pairing(now))
            .map(|_| json!({ "ok": true }))
            .map_err(failed),
        "cancel" => core
            .call(|engine, now| engine.cancel_pairing(now))
            .map(|()| json!({ "ok": true }))
            .map_err(failed),
        "devices" => Ok(json!({ "devices": core.call(|engine, _| engine.devices()) })),
        "tasks" => Ok(json!({ "tasks": core.call(|engine, _| engine.tasks()) })),
        "approvals" => core
            .call(|engine, _| engine.approvals(100))
            .map(|approvals| json!({ "approvals": approvals }))
            .map_err(failed),
        "answer" => {
            let id: uuid::Uuid = text("id")?.parse().map_err(|_| "that is not an id")?;
            let decision = match text("decision")? {
                "approve" => ApprovalDecision::Approve,
                "deny" => ApprovalDecision::Deny,
                other => return Err(format!("\"{other}\" is not a decision")),
            };
            core.call(|engine, now| engine.answer_approval(now, id, decision, ApprovalScope::Once))
                .map(|approval| json!({ "approval": approval }))
                .map_err(failed)
        }
        "unpair" => {
            let id = DeviceId::parse(text("id")?).ok_or("that is not a device id")?;
            core.call(|engine, now| engine.unpair_device(now, &id, Some("Unpaired by the test.")))
                .map(|()| json!({ "ok": true }))
                .map_err(failed)
        }
        other => Err(format!("\"{other}\" is not a command")),
    }
}

fn main() {
    let dir = PathBuf::from(
        std::env::args()
            .nth(1)
            .expect("usage: geeg-listener-probe <data folder>"),
    );
    // The folder is thrown away with the test, so nothing needs the real DPAPI.
    let protector = InMemoryProtector::new();
    let options = Options {
        fake_device: true,
        ..Options::default()
    };
    let engine =
        Engine::open(&Paths::in_dir(&dir), &protector, options, now()).expect("the engine opens");
    let core = Arc::new(Runtime::new(engine, now));
    core.start_ticker(Duration::from_millis(100));
    let identity = Identity::load_or_create(&dir, &protector).expect("the certificate is made");
    let listener =
        Listener::start(core.clone(), &identity, Bind::Loopback(0)).expect("the listener starts");

    let mut out = std::io::stdout().lock();
    let mut say = |value: Value| {
        writeln!(out, "{value}").expect("standard output is open");
        out.flush().expect("standard output is open");
    };
    let fingerprint: String = listener
        .fingerprint()
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect();
    say(json!({ "ready": true, "port": listener.local_addr().port(), "fingerprint": fingerprint }));

    for line in std::io::stdin().lock().lines() {
        let Ok(line) = line else { break };
        if line.trim().is_empty() {
            continue;
        }
        let Ok(ask) = serde_json::from_str::<Value>(&line) else {
            say(json!({ "error": "the line is not JSON" }));
            continue;
        };
        if ask.get("cmd").and_then(Value::as_str) == Some("quit") {
            break;
        }
        match answer(&core, &ask) {
            Ok(value) => say(value),
            Err(error) => say(json!({ "error": error })),
        }
    }
    listener.stop();
    core.shutdown();
}
