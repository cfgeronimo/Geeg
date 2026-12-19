//! Tests for the clean list (`GHQ.md`, section 23): menus and the call budget, the manager's
//! dials, the event log and clips, the week-behind feed, Geeg first, the bank and rent, games,
//! daily life, the social queue, and the space rules.

use std::collections::BTreeMap;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use ghq::bank::*;
use ghq::choice::*;
use ghq::daily::*;
use ghq::dials::Dials;
use ghq::games::*;
use ghq::life::{Life, LifeRules};
use ghq::log::*;
use serde_json::json;

fn temp_dir(name: &str) -> PathBuf {
    static N: AtomicU64 = AtomicU64::new(0);
    let dir = std::env::temp_dir().join(format!(
        "ghq-clean-{}-{}-{}",
        std::process::id(),
        name,
        N.fetch_add(1, Ordering::SeqCst)
    ));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();
    dir
}

// ---- menus and the call budget (rules 1, 3, 10; item 46) ----

#[test]
fn a_menu_prompt_is_short_has_at_most_six_options_and_shows_the_purse() {
    let options: Vec<String> = (1..=9).map(|i| format!("option {i}")).collect();
    let m = Menu::new("What now?", options, &purse_line(42.0, 10.0, 30.0, 3, 0.0))
        .with_context(&"word ".repeat(500));
    assert_eq!(m.options.len(), MAX_OPTIONS);
    let p = m.prompt();
    assert!(p.split_whitespace().count() <= MAX_WORDS, "{}", p.len());
    assert!(p.starts_with("You have 42 coins and 10 saved. Rent 30 is due in 3 days."));
    assert!(p.ends_with("Reply with one line: the number, a colon, and why in a few words."));
}

#[test]
fn answers_are_read_by_number_or_by_name_and_nonsense_names_nothing() {
    let o: Vec<String> = ["Keep to my routine", "Go to the gym", "Look at my money"]
        .map(String::from)
        .to_vec();
    assert_eq!(
        parse("2: I need to move", &o),
        Some((1, "I need to move".into()))
    );
    assert_eq!(parse("Option 3 - check coins", &o).map(|x| x.0), Some(2));
    assert_eq!(parse("I'll go to the gym today", &o).map(|x| x.0), Some(1));
    assert_eq!(parse("7: off the menu", &o), None);
    assert_eq!(parse("purple elephants", &o), None);
}

#[test]
fn the_budget_cuts_board_games_first_and_holds_calls_back_for_talks() {
    let mut b = Budget::default();
    let mut games = 0;
    while b.take("forge", "board_game", 1, 20) {
        games += 1;
    }
    // Reserves for everything cut later (choice 4, money 2, talk 6, journal 1) stay free.
    assert_eq!(games, 20 - 13);
    assert!(b.take("forge", "talk", 1, 20), "talks keep their share");
    assert!(b.take("forge", "money", 1, 20));
    assert!(
        b.take("forge", "journal", 1, 20),
        "the journal is always kept"
    );
    assert!(b.cut["forge"]["board_game"] >= 1);
    // A new day starts fresh.
    assert!(b.take("forge", "board_game", 2, 20));
    assert_eq!(b.used_by("forge"), 1);
    // The speed test sets the allowance: 5 tokens a second is the standard 40.
    assert_eq!(Budget::from_speed(5.0), 40);
    assert_eq!(Budget::from_speed(0.5), 16);
    assert_eq!(Budget::from_speed(50.0), 60);
}

// ---- the manager's dials (rule 7) ----

#[test]
fn dials_are_checked_and_the_pause_file_stops_phone_calls() {
    let mut d = Dials::default();
    assert!(d.check().is_empty());
    d.tax = 1.5;
    d.rent_weekly = -1.0;
    d.lottery_odds = 1;
    assert_eq!(d.check().len(), 3);
    let dir = temp_dir("dials");
    let mut d = Dials {
        yield_file: dir.join("pause").to_string_lossy().into(),
        ..Dials::default()
    };
    assert!(!d.paused());
    std::fs::write(dir.join("pause"), "").unwrap();
    assert!(d.paused());
    d.yield_file.clear();
    assert!(!d.paused());
    d.save(&dir.join("dials.json")).unwrap();
    assert_eq!(Dials::load(&dir.join("dials.json")), d);
}

// ---- the event log and clips (items 49, 51) ----

