//! Running one attempt of a task in its own folder (`docs/ARCHITECTURE.md`, section 13).
//!
//! - `shell`: `args.command`, run by `sh -c` in the task's folder.
//! - `script`: `args.script` written to a file in the folder, run by `args.interpreter` (`sh`
//!   unless the task says otherwise).
//! - `probe`: a read-only look at the phone, by `args.probe`: `device`, `battery`, `storage` or
//!   `uptime`. It starts no program.
//!
//! Output goes to `stdout.txt` and `stderr.txt` in the folder. The files the task names, in
//! `artifact_policy.required_names` and `args.collect`, are hashed after it ends, to be sent as
//! artifacts. A task is stopped, with every process it started, when its lease is lost, when
//! the laptop cancels it, or when its time runs out.

use std::fs::{self, File};
use std::io::{self, Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};
use std::process::Stdio;
use std::time::{Duration, Instant};

use geeg_protocol::messages::Packet;
use geeg_protocol::types::{Action, ErrorCode, LeaseId, ProtocolError, TaskId};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use tokio::sync::{mpsc, oneshot, watch};

use crate::clock::boot_ms;
use crate::platform::{Facts, Readings};

/// The longest summary a result carries (`task.result`'s schema).
pub const SUMMARY_MAX: usize = 4_000;

/// A task that writes more output than this is stopped: the phone's storage is not its own.
pub const OUTPUT_MAX_BYTES: u64 = 64 * 1024 * 1024;

/// How often a running task's lease and output are looked at.
const WATCH_EVERY: Duration = Duration::from_millis(500);

/// A file a task made, ready to be sent.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Made {
    pub name: String,
    pub path: PathBuf,
    pub sha256: String,
    pub size_bytes: u64,
}

/// Why a task stopped before it ended by itself.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Stopped {
    /// Its lease was lost or the laptop canceled it: no result is sent.
    Told,
    /// Its time ran out.
    TimedOut,
    /// It wrote more output than [`OUTPUT_MAX_BYTES`].
    TooMuchOutput,
}

/// How an attempt ended.
#[derive(Clone, Debug)]
pub struct Finished {
    pub task_id: TaskId,
    pub attempt: u32,
    pub lease_id: LeaseId,
    pub exit_code: Option<i32>,
    pub run_ms: u64,
    pub stopped: Option<Stopped>,
    pub summary: String,
    pub error: Option<ProtocolError>,
    pub made: Vec<Made>,
    /// What was run, for the ledger.
    pub what: String,
}

/// What a running task is: the way to stop it.
pub struct Handle {
    stop: Option<oneshot::Sender<()>>,
}

impl Handle {
    /// Stops the task and every process it started. The end comes as a [`Finished`].
    pub fn stop(&mut self) {
        if let Some(stop) = self.stop.take() {
            let _ = stop.send(());
        }
    }
}

/// One attempt to run.
pub struct Job {
    pub task_id: TaskId,
    pub attempt: u32,
    pub lease_id: LeaseId,
    pub packet: Packet,
    pub folder: PathBuf,
    pub facts: Facts,
    pub readings: Readings,
    /// When its lease runs out, on the phone's boot clock. The task is stopped then, whatever
    /// else the worker is doing, such as connecting again.
    pub lease: watch::Receiver<u64>,
    /// The worker's folder. Every process of a task carries it, so that one left over from a
    /// worker that stopped can be found and ended.
    pub home: PathBuf,
    /// The largest file the phone sends; a larger one is not collected.
    pub max_artifact_bytes: u64,
}

fn failure(code: ErrorCode, message: &str, retryable: bool) -> ProtocolError {
    ProtocolError {
        code,
        message: message.to_string(),
        retryable,
        diagnostics_ref: None,
    }
}

/// A name inside the task's folder that cannot leave it.
pub fn inside(folder: &Path, name: &str) -> Option<PathBuf> {
    let plain = !name.is_empty()
        && name.len() <= 200
        && !name.starts_with(['/', '\\'])
        && !name.contains(':')
        && name
            .split(['/', '\\'])
            .all(|part| !part.is_empty() && part != "." && part != "..")
        && !name.chars().any(char::is_control);
    plain.then(|| folder.join(name))
}

