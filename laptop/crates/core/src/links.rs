//! Phones, as the core sees them: pairing, signing in, and every message a phone may send
//! (`docs/PROTOCOL.md`, sections 3, 4, 6, 7, 9 and 14).
//!
//! A *link* is one connection of a phone. The transport opens a link, hands the core each frame
//! as text, and sends back what the core answers. It decides nothing: who is let in, and what a
//! message may do, is decided here and nowhere else. No socket is needed to test it.

use std::collections::BTreeMap;
use std::fmt;

use geeg_device_registry::{
    Code, Desk, Paired, PairingError, Stage, choose_version, device_info, read_manifest,
    verify_proof,
};
use geeg_orchestrator::{DeviceInfo, DeviceStatus, Effect, Event, Task, Tier};
use geeg_protocol::messages::{
    Challenge, Frame, Heartbeat, HeartbeatAck, Hello, Kind, MAX_FRAME_BYTES, Manifest, PairConfirm,
    PairDone, PairLaptopConfirmed, PairReady, PairStart, Proof, SnapshotTask, SyncSnapshot,
    TaskAccepted, TaskStateBody, TaskSubmit, Unpair, Welcome, WelcomeLimits, WireTier,
    decode_base64, encode_base64,
};
use geeg_protocol::schema::{self, Schema};
use geeg_protocol::types::{DeviceId, ErrorCode, Millis, Origin, ProtocolError, State, TaskId};
use geeg_storage::{Database, DeviceRow};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use uuid::Uuid;

use crate::engine::Engine;
use crate::view::{CoreError, DeviceView, PairingStage, PairingView};

/// One connection of a phone. The number is never used again.
pub type LinkId = u64;

/// A connection has this long to sign in. A pairing has its own five minutes.
const SIGN_IN_MS: Millis = 10_000;

/// Free storage is kept to this many megabytes, so that a heartbeat that reports a few
/// megabytes more or less is no change worth storing.
const STORAGE_STEP_MB: u64 = 64;

/// The most tasks in one snapshot.
const SNAPSHOT_TASKS: usize = 200;

/// How long the id of a message from a phone is remembered.
const SEEN_KEPT_MS: Millis = 7 * 24 * 60 * 60 * 1_000;

/// How often the remembered message ids are looked through for ones to forget.
const SEEN_SWEEP_MS: Millis = 60 * 60 * 1_000;

/// A proof that fails is audited once in this long for each device. A flood of them would
/// only fill the audit log.
const REFUSAL_NOTE_MS: Millis = 60_000;

/// The most approval requests in one snapshot.
const SNAPSHOT_APPROVALS: usize = 100;

/// The setting that says the owner has opened pairing at least once, and so allowed the
/// listener on the network (ADR 0008, point 4).
const SETTING_EXPOSED: &str = "listener.exposed";

pub(crate) const NOT_PAIRED: &str = "This device is not paired with this laptop.";

/// Something for the transport to do on a connection, without having been asked by it.
#[derive(Clone, Debug, PartialEq)]
pub enum Push {
    /// Send this frame. It is not stored: if the connection is gone, it is lost.
    Frame(Frame),
    /// Something waits in the outbox for this connection's device. Fetch it with
    /// [`Engine::link_outbox`] and send it.
    Outbox,
    /// Close the connection, after anything pushed before this.
    Close,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Outgoing {
    pub link: LinkId,
    pub push: Push,
}

/// A session that has just opened.
#[derive(Clone, PartialEq, Eq)]
pub struct Opened {
    pub device_id: DeviceId,
    /// The session token: 32 random bytes that authorise artifact requests. Never logged.
    pub token: [u8; 32],
}

impl fmt::Debug for Opened {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "Opened({}, token ********)", self.device_id)
    }
}

/// The core's answer to one frame.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Reply {
    /// Frames to send, in this order.
    pub frames: Vec<Frame>,
    /// Close the connection after sending them.
    pub close: bool,
    /// Set by the frame that opened a session.
    pub opened: Option<Opened>,
}

impl Reply {
    fn nothing() -> Reply {
        Reply::default()
    }

    pub(crate) fn of(frames: Vec<Frame>) -> Reply {
        Reply {
            frames,
            ..Reply::default()
        }
    }

    pub(crate) fn one(frame: Frame) -> Reply {
        Reply {
            frames: vec![frame],
            ..Reply::default()
        }
    }

    fn closing(mut self) -> Reply {
        self.close = true;
        self
    }

    /// An `error` that answers `to`.
    fn error(to: Option<Uuid>, code: ErrorCode, message: &str) -> Reply {
        Reply::one(Frame::error(to, &ProtocolError::new(code, message)))
    }
}

/// How far a connection has come.
#[derive(Clone, Debug)]
pub(crate) enum Link {
    /// Nothing useful has been said yet.
    New {
        opened_at: Millis,
    },
    /// Its `hello` was answered with a challenge.
    Challenged {
        opened_at: Millis,
        device_id: DeviceId,
        nonce: [u8; 32],
        version: u32,
    },
    /// It holds the open pairing.
    Pairing,
    Session {
        device_id: DeviceId,
    },
    /// It was told to close. Anything more it sends is dropped.
    Closed,
}

/// A device that is or was paired.
#[derive(Clone, Debug)]
pub(crate) struct Known {
    pub row: DeviceRow,
    pub manifest: Manifest,
    /// `None` once the device is unpaired.
    pub tier: Option<WireTier>,
    /// The power group the owner put it in.
    pub group: Option<String>,
    /// What routing was last told about it, as stored. After a restart this is restored as it
    /// is, so the memory equals a replay of the log.
    pub routed: Option<DeviceInfo>,
}

impl Known {
    fn from_row(row: DeviceRow, group: Option<String>) -> Result<Known, CoreError> {
        let corrupt = || CoreError::Corrupt(format!("device {}", row.id));
        let manifest: Manifest = serde_json::from_str(&row.manifest).map_err(|_| corrupt())?;
        let tier = match (row.tier.as_str(), row.public_key.is_some()) {
            ("personal", true) => Some(WireTier::Personal),
            ("worker", true) => Some(WireTier::Worker),
            ("untrusted", false) => None,
            _ => return Err(corrupt()),
        };
        Ok(Known {
            row,
            manifest,
            tier,
            group,
            routed: None,
        })
    }
}

#[derive(Clone, Debug)]
pub(crate) struct Session {
    pub link: LinkId,
    /// What the last heartbeat said. Not kept past the session.
    pub heartbeat: Option<Heartbeat>,
    pub heartbeat_at: Option<Millis>,
    /// SHA-256 of the session token. The token itself is not kept.
    pub token_hash: [u8; 32],
    /// How many more messages the phone may send right now, and when that was last refilled.
    pub allowance: u32,
    pub allowance_at: Millis,
}

/// A session may send this many messages at once, and this many more each second. A phone that
/// goes faster is told to slow down, and nothing it sent then is stored: the session log and
/// the ledger are only ever added to.
const FRAME_BURST: u32 = 200;
const FRAMES_PER_SECOND: Millis = 20;

