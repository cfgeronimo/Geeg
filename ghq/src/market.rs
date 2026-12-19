//! The market: every way to earn and spend beyond task pay and meals (`GHQ.md`, section 12).
//! All of it is bookkeeping in the app at zero tokens; every number is in `catalog/life.json`
//! under `market`.
//!
//! Where coins come from and go (the economy's faucets, sinks and transfers):
//!
//! | Kind | From | To | What |
//! |---|---|---|---|
//! | `pay` | outside | agent | an asked-for task that worked (faucet) |
//! | `rush` | outside | agent | the extra on a rush job (faucet) |
//! | `grade` | outside | agent | the owner's stars (faucet, or sink when below 3) |
//! | `resale` | outside | agent | selling decor back to the shop (faucet) |
//! | `hire` | agent | agent | paying another agent for its part of a job |
//! | `gift` | agent | agent | birthday presents |
//! | `bet_win` | agents' pool | agent | winnings, from the losers' stakes |
//! | `fund_tax` | pay | fund | the fund's share of pay |
//! | `ticket` | agent | fund | entry to a built place |
//! | `bet_cut` | agents' pool | fund | the house's cut of every pool |
//! | `holiday_bonus` | fund | agent | a holiday gift from the fund |
//! | `holiday_feast` | fund | outside | the fund pays for a holiday meal (sink) |
//! | `meal` | agent | outside | food (sink) |
//! | `shop` | agent | outside | decor for the agent's room (sink) |
//! | `fund_spend` | fund | outside | the owner building (sink) |
//!
//! PICKS: betting is pari-mutuel among the agents (the winners share the losers' stakes, less a
//! house cut to the fund), so betting moves coins but never makes them; play coins only, never
//! money. Results come from a local file (`data/sports.json`) because no free, license-clean
//! live scores feed was found to rely on; a fetcher can fill that file later.

use std::collections::BTreeMap;
use std::path::Path;

use serde::{Deserialize, Serialize};

use crate::life::{Life, LifeRules};
use crate::office::Outcome;

/// Every market number, in `life.json` under `market`.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct MarketRules {
    /// A hired agent is paid this share of what its part of the job would pay, by the agent that
    /// hired it (pick: 0.6, so hiring costs less than doing it, and the work still pays).
    pub hire_share: f64,
    /// The decor shop: item kind to price.
    pub shop: BTreeMap<String, f64>,
    /// An agent shops only with at least this many coins, and spends at most this share of them
    /// on one item, at most once a building day.
    pub shop_comfort: f64,
    pub shop_share: f64,
    /// Selling decor back pays this share of its price. An agent that cannot pay for a meal sells
    /// its newest piece first.
    pub resale_share: f64,
    /// Ticket price for a built place whose design gives none.
    pub ticket: f64,
    /// Bets: only with at least `bet_comfort` coins; the stake is `bet_share` of coins, at most
    /// `bet_max`; the fund keeps `bet_cut` of every pool.
    pub bet_comfort: f64,
    pub bet_share: f64,
    pub bet_max: f64,
    pub bet_cut: f64,
    /// Each agent at a friend's birthday gives this much (if it can).
    pub birthday_gift: f64,
    /// On a holiday the fund gives each agent this much and pays one meal each, if it holds it.
    pub holiday_bonus: f64,
    /// A rush job's pay is multiplied by this.
    pub rush_factor: f64,
    /// Building upkeep (power, cleaning, repairs): this share of the fund is spent each day and
    /// leaves the economy (pick: 0.03, so the fund settles near 33 days of what flows into it
    /// instead of piling up; a real building's running costs grow with what it holds).
    pub upkeep_share: f64,
}

impl Default for MarketRules {
    fn default() -> MarketRules {
        let shop = [
            ("plant", 12.0),
            ("lamp", 15.0),
            ("rug", 20.0),
            ("painting", 30.0),
            ("record_player", 45.0),
            ("aquarium", 60.0),
        ]
        .into_iter()
        .map(|(k, v)| (k.to_owned(), v))
        .collect();
        MarketRules {
            hire_share: 0.6,
            shop,
            shop_comfort: 60.0,
            shop_share: 0.25,
            resale_share: 0.5,
            ticket: 3.0,
            bet_comfort: 40.0,
            bet_share: 0.05,
            bet_max: 15.0,
            bet_cut: 0.1,
            birthday_gift: 3.0,
            holiday_bonus: 4.0,
            rush_factor: 1.5,
            upkeep_share: 0.03,
        }
    }
}

/// One open bet.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Bet {
    pub agent: String,
    pub event: String,
    pub pick: usize,
    pub stake: f64,
}

/// A sports event agents can bet on, from `data/sports.json`.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct SportsEvent {
    pub id: String,
    pub title: String,
    pub options: Vec<String>,
    /// Index into `options` once the result is in.
    #[serde(default)]
    pub result: Option<usize>,
}

