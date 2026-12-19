//! Memory, reflection and the day plan: what each agent remembers, what it makes of it, and how
//! that shapes its day.
//!
//! Ideas borrowed (no code) from the Generative Agents paper and its Smallville code
//! (joonspk-research/generative_agents, Apache-2.0): a memory stream where every memory carries an
//! importance score, retrieval by recency + importance + relevance, reflection when the importance
//! piled up since the last one passes a threshold, and a day plan made from memories. And from
//! AI Town (a16z-infra/ai-town, MIT): memories are written by the app after something happens,
//! and model calls are rate-limited.
//!
//! PICKS (`GHQ.md`, section 15):
//! - The memory stream IS the agent's record history (`profile::Record::history`). The app writes
//!   it from events, so remembering costs zero tokens.
//! - Importance comes from a fixed table by kind (`importance`), not from a model call as in
//!   Smallville. Zero tokens, and the same event always weighs the same.
//! - Relevance is shared words, not embeddings: no embedding model has to run on a phone.
//! - Reflection and the day plan are the only model calls here, both small and capped: the plan
//!   once a building day, reflection at most `reflections_per_day` times, and only for agents on
//!   free local models (`free_time_choice` in life.json).

use crate::profile::Entry;

/// How much a kind of memory weighs, 1 to 10. Unknown kinds weigh 2.
pub fn importance(kind: &str) -> u32 {
    match kind {
        "level_up" | "milestone" | "reflection" => 8,
        "task_failed" => 7,
        "graded" | "model" | "opinion" | "birthday" => 6,
        "task_done" | "teamwork" | "talk" => 5,
        "gift" | "holiday" | "missed" => 4,
        "handoff" | "plan" | "together" => 3,
        "paid" | "free_time" => 2,
        "meal" => 1,
        _ => 2,
    }
}

/// Recency weight: halves every `half_life_ms`.
fn recency(age_ms: u64, half_life_ms: u64) -> f64 {
    0.5f64.powf(age_ms as f64 / half_life_ms.max(1) as f64)
}

fn words(text: &str) -> Vec<String> {
    text.to_ascii_lowercase()
        .split(|c: char| !c.is_ascii_alphanumeric())
        .filter(|w| w.len() > 3)
        .map(str::to_owned)
        .collect()
}

/// The `n` memories that matter most now, oldest first. Score = recency + importance/10 +
/// share of the query's words found, each from 0 to 1, as in the paper.
pub fn recall<'a>(
    history: &'a [Entry],
    now_ms: u64,
    half_life_ms: u64,
    query: &str,
    n: usize,
) -> Vec<&'a Entry> {
    let q = words(query);
    let mut scored: Vec<(f64, usize)> = history
        .iter()
        .enumerate()
        .map(|(i, e)| {
            let rel = if q.is_empty() {
                0.0
            } else {
                let w = words(&e.text);
                q.iter().filter(|x| w.contains(x)).count() as f64 / q.len() as f64
            };
            let score = recency(now_ms.saturating_sub(e.at_ms), half_life_ms)
                + f64::from(importance(&e.kind)) / 10.0
                + rel;
            (score, i)
        })
        .collect();
    scored.sort_by(|a, b| b.0.total_cmp(&a.0).then(b.1.cmp(&a.1)));
    let mut keep: Vec<usize> = scored.into_iter().take(n).map(|(_, i)| i).collect();
    keep.sort_unstable();
    keep.into_iter().map(|i| &history[i]).collect()
}

/// Memories as prompt lines, each cut short so the prompt stays small.
pub fn as_lines(memories: &[&Entry], max_chars: usize) -> String {
    memories
        .iter()
        .map(|e| format!("- {}", crate::screen::preview(&e.text, max_chars)))
        .collect::<Vec<_>>()
        .join("\n")
}

/// Memories as numbered prompt lines (`1. ...`), for a reflection that must cite them.
pub fn as_numbered(memories: &[&Entry], max_chars: usize) -> String {
    memories
        .iter()
        .enumerate()
        .map(|(i, e)| format!("{}. {}", i + 1, crate::screen::preview(&e.text, max_chars)))
        .collect::<Vec<_>>()
        .join("\n")
}