/// The names of the files the task must hand back.
fn wanted(packet: &Packet) -> Vec<String> {
    let mut names: Vec<String> = packet
        .artifact_policy
        .as_ref()
        .map(|policy| policy.required_names.clone())
        .unwrap_or_default();
    if let Some(Value::Array(extra)) = packet
        .inputs
        .args
        .as_ref()
        .and_then(|args| args.get("collect"))
    {
        for name in extra.iter().filter_map(Value::as_str) {
            if !names.iter().any(|seen| seen == name) {
                names.push(name.to_string());
            }
        }
    }
    names
}

/// SHA-256 and size of a file, read in pieces.
pub fn hash_file(path: &Path) -> io::Result<(String, u64)> {
    let mut file = File::open(path)?;
    let mut hasher = Sha256::new();
    let mut buffer = vec![0u8; 64 * 1024];
    let mut size = 0u64;
    loop {
        let read = file.read(&mut buffer)?;
        if read == 0 {
            break;
        }
        size += read as u64;
        hasher.update(&buffer[..read]);
    }
    let hash: String = hasher
        .finalize()
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect();
    Ok((hash, size))
}

/// The last `max` bytes of a file, as text.
pub fn tail(path: &Path, max: u64) -> String {
    let Ok(mut file) = File::open(path) else {
        return String::new();
    };
    let length = file.metadata().map_or(0, |meta| meta.len());
    let start = length.saturating_sub(max);
    if file.seek(SeekFrom::Start(start)).is_err() {
        return String::new();
    }
    let mut bytes = Vec::new();
    let _ = file.read_to_end(&mut bytes);
    String::from_utf8_lossy(&bytes).into_owned()
}

fn bounded(text: &str, max: usize) -> String {
    let trimmed = text.trim();
    if trimmed.len() <= max {
        return trimmed.to_string();
    }
    let mut start = trimmed.len() - max;
    while !trimmed.is_char_boundary(start) {
        start += 1;
    }
    trimmed[start..].to_string()
}

/// Starts the job. Its end is sent to `done`.
pub fn start(job: Job, done: mpsc::UnboundedSender<Finished>) -> Handle {
    let (stop, stopped) = oneshot::channel();
    tokio::spawn(async move {
        let finished = run(job, stopped).await;
        let _ = done.send(finished);
    });
    Handle { stop: Some(stop) }
}

async fn run(job: Job, stop: oneshot::Receiver<()>) -> Finished {
    let began = Instant::now();
    let mut finished = Finished {
        task_id: job.task_id,
        attempt: job.attempt,
        lease_id: job.lease_id,
        exit_code: None,
        run_ms: 0,
        stopped: None,
        summary: String::new(),
        error: None,
        made: Vec::new(),
        what: String::new(),
    };
    if let Err(error) = fs::create_dir_all(&job.folder) {
        finished.error = Some(failure(
            ErrorCode::Internal,
            &format!("The task's folder could not be made: {}.", error.kind()),
            true,
        ));
        return finished;
    }
    let args = job.packet.inputs.args.clone().unwrap_or_default();
    let command = match job.packet.inputs.action {
        Action::Probe => {
            let what = args
                .get("probe")
                .and_then(Value::as_str)
                .unwrap_or("device")
                .to_string();
            let report = probe(&what, &job.facts, &job.readings);
            let text = report.to_string();
            let _ = fs::write(job.folder.join("probe.json"), &text);
            finished.what = format!("probe {what}");
            finished.exit_code = Some(0);
            finished.summary = bounded(&text, SUMMARY_MAX);
            finished.made = collect_off_thread(&job).await;
            finished.run_ms = began.elapsed().as_millis() as u64;
            return finished;
        }
        Action::Shell => match args.get("command").and_then(Value::as_str) {
            Some(command) if !command.trim().is_empty() => command.to_string(),
            _ => {
                finished.error = Some(failure(
                    ErrorCode::BadMessage,
                    "A shell task needs args.command.",
                    false,
                ));
                return finished;
            }
        },
        Action::Script => {
            let Some(script) = args.get("script").and_then(Value::as_str) else {
                finished.error = Some(failure(
                    ErrorCode::BadMessage,
                    "A script task needs args.script.",
                    false,
                ));
                return finished;
            };
            let interpreter = args
                .get("interpreter")
                .and_then(Value::as_str)
                .unwrap_or("sh")
                .to_string();
            if let Err(error) = fs::write(job.folder.join("script"), script) {
                finished.error = Some(failure(
                    ErrorCode::Internal,
                    &format!("The script could not be written: {}.", error.kind()),
                    true,
                ));
                return finished;
            }
            format!("{interpreter} script")
        }
    };
    finished.what = command.clone();

    let limit = time_limit(&job.packet);
    let outcome = execute(&command, &job, limit, stop).await;
    finished.run_ms = began.elapsed().as_millis() as u64;
    match outcome {
        Err(error) => {
            finished.error = Some(failure(
                ErrorCode::Internal,
                &format!("The task could not be started: {}.", error.kind()),
                true,
            ));
        }
        Ok(Ended::Stopped(reason)) => {
            finished.stopped = Some(reason);
            match reason {
                Stopped::TimedOut => {
                    finished.error = Some(failure(
                        ErrorCode::DeadlineExceeded,
                        "The task ran out of time and was stopped.",
                        false,
                    ));
                }
                Stopped::TooMuchOutput => {
                    finished.error = Some(failure(
                        ErrorCode::Internal,
                        "The task wrote more than 64 MiB of output and was stopped.",
                        false,
                    ));
                }
                Stopped::Told => {}
            }
        }
        Ok(Ended::Exited(code)) => {
            finished.exit_code = code;
            let output = tail(&job.folder.join("stdout.txt"), SUMMARY_MAX as u64 * 2);
            let summary = if output.trim().is_empty() {
                tail(&job.folder.join("stderr.txt"), SUMMARY_MAX as u64 * 2)
            } else {
                output
            };
            finished.summary = bounded(&summary, SUMMARY_MAX);
            if code != Some(0) {
                // A program that is not there, or cannot run, will not be there next time.
                let retryable = !matches!(code, Some(126 | 127));
                let message = match code {
                    Some(code) => format!("The command ended with exit code {code}."),
                    None => "The command was ended by a signal.".to_string(),
                };
                finished.error = Some(failure(ErrorCode::Internal, &message, retryable));
            }
            finished.made = collect_off_thread(&job).await;
        }
    }
    finished
}

