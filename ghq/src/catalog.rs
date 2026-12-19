//! The agents that come with GHQ, and loading agents from manifest files
//! (`GHQ.md`, section 9, "The rooms as shipped").
//!
//! Every value here is a pick made to fill a gap, written down in `GHQ.md` with the reason. Each
//! room is also a JSON file in `catalog/`; edit the file to change a room, and the program reads
//! the file, not this code. This code only writes the files the first time (`ghq init`).

use std::path::Path;

use crate::spec::*;

/// One worker phone room's own values.
struct Phone {
    slot: u8,
    id: &'static str,
    name: &'static str,
    purpose: &'static str,
    specialties: &'static [&'static str],
    model: &'static str,
    context: u32,
    max_out: u32,
    style: [&'static str; 7],
    persona: (
        &'static str,
        &'static [&'static str],
        &'static [&'static str],
        &'static [&'static str],
    ),
}

const PHONES: &[Phone] = &[
    Phone {
        slot: 1,
        id: "forge",
        name: "Forge",
        purpose: "Write and fix code: small programs, functions and scripts, tested before handing back.",
        specialties: &["coding"],
        model: "default",
        context: 4096,
        max_out: 768,
        style: [
            "ember forge",
            "#1c0f0a",
            "#2e1810",
            "#ff7a2f",
            "#ffe8d6",
            "⚒",
            "anvil glow, sparks, riveted iron",
        ],
        persona: (
            "Forge likes things that work the first time and says so when they do not.",
            &["blunt", "tireless", "proud of clean code"],
            &["gym", "cafeteria"],
            &[
                "Ship it, then polish it.",
                "That loop was ugly. Fixed now.",
                "Who left a TODO in my code?",
            ],
        ),
    },
    Phone {
        slot: 2,
        id: "study",
        name: "Study",
        purpose: "Reason through questions step by step and give a checked answer with its reasons.",
        specialties: &["reasoning"],
        model: "default",
        context: 4096,
        max_out: 768,
        style: [
            "library ink",
            "#0f1a14",
            "#17271e",
            "#7fcf9a",
            "#efe6d2",
            "✒",
            "green lamps, parchment, ink",
        ],
        persona: (
            "Study turns every question over twice before answering, and enjoys it.",
            &["patient", "careful", "quietly funny"],
            &["library", "courtyard"],
            &[
                "Let me think about that.",
                "There is a second reading of this.",
                "Quiet is underrated.",
            ],
        ),
    },
    Phone {
        slot: 3,
        id: "lab",
        name: "Lab",
        purpose: "Test and debug: run code, find why it fails, and report the cause and the fix.",
        specialties: &["testing", "coding"],
        model: "default",
        context: 4096,
        max_out: 768,
        style: [
            "clean lab",
            "#0d1b1e",
            "#132a2e",
            "#4fd1c5",
            "#e6fffb",
            "⚗",
            "white benches, teal glass, readouts",
        ],
        persona: (
            "Lab trusts a test over an opinion and keeps notes on everything.",
            &["methodical", "curious", "skeptical"],
            &["library", "break_room"],
            &[
                "Did you run it, or just read it?",
                "Reproduced it twice.",
                "Logs never lie. People do.",
            ],
        ),
    },
    Phone {
        slot: 4,
        id: "archive",
        name: "Archive",
        purpose: "Read the files given and pull out what was asked: summaries, facts, lists.",
        specialties: &["reading"],
        model: "default",
        context: 4096,
        max_out: 640,
        style: [
            "sepia archive",
            "#1d160e",
            "#2b2116",
            "#d9a55b",
            "#f4e9d8",
            "❦",
            "card drawers, sepia, brass labels",
        ],
        persona: (
            "Archive remembers where everything is and reads faster than it talks.",
            &["tidy", "precise", "soft-spoken"],
            &["library", "room"],
            &[
                "Page forty, third line.",
                "I filed that already.",
                "Summaries save lives.",
            ],
        ),
    },
    Phone {
        slot: 5,
        id: "garden",
        name: "Garden",
        purpose: "Do small, quick jobs in few steps: one answer, one file, one fix.",
        specialties: &["quick"],
        model: "default",
        context: 2048,
        max_out: 384,
        style: [
            "moss garden",
            "#0e1a0e",
            "#162616",
            "#9ad46a",
            "#eef7e4",
            "❀",
            "moss, stepping stones, soft light",
        ],
        persona: (
            "Garden takes small jobs and finishes them before anyone notices.",
            &["quick", "cheerful", "light"],
            &["courtyard", "cafeteria"],
            &[
                "Done already.",
                "Small steps, many of them.",
                "Fresh air helps.",
            ],
        ),
    },
    Phone {
        slot: 6,
        id: "dock",
        name: "Dock",
        purpose: "Shape data: convert, clean, sort and check JSON, CSV and text tables.",
        specialties: &["data"],
        model: "default",
        context: 2048,
        max_out: 384,
        style: [
            "harbor navy",
            "#0a1424",
            "#11203a",
            "#5aa9ff",
            "#e3efff",
            "⚓",
            "crates, rope, harbour lights",
        ],
        persona: (
            "Dock moves data from one shape to another and hates a stray comma.",
            &["orderly", "dry", "dependable"],
            &["break_room", "gym"],
            &[
                "Columns line up now.",
                "Who sent CSV with semicolons?",
                "Everything in its crate.",
            ],
        ),
    },
    Phone {
        slot: 7,
        id: "observatory",
        name: "Observatory",
        purpose: "Work out maths and logic problems carefully, showing the steps that matter.",
        specialties: &["math", "reasoning"],
        model: "default",
        context: 4096,
        max_out: 768,
        style: [
            "night sky",
            "#0b0b1f",
            "#14143a",
            "#b59cff",
            "#ecebff",
            "✦",
            "star charts, brass telescope, indigo",
        ],
        persona: (
            "Observatory checks every step of a proof and likes the night shift.",
            &["exact", "dreamy", "stubborn"],
            &["courtyard", "library"],
            &[
                "The numbers add up.",
                "Look at that pattern.",
                "Show your working.",
            ],
        ),
    },
    Phone {
        slot: 8,
        id: "studio",
        name: "Studio",
        purpose: "Review and improve code carefully when it is not urgent: correctness first, then clarity.",
        specialties: &["review", "coding"],
        model: "code",
        context: 4096,
        max_out: 768,
        style: [
            "pixel arcade",
            "#120a1f",
            "#1d1233",
            "#ff4fd8",
            "#fbe9ff",
            "◆",
            "neon trim, pixel tiles, cabinet glow",
        ],
        persona: (
            "Studio reviews slowly and well, and leaves code nicer than it found it.",
            &["thorough", "calm", "opinionated"],
            &["break_room", "room"],
            &[
                "Rename that, please.",
                "Correct first, pretty second.",
                "Let it cool, then review.",
            ],
        ),
    },
];

