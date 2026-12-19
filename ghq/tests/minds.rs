//! Tests for the agents' minds after GHQ 1.0: the record's trim, "who I am now", an older
//! memory, cards, reflection with evidence, talks, and the tool-call shape trial.

use ghq::memory::*;
use ghq::model::{ModelError, Scripted};
use ghq::profile::{Entry, Record, trim};
use ghq::spec::ToolCallStyle;
use ghq::talk::{Line, TalkRules, Talks, score};
use serde_json::json;

fn e(at: u64, kind: &str, text: &str, about: Option<&str>) -> Entry {
    Entry {
        at_ms: at,
        kind: kind.into(),
        text: text.into(),
        about: about.map(str::to_owned),
        times: 1,
    }
}

const H: u64 = 3_600_000;

#[test]
fn a_full_record_folds_repeats_and_drops_what_matters_least_never_a_reflection() {
    let mut h = vec![
        e(0, "reflection", "an old insight", None),
        e(H, "meal", "ate lunch", None),
        e(2 * H, "meal", "ate lunch", None),
        e(3 * H, "task_failed", "the parser broke", None),
        e(4 * H, "paid", "paid 5", None),
        e(5 * H, "meal", "ate lunch", None),
        e(6 * H, "task_done", "fixed the parser", None),
    ];
    trim(&mut h, 4);
    assert_eq!(h.len(), 4);
    assert!(h.iter().any(|x| x.kind == "reflection"), "reflections stay");
    let lunch = h.iter().find(|x| x.text == "ate lunch");
    // Three lunches were one line with a count, then the least important went first.
    assert!(lunch.is_none_or(|l| l.times == 3));
    assert!(h.iter().any(|x| x.text == "the parser broke"));
    assert!(h.iter().any(|x| x.text == "fixed the parser"));
    assert!(
        h.windows(2).all(|w| w[0].at_ms <= w[1].at_ms),
        "still in time order"
    );
    // Through the record: it never grows past its size.
    let mut r = Record::default();
    for i in 0..400 {
        r.note(i * 1000, "meal", format!("meal {i}"));
    }
    r.note(400_000, "reflection", "keep me".into());
    assert!(r.history.len() <= 300);
    assert!(r.history.iter().any(|x| x.text == "keep me"));
}

#[test]
fn who_i_am_now_older_memories_and_cards() {
    let h = vec![
        e(0, "task_done", "wrote the first report", None),
        e(H, "reflection", "I like short jobs.", None),
        e(
            2 * H,
            "together",
            "spent an hour with study in the Library",
            Some("study"),
        ),
        e(3 * H, "reflection", "I work best in the morning.", None),
        e(4 * H, "plan", "a workout, then reading.", None),
        e(
            5 * H,
            "talk",
            "talked with study in the Library",
            Some("study"),
        ),
        e(6 * H, "gift", "gave lab a birthday present", Some("lab")),
    ];
    let me = who_i_am(&h);
    assert!(me.contains("I work best in the morning.") && me.contains("I like short jobs."));
    assert!(me.contains("a workout, then reading."));
    assert_eq!(who_i_am(&[]), "");
    // An older line not already shown, the same pick for the same seed.
    let shown: Vec<&Entry> = h[4..].iter().collect();
    let old = older_memory(&h, 7 * H, 3 * H, &shown, 1).unwrap();
    assert!(old.at_ms < 4 * H);
    assert_eq!(older_memory(&h, 7 * H, 3 * H, &shown, 1), Some(old));
    assert!(older_memory(&h, 7 * H, 100 * H, &shown, 1).is_none());
    // The card about study holds only what was about study, newest first.
    let c = card(&h, "study", "Study", "friend", Some("See you later!"));
    assert!(c.starts_with("Study is a friend."));
    assert!(c.contains("talked with study") && c.contains("spent an hour with study"));
    assert!(!c.contains("lab"));
    assert!(c.contains("See you later!"));
    assert!(card(&h, "dock", "Dock", "neutral", None).contains("know a little"));
}

#[test]
fn numbered_memories_and_insights_that_cite_them() {
    let h = [e(0, "task_done", "one", None), e(1, "meal", "two", None)];
    let refs: Vec<&Entry> = h.iter().collect();
    assert_eq!(as_numbered(&refs, 40), "1. one\n2. two");
    let (kept, dropped) = parse_evidenced("1 and 2: I keep going.\n3: Not real.\nPLAN: go", 2);
    assert_eq!(kept, vec!["I keep going."]);
    assert_eq!(dropped, 1);
}

