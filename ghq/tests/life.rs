//! Tests for the life layer (pay, fund, hunger, gym and library), the agent's own free-time
//! choice, and the action table's coverage.

use ghq::actions::ACTIONS;
use ghq::building::PlaceKind;
use ghq::life::*;
use ghq::model::Usage;
use ghq::office::{Outcome, Status};
use ghq::screen::EventKind;

fn outcome(status: Status, turns: u32, kind: &str) -> Outcome {
    Outcome {
        task: "t".into(),
        room: "forge".into(),
        model: "m".into(),
        status,
        summary: "did it".into(),
        artifacts: vec![],
        turns,
        usage: Usage {
            input_tokens: 100,
            output_tokens: 20,
            cached_tokens: 0,
            estimated: true,
        },
        started_ms: 0,
        ended_ms: 0,
        kind: kind.into(),
        handoffs: vec![],
    }
}

#[test]
fn only_effective_asked_for_work_is_paid() {
    let rules = LifeRules::default();
    // Paid by the task's kind, from the pay table.
    assert_eq!(rules.pay(&outcome(Status::Succeeded, 5, "coding")), 14.0);
    assert_eq!(rules.pay(&outcome(Status::Succeeded, 5, "reading")), 8.0);
    // A kind not in the table gets the base rate.
    assert_eq!(rules.pay(&outcome(Status::Succeeded, 5, "unknown")), 10.0);
    // Quick work earns more, slow work less.
    assert_eq!(rules.pay(&outcome(Status::Succeeded, 2, "coding")), 21.0);
    assert_eq!(rules.pay(&outcome(Status::Succeeded, 12, "coding")), 8.4);
    // Failed or stopped work earns nothing.
    for s in [Status::Failed, Status::Stopped, Status::Refused] {
        assert_eq!(rules.pay(&outcome(s, 2, "coding")), 0.0, "{s:?}");
    }
}

#[test]
fn pay_is_split_with_the_building_fund() {
    let rules = LifeRules::default();
    let mut life = Life::default();
    let start = life.vitals("forge").coins;
    let mine = life.task_ended("forge", &outcome(Status::Succeeded, 5, "coding"), &rules);
    assert!((mine - 9.8).abs() < 1e-9, "70% of 14");
    assert!((life.fund - 4.2).abs() < 1e-9, "30% of 14");
    assert!((life.vitals("forge").coins - start - 9.8).abs() < 1e-9);
    assert_eq!(life.news.len(), 1);
    // A failure pays nothing and writes no pay line, but the effort still tires and feeds hunger.
    let energy = life.vitals("forge").energy;
    life.task_ended("forge", &outcome(Status::Failed, 6, "coding"), &rules);
    assert_eq!(life.news.len(), 1);
    assert!(life.vitals("forge").energy < energy);
}

#[test]
fn the_owners_grade_moves_pay_by_a_quarter_per_star() {
    let rules = LifeRules::default();
    assert_eq!(rules.grade_change(10.0, 3), 0.0);
    assert_eq!(rules.grade_change(10.0, 5), 5.0);
    assert_eq!(rules.grade_change(10.0, 1), -5.0);
    let mut life = Life::default();
    life.vitals("forge").coins = 2.0;
    life.graded("forge", -5.0, 1);
    assert_eq!(life.vitals("forge").coins, 0.0, "never below zero");
}

#[test]
fn agents_buy_meals_with_their_own_coins() {
    let rules = LifeRules::default();
    let mut life = Life::default();
    life.vitals("dock").hunger = 80.0;
    life.vitals("dock").coins = 5.0;
    assert!(life.eat("dock", &rules), "bought");
    assert_eq!(life.vitals("dock").coins, 2.0);
    assert_eq!(life.vitals("dock").hunger, 35.0);
    // Too poor for a meal: the smaller free one, so no agent starves.
    life.vitals("dock").hunger = 80.0;
    assert!(!life.eat("dock", &rules));
    assert_eq!(life.vitals("dock").hunger, 60.0);
    assert_eq!(life.vitals("dock").meals, 2);
}

