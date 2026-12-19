//! The commands of agent runs and their tools (Gate 5): the run view, the tool registry and its
//! grants, MCP servers, harness memory, the settings of the models, spend, provider keys and the
//! audit log. Plain functions, as in [`crate::commands`]; `lib.rs` wraps them for Tauri.
//!
//! A provider's key never passes through the web view (hard rule 8): the owner copies it and the
//! app takes it from the clipboard, or from the environment, and keeps it under DPAPI.

use geeg_core::{
    AgentSettings, AuditView, GrantView, McpServerView, MemoryView, RunView, Runtime, SpendView,
    ToolView,
};
use geeg_model_gateway::Provider;
use geeg_protocol::messages::ToolClass;
use geeg_secrets::{ProviderKeys, Secret, looks_like_key};
use geeg_tool_registry::McpServerConfig;
use serde::{Deserialize, Serialize};
use uuid::Uuid;

use crate::commands::UiError;

fn bad(message: &str) -> UiError {
    UiError {
        code: "bad_request".to_string(),
        message: message.to_string(),
    }
}

fn task_id(text: &str) -> Result<geeg_protocol::types::TaskId, UiError> {
    Uuid::parse_str(text)
        .map(geeg_protocol::types::TaskId)
        .map_err(|_| bad("That is not a task id."))
}

pub fn run_get(runtime: &Runtime, id: &str) -> Result<Option<RunView>, UiError> {
    let id = task_id(id)?;
    Ok(runtime.call(|engine, _| engine.run_view(id))?)
}

pub fn tools_list(runtime: &Runtime) -> Vec<ToolView> {
    runtime.call(|engine, _| engine.tools())
}

pub fn tool_set_class(
    runtime: &Runtime,
    name: &str,
    class: ToolClass,
) -> Result<Vec<ToolView>, UiError> {
    runtime.call(|engine, now| {
        engine.set_tool_class(now, name, class)?;
        Ok(engine.tools())
    })
}

pub fn tool_set_enabled(
    runtime: &Runtime,
    name: &str,
    enabled: bool,
) -> Result<Vec<ToolView>, UiError> {
    runtime.call(|engine, now| {
        engine.set_tool_enabled(now, name, enabled)?;
        Ok(engine.tools())
    })
}

pub fn grants_list(runtime: &Runtime) -> Result<Vec<GrantView>, UiError> {
    Ok(runtime.call(|engine, _| engine.grants())?)
}

pub fn grant_withdraw(runtime: &Runtime, id: &str) -> Result<Vec<GrantView>, UiError> {
    runtime.call(|engine, now| {
        engine.withdraw_grant(now, id)?;
        Ok(engine.grants()?)
    })
}

pub fn memory_list(runtime: &Runtime) -> Result<Vec<MemoryView>, UiError> {
    Ok(runtime.call(|engine, _| engine.memory_entries())?)
}

/// A memory entry as the screen sends it.
#[derive(Clone, Debug, Deserialize)]
pub struct MemoryInput {
    #[serde(default)]
    pub id: Option<String>,
    pub scope: String,
    #[serde(default)]
    pub scope_key: String,
    pub title: String,
    pub body: String,
}

pub fn memory_put(runtime: &Runtime, input: MemoryInput) -> Result<MemoryView, UiError> {
    Ok(runtime.call(|engine, now| {
        engine.memory_put(
            now,
            input.id.as_deref(),
            &input.scope,
            &input.scope_key,
            &input.title,
            &input.body,
        )
    })?)
}

pub fn memory_delete(runtime: &Runtime, id: &str) -> Result<(), UiError> {
    Ok(runtime.call(|engine, now| engine.memory_delete(now, id))?)
}

pub fn agent_settings_get(runtime: &Runtime) -> AgentSettings {
    runtime.call(|engine, _| engine.agent_settings())
}

pub fn agent_settings_set(
    runtime: &Runtime,
    settings: AgentSettings,
) -> Result<AgentSettings, UiError> {
    runtime.call(|engine, now| {
        engine.set_agent_settings(now, settings)?;
        Ok(engine.agent_settings())
    })
}

pub fn spend_today(runtime: &Runtime) -> Result<SpendView, UiError> {
    Ok(runtime.call(|engine, now| engine.spend_today(now))?)
}

pub fn mcp_list(runtime: &Runtime) -> Result<Vec<McpServerView>, UiError> {
    Ok(runtime.call(|engine, _| engine.mcp_servers())?)
}

pub fn mcp_add(runtime: &Runtime, config: McpServerConfig) -> Result<Vec<McpServerView>, UiError> {
    runtime.call(|engine, now| {
        engine.mcp_add(now, config)?;
        Ok(engine.mcp_servers()?)
    })
}

pub fn mcp_remove(runtime: &Runtime, name: &str) -> Result<Vec<McpServerView>, UiError> {
    runtime.call(|engine, now| {
        engine.mcp_remove(now, name)?;
        Ok(engine.mcp_servers()?)
    })
}

