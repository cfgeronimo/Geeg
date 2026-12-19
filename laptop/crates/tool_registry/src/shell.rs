//! The workspace shell (`docs/ARCHITECTURE.md`, section 10; ADR 0010, points 12 and 13).
//!
//! A command starts in the task's workspace. Phase 2 builds no sandbox, so a command can still
//! reach outside it: every command is a side effect, and the owner's approval card warns when a
//! command names a path outside the workspace, uses the network, installs packages, asks for
//! raised privileges or deletes files.
//!
//! The environment a command is started with leaves out variables that look like keys, tokens
//! or passwords. That does not keep the keys from it: with no sandbox, a command can reach
//! anything the owner's Windows account can. It can read the owner's stored environment
//! variables, and it can unwrap the account's DPAPI files, such as the stored provider keys.
//! This is why `shell_run` always asks the owner, unless a grant covers it.
//!
//! On Windows a command runs in a job object, and the processes it starts, and theirs, join that
//! job. When the command ends, runs out of time or is canceled, the whole job is ended, so a
//! process it left running does not outlive it or keep its output open. A process started for
//! it by another service, such as the task scheduler, is not in the job, so the output is
//! waited for only a short time once the command has ended.

use std::io::{self, Read};
use std::path::Path;
use std::process::{Child, Command, Stdio};
use std::sync::{Arc, Mutex};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

use geeg_telemetry::Redactor;
use regex::Regex;

use crate::job::Job;

/// The most bytes of each stream kept: the end of it, where errors usually are.
pub const OUTPUT_MAX: usize = 64 * 1024;

/// How long the output readers are waited for once the command has ended. A process that
/// escaped the job could hold the output open for good; after this the readers are left to end
/// on their own.
const READERS_GRACE: Duration = Duration::from_secs(2);

/// How a command ended.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ShellOutcome {
    pub exit_code: Option<i32>,
    pub stdout: String,
    pub stderr: String,
    pub timed_out: bool,
    pub cancelled: bool,
    /// Output was cut to its end.
    pub truncated: bool,
}

impl ShellOutcome {
    /// What the model is told.
    pub fn for_model(&self) -> String {
        let mut out = String::new();
        if self.timed_out {
            out.push_str("The command ran out of time and was stopped.\n");
        } else if self.cancelled {
            out.push_str("The command was stopped because the run was canceled.\n");
        }
        match self.exit_code {
            Some(code) => out.push_str(&format!("exit code {code}\n")),
            None => out.push_str("no exit code\n"),
        }
        if self.truncated {
            out.push_str("[output cut to its last 64 KiB]\n");
        }
        if !self.stdout.is_empty() {
            out.push_str("--- stdout ---\n");
            out.push_str(&self.stdout);
            if !self.stdout.ends_with('\n') {
                out.push('\n');
            }
        }
        if !self.stderr.is_empty() {
            out.push_str("--- stderr ---\n");
            out.push_str(&self.stderr);
            if !self.stderr.ends_with('\n') {
                out.push('\n');
            }
        }
        out
    }

    /// Whether the command did what it was asked: it ended by itself with exit code 0.
    pub fn succeeded(&self) -> bool {
        self.exit_code == Some(0) && !self.timed_out && !self.cancelled
    }
}

/// The environment a command or an MCP server gets: the laptop's own, without anything that
/// looks like a secret.
pub fn scrubbed_env() -> Vec<(String, String)> {
    scrub(std::env::vars())
}

/// Leaves out every variable whose name says it holds a secret, or whose value looks like one.
pub fn scrub(vars: impl IntoIterator<Item = (String, String)>) -> Vec<(String, String)> {
    let redactor = Redactor::new();
    let secret_name = Regex::new(
        r"(?i)(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|COOKIE|SESSION|^ANTHROPIC_|^OPENAI_|^DEEPSEEK_|^AWS_|^AZURE_|^GOOGLE_|^GH_|^GITHUB_)",
    )
    .expect("a built-in pattern is valid");
    vars.into_iter()
        .filter(|(name, value)| !secret_name.is_match(name) && redactor.is_clean(value))
        .collect()
}

/// The end of a stream as it arrives, and whether anything before it was dropped.
type Kept = Arc<Mutex<(Vec<u8>, bool)>>;