/// The sports events file. Missing or broken means no events: betting simply waits.
pub fn load_sports(path: &Path) -> Vec<SportsEvent> {
    std::fs::read_to_string(path)
        .ok()
        .and_then(|t| serde_json::from_str(&t).ok())
        .unwrap_or_default()
}

fn round(v: f64) -> f64 {
    (v * 100.0).round() / 100.0
}

impl Life {
    fn flow(&mut self, kind: &str, amount: f64) {
        *self.flows.entry(kind.to_owned()).or_default() += amount;
    }

    /// The hirer pays the hired agent for a part of a job that worked. Paid from the hirer's own
    /// coins, as far as they go. Returns what was paid.
    pub fn hire_paid(
        &mut self,
        hirer: &str,
        worker: &str,
        part: &Outcome,
        rules: &LifeRules,
    ) -> f64 {
        let owed = round(rules.pay(part) * rules.market.hire_share);
        let paid = owed.min(self.vitals(hirer).coins).max(0.0);
        if paid <= 0.0 {
            return 0.0;
        }
        self.vitals(hirer).coins -= paid;
        let w = self.vitals(worker);
        w.coins += paid;
        w.earned += paid;
        self.flow("hire", paid);
        self.news.push((
            worker.to_owned(),
            "hired",
            format!("was paid {paid:.1} coins by {hirer} for its part of a job"),
        ));
        self.news.push((
            hirer.to_owned(),
            "hired",
            format!("paid {worker} {paid:.1} coins for help"),
        ));
        paid
    }

    /// What the agent would buy today, if anything: the dearest item it does not own yet that
    /// costs at most its shopping share. `taste` turns the choice among equals.
    pub fn shop_choice(&mut self, agent: &str, rules: &LifeRules, taste: u64) -> Option<String> {
        let m = &rules.market;
        let v = self.vitals(agent).clone();
        if v.coins < m.shop_comfort {
            return None;
        }
        let budget = v.coins * m.shop_share;
        let owned_kinds: Vec<&str> = v
            .owned
            .iter()
            .filter_map(|id| id.rsplit('/').next())
            .filter_map(|k| k.split("-bought-").next())
            .collect();
        let mut affordable: Vec<(&String, &f64)> = m
            .shop
            .iter()
            .filter(|(k, p)| **p <= budget && !owned_kinds.contains(&k.as_str()))
            .collect();
        if affordable.is_empty() {
            return None;
        }
        affordable.sort_by(|a, b| b.1.total_cmp(a.1));
        let top = affordable.len().min(2);
        Some(affordable[(taste as usize) % top].0.clone())
    }

    /// The agent buys a piece of decor, now placed as `object_id` in its room.
    pub fn bought(&mut self, agent: &str, object_id: &str, kind: &str, rules: &LifeRules) -> bool {
        let Some(price) = rules.market.shop.get(kind).copied() else {
            return false;
        };
        let v = self.vitals(agent);
        if v.coins + 1e-9 < price {
            return false;
        }
        v.coins -= price;
        v.owned.push(object_id.to_owned());
        self.flow("shop", price);
        self.news.push((
            agent.to_owned(),
            "bought",
            format!(
                "bought a {} for its room ({price:.0} coins)",
                kind.replace('_', " ")
            ),
        ));
        true
    }

    /// The agent sells its newest piece of decor back. Returns the object to take out.
    pub fn sell_back(&mut self, agent: &str, rules: &LifeRules) -> Option<String> {
        let id = self.vitals(agent).owned.pop()?;
        let kind = id
            .rsplit('/')
            .next()
            .and_then(|k| k.split("-bought-").next())
            .unwrap_or("");
        let price = rules.market.shop.get(kind).copied().unwrap_or(0.0);
        let back = round(price * rules.market.resale_share);
        self.vitals(agent).coins += back;
        self.flow("resale", back);
        self.news.push((
            agent.to_owned(),
            "sold",
            format!(
                "sold its {} back to the shop for {back:.1} coins",
                kind.replace('_', " ")
            ),
        ));
        Some(id)
    }

    /// A ticket into a built place, paid to the fund. False if the agent cannot pay.
    pub fn ticket(&mut self, agent: &str, place: &str, price: f64) -> bool {
        let v = self.vitals(agent);
        if v.coins + 1e-9 < price {
            self.news.push((
                agent.to_owned(),
                "turned_away",
                format!("could not afford the ticket to the {place}"),
            ));
            return false;
        }
        v.coins -= price;
        self.fund += price;
        self.flow("ticket", price);
        true
    }

    /// The agent's stake on an event, if it bets at all.
    pub fn bet_stake(&mut self, agent: &str, rules: &LifeRules) -> Option<f64> {
        let m = &rules.market;
        let coins = self.vitals(agent).coins;
        (coins >= m.bet_comfort).then(|| round((coins * m.bet_share).min(m.bet_max)))
    }

