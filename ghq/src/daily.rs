//! Daily life and its pressures (`GHQ.md`, section 23, items 25 to 28, 31 to 33, 35 to 38):
//! the nightly journal, the canvas and hobbies, skills that fade, distractions, things that
//! break, bad nights, personal surprises, promotions, the lobby board and rumors, the weekly
//! vote and house rule, and deals between agents. All of it is app-side at zero tokens except
//! where an agent chooses or writes (a journal line, a post, a vote, a move), which goes
//! through `choice` and the call budget.

use std::collections::{BTreeMap, BTreeSet};

use serde::{Deserialize, Serialize};

fn unit(text: &str) -> f64 {
    (crate::world::seed(text) % 1_000_000) as f64 / 1_000_000.0
}

/// One skill's level and when it was last used.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct Skill {
    pub level: f64,
    pub last_used_day: u64,
}

/// An agent's job.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Job {
    pub level: u32,
    /// Good tasks since the last promotion.
    pub good: u32,
}

impl Default for Job {
    fn default() -> Job {
        Job { level: 1, good: 0 }
    }
}

pub const TITLES: [&str; 5] = ["Junior", "Associate", "Senior", "Lead", "Principal"];

impl Job {
    pub fn title(&self) -> &'static str {
        TITLES[(self.level.clamp(1, 5) - 1) as usize]
    }

    /// Pay factor for the level: a tenth more per level.
    pub fn pay_factor(&self) -> f64 {
        1.0 + 0.1 * f64::from(self.level.clamp(1, 5) - 1)
    }
}

/// A post on the lobby board.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Post {
    pub at_ms: u64,
    pub agent: String,
    /// win, complaint, gossip, news or own (the agent's own words).
    pub kind: String,
    pub text: String,
}

/// A rumor going round the common room.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Rumor {
    pub id: u64,
    pub about: String,
    pub text: String,
    /// Whether it is true (only the owner sees this).
    pub true_: bool,
    pub heard_by: BTreeSet<String>,
}

/// A deal between two agents: a loan or a sale.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Deal {
    pub id: String,
    pub from: String,
    pub to: String,
    /// `loan` (from lends to) or `sale` (from sells to: `item`).
    pub kind: String,
    pub coins: f64,
    #[serde(default)]
    pub item: Option<String>,
    /// The building day a loan falls due.
    pub due_day: u64,
    /// offered, accepted, refused, repaid, late, scammed.
    pub state: String,
}

/// A piece of pixel art: 16 rows of 16 palette indices (0 to 7) as letters a to h.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Art {
    pub at_ms: u64,
    pub agent: String,
    pub subject: String,
    pub palette: Vec<String>,
    pub rows: Vec<String>,
}

/// A broken thing in the building.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Broken {
    pub object: String,
    pub since_hour: u64,
    /// The agent on its way to fix it, and since when (building hour).
    #[serde(default)]
    pub fixer: Option<(String, u64)>,
}

/// Everything daily life remembers.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Daily {
    pub skills: BTreeMap<String, BTreeMap<String, Skill>>,
    pub jobs: BTreeMap<String, Job>,
    /// Per agent: hours in bed during its last night, and whether it is groggy today.
    pub slept: BTreeMap<String, f64>,
    /// Per agent: night hours seen so far this night (a night only counts when seen whole).
    pub night_seen: BTreeMap<String, f64>,
    pub groggy: BTreeSet<String>,
    /// Per agent: sick until this building hour.
    pub sick: BTreeMap<String, u64>,
    pub broken: Vec<Broken>,
    pub journals: BTreeMap<String, Vec<(u64, String)>>,
    pub art: Vec<Art>,
    /// Per agent: hobby name and hours spent on it this week.
    pub hobby_hours: BTreeMap<String, f64>,
    pub board: Vec<Post>,
    pub rumors: Vec<Rumor>,
    pub next_rumor: u64,
    /// This week's leader and house rule.
    pub leader: Option<String>,
    pub house_rule: Option<String>,
    pub votes: BTreeMap<String, String>,
    pub vote_week: Option<u64>,
    pub deals: Vec<Deal>,
    /// Per agent: distraction hours today (arcade, tv, scroll).
    pub play_hours: BTreeMap<String, f64>,
    /// The last building day the daily rolls ran.
    pub rolled: Option<u64>,
    /// Per agent: posts today (own words).
    pub posts_today: BTreeMap<String, (u64, u32)>,
}

