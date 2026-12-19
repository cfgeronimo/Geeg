//! Prices and what a call costs. Money is whole micro-dollars, and a cost is rounded up, as in
//! Phase 1 (ADR 0009, point 11).

use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};

use crate::types::{ModelRequest, Part, Usage};

/// One million: prices are per million tokens.
const MTOK: u128 = 1_000_000;

/// The prices of one model, in micro-dollars per million tokens.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Price {
    pub input: u64,
    pub output: u64,
    /// A read from the prompt cache.
    pub cache_read: u64,
    /// A write to the five-minute prompt cache.
    pub cache_write: u64,
    /// Higher prices for a prompt over a number of tokens, where the model has them.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub long_prompt: Option<LongPrompt>,
}

/// The prices that apply when a call's prompt is over `over_tokens`.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct LongPrompt {
    pub over_tokens: u64,
    pub input: u64,
    pub output: u64,
    pub cache_read: u64,
    pub cache_write: u64,
}

/// The price list, with the day it was read and where from (ADR 0009, point 15).
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct PriceTable {
    /// The date the prices were read, as YYYY-MM-DD.
    pub read_on: String,
    pub source: String,
    pub models: BTreeMap<String, Price>,
}

/// Dollars per million tokens, as micro-dollars per million tokens.
const fn usd(dollars: u64, cents: u64, tenths_of_cents: u64) -> u64 {
    dollars * 1_000_000 + cents * 10_000 + tenths_of_cents * 1_000
}

impl PriceTable {
    /// Anthropic's prices for the models of ADR 0009, read on 2026-12-18 from
    /// platform.claude.com/docs/en/about-claude/pricing.
    pub fn anthropic_2026_12_18() -> PriceTable {
        let price = |input, output, cache_read, cache_write| Price {
            input,
            output,
            cache_read,
            cache_write,
            long_prompt: None,
        };
        let mut models = BTreeMap::new();
        models.insert(
            "claude-fable-5-2".to_string(),
            price(usd(8, 0, 0), usd(40, 0, 0), usd(0, 20, 0), usd(10, 0, 0)),
        );
        models.insert(
            "claude-opus-5-5".to_string(),
            price(usd(4, 0, 0), usd(20, 0, 0), usd(0, 20, 0), usd(5, 0, 0)),
        );
        models.insert(
            "claude-sonnet-5-5".to_string(),
            price(usd(2, 0, 0), usd(10, 0, 0), usd(0, 10, 0), usd(2, 50, 0)),
        );
        models.insert(
            "claude-haiku-5-5".to_string(),
            Price {
                long_prompt: Some(LongPrompt {
                    over_tokens: 100_000,
                    input: usd(0, 50, 0),
                    output: usd(2, 50, 0),
                    cache_read: usd(0, 5, 0),
                    cache_write: usd(0, 62, 5),
                }),
                ..price(usd(0, 10, 0), usd(0, 50, 0), usd(0, 1, 0), usd(0, 12, 5))
            },
        );
        PriceTable {
            read_on: "2026-12-18".to_string(),
            source: "https://platform.claude.com/docs/en/about-claude/pricing".to_string(),
            models,
        }
    }

    pub fn price(&self, model: &str) -> Option<&Price> {
        self.models.get(model)
    }
}

impl Price {
    /// What a call with this usage costs, in micro-dollars, rounded up.
    pub fn cost_micros(&self, usage: &Usage) -> u64 {
        let (input, output, cache_read, cache_write) = match &self.long_prompt {
            Some(long) if usage.prompt_tokens() > long.over_tokens => {
                (long.input, long.output, long.cache_read, long.cache_write)
            }
            _ => (self.input, self.output, self.cache_read, self.cache_write),
        };
        let total = u128::from(usage.input_tokens) * u128::from(input)
            + u128::from(usage.output_tokens) * u128::from(output)
            + u128::from(usage.cache_read_tokens) * u128::from(cache_read)
            + u128::from(usage.cache_write_tokens) * u128::from(cache_write);
        u64::try_from(total.div_ceil(MTOK)).unwrap_or(u64::MAX)
    }

    /// The most a call can cost: its prompt as estimated, every token of it at the full input
    /// price, and a reply as long as it is allowed to be.
    pub fn worst_case_micros(&self, request: &ModelRequest) -> u64 {
        let usage = Usage {
            input_tokens: estimate_prompt_tokens(request),
            output_tokens: u64::from(request.max_tokens),
            cache_read_tokens: 0,
            cache_write_tokens: 0,
        };
        self.cost_micros(&usage)
    }
}

/// A generous guess at a request's prompt tokens: one token for every three characters, which is
/// more than the newer tokenizer makes for English text, and a fixed part for the tools' own
/// instructions. It only decides whether to ask before a call, never what is charged.
pub fn estimate_prompt_tokens(request: &ModelRequest) -> u64 {
    let mut chars = request.system.len();
    for message in &request.messages {
        for part in &message.parts {
            chars += match part {
                Part::Text { text } | Part::Thinking { text } => text.len(),
                Part::ToolCall { name, input, .. } => name.len() + input.to_string().len(),
                Part::ToolResult { content, .. } => content.len(),
            };
        }
    }
    for tool in &request.tools {
        chars += tool.name.len() + tool.description.len() + tool.input_schema.to_string().len();
    }
    let tools_overhead = if request.tools.is_empty() { 0 } else { 400 };
    (chars as u64).div_ceil(3) + tools_overhead
}

/// Micro-dollars as dollars, for the screen: 1234567 is "$1.234567".
pub fn format_micros(micros: u64) -> String {
    format!("${}.{:06}", micros / 1_000_000, micros % 1_000_000)
}
