//! The worker's life with the laptop: pairing once, then sessions, one after another, for as
//! long as it runs (`docs/PROTOCOL.md`, sections 3 to 9, 11 and 12).
//!
//! In a session the worker sends a heartbeat on the laptop's interval with its readings and
//! every lease it holds, takes the offers it can take and declines the others, runs each task,
//! sends the files the task names and then its result, and sends its ledger. What must arrive
//! (results and ledger entries) waits on the disk until the laptop acknowledges it. A lease is
//! counted on the phone's own clock from the heartbeat that last renewed it; one that runs out
//! stops the task. Tasks go on running while the connection is down, as long as their leases
//! hold.

use std::collections::{BTreeMap, VecDeque};
use std::io;
use std::path::Path;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use futures_util::stream::{SplitSink, SplitStream};
use futures_util::{SinkExt, StreamExt};
use geeg_protocol::messages::{
    Challenge, DeclineReason, Frame, Heartbeat, HeartbeatAck, Kind, LedgerAck, LedgerAppend,
    LedgerEntry, Outcome, PairDone, PairReady, Program, TaskCancel, TaskOffer, TaskResult, VERSION,
    Welcome, decode_base64, encode_base64,
};
use geeg_protocol::pairing::{self, proof_message};
use geeg_protocol::types::{ArtifactRef, DeviceId, ErrorCode, LeaseId, ProtocolError, TaskId};
use serde_json::{Value, json};
use tokio::net::TcpStream;
use tokio::sync::{mpsc, watch};
use tokio_tungstenite::tungstenite::Message;
use tokio_tungstenite::{Connector, MaybeTlsStream, WebSocketStream};
use uuid::Uuid;

use crate::clock::{boot_ms, wall_ms};
use crate::http::{Artifacts, TransferError};
use crate::identity::{Identity, decode_hex, encode_hex};
use crate::platform::Platform;
use crate::runner::{self, Finished, Handle, Job, Stopped, inside};
use crate::store::{Done, Home, LaptopPin, Ledger, Pending, State};
use crate::tls;

/// This program's version, as the manifest gives it.
pub const VERSION_TEXT: &str = env!("CARGO_PKG_VERSION");

/// A connection that has not become a session in this long is given up.
const SIGN_IN_TIME: Duration = Duration::from_secs(15);

/// The first wait before trying again, and the longest.
const RETRY_FIRST: Duration = Duration::from_secs(5);
const RETRY_LONGEST: Duration = Duration::from_secs(300);

/// How often the worker looks at its leases, its tasks and the time.
const TICK: Duration = Duration::from_millis(500);

/// How often a running task's output goes to the laptop.
const PROGRESS_EVERY_MS: u64 = 5_000;

/// A result answered with a retryable error is sent again after this long.
const RESEND_AFTER_MS: u64 = 5_000;

/// How many recent heartbeats an acknowledgement may answer.
const BEATS_KEPT: usize = 8;

/// The heartbeats sent lately. On a slow link one round trip can take longer than the time
/// between two heartbeats, so the answer to a heartbeat may arrive after the next one left; it
/// still renews, counted from when its own heartbeat was sent (found by the tester, `s11`).
#[derive(Debug, Default)]
pub struct Beats {
    sent: VecDeque<(Uuid, u64)>,
}

impl Beats {
    /// A heartbeat left at `at` on the phone's clock.
    pub fn sent(&mut self, id: Uuid, at: u64) {
        self.sent.push_back((id, at));
        while self.sent.len() > BEATS_KEPT {
            self.sent.pop_front();
        }
    }

    /// When the newest heartbeat left.
    pub fn last_sent_at(&self) -> Option<u64> {
        self.sent.back().map(|(_, at)| *at)
    }

    /// When the heartbeat an acknowledgement answers was sent, if it is one of the recent ones.
    pub fn answered(&self, re: Option<Uuid>) -> Option<u64> {
        let re = re?;
        self.sent
            .iter()
            .find(|(id, _)| *id == re)
            .map(|(_, at)| *at)
    }
}

/// What a result says when the laptop refused one of its files. A file that arrived damaged, or
/// that changed on the phone while it went, may be made again by another try, as may anything the
/// laptop refused for now (503); one too large, or refused for good, may not (found by the
/// tester, `s07` and `s09`).
pub fn refusal_error(status: u16, code: &str, name: &str) -> ProtocolError {
    let (code, retryable) = match (status, code) {
        (_, "artifact_too_large") => (ErrorCode::ArtifactTooLarge, false),
        (_, "artifact_hash_mismatch" | "changed") => (ErrorCode::ArtifactHashMismatch, true),
        (503, _) => (ErrorCode::Internal, true),
        _ => (ErrorCode::PolicyBlocked, false),
    };
    ProtocolError {
        code,
        message: format!("The laptop refused the file {name}."),
        retryable,
        diagnostics_ref: None,
    }
}

/// Until when a lease holds after a renewal that answers a heartbeat sent at `sent_at`. A late
/// answer to an older heartbeat never shortens it.
pub fn renewed_until(current: u64, sent_at: u64, lease_ms: u64) -> u64 {
    current.max(sent_at + lease_ms)
}

/// Ledger entries in one message.
const LEDGER_BATCH: usize = 100;

/// A pairing gives up after this long; the code lasts five minutes.
const PAIRING_TIME: Duration = Duration::from_secs(330);

type Socket = WebSocketStream<MaybeTlsStream<TcpStream>>;

/// What the owner sets for this phone.
#[derive(Clone, Debug)]
pub struct WorkerOptions {
    pub display_name: String,
    /// How many tasks at once.
    pub slots: u32,
    /// Below this charge, and not charging, the worker takes no work.
    pub battery_min_pct: Option<u8>,
    /// Above this heat level it takes no work.
    pub thermal_max: Option<u32>,
    /// When it takes work, `HH:MM` to `HH:MM` in the laptop's local time. The laptop keeps to it.
    pub allowed_hours: Option<(String, String)>,
    /// The largest artifact it sends or receives.
    pub max_artifact_bytes: u64,
}