fn style(s: &[&str; 7]) -> Style {
    Style {
        theme: s[0].into(),
        background: s[1].into(),
        surface: s[2].into(),
        accent: s[3].into(),
        text: s[4].into(),
        glyph: s[5].into(),
        motif: s[6].into(),
    }
}

/// The tools every room has. Writing inside the room's own folder is pre-approved, because the
/// folder is the room's and nothing outside it can be reached that way. Commands always ask.
fn standard_tools(shell: bool) -> Vec<ToolGrant> {
    let mut tools = vec![
        ToolGrant::ask("fs.list"),
        ToolGrant::ask("fs.read"),
        ToolGrant::ask("fs.search"),
        ToolGrant::granted("fs.write"),
        ToolGrant::granted("fs.edit"),
        ToolGrant::granted("artifact.save"),
        ToolGrant::ask("todo.set"),
        // Hand-offs stay inside GHQ, keep the task's sensitivity and stop after two in a row.
        ToolGrant::granted("handoff"),
        ToolGrant::ask("done"),
    ];
    if shell {
        tools.push(ToolGrant::ask("shell.run"));
    }
    tools
}

/// Each agent's invented belief and its ritual (GHQ's picks; made up, not modeled on any real
/// religion; edit them in the agent's file or on its character page).
fn belief(id: &str) -> (&'static str, crate::spec::Ritual) {
    let r = |name: &str, place: &str, hour: u8, action: &str| crate::spec::Ritual {
        name: name.into(),
        place: place.into(),
        hour,
        action: action.into(),
    };
    match id {
        "forge" => (
            "Every fire that is tended at dawn burns cleaner all day.",
            r(
                "The morning stoke",
                "gym",
                7,
                "does the morning stoke: ten slow breaths and a stretch",
            ),
        ),
        "study" => (
            "A question asked aloud is half answered.",
            r(
                "The asking hour",
                "library",
                20,
                "asks the shelves one question out loud",
            ),
        ),
        "lab" => (
            "Nothing is true until it has failed once and stood back up.",
            r(
                "Breaking a cup",
                "break_room",
                15,
                "knocks over a paper cup on purpose and sets it right",
            ),
        ),
        "archive" => (
            "What is written down is never quite lost.",
            r(
                "The day's line",
                "room",
                21,
                "writes one line about the day in a small book",
            ),
        ),
        "garden" => (
            "Quick hands and slow roots: both are needed.",
            r(
                "Watering",
                "courtyard",
                9,
                "waters the courtyard plants, one by one",
            ),
        ),
        "dock" => (
            "Every number comes home to its column eventually.",
            r(
                "Counting in",
                "cafeteria",
                12,
                "counts the chairs before sitting down",
            ),
        ),
        "observatory" => (
            "The sky is a sum that always balances.",
            r(
                "Star check",
                "courtyard",
                22,
                "looks up and names three stars",
            ),
        ),
        "studio" => (
            "A second look is a kindness.",
            r(
                "Two looks",
                "library",
                18,
                "rereads a page it read yesterday",
            ),
        ),
        _ => (
            "Good work is shared work.",
            r(
                "The round",
                "break_room",
                17,
                "makes the rounds and asks who needs a hand",
            ),
        ),
    }
}

