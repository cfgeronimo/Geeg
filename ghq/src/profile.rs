//! Each agent's character page: its status, its mood and its record (`GHQ.md`, section 12).
//!
//! All of it is worked out by the program from what already happened: tasks ended, tokens used,
//! hand-offs, model swaps, where the agent spends its free time. No model is asked, so it costs no
//! tokens. The record is kept in `data/agents/<id>/record.json` and grows over the agent's life.

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};

use crate::office::{Outcome, Status};

/// How the agent seems. Flavour only: it changes nothing about how the agent works.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Mood {
    /// Working now.
    Focused,
    /// Just finished a run of tasks well.
    Proud,
    /// Several of the last tasks failed.
    Frustrated,
    /// A lot of work in the last hour.
    Tired,
    /// Waiting for the owner's answer.
    Waiting,
    /// Hungry and thinking about food.
    Hungry,
    /// Nothing to do, nothing wrong.
    Relaxed,
    /// New here, or just given a new model.
    Curious,
}

/// One line in the agent's record.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Entry {
    pub at_ms: u64,
    pub kind: String,
    pub text: String,
}

/// What the agent has done over its life.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct Record {
    pub tasks_done: u64,
    pub tasks_failed: u64,
    /// Tasks done well within three model turns: quick, clean work.
    pub clean_runs: u64,
    pub tokens: u64,
    /// Experience per kind of work: one point per task that ended well, by the room's specialties.
    pub skill: BTreeMap<String, u64>,
    /// Successes in a row (negative: failures in a row).
    pub streak: i64,
    pub handoffs_sent: u64,
    pub models: Vec<String>,
    /// The newest entries last; only the newest `KEEP` are kept.
    pub history: Vec<Entry>,
    /// End times of recent tasks with their turns, for the workload in the last hour.
    #[serde(default)]
    pub recent: Vec<(u64, u32)>,
    /// Importance of the memories written since the last reflection (`memory::importance`).
    #[serde(default)]
    pub importance_since_reflection: u32,
    /// When the agent last reflected, and how many times on that building day.
    #[serde(default)]
    pub reflections: (u64, u32),
}

const KEEP: usize = 300;
const HOUR_MS: u64 = 3_600_000;

impl Record {
    /// Experience points: tasks done well count most, failures teach a little.
    pub fn xp(&self) -> u64 {
        self.tasks_done * 10 + self.clean_runs * 5 + self.tasks_failed * 2
    }

    /// Levels come at 50, 150, 300, 500… points.
    pub fn level(&self) -> u32 {
        let mut level = 1;
        let mut need = 50;
        let mut xp = self.xp();
        while xp >= need {
            xp -= need;
            level += 1;
            need += 50;
        }
        level
    }

    /// Turns worked in the hour before `now`.
    pub fn turns_last_hour(&self, now_ms: u64) -> u32 {
        self.recent
            .iter()
            .filter(|(at, _)| now_ms.saturating_sub(*at) < HOUR_MS)
            .map(|(_, t)| *t)
            .sum()
    }

    /// Adds a line to the story, for things noticed outside a task (meals, pay, gym).
    pub fn note(&mut self, at_ms: u64, kind: &str, text: String) {
        self.push(at_ms, kind, text);
    }

    fn push(&mut self, at_ms: u64, kind: &str, text: String) {
        if kind == "reflection" {
            self.importance_since_reflection = 0;
        } else {
            self.importance_since_reflection += crate::memory::importance(kind);
        }
        self.history.push(Entry {
            at_ms,
            kind: kind.into(),
            text,
        });
        if self.history.len() > KEEP {
            let cut = self.history.len() - KEEP;
            self.history.drain(..cut);
        }
    }

