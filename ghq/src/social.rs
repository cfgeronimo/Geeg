//! Social accounts, clips and the TV (`GHQ.md`, section 23, items 29, 50 to 52, light
//! version). Plumbing only: each agent has an Instagram, a TikTok and a YouTube entry, labeled
//! as AI, each with the owner's own switch, off. Nothing posts publicly until the owner connects
//! a real account and turns its switch on (his step). No automated likes, follows or comments,
//! ever.
//!
//! Light version (the owner's "Yep"): one shared browser for every agent, asleep until a post
//! needs it; posts queued and sent one at a time; the TV is YouTube read as captions (a title and
//! a few caption lines go into the agent's memory), and a real video plays only when the owner
//! opens an agent's TV in the console. TikTok clips are exported for the owner to post by hand.
//!
//! The words of a post are the agent's own. A quiet rules check (`daily::rules_check`) can block
//! a post; it never rewrites one.

use std::collections::{BTreeMap, VecDeque};
use std::path::Path;

use serde::{Deserialize, Serialize};

pub const PLATFORMS: [&str; 3] = ["instagram", "tiktok", "youtube"];

/// One agent's account on one platform.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Account {
    pub agent: String,
    pub platform: String,
    /// Empty until the owner makes the account (his step).
    pub handle: String,
    /// Always shown as AI in its bio and on every post.
    pub labeled_ai: bool,
    /// The owner's switch for this account. Off: posts stay in the queue or the export folder.
    pub on: bool,
}

/// A post an agent made, waiting or done.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Queued {
    pub id: String,
    pub agent: String,
    pub platform: String,
    pub clip: Option<String>,
    pub words: String,
    pub at_ms: u64,
    /// queued, exported (for the owner to post by hand), blocked (why), sent.
    pub state: String,
    #[serde(default)]
    pub note: String,
}

/// A YouTube video the TV can show: its id, title, when it was published and a few caption
/// lines (what an agent "watches").
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Video {
    pub id: String,
    pub title: String,
    pub published: String,
    #[serde(default)]
    pub captions: Vec<String>,
}

/// The shared browser: asleep until a post needs it (light version).
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct Browser {
    pub awake: bool,
    pub woke_ms: u64,
    pub doing: String,
}

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Social {
    pub accounts: Vec<Account>,
    pub queue: VecDeque<Queued>,
    pub done: Vec<Queued>,
    pub browser: Browser,
    /// TV: videos found (older than 8 days, no sports or news), and what each agent last watched.
    pub videos: Vec<Video>,
    pub watched: BTreeMap<String, String>,
    pub next: u64,
}

impl Social {
    /// Makes sure every agent has its three accounts (off, labeled AI).
    pub fn ensure(&mut self, agents: &[String]) {
        for a in agents {
            for p in PLATFORMS {
                if !self
                    .accounts
                    .iter()
                    .any(|x| &x.agent == a && x.platform == p)
                {
                    self.accounts.push(Account {
                        agent: a.clone(),
                        platform: p.into(),
                        handle: String::new(),
                        labeled_ai: true,
                        on: false,
                    });
                }
            }
        }
    }

    pub fn account(&self, agent: &str, platform: &str) -> Option<&Account> {
        self.accounts
            .iter()
            .find(|a| a.agent == agent && a.platform == platform)
    }

    /// An agent's post: checked, then queued (or blocked). Returns the post's state.
    pub fn submit(
        &mut self,
        agent: &str,
        platform: &str,
        clip: Option<String>,
        words: &str,
        at_ms: u64,
    ) -> String {
        self.next += 1;
        let mut q = Queued {
            id: format!("{at_ms}-{}", self.next),
            agent: agent.into(),
            platform: platform.into(),
            clip,
            words: words.trim().into(),
            at_ms,
            state: "queued".into(),
            note: String::new(),
        };
        if let Some(why) = crate::daily::rules_check(words) {
            q.state = "blocked".into();
            q.note = why;
            self.done.push(q);
        } else {
            self.queue.push_back(q);
        }
        self.trim();
        self.done
            .last()
            .filter(|d| d.at_ms == at_ms && d.agent == agent)
            .map(|d| d.state.clone())
            .unwrap_or_else(|| "queued".into())
    }

    fn trim(&mut self) {
        while self.done.len() > 200 {
            self.done.remove(0);
        }
    }

