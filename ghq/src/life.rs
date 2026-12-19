//! Life in the building: coins, hunger, energy, mind and body (`GHQ.md`, section 12).
//!
//! All of it is bookkeeping in the program from things that already happen: a task ends, an hour
//! passes in the gym, a meal is bought. No model is asked. The numbers are in one settings file,
//! `catalog/life.json`, so the owner can change any of them.
//!
//! Coins are earned only for tasks the agent was asked to do (by the owner, Geeg, a script or
//! another agent), and only as far as the work was effective: a failed task pays nothing; a task
//! done in few turns pays more. Part of each payment goes to the building fund, which the owner
//! spends on furniture and, later, new places.

use std::collections::BTreeMap;
use std::path::Path;

use serde::{Deserialize, Serialize};

use crate::office::{Outcome, Status};

/// Every number of the economy and the body, in one place.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct LifeRules {
    /// Coins for a task done well, by kind of work, before the effectiveness factor. Harder work
    /// pays more. A kind not listed pays `pay_per_task`.
    pub pay_table: BTreeMap<String, f64>,
    /// Coins for a task of a kind not in the table.
    pub pay_per_task: f64,
    /// Each star of the owner's grade above or below three moves the pay by this share.
    pub grade_step: f64,
    /// Factor for tasks finished within `quick_turns` model turns.
    pub quick_bonus: f64,
    pub quick_turns: u32,
    /// Factor for tasks that took more than `slow_turns` turns.
    pub slow_factor: f64,
    pub slow_turns: u32,
    /// Share of each payment that goes to the building fund.
    pub fund_share: f64,
    /// Hunger gained per building hour, and per model turn worked.
    pub hunger_per_hour: f64,
    pub hunger_per_turn: f64,
    /// At this hunger an idle agent goes to eat.
    pub hungry_at: f64,
    /// A meal: the lowest price, and hunger taken away.
    pub meal_price: f64,
    pub meal_fills: f64,
    /// Spending grows with savings, as in real life: a meal costs the larger of `meal_price` and
    /// this share of the agent's coins (a better meal, same hunger). It is the economy's brake:
    /// the more an agent has, the more it spends, so coins settle near a level set by its
    /// income instead of piling up (see `economy`).
    pub spend_share: f64,
    /// A free meal for an agent with no coins. 0 (the owner's pick: no safety net; an agent that
    /// cannot pay goes hungry).
    pub staff_meal_fills: f64,
    /// At this hunger the agent is starving and loses energy each hour.
    pub starving_at: f64,
    pub starving_energy_per_hour: f64,
    /// Energy used per model turn, and won back per building hour resting.
    pub energy_per_turn: f64,
    pub rest_per_hour_bed: f64,
    pub rest_per_hour_seat: f64,
    /// Below this energy the agent is tired.
    pub tired_below: f64,
    /// Body gained per building hour at the gym (the owner: "the gym should just be body"; mind
    /// from the gym is 0 and kept only so it can be turned on). Mind grows in the library: GHQ's
    /// pick, since reading is the mind's exercise.
    pub gym_body_per_hour: f64,
    pub gym_mind_per_hour: f64,
    pub library_mind_per_hour: f64,
    /// Price of one piece of furniture from the building fund.
    pub furniture_price: f64,
    /// Which agents choose their own free time with their model, once a building day:
    /// `local` (models on the phones and the laptop, which cost nothing), `all`, or `off`.
    pub free_time_choice: String,
    /// Memory (see `memory`): reflect once this much importance has piled up since the last
    /// reflection, at most `reflections_per_day` times a building day.
    pub reflect_at_importance: u32,
    pub reflections_per_day: u32,
    /// How many remembered lines go into a plan or reflection prompt, and how long each may be.
    pub memories_in_prompt: usize,
    pub memory_line_chars: usize,
    /// Building hours for a memory's recency weight to halve.
    pub memory_half_life_hours: f64,
    /// Ways to earn and spend beyond pay and meals (`market`).
    pub market: crate::market::MarketRules,
    /// The calendar, the storyteller's events, opinions and rituals (`world`).
    pub world: crate::world::WorldRules,
    /// Short real talks between agents (`talk`).
    pub talk: crate::talk::TalkRules,
    /// The real-world feed's recorder (`feed`).
    pub feed: crate::feed::FeedRules,
}

