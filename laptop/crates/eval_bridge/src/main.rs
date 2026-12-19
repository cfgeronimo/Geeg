//! `geeg-eval`: runs the tester once (`docs/HARNESS_PLAN.md`, section 3).
//!
//! ```text
//! geeg-eval run [--kind deterministic|graded|optimize] [--scenarios PATH] [--out DIR]
//!               [--tester DIR] [--simhost PATH] [--seeds N] [--python "py -3.12"]
//!               [--key-store DIR]
//! ```
//!
//! It runs only when `GEEG_EVAL=1`. A deterministic run needs no key. A graded or optimize run
//! takes the key from `ANTHROPIC_API_KEY`, or from the app's store with `--key-store`, and the
//! key is then passed to the sidecar over its standard input, never on a command line.

use std::path::PathBuf;
use std::process::ExitCode;
use std::time::Duration;

use geeg_eval_bridge::{RunRequest, enabled, run};

fn usage() -> ExitCode {
    eprintln!(
        "usage: geeg-eval run [--kind deterministic|graded|optimize] [--scenarios PATH] [--out DIR] [--tester DIR] [--simhost PATH] [--seeds N] [--python \"py -3.12\"] [--key-store DIR]"
    );
    ExitCode::FAILURE
}

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args.first().map(String::as_str) != Some("run") {
        return usage();
    }
    let flag = |name: &str| -> Option<String> {
        args.iter()
            .position(|arg| arg == name)
            .and_then(|index| args.get(index + 1))
            .cloned()
    };
    if !enabled() {
        eprintln!("The tester runs only when GEEG_EVAL=1.");
        return ExitCode::FAILURE;
    }
    let tester = PathBuf::from(flag("--tester").unwrap_or_else(|| "tester".to_string()));
    let kind = flag("--kind").unwrap_or_else(|| "deterministic".to_string());
    let stamp = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map_or(0, |since| since.as_secs());
    let request = RunRequest {
        scenarios: flag("--scenarios")
            .map_or_else(|| tester.join("scenarios").join("v1.jsonl"), PathBuf::from),
        out: flag("--out").map_or_else(
            || tester.join("runs").join(format!("{kind}-{stamp}")),
            PathBuf::from,
        ),
        simhost: flag("--simhost").map_or_else(
            || {
                PathBuf::from("target")
                    .join("debug")
                    .join(if cfg!(windows) {
                        "geeg-simhost.exe"
                    } else {
                        "geeg-simhost"
                    })
            },
            PathBuf::from,
        ),
        seeds: flag("--seeds").and_then(|text| text.parse().ok()),
        python: flag("--python")
            .unwrap_or_else(|| "py -3.12".to_string())
            .split_whitespace()
            .map(str::to_string)
            .collect(),
        key: key_from_store(flag("--key-store")),
        time_limit: Duration::from_secs(30 * 60),
        idle_limit: Duration::from_secs(5 * 60),
        tester_dir: tester,
        kind,
    };
    let out = request.out.clone();
    match run(request) {
        Ok(outcome) => {
            println!(
                "The tester ended. Spent {} micro-dollars of 1,000,000{}. Results: {}",
                outcome.spent,
                if outcome.refused {
                    ", and the cap stopped it"
                } else {
                    ""
                },
                out.display()
            );
            if let Some(summary) = outcome.summary {
                println!("{summary}");
            }
            ExitCode::SUCCESS
        }
        Err(error) => {
            eprintln!("{error}");
            ExitCode::FAILURE
        }
    }
}

/// The Anthropic key from the app's store, when a folder is named.
fn key_from_store(dir: Option<String>) -> Option<geeg_secrets::Secret> {
    #[cfg(windows)]
    {
        let dir = PathBuf::from(dir?);
        let keys = geeg_secrets::ProviderKeys::new(&dir, std::sync::Arc::new(geeg_secrets::Dpapi));
        keys.load("anthropic").ok().flatten()
    }
    #[cfg(not(windows))]
    {
        let _ = dir;
        None
    }
}
