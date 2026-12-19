//! The bridge's side of the conversation with the sidecar (ADR 0012): JSON Lines, the sidecar's
//! messages on its standard output, the bridge's answers on its standard input.
//!
//! | The sidecar sends | The bridge answers |
//! |---|---|
//! | `{"op":"reserve","request":N,"micros":M,"model":..,"what":..}` | `{"op":"reserved","request":N,"ok":true}`, or `ok: false` with `reason: "budget_exceeded"`, `spent` and `cap` |
//! | `{"op":"settle","request":N,"micros":ACTUAL}` | `{"op":"settled","request":N,"spent":S}` |
//! | `{"op":"progress",...}` | nothing; it shows the sidecar is alive |
//! | `{"op":"done","summary":{...}}` | nothing; the run is over |
//!
//! Anything else is answered with `{"op":"error","message":..}`. Every ledger event is written to
//! the run's budget journal as it happens.

use std::io::{BufRead, Read, Write};
use std::sync::Arc;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::Instant;

use serde_json::{Value, json};

use crate::ledger::{Ledger, LedgerError};

/// How a run ended, as far as the bridge saw it.
#[derive(Clone, Debug, PartialEq)]
pub struct Outcome {
    /// The sidecar's summary, when it ended by saying so.
    pub summary: Option<Value>,
    pub spent: u64,
    pub refused: bool,
    pub estimator_faults: usize,
}

/// When the sidecar was last heard from, in milliseconds since the run started. The watchdog
/// ends a sidecar that stays silent too long.
#[derive(Clone, Debug)]
pub struct Heard {
    started: Instant,
    last_ms: Arc<AtomicU64>,
}

impl Heard {
    pub fn new() -> Heard {
        Heard {
            started: Instant::now(),
            last_ms: Arc::new(AtomicU64::new(0)),
        }
    }

    fn now(&self) {
        let ms = u64::try_from(self.started.elapsed().as_millis()).unwrap_or(u64::MAX);
        self.last_ms.store(ms, Ordering::SeqCst);
    }

    /// How long ago the sidecar last said anything.
    pub fn silent_for(&self) -> std::time::Duration {
        let last = std::time::Duration::from_millis(self.last_ms.load(Ordering::SeqCst));
        self.started.elapsed().saturating_sub(last)
    }
}

impl Default for Heard {
    fn default() -> Heard {
        Heard::new()
    }
}

/// The longest line the sidecar may send. A longer one ends the run.
pub const MAX_LINE: usize = 1024 * 1024;

/// Serves the sidecar until it says it is done or its output ends.
pub fn serve(
    sidecar_out: impl BufRead,
    sidecar_in: impl Write,
    ledger: &mut Ledger,
    journal: impl Write,
) -> std::io::Result<Outcome> {
    serve_heard(sidecar_out, sidecar_in, ledger, journal, &Heard::new())
}

/// As [`serve`], noting in `heard` each time the sidecar shows it is working: any line but a
/// `progress` line that repeats the last one, which is what a sidecar whose work has hung still
/// sends.
pub fn serve_heard(
    mut sidecar_out: impl BufRead,
    mut sidecar_in: impl Write,
    ledger: &mut Ledger,
    mut journal: impl Write,
    heard: &Heard,
) -> std::io::Result<Outcome> {
    let mut summary = None;
    let mut last_done: Option<Value> = None;
    let mut bytes = Vec::new();
    loop {
        bytes.clear();
        let read = (&mut sidecar_out)
            .take(MAX_LINE as u64 + 1)
            .read_until(b'\n', &mut bytes)?;
        if read == 0 {
            break;
        }
        if bytes.len() > MAX_LINE {
            return Err(std::io::Error::new(
                std::io::ErrorKind::InvalidData,
                "the tester sent a line longer than 1 MiB",
            ));
        }
        let line = String::from_utf8_lossy(&bytes);
        if line.trim().is_empty() {
            continue;
        }
        let parsed = serde_json::from_str::<Value>(line.trim_end());
        let repeat = matches!(&parsed, Ok(message)
            if message.get("op").and_then(Value::as_str) == Some("progress")
                && message.get("done").cloned() == last_done);
        if !repeat {
            heard.now();
        }
        let before = ledger.events().len();
        let answer = match parsed {
            Err(_) => Some(json!({ "op": "error", "message": "a line that is not JSON" })),
            Ok(message) => match message.get("op").and_then(Value::as_str) {
                Some("reserve") => Some(reserve(ledger, &message)),
                Some("settle") => Some(settle(ledger, &message)),
                Some("progress") => {
                    last_done = message.get("done").cloned();
                    None
                }
                Some("done") => {
                    summary = Some(message.get("summary").cloned().unwrap_or(Value::Null));
                    None
                }
                _ => Some(json!({ "op": "error", "message": "an unknown op" })),
            },
        };
        for event in &ledger.events()[before..] {
            writeln!(
                journal,
                "{}",
                serde_json::to_string(event).unwrap_or_default()
            )?;
        }
        journal.flush()?;
        if let Some(answer) = answer {
            writeln!(sidecar_in, "{answer}")?;
            sidecar_in.flush()?;
        }
        if summary.is_some() {
            break;
        }
    }
    let estimator_faults = ledger
        .events()
        .iter()
        .filter(|event| matches!(event, crate::ledger::LedgerEvent::EstimatorFault { .. }))
        .count();
    Ok(Outcome {
        summary,
        spent: ledger.spent(),
        refused: ledger.was_refused(),
        estimator_faults,
    })
}

fn number(message: &Value, name: &str) -> Option<u64> {
    message.get(name).and_then(Value::as_u64)
}

fn reserve(ledger: &mut Ledger, message: &Value) -> Value {
    let (Some(request), Some(micros)) = (number(message, "request"), number(message, "micros"))
    else {
        return json!({ "op": "error", "message": "a reservation names its request and micros" });
    };
    match ledger.reserve(request, micros) {
        Ok(Ok(())) => json!({ "op": "reserved", "request": request, "ok": true }),
        Ok(Err(refusal)) => json!({
            "op": "reserved", "request": request, "ok": false, "reason": "budget_exceeded",
            "spent": refusal.committed, "cap": refusal.cap,
        }),
        Err(LedgerError::DuplicateRequest(_)) => {
            json!({ "op": "error", "request": request, "message": "that request number was used before" })
        }
        Err(LedgerError::UnknownRequest(_)) => {
            json!({ "op": "error", "request": request, "message": "unknown request" })
        }
    }
}

fn settle(ledger: &mut Ledger, message: &Value) -> Value {
    let (Some(request), Some(micros)) = (number(message, "request"), number(message, "micros"))
    else {
        return json!({ "op": "error", "message": "a settlement names its request and micros" });
    };
    match ledger.settle(request, micros) {
        Ok(spent) => json!({ "op": "settled", "request": request, "spent": spent }),
        Err(_) => {
            json!({ "op": "error", "request": request, "message": "no reservation is open under that request" })
        }
    }
}
