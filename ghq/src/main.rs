//! `ghq`: starts the building, or helps set it up.
//!
//! ```text
//! ghq init                 write the shipped agents to catalog/ (never overwrites a file)
//! ghq check                load catalog/, list any problem, and check each model server once
//! ghq actions              print every agent action as Markdown (ACTIONS.md)
//! ghq economy              simulate 120 building days of the economy at several workloads
//! ghq toolshape [--apply]  10 prompts, both tool-call ways, on each phone; --apply keeps the
//!                          better way in each agent's settings file
//! ghq window [--bind ADDR] open the console in its own app window (Edge, no address bar);
//!                          the desktop shortcut is not changed
//! ghq [run] [options]      start the building and its console
//!
//! options:
//!   --catalog DIR      agent manifests (default: catalog)
//!   --data DIR         offices, vitals, world, layout changes (default: data)
//!   --memory DIR       each agent's record, its memory (default: DATA/agents)
//!   --bind ADDR        console address (default: 127.0.0.1:8790)
//!   --hour-ms N        real milliseconds per building hour (default: 150000, a 1-hour day)
//!   --demo             every agent uses a scripted stand-in and gets a small task now and then
//! ```
//!
//! A token for changes is read from the GHQ_TOKEN environment variable, if set.

use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::Duration;

use ghq::catalog;
use ghq::hq::{Hq, HqConfig, ModelFactory};
use ghq::net::{self, HttpModels};
use ghq::office::{TaskPacket, system_clock};
use ghq::server::{self, App, AppOptions};
use ghq::spec::{AdapterKind, ModelBinding, Sensitivity};

struct Demo;

impl ModelFactory for Demo {
    fn build(&self, agent: &str, binding: &ModelBinding) -> Box<dyn ghq::model::ModelPort> {
        Box::new(net::demo_script(agent, binding))
    }
}

fn arg(args: &[String], name: &str) -> Option<String> {
    args.iter()
        .position(|a| a == name)
        .and_then(|i| args.get(i + 1))
        .cloned()
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let catalog_dir = PathBuf::from(arg(&args, "--catalog").unwrap_or_else(|| "catalog".into()));
    let data_dir = PathBuf::from(arg(&args, "--data").unwrap_or_else(|| "data".into()));
    let command = args
        .first()
        .filter(|a| !a.starts_with("--"))
        .cloned()
        .unwrap_or_else(|| "run".into());
    let code = match command.as_str() {
        "init" => match catalog::write_defaults(&catalog_dir) {
            Ok(files) if files.is_empty() => {
                println!(
                    "{} already has every shipped agent; nothing written",
                    catalog_dir.display()
                );
                0
            }
            Ok(files) => {
                for f in files {
                    println!("wrote {}", catalog_dir.join(f).display());
                }
                0
            }
            Err(e) => {
                eprintln!("could not write {}: {e}", catalog_dir.display());
                1
            }
        },
        "economy" => {
            let rules = ghq::life::LifeRules::load_or_write(&catalog_dir.join("life.json"));
            let dials = ghq::dials::Dials::load(&data_dir.join("dials.json"));
            println!("Without the money pieces:\n");
            print!(
                "{}",
                ghq::economy::markdown(&ghq::economy::standard_check(&rules))
            );
            println!(
                "\nWith the money pieces (rent, bank, stipend, loopholes, bills, games, market):\n"
            );
            print!(
                "{}",
                ghq::economy::money_markdown(&ghq::economy::money_check(&rules, &dials))
            );
            0
        }
        "actions" => {
            print!("{}", ghq::actions::markdown());
            0
        }
        "check" => {
            let (agents, problems) = catalog::load_dir(&catalog_dir);
            for p in &problems {
                println!("problem: {p}");
            }
            // `--call`: one real, tiny call per local model, one at a time (power rule: never
            // more than one phone busy from this).
            let call = args.iter().any(|a| a == "--call");
            for a in &agents {
                let health = match a.model.adapter {
                    AdapterKind::Scripted => net::Health::NotChecked,
                    _ => net::check(&a.model),
                };
                let probe = if call && a.model.adapter == AdapterKind::OpenaiCompatible {
                    match net::probe(&a.model) {
                        Ok((text, ms)) => format!("  call ok in {ms} ms: {text:?}"),
                        Err(e) => format!("  call failed: {e}"),
                    }
                } else {
                    String::new()
                };
                println!(
                    "{:<12} {:<8} {:<30} {:?}{probe}",
                    a.id,
                    a.placement.label(),
                    a.model.model,
                    health
                );
            }
            i32::from(!problems.is_empty())
        }
        "toolshape" => toolshape(&catalog_dir, args.iter().any(|a| a == "--apply")),
        "run" => run(&args, &catalog_dir, &data_dir),
        "window" => window(&arg(&args, "--bind").unwrap_or_else(|| "127.0.0.1:8790".into())),
        other => {
            eprintln!("unknown command {other}; try init, check, actions, economy, window or run");
            2
        }
    };
    std::process::exit(code);
}

