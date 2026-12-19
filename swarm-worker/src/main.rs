//! `geeg-worker`: the worker for swarm phones, run inside Termux.
//!
//! ```text
//! geeg-worker pair <host:port> <code> [--name NAME] [--expect DIGITS]
//! geeg-worker run [--slots N] [--battery-min PCT] [--heat-max LEVEL] [--hours HH:MM-HH:MM]
//! geeg-worker status
//! geeg-worker forget
//! ```
//!
//! Every command takes `--home DIR`; without it the worker keeps its files in
//! `$GEEG_WORKER_HOME`, or else in `~/.geeg-worker`. It touches nothing outside that folder.

use std::io::{BufRead, Write};
use std::path::PathBuf;
use std::process::ExitCode;
use std::sync::Arc;

use geeg_worker::platform::{Fixed, Phone, Platform};
use geeg_worker::{Worker, WorkerError, WorkerOptions};
use tokio::sync::watch;

fn usage() -> ExitCode {
    eprintln!(
        "usage:\n  geeg-worker pair <host:port> <code> [--name NAME] [--expect DIGITS]\n  geeg-worker run [--slots N] [--battery-min PCT] [--heat-max LEVEL] [--hours HH:MM-HH:MM]\n  geeg-worker status\n  geeg-worker forget\nEvery command takes --home DIR."
    );
    ExitCode::from(2)
}

struct Args {
    words: Vec<String>,
    flags: Vec<(String, String)>,
}

fn parse() -> Option<Args> {
    let mut words = Vec::new();
    let mut flags = Vec::new();
    let mut raw = std::env::args().skip(1);
    while let Some(arg) = raw.next() {
        if let Some(name) = arg.strip_prefix("--") {
            flags.push((name.to_string(), raw.next()?));
        } else {
            words.push(arg);
        }
    }
    Some(Args { words, flags })
}

impl Args {
    fn flag(&self, name: &str) -> Option<&str> {
        self.flags
            .iter()
            .rev()
            .find(|(key, _)| key == name)
            .map(|(_, value)| value.as_str())
    }
}

fn home_of(args: &Args) -> PathBuf {
    if let Some(dir) = args.flag("home") {
        return PathBuf::from(dir);
    }
    if let Some(dir) = std::env::var_os("GEEG_WORKER_HOME") {
        return PathBuf::from(dir);
    }
    std::env::var_os("HOME")
        .map(|home| PathBuf::from(home).join(".geeg-worker"))
        .unwrap_or_else(|| PathBuf::from("geeg-worker"))
}

fn options_of(args: &Args) -> Result<WorkerOptions, String> {
    let mut options = WorkerOptions::default();
    if let Some(name) = args.flag("name") {
        options.display_name = name.chars().take(64).collect();
    } else if let Ok(name) = std::env::var("GEEG_WORKER_NAME") {
        options.display_name = name.chars().take(64).collect();
    }
    if let Some(slots) = args.flag("slots") {
        options.slots = slots.parse().map_err(|_| "--slots takes a number")?;
    }
    if let Some(pct) = args.flag("battery-min") {
        options.battery_min_pct = Some(
            pct.parse()
                .map_err(|_| "--battery-min takes a percentage")?,
        );
    }
    if let Some(level) = args.flag("heat-max") {
        options.thermal_max = Some(level.parse().map_err(|_| "--heat-max takes a level")?);
    }
    if let Some(hours) = args.flag("hours") {
        let (start, end) = hours
            .split_once('-')
            .ok_or("--hours is written HH:MM-HH:MM")?;
        options.allowed_hours = Some((start.to_string(), end.to_string()));
    }
    Ok(options)
}

fn platform(home: &std::path::Path) -> Arc<dyn Platform> {
    if cfg!(unix) {
        Arc::new(Phone::start(home))
    } else {
        Arc::new(Fixed::desktop())
    }
}