impl Default for WorkerOptions {
    fn default() -> WorkerOptions {
        WorkerOptions {
            display_name: "worker".to_string(),
            slots: 1,
            battery_min_pct: None,
            thermal_max: Some(3),
            allowed_hours: None,
            max_artifact_bytes: 64 * 1024 * 1024,
        }
    }
}

#[derive(Debug)]
pub enum WorkerError {
    /// No laptop is paired.
    NotPaired,
    /// The laptop unpaired this worker. Its pin is deleted; pairing again needs a new code.
    Unpaired,
    /// The laptop's certificate is not the one paired with. The worker does not try again by
    /// itself: the owner must see this.
    WrongCertificate,
    Pairing(String),
    Io(io::Error),
}

impl std::fmt::Display for WorkerError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            WorkerError::NotPaired => f.write_str("this worker is not paired with a laptop"),
            WorkerError::Unpaired => f.write_str("the laptop unpaired this worker"),
            WorkerError::WrongCertificate => {
                f.write_str("the laptop's certificate is not the one paired with; nothing was sent")
            }
            WorkerError::Pairing(why) => write!(f, "pairing failed: {why}"),
            WorkerError::Io(error) => write!(f, "{error}"),
        }
    }
}

impl std::error::Error for WorkerError {}

impl From<io::Error> for WorkerError {
    fn from(error: io::Error) -> WorkerError {
        WorkerError::Io(error)
    }
}

/// A task that is running now.
struct Running {
    handle: Handle,
    lease_id: LeaseId,
    folder: std::path::PathBuf,
    progress_at: u64,
}

/// A lease as the worker counts it.
#[derive(Clone, Copy, Debug)]
struct LeaseClock {
    task_id: TaskId,
    attempt: u32,
    lease_ms: u64,
    /// The phone's boot clock, in milliseconds, when the worker stops honouring it.
    valid_until: u64,
}

/// How a session ended.
enum End {
    Stopped,
    Lost,
    Unpaired,
}

pub struct Worker {
    home: Home,
    identity: Identity,
    platform: Arc<dyn Platform>,
    options: WorkerOptions,
    state: State,
    ledger: Ledger,
    running: BTreeMap<(TaskId, u32), Running>,
    leases: BTreeMap<LeaseId, LeaseClock>,
    /// Tells each running task when its lease runs out, so it stops then by itself.
    lease_watch: BTreeMap<LeaseId, watch::Sender<u64>>,
    finished_tx: mpsc::UnboundedSender<Finished>,
    finished_rx: mpsc::UnboundedReceiver<Finished>,
    /// The worker's folder, held for this process while it works.
    lock: Option<std::fs::File>,
}

/// What became of a result's files: sent (with the error of a file the laptop refused), or
/// not yet, because the connection failed and the result must wait a little.
enum Prepared {
    Ready(Option<ProtocolError>),
    Later,
}

impl Worker {
    pub fn open(
        home: &Path,
        platform: Arc<dyn Platform>,
        options: WorkerOptions,
    ) -> Result<Worker, WorkerError> {
        let home = Home::open(home)?;
        let identity = Identity::load_or_create(&home.key_path())?;
        let mut state = State::load(&home.state_path())?;
        let ledger = Ledger::new(home.ledger_path());
        // A number written to the ledger before a crash kept it from being saved is not used again.
        state.next_ledger_seq = state
            .next_ledger_seq
            .max(ledger.highest_seq().unwrap_or(0) + 1)
            .max(1);
        let (finished_tx, finished_rx) = mpsc::unbounded_channel();
        Ok(Worker {
            home,
            identity,
            platform,
            options,
            state,
            ledger,
            running: BTreeMap::new(),
            leases: BTreeMap::new(),
            lease_watch: BTreeMap::new(),
            finished_tx,
            finished_rx,
            lock: None,
        })
    }

    pub fn device_id(&self) -> &DeviceId {
        self.identity.device_id()
    }

    pub fn paired(&self) -> Option<&LaptopPin> {
        self.state.laptop.as_ref()
    }

    pub fn state(&self) -> &State {
        &self.state
    }

    /// Forgets the laptop on this side.
    pub fn forget_laptop(&mut self) -> io::Result<()> {
        self.state.laptop = None;
        self.save()
    }

    fn save(&self) -> io::Result<()> {
        self.state.save(&self.home.state_path())
    }

    /// What this phone says about itself (`docs/PROTOCOL.md`, section 5).
    pub fn manifest(&self) -> Value {
        let facts = self.platform.facts();
        let mut limits = json!({
            "concurrent_tasks": self.options.slots,
            "max_artifact_bytes": self.options.max_artifact_bytes,
        });
        if let Some(pct) = self.options.battery_min_pct {
            limits["battery_min_pct"] = json!(pct);
        }
        if let Some(level) = self.options.thermal_max {
            limits["thermal_max"] = json!(level);
        }
        if let Some((start, end)) = &self.options.allowed_hours {
            limits["allowed_hours"] = json!({ "start": start, "end": end });
        }
        let mut compute = json!({ "cores": facts.cores, "memory_mb": facts.memory_mb });
        if let Some(abi) = &facts.cpu_abi {
            compute["cpu_abi"] = json!(abi);
        }
        let mut capabilities = json!({
            "compute": compute,
            "shell": true,
            "termux": { "present": facts.termux, "api": facts.termux_api },
            "shizuku": { "installed": facts.shizuku },
            "network": ["wifi"],
            "battery": { "reports_charge": facts.termux_api, "reports_temperature": facts.termux_api },
            "display": { "present": true }
        });
        if let Some(total) = facts.storage_total_mb {
            capabilities["storage"] = json!({ "total_mb": total });
        }
        json!({
            "device_id": self.identity.device_id().as_str(),
            "display_name": self.options.display_name,
            "model": facts.model.chars().take(64).collect::<String>(),
            "android_version": facts.android_version.chars().take(16).collect::<String>(),
            "sdk_int": facts.sdk_int.max(1),
            "program": "worker",
            "app_version": VERSION_TEXT,
            "key_storage": "file",
            "capabilities": capabilities,
            "limits": limits
        })
    }

