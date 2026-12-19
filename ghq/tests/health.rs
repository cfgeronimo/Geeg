//! The health check sends the same key a real call sends, so a server that refuses every call
//! cannot look healthy; and a token can be read from a JSON file without being copied anywhere.

use ghq::net::{self, Health};
use ghq::spec::{AdapterKind, AuthFile, ModelBinding, ToolCallStyle};

/// A tiny stand-in for llama-server started with an API key: `/health` is open, everything
/// else wants `Bearer good`.
fn fake_server() -> String {
    let server = tiny_http::Server::http("127.0.0.1:0").unwrap();
    let addr = format!("http://{}", server.server_addr().to_ip().unwrap());
    std::thread::spawn(move || {
        for req in server.incoming_requests() {
            let authed = req
                .headers()
                .iter()
                .any(|h| h.field.equiv("Authorization") && h.value.as_str() == "Bearer good");
            let (code, body) = match (req.url(), authed) {
                ("/health", _) => (200, r#"{"status":"ok"}"#),
                (_, false) => (401, r#"{"error":"Invalid API Key"}"#),
                ("/v1/models", true) => (200, r#"{"data":[]}"#),
                (_, true) => (200, r#"{"choices":[{"message":{"content":"OK"}}]}"#),
            };
            let _ = req.respond(tiny_http::Response::from_string(body).with_status_code(code));
        }
    });
    addr
}

fn binding(endpoint: &str) -> ModelBinding {
    ModelBinding {
        adapter: AdapterKind::OpenaiCompatible,
        model: "m".into(),
        endpoint: endpoint.into(),
        context_tokens: 2048,
        max_output_tokens: 64,
        temperature_milli: 200,
        tool_calls: ToolCallStyle::Text,
        thinking: false,
        auth_env: None,
        auth_file: None,
        timeout_seconds: 10,
    }
}

#[test]
fn a_refused_key_shows_as_bad_not_ok() {
    let addr = fake_server();
    let dir = std::env::temp_dir().join(format!("ghq-health-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    let file = dir.join("tokens.json");
    std::fs::write(&file, r#"{"phones": {"P1": "good", "P2": "wrong"}}"#).unwrap();

    // No key sent: /health would say ok, but calls are refused.
    let none = binding(&addr);
    assert_eq!(net::check(&none), Health::BadKey);
    assert!(net::probe(&none).unwrap_err().contains("401"));

    let with = |pointer: &str| ModelBinding {
        auth_file: Some(AuthFile {
            path: file.to_string_lossy().into_owned(),
            pointer: pointer.into(),
        }),
        ..binding(&addr)
    };
    assert_eq!(net::check(&with("/phones/P1")), Health::Ok);
    let (text, _) = net::probe(&with("/phones/P1")).unwrap();
    assert_eq!(text, "OK");
    assert_eq!(net::check(&with("/phones/P2")), Health::BadKey);
    // A pointer to nothing is a missing key, and the error never holds a token.
    assert_eq!(net::check(&with("/phones/P9")), Health::NoKey);
    let err = net::probe(&with("/phones/P9")).unwrap_err();
    assert!(err.contains("/phones/P9") && !err.contains("good"));
    let _ = std::fs::remove_dir_all(&dir);
}
