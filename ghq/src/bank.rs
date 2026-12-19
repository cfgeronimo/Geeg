//! The bank, rent, the hidden safety net, loopholes and going broke (`GHQ.md`, section 23,
//! items 34, 39, 43, 44, 45, 47). One bank: savings with interest, loans with interest and a
//! credit score. Rent is due weekly on each agent's own rent day and goes to the building fund
//! (the owner's upgrade pot). Play coins only; every number is a dial (`dials`).
//!
//! Going broke (pick): rent comes from coins, then savings, then a loan if the credit score
//! allows, then the agent sells its furniture, newest first; whatever is still owed stays owed,
//! and the agent sleeps on the common room couch until it is paid. Nobody is ever deleted.
//!
//! The safety net and the loopholes are hidden: no prompt mentions them. The net is a small
//! daily food stipend for an agent that cannot buy a meal, plus the caps on bets and loans.
//! Loopholes pay when an agent happens on them; the owner switches and caps each one and sees
//! who found what.

use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};

use crate::dials::Dials;
use crate::life::{Life, LifeRules};

/// One agent's account.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Account {
    pub savings: f64,
    pub loan: f64,
    /// 300 to 850; starts at 600.
    pub credit: f64,
    /// Rent still owed after everything was tried.
    pub rent_owed: f64,
    /// Sleeping on the common room couch until the rent owed is paid.
    pub evicted: bool,
    /// The building day rent was last paid (or charged).
    pub rent_paid_day: Option<u64>,
    /// Stocks and crypto held: symbol to amount, and what was paid for them.
    pub holdings: BTreeMap<String, f64>,
    pub cost: BTreeMap<String, f64>,
    /// Stakes in other agents' side projects: owner to coins.
    pub stakes: BTreeMap<String, f64>,
}

impl Default for Account {
    fn default() -> Account {
        Account {
            savings: 0.0,
            loan: 0.0,
            credit: 600.0,
            rent_owed: 0.0,
            evicted: false,
            rent_paid_day: None,
            holdings: BTreeMap::new(),
            cost: BTreeMap::new(),
            stakes: BTreeMap::new(),
        }
    }
}

/// A loophole found: who, which, when and for how much (the owner's flag).
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Find {
    pub agent: String,
    pub loophole: String,
    pub day: u64,
    pub coins: f64,
}

/// The bank and everyone's accounts.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Bank {
    pub accounts: BTreeMap<String, Account>,
    pub finds: Vec<Find>,
    /// The last building day interest and the stipend ran.
    pub daily_done: Option<u64>,
}

fn round(v: f64) -> f64 {
    (v * 100.0).round() / 100.0
}

/// An agent's rent day in the building week (0 is Sunday), fixed from its id.
pub fn rent_weekday(agent: &str) -> u64 {
    crate::world::seed(&format!("rent/{agent}")) % 7
}

/// Days until rent is next due, from building day `day` (0 means today).
pub fn rent_in_days(agent: &str, day: u64) -> u64 {
    (rent_weekday(agent) + 7 - day % 7) % 7
}

impl Bank {
    pub fn account(&mut self, agent: &str) -> &mut Account {
        self.accounts.entry(agent.to_owned()).or_default()
    }

    pub fn account_of(&self, agent: &str) -> Account {
        self.accounts.get(agent).cloned().unwrap_or_default()
    }

    /// How much more the agent may borrow: the loan cap scaled by its credit score.
    pub fn may_borrow(&self, agent: &str, dials: &Dials) -> f64 {
        let a = self.account_of(agent);
        let share = ((a.credit - 300.0) / 550.0).clamp(0.0, 1.0);
        (dials.loan_cap * share - a.loan).max(0.0).floor()
    }

    /// Once a building day: interest on savings (new coins from the bank) and on loans (added to
    /// the debt); the hidden food stipend for anyone who cannot buy a meal.
    pub fn daily(&mut self, day: u64, life: &mut Life, rules: &LifeRules, dials: &Dials) {
        if self.daily_done == Some(day) {
            return;
        }
        self.daily_done = Some(day);
        let ids: Vec<String> = life.agents.keys().cloned().collect();
        for id in ids {
            let a = self.account(&id);
            let interest = round(a.savings * dials.savings_interest);
            a.savings += interest;
            let charge = round(a.loan * dials.loan_interest);
            a.loan += charge;
            *life.flows.entry("interest".into()).or_default() += interest;
            *life.flows.entry("loan_interest".into()).or_default() += charge;
            if dials.safety_net && life.vitals(&id).coins < rules.meal_price {
                life.vitals(&id).coins += dials.stipend;
                *life.flows.entry("stipend".into()).or_default() += dials.stipend;
            }
        }
    }

