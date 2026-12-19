//! The commands of Gate 5 the screens call: the tool registry, grants, memory, the settings of
//! the models, spend, the audit log, the run view and provider keys. No window is needed.

use std::fs;
use std::path::PathBuf;
use std::sync::Arc;
use std::sync::atomic::{AtomicU32, Ordering};

use geeg_core::{AgentSetup, Engine, NewTask, Options, Paths, Runtime};
use geeg_harness::agent_commands::{self, MemoryInput};
use geeg_harness::commands::UiError;
use geeg_model_gateway::FakeModel;
use geeg_protocol::messages::ToolClass;
use geeg_protocol::types::TaskKind;
use geeg_secrets::{Dpapi, InMemoryProtector, ProviderKeys, Secret};

const T0: i64 = 1_800_000_000_000;

fn temp_dir() -> PathBuf {
    static NEXT: AtomicU32 = AtomicU32::new(0);
    let dir = std::env::temp_dir().join(format!(
        "geeg-agent-commands-{}-{}",
        std::process::id(),
        NEXT.fetch_add(1, Ordering::SeqCst)
    ));
    let _ = fs::remove_dir_all(&dir);
    fs::create_dir_all(&dir).unwrap();
    dir
}

fn runtime() -> Runtime {
    let options = Options {
        agents: Some(AgentSetup {
            gateway: Arc::new(FakeModel::new()),
            slots: 6,
        }),
        ..Options::default()
    };
    let engine = Engine::open(&Paths::in_dir(&temp_dir()), &Dpapi, options, T0).unwrap();
    Runtime::new(engine, || T0)
}

fn code<T>(result: Result<T, UiError>) -> String {
    match result {
        Ok(_) => "ok".to_string(),
        Err(error) => error.code,
    }
}

#[test]
fn the_registry_lists_the_built_in_tools_and_the_owner_sets_their_class_and_switch() {
    let runtime = runtime();
    let tools = agent_commands::tools_list(&runtime);
    assert!(
        tools
            .iter()
            .any(|tool| tool.name == "shell_run" && tool.class == ToolClass::SideEffect)
    );
    let tools = agent_commands::tool_set_class(&runtime, "shell_run", ToolClass::ReadOnly).unwrap();
    let shell = tools.iter().find(|tool| tool.name == "shell_run").unwrap();
    assert_eq!(shell.class, ToolClass::ReadOnly);
    assert!(shell.class_set_by_owner);
    let tools = agent_commands::tool_set_enabled(&runtime, "fs_write", false).unwrap();
    assert!(
        !tools
            .iter()
            .find(|tool| tool.name == "fs_write")
            .unwrap()
            .enabled
    );
    assert_eq!(
        code(agent_commands::tool_set_enabled(
            &runtime,
            "no_such_tool",
            true
        )),
        "not_found"
    );
    let audit = agent_commands::audit_list(&runtime, Some(10)).unwrap();
    assert_eq!(
        audit[0].action, "tool.enabled",
        "the newest row comes first"
    );
    assert_eq!(audit[1].action, "tool.class");
}

#[test]
fn memory_is_written_read_and_deleted_by_the_owner() {
    let runtime = runtime();
    let entry = agent_commands::memory_put(
        &runtime,
        MemoryInput {
            id: None,
            scope: "global".to_string(),
            scope_key: String::new(),
            title: "Printers".to_string(),
            body: "The office printer is on the second floor.".to_string(),
        },
    )
    .unwrap();
    assert_eq!(agent_commands::memory_list(&runtime).unwrap().len(), 1);
    let changed = agent_commands::memory_put(
        &runtime,
        MemoryInput {
            id: Some(entry.id.clone()),
            scope: "global".to_string(),
            scope_key: String::new(),
            title: "Printers".to_string(),
            body: "The printer moved to the third floor.".to_string(),
        },
    )
    .unwrap();
    assert_eq!(changed.id, entry.id);
    assert!(
        agent_commands::memory_list(&runtime).unwrap()[0]
            .body
            .contains("third")
    );
    assert_eq!(
        code(agent_commands::memory_put(
            &runtime,
            MemoryInput {
                id: None,
                scope: "everywhere".into(),
                scope_key: String::new(),
                title: "t".into(),
                body: "b".into()
            }
        )),
        "bad_request"
    );
    agent_commands::memory_delete(&runtime, &entry.id).unwrap();
    assert!(agent_commands::memory_list(&runtime).unwrap().is_empty());
}

#[test]
fn the_settings_of_the_models_are_checked_and_kept() {
    let runtime = runtime();
    let mut settings = agent_commands::agent_settings_get(&runtime);
    assert_eq!(settings.max_runs, 2);
    assert_eq!(settings.prices.read_on, "2026-12-18");
    settings.max_turns = 12;
    let kept = agent_commands::agent_settings_set(&runtime, settings.clone()).unwrap();
    assert_eq!(kept.max_turns, 12);
    settings.max_runs = 0;
    assert_eq!(
        code(agent_commands::agent_settings_set(&runtime, settings)),
        "bad_request"
    );
    let spend = agent_commands::spend_today(&runtime).unwrap();
    assert_eq!(spend.today_micros["anthropic"], 0);
    assert_eq!(spend.caps_micros["anthropic"], 1_000_000);
}

#[test]
fn an_agent_task_has_a_run_view_and_a_bad_id_is_refused() {
    let runtime = runtime();
    let created = runtime
        .call(|engine, now| {
            engine.create_task(
                now,
                NewTask {
                    goal: "Look around.".to_string(),
                    idempotency_key: "agent-view-1".to_string(),
                    kind: Some(TaskKind::Agent),
                    ..NewTask::default()
                },
            )
        })
        .unwrap();
    // No run has started yet: the runtime here does not tick.
    assert!(
        agent_commands::run_get(&runtime, &created.task.id.to_string())
            .unwrap()
            .is_none()
    );
    assert_eq!(
        code(agent_commands::run_get(&runtime, "not-an-id")),
        "bad_request"
    );
    assert_eq!(created.task.kind, TaskKind::Agent);
}

#[test]
fn a_providers_status_shows_whether_a_key_is_kept_and_never_the_key() {
    let runtime = runtime();
    let keys = ProviderKeys::new(&temp_dir(), Arc::new(InMemoryProtector::new()));
    let shown = agent_commands::provider_keys(&keys);
    let anthropic = shown
        .iter()
        .find(|view| view.provider == "anthropic")
        .unwrap();
    assert!(!anthropic.has_key);
    assert!(anthropic.has_client);
    assert_eq!(anthropic.host, "api.anthropic.com");
    assert!(
        !shown
            .iter()
            .find(|view| view.provider == "openai")
            .unwrap()
            .has_client
    );
    let key = ["sk-ant-", "api03-", "TeStOnLyNoTrEaL0123456789"].concat();
    keys.store("anthropic", &Secret::new(key.clone().into_bytes()))
        .unwrap();
    let shown = agent_commands::provider_keys(&keys);
    assert!(
        shown
            .iter()
            .find(|view| view.provider == "anthropic")
            .unwrap()
            .has_key
    );
    assert!(!serde_json::to_string(&shown).unwrap().contains(&key));
    let after = agent_commands::provider_key_remove(&runtime, &keys, "anthropic").unwrap();
    assert!(
        !after
            .iter()
            .find(|view| view.provider == "anthropic")
            .unwrap()
            .has_key
    );
    assert_eq!(
        code(agent_commands::provider_key_remove(
            &runtime, &keys, "nobody"
        )),
        "bad_request"
    );
}
