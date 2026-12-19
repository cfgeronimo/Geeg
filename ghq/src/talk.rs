//! Short real talks between agents (`GHQ.md`, section 22).
//!
//! When two idle agents on free local models share a place, the app may start a talk: two lines
//! each, one small call per line (at most 24 tokens out), each agent speaking from its persona,
//! its "who I am now" line, its card about the other, the place, and the talk so far. The app
//! then writes an outcome line to both records, updates what each last said to the other, and
//! moves their opinions by a zero-token score of the talk. Every talk is logged with the model
//! that spoke each line, so the owner can rate it. Capped: at most `per_agent_per_day` talks an
//! agent, and at most one new talk a building hour; the scripted chat lines stay as the fallback.
//!
//! Ideas borrowed (no code): Generative Agents (Apache-2.0) and AI Town (MIT) let agents talk
//! from their memories and relationships; AI Town caps how often they do.

use std::collections::BTreeMap;
use std::path::Path;

use serde::{Deserialize, Serialize};

/// One line in a talk.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Line {
    pub speaker: String,
    /// The model that said it.
    pub model: String,
    pub text: String,
}

/// One talk, as logged.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Talk {
    pub id: String,
    pub at_ms: u64,
    pub a: String,
    pub b: String,
    pub place: String,
    pub lines: Vec<Line>,
    /// The app's zero-token score, -3 to 3 (`score`).
    pub score: i32,
    /// The owner's thumbs up (true) or down (false), if given.
    #[serde(default)]
    pub rating: Option<bool>,
    /// Why it ended early, if it did.
    #[serde(default)]
    pub cut: Option<String>,
}

/// The settings, in `life.json` under `talk`.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct TalkRules {
    pub on: bool,
    /// Lines each agent says in one talk.
    pub lines_each: u32,
    pub per_agent_per_day: u32,
    /// Opinion points per point of the talk's score.
    pub opinion_per_point: f64,
    /// Talks kept in `data/talks.json`.
    pub keep: usize,
}

impl Default for TalkRules {
    fn default() -> TalkRules {
        TalkRules {
            on: true,
            lines_each: 2,
            per_agent_per_day: 3,
            opinion_per_point: 1.0,
            keep: 300,
        }
    }
}

/// The talk log and today's counts. Kept in `data/talks.json`.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct Talks {
    pub log: Vec<Talk>,
    /// Talks per agent on a building day: (day, agent) to count.
    #[serde(default)]
    pub today: BTreeMap<String, u32>,
    /// What one agent last said to another, keyed `speaker>listener`.
    #[serde(default)]
    pub last_said: BTreeMap<String, String>,
    /// Agents in a talk right now.
    #[serde(skip)]
    pub busy: Vec<String>,
}

impl Talks {
    pub fn load(path: &Path) -> Talks {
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

    pub fn count(&self, day: u64, agent: &str) -> u32 {
        self.today
            .get(&format!("{day}/{agent}"))
            .copied()
            .unwrap_or(0)
    }

    /// Whether these two may start a talk now.
    pub fn may_talk(&self, day: u64, a: &str, b: &str, rules: &TalkRules) -> bool {
        rules.on
            && a != b
            && !self.busy.iter().any(|x| x == a || x == b)
            && self.count(day, a) < rules.per_agent_per_day
            && self.count(day, b) < rules.per_agent_per_day
    }

    /// Marks a talk started: both are busy, and it counts for today.
    pub fn start(&mut self, day: u64, a: &str, b: &str) {
        for x in [a, b] {
            self.busy.push(x.to_owned());
            *self.today.entry(format!("{day}/{x}")).or_default() += 1;
        }
        // Old days' counts are not needed.
        self.today.retain(|k, _| {
            k.split('/')
                .next()
                .and_then(|d| d.parse::<u64>().ok())
                .is_some_and(|d| d + 1 >= day)
        });
    }

    /// Logs a finished (or cut) talk and frees both.
    pub fn finish(&mut self, talk: Talk, keep: usize) {
        self.busy.retain(|x| x != &talk.a && x != &talk.b);
        for l in &talk.lines {
            let to = if l.speaker == talk.a {
                &talk.b
            } else {
                &talk.a
            };
            self.last_said
                .insert(format!("{}>{to}", l.speaker), l.text.clone());
        }
        self.log.push(talk);
        if self.log.len() > keep {
            let cut = self.log.len() - keep;
            self.log.drain(..cut);
        }
    }

    pub fn last_said(&self, speaker: &str, listener: &str) -> Option<&str> {
        self.last_said
            .get(&format!("{speaker}>{listener}"))
            .map(String::as_str)
    }

    /// The owner's thumbs up or down on a talk.
    pub fn rate(&mut self, id: &str, up: bool) -> bool {
        match self.log.iter_mut().find(|t| t.id == id) {
            Some(t) => {
                t.rating = Some(up);
                true
            }
            None => false,
        }
    }
}

/// The prompt for one line: the place, the card about the other, and the talk so far. The
/// agent's persona and "who I am now" line come with every small call.
pub fn prompt(other_name: &str, place: &str, card: &str, so_far: &[(String, String)]) -> String {
    let mut s = format!("You are in the {place} with {other_name}. {card}\n");
    if so_far.is_empty() {
        s.push_str("You start the talk.\n");
    } else {
        s.push_str("The talk so far:\n");
        for (who, text) in so_far {
            s.push_str(&format!("{who}: {text}\n"));
        }
    }
    s.push_str(&format!(
        "Say one short line to {other_name}, as yourself. Reply with the line only."
    ));
    s
}

const WARM: &[&str] = &[
    "thanks",
    "thank",
    "glad",
    "great",
    "good",
    "nice",
    "love",
    "fun",
    "help",
    "friend",
    "welcome",
    "enjoy",
    "happy",
    "agree",
    "together",
    "well done",
    "sure",
];
const COLD: &[&str] = &[
    "hate", "annoying", "annoyed", "bad", "angry", "worst", "stupid", "leave me", "rival",
    "tired of", "never", "shut", "wrong", "blame",
];

/// The app's score for a talk, zero tokens: warm words minus cold words over all its lines,
/// from -3 to 3. A line that is empty, very long, or the same as the line before scores -1.
pub fn score(lines: &[Line]) -> i32 {
    let mut s = 0i32;
    let mut before = "";
    for l in lines {
        let t = l.text.to_ascii_lowercase();
        if t.trim().is_empty() || t.len() > 160 || t == before {
            s -= 1;
        }
        s += WARM.iter().filter(|w| t.contains(*w)).count() as i32;
        s -= COLD.iter().filter(|w| t.contains(*w)).count() as i32;
        before = &l.text;
    }
    s.clamp(-3, 3)
}

/// The outcome line each agent keeps: who, where, and what the other said first.
pub fn outcome_line(other: &str, place: &str, lines: &[Line]) -> String {
    let theirs = lines
        .iter()
        .find(|l| l.speaker == other)
        .map(|l| l.text.as_str());
    match theirs {
        Some(t) => format!(
            "talked with {other} in the {place}; {other} said: \"{}\"",
            crate::screen::preview(t, 80)
        ),
        None => format!("talked with {other} in the {place}"),
    }
}
