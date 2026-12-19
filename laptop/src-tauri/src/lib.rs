//! Geeg Harness: the Tauri shell around the Rust core.
//!
//! The web view is the least trusted part. It gets three plugins and nothing else: dialog,
//! notification and global shortcut (`capabilities/main.json`, ADR 0003). Everything else it
//! can do is one of the typed commands in [`commands`].

pub mod commands;

use std::path::{Path, PathBuf};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use commands::{AppState, AppStatus, ListenerSettings, ListenerStatus, UiError};
use geeg_core::{
    ApprovalView, ArtifactView, Created, DeviceView, Engine, LedgerView, LogEntry, NewTask,
    Options, PairingView, Paths, Runtime, TaskView,
};
use geeg_orchestrator::Decision;
use geeg_protocol::messages::{ApprovalDecision, WireTier};
use tauri::ipc::Channel;
use tauri::{Manager, State};

fn now_ms() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|since| since.as_millis() as i64)
        .unwrap_or(0)
}

/// Where the app keeps its data: its own folder under the user's local app data, never
/// `C:\Geeg` (ADR 0003). A debug build uses a `dev` folder inside it, so the fake device's
/// tasks never mix with real ones, and may be pointed elsewhere with `GEEG_HARNESS_DATA_DIR`.
fn data_dir(app_local_data: PathBuf) -> PathBuf {
    if cfg!(debug_assertions) {
        if let Some(chosen) =
            std::env::var_os("GEEG_HARNESS_DATA_DIR").filter(|value| !value.is_empty())
        {
            return PathBuf::from(chosen);
        }
        return app_local_data.join("dev");
    }
    app_local_data
}

/// How the listener for phones is set up. A debug build may be given another port, and may be
/// held on the loopback address, so that the end-to-end run neither clashes with a running app
/// nor makes Windows ask about the network.
fn listener_settings() -> ListenerSettings {
    let mut settings = ListenerSettings::default();
    if cfg!(debug_assertions) {
        if let Some(port) = std::env::var("GEEG_HARNESS_PORT")
            .ok()
            .and_then(|text| text.parse().ok())
        {
            settings.port = port;
        }
        settings.loopback_only =
            std::env::var_os("GEEG_HARNESS_LOOPBACK_ONLY").is_some_and(|value| !value.is_empty());
    }
    settings
}

/// Opens the core, starts its one-second tick, and starts the listener for phones. If the core
/// cannot start, the app still opens and says why.
fn start_core(dir: &Path) -> AppState {
    let fake_device = cfg!(debug_assertions);
    let options = Options {
        fake_device,
        ..Options::default()
    };
    match Engine::open(&Paths::in_dir(dir), &geeg_secrets::Dpapi, options, now_ms()) {
        Ok(engine) => {
            let runtime = Runtime::new(engine, now_ms);
            runtime.start_ticker(Duration::from_secs(1));
            let state = AppState::started(runtime, fake_device);
            state.start_listener(dir, &geeg_secrets::Dpapi, listener_settings());
            state
        }
        Err(error) => AppState::failed(error.to_string()),
    }
}

#[tauri::command(async)]
fn app_status(state: State<'_, AppState>) -> AppStatus {
    commands::app_status(&state)
}

#[tauri::command(async)]
fn task_list(state: State<'_, AppState>) -> Result<Vec<TaskView>, UiError> {
    commands::task_list(state.runtime()?)
}

#[tauri::command(async)]
fn task_get(state: State<'_, AppState>, id: String) -> Result<TaskView, UiError> {
    commands::task_get(state.runtime()?, &id)
}

#[tauri::command(async)]
fn task_create(state: State<'_, AppState>, request: NewTask) -> Result<Created, UiError> {
    commands::task_create(state.runtime()?, request)
}

#[tauri::command(async)]
fn task_cancel(state: State<'_, AppState>, id: String) -> Result<TaskView, UiError> {
    commands::task_cancel(state.runtime()?, &id)
}

#[tauri::command(async)]
fn task_decide(
    state: State<'_, AppState>,
    id: String,
    decision: Decision,
) -> Result<TaskView, UiError> {
    commands::task_decide(state.runtime()?, &id, decision)
}

