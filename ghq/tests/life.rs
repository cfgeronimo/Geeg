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
    assert!((mine - 11.9).abs() < 1e-9, "85% of 14");
    assert!((life.fund - 2.1).abs() < 1e-9, "15% of 14");
    assert!((life.vitals("forge").coins - start - 11.9).abs() < 1e-9);
    assert!((life.flows["pay"] - 11.9).abs() < 1e-9 && (life.flows["fund_tax"] - 2.1).abs() < 1e-9);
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
fn agents_buy_meals_with_their_own_coins_and_can_go_hungry() {
    let rules = LifeRules::default();
    let mut life = Life::default();
    life.vitals("dock").hunger = 80.0;
    life.vitals("dock").coins = 5.0;
    assert!(life.eat("dock", &rules), "bought");
    assert_eq!(life.vitals("dock").coins, 2.0);
    assert_eq!(life.vitals("dock").hunger, 35.0);
    // A richer agent spends more on a meal, as people do.
    life.vitals("dock").coins = 100.0;
    assert!(life.eat("dock", &rules));
    assert_eq!(life.vitals("dock").coins, 92.0, "8% of 100");
    assert!((life.flows["meal"] - 11.0).abs() < 1e-9);
    // Too poor for a meal: no safety net, it stays hungry and starts to starve.
    life.vitals("dock").coins = 1.0;
    life.vitals("dock").hunger = 80.0;
    assert!(!life.eat("dock", &rules));
    assert_eq!(life.vitals("dock").hunger, 80.0);
    let energy = life.vitals("dock").energy;
    life.pass("dock", 5.0, Spot::Other, &rules);
    assert!(life.vitals("dock").energy < energy, "starving tires");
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
    // Every kind of line GHQ 1.0's market and world write is an action someone can look up.
    for name in [
        "Hire another agent",
        "Buy decor",
        "Sell decor back",
        "Pay a ticket",
        "Bet play coins",
        "Give a present",
        "Live through an event",
        "Celebrate a holiday",
        "Have a birthday",
        "Form an opinion",
        "Keep a ritual",
    ] {
        assert!(ACTIONS.iter().any(|a| a.name == name), "no action {name}");
    }
    for a in ACTIONS {
        for field in [a.trigger, a.data, a.why, a.shows, a.cost] {
            assert!(!field.trim().is_empty(), "{} has an empty field", a.name);
        }
    }
}

#[test]
fn the_economy_settles_at_every_steady_workload() {
    let reports = ghq::economy::standard_check(&LifeRules::default());
    for r in &reports {
        if r.tasks_per_day == 0.0 {
            // No work, no pay: agents end broke and hungry. There is no safety net.
            assert!(r.coins_end < 3.0 && r.starving_share > 0.5, "{r:?}");
            continue;
        }
        assert!(
            (0.9..=1.1).contains(&r.balance()),
            "coins out per coin in should be near 1: {r:?}"
        );
        if r.tasks_per_day >= 3.0 {
            let drift = (r.coins_end - r.coins_mid).abs() / r.coins_mid;
            assert!(drift < 0.2, "savings settle instead of running away: {r:?}");
        }
    }
    // More work, more savings, in proportion, not without end.
    let per_task: Vec<f64> = reports[2..]
        .iter()
        .map(|r| r.coins_end / r.tasks_per_day)
        .collect();
    assert!(
        per_task.iter().all(|x| *x > 15.0 && *x < 45.0),
        "{per_task:?}"
    );
}
