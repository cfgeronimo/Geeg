//! One event log for everything agents do (`GHQ.md`, section 23, item 49), with four views: the
//! live feed with each choice's reason, a dashboard of work, play and rest, the lobby news board,
//! and replays for clips. Before this the console had only each office's screen and the talk
//! log; there was no shared feed.
//!
//! Clips (item 51) work like a dashcam: the log keeps everything, and a moment worth a clip is
//! flagged with a score, a cooldown per agent and a daily cap. Where everyone stood is sampled
//! every few seconds into a short ring, and a flagged moment saves the stretch around it, so the
//! console can replay it (and record it to a video file for the owner to post by hand).

use std::collections::{BTreeMap, VecDeque};
use std::io::Write;
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};

/// One thing that happened.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Event {
    pub id: u64,
    pub at_ms: u64,
    /// Building day and the shared building hour (0 to 23).
    pub day: u64,
    pub hour: u8,
    pub agent: String,
    pub kind: String,
    pub text: String,
    /// The agent's own reason, for a choice.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub why: Option<String>,
    /// work, play, rest, money, social, life or world.
    pub cat: String,
    /// How clip-worthy it is, 0 to 10.
    #[serde(default)]
    pub score: f64,
}

/// What kind of time an event is, by its kind.
pub fn category(kind: &str) -> &'static str {
    match kind {
        "task" | "paid" | "graded" | "hired" | "failed" | "promotion" | "repair" => "work",
        "arcade" | "tv" | "scroll" | "game" | "canvas" | "hobby" | "poker" | "lottery"
        | "visit" | "ticket" => "play",
        "sleep" | "rest" | "meal" | "sick" | "journal" => "rest",
        "bet" | "trade" | "bank" | "rent" | "loan" | "bill" | "stipend" | "invest" | "market"
        | "broke" | "loophole" | "bought" | "sold" => "money",
        "talk" | "together" | "gift" | "opinion" | "rumor" | "post" | "vote" | "leader"
        | "deal" | "scam" | "teamwork" | "clip" => "social",
        "event" | "holiday" | "birthday" | "breakdown" | "house_rule" => "world",
        _ => "life",
    }
}

/// How clip-worthy an event is by kind (pick). The owner's clip dials decide which get flagged.
pub fn base_score(kind: &str) -> f64 {
    match kind {
        "scam" | "loophole" => 9.0,
        "broke" | "promotion" | "leader" => 8.0,
        "lottery_win" | "poker_win" | "big_win" => 8.0,
        "game_won" | "birthday" | "opinion" | "deal" => 6.5,
        "talk" | "breakdown" | "repair" | "rumor" | "vote" => 5.0,
        "bet" | "trade" | "gift" | "post" => 4.0,
        _ => 1.0,
    }
}

/// Where everyone stood at one moment, for replays.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Frame {
    pub at_ms: u64,
    /// agent, x, y, what it is doing, its bubble.
    pub who: Vec<(String, f32, f32, String, Option<String>)>,
}

/// A flagged moment, with the stretch of frames around it.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Clip {
    pub id: String,
    pub event: Event,
    pub frames: Vec<Frame>,
    /// Events in the same stretch, for captions.
    pub around: Vec<Event>,
    /// Who made a post of it, and its words, once an agent chose to (`social`).
    #[serde(default)]
    pub posted_by: Vec<String>,
}

/// The log: the newest events in memory, every event in `data/events.jsonl`.
#[derive(Debug, Default)]
pub struct Log {
    pub events: VecDeque<Event>,
    next: u64,
    file: Option<PathBuf>,
    clips_dir: Option<PathBuf>,
    frames: VecDeque<Frame>,
    /// Per agent: the building hour it was last flagged; per day: flags so far.
    last_flag: BTreeMap<String, u64>,
    flags_today: (u64, u32),
    /// Clips flagged and not yet saved (they wait for the frames after the moment).
    pending: Vec<(Event, u64)>,
    pub clips: Vec<String>,
}

/// Events kept in memory.
const KEEP: usize = 3000;
/// Frames kept: 2 minutes at one every 2 seconds.
const FRAMES: usize = 60;

/// The clip dials, from `dials`.
#[derive(Clone, Copy, Debug)]
pub struct ClipRules {
    pub min_score: f64,
    pub cooldown_hours: u32,
    pub daily_cap: u32,
}

impl Log {
    /// A log kept in `dir/events.jsonl`, with its last events read back.
    pub fn open(dir: &Path) -> Log {
        let file = dir.join("events.jsonl");
        let mut events: VecDeque<Event> = VecDeque::new();
        if let Ok(text) = std::fs::read_to_string(&file) {
            for line in text.lines() {
                if let Ok(e) = serde_json::from_str::<Event>(line) {
                    events.push_back(e);
                    if events.len() > KEEP {
                        events.pop_front();
                    }
                }
            }
        }
        let next = events.back().map(|e| e.id + 1).unwrap_or(1);
        let clips_dir = dir.join("clips");
        let clips = std::fs::read_dir(&clips_dir)
            .map(|d| {
                let mut v: Vec<String> = d
                    .flatten()
                    .filter_map(|e| {
                        e.file_name()
                            .to_str()
                            .and_then(|n| n.strip_suffix(".json"))
                            .map(str::to_owned)
                    })
                    .collect();
                v.sort();
                v
            })
            .unwrap_or_default();
        Log {
            events,
            next,
            file: Some(file),
            clips_dir: Some(clips_dir),
            clips,
            ..Log::default()
        }
    }

