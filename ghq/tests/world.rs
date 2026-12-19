//! Tests for GHQ 1.0's market (hiring, decor shop, resale, tickets, play-coin bets, presents,
//! holidays, upkeep) and world (calendar, US holidays, seasons, storyteller, opinions,
//! birthdays, beliefs and rituals).

use ghq::building::PlaceKind;
use ghq::life::*;
use ghq::market::SportsEvent;
use ghq::model::Usage;
use ghq::office::{Outcome, Status};
use ghq::world::*;

fn part(kind: &str) -> Outcome {
    Outcome {
        task: "t".into(),
        room: "study".into(),
        model: "m".into(),
        status: Status::Succeeded,
        summary: "did its part".into(),
        artifacts: vec![],
        turns: 4,
        usage: Usage::default(),
        started_ms: 0,
        ended_ms: 0,
        kind: kind.into(),
        handoffs: vec![],
    }
}

fn rich(life: &mut Life, agent: &str, coins: f64) {
    life.vitals(agent).coins = coins;
}

#[test]
fn hiring_moves_coins_from_hirer_to_worker_and_makes_none() {
    let rules = LifeRules::default();
    let mut life = Life::default();
    rich(&mut life, "forge", 100.0);
    rich(&mut life, "study", 0.0);
    let paid = life.hire_paid("forge", "study", &part("coding"), &rules);
    assert!((paid - rules.pay(&part("coding")) * rules.market.hire_share).abs() < 0.01);
    assert!((life.vitals("forge").coins - (100.0 - paid)).abs() < 1e-9);
    assert!((life.vitals("study").coins - paid).abs() < 1e-9);
    // A transfer is neither a faucet nor a sink.
    assert_eq!(life.faucets_and_sinks(), (0.0, 0.0));
    // A broke hirer pays only what it has.
    rich(&mut life, "lab", 2.0);
    assert_eq!(life.hire_paid("lab", "study", &part("coding"), &rules), 2.0);
    assert_eq!(life.vitals("lab").coins, 0.0);
}

#[test]
fn the_shop_sells_decor_only_to_the_comfortable_and_buys_it_back_at_half() {
    let rules = LifeRules::default();
    let mut life = Life::default();
    rich(&mut life, "garden", 30.0);
    assert_eq!(
        life.shop_choice("garden", &rules, 0),
        None,
        "below comfort, no shopping"
    );
    rich(&mut life, "garden", 200.0);
    let kind = life
        .shop_choice("garden", &rules, 0)
        .expect("buys something");
    let price = rules.market.shop[&kind];
    assert!(price <= 200.0 * rules.market.shop_share);
    assert!(life.bought(
        "garden",
        &format!("room-garden/{kind}-bought-1"),
        &kind,
        &rules
    ));
    assert_eq!(life.vitals("garden").owned.len(), 1);
    // It does not buy the same kind twice.
    assert_ne!(life.shop_choice("garden", &rules, 0), Some(kind.clone()));
    let before = life.vitals("garden").coins;
    let gone = life.sell_back("garden", &rules).expect("has decor");
    assert!(gone.ends_with(&format!("{kind}-bought-1")));
    assert!(
        (life.vitals("garden").coins - before - price * rules.market.resale_share).abs() < 0.01
    );
    assert!(life.sell_back("garden", &rules).is_none());
}

#[test]
fn tickets_go_to_the_fund_and_the_broke_are_turned_away() {
    let mut life = Life::default();
    rich(&mut life, "dock", 4.0);
    assert!(life.ticket("dock", "park", 3.0));
    assert!((life.fund - 3.0).abs() < 1e-9);
    assert!(!life.ticket("dock", "park", 3.0));
    assert!(life.news.iter().any(|n| n.1 == "turned_away"));
}

