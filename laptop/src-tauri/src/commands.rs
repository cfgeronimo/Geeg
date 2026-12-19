//! What the web view may ask the core for: typed commands, each with its own input check.
//!
//! The functions here are plain: they take the runtime and their arguments. The Tauri wrappers
//! in `lib.rs` only pass things through, so these are what the tests call.

use std::net::UdpSocket;
use std::path::Path;
use std::sync::{Arc, Mutex, MutexGuard};

use geeg_core::{
    ApprovalView, ArtifactView, CoreError, Created, DeviceView, LedgerView, NewTask, PairingView,
    Runtime, Sink, TaskView,
};
use geeg_orchestrator::Decision;
use geeg_protocol::messages::{ApprovalDecision, ApprovalScope, WireTier};
use geeg_protocol::types::{DeviceId, TaskId};
use geeg_secrets::Protector;
use geeg_transport::{Bind, DEFAULT_PORT, Identity, Listener};
use serde::Serialize;
use uuid::Uuid;

/// An error as the web view receives it: a code to act on and a message that is safe to show.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct UiError {
    pub code: String,
    pub message: String,
}

impl From<CoreError> for UiError {
    fn from(error: CoreError) -> UiError {
        let code = match &error {
            CoreError::BadRequest(_) => "bad_request".to_string(),
            CoreError::Refused(refused) => refused.code.as_str().to_string(),
            CoreError::NotFound | CoreError::NoSuchDevice | CoreError::NoSuchApproval => {
                "not_found".to_string()
            }
            CoreError::Stopped(_) => "stopped".to_string(),
            CoreError::AlreadyRunning => "already_running".to_string(),
            CoreError::Storage(_) | CoreError::Secrets(_) | CoreError::Corrupt(_) => {
                "internal".to_string()
            }
        };
        UiError {
            code,
            message: error.to_string(),
        }
    }
}

/// How the listener for phones is set up.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct ListenerSettings {
    pub port: u16,
    /// Never leave the loopback address, whatever the owner has opened. The end-to-end run
    /// sets this, so that it never makes Windows ask about the network.
    pub loopback_only: bool,
}

impl Default for ListenerSettings {
    fn default() -> ListenerSettings {
        ListenerSettings {
            port: DEFAULT_PORT,
            loopback_only: false,
        }
    }
}

/// Where the listener belongs: on the loopback address until the owner first opens pairing,
/// on the network after that (ADR 0008, point 4).
pub fn bind_for(exposed: bool, settings: &ListenerSettings) -> Bind {
    if exposed && !settings.loopback_only {
        Bind::Network(settings.port)
    } else {
        Bind::Loopback(settings.port)
    }
}

/// The listener for phones, and what the app needs to start it again elsewhere.
struct Phones {
    /// `None` until [`AppState::start_listener`] has read or made the certificate.
    identity: Option<Identity>,
    settings: ListenerSettings,
    listener: Option<Listener>,
    /// What the running listener was asked to bind.
    bound: Option<Bind>,
    problem: Option<String>,
}

/// What the app holds for its commands: the running core, or why it could not start.
pub struct AppState {
    core: Result<Arc<Runtime>, String>,
    fake_device: bool,
    phones: Mutex<Phones>,
    /// The providers' keys, under DPAPI. `None` when the core could not start.
    keys: Option<geeg_secrets::ProviderKeys>,
    /// The app's data folder. `None` when it could not be found.
    data_dir: Option<std::path::PathBuf>,
    /// What a restore or an import at this start did, to tell the owner once.
    notice: Option<String>,
}

const NOT_STARTED: &str = "The listener for phones has not been started.";

impl AppState {
    pub fn started(runtime: Runtime, fake_device: bool) -> AppState {
        AppState {
            core: Ok(Arc::new(runtime)),
            fake_device,
            phones: Mutex::new(Phones {
                identity: None,
                settings: ListenerSettings::default(),
                listener: None,
                bound: None,
                problem: Some(NOT_STARTED.to_string()),
            }),
            keys: None,
            data_dir: None,
            notice: None,
        }
    }

    /// The same, with the store of the providers' keys.
    pub fn with_keys(mut self, keys: geeg_secrets::ProviderKeys) -> AppState {
        self.keys = Some(keys);
        self
    }

    /// The same, with the app's data folder.
    pub fn with_data_dir(mut self, dir: std::path::PathBuf) -> AppState {
        self.data_dir = Some(dir);
        self
    }

    /// The same, with something to tell the owner at this start.
    pub fn with_notice(mut self, notice: Option<String>) -> AppState {
        self.notice = notice;
        self
    }