/// Streams the session log to the web view: what is stored above `after`, then each new entry.
#[tauri::command(async)]
fn events_follow(
    state: State<'_, AppState>,
    after: i64,
    on_entry: Channel<LogEntry>,
) -> Result<u64, UiError> {
    commands::events_follow(
        state.runtime()?,
        after,
        Box::new(move |entry| on_entry.send(entry.clone()).is_ok()),
    )
}

#[tauri::command(async)]
fn events_unfollow(state: State<'_, AppState>, follower: u64) -> Result<(), UiError> {
    commands::events_unfollow(state.runtime()?, follower);
    Ok(())
}

#[tauri::command(async)]
fn listener_status(state: State<'_, AppState>) -> ListenerStatus {
    commands::listener_status(&state)
}

#[tauri::command(async)]
fn device_list(state: State<'_, AppState>) -> Result<Vec<DeviceView>, UiError> {
    Ok(commands::device_list(state.runtime()?))
}

#[tauri::command(async)]
fn task_artifacts(state: State<'_, AppState>, id: String) -> Result<Vec<ArtifactView>, UiError> {
    commands::task_artifacts(state.runtime()?, &id)
}

#[tauri::command(async)]
fn task_ledger(state: State<'_, AppState>, id: String) -> Result<Vec<LedgerView>, UiError> {
    commands::task_ledger(state.runtime()?, &id)
}

#[tauri::command(async)]
fn task_progress(
    state: State<'_, AppState>,
    id: String,
) -> Result<Vec<serde_json::Value>, UiError> {
    commands::task_progress(state.runtime()?, &id)
}

#[tauri::command(async)]
fn device_set_group(
    state: State<'_, AppState>,
    id: String,
    group: Option<String>,
) -> Result<Vec<DeviceView>, UiError> {
    commands::device_set_group(state.runtime()?, &id, group)
}

#[tauri::command(async)]
fn device_unpair(
    state: State<'_, AppState>,
    id: String,
    reason: Option<String>,
) -> Result<Vec<DeviceView>, UiError> {
    commands::device_unpair(state.runtime()?, &id, reason)
}

#[tauri::command(async)]
fn pairing_status(state: State<'_, AppState>) -> Result<Option<PairingView>, UiError> {
    Ok(commands::pairing_status(state.runtime()?))
}

#[tauri::command(async)]
fn pairing_open(state: State<'_, AppState>, tier: WireTier) -> Result<PairingView, UiError> {
    commands::pairing_open(&state, tier)
}

#[tauri::command(async)]
fn pairing_confirm(state: State<'_, AppState>) -> Result<PairingView, UiError> {
    commands::pairing_confirm(state.runtime()?)
}

#[tauri::command(async)]
fn pairing_cancel(state: State<'_, AppState>) -> Result<(), UiError> {
    commands::pairing_cancel(state.runtime()?)
}

#[tauri::command(async)]
fn approval_list(state: State<'_, AppState>) -> Result<Vec<ApprovalView>, UiError> {
    Ok(commands::approval_list(state.runtime()?))
}

#[tauri::command(async)]
fn approval_answer(
    state: State<'_, AppState>,
    id: String,
    decision: ApprovalDecision,
) -> Result<ApprovalView, UiError> {
    commands::approval_answer(state.runtime()?, &id, decision)
}

/// Builds the application and runs it until its last window closes.
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_notification::init())
        .plugin(tauri_plugin_global_shortcut::Builder::new().build())
        .setup(|app| {
            let state = match app.path().app_local_data_dir() {
                Ok(dir) => start_core(&data_dir(dir)),
                Err(error) => AppState::failed(format!(
                    "The app's data folder could not be found: {error}."
                )),
            };
            app.manage(state);
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            app_status,
            task_list,
            task_get,
            task_create,
            task_cancel,
            task_decide,
            task_artifacts,
            task_ledger,
            task_progress,
            events_follow,
            events_unfollow,
            listener_status,
            device_list,
            device_set_group,
            device_unpair,
            pairing_status,
            pairing_open,
            pairing_confirm,
            pairing_cancel,
            approval_list,
            approval_answer
        ])
        .run(tauri::generate_context!())
        .expect("Geeg Harness could not start");
}
