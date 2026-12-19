//! A check that the economy holds: many building days of life at zero tokens, run with the real
//! rules (`life`) and a made-up stream of tasks (`GHQ.md`, section 12).
//!
//! What "stable" means here, to the owner's real-life standard: coins coming in and going out
//! balance over time at any steady workload, so savings settle at a level set by the work rather
//! than growing without end or draining away. Single agents can still struggle: with little work
//! an agent runs out of coins and goes hungry. With the money pieces on (`Workload::money`,
//! clean list rule 8) the run adds weekly rent to the fund, the bank (savings, loans, interest),
//! the hidden food stipend, loopholes, surprise bills, breakdowns and repairs, the weekly
//! lottery and poker night, and a market on a seeded random walk. Agents' money choices follow a
//! fixed simple habit here, since the real ones come from each agent's own model.
//!
//! Ideas (no code) from EVE Online's monthly economic reports: count every faucet (coins in)
//! and sink (coins out) by kind and watch the balance. Here those are `Life::flows`.

use std::collections::BTreeMap;

use crate::bank::{Bank, rent_in_days};
use crate::dials::Dials;
use crate::games::Games;
use crate::life::{Life, LifeRules, Spot};
use crate::model::Usage;
use crate::office::{Outcome, Status};

/// One workload to simulate.
#[derive(Clone, Copy, Debug)]
pub struct Workload {
    pub agents: usize,
    pub days: u32,
    /// Asked-for tasks per agent per building day, on average.
    pub tasks_per_day: f64,
    /// Share of tasks that succeed.
    pub success: f64,
    pub seed: u64,
    /// Rent, the bank, the stipend, loopholes, bills, games and the market (`dials`).
    pub money: bool,
}

/// What a run shows, from its last third of days (after it has settled).
#[derive(Clone, Debug)]
pub struct Report {
    pub tasks_per_day: f64,
    /// Mean coins per agent: at the end of the middle third, and at the end.
    pub coins_mid: f64,
    pub coins_end: f64,
    pub coins_min_end: f64,
    pub coins_max_end: f64,
    /// Coins made (faucets) and destroyed (sinks) per agent per day, last third, counting the
    /// fund: everything in the `market` table.
    pub in_per_day: f64,
    pub out_per_day: f64,
    /// Share of agent-hours spent hungry, and starving, last third.
    pub hungry_share: f64,
    pub starving_share: f64,
    pub fund_end: f64,
    /// Money pieces, last third: mean savings and loans per agent at the end, share of
    /// agent-days on the couch (rent owed), furniture pieces sold to pay what was owed, and
    /// stipend coins per agent per day.
    pub savings_end: f64,
    pub loans_end: f64,
    pub couch_share: f64,
    pub furniture_sold: u32,
    pub stipend_per_day: f64,
}

impl Report {
    /// Coins out for every coin in, last third. Near 1 means balanced.
    pub fn balance(&self) -> f64 {
        if self.in_per_day <= 0.0 {
            0.0
        } else {
            self.out_per_day / self.in_per_day
        }
    }
}

/// A small, fixed random stream, so every run of the same workload gives the same numbers.
struct Rng(u64);
impl Rng {
    fn next(&mut self) -> f64 {
        self.0 = self
            .0
            .wrapping_mul(6_364_136_223_846_793_005)
            .wrapping_add(1_442_695_040_888_963_407);
        (self.0 >> 11) as f64 / (1u64 << 53) as f64
    }
}

const KINDS: &[&str] = &[
    "coding",
    "reasoning",
    "testing",
    "reading",
    "quick",
    "data",
    "math",
    "review",
];

/// Runs the rules for `w.days` building days, an hour at a time, with default dials.
pub fn simulate(rules: &LifeRules, w: Workload) -> Report {
    simulate_with(rules, &Dials::default(), w)
}