    /// The app's data folder.
    pub fn data_dir(&self) -> Result<&Path, UiError> {
        self.data_dir.as_deref().ok_or_else(|| UiError {
            code: "not_ready".to_string(),
            message: "The app's data folder is not known.".to_string(),
        })
    }

    pub fn keys(&self) -> Result<&geeg_secrets::ProviderKeys, UiError> {
        self.keys.as_ref().ok_or_else(|| UiError {
            code: "not_ready".to_string(),
            message: "The store of keys is not open.".to_string(),
        })
    }

    /// The core could not start. The app still opens, and shows the message.
    pub fn failed(message: String) -> AppState {
        AppState {
            core: Err(message.clone()),
            fake_device: false,
            phones: Mutex::new(Phones {
                identity: None,
                settings: ListenerSettings::default(),
                listener: None,
                bound: None,
                problem: Some(message),
            }),
            keys: None,
            data_dir: None,
            notice: None,
        }
    }

    pub fn runtime(&self) -> Result<&Runtime, UiError> {
        match &self.core {
            Ok(runtime) => Ok(runtime.as_ref()),
            Err(message) => Err(UiError {
                code: "not_ready".to_string(),
                message: message.clone(),
            }),
        }
    }

    fn phones(&self) -> MutexGuard<'_, Phones> {
        self.phones
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
    }

    /// Reads the laptop's certificate from `dir`, or makes it on the first start, and starts
    /// the listener for phones. A failure is kept and shown; the rest of the app goes on.
    pub fn start_listener(
        &self,
        dir: &Path,
        protector: &dyn Protector,
        settings: ListenerSettings,
    ) {
        {
            let mut phones = self.phones();
            phones.settings = settings;
            match Identity::load_or_create(dir, protector) {
                Ok(identity) => phones.identity = Some(identity),
                Err(error) => {
                    phones.problem = Some(error.to_string());
                    return;
                }
            }
        }
        self.match_listener();
    }

    /// Stops the listener and starts it again where it belongs: the way to try again after a
    /// port was in use.
    pub fn restart_listener(&self) {
        on_own_thread(|| {
            if let Some(old) = self.phones().listener.take() {
                old.stop();
            }
        });
        self.match_listener();
    }

    /// Puts the listener where it belongs now, starting it again if that changed. It is also
    /// the retry after a failure, such as a port that was in use.
    fn match_listener(&self) {
        on_own_thread(|| self.match_listener_here());
    }

    fn match_listener_here(&self) {
        let Ok(core) = &self.core else { return };
        let exposed = core.call(|engine, _| engine.listener_exposed());
        let mut phones = self.phones();
        let wanted = bind_for(exposed, &phones.settings);
        if phones.listener.is_some() && phones.bound == Some(wanted) {
            return;
        }
        // The certificate could not be read: there is nothing to start, and the problem is
        // already kept.
        if phones.identity.is_none() {
            return;
        }
        // The old listener must give up the port before the new one can take it.
        let before = phones.bound;
        if let Some(old) = phones.listener.take() {
            old.stop();
        }
        phones.bound = None;
        let start = |phones: &Phones, bind: Bind| match &phones.identity {
            Some(identity) => Listener::start(core.clone(), identity, bind),
            None => Err(geeg_transport::TransportError::KeyUnreadable),
        };
        match start(&phones, wanted) {
            Ok(listener) => {
                phones.listener = Some(listener);
                phones.bound = Some(wanted);
                phones.problem = None;
            }
            Err(error) => {
                phones.problem = Some(error.to_string());
                // Better the listener it had than none: a phone on this laptop, or a later
                // try, still finds it. The problem stays on the screen.
                if let Some(old) = before.filter(|old| *old != wanted)
                    && let Ok(listener) = start(&phones, old)
                {
                    phones.listener = Some(listener);
                    phones.bound = Some(old);
                }
            }
        }
    }
}

/// Runs work on a thread of its own and waits for it. The listener keeps a small async runtime,
/// and such a runtime may be neither started nor stopped on a thread that belongs to another
/// one, which is where the app's commands run: stopping it there brings the command down.
fn on_own_thread<T: Send>(work: impl FnOnce() -> T + Send) -> T {
    std::thread::scope(|scope| match scope.spawn(work).join() {
        Ok(value) => value,
        Err(panic) => std::panic::resume_unwind(panic),
    })
}

/// Where phones can reach the laptop, for the pairing screen.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct ListenerStatus {
    pub running: bool,
    /// False while it takes connections from this laptop only.
    pub on_network: bool,
    /// It is kept on the loopback address by a setting, whatever the owner has opened.
    pub held: bool,
    pub port: u16,
    /// The addresses to type into a phone. Finding the laptop by itself comes at a later gate.
    pub addresses: Vec<String>,
    /// The fingerprint of the laptop's certificate, in hexadecimal.
    pub fingerprint: Option<String>,
    /// Why phones cannot connect.
    pub problem: Option<String>,
}

