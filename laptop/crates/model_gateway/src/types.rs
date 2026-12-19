//! The neutral shape of a model call. The agent runtime speaks only this; each provider's client
//! translates it to its own API and back.

use std::fmt;

use serde::{Deserialize, Serialize};
use serde_json::Value;

/// A model provider. Only these three exist, and each key goes to its own host only (hard rules
/// 2 and 12).
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Provider {
    Anthropic,
    #[serde(rename = "openai")]
    OpenAi,
    #[serde(rename = "deepseek")]
    DeepSeek,
}

impl Provider {
    pub const ALL: [Provider; 3] = [Provider::Anthropic, Provider::OpenAi, Provider::DeepSeek];

    pub const fn as_str(self) -> &'static str {
        match self {
            Provider::Anthropic => "anthropic",
            Provider::OpenAi => "openai",
            Provider::DeepSeek => "deepseek",
        }
    }

    pub fn parse(name: &str) -> Option<Provider> {
        Provider::ALL
            .into_iter()
            .find(|provider| provider.as_str() == name)
    }

    pub const fn label(self) -> &'static str {
        match self {
            Provider::Anthropic => "Anthropic",
            Provider::OpenAi => "OpenAI",
            Provider::DeepSeek => "DeepSeek",
        }
    }

    /// The one host this provider's key may be sent to.
    pub const fn host(self) -> &'static str {
        match self {
            Provider::Anthropic => "api.anthropic.com",
            Provider::OpenAi => "api.openai.com",
            Provider::DeepSeek => "api.deepseek.com",
        }
    }

    /// Whether the laptop has a client for this provider. OpenAI and DeepSeek wait for their own
    /// decision (ADR 0009, point 9).
    pub const fn has_client(self) -> bool {
        matches!(self, Provider::Anthropic)
    }
}

/// How hard the model works on a call, where the provider has such a setting.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Effort {
    Low,
    Medium,
    High,
    Xhigh,
    Max,
}

impl Effort {
    pub const ALL: [Effort; 5] = [
        Effort::Low,
        Effort::Medium,
        Effort::High,
        Effort::Xhigh,
        Effort::Max,
    ];

    pub const fn as_str(self) -> &'static str {
        match self {
            Effort::Low => "low",
            Effort::Medium => "medium",
            Effort::High => "high",
            Effort::Xhigh => "xhigh",
            Effort::Max => "max",
        }
    }

    pub fn parse(name: &str) -> Option<Effort> {
        Effort::ALL
            .into_iter()
            .find(|effort| effort.as_str() == name)
    }
}

/// What a model is used for. Each role has its own model and effort, set by hand (ADR 0009).
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Role {
    /// Writes the first todo list of a run.
    Planner,
    /// Runs an agent task.
    Agent,
    /// Runs a child agent task.
    Subagent,
    /// Summarizes a run's earlier steps when its context grows too long.
    Compactor,
}

impl Role {
    pub const ALL: [Role; 4] = [Role::Planner, Role::Agent, Role::Subagent, Role::Compactor];

    pub const fn as_str(self) -> &'static str {
        match self {
            Role::Planner => "planner",
            Role::Agent => "agent",
            Role::Subagent => "subagent",
            Role::Compactor => "compactor",
        }
    }

    pub fn parse(name: &str) -> Option<Role> {
        Role::ALL.into_iter().find(|role| role.as_str() == name)
    }
}

/// The model a role uses.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct RoleSetting {
    pub provider: Provider,
    /// The provider's exact model id.
    pub model: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub effort: Option<Effort>,
    /// The most tokens one reply may have.
    pub max_tokens: u32,
}

/// The default for a role with no setting (ADR 0009, point 5). A run that uses one records it.
pub fn default_role(role: Role) -> RoleSetting {
    let (model, effort, max_tokens) = match role {
        Role::Planner => ("claude-opus-5-5", Effort::High, 16_000),
        Role::Agent | Role::Subagent => ("claude-sonnet-5-5", Effort::Medium, 16_000),
        Role::Compactor => ("claude-haiku-5-5", Effort::Low, 8_000),
    };
    RoleSetting {
        provider: Provider::Anthropic,
        model: model.to_string(),
        effort: Some(effort),
        max_tokens,
    }
}

/// Who wrote a message.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Speaker {
    User,
    Assistant,
}