/// Keeps the last [`OUTPUT_MAX`] bytes of a stream.
fn drain(mut stream: impl Read + Send + 'static) -> (JoinHandle<()>, Kept) {
    let kept = Arc::new(Mutex::new((Vec::new(), false)));
    let shared = kept.clone();
    let reader = std::thread::spawn(move || {
        let mut buffer = [0u8; 8 * 1024];
        loop {
            match stream.read(&mut buffer) {
                Ok(0) | Err(_) => break,
                Ok(read) => {
                    let mut guard = shared
                        .lock()
                        .unwrap_or_else(|poisoned| poisoned.into_inner());
                    guard.0.extend_from_slice(&buffer[..read]);
                    if guard.0.len() > OUTPUT_MAX * 2 {
                        let surplus = guard.0.len() - OUTPUT_MAX;
                        guard.0.drain(..surplus);
                        guard.1 = true;
                    }
                }
            }
        }
    });
    (reader, kept)
}

/// Waits for a reader until `deadline`. A reader still running then is left to end on its own.
fn finish(reader: JoinHandle<()>, deadline: Instant) {
    while !reader.is_finished() && Instant::now() < deadline {
        std::thread::sleep(Duration::from_millis(10));
    }
    if reader.is_finished() {
        let _ = reader.join();
    }
}

fn take(kept: &Kept) -> (String, bool) {
    let guard = kept.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
    let (bytes, mut truncated) = (&guard.0, guard.1);
    let start = bytes.len().saturating_sub(OUTPUT_MAX);
    truncated |= start > 0;
    (
        String::from_utf8_lossy(&bytes[start..]).into_owned(),
        truncated,
    )
}

/// The program that runs a command: Windows PowerShell on the laptop, with its output in UTF-8.
fn program(command: &str) -> Command {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        /// No console window opens for the command.
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        let mut program = Command::new("powershell.exe");
        program
            .args([
                "-NoLogo",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
            ])
            .arg(format!(
                "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; {command}"
            ))
            .creation_flags(CREATE_NO_WINDOW);
        program
    }
    #[cfg(not(windows))]
    {
        let mut program = Command::new("sh");
        program.arg("-c").arg(command);
        program
    }
}

/// Ends the command and everything it started: the whole job, or without one, the command's
/// process tree as taskkill finds it.
fn end_tree(child: &mut Child, job: Option<&Job>) {
    match job {
        Some(job) => job.end_all(),
        None => {
            #[cfg(windows)]
            {
                let _ = Command::new("taskkill")
                    .args(["/T", "/F", "/PID", &child.id().to_string()])
                    .stdin(Stdio::null())
                    .stdout(Stdio::null())
                    .stderr(Stdio::null())
                    .status();
            }
        }
    }
    let _ = child.kill();
}

/// Runs a command in `cwd`, waiting at most `timeout`, and stopping when `cancelled` says so.
pub fn run(
    command: &str,
    cwd: &Path,
    timeout: Duration,
    cancelled: &dyn Fn() -> bool,
) -> io::Result<ShellOutcome> {
    let mut child = program(command)
        .current_dir(cwd)
        .env_clear()
        .envs(scrubbed_env())
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()?;
    // Every process the command starts joins its job. Dropping the job, also on an early
    // return, ends them all.
    let job = Job::around(&child);
    let stdout = child
        .stdout
        .take()
        .ok_or_else(|| io::Error::other("no stdout"))?;
    let stderr = child
        .stderr
        .take()
        .ok_or_else(|| io::Error::other("no stderr"))?;
    let (out_reader, out) = drain(stdout);
    let (err_reader, err) = drain(stderr);
    let started = Instant::now();
    let (mut timed_out, mut stopped) = (false, false);
    let status = loop {
        if let Some(status) = child.try_wait()? {
            break Some(status);
        }
        if started.elapsed() >= timeout {
            timed_out = true;
        } else if cancelled() {
            stopped = true;
        }
        if timed_out || stopped {
            end_tree(&mut child, job.as_ref());
            break child.wait().ok();
        }
        std::thread::sleep(Duration::from_millis(50));
    };
    // What the command left running ends with it: a server started in the background, or a
    // process that inherited the output streams and would keep them open.
    if let Some(job) = &job {
        job.end_all();
    }
    // The readers end when every process that holds the streams has ended.
    let deadline = Instant::now() + READERS_GRACE;
    finish(out_reader, deadline);
    finish(err_reader, deadline);
    let (stdout, cut_out) = take(&out);
    let (stderr, cut_err) = take(&err);
    Ok(ShellOutcome {
        exit_code: status.and_then(|status| status.code()),
        stdout,
        stderr,
        timed_out,
        cancelled: stopped,
        truncated: cut_out || cut_err,
    })
}

