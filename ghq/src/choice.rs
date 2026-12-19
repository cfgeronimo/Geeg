//! Choices built around the phones' small local models (`GHQ.md`, section 23, rules 1, 3, 10
//! and item 46). Every choice an agent makes goes the same way: a short prompt, a short menu (at
//! most six options), the agent's coins and what is due, and the model answers with one number
//! and why. The app does the walking, the money and the memory. A reply that names no option on
//! the menu keeps the routine (the menu's first option), so a bad answer costs only the call.
//!
//! The call budget (rule 10): each agent has so many model calls a building day (40, or set by
//! its phone's speed test). When calls run short they are cut in a fixed order, lowest first:
//! board games, canvas and hobbies, clip captions, board posts, money moves (the default is to
//! hold), choice points, then talks. Work, eating, rent and sleep never need a call; the nightly
//! journal is always kept. Talks are protected: their share is held back for them first.

use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};

/// At most this many options on a menu (pick).
pub const MAX_OPTIONS: usize = 6;
/// Prompts stay under this many words (pick).
pub const MAX_WORDS: usize = 300;

/// A choice put to an agent.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Menu {
    /// What the choice is about, in one line.
    pub question: String,
    /// The options; the first is the default (the routine, or holding).
    pub options: Vec<String>,
    /// The agent's coins and what is due, shown in every choice.
    pub purse: String,
    /// A line or two of what matters now (recent memories, the board, the market).
    #[serde(default)]
    pub context: String,
}

impl Menu {
    pub fn new(question: &str, options: Vec<String>, purse: &str) -> Menu {
        let mut options = options;
        options.truncate(MAX_OPTIONS);
        Menu {
            question: question.into(),
            options,
            purse: purse.into(),
            context: String::new(),
        }
    }

    pub fn with_context(mut self, context: &str) -> Menu {
        self.context = context.into();
        self
    }

    /// The prompt: purse, context, question, numbered options, and the answer's form. Cut to
    /// stay under `MAX_WORDS`.
    pub fn prompt(&self) -> String {
        let mut out = String::new();
        out.push_str(&self.purse);
        out.push('\n');
        if !self.context.trim().is_empty() {
            out.push_str(self.context.trim());
            out.push('\n');
        }
        out.push_str(&self.question);
        out.push('\n');
        for (i, o) in self.options.iter().enumerate() {
            out.push_str(&format!("{}. {o}\n", i + 1));
        }
        out.push_str("Reply with one line: the number, a colon, and why in a few words.");
        cut_words(&out, MAX_WORDS)
    }
}

/// Cuts text to at most `max` words, keeping its last line (the answer's form).
pub fn cut_words(text: &str, max: usize) -> String {
    let words = text.split_whitespace().count();
    if words <= max {
        return text.to_owned();
    }
    let (body, last) = text.rsplit_once('\n').unwrap_or((text, ""));
    let keep = max.saturating_sub(last.split_whitespace().count());
    let mut out = Vec::new();
    let mut n = 0;
    for line in body.lines() {
        let w = line.split_whitespace().count();
        if n + w > keep {
            break;
        }
        n += w;
        out.push(line);
    }
    format!("{}\n{last}", out.join("\n"))
}

/// Reads the model's answer: `3: because...`, `3 - because`, `Option 3`, or the option's own
/// words. Returns the 0-based option and the reason, or `None` when it names nothing on the menu.
pub fn parse(reply: &str, options: &[String]) -> Option<(usize, String)> {
    let line = reply
        .lines()
        .map(str::trim)
        .find(|l| !l.is_empty())
        .unwrap_or("");
    let why_of = |l: &str| {
        let rest = l
            .split_once([':', '-', '.', ')'])
            .map(|(_, r)| r)
            .unwrap_or("")
            .trim();
        crate::screen::preview(rest, 120)
    };
    if let Some(i) = line.find(|c: char| c.is_ascii_digit())
        && i < 12
    {
        let digits: String = line[i..].chars().take_while(char::is_ascii_digit).collect();
        if let Ok(n) = digits.parse::<usize>()
            && (1..=options.len()).contains(&n)
        {
            return Some((n - 1, why_of(line)));
        }
    }
    let lower = line.to_lowercase();
    options
        .iter()
        .position(|o| !o.is_empty() && lower.contains(&o.to_lowercase()))
        .map(|i| (i, why_of(line)))
}

