//! Shared by the Gate 3 tests: an engine on a virtual clock, and a phone that speaks the
//! protocol to it frame by frame. No socket is opened: the transport only carries these frames.
#![allow(dead_code)]

use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU32, Ordering};

use geeg_core::{Engine, LinkId, Options, Outgoing, Paths, Push, Reply, TaskView};
use geeg_device_registry::proof_message;
use geeg_protocol::messages::{
    Challenge, Frame, Kind, PairDone, PairReady, Welcome, WireTier, decode_base64, encode_base64,
};
use geeg_protocol::pairing;
use geeg_protocol::types::{DeviceId, Millis, State, TaskId};
use geeg_secrets::Dpapi;
use geeg_storage::AuditRow;
use p256::ecdsa::signature::Signer;
use p256::ecdsa::{Signature, SigningKey};
use p256::pkcs8::EncodePublicKey;
use serde_json::{Value, json};
use uuid::Uuid;

pub const T0: Millis = 1_800_000_000_000;

/// The fingerprint of the certificate the test laptop shows.
pub const FINGERPRINT: [u8; 32] = [0x5a; 32];

pub fn temp_dir() -> PathBuf {
    static NEXT: AtomicU32 = AtomicU32::new(0);
    let dir = std::env::temp_dir().join(format!(
        "geeg-core-g3-{}-{}",
        std::process::id(),
        NEXT.fetch_add(1, Ordering::SeqCst)
    ));
    // A folder left by an earlier run that had the same process id must not be reused.
    let _ = fs::remove_dir_all(&dir);
    fs::create_dir_all(&dir).unwrap();
    dir
}

pub fn open(dir: &Path, now: Millis, fake_device: bool) -> Engine {
    let mut engine = Engine::open(
        &Paths::in_dir(dir),
        &Dpapi,
        Options {
            fake_device,
            ..Options::default()
        },
        now,
    )
    .unwrap();
    engine.set_fingerprint(FINGERPRINT);
    engine
}

pub fn to_hex(bytes: &[u8]) -> String {
    bytes.iter().map(|byte| format!("{byte:02x}")).collect()
}

/// A phone: a key, and the connection it is on.
pub struct Phone {
    pub key: SigningKey,
    pub public_key: Vec<u8>,
    pub id: DeviceId,
    pub name: String,
    pub program: &'static str,
    pub link: LinkId,
    /// The token of the last `welcome`.
    pub token: Option<String>,
    /// The highest outbox number this phone has been sent on its connection.
    pub outbox_seen: i64,
}

impl Phone {
    /// A bridge, as the N30 runs it. The same seed gives the same key.
    pub fn bridge(seed: u8) -> Phone {
        Phone::new(seed, "N30", "bridge")
    }

    pub fn worker(seed: u8) -> Phone {
        Phone::new(seed, "P3", "worker")
    }

    fn new(seed: u8, name: &str, program: &'static str) -> Phone {
        let key = SigningKey::from_slice(&[seed; 32]).unwrap();
        let public_key = key
            .verifying_key()
            .to_public_key_der()
            .unwrap()
            .as_bytes()
            .to_vec();
        let id = DeviceId::from_public_key(&public_key);
        Phone {
            key,
            public_key,
            id,
            name: name.to_string(),
            program,
            link: 0,
            token: None,
            outbox_seen: 0,
        }
    }

    pub fn manifest(&self) -> Value {
        json!({
            "device_id": self.id.as_str(),
            "display_name": self.name,
            "model": "CPH2513",
            "android_version": "14",
            "sdk_int": 34,
            "program": self.program,
            "app_version": "0.1.0",
            "key_storage": "keystore",
            "capabilities": {
                "shell": self.program == "worker",
                "display": { "present": true },
                "network": ["wifi"]
            },
            "limits": {
                "concurrent_tasks": if self.program == "worker" { 2 } else { 0 },
                "max_artifact_bytes": 1_000_000
            }
        })
    }

    /// What the phone shows for the owner to compare, given the code the owner typed.
    pub fn check_string(&self, code: &str) -> String {
        pairing::check_string(&FINGERPRINT, &self.public_key, code)
    }

    pub fn keyed_hash(&self, code: &str, pairing_id: Uuid) -> String {
        to_hex(&pairing::keyed_hash(
            &FINGERPRINT,
            &self.public_key,
            code,
            &pairing_id.to_string(),
        ))
    }

    pub fn sign(&self, message: &[u8]) -> String {
        let signature: Signature = self.key.sign(message);
        encode_base64(signature.to_der().as_bytes())
    }

    /// The signature a `proof` carries for this challenge.
    pub fn proof_for(&self, challenge: &Challenge) -> String {
        let nonce: [u8; 32] = decode_base64(&challenge.nonce).unwrap().try_into().unwrap();
        self.sign(&proof_message(
            &nonce,
            &FINGERPRINT,
            &self.id,
            challenge.version,
        ))
    }
}