/// What the owner should know before a command runs.
pub fn warnings(command: &str, workspace: &Path) -> Vec<String> {
    let mut out = Vec::new();
    let lower = command.to_ascii_lowercase();
    let root = workspace
        .to_string_lossy()
        .trim_start_matches(r"\\?\")
        .to_ascii_lowercase()
        .replace('/', "\\");

    // Paths outside the workspace.
    let absolute = Regex::new(r#"(?i)(?:^|[\s'"=(,;|>])((?:[a-z]:[\\/]|\\\\)[^\s'"|;,)<>]*)"#)
        .expect("a built-in pattern is valid");
    let mut outside: Vec<String> = absolute
        .captures_iter(command)
        .filter_map(|captures| captures.get(1).map(|path| path.as_str().to_string()))
        .filter(|path| {
            let normal = path.to_ascii_lowercase().replace('/', "\\");
            !(normal == root || normal.starts_with(&format!("{root}\\")))
        })
        .collect();
    let climbing = Regex::new(r"(?:^|[\s'\x22\\/=(])\.\.(?:[\\/]|$|[\s'\x22])")
        .expect("a built-in pattern is valid");
    if climbing.is_match(command) {
        outside.push("..".to_string());
    }
    let tilde = Regex::new(r"(?:^|[\s'\x22=(])~(?:[\\/]|$|[\s'\x22])")
        .expect("a built-in pattern is valid");
    for home in [
        "~",
        "$env:userprofile",
        "%userprofile%",
        "$home",
        "$env:appdata",
        "%appdata%",
        "$env:localappdata",
        "%localappdata%",
        "$env:temp",
        "%temp%",
        "$env:windir",
        "%windir%",
        "$env:programfiles",
        "%programfiles%",
    ] {
        let found = if home == "~" {
            tilde.is_match(command)
        } else {
            lower.contains(home)
        };
        if found {
            outside.push(home.to_string());
        }
    }
    outside.dedup();
    if !outside.is_empty() {
        out.push(format!(
            "It names a path outside the workspace: {}.",
            outside.into_iter().take(5).collect::<Vec<_>>().join(", ")
        ));
    }

    let words = |list: &[&str]| -> Vec<String> {
        list.iter()
            .filter(|word| {
                Regex::new(&format!(
                    r"(?i)(?:^|[^a-z0-9_\-.]){}(?:$|[^a-z0-9_\-])",
                    regex::escape(word)
                ))
                .is_ok_and(|pattern| pattern.is_match(command))
            })
            .map(|word| (*word).to_string())
            .collect()
    };

    let mut network = words(&[
        "curl",
        "wget",
        "invoke-webrequest",
        "iwr",
        "invoke-restmethod",
        "irm",
        "start-bitstransfer",
        "net.webclient",
        "ssh",
        "scp",
        "sftp",
        "ftp",
        "telnet",
        "nc",
        "ncat",
        "test-netconnection",
        "ping",
        "nslookup",
        "resolve-dnsname",
        "git clone",
        "git fetch",
        "git pull",
        "git push",
        "git ls-remote",
        "npm install",
        "npm i",
        "npm ci",
        "npm publish",
        "pnpm",
        "yarn",
        "pip install",
        "cargo install",
        "cargo publish",
        "winget",
        "choco",
        "scoop",
    ]);
    if lower.contains("http://") || lower.contains("https://") {
        network.push("a web address".to_string());
    }
    if !network.is_empty() {
        out.push(format!("It may use the network: {}.", network.join(", ")));
    }

    let installs = words(&[
        "npm install",
        "npm i",
        "npm ci",
        "pnpm add",
        "yarn add",
        "pip install",
        "cargo install",
        "winget install",
        "choco install",
        "scoop install",
        "install-module",
        "install-package",
    ]);
    if !installs.is_empty() {
        out.push(format!("It installs packages: {}.", installs.join(", ")));
    }

    let mut raised = words(&[
        "runas",
        "sudo",
        "gsudo",
        "psexec",
        "set-executionpolicy",
        "bcdedit",
        "netsh",
        "sc.exe",
        "new-service",
        "reg add",
        "reg delete",
    ]);
    if Regex::new(r"(?i)-verb\s+'?runas").is_ok_and(|pattern| pattern.is_match(command)) {
        raised.push("-Verb RunAs".to_string());
    }
    if lower.contains("hklm:") || lower.contains("hkey_local_machine") {
        raised.push("HKLM".to_string());
    }
    if !raised.is_empty() {
        out.push(format!(
            "It may ask for raised privileges: {}.",
            raised.join(", ")
        ));
    }

    let mut deletes = words(&[
        "rm -rf",
        "rm -r",
        "rd /s",
        "rmdir /s",
        "del /s",
        "del /q",
        "format-volume",
        "clear-disk",
        "git clean",
        "git reset --hard",
    ]);
    if Regex::new(r"(?i)remove-item\b[^|;]*-recurse").is_ok_and(|pattern| pattern.is_match(command))
    {
        deletes.push("Remove-Item -Recurse".to_string());
    }
    if !deletes.is_empty() {
        out.push(format!("It may delete files: {}.", deletes.join(", ")));
    }
    out
}