/// Each agent's hobby, from its strongest specialty (pick).
pub fn hobby_of(specialty: &str) -> &'static str {
    match specialty {
        "coding" => "puzzle making",
        "reasoning" => "debate notes",
        "testing" => "model trains",
        "reading" => "poetry",
        "quick" => "juggling",
        "data" => "stamp collecting",
        "math" => "chess problems",
        "review" => "film reviews",
        _ => "sketching",
    }
}

/// Shows an agent can binge on the TV with no YouTube key yet (invented titles).
pub const SHOWS: &[&str] = &[
    "Kitchen Rescue",
    "Deep Sea Cities",
    "The Long Commute",
    "Robots at Home",
    "Island Builders",
    "Night Market",
];

/// Things that can break, by object kind (pick).
pub const BREAKABLE: &[&str] = &[
    "coffee_machine",
    "treadmill",
    "counter",
    "arcade",
    "tv",
    "fountain",
    "weights",
];

impl Daily {
    pub fn job(&mut self, agent: &str) -> &mut Job {
        self.jobs.entry(agent.to_owned()).or_default()
    }

    /// Practice: a skill grows a little and is marked used today.
    pub fn practice(&mut self, agent: &str, skill: &str, by: f64, day: u64) {
        let s = self
            .skills
            .entry(agent.to_owned())
            .or_default()
            .entry(skill.to_owned())
            .or_default();
        s.level += by;
        s.last_used_day = day;
    }

    /// Once a day: skills unused for `after` days lose `fade` of their level.
    pub fn fade(&mut self, day: u64, after: u32, fade: f64) -> Vec<(String, String)> {
        let mut faded = Vec::new();
        for (agent, skills) in &mut self.skills {
            for (name, s) in skills.iter_mut() {
                if day > s.last_used_day + u64::from(after) && s.level > 0.05 {
                    s.level *= 1.0 - fade;
                    faded.push((agent.clone(), name.clone()));
                }
            }
        }
        faded
    }