#[test]
fn the_log_keeps_everything_and_flags_clips_with_a_cooldown_and_a_daily_cap() {
    let dir = temp_dir("log");
    let mut log = Log::open(&dir);
    let r = ClipRules {
        min_score: 6.0,
        cooldown_hours: 2,
        daily_cap: 2,
    };
    let hour = 1000;
    log.add(0, hour, "forge", "meal", "ate", None, Some(r));
    log.add(
        10,
        hour,
        "forge",
        "promotion",
        "was promoted",
        None,
        Some(r),
    );
    // Within the cooldown: not flagged.
    log.add(
        1500,
        hour,
        "forge",
        "scam",
        "never paid back",
        None,
        Some(r),
    );
    log.add(
        1600,
        hour,
        "study",
        "leader",
        "was voted leader",
        None,
        Some(r),
    );
    // Over the day's cap.
    log.add(
        1700,
        hour,
        "lab",
        "broke",
        "could not pay rent",
        None,
        Some(r),
    );
    log.frame(Frame {
        at_ms: 5000,
        who: vec![("forge".into(), 1.0, 2.0, "eats".into(), None)],
    });
    assert_eq!(log.clips.len(), 2, "{:?}", log.clips);
    let c = log.clip(&log.clips[0].clone()).unwrap();
    assert_eq!(c.event.kind, "promotion");
    assert_eq!(c.frames.len(), 1);
    // Feed, dashboard and the file.
    assert_eq!(log.feed(0, Some("forge"), 10).len(), 3);
    assert_eq!(log.feed(3, None, 10).len(), 2);
    let dash = log.dashboard(0);
    assert_eq!(dash["forge"]["work"], 1);
    assert_eq!(dash["forge"]["rest"], 1);
    assert_eq!(dash["forge"]["social"], 1);
    let again = Log::open(&dir);
    assert_eq!(again.events.len(), 5);
    assert_eq!(again.clips.len(), 2);
    assert!(again.clip("../etc").is_none());
}

// ---- the week-behind feed (rules 6, 9; items 40, 42, 48) ----

#[test]
fn feeds_are_read_and_the_market_sees_last_week() {
    let espn = json!({"events": [
        {"id": "1", "date": "2026-12-12T18:00Z",
         "status": {"type": {"completed": true, "state": "post"}},
         "competitions": [{"odds": [{"details": "KC -3.5"}], "competitors": [
            {"homeAway": "home", "team": {"displayName": "Kansas City"}, "score": "24"},
            {"homeAway": "away", "team": {"displayName": "Denver"}, "score": "17"}]}]},
        {"id": "2", "date": "2026-12-13T18:00Z",
         "status": {"type": {"completed": false, "state": "pre"}},
         "competitions": [{"competitors": [
            {"homeAway": "home", "team": {"displayName": "Boston"}, "score": "0"},
            {"homeAway": "away", "team": {"displayName": "Miami"}, "score": "0"}]}]}
    ]});
    let games = ghq::feed::parse_espn("football/nfl", &espn);
    assert_eq!(games.len(), 2);
    assert_eq!(games[0].home_score, Some(24));
    assert_eq!(games[0].line.as_deref(), Some("KC -3.5"));
    assert!(games[0].done);
    assert_eq!(games[1].home_score, None, "no score before the start");
    let w = ghq::feed::parse_weather(
        "Chicago",
        &json!({"daily": {"time": ["2026-12-12", "2026-12-13"], "precipitation_sum": [0.0, 4.2], "temperature_2m_max": [1.0, 3.5]}}),
    );
    assert_eq!(w.len(), 2);
    assert_eq!(w[1].rain_mm, 4.2);
    let stocks = ghq::feed::parse_alpaca(&json!({"AAPL": {"latestTrade": {"p": 201.5}}}));
    assert_eq!(stocks["AAPL"], 201.5);
    let crypto = ghq::feed::parse_alpaca(&json!({"bars": {"BTC/USD": {"c": 90000.0}}}));
    assert_eq!(crypto["BTC/USD"], 90000.0);

    let dir = temp_dir("feed");
    let mut store = ghq::feed::Store::open(&dir);
    let day = 86_400_000u64;
    let t0 = 1_800_000_000_000u64;
    for (k, price) in [(0u64, 100.0), (1, 110.0), (8, 150.0)] {
        let mut s = ghq::feed::Snapshot {
            at_ms: t0 + k * day,
            ..Default::default()
        };
        s.stocks.insert("ACME".into(), price);
        store.record(&s).unwrap();
    }
    // Real time t0 + 8 days: the market shows the snapshot from a week before.
    let t = ghq::feed::market_time(t0 + 8 * day, 7);
    assert_eq!(store.as_of(t).unwrap().stocks["ACME"], 110.0);
    assert_eq!(store.as_of(t0 + 8 * day).unwrap().stocks["ACME"], 150.0);
    assert!(
        store.as_of(t0 - 5 * day).is_none(),
        "no record that old: the market is closed"
    );
    assert_eq!(store.days().len(), 3);
    let line = ghq::feed::news_line("ACME", 0.05, 3);
    assert!(line.starts_with("ACME up 5.0% "));
    assert_eq!(
        line,
        ghq::feed::news_line("ACME", 0.05, 3),
        "same move, same line"
    );
    assert!(
        !line.to_lowercase().contains("week"),
        "nothing says it is late"
    );
}

