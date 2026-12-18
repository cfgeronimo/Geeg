//! Redaction, and the event file every event passes through it to reach
//! (`docs/ARCHITECTURE.md`, section 16).

use std::fs;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU32, Ordering};

use geeg_telemetry::{EventFile, REDACTED, Redactor};
use serde_json::{Value, json};

// Key-shaped strings that are no keys, put together here so that no file holds one whole.
fn anthropic() -> String {
    format!(
        "sk-{}-{}",
        "ant", "api03-FAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKE0000"
    )
}
fn openai() -> String {
    format!("sk-{}-{}", "proj", "FAKEfake1234FAKEfake1234FAKEfake1234")
}
fn deepseek() -> String {
    format!("sk-{}", "0123456789abcdef0123456789abcdef")
}
fn groq() -> String {
    format!("gsk{}{}", "_", "FAKEfake1234FAKEfake1234FAKEfake1234FAKE")
}
fn google() -> String {
    format!("AI{}{}", "za", "FAKEfake1234FAKEfake1234FAKEfake123")
}
fn github() -> String {
    format!("gh{}{}", "p_", "FAKEfake1234FAKEfake1234FAKEfake1234")
}

fn temp_dir() -> PathBuf {
    static NEXT: AtomicU32 = AtomicU32::new(0);
    let dir = std::env::temp_dir().join(format!(
        "geeg-telemetry-{}-{}",
        std::process::id(),
        NEXT.fetch_add(1, Ordering::SeqCst)
    ));
    // A folder left by an earlier run that had the same process id must not be reused.
    let _ = fs::remove_dir_all(&dir);
    fs::create_dir_all(&dir).unwrap();
    dir
}

#[test]
fn a_key_shaped_string_is_replaced_and_the_words_around_it_stay() {
    let redactor = Redactor::new();
    for key in [
        anthropic(),
        openai(),
        deepseek(),
        groq(),
        google(),
        github(),
    ] {
        let text = format!("use {key} for the call");
        assert_eq!(
            redactor.redact(&text),
            format!("use {REDACTED} for the call"),
            "{}",
            &key[..6]
        );
    }
}

#[test]
fn a_key_at_the_start_the_end_and_inside_punctuation_is_replaced() {
    let redactor = Redactor::new();
    let key = anthropic();
    assert_eq!(redactor.redact(&key), REDACTED);
    assert_eq!(
        redactor.redact(&format!("key=\"{key}\"")),
        format!("key=\"{REDACTED}\"")
    );
    assert_eq!(
        redactor.redact(&format!("({key}),{key}")),
        format!("({REDACTED}),{REDACTED}")
    );
}

#[test]
fn ordinary_words_are_left_alone() {
    let redactor = Redactor::new();
    for text in [
        "task-envelope-with-a-very-long-descriptive-name-here",
        "risk-register-of-the-whole-project-phase-two",
        "sk-short",
        "5f0c7a52-9f1e-4d53-8a35-0c2c1c9b7a11",
        "The lease ran out.",
        "",
    ] {
        assert_eq!(redactor.redact(text), text);
        assert!(redactor.is_clean(text));
    }
}

#[test]
fn a_bearer_token_and_a_key_header_are_replaced() {
    let redactor = Redactor::new();
    assert_eq!(
        redactor.redact("Authorization: Bearer abcDEF123456ghiJKL7890"),
        format!("Authorization: {REDACTED}")
    );
    assert_eq!(
        redactor.redact("x-api-key: abcDEF123456ghiJKL7890"),
        format!("x-api-key: {REDACTED}")
    );
    assert_eq!(
        redactor.redact("sent with bearer abcDEF123456ghiJKL7890 today"),
        format!("sent with {REDACTED} today")
    );
}

#[test]
fn a_secret_the_redactor_was_told_about_is_replaced_wherever_it_appears() {
    let redactor = Redactor::new().with_secret("correct horse battery staple");
    assert_eq!(
        redactor
            .redact("the phrase correct horse battery staple, twice: correct horse battery staple"),
        format!("the phrase {REDACTED}, twice: {REDACTED}")
    );
    assert!(!redactor.is_clean("xcorrect horse battery staplex"));
}

#[test]
fn a_very_short_secret_is_not_registered() {
    let redactor = Redactor::new().with_secret("abc");
    assert_eq!(
        redactor.redact("the alphabet starts with abc"),
        "the alphabet starts with abc",
        "a three-letter secret would blank half of every text"
    );
}