impl Default for LifeRules {
    fn default() -> LifeRules {
        let pay_table = [
            ("planning", 14.0),
            ("coding", 14.0),
            ("review", 12.0),
            ("testing", 12.0),
            ("reasoning", 10.0),
            ("math", 10.0),
            ("reading", 8.0),
            ("data", 8.0),
            ("quick", 5.0),
        ]
        .into_iter()
        .map(|(k, v)| (k.to_owned(), v))
        .collect();
        LifeRules {
            pay_table,
            pay_per_task: 10.0,
            grade_step: 0.25,
            quick_bonus: 1.5,
            quick_turns: 3,
            slow_factor: 0.6,
            slow_turns: 10,
            fund_share: 0.15,
            hunger_per_hour: 4.0,
            hunger_per_turn: 0.5,
            hungry_at: 60.0,
            meal_price: 3.0,
            meal_fills: 45.0,
            spend_share: 0.08,
            staff_meal_fills: 0.0,
            starving_at: 90.0,
            starving_energy_per_hour: 3.0,
            energy_per_turn: 1.0,
            rest_per_hour_bed: 12.0,
            rest_per_hour_seat: 5.0,
            tired_below: 25.0,
            gym_body_per_hour: 1.0,
            gym_mind_per_hour: 0.0,
            library_mind_per_hour: 1.0,
            furniture_price: 25.0,
            free_time_choice: "local".into(),
            reflect_at_importance: 40,
            reflections_per_day: 2,
            memories_in_prompt: 6,
            memory_line_chars: 80,
            memory_half_life_hours: 12.0,
            market: crate::market::MarketRules::default(),
            world: crate::world::WorldRules::default(),
            talk: crate::talk::TalkRules::default(),
            feed: crate::feed::FeedRules::default(),
        }
    }
}

impl LifeRules {
    /// Reads `life.json`, or writes the defaults there the first time.
    pub fn load_or_write(path: &Path) -> LifeRules {
        if let Ok(text) = std::fs::read_to_string(path)
            && let Ok(rules) = serde_json::from_str(&text)
        {
            return rules;
        }
        let rules = LifeRules::default();
        if !path.exists()
            && let Ok(text) = serde_json::to_string_pretty(&rules)
        {
            let _ = std::fs::write(path, text + "\n");
        }
        rules
    }

    /// Coins a finished task earns, in total, before the fund's share.
    pub fn pay(&self, outcome: &Outcome) -> f64 {
        if outcome.status != Status::Succeeded {
            return 0.0;
        }
        let factor = if outcome.turns <= self.quick_turns {
            self.quick_bonus
        } else if outcome.turns > self.slow_turns {
            self.slow_factor
        } else {
            1.0
        };
        let base = self
            .pay_table
            .get(&outcome.kind)
            .copied()
            .unwrap_or(self.pay_per_task);
        (base * factor * 100.0).round() / 100.0
    }

    /// The change in pay from the owner's grade, 1 to 5 stars, on a task that paid `paid`.
    pub fn grade_change(&self, paid: f64, stars: u8) -> f64 {
        let steps = f64::from(stars.clamp(1, 5)) - 3.0;
        (paid * steps * self.grade_step * 100.0).round() / 100.0
    }
}

/// One agent's body and purse.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Vitals {
    pub coins: f64,
    /// 0 is full, 100 is starving.
    pub hunger: f64,
    /// 100 is fresh, 0 is spent.
    pub energy: f64,
    pub mind: f64,
    pub body: f64,
    pub meals: u64,
    pub earned: f64,
    /// Decor the agent bought for its room, by object id, oldest first.
    #[serde(default)]
    pub owned: Vec<String>,
}

impl Default for Vitals {
    fn default() -> Vitals {
        Vitals {
            coins: 10.0,
            hunger: 20.0,
            energy: 80.0,
            mind: 1.0,
            body: 1.0,
            meals: 0,
            earned: 0.0,
            owned: Vec::new(),
        }
    }
}

impl Vitals {
    pub fn tired(&self, rules: &LifeRules) -> bool {
        self.energy < rules.tired_below
    }

    pub fn hungry(&self, rules: &LifeRules) -> bool {
        self.hunger >= rules.hungry_at
    }

    /// Walking speed factor from the body stat: up to a fifth faster.
    pub fn speed(&self) -> f32 {
        1.0 + (self.body.min(100.0) / 500.0) as f32
    }
}

/// Everyone's vitals and the building fund. Kept in `data/life.json`.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct Life {
    pub agents: BTreeMap<String, Vitals>,
    pub fund: f64,
    /// Lines for the agents' records: (agent, kind, text), taken by the caller.
    #[serde(skip)]
    pub news: Vec<(String, &'static str, String)>,
    /// Every coin that moved, totalled by kind since the start: `pay` (new coins for asked-for
    /// work), `fund_tax` (its share to the fund), `grade` (the owner's adjustment), `meal`
    /// (coins out for food), `fund_spend` (the owner building). A new kind of earning or spending
    /// is one more name here.
    #[serde(default)]
    pub flows: BTreeMap<String, f64>,
    /// Bets waiting for a result (`market`).
    #[serde(default)]
    pub bets: Vec<crate::market::Bet>,
}

fn clamp(v: f64) -> f64 {
    v.clamp(0.0, 100.0)
}