    /// Writes one action to the ledger, on the disk before anything else happens.
    fn log(
        &mut self,
        task_id: TaskId,
        attempt: u32,
        action: &str,
        target: &str,
        duration_ms: u64,
        ok: bool,
    ) {
        let entry = LedgerEntry {
            seq: self.state.next_ledger_seq,
            task_id,
            attempt: attempt.max(1),
            action: action.chars().take(64).collect(),
            target: target.chars().take(500).collect(),
            duration_ms,
            ok,
            at: wall_ms(),
        };
        if self.ledger.append(&entry).is_ok() {
            self.state.next_ledger_seq += 1;
            let _ = self.save();
        }
    }

    // ---- pairing ----

    /// Pairs with the laptop at `address` (`host:port`) using the code the laptop shows.
    /// `confirm` is shown the six digits and says whether the laptop shows the same.
    pub async fn pair(
        &mut self,
        address: &str,
        code: &str,
        confirm: &mut (dyn FnMut(&str) -> bool + Send),
    ) -> Result<PairDone, WorkerError> {
        let code: String = code
            .chars()
            .filter(|c| !c.is_whitespace())
            .collect::<String>()
            .to_uppercase();
        if code.len() != pairing::CODE_LENGTH
            || !code.chars().all(|c| pairing::CODE_ALPHABET.contains(c))
        {
            return Err(WorkerError::Pairing(
                "the code is eight characters, as the laptop shows it".to_string(),
            ));
        }
        let seen = Arc::new(Mutex::new(None));
        let exchange = async {
            let mut socket = connect(address, tls::pairing(seen.clone()))
                .await
                .map_err(WorkerError::Pairing)?;
            send(
                &mut socket,
                &Frame::new(
                    Kind::PairStart,
                    &json!({ "public_key": encode_base64(self.identity.public_key()), "manifest": self.manifest() }),
                ),
            )
            .await
            .map_err(WorkerError::Pairing)?;
            let mut early = Vec::new();
            let ready: PairReady = expect(&mut socket, Kind::PairReady, &mut early).await?;
            let fingerprint = seen
                .lock()
                .ok()
                .and_then(|slot| *slot)
                .ok_or_else(|| WorkerError::Pairing("no certificate was seen".to_string()))?;
            let check = pairing::check_string(&fingerprint, self.identity.public_key(), &code);
            if !confirm(&check) {
                let no = Frame::error(
                    None,
                    &ProtocolError::new(ErrorCode::Canceled, "The owner said no on the phone."),
                );
                let _ = send(&mut socket, &no).await;
                return Err(WorkerError::Pairing("the owner said no".to_string()));
            }
            // The laptop's own confirmation, for this pairing and no other.
            loop {
                let frame = match early.pop() {
                    Some(frame) => frame,
                    None => receive(&mut socket).await?,
                };
                match frame.kind() {
                    Some(Kind::PairLaptopConfirmed)
                        if frame.body["pairing_id"] == json!(ready.pairing_id) =>
                    {
                        break;
                    }
                    Some(Kind::Error) => {
                        return Err(WorkerError::Pairing(
                            "the laptop ended the pairing".to_string(),
                        ));
                    }
                    _ => {}
                }
            }
            let hash = pairing::keyed_hash(
                &fingerprint,
                self.identity.public_key(),
                &code,
                &ready.pairing_id.to_string(),
            );
            let confirm_frame = Frame::new(
                Kind::PairConfirm,
                &json!({ "pairing_id": ready.pairing_id, "keyed_hash": encode_hex(&hash) }),
            );
            send(&mut socket, &confirm_frame)
                .await
                .map_err(WorkerError::Pairing)?;
            loop {
                let frame = receive(&mut socket).await?;
                if frame.kind() == Some(Kind::Error) {
                    return Err(WorkerError::Pairing(
                        "the laptop refused the pairing".to_string(),
                    ));
                }
                if frame.kind() != Some(Kind::PairDone) {
                    continue;
                }
                let done: PairDone = frame
                    .body_as()
                    .map_err(|_| WorkerError::Pairing("pair.done could not be read".to_string()))?;
                // Only the answer to this phone's own confirmation, naming this phone, pins.
                if frame.re != Some(confirm_frame.msg_id)
                    || done.device_id != *self.identity.device_id()
                {
                    return Err(WorkerError::Pairing(
                        "an answer that was not for this phone".to_string(),
                    ));
                }
                return Ok((done, fingerprint));
            }
        };
        let (done, fingerprint) = tokio::time::timeout(PAIRING_TIME, exchange)
            .await
            .map_err(|_| WorkerError::Pairing("the code ran out".to_string()))??;
        self.state.laptop = Some(LaptopPin {
            address: address.to_string(),
            fingerprint: encode_hex(&fingerprint),
            device_id: done.device_id.to_string(),
            display_name: done.display_name.clone(),
        });
        self.save()?;
        Ok(done)
    }

    // ---- working ----

