//! Geeg Harness: the Tauri shell around the Rust core.
//!
//! The web view is the least trusted part. It gets three plugins and nothing else: dialog,
//! notification and global shortcut (`capabilities/main.json`, ADR 0003). Everything else it
//! can do is one of the typed commands in [`commands`].

pub mod agent_commands;
pub mod commands;
pub mod data_commands;
pub mod tester_commands;

use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use agent_commands::{MemoryInput, ProviderKeyView};
use geeg_core::{
    AgentSettings, AgentSetup, AuditView, GrantView, McpServerView, MemoryView, RunView, SpendView,
    ToolView,
};
use geeg_model_gateway::{AnthropicGateway, FakeModel, ModelGateway, Scripted};
use geeg_protocol::messages::{ApprovalScope, ToolClass};
use geeg_secrets::ProviderKeys;
use geeg_tool_registry::McpServerConfig;

use commands::{AppState, AppStatus, ListenerSettings, ListenerStatus, UiError};
use geeg_core::{
    ApprovalView, ArtifactView, Created, DeviceView, Engine, LedgerView, LogEntry, NewTask,
    Options, PairingView, Paths, Runtime, TaskView,
};
use geeg_orchestrator::Decision;
use geeg_protocol::messages::{ApprovalDecision, WireTier};
use tauri::ipc::Channel;
use tauri::{Manager, State};
use tauri_plugin_dialog::DialogExt;
use tester_commands::TesterView;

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

/// A model for the debug build's keyboard runs, when `GEEG_HARNESS_FAKE_MODEL` is set: it plans,
/// lists the workspace (or writes a note when the goal says `fake:write`, which waits for the
/// owner), and answers. Nothing calls it unless the variable asks for it.
fn demo_model() -> FakeModel {
    let model = FakeModel::new();
    model.respond_with(|request| {
        let goal = request.messages.first().map(geeg_model_gateway::Message::text).unwrap_or_default();
        Some(if request.system == geeg_agent_runtime::prompts::PLANNER_SYSTEM {
            Scripted::text("1. Look at the workspace\n2. Answer the owner")
        } else if request.system == geeg_agent_runtime::prompts::COMPACTOR_SYSTEM {
            Scripted::text("The workspace was looked at.")
        } else if request.messages.len() == 1 && goal.contains("fake:write") {
            Scripted::tools(&[("demo-1", "fs_write", serde_json::json!({ "path": "note.txt", "content": "written by the fake model" }))])
        } else if request.messages.len() == 1 {
            Scripted::tools(&[("demo-1", "fs_list", serde_json::json!({ "path": "." }))])
        } else {
            Scripted::text("The fake model is done: it looked, and answered.")
        })
    });
    model
}

/// The model interface for agent runs: Anthropic's, with the key from the store; or, in a debug
/// build that asks for it, the fake one.
fn gateway(keys: &ProviderKeys) -> Result<Arc<dyn ModelGateway>, String> {
    if cfg!(debug_assertions)
        && std::env::var_os("GEEG_HARNESS_FAKE_MODEL").is_some_and(|value| !value.is_empty())
    {
        return Ok(Arc::new(demo_model()));
    }
    let source = keys.clone();
    AnthropicGateway::new(Arc::new(move || source.load("anthropic").ok().flatten()))
        .map(|gateway| Arc::new(gateway) as Arc<dyn ModelGateway>)
        .map_err(|error| error.to_string())
}

/// What a restore or an import did, in the owner's words.
fn replaced_notice(done: &geeg_core::Replaced) -> String {
    if done.kind == "import" {
        let distrusted = if done.distrusted.is_empty() {
            String::new()
        } else {
            format!(
                " Nothing from it acts for you: {}.",
                done.distrusted.join(", ")
            )
        };
        format!(
            "Imported the export in {} into a new database with a new key. What the app held before is in {}.{distrusted}",
            done.from, done.moved_aside_to
        )
    } else {
        format!(
            "Restored the backup in {}. What the app held before is in {}.",
            done.from, done.moved_aside_to
        )
    }
}