/// Reads a reflection that cites its evidence: lines like `3, 7: insight`. An insight is kept
/// only when every number it names is on the list (1 to `count`) and it names at least one; the
/// rest are dropped as made up. Returns (kept insights, dropped count).
pub fn parse_evidenced(reply: &str, count: usize) -> (Vec<String>, u32) {
    let mut kept = Vec::new();
    let mut dropped = 0u32;
    for line in reply.lines() {
        let l = line.trim().trim_start_matches(['-', '*', '•', ' ']).trim();
        if l.is_empty() {
            continue;
        }
        let Some((nums, insight)) = l.split_once(':') else {
            if l.len() >= 8 {
                dropped += 1;
            }
            continue;
        };
        let cited: Vec<&str> = nums
            .split(|c: char| !c.is_ascii_digit())
            .filter(|t| !t.is_empty())
            .collect();
        let insight = insight.trim();
        let upper = nums.trim().to_ascii_uppercase();
        if upper == "PLAN" || upper == "PLACES" || insight.len() < 8 {
            continue;
        }
        let ok = !cited.is_empty()
            && nums
                .chars()
                .all(|c| c.is_ascii_digit() || " ,&and".contains(c))
            && cited
                .iter()
                .all(|t| t.parse::<usize>().is_ok_and(|n| (1..=count).contains(&n)));
        if ok && kept.len() < 2 {
            kept.push(crate::screen::preview(insight, 160));
        } else if !ok {
            dropped += 1;
        }
    }
    (kept, dropped)
}

/// "Who I am now": the two newest insights and the current goal (today's plan), one short line
/// added to every small call so the agent stays itself. Empty for a new agent.
pub fn who_i_am(history: &[Entry]) -> String {
    let insights: Vec<&str> = history
        .iter()
        .rev()
        .filter(|e| e.kind == "reflection")
        .take(2)
        .map(|e| e.text.as_str())
        .collect();
    let goal = history
        .iter()
        .rev()
        .find(|e| e.kind == "plan")
        .map(|e| e.text.as_str());
    let mut parts = Vec::new();
    if !insights.is_empty() {
        parts.push(format!("You have learned: {}", insights.join(" ")));
    }
    if let Some(g) = goal {
        parts.push(format!("Today you mean to: {g}"));
    }
    crate::screen::preview(&parts.join(" "), 240)
}

/// One older memory, to bring back something the scores would not: picked by `seed` among lines
/// older than `older_than_ms` that are not already in `shown`. Zero tokens.
pub fn older_memory<'a>(
    history: &'a [Entry],
    now_ms: u64,
    older_than_ms: u64,
    shown: &[&Entry],
    seed: u64,
) -> Option<&'a Entry> {
    let pool: Vec<&Entry> = history
        .iter()
        .filter(|e| now_ms.saturating_sub(e.at_ms) > older_than_ms)
        .filter(|e| !shown.iter().any(|s| std::ptr::eq(*s, *e)))
        .filter(|e| e.kind != "meal" && e.kind != "paid")
        .collect();
    (!pool.is_empty()).then(|| pool[(seed % pool.len() as u64) as usize])
}

/// The card one agent keeps about another: how it feels about them, the last three things they
/// did together, and the last thing the other said to it. Built by the app from the record and
/// the opinion score; about 40 tokens when it goes into a call.
pub fn card(
    history: &[Entry],
    other: &str,
    other_name: &str,
    label: &str,
    last_said: Option<&str>,
) -> String {
    let feel = match label {
        "friend" => "a friend",
        "rival" => "a rival",
        _ => "someone you know a little",
    };
    let together: Vec<String> = history
        .iter()
        .rev()
        .filter(|e| e.about.as_deref() == Some(other))
        .take(3)
        .map(|e| crate::screen::preview(&e.text, 60))
        .collect();
    let mut s = format!("{other_name} is {feel}.");
    if !together.is_empty() {
        s.push_str(&format!(" Lately: {}.", together.join("; ")));
    }
    if let Some(l) = last_said {
        s.push_str(&format!(
            " Last said to you: \"{}\"",
            crate::screen::preview(l, 60)
        ));
    }
    s
}

/// Reads a reflection reply: up to two short insights, one per line, list marks removed.
pub fn parse_insights(reply: &str) -> Vec<String> {
    reply
        .lines()
        .map(|l| l.trim().trim_start_matches(['-', '*', '•', ' ']).trim())
        .map(|l| {
            l.trim_start_matches(|c: char| c.is_ascii_digit() || c == '.' || c == ')')
                .trim()
        })
        .filter(|l| l.len() >= 8)
        // A plan-shaped line is not an insight.
        .filter(|l| {
            let u = l.to_ascii_uppercase();
            !u.starts_with("PLAN:") && !u.starts_with("PLACES:")
        })
        .take(2)
        .map(|l| crate::screen::preview(l, 160))
        .collect()
}

/// Reads a day-plan reply: the `PLAN:` line (or the first line) as the plan in words.
pub fn parse_plan_line(reply: &str) -> Option<String> {
    let line = reply
        .lines()
        .find_map(|l| {
            let t = l.trim();
            t.strip_prefix("PLAN:")
                .or_else(|| t.strip_prefix("Plan:"))
                .or_else(|| t.strip_prefix("plan:"))
        })
        .or_else(|| reply.lines().map(str::trim).find(|l| !l.is_empty()))?
        .trim();
    (line.len() >= 4).then(|| crate::screen::preview(line, 160))
}