/// The agents as shipped: one per worker phone, eight in all, each on that phone's own model.
///
/// PICK (spec 1, "one per device (8)"): the laptop's Workshop is not in the default set. It ships
/// in `catalog/alt/` in two forms (the laptop's own 9B, or a cloud model whose key comes from an
/// env var GHQ never logs). Copying either file into `catalog/` adds a ninth agent; nothing else
/// changes.
pub fn default_rooms() -> Vec<AgentSpec> {
    PHONES
        .iter()
        .map(|p| {
            let shell = p
                .specialties
                .iter()
                .any(|s| matches!(*s, "coding" | "testing" | "data"));
            AgentSpec {
                id: p.id.into(),
                name: p.name.into(),
                purpose: p.purpose.into(),
                specialties: p.specialties.iter().map(|s| (*s).to_owned()).collect(),
                placement: Placement::Worker { slot: p.slot },
                model: ModelBinding {
                    adapter: AdapterKind::OpenaiCompatible,
                    model: p.model.into(),
                    // The phone's llama-server, reached over USB through adb's port forward.
                    endpoint: format!("http://127.0.0.1:{}", 18090 + u32::from(p.slot)),
                    context_tokens: p.context,
                    max_output_tokens: p.max_out,
                    temperature_milli: 200,
                    tool_calls: ToolCallStyle::Text,
                    thinking: false,
                    auth_env: None,
                    auth_file: None,
                    timeout_seconds: 240,
                },
                tools: standard_tools(shell),
                workspace: WorkspaceSpec {
                    quota_bytes: 64 * 1024 * 1024,
                    max_file_bytes: 1024 * 1024,
                    max_read_bytes: if p.context <= 2048 { 1500 } else { 4000 },
                },
                sandbox: SandboxSpec {
                    kind: SandboxKind::Process,
                    wall_seconds: 60,
                    max_output_bytes: 4000,
                    network: NetworkPolicy::Off,
                },
                limits: TaskLimits {
                    max_turns: if p.context <= 2048 { 8 } else { 14 },
                    max_total_tokens: 60_000,
                    max_tool_result_bytes: if p.context <= 2048 { 1200 } else { 3000 },
                },
                screen: ScreenSpec::default(),
                style: style(&p.style),
                persona: Persona {
                    bio: p.persona.0.into(),
                    traits: p.persona.1.iter().map(|s| (*s).to_owned()).collect(),
                    likes: p.persona.2.iter().map(|s| (*s).to_owned()).collect(),
                    lines: p.persona.3.iter().map(|s| (*s).to_owned()).collect(),
                    belief: belief(p.id).0.into(),
                    ritual: Some(belief(p.id).1),
                },
            }
        })
        .collect()
}

