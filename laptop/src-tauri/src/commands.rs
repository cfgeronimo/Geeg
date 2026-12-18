//! What the web view may ask the core for: typed commands, each with its own input check.
//!
//! The functions here are plain: they take the runtime and their arguments. The Tauri wrappers
//! in `lib.rs` only pass things through, so these are what the tests call.

use geeg_core::{CoreError, Created, NewTask, Runtime, Sink, TaskView};
use geeg_orchestrator::Decision;
use geeg_protocol::types::TaskId;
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

/// What the app holds for its commands: the running core, or why it could not start.
pub struct AppState {
    core: Result<Runtime, String>,
    fake_device: bool,
}

impl AppState {
    pub fn started(runtime: Runtime, fake_device: bool) -> AppState {
        AppState {
            core: Ok(runtime),
            fake_device,
        }
    }

    /// The core could not start. The app still opens, and shows the message.
    pub fn failed(message: String) -> AppState {
        AppState {
            core: Err(message),
            fake_device: false,
        }
    }

    pub fn runtime(&self) -> Result<&Runtime, UiError> {
        self.core.as_ref().map_err(|message| UiError {
            code: "not_ready".to_string(),
            message: message.clone(),
        })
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