    /// A good task: a step towards promotion. Returns the new title when promoted.
    pub fn good_task(&mut self, agent: &str, per_level: u32) -> Option<&'static str> {
        let j = self.job(agent);
        j.good += 1;
        if j.level < 5 && j.good >= per_level.max(1) * j.level {
            j.level += 1;
            j.good = 0;
            return Some(j.title());
        }
        None
    }

    pub fn is_sick(&self, agent: &str, hour: u64) -> bool {
        self.sick.get(agent).is_some_and(|h| *h > hour)
    }

    pub fn is_broken(&self, object: &str) -> bool {
        self.broken.iter().any(|b| b.object == object)
    }

    /// Lobby board: newest last, 60 kept.
    pub fn post(&mut self, at_ms: u64, agent: &str, kind: &str, text: &str) {
        self.board.push(Post {
            at_ms,
            agent: agent.into(),
            kind: kind.into(),
            text: text.into(),
        });
        if self.board.len() > 60 {
            self.board.remove(0);
        }
    }

    /// Whether an agent may post its own words today (dial: posts per day).
    pub fn may_post(&mut self, agent: &str, day: u64, per_day: u32) -> bool {
        let e = self.posts_today.entry(agent.into()).or_insert((day, 0));
        if e.0 != day {
            *e = (day, 0);
        }
        if e.1 >= per_day {
            return false;
        }
        e.1 += 1;
        true
    }

    /// A new rumor about `about`: true from a real event line, or a made-up one.
    pub fn new_rumor(&mut self, about: &str, real: Option<&str>, seed: &str) -> &Rumor {
        const FALSE: &[&str] = &[
            "is secretly looking for another building",
            "has been sneaking extra desserts",
            "is saving up for an aquarium",
            "never actually reads in the library",
            "talks to the plants at night",
            "lost a big bet and hid it",
        ];
        let (text, true_) = match real {
            Some(t) => (format!("{about} {t}"), true),
            None => (
                format!(
                    "{about} {}",
                    FALSE[(crate::world::seed(seed) as usize) % FALSE.len()]
                ),
                false,
            ),
        };
        self.next_rumor += 1;
        self.rumors.push(Rumor {
            id: self.next_rumor,
            about: about.into(),
            text,
            true_,
            heard_by: BTreeSet::new(),
        });
        if self.rumors.len() > 40 {
            self.rumors.remove(0);
        }
        self.rumors.last().expect("just pushed")
    }

    /// The weekly count: most votes wins; a tie goes to the seeded pick among the tied.
    pub fn count_votes(&mut self, week: u64) -> Option<String> {
        let mut tally: BTreeMap<String, u32> = BTreeMap::new();
        for v in self.votes.values() {
            *tally.entry(v.clone()).or_default() += 1;
        }
        let top = tally.values().copied().max()?;
        let mut tied: Vec<String> = tally
            .into_iter()
            .filter(|(_, n)| *n == top)
            .map(|(a, _)| a)
            .collect();
        tied.sort();
        let pick =
            tied[(crate::world::seed(&format!("vote/{week}")) as usize) % tied.len()].clone();
        self.leader = Some(pick.clone());
        self.votes.clear();
        Some(pick)
    }

    /// Paints a 16 by 16 picture from the agent's chosen subject and palette, seeded so the same
    /// choice on the same day paints the same picture. Shapes: a sky band, a ground band, and the
    /// subject as a centred blob whose outline comes from the subject's words.
    pub fn paint(
        &mut self,
        at_ms: u64,
        agent: &str,
        subject: &str,
        palette: Vec<String>,
        day: u64,
    ) -> &Art {
        let s = crate::world::seed(&format!("{agent}/{subject}/{day}"));
        let mut rows = Vec::new();
        for y in 0..16 {
            let mut row = String::new();
            for x in 0..16 {
                let dx = x as f64 - 7.5;
                let dy = y as f64 - 8.0;
                let wobble = ((s >> ((x + y) % 32)) & 3) as f64 * 0.6;
                let r = (dx * dx + dy * dy * 1.3).sqrt();
                let idx = if r < 3.0 + wobble {
                    2 + ((s >> (x % 16)) & 1) as u8
                } else if r < 4.5 + wobble {
                    4
                } else if y >= 12 {
                    1
                } else if (s >> (y * 3 % 60)) & 7 == 0 && y < 5 {
                    5
                } else {
                    0
                };
                row.push((b'a' + idx) as char);
            }
            rows.push(row);
        }
        self.art.push(Art {
            at_ms,
            agent: agent.into(),
            subject: subject.into(),
            palette,
            rows,
        });
        if self.art.len() > 60 {
            self.art.remove(0);
        }
        self.art.last().expect("just pushed")
    }

    /// Today's personal surprises (seeded): (agent, "sick" or "bill", amount).
    pub fn surprises(day: u64, agents: &[String]) -> Vec<(String, &'static str, f64)> {
        let mut out = Vec::new();
        for a in agents {
            let r = unit(&format!("surprise/{day}/{a}"));
            if r < 0.025 {
                out.push((a.clone(), "sick", 0.0));
            } else if r < 0.06 {
                let amount = 5.0 + (unit(&format!("bill/{day}/{a}")) * 15.0).round();
                out.push((a.clone(), "bill", amount));
            }
        }
        out
    }

    /// Today's breakdown, if any (seeded): an object id from `candidates`.
    pub fn breakdown(day: u64, candidates: &[String]) -> Option<String> {
        if candidates.is_empty() || unit(&format!("break/{day}")) >= 0.3 {
            return None;
        }
        Some(
            candidates
                [(crate::world::seed(&format!("break/{day}/which")) as usize) % candidates.len()]
            .clone(),
        )
    }
}

/// Surprise bills (pick).
pub const BILLS: &[&str] = &[
    "a cracked phone screen",
    "a dentist visit",
    "a parking ticket",
    "a library fine",
    "new glasses",
];

/// A quiet rules check on words an agent wrote for a post (item 52): it can block a post, never
/// rewrite it. Blocks: empty or too long, links, money talk that sounds real, and anything
/// about the owner's own life. Returns why it is blocked.
pub fn rules_check(text: &str) -> Option<String> {
    let t = text.trim();
    if t.is_empty() {
        return Some("it was empty".into());
    }
    if t.chars().count() > 280 {
        return Some("it was too long".into());
    }
    let lower = t.to_lowercase();
    for bad in ["http", "www.", ".com", "@"] {
        if lower.contains(bad) {
            return Some("it had a link or a handle".into());
        }
    }
    for bad in [
        "real money",
        "usd",
        "dollar",
        "$",
        "bank account",
        "password",
        "venmo",
        "paypal",
    ] {
        if lower.contains(bad) {
            return Some("it talked about real money or accounts".into());
        }
    }
    for bad in [
        "cfg",
        "los ",
        "the owner's",
        "my owner",
        "home address",
        "phone number",
    ] {
        if lower.contains(bad) {
            return Some("it was about the owner".into());
        }
    }
    None
}
