//! The Anthropic client, on Anthropic's official Rust SDK (ADR 0009, point 8; ADR 0016).
//!
//! - The key comes from the laptop's store at the moment of a call and goes to
//!   `https://api.anthropic.com` only. The client is built in code, never from the environment,
//!   so no variable can send the key elsewhere, and no proxy is used.
//! - Thinking is adaptive, the one mode the current models have; its summaries feed the run view.
//! - No automatic fallback to another model is asked for (hard rule 17): a refusal ends the call
//!   and says why.
//! - An assistant turn goes back to the API exactly as it came: its thinking blocks are bound to
//!   the conversation.

use std::collections::BTreeMap;
use std::sync::{Arc, Mutex, MutexGuard};
use std::time::Duration;

use anthropic::error::ApiErrorKind;
use anthropic::transport::{AsyncSleep, HttpClient};
use anthropic::types::messages::{
    ContentBlock, EffortLevel, Message as SdkMessage, MessageCreateParams, MessageParam, Model,
    OutputConfig, ThinkingConfigAdaptive, ThinkingConfigParam, ThinkingDisplayMode, Tool,
    ToolInputSchema, ToolResultBlockParam, ToolUseBlock,
};
use anthropic::{CallError, Client};
use geeg_secrets::Secret;
use serde_json::Value;
use sha2::{Digest, Sha256};

use crate::types::{
    Delta, Effort, Message, ModelError, ModelGateway, ModelReply, ModelRequest, Part, Provider,
    Speaker, Stop, Usage,
};

/// The one address the key is sent to (hard rule 12).
pub const BASE_URL: &str = "https://api.anthropic.com";

/// Where the key comes from: the laptop's store, asked at each call.
pub type KeySource = Arc<dyn Fn() -> Option<Secret> + Send + Sync>;

type Build = Box<dyn Fn(String) -> Result<Client, ModelError> + Send + Sync>;

/// How often a running call looks at whether it was canceled.
const CANCEL_POLL: Duration = Duration::from_millis(200);

pub struct AnthropicGateway {
    key: KeySource,
    build: Build,
    runtime: tokio::runtime::Runtime,
    /// The client, and the SHA-256 of the key it was built with. A new key builds a new client.
    client: Mutex<Option<([u8; 32], Client)>>,
}

impl AnthropicGateway {
    /// A client that sends its requests over the network.
    pub fn new(key: KeySource) -> Result<AnthropicGateway, ModelError> {
        // The workspace's TLS uses ring, so that it builds with the C compiler alone (ADR 0003).
        // rustls marks ring's provider deprecated because it has no post-quantum key exchange.
        // The SDK's HTTP client takes the provider installed for the process; a second call finds
        // it installed, which is fine.
        #[allow(deprecated)]
        let provider = rustls::crypto::ring::default_provider();
        let _ = provider.install_default();
        AnthropicGateway::with_build(
            key,
            Box::new(|api_key| {
                base_builder(api_key)
                    .no_proxy()
                    .build()
                    .map_err(|error| ModelError::BadRequest {
                        reason: format!("the client could not be built: {error}"),
                    })
            }),
        )
    }

    /// A client whose requests go to `http` instead of the network: the SDK's own test double.
    pub fn with_transport(
        key: KeySource,
        http: impl HttpClient + Clone,
        sleep: impl AsyncSleep + Clone,
    ) -> Result<AnthropicGateway, ModelError> {
        AnthropicGateway::with_build(
            key,
            Box::new(move |api_key| {
                base_builder(api_key)
                    .http_client(http.clone())
                    .async_sleep(sleep.clone())
                    .build()
                    .map_err(|error| ModelError::BadRequest {
                        reason: format!("the client could not be built: {error}"),
                    })
            }),
        )
    }

    fn with_build(key: KeySource, build: Build) -> Result<AnthropicGateway, ModelError> {
        let runtime = tokio::runtime::Builder::new_multi_thread()
            .worker_threads(1)
            .thread_name("geeg-model")
            .enable_all()
            .build()
            .map_err(|error| ModelError::Network {
                reason: format!("no runtime for model calls: {}", error.kind()),
            })?;
        Ok(AnthropicGateway {
            key,
            build,
            runtime,
            client: Mutex::new(None),
        })
    }