/// Everything the core holds about phones.
pub(crate) struct Devices {
    desk: Desk,
    /// The connection that answered the open pairing.
    pairing_link: Option<LinkId>,
    /// The fingerprint of the certificate the listener shows.
    fingerprint: Option<[u8; 32]>,
    known: BTreeMap<DeviceId, Known>,
    links: BTreeMap<LinkId, Link>,
    sessions: BTreeMap<DeviceId, Session>,
    next_link: LinkId,
    outgoing: Vec<Outgoing>,
    exposed: bool,
    /// When the remembered message ids were last looked through.
    seen_swept_at: Millis,
    /// When a failed proof was last audited, for each device.
    refusal_noted_at: BTreeMap<DeviceId, Millis>,
}

impl Devices {
    /// Reads the paired devices back. Every one starts offline: phones connect by themselves.
    pub(crate) fn load(db: &mut Database, now: Millis) -> Result<Devices, CoreError> {
        let mut known = BTreeMap::new();
        let mut groups = db.power_groups()?;
        let mut routings = db.routings()?;
        for row in db.devices()? {
            let group = groups.remove(&row.id);
            let routed = routings
                .remove(&row.id)
                .and_then(|json| serde_json::from_str::<DeviceInfo>(&json).ok());
            let mut device = Known::from_row(row, group)?;
            device.routed = routed;
            known.insert(device.manifest.device_id.clone(), device);
        }
        let exposed = db.setting(SETTING_EXPOSED)?.is_some();
        db.write(|w| w.forget_seen_before(now.saturating_sub(SEEN_KEPT_MS)))?;
        Ok(Devices {
            desk: Desk::default(),
            pairing_link: None,
            fingerprint: None,
            known,
            links: BTreeMap::new(),
            sessions: BTreeMap::new(),
            next_link: 1,
            outgoing: Vec::new(),
            exposed,
            seen_swept_at: now,
            refusal_noted_at: BTreeMap::new(),
        })
    }

    /// What the orchestrator knew about phones before a restart: every paired device that has
    /// signed in at least once. This is exactly what replaying the stored events gives.
    pub(crate) fn seen_before(&self) -> Vec<DeviceInfo> {
        self.known
            .values()
            .filter(|device| device.row.last_seen_at.is_some())
            .filter_map(|device| {
                let tier = device.tier?;
                Some(
                    device.routed.clone().unwrap_or_else(|| {
                        routing_info(&device.manifest, tier, device.group.clone())
                    }),
                )
            })
            .collect()
    }

    /// The tier of a device that is paired now.
    pub(crate) fn tier_of(&self, device_id: &DeviceId) -> Option<WireTier> {
        self.known.get(device_id).and_then(|device| device.tier)
    }

    pub(crate) fn manifest_of(&self, device_id: &DeviceId) -> Option<&Manifest> {
        self.known.get(device_id).map(|device| &device.manifest)
    }

    /// The device whose open session has this token.
    pub(crate) fn device_by_token(&self, token: &[u8]) -> Option<DeviceId> {
        let hash: [u8; 32] = Sha256::digest(token).into();
        self.sessions
            .iter()
            .find(|(_, session)| session.token_hash == hash)
            .map(|(id, _)| id.clone())
    }

    /// Takes one message from a session's allowance. False when none is left.
    pub(crate) fn spend_frame(&mut self, device_id: &DeviceId, now: Millis) -> bool {
        let Some(session) = self.sessions.get_mut(device_id) else {
            return true;
        };
        let earned = now.saturating_sub(session.allowance_at) * FRAMES_PER_SECOND / 1_000;
        if earned > 0 {
            // The time worth what was earned is used up; the rest counts towards the next one.
            session.allowance_at += earned * 1_000 / FRAMES_PER_SECOND;
            let earned = u32::try_from(earned).unwrap_or(u32::MAX);
            session.allowance = session.allowance.saturating_add(earned);
            if session.allowance >= FRAME_BURST {
                session.allowance = FRAME_BURST;
                session.allowance_at = now;
            }
        }
        if session.allowance == 0 {
            return false;
        }
        session.allowance -= 1;
        true
    }

    pub(crate) fn set_group(&mut self, device_id: &DeviceId, group: Option<String>) {
        if let Some(device) = self.known.get_mut(device_id) {
            device.group = group;
        }
    }

    /// What routing is told about a paired device now.
    pub(crate) fn routing_of(&self, device_id: &DeviceId) -> Option<DeviceInfo> {
        let device = self.known.get(device_id)?;
        Some(routing_info(
            &device.manifest,
            device.tier?,
            device.group.clone(),
        ))
    }

    /// Sends a frame on a device's open session. False when it has none: the frame is lost.
    pub(crate) fn push_to(&mut self, device_id: &DeviceId, frame: Frame) -> bool {
        match self.sessions.get(device_id).map(|session| session.link) {
            Some(link) => {
                self.push(link, frame);
                true
            }
            None => false,
        }
    }

    /// The device a paired phone's task state goes to, if the task came from one.
    pub(crate) fn origin_of(&self, task: &Task) -> Option<DeviceId> {
        let device_id = task.envelope.origin_device_id.as_ref()?;
        let paired = task.envelope.origin == Origin::N30
            && self
                .known
                .get(device_id)
                .is_some_and(|device| device.tier.is_some());
        paired.then(|| device_id.clone())
    }

    pub(crate) fn is_personal(&self, device_id: &DeviceId) -> bool {
        self.known
            .get(device_id)
            .is_some_and(|device| device.tier == Some(WireTier::Personal))
    }

    /// Every paired device of the personal tier: the ones that are shown approvals.
    pub(crate) fn personal(&self) -> Vec<DeviceId> {
        self.known
            .iter()
            .filter(|(_, device)| device.tier == Some(WireTier::Personal))
            .map(|(id, _)| id.clone())
            .collect()
    }

    /// Tells a device's connection that something waits in its outbox.
    pub(crate) fn outbox_changed(&mut self, device_id: &DeviceId) {
        if let Some(session) = self.sessions.get(device_id) {
            let push = Outgoing {
                link: session.link,
                push: Push::Outbox,
            };
            if self.outgoing.last() != Some(&push) {
                self.outgoing.push(push);
            }
        }
    }

    /// The orchestrator gave a device up as silent: its connection is finished.
    pub(crate) fn went_silent(&mut self, device_id: &DeviceId) {
        if let Some(session) = self.sessions.remove(device_id) {
            self.close(session.link);
        }
    }

    fn close(&mut self, link: LinkId) {
        if let Some(state) = self.links.get_mut(&link) {
            *state = Link::Closed;
            self.outgoing.push(Outgoing {
                link,
                push: Push::Close,
            });
        }
    }

    fn push(&mut self, link: LinkId, frame: Frame) {
        self.outgoing.push(Outgoing {
            link,
            push: Push::Frame(frame),
        });
    }
}