/// The address this laptop has on the network it would use to reach others. Nothing is sent:
/// a UDP socket only asks the system which of its addresses it would send from.
fn lan_addresses() -> Vec<String> {
    let found = UdpSocket::bind("0.0.0.0:0").and_then(|socket| {
        // An address reserved for documentation. No packet goes to it.
        socket.connect("192.0.2.1:9")?;
        socket.local_addr()
    });
    match found {
        Ok(address) if !address.ip().is_unspecified() && !address.ip().is_loopback() => {
            vec![address.ip().to_string()]
        }
        _ => Vec::new(),
    }
}

pub fn listener_status(state: &AppState) -> ListenerStatus {
    let phones = state.phones();
    let on_network = matches!(phones.bound, Some(Bind::Network(_)));
    match &phones.listener {
        Some(listener) => ListenerStatus {
            running: true,
            on_network,
            held: phones.settings.loopback_only,
            port: listener.local_addr().port(),
            addresses: if on_network {
                lan_addresses()
            } else {
                vec!["127.0.0.1".to_string()]
            },
            fingerprint: Some(
                listener
                    .fingerprint()
                    .iter()
                    .map(|byte| format!("{byte:02x}"))
                    .collect(),
            ),
            // Set when it could not move to the network and went back to where it was.
            problem: phones.problem.clone(),
        },
        None => ListenerStatus {
            running: false,
            on_network: false,
            held: phones.settings.loopback_only,
            port: phones.settings.port,
            addresses: Vec::new(),
            fingerprint: None,
            problem: phones
                .problem
                .clone()
                .or_else(|| Some(NOT_STARTED.to_string())),
        },
    }
}

/// Whether the core is running, for the first thing the screen shows.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct AppStatus {
    pub ready: bool,
    /// Why the core is not running.
    pub message: Option<String>,
    pub version: &'static str,
    /// The built-in fake device is on. Debug builds only.
    pub fake_device: bool,
    /// The number of the newest log entry. The screen reads the tasks and then follows the log
    /// from here, so it misses nothing in between.
    pub last_seq: i64,
    /// What a restore or an import at this start did, or why it could not be done.
    pub notice: Option<String>,
}

pub fn app_status(state: &AppState) -> AppStatus {
    // Not ready when the core never started, and when it stopped after a failed write.
    let (problem, last_seq) = match &state.core {
        Ok(runtime) => runtime.call(|engine, _| {
            (
                engine
                    .stopped()
                    .map(|why| CoreError::Stopped(why.to_string()).to_string()),
                engine.database().last_event_seq().unwrap_or(0),
            )
        }),
        Err(message) => (Some(message.clone()), 0),
    };
    AppStatus {
        ready: problem.is_none(),
        message: problem,
        version: env!("CARGO_PKG_VERSION"),
        fake_device: state.fake_device,
        last_seq,
        notice: state.notice.clone(),
    }
}

fn parse_id(text: &str) -> Result<TaskId, UiError> {
    Uuid::parse_str(text).map(TaskId).map_err(|_| UiError {
        code: "bad_request".to_string(),
        message: "That is not a task id.".to_string(),
    })
}

/// Every task, oldest first. Refused once the engine has stopped: what it remembers then is
/// ahead of what is stored.
pub fn task_list(runtime: &Runtime) -> Result<Vec<TaskView>, UiError> {
    runtime.call(|engine, _| match engine.stopped() {
        Some(why) => Err(CoreError::Stopped(why.to_string()).into()),
        None => Ok(engine.tasks()),
    })
}

pub fn task_get(runtime: &Runtime, id: &str) -> Result<TaskView, UiError> {
    let id = parse_id(id)?;
    runtime
        .call(|engine, _| engine.task(id))
        .ok_or_else(|| CoreError::NotFound.into())
}

pub fn task_create(runtime: &Runtime, request: NewTask) -> Result<Created, UiError> {
    Ok(runtime.call(|engine, now| engine.create_task(now, request))?)
}

pub fn task_cancel(runtime: &Runtime, id: &str) -> Result<TaskView, UiError> {
    let id = parse_id(id)?;
    Ok(runtime.call(|engine, now| engine.cancel_task(now, id))?)
}

/// The owner's decision for a blocked task.
pub fn task_decide(runtime: &Runtime, id: &str, decision: Decision) -> Result<TaskView, UiError> {
    let id = parse_id(id)?;
    Ok(runtime.call(|engine, now| engine.decide(now, id, decision))?)
}

