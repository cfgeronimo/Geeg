//! The model plug: one trait every model fits behind (`GHQ.md`, section 3).
//!
//! A room talks to its model only through `ModelPort`. Swapping the model means plugging in
//! another `ModelPort`; nothing else in the room changes. Three adapters come with the crate:
//!
//! - `OpenAiCompatible`: the chat-completions shape spoken by `llama-server` on the phones and the
//!   laptop, and by Ollama, LM Studio and vLLM. It builds the request and reads the reply; the
//!   bytes travel through a `Transport`, so the adapter is tested without a network.
//! - `Anthropic`: Claude through the Messages API, with the key read from the environment.
//! - `OpenAiCompatible::gateway`: the same shape through a gateway that holds provider keys.
//! - `Embedded`: hands the request to a model client inside a bigger program.
//! - `Scripted`: plays back written replies, for tests and the simulator.
//!
//! No adapter picks another model when its own fails. It returns the reason.

use std::collections::VecDeque;

use serde::{Deserialize, Serialize};
use serde_json::{Map, Value, json};

use crate::spec::{ModelBinding, ToolCallStyle};

/// Who said a message.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Role {
    System,
    User,
    Assistant,
    Tool,
}

/// One message in the conversation with the model.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Message {
    pub role: Role,
    pub content: String,
    /// The tool calls an assistant message asked for.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub tool_calls: Vec<ToolCall>,
    /// For a tool message: which call it answers.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub tool_call_id: Option<String>,
}

impl Message {
    pub fn system(content: impl Into<String>) -> Message {
        Message::plain(Role::System, content)
    }

    pub fn user(content: impl Into<String>) -> Message {
        Message::plain(Role::User, content)
    }

    pub fn assistant(content: impl Into<String>, tool_calls: Vec<ToolCall>) -> Message {
        Message {
            role: Role::Assistant,
            content: content.into(),
            tool_calls,
            tool_call_id: None,
        }
    }

    pub fn tool(call_id: &str, content: impl Into<String>) -> Message {
        Message {
            role: Role::Tool,
            content: content.into(),
            tool_calls: Vec::new(),
            tool_call_id: Some(call_id.to_owned()),
        }
    }

    fn plain(role: Role, content: impl Into<String>) -> Message {
        Message {
            role,
            content: content.into(),
            tool_calls: Vec::new(),
            tool_call_id: None,
        }
    }

    /// Characters the message puts in front of the model, for the token estimate.
    pub fn weight(&self) -> usize {
        self.content.len()
            + self
                .tool_calls
                .iter()
                .map(|c| c.name.len() + c.arguments.to_string().len())
                .sum::<usize>()
    }
}

/// One tool call the model asked for.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct ToolCall {
    pub id: String,
    pub name: String,
    pub arguments: Value,
}

/// A tool as the model is told about it.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct ToolSpec {
    pub name: String,
    pub description: String,
    /// JSON Schema of the arguments.
    pub parameters: Value,
}

/// What a room sends to its model for one turn.
#[derive(Clone, Debug, PartialEq)]
pub struct ModelRequest {
    pub messages: Vec<Message>,
    /// Offered natively. Empty when the room uses the written tool form instead.
    pub tools: Vec<ToolSpec>,
    pub max_output_tokens: u32,
    pub temperature_milli: u16,
    pub thinking: bool,
    /// Why this call is made. Recorded with the call on the room's screen.
    pub purpose: String,
}

/// Tokens a call used, as the server counted them, or estimated when it did not say.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct Usage {
    pub input_tokens: u64,
    pub output_tokens: u64,
    /// Input tokens the server served from its cache, when it says.
    pub cached_tokens: u64,
    /// True when the numbers are the room's estimate, not the server's count.
    pub estimated: bool,
}

impl Usage {
    pub fn total(&self) -> u64 {
        self.input_tokens + self.output_tokens
    }
}

/// Why a model stopped.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum StopReason {
    Finished,
    ToolCalls,
    Length,
    Other,
}

/// The model's answer to one turn.
#[derive(Clone, Debug, PartialEq)]
pub struct ModelReply {
    pub text: String,
    pub tool_calls: Vec<ToolCall>,
    pub usage: Usage,
    pub stop: StopReason,
}

/// Why a call failed. Shown on the screen and returned with the task.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum ModelError {
    /// The server could not be reached or did not answer in time.
    Unreachable(String),
    /// The server answered with an error.
    Refused(String),
    /// The answer could not be read.
    BadReply(String),
    /// No model is plugged into the room.
    NotPlugged,
}

