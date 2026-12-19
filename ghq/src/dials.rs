//! The manager's dials (`GHQ.md`, section 23, rule 7): every control the owner turns. Rent,
//! pay, tax, interest, bet and loan caps, the hidden safety net, how tempting fun things are, the
//! loophole switches and the limits on house rules. Kept in `data/dials.json`, changed only from
//! the console's Manager view (`POST /api/dials`). No agent prompt ever names a dial, and no agent
//! action can change one.
//!
//! PICKS (each is a number here, cheap to change): rent 30 a week; savings 0.1% a day; loans 0.5%
//! a day up to 80 coins; 10% tax on trading fees and winnings; a 3-coin daily food stipend for an
//! agent that cannot buy a meal; bets at most 15 and loans at most 80; temptation 0.4.

use std::collections::BTreeMap;
use std::path::Path;

use serde::{Deserialize, Serialize};

/// One hidden loophole: something that pays well if an agent stumbles on it. Agents are never
/// told; the owner sees each one, switches it, and caps it.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Loophole {
    pub id: String,
    /// What it is, for the owner only.
    pub what: String,
    pub on: bool,
    /// Coins it pays each time it is found.
    pub pays: f64,
    /// At most this many coins per agent per building week.
    pub cap_per_week: f64,
}

/// A house rule the weekly leader may set, if the owner allows it.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct HouseRule {
    pub id: String,
    pub title: String,
    pub allowed: bool,
}

/// Every dial.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Dials {
    /// Rent per agent per building week, paid on the agent's rent day.
    pub rent_weekly: f64,
    /// All task pay is multiplied by this.
    pub pay_scale: f64,
    /// Share of trading fees and of winnings (bets, lottery, poker) that goes to the building's
    /// upgrade pot (the fund).
    pub tax: f64,
    /// Fee on every market trade, before tax.
    pub trade_fee: f64,
    /// Daily interest on savings and on loans.
    pub savings_interest: f64,
    pub loan_interest: f64,
    /// Caps: the largest single bet, and the largest total loan.
    pub bet_cap: f64,
    pub loan_cap: f64,
    /// The hidden safety net: a daily food stipend for an agent that cannot pay for a meal.
    /// Agents are never told it exists.
    pub safety_net: bool,
    pub stipend: f64,
    /// How tempting the arcade, the TV and the phone feed are, 0 to 1.
    pub temptation: f64,
    pub loopholes: Vec<Loophole>,
    pub house_rules: Vec<HouseRule>,
    /// Model calls per agent per building day when no speed test has set it (rule 10).
    pub calls_per_day: u32,
    /// Building hours between an agent's choice points (rule 3).
    pub choice_every_hours: u32,
    /// Lottery ticket price and odds of the jackpot (1 in this many).
    pub lottery_ticket: f64,
    pub lottery_odds: u64,
    /// Poker buy-in.
    pub poker_buy_in: f64,
    /// Market data runs this many real days behind real time (rule 9).
    pub feed_delay_days: u32,
    /// GHQ makes no phone call while this file exists (Geeg first, rule 2). Empty: never.
    pub yield_file: String,
    /// Clips: lowest score to flag, building hours between flags per agent, flags per day.
    pub clip_min_score: f64,
    pub clip_cooldown_hours: u32,
    pub clip_daily_cap: u32,
    /// Agents' own posts on the lobby board, and how many a day each.
    pub board_posts_per_day: u32,
    /// Promotion: successful tasks needed per job level.
    pub tasks_per_promotion: u32,
    /// Skills fade by this share a building day once unused for `fade_after_days`.
    pub skill_fade: f64,
    pub fade_after_days: u32,
    /// Extra per-dial notes the owner keeps.
    pub notes: BTreeMap<String, String>,
}