/// One frame as text, with a fresh id.
pub fn frame(kind: &str, body: Value) -> (Uuid, String) {
    let id = Uuid::new_v4();
    (id, frame_with_id(id, kind, body))
}

pub fn frame_with_id(id: Uuid, kind: &str, body: Value) -> String {
    json!({ "v": 1, "type": kind, "msg_id": id.to_string(), "body": body }).to_string()
}

pub fn frame_re(kind: &str, re: Uuid, body: Value) -> String {
    json!({ "v": 1, "type": kind, "msg_id": Uuid::new_v4().to_string(), "re": re.to_string(), "body": body })
        .to_string()
}

/// The first frame of a kind in a reply.
pub fn one(reply: &Reply, kind: Kind) -> &Frame {
    reply
        .frames
        .iter()
        .find(|frame| frame.kind() == Some(kind))
        .unwrap_or_else(|| panic!("no {kind} in {:?}", kinds(reply)))
}

pub fn kinds(reply: &Reply) -> Vec<String> {
    reply
        .frames
        .iter()
        .map(|frame| frame.kind.clone())
        .collect()
}

/// The code of the error frame in a reply.
pub fn error_code(reply: &Reply) -> String {
    one(reply, Kind::Error).body["code"]
        .as_str()
        .unwrap()
        .to_string()
}

/// An engine, the clock the test moves, and everything pushed to connections so far.
pub struct Bench {
    pub dir: PathBuf,
    pub engine: Engine,
    pub now: Millis,
    pub pushed: Vec<Outgoing>,
    fake_device: bool,
}

impl Bench {
    /// With the built-in fake device, which runs the tasks.
    pub fn new() -> Bench {
        Bench::with(true)
    }

    /// With no device at all, as a release build starts.
    pub fn bare() -> Bench {
        Bench::with(false)
    }

    fn with(fake_device: bool) -> Bench {
        let dir = temp_dir();
        let engine = open(&dir, T0, fake_device);
        Bench {
            dir,
            engine,
            now: T0,
            pushed: Vec::new(),
            fake_device,
        }
    }

    /// Moves what the engine pushed since the last call into `pushed`.
    pub fn collect(&mut self) {
        self.pushed.extend(self.engine.take_outgoing());
    }

    /// Takes the pushes made for one connection so far.
    pub fn pushes_for(&mut self, link: LinkId) -> Vec<Push> {
        self.collect();
        let (mine, rest): (Vec<Outgoing>, Vec<Outgoing>) = std::mem::take(&mut self.pushed)
            .into_iter()
            .partition(|out| out.link == link);
        self.pushed = rest;
        mine.into_iter().map(|out| out.push).collect()
    }

    pub fn run(&mut self, seconds: u32) {
        for _ in 0..seconds {
            self.now += 1_000;
            self.engine.tick(self.now).unwrap();
        }
    }

    pub fn connect(&mut self, phone: &mut Phone) {
        phone.link = self.engine.link_open(self.now);
        phone.outbox_seen = 0;
        phone.token = None;
    }

    pub fn disconnect(&mut self, phone: &Phone) {
        self.engine.link_closed(self.now, phone.link);
    }

    pub fn send(&mut self, phone: &Phone, kind: &str, body: Value) -> Reply {
        let (_, text) = frame(kind, body);
        self.engine.link_frame(self.now, phone.link, &text)
    }

    pub fn send_text(&mut self, phone: &Phone, text: &str) -> Reply {
        self.engine.link_frame(self.now, phone.link, text)
    }

    /// Pairs a phone from start to finish, as the owner would: open, compare, confirm on both.
    pub fn pair(&mut self, phone: &mut Phone, tier: WireTier) -> PairDone {
        let view = self.engine.open_pairing(self.now, tier).unwrap();
        let code = view.code.clone();
        self.connect(phone);
        let ready = self.send(
            phone,
            "pair.start",
            json!({ "public_key": encode_base64(&phone.public_key), "manifest": phone.manifest() }),
        );
        let ready: PairReady = one(&ready, Kind::PairReady).body_as().unwrap();
        let shown = self.engine.pairing(self.now).unwrap();
        assert_eq!(
            shown.check_string.as_deref(),
            Some(phone.check_string(&code).as_str()),
            "both screens show the same six digits"
        );
        self.engine.confirm_pairing(self.now).unwrap();
        let confirmed = self.pushes_for(phone.link);
        assert!(
            confirmed.iter().any(|push| matches!(push, Push::Frame(frame) if frame.kind() == Some(Kind::PairLaptopConfirmed))),
            "the phone is told that the owner confirmed on the laptop"
        );
        let done = self.send(
            phone,
            "pair.confirm",
            json!({ "pairing_id": ready.pairing_id, "keyed_hash": phone.keyed_hash(&code, ready.pairing_id) }),
        );
        assert!(done.close, "the pairing connection ends with pair.done");
        let done: PairDone = one(&done, Kind::PairDone).body_as().unwrap();
        self.disconnect(phone);
        done
    }