/// Sends the stored log entries above `after`, then every new one. Returns a number to stop with.
pub fn events_follow(runtime: &Runtime, after: i64, sink: Sink) -> Result<u64, UiError> {
    Ok(runtime.follow(after, sink)?)
}

pub fn events_unfollow(runtime: &Runtime, follower: u64) {
    runtime.unfollow(follower);
}

// ---- phones ----

fn parse_device(text: &str) -> Result<DeviceId, UiError> {
    DeviceId::parse(text).ok_or_else(|| UiError {
        code: "bad_request".to_string(),
        message: "That is not a device id.".to_string(),
    })
}

/// Every device that is or was paired, by name.
pub fn device_list(runtime: &Runtime) -> Vec<DeviceView> {
    runtime.call(|engine, _| engine.devices())
}

/// The artifacts a task made or was given.
pub fn task_artifacts(runtime: &Runtime, id: &str) -> Result<Vec<ArtifactView>, UiError> {
    let id = parse_id(id)?;
    Ok(runtime.call(|engine, _| engine.task_artifacts(id))?)
}

/// The actions worker phones reported for a task.
pub fn task_ledger(runtime: &Runtime, id: &str) -> Result<Vec<LedgerView>, UiError> {
    let id = parse_id(id)?;
    Ok(runtime.call(|engine, _| engine.task_ledger(id))?)
}

/// What phones reported while they ran a task, the newest reports.
pub fn task_progress(runtime: &Runtime, id: &str) -> Result<Vec<serde_json::Value>, UiError> {
    let id = parse_id(id)?;
    Ok(runtime.call(|engine, _| engine.task_progress(id))?)
}

/// Puts a phone in a power group, or takes it out with an empty name. Returns the devices as
/// they are afterwards.
pub fn device_set_group(
    runtime: &Runtime,
    id: &str,
    group: Option<String>,
) -> Result<Vec<DeviceView>, UiError> {
    let id = parse_device(id)?;
    let group = group.map(|text| text.trim().chars().take(64).collect::<String>());
    Ok(runtime.call(|engine, now| {
        engine.set_power_group(now, &id, group.as_deref().filter(|text| !text.is_empty()))?;
        Ok::<_, CoreError>(engine.devices())
    })?)
}

/// "Unpair device". Returns the devices as they are afterwards.
pub fn device_unpair(
    runtime: &Runtime,
    id: &str,
    reason: Option<String>,
) -> Result<Vec<DeviceView>, UiError> {
    let id = parse_device(id)?;
    Ok(runtime.call(|engine, now| {
        engine.unpair_device(now, &id, reason.as_deref())?;
        Ok::<_, CoreError>(engine.devices())
    })?)
}

/// The open pairing, if there is one. The screen asks again every second while it shows it.
pub fn pairing_status(runtime: &Runtime) -> Option<PairingView> {
    runtime.call(|engine, now| engine.pairing(now))
}

/// "Pair a device". The first time, this also moves the listener from the loopback address to
/// the network: that is the owner's word that phones may reach the laptop.
pub fn pairing_open(state: &AppState, tier: WireTier) -> Result<PairingView, UiError> {
    let opened = state
        .runtime()?
        .call(|engine, now| engine.open_pairing(now, tier))?;
    state.match_listener();
    Ok(opened)
}

/// The owner says that the two check strings match.
pub fn pairing_confirm(runtime: &Runtime) -> Result<PairingView, UiError> {
    Ok(runtime.call(|engine, now| engine.confirm_pairing(now))?)
}

pub fn pairing_cancel(runtime: &Runtime) -> Result<(), UiError> {
    Ok(runtime.call(|engine, now| engine.cancel_pairing(now))?)
}

// ---- approvals ----

/// The approval requests nobody has answered yet, oldest first.
pub fn approval_list(runtime: &Runtime) -> Vec<ApprovalView> {
    runtime.call(|engine, _| engine.approvals_pending())
}

/// The owner's answer on the laptop. An approval for the session or a task class is also a
/// grant for later calls of the same tool (ADR 0010, point 9). Once, when left out.
pub fn approval_answer(
    runtime: &Runtime,
    id: &str,
    decision: ApprovalDecision,
    scope: Option<ApprovalScope>,
) -> Result<ApprovalView, UiError> {
    let id = Uuid::parse_str(id).map_err(|_| UiError {
        code: "bad_request".to_string(),
        message: "That is not an approval id.".to_string(),
    })?;
    let scope = scope.unwrap_or(ApprovalScope::Once);
    Ok(runtime.call(|engine, now| engine.answer_approval(now, id, decision, scope))?)
}