// ---- Geeg first (rule 2) ----

#[test]
fn a_busy_slot_on_the_phone_means_geeg_is_using_it() {
    use ghq::net::slots_busy;
    assert_eq!(
        slots_busy(&json!([{"id": 0, "is_processing": true}])),
        Some(true)
    );
    assert_eq!(
        slots_busy(&json!([{"id": 0, "is_processing": false}, {"id": 1, "is_processing": false}])),
        Some(false)
    );
    assert_eq!(slots_busy(&json!([{"id": 0, "state": 1}])), Some(true));
    assert_eq!(slots_busy(&json!({"error": "no slots"})), None);
}

// ---- the bank, rent, the safety net and loopholes (items 34, 39, 43 to 45, 47) ----

#[test]
fn rent_goes_to_the_fund_and_going_broke_takes_savings_then_a_loan_then_furniture() {
    let rules = LifeRules::default();
    let dials = Dials::default();
    let mut life = Life::default();
    let mut bank = Bank::default();
    life.vitals("forge").coins = 50.0;
    let sold = bank.charge_rent("forge", 3, &mut life, &rules, &dials);
    assert!(sold.is_empty());
    assert_eq!(life.vitals("forge").coins, 20.0);
    assert_eq!(life.fund, 30.0);
    assert!(!bank.account_of("forge").evicted);
    // Charged once per rent day.
    bank.charge_rent("forge", 3, &mut life, &rules, &dials);
    assert_eq!(life.fund, 30.0);
    // Broke: 2 coins, 5 saved, a poor credit score (no loan), one painting.
    life.vitals("lab").coins = 2.0;
    bank.account("lab").savings = 5.0;
    bank.account("lab").credit = 300.0;
    life.vitals("lab")
        .owned
        .push("room-lab/painting-bought-1".into());
    let sold = bank.charge_rent("lab", 4, &mut life, &rules, &dials);
    assert_eq!(sold, vec!["room-lab/painting-bought-1".to_owned()]);
    let a = bank.account_of("lab");
    assert_eq!(a.savings, 0.0);
    assert_eq!(a.loan, 0.0, "no loan at the lowest score");
    assert!(a.evicted, "sleeps on the couch, never deleted");
    assert!((a.rent_owed - (30.0 - 2.0 - 5.0 - 15.0)).abs() < 1e-9);
    // With good credit a loan covers it instead.
    life.vitals("dock").coins = 0.0;
    let s = bank.charge_rent("dock", 5, &mut life, &rules, &dials);
    assert!(s.is_empty());
    assert_eq!(bank.account_of("dock").loan, 30.0);
    assert!(!bank.account_of("dock").evicted);
    // Paying the back rent moves it home.
    life.vitals("lab").coins = 100.0;
    bank.charge_rent("lab", 11, &mut life, &rules, &dials);
    assert!(!bank.account_of("lab").evicted);
}