    /// Works until `stop` says so, connecting again whenever the connection is lost.
    pub async fn run(&mut self, stop: watch::Receiver<bool>) -> Result<(), WorkerError> {
        if self.lock.is_none() {
            self.lock = Some(self.home.lock()?);
        }
        // A worker that stopped without ending its tasks left them running: they end now.
        crate::platform::end_leftovers(self.home.root());
        let outcome = self.work(stop).await;
        // However the work ends, no task goes on without the worker that holds its lease.
        let why = match &outcome {
            Err(WorkerError::Unpaired) => "unpaired",
            _ => "worker.stop",
        };
        self.wind_down(why).await;
        outcome
    }

    /// Stops every running task, and waits a little for them to end, keeping what they leave.
    async fn wind_down(&mut self, why: &str) {
        self.stop_all(why);
        let until = tokio::time::Instant::now() + Duration::from_secs(10);
        while !self.running.is_empty() {
            tokio::select! {
                Some(finished) = self.finished_rx.recv() => {
                    let _ = self.finished(finished);
                }
                () = tokio::time::sleep_until(until) => break,
            }
        }
    }

    async fn work(&mut self, mut stop: watch::Receiver<bool>) -> Result<(), WorkerError> {
        let mut wait = RETRY_FIRST;
        loop {
            if *stop.borrow() {
                return Ok(());
            }
            let Some(pin) = self.state.laptop.clone() else {
                return Err(WorkerError::NotPaired);
            };
            match self.session(&pin, &mut stop).await {
                Ok(End::Stopped) => return Ok(()),
                Ok(End::Unpaired) => {
                    self.stop_all("unpaired");
                    self.state.laptop = None;
                    self.save()?;
                    return Err(WorkerError::Unpaired);
                }
                Ok(End::Lost) => wait = RETRY_FIRST,
                Err(WorkerError::WrongCertificate) => return Err(WorkerError::WrongCertificate),
                Err(_) => {}
            }
            // While waiting, tasks go on, and leases that run out stop theirs.
            let until = tokio::time::Instant::now() + wait;
            loop {
                tokio::select! {
                    _ = tokio::time::sleep_until(until) => break,
                    _ = stop.changed() => {
                        if *stop.borrow() {
                            return Ok(());
                        }
                    }
                    Some(finished) = self.finished_rx.recv() => {
                        // Kept in the outbox; it goes with the next session.
                        let _ = self.finished(finished);
                    }
                    _ = tokio::time::sleep(TICK) => self.check_leases(),
                }
            }
            wait = (wait * 2).min(RETRY_LONGEST);
        }
    }

    async fn session(
        &mut self,
        pin: &LaptopPin,
        stop: &mut watch::Receiver<bool>,
    ) -> Result<End, WorkerError> {
        let fingerprint: [u8; 32] = decode_hex(&pin.fingerprint)
            .and_then(|bytes| bytes.try_into().ok())
            .ok_or(WorkerError::NotPaired)?;
        let tls_config = tls::pinned(fingerprint);
        let socket = match connect(&pin.address, tls_config.clone()).await {
            Ok(socket) => socket,
            Err(why) if why.contains("paired with") => return Err(WorkerError::WrongCertificate),
            Err(why) => return Err(WorkerError::Pairing(why)),
        };
        let (mut sink, mut stream) = socket.split();
        let welcome = tokio::time::timeout(
            SIGN_IN_TIME,
            self.sign_in(&mut sink, &mut stream, fingerprint),
        )
        .await
        .map_err(|_| WorkerError::Pairing("no session within 15 seconds".to_string()))??;
        let Some(welcome) = welcome else {
            return Ok(End::Unpaired);
        };
        let token = decode_base64(&welcome.session_token).unwrap_or_default();
        let artifacts = Artifacts::new(&pin.address, tls_config, token);
        let beat_ms = welcome.heartbeat_interval_ms.max(1_000);

        let (ready_tx, mut ready_rx) = mpsc::unbounded_channel::<(Uuid, Prepared)>();
        // Whatever waited for the laptop goes now: results after their files, then the ledger.
        for pending in self.state.outbox.clone() {
            self.prepare(&artifacts, pending, ready_tx.clone());
        }
        let mut ledger_sent = self.send_ledger(&mut sink, 0).await;
        let mut beats = Beats::default();
        let mut next_beat = boot_ms();
        let mut heard = boot_ms();
        let mut resend: BTreeMap<Uuid, u64> = BTreeMap::new();
        let mut claims: BTreeMap<Uuid, (TaskId, u32)> = BTreeMap::new();

        loop {
            tokio::select! {
                message = stream.next() => {
                    let text = match message {
                        Some(Ok(Message::Text(text))) => text,
                        Some(Ok(Message::Ping(_) | Message::Pong(_))) => continue,
                        _ => return Ok(End::Lost),
                    };
                    heard = boot_ms();
                    let Ok(frame) = Frame::parse(text.as_str()) else { continue };
                    match frame.kind() {
                        Some(Kind::TaskOffer) => {
                            if let Ok(offer) = frame.body_as::<TaskOffer>() {
                                self.offered(&mut sink, offer, &mut claims).await;
                            }
                        }
                        Some(Kind::TaskCancel) => {
                            if let Ok(cancel) = frame.body_as::<TaskCancel>() {
                                self.stop_task(cancel.task_id, "task.cancel");
                            }
                        }
                        Some(Kind::HeartbeatAck) => {
                            if let (Some(sent), Ok(ack)) =
                                (beats.answered(frame.re), frame.body_as::<HeartbeatAck>())
                            {
                                self.renewed(&ack, sent);
                            }
                        }
                        Some(Kind::Ack) => {
                            if let Some(re) = frame.re {
                                self.settled(re);
                                resend.remove(&re);
                            }
                        }
                        Some(Kind::LedgerAck) => {
                            if let Ok(ack) = frame.body_as::<LedgerAck>() {
                                self.state.ledger_acked = self.state.ledger_acked.max(ack.up_to_seq);
                                let _ = self.save();
                                ledger_sent = self.send_ledger(&mut sink, 0).await;
                            }
                        }
                        Some(Kind::Error) => {
                            let Some(re) = frame.re else { continue };
                            let retryable = frame.body["retryable"] == true;
                            if self.state.outbox.iter().any(|p| p.msg_id == re) {
                                if retryable {
                                    resend.insert(re, boot_ms() + RESEND_AFTER_MS);
                                } else {
                                    self.settled(re);
                                }
                            } else if let Some((task_id, attempt)) = claims.remove(&re) {
                                // The laptop holds no lease of ours for it: stop.
                                self.stop_one(task_id, attempt, "lease.refused");
                            }
                        }
                        Some(Kind::Unpair) => return Ok(End::Unpaired),
                        _ => {}
                    }
                }
                Some(finished) = self.finished_rx.recv() => {
                    if let Some(pending) = self.finished(finished) {
                        self.prepare(&artifacts, pending, ready_tx.clone());
                    }
                }
                Some((msg_id, prepared)) = ready_rx.recv() => match prepared {
                    Prepared::Ready(refused) => {
                        if let Some(frame) = self.result_frame(msg_id, refused) {
                            let _ = send_on(&mut sink, &frame).await;
                        }
                    }
                    // A file could not go: the result tries again in a while, not only after
                    // the next connection.
                    Prepared::Later => {
                        resend.insert(msg_id, boot_ms() + RESEND_AFTER_MS * 2);
                    }
                },
                changed = stop.changed() => {
                    if changed.is_err() || *stop.borrow() {
                        let _ = sink.send(Message::Close(None)).await;
                        return Ok(End::Stopped);
                    }
                }
                _ = tokio::time::sleep(TICK) => {
                    let now = boot_ms();
                    self.check_leases();
                    if now.saturating_sub(heard) > beat_ms * 5 / 2 {
                        // The laptop has said nothing for too long: this connection is dead.
                        return Ok(End::Lost);
                    }
                    // A lease shorter than the heartbeat interval is renewed in time: the next
                    // heartbeat comes after a third of the shortest lease held.
                    let interval = self
                        .leases
                        .values()
                        .map(|lease| lease.lease_ms / 3)
                        .min()
                        .map_or(beat_ms, |third| third.clamp(500, beat_ms));
                    if let Some(sent) = beats.last_sent_at() {
                        next_beat = next_beat.min(sent + interval);
                    }
                    if now >= next_beat {
                        let frame = Frame::new(Kind::Heartbeat, &self.heartbeat());
                        beats.sent(frame.msg_id, now);
                        next_beat = now + interval;
                        if !send_on(&mut sink, &frame).await {
                            return Ok(End::Lost);
                        }
                    }
                    self.progress(&mut sink, now).await;
                    let due: Vec<Uuid> = resend
                        .iter()
                        .filter(|(_, at)| **at <= now)
                        .map(|(id, _)| *id)
                        .collect();
                    for id in due {
                        resend.remove(&id);
                        if let Some(pending) = self.state.outbox.iter().find(|p| p.msg_id == id).cloned() {
                            self.prepare(&artifacts, pending, ready_tx.clone());
                        }
                    }
                    // Only when there is something the laptop has not acknowledged.
                    if ledger_sent == 0
                        && self.state.next_ledger_seq.saturating_sub(1) > self.state.ledger_acked
                    {
                        ledger_sent = self.send_ledger(&mut sink, 0).await;
                    }
                }
            }
        }
    }