/// Opens the console in its own window (clean list item 20): Edge's app mode on Windows, the
/// default browser elsewhere. No console window shows, and the desktop shortcut is untouched.
fn window(bind: &str) -> i32 {
    let url = format!("http://{bind}/");
    #[cfg(windows)]
    let r = {
        use std::os::windows::process::CommandExt;
        let edge = [
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        ]
        .into_iter()
        .find(|p| Path::new(p).exists());
        match edge {
            Some(e) => std::process::Command::new(e)
                .arg(format!("--app={url}"))
                .arg("--window-size=1500,900")
                .creation_flags(0x0800_0000)
                .spawn(),
            None => std::process::Command::new("explorer").arg(&url).spawn(),
        }
    };
    #[cfg(not(windows))]
    let r = std::process::Command::new("xdg-open").arg(&url).spawn();
    match r {
        Ok(_) => 0,
        Err(e) => {
            eprintln!("could not open a window: {e}; open {url} in a browser");
            1
        }
    }
}

/// Tries both ways of asking for tools on each local model, one phone at a time, and with
/// `apply` keeps the better way in that agent's settings file (only `model.tool_calls` changes).
fn toolshape(catalog_dir: &Path, apply: bool) -> i32 {
    use ghq::spec::ToolCallStyle;
    let (agents, problems) = catalog::load_dir(catalog_dir);
    for p in &problems {
        println!("problem: {p}");
    }
    let mut code = 0;
    for a in &agents {
        if a.model.adapter != AdapterKind::OpenaiCompatible {
            println!("{:<12} skipped (not a local model server)", a.id);
            continue;
        }
        let mut scores = Vec::new();
        let mut errors = Vec::new();
        for style in [ToolCallStyle::Native, ToolCallStyle::Text] {
            let mut binding = a.model.clone();
            binding.tool_calls = style;
            let mut model = ghq::hq::ModelFactory::build(&HttpModels, &a.id, &binding);
            let (n, err) = ghq::toolshape::trial(model.as_mut(), style);
            scores.push(n);
            if let Some(e) = err {
                errors.push(format!("{style:?}: {e}"));
            }
        }
        let best = ghq::toolshape::pick(scores[0], scores[1], a.model.tool_calls);
        println!(
            "{:<12} native {}/10, text {}/10 -> {:?}{}",
            a.id,
            scores[0],
            scores[1],
            best,
            if errors.is_empty() {
                String::new()
            } else {
                format!("  (errors: {})", errors.join("; "))
            }
        );
        if apply && best != a.model.tool_calls {
            match set_tool_calls(catalog_dir, &a.id, best) {
                Ok(path) => println!("{:<12} kept {:?} in {}", a.id, best, path.display()),
                Err(e) => {
                    println!("{:<12} could not save: {e}", a.id);
                    code = 1;
                }
            }
        }
    }
    code
}

/// Changes only `model.tool_calls` in the agent's own settings file.
fn set_tool_calls(
    catalog_dir: &Path,
    id: &str,
    style: ghq::spec::ToolCallStyle,
) -> Result<PathBuf, String> {
    let entries = std::fs::read_dir(catalog_dir).map_err(|e| e.to_string())?;
    for entry in entries.flatten() {
        let path = entry.path();
        if path.extension().and_then(|x| x.to_str()) != Some("json") {
            continue;
        }
        let Ok(text) = std::fs::read_to_string(&path) else {
            continue;
        };
        let Ok(mut v) = serde_json::from_str::<serde_json::Value>(&text) else {
            continue;
        };
        if v.get("id").and_then(|x| x.as_str()) != Some(id) {
            continue;
        }
        v["model"]["tool_calls"] = serde_json::to_value(style).map_err(|e| e.to_string())?;
        let out = serde_json::to_string_pretty(&v).map_err(|e| e.to_string())? + "\n";
        std::fs::write(&path, out).map_err(|e| e.to_string())?;
        return Ok(path);
    }
    Err(format!("no settings file for {id}"))
}

