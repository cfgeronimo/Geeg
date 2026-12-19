//! The state of everything the clean list added (`GHQ.md`, section 23): the call budget, the
//! choices waiting for an answer, the bank, the games, daily life and the people's goings-on.
//! Kept in `data/sim.json`. The rules live in their own modules (`choice`, `bank`, `games`,
//! `daily`, `social`); this is only what they remember.

use std::collections::BTreeMap;
use std::path::Path;

use serde::{Deserialize, Serialize};

use crate::building::PlaceKind;
use crate::choice::{Budget, Menu};

/// What an option on a menu does when picked. The app carries it out; the model only names it.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(tag = "do", rename_all = "snake_case")]
pub enum Action {
    /// Keep doing what the routine says (the default of every free-time choice).
    Routine,
    /// Spend the next hours at a place, doing this.
    Go {
        place: PlaceKind,
        object: String,
        doing: String,
    },
    /// A distraction that pays nothing: `arcade`, `tv` or `scroll`.
    Distract {
        what: String,
    },
    /// Open the money menu (a second, separate call).
    Money,
    Canvas,
    Hobby,
    /// Play a board game with another agent.
    Game {
        with: String,
    },
    /// Write a post for the lobby board.
    Post,
    /// Make a clip of a moment and post it to its own account (`social`).
    Clip {
        clip: String,
    },
    /// Offer another agent a deal.
    Deal {
        with: String,
    },
    // ---- money ----
    Hold,
    Save {
        coins: f64,
    },
    Withdraw {
        coins: f64,
    },
    Repay {
        coins: f64,
    },
    Borrow {
        coins: f64,
    },
    PayRent,
    Buy {
        symbol: String,
        coins: f64,
    },
    Sell {
        symbol: String,
    },
    Bet {
        event: String,
        pick: usize,
        stake: f64,
    },
    Lottery {
        tickets: u32,
    },
    Invest {
        with: String,
        coins: f64,
    },
    // ---- other menus ----
    Vote {
        for_agent: String,
    },
    Rule {
        id: String,
    },
    Accept,
    Refuse,
    /// A debtor's answer when an agent-to-agent loan falls due.
    PayBack,
    AskTime,
    Default,
    Subject {
        what: String,
    },
    Move {
        index: usize,
    },
    /// Put a newly bought piece here in the agent's own room (item 18: it arranges its room).
    Place {
        x: i32,
        y: i32,
    },
    Style {
        bold: bool,
    },
    SitOut,
    Platform {
        name: String,
    },
}

/// A menu put to an agent and not yet answered.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Pending {
    pub agent: String,
    pub tag: String,
    pub kind: String,
    pub menu: Menu,
    pub actions: Vec<Action>,
    pub asked_ms: u64,
    /// What the app needs to carry the answer out (a deal's id, a game's id, a clip).
    #[serde(default)]
    pub extra: String,
}

/// A choice an agent made, with its reason, for its character page and the feed.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Made {
    pub at_ms: u64,
    pub kind: String,
    pub picked: String,
    pub why: String,
    /// True when no call was made (budget short, Geeg on the phone, or no answer): the default.
    pub default: bool,
    pub model: String,
}

/// An agent's current pick for its free hours (from a choice point).
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Doing {
    pub place: PlaceKind,
    pub object: String,
    pub doing: String,
    pub until_ms: u64,
}

/// Everything the clean list's systems remember.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Sim {
    pub budget: Budget,
    pub pending: Vec<Pending>,
    /// Per agent: the newest choices, newest last (30 kept).
    pub made: BTreeMap<String, Vec<Made>>,
    /// Per agent: what it chose to do now.
    pub doing: BTreeMap<String, Doing>,
    /// Per agent: the building hour of its last choice point.
    pub last_choice: BTreeMap<String, u64>,
    pub bank: crate::bank::Bank,
    pub games: crate::games::Games,
    pub daily: crate::daily::Daily,
    pub social: crate::social::Social,
    /// Speed tests: agent to tokens per second.
    pub speed: BTreeMap<String, f64>,
}

impl Sim {
    pub fn load(path: &Path) -> Sim {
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

    pub fn remember(&mut self, agent: &str, m: Made) {
        let v = self.made.entry(agent.to_owned()).or_default();
        v.push(m);
        if v.len() > 30 {
            v.remove(0);
        }
    }

    /// Whether this agent already has a menu waiting of this kind.
    pub fn waiting(&self, agent: &str, kind: &str) -> bool {
        self.pending
            .iter()
            .any(|p| p.agent == agent && p.kind == kind)
    }

    pub fn take_pending(&mut self, agent: &str, tag: &str) -> Option<Pending> {
        let i = self
            .pending
            .iter()
            .position(|p| p.agent == agent && p.tag == tag)?;
        Some(self.pending.remove(i))
    }
}