/// One piece of a message.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(tag = "type", rename_all = "snake_case")]
pub enum Part {
    Text {
        text: String,
    },
    /// The model asks for a tool to be run.
    ToolCall {
        id: String,
        name: String,
        input: Value,
    },
    /// What a tool call gave back. All results of one assistant turn go in one user message.
    ToolResult {
        call_id: String,
        content: String,
        #[serde(default)]
        is_error: bool,
    },
    /// A summary of what the model thought, when the provider gives one. It is shown, not sent:
    /// the provider's own record of the thinking travels in [`Message::raw`].
    Thinking {
        text: String,
    },
}

/// One message of a conversation.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Message {
    pub speaker: Speaker,
    pub parts: Vec<Part>,
    /// The provider's own record of an assistant turn. It is sent back exactly as it came:
    /// thinking blocks are bound to the conversation that made them.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub raw: Option<Value>,
}

impl Message {
    pub fn user_text(text: impl Into<String>) -> Message {
        Message {
            speaker: Speaker::User,
            parts: vec![Part::Text { text: text.into() }],
            raw: None,
        }
    }

    /// The results of one assistant turn's tool calls, as one user message.
    pub fn tool_results(results: Vec<Part>) -> Message {
        Message {
            speaker: Speaker::User,
            parts: results,
            raw: None,
        }
    }

    /// The text parts, joined.
    pub fn text(&self) -> String {
        let mut out = String::new();
        for part in &self.parts {
            if let Part::Text { text } = part {
                if !out.is_empty() && !text.is_empty() {
                    out.push('\n');
                }
                out.push_str(text);
            }
        }
        out
    }

    /// The tool calls the model asked for, in order.
    pub fn tool_calls(&self) -> Vec<ToolCall> {
        self.parts
            .iter()
            .filter_map(|part| match part {
                Part::ToolCall { id, name, input } => Some(ToolCall {
                    id: id.clone(),
                    name: name.clone(),
                    input: input.clone(),
                }),
                _ => None,
            })
            .collect()
    }
}

/// A tool call, taken out of a message.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct ToolCall {
    pub id: String,
    pub name: String,
    pub input: Value,
}

/// A tool as the model is told of it.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct ToolSpec {
    pub name: String,
    pub description: String,
    /// A JSON Schema of an object.
    pub input_schema: Value,
}

/// One call to a model.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct ModelRequest {
    pub provider: Provider,
    pub model: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub effort: Option<Effort>,
    pub max_tokens: u32,
    /// Fixed for the whole of a run.
    pub system: String,
    pub messages: Vec<Message>,
    /// Fixed for the whole of a run.
    #[serde(default)]
    pub tools: Vec<ToolSpec>,
}

/// Why a reply ended.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum Stop {
    /// The model is done.
    EndTurn,
    /// The model waits for the results of its tool calls.
    ToolUse,
    /// The reply reached its token limit and is cut off.
    MaxTokens,
    /// The provider's safeguards declined.
    Refusal {
        #[serde(default, skip_serializing_if = "Option::is_none")]
        category: Option<String>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        explanation: Option<String>,
    },
    /// The conversation no longer fits the model's context.
    ContextFull,
    Other {
        reason: String,
    },
}

/// Tokens of one call, as the provider counts them.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct Usage {
    pub input_tokens: u64,
    pub output_tokens: u64,
    #[serde(default)]
    pub cache_read_tokens: u64,
    #[serde(default)]
    pub cache_write_tokens: u64,
}

impl Usage {
    pub fn add(&mut self, other: &Usage) {
        self.input_tokens = self.input_tokens.saturating_add(other.input_tokens);
        self.output_tokens = self.output_tokens.saturating_add(other.output_tokens);
        self.cache_read_tokens = self
            .cache_read_tokens
            .saturating_add(other.cache_read_tokens);
        self.cache_write_tokens = self
            .cache_write_tokens
            .saturating_add(other.cache_write_tokens);
    }

    /// Every input token of the call, read from the cache or not.
    pub fn prompt_tokens(&self) -> u64 {
        self.input_tokens
            .saturating_add(self.cache_read_tokens)
            .saturating_add(self.cache_write_tokens)
    }
}