#[test]
fn bets_are_play_coins_shared_by_the_winners_less_the_cut() {
    let rules = LifeRules::default();
    let mut life = Life::default();
    for a in ["forge", "study", "lab"] {
        rich(&mut life, a, 100.0);
    }
    assert_eq!(life.bet_stake("forge", &rules), Some(5.0));
    let mut ev = SportsEvent {
        id: "g1".into(),
        title: "Home v Away".into(),
        options: vec!["Home".into(), "Away".into()],
        result: None,
    };
    assert!(life.place_bet("forge", &ev, 0, 10.0));
    assert!(!life.place_bet("forge", &ev, 1, 10.0), "one bet per event");
    assert!(!life.place_bet("study", &ev, 5, 10.0), "no such option");
    assert!(life.place_bet("study", &ev, 1, 10.0));
    assert!(life.place_bet("lab", &ev, 0, 20.0));
    // No result yet: nothing settles.
    life.settle(&ev, &rules);
    assert_eq!(life.bets.len(), 3);
    ev.result = Some(0);
    life.settle(&ev, &rules);
    assert!(life.bets.is_empty());
    // Pool 40, cut 4 to the fund, 36 shared 10:20 by the Home backers.
    assert!((life.fund - 4.0).abs() < 1e-9);
    assert!((life.vitals("forge").coins - 102.0).abs() < 1e-9);
    assert!((life.vitals("lab").coins - 104.0).abs() < 1e-9);
    assert!((life.vitals("study").coins - 90.0).abs() < 1e-9);
    // Nobody picked right: the whole pool goes to the fund.
    let ev2 = SportsEvent {
        id: "g2".into(),
        result: Some(1),
        ..ev.clone()
    };
    assert!(life.place_bet("forge", &ev2, 0, 5.0));
    life.settle(&ev2, &rules);
    assert!((life.fund - 9.0).abs() < 1e-9);
}

#[test]
fn presents_holidays_and_upkeep() {
    let rules = LifeRules::default();
    let mut life = Life::default();
    rich(&mut life, "forge", 2.0);
    rich(&mut life, "study", 0.0);
    assert_eq!(
        life.gift("forge", "study", 3.0),
        2.0,
        "gives only what it has"
    );
    life.fund = 100.0;
    life.vitals("forge").hunger = 80.0;
    let ids = vec!["forge".to_owned(), "study".to_owned()];
    life.holiday(&ids, "Labor Day", &rules);
    assert!(life.vitals("forge").hunger < 80.0, "the feast feeds");
    assert!((life.vitals("study").coins - (2.0 + rules.market.holiday_bonus)).abs() < 1e-9);
    let fund = life.fund;
    let spent = life.upkeep(&rules);
    assert!((spent - (fund * rules.market.upkeep_share * 100.0).round() / 100.0).abs() < 1e-9);
    assert!(life.faucets_and_sinks().1 >= spent);
}

#[test]
fn the_calendar_knows_seasons_weekdays_and_us_holidays() {
    let d = |t: &str| Date::parse(t).unwrap();
    assert_eq!(d("2026-12-19").weekday(), 6, "a Saturday");
    assert_eq!(d("2026-12-19").season(), "winter");
    assert_eq!(d("2026-07-04").season(), "summer");
    assert_eq!(d("2026-12-25").holiday(), Some("Christmas Day"));
    assert_eq!(d("2026-11-26").holiday(), Some("Thanksgiving Day"));
    assert_eq!(d("2026-09-07").holiday(), Some("Labor Day"));
    assert_eq!(d("2026-05-25").holiday(), Some("Memorial Day"));
    assert_eq!(d("2026-05-18").holiday(), None);
    assert_eq!(
        d("2027-01-18").holiday(),
        Some("Martin Luther King Jr. Day")
    );
    assert_eq!(d("2026-12-31").plus_days(1), d("2027-01-01"));
    assert_eq!(d("2026-12-19").text(), "December 19, 2026");
    assert!(Date::parse("2026-13-01").is_none());
    // The first building day the app sees is the start date, whatever its clock's count.
    let rules = WorldRules {
        start_date: "2026-12-19".into(),
        ..WorldRules::default()
    };
    let mut w = World::default();
    assert_eq!(w.date(20_441, &rules, 0), d("2026-12-19"));
    assert_eq!(w.date(20_444, &rules, 0), d("2026-12-22"));
    assert_eq!(w.date_view(20_444, 0), d("2026-12-22"));
}