    pub fn save(&mut self, agent: &str, coins: f64, life: &mut Life) -> f64 {
        let moved = coins.min(life.vitals(agent).coins).max(0.0);
        life.vitals(agent).coins -= moved;
        self.account(agent).savings += moved;
        if moved > 0.0 {
            life.news.push((
                agent.into(),
                "bank",
                format!("saved {moved:.0} coins in the bank"),
            ));
        }
        moved
    }

    pub fn withdraw(&mut self, agent: &str, coins: f64, life: &mut Life) -> f64 {
        let a = self.account(agent);
        let moved = coins.min(a.savings).max(0.0);
        a.savings -= moved;
        life.vitals(agent).coins += moved;
        if moved > 0.0 {
            life.news.push((
                agent.into(),
                "bank",
                format!("took {moved:.0} coins out of savings"),
            ));
        }
        moved
    }

    /// A loan from the bank (new coins), as far as the credit score allows.
    pub fn borrow(&mut self, agent: &str, coins: f64, life: &mut Life, dials: &Dials) -> f64 {
        let moved = coins.min(self.may_borrow(agent, dials)).max(0.0).floor();
        if moved <= 0.0 {
            return 0.0;
        }
        self.account(agent).loan += moved;
        life.vitals(agent).coins += moved;
        *life.flows.entry("loan".into()).or_default() += moved;
        life.news.push((
            agent.into(),
            "loan",
            format!("borrowed {moved:.0} coins from the bank"),
        ));
        moved
    }

    /// Paying back a loan: coins leave the economy (to the bank).
    pub fn repay(&mut self, agent: &str, coins: f64, life: &mut Life) -> f64 {
        let owed = self.account_of(agent).loan;
        let moved = coins.min(owed).min(life.vitals(agent).coins).max(0.0);
        if moved <= 0.0 {
            return 0.0;
        }
        life.vitals(agent).coins -= moved;
        let a = self.account(agent);
        a.loan = round(a.loan - moved);
        a.credit = (a.credit + 5.0).min(850.0);
        *life.flows.entry("repay".into()).or_default() += moved;
        life.news.push((
            agent.into(),
            "loan",
            format!("paid back {moved:.0} coins of its loan"),
        ));
        moved
    }

    /// Takes coins for something owed, in the going-broke order: coins, savings, a loan, then
    /// furniture sold back. Returns what was paid and what furniture left (object ids).
    fn collect(
        &mut self,
        agent: &str,
        due: f64,
        life: &mut Life,
        rules: &LifeRules,
        dials: &Dials,
    ) -> (f64, Vec<String>) {
        let mut sold = Vec::new();
        let mut paid = 0.0;
        let take = |life: &mut Life, want: f64| {
            let v = life.vitals(agent);
            let t = want.min(v.coins).max(0.0);
            v.coins -= t;
            t
        };
        paid += take(life, due - paid);
        if paid + 1e-9 < due {
            let need = due - paid;
            let w = self.withdraw(agent, need, life);
            paid += take(life, w);
        }
        if paid + 1e-9 < due {
            let need = (due - paid).ceil();
            let b = self.borrow(agent, need, life, dials);
            paid += take(life, b);
        }
        while paid + 1e-9 < due {
            let Some(id) = life.sell_back(agent, rules) else {
                break;
            };
            sold.push(id);
            paid += take(life, due - paid);
        }
        (round(paid), sold)
    }