/// A model's answer.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct ModelReply {
    /// An assistant message, with the provider's own record in `raw` when it has one.
    pub message: Message,
    pub stop: Stop,
    pub usage: Usage,
    /// The model that answered, as the provider names it.
    pub model: String,
}

/// A piece of a reply while it arrives.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Delta {
    Text(String),
    Thinking(String),
}

/// Why a call failed. A missing model is its own case: the run fails with it and nothing else is
/// tried (hard rule 17).
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum ModelError {
    /// The laptop has no client for this provider yet.
    NoClient {
        provider: Provider,
    },
    /// No key is stored for the provider.
    NoKey {
        provider: Provider,
    },
    /// The provider says the model does not exist or this key may not use it.
    Unavailable {
        model: String,
        reason: String,
    },
    /// The key was refused.
    Auth {
        reason: String,
    },
    RateLimited {
        retry_after_s: Option<u64>,
    },
    Overloaded,
    /// The provider refused the request as it was written.
    BadRequest {
        reason: String,
    },
    Server {
        status: u16,
        reason: String,
    },
    Network {
        reason: String,
    },
    Timeout,
    Cancelled,
    /// The reply could not be read.
    Decode {
        reason: String,
    },
}

impl ModelError {
    /// Whether the same call may work later.
    pub fn retryable(&self) -> bool {
        matches!(
            self,
            ModelError::RateLimited { .. }
                | ModelError::Overloaded
                | ModelError::Server { .. }
                | ModelError::Network { .. }
                | ModelError::Timeout
        )
    }

    /// A short name for logs and the run view.
    pub const fn code(&self) -> &'static str {
        match self {
            ModelError::NoClient { .. } => "provider_not_available",
            ModelError::NoKey { .. } => "no_key",
            ModelError::Unavailable { .. } => "model_unavailable",
            ModelError::Auth { .. } => "auth",
            ModelError::RateLimited { .. } => "rate_limited",
            ModelError::Overloaded => "overloaded",
            ModelError::BadRequest { .. } => "bad_request",
            ModelError::Server { .. } => "server",
            ModelError::Network { .. } => "network",
            ModelError::Timeout => "timeout",
            ModelError::Cancelled => "cancelled",
            ModelError::Decode { .. } => "decode",
        }
    }
}

impl fmt::Display for ModelError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            ModelError::NoClient { provider } => write!(
                f,
                "{} has no client on the laptop yet. Choose an Anthropic model for this role.",
                provider.label()
            ),
            ModelError::NoKey { provider } => write!(
                f,
                "No {} key is stored. Add one in Settings, under Providers.",
                provider.label()
            ),
            ModelError::Unavailable { model, reason } => write!(
                f,
                "The model {model} is not available: {reason}. Nothing else was tried."
            ),
            ModelError::Auth { reason } => write!(f, "The provider refused the key: {reason}"),
            ModelError::RateLimited { retry_after_s } => match retry_after_s {
                Some(seconds) => write!(f, "Rate limited; the provider asks to wait {seconds} s."),
                None => f.write_str("Rate limited by the provider."),
            },
            ModelError::Overloaded => f.write_str("The provider is overloaded."),
            ModelError::BadRequest { reason } => {
                write!(f, "The provider refused the request: {reason}")
            }
            ModelError::Server { status, reason } => {
                write!(f, "The provider failed with status {status}: {reason}")
            }
            ModelError::Network { reason } => {
                write!(f, "The provider could not be reached: {reason}")
            }
            ModelError::Timeout => f.write_str("The provider did not answer in time."),
            ModelError::Cancelled => f.write_str("The call was canceled."),
            ModelError::Decode { reason } => write!(f, "The reply could not be read: {reason}"),
        }
    }
}

impl std::error::Error for ModelError {}

/// The one way the laptop calls a model (ADR 0009, point 7). It is the only place where a key
/// meets a request, and where the tester puts its faults.
pub trait ModelGateway: Send + Sync {
    /// Makes one call, streaming the reply's pieces to `on_delta` as they arrive. `cancelled` is
    /// asked from time to time; when it says yes the call stops with [`ModelError::Cancelled`].
    fn call(
        &self,
        request: &ModelRequest,
        on_delta: &mut dyn FnMut(Delta),
        cancelled: &dyn Fn() -> bool,
    ) -> Result<ModelReply, ModelError>;
}