    /// Adds an ended task.
    pub fn task_ended(&mut self, outcome: &Outcome, specialties: &[String], clean: bool) {
        let before = self.level();
        let at = outcome.ended_ms;
        self.tokens += outcome.usage.total();
        self.recent.retain(|(t, _)| at.saturating_sub(*t) < HOUR_MS);
        self.recent.push((at, outcome.turns));
        self.handoffs_sent += outcome.handoffs.len() as u64;
        if outcome.status == Status::Succeeded {
            self.tasks_done += 1;
            if clean {
                self.clean_runs += 1;
            }
            for s in specialties {
                *self.skill.entry(s.clone()).or_default() += 1;
            }
            self.streak = self.streak.max(0) + 1;
            self.push(at, "task_done", short(&outcome.summary));
        } else {
            self.tasks_failed += 1;
            self.streak = self.streak.min(0) - 1;
            self.push(at, "task_failed", short(&outcome.summary));
        }
        for h in &outcome.handoffs {
            self.push(at, "handoff", format!("handed on: {}", short(&h.goal)));
        }
        let after = self.level();
        if after > before {
            self.push(at, "level_up", format!("reached level {after}"));
        }
        if self.streak == 5 || self.streak == 10 || self.streak == 25 {
            self.push(
                at,
                "milestone",
                format!("{} tasks in a row done well", self.streak),
            );
        }
    }

    /// The newest entry of a kind, such as the latest plan or reflection.
    pub fn latest(&self, kind: &str) -> Option<&Entry> {
        self.history.iter().rev().find(|e| e.kind == kind)
    }

    pub fn model_plugged(&mut self, at_ms: u64, label: &str) {
        if self.models.last().map(String::as_str) != Some(label) {
            self.models.push(label.to_owned());
            if self.models.len() > 20 {
                self.models.remove(0);
            }
            self.push(at_ms, "model", format!("now works with {label}"));
        }
    }
}

fn short(text: &str) -> String {
    crate::screen::preview(text.trim(), 140)
}

/// Inputs for the mood, all already known.
pub struct MoodInputs {
    pub working: bool,
    pub waiting_for_owner: bool,
    pub now_ms: u64,
    /// From the agent's vitals (`life`).
    pub tired: bool,
    pub hungry: bool,
}

/// The mood and the reason for it, in words.
pub fn mood(record: &Record, inputs: &MoodInputs) -> (Mood, String) {
    let turns = record.turns_last_hour(inputs.now_ms);
    if inputs.waiting_for_owner {
        return (Mood::Waiting, "waiting for the owner's yes or no".into());
    }
    // Tired comes from real heavy work: 60 model turns in an hour is a long stretch for a phone.
    if turns >= 60 {
        return (Mood::Tired, format!("{turns} model turns in the last hour"));
    }
    if inputs.tired {
        return (Mood::Tired, "low on energy after a lot of work".into());
    }
    if inputs.hungry && !inputs.working {
        return (Mood::Hungry, "hungry; heading for food".into());
    }
    if inputs.working {
        return (Mood::Focused, "on a task".into());
    }
    if record.streak <= -2 {
        return (
            Mood::Frustrated,
            format!("the last {} tasks failed", -record.streak),
        );
    }
    if record.streak >= 3 {
        return (
            Mood::Proud,
            format!("{} tasks in a row done well", record.streak),
        );
    }
    if record.tasks_done + record.tasks_failed == 0 {
        return (Mood::Curious, "no tasks yet".into());
    }
    (Mood::Relaxed, "nothing waiting".into())
}

/// Reads and writes records under `data/agents/`.
pub struct Records {
    dir: PathBuf,
}

impl Records {
    pub fn new(data_dir: &Path) -> Records {
        Records {
            dir: data_dir.join("agents"),
        }
    }

    /// Records kept in a folder of their own (`--memory DIR`).
    pub fn at(dir: &Path) -> Records {
        Records {
            dir: dir.to_path_buf(),
        }
    }

    fn path(&self, agent: &str) -> PathBuf {
        self.dir.join(agent).join("record.json")
    }

    pub fn load(&self, agent: &str) -> Record {
        std::fs::read_to_string(self.path(agent))
            .ok()
            .and_then(|t| serde_json::from_str(&t).ok())
            .unwrap_or_default()
    }

    pub fn save(&self, agent: &str, record: &Record) -> std::io::Result<()> {
        let path = self.path(agent);
        if let Some(dir) = path.parent() {
            std::fs::create_dir_all(dir)?;
        }
        let tmp = path.with_extension("json.tmp");
        std::fs::write(
            &tmp,
            serde_json::to_vec(record).map_err(std::io::Error::other)?,
        )?;
        std::fs::rename(tmp, path)
    }
}