impl std::fmt::Display for ModelError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            ModelError::Unreachable(r) => write!(f, "the model's server did not answer: {r}"),
            ModelError::Refused(r) => write!(f, "the model's server refused the call: {r}"),
            ModelError::BadReply(r) => write!(f, "the model's reply could not be read: {r}"),
            ModelError::NotPlugged => write!(f, "no model is plugged into this room"),
        }
    }
}

/// What a plugged-in model says about itself.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ModelInfo {
    /// Adapter and model, such as `openai_compatible:qwen3.5-2b`.
    pub label: String,
    pub context_tokens: u32,
    pub tool_calls: ToolCallStyle,
}

/// The plug. Anything that can answer a `ModelRequest` can work in a room.
pub trait ModelPort: Send {
    fn info(&self) -> ModelInfo;
    fn complete(&mut self, request: &ModelRequest) -> Result<ModelReply, ModelError>;
}

/// A rough count of tokens: four characters each, rounded up. Used only where the server gives no
/// count, and for the context budget, which keeps a margin for the error.
pub fn estimate_tokens(chars: usize) -> u64 {
    (chars as u64).div_ceil(4)
}

// ---- OpenAI-compatible servers ----

/// Carries one JSON request to a server and brings back its JSON answer. The real one is HTTP;
/// tests pass a fake.
pub trait Transport: Send {
    /// `headers` carries any key. A transport must never log it.
    fn post_json(
        &mut self,
        url: &str,
        headers: &[(String, String)],
        body: &Value,
    ) -> Result<Value, ModelError>;
}

/// Reads the token a binding names: from its `auth_env` variable, else from its `auth_file`.
/// The error says where the token was looked for, never the token.
pub fn token_from_env(binding: &ModelBinding) -> Result<Option<String>, ModelError> {
    if let Some(name) = &binding.auth_env {
        return match std::env::var(name) {
            Ok(v) if !v.trim().is_empty() => Ok(Some(v.trim().to_owned())),
            _ => Err(ModelError::Refused(format!(
                "the environment variable {name} that should hold this model's key is not set"
            ))),
        };
    }
    let Some(f) = &binding.auth_file else {
        return Ok(None);
    };
    let missing = || {
        ModelError::Refused(format!(
            "no token at {} in {} (the file this model's key should be read from)",
            f.pointer, f.path
        ))
    };
    let text = std::fs::read_to_string(&f.path).map_err(|_| missing())?;
    let value: Value = serde_json::from_str(&text).map_err(|_| missing())?;
    match value.pointer(&f.pointer).and_then(Value::as_str) {
        Some(t) if !t.trim().is_empty() => Ok(Some(t.trim().to_owned())),
        _ => Err(missing()),
    }
}

/// A model served in the chat-completions shape.
pub struct OpenAiCompatible<T: Transport> {
    binding: ModelBinding,
    transport: T,
    label: &'static str,
}

impl<T: Transport> OpenAiCompatible<T> {
    pub fn new(binding: ModelBinding, transport: T) -> Self {
        OpenAiCompatible {
            binding,
            transport,
            label: "openai_compatible",
        }
    }

    /// The same shape, through a gateway that holds the provider keys (`AdapterKind::Gateway`).
    pub fn gateway(binding: ModelBinding, transport: T) -> Self {
        OpenAiCompatible {
            binding,
            transport,
            label: "gateway",
        }
    }

    /// The request body, built from the room's request. Public so it can be checked in tests and
    /// shown on the screen.
    pub fn body(&self, request: &ModelRequest) -> Value {
        let messages: Vec<Value> = request.messages.iter().map(openai_message).collect();
        let mut body = Map::new();
        body.insert("model".into(), json!(self.binding.model));
        body.insert("messages".into(), Value::Array(messages));
        body.insert("max_tokens".into(), json!(request.max_output_tokens));
        body.insert(
            "temperature".into(),
            json!(f64::from(request.temperature_milli) / 1000.0),
        );
        body.insert("stream".into(), json!(false));
        if !request.tools.is_empty() {
            let tools: Vec<Value> = request
                .tools
                .iter()
                .map(|t| {
                    json!({"type": "function", "function": {
                        "name": t.name, "description": t.description, "parameters": t.parameters}})
                })
                .collect();
            body.insert("tools".into(), Value::Array(tools));
        }
        // llama-server reads this to switch a thinking model's reasoning off; other servers
        // ignore it.
        body.insert(
            "chat_template_kwargs".into(),
            json!({"enable_thinking": request.thinking}),
        );
        Value::Object(body)
    }