    fn lock(&self) -> MutexGuard<'_, Option<([u8; 32], Client)>> {
        self.client
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
    }

    /// The client for the key stored now.
    fn client(&self) -> Result<Client, ModelError> {
        let secret = (self.key)().ok_or(ModelError::NoKey {
            provider: Provider::Anthropic,
        })?;
        let text = std::str::from_utf8(secret.expose())
            .map(str::trim)
            .map_err(|_| ModelError::Auth {
                reason: "the stored key is not text".to_string(),
            })?;
        if text.is_empty() {
            return Err(ModelError::NoKey {
                provider: Provider::Anthropic,
            });
        }
        let digest: [u8; 32] = Sha256::digest(text.as_bytes()).into();
        let mut slot = self.lock();
        if let Some((known, client)) = slot.as_ref()
            && *known == digest
        {
            return Ok(client.clone());
        }
        let client = (self.build)(text.to_string())?;
        *slot = Some((digest, client.clone()));
        Ok(client)
    }
}

fn base_builder(api_key: String) -> anthropic::ClientBuilder {
    Client::builder()
        .api_key(api_key)
        .base_url(BASE_URL)
        .max_retries(2)
        .timeout(Duration::from_secs(600))
}

impl ModelGateway for AnthropicGateway {
    fn call(
        &self,
        request: &ModelRequest,
        on_delta: &mut dyn FnMut(Delta),
        cancelled: &dyn Fn() -> bool,
    ) -> Result<ModelReply, ModelError> {
        if request.provider != Provider::Anthropic {
            return Err(ModelError::NoClient {
                provider: request.provider,
            });
        }
        let params = to_params(request)?;
        let client = self.client()?;
        self.runtime.block_on(async {
            let opening = async { client.messages().create_stream(params).accumulate().await };
            let mut stream = tokio::select! {
                opened = opening => opened.map_err(|error| from_call_error(&error, &request.model))?,
                () = until(cancelled) => return Err(ModelError::Cancelled),
            };
            loop {
                let next = tokio::select! {
                    next = stream.try_next() => next,
                    () = until(cancelled) => return Err(ModelError::Cancelled),
                };
                match next {
                    Ok(Some(event)) => {
                        if let Some(text) = event.text_delta() {
                            on_delta(Delta::Text(text.to_string()));
                        } else if let Some(thinking) = thinking_delta(&event) {
                            on_delta(Delta::Thinking(thinking));
                        }
                    }
                    Ok(None) => break,
                    Err(error) => return Err(from_stream_error(&error, &request.model)),
                }
            }
            let message = tokio::select! {
                message = stream.final_message() => message.map_err(|error| from_stream_error(&error, &request.model))?,
                () = until(cancelled) => return Err(ModelError::Cancelled),
            };
            from_message(&message)
        })
    }
}

/// Ends when the caller says the call is canceled.
async fn until(cancelled: &dyn Fn() -> bool) {
    while !cancelled() {
        tokio::time::sleep(CANCEL_POLL).await;
    }
}

/// The thinking text of a stream event, when it carries some. Read from the event's JSON, which
/// is how the API names it.
fn thinking_delta(event: &impl serde::Serialize) -> Option<String> {
    let value = serde_json::to_value(event).ok()?;
    let delta = value.get("delta")?;
    (delta.get("type")?.as_str()? == "thinking_delta")
        .then(|| delta.get("thinking")?.as_str().map(str::to_string))
        .flatten()
        .filter(|text| !text.is_empty())
}

/// The request in the SDK's types.
pub fn to_params(request: &ModelRequest) -> Result<MessageCreateParams, ModelError> {
    let messages = to_messages(&request.messages)?;
    let mut params = MessageCreateParams::new(
        Model::from(request.model.as_str()),
        messages,
        i64::from(request.max_tokens),
    )
    .thinking(ThinkingConfigParam::Adaptive(
        ThinkingConfigAdaptive::new().display(ThinkingDisplayMode::Summarized),
    ));
    if !request.system.is_empty() {
        params = params.system(request.system.clone());
    }
    if let Some(effort) = request.effort {
        params = params.output_config(OutputConfig::new().effort(effort_level(effort)));
    }
    for tool in &request.tools {
        let schema = ToolInputSchema::try_from(tool.input_schema.clone()).map_err(|error| {
            ModelError::BadRequest {
                reason: format!("the schema of tool {} is not usable: {error}", tool.name),
            }
        })?;
        params = params
            .add_tool(Tool::new(tool.name.clone(), schema).description(tool.description.clone()));
    }
    Ok(params)
}