    /// Opens a session: hello, challenge, proof, welcome.
    pub fn sign_in(&mut self, phone: &mut Phone) -> Welcome {
        self.connect(phone);
        let challenge = self.hello(phone);
        let challenge: Challenge = one(&challenge, Kind::Challenge).body_as().unwrap();
        let signature = phone.proof_for(&challenge);
        let reply = self.send(
            phone,
            "proof",
            json!({ "signature": signature, "manifest": phone.manifest() }),
        );
        assert!(!reply.close, "{:?}", kinds(&reply));
        let welcome: Welcome = one(&reply, Kind::Welcome).body_as().unwrap();
        phone.token = Some(welcome.session_token.clone());
        welcome
    }

    pub fn hello(&mut self, phone: &Phone) -> Reply {
        self.send(
            phone,
            "hello",
            json!({ "device_id": phone.id.as_str(), "versions": [1], "program": phone.program, "program_version": "0.1.0" }),
        )
    }

    pub fn heartbeat(&mut self, phone: &Phone) -> Reply {
        self.send(
            phone,
            "heartbeat",
            json!({ "free_slots": 0, "leases": [], "battery_pct": 71, "charging": true, "network": "wifi" }),
        )
    }

    /// Lets seconds pass while the phone keeps its session alive with heartbeats.
    pub fn run_with(&mut self, phone: &Phone, seconds: u32) {
        for second in 0..seconds {
            if second % 5 == 0 {
                self.heartbeat(phone);
            }
            self.run(1);
        }
    }

    /// Sends a task from the phone and returns the laptop's reply.
    pub fn submit(&mut self, phone: &Phone, key: &str, goal: &str) -> Reply {
        self.send(phone, "task.submit", submission(key, goal))
    }

    /// What waits in the outbox for the phone's connection that it has not been sent yet. The
    /// phone does not acknowledge anything here.
    pub fn deliver(&mut self, phone: &mut Phone) -> Vec<Frame> {
        let waiting = self
            .engine
            .link_outbox(self.now, phone.link, phone.outbox_seen);
        if let Some((seq, _)) = waiting.last() {
            phone.outbox_seen = *seq;
        }
        waiting.into_iter().map(|(_, frame)| frame).collect()
    }

    /// Delivers, and acknowledges every frame as the bridge does.
    pub fn deliver_and_ack(&mut self, phone: &mut Phone) -> Vec<Frame> {
        let frames = self.deliver(phone);
        for frame in &frames {
            let text = frame_re("ack", frame.msg_id, json!({}));
            let reply = self.engine.link_frame(self.now, phone.link, &text);
            assert!(reply.frames.is_empty(), "an ack is not answered");
        }
        frames
    }

    pub fn task(&self, id: TaskId) -> TaskView {
        self.engine
            .task(id)
            .unwrap_or_else(|| panic!("no task {id}"))
    }

    pub fn state(&self, id: TaskId) -> State {
        self.task(id).state
    }

    pub fn audit(&self) -> Vec<AuditRow> {
        self.engine.database().audit_after(0, 100_000).unwrap()
    }

    pub fn audit_actions(&self) -> Vec<String> {
        self.audit().into_iter().map(|row| row.action).collect()
    }

    /// Stops the engine without any goodbye and opens it again later.
    pub fn restart(&mut self, later_ms: Millis) {
        self.now += later_ms;
        let parked = open(&temp_dir(), self.now, false);
        drop(std::mem::replace(&mut self.engine, parked));
        self.engine = open(&self.dir, self.now, self.fake_device);
        self.pushed.clear();
    }

    /// Everything the engine wrote that a key or a code could leak into: every row of the
    /// session log and the audit log, and the event file.
    pub fn everything_written(&self) -> String {
        let db = self.engine.database();
        let mut all = String::new();
        for row in db.events_after(0, 1_000_000).unwrap() {
            all.push_str(&row.body);
            all.push('\n');
        }
        for row in db.audit_after(0, 1_000_000).unwrap() {
            all.push_str(&format!(
                "{} {} {:?} {}\n",
                row.actor, row.action, row.subject, row.detail
            ));
        }
        for device in db.devices().unwrap() {
            all.push_str(&format!("{} {}\n", device.name, device.manifest));
        }
        if let Ok(text) = fs::read_to_string(self.dir.join("logs").join("events.jsonl")) {
            all.push_str(&text);
        }
        all
    }
}

/// A `task.submit` body for a small piece of work the fake device can run.
pub fn submission(key: &str, goal: &str) -> Value {
    json!({
        "idempotency_key": key,
        "kind": "work",
        "task_class": "probe.test",
        "sensitivity": "personal",
        "goal": goal,
        "inputs": { "action": "probe", "input_artifacts": [] },
        "required_capabilities": [{ "name": "shell" }]
    })
}