    fn url(&self) -> String {
        let base = self.binding.endpoint.trim_end_matches('/');
        if base.ends_with("/v1") {
            format!("{base}/chat/completions")
        } else {
            format!("{base}/v1/chat/completions")
        }
    }
}

fn openai_message(m: &Message) -> Value {
    let role = match m.role {
        Role::System => "system",
        Role::User => "user",
        Role::Assistant => "assistant",
        Role::Tool => "tool",
    };
    let mut out = Map::new();
    out.insert("role".into(), json!(role));
    out.insert("content".into(), json!(m.content));
    if !m.tool_calls.is_empty() {
        let calls: Vec<Value> = m
            .tool_calls
            .iter()
            .map(|c| {
                json!({"id": c.id, "type": "function", "function": {
                    "name": c.name, "arguments": c.arguments.to_string()}})
            })
            .collect();
        out.insert("tool_calls".into(), Value::Array(calls));
    }
    if let Some(id) = &m.tool_call_id {
        out.insert("tool_call_id".into(), json!(id));
    }
    Value::Object(out)
}

/// Reads a chat-completions answer.
pub fn parse_openai_reply(
    answer: &Value,
    request: &ModelRequest,
) -> Result<ModelReply, ModelError> {
    if let Some(error) = answer.get("error") {
        let reason = error
            .get("message")
            .and_then(Value::as_str)
            .map(str::to_owned)
            .unwrap_or_else(|| error.to_string());
        return Err(ModelError::Refused(reason));
    }
    let choice = answer
        .get("choices")
        .and_then(|c| c.get(0))
        .ok_or_else(|| ModelError::BadReply("no choices".into()))?;
    let message = choice
        .get("message")
        .ok_or_else(|| ModelError::BadReply("no message".into()))?;
    let text = message
        .get("content")
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_owned();
    let mut tool_calls = Vec::new();
    if let Some(calls) = message.get("tool_calls").and_then(Value::as_array) {
        for (i, call) in calls.iter().enumerate() {
            let function = call
                .get("function")
                .ok_or_else(|| ModelError::BadReply("a tool call has no function".into()))?;
            let name = function
                .get("name")
                .and_then(Value::as_str)
                .ok_or_else(|| ModelError::BadReply("a tool call has no name".into()))?;
            let arguments = match function.get("arguments") {
                Some(Value::String(s)) if s.trim().is_empty() => json!({}),
                Some(Value::String(s)) => serde_json::from_str(s).unwrap_or_else(|_| {
                    // Kept as text so the tool can tell the model its arguments were not JSON.
                    json!({"_unparsed": s})
                }),
                Some(v) => v.clone(),
                None => json!({}),
            };
            let id = call
                .get("id")
                .and_then(Value::as_str)
                .map(str::to_owned)
                .unwrap_or_else(|| format!("call_{i}"));
            tool_calls.push(ToolCall {
                id,
                name: name.to_owned(),
                arguments,
            });
        }
    }
    let stop = match choice.get("finish_reason").and_then(Value::as_str) {
        Some("stop") => StopReason::Finished,
        Some("tool_calls") => StopReason::ToolCalls,
        Some("length") => StopReason::Length,
        _ if !tool_calls.is_empty() => StopReason::ToolCalls,
        _ => StopReason::Other,
    };
    let usage = match answer.get("usage") {
        Some(u) => Usage {
            input_tokens: u.get("prompt_tokens").and_then(Value::as_u64).unwrap_or(0),
            output_tokens: u
                .get("completion_tokens")
                .and_then(Value::as_u64)
                .unwrap_or(0),
            cached_tokens: u
                .get("prompt_tokens_details")
                .and_then(|d| d.get("cached_tokens"))
                .and_then(Value::as_u64)
                .unwrap_or(0),
            estimated: false,
        },
        None => Usage {
            input_tokens: estimate_tokens(request.messages.iter().map(Message::weight).sum()),
            output_tokens: estimate_tokens(text.len()),
            cached_tokens: 0,
            estimated: true,
        },
    };
    Ok(ModelReply {
        text,
        tool_calls,
        usage,
        stop,
    })
}