/// The laptop's offset from UTC now, in minutes. A phone gives its hours in the laptop's local
/// time; routing keeps them on the UTC clock.
fn local_offset_min() -> i32 {
    chrono::Local::now().offset().local_minus_utc() / 60
}

/// What routing is told about a phone: what its manifest says, its tier, and its power group.
fn routing_info(manifest: &Manifest, tier: WireTier, group: Option<String>) -> DeviceInfo {
    let mut info = device_info(manifest, tier, local_offset_min());
    info.policy.group = group;
    info
}

fn random_bytes() -> Result<[u8; 32], CoreError> {
    let mut bytes = [0u8; 32];
    getrandom::fill(&mut bytes)
        .map_err(|_| CoreError::Corrupt("no random bytes from the system".to_string()))?;
    Ok(bytes)
}

/// The id of a message that could not be read as a frame, if that much of it can be read.
fn msg_id_of(text: &str) -> Option<Uuid> {
    let value: Value = serde_json::from_str(text).ok()?;
    Uuid::parse_str(value.get("msg_id")?.as_str()?).ok()
}

fn reason_of(error: PairingError) -> &'static str {
    match error {
        PairingError::AlreadyOpen => "already_open",
        PairingError::NoneOpen => "none_open",
        PairingError::Expired => "expired",
        PairingError::Taken => "taken",
        PairingError::BadPublicKey => "bad_public_key",
        PairingError::WrongDeviceId => "wrong_device_id",
        PairingError::BadManifest => "bad_manifest",
        PairingError::NotCompared => "not_compared",
        PairingError::NotConfirmed => "not_confirmed",
        PairingError::WrongPairing => "wrong_pairing",
        PairingError::WrongHash => "wrong_hash",
    }
}

fn tier_name(tier: WireTier) -> &'static str {
    match tier {
        WireTier::Personal => "personal",
        WireTier::Worker => "worker",
    }
}

impl Engine {
    // ---- for the transport ----

    /// The fingerprint of the certificate the listener shows: SHA-256 of its DER form. Pairing
    /// and signing in both need it, so no phone is let in before it is set.
    pub fn set_fingerprint(&mut self, fingerprint: [u8; 32]) {
        self.devices.fingerprint = Some(fingerprint);
    }

    /// Whether the owner has opened pairing at least once. Until then the listener stays on
    /// the loopback address.
    pub fn listener_exposed(&self) -> bool {
        self.devices.exposed
    }

    /// A phone connected.
    pub fn link_open(&mut self, now: Millis) -> LinkId {
        let link = self.devices.next_link;
        self.devices.next_link += 1;
        self.devices
            .links
            .insert(link, Link::New { opened_at: now });
        link
    }

    /// A connection closed, by either side.
    pub fn link_closed(&mut self, now: Millis, link: LinkId) {
        match self.devices.links.remove(&link) {
            Some(Link::Pairing) if self.devices.pairing_link == Some(link) => {
                self.devices.pairing_link = None;
                let who = self.candidate_actor(now);
                if self.devices.desk.cancel() {
                    let _ = self.pairing_failed(now, &who, "connection_closed");
                }
            }
            Some(Link::Session { device_id })
                if self
                    .devices
                    .sessions
                    .get(&device_id)
                    .is_some_and(|session| session.link == link) =>
            {
                self.devices.sessions.remove(&device_id);
                let id = device_id.to_string();
                let gone = self.apply_with(
                    now,
                    Event::DeviceGone {
                        device_id: device_id.clone(),
                    },
                    |w| w.touch_device(&id, now),
                );
                if gone.is_ok()
                    && let Some(device) = self.devices.known.get_mut(&device_id)
                {
                    device.row.last_seen_at = Some(now);
                }
            }
            _ => {}
        }
    }

    /// Takes one message from a connection, as text, and says what to send back.
    pub fn link_frame(&mut self, now: Millis, link: LinkId, text: &str) -> Reply {
        self.sweep(now);
        let state = match self.devices.links.get(&link) {
            None | Some(Link::Closed) => return Reply::nothing().closing(),
            Some(state) => state.clone(),
        };
        let in_session = matches!(state, Link::Session { .. });
        let frame = if text.len() > MAX_FRAME_BYTES {
            Err("The message is larger than a frame may be.".to_string())
        } else {
            Frame::parse(text).map_err(|bad| bad.0)
        };
        let frame = match frame {
            Ok(frame) => frame,
            Err(why) => {
                let reply = Reply::error(msg_id_of(text), ErrorCode::BadMessage, &why);
                // A session survives a bad message. An unknown connection gets one try.
                return if in_session {
                    reply
                } else {
                    self.finish_link(now, link, reply)
                };
            }
        };
        let Some(kind) = frame.kind() else {
            return Reply::error(Some(frame.msg_id), ErrorCode::BadMessage, "Unknown type.");
        };
        let reply = match (state, kind) {
            (Link::New { opened_at }, Kind::Hello) => self.on_hello(link, opened_at, &frame),
            (Link::New { .. } | Link::Pairing, Kind::PairStart) => {
                self.on_pair_start(now, link, &frame)
            }
            (
                Link::Challenged {
                    device_id,
                    nonce,
                    version,
                    ..
                },
                Kind::Proof,
            ) => self.on_proof(now, link, &frame, device_id, nonce, version),
            (Link::Pairing, Kind::PairConfirm) => self.on_pair_confirm(now, link, &frame),
            (Link::Pairing, Kind::Error) => {
                // The owner said no on the phone.
                self.devices.pairing_link = None;
                let who = self.candidate_actor(now);
                if self.devices.desk.cancel() {
                    let _ = self.pairing_failed(now, &who, "canceled_on_phone");
                }
                Err(Reply::nothing().closing())
            }
            (Link::New { .. }, Kind::PairConfirm) => {
                Err(Reply::error(Some(frame.msg_id), ErrorCode::NotPaired, NOT_PAIRED).closing())
            }
            (Link::Session { device_id }, kind) => {
                if !self.devices.spend_frame(&device_id, now) {
                    return Reply::one(Frame::error(
                        Some(frame.msg_id),
                        &ProtocolError {
                            code: ErrorCode::Internal,
                            message: "Too many messages. Slow down and send it again.".to_string(),
                            retryable: true,
                            diagnostics_ref: None,
                        },
                    ));
                }
                return self.on_session_frame(now, link, &device_id, kind, &frame);
            }
            _ => Err(Reply::error(
                Some(frame.msg_id),
                ErrorCode::BadMessage,
                "This message cannot be sent before signing in.",
            )
            .closing()),
        };
        match reply {
            Ok(reply) if !reply.close => reply,
            Ok(reply) | Err(reply) => self.finish_link(now, link, reply),
        }
    }