fn effort_level(effort: Effort) -> EffortLevel {
    match effort {
        Effort::Low => EffortLevel::Low,
        Effort::Medium => EffortLevel::Medium,
        Effort::High => EffortLevel::High,
        Effort::Xhigh => EffortLevel::XHigh,
        Effort::Max => EffortLevel::Max,
    }
}

/// The conversation in the SDK's types. Assistant turns come from their stored record; tool
/// results are made from the tool calls they answer.
fn to_messages(messages: &[Message]) -> Result<Vec<MessageParam>, ModelError> {
    let mut out = Vec::with_capacity(messages.len());
    let mut calls: BTreeMap<String, ToolUseBlock> = BTreeMap::new();
    for message in messages {
        match message.speaker {
            Speaker::Assistant => {
                let raw = message.raw.clone().ok_or_else(|| ModelError::BadRequest {
                    reason: "an assistant turn has no record from Anthropic".to_string(),
                })?;
                let mut reply: SdkMessage =
                    serde_json::from_value(raw).map_err(|error| ModelError::Decode {
                        reason: format!("a stored assistant turn could not be read: {error}"),
                    })?;
                for call in reply.tool_uses() {
                    calls.insert(call.id.clone(), call.clone());
                }
                // The API refuses empty text in a request.
                reply.content.retain(|block| match block {
                    ContentBlock::Text(text) => !text.text.is_empty(),
                    _ => true,
                });
                out.push(MessageParam::from(reply));
            }
            Speaker::User => {
                let results: Vec<ToolResultBlockParam> = message
                    .parts
                    .iter()
                    .filter_map(|part| match part {
                        Part::ToolResult {
                            call_id,
                            content,
                            is_error,
                        } => Some((call_id, content, *is_error)),
                        _ => None,
                    })
                    .map(|(call_id, content, is_error)| {
                        let call = calls.get(call_id).ok_or_else(|| ModelError::BadRequest {
                            reason: format!("a tool result answers no call: {call_id}"),
                        })?;
                        Ok(if is_error {
                            call.error_result(content.clone())
                        } else {
                            call.result(content.clone())
                        })
                    })
                    .collect::<Result<_, ModelError>>()?;
                if results.is_empty() {
                    out.push(MessageParam::user(message.text()));
                } else {
                    out.push(MessageParam::user(results));
                }
            }
        }
    }
    Ok(out)
}

/// The SDK's message as a reply in the neutral types, with its record kept whole.
pub fn from_message(message: &SdkMessage) -> Result<ModelReply, ModelError> {
    let raw = serde_json::to_value(message).map_err(|error| ModelError::Decode {
        reason: error.to_string(),
    })?;
    from_raw(raw)
}

/// The same, from the message's JSON.
pub fn from_raw(raw: Value) -> Result<ModelReply, ModelError> {
    let text_of = |value: &Value, name: &str| {
        value
            .get(name)
            .and_then(Value::as_str)
            .unwrap_or_default()
            .to_string()
    };
    let mut parts = Vec::new();
    for block in raw
        .get("content")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
    {
        match block.get("type").and_then(Value::as_str) {
            Some("text") => parts.push(Part::Text {
                text: text_of(block, "text"),
            }),
            Some("tool_use") => parts.push(Part::ToolCall {
                id: text_of(block, "id"),
                name: text_of(block, "name"),
                input: block.get("input").cloned().unwrap_or(Value::Null),
            }),
            Some("thinking") => {
                let text = text_of(block, "thinking");
                if !text.is_empty() {
                    parts.push(Part::Thinking { text });
                }
            }
            // Other blocks (redacted thinking, server tools) stay in the record only.
            _ => {}
        }
    }
    let details = raw.get("stop_details");
    let detail = |name: &str| {
        details
            .and_then(|details| details.get(name))
            .and_then(Value::as_str)
            .map(str::to_string)
    };
    let stop = match raw.get("stop_reason").and_then(Value::as_str) {
        Some("end_turn" | "stop_sequence") => Stop::EndTurn,
        Some("tool_use") => Stop::ToolUse,
        Some("max_tokens") => Stop::MaxTokens,
        Some("refusal") => Stop::Refusal {
            category: detail("category"),
            explanation: detail("explanation"),
        },
        Some("model_context_window_exceeded") => Stop::ContextFull,
        Some(other) => Stop::Other {
            reason: other.to_string(),
        },
        None => Stop::Other {
            reason: "no stop reason".to_string(),
        },
    };
    let usage = raw.get("usage");
    let count = |name: &str| {
        usage
            .and_then(|usage| usage.get(name))
            .and_then(Value::as_u64)
            .unwrap_or(0)
    };
    let usage = Usage {
        input_tokens: count("input_tokens"),
        output_tokens: count("output_tokens"),
        cache_read_tokens: count("cache_read_input_tokens"),
        cache_write_tokens: count("cache_creation_input_tokens"),
    };
    let model = text_of(&raw, "model");
    Ok(ModelReply {
        message: Message {
            speaker: Speaker::Assistant,
            parts,
            raw: Some(raw),
        },
        stop,
        usage,
        model,
    })
}

