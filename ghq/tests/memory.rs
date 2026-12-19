//! Tests for memory: importance, recall, and when an agent reflects.

use ghq::memory::*;
use ghq::profile::{Entry, Record};

fn entry(at_ms: u64, kind: &str, text: &str) -> Entry {
    Entry {
        about: None,
        times: 1,
        at_ms,
        kind: kind.into(),
        text: text.into(),
    }
}

#[test]
fn important_and_recent_memories_come_back_first() {
    let hour = 3_600_000;
    let history = vec![
        entry(0, "meal", "bought a meal"),
        entry(hour, "task_failed", "the parser task failed"),
        entry(2 * hour, "meal", "had the free staff meal"),
        entry(3 * hour, "paid", "earned 9.8 coins"),
        entry(10 * hour, "meal", "bought a meal"),
    ];
    let got = recall(&history, 10 * hour, 12 * hour, "", 2);
    let kinds: Vec<&str> = got.iter().map(|e| e.kind.as_str()).collect();
    assert_eq!(
        kinds,
        vec!["task_failed", "meal"],
        "a failure outweighs pay; the newest meal is fresh"
    );
    assert!(got[0].at_ms < got[1].at_ms, "oldest first, as a story");
    // Relevance: the query's words pull a memory up.
    let got = recall(&history, 10 * hour, 12 * hour, "coins earned", 1);
    assert_eq!(got[0].kind, "paid");
    let line = as_lines(&got, 10);
    assert!(
        line.starts_with("- earned") && line.len() < 20,
        "lines are cut short: {line}"
    );
}

#[test]
fn importance_piles_up_until_the_agent_reflects() {
    let mut r = Record::default();
    for _ in 0..4 {
        r.note(1, "task_failed", "failed".into());
    }
    assert_eq!(r.importance_since_reflection, 28);
    r.note(2, "reflection", "I should ask for help sooner.".into());
    assert_eq!(r.importance_since_reflection, 0);
    assert_eq!(
        r.latest("reflection").unwrap().text,
        "I should ask for help sooner."
    );
    assert_eq!(importance("meal"), 1);
    assert_eq!(importance("something new"), 2);
}

#[test]
fn replies_are_read_strictly() {
    assert_eq!(
        parse_plan_line("PLAN: gym then books\nPLACES: gym"),
        Some("gym then books".into())
    );
    assert_eq!(
        parse_insights("ok\n\n"),
        Vec::<String>::new(),
        "too short to keep"
    );
}