#[test]
fn the_hidden_safety_net_feeds_the_broke_and_interest_runs_daily() {
    let rules = LifeRules::default();
    let dials = Dials::default();
    let mut life = Life::default();
    let mut bank = Bank::default();
    life.vitals("garden").coins = 0.0;
    life.vitals("study").coins = 100.0;
    bank.account("study").savings = 1000.0;
    bank.account("study").loan = 100.0;
    bank.daily(1, &mut life, &rules, &dials);
    assert_eq!(life.vitals("garden").coins, dials.stipend);
    assert_eq!(
        life.vitals("study").coins,
        100.0,
        "only for those who cannot eat"
    );
    assert!((bank.account_of("study").savings - 1001.0).abs() < 1e-9);
    assert!((bank.account_of("study").loan - 100.5).abs() < 1e-9);
    bank.daily(1, &mut life, &rules, &dials);
    assert_eq!(life.vitals("garden").coins, dials.stipend, "once a day");
    let off = Dials {
        safety_net: false,
        ..Dials::default()
    };
    life.vitals("garden").coins = 0.0;
    bank.daily(2, &mut life, &rules, &off);
    assert_eq!(life.vitals("garden").coins, 0.0);
}

#[test]
fn loopholes_pay_up_to_their_weekly_cap_and_the_owner_sees_who_found_them() {
    let dials = Dials::default();
    let mut life = Life::default();
    let mut bank = Bank::default();
    let pays: Vec<f64> = (0..4)
        .map(|d| bank.loophole("dock", "coffee_glitch", d, &mut life, &dials))
        .collect();
    assert_eq!(pays, vec![12.0, 12.0, 0.0, 0.0]);
    assert_eq!(bank.finds.len(), 2);
    assert_eq!(
        bank.loophole("dock", "coffee_glitch", 7, &mut life, &dials),
        12.0,
        "a new week"
    );
    let mut off = Dials::default();
    off.loopholes.iter_mut().for_each(|l| l.on = false);
    assert_eq!(
        bank.loophole("dock", "fountain_coins", 8, &mut life, &off),
        0.0
    );
}

#[test]
fn trading_takes_a_fee_and_taxes_gains_into_the_fund() {
    let dials = Dials::default();
    let mut life = Life::default();
    let mut bank = Bank::default();
    life.vitals("lab").coins = 100.0;
    assert!(bank.buy("lab", "ACME", 50.0, 10.0, &mut life, &dials));
    assert_eq!(life.vitals("lab").coins, 50.0);
    assert_eq!(life.fund, 1.0);
    let held = bank.account_of("lab").holdings["ACME"];
    assert!((held - 4.9).abs() < 1e-9);
    let got = bank.sell("lab", "ACME", 20.0, &mut life, &dials);
    // 98 gross, 1.96 fee, gain 47.04, tax 4.70.
    assert!((got - (98.0 - 1.96 - 4.70)).abs() < 0.02, "{got}");
    assert!(bank.account_of("lab").holdings.is_empty());
}

// ---- games (items 26, 41) ----

#[test]
fn poker_hands_rank_properly_and_poker_night_makes_no_coins() {
    let pair = hand_rank(&[0, 13, 5, 7, 9]);
    let flush = hand_rank(&[0, 2, 4, 6, 9]);
    let straight = hand_rank(&[0, 14, 2, 16, 4]);
    let high = hand_rank(&[0, 15, 4, 19, 8]);
    assert_eq!(pair.0, 1);
    assert_eq!(flush.0, 5);
    assert_eq!(straight.0, 4);
    assert_eq!(high.0, 0);
    assert!(flush > straight && straight > pair && pair > high);
    let mut life = Life::default();
    for a in ["forge", "study", "lab"] {
        life.vitals(a).coins = 30.0;
    }
    let mut g = Games::default();
    g.poker_styles.insert("forge".into(), true);
    g.poker_styles.insert("study".into(), false);
    g.poker_styles.insert("lab".into(), true);
    let lines = g.poker(1, 5.0, 0.1, &mut life);
    assert!(!lines.is_empty());
    let total: f64 = ["forge", "study", "lab"]
        .iter()
        .map(|a| life.vitals(a).coins)
        .sum::<f64>()
        + life.fund;
    assert!((total - 90.0).abs() < 1e-6, "{total}");
    assert!(g.poker(1, 5.0, 0.1, &mut life).is_empty(), "once a week");
}

#[test]
fn the_lottery_draws_once_a_week_and_rolls_over() {
    let mut life = Life::default();
    life.vitals("garden").coins = 10.0;
    let mut g = Games::default();
    assert_eq!(g.buy_tickets("garden", 3, 1.0, &mut life), 3);
    assert_eq!(g.jackpot, 3.0);
    // Impossible odds: no winner, the jackpot rolls over.
    assert!(g.draw(1, u64::MAX, 0.1, &mut life).is_none());
    assert_eq!(g.jackpot, 3.0);
    assert!(g.tickets.is_empty());
    // Odds of 1 in 2 with many tickets: someone wins, less tax.
    g.buy_tickets("garden", 7, 1.0, &mut life);
    let w = g.draw(2, 2, 0.1, &mut life);
    assert_eq!(w.as_deref(), Some("garden"));
    assert!((life.fund - 1.0).abs() < 1e-9);
    assert!(g.draw(2, 2, 0.1, &mut life).is_none(), "once a week");
}

