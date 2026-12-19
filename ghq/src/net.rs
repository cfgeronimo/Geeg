//! The real wires: HTTP to the models, and the phone health check (`GHQ.md`, section 13).

use std::time::Duration;

use serde_json::Value;

use crate::hq::ModelFactory;
use crate::model::{Anthropic, ModelError, ModelPort, OpenAiCompatible, Scripted, Transport};
use crate::spec::{AdapterKind, ModelBinding, ToolCallStyle};

/// Sends JSON over HTTP(S). Never logs headers, so a key never reaches a log.
pub struct HttpTransport {
    agent: ureq::Agent,
}

impl HttpTransport {
    pub fn new(timeout_seconds: u32) -> HttpTransport {
        HttpTransport {
            agent: ureq::AgentBuilder::new()
                .timeout_connect(Duration::from_secs(5))
                .timeout(Duration::from_secs(u64::from(timeout_seconds.max(5))))
                .build(),
        }
    }
}

impl Transport for HttpTransport {
    fn post_json(
        &mut self,
        url: &str,
        headers: &[(String, String)],
        body: &Value,
    ) -> Result<Value, ModelError> {
        let mut req = self.agent.post(url);
        for (k, v) in headers {
            req = req.set(k, v);
        }
        match req.send_json(body.clone()) {
            Ok(resp) => resp
                .into_json::<Value>()
                .map_err(|e| ModelError::BadReply(e.to_string())),
            Err(ureq::Error::Status(code, resp)) => {
                // Both API shapes carry the reason in the body; pass it on as the answer so the
                // adapter reads it, or fall back to the status line.
                match resp.into_json::<Value>() {
                    Ok(v) if v.get("error").is_some() => Ok(v),
                    _ => Err(ModelError::Refused(format!("HTTP {code}"))),
                }
            }
            Err(ureq::Error::Transport(t)) => Err(ModelError::Unreachable(t.to_string())),
        }
    }
}

/// Builds each agent's model from its binding.
pub struct HttpModels;

impl ModelFactory for HttpModels {
    fn build(&self, agent: &str, binding: &ModelBinding) -> Box<dyn ModelPort> {
        let transport = HttpTransport::new(binding.timeout_seconds);
        match binding.adapter {
            AdapterKind::OpenaiCompatible => {
                Box::new(OpenAiCompatible::new(binding.clone(), transport))
            }
            AdapterKind::Gateway => Box::new(OpenAiCompatible::gateway(binding.clone(), transport)),
            AdapterKind::Anthropic => Box::new(Anthropic::new(binding.clone(), transport)),
            AdapterKind::Scripted => Box::new(demo_script(agent, binding)),
        }
    }
}

/// A scripted stand-in that does a small real job in its office, so the building can be watched
/// working without any model. Used by `ghq --demo` and by manifests with `"adapter": "scripted"`.
pub fn demo_script(agent: &str, binding: &ModelBinding) -> Scripted {
    let mut s = Scripted::new(binding.context_tokens.max(2048), ToolCallStyle::Native)
        .labelled(&format!("demo:{agent}"))
        .slow(1800)
        .chatting(&[
            "PLAN: a workout, then some reading before bed.\nPLACES: gym, library, room",
            "Short, clean tasks suit me best.\nI should read more between jobs.",
            "PLAN: eat early and sit in the courtyard.\nPLACES: cafeteria, courtyard, break room",
            "I work well when the inbox is clear.",
            "PLAN: go out to the park after work.\nPLACES: amusement park, arcade, cafeteria",
        ]);
    for n in 0..200 {
        s = s
            .call("todo.set", serde_json::json!({"items": ["read the inbox", "write notes", "hand back"]}))
            .call("fs.list", serde_json::json!({"path": "inbox"}))
            .call(
                "fs.write",
                serde_json::json!({"path": format!("work/notes-{n}.md"), "content": format!("notes from {agent}, task {n}\n")}),
            )
            .call("artifact.save", serde_json::json!({"path": format!("work/notes-{n}.md")}))
            .call("done", serde_json::json!({"summary": format!("{agent} wrote notes-{n}.md")}));
    }
    s
}

/// Whether an agent's model server answers.
#[derive(Clone, Copy, Debug, PartialEq, Eq, serde::Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Health {
    Ok,
    Unreachable,
    /// A key is needed and its variable is not set.
    NoKey,
    /// Not checked: a cloud model or a stand-in. Checking would cost a call.
    NotChecked,
}

/// One small check. For local servers, `GET /health` (llama-server) and then `/v1/models`. Cloud
/// models are not called: only whether the key's variable is set.
pub fn check(binding: &ModelBinding) -> Health {
    if let Some(var) = &binding.auth_env
        && std::env::var(var)
            .map(|v| v.trim().is_empty())
            .unwrap_or(true)
    {
        return Health::NoKey;
    }
    match binding.adapter {
        AdapterKind::OpenaiCompatible => {
            let agent = ureq::AgentBuilder::new()
                .timeout(Duration::from_secs(3))
                .build();
            let base = binding
                .endpoint
                .trim_end_matches('/')
                .trim_end_matches("/v1");
            for path in ["/health", "/v1/models"] {
                if agent.get(&format!("{base}{path}")).call().is_ok() {
                    return Health::Ok;
                }
            }
            Health::Unreachable
        }
        _ => Health::NotChecked,
    }
}
