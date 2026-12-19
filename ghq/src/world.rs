//! The world around the work: the calendar with seasons and US holidays, the storyteller's
//! events, what agents think of each other, and their rituals (`GHQ.md`, section 21). All of it
//! is app-side at zero tokens; every number is in `catalog/life.json` under `world`.
//!
//! Ideas (no code): the storyteller that throws events at a colony comes from colony-sim games
//! in general; opinions that grow from time spent together come from the Generative Agents
//! paper's relationship memories (Apache-2.0). Nothing here is from a real religion: beliefs and
//! rituals are invented per agent (`catalog`).
//!
//! Real tasks always come first: no event, holiday or ritual stops or slows an asked-for task.

use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};

use crate::building::PlaceKind;

/// One kind of event the storyteller can throw.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct EventRule {
    pub kind: String,
    pub title: String,
    /// Chance per building day.
    pub chance: f64,
    /// How many building hours it lasts.
    pub hours: u32,
    /// Seasons it can happen in; empty means any.
    #[serde(default)]
    pub seasons: Vec<String>,
}

/// Every world number, in `life.json` under `world`.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct WorldRules {
    /// The building's first day, `YYYY-MM-DD`; empty means the day GHQ first runs (then saved
    /// in `data/world.json`). One building day is one calendar day.
    pub start_date: String,
    pub events: Vec<EventRule>,
    /// Opinions: points per building hour spent in the same place, times the pair's chemistry
    /// (a fixed number from -1 to 1 per pair); a shared liked place adds `shared_like`.
    pub opinion_per_hour: f64,
    pub shared_like: f64,
    /// Points for working together, by result, and for a present.
    pub hire_good: f64,
    pub hire_bad: f64,
    pub gift: f64,
    /// At or above `friend_at` they are friends; at or below `rival_at`, rivals.
    pub friend_at: f64,
    pub rival_at: f64,
}

impl Default for WorldRules {
    fn default() -> WorldRules {
        let e = |kind: &str, title: &str, chance: f64, hours: u32, seasons: &[&str]| EventRule {
            kind: kind.into(),
            title: title.into(),
            chance,
            hours,
            seasons: seasons.iter().map(|s| (*s).to_owned()).collect(),
        };
        WorldRules {
            start_date: String::new(),
            events: vec![
                e(
                    "power_outage",
                    "Power outage in the east wing",
                    0.06,
                    3,
                    &[],
                ),
                e("rush_job", "Rush job: tasks pay 1.5x", 0.10, 6, &[]),
                e(
                    "heat_wave",
                    "Heat wave: everyone is hungrier",
                    0.25,
                    24,
                    &["summer"],
                ),
                e(
                    "cold_snap",
                    "Cold snap: rest does less",
                    0.25,
                    24,
                    &["winter"],
                ),
                e(
                    "rainy_day",
                    "Rainy day: the courtyard is empty",
                    0.20,
                    12,
                    &["spring", "autumn"],
                ),
                e(
                    "market_day",
                    "Market day: the shop is a quarter off",
                    0.08,
                    12,
                    &[],
                ),
                e("open_mic", "Open mic in the break room", 0.06, 3, &[]),
            ],
            opinion_per_hour: 1.0,
            shared_like: 0.5,
            hire_good: 4.0,
            hire_bad: -5.0,
            gift: 3.0,
            friend_at: 20.0,
            rival_at: -15.0,
        }
    }
}

// ---- calendar ----

/// A calendar date.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Date {
    pub year: i32,
    pub month: u32,
    pub day: u32,
}

fn days_from_civil(y: i32, m: u32, d: u32) -> i64 {
    // Howard Hinnant's algorithm.
    let y = i64::from(y) - i64::from(m <= 2);
    let era = if y >= 0 { y } else { y - 399 } / 400;
    let yoe = y - era * 400;
    let m = i64::from(m);
    let doy = (153 * (if m > 2 { m - 3 } else { m + 9 }) + 2) / 5 + i64::from(d) - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    era * 146_097 + doe - 719_468
}

fn civil_from_days(z: i64) -> Date {
    let z = z + 719_468;
    let era = if z >= 0 { z } else { z - 146_096 } / 146_097;
    let doe = z - era * 146_097;
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let y = yoe + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = (doy - (153 * mp + 2) / 5 + 1) as u32;
    let m = if mp < 10 { mp + 3 } else { mp - 9 } as u32;
    Date {
        year: (y + i64::from(m <= 2)) as i32,
        month: m,
        day: d,
    }
}

impl Date {
    pub fn parse(text: &str) -> Option<Date> {
        let mut p = text.trim().split('-');
        let (y, m, d) = (
            p.next()?.parse().ok()?,
            p.next()?.parse().ok()?,
            p.next()?.parse().ok()?,
        );
        ((1..=12).contains(&m) && (1..=31).contains(&d)).then_some(Date {
            year: y,
            month: m,
            day: d,
        })
    }

    /// The date from Unix milliseconds (UTC).
    pub fn from_ms(ms: u64) -> Date {
        civil_from_days((ms / 86_400_000) as i64)
    }