/// Opens the core, starts its one-second tick, and starts the listener for phones. If the core
/// cannot start, the app still opens and says why. A restore or an import the owner asked for is
/// carried out first, before the database is opened (ADR 0018).
fn start_core(dir: &Path) -> AppState {
    // A restore or an import waits for this start: the app was just started again for it, and
    // the old process may still hold the folder for a moment. Without one, nothing waits.
    let replaced = geeg_core::take_staged(dir, &geeg_secrets::Dpapi, now_ms());
    if replaced.is_some() {
        geeg_core::wait_for_folder(dir, Duration::from_secs(15));
    }
    let fake_device = cfg!(debug_assertions);
    let keys = ProviderKeys::new(&dir.join("providers"), Arc::new(geeg_secrets::Dpapi));
    // Without a model interface the app still runs; agent tasks then find no device.
    let agents = gateway(&keys)
        .ok()
        .map(|gateway| AgentSetup { gateway, slots: 6 });
    let options = Options {
        fake_device,
        agents,
        ..Options::default()
    };
    let notice = match &replaced {
        Some(Ok(done)) => Some(replaced_notice(done)),
        Some(Err(error)) => Some(format!(
            "The restore or import could not be done, so the app opened the data it had: {error}"
        )),
        None => None,
    };
    match Engine::open(&Paths::in_dir(dir), &geeg_secrets::Dpapi, options, now_ms()) {
        Ok(mut engine) => {
            if let Some(Ok(done)) = &replaced {
                let _ = engine.note_replaced(now_ms(), done);
            }
            // The stored key is a secret the engine must never write, whatever its shape.
            if let Ok(Some(key)) = keys.load("anthropic")
                && let Ok(text) = std::str::from_utf8(key.expose())
            {
                engine.add_secret(text);
            }
            let runtime = Runtime::new(engine, now_ms);
            runtime.start_ticker(Duration::from_secs(1));
            let state = AppState::started(runtime, fake_device)
                .with_keys(keys)
                .with_data_dir(dir.to_path_buf())
                .with_notice(notice);
            state.start_listener(dir, &geeg_secrets::Dpapi, listener_settings());
            state
        }
        Err(error) => AppState::failed(error.to_string())
            .with_data_dir(dir.to_path_buf())
            .with_notice(notice),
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
    scope: Option<ApprovalScope>,
) -> Result<ApprovalView, UiError> {
    commands::approval_answer(state.runtime()?, &id, decision, scope)
}

#[tauri::command(async)]
fn run_get(state: State<'_, AppState>, id: String) -> Result<Option<RunView>, UiError> {
    agent_commands::run_get(state.runtime()?, &id)
}

#[tauri::command(async)]
fn tools_list(state: State<'_, AppState>) -> Result<Vec<ToolView>, UiError> {
    Ok(agent_commands::tools_list(state.runtime()?))
}

#[tauri::command(async)]
fn tool_set_class(
    state: State<'_, AppState>,
    name: String,
    class: ToolClass,
) -> Result<Vec<ToolView>, UiError> {
    agent_commands::tool_set_class(state.runtime()?, &name, class)
}

#[tauri::command(async)]
fn tool_set_enabled(
    state: State<'_, AppState>,
    name: String,
    enabled: bool,
) -> Result<Vec<ToolView>, UiError> {
    agent_commands::tool_set_enabled(state.runtime()?, &name, enabled)
}

#[tauri::command(async)]
fn grants_list(state: State<'_, AppState>) -> Result<Vec<GrantView>, UiError> {
    agent_commands::grants_list(state.runtime()?)
}

#[tauri::command(async)]
fn grant_withdraw(state: State<'_, AppState>, id: String) -> Result<Vec<GrantView>, UiError> {
    agent_commands::grant_withdraw(state.runtime()?, &id)
}

#[tauri::command(async)]
fn memory_list(state: State<'_, AppState>) -> Result<Vec<MemoryView>, UiError> {
    agent_commands::memory_list(state.runtime()?)
}

#[tauri::command(async)]
fn memory_put(state: State<'_, AppState>, entry: MemoryInput) -> Result<MemoryView, UiError> {
    agent_commands::memory_put(state.runtime()?, entry)
}

#[tauri::command(async)]
fn memory_delete(state: State<'_, AppState>, id: String) -> Result<(), UiError> {
    agent_commands::memory_delete(state.runtime()?, &id)
}

#[tauri::command(async)]
fn agent_settings_get(state: State<'_, AppState>) -> Result<AgentSettings, UiError> {
    Ok(agent_commands::agent_settings_get(state.runtime()?))
}

#[tauri::command(async)]
fn agent_settings_set(
    state: State<'_, AppState>,
    settings: AgentSettings,
) -> Result<AgentSettings, UiError> {
    agent_commands::agent_settings_set(state.runtime()?, settings)
}

#[tauri::command(async)]
fn spend_today(state: State<'_, AppState>) -> Result<SpendView, UiError> {
    agent_commands::spend_today(state.runtime()?)
}

#[tauri::command(async)]
fn mcp_list(state: State<'_, AppState>) -> Result<Vec<McpServerView>, UiError> {
    agent_commands::mcp_list(state.runtime()?)
}

#[tauri::command(async)]
fn mcp_add(
    state: State<'_, AppState>,
    config: McpServerConfig,
) -> Result<Vec<McpServerView>, UiError> {
    agent_commands::mcp_add(state.runtime()?, config)
}

#[tauri::command(async)]
fn mcp_remove(state: State<'_, AppState>, name: String) -> Result<Vec<McpServerView>, UiError> {
    agent_commands::mcp_remove(state.runtime()?, &name)
}

#[tauri::command(async)]
fn audit_list(state: State<'_, AppState>, limit: Option<u32>) -> Result<Vec<AuditView>, UiError> {
    agent_commands::audit_list(state.runtime()?, limit)
}

#[tauri::command(async)]
fn provider_keys(state: State<'_, AppState>) -> Result<Vec<ProviderKeyView>, UiError> {
    Ok(agent_commands::provider_keys(state.keys()?))
}

#[tauri::command(async)]
fn provider_key_from_clipboard(
    state: State<'_, AppState>,
    provider: String,
) -> Result<Vec<ProviderKeyView>, UiError> {
    agent_commands::provider_key_from_clipboard(state.runtime()?, state.keys()?, &provider)
}

#[tauri::command(async)]
fn provider_key_from_env(
    state: State<'_, AppState>,
    provider: String,
) -> Result<Vec<ProviderKeyView>, UiError> {
    agent_commands::provider_key_from_env(state.runtime()?, state.keys()?, &provider)
}

#[tauri::command(async)]
fn provider_key_remove(
    state: State<'_, AppState>,
    provider: String,
) -> Result<Vec<ProviderKeyView>, UiError> {
    agent_commands::provider_key_remove(state.runtime()?, state.keys()?, &provider)
}

/// The tester's runs (ADR 0017). The app only reads them.
fn tester_view(state: &AppState) -> TesterView {
    let folder = match state.data_dir() {
        Ok(dir) => tester_commands::tester_folder(dir),
        Err(_) => None,
    };
    tester_commands::tester_runs(folder.as_deref())
}

#[tauri::command(async)]
fn tester_runs(state: State<'_, AppState>) -> TesterView {
    tester_view(&state)
}

/// Lets the owner pick the tester's folder with the system's own dialog. Nothing changes when
/// the dialog is closed.
#[tauri::command(async)]
fn tester_choose_folder(
    app: tauri::AppHandle,
    state: State<'_, AppState>,
) -> Result<TesterView, UiError> {
    let picked = app
        .dialog()
        .file()
        .blocking_pick_folder()
        .and_then(|path| path.into_path().ok());
    if let Some(folder) = picked {
        tester_commands::choose_tester_folder(state.data_dir()?, &folder).map_err(|message| {
            UiError {
                code: "bad_request".to_string(),
                message,
            }
        })?;
    }
    Ok(tester_view(&state))
}

/// A folder picked with the system's own dialog. `None` when the owner closed it.
#[tauri::command(async)]
fn data_pick_folder(app: tauri::AppHandle) -> Option<String> {
    app.dialog()
        .file()
        .blocking_pick_folder()
        .and_then(|path| path.into_path().ok())
        .map(|path| path.display().to_string())
}

#[tauri::command(async)]
fn data_backup(state: State<'_, AppState>, folder: String) -> Result<geeg_core::Made, UiError> {
    data_commands::data_backup(state.runtime()?, &folder)
}

#[tauri::command(async)]
fn data_export(state: State<'_, AppState>, folder: String) -> Result<geeg_core::Made, UiError> {
    data_commands::data_export(state.runtime()?, &folder)
}

#[tauri::command(async)]
fn data_check_backup(folder: String) -> Result<geeg_core::BackupInfo, UiError> {
    data_commands::data_check_backup(&folder)
}

#[tauri::command(async)]
fn data_check_export(folder: String) -> Result<geeg_core::ExportInfo, UiError> {
    data_commands::data_check_export(&folder)
}

/// Stages what the owner chose and starts the app again, which carries it out before the core
/// opens the database.
fn stage_and_restart(
    app: tauri::AppHandle,
    state: &AppState,
    bring: data_commands::Bring,
    folder: &str,
) -> Result<(), UiError> {
    data_commands::data_stage(state.data_dir()?, bring, folder)?;
    // A moment for the answer to reach the screen, which then says it is starting again.
    std::thread::spawn(move || {
        std::thread::sleep(Duration::from_millis(700));
        app.restart();
    });
    Ok(())
}

#[tauri::command(async)]
fn data_restore(
    app: tauri::AppHandle,
    state: State<'_, AppState>,
    folder: String,
) -> Result<(), UiError> {
    stage_and_restart(app, &state, data_commands::Bring::Restore, &folder)
}

#[tauri::command(async)]
fn data_import(
    app: tauri::AppHandle,
    state: State<'_, AppState>,
    folder: String,
) -> Result<(), UiError> {
    stage_and_restart(app, &state, data_commands::Bring::Import, &folder)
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
            approval_answer,
            run_get,
            tools_list,
            tool_set_class,
            tool_set_enabled,
            grants_list,
            grant_withdraw,
            memory_list,
            memory_put,
            memory_delete,
            agent_settings_get,
            agent_settings_set,
            spend_today,
            mcp_list,
            mcp_add,
            mcp_remove,
            audit_list,
            provider_keys,
            provider_key_from_clipboard,
            provider_key_from_env,
            provider_key_remove,
            tester_runs,
            tester_choose_folder,
            data_pick_folder,
            data_backup,
            data_export,
            data_check_backup,
            data_check_export,
            data_restore,
            data_import
        ])
        .run(tauri::generate_context!())
        .expect("Geeg Harness could not start");
}