/// Runs the rules and these dials for `w.days` building days, an hour at a time.
pub fn simulate_with(rules: &LifeRules, dials: &Dials, w: Workload) -> Report {
    let mut bank = Bank::default();
    let mut games = Games::default();
    let symbols = ["AAPL", "MSFT", "SPY", "BTC/USD", "ETH/USD"];
    let mut prices: BTreeMap<String, f64> =
        symbols.iter().map(|s| (s.to_string(), 100.0)).collect();
    let mut bought_day: BTreeMap<(String, String), u32> = BTreeMap::new();
    let (mut couch_days, mut sold_n, mut stipend_mid) = (0u64, 0u32, 0.0);
    let mut life = Life::default();
    let mut rng = Rng(w.seed);
    let ids: Vec<String> = (0..w.agents).map(|i| format!("a{i}")).collect();
    for id in &ids {
        life.vitals(id);
    }
    let third = (w.days / 3).max(1);
    let (mut coins_mid, mut hungry, mut starving, mut hours) = (0.0, 0u64, 0u64, 0u64);
    let mut flows_at_start = (0.0, 0.0);
    let start = crate::world::Date {
        year: 2027,
        month: 1,
        day: 1,
    };
    let mut owned_n = 0usize;
    for day in 0..w.days {
        let date = start.plus_days(i64::from(day));
        let rush = rng.next() < 0.10;
        life.upkeep(rules);
        if w.money {
            sold_n += money_day(
                &mut life,
                &mut bank,
                &mut games,
                &mut prices,
                &mut bought_day,
                &ids,
                u64::from(day),
                rules,
                dials,
                &mut rng,
            );
            if day >= w.days - third {
                couch_days += ids.iter().filter(|i| bank.account_of(i).evicted).count() as u64;
            }
        }
        // Holidays: the fund pays a feast and a bonus.
        if let Some(h) = date.holiday() {
            life.holiday(&ids, h, rules);
        }
        // A sports event every other day; half the agents' picks win.
        if day % 2 == 0 {
            let event = crate::market::SportsEvent {
                id: format!("e{day}"),
                title: "a match".into(),
                options: vec!["home".into(), "away".into()],
                result: None,
            };
            for id in &ids {
                if let Some(stake) = life.bet_stake(id, rules) {
                    let pick = (rng.next() * 2.0) as usize % 2;
                    life.place_bet(id, &event, pick, stake);
                }
            }
            let done = crate::market::SportsEvent {
                result: Some((rng.next() * 2.0) as usize % 2),
                ..event
            };
            life.settle(&done, rules);
        }
        // Shopping once a day; a visit to a built place a third of days.
        for (n, id) in ids.iter().enumerate() {
            if let Some(kind) = life.shop_choice(id, rules, rng.0.wrapping_add(n as u64)) {
                owned_n += 1;
                life.bought(
                    id,
                    &format!("room-{id}/{kind}-bought-{owned_n}"),
                    &kind,
                    rules,
                );
            }
            if rng.next() < 0.33 {
                life.ticket(id, "park", 5.0);
            }
            // Birthdays: each agent has one a year; two friends give presents.
            if (crate::world::seed(id) % 365) as u32 == day % 365 {
                for f in ids.iter().filter(|f| *f != id).take(2) {
                    life.gift(f, id, rules.market.birthday_gift);
                }
            }
        }
        if day == w.days - third {
            let (f, s) = life.faucets_and_sinks();
            flows_at_start = (f, s);
            coins_mid = ids.iter().map(|i| life.vitals(i).coins).sum::<f64>() / w.agents as f64;
            stipend_mid = life.flows.get("stipend").copied().unwrap_or(0.0);
        }
        for hour in 0..24u32 {
            for (n, id) in ids.iter().enumerate() {
                // Each agent sleeps 8 hours of its own day, offset as in the building.
                let own = (hour + n as u32 * 3) % 24;
                let spot = if !(7..23).contains(&own) {
                    Spot::Bed
                } else {
                    Spot::Other
                };
                if spot == Spot::Other && rng.next() < w.tasks_per_day / 16.0 {
                    let turns = 2 + (rng.next() * 10.0) as u32;
                    let ok = rng.next() < w.success;
                    let outcome = Outcome {
                        task: String::new(),
                        room: id.clone(),
                        model: String::new(),
                        status: if ok {
                            Status::Succeeded
                        } else {
                            Status::Failed
                        },
                        summary: String::new(),
                        artifacts: vec![],
                        turns,
                        usage: Usage::default(),
                        started_ms: 0,
                        ended_ms: 0,
                        kind: KINDS[(rng.next() * KINDS.len() as f64) as usize % KINDS.len()]
                            .into(),
                        handoffs: vec![],
                    };
                    // A fifth of tasks are parts of another agent's job: the hirer pays.
                    if rng.next() < 0.2 {
                        let hirer = &ids[(n + 1) % ids.len()];
                        life.hire_paid(hirer, id, &outcome, rules);
                    } else {
                        let scale = if w.money { dials.pay_scale } else { 1.0 };
                        let factor = scale * if rush { rules.market.rush_factor } else { 1.0 };
                        life.task_ended_at(id, &outcome, rules, factor);
                    }
                }
                life.pass(id, 1.0, spot, rules);
                if spot == Spot::Other
                    && life.vitals(id).hungry(rules)
                    && !life.eat(id, rules)
                    && life.sell_back(id, rules).is_some()
                {
                    life.eat(id, rules);
                }
                if day >= w.days - third {
                    hours += 1;
                    let v = life.vitals(id);
                    if v.hungry(rules) {
                        hungry += 1;
                    }
                    if v.hunger >= rules.starving_at {
                        starving += 1;
                    }
                }
            }
            life.news.clear();
        }
    }
    let coins: Vec<f64> = ids.iter().map(|i| life.vitals(i).coins).collect();
    let (f, s) = life.faucets_and_sinks();
    let in_total = f - flows_at_start.0;
    let out_total = s - flows_at_start.1;
    let per = (w.agents as f64 * f64::from(third)).max(1.0);
    Report {
        tasks_per_day: w.tasks_per_day,
        coins_mid,
        coins_end: coins.iter().sum::<f64>() / coins.len().max(1) as f64,
        coins_min_end: coins.iter().copied().fold(f64::INFINITY, f64::min),
        coins_max_end: coins.iter().copied().fold(0.0, f64::max),
        in_per_day: in_total / per,
        out_per_day: out_total / per,
        hungry_share: hungry as f64 / hours.max(1) as f64,
        starving_share: starving as f64 / hours.max(1) as f64,
        fund_end: life.fund,
        savings_end: ids.iter().map(|i| bank.account_of(i).savings).sum::<f64>() / w.agents as f64,
        loans_end: ids.iter().map(|i| bank.account_of(i).loan).sum::<f64>() / w.agents as f64,
        couch_share: couch_days as f64 / per,
        furniture_sold: sold_n,
        stipend_per_day: (life.flows.get("stipend").copied().unwrap_or(0.0) - stipend_mid) / per,
    }
}