#[test]
fn board_games_offer_legal_moves_and_end() {
    let start = chess_start();
    assert_eq!(
        chess_moves(&start, 0).len(),
        7,
        "five pawn pushes and two knight jumps"
    );
    assert_eq!(chess_moves(&start, 1).len(), 7);
    let mut g = BoardGame {
        id: "g".into(),
        kind: "four".into(),
        players: ["forge".into(), "lab".into()],
        board: vec![0; 42],
        turn: 0,
        moves: 0,
        over: None,
        waiting: false,
    };
    // Forge plays column 1, Lab column 2, until Forge has four in column 1.
    for _ in 0..3 {
        play(&mut g, 0);
        play(&mut g, 1);
    }
    let c = candidates(&g, "seed");
    assert!(c.len() <= MAX_OPTIONS);
    assert_eq!(c[0].1, 0, "the winning drop comes first");
    play(&mut g, c[0].1);
    assert_eq!(g.over.as_deref(), Some("forge beat lab at four in a row"));
    // Chess ends after 40 moves on material at the latest.
    let mut ch = BoardGame {
        kind: "chess".into(),
        board: chess_start(),
        over: None,
        moves: 0,
        turn: 0,
        ..g
    };
    for _ in 0..40 {
        if ch.over.is_some() {
            break;
        }
        let c = candidates(&ch, "x");
        play(&mut ch, c[0].1);
    }
    assert!(ch.over.is_some());
}

// ---- daily life (items 25 to 28, 31 to 33, 35 to 38) ----

#[test]
fn promotions_come_with_good_work_and_skills_fade_when_unused() {
    let mut d = Daily::default();
    let mut promoted = Vec::new();
    for _ in 0..12 {
        if let Some(t) = d.good_task("forge", 4) {
            promoted.push(t);
        }
    }
    assert_eq!(promoted, vec!["Associate", "Senior"]);
    assert!((d.jobs["forge"].pay_factor() - 1.2).abs() < 1e-9);
    d.practice("forge", "coding", 10.0, 1);
    assert!(d.fade(3, 3, 0.1).is_empty(), "not yet");
    assert_eq!(d.fade(5, 3, 0.1).len(), 1);
    assert!((d.skills["forge"]["coding"].level - 9.0).abs() < 1e-9);
}

#[test]
fn votes_pick_a_leader_and_ties_are_settled_by_seed() {
    let mut d = Daily::default();
    d.votes.insert("a".into(), "forge".into());
    d.votes.insert("b".into(), "lab".into());
    d.votes.insert("c".into(), "forge".into());
    assert_eq!(d.count_votes(1).as_deref(), Some("forge"));
    assert!(d.votes.is_empty());
    d.votes.insert("a".into(), "forge".into());
    d.votes.insert("b".into(), "lab".into());
    let first = d.count_votes(2);
    d.votes.insert("a".into(), "forge".into());
    d.votes.insert("b".into(), "lab".into());
    assert_eq!(d.count_votes(2), first, "same week, same tie-break");
}

#[test]
fn the_rules_check_blocks_but_never_rewrites() {
    assert!(rules_check("Fixed the coffee machine today!").is_none());
    assert!(rules_check("visit http://x.example").is_some());
    assert!(rules_check("send me $5").is_some());
    assert!(rules_check("cfg was home late").is_some());
    assert!(rules_check("   ").is_some());
    let mut s = ghq::social::Social::default();
    assert_eq!(
        s.submit("forge", "tiktok", None, "buy now at www.x.com", 1),
        "blocked"
    );
    assert_eq!(s.done[0].words, "buy now at www.x.com", "kept as written");
    assert_eq!(
        s.submit("forge", "tiktok", None, "A quiet win today.", 2),
        "queued"
    );
}