    /// Rent day: rent goes to the fund. Paid early (`early` days ahead) it may meet a loophole.
    /// Returns furniture sold to pay it.
    pub fn charge_rent(
        &mut self,
        agent: &str,
        day: u64,
        life: &mut Life,
        rules: &LifeRules,
        dials: &Dials,
    ) -> Vec<String> {
        if self.account_of(agent).rent_paid_day == Some(day) {
            return Vec::new();
        }
        // Pick: an agent on the couch pays no new rent for the room it is not in; the back rent
        // stays owed until it is paid.
        let acct = self.account_of(agent);
        let due = if acct.evicted { 0.0 } else { dials.rent_weekly } + acct.rent_owed;
        let (paid, sold) = self.collect(agent, due, life, rules, dials);
        life.fund += paid;
        *life.flows.entry("rent".into()).or_default() += paid;
        let a = self.account(agent);
        a.rent_paid_day = Some(day);
        a.rent_owed = round(due - paid);
        if a.rent_owed > 0.0 {
            a.credit = (a.credit - 40.0).max(300.0);
            let first = !a.evicted;
            a.evicted = true;
            let owed = a.rent_owed;
            life.news.push((
                agent.into(),
                "broke",
                if first {
                    format!("could not pay rent ({owed:.0} owed); sleeps on the common room couch")
                } else {
                    format!("still owes {owed:.0} coins of rent")
                },
            ));
        } else {
            let was = a.evicted;
            a.evicted = false;
            a.credit = (a.credit + 10.0).min(850.0);
            life.news.push((
                agent.into(),
                "rent",
                if was {
                    format!(
                        "paid its rent and back rent ({paid:.0} coins) and moved back to its room"
                    )
                } else {
                    format!("paid rent of {paid:.0} coins")
                },
            ));
        }
        sold
    }

    /// Paying rent ahead of the rent day (a money choice). Two or more days early can meet the
    /// `early_rent` loophole. Marks this week's rent paid.
    pub fn pay_rent_early(
        &mut self,
        agent: &str,
        day: u64,
        life: &mut Life,
        rules: &LifeRules,
        dials: &Dials,
    ) -> bool {
        let ahead = rent_in_days(agent, day);
        if ahead == 0 || life.vitals(agent).coins < dials.rent_weekly {
            return false;
        }
        let due_day = day + ahead;
        if self.account_of(agent).rent_paid_day == Some(due_day) {
            return false;
        }
        self.charge_rent(agent, due_day, life, rules, dials);
        if ahead >= 2 {
            self.loophole(agent, "early_rent", day, life, dials);
        }
        true
    }

    /// A loophole pays, if it is on and under its weekly cap. Returns what it paid.
    pub fn loophole(
        &mut self,
        agent: &str,
        id: &str,
        day: u64,
        life: &mut Life,
        dials: &Dials,
    ) -> f64 {
        let Some(l) = dials.loophole(id) else {
            return 0.0;
        };
        let week = day / 7;
        let this_week: f64 = self
            .finds
            .iter()
            .filter(|f| f.agent == agent && f.loophole == id && f.day / 7 == week)
            .map(|f| f.coins)
            .sum();
        let pay = l.pays.min(l.cap_per_week - this_week).max(0.0);
        if pay <= 0.0 {
            return 0.0;
        }
        life.vitals(agent).coins += pay;
        *life.flows.entry("loophole".into()).or_default() += pay;
        self.finds.push(Find {
            agent: agent.into(),
            loophole: id.into(),
            day,
            coins: pay,
        });
        if self.finds.len() > 500 {
            self.finds.remove(0);
        }
        life.news.push((
            agent.into(),
            "loophole",
            format!("came across {pay:.0} coins"),
        ));
        pay
    }

    /// A surprise bill, paid as far as it can be in the going-broke order.
    pub fn bill(
        &mut self,
        agent: &str,
        what: &str,
        coins: f64,
        life: &mut Life,
        rules: &LifeRules,
        dials: &Dials,
    ) -> Vec<String> {
        let (paid, sold) = self.collect(agent, coins, life, rules, dials);
        *life.flows.entry("bill".into()).or_default() += paid;
        if paid + 1e-9 < coins {
            self.account(agent).rent_owed += round(coins - paid);
        }
        life.news.push((
            agent.into(),
            "bill",
            format!("got a surprise bill: {what} ({coins:.0} coins)"),
        ));
        sold
    }

    // ---- the market ----

    /// Buys `coins` worth of a symbol at `price`; the fee goes to the fund (the upgrade pot).
    pub fn buy(
        &mut self,
        agent: &str,
        symbol: &str,
        coins: f64,
        price: f64,
        life: &mut Life,
        dials: &Dials,
    ) -> bool {
        if price <= 0.0 || coins <= 0.0 || life.vitals(agent).coins + 1e-9 < coins {
            return false;
        }
        let fee = round(coins * dials.trade_fee);
        let spend = coins - fee;
        life.vitals(agent).coins -= coins;
        life.fund += fee;
        *life.flows.entry("trade_fee".into()).or_default() += fee;
        *life.flows.entry("market_buy".into()).or_default() += spend;
        let a = self.account(agent);
        *a.holdings.entry(symbol.into()).or_default() += spend / price;
        *a.cost.entry(symbol.into()).or_default() += spend;
        life.news.push((
            agent.into(),
            "market",
            format!("bought {spend:.0} coins of {}", short(symbol)),
        ));
        true
    }