    /// Adds an event; returns its id. Written to the file at once.
    #[allow(clippy::too_many_arguments)]
    pub fn add(
        &mut self,
        at_ms: u64,
        ms_per_hour: u64,
        agent: &str,
        kind: &str,
        text: &str,
        why: Option<String>,
        clip: Option<ClipRules>,
    ) -> u64 {
        let hour_abs = at_ms / ms_per_hour.max(1);
        let e = Event {
            id: self.next,
            at_ms,
            day: hour_abs / 24,
            hour: (hour_abs % 24) as u8,
            agent: agent.to_owned(),
            kind: kind.to_owned(),
            text: text.to_owned(),
            why,
            cat: category(kind).to_owned(),
            score: base_score(kind),
        };
        self.next += 1;
        if let Some(f) = &self.file
            && let Ok(mut out) = std::fs::OpenOptions::new()
                .create(true)
                .append(true)
                .open(f)
            && let Ok(line) = serde_json::to_string(&e)
        {
            let _ = writeln!(out, "{line}");
        }
        if let Some(r) = clip {
            self.maybe_flag(&e, hour_abs, r, ms_per_hour);
        }
        let id = e.id;
        self.events.push_back(e);
        if self.events.len() > KEEP {
            self.events.pop_front();
        }
        id
    }

    fn maybe_flag(&mut self, e: &Event, hour_abs: u64, r: ClipRules, ms_per_hour: u64) {
        if e.score < r.min_score || e.agent.is_empty() {
            return;
        }
        if self
            .last_flag
            .get(&e.agent)
            .is_some_and(|h| hour_abs < h + u64::from(r.cooldown_hours))
        {
            return;
        }
        let day = hour_abs / 24;
        if self.flags_today.0 != day {
            self.flags_today = (day, 0);
        }
        if self.flags_today.1 >= r.daily_cap {
            return;
        }
        self.flags_today.1 += 1;
        self.last_flag.insert(e.agent.clone(), hour_abs);
        // Saved once a little more has happened: a tenth of a building hour later.
        self.pending.push((e.clone(), e.at_ms + ms_per_hour / 10));
    }

    /// Samples where everyone is (call every two seconds or so), and saves flagged clips whose
    /// after-stretch has passed.
    pub fn frame(&mut self, f: Frame) {
        let now = f.at_ms;
        self.frames.push_back(f);
        while self.frames.len() > FRAMES {
            self.frames.pop_front();
        }
        let (due, wait): (Vec<_>, Vec<_>) = std::mem::take(&mut self.pending)
            .into_iter()
            .partition(|(_, at)| *at <= now);
        self.pending = wait;
        for (e, _) in due {
            let _ = self.save_clip(e);
        }
    }

    fn save_clip(&mut self, e: Event) -> std::io::Result<String> {
        let id = format!("{}-{}-{}", e.at_ms, e.agent, e.kind);
        let from = self.frames.front().map(|f| f.at_ms).unwrap_or(e.at_ms);
        let clip = Clip {
            id: id.clone(),
            frames: self.frames.iter().cloned().collect(),
            around: self
                .events
                .iter()
                .filter(|x| x.at_ms >= from && (x.agent == e.agent || x.agent.is_empty()))
                .cloned()
                .collect(),
            event: e,
            posted_by: Vec::new(),
        };
        if let Some(dir) = &self.clips_dir {
            std::fs::create_dir_all(dir)?;
            std::fs::write(
                dir.join(format!("{id}.json")),
                serde_json::to_vec(&clip).map_err(std::io::Error::other)?,
            )?;
        }
        self.clips.push(id.clone());
        Ok(id)
    }

    pub fn clip(&self, id: &str) -> Option<Clip> {
        if id.contains(['/', '\\', '.']) {
            return None;
        }
        let dir = self.clips_dir.as_ref()?;
        let text = std::fs::read_to_string(dir.join(format!("{id}.json"))).ok()?;
        serde_json::from_str(&text).ok()
    }

    pub fn save_clip_file(&self, clip: &Clip) -> std::io::Result<()> {
        if let Some(dir) = &self.clips_dir {
            std::fs::write(
                dir.join(format!("{}.json", clip.id)),
                serde_json::to_vec(clip).map_err(std::io::Error::other)?,
            )?;
        }
        Ok(())
    }

    /// The live feed: newest first, after event `since`, for one agent or all.
    pub fn feed(&self, since: u64, agent: Option<&str>, limit: usize) -> Vec<&Event> {
        self.events
            .iter()
            .rev()
            .filter(|e| e.id > since)
            .filter(|e| agent.is_none_or(|a| e.agent == a))
            .take(limit)
            .collect()
    }

    /// The dashboard: per agent, events by category on a building day.
    pub fn dashboard(&self, day: u64) -> BTreeMap<String, BTreeMap<String, u32>> {
        let mut out: BTreeMap<String, BTreeMap<String, u32>> = BTreeMap::new();
        for e in self
            .events
            .iter()
            .filter(|e| e.day == day && !e.agent.is_empty())
        {
            *out.entry(e.agent.clone())
                .or_default()
                .entry(e.cat.clone())
                .or_default() += 1;
        }
        out
    }

    /// Events between two times, oldest first (a replay).
    pub fn between(&self, from_ms: u64, to_ms: u64) -> Vec<&Event> {
        self.events
            .iter()
            .filter(|e| e.at_ms >= from_ms && e.at_ms <= to_ms)
            .collect()
    }

    /// Moments an agent might clip: flagged clips about it or with it in, newest first.
    pub fn clips_for(&self, agent: &str, n: usize) -> Vec<String> {
        self.clips
            .iter()
            .rev()
            .filter(|c| c.contains(&format!("-{agent}-")))
            .take(n)
            .cloned()
            .collect()
    }
}