/// Hashes the files the task names on a thread of its own: a large file must not hold up the
/// worker's heartbeats and lease checks.
async fn collect_off_thread(job: &Job) -> Vec<Made> {
    let (folder, packet, max) = (
        job.folder.clone(),
        job.packet.clone(),
        job.max_artifact_bytes,
    );
    tokio::task::spawn_blocking(move || collect(&folder, &packet, max))
        .await
        .unwrap_or_default()
}

/// The task's own limit: its run-time budget or the time left before its deadline, whichever
/// is shorter.
fn time_limit(packet: &Packet) -> Option<Duration> {
    let budget = packet.budget.as_ref().and_then(|budget| budget.max_seconds);
    [budget, packet.remaining_s]
        .into_iter()
        .flatten()
        .min()
        .map(Duration::from_secs)
}

enum Ended {
    Exited(Option<i32>),
    Stopped(Stopped),
}

async fn execute(
    command: &str,
    job: &Job,
    limit: Option<Duration>,
    stop: oneshot::Receiver<()>,
) -> io::Result<Ended> {
    let stdout = File::create(job.folder.join("stdout.txt"))?;
    let stderr = File::create(job.folder.join("stderr.txt"))?;
    let mut program = shell(command);
    program
        .current_dir(&job.folder)
        .stdin(Stdio::null())
        .stdout(Stdio::from(stdout))
        .stderr(Stdio::from(stderr))
        .env("GEEG_TASK_ID", job.task_id.to_string())
        .env("GEEG_ATTEMPT", job.attempt.to_string())
        .env(crate::platform::TASK_MARK, &job.home)
        .kill_on_drop(true);
    let mut child = program.spawn()?;
    let pid = child.id();
    let mut lease = job.lease.clone();
    let folder = job.folder.clone();
    let watchdog = async move {
        loop {
            tokio::time::sleep(WATCH_EVERY).await;
            if boot_ms() >= *lease.borrow_and_update() {
                return Stopped::Told;
            }
            let written = ["stdout.txt", "stderr.txt"]
                .iter()
                .filter_map(|name| fs::metadata(folder.join(name)).ok())
                .map(|meta| meta.len())
                .fold(0u64, u64::saturating_add);
            if written > OUTPUT_MAX_BYTES {
                return Stopped::TooMuchOutput;
            }
        }
    };
    let deadline = async {
        match limit {
            Some(limit) => tokio::time::sleep(limit).await,
            None => std::future::pending().await,
        }
    };
    tokio::select! {
        status = child.wait() => {
            let code = status?.code();
            // Anything the task left running in the background ends with it: its lease is over.
            end_group(pid);
            Ok(Ended::Exited(code))
        }
        _ = stop => {
            end_all(&mut child, pid).await;
            Ok(Ended::Stopped(Stopped::Told))
        }
        why = watchdog => {
            end_all(&mut child, pid).await;
            Ok(Ended::Stopped(why))
        }
        _ = deadline => {
            end_all(&mut child, pid).await;
            Ok(Ended::Stopped(Stopped::TimedOut))
        }
    }
}