#[test]
fn the_gym_trains_body_only_and_the_library_trains_mind() {
    let rules = LifeRules::default();
    let mut life = Life::default();
    let v = life.vitals("lab").clone();
    life.pass("lab", 2.0, Spot::Gym, &rules);
    assert_eq!(life.vitals("lab").body, v.body + 2.0);
    assert_eq!(life.vitals("lab").mind, v.mind);
    life.pass("lab", 3.0, Spot::Library, &rules);
    assert_eq!(life.vitals("lab").mind, v.mind + 3.0);
    assert_eq!(life.vitals("lab").body, v.body + 2.0);
    assert_eq!(Spot::of("treadmill", PlaceKind::Gym), Spot::Gym);
    assert_eq!(Spot::of("bed", PlaceKind::Room), Spot::Bed);
}

#[test]
fn tiredness_and_hunger_are_flags_from_real_numbers() {
    let rules = LifeRules::default();
    let mut life = Life::default();
    for _ in 0..30 {
        life.task_ended("garden", &outcome(Status::Succeeded, 3, "quick"), &rules);
    }
    let v = life.vitals("garden").clone();
    assert!(
        v.tired(&rules),
        "90 turns of work tires an agent: {}",
        v.energy
    );
    life.pass("garden", 6.0, Spot::Bed, &rules);
    assert!(!life.vitals("garden").tired(&rules), "a rest in bed helps");
    life.vitals("garden").hunger = 0.0;
    life.pass("garden", 20.0, Spot::Other, &rules);
    assert!(life.vitals("garden").hungry(&rules));
}

#[test]
fn the_fund_refuses_what_it_cannot_pay() {
    let mut life = Life {
        fund: 10.0,
        ..Life::default()
    };
    assert!(life.spend_fund(15.0).unwrap_err().contains("10.0"));
    assert!(life.spend_fund(10.0).is_ok());
    assert_eq!(life.fund, 0.0);
}

#[test]
fn settings_and_life_live_in_files() {
    let dir = std::env::temp_dir().join(format!("ghq-life-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    let path = dir.join("life.json");
    let _ = std::fs::remove_file(&path);
    let rules = LifeRules::load_or_write(&path);
    assert!(path.exists(), "the defaults are written the first time");
    let mut text = std::fs::read_to_string(&path).unwrap();
    text = text.replace("\"meal_price\": 3.0", "\"meal_price\": 4.0");
    std::fs::write(&path, text).unwrap();
    assert_eq!(LifeRules::load_or_write(&path).meal_price, 4.0);
    assert_eq!(rules.free_time_choice, "local");

    let saved = dir.join("vitals.json");
    let mut life = Life::default();
    life.vitals("study").coins = 42.0;
    life.fund = 7.0;
    life.save(&saved).unwrap();
    let back = Life::load(&saved);
    assert_eq!(back.vitals_of("study").map(|v| v.coins), Some(42.0));
    assert_eq!(back.fund, 7.0);
}

#[test]
fn every_screen_event_and_tool_has_an_action() {
    use EventKind::*;
    for kind in [
        TaskReceived,
        InputPlaced,
        ContextBuilt,
        ModelCall,
        ModelReply,
        ToolCall,
        ToolResult,
        ApprovalAsked,
        ApprovalAnswered,
        Trimmed,
        Checkpoint,
        ModelPlugged,
        Waiting,
        Handoff,
        TaskFinished,
        Error,
    ] {
        assert!(
            ACTIONS.iter().any(|a| a.events.contains(&kind)),
            "no action explains {kind:?}"
        );
    }
    for tool in ghq::tools::builtin_names() {
        assert!(
            ACTIONS.iter().any(|a| a.tool == Some(tool)),
            "no action explains the tool {tool}"
        );
    }
    for a in ACTIONS {
        for field in [a.trigger, a.data, a.why, a.shows, a.cost] {
            assert!(!field.trim().is_empty(), "{} has an empty field", a.name);
        }
    }
}
