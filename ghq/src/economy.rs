//! A check that the economy holds: many building days of life at zero tokens, run with the real
//! rules (`life`) and a made-up stream of tasks (`GHQ.md`, section 12).
//!
//! What "stable" means here, to the owner's real-life standard: coins coming in and going out
//! balance over time at any steady workload, so savings settle at a level set by the work rather
//! than growing without end or draining away. Single agents can still struggle: with little work
//! an agent runs out of coins and goes hungry, and there is no safety net.
//!
//! Ideas (no code) from EVE Online's monthly economic reports: count every faucet (coins in)
//! and sink (coins out) by kind and watch the balance. Here those are `Life::flows`.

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

/// Runs the rules for `w.days` building days, an hour at a time.
pub fn simulate(rules: &LifeRules, w: Workload) -> Report {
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
                        let factor = if rush { rules.market.rush_factor } else { 1.0 };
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
    }
}

/// The standard check: eight agents for 120 building days at several workloads.
pub fn standard_check(rules: &LifeRules) -> Vec<Report> {
    [0.0, 1.0, 3.0, 6.0, 12.0]
        .into_iter()
        .map(|t| {
            simulate(
                rules,
                Workload {
                    agents: 8,
                    days: 120,
                    tasks_per_day: t,
                    success: 0.85,
                    seed: 7,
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
