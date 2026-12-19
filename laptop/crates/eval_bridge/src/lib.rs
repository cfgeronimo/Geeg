//! Starts the tester and keeps its budget ledger (`docs/ARCHITECTURE.md`, section 15; ADR 0012;
//! `docs/HARNESS_PLAN.md`).
//!
//! The tester is a Python sidecar in `tester/`. Only this crate starts it, and only when
//! `GEEG_EVAL=1`. It talks to the sidecar over the sidecar's standard streams ([`bridge`]) and
//! holds the run's ledger ([`ledger`]): 1.00 USD per run, no call without a reservation, no call
//! after a refusal. The tester never touches the app's database.

pub mod bridge;
pub mod ledger;

use std::fs::{self, File};
use std::io::{BufReader, Write};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};

pub use bridge::{Heard, MAX_LINE, Outcome, serve, serve_heard};
pub use ledger::{CAP_MICROS, Ledger, LedgerEvent};

/// What one run of the tester is.
#[derive(Debug)]
pub struct RunRequest {
    /// `deterministic`, `graded` or `optimize`.
    pub kind: String,
    pub scenarios: PathBuf,
    pub out: PathBuf,
    /// The folder `tester/`, which holds the package `geeg_tester`.
    pub tester_dir: PathBuf,
    pub simhost: PathBuf,
    pub seeds: Option<u32>,
    /// The program and arguments that start Python, such as `py -3.12`.
    pub python: Vec<String>,
    /// A key from the laptop's store, passed over the sidecar's standard input. `None` leaves
    /// the sidecar to `ANTHROPIC_API_KEY`, or to no key at all for a deterministic run.
    pub key: Option<geeg_secrets::Secret>,
    /// The sidecar is ended if it runs longer than this.
    pub time_limit: Duration,
    /// The sidecar is ended if it says nothing for this long. It sends a `progress` line at
    /// least after every scenario.
    pub idle_limit: Duration,
}

#[derive(Debug)]
pub enum RunError {
    /// `GEEG_EVAL=1` is not set.
    NotEnabled,
    BadRequest(String),
    Io(std::io::Error),
    /// The sidecar ran past its time and was ended.
    TimedOut,
    /// The sidecar stopped answering and was ended.
    Silent,
}

impl std::fmt::Display for RunError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            RunError::NotEnabled => f.write_str("the tester runs only when GEEG_EVAL=1"),
            RunError::BadRequest(why) => f.write_str(why),
            RunError::Io(error) => write!(f, "the tester could not be run: {error}"),
            RunError::TimedOut => f.write_str("the tester ran past its time and was ended"),
            RunError::Silent => f.write_str("the tester stopped answering and was ended"),
        }
    }
}

impl std::error::Error for RunError {}

impl From<std::io::Error> for RunError {
    fn from(error: std::io::Error) -> RunError {
        RunError::Io(error)
    }
}

/// Whether the tester may run: `GEEG_EVAL=1`.
pub fn enabled() -> bool {
    std::env::var("GEEG_EVAL").is_ok_and(|value| value.trim() == "1")
}

fn absolute(path: &Path) -> Result<PathBuf, RunError> {
    fs::canonicalize(path).map_err(|error| {
        RunError::BadRequest(format!("{} cannot be used: {error}", path.display()))
    })
}