    pub fn plus_days(self, n: i64) -> Date {
        civil_from_days(days_from_civil(self.year, self.month, self.day) + n)
    }

    /// 0 is Sunday.
    pub fn weekday(self) -> u32 {
        (days_from_civil(self.year, self.month, self.day) + 4).rem_euclid(7) as u32
    }

    pub fn season(self) -> &'static str {
        match self.month {
            3..=5 => "spring",
            6..=8 => "summer",
            9..=11 => "autumn",
            _ => "winter",
        }
    }

    /// The US federal holiday on this date, if any (on the day itself, not the observed day).
    pub fn holiday(self) -> Option<&'static str> {
        let nth = (self.day - 1) / 7 + 1;
        let last = self.plus_days(7).month != self.month;
        let (m, d, wd) = (self.month, self.day, self.weekday());
        Some(match (m, d) {
            (1, 1) => "New Year's Day",
            (6, 19) => "Juneteenth",
            (7, 4) => "Independence Day",
            (11, 11) => "Veterans Day",
            (12, 25) => "Christmas Day",
            _ => match (m, wd, nth) {
                (1, 1, 3) => "Martin Luther King Jr. Day",
                (2, 1, 3) => "Washington's Birthday",
                (5, 1, _) if last => "Memorial Day",
                (9, 1, 1) => "Labor Day",
                (10, 1, 2) => "Columbus Day",
                (11, 4, 4) => "Thanksgiving Day",
                _ => return None,
            },
        })
    }

    pub fn text(self) -> String {
        const MONTHS: [&str; 12] = [
            "January",
            "February",
            "March",
            "April",
            "May",
            "June",
            "July",
            "August",
            "September",
            "October",
            "November",
            "December",
        ];
        format!(
            "{} {}, {}",
            MONTHS[(self.month - 1) as usize],
            self.day,
            self.year
        )
    }
}

/// A small, stable hash for seeded choices.
pub fn seed(text: &str) -> u64 {
    text.bytes().fold(0xcbf2_9ce4_8422_2325u64, |h, b| {
        (h ^ u64::from(b)).wrapping_mul(0x0100_0000_01b3)
    })
}

fn unit(text: &str) -> f64 {
    (seed(text) % 10_000) as f64 / 10_000.0
}

/// An agent's birthday: a fixed day of the year from its id (month, day).
pub fn birthday(agent: &str) -> (u32, u32) {
    let d = civil_from_days(days_from_civil(2001, 1, 1) + (seed(agent) % 365) as i64);
    (d.month, d.day)
}

// ---- the world's state ----

/// An event that is on now.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Happening {
    pub kind: String,
    pub title: String,
    /// The building hour (counted from the start) it ends.
    pub until_hour: u64,
    /// The agent it is about, for a birthday.
    #[serde(default)]
    pub agent: Option<String>,
}