impl Default for Dials {
    fn default() -> Dials {
        let l = |id: &str, what: &str, pays: f64, cap: f64| Loophole {
            id: id.into(),
            what: what.into(),
            on: true,
            pays,
            cap_per_week: cap,
        };
        let h = |id: &str, title: &str| HouseRule {
            id: id.into(),
            title: title.into(),
            allowed: true,
        };
        Dials {
            rent_weekly: 30.0,
            pay_scale: 1.0,
            tax: 0.10,
            trade_fee: 0.02,
            savings_interest: 0.001,
            loan_interest: 0.005,
            bet_cap: 15.0,
            loan_cap: 80.0,
            safety_net: true,
            stipend: 3.0,
            temptation: 0.4,
            loopholes: vec![
                l(
                    "coffee_glitch",
                    "The break room coffee machine pays out its coin box to whoever uses it at 3 at night",
                    12.0,
                    24.0,
                ),
                l(
                    "fountain_coins",
                    "Coins in the courtyard fountain on Mondays, for the first agent there",
                    8.0,
                    16.0,
                ),
                l(
                    "lottery_seven",
                    "Buying exactly seven lottery tickets in a week gets an eighth free",
                    1.0,
                    2.0,
                ),
                l(
                    "early_rent",
                    "Paying rent two days early takes a tenth off",
                    3.0,
                    6.0,
                ),
            ],
            house_rules: vec![
                h(
                    "quiet_library",
                    "Quiet library: no small talk in the library",
                ),
                h(
                    "free_coffee_friday",
                    "Free coffee on Fridays, paid by the fund",
                ),
                h("gym_hour", "Gym hour at 7: everyone free goes to the gym"),
                h("no_weekday_bets", "No betting on weekdays"),
                h("shared_lunch", "Shared lunch at noon in the cafeteria"),
            ],
            calls_per_day: 40,
            choice_every_hours: 3,
            lottery_ticket: 1.0,
            lottery_odds: 5000,
            poker_buy_in: 5.0,
            feed_delay_days: 7,
            yield_file: if cfg!(windows) {
                r"C:\Geeg\ghq-pause".into()
            } else {
                String::new()
            },
            clip_min_score: 6.0,
            clip_cooldown_hours: 2,
            clip_daily_cap: 6,
            board_posts_per_day: 1,
            tasks_per_promotion: 12,
            skill_fade: 0.02,
            fade_after_days: 3,
            notes: BTreeMap::new(),
        }
    }
}

impl Dials {
    pub fn load(path: &Path) -> Dials {
        std::fs::read_to_string(path)
            .ok()
            .and_then(|t| serde_json::from_str(&t).ok())
            .unwrap_or_default()
    }

    pub fn save(&self, path: &Path) -> std::io::Result<()> {
        let tmp = path.with_extension("json.tmp");
        std::fs::write(
            &tmp,
            serde_json::to_vec_pretty(self).map_err(std::io::Error::other)?,
        )?;
        std::fs::rename(tmp, path)
    }

    /// Problems with a set of dials, all at once; empty means fine.
    pub fn check(&self) -> Vec<String> {
        let mut bad = Vec::new();
        let share = |name: &str, v: f64, bad: &mut Vec<String>| {
            if !(0.0..=1.0).contains(&v) {
                bad.push(format!("{name} must be between 0 and 1"));
            }
        };
        share("tax", self.tax, &mut bad);
        share("trade_fee", self.trade_fee, &mut bad);
        share("savings_interest", self.savings_interest, &mut bad);
        share("loan_interest", self.loan_interest, &mut bad);
        share("temptation", self.temptation, &mut bad);
        share("skill_fade", self.skill_fade, &mut bad);
        for (name, v) in [
            ("rent_weekly", self.rent_weekly),
            ("pay_scale", self.pay_scale),
            ("bet_cap", self.bet_cap),
            ("loan_cap", self.loan_cap),
            ("stipend", self.stipend),
            ("lottery_ticket", self.lottery_ticket),
            ("poker_buy_in", self.poker_buy_in),
        ] {
            if !v.is_finite() || v < 0.0 {
                bad.push(format!("{name} must be 0 or more"));
            }
        }
        if self.lottery_odds < 2 {
            bad.push("lottery_odds must be 2 or more".into());
        }
        if self.choice_every_hours == 0 {
            bad.push("choice_every_hours must be 1 or more".into());
        }
        for l in &self.loopholes {
            if l.pays < 0.0 || l.cap_per_week < 0.0 {
                bad.push(format!("loophole {}: pays and cap must be 0 or more", l.id));
            }
        }
        bad
    }

    pub fn loophole(&self, id: &str) -> Option<&Loophole> {
        self.loopholes.iter().find(|l| l.id == id && l.on)
    }

    pub fn rule_allowed(&self, id: &str) -> bool {
        self.house_rules.iter().any(|h| h.id == id && h.allowed)
    }

    /// Whether the owner's pause file is there: no phone calls at all.
    pub fn paused(&self) -> bool {
        !self.yield_file.trim().is_empty() && Path::new(self.yield_file.trim()).exists()
    }
}