#[test]
fn social_accounts_start_off_and_labeled_ai_and_posts_export_one_at_a_time() {
    let dir = temp_dir("social");
    let mut s = ghq::social::Social::default();
    s.ensure(&["forge".into(), "lab".into()]);
    assert_eq!(s.accounts.len(), 6);
    assert!(s.accounts.iter().all(|a| a.labeled_ai && !a.on));
    s.submit("forge", "tiktok", Some("clip1".into()), "Nice save!", 1);
    s.submit("lab", "instagram", None, "Painted a storm.", 2);
    let first = s.work_queue(&dir, 10).unwrap();
    assert_eq!(first.state, "exported");
    assert!(s.browser.awake, "the shared browser woke for the queue");
    assert!(
        dir.join("forge/tiktok")
            .join(format!("{}.json", first.id))
            .exists()
    );
    s.work_queue(&dir, 20).unwrap();
    assert!(!s.browser.awake, "asleep again when the queue is empty");
    assert!(s.work_queue(&dir, 30).is_none());
    let v = ghq::social::filter_videos(&json!({"items": [
        {"id": "a", "snippet": {"title": "Cooking", "categoryId": "26", "publishedAt": "2026-11-01", "description": "line one\nhttp://x\nline two"}},
        {"id": "b", "snippet": {"title": "Match day", "categoryId": "17"}},
        {"id": "c", "snippet": {"title": "Headlines", "categoryId": "25"}}]}));
    assert_eq!(v.len(), 1);
    assert_eq!(
        v[0].captions,
        vec!["line one".to_owned(), "line two".to_owned()]
    );
}

// ---- space rules (items 22 to 24) ----

#[test]
fn walks_never_cross_furniture_or_walls() {
    let agents: Vec<(String, String)> = ["forge", "study", "lab"]
        .iter()
        .map(|a| ((*a).into(), (*a).into()))
        .collect();
    let layout = ghq::building::Layout::new(&agents);
    let furniture: std::collections::BTreeSet<(i32, i32)> =
        layout.objects.iter().map(|o| (o.x, o.y)).collect();
    let bed = layout
        .objects
        .iter()
        .find(|o| o.id == "room-forge/bed-0")
        .unwrap();
    let desk = layout
        .objects
        .iter()
        .find(|o| o.id == "office-lab/desk")
        .unwrap();
    let path = layout
        .path((bed.x, bed.y), (desk.x, desk.y + 1))
        .expect("a way there");
    for (i, t) in path.iter().enumerate() {
        assert!(
            layout.walkable(t.0, t.1) || i + 1 == path.len(),
            "{t:?} is a wall"
        );
        assert!(
            !furniture.contains(t) || i + 1 == path.len(),
            "{t:?} is furniture"
        );
    }
    // Every step is to a neighbour: no jumping through walls.
    let mut at = (bed.x, bed.y);
    for t in &path {
        assert_eq!((t.0 - at.0).abs() + (t.1 - at.1).abs(), 1);
        at = *t;
    }
}

#[test]
fn one_agent_per_seat_and_the_next_one_waits_beside_it() {
    use ghq::building::{Building, Signal};
    use ghq::office::Activity;
    let agents: Vec<(String, String)> = ["forge", "study"]
        .iter()
        .map(|a| ((*a).into(), (*a).into()))
        .collect();
    let mut b = Building::new(&agents, 60_000);
    // Both are sent to the one coffee machine.
    let id = b
        .layout
        .objects
        .iter()
        .find(|o| o.kind == "coffee_machine")
        .unwrap()
        .id
        .clone();
    for w in &mut b.walkers {
        w.visit = Some((id.clone(), u64::MAX));
    }
    let idle = [Signal {
        has_work: false,
        activity: Activity::Idle,
    }; 2];
    for k in 0..200 {
        b.step(1000 + k * 100, 0.1, &idle);
    }
    let queued: Vec<bool> = b.walkers.iter().map(|w| w.queued).collect();
    assert_eq!(queued.iter().filter(|q| **q).count(), 1, "{queued:?}");
    let pos: Vec<(i32, i32)> = b
        .walkers
        .iter()
        .map(|w| (w.x.round() as i32, w.y.round() as i32))
        .collect();
    assert_ne!(pos[0], pos[1], "no overlapping bodies");
    let waiting = b.walkers.iter().find(|w| w.queued).unwrap();
    assert!(
        waiting.doing.starts_with("waits for the coffee machine"),
        "{}",
        waiting.doing
    );
    // A broken machine is not used at all.
    b.broken.insert(id.clone());
    for k in 0..50 {
        b.step(30_000 + k * 100, 0.1, &idle);
    }
    assert!(
        b.walkers
            .iter()
            .all(|w| w.target.as_deref() != Some(id.as_str()))
    );
}