/// One building day of the money pieces, with a fixed simple habit standing in for each
/// agent's own choices. Returns furniture pieces sold to pay what was owed.
#[allow(clippy::too_many_arguments)]
fn money_day(
    life: &mut Life,
    bank: &mut Bank,
    games: &mut Games,
    prices: &mut BTreeMap<String, f64>,
    bought_day: &mut BTreeMap<(String, String), u32>,
    ids: &[String],
    day: u64,
    rules: &LifeRules,
    dials: &Dials,
    rng: &mut Rng,
) -> u32 {
    let mut sold = 0u32;
    bank.daily(day, life, rules, dials);
    // The market: each price takes a step of up to 3% either way, no drift.
    for p in prices.values_mut() {
        *p = (*p * (1.0 + (rng.next() - 0.5) * 0.06)).max(1.0);
    }
    let week = day / 7;
    for id in ids {
        // Rent day, or paying two or more days early now and then (the early-rent loophole).
        let ahead = rent_in_days(id, day);
        if ahead == 0 {
            sold += bank.charge_rent(id, day, life, rules, dials).len() as u32;
        } else if ahead >= 2 && rng.next() < 0.05 {
            bank.pay_rent_early(id, day, life, rules, dials);
        }
        // Habit: keep two weeks' rent in hand, repay loans first, then save a fifth of anything
        // above it until savings hold four weeks' rent (a rainy-day pot, not a hoard); withdraw
        // when short of a week's rent.
        let coins = life.vitals(id).coins;
        let keep = dials.rent_weekly * 2.0;
        let loan = bank.account_of(id).loan;
        let room = (dials.rent_weekly * 4.0 - bank.account_of(id).savings).max(0.0);
        if coins > keep {
            if loan > 0.0 {
                bank.repay(id, (coins - keep).min(loan), life);
            } else if room > 0.0 {
                bank.save(id, ((coins - keep) * 0.2).min(room).floor(), life);
            }
        } else if coins < dials.rent_weekly && ahead <= 1 {
            let need = dials.rent_weekly - coins;
            bank.withdraw(id, need, life);
        }
        // Loopholes come across now and then.
        for (l, chance) in [
            ("coffee_glitch", 0.04),
            ("fountain_coins", 0.04),
            ("lottery_seven", 0.01),
        ] {
            if rng.next() < chance {
                bank.loophole(id, l, day, life, dials);
            }
        }
        // A surprise bill now and then (3.5% a day), 5 to 20 coins.
        if rng.next() < 0.035 {
            let amount = 5.0 + (rng.next() * 15.0).round();
            sold += bank.bill(id, "a bill", amount, life, rules, dials).len() as u32;
        }
        // The market: one in ten days an agent with spare coins buys 10 coins of something,
        // and sells what it has held ten days.
        let spare = life.vitals(id).coins - keep;
        if spare > 20.0 && rng.next() < 0.1 {
            let sym = prices.keys().nth((rng.next() * 5.0) as usize % 5).cloned();
            if let Some(sym) = sym {
                let price = prices[&sym];
                if bank.buy(id, &sym, 10.0, price, life, dials) {
                    bought_day.insert((id.clone(), sym), day as u32);
                }
            }
        }
        let held: Vec<String> = bank.account_of(id).holdings.keys().cloned().collect();
        for sym in held {
            let since = bought_day
                .get(&(id.clone(), sym.clone()))
                .copied()
                .unwrap_or(0);
            if day as u32 >= since + 10 {
                bank.sell(id, &sym, prices[&sym], life, dials);
            }
        }
    }
    // Breakdowns: on three days in ten something breaks; an agent fixes it for 6 coins from the
    // fund on most days, otherwise the contractor charges the fund 15.
    if rng.next() < 0.3 {
        if rng.next() < 0.7 {
            let fixer = &ids[(rng.next() * ids.len() as f64) as usize % ids.len()];
            let pay = 6.0f64.min(life.fund.max(0.0));
            life.fund -= pay;
            life.vitals(fixer).coins += pay;
            *life.flows.entry("repair".into()).or_default() += pay;
        } else {
            let cost = 15.0f64.min(life.fund.max(0.0));
            life.fund -= cost;
            *life.flows.entry("contractor".into()).or_default() += cost;
        }
    }
    match day % 7 {
        // Friday: poker night for those with three buy-ins in hand, careful or bold.
        5 => {
            for (n, id) in ids.iter().enumerate() {
                if life.vitals(id).coins >= dials.poker_buy_in * 3.0 && rng.next() < 0.5 {
                    games.poker_styles.insert(id.clone(), n % 2 == 0);
                }
            }
            games.poker(week, dials.poker_buy_in, dials.tax, life);
        }
        // Saturday: a third of agents buy a ticket or two; the draw.
        6 => {
            for id in ids {
                if rng.next() < 0.33 && life.vitals(id).coins > dials.rent_weekly {
                    let n = 1 + (rng.next() * 2.0) as u32;
                    games.buy_tickets(id, n, dials.lottery_ticket, life);
                }
            }
            games.draw(week, dials.lottery_odds, dials.tax, life);
        }
        _ => {}
    }
    sold
}