    /// The messages waiting for the device on this connection with a number above `after_seq`,
    /// oldest first, each with its number. The transport remembers the highest number it sent,
    /// so nothing is sent twice on one connection. A new connection starts again from zero:
    /// whatever was not acknowledged is repeated.
    pub fn link_outbox(&mut self, now: Millis, link: LinkId, after_seq: i64) -> Vec<(i64, Frame)> {
        let Some(Link::Session { device_id }) = self.devices.links.get(&link) else {
            return Vec::new();
        };
        let Ok(rows) = self.db.outbox_for(device_id.as_str(), after_seq, 200) else {
            return Vec::new();
        };
        rows.into_iter()
            .filter_map(|row| {
                let mut frame = Frame::with_id(
                    Uuid::parse_str(&row.msg_id).ok()?,
                    Kind::parse(&row.kind)?,
                    &serde_json::from_str::<Value>(&row.body).ok()?,
                );
                frame.sent_at = Some(now);
                frame.age_ms = Some(now.saturating_sub(row.created_at).max(0));
                Some((row.seq, frame))
            })
            .collect()
    }

    /// What the core wants done on connections since this was last called, in order.
    pub fn take_outgoing(&mut self) -> Vec<Outgoing> {
        std::mem::take(&mut self.devices.outgoing)
    }

    // ---- for the screen ----

    /// Every device that is or was paired, by name.
    pub fn devices(&self) -> Vec<DeviceView> {
        let mut views: Vec<DeviceView> = self
            .devices
            .known
            .values()
            .map(|device| {
                let id = &device.manifest.device_id;
                let session = self.devices.sessions.get(id);
                let beat = session.and_then(|session| session.heartbeat.as_ref());
                let routing = device
                    .tier
                    .map(|tier| routing_info(&device.manifest, tier, device.group.clone()));
                let mut running: Vec<(u64, TaskId)> = self
                    .orchestrator
                    .tasks()
                    .filter(|task| {
                        task.lease
                            .as_ref()
                            .is_some_and(|lease| lease.device_id == *id)
                    })
                    .map(|task| (task.seq, task.envelope.task_id))
                    .collect();
                running.sort();
                DeviceView {
                    id: device.manifest.device_id.clone(),
                    name: device.row.name.clone(),
                    tier: match device.tier {
                        Some(WireTier::Personal) => Tier::Personal,
                        Some(WireTier::Worker) => Tier::Worker,
                        None => Tier::Untrusted,
                    },
                    program: device.manifest.program.as_str().to_string(),
                    model: device.manifest.model.clone(),
                    android_version: device.manifest.android_version.clone(),
                    app_version: device.manifest.app_version.clone(),
                    key_storage: device.manifest.key_storage.as_str().to_string(),
                    online: session.is_some(),
                    unpaired: device.tier.is_none(),
                    paired_at: device.row.paired_at,
                    last_seen_at: device.row.last_seen_at,
                    battery_pct: beat.and_then(|beat| beat.battery_pct),
                    charging: beat.and_then(|beat| beat.charging),
                    network: beat
                        .and_then(|beat| beat.network)
                        .map(|network| network.as_str().to_string()),
                    thermal_level: beat.and_then(|beat| beat.thermal_level),
                    storage_free_mb: beat.and_then(|beat| beat.storage_free_mb),
                    free_slots: beat.map(|beat| beat.free_slots),
                    shizuku_running: beat.and_then(|beat| beat.shizuku_running),
                    last_heartbeat_at: session.and_then(|session| session.heartbeat_at),
                    slots: routing.as_ref().map_or(0, |info| info.slots),
                    capabilities: routing
                        .map(|info| info.capabilities.into_keys().collect())
                        .unwrap_or_default(),
                    running: running.into_iter().map(|(_, id)| id).collect(),
                    power_group: device.group.clone(),
                }
            })
            .collect();
        views.sort_by(|a, b| (&a.name, &a.id).cmp(&(&b.name, &b.id)));
        views
    }

    /// The open pairing, if there is one.
    pub fn pairing(&mut self, now: Millis) -> Option<PairingView> {
        self.sweep(now);
        let pairing = self.devices.desk.current(now)?;
        let candidate = pairing.candidate();
        Some(PairingView {
            code: pairing.code().as_str().to_string(),
            tier: pairing.tier,
            stage: match pairing.stage() {
                Stage::Waiting => PairingStage::Waiting,
                Stage::Compare => PairingStage::Compare,
                Stage::Confirmed => PairingStage::Confirmed,
            },
            expires_at: pairing.expires_at,
            check_string: candidate.map(|candidate| candidate.check_string.clone()),
            device_id: candidate.map(|candidate| candidate.device_id.clone()),
            device_name: candidate.map(|candidate| candidate.manifest.display_name.clone()),
            device_model: candidate.map(|candidate| candidate.manifest.model.clone()),
        })
    }

    /// "Pair a device": makes a one-time code for the owner to type into the phone. The owner
    /// chooses the tier here; a device cannot claim one.
    pub fn open_pairing(&mut self, now: Millis, tier: WireTier) -> Result<PairingView, CoreError> {
        self.check_running()?;
        self.sweep(now);
        self.devices
            .desk
            .open(now, tier, Code::random())
            .map_err(|error| CoreError::BadRequest(error.to_string()))?;
        let first_time = !self.devices.exposed;
        let detail = json!({ "tier": tier_name(tier) }).to_string();
        let written = self.db.write(|w| {
            w.append_audit(now, "owner", "pairing.open", None, &detail)?;
            if first_time {
                w.put_setting(SETTING_EXPOSED, "1", now)?;
            }
            Ok(())
        });
        if let Err(error) = written {
            self.devices.desk.cancel();
            return Err(error.into());
        }
        self.devices.exposed = true;
        self.pairing(now)
            .ok_or_else(|| CoreError::Corrupt("the pairing that was just opened".to_string()))
    }

    /// The owner says on the laptop that the two check strings match.
    pub fn confirm_pairing(&mut self, now: Millis) -> Result<PairingView, CoreError> {
        self.check_running()?;
        self.sweep(now);
        let pairing_id = self
            .devices
            .desk
            .confirm_on_laptop(now)
            .map_err(|error| CoreError::BadRequest(error.to_string()))?;
        if let Some(link) = self.devices.pairing_link {
            let frame = Frame::new(
                Kind::PairLaptopConfirmed,
                &PairLaptopConfirmed { pairing_id },
            );
            self.devices.push(link, frame);
        }
        self.pairing(now)
            .ok_or_else(|| CoreError::BadRequest(PairingError::NoneOpen.to_string()))
    }

    /// The owner says no on the laptop, or closes the pairing before a phone answered.
    pub fn cancel_pairing(&mut self, now: Millis) -> Result<(), CoreError> {
        self.sweep(now);
        if !self.devices.desk.cancel() {
            return Err(CoreError::BadRequest(PairingError::NoneOpen.to_string()));
        }
        if let Some(link) = self.devices.pairing_link.take() {
            let told = ProtocolError::new(
                ErrorCode::Canceled,
                "The pairing was canceled on the laptop.",
            );
            self.devices.push(link, Frame::error(None, &told));
            self.devices.close(link);
        }
        self.pairing_failed(now, "owner", "canceled_on_laptop")
    }