impl<T: Transport> ModelPort for OpenAiCompatible<T> {
    fn info(&self) -> ModelInfo {
        ModelInfo {
            label: format!("{}:{}", self.label, self.binding.model),
            context_tokens: self.binding.context_tokens,
            tool_calls: self.binding.tool_calls,
        }
    }

    fn complete(&mut self, request: &ModelRequest) -> Result<ModelReply, ModelError> {
        let body = self.body(request);
        let url = self.url();
        let headers: Vec<(String, String)> = token_from_env(&self.binding)?
            .map(|t| vec![("Authorization".to_owned(), format!("Bearer {t}"))])
            .unwrap_or_default();
        let answer = self.transport.post_json(&url, &headers, &body)?;
        parse_openai_reply(&answer, request)
    }
}

// ---- Anthropic's Messages API ----

/// Claude, through Anthropic's Messages API.
pub struct Anthropic<T: Transport> {
    binding: ModelBinding,
    transport: T,
}

impl<T: Transport> Anthropic<T> {
    pub fn new(binding: ModelBinding, transport: T) -> Self {
        Anthropic { binding, transport }
    }

    /// The request body. The system message goes in `system`; tool results go back as
    /// `tool_result` blocks in one user message, as the API requires.
    pub fn body(&self, request: &ModelRequest) -> Value {
        let mut system = String::new();
        let mut messages: Vec<Value> = Vec::new();
        let mut pending_results: Vec<Value> = Vec::new();
        let flush = |messages: &mut Vec<Value>, pending: &mut Vec<Value>| {
            if !pending.is_empty() {
                messages.push(json!({"role": "user", "content": std::mem::take(pending)}));
            }
        };
        for m in &request.messages {
            match m.role {
                Role::System => {
                    if !system.is_empty() {
                        system.push('\n');
                    }
                    system.push_str(&m.content);
                }
                Role::Tool => pending_results.push(json!({
                    "type": "tool_result",
                    "tool_use_id": m.tool_call_id.clone().unwrap_or_default(),
                    "content": m.content,
                })),
                Role::User => {
                    flush(&mut messages, &mut pending_results);
                    messages.push(json!({"role": "user", "content": m.content}));
                }
                Role::Assistant => {
                    flush(&mut messages, &mut pending_results);
                    let mut blocks = Vec::new();
                    if !m.content.trim().is_empty() {
                        blocks.push(json!({"type": "text", "text": m.content}));
                    }
                    for c in &m.tool_calls {
                        blocks.push(json!({"type": "tool_use", "id": c.id, "name": c.name, "input": c.arguments}));
                    }
                    messages.push(json!({"role": "assistant", "content": blocks}));
                }
            }
        }
        flush(&mut messages, &mut pending_results);
        let mut body = Map::new();
        body.insert("model".into(), json!(self.binding.model));
        body.insert("max_tokens".into(), json!(request.max_output_tokens));
        body.insert(
            "temperature".into(),
            json!(f64::from(request.temperature_milli) / 1000.0),
        );
        if !system.is_empty() {
            // Marked for caching: the instructions are the same every turn, so later turns read
            // them from the cache at a fraction of the price.
            body.insert(
                "system".into(),
                json!([{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]),
            );
        }
        body.insert("messages".into(), Value::Array(messages));
        if !request.tools.is_empty() {
            // Anthropic's tool names allow letters, digits, `_` and `-`, not dots.
            let tools: Vec<Value> = request
                .tools
                .iter()
                .map(|t| json!({"name": anthropic_name(&t.name), "description": t.description, "input_schema": t.parameters}))
                .collect();
            body.insert("tools".into(), Value::Array(tools));
        }
        Value::Object(body)
    }
}

/// `fs.read` is sent as `fs__read` and read back the same way.
pub fn anthropic_name(name: &str) -> String {
    name.replace('.', "__")
}

fn from_anthropic_name(name: &str) -> String {
    name.replace("__", ".")
}

/// Reads a Messages API answer.
pub fn parse_anthropic_reply(answer: &Value) -> Result<ModelReply, ModelError> {
    if answer.get("type").and_then(Value::as_str) == Some("error") {
        let reason = answer
            .pointer("/error/message")
            .and_then(Value::as_str)
            .unwrap_or("unknown error")
            .to_owned();
        return Err(ModelError::Refused(reason));
    }
    let blocks = answer
        .get("content")
        .and_then(Value::as_array)
        .ok_or_else(|| ModelError::BadReply("no content".into()))?;
    let mut text = String::new();
    let mut tool_calls = Vec::new();
    for b in blocks {
        match b.get("type").and_then(Value::as_str) {
            Some("text") => text.push_str(b.get("text").and_then(Value::as_str).unwrap_or("")),
            Some("tool_use") => tool_calls.push(ToolCall {
                id: b.get("id").and_then(Value::as_str).unwrap_or("").to_owned(),
                name: from_anthropic_name(b.get("name").and_then(Value::as_str).unwrap_or("")),
                arguments: b.get("input").cloned().unwrap_or_else(|| json!({})),
            }),
            _ => {}
        }
    }
    let stop = match answer.get("stop_reason").and_then(Value::as_str) {
        Some("end_turn") | Some("stop_sequence") => StopReason::Finished,
        Some("tool_use") => StopReason::ToolCalls,
        Some("max_tokens") => StopReason::Length,
        _ => StopReason::Other,
    };
    let u = answer.get("usage");
    let get = |k: &str| {
        u.and_then(|u| u.get(k))
            .and_then(Value::as_u64)
            .unwrap_or(0)
    };
    let cached = get("cache_read_input_tokens");
    let usage = Usage {
        input_tokens: get("input_tokens") + cached + get("cache_creation_input_tokens"),
        output_tokens: get("output_tokens"),
        cached_tokens: cached,
        estimated: u.is_none(),
    };
    Ok(ModelReply {
        text,
        tool_calls,
        usage,
        stop,
    })
}

impl<T: Transport> ModelPort for Anthropic<T> {
    fn info(&self) -> ModelInfo {
        ModelInfo {
            label: format!("anthropic:{}", self.binding.model),
            context_tokens: self.binding.context_tokens,
            tool_calls: self.binding.tool_calls,
        }
    }

