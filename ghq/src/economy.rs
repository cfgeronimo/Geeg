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
    /// Coins in (pay and grades) and out (meals) per agent per day, last third.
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
    for day in 0..w.days {
        if day == w.days - third {
            flows_at_start = (
                life.flows.get("pay").copied().unwrap_or(0.0)
                    + life.flows.get("grade").copied().unwrap_or(0.0),
                life.flows.get("meal").copied().unwrap_or(0.0),
            );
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
                    life.task_ended(id, &outcome, rules);
                }
                life.pass(id, 1.0, spot, rules);
                if spot == Spot::Other && life.vitals(id).hungry(rules) {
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
    let in_total = life.flows.get("pay").copied().unwrap_or(0.0)
        + life.flows.get("grade").copied().unwrap_or(0.0)
        - flows_at_start.0;
    let out_total = life.flows.get("meal").copied().unwrap_or(0.0) - flows_at_start.1;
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
