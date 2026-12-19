//! How a room's commands are contained (`GHQ.md`, section 6).
//!
//! `ProcessSandbox` is always there: the command runs as a child process in the room's `work/`
//! folder, with a scrubbed environment, a wall-clock limit and an output cap. It is not a wall:
//! a command can still reach outside the folder, so every command is a side-effect call and asks
//! first unless the owner pre-approved `shell.run` for the room.
//!
//! `Container` and `Vm` are the stronger kinds. They need software on the device that is not
//! installed, so they report that plainly instead of running anything (`GHQ.md`, section 19, "What needs
//! installing").

use std::io::Read;
use std::path::Path;
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

use crate::spec::{SandboxKind, SandboxSpec};

/// What a command left behind.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct RunOutput {
    /// `None` when the command was stopped or could not start.
    pub exit_code: Option<i32>,
    pub stdout: String,
    pub stderr: String,
    pub timed_out: bool,
    /// Bytes dropped by the output cap.
    pub cut_bytes: u64,
    pub millis: u64,
}

impl RunOutput {
    /// The output as the model sees it: short, with the exit code and any cut said in words.
    pub fn for_model(&self) -> String {
        let mut out = String::new();
        match (self.exit_code, self.timed_out) {
            (_, true) => out.push_str("stopped: took too long\n"),
            (Some(code), _) => out.push_str(&format!("exit {code}\n")),
            (None, _) => out.push_str("did not finish\n"),
        }
        if !self.stdout.is_empty() {
            out.push_str(&self.stdout);
            if !self.stdout.ends_with('\n') {
                out.push('\n');
            }
        }
        if !self.stderr.is_empty() {
            out.push_str("stderr:\n");
            out.push_str(&self.stderr);
        }
        if self.cut_bytes > 0 {
            out.push_str(&format!("\n[{} more bytes cut]", self.cut_bytes));
        }
        out
    }
}

/// Runs a command for a room.
pub trait Sandbox: Send {
    fn kind(&self) -> SandboxKind;
    /// Whether it can run anything at all on this device, and if not, why.
    fn ready(&self) -> Result<(), String>;
    fn run(&self, command: &str, cwd: &Path) -> RunOutput;
}

/// A child process with limits.
pub struct ProcessSandbox {
    spec: SandboxSpec,
}

impl ProcessSandbox {
    pub fn new(spec: SandboxSpec) -> ProcessSandbox {
        ProcessSandbox { spec }
    }
}

/// Environment variables a command keeps. Everything else, including any key or token in the
/// room program's own environment, is dropped.
const KEEP_ENV: &[&str] = &[
    "PATH",
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "PATHEXT",
    "LANG",
    "TERM",
    "HOME",
    "USERPROFILE",
];

impl Sandbox for ProcessSandbox {
    fn kind(&self) -> SandboxKind {
        SandboxKind::Process
    }

    fn ready(&self) -> Result<(), String> {
        Ok(())
    }

    fn run(&self, command: &str, cwd: &Path) -> RunOutput {
        let started = Instant::now();
        let mut cmd = if cfg!(windows) {
            let mut c = Command::new("cmd");
            c.args(["/D", "/S", "/C", command]);
            c
        } else {
            let mut c = Command::new("sh");
            c.args(["-c", command]);
            c
        };
        cmd.current_dir(cwd)
            .env_clear()
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        for name in KEEP_ENV {
            if let Ok(value) = std::env::var(name) {
                cmd.env(name, value);
            }
        }
        // Temporary files stay in the room.
        cmd.env("TMP", cwd).env("TEMP", cwd).env("TMPDIR", cwd);
        hide_window(&mut cmd);
        own_group(&mut cmd);

        let mut child = match cmd.spawn() {
            Ok(child) => child,
            Err(e) => {
                return RunOutput {
                    exit_code: None,
                    stdout: String::new(),
                    stderr: format!("could not start: {e}"),
                    timed_out: false,
                    cut_bytes: 0,
                    millis: 0,
                };
            }
        };
        let cap = self.spec.max_output_bytes as usize;
        let out_reader = child.stdout.take().map(|s| reader(s, cap));
        let err_reader = child.stderr.take().map(|s| reader(s, cap / 4));
        let limit = Duration::from_secs(u64::from(self.spec.wall_seconds));
        let mut timed_out = false;
        let exit_code = loop {
            match child.try_wait() {
                Ok(Some(status)) => break status.code(),
                Ok(None) if started.elapsed() >= limit => {
                    timed_out = true;
                    kill_tree(child.id());
                    let _ = child.kill();
                    let _ = child.wait();
                    break None;
                }
                Ok(None) => std::thread::sleep(Duration::from_millis(20)),
                Err(_) => break None,
            }
        };
        // A command's own children can hold the pipes open after it ends; the readers are given
        // a short grace and then left behind rather than holding the room.
        let grace = Duration::from_millis(500);
        let (stdout, cut_out) = out_reader
            .and_then(|r| r.recv_timeout(grace).ok())
            .unwrap_or_default();
        let (stderr, cut_err) = err_reader
            .and_then(|r| r.recv_timeout(grace).ok())
            .unwrap_or_default();
        RunOutput {
            exit_code,
            stdout,
            stderr,
            timed_out,
            cut_bytes: cut_out + cut_err,
            millis: started.elapsed().as_millis() as u64,
        }
    }
}

