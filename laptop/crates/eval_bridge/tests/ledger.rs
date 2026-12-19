//! The tester's ledger (`docs/TEST_PLAN.md`, Gate 6, "Ledger"): reserve, settle, refusal at the
//! cap, and no call after a refusal; and the bridge's conversation with the sidecar.

use std::io::Cursor;

use std::time::Duration;

use geeg_eval_bridge::{CAP_MICROS, Heard, Ledger, LedgerEvent, serve, serve_heard};
use serde_json::{Value, json};

#[test]
fn a_reservation_is_replaced_by_what_the_call_cost() {
    let mut ledger = Ledger::new(CAP_MICROS);
    assert!(ledger.reserve(1, 300_000).unwrap().is_ok());
    assert_eq!(ledger.committed(), 300_000);
    assert_eq!(ledger.settle(1, 120_000).unwrap(), 120_000);
    assert_eq!(ledger.committed(), 120_000);
    assert_eq!(ledger.spent(), 120_000);
}

#[test]
fn a_reservation_past_the_cap_is_refused_and_so_is_every_one_after_it() {
    let mut ledger = Ledger::new(CAP_MICROS);
    assert!(ledger.reserve(1, 600_000).unwrap().is_ok());
    let refused = ledger.reserve(2, 500_000).unwrap().unwrap_err();
    assert_eq!(refused.committed, 600_000);
    assert_eq!(refused.cap, CAP_MICROS);
    assert!(ledger.was_refused());
    // Even a call that would fit is refused now: the run stops at the first refusal.
    ledger.settle(1, 100_000).unwrap();
    assert!(ledger.reserve(3, 1).unwrap().is_err());
    assert!(matches!(
        ledger.events().last(),
        Some(LedgerEvent::Refused { request: 3, .. })
    ));
}

#[test]
fn a_call_that_cost_more_than_its_reservation_is_an_estimator_fault() {
    let mut ledger = Ledger::new(CAP_MICROS);
    ledger.reserve(7, 1_000).unwrap().unwrap();
    ledger.settle(7, 1_500).unwrap();
    assert!(ledger.events().iter().any(|event| matches!(
        event,
        LedgerEvent::EstimatorFault {
            request: 7,
            reserved: 1_000,
            actual: 1_500
        }
    )));
    assert!(
        ledger.settle(7, 1).is_err(),
        "a reservation is settled once"
    );
    assert!(ledger.reserve(8, 1).unwrap().is_ok());
    assert!(
        ledger.reserve(8, 1).is_err(),
        "a request number is used once"
    );
}

fn conversation(lines: &[Value]) -> (Vec<Value>, Vec<Value>, geeg_eval_bridge::Outcome, Ledger) {
    let input: String = lines.iter().map(|line| format!("{line}\n")).collect();
    let mut answers = Vec::new();
    let mut journal = Vec::new();
    let mut ledger = Ledger::new(CAP_MICROS);
    let outcome = serve(Cursor::new(input), &mut answers, &mut ledger, &mut journal).unwrap();
    let parse = |bytes: &[u8]| -> Vec<Value> {
        String::from_utf8_lossy(bytes)
            .lines()
            .map(|line| serde_json::from_str(line).unwrap())
            .collect()
    };
    (parse(&answers), parse(&journal), outcome, ledger)
}

#[test]
fn the_bridge_answers_reservations_and_settlements_and_journals_every_event() {
    let (answers, journal, outcome, _) = conversation(&[
        json!({ "op": "reserve", "request": 1, "micros": 400_000, "model": "claude-haiku-5-5", "what": "judge" }),
        json!({ "op": "settle", "request": 1, "micros": 10_000 }),
        json!({ "op": "reserve", "request": 2, "micros": 995_000 }),
        json!({ "op": "reserve", "request": 3, "micros": 1 }),
        json!({ "op": "done", "summary": { "scenarios": 20 } }),
        json!({ "op": "reserve", "request": 4, "micros": 1 }),
    ]);
    assert_eq!(
        answers[0],
        json!({ "op": "reserved", "request": 1, "ok": true })
    );
    assert_eq!(
        answers[1],
        json!({ "op": "settled", "request": 1, "spent": 10_000 })
    );
    assert_eq!(answers[2]["ok"], false);
    assert_eq!(answers[2]["reason"], "budget_exceeded");
    assert_eq!(answers[3]["ok"], false, "no call after a refusal");
    assert_eq!(answers.len(), 4, "nothing is read after done");
    assert_eq!(outcome.summary, Some(json!({ "scenarios": 20 })));
    assert_eq!(outcome.spent, 10_000);
    assert!(outcome.refused);
    let kinds: Vec<&str> = journal
        .iter()
        .map(|event| event["kind"].as_str().unwrap())
        .collect();
    assert_eq!(kinds, ["reserved", "settled", "refused", "refused"]);
}

