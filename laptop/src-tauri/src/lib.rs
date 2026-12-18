//! Geeg Harness: the Tauri shell around the Rust core.
//!
//! The web view is the least trusted part. It gets three plugins and nothing else: dialog,
//! notification and global shortcut (`capabilities/main.json`, ADR 0003). Everything else it
//! can do is one of the typed commands in [`commands`].

pub mod commands;

use std::path::{Path, PathBuf};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use commands::{AppState, AppStatus, UiError};
use geeg_core::{Created, Engine, LogEntry, NewTask, Options, Paths, Runtime, TaskView};
use geeg_orchestrator::Decision;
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

/// Opens the core and starts its one-second tick. If it cannot start, the app still opens and
/// says why.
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
            AppState::started(runtime, fake_device)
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
            events_follow,
            events_unfollow
        ])
        .run(tauri::generate_context!())
        .expect("Geeg Harness could not start");
}