/// Reads a stream to its end, keeping the first `cap` bytes and counting the rest.
fn reader<R: Read + Send + 'static>(
    mut stream: R,
    cap: usize,
) -> std::sync::mpsc::Receiver<(String, u64)> {
    let (tx, rx) = std::sync::mpsc::channel();
    std::thread::spawn(move || {
        let mut kept = Vec::new();
        let mut cut = 0u64;
        let mut buf = [0u8; 8192];
        loop {
            match stream.read(&mut buf) {
                Ok(0) | Err(_) => break,
                Ok(n) => {
                    let room = cap.saturating_sub(kept.len());
                    let take = room.min(n);
                    kept.extend_from_slice(&buf[..take]);
                    cut += (n - take) as u64;
                }
            }
        }
        let _ = tx.send((String::from_utf8_lossy(&kept).into_owned(), cut));
    });
    rx
}

/// Puts the command in a process group of its own, so a timeout stops everything it started.
#[cfg(unix)]
fn own_group(cmd: &mut Command) {
    use std::os::unix::process::CommandExt;
    cmd.process_group(0);
}

#[cfg(not(unix))]
fn own_group(_cmd: &mut Command) {}

/// Stops a command and every process it started.
fn kill_tree(pid: u32) {
    let mut killer = if cfg!(windows) {
        let mut c = Command::new("taskkill");
        c.args(["/T", "/F", "/PID", &pid.to_string()]);
        c
    } else {
        let mut c = Command::new("kill");
        c.args(["-KILL", "--", &format!("-{pid}")]);
        c
    };
    killer.stdout(Stdio::null()).stderr(Stdio::null());
    hide_window(&mut killer);
    let _ = killer.status();
}

#[cfg(windows)]
fn hide_window(cmd: &mut Command) {
    use std::os::windows::process::CommandExt;
    // CREATE_NO_WINDOW: no console window flashes on the owner's screen (house rule).
    cmd.creation_flags(0x0800_0000);
}

#[cfg(not(windows))]
fn hide_window(_cmd: &mut Command) {}

/// A stronger kind that this device cannot run yet. It runs nothing and says what is missing.
pub struct Unavailable {
    kind: SandboxKind,
    reason: String,
}

impl Unavailable {
    pub fn new(kind: SandboxKind) -> Unavailable {
        let reason = match kind {
            SandboxKind::Container => {
                "a container needs a container runtime (Docker Desktop or Podman) on this device; \
                 none is installed"
            }
            SandboxKind::Vm => {
                "a virtual machine per room needs a hypervisor (Hyper-V or VirtualBox) and a guest \
                 image on this device; none is set up"
            }
            SandboxKind::Process => "the process sandbox is always available",
        }
        .to_owned();
        Unavailable { kind, reason }
    }
}

impl Sandbox for Unavailable {
    fn kind(&self) -> SandboxKind {
        self.kind
    }

    fn ready(&self) -> Result<(), String> {
        Err(self.reason.clone())
    }

    fn run(&self, _command: &str, _cwd: &Path) -> RunOutput {
        RunOutput {
            exit_code: None,
            stdout: String::new(),
            stderr: format!("not run: {}", self.reason),
            timed_out: false,
            cut_bytes: 0,
            millis: 0,
        }
    }
}

/// The sandbox a manifest asks for.
pub fn for_spec(spec: SandboxSpec) -> Box<dyn Sandbox> {
    match spec.kind {
        SandboxKind::Process => Box::new(ProcessSandbox::new(spec)),
        other => Box::new(Unavailable::new(other)),
    }
}