fn main() -> ExitCode {
    let Some(args) = parse() else {
        return usage();
    };
    let Some(command) = args.words.first().cloned() else {
        return usage();
    };
    let home = home_of(&args);
    let options = match options_of(&args) {
        Ok(options) => options,
        Err(why) => {
            eprintln!("{why}");
            return usage();
        }
    };
    let runtime = match tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
    {
        Ok(runtime) => runtime,
        Err(error) => {
            eprintln!("the worker could not start: {error}");
            return ExitCode::FAILURE;
        }
    };
    let mut worker = match Worker::open(&home, platform(&home), options) {
        Ok(worker) => worker,
        Err(error) => {
            eprintln!("the worker could not open {}: {error}", home.display());
            return ExitCode::FAILURE;
        }
    };
    match command.as_str() {
        "pair" => {
            let (Some(address), Some(code)) = (args.words.get(1), args.words.get(2)) else {
                return usage();
            };
            let expect = args.flag("expect").map(str::to_string);
            let mut confirm = move |digits: &str| -> bool {
                println!("The laptop must show these six digits: {digits}");
                if let Some(expected) = &expect {
                    let same = expected == digits;
                    println!(
                        "{}",
                        if same {
                            "They match what was expected."
                        } else {
                            "They do not match what was expected."
                        }
                    );
                    return same;
                }
                print!("Does the laptop show the same six digits? Type yes to pair: ");
                let _ = std::io::stdout().flush();
                let mut answer = String::new();
                let _ = std::io::stdin().lock().read_line(&mut answer);
                answer.trim().eq_ignore_ascii_case("yes")
            };
            match runtime.block_on(worker.pair(address, code, &mut confirm)) {
                Ok(done) => {
                    println!("Paired as {} ({}).", done.display_name, done.device_id);
                    ExitCode::SUCCESS
                }
                Err(error) => {
                    eprintln!("{error}");
                    ExitCode::FAILURE
                }
            }
        }
        "run" => {
            let (stop, stopping) = watch::channel(false);
            // Ctrl-C, or Termux closing the session, stops the worker the way it stops itself:
            // its tasks end with it.
            runtime.spawn(async move {
                stop_signal().await;
                let _ = stop.send(true);
            });
            println!(
                "Working for {}. Folder: {}",
                worker
                    .paired()
                    .map_or("no laptop".to_string(), |pin| pin.address.clone()),
                home.display()
            );
            match runtime.block_on(worker.run(stopping)) {
                Ok(()) => ExitCode::SUCCESS,
                Err(WorkerError::Unpaired) => {
                    eprintln!("The laptop unpaired this worker. Pair it again with a new code.");
                    ExitCode::FAILURE
                }
                Err(error) => {
                    eprintln!("{error}");
                    ExitCode::FAILURE
                }
            }
        }
        "status" => {
            println!("device id: {}", worker.device_id());
            match worker.paired() {
                Some(pin) => println!("paired with {} as {}", pin.address, pin.display_name),
                None => println!("not paired"),
            }
            let state = worker.state();
            println!(
                "results waiting: {}; ledger: {} entries, {} acknowledged",
                state.outbox.len(),
                state.next_ledger_seq.saturating_sub(1),
                state.ledger_acked
            );
            ExitCode::SUCCESS
        }
        "forget" => match worker.forget_laptop() {
            Ok(()) => {
                println!(
                    "This worker forgot its laptop. The laptop still lists it until it is unpaired there."
                );
                ExitCode::SUCCESS
            }
            Err(error) => {
                eprintln!("{error}");
                ExitCode::FAILURE
            }
        },
        _ => usage(),
    }
}

/// Waits for Ctrl-C, and on a phone also for the signals that end a session or a process.
async fn stop_signal() {
    #[cfg(unix)]
    {
        use tokio::signal::unix::{SignalKind, signal};
        match (
            signal(SignalKind::terminate()),
            signal(SignalKind::hangup()),
        ) {
            (Ok(mut terminate), Ok(mut hangup)) => {
                tokio::select! {
                    _ = tokio::signal::ctrl_c() => {}
                    _ = terminate.recv() => {}
                    _ = hangup.recv() => {}
                }
            }
            _ => {
                let _ = tokio::signal::ctrl_c().await;
            }
        }
    }
    #[cfg(not(unix))]
    {
        let _ = tokio::signal::ctrl_c().await;
    }
}