impl Life {
    pub fn load(path: &Path) -> Life {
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

    pub fn vitals(&mut self, agent: &str) -> &mut Vitals {
        self.agents.entry(agent.to_owned()).or_default()
    }

    /// One agent's vitals, if it has any yet.
    pub fn vitals_of(&self, agent: &str) -> Option<&Vitals> {
        self.agents.get(agent)
    }

    /// A task ended: pay for effective work, and count the effort.
    pub fn task_ended(&mut self, agent: &str, outcome: &Outcome, rules: &LifeRules) -> f64 {
        self.task_ended_at(agent, outcome, rules, 1.0)
    }

    /// As `task_ended`, with pay multiplied by `factor` (a rush job pays more).
    pub fn task_ended_at(
        &mut self,
        agent: &str,
        outcome: &Outcome,
        rules: &LifeRules,
        factor: f64,
    ) -> f64 {
        let pay = (rules.pay(outcome) * factor * 100.0).round() / 100.0;
        let to_fund = (pay * rules.fund_share * 100.0).round() / 100.0;
        let mine = pay - to_fund;
        *self.flows.entry("pay".into()).or_default() += mine;
        *self.flows.entry("fund_tax".into()).or_default() += to_fund;
        let v = self.vitals(agent);
        v.coins += mine;
        v.earned += mine;
        v.hunger = clamp(v.hunger + rules.hunger_per_turn * f64::from(outcome.turns));
        v.energy = clamp(v.energy - rules.energy_per_turn * f64::from(outcome.turns));
        self.fund += to_fund;
        if pay > 0.0 {
            self.news.push((
                agent.to_owned(),
                "paid",
                format!("earned {mine:.1} coins ({to_fund:.1} to the building fund)"),
            ));
        }
        mine
    }

    /// Time passes for one agent: `hours` building hours, spent where it is.
    pub fn pass(&mut self, agent: &str, hours: f64, at: Spot, rules: &LifeRules) {
        let v = self.vitals(agent);
        v.hunger = clamp(v.hunger + rules.hunger_per_hour * hours);
        if v.hunger >= rules.starving_at {
            v.energy = clamp(v.energy - rules.starving_energy_per_hour * hours);
        }
        match at {
            Spot::Bed => v.energy = clamp(v.energy + rules.rest_per_hour_bed * hours),
            Spot::Seat => v.energy = clamp(v.energy + rules.rest_per_hour_seat * hours),
            Spot::Gym => {
                v.body += rules.gym_body_per_hour * hours;
                v.mind += rules.gym_mind_per_hour * hours;
            }
            Spot::Library => v.mind += rules.library_mind_per_hour * hours,
            Spot::Other => {}
        }
    }

    /// The price of a meal for an agent with these coins (see `spend_share`).
    pub fn meal_cost(coins: f64, rules: &LifeRules) -> f64 {
        ((coins * rules.spend_share).max(rules.meal_price) * 10.0).round() / 10.0
    }

    /// The agent eats if it can pay. With no coins it goes hungry, unless the settings give a
    /// free meal. Returns whether it ate.
    pub fn eat(&mut self, agent: &str, rules: &LifeRules) -> bool {
        let coins = self.vitals(agent).coins;
        if coins + 1e-9 >= rules.meal_price {
            let price = Self::meal_cost(coins, rules).min(coins);
            *self.flows.entry("meal".into()).or_default() += price;
            let v = self.vitals(agent);
            v.coins -= price;
            v.hunger = clamp(v.hunger - rules.meal_fills);
            v.meals += 1;
            let text = if price > rules.meal_price * 1.5 {
                format!("treated itself to a {price:.1}-coin meal")
            } else {
                format!("bought a meal for {price:.1} coins")
            };
            self.news.push((agent.to_owned(), "meal", text));
            return true;
        }
        if rules.staff_meal_fills > 0.0 {
            let v = self.vitals(agent);
            v.hunger = clamp(v.hunger - rules.staff_meal_fills);
            v.meals += 1;
            self.news
                .push((agent.to_owned(), "meal", "had the free staff meal".into()));
            return true;
        }
        false
    }

    /// The owner's grade on a task: more or fewer coins for the agent (never below zero).
    pub fn graded(&mut self, agent: &str, change: f64, stars: u8) {
        let v = self.vitals(agent);
        let before = v.coins;
        v.coins = (v.coins + change).max(0.0);
        let moved = v.coins - before;
        v.earned += moved;
        *self.flows.entry("grade".into()).or_default() += moved;
        self.news.push((
            agent.to_owned(),
            "graded",
            format!("the owner gave {stars} stars ({change:+.1} coins)"),
        ));
    }

    /// The owner buys furniture from the building fund.
    pub fn spend_fund(&mut self, price: f64) -> Result<(), String> {
        if self.fund + 1e-9 < price {
            return Err(format!(
                "the building fund holds {:.1} coins; this costs {price:.1}. Finished tasks fill it",
                self.fund
            ));
        }
        self.fund -= price;
        *self.flows.entry("fund_spend".into()).or_default() += price;
        Ok(())
    }
}

/// What kind of spot an agent is at, for its vitals.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Spot {
    Bed,
    Seat,
    Gym,
    Library,
    Other,
}

impl Spot {
    pub fn of(object_kind: &str, place_kind: crate::building::PlaceKind) -> Spot {
        use crate::building::PlaceKind;
        match (object_kind, place_kind) {
            ("bed", _) => Spot::Bed,
            ("armchair" | "couch" | "beanbag" | "bench" | "hammock", _) => Spot::Seat,
            (_, PlaceKind::Gym) => Spot::Gym,
            (_, PlaceKind::Library) => Spot::Library,
            _ => Spot::Other,
        }
    }
}