    fn complete(&mut self, request: &ModelRequest) -> Result<ModelReply, ModelError> {
        let key = token_from_env(&self.binding)?
            .ok_or_else(|| ModelError::Refused("no key is named for this model".into()))?;
        let body = self.body(request);
        let url = format!(
            "{}/v1/messages",
            self.binding.endpoint.trim_end_matches('/')
        );
        let headers = vec![
            ("x-api-key".to_owned(), key),
            ("anthropic-version".to_owned(), "2023-06-01".to_owned()),
        ];
        let answer = self.transport.post_json(&url, &headers, &body)?;
        parse_anthropic_reply(&answer)
    }
}

// ---- an embedded gateway ----

/// A gateway built into a bigger program, as the room sees it: the program hands the request to
/// its own model client. The room never touches a key.
pub trait GatewayClient: Send {
    fn complete(&mut self, model: &str, request: &ModelRequest) -> Result<ModelReply, ModelError>;
}

pub struct Embedded<G: GatewayClient> {
    binding: ModelBinding,
    client: G,
}

impl<G: GatewayClient> Embedded<G> {
    pub fn new(binding: ModelBinding, client: G) -> Self {
        Embedded { binding, client }
    }
}

impl<G: GatewayClient> ModelPort for Embedded<G> {
    fn info(&self) -> ModelInfo {
        ModelInfo {
            label: format!("embedded:{}", self.binding.model),
            context_tokens: self.binding.context_tokens,
            tool_calls: self.binding.tool_calls,
        }
    }

    fn complete(&mut self, request: &ModelRequest) -> Result<ModelReply, ModelError> {
        self.client.complete(&self.binding.model, request)
    }
}

// ---- scripted ----

/// Plays back replies in order, and keeps every request it was sent so a test can read them.
pub struct Scripted {
    label: String,
    context_tokens: u32,
    style: ToolCallStyle,
    replies: VecDeque<Result<ModelReply, ModelError>>,
    pub seen: Vec<ModelRequest>,
    /// Time each reply takes, so a demo can be watched.
    delay: std::time::Duration,
    /// Replies for calls that offer no tools (day plans, reflections), taken in turn without
    /// touching the task script. Empty: such calls take the next scripted reply like any other.
    chat: Vec<String>,
    chat_next: usize,
}

impl Scripted {
    pub fn new(context_tokens: u32, style: ToolCallStyle) -> Scripted {
        Scripted {
            label: "scripted".into(),
            context_tokens,
            style,
            replies: VecDeque::new(),
            seen: Vec::new(),
            delay: std::time::Duration::ZERO,
            chat: Vec::new(),
            chat_next: 0,
        }
    }

    /// Canned replies for tool-free calls, used in turn (see `chat`).
    pub fn chatting(mut self, replies: &[&str]) -> Self {
        self.chat = replies.iter().map(|r| (*r).to_owned()).collect();
        self
    }