    /// hello, challenge, proof, welcome. `None` when the laptop says this phone is not paired.
    async fn sign_in(
        &mut self,
        sink: &mut SplitSink<Socket, Message>,
        stream: &mut SplitStream<Socket>,
        fingerprint: [u8; 32],
    ) -> Result<Option<Welcome>, WorkerError> {
        let hello = Frame::new(
            Kind::Hello,
            &json!({
                "device_id": self.identity.device_id().as_str(),
                "versions": [VERSION],
                "program": Program::Worker,
                "program_version": VERSION_TEXT,
            }),
        );
        if !send_on(sink, &hello).await {
            return Err(WorkerError::Pairing(
                "the laptop closed the connection".to_string(),
            ));
        }
        let first = next_frame(stream).await?;
        if first.kind() == Some(Kind::Error) {
            return Ok(if first.body["code"] == "not_paired" {
                None
            } else {
                return Err(WorkerError::Pairing(
                    "the laptop refused the session".to_string(),
                ));
            });
        }
        let challenge: Challenge = first
            .body_as()
            .map_err(|_| WorkerError::Pairing("no challenge".to_string()))?;
        let nonce: [u8; 32] = decode_base64(&challenge.nonce)
            .and_then(|bytes| bytes.try_into().ok())
            .ok_or_else(|| WorkerError::Pairing("the challenge could not be read".to_string()))?;
        let signature = self.identity.sign(&proof_message(
            &nonce,
            &fingerprint,
            self.identity.device_id(),
            challenge.version,
        ));
        let proof = Frame::new(
            Kind::Proof,
            &json!({ "signature": encode_base64(&signature), "manifest": self.manifest() }),
        );
        if !send_on(sink, &proof).await {
            return Err(WorkerError::Pairing(
                "the laptop closed the connection".to_string(),
            ));
        }
        let answer = next_frame(stream).await?;
        match answer.kind() {
            Some(Kind::Welcome) => answer
                .body_as()
                .map(Some)
                .map_err(|_| WorkerError::Pairing("the welcome could not be read".to_string())),
            Some(Kind::Error) if answer.body["code"] == "not_paired" => Ok(None),
            _ => Err(WorkerError::Pairing(
                "the laptop refused the session".to_string(),
            )),
        }
    }