/// The standard check: eight agents for 120 building days at several workloads, with or
/// without the money pieces.
pub fn standard_check(rules: &LifeRules) -> Vec<Report> {
    check_with(rules, &Dials::default(), false)
}

/// The standard check with the money pieces on, at these dials.
pub fn money_check(rules: &LifeRules, dials: &Dials) -> Vec<Report> {
    check_with(rules, dials, true)
}

fn check_with(rules: &LifeRules, dials: &Dials, money: bool) -> Vec<Report> {
    [0.0, 1.0, 3.0, 6.0, 12.0]
        .into_iter()
        .map(|t| {
            simulate_with(
                rules,
                dials,
                Workload {
                    agents: 8,
                    days: 120,
                    tasks_per_day: t,
                    success: 0.85,
                    seed: 7,
                    money,
                },
            )
        })
        .collect()
}

/// The check as a Markdown table, for `ghq economy` and the docs.
pub fn markdown(reports: &[Report]) -> String {
    let mut out = String::from(
        "| Tasks per agent per day | Coins in per day | Coins out per day | Out per coin in | Mean coins, day 80 | Mean coins, day 120 | Poorest | Richest | Hungry hours | Starving hours | Fund |\n|---|---|---|---|---|---|---|---|---|---|---|\n",
    );
    for r in reports {
        out.push_str(&format!(
            "| {} | {:.1} | {:.1} | {:.2} | {:.0} | {:.0} | {:.0} | {:.0} | {:.0}% | {:.0}% | {:.0} |\n",
            r.tasks_per_day,
            r.in_per_day,
            r.out_per_day,
            r.balance(),
            r.coins_mid,
            r.coins_end,
            r.coins_min_end,
            r.coins_max_end,
            r.hungry_share * 100.0,
            r.starving_share * 100.0,
            r.fund_end
        ));
    }
    out
}

/// The money check as a Markdown table: the standard columns plus the money pieces.
pub fn money_markdown(reports: &[Report]) -> String {
    let mut out = String::from(
        "| Tasks per agent per day | Coins in per day | Coins out per day | Out per coin in | Mean coins, day 80 | Mean coins, day 120 | Poorest | Richest | Savings | Loans | Couch days | Furniture sold | Stipend per day | Hungry hours | Fund |\n|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|\n",
    );
    for r in reports {
        out.push_str(&format!(
            "| {} | {:.1} | {:.1} | {:.2} | {:.0} | {:.0} | {:.0} | {:.0} | {:.0} | {:.0} | {:.0}% | {} | {:.2} | {:.0}% | {:.0} |\n",
            r.tasks_per_day,
            r.in_per_day,
            r.out_per_day,
            r.balance(),
            r.coins_mid,
            r.coins_end,
            r.coins_min_end,
            r.coins_max_end,
            r.savings_end,
            r.loans_end,
            r.couch_share * 100.0,
            r.furniture_sold,
            r.stipend_per_day,
            r.hungry_share * 100.0,
            r.fund_end
        ));
    }
    out
}