    /// "Unpair device": deletes the device's key, closes its connection, and is audited.
    pub fn unpair_device(
        &mut self,
        now: Millis,
        id: &DeviceId,
        reason: Option<&str>,
    ) -> Result<(), CoreError> {
        let session = self.unpair(now, id, "owner", reason)?;
        if let Some(session) = session {
            let frame = Frame::new(
                Kind::Unpair,
                &Unpair {
                    reason: reason.map(|text| self.redactor.redact(text)),
                },
            );
            self.devices.push(session.link, frame);
            self.devices.close(session.link);
        }
        Ok(())
    }

    // ---- inside ----

    /// Closes what has run out of time: the pairing, connections that never signed in, and
    /// approval requests nobody answered.
    pub(crate) fn sweep(&mut self, now: Millis) {
        self.expire_approvals(now);
        if now.saturating_sub(self.devices.seen_swept_at) >= SEEN_SWEEP_MS {
            self.devices.seen_swept_at = now;
            let _ = self
                .db
                .write(|w| w.forget_seen_before(now.saturating_sub(SEEN_KEPT_MS)));
        }
        if self.devices.desk.expire(now) {
            if let Some(link) = self.devices.pairing_link.take() {
                let told = ProtocolError::new(ErrorCode::NotPaired, "The pairing code ran out.");
                self.devices.push(link, Frame::error(None, &told));
                self.devices.close(link);
            }
            let _ = self.pairing_failed(now, "system", reason_of(PairingError::Expired));
        }
        let late: Vec<LinkId> = self
            .devices
            .links
            .iter()
            .filter_map(|(link, state)| match state {
                Link::New { opened_at } | Link::Challenged { opened_at, .. }
                    if now.saturating_sub(*opened_at) >= SIGN_IN_MS =>
                {
                    Some(*link)
                }
                _ => None,
            })
            .collect();
        for link in late {
            self.devices.close(link);
        }
    }

    /// Marks a connection as finished after an answer that closes it. A pairing ends with its
    /// connection, also when the laptop is the one to close it: otherwise the pairing would
    /// stay held by a connection that is gone, and nobody else could answer it.
    fn finish_link(&mut self, now: Millis, link: LinkId, mut reply: Reply) -> Reply {
        if self.devices.pairing_link == Some(link) {
            self.devices.pairing_link = None;
            let who = self.candidate_actor(now);
            if self.devices.desk.cancel() {
                let _ = self.pairing_failed(now, &who, "connection_closed");
            }
        }
        if let Some(state) = self.devices.links.get_mut(&link) {
            *state = Link::Closed;
        }
        reply.close = true;
        reply
    }

    pub(crate) fn check_running(&self) -> Result<(), CoreError> {
        match &self.stopped {
            Some(why) => Err(CoreError::Stopped(why.clone())),
            None => Ok(()),
        }
    }

    /// Writes one audit row that no event of the orchestrator stands behind.
    pub(crate) fn record(
        &mut self,
        now: Millis,
        actor: &str,
        action: &str,
        subject: Option<&str>,
        mut detail: Value,
    ) -> Result<(), CoreError> {
        self.check_running()?;
        self.redactor.redact_json(&mut detail);
        let detail = detail.to_string();
        self.db
            .write(|w| w.append_audit(now, actor, action, subject, &detail))?;
        Ok(())
    }

    /// Who the phone of the open pairing is, for the audit log.
    fn candidate_actor(&mut self, now: Millis) -> String {
        self.devices
            .desk
            .current(now)
            .and_then(|pairing| pairing.candidate())
            .map_or_else(
                || "system".to_string(),
                |candidate| format!("device:{}", candidate.device_id),
            )
    }

    fn pairing_failed(&mut self, now: Millis, actor: &str, reason: &str) -> Result<(), CoreError> {
        self.emit(now, "pairing.failed", json!({ "reason": reason }));
        self.record(
            now,
            actor,
            "pairing.failed",
            None,
            json!({ "reason": reason }),
        )
    }

    fn on_hello(&mut self, link: LinkId, opened_at: Millis, frame: &Frame) -> Result<Reply, Reply> {
        let to = Some(frame.msg_id);
        let hello: Hello = frame
            .body_as()
            .map_err(|bad| Reply::error(to, ErrorCode::BadMessage, &bad.0))?;
        let Some(version) = choose_version(&hello.versions) else {
            return Err(Reply::error(
                to,
                ErrorCode::UnsupportedVersion,
                "This laptop speaks version 1 of the protocol only.",
            ));
        };
        let paired = self
            .devices
            .known
            .get(&hello.device_id)
            .is_some_and(|device| device.tier.is_some());
        if !paired {
            // One answer, and nothing more.
            return Err(Reply::error(to, ErrorCode::NotPaired, NOT_PAIRED));
        }
        let nonce = random_bytes()
            .map_err(|_| Reply::error(to, ErrorCode::Internal, "The laptop could not answer."))?;
        self.devices.links.insert(
            link,
            Link::Challenged {
                opened_at,
                device_id: hello.device_id,
                nonce,
                version,
            },
        );
        Ok(Reply::one(Frame::reply(
            frame,
            Kind::Challenge,
            &Challenge {
                nonce: encode_base64(&nonce),
                version,
            },
        )))
    }

    fn on_proof(
        &mut self,
        now: Millis,
        link: LinkId,
        frame: &Frame,
        device_id: DeviceId,
        nonce: [u8; 32],
        version: u32,
    ) -> Result<Reply, Reply> {
        let to = Some(frame.msg_id);
        let not_paired = || Reply::error(to, ErrorCode::NotPaired, NOT_PAIRED);
        let internal = || Reply::error(to, ErrorCode::Internal, "The laptop could not answer.");
        let proof: Proof = frame
            .body_as()
            .map_err(|bad| Reply::error(to, ErrorCode::BadMessage, &bad.0))?;
        let fingerprint = self.devices.fingerprint.ok_or_else(internal)?;
        // The device may have been unpaired since its hello.
        let (public_key, tier) = self
            .devices
            .known
            .get(&device_id)
            .and_then(|device| Some((device.row.public_key.clone()?, device.tier?)))
            .ok_or_else(not_paired)?;
        let signature = decode_base64(&proof.signature).unwrap_or_default();
        if !verify_proof(
            &public_key,
            &nonce,
            &fingerprint,
            &device_id,
            version,
            &signature,
        ) {
            let noted = self.devices.refusal_noted_at.get(&device_id).copied();
            if noted.is_none_or(|at| now.saturating_sub(at) >= REFUSAL_NOTE_MS) {
                self.devices.refusal_noted_at.insert(device_id.clone(), now);
                let _ = self.record(
                    now,
                    &format!("device:{device_id}"),
                    "session.refused",
                    Some(device_id.as_str()),
                    json!({ "reason": "bad_proof" }),
                );
            }
            return Err(not_paired());
        }
        let manifest = read_manifest(&proof.manifest)
            .ok()
            .filter(|manifest| manifest.device_id == device_id)
            .ok_or_else(|| {
                Reply::error(
                    to,
                    ErrorCode::BadMessage,
                    "The manifest does not belong to this device.",
                )
            })?;
        let token = random_bytes().map_err(|_| internal())?;
        let max_artifact_bytes = self.artifact_limit.min(manifest.limits.max_artifact_bytes);
        self.open_session(
            now,
            link,
            &device_id,
            tier,
            manifest,
            proof.manifest,
            &token,
        )
        .map_err(|_| internal())?;
        let welcome = Welcome {
            session_token: encode_base64(&token),
            heartbeat_interval_ms: u64::try_from(self.config.heartbeat_ms).unwrap_or(10_000),
            lease_ms: u64::try_from(self.config.lease_ms).unwrap_or(30_000),
            tier,
            limits: WelcomeLimits {
                max_frame_bytes: MAX_FRAME_BYTES as u64,
                max_artifact_bytes,
            },
        };
        Ok(Reply {
            frames: vec![Frame::reply(frame, Kind::Welcome, &welcome)],
            close: false,
            opened: Some(Opened { device_id, token }),
        })
    }

