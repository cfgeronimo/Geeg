//! The room's screen: what the agent is doing, as it does it (`ROOMS.md`, section 7).
//!
//! Every movement of data in the room is one event: a task arriving, the context sent to the
//! model, the model's reply, each tool call and its result, each file read or written, each
//! command. Every event carries a `purpose`, the reason that data moved, and the bytes and tokens
//! it cost. An event without a purpose is refused, so nothing moves without a reason.
//!
//! Events go to an append-only file, `.room/screen.jsonl`, and the newest are kept in memory for
//! the live view. A screen line shows a preview only; the full text stays in the log.

use std::collections::VecDeque;
use std::fs::{File, OpenOptions};
use std::io::{self, Write};
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};

/// What kind of movement an event records.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum EventKind {
    TaskReceived,
    InputPlaced,
    ContextBuilt,
    ModelCall,
    ModelReply,
    ToolCall,
    ToolResult,
    ApprovalAsked,
    ApprovalAnswered,
    Trimmed,
    Checkpoint,
    ModelPlugged,
    Waiting,
    Handoff,
    TaskFinished,
    Error,
}

/// One line on the screen.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct ScreenEvent {
    /// Counts up from 1 for the room's whole life, so events are in one order.
    pub seq: u64,
    /// Milliseconds since the Unix epoch, from the room's clock.
    pub at_ms: u64,
    pub kind: EventKind,
    /// The task the event belongs to, if any.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub task: Option<String>,
    /// Why this data moved. Never empty.
    pub purpose: String,
    /// A short look at what moved: a path, a command, the first words of a reply.
    pub preview: String,
    /// Bytes that moved.
    pub bytes: u64,
    /// Tokens it cost, when a model was involved.
    #[serde(default, skip_serializing_if = "is_zero")]
    pub tokens: u64,
}

fn is_zero(n: &u64) -> bool {
    *n == 0
}

/// What the caller fills in; the screen adds the order number and the time.
#[derive(Clone, Debug)]
pub struct Movement<'a> {
    pub kind: EventKind,
    pub purpose: &'a str,
    pub preview: &'a str,
    pub bytes: u64,
    pub tokens: u64,
}

impl<'a> Movement<'a> {
    pub fn new(kind: EventKind, purpose: &'a str, preview: &'a str) -> Movement<'a> {
        Movement {
            kind,
            purpose,
            preview,
            bytes: preview.len() as u64,
            tokens: 0,
        }
    }

    pub fn bytes(mut self, bytes: u64) -> Self {
        self.bytes = bytes;
        self
    }

    pub fn tokens(mut self, tokens: u64) -> Self {
        self.tokens = tokens;
        self
    }
}

#[derive(Debug, PartialEq, Eq)]
pub struct NoPurpose;

impl std::fmt::Display for NoPurpose {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "every event needs a purpose")
    }
}

/// A room's screen.
pub struct Screen {
    file: Option<File>,
    path: Option<PathBuf>,
    live: VecDeque<ScreenEvent>,
    keep: usize,
    preview_chars: usize,
    seq: u64,
    task: Option<String>,
    tokens_total: u64,
    bytes_total: u64,
}

impl Screen {
    /// A screen that writes to `<dir>/screen.jsonl` and continues its numbering.
    pub fn open(dir: &Path, keep: u32, preview_chars: u32) -> io::Result<Screen> {
        let path = dir.join("screen.jsonl");
        let seq = last_seq(&path);
        let file = OpenOptions::new().create(true).append(true).open(&path)?;
        Ok(Screen {
            file: Some(file),
            path: Some(path),
            live: VecDeque::new(),
            keep: keep.max(1) as usize,
            preview_chars: preview_chars.max(16) as usize,
            seq,
            task: None,
            tokens_total: 0,
            bytes_total: 0,
        })
    }

    /// A screen kept in memory only, for tests.
    pub fn in_memory(keep: u32, preview_chars: u32) -> Screen {
        Screen {
            file: None,
            path: None,
            live: VecDeque::new(),
            keep: keep.max(1) as usize,
            preview_chars: preview_chars.max(16) as usize,
            seq: 0,
            task: None,
            tokens_total: 0,
            bytes_total: 0,
        }
    }

    pub fn log_path(&self) -> Option<&Path> {
        self.path.as_deref()
    }

    pub fn set_task(&mut self, task: Option<String>) {
        self.task = task;
    }

    /// Records one movement. Refused without a purpose.
    pub fn record(&mut self, at_ms: u64, m: Movement<'_>) -> Result<&ScreenEvent, NoPurpose> {
        if m.purpose.trim().is_empty() {
            return Err(NoPurpose);
        }
        self.seq += 1;
        let event = ScreenEvent {
            seq: self.seq,
            at_ms,
            kind: m.kind,
            task: self.task.clone(),
            purpose: m.purpose.to_owned(),
            preview: preview(m.preview, self.preview_chars),
            bytes: m.bytes,
            tokens: m.tokens,
        };
        self.tokens_total += m.tokens;
        self.bytes_total += m.bytes;
        if let Some(file) = self.file.as_mut()
            && let Ok(line) = serde_json::to_string(&event)
        {
            // A screen that cannot write its log keeps working; the live view still shows it.
            let _ = writeln!(file, "{line}");
        }
        if self.live.len() == self.keep {
            self.live.pop_front();
        }
        self.live.push_back(event);
        Ok(self.live.back().expect("just pushed"))
    }

    /// The newest events, oldest first.
    pub fn live(&self) -> impl Iterator<Item = &ScreenEvent> {
        self.live.iter()
    }

    pub fn last_seq(&self) -> u64 {
        self.seq
    }

    pub fn tokens_total(&self) -> u64 {
        self.tokens_total
    }

    pub fn bytes_total(&self) -> u64 {
        self.bytes_total
    }
}

/// One line, at most `chars` characters, with line breaks shown as spaces.
pub fn preview(text: &str, chars: usize) -> String {
    let flat: String = text
        .chars()
        .map(|c| if c.is_control() { ' ' } else { c })
        .collect();
    if flat.chars().count() <= chars {
        flat
    } else {
        let mut cut: String = flat.chars().take(chars.saturating_sub(1)).collect();
        cut.push('…');
        cut
    }
}

fn last_seq(path: &Path) -> u64 {
    std::fs::read_to_string(path)
        .ok()
        .and_then(|text| {
            text.lines()
                .rev()
                .find_map(|line| serde_json::from_str::<ScreenEvent>(line).ok())
        })
        .map(|e| e.seq)
        .unwrap_or(0)
}
