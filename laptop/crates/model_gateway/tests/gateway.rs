//! The model interface: the fake model, prices, and the Anthropic client driven through the
//! SDK's own test double, so the real SDK code runs and nothing leaves the laptop.

use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};

use anthropic::transport::TokioSleep;
use anthropic::transport::mock::{InstantSleep, MockHttpClient};
use geeg_model_gateway::{
    AnthropicGateway, Delta, Effort, FakeModel, Message, ModelError, ModelGateway, ModelRequest,
    Part, PriceTable, Provider, Role, Scripted, Speaker, Stop, ToolSpec, Usage, default_role,
    format_micros,
};
use geeg_secrets::Secret;
use serde_json::{Value, json};

/// A key-shaped value made in the test, never a real one.
fn fake_key() -> String {
    ["sk-ant-", "api03-", "fAkEkEy0123456789abcdefghijkl"].concat()
}

fn request(model: &str) -> ModelRequest {
    ModelRequest {
        provider: Provider::Anthropic,
        model: model.to_string(),
        effort: Some(Effort::Medium),
        max_tokens: 1_000,
        system: "You are a careful agent.".to_string(),
        messages: vec![Message::user_text("Say hello.")],
        tools: vec![ToolSpec {
            name: "fs_read".to_string(),
            description: "Reads a file in the workspace.".to_string(),
            input_schema: json!({
                "type": "object",
                "properties": { "path": { "type": "string" } },
                "required": ["path"],
            }),
        }],
    }
}

fn collect(
    gateway: &dyn ModelGateway,
    request: &ModelRequest,
) -> (
    Result<geeg_model_gateway::ModelReply, ModelError>,
    Vec<Delta>,
) {
    let mut deltas = Vec::new();
    let reply = gateway.call(request, &mut |delta| deltas.push(delta), &|| false);
    (reply, deltas)
}

fn gateway_with(mock: &MockHttpClient, key: Option<String>) -> AnthropicGateway {
    let source = Arc::new(move || key.clone().map(|key| Secret::new(key.into_bytes())));
    AnthropicGateway::with_transport(source, mock.clone(), InstantSleep::new()).expect("a client")
}

fn message_start(model: &str) -> Value {
    json!({
        "type": "message_start",
        "message": {
            "id": "msg_test_1", "type": "message", "role": "assistant", "model": model,
            "content": [], "stop_reason": null, "stop_sequence": null, "stop_details": null,
            "container": null, "diagnostics": null,
            "usage": {
                "input_tokens": 120, "output_tokens": 1,
                "cache_creation_input_tokens": 0, "cache_read_input_tokens": 30
            }
        }
    })
}