pub fn audit_list(runtime: &Runtime, limit: Option<u32>) -> Result<Vec<AuditView>, UiError> {
    Ok(runtime.call(|engine, _| engine.audit_newest(limit.unwrap_or(500)))?)
}

/// What the settings screen shows of a provider. Never the key.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct ProviderKeyView {
    pub provider: String,
    pub label: String,
    /// The one host its key is sent to.
    pub host: String,
    pub has_key: bool,
    /// Whether the laptop has a client for it yet (ADR 0009, point 9).
    pub has_client: bool,
    /// The variable a key may be taken from, and whether it is set.
    pub env_var: String,
    pub env_present: bool,
}

fn env_var(provider: Provider) -> &'static str {
    match provider {
        Provider::Anthropic => "ANTHROPIC_API_KEY",
        Provider::OpenAi => "OPENAI_API_KEY",
        Provider::DeepSeek => "DEEPSEEK_API_KEY",
    }
}

pub fn provider_keys(keys: &ProviderKeys) -> Vec<ProviderKeyView> {
    Provider::ALL
        .into_iter()
        .map(|provider| ProviderKeyView {
            provider: provider.as_str().to_string(),
            label: provider.label().to_string(),
            host: provider.host().to_string(),
            has_key: keys.has(provider.as_str()),
            has_client: provider.has_client(),
            env_var: env_var(provider).to_string(),
            env_present: std::env::var_os(env_var(provider)).is_some_and(|value| !value.is_empty()),
        })
        .collect()
}

fn provider_of(name: &str) -> Result<Provider, UiError> {
    Provider::parse(name).ok_or_else(|| bad("There is no such provider."))
}

/// Keeps a key that has the provider's shape, and tells the core never to write it.
fn keep(
    runtime: &Runtime,
    keys: &ProviderKeys,
    provider: Provider,
    key: Secret,
    from: &str,
) -> Result<(), UiError> {
    let text = std::str::from_utf8(key.expose())
        .map(str::to_string)
        .map_err(|_| bad("That is not a key."))?;
    if !looks_like_key(provider.as_str(), &text) {
        return Err(bad(&format!(
            "That does not look like a {} key. Copy the whole key, then try again.",
            provider.label()
        )));
    }
    keys.store(provider.as_str(), &key)
        .map_err(|error| UiError {
            code: "internal".to_string(),
            message: format!("The key could not be kept: {error}."),
        })?;
    runtime.call(|engine, now| {
        engine.add_secret(&text);
        engine.note_provider_key(now, provider.as_str(), from)
    })?;
    Ok(())
}

/// Takes the provider's key from the clipboard, keeps it under DPAPI and empties the clipboard.
pub fn provider_key_from_clipboard(
    runtime: &Runtime,
    keys: &ProviderKeys,
    provider: &str,
) -> Result<Vec<ProviderKeyView>, UiError> {
    let provider = provider_of(provider)?;
    #[cfg(windows)]
    {
        let read = geeg_secrets::read_clipboard_text().map_err(|error| UiError {
            code: "internal".to_string(),
            message: error.to_string(),
        })?;
        let Some(key) = read else {
            return Err(bad(
                "The clipboard holds no text. Copy the key, then try again.",
            ));
        };
        keep(runtime, keys, provider, key, "set from the clipboard")?;
        // The key does not stay where every program can read it.
        let _ = geeg_secrets::empty_clipboard();
    }
    #[cfg(not(windows))]
    {
        let _ = (runtime, provider);
        return Err(bad("The clipboard is read on Windows only."));
    }
    Ok(provider_keys(keys))
}

/// Takes the provider's key from its environment variable and keeps it under DPAPI.
pub fn provider_key_from_env(
    runtime: &Runtime,
    keys: &ProviderKeys,
    provider: &str,
) -> Result<Vec<ProviderKeyView>, UiError> {
    let provider = provider_of(provider)?;
    let Some(value) = std::env::var(env_var(provider))
        .ok()
        .filter(|value| !value.trim().is_empty())
    else {
        return Err(bad(&format!("{} is not set.", env_var(provider))));
    };
    keep(
        runtime,
        keys,
        provider,
        Secret::new(value.trim().as_bytes().to_vec()),
        "set from the environment",
    )?;
    Ok(provider_keys(keys))
}

pub fn provider_key_remove(
    runtime: &Runtime,
    keys: &ProviderKeys,
    provider: &str,
) -> Result<Vec<ProviderKeyView>, UiError> {
    let provider = provider_of(provider)?;
    let removed = keys.remove(provider.as_str()).map_err(|error| UiError {
        code: "internal".to_string(),
        message: format!("The key could not be removed: {error}."),
    })?;
    if removed {
        runtime.call(|engine, now| engine.note_provider_key(now, provider.as_str(), "removed"))?;
    }
    Ok(provider_keys(keys))
}