    fn heartbeat(&self) -> Heartbeat {
        let readings = self.platform.readings();
        let busy = u32::try_from(self.running.len()).unwrap_or(u32::MAX);
        Heartbeat {
            battery_pct: readings.battery_pct,
            charging: readings.charging,
            battery_temp_c: readings.battery_temp_c,
            thermal_level: readings.thermal_level,
            storage_free_mb: readings.storage_free_mb,
            network: None,
            shizuku_running: readings.shizuku_running,
            free_slots: self.options.slots.saturating_sub(busy),
            leases: self.leases.keys().copied().collect(),
        }
    }

    /// The laptop renewed some leases and wants others given up.
    fn renewed(&mut self, ack: &HeartbeatAck, sent_at: u64) {
        for lease_id in &ack.renewed {
            if let Some(lease) = self.leases.get_mut(lease_id) {
                // Counted from when the heartbeat was sent: the worker gives up first.
                lease.valid_until = renewed_until(lease.valid_until, sent_at, lease.lease_ms);
                if let Some(watch) = self.lease_watch.get(lease_id) {
                    watch.send_replace(lease.valid_until);
                }
            }
        }
        for lease_id in &ack.abandon {
            if let Some(lease) = self.leases.remove(lease_id) {
                self.lease_watch.remove(lease_id);
                self.stop_one(lease.task_id, lease.attempt, "lease.abandon");
            }
        }
    }

    /// Stops the task of every lease that ran out on the phone's own clock.
    fn check_leases(&mut self) {
        let now = boot_ms();
        let lost: Vec<(LeaseId, LeaseClock)> = self
            .leases
            .iter()
            .filter(|(_, lease)| lease.valid_until <= now)
            .map(|(id, lease)| (*id, *lease))
            .collect();
        for (id, lease) in lost {
            self.leases.remove(&id);
            self.lease_watch.remove(&id);
            self.stop_one(lease.task_id, lease.attempt, "lease.lost");
        }
    }

    fn stop_one(&mut self, task_id: TaskId, attempt: u32, why: &str) {
        if let Some(running) = self.running.get_mut(&(task_id, attempt)) {
            running.handle.stop();
            self.log(task_id, attempt, why, "", 0, true);
        }
    }

    fn stop_task(&mut self, task_id: TaskId, why: &str) {
        let attempts: Vec<u32> = self
            .running
            .keys()
            .filter(|(id, _)| *id == task_id)
            .map(|(_, attempt)| *attempt)
            .collect();
        for attempt in attempts {
            self.stop_one(task_id, attempt, why);
        }
        self.leases.retain(|_, lease| lease.task_id != task_id);
        let leases = &self.leases;
        self.lease_watch.retain(|id, _| leases.contains_key(id));
    }

    fn stop_all(&mut self, why: &str) {
        let keys: Vec<(TaskId, u32)> = self.running.keys().copied().collect();
        for (task_id, attempt) in keys {
            self.stop_one(task_id, attempt, why);
        }
        self.leases.clear();
        self.lease_watch.clear();
    }

    /// Whether the phone can take an offer now, and if not, why not.
    fn decline_reason(&self) -> Option<(DeclineReason, String)> {
        if u32::try_from(self.running.len()).unwrap_or(u32::MAX) >= self.options.slots {
            return Some((DeclineReason::Busy, "Every slot is taken.".to_string()));
        }
        let readings = self.platform.readings();
        if let (Some(min), Some(charge)) = (self.options.battery_min_pct, readings.battery_pct)
            && charge < min
            && readings.charging != Some(true)
        {
            return Some((
                DeclineReason::Battery,
                format!("Charge is {charge} percent."),
            ));
        }
        if let (Some(max), Some(level)) = (self.options.thermal_max, readings.thermal_level)
            && level > max
        {
            return Some((DeclineReason::Heat, format!("Heat level is {level}.")));
        }
        None
    }

    async fn offered(
        &mut self,
        sink: &mut SplitSink<Socket, Message>,
        offer: TaskOffer,
        claims: &mut BTreeMap<Uuid, (TaskId, u32)>,
    ) {
        let key = (offer.task_id, offer.attempt);
        // An offer that comes twice: the result recorded the first time is the answer.
        if let Some(done) = self.state.done_for(offer.task_id, offer.attempt).cloned() {
            let frame = Frame::with_id(done.msg_id, Kind::TaskResult, &done.result);
            let _ = send_on(sink, &frame).await;
            self.log(offer.task_id, offer.attempt, "offer.repeat", "", 0, true);
            return;
        }
        if self.running.contains_key(&key)
            || self
                .state
                .outbox
                .iter()
                .any(|p| (p.result.task_id, p.result.attempt) == key)
        {
            return;
        }
        if let Some((reason, detail)) = self.decline_reason() {
            let decline = Frame::new(
                Kind::TaskDecline,
                &json!({ "task_id": offer.task_id, "attempt": offer.attempt, "lease_id": offer.lease_id, "reason": reason, "detail": detail }),
            );
            let _ = send_on(sink, &decline).await;
            self.log(
                offer.task_id,
                offer.attempt,
                "task.decline",
                &detail,
                0,
                true,
            );
            return;
        }
        let claim = Frame::new(
            Kind::TaskClaim,
            &json!({ "task_id": offer.task_id, "attempt": offer.attempt, "lease_id": offer.lease_id }),
        );
        let now = boot_ms();
        self.leases.insert(
            offer.lease_id,
            LeaseClock {
                task_id: offer.task_id,
                attempt: offer.attempt,
                lease_ms: offer.lease_ms,
                valid_until: now + offer.lease_ms,
            },
        );
        let (watch_tx, watch_rx) = watch::channel(now + offer.lease_ms);
        self.lease_watch.insert(offer.lease_id, watch_tx);
        claims.insert(claim.msg_id, key);
        let _ = send_on(sink, &claim).await;
        let folder = self.home.task_dir(offer.task_id, offer.attempt);
        let what = describe(&offer);
        if !offer.packet.inputs.input_artifacts.is_empty() {
            // Said plainly rather than run without its files.
            let _ = self.finished_tx.send(Finished {
                task_id: offer.task_id,
                attempt: offer.attempt,
                lease_id: offer.lease_id,
                exit_code: None,
                run_ms: 0,
                stopped: None,
                summary: String::new(),
                error: Some(ProtocolError {
                    code: ErrorCode::BadMessage,
                    message: "This worker cannot fetch a task's input files yet.".to_string(),
                    retryable: false,
                    diagnostics_ref: None,
                }),
                made: Vec::new(),
                what: what.clone(),
            });
            self.log(
                offer.task_id,
                offer.attempt,
                "task.refuse",
                "input files",
                0,
                false,
            );
            return;
        }
        let handle = runner::start(
            Job {
                task_id: offer.task_id,
                attempt: offer.attempt,
                lease_id: offer.lease_id,
                packet: offer.packet,
                folder: folder.clone(),
                facts: self.platform.facts(),
                readings: self.platform.readings(),
                lease: watch_rx,
                home: self.home.root().to_path_buf(),
                max_artifact_bytes: self.options.max_artifact_bytes,
            },
            self.finished_tx.clone(),
        );
        self.running.insert(
            key,
            Running {
                handle,
                lease_id: offer.lease_id,
                folder,
                progress_at: now,
            },
        );
        self.log(offer.task_id, offer.attempt, "task.start", &what, 0, true);
    }