    pub fn slow(mut self, millis: u64) -> Self {
        self.delay = std::time::Duration::from_millis(millis);
        self
    }

    pub fn labelled(mut self, label: &str) -> Self {
        self.label = label.to_owned();
        self
    }

    /// A reply with text only.
    pub fn say(mut self, text: &str) -> Self {
        self.replies.push_back(Ok(ModelReply {
            text: text.to_owned(),
            tool_calls: Vec::new(),
            usage: Usage {
                input_tokens: 0,
                output_tokens: estimate_tokens(text.len()),
                cached_tokens: 0,
                estimated: true,
            },
            stop: StopReason::Finished,
        }));
        self
    }

    /// A reply that asks for one tool.
    pub fn call(mut self, name: &str, arguments: Value) -> Self {
        let n = self.replies.len();
        self.replies.push_back(Ok(ModelReply {
            text: String::new(),
            tool_calls: vec![ToolCall {
                id: format!("call_{n}"),
                name: name.to_owned(),
                arguments,
            }],
            usage: Usage {
                input_tokens: 0,
                output_tokens: 8,
                cached_tokens: 0,
                estimated: true,
            },
            stop: StopReason::ToolCalls,
        }));
        self
    }

    pub fn fail(mut self, error: ModelError) -> Self {
        self.replies.push_back(Err(error));
        self
    }
}

impl ModelPort for Scripted {
    fn info(&self) -> ModelInfo {
        ModelInfo {
            label: self.label.clone(),
            context_tokens: self.context_tokens,
            tool_calls: self.style,
        }
    }

    fn complete(&mut self, request: &ModelRequest) -> Result<ModelReply, ModelError> {
        self.seen.push(request.clone());
        if !self.delay.is_zero() {
            std::thread::sleep(self.delay);
        }
        if request.tools.is_empty() && !self.chat.is_empty() {
            // A prompt that asks for places gets the next reply that names places; any other
            // gets the next that does not, so plans and reflections each get a fitting answer.
            // A reply may start with `[words]`: it is only for prompts that contain those words.
            let prompt = request
                .messages
                .last()
                .map(|m| m.content.clone())
                .unwrap_or_default();
            let wants_places = prompt.contains("PLACES:");
            let marker = |r: &str| -> Option<String> {
                r.strip_prefix('[')
                    .and_then(|x| x.split_once(']'))
                    .map(|(m, _)| m.to_owned())
            };
            let n = self.chat.len();
            let order: Vec<usize> = (0..n).map(|k| (self.chat_next + k) % n).collect();
            let pick = order
                .iter()
                .copied()
                .find(|&i| marker(&self.chat[i]).is_some_and(|m| prompt.contains(&m)))
                .or_else(|| {
                    order.iter().copied().find(|&i| {
                        marker(&self.chat[i]).is_none()
                            && self.chat[i].contains("PLACES:") == wants_places
                    })
                })
                .unwrap_or(self.chat_next % n);
            self.chat_next = pick + 1;
            let text = match marker(&self.chat[pick]) {
                Some(m) => self.chat[pick][m.len() + 2..].trim().to_owned(),
                None => self.chat[pick].clone(),
            };
            return Ok(ModelReply {
                usage: Usage {
                    input_tokens: estimate_tokens(
                        request.messages.iter().map(Message::weight).sum(),
                    ),
                    output_tokens: estimate_tokens(text.len()),
                    cached_tokens: 0,
                    estimated: true,
                },
                text,
                tool_calls: Vec::new(),
                stop: StopReason::Finished,
            });
        }
        let mut reply = self
            .replies
            .pop_front()
            .unwrap_or_else(|| Err(ModelError::Unreachable("the script has ended".into())))?;
        if reply.usage.input_tokens == 0 {
            reply.usage.input_tokens =
                estimate_tokens(request.messages.iter().map(Message::weight).sum());
        }
        Ok(reply)
    }
}

/// The empty socket: a room with no model fails every call with `NotPlugged`.
pub struct Unplugged;

impl ModelPort for Unplugged {
    fn info(&self) -> ModelInfo {
        ModelInfo {
            label: "unplugged".into(),
            context_tokens: 0,
            tool_calls: ToolCallStyle::Text,
        }
    }

    fn complete(&mut self, _request: &ModelRequest) -> Result<ModelReply, ModelError> {
        Err(ModelError::NotPlugged)
    }
}