    pub fn place_bet(&mut self, agent: &str, event: &SportsEvent, pick: usize, stake: f64) -> bool {
        if pick >= event.options.len()
            || self
                .bets
                .iter()
                .any(|b| b.agent == agent && b.event == event.id)
        {
            return false;
        }
        let v = self.vitals(agent);
        if stake <= 0.0 || v.coins + 1e-9 < stake {
            return false;
        }
        v.coins -= stake;
        self.bets.push(Bet {
            agent: agent.to_owned(),
            event: event.id.clone(),
            pick,
            stake,
        });
        self.news.push((
            agent.to_owned(),
            "bet",
            format!(
                "bet {stake:.1} play coins on {} ({})",
                event.options[pick], event.title
            ),
        ));
        true
    }

    /// Settles every bet on an event with a result: winners share the pool by stake, less the
    /// fund's cut. With no winner the pool goes to the fund.
    pub fn settle(&mut self, event: &SportsEvent, rules: &LifeRules) {
        let Some(result) = event.result else {
            return;
        };
        let (mine, rest): (Vec<Bet>, Vec<Bet>) = std::mem::take(&mut self.bets)
            .into_iter()
            .partition(|b| b.event == event.id);
        self.bets = rest;
        if mine.is_empty() {
            return;
        }
        let pool: f64 = mine.iter().map(|b| b.stake).sum();
        let winning: f64 = mine
            .iter()
            .filter(|b| b.pick == result)
            .map(|b| b.stake)
            .sum();
        let cut = if winning > 0.0 {
            round(pool * rules.market.bet_cut)
        } else {
            pool
        };
        self.fund += cut;
        self.flow("bet_cut", cut);
        for b in &mine {
            if b.pick == result && winning > 0.0 {
                let win = round((pool - cut) * b.stake / winning);
                self.vitals(&b.agent).coins += win;
                self.flow("bet_win", win);
                self.news.push((
                    b.agent.clone(),
                    "bet",
                    format!("won {win:.1} play coins on {}", event.title),
                ));
            } else {
                self.news.push((
                    b.agent.clone(),
                    "bet",
                    format!("lost {:.1} play coins on {}", b.stake, event.title),
                ));
            }
        }
    }

    /// One agent gives another a present, as far as its coins go.
    pub fn gift(&mut self, from: &str, to: &str, amount: f64) -> f64 {
        let given = amount.min(self.vitals(from).coins).max(0.0);
        if given <= 0.0 {
            return 0.0;
        }
        self.vitals(from).coins -= given;
        self.vitals(to).coins += given;
        self.flow("gift", given);
        self.news.push((
            to.to_owned(),
            "gift",
            format!("got a {given:.0}-coin present from {from}"),
        ));
        given
    }

    /// A holiday: the fund pays everyone a meal and a bonus, as far as it holds.
    pub fn holiday(&mut self, agents: &[String], name: &str, rules: &LifeRules) {
        for a in agents {
            let feast = rules.meal_price.min(self.fund);
            self.fund -= feast;
            self.flow("holiday_feast", feast);
            if feast > 0.0 {
                let fills = rules.meal_fills;
                let v = self.vitals(a);
                v.hunger = (v.hunger - fills).max(0.0);
            }
            let bonus = rules.market.holiday_bonus.min(self.fund);
            self.fund -= bonus;
            self.flow("holiday_bonus", bonus);
            self.vitals(a).coins += bonus;
            self.news.push((
                a.clone(),
                "holiday",
                format!("celebrated {name}: a feast and {bonus:.0} coins from the fund"),
            ));
        }
    }

    /// Coins made from nothing (faucets) and destroyed (sinks), so far.
    /// A day's building upkeep, paid from the fund. Returns what was spent.
    pub fn upkeep(&mut self, rules: &LifeRules) -> f64 {
        let cost = round(self.fund.max(0.0) * rules.market.upkeep_share);
        if cost > 0.0 {
            self.fund -= cost;
            self.flow("upkeep", cost);
        }
        cost
    }

    pub fn faucets_and_sinks(&self) -> (f64, f64) {
        let get = |k: &str| self.flows.get(k).copied().unwrap_or(0.0);
        let grade = get("grade");
        (
            get("pay")
                + get("fund_tax")
                + get("rush")
                + get("resale")
                + grade.max(0.0)
                // The money pieces (clean list): coins the bank or the market makes, the hidden
                // stipend, loopholes, and payouts out of pools.
                + get("interest")
                + get("stipend")
                + get("loophole")
                + get("loan")
                + get("market_sell")
                + get("lottery_win")
                + get("fantasy_win")
                + get("weather_win")
                + get("pool_tax"),
            get("meal")
                + get("shop")
                + get("fund_spend")
                + get("holiday_feast")
                + get("upkeep")
                + (-grade).max(0.0)
                + get("repay")
                + get("market_buy")
                + get("bill")
                + get("contractor")
                + get("free_coffee")
                + get("lottery")
                + get("fantasy")
                + get("weather_bet"),
        )
    }
}