#[test]
fn talks_are_capped_scored_and_rated() {
    let rules = TalkRules::default();
    let mut t = Talks::default();
    assert!(t.may_talk(5, "a", "b", &rules));
    assert!(!t.may_talk(5, "a", "a", &rules));
    t.start(5, "a", "b");
    assert!(!t.may_talk(5, "a", "c", &rules), "already talking");
    let line = |s: &str, x: &str| Line {
        speaker: s.into(),
        model: "m".into(),
        text: x.into(),
    };
    let lines = vec![
        line("a", "Good to see you, thanks for the help."),
        line("b", "Glad to. That was fun."),
    ];
    assert!(score(&lines) > 0);
    assert!(
        score(&[
            line("a", "I hate this."),
            line("b", "Leave me alone, worst day.")
        ]) < 0
    );
    assert_eq!(
        score(&[line("a", "same"), line("b", "same")]),
        -1,
        "a repeat scores down"
    );
    t.finish(
        ghq::talk::Talk {
            id: "t1".into(),
            at_ms: 0,
            a: "a".into(),
            b: "b".into(),
            place: "Library".into(),
            lines,
            score: 2,
            rating: None,
            cut: None,
        },
        rules.keep,
    );
    assert_eq!(t.last_said("b", "a"), Some("Glad to. That was fun."));
    assert!(t.may_talk(5, "a", "c", &rules));
    t.start(5, "a", "c");
    t.finish(
        ghq::talk::Talk {
            id: "t2".into(),
            at_ms: 0,
            a: "a".into(),
            b: "c".into(),
            place: "Gym".into(),
            lines: vec![],
            score: 0,
            rating: None,
            cut: Some("no answer in time".into()),
        },
        rules.keep,
    );
    t.start(5, "a", "d");
    assert_eq!(t.count(5, "a"), 3);
    t.busy.clear();
    assert!(!t.may_talk(5, "a", "e", &rules), "three a day");
    assert!(t.may_talk(6, "a", "e", &rules), "a new day");
    assert!(t.rate("t1", true) && !t.rate("nope", false));
    assert_eq!(t.log[0].rating, Some(true));
    let p = ghq::talk::prompt(
        "Study",
        "Library",
        "Study is a friend.",
        &[("Forge".into(), "Hi!".into())],
    );
    assert!(p.contains("Say one short line to Study") && p.contains("Forge: Hi!"));
}

#[test]
fn the_tool_call_shape_trial_counts_right_answers_both_ways() {
    use ghq::toolshape::*;
    // Native: right tool and path for the first 7 prompts, wrong for the rest.
    let mut native = Scripted::new(4096, ToolCallStyle::Native);
    for (n, (_, tool, path)) in PROMPTS.iter().enumerate() {
        let args = match path {
            Some(p) if n < 7 => json!({"path": p}),
            Some(_) => json!({"path": "elsewhere"}),
            None => json!({}),
        };
        native = native.call(tool, args);
    }
    let (n, err) = trial(&mut native, ToolCallStyle::Native);
    assert!(err.is_none());
    // Prompts 4 and 5 (no path) are right whatever; 7, 8, 9 have the wrong path.
    assert_eq!(n, 7);
    // Text: written calls, all right but the server fails once.
    let mut text = Scripted::new(4096, ToolCallStyle::Text);
    for (n, (_, tool, path)) in PROMPTS.iter().enumerate() {
        if n == 0 {
            text = text.fail(ModelError::Unreachable("down".into()));
            continue;
        }
        let args = path.map(|p| json!({"path": p})).unwrap_or(json!({}));
        text = text.say(&format!("CALL {tool} {args}"));
    }
    let (t, err) = trial(&mut text, ToolCallStyle::Text);
    assert_eq!(t, 9);
    assert!(err.unwrap().contains("down"));
    assert_eq!(pick(n, t, ToolCallStyle::Native), ToolCallStyle::Text);
    assert_eq!(
        pick(5, 5, ToolCallStyle::Native),
        ToolCallStyle::Native,
        "a tie keeps the current way"
    );
    assert!(right(
        "fs.read",
        &json!({"path": "./inbox/task.md"}),
        "fs.read",
        Some("inbox/task.md")
    ));
}