#[test]
fn the_storyteller_is_seeded_and_keeps_to_the_seasons() {
    let rules = WorldRules::default();
    let ids: Vec<String> = ["forge", "study"].iter().map(|s| (*s).to_owned()).collect();
    let start = Date::parse("2026-01-01").unwrap();
    let run = || {
        let mut w = World::default();
        let mut seen = Vec::new();
        for day in 0..365u64 {
            let date = start.plus_days(day as i64);
            w.new_day(day, date, &ids, &rules);
            w.new_day(day, date, &ids, &rules); // twice a day rolls once
            for h in &w.happening {
                seen.push((day, h.kind.clone(), date.season()));
            }
            w.tidy((day + 1) * 24);
        }
        seen
    };
    let a = run();
    assert_eq!(a, run(), "the same days give the same story");
    for kind in ["power_outage", "rush_job", "holiday", "birthday"] {
        assert!(a.iter().any(|x| x.1 == kind), "{kind} happens in a year");
    }
    assert!(
        a.iter()
            .filter(|x| x.1 == "heat_wave")
            .all(|x| x.2 == "summer")
    );
    assert!(
        a.iter()
            .filter(|x| x.1 == "cold_snap")
            .all(|x| x.2 == "winter")
    );
    let birthdays = a.iter().filter(|x| x.1 == "birthday").count();
    assert_eq!(birthdays, 2, "one birthday a year each");
}

#[test]
fn opinions_grow_into_friendships_and_rivalries() {
    let rules = WorldRules::default();
    let mut w = World::default();
    assert_eq!(World::chemistry("a", "b"), World::chemistry("b", "a"));
    w.nudge_both("forge", "study", rules.friend_at, &rules);
    assert_eq!(w.label("forge", "study", &rules), "friend");
    assert_eq!(w.label("study", "forge", &rules), "friend");
    assert!(
        w.people
            .iter()
            .any(|n| n.0 == "forge" && n.1 == "study" && n.3.contains("friend"))
    );
    w.nudge_both("forge", "lab", rules.rival_at, &rules);
    assert_eq!(w.label("lab", "forge", &rules), "rival");
    let list = w.opinions_of("forge", &rules);
    assert_eq!(list[0].0, "study");
    assert_eq!(list.last().unwrap().2, "rival");
    w.nudge("forge", "study", 1000.0);
    assert_eq!(w.opinion("forge", "study"), 100.0, "opinions are capped");
}

#[test]
fn events_move_everyone_and_birthdays_are_their_own() {
    let mut w = World::default();
    assert!(event_place(&w, "forge").is_none());
    w.happening.push(Happening {
        kind: "birthday".into(),
        title: "forge's party".into(),
        until_hour: 24,
        agent: Some("forge".into()),
    });
    let (place, why) = event_place(&w, "forge").unwrap();
    assert_eq!(place, PlaceKind::BreakRoom);
    assert!(why.contains("has a birthday"));
    assert!(
        event_place(&w, "lab")
            .unwrap()
            .1
            .contains("forge's birthday")
    );
    let (m, d) = birthday("forge");
    assert!((1..=12).contains(&m) && (1..=31).contains(&d));
}

#[test]
fn every_agent_has_an_invented_belief_and_a_daily_ritual() {
    let rooms = ghq::catalog::default_rooms();
    assert_eq!(rooms.len(), 8);
    let mut names = std::collections::BTreeSet::new();
    for r in &rooms {
        assert!(!r.persona.belief.is_empty(), "{} has a belief", r.id);
        let ritual = r.persona.ritual.as_ref().expect("a ritual");
        assert!(ritual.hour < 24);
        assert!(
            names.insert(ritual.name.clone()),
            "rituals are each their own"
        );
    }
}