#[test]
fn the_bridge_answers_a_bad_line_and_goes_on() {
    let input = "not json\n{\"op\":\"settle\",\"request\":9,\"micros\":1}\n{\"op\":\"nothing\"}\n";
    let mut answers = Vec::new();
    let mut ledger = Ledger::new(CAP_MICROS);
    let outcome = serve(Cursor::new(input), &mut answers, &mut ledger, Vec::new()).unwrap();
    let answers: Vec<Value> = String::from_utf8_lossy(&answers)
        .lines()
        .map(|line| serde_json::from_str(line).unwrap())
        .collect();
    assert!(answers.iter().all(|answer| answer["op"] == "error"));
    assert_eq!(answers.len(), 3);
    assert_eq!(outcome.summary, None, "the output ended without done");
}

#[test]
fn the_tester_does_not_run_without_its_flag() {
    // The flag is not set in the test environment.
    if !geeg_eval_bridge::enabled() {
        let refused = geeg_eval_bridge::run(geeg_eval_bridge::RunRequest {
            kind: "deterministic".into(),
            scenarios: "missing.jsonl".into(),
            out: std::env::temp_dir().join("geeg-eval-never"),
            tester_dir: "tester".into(),
            simhost: "missing".into(),
            seeds: None,
            python: vec!["py".into()],
            key: None,
            time_limit: std::time::Duration::from_secs(1),
            idle_limit: std::time::Duration::from_secs(1),
        });
        assert!(matches!(
            refused,
            Err(geeg_eval_bridge::RunError::NotEnabled)
        ));
    }
}

#[test]
fn a_request_number_is_used_once_even_after_it_was_settled() {
    let mut ledger = Ledger::new(CAP_MICROS);
    ledger.reserve(1, 10).unwrap().unwrap();
    ledger.settle(1, 5).unwrap();
    assert!(
        ledger.reserve(1, 10).is_err(),
        "a settled number is not used again"
    );
}

#[test]
fn a_progress_line_gets_no_answer_and_shows_the_sidecar_is_alive() {
    let input = "{\"op\":\"progress\",\"scenario\":\"s1\",\"seed\":1,\"done\":1,\"of\":20}\n{\"op\":\"done\",\"summary\":{}}\n";
    let mut answers = Vec::new();
    let mut ledger = Ledger::new(CAP_MICROS);
    let heard = Heard::new();
    std::thread::sleep(Duration::from_millis(60));
    assert!(heard.silent_for() >= Duration::from_millis(60));
    let outcome = serve_heard(
        Cursor::new(input),
        &mut answers,
        &mut ledger,
        Vec::new(),
        &heard,
    )
    .unwrap();
    assert!(answers.is_empty(), "progress is not answered");
    assert!(
        heard.silent_for() < Duration::from_millis(60),
        "the bridge heard the sidecar"
    );
    assert_eq!(outcome.summary, Some(json!({})));
}

/// A sidecar's output that arrives in parts, each after a wait.
struct Slow {
    parts: Vec<(Duration, Vec<u8>)>,
}

impl std::io::Read for Slow {
    fn read(&mut self, buf: &mut [u8]) -> std::io::Result<usize> {
        if self.parts.is_empty() {
            return Ok(0);
        }
        let (wait, mut bytes) = self.parts.remove(0);
        std::thread::sleep(wait);
        let n = bytes.len().min(buf.len());
        buf[..n].copy_from_slice(&bytes[..n]);
        if n < bytes.len() {
            self.parts.insert(0, (Duration::ZERO, bytes.split_off(n)));
        }
        Ok(n)
    }
}

fn heard_after(first: &str, second: &str) -> Duration {
    let slow = Slow {
        parts: vec![
            (Duration::ZERO, format!("{first}\n").into_bytes()),
            (
                Duration::from_millis(80),
                format!("{second}\n").into_bytes(),
            ),
        ],
    };
    let heard = Heard::new();
    let mut ledger = Ledger::new(CAP_MICROS);
    serve_heard(
        std::io::BufReader::new(slow),
        Vec::new(),
        &mut ledger,
        Vec::new(),
        &heard,
    )
    .unwrap();
    heard.silent_for()
}

#[test]
fn a_progress_line_that_repeats_the_last_one_is_not_a_sign_of_life() {
    // A sidecar whose work hung can still repeat its last progress line: the bridge must end it.
    let step = r#"{"op":"progress","done":1,"of":20}"#;
    assert!(
        heard_after(step, step) >= Duration::from_millis(70),
        "a repeat does not count"
    );
    let next = r#"{"op":"progress","done":2,"of":20}"#;
    assert!(
        heard_after(step, next) < Duration::from_millis(40),
        "a step forward counts"
    );
}
#[test]
fn a_line_longer_than_the_limit_ends_the_run() {
    let long = format!(
        "{{\"op\":\"progress\",\"pad\":\"{}\"}}\n",
        "x".repeat(geeg_eval_bridge::MAX_LINE)
    );
    let mut ledger = Ledger::new(CAP_MICROS);
    let ended = serve(Cursor::new(long), Vec::new(), &mut ledger, Vec::new());
    assert!(ended.is_err());
}