fn run(args: &[String], catalog_dir: &Path, data_dir: &Path) -> i32 {
    if !catalog_dir.exists()
        && let Err(e) = catalog::write_defaults(catalog_dir)
    {
        eprintln!("could not write {}: {e}", catalog_dir.display());
        return 1;
    }
    let (agents, problems) = catalog::load_dir(catalog_dir);
    for p in &problems {
        eprintln!("skipped: {p}");
    }
    if agents.is_empty() {
        eprintln!("no agents to start");
        return 1;
    }
    let with_files: Vec<_> = agents
        .into_iter()
        .map(|a| {
            let path = std::fs::read_dir(catalog_dir).ok().and_then(|d| {
                d.flatten().map(|e| e.path()).find(|p| {
                    std::fs::read_to_string(p)
                        .ok()
                        .and_then(|t| serde_json::from_str::<ghq::spec::AgentSpec>(&t).ok())
                        .is_some_and(|s| s.id == a.id)
                })
            });
            (a, path)
        })
        .collect();
    let demo = args.iter().any(|a| a == "--demo");
    let factory: Arc<dyn ModelFactory> = if demo {
        Arc::new(Demo)
    } else {
        Arc::new(HttpModels)
    };
    let clock = system_clock();
    let mut config = HqConfig::new(data_dir.to_path_buf());
    config.memory_dir = arg(args, "--memory").map(PathBuf::from);
    if demo {
        config.power.start_gap_ms = 2_000;
    }
    let hq = match Hq::start(with_files, factory, config, clock.clone()) {
        Ok(hq) => hq,
        Err(e) => {
            eprintln!("could not open the offices in {}: {e}", data_dir.display());
            return 1;
        }
    };
    let hour_ms = arg(args, "--hour-ms")
        .and_then(|v| v.parse().ok())
        .unwrap_or(150_000);
    let token = std::env::var("GHQ_TOKEN")
        .ok()
        .filter(|t| !t.trim().is_empty());
    let rules = ghq::life::LifeRules::load_or_write(&catalog_dir.join("life.json"));
    let places_dir = catalog_dir.join("places");
    if !places_dir.exists() {
        let _ = ghq::places::write_defaults(&places_dir);
    }
    let app = App::new(
        hq.clone(),
        AppOptions {
            data_dir: data_dir.to_path_buf(),
            places_dir,
            rules,
            ms_per_hour: hour_ms,
            token,
            check_health: !demo,
        },
        clock,
    );
    app.start_background(Duration::from_secs(30));
    if demo {
        let hq = hq.clone();
        std::thread::spawn(move || {
            let goals = [
                "Tidy the notes in your inbox.",
                "Write a short summary.",
                "Check the numbers.",
                "Draft a plan.",
            ];
            let mut n = 0usize;
            loop {
                std::thread::sleep(Duration::from_secs(12));
                let agents = hq.agents();
                let agent = agents[n % agents.len()].id();
                let _ = hq.submit(TaskPacket {
                    id: String::new(),
                    goal: goals[n % goals.len()].into(),
                    sensitivity: Sensitivity::Work,
                    source: "demo".into(),
                    files: vec![],
                    data: None,
                    room: Some(agent),
                    specialty: None,
                    max_turns: None,
                    parent: None,
                    depth: 0,
                });
                n += 5;
            }
        });
    }
    let addr = arg(args, "--bind").unwrap_or_else(|| "127.0.0.1:8790".into());
    println!(
        "GHQ is open at http://{addr}/ ({} agents{})",
        hq.agents().len(),
        if demo { ", demo" } else { "" }
    );
    match server::serve(app, &addr) {
        Ok(()) => 0,
        Err(e) => {
            eprintln!("{e}");
            1
        }
    }
}