    /// Works the queue one post at a time. With the account off (the default) or no real
    /// account, a post is exported to `export_dir` for the owner (TikTok clips for posting by
    /// hand). Returns the post handled, if any. Nothing is ever sent from here: sending waits for
    /// a real, connected account (the owner's step), so `sent` never happens yet.
    pub fn work_queue(&mut self, export_dir: &Path, now_ms: u64) -> Option<Queued> {
        let mut q = self.queue.pop_front()?;
        self.browser = Browser {
            awake: true,
            woke_ms: now_ms,
            doing: format!("preparing {}'s {} post", q.agent, q.platform),
        };
        let dir = export_dir.join(&q.agent).join(&q.platform);
        let file = dir.join(format!("{}.json", q.id));
        let ok = std::fs::create_dir_all(&dir).is_ok()
            && std::fs::write(
                &file,
                serde_json::to_vec_pretty(&serde_json::json!({
                    "agent": q.agent, "platform": q.platform, "words": q.words,
                    "clip": q.clip, "label": "Made by an AI agent in GHQ",
                }))
                .unwrap_or_default(),
            )
            .is_ok();
        q.state = "exported".into();
        q.note = if ok {
            let on = self
                .account(&q.agent, &q.platform)
                .is_some_and(|a| a.on && !a.handle.is_empty());
            if on {
                "account on, but posting waits for the account to be connected; exported for now"
                    .into()
            } else {
                "account off (the owner's switch); exported for posting by hand".into()
            }
        } else {
            "could not write the export file".into()
        };
        self.done.push(q.clone());
        self.trim();
        if self.queue.is_empty() {
            self.browser.awake = false;
            self.browser.doing = "asleep".into();
        }
        Some(q)
    }

    /// The next video for an agent's TV, if any are known.
    pub fn pick_video(&self, seed: u64) -> Option<&Video> {
        (!self.videos.is_empty()).then(|| &self.videos[(seed as usize) % self.videos.len()])
    }
}

/// YouTube for the TV (light version): needs the owner's key file (his step). Search finds
/// videos published more than 8 days ago, safe search strict, not sports (17) or news (25).
pub fn youtube_search(key: &str, query: &str, now_ms: u64) -> Result<Vec<Video>, String> {
    let before = crate::world::Date::from_ms(now_ms.saturating_sub(8 * 86_400_000));
    let stamp = format!(
        "{:04}-{:02}-{:02}T00:00:00Z",
        before.year, before.month, before.day
    );
    let agent = ureq::AgentBuilder::new()
        .timeout(std::time::Duration::from_secs(15))
        .build();
    let found: serde_json::Value = agent
        .get("https://www.googleapis.com/youtube/v3/search")
        .query("part", "snippet")
        .query("type", "video")
        .query("maxResults", "15")
        .query("safeSearch", "strict")
        .query("publishedBefore", &stamp)
        .query("q", query)
        .query("key", key)
        .call()
        .map_err(|e| match e {
            ureq::Error::Status(c, _) => format!("YouTube answered {c}"),
            other => format!("no answer from YouTube: {}", other.kind()),
        })?
        .into_json()
        .map_err(|e| e.to_string())?;
    let ids: Vec<String> = found["items"]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(|i| {
            i.pointer("/id/videoId")
                .and_then(|v| v.as_str())
                .map(str::to_owned)
        })
        .collect();
    if ids.is_empty() {
        return Ok(Vec::new());
    }
    let details: serde_json::Value = agent
        .get("https://www.googleapis.com/youtube/v3/videos")
        .query("part", "snippet")
        .query("id", &ids.join(","))
        .query("key", key)
        .call()
        .map_err(|e| match e {
            ureq::Error::Status(c, _) => format!("YouTube answered {c}"),
            other => format!("no answer from YouTube: {}", other.kind()),
        })?
        .into_json()
        .map_err(|e| e.to_string())?;
    Ok(filter_videos(&details))
}

/// Keeps videos that are not sports or news, from a `videos.list` answer.
pub fn filter_videos(v: &serde_json::Value) -> Vec<Video> {
    v["items"]
        .as_array()
        .into_iter()
        .flatten()
        .filter(|i| {
            !matches!(
                i.pointer("/snippet/categoryId").and_then(|c| c.as_str()),
                Some("17" | "25")
            )
        })
        .filter_map(|i| {
            Some(Video {
                id: i.get("id")?.as_str()?.to_owned(),
                title: i.pointer("/snippet/title")?.as_str()?.to_owned(),
                published: i
                    .pointer("/snippet/publishedAt")
                    .and_then(|p| p.as_str())
                    .unwrap_or("")
                    .to_owned(),
                captions: i
                    .pointer("/snippet/description")
                    .and_then(|d| d.as_str())
                    .unwrap_or("")
                    .lines()
                    .filter(|l| !l.trim().is_empty() && !l.contains("http"))
                    .take(3)
                    .map(|l| crate::screen::preview(l, 100))
                    .collect(),
            })
        })
        .collect()
}