    /// Sells all of a symbol at `price`. A gain is taxed to the fund. Returns coins received.
    pub fn sell(
        &mut self,
        agent: &str,
        symbol: &str,
        price: f64,
        life: &mut Life,
        dials: &Dials,
    ) -> f64 {
        let a = self.account(agent);
        let qty = a.holdings.remove(symbol).unwrap_or(0.0);
        let cost = a.cost.remove(symbol).unwrap_or(0.0);
        if qty <= 0.0 || price <= 0.0 {
            return 0.0;
        }
        let gross = round(qty * price);
        let fee = round(gross * dials.trade_fee);
        let gain = gross - fee - cost;
        let tax = if gain > 0.0 {
            round(gain * dials.tax)
        } else {
            0.0
        };
        let net = gross - fee - tax;
        life.vitals(agent).coins += net;
        life.fund += fee + tax;
        *life.flows.entry("market_sell".into()).or_default() += gross;
        *life.flows.entry("trade_fee".into()).or_default() += fee;
        *life.flows.entry("tax".into()).or_default() += tax;
        life.news.push((
            agent.into(),
            "market",
            format!(
                "sold its {} for {net:.0} coins ({})",
                short(symbol),
                if gain >= 0.0 {
                    format!("up {gain:.0}")
                } else {
                    format!("down {:.0}", -gain)
                }
            ),
        ));
        net
    }

    /// What an agent's holdings are worth at these prices.
    pub fn worth(&self, agent: &str, prices: &BTreeMap<String, f64>) -> f64 {
        self.account_of(agent)
            .holdings
            .iter()
            .map(|(s, q)| q * prices.get(s).copied().unwrap_or(0.0))
            .sum()
    }

    // ---- side projects ----

    /// One agent puts coins into another's side project: the coins move to the owner.
    pub fn invest(&mut self, from: &str, owner: &str, coins: f64, life: &mut Life) -> f64 {
        let moved = coins.min(life.vitals(from).coins).max(0.0);
        if moved <= 0.0 || from == owner {
            return 0.0;
        }
        life.vitals(from).coins -= moved;
        life.vitals(owner).coins += moved;
        *self.account(from).stakes.entry(owner.into()).or_default() += moved;
        *life.flows.entry("invest".into()).or_default() += moved;
        life.news.push((
            from.into(),
            "invest",
            format!("put {moved:.0} coins into {owner}'s side project"),
        ));
        life.news.push((
            owner.into(),
            "invest",
            format!("{from} put {moved:.0} coins into its side project"),
        ));
        moved
    }

    /// Weekly: each project owner pays its investors a return set by how much it worked on the
    /// project (`hours`), from its own coins as far as they go.
    pub fn dividends(&mut self, hours: &BTreeMap<String, f64>, life: &mut Life) {
        let stakes: Vec<(String, String, f64)> = self
            .accounts
            .iter()
            .flat_map(|(inv, a)| {
                a.stakes
                    .iter()
                    .map(move |(o, s)| (inv.clone(), o.clone(), *s))
            })
            .collect();
        for (inv, owner, stake) in stakes {
            let h = hours.get(&owner).copied().unwrap_or(0.0);
            let rate = (0.03 + 0.01 * h).min(0.15);
            let pay = round((stake * rate).min(life.vitals(&owner).coins).max(0.0));
            if pay <= 0.0 {
                continue;
            }
            life.vitals(&owner).coins -= pay;
            life.vitals(&inv).coins += pay;
            *life.flows.entry("dividend".into()).or_default() += pay;
            life.news.push((
                inv.clone(),
                "invest",
                format!("got {pay:.1} coins back from {owner}'s side project"),
            ));
        }
    }
}

/// A symbol's short name for news ("BTC" for "BTC/USD").
pub fn short(symbol: &str) -> &str {
    symbol.split('/').next().unwrap_or(symbol)
}