// ---- the running app: choice points through the real path ----

struct Chooser;
impl ghq::hq::ModelFactory for Chooser {
    fn build(&self, agent: &str, b: &ghq::spec::ModelBinding) -> Box<dyn ghq::model::ModelPort> {
        Box::new(
            ghq::model::Scripted::new(b.context_tokens, b.tool_calls)
                .labelled(&format!("chooser:{agent}"))
                .chatting(&[
                    "[the number, a colon]2: something different",
                    "[single word OK]OK",
                    "[journal entry]A fine day.",
                ]),
        )
    }
}

#[test]
fn choice_points_ask_the_model_and_record_its_reason() {
    let data = temp_dir("app");
    let places = temp_dir("places");
    let now = Arc::new(Mutex::new(0u64));
    let n2 = now.clone();
    let clock: ghq::office::Clock = Arc::new(move || *n2.lock().unwrap());
    let agents = ghq::catalog::default_rooms()
        .into_iter()
        .map(|a| (a, None))
        .collect();
    let hq = ghq::hq::Hq::start(
        agents,
        Arc::new(Chooser),
        ghq::hq::HqConfig::new(data.clone()),
        clock.clone(),
    )
    .unwrap();
    let app = ghq::server::App::new(
        hq.clone(),
        ghq::server::AppOptions {
            data_dir: data.clone(),
            places_dir: places,
            rules: LifeRules::default(),
            ms_per_hour: 60_000,
            token: None,
            check_health: false,
        },
        clock,
    );
    // Walk the clock through a building day, an hour at a time.
    let until = Instant::now() + Duration::from_secs(30);
    let mut hour = 0u64;
    loop {
        *now.lock().unwrap() = 1_000_000_000 * 60_000 / 60_000 + hour * 60_000;
        app.world_step();
        app.sim_step();
        std::thread::sleep(Duration::from_millis(30));
        let made: usize = app
            .sim
            .lock()
            .unwrap()
            .made
            .values()
            .map(|v| v.iter().filter(|m| !m.default).count())
            .sum();
        if made >= 3 || Instant::now() > until {
            break;
        }
        hour += 1;
    }
    let sim = app.sim.lock().unwrap().clone();
    let real: Vec<&ghq::sim::Made> = sim.made.values().flatten().filter(|m| !m.default).collect();
    assert!(real.len() >= 3, "{:?}", sim.made);
    assert!(
        real.iter()
            .all(|m| m.why == "something different" && m.model.starts_with("chooser:"))
    );
    assert!(
        sim.budget
            .used
            .values()
            .any(|m| m.get("choice").copied().unwrap_or(0) >= 1)
    );
    // Every choice is in the event log with its reason.
    let log = app.log.lock().unwrap();
    assert!(
        log.events
            .iter()
            .any(|e| e.kind == "choice" && e.why.as_deref() == Some("something different"))
    );
    // Rent days came round: the fund got rent, and accounts exist.
    drop(log);
    let rent = app
        .life
        .lock()
        .unwrap()
        .flows
        .get("rent")
        .copied()
        .unwrap_or(0.0);
    let days = hour / 24;
    if days >= 7 {
        assert!(rent > 0.0);
    }
    let _ = BTreeMap::<String, f64>::new();
}

#[test]
fn the_economy_holds_with_the_money_pieces() {
    let dials = ghq::dials::Dials::default();
    let reports = ghq::economy::money_check(&ghq::life::LifeRules::default(), &dials);
    for r in &reports {
        if r.tasks_per_day == 0.0 {
            // No work: the hidden stipend feeds them a little; rent goes unpaid; nobody deleted.
            assert!(r.stipend_per_day > 1.0 && r.couch_share > 0.5, "{r:?}");
            continue;
        }
        assert!(
            (0.9..=1.1).contains(&r.balance()),
            "coins out per coin in near 1: {r:?}"
        );
        if r.tasks_per_day >= 3.0 {
            assert!(r.couch_share == 0.0 && r.loans_end < 1.0, "{r:?}");
            assert!(r.savings_end <= dials.rent_weekly * 4.5, "{r:?}");
            let drift = (r.coins_end - r.coins_mid).abs() / r.coins_mid;
            assert!(drift < 0.2, "coins settle: {r:?}");
        }
    }
}
