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
            "[memory numbers]1, 2: Short, clean tasks suit me best.\n2, 3: I should read more between jobs.",
            "PLAN: eat early and sit in the courtyard.\nPLACES: cafeteria, courtyard, break room",
            "[memory numbers]1: I work well when the inbox is clear.",
            "PLAN: go out to the park after work.\nPLACES: amusement park, arcade, cafeteria",
            "[single word OK]OK",
            "[Say one short line]Good to see you. Busy day?",
            "[Say one short line]Busy, but good. Thanks for the help earlier.",
            "[Say one short line]Any time. Glad we work well together.",
            "[Say one short line]Same here. Let's grab lunch later.",
            "[the number, a colon]2: sounds good to me",
            "[the number, a colon]3: I could use a change",
            "[the number, a colon]1: keep it simple today",
            "[the number, a colon]4: why not",
            "[journal entry]Busy but good day. I want to read more tomorrow.",
            "[lobby board]Coffee machine is working again, thanks to whoever fixed it.",
            "[caption]A quiet win in the break room.",
            "[Count from one]one two three four five six seven eight nine ten eleven twelve",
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
    /// A key is needed and its variable (or file) does not have it.
    NoKey,
    /// The server is up but refused the key (or that no key was sent).
    BadKey,
    /// Not checked: a cloud model or a stand-in. Checking would cost a call.
    NotChecked,
}

/// One small check, zero tokens. For local servers, `GET /v1/models` with the same key a real
/// call sends: llama-server answers 401 to a missing or wrong key there (its `/health` does not
/// ask for one, so `/health` alone would show a server that refuses every call as healthy).
/// Cloud models are not called: only whether the key is there.
pub fn check(binding: &ModelBinding) -> Health {
    let token = match crate::model::token_from_env(binding) {
        Ok(t) => t,
        Err(_) => return Health::NoKey,
    };
    match binding.adapter {
        AdapterKind::OpenaiCompatible => {
            let agent = ureq::AgentBuilder::new()
                .timeout(Duration::from_secs(3))
                .build();
            let mut req = agent.get(&format!("{}/v1/models", base_of(binding)));
            if let Some(t) = &token {
                req = req.set("Authorization", &format!("Bearer {t}"));
            }
            match req.call() {
                Ok(_) => Health::Ok,
                Err(ureq::Error::Status(401 | 403, _)) => Health::BadKey,
                // Some servers have no /v1/models: fall back to /health.
                Err(ureq::Error::Status(..)) => {
                    if agent
                        .get(&format!("{}/health", base_of(binding)))
                        .call()
                        .is_ok()
                    {
                        Health::Ok
                    } else {
                        Health::Unreachable
                    }
                }
                Err(_) => Health::Unreachable,
            }
        }
        _ => Health::NotChecked,
    }
}

/// Whether the phone's model server is busy with someone else's request right now, from
/// llama-server's own `GET /slots` (zero tokens). GHQ asks only when it is not calling that phone
/// itself, so a busy slot is Geeg's. `None` when the server does not say (no `/slots`, another
/// kind of server, or no answer): then GHQ goes ahead.
pub fn phone_busy(binding: &ModelBinding) -> Option<bool> {
    if binding.adapter != AdapterKind::OpenaiCompatible {
        return None;
    }
    let token = crate::model::token_from_env(binding).ok().flatten();
    let agent = ureq::AgentBuilder::new()
        .timeout(Duration::from_secs(2))
        .build();
    let mut req = agent.get(&format!("{}/slots", base_of(binding)));
    if let Some(t) = &token {
        req = req.set("Authorization", &format!("Bearer {t}"));
    }
    let v: Value = req.call().ok()?.into_json().ok()?;
    slots_busy(&v)
}

/// Reads a `/slots` answer: newer servers say `is_processing`, older ones `state` (1 = busy).
pub fn slots_busy(v: &Value) -> Option<bool> {
    let slots = v.as_array()?;
    let mut known = false;
    let mut busy = false;
    for s in slots {
        if let Some(b) = s.get("is_processing").and_then(Value::as_bool) {
            known = true;
            busy |= b;
        } else if let Some(n) = s.get("state").and_then(Value::as_i64) {
            known = true;
            busy |= n != 0;
        }
    }
    known.then_some(busy)
}

fn base_of(binding: &ModelBinding) -> String {
    binding
        .endpoint
        .trim_end_matches('/')
        .trim_end_matches("/v1")
        .to_owned()
}

/// One real, tiny model call (`ghq check --call`): asks for the word OK in at most 8 tokens.
/// Returns the reply's first words and the time it took, or why it failed (never the key).
pub fn probe(binding: &ModelBinding) -> Result<(String, u128), String> {
    let token = crate::model::token_from_env(binding).map_err(|e| e.to_string())?;
    let agent = ureq::AgentBuilder::new()
        .timeout(Duration::from_secs(u64::from(
            binding.timeout_seconds.max(5),
        )))
        .build();
    let mut req = agent.post(&format!("{}/v1/chat/completions", base_of(binding)));
    if let Some(t) = &token {
        req = req.set("Authorization", &format!("Bearer {t}"));
    }
    let started = std::time::Instant::now();
    let body = serde_json::json!({
        "model": binding.model,
        "messages": [{"role": "user", "content": "Reply with the single word OK."}],
        "max_tokens": 8,
        "temperature": 0,
    });
    match req.send_json(body) {
        Ok(r) => {
            let v: serde_json::Value = r.into_json().map_err(|e| e.to_string())?;
            let text = v
                .pointer("/choices/0/message/content")
                .and_then(serde_json::Value::as_str)
                .unwrap_or("")
                .trim()
                .chars()
                .take(40)
                .collect::<String>();
            Ok((text, started.elapsed().as_millis()))
        }
        Err(ureq::Error::Status(code, _)) => Err(format!("the server answered {code}")),
        Err(e) => Err(format!("no answer: {e}")),
    }
}