/// The calendar's start, events on now, and opinions. Kept in `data/world.json`.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct World {
    pub start: Option<Date>,
    /// The building day (counted by the app's clock) that was `start`.
    #[serde(default)]
    pub first_day: Option<u64>,
    pub happening: Vec<Happening>,
    /// Opinion of `a` about `b`, keyed `a>b`, from -100 to 100.
    pub opinions: BTreeMap<String, f64>,
    /// The last building day the storyteller rolled.
    pub rolled_day: Option<u64>,
    /// Lines for the agents' records: (agent, kind, text), taken by the caller.
    #[serde(skip)]
    pub news: Vec<(String, &'static str, String)>,
    /// Memories about another agent: (agent, other, kind, text), taken by the caller.
    #[serde(skip)]
    pub people: Vec<(String, String, &'static str, String)>,
}

impl World {
    pub fn load(path: &std::path::Path) -> World {
        std::fs::read_to_string(path)
            .ok()
            .and_then(|t| serde_json::from_str(&t).ok())
            .unwrap_or_default()
    }

    pub fn save(&self, path: &std::path::Path) -> std::io::Result<()> {
        let tmp = path.with_extension("json.tmp");
        std::fs::write(
            &tmp,
            serde_json::to_vec_pretty(self).map_err(std::io::Error::other)?,
        )?;
        std::fs::rename(tmp, path)
    }

    /// The date on building day `day` (the app clock's day count). The first day seen is the
    /// start date: the setting's, or today's.
    pub fn date(&mut self, day: u64, rules: &WorldRules, now_ms: u64) -> Date {
        let start = *self.start.get_or_insert_with(|| {
            Date::parse(&rules.start_date).unwrap_or_else(|| Date::from_ms(now_ms))
        });
        let first = *self.first_day.get_or_insert(day);
        start.plus_days(day.saturating_sub(first) as i64)
    }

    /// As `date`, without fixing the start (for views).
    pub fn date_view(&self, day: u64, now_ms: u64) -> Date {
        match (self.start, self.first_day) {
            (Some(s), Some(f)) => s.plus_days(day.saturating_sub(f) as i64),
            _ => Date::from_ms(now_ms),
        }
    }

    pub fn is_on(&self, kind: &str) -> bool {
        self.happening.iter().any(|h| h.kind == kind)
    }

    /// Once a building day: ends what is over and rolls the storyteller's dice, from a seed of
    /// the day so a replay gives the same story. Birthdays are on their dates.
    pub fn new_day(&mut self, day: u64, date: Date, agents: &[String], rules: &WorldRules) {
        if self.rolled_day == Some(day) {
            return;
        }
        self.rolled_day = Some(day);
        let start_hour = day * 24;
        for r in &rules.events {
            if !r.seasons.is_empty() && !r.seasons.iter().any(|s| s == date.season()) {
                continue;
            }
            if unit(&format!("{day}/{}", r.kind)) < r.chance {
                let at = 8 + (seed(&format!("{day}/{}/at", r.kind)) % 10);
                self.happening.push(Happening {
                    kind: r.kind.clone(),
                    title: r.title.clone(),
                    until_hour: start_hour + at + u64::from(r.hours),
                    agent: None,
                });
                for a in agents {
                    self.news.push((a.clone(), "event", r.title.clone()));
                }
            }
        }
        for a in agents {
            if birthday(a) == (date.month, date.day) {
                self.happening.push(Happening {
                    kind: "birthday".into(),
                    title: format!("{a}'s birthday party in the break room"),
                    until_hour: start_hour + 24,
                    agent: Some(a.clone()),
                });
                self.news
                    .push((a.clone(), "birthday", "it's my birthday".into()));
            }
        }
        if let Some(h) = date.holiday() {
            self.happening.push(Happening {
                kind: "holiday".into(),
                title: h.into(),
                until_hour: start_hour + 24,
                agent: None,
            });
        }
    }

    /// Drops what has ended by building hour `hour`.
    pub fn tidy(&mut self, hour: u64) {
        self.happening.retain(|h| h.until_hour > hour);
    }

    // ---- opinions ----

    pub fn opinion(&self, a: &str, b: &str) -> f64 {
        self.opinions
            .get(&format!("{a}>{b}"))
            .copied()
            .unwrap_or(0.0)
    }

    pub fn nudge(&mut self, a: &str, b: &str, by: f64) {
        let before = self.opinion(a, b);
        let after = (before + by).clamp(-100.0, 100.0);
        self.opinions.insert(format!("{a}>{b}"), after);
        let _ = (before, after);
    }

    /// Both ways at once.
    pub fn nudge_both(&mut self, a: &str, b: &str, by: f64, rules: &WorldRules) {
        for (x, y) in [(a, b), (b, a)] {
            let was = self.label(x, y, rules);
            self.nudge(x, y, by);
            let now = self.label(x, y, rules);
            if now != was && now != "neutral" {
                let text = if now == "friend" {
                    format!("{y} is now a friend")
                } else {
                    format!("{y} is now a rival")
                };
                self.people
                    .push((x.to_owned(), y.to_owned(), "opinion", text));
            }
        }
    }

    /// How well two agents get on by nature, from -1 to 1, fixed per pair.
    pub fn chemistry(a: &str, b: &str) -> f64 {
        let key = if a < b {
            format!("{a}+{b}")
        } else {
            format!("{b}+{a}")
        };
        unit(&key) * 2.0 - 1.0
    }

    /// An hour spent together in a shared place.
    pub fn together(&mut self, a: &str, b: &str, shared_like: bool, rules: &WorldRules) {
        let by = rules.opinion_per_hour * Self::chemistry(a, b)
            + if shared_like { rules.shared_like } else { 0.0 };
        self.nudge_both(a, b, by, rules);
    }

    pub fn label(&self, a: &str, b: &str, rules: &WorldRules) -> &'static str {
        let o = self.opinion(a, b);
        if o >= rules.friend_at {
            "friend"
        } else if o <= rules.rival_at {
            "rival"
        } else {
            "neutral"
        }
    }

    /// Everyone this agent has an opinion of, best first: (other, score, label).
    pub fn opinions_of(&self, a: &str, rules: &WorldRules) -> Vec<(String, f64, &'static str)> {
        let prefix = format!("{a}>");
        let mut out: Vec<(String, f64, &'static str)> = self
            .opinions
            .iter()
            .filter_map(|(k, v)| k.strip_prefix(&prefix).map(|b| (b.to_owned(), *v)))
            .map(|(b, v)| {
                let l = self.label(a, &b, rules);
                (b, v, l)
            })
            .collect();
        out.sort_by(|x, y| y.1.total_cmp(&x.1));
        out
    }
}

/// Where everyone goes during an event, if it moves them: (place kind, why).
pub fn event_place(world: &World, agent: &str) -> Option<(PlaceKind, String)> {
    for h in &world.happening {
        match h.kind.as_str() {
            "holiday" => return Some((PlaceKind::Cafeteria, format!("celebrates {}", h.title))),
            "birthday" => {
                let who = h.agent.as_deref().unwrap_or("");
                let why = if who == agent {
                    "has a birthday party".to_owned()
                } else {
                    format!("is at {who}'s birthday party")
                };
                return Some((PlaceKind::BreakRoom, why));
            }
            "open_mic" => return Some((PlaceKind::BreakRoom, "is at the open mic".into())),
            _ => {}
        }
    }
    None
}