/// The kinds of calls, in the order they are cut when calls run short (lowest first).
pub const CUT_ORDER: &[&str] = &[
    "board_game",
    "canvas",
    "caption",
    "post",
    "money",
    "choice",
    "talk",
];

/// Calls never cut: the journal (rule 10), and work, which runs as tasks and never waits on
/// this budget.
pub const ALWAYS: &[&str] = &["journal", "task", "check"];

/// Calls held back for a kind before anything cut earlier may spend them (pick): talks first
/// (rule 5), then a couple each for choices and money moves.
pub fn reserve(kind: &str) -> u32 {
    match kind {
        "talk" => 6,
        "choice" => 4,
        "money" => 2,
        "journal" => 1,
        _ => 0,
    }
}

/// Per agent: calls used today by kind, and today's allowance.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct Budget {
    pub day: u64,
    pub used: BTreeMap<String, BTreeMap<String, u32>>,
    /// Calls a day per agent, from its phone's speed test; absent means the dial's number.
    pub allowance: BTreeMap<String, u32>,
    /// Calls refused today because the budget was short, by agent and kind.
    pub cut: BTreeMap<String, BTreeMap<String, u32>>,
}

impl Budget {
    fn roll(&mut self, day: u64) {
        if self.day != day {
            self.day = day;
            self.used.clear();
            self.cut.clear();
        }
    }

    pub fn allowance_of(&self, agent: &str, default: u32) -> u32 {
        self.allowance.get(agent).copied().unwrap_or(default)
    }

    pub fn used_by(&self, agent: &str) -> u32 {
        self.used.get(agent).map(|m| m.values().sum()).unwrap_or(0)
    }

    /// Whether a call of `kind` may go now, and if so counts it. Kinds never cut always go.
    /// Otherwise it goes only if, after it, enough is left for the reserves of every kind cut
    /// later than it (not yet spent today).
    pub fn take(&mut self, agent: &str, kind: &str, day: u64, default: u32) -> bool {
        self.roll(day);
        let allowance = self.allowance_of(agent, default);
        let used = self.used_by(agent);
        let ok = if ALWAYS.contains(&kind) {
            true
        } else {
            let rank = CUT_ORDER.iter().position(|k| *k == kind).unwrap_or(0);
            let mine = self.used.get(agent);
            let held: u32 = CUT_ORDER[rank + 1..]
                .iter()
                .chain(ALWAYS.iter())
                .map(|k| {
                    let spent = mine.and_then(|m| m.get(*k)).copied().unwrap_or(0);
                    reserve(k).saturating_sub(spent)
                })
                .sum();
            used + 1 + held <= allowance
        };
        let map = if ok { &mut self.used } else { &mut self.cut };
        *map.entry(agent.to_owned())
            .or_default()
            .entry(kind.to_owned())
            .or_default() += 1;
        ok
    }

    /// Calls a day from a speed test: tokens per second times 8, between 16 and 60 (pick:
    /// a phone at 5 tokens a second gets the standard 40).
    pub fn from_speed(tokens_per_second: f64) -> u32 {
        ((tokens_per_second * 8.0).round() as i64).clamp(16, 60) as u32
    }
}

/// The purse line every choice shows (item 46).
pub fn purse_line(coins: f64, savings: f64, rent: f64, rent_in_days: u32, owed: f64) -> String {
    let mut s = format!("You have {coins:.0} coins");
    if savings > 0.5 {
        s.push_str(&format!(" and {savings:.0} saved"));
    }
    s.push_str(&format!(
        ". Rent {rent:.0} is due in {rent_in_days} day{}.",
        if rent_in_days == 1 { "" } else { "s" }
    ));
    if owed > 0.5 {
        s.push_str(&format!(" You owe {owed:.0}."));
    }
    s
}