    /// A task ended. Returns the result to send, kept on the disk first; none when the task was
    /// stopped because its lease was lost or the laptop canceled it.
    fn finished(&mut self, finished: Finished) -> Option<Pending> {
        let key = (finished.task_id, finished.attempt);
        let lease_id = self
            .running
            .remove(&key)
            .map_or(finished.lease_id, |running| running.lease_id);
        if finished.stopped == Some(Stopped::Told) {
            self.leases.remove(&lease_id);
            self.lease_watch.remove(&lease_id);
            self.log(
                finished.task_id,
                finished.attempt,
                "task.stopped",
                &finished.what,
                finished.run_ms,
                true,
            );
            return None;
        }
        let ok = finished.error.is_none() && finished.exit_code == Some(0);
        let target = match finished.exit_code {
            Some(code) => format!("exit {code}: {}", finished.what),
            None => finished.what.clone(),
        };
        self.log(
            finished.task_id,
            finished.attempt,
            "task.exit",
            &target,
            finished.run_ms,
            ok,
        );
        for made in &finished.made {
            self.log(
                finished.task_id,
                finished.attempt,
                "file.made",
                &made.name,
                0,
                true,
            );
        }
        let result =
            TaskResult {
                task_id: finished.task_id,
                attempt: finished.attempt,
                lease_id,
                outcome: if ok {
                    Outcome::Succeeded
                } else {
                    Outcome::Failed
                },
                exit_code: finished.exit_code,
                summary: finished.summary,
                artifacts: finished
                    .made
                    .iter()
                    .map(|made| ArtifactRef {
                        name: made.name.clone(),
                        sha256: made.sha256.clone(),
                        size_bytes: made.size_bytes,
                        media_type: None,
                    })
                    .collect(),
                run_ms: finished.run_ms,
                error: if ok {
                    None
                } else {
                    Some(finished.error.unwrap_or_else(|| {
                        ProtocolError::new(ErrorCode::Internal, "The task failed.")
                    }))
                },
            };
        let pending = Pending {
            msg_id: Uuid::new_v4(),
            result,
        };
        self.state.outbox.push(pending.clone());
        let _ = self.save();
        Some(pending)
    }

    /// Sends a result's files, then says the result may go: in a task of its own, so the
    /// session goes on meanwhile.
    fn prepare(
        &self,
        artifacts: &Artifacts,
        pending: Pending,
        ready: mpsc::UnboundedSender<(Uuid, Prepared)>,
    ) {
        let artifacts = artifacts.clone();
        let folder = self
            .home
            .task_dir(pending.result.task_id, pending.result.attempt);
        tokio::spawn(async move {
            let mut refused = None;
            for artifact in &pending.result.artifacts {
                let Some(path) = inside(&folder, &artifact.name) else {
                    continue;
                };
                match artifacts
                    .upload(
                        pending.result.task_id,
                        &path,
                        &artifact.sha256,
                        artifact.size_bytes,
                    )
                    .await
                {
                    Ok(()) => {}
                    Err(TransferError::Refused { status, code }) => {
                        refused = Some(refusal_error(status, &code, &artifact.name));
                    }
                    // The connection failed: the result tries again in a while.
                    Err(TransferError::Failed(_)) => {
                        let _ = ready.send((pending.msg_id, Prepared::Later));
                        return;
                    }
                }
            }
            let _ = ready.send((pending.msg_id, Prepared::Ready(refused)));
        });
    }

    /// The frame for a result whose files have gone. A file the laptop refused is left out, and
    /// the result says so.
    fn result_frame(&mut self, msg_id: Uuid, refused: Option<ProtocolError>) -> Option<Frame> {
        let index = self.state.outbox.iter().position(|p| p.msg_id == msg_id)?;
        if let Some(error) = refused {
            let pending = &mut self.state.outbox[index];
            pending.result.outcome = Outcome::Failed;
            pending.result.artifacts.clear();
            pending.result.error = Some(error);
            let _ = self.save();
        }
        let pending = &self.state.outbox[index];
        Some(Frame::with_id(
            pending.msg_id,
            Kind::TaskResult,
            &pending.result,
        ))
    }