/// A streamed reply: a thinking block with its signature, then text.
fn text_reply_events(model: &str) -> Vec<(&'static str, Value)> {
    vec![
        ("message_start", message_start(model)),
        (
            "content_block_start",
            json!({"type": "content_block_start", "index": 0, "content_block": {"type": "thinking", "thinking": "", "signature": ""}}),
        ),
        (
            "content_block_delta",
            json!({"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "The owner wants a greeting."}}),
        ),
        (
            "content_block_delta",
            json!({"type": "content_block_delta", "index": 0, "delta": {"type": "signature_delta", "signature": "c2lnbmF0dXJlLW9uZQ=="}}),
        ),
        (
            "content_block_stop",
            json!({"type": "content_block_stop", "index": 0}),
        ),
        (
            "content_block_start",
            json!({"type": "content_block_start", "index": 1, "content_block": {"type": "text", "text": ""}}),
        ),
        (
            "content_block_delta",
            json!({"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "Hello "}}),
        ),
        (
            "content_block_delta",
            json!({"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "there."}}),
        ),
        (
            "content_block_stop",
            json!({"type": "content_block_stop", "index": 1}),
        ),
        (
            "message_delta",
            json!({"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": null}, "usage": {"output_tokens": 42}}),
        ),
        ("message_stop", json!({"type": "message_stop"})),
    ]
}

/// A streamed reply that asks for one tool call.
fn tool_reply_events(model: &str) -> Vec<(&'static str, Value)> {
    vec![
        ("message_start", message_start(model)),
        (
            "content_block_start",
            json!({"type": "content_block_start", "index": 0, "content_block": {"type": "thinking", "thinking": "", "signature": ""}}),
        ),
        (
            "content_block_delta",
            json!({"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "I should read the notes."}}),
        ),
        (
            "content_block_delta",
            json!({"type": "content_block_delta", "index": 0, "delta": {"type": "signature_delta", "signature": "c2lnbmF0dXJlLXR3bw=="}}),
        ),
        (
            "content_block_stop",
            json!({"type": "content_block_stop", "index": 0}),
        ),
        (
            "content_block_start",
            json!({"type": "content_block_start", "index": 1, "content_block": {"type": "tool_use", "id": "toolu_01", "name": "fs_read", "input": {}}}),
        ),
        (
            "content_block_delta",
            json!({"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": "{\"path\": "}}),
        ),
        (
            "content_block_delta",
            json!({"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": "\"notes.txt\"}"}}),
        ),
        (
            "content_block_stop",
            json!({"type": "content_block_stop", "index": 1}),
        ),
        (
            "message_delta",
            json!({"type": "message_delta", "delta": {"stop_reason": "tool_use", "stop_sequence": null}, "usage": {"output_tokens": 17}}),
        ),
        ("message_stop", json!({"type": "message_stop"})),
    ]
}

// ---- The fake model ----

#[test]
fn the_fake_model_answers_in_order_and_records_each_request() {
    let fake = FakeModel::new();
    fake.push(Scripted::text("first")).push(Scripted::tools(&[(
        "c1",
        "fs_read",
        json!({"path": "a"}),
    )]));
    let (one, deltas) = collect(&fake, &request("claude-sonnet-5-5"));
    let one = one.expect("a reply");
    assert_eq!(one.message.text(), "first");
    assert_eq!(one.stop, Stop::EndTurn);
    assert_eq!(deltas, vec![Delta::Text("first".to_string())]);
    let (two, _) = collect(&fake, &request("claude-haiku-5-5"));
    let two = two.expect("a reply");
    assert_eq!(two.stop, Stop::ToolUse);
    assert_eq!(two.message.tool_calls()[0].name, "fs_read");
    assert_eq!(
        fake.models_called(),
        vec!["claude-sonnet-5-5", "claude-haiku-5-5"]
    );
    let (three, _) = collect(&fake, &request("claude-sonnet-5-5"));
    assert!(
        matches!(three, Err(ModelError::BadRequest { .. })),
        "nothing scripted is an error, not a guess"
    );
}

#[test]
fn a_model_the_fake_does_not_have_fails_as_unavailable() {
    let fake = FakeModel::new();
    fake.make_unavailable("claude-sonnet-5-5")
        .push(Scripted::text("never"));
    let (reply, _) = collect(&fake, &request("claude-sonnet-5-5"));
    match reply {
        Err(ModelError::Unavailable { model, .. }) => assert_eq!(model, "claude-sonnet-5-5"),
        other => panic!("expected unavailable, got {other:?}"),
    }
    assert_eq!(fake.queued(), 1, "the scripted answer was not used up");
    let error = ModelError::Unavailable {
        model: "m".into(),
        reason: "r".into(),
    };
    assert!(!error.retryable(), "a missing model is not tried again");
    assert!(error.to_string().contains("Nothing else was tried"));
}

#[test]
fn a_canceled_call_to_the_fake_ends_as_canceled() {
    let fake = FakeModel::new();
    fake.push(Scripted::text("late"));
    let reply = fake.call(&request("claude-sonnet-5-5"), &mut |_| {}, &|| true);
    assert_eq!(reply, Err(ModelError::Cancelled));
}

// ---- Prices ----

#[test]
fn a_cost_is_in_micro_dollars_and_rounded_up() {
    let table = PriceTable::anthropic_2026_12_18();
    assert_eq!(table.read_on, "2026-12-18");
    let sonnet = table.price("claude-sonnet-5-5").expect("listed");
    // One million input tokens at $2, one million output at $10.
    let usage = Usage {
        input_tokens: 1_000_000,
        output_tokens: 1_000_000,
        ..Usage::default()
    };
    assert_eq!(sonnet.cost_micros(&usage), 12_000_000);
    // One input token of Haiku is a tenth of a micro-dollar: it costs one.
    let haiku = table.price("claude-haiku-5-5").expect("listed");
    assert_eq!(
        haiku.cost_micros(&Usage {
            input_tokens: 1,
            ..Usage::default()
        }),
        1
    );
    // Cache reads and writes have their own prices.
    let cached = Usage {
        cache_read_tokens: 1_000_000,
        cache_write_tokens: 1_000_000,
        ..Usage::default()
    };
    assert_eq!(sonnet.cost_micros(&cached), 100_000 + 2_500_000);
    let opus = table.price("claude-opus-5-5").expect("listed");
    assert_eq!(
        opus.cost_micros(&Usage {
            output_tokens: 1_000,
            ..Usage::default()
        }),
        20_000
    );
    assert_eq!(format_micros(1_234_567), "$1.234567");
    assert_eq!(format_micros(5), "$0.000005");
}

#[test]
fn haiku_costs_more_for_a_prompt_over_one_hundred_thousand_tokens() {
    let table = PriceTable::anthropic_2026_12_18();
    let haiku = table.price("claude-haiku-5-5").expect("listed");
    let short = Usage {
        input_tokens: 100_000,
        output_tokens: 1_000_000,
        ..Usage::default()
    };
    let long = Usage {
        input_tokens: 100_001,
        output_tokens: 1_000_000,
        ..Usage::default()
    };
    assert_eq!(haiku.cost_micros(&short), 10_000 + 500_000);
    assert_eq!(haiku.cost_micros(&long), 50_001 + 2_500_000);
    // Cached tokens count towards the prompt's length.
    let cached = Usage {
        input_tokens: 1,
        cache_read_tokens: 100_000,
        ..Usage::default()
    };
    assert_eq!(haiku.cost_micros(&cached), 1 + 5_000);
}

#[test]
fn the_worst_case_of_a_call_counts_its_whole_reply() {
    let table = PriceTable::anthropic_2026_12_18();
    let sonnet = table.price("claude-sonnet-5-5").expect("listed");
    let mut big = request("claude-sonnet-5-5");
    big.max_tokens = 16_000;
    let worst = sonnet.worst_case_micros(&big);
    assert!(
        worst >= 160_000,
        "16,000 output tokens at $10 per million are 0.16 USD, got {worst}"
    );
    assert!(worst < 170_000);
}

#[test]
fn the_defaults_of_the_roles_follow_adr_0009() {
    assert_eq!(default_role(Role::Planner).model, "claude-opus-5-5");
    assert_eq!(default_role(Role::Agent).model, "claude-sonnet-5-5");
    assert_eq!(default_role(Role::Subagent).effort, Some(Effort::Medium));
    assert_eq!(default_role(Role::Compactor).model, "claude-haiku-5-5");
    for role in Role::ALL {
        assert_eq!(default_role(role).provider, Provider::Anthropic);
    }
    assert_eq!(Provider::Anthropic.host(), "api.anthropic.com");
    assert_eq!(Provider::OpenAi.host(), "api.openai.com");
    assert_eq!(Provider::DeepSeek.host(), "api.deepseek.com");
}

// ---- The Anthropic client ----

#[test]
fn a_streamed_reply_arrives_in_pieces_and_whole() {
    let mock = MockHttpClient::new();
    mock.push_events(text_reply_events("claude-sonnet-5-5"));
    let gateway = gateway_with(&mock, Some(fake_key()));
    let (reply, deltas) = collect(&gateway, &request("claude-sonnet-5-5"));
    let reply = reply.expect("a reply");
    assert_eq!(reply.message.text(), "Hello there.");
    assert_eq!(reply.stop, Stop::EndTurn);
    assert_eq!(reply.model, "claude-sonnet-5-5");
    assert_eq!(reply.usage.input_tokens, 120);
    assert_eq!(reply.usage.output_tokens, 42);
    assert_eq!(reply.usage.cache_read_tokens, 30);
    assert!(deltas.contains(&Delta::Text("Hello ".to_string())));
    assert!(deltas.contains(&Delta::Thinking("The owner wants a greeting.".to_string())));
    assert!(reply.message.parts.contains(&Part::Thinking {
        text: "The owner wants a greeting.".to_string()
    }));
    // The provider's record is kept whole, signature and all.
    let raw = reply.message.raw.expect("the record");
    assert_eq!(raw["content"][0]["signature"], "c2lnbmF0dXJlLW9uZQ==");
}

#[test]
fn the_request_goes_to_anthropic_alone_with_adaptive_thinking_and_the_roles_effort() {
    let mock = MockHttpClient::new();
    mock.push_events(text_reply_events("claude-sonnet-5-5"));
    let gateway = gateway_with(&mock, Some(fake_key()));
    collect(&gateway, &request("claude-sonnet-5-5"))
        .0
        .expect("a reply");
    let sent = mock.requests();
    assert_eq!(sent.len(), 1);
    let only = &sent[0];
    assert_eq!(only.uri.scheme_str(), Some("https"));
    assert_eq!(only.uri.host(), Some("api.anthropic.com"));
    assert_eq!(only.uri.path(), "/v1/messages");
    let names: Vec<String> = only.headers.keys().map(|name| name.to_string()).collect();
    let carried = ["x-api-key", "authorization"].iter().any(|name| {
        only.header(*name)
            .is_some_and(|value| value.contains(&fake_key()))
    });
    assert!(
        carried,
        "the key goes in its own header; the headers sent: {names:?}"
    );
    let body = only.json();
    assert_eq!(body["model"], "claude-sonnet-5-5");
    assert_eq!(body["max_tokens"], 1_000);
    assert_eq!(body["stream"], true);
    assert_eq!(body["thinking"]["type"], "adaptive");
    assert_eq!(body["thinking"]["display"], "summarized");
    assert_eq!(body["output_config"]["effort"], "medium");
    assert_eq!(body["system"], "You are a careful agent.");
    assert_eq!(body["tools"][0]["name"], "fs_read");
    assert_eq!(body["tools"][0]["input_schema"]["required"][0], "path");
    // No automatic fallback to another model is asked for (hard rule 17).
    assert!(body.get("fallbacks").is_none());
    assert!(
        only.header("anthropic-beta")
            .is_none_or(|beta| !beta.contains("fallback"))
    );
}

#[test]
fn a_tool_round_sends_the_assistant_turn_back_unchanged_with_the_result() {
    let mock = MockHttpClient::new();
    mock.push_events(tool_reply_events("claude-sonnet-5-5"));
    mock.push_events(text_reply_events("claude-sonnet-5-5"));
    let gateway = gateway_with(&mock, Some(fake_key()));
    let first = request("claude-sonnet-5-5");
    let reply = collect(&gateway, &first).0.expect("a reply");
    assert_eq!(reply.stop, Stop::ToolUse);
    let calls = reply.message.tool_calls();
    assert_eq!(calls.len(), 1);
    assert_eq!(calls[0].id, "toolu_01");
    assert_eq!(calls[0].input, json!({"path": "notes.txt"}));

    let mut second = first.clone();
    second.messages.push(reply.message.clone());
    second
        .messages
        .push(Message::tool_results(vec![Part::ToolResult {
            call_id: "toolu_01".to_string(),
            content: "The notes say hello.".to_string(),
            is_error: false,
        }]));
    collect(&gateway, &second).0.expect("a reply");
    let body = mock.last_request().json();
    let messages = body["messages"].as_array().expect("messages");
    assert_eq!(messages.len(), 3);
    assert_eq!(messages[1]["role"], "assistant");
    let assistant = messages[1]["content"].as_array().expect("content");
    assert_eq!(assistant[0]["type"], "thinking");
    assert_eq!(assistant[0]["signature"], "c2lnbmF0dXJlLXR3bw==");
    assert_eq!(assistant[0]["thinking"], "I should read the notes.");
    assert_eq!(assistant[1]["type"], "tool_use");
    assert_eq!(assistant[1]["id"], "toolu_01");
    assert_eq!(messages[2]["role"], "user");
    let result = &messages[2]["content"][0];
    assert_eq!(result["type"], "tool_result");
    assert_eq!(result["tool_use_id"], "toolu_01");
    assert!(
        serde_json::to_string(&result["content"])
            .unwrap()
            .contains("The notes say hello.")
    );
}

#[test]
fn a_model_the_api_does_not_have_fails_the_call_and_nothing_else_is_tried() {
    let mock = MockHttpClient::new();
    mock.push_json(
        404,
        r#"{"type":"error","error":{"type":"not_found_error","message":"model: claude-sonnet-9-9"}}"#,
    );
    let gateway = gateway_with(&mock, Some(fake_key()));
    let (reply, _) = collect(&gateway, &request("claude-sonnet-9-9"));
    match reply {
        Err(ModelError::Unavailable { model, reason }) => {
            assert_eq!(model, "claude-sonnet-9-9");
            assert!(
                reason.contains("claude-sonnet-9-9"),
                "the provider's reason is kept: {reason}"
            );
        }
        other => panic!("expected unavailable, got {other:?}"),
    }
    let sent = mock.requests();
    assert_eq!(sent.len(), 1, "no retry and no second model");
    assert_eq!(sent[0].json()["model"], "claude-sonnet-9-9");
}

#[test]
fn an_overloaded_api_is_retried_by_the_sdk_and_then_reported() {
    let mock = MockHttpClient::new();
    let overloaded =
        r#"{"type":"error","error":{"type":"overloaded_error","message":"Overloaded"}}"#;
    mock.push_json(529, overloaded)
        .push_json(529, overloaded)
        .push_json(529, overloaded);
    let gateway = gateway_with(&mock, Some(fake_key()));
    let (reply, _) = collect(&gateway, &request("claude-sonnet-5-5"));
    assert_eq!(reply, Err(ModelError::Overloaded));
    assert!(ModelError::Overloaded.retryable());
    assert_eq!(mock.requests().len(), 3, "the first try and two retries");
}

#[test]
fn without_a_key_nothing_is_sent() {
    let mock = MockHttpClient::new();
    let gateway = gateway_with(&mock, None);
    let (reply, _) = collect(&gateway, &request("claude-sonnet-5-5"));
    assert_eq!(
        reply,
        Err(ModelError::NoKey {
            provider: Provider::Anthropic
        })
    );
    assert!(mock.requests().is_empty());
    let blank = MockHttpClient::new();
    let gateway = gateway_with(&blank, Some("   ".to_string()));
    assert_eq!(
        collect(&gateway, &request("claude-sonnet-5-5")).0,
        Err(ModelError::NoKey {
            provider: Provider::Anthropic
        })
    );
}

#[test]
fn a_request_for_another_provider_is_not_sent_by_the_anthropic_client() {
    let mock = MockHttpClient::new();
    let gateway = gateway_with(&mock, Some(fake_key()));
    let mut other = request("gpt-x");
    other.provider = Provider::OpenAi;
    assert_eq!(
        collect(&gateway, &other).0,
        Err(ModelError::NoClient {
            provider: Provider::OpenAi
        })
    );
    assert!(mock.requests().is_empty());
}

#[test]
fn a_refusal_ends_the_call_with_its_category() {
    let mock = MockHttpClient::new();
    let mut events = text_reply_events("claude-sonnet-5-5");
    let last = events.len() - 2;
    events[last] = (
        "message_delta",
        json!({"type": "message_delta", "delta": {"stop_reason": "refusal", "stop_sequence": null, "stop_details": {"type": "refusal", "category": "cyber", "explanation": "Declined."}}, "usage": {"output_tokens": 3}}),
    );
    mock.push_events(events);
    let gateway = gateway_with(&mock, Some(fake_key()));
    let reply = collect(&gateway, &request("claude-sonnet-5-5"))
        .0
        .expect("a reply");
    match reply.stop {
        Stop::Refusal { category, .. } => assert_eq!(category.as_deref(), Some("cyber")),
        other => panic!("expected a refusal, got {other:?}"),
    }
}

#[test]
fn the_key_appears_in_no_error_and_no_debug_text() {
    let key = fake_key();
    let mock = MockHttpClient::new();
    mock.push_json(
        401,
        r#"{"type":"error","error":{"type":"authentication_error","message":"invalid x-api-key"}}"#,
    );
    let gateway = gateway_with(&mock, Some(key.clone()));
    let (reply, _) = collect(&gateway, &request("claude-sonnet-5-5"));
    let error = reply.expect_err("refused");
    assert!(matches!(error, ModelError::Auth { .. }));
    assert!(!error.to_string().contains(&key));
    assert!(!format!("{error:?}").contains(&key));
}

#[test]
fn a_canceled_stream_stops_the_call() {
    let mock = MockHttpClient::new();
    mock.push_stall();
    let key = fake_key();
    let source = Arc::new(move || Some(Secret::new(key.clone().into_bytes())));
    // A real timer: the stalled response waits until the call is canceled.
    let gateway = AnthropicGateway::with_transport(source, mock.clone(), TokioSleep::default())
        .expect("a client");
    let cancel = Arc::new(AtomicBool::new(false));
    let flag = cancel.clone();
    let stopper = std::thread::spawn(move || {
        std::thread::sleep(std::time::Duration::from_millis(300));
        flag.store(true, Ordering::SeqCst);
    });
    let started = std::time::Instant::now();
    let reply = gateway.call(&request("claude-sonnet-5-5"), &mut |_| {}, &|| {
        cancel.load(Ordering::SeqCst)
    });
    stopper.join().unwrap();
    assert_eq!(reply, Err(ModelError::Cancelled));
    assert!(started.elapsed() < std::time::Duration::from_secs(10));
}

#[test]
fn messages_serialize_as_the_checkpoint_keeps_them() {
    let message = Message {
        speaker: Speaker::Assistant,
        parts: vec![
            Part::Text { text: "a".into() },
            Part::ToolCall {
                id: "c".into(),
                name: "fs_read".into(),
                input: json!({"path": "x"}),
            },
        ],
        raw: Some(json!({"content": []})),
    };
    let text = serde_json::to_string(&message).unwrap();
    let back: Message = serde_json::from_str(&text).unwrap();
    assert_eq!(back, message);
}