    /// Stores the device's new manifest and tells the orchestrator it is here, as one write.
    #[allow(clippy::too_many_arguments)]
    fn open_session(
        &mut self,
        now: Millis,
        link: LinkId,
        device_id: &DeviceId,
        tier: WireTier,
        manifest: Manifest,
        mut manifest_json: Value,
        token: &[u8; 32],
    ) -> Result<(), CoreError> {
        // An older connection of the same device is finished: the newest one is the device.
        if let Some(old) = self.devices.sessions.remove(device_id) {
            self.devices.close(old.link);
        }
        self.redactor.redact_json(&mut manifest_json);
        let mut row = self
            .devices
            .known
            .get(device_id)
            .map(|device| device.row.clone())
            .ok_or(CoreError::NoSuchDevice)?;
        row.name = self.redactor.redact(&manifest.display_name);
        row.program = manifest.program.as_str().to_string();
        row.key_storage = manifest.key_storage.as_str().to_string();
        row.manifest = manifest_json.to_string();
        row.last_seen_at = Some(now);
        let group = self
            .devices
            .known
            .get(device_id)
            .and_then(|device| device.group.clone());
        let device = routing_info(&manifest, tier, group.clone());
        self.apply_with(now, Event::DeviceSeen { device }, |w| w.put_device(&row))?;
        self.devices.known.insert(
            device_id.clone(),
            Known {
                row,
                manifest,
                tier: Some(tier),
                group,
                routed: None,
            },
        );
        self.devices.sessions.insert(
            device_id.clone(),
            Session {
                link,
                heartbeat: None,
                heartbeat_at: None,
                token_hash: Sha256::digest(token).into(),
                allowance: FRAME_BURST,
                allowance_at: now,
            },
        );
        self.devices.links.insert(
            link,
            Link::Session {
                device_id: device_id.clone(),
            },
        );
        // Whatever was not acknowledged before is sent again on this connection.
        if self
            .db
            .outbox_for(device_id.as_str(), 0, 1)
            .is_ok_and(|waiting| !waiting.is_empty())
        {
            self.devices.outbox_changed(device_id);
        }
        Ok(())
    }

    fn on_pair_start(&mut self, now: Millis, link: LinkId, frame: &Frame) -> Result<Reply, Reply> {
        let to = Some(frame.msg_id);
        let refused = || Reply::error(to, ErrorCode::NotPaired, "Pairing was refused.");
        let start: PairStart = frame
            .body_as()
            .map_err(|bad| Reply::error(to, ErrorCode::BadMessage, &bad.0))?;
        let fingerprint = self.devices.fingerprint.ok_or_else(refused)?;
        // Another connection holds the pairing. A stranger cannot take it over.
        if self
            .devices
            .pairing_link
            .is_some_and(|holder| holder != link)
        {
            return Err(refused());
        }
        let public_key = decode_base64(&start.public_key).unwrap_or_default();
        let started = self
            .devices
            .desk
            .start(
                now,
                &fingerprint,
                &public_key,
                &start.manifest,
                Uuid::new_v4(),
            )
            .map(|candidate| {
                (
                    candidate.pairing_id,
                    candidate.device_id.clone(),
                    candidate.manifest.display_name.clone(),
                    candidate.manifest.model.clone(),
                )
            });
        match started {
            Ok((pairing_id, device_id, name, model)) => {
                if self.devices.pairing_link.is_none() {
                    self.devices.pairing_link = Some(link);
                    self.devices.links.insert(link, Link::Pairing);
                    let _ = self.record(
                        now,
                        &format!("device:{device_id}"),
                        "pairing.start",
                        Some(device_id.as_str()),
                        json!({ "name": name, "model": model }),
                    );
                }
                Ok(Reply::one(Frame::reply(
                    frame,
                    Kind::PairReady,
                    &PairReady { pairing_id },
                )))
            }
            Err(_) => Err(refused()),
        }
    }

    fn on_pair_confirm(
        &mut self,
        now: Millis,
        link: LinkId,
        frame: &Frame,
    ) -> Result<Reply, Reply> {
        let to = Some(frame.msg_id);
        let refused = || Reply::error(to, ErrorCode::NotPaired, "Pairing was refused.");
        if self.devices.pairing_link != Some(link) {
            return Err(refused());
        }
        let confirm: PairConfirm = frame
            .body_as()
            .map_err(|bad| Reply::error(to, ErrorCode::BadMessage, &bad.0))?;
        let who = self.candidate_actor(now);
        // Right or wrong, this closes the pairing: a code is for one use.
        self.devices.pairing_link = None;
        match self
            .devices
            .desk
            .finish(now, confirm.pairing_id, &confirm.keyed_hash)
        {
            Ok(paired) => match self.store_paired(now, paired) {
                Ok(done) => Ok(Reply::one(Frame::reply(frame, Kind::PairDone, &done)).closing()),
                Err(_) => Err(Reply::error(
                    to,
                    ErrorCode::Internal,
                    "The laptop could not store the pairing. Pair again with a new code.",
                )),
            },
            Err(error) => {
                let _ = self.pairing_failed(now, &who, reason_of(error));
                Err(refused())
            }
        }
    }