    /// The laptop took a result, or refused it for good: it leaves the outbox and is recorded
    /// for its task and attempt. Its lease is over.
    fn settled(&mut self, msg_id: Uuid) {
        let Some(index) = self.state.outbox.iter().position(|p| p.msg_id == msg_id) else {
            return;
        };
        let pending = self.state.outbox.remove(index);
        self.leases.remove(&pending.result.lease_id);
        self.lease_watch.remove(&pending.result.lease_id);
        let (task_id, attempt) = (pending.result.task_id, pending.result.attempt);
        self.state.record_done(Done {
            msg_id: pending.msg_id,
            result: pending.result,
        });
        let _ = self.save();
        // The laptop has the result and its files: the folder is not needed any more.
        self.home.remove_task(task_id, attempt);
    }

    /// Sends the ledger entries the laptop has not acknowledged, one batch. The number of
    /// entries sent.
    async fn send_ledger(&mut self, sink: &mut SplitSink<Socket, Message>, _hint: u64) -> usize {
        let Ok(entries) = self.ledger.after(self.state.ledger_acked, LEDGER_BATCH) else {
            return 0;
        };
        if entries.is_empty() {
            return 0;
        }
        let count = entries.len();
        let frame = Frame::new(Kind::LedgerAppend, &LedgerAppend { entries });
        if send_on(sink, &frame).await {
            count
        } else {
            0
        }
    }

    /// Sends the output so far of each running task, every few seconds.
    async fn progress(&mut self, sink: &mut SplitSink<Socket, Message>, now: u64) {
        let due: Vec<((TaskId, u32), LeaseId, std::path::PathBuf)> = self
            .running
            .iter()
            .filter(|(_, running)| now.saturating_sub(running.progress_at) >= PROGRESS_EVERY_MS)
            .map(|(key, running)| (*key, running.lease_id, running.folder.clone()))
            .collect();
        for ((task_id, attempt), lease_id, folder) in due {
            let output = runner::tail(&folder.join("stdout.txt"), 4_000);
            let frame = Frame::new(
                Kind::TaskProgress,
                &json!({ "task_id": task_id, "attempt": attempt, "lease_id": lease_id, "note": "Running.", "output": output }),
            );
            let _ = send_on(sink, &frame).await;
            if let Some(running) = self.running.get_mut(&(task_id, attempt)) {
                running.progress_at = now;
            }
        }
    }
}

/// What a task runs, in words for the ledger.
fn describe(offer: &TaskOffer) -> String {
    let args = offer.packet.inputs.args.as_ref();
    let pick = |key: &str| {
        args.and_then(|args| args.get(key))
            .and_then(Value::as_str)
            .map(str::to_string)
    };
    match offer.packet.inputs.action {
        geeg_protocol::types::Action::Shell => pick("command").unwrap_or_default(),
        geeg_protocol::types::Action::Script => {
            format!(
                "script ({})",
                pick("interpreter").unwrap_or_else(|| "sh".to_string())
            )
        }
        geeg_protocol::types::Action::Probe => {
            format!(
                "probe {}",
                pick("probe").unwrap_or_else(|| "device".to_string())
            )
        }
    }
}

// ---- the wire ----

async fn connect(address: &str, tls: Arc<rustls::ClientConfig>) -> Result<Socket, String> {
    let url = format!("wss://{address}{}", "/v1/session");
    let connecting = tokio_tungstenite::connect_async_tls_with_config(
        url,
        None,
        false,
        Some(Connector::Rustls(tls)),
    );
    match tokio::time::timeout(SIGN_IN_TIME, connecting).await {
        Ok(Ok((socket, _))) => Ok(socket),
        Ok(Err(error)) => Err(error.to_string()),
        Err(_) => Err("no connection within 15 seconds".to_string()),
    }
}

async fn send(socket: &mut Socket, frame: &Frame) -> Result<(), String> {
    socket
        .send(Message::Text(frame.to_text().into()))
        .await
        .map_err(|_| "the laptop closed the connection".to_string())
}

async fn send_on(sink: &mut SplitSink<Socket, Message>, frame: &Frame) -> bool {
    tokio::time::timeout(
        Duration::from_secs(10),
        sink.send(Message::Text(frame.to_text().into())),
    )
    .await
    .is_ok_and(|sent| sent.is_ok())
}

async fn receive(socket: &mut Socket) -> Result<Frame, WorkerError> {
    loop {
        match socket.next().await {
            Some(Ok(Message::Text(text))) => {
                if let Ok(frame) = Frame::parse(text.as_str()) {
                    return Ok(frame);
                }
            }
            Some(Ok(Message::Ping(_) | Message::Pong(_))) => continue,
            _ => {
                return Err(WorkerError::Pairing(
                    "the laptop closed the connection".to_string(),
                ));
            }
        }
    }
}

async fn next_frame(stream: &mut SplitStream<Socket>) -> Result<Frame, WorkerError> {
    loop {
        match stream.next().await {
            Some(Ok(Message::Text(text))) => {
                if let Ok(frame) = Frame::parse(text.as_str()) {
                    return Ok(frame);
                }
            }
            Some(Ok(Message::Ping(_) | Message::Pong(_))) => continue,
            _ => {
                return Err(WorkerError::Pairing(
                    "the laptop closed the connection".to_string(),
                ));
            }
        }
    }
}

/// The next frame of a kind; other frames on the way are kept in `early`, newest last.
async fn expect<T: serde::de::DeserializeOwned>(
    socket: &mut Socket,
    kind: Kind,
    early: &mut Vec<Frame>,
) -> Result<T, WorkerError> {
    loop {
        let frame = receive(socket).await?;
        if frame.kind() == Some(kind) {
            return frame
                .body_as()
                .map_err(|_| WorkerError::Pairing(format!("{kind} could not be read")));
        }
        if frame.kind() == Some(Kind::Error) {
            return Err(WorkerError::Pairing(
                "the laptop refused the pairing".to_string(),
            ));
        }
        early.insert(0, frame);
    }
}
