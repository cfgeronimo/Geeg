//! What the phone is and how it is doing: the facts for the manifest, and the readings for each
//! heartbeat (`docs/PROTOCOL.md`, sections 5 and 6).
//!
//! On a phone the worker reads Android's properties with `getprop`, the battery through
//! Termux's API add-on (`termux-battery-status`) when it is there, free space from the file
//! system, and Shizuku through `rish` when it is installed. Each reading may be missing: the
//! worker reports what it can. Nothing here needs root, and no reading starts or stops anything.

use std::path::Path;
use std::process::{Command, Stdio};
use std::sync::{Arc, Mutex};
use std::time::Duration;

/// What does not change while the worker runs.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Facts {
    pub model: String,
    pub android_version: String,
    pub sdk_int: u32,
    pub cpu_abi: Option<String>,
    pub cores: u32,
    pub memory_mb: u64,
    pub storage_total_mb: Option<u64>,
    /// Inside Termux.
    pub termux: bool,
    /// Termux's API add-on answers.
    pub termux_api: bool,
    /// `rish`, Shizuku's shell, is installed.
    pub shizuku: bool,
}

/// How the phone is doing now.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Readings {
    pub battery_pct: Option<u8>,
    pub charging: Option<bool>,
    pub battery_temp_c: Option<f64>,
    pub thermal_level: Option<u32>,
    pub storage_free_mb: Option<u64>,
    pub shizuku_running: Option<bool>,
}

pub trait Platform: Send + Sync {
    fn facts(&self) -> Facts;
    /// The newest readings. This must not block: slow readings are taken in the background.
    fn readings(&self) -> Readings;
}

/// A platform whose facts and readings are set by hand. For tests, and for a desktop.
pub struct Fixed {
    facts: Facts,
    readings: Mutex<Readings>,
}

impl Fixed {
    pub fn new(facts: Facts, readings: Readings) -> Fixed {
        Fixed {
            facts,
            readings: Mutex::new(readings),
        }
    }

    /// A desktop with a shell, as the tests use.
    pub fn desktop() -> Fixed {
        Fixed::new(
            Facts {
                model: "desktop".to_string(),
                android_version: "none".to_string(),
                sdk_int: 1,
                cpu_abi: None,
                cores: std::thread::available_parallelism().map_or(1, |n| n.get() as u32),
                memory_mb: 1024,
                storage_total_mb: Some(10_000),
                termux: false,
                termux_api: false,
                shizuku: false,
            },
            Readings {
                battery_pct: Some(90),
                charging: Some(true),
                storage_free_mb: Some(5_000),
                ..Readings::default()
            },
        )
    }

    pub fn set(&self, readings: Readings) {
        if let Ok(mut slot) = self.readings.lock() {
            *slot = readings;
        }
    }
}

impl Platform for Fixed {
    fn facts(&self) -> Facts {
        self.facts.clone()
    }

    fn readings(&self) -> Readings {
        self.readings
            .lock()
            .map(|readings| readings.clone())
            .unwrap_or_default()
    }
}

/// A phone, inside Termux.
pub struct Phone {
    facts: Facts,
    latest: Arc<Mutex<Readings>>,
}

/// How often the slow readings are taken again.
const READ_EVERY: Duration = Duration::from_secs(30);

/// The longest a helper program may take to answer.
const HELPER_TIME: Duration = Duration::from_secs(8);

impl Phone {
    /// Reads the facts once, and starts a thread that keeps the readings fresh.
    pub fn start(home: &Path) -> Phone {
        let termux_api = on_path("termux-battery-status");
        let shizuku = on_path("rish");
        let facts = Facts {
            model: getprop("ro.product.model").unwrap_or_else(|| "unknown".to_string()),
            android_version: getprop("ro.build.version.release")
                .filter(|v| !v.is_empty())
                .unwrap_or_else(|| "unknown".to_string()),
            sdk_int: getprop("ro.build.version.sdk")
                .and_then(|v| v.parse().ok())
                .unwrap_or(1)
                .max(1),
            cpu_abi: getprop("ro.product.cpu.abi"),
            cores: std::thread::available_parallelism().map_or(1, |n| n.get() as u32),
            memory_mb: memory_mb().unwrap_or(0),
            storage_total_mb: storage_mb(home).map(|(total, _)| total),
            termux: std::env::var("PREFIX").is_ok_and(|prefix| prefix.contains("com.termux")),
            termux_api,
            shizuku,
        };
        let latest = Arc::new(Mutex::new(Readings::default()));
        let (slot, home) = (latest.clone(), home.to_path_buf());
        let _ = std::thread::Builder::new()
            .name("geeg-worker-readings".to_string())
            .spawn(move || {
                loop {
                    let readings = read_now(&home, termux_api, shizuku);
                    if let Ok(mut current) = slot.lock() {
                        *current = readings;
                    }
                    std::thread::sleep(READ_EVERY);
                }
            });
        Phone { facts, latest }
    }
}

impl Platform for Phone {
    fn facts(&self) -> Facts {
        self.facts.clone()
    }