    /// Stores a device whose pairing has just finished.
    fn store_paired(&mut self, now: Millis, paired: Paired) -> Result<PairDone, CoreError> {
        self.check_running()?;
        let mut manifest_json = paired.manifest_json;
        self.redactor.redact_json(&mut manifest_json);
        let name = self.redactor.redact(&paired.manifest.display_name);
        let row = DeviceRow {
            id: paired.device_id.to_string(),
            name: name.clone(),
            tier: tier_name(paired.tier).to_string(),
            public_key: Some(paired.public_key),
            key_storage: paired.manifest.key_storage.as_str().to_string(),
            program: paired.manifest.program.as_str().to_string(),
            manifest: manifest_json.to_string(),
            paired_at: now,
            // Not until it signs in: the orchestrator learns of a device when it first does.
            last_seen_at: None,
            unpaired_at: None,
        };
        let detail = json!({
            "name": name,
            "tier": tier_name(paired.tier),
            "program": row.program,
            "model": paired.manifest.model,
            "key_storage": row.key_storage,
        })
        .to_string();
        // The same phone may be paired again without having been unpaired, perhaps with another
        // tier. What the orchestrator knew of it is taken away with a stored event, so that a
        // replay agrees, and it learns of the device afresh when the phone next signs in. A
        // session under the old choice does not go on.
        let old_session = self.devices.sessions.remove(&paired.device_id);
        let known_to_routing = self
            .devices
            .known
            .get(&paired.device_id)
            .is_some_and(|device| device.row.last_seen_at.is_some());
        let store = |w: &geeg_storage::Writer<'_>| {
            w.put_device(&row)?;
            w.append_audit(now, "owner", "device.pair", Some(&row.id), &detail)?;
            Ok(())
        };
        if known_to_routing || old_session.is_some() {
            let device_id = paired.device_id.clone();
            self.apply_with(now, Event::DeviceRemoved { device_id }, store)?;
        } else {
            self.db.write(store)?;
        }
        if let Some(session) = old_session {
            self.devices.close(session.link);
        }
        self.emit(
            now,
            "device.paired",
            json!({ "device.id": row.id, "tier": tier_name(paired.tier) }),
        );
        // Pairing again keeps the power group the owner chose.
        let group = self
            .devices
            .known
            .get(&paired.device_id)
            .and_then(|device| device.group.clone());
        self.devices.known.insert(
            paired.device_id.clone(),
            Known {
                row,
                manifest: paired.manifest,
                tier: Some(paired.tier),
                group,
                routed: None,
            },
        );
        Ok(PairDone {
            device_id: paired.device_id,
            display_name: name,
            tier: paired.tier,
        })
    }

    /// Unpairs a device and returns the session it had, which the caller closes.
    fn unpair(
        &mut self,
        now: Millis,
        id: &DeviceId,
        actor: &str,
        reason: Option<&str>,
    ) -> Result<Option<Session>, CoreError> {
        let name = match self.devices.known.get(id) {
            Some(device) if device.tier.is_some() => device.row.name.clone(),
            _ => return Err(CoreError::NoSuchDevice),
        };
        let mut detail = json!({ "name": name, "reason": reason });
        self.redactor.redact_json(&mut detail);
        let detail = detail.to_string();
        let text = id.to_string();
        // Taken out first: the orchestrator will say the device went offline, and this
        // connection is closed by the caller, after the device has been told.
        let session = self.devices.sessions.remove(id);
        let removed = self.apply_with(
            now,
            Event::DeviceRemoved {
                device_id: id.clone(),
            },
            |w| {
                w.unpair_device(&text, now)?;
                w.append_audit(now, actor, "device.unpair", Some(&text), &detail)?;
                Ok(())
            },
        );
        if let Err(error) = removed {
            if let Some(session) = session {
                self.devices.sessions.insert(id.clone(), session);
            }
            return Err(error);
        }
        if let Some(device) = self.devices.known.get_mut(id) {
            device.tier = None;
            device.row.public_key = None;
            device.row.tier = "untrusted".to_string();
            device.row.unpaired_at = Some(now);
        }
        self.emit(now, "device.unpaired", json!({ "device.id": text }));
        Ok(session)
    }

    /// A message on a connection that has signed in.
    fn on_session_frame(
        &mut self,
        now: Millis,
        link: LinkId,
        device_id: &DeviceId,
        kind: Kind,
        frame: &Frame,
    ) -> Reply {
        let to = Some(frame.msg_id);
        let answer = match kind {
            Kind::Heartbeat => self.on_heartbeat(now, device_id, frame),
            Kind::TaskSubmit => self.on_submit(now, device_id, frame),
            Kind::ApprovalAnswer => self.on_approval_answer(now, device_id, frame),
            Kind::SyncRequest => Ok(Reply::one(Frame::reply(
                frame,
                Kind::SyncSnapshot,
                &self.snapshot_for(device_id),
            ))),
            Kind::Ack => {
                if let Some(re) = frame.re {
                    let (device, msg) = (device_id.to_string(), re.to_string());
                    let _ = self.db.write(|w| w.ack_outbox(&device, &msg));
                }
                Ok(Reply::nothing())
            }
            Kind::Unpair => {
                let unpair: Unpair = frame.body_as().unwrap_or_default();
                let actor = format!("device:{device_id}");
                self.unpair(now, device_id, &actor, unpair.reason.as_deref())
                    .map(|_| Reply::one(Frame::ack(frame.msg_id)).closing())
            }
            // The phone reports a problem of its own. There is nothing to answer.
            Kind::Error => {
                self.emit(
                    now,
                    "device.error",
                    json!({ "device.id": device_id, "error.code": frame.body.get("code") }),
                );
                Ok(Reply::nothing())
            }
            Kind::TaskClaim => self.on_claim(now, device_id, frame),
            Kind::TaskDecline => self.on_decline(now, device_id, frame),
            Kind::TaskProgress => self.on_progress(now, device_id, frame),
            Kind::TaskResult => self.on_result(now, device_id, frame),
            Kind::LedgerAppend => self.on_ledger(now, device_id, frame),
            _ => Ok(Reply::error(
                to,
                ErrorCode::BadMessage,
                "A phone does not send this message.",
            )),
        };
        match answer {
            Ok(reply) if reply.close => self.finish_link(now, link, reply),
            Ok(reply) => reply,
            Err(CoreError::Refused(error)) => Reply::one(Frame::error(to, &error)),
            Err(CoreError::BadRequest(message)) => {
                Reply::error(to, ErrorCode::BadMessage, &message)
            }
            // The message is not lost: the phone keeps it and sends it again.
            Err(_) => Reply::error(
                to,
                ErrorCode::Internal,
                "The laptop could not take this message now.",
            ),
        }
    }

    fn on_heartbeat(
        &mut self,
        now: Millis,
        device_id: &DeviceId,
        frame: &Frame,
    ) -> Result<Reply, CoreError> {
        let beat: Heartbeat = frame
            .body_as()
            .map_err(|bad| CoreError::BadRequest(bad.0))?;
        // What the phone says about its power, heat, slots and storage is stored only when it
        // changed: routing waits on it, and a replay must see it too. It goes in before the
        // heartbeat, so that the routing the heartbeat sets off already knows it (found by the
        // tester).
        let status = DeviceStatus {
            battery_pct: beat.battery_pct,
            charging: beat.charging,
            thermal_level: beat.thermal_level,
            storage_free_mb: beat
                .storage_free_mb
                .map(|mb| mb / STORAGE_STEP_MB * STORAGE_STEP_MB),
            free_slots: Some(beat.free_slots),
            shizuku_running: beat.shizuku_running,
        };
        let known = self
            .orchestrator
            .device(device_id)
            .and_then(|device| device.status.as_ref());
        if known != Some(&status) {
            self.apply(
                now,
                Event::DeviceStatus {
                    device_id: device_id.clone(),
                    status,
                },
            )?;
        }
        let effects = self.apply(
            now,
            Event::Heartbeat {
                device_id: device_id.clone(),
                leases: beat.leases.clone(),
            },
        )?;
        if let Some(session) = self.devices.sessions.get_mut(device_id) {
            session.heartbeat = Some(beat);
            session.heartbeat_at = Some(now);
        }
        let ack = effects
            .into_iter()
            .find_map(|effect| match effect {
                Effect::HeartbeatAck {
                    renewed, abandon, ..
                } => Some(HeartbeatAck { renewed, abandon }),
                _ => None,
            })
            .unwrap_or(HeartbeatAck {
                renewed: Vec::new(),
                abandon: Vec::new(),
            });
        Ok(Reply::one(Frame::reply(frame, Kind::HeartbeatAck, &ack)))
    }

    /// `task.submit` from the N30.
    fn on_submit(
        &mut self,
        now: Millis,
        device_id: &DeviceId,
        frame: &Frame,
    ) -> Result<Reply, CoreError> {
        if !self.devices.is_personal(device_id) {
            // In version 1 a worker cannot submit a task.
            let error = ProtocolError::new(
                ErrorCode::PolicyBlocked,
                "Only the owner's own phone can send tasks.",
            );
            self.record(
                now,
                &format!("device:{device_id}"),
                "request.refused",
                None,
                json!({ "code": error.code, "message": error.message, "type": "task.submit" }),
            )?;
            return Err(CoreError::Refused(error));
        }
        let submit: TaskSubmit = frame
            .body_as()
            .map_err(|bad| CoreError::BadRequest(bad.0))?;
        if !self.redactor.is_clean(&submit.idempotency_key) {
            return Err(CoreError::BadRequest(
                "The idempotency key looks like a secret. Use a plain id.".to_string(),
            ));
        }
        let accepted = |task_id: TaskId, idempotency_key: String, duplicate: bool| {
            Reply {
                frames: vec![
                    Frame::reply(
                        frame,
                        Kind::TaskAccepted,
                        &TaskAccepted {
                            task_id,
                            idempotency_key,
                            duplicate,
                        },
                    ),
                    // The phone learns the task's id before it takes the message out of its outbox.
                    Frame::ack(frame.msg_id),
                ],
                ..Reply::default()
            }
        };
        let (device, msg_id) = (device_id.to_string(), frame.msg_id.to_string());
        // A repeat of a message that was stored is answered from what is stored, and is not
        // acted on a second time.
        if self.db.message_seen(&device, &msg_id)?
            && let Some(task_id) = self.task_by_key(device_id, &submit.idempotency_key)
        {
            return Ok(accepted(task_id, submit.idempotency_key, true));
        }
        let envelope = submit.into_envelope(TaskId(Uuid::new_v4()), device_id.clone(), now);
        let as_json = serde_json::to_value(&envelope)
            .map_err(|_| CoreError::BadRequest("The task could not be read.".to_string()))?;
        if let Err(invalid) = schema::validate(Schema::TaskEnvelope, &as_json) {
            return Err(CoreError::BadRequest(format!(
                "The task is not valid: it {invalid}."
            )));
        }
        let effects = self.apply_with(
            now,
            Event::Submit {
                tasks: vec![envelope],
            },
            |w| {
                w.mark_seen(&device, &msg_id, "task.submit", now)
                    .map(|_| ())
            },
        )?;
        for effect in effects {
            match effect {
                Effect::Accepted {
                    task_id,
                    idempotency_key,
                    duplicate,
                } => return Ok(accepted(task_id, idempotency_key, duplicate)),
                Effect::Refused { error } => return Err(CoreError::Refused(error)),
                _ => {}
            }
        }
        Err(CoreError::Corrupt(
            "the submission was neither accepted nor refused".to_string(),
        ))
    }

    fn task_by_key(&self, device_id: &DeviceId, key: &str) -> Option<TaskId> {
        self.orchestrator
            .tasks()
            .find(|task| {
                let envelope = &task.envelope;
                envelope.origin == Origin::N30
                    && envelope.origin_device_id.as_ref() == Some(device_id)
                    && envelope.idempotency_key == key
            })
            .map(|task| task.envelope.task_id)
    }

    /// Where the device's own tasks stand: the ones that changed last first, as many as fit in
    /// one frame.
    fn snapshot_for(&self, device_id: &DeviceId) -> SyncSnapshot {
        let mut tasks: Vec<&Task> = self
            .orchestrator
            .tasks()
            .filter(|task| {
                task.envelope.origin == Origin::N30
                    && task.envelope.origin_device_id.as_ref() == Some(device_id)
            })
            .collect();
        tasks.sort_by_key(|task| std::cmp::Reverse((task.updated_at, task.seq)));
        // Room is left for the frame around the lists.
        let mut room = MAX_FRAME_BYTES.saturating_sub(16 * 1024);
        // What waits for an answer comes first: it is what the owner must act on. Only the
        // owner's own phone is shown it.
        let mut approvals = Vec::new();
        if self.devices.is_personal(device_id) {
            for request in self
                .approvals_pending()
                .iter()
                .take(SNAPSHOT_APPROVALS)
                .map(|approval| approval.request())
            {
                let size =
                    serde_json::to_string(&request).map_or(usize::MAX, |text| text.len() + 1);
                if size > room {
                    break;
                }
                room -= size;
                approvals.push(request);
            }
        }
        let mut listed = Vec::new();
        for task in tasks.into_iter().take(SNAPSHOT_TASKS) {
            let entry = SnapshotTask {
                task_id: task.envelope.task_id,
                state: task.state,
                goal: Some(task.envelope.goal.clone()),
                error: task.error.clone(),
                summary: summary_of(task),
                updated_at: task.updated_at,
            };
            let size = serde_json::to_string(&entry).map_or(usize::MAX, |text| text.len() + 1);
            if size > room {
                break;
            }
            room -= size;
            listed.push(entry);
        }
        SyncSnapshot {
            tasks: listed,
            approvals,
        }
    }
}

/// The summary of the result that settled a task, when it succeeded.
fn summary_of(task: &Task) -> Option<String> {
    (task.state == State::Succeeded)
        .then(|| {
            task.result
                .as_ref()
                .map(|result| result.report.summary.clone())
        })
        .flatten()
}

/// What a phone is told when one of its tasks changes state.
pub(crate) fn state_message(task: &Task, effect: &Effect, now: Millis) -> Option<TaskStateBody> {
    let Effect::StateChanged {
        task_id,
        to,
        attempt,
        error,
        ..
    } = effect
    else {
        return None;
    };
    Some(TaskStateBody {
        task_id: *task_id,
        state: *to,
        attempt: (*attempt > 0).then_some(*attempt),
        error: error.clone(),
        summary: (*to == State::Succeeded)
            .then(|| summary_of(task))
            .flatten(),
        updated_at: now,
    })
}