#[test]
fn redacting_twice_changes_nothing_more() {
    let redactor = Redactor::new();
    let once = redactor.redact(&format!("a {} b {} c", anthropic(), deepseek()));
    assert_eq!(redactor.redact(&once), once);
    assert!(redactor.is_clean(&once));
}

#[test]
fn every_text_inside_a_json_value_is_redacted() {
    let redactor = Redactor::new();
    let mut value = json!({
        "goal": format!("call with {}", anthropic()),
        "nested": { "list": [1, true, null, deepseek(), { "deep": github() }] },
        "count": 3,
    });
    redactor.redact_json(&mut value);
    let text = value.to_string();
    assert!(redactor.is_clean(&text), "{text}");
    assert_eq!(value["goal"], format!("call with {REDACTED}"));
    assert_eq!(value["nested"]["list"][3], REDACTED);
    assert_eq!(value["nested"]["list"][4]["deep"], REDACTED);
    assert_eq!(value["count"], 3);
}

#[test]
fn a_key_used_as_a_json_field_name_is_redacted_too() {
    let redactor = Redactor::new();
    let mut value = Value::Object([(anthropic(), json!(1))].into_iter().collect());
    redactor.redact_json(&mut value);
    assert!(redactor.is_clean(&value.to_string()));
}

#[test]
fn the_event_file_holds_one_json_line_for_each_event() {
    let path = temp_dir().join("logs").join("events.jsonl");
    let mut file = EventFile::open(&path, Redactor::new()).unwrap();
    file.write(
        1_800_000_000_000,
        "task.state_changed",
        json!({ "task.id": "t1", "to": "queued" }),
    )
    .unwrap();
    file.write(
        1_800_000_000_500,
        "task.offered",
        json!({ "task.id": "t1", "attempt": 1 }),
    )
    .unwrap();
    let text = fs::read_to_string(&path).unwrap();
    let lines: Vec<Value> = text
        .lines()
        .map(|line| serde_json::from_str(line).unwrap())
        .collect();
    assert_eq!(lines.len(), 2);
    assert_eq!(
        lines[0],
        json!({ "ts": 1_800_000_000_000i64, "name": "task.state_changed", "task.id": "t1", "to": "queued" })
    );
    assert_eq!(lines[1]["name"], "task.offered");
    assert!(text.ends_with('\n'));
}

#[test]
fn the_event_file_is_appended_to_when_it_is_opened_again() {
    let path = temp_dir().join("events.jsonl");
    EventFile::open(&path, Redactor::new())
        .unwrap()
        .write(1, "first", json!({}))
        .unwrap();
    EventFile::open(&path, Redactor::new())
        .unwrap()
        .write(2, "second", json!({}))
        .unwrap();
    assert_eq!(fs::read_to_string(&path).unwrap().lines().count(), 2);
}

#[test]
fn a_fake_key_in_an_event_never_reaches_the_event_file() {
    let path = temp_dir().join("events.jsonl");
    let mut file = EventFile::open(
        &path,
        Redactor::new().with_secret("correct horse battery staple"),
    )
    .unwrap();
    file.write(
        1,
        "task.created",
        json!({ "goal": format!("use {}", anthropic()), "note": ["correct horse battery staple"] }),
    )
    .unwrap();
    file.write(2, &format!("name-with-{}", deepseek()), json!({ "x": 1 }))
        .unwrap();
    let raw = fs::read(&path).unwrap();
    let text = String::from_utf8_lossy(&raw);
    for secret in [
        anthropic(),
        deepseek(),
        "correct horse battery staple".to_string(),
    ] {
        assert!(!text.contains(&secret), "the file holds a secret");
    }
    assert!(!text.contains("FAKEFAKE"));
    assert_eq!(text.matches(REDACTED).count(), 3);
}

#[test]
fn fields_named_ts_or_name_cannot_replace_the_events_own() {
    let path = temp_dir().join("events.jsonl");
    let mut file = EventFile::open(&path, Redactor::new()).unwrap();
    file.write(7, "real", json!({ "ts": 99, "name": "forged", "other": 1 }))
        .unwrap();
    let line: Value = serde_json::from_str(fs::read_to_string(&path).unwrap().trim()).unwrap();
    assert_eq!(
        (line["ts"].as_i64(), line["name"].as_str()),
        (Some(7), Some("real"))
    );
    assert_eq!(line["other"], 1);
}