#[cfg(unix)]
fn shell(command: &str) -> tokio::process::Command {
    let mut program = tokio::process::Command::new("sh");
    program.arg("-c").arg(command);
    // Its own process group, so that stopping it stops everything it started.
    program.process_group(0);
    program
}

#[cfg(not(unix))]
fn shell(command: &str) -> tokio::process::Command {
    let mut program = tokio::process::Command::new("cmd.exe");
    program.args(["/d", "/s", "/c", command]);
    program
}

/// Ends every process of the task's group, on a phone. On a desktop it does nothing.
#[cfg_attr(not(unix), allow(unused_variables))]
fn end_group(pid: Option<u32>) {
    #[cfg(unix)]
    if let Some(pid) = pid
        .and_then(|pid| i32::try_from(pid).ok())
        .and_then(rustix::process::Pid::from_raw)
    {
        let _ = rustix::process::kill_process_group(pid, rustix::process::Signal::KILL);
    }
}

/// Stops the task's process and, on a phone, every process of its group.
async fn end_all(child: &mut tokio::process::Child, pid: Option<u32>) {
    end_group(pid);
    // On a desktop, where the worker only runs for tests, the shell's children are ended with
    // it by Windows' own tool for a process tree.
    #[cfg(not(unix))]
    if let Some(pid) = pid {
        let _ = tokio::process::Command::new("taskkill")
            .args(["/T", "/F", "/PID", &pid.to_string()])
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status()
            .await;
    }
    let _ = child.start_kill();
    let _ = tokio::time::timeout(Duration::from_secs(5), child.wait()).await;
}

/// True when the path, and each folder on the way to it below `folder`, is what it says and
/// no link: a link could hand back a file from outside the task's folder, such as the worker's
/// own key.
fn plain_file(folder: &Path, path: &Path, max: u64) -> bool {
    let Ok(relative) = path.strip_prefix(folder) else {
        return false;
    };
    let mut at = folder.to_path_buf();
    let parts: Vec<_> = relative.components().collect();
    for (index, part) in parts.iter().enumerate() {
        at.push(part);
        let Ok(meta) = fs::symlink_metadata(&at) else {
            return false;
        };
        let last = index + 1 == parts.len();
        let fine = if last {
            meta.file_type().is_file() && meta.len() <= max
        } else {
            meta.file_type().is_dir()
        };
        if !fine {
            return false;
        }
    }
    !parts.is_empty()
}

/// Hashes the files the task names. One that is missing, is a link, or is larger than the phone
/// sends is left out: the laptop then says what the task did not produce.
fn collect(folder: &Path, packet: &Packet, max: u64) -> Vec<Made> {
    let mut made = Vec::new();
    for name in wanted(packet) {
        let Some(path) = inside(folder, &name) else {
            continue;
        };
        if !plain_file(folder, &path, max) {
            continue;
        }
        if let Ok((sha256, size_bytes)) = hash_file(&path) {
            made.push(Made {
                name,
                path,
                sha256,
                size_bytes,
            });
        }
    }
    made
}

/// A read-only look at the phone.
pub fn probe(what: &str, facts: &Facts, readings: &Readings) -> Value {
    match what {
        "battery" => json!({
            "battery_pct": readings.battery_pct,
            "charging": readings.charging,
            "battery_temp_c": readings.battery_temp_c,
            "thermal_level": readings.thermal_level,
        }),
        "storage" => json!({
            "storage_total_mb": facts.storage_total_mb,
            "storage_free_mb": readings.storage_free_mb,
        }),
        "uptime" => json!({ "uptime_ms": boot_ms() }),
        _ => json!({
            "model": facts.model,
            "android_version": facts.android_version,
            "sdk_int": facts.sdk_int,
            "cpu_abi": facts.cpu_abi,
            "cores": facts.cores,
            "memory_mb": facts.memory_mb,
            "termux": facts.termux,
            "termux_api": facts.termux_api,
            "shizuku": facts.shizuku,
        }),
    }
}