    fn readings(&self) -> Readings {
        self.latest
            .lock()
            .map(|readings| readings.clone())
            .unwrap_or_default()
    }
}

fn read_now(home: &Path, termux_api: bool, shizuku: bool) -> Readings {
    let mut readings = Readings {
        storage_free_mb: storage_mb(home).map(|(_, free)| free),
        ..Readings::default()
    };
    if termux_api
        && let Some(text) = run_helper("termux-battery-status", &[])
        && let Ok(status) = serde_json::from_str::<serde_json::Value>(&text)
    {
        readings.battery_pct = status["percentage"]
            .as_u64()
            .and_then(|pct| u8::try_from(pct.min(100)).ok());
        readings.charging = status["status"]
            .as_str()
            .map(|state| state == "CHARGING" || state == "FULL");
        readings.battery_temp_c = status["temperature"].as_f64();
        readings.thermal_level = readings.battery_temp_c.map(heat_level);
    }
    if shizuku {
        readings.shizuku_running = Some(run_helper("rish", &["-c", "true"]).is_some());
    }
    readings
}

/// A heat level from the battery's temperature, on the scale of Android's thermal status:
/// 0 none, 1 light, 2 moderate, 3 severe, 4 critical. The phone's own status needs a
/// permission Termux does not have, so the battery stands in for it.
pub fn heat_level(celsius: f64) -> u32 {
    match celsius {
        c if c < 40.0 => 0,
        c if c < 43.0 => 1,
        c if c < 46.0 => 2,
        c if c < 49.0 => 3,
        _ => 4,
    }
}

fn on_path(program: &str) -> bool {
    std::env::var_os("PATH")
        .is_some_and(|paths| std::env::split_paths(&paths).any(|dir| dir.join(program).is_file()))
}

fn getprop(name: &str) -> Option<String> {
    run_helper("getprop", &[name])
        .map(|text| text.trim().to_string())
        .filter(|text| !text.is_empty())
}

/// Runs a helper program and gives its output, or nothing if it fails or takes too long.
fn run_helper(program: &str, args: &[&str]) -> Option<String> {
    let mut child = Command::new(program)
        .args(args)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .ok()?;
    let waited = std::time::Instant::now();
    loop {
        match child.try_wait() {
            Ok(Some(status)) if status.success() => break,
            Ok(Some(_)) | Err(_) => return None,
            Ok(None) if waited.elapsed() > HELPER_TIME => {
                let _ = child.kill();
                let _ = child.wait();
                return None;
            }
            Ok(None) => std::thread::sleep(Duration::from_millis(50)),
        }
    }
    let output = child.wait_with_output().ok()?;
    String::from_utf8(output.stdout).ok()
}

fn memory_mb() -> Option<u64> {
    let text = std::fs::read_to_string("/proc/meminfo").ok()?;
    let line = text.lines().find(|line| line.starts_with("MemTotal:"))?;
    let kb: u64 = line.split_whitespace().nth(1)?.parse().ok()?;
    Some(kb / 1024)
}

/// Total and free space where the worker keeps its tasks, in megabytes.
#[cfg(unix)]
fn storage_mb(home: &Path) -> Option<(u64, u64)> {
    let stats = rustix::fs::statvfs(home).ok()?;
    let block = stats.f_frsize.max(1);
    let total = stats.f_blocks.saturating_mul(block) / (1024 * 1024);
    let free = stats.f_bavail.saturating_mul(block) / (1024 * 1024);
    Some((total, free))
}

#[cfg(not(unix))]
fn storage_mb(_home: &Path) -> Option<(u64, u64)> {
    None
}

/// The variable every process of a task carries: the worker's folder. A task's processes that
/// outlived a worker which stopped without ending them are found by it.
pub const TASK_MARK: &str = "GEEG_TASK_OF";

/// Ends what a worker that stopped without ending its tasks left running: every process of this
/// user whose environment carries [`TASK_MARK`] for this folder. It runs before the worker takes
/// any task, so none of them is a task of its own. On a desktop it does nothing.
#[cfg(unix)]
pub fn end_leftovers(home: &Path) {
    let mark = format!("{TASK_MARK}={}", home.display());
    let me = std::process::id();
    let Ok(entries) = std::fs::read_dir("/proc") else {
        return;
    };
    for entry in entries.filter_map(Result::ok) {
        let Some(pid) = entry
            .file_name()
            .to_str()
            .and_then(|name| name.parse::<u32>().ok())
        else {
            continue;
        };
        if pid == me {
            continue;
        }
        // Another user's process cannot be read, and is left alone.
        let Ok(environment) = std::fs::read(entry.path().join("environ")) else {
            continue;
        };
        let ours = environment
            .split(|byte| *byte == 0)
            .any(|variable| variable == mark.as_bytes());
        if ours
            && let Some(pid) = i32::try_from(pid)
                .ok()
                .and_then(rustix::process::Pid::from_raw)
        {
            let _ = rustix::process::kill_process(pid, rustix::process::Signal::KILL);
        }
    }
}

#[cfg(not(unix))]
pub fn end_leftovers(_home: &Path) {}
