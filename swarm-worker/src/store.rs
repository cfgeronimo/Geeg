//! What the worker keeps on the phone, all in its own folder:
//!
//! - `state.json`: the laptop it is paired with, the results the laptop has not acknowledged,
//!   the results it recorded for each task and attempt, and how far its ledger was acknowledged.
//!   Written whole to a new file that then takes the old one's place, so a power cut leaves the
//!   old or the new, never half of one.
//! - `ledger.jsonl`: every action, one line each, only ever appended to (`docs/PROTOCOL.md`,
//!   section 12).
//! - `worker.key`: the identity key (see [`crate::identity`]).
//! - `tasks/{task}/{attempt}/`: each task's own folder.

use std::fs::{self, File, OpenOptions};
use std::io::{self, BufRead, BufReader, Write};
use std::path::{Path, PathBuf};

use geeg_protocol::messages::{LedgerEntry, TaskResult};
use geeg_protocol::types::TaskId;
use serde::{Deserialize, Serialize};
use uuid::Uuid;

/// How many recorded results are kept to answer an offer that comes twice.
const DONE_KEPT: usize = 200;

/// The worker's folder.
#[derive(Clone, Debug)]
pub struct Home {
    root: PathBuf,
}

impl Home {
    pub fn open(root: &Path) -> io::Result<Home> {
        fs::create_dir_all(root.join("tasks"))?;
        Ok(Home {
            root: root.to_path_buf(),
        })
    }

    pub fn root(&self) -> &Path {
        &self.root
    }

    pub fn key_path(&self) -> PathBuf {
        self.root.join("worker.key")
    }

    pub fn state_path(&self) -> PathBuf {
        self.root.join("state.json")
    }

    pub fn ledger_path(&self) -> PathBuf {
        self.root.join("ledger.jsonl")
    }

    /// The folder of one attempt of one task.
    pub fn task_dir(&self, task_id: TaskId, attempt: u32) -> PathBuf {
        self.root
            .join("tasks")
            .join(task_id.to_string())
            .join(attempt.to_string())
    }
}

/// The laptop the worker is paired with. Trust comes from the fingerprint alone.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct LaptopPin {
    /// Where it was reached: `host:port`.
    pub address: String,
    /// SHA-256 of its certificate, in hexadecimal.
    pub fingerprint: String,
    /// The worker's own id, as the laptop named it in `pair.done`.
    pub device_id: String,
    pub display_name: String,
}

/// A result the laptop has not acknowledged yet. It keeps its message id, so a repeat is known.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Pending {
    pub msg_id: Uuid,
    pub result: TaskResult,
}

/// A result recorded for a task and attempt, to send again if the same offer comes back.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Done {
    pub msg_id: Uuid,
    pub result: TaskResult,
}

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct State {
    #[serde(default)]
    pub laptop: Option<LaptopPin>,
    /// The number the next ledger entry gets. Numbers start at 1.
    #[serde(default)]
    pub next_ledger_seq: u64,
    /// Every entry up to this number is stored on the laptop.
    #[serde(default)]
    pub ledger_acked: u64,
    #[serde(default)]
    pub outbox: Vec<Pending>,
    /// Newest last.
    #[serde(default)]
    pub done: Vec<Done>,
}

impl State {
    pub fn load(path: &Path) -> io::Result<State> {
        match fs::read_to_string(path) {
            Ok(text) => serde_json::from_str(&text)
                .map_err(|_| io::Error::new(io::ErrorKind::InvalidData, "state.json is damaged")),
            Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(State {
                next_ledger_seq: 1,
                ..State::default()
            }),
            Err(error) => Err(error),
        }
    }

    /// Writes the whole state to a new file, then puts it in the old one's place.
    pub fn save(&self, path: &Path) -> io::Result<()> {
        let text = serde_json::to_string_pretty(self).map_err(|_| {
            io::Error::new(io::ErrorKind::InvalidData, "the state could not be written")
        })?;
        let temporary = path.with_extension("json.tmp");
        {
            let mut file = File::create(&temporary)?;
            file.write_all(text.as_bytes())?;
            file.sync_all()?;
        }
        fs::rename(&temporary, path)
    }

    /// The result recorded for a task and attempt, if there is one.
    pub fn done_for(&self, task_id: TaskId, attempt: u32) -> Option<&Done> {
        self.done
            .iter()
            .rev()
            .find(|done| done.result.task_id == task_id && done.result.attempt == attempt)
    }

    /// Records a result for its task and attempt, keeping the newest [`DONE_KEPT`].
    pub fn record_done(&mut self, done: Done) {
        self.done.retain(|old| {
            !(old.result.task_id == done.result.task_id
                && old.result.attempt == done.result.attempt)
        });
        self.done.push(done);
        let surplus = self.done.len().saturating_sub(DONE_KEPT);
        self.done.drain(..surplus);
    }
}

/// The ledger file. Lines are only ever added.
pub struct Ledger {
    path: PathBuf,
}

impl Ledger {
    pub fn new(path: PathBuf) -> Ledger {
        Ledger { path }
    }

    /// Adds one entry and puts it on the disk before it returns.
    pub fn append(&self, entry: &LedgerEntry) -> io::Result<()> {
        let mut line = serde_json::to_string(entry).map_err(|_| {
            io::Error::new(io::ErrorKind::InvalidData, "an entry could not be written")
        })?;
        line.push('\n');
        let mut file = OpenOptions::new()
            .create(true)
            .append(true)
            .open(&self.path)?;
        file.write_all(line.as_bytes())?;
        file.sync_data()
    }

    /// The entries with a number above `after`, oldest first, at most `limit`. A line that
    /// cannot be read (the end of a write a power cut stopped) is skipped.
    pub fn after(&self, after: u64, limit: usize) -> io::Result<Vec<LedgerEntry>> {
        let file = match File::open(&self.path) {
            Ok(file) => file,
            Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(Vec::new()),
            Err(error) => return Err(error),
        };
        let mut entries = Vec::new();
        for line in BufReader::new(file).lines() {
            let Ok(entry) = serde_json::from_str::<LedgerEntry>(&line?) else {
                continue;
            };
            if entry.seq > after {
                entries.push(entry);
                if entries.len() >= limit {
                    break;
                }
            }
        }
        Ok(entries)
    }
}
