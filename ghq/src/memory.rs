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
        "graded" | "model" => 6,
        "task_done" => 5,
        "handoff" | "plan" => 3,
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