/// Runs the tester once, with its own ledger, and returns how it ended.
pub fn run(request: RunRequest) -> Result<Outcome, RunError> {
    if !enabled() {
        return Err(RunError::NotEnabled);
    }
    if !matches!(
        request.kind.as_str(),
        "deterministic" | "graded" | "optimize"
    ) {
        return Err(RunError::BadRequest(format!(
            "{} is not a kind of run",
            request.kind
        )));
    }
    // A graded or optimize run needs a key, from the store or the environment: without one the
    // sidecar would wait for a key line that never comes.
    let key_in_environment =
        std::env::var("ANTHROPIC_API_KEY").is_ok_and(|key| !key.trim().is_empty());
    if request.kind != "deterministic" && request.key.is_none() && !key_in_environment {
        return Err(RunError::BadRequest(format!(
            "a {} run needs the Anthropic key: set ANTHROPIC_API_KEY, or pass --key-store with the app's providers folder",
            request.kind
        )));
    }
    let (program, prefix) = request
        .python
        .split_first()
        .ok_or_else(|| RunError::BadRequest("no Python to run".to_string()))?;
    fs::create_dir_all(&request.out)?;
    let out = absolute(&request.out)?;
    let scenarios = absolute(&request.scenarios)?;
    let simhost = absolute(&request.simhost)?;
    let tester = absolute(&request.tester_dir)?;
    let mut command = Command::new(program);
    command
        .args(prefix)
        .args([
            "-E",
            "-s",
            "-m",
            "geeg_tester",
            "run",
            "--kind",
            &request.kind,
        ])
        .arg("--scenarios")
        .arg(&scenarios)
        .arg("--out")
        .arg(&out)
        .arg("--simhost")
        .arg(&simhost)
        .current_dir(&tester)
        .env("GEEG_EVAL", "1")
        // How the sidecar knows the bridge holds its ledger (a graded or optimize run needs it).
        .env("GEEG_EVAL_BRIDGE", "1")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::from(File::create(out.join("sidecar.log"))?));
    if let Some(seeds) = request.seeds {
        command.arg("--seeds").arg(seeds.to_string());
    }
    // A deterministic run reads no key. For the others, a key from the store wins over the
    // environment: the sidecar reads the first line of its input only when the variable is unset.
    let key = request
        .key
        .as_ref()
        .filter(|_| request.kind != "deterministic");
    if key.is_some() {
        command.env_remove("ANTHROPIC_API_KEY");
    }
    let mut child = command.spawn()?;
    let mut stdin = child
        .stdin
        .take()
        .ok_or_else(|| RunError::BadRequest("no stdin".to_string()))?;
    let stdout = child
        .stdout
        .take()
        .ok_or_else(|| RunError::BadRequest("no stdout".to_string()))?;
    if let Some(key) = key {
        let text = std::str::from_utf8(key.expose())
            .map_err(|_| RunError::BadRequest("the stored key is not text".to_string()))?;
        let line = serde_json::json!({ "op": "key", "value": text }).to_string();
        stdin.write_all(line.as_bytes())?;
        stdin.write_all(b"\n")?;
        stdin.flush()?;
    }
    // A sidecar that runs past its time, or stops answering, is ended with all it started.
    let ended = Arc::new(AtomicBool::new(false));
    let stopped_why = Arc::new(std::sync::Mutex::new(None::<RunError>));
    let heard = Heard::new();
    let pid = child.id();
    let (watch_ended, watch_why, watch_heard) = (ended.clone(), stopped_why.clone(), heard.clone());
    let (limit, idle) = (request.time_limit, request.idle_limit);
    let watchdog = std::thread::spawn(move || {
        let started = Instant::now();
        while !watch_ended.load(Ordering::SeqCst) {
            let why = if started.elapsed() >= limit {
                Some(RunError::TimedOut)
            } else if watch_heard.silent_for() >= idle {
                Some(RunError::Silent)
            } else {
                None
            };
            if let Some(why) = why {
                if let Ok(mut slot) = watch_why.lock() {
                    *slot = Some(why);
                }
                end_tree(pid);
                return;
            }
            std::thread::sleep(Duration::from_millis(200));
        }
    });
    let mut ledger = Ledger::new(CAP_MICROS);
    let journal = File::create(out.join("budget.jsonl"))?;
    let served = serve_heard(BufReader::new(stdout), stdin, &mut ledger, journal, &heard);
    let _ = child.wait();
    ended.store(true, Ordering::SeqCst);
    let _ = watchdog.join();
    if let Some(why) = stopped_why.lock().ok().and_then(|mut slot| slot.take()) {
        return Err(why);
    }
    Ok(served?)
}

/// Ends the sidecar and anything it started.
fn end_tree(pid: u32) {
    #[cfg(windows)]
    let _ = Command::new("taskkill")
        .args(["/T", "/F", "/PID", &pid.to_string()])
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status();
    #[cfg(not(windows))]
    let _ = Command::new("kill").args(["-9", &pid.to_string()]).status();
}