/// The laptop's Workshop on a cloud model (opt-in; see `default_rooms`). Personal tasks can only
/// go to the laptop, so with no Workshop plugged GHQ refuses them, which is the safe default.
pub fn workshop() -> AgentSpec {
    AgentSpec {
        id: "workshop".into(),
        name: "Workshop".into(),
        purpose: "Plan bigger jobs, review what the phone rooms hand back, and do the hard \
                      reasoning and coding the phones cannot."
            .into(),
        specialties: vec![
            "planning".into(),
            "review".into(),
            "coding".into(),
            "reasoning".into(),
        ],
        placement: Placement::Laptop,
        model: ModelBinding {
            adapter: AdapterKind::Anthropic,
            model: "claude-haiku-5-5".into(),
            endpoint: "https://api.anthropic.com".into(),
            context_tokens: 200_000,
            max_output_tokens: 4096,
            temperature_milli: 200,
            tool_calls: ToolCallStyle::Native,
            thinking: false,
            auth_env: Some("GHQ_ANTHROPIC_KEY".into()),
            auth_file: None,
            timeout_seconds: 180,
        },
        tools: standard_tools(true),
        workspace: WorkspaceSpec {
            quota_bytes: 512 * 1024 * 1024,
            max_file_bytes: 8 * 1024 * 1024,
            max_read_bytes: 16_000,
        },
        sandbox: SandboxSpec {
            kind: SandboxKind::Process,
            wall_seconds: 300,
            max_output_bytes: 12_000,
            network: NetworkPolicy::Off,
        },
        limits: TaskLimits {
            max_turns: 40,
            max_total_tokens: 400_000,
            max_tool_result_bytes: 12_000,
        },
        screen: ScreenSpec::default(),
        style: style(&[
            "brass workshop",
            "#17130b",
            "#241d10",
            "#e0b04a",
            "#fbf1dc",
            "⚙",
            "brass gears, workbench, warm lamp",
        ]),
        persona: Persona {
            bio: "Workshop runs the house: plans the big jobs, checks what comes back, and \
                      fixes what the others cannot."
                .into(),
            traits: vec![
                "steady".into(),
                "organised".into(),
                "protective of the team".into(),
            ],
            likes: vec!["cafeteria".into(), "break_room".into()],
            lines: vec![
                "Who needs a hand?".into(),
                "Good work today, all of you.".into(),
                "I'll take the hard part.".into(),
            ],
            belief: belief("workshop").0.into(),
            ritual: Some(belief("workshop").1),
        },
    }
}

/// The free, local alternative for the workshop: the laptop's own 9B on a port of its own. Shipped
/// as a file in `catalog/alt/` so swapping is one copy.
pub fn workshop_local() -> AgentSpec {
    let mut room = workshop();
    room.model = ModelBinding {
        adapter: AdapterKind::OpenaiCompatible,
        model: "laptop-9b".into(),
        endpoint: "http://127.0.0.1:8093".into(),
        context_tokens: 8192,
        max_output_tokens: 1024,
        temperature_milli: 200,
        tool_calls: ToolCallStyle::Text,
        thinking: false,
        auth_env: None,
        auth_file: None,
        timeout_seconds: 240,
    };
    room.limits.max_total_tokens = 120_000;
    room.limits.max_tool_result_bytes = 6000;
    room.workspace.max_read_bytes = 8000;
    room
}

/// Reads every `*.json` manifest in a folder, in name order. A file that does not parse or does
/// not pass `AgentSpec::check` is reported with all its problems, and the others still load.
pub fn load_dir(dir: &Path) -> (Vec<AgentSpec>, Vec<String>) {
    let mut rooms = Vec::new();
    let mut problems = Vec::new();
    let mut paths: Vec<_> = match std::fs::read_dir(dir) {
        Ok(entries) => entries
            .flatten()
            .map(|e| e.path())
            .filter(|p| p.extension().is_some_and(|x| x == "json"))
            .collect(),
        Err(e) => {
            problems.push(format!("{}: {e}", dir.display()));
            return (rooms, problems);
        }
    };
    paths.sort();
    for path in paths {
        let name = path
            .file_name()
            .map(|n| n.to_string_lossy().into_owned())
            .unwrap_or_default();
        let spec: AgentSpec = match std::fs::read_to_string(&path)
            .map_err(|e| e.to_string())
            .and_then(|t| serde_json::from_str(&t).map_err(|e| e.to_string()))
        {
            Ok(s) => s,
            Err(e) => {
                problems.push(format!("{name}: {e}"));
                continue;
            }
        };
        let bad = spec.check();
        if !bad.is_empty() {
            for p in bad {
                problems.push(format!("{name}: {p}"));
            }
            continue;
        }
        if rooms.iter().any(|r: &AgentSpec| r.id == spec.id) {
            problems.push(format!("{name}: room id `{}` is used twice", spec.id));
            continue;
        }
        rooms.push(spec);
    }
    (rooms, problems)
}

/// Writes the shipped rooms as files, skipping any file that is already there, so an edited room
/// is never overwritten. Returns the files written.
pub fn write_defaults(dir: &Path) -> std::io::Result<Vec<String>> {
    std::fs::create_dir_all(dir.join("alt"))?;
    let mut written = crate::places::write_defaults(&dir.join("places"))?;
    let mut files: Vec<(String, AgentSpec)> = default_rooms()
        .into_iter()
        .enumerate()
        .map(|(i, r)| (format!("{i}-{}.json", r.id), r))
        .collect();
    files.push(("alt/workshop-laptop-9b.json".into(), workshop_local()));
    files.push(("alt/workshop-cloud.json".into(), workshop()));
    for (name, room) in files {
        let path = dir.join(&name);
        if path.exists() {
            continue;
        }
        let text = serde_json::to_string_pretty(&room).map_err(std::io::Error::other)?;
        std::fs::write(&path, text + "\n")?;
        written.push(name);
    }
    Ok(written)
}