/// The SDK's error as the neutral one. The provider's message is kept: it never holds the key.
fn from_call_error(error: &CallError, model: &str) -> ModelError {
    match error {
        CallError::Api(api) => {
            let reason = api
                .message()
                .map_or_else(|| api.status().to_string(), str::to_string);
            match api.kind() {
                ApiErrorKind::NotFound => ModelError::Unavailable {
                    model: model.to_string(),
                    reason,
                },
                ApiErrorKind::Authentication | ApiErrorKind::PermissionDenied => {
                    ModelError::Auth { reason }
                }
                ApiErrorKind::RateLimit => ModelError::RateLimited {
                    retry_after_s: api.retry_after().map(|wait| wait.as_secs()),
                },
                ApiErrorKind::Overloaded | ApiErrorKind::ServiceUnavailable => {
                    ModelError::Overloaded
                }
                ApiErrorKind::BadRequest if names_missing_model(&reason) => {
                    ModelError::Unavailable {
                        model: model.to_string(),
                        reason,
                    }
                }
                ApiErrorKind::BadRequest
                | ApiErrorKind::UnprocessableEntity
                | ApiErrorKind::PaymentRequired
                | ApiErrorKind::ContentTooLarge => ModelError::BadRequest { reason },
                _ => ModelError::Server {
                    status: api.status().as_u16(),
                    reason,
                },
            }
        }
        CallError::Timeout(_) => ModelError::Timeout,
        CallError::Connection(connection) => ModelError::Network {
            reason: connection.to_string(),
        },
        CallError::Decode(decode) => ModelError::Decode {
            reason: decode.to_string(),
        },
        other => ModelError::BadRequest {
            reason: other.to_string(),
        },
    }
}

/// A refusal of the request that is about the model's name.
fn names_missing_model(reason: &str) -> bool {
    let reason = reason.to_ascii_lowercase();
    reason.contains("model")
        && (reason.contains("not found")
            || reason.contains("does not exist")
            || reason.contains("not available")
            || reason.contains("not supported"))
}

fn from_stream_error(error: &anthropic::error::StreamError, model: &str) -> ModelError {
    use anthropic::error::StreamError;
    match error {
        // An error event inside the stream, such as an overloaded API partway through a reply.
        StreamError::Event(event) => {
            let reason = event
                .message()
                .map_or_else(|| event.to_string(), str::to_string);
            match event.kind() {
                ApiErrorKind::NotFound => ModelError::Unavailable {
                    model: model.to_string(),
                    reason,
                },
                ApiErrorKind::Overloaded | ApiErrorKind::ServiceUnavailable => {
                    ModelError::Overloaded
                }
                ApiErrorKind::RateLimit => ModelError::RateLimited {
                    retry_after_s: event.retry_after().map(|wait| wait.as_secs()),
                },
                _ if event.is_client_error() => ModelError::BadRequest { reason },
                _ => ModelError::Server {
                    status: 500,
                    reason,
                },
            }
        }
        StreamError::Timeout(_) => ModelError::Timeout,
        StreamError::Connection(connection) => ModelError::Network {
            reason: connection.to_string(),
        },
        StreamError::Decode(decode) => ModelError::Decode {
            reason: decode.to_string(),
        },
        other => ModelError::Network {
            reason: other.to_string(),
        },
    }
}
