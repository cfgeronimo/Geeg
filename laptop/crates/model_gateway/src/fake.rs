//! A model for tests and the simulator. It gives the replies it was given, in order, or asks a
//! function for them, and records every request.

use std::collections::{BTreeSet, VecDeque};
use std::sync::{Arc, Mutex, MutexGuard};

use serde_json::Value;

use crate::types::{
    Delta, Message, ModelError, ModelGateway, ModelReply, ModelRequest, Part, Speaker, Stop, Usage,
};

/// One answer the fake model gives.
#[derive(Clone, Debug, PartialEq)]
pub enum Scripted {
    Reply {
        parts: Vec<Part>,
        stop: Stop,
        usage: Usage,
    },
    Fail(ModelError),
}

impl Scripted {
    /// A reply with text only, and the model done.
    pub fn text(text: &str) -> Scripted {
        Scripted::Reply {
            parts: vec![Part::Text {
                text: text.to_string(),
            }],
            stop: Stop::EndTurn,
            usage: Usage {
                input_tokens: 100,
                output_tokens: 20,
                ..Usage::default()
            },
        }
    }

    /// A reply that asks for tool calls, as `(id, name, input)`.
    pub fn tools(calls: &[(&str, &str, Value)]) -> Scripted {
        Scripted::Reply {
            parts: calls
                .iter()
                .map(|(id, name, input)| Part::ToolCall {
                    id: (*id).to_string(),
                    name: (*name).to_string(),
                    input: input.clone(),
                })
                .collect(),
            stop: Stop::ToolUse,
            usage: Usage {
                input_tokens: 100,
                output_tokens: 30,
                ..Usage::default()
            },
        }
    }

    /// The same, with the tokens the provider would count.
    pub fn with_usage(self, usage: Usage) -> Scripted {
        match self {
            Scripted::Reply { parts, stop, .. } => Scripted::Reply { parts, stop, usage },
            other => other,
        }
    }
}

type Responder = Box<dyn Fn(&ModelRequest) -> Option<Scripted> + Send>;

#[derive(Default)]
struct State {
    script: VecDeque<Scripted>,
    responder: Option<Responder>,
    calls: Vec<ModelRequest>,
    unavailable: BTreeSet<String>,
}

/// The fake. Clones share the script and the record.
#[derive(Clone, Default)]
pub struct FakeModel {
    state: Arc<Mutex<State>>,
}

impl FakeModel {
    pub fn new() -> FakeModel {
        FakeModel::default()
    }

    fn lock(&self) -> MutexGuard<'_, State> {
        self.state
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
    }

    /// Queues one answer.
    pub fn push(&self, answer: Scripted) -> &FakeModel {
        self.lock().script.push_back(answer);
        self
    }

    /// Answers from a function first: when it says nothing, the queue answers, and when that is
    /// empty the call fails as one with no answer scripted.
    pub fn respond_with(
        &self,
        responder: impl Fn(&ModelRequest) -> Option<Scripted> + Send + 'static,
    ) -> &FakeModel {
        self.lock().responder = Some(Box::new(responder));
        self
    }

    /// From now on, a call to this model fails as the provider fails for a model it does not have.
    pub fn make_unavailable(&self, model: &str) -> &FakeModel {
        self.lock().unavailable.insert(model.to_string());
        self
    }

    /// Every request so far, in order.
    pub fn calls(&self) -> Vec<ModelRequest> {
        self.lock().calls.clone()
    }

    /// The model of every request so far, in order.
    pub fn models_called(&self) -> Vec<String> {
        self.lock()
            .calls
            .iter()
            .map(|call| call.model.clone())
            .collect()
    }

    /// How many answers wait in the queue.
    pub fn queued(&self) -> usize {
        self.lock().script.len()
    }
}

impl ModelGateway for FakeModel {
    fn call(
        &self,
        request: &ModelRequest,
        on_delta: &mut dyn FnMut(Delta),
        cancelled: &dyn Fn() -> bool,
    ) -> Result<ModelReply, ModelError> {
        let answer = {
            let mut state = self.lock();
            state.calls.push(request.clone());
            if state.unavailable.contains(&request.model) {
                return Err(ModelError::Unavailable {
                    model: request.model.clone(),
                    reason: "not_found_error: model not found".to_string(),
                });
            }
            let answered = state
                .responder
                .as_ref()
                .and_then(|respond| respond(request));
            match answered.or_else(|| state.script.pop_front()) {
                Some(answer) => answer,
                None => {
                    return Err(ModelError::BadRequest {
                        reason: "the fake model has no answer for this call".to_string(),
                    });
                }
            }
        };
        if cancelled() {
            return Err(ModelError::Cancelled);
        }
        match answer {
            Scripted::Fail(error) => Err(error),
            Scripted::Reply { parts, stop, usage } => {
                for part in &parts {
                    match part {
                        Part::Text { text } => {
                            for word in text.split_inclusive(' ') {
                                on_delta(Delta::Text(word.to_string()));
                            }
                        }
                        Part::Thinking { text } => on_delta(Delta::Thinking(text.clone())),
                        _ => {}
                    }
                }
                Ok(ModelReply {
                    message: Message {
                        speaker: Speaker::Assistant,
                        parts,
                        raw: None,
                    },
                    stop,
                    usage,
                    model: request.model.clone(),
                })
            }
        }
    }
}
