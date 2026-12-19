//! The one interface for model calls (`docs/ARCHITECTURE.md`, section 9; ADR 0009).
//!
//! The agent runtime builds a [`ModelRequest`] in neutral types and hands it to a
//! [`ModelGateway`]. [`AnthropicGateway`] is the real one; [`FakeModel`] serves tests and the
//! simulator. Nothing here picks a model: the caller names it, and a model that is not there is
//! an error, with nothing else tried (hard rule 17).

pub mod anthropic;
mod fake;
mod price;
mod types;

pub use anthropic::{AnthropicGateway, KeySource};
pub use fake::{FakeModel, Scripted};
pub use price::{LongPrompt, Price, PriceTable, estimate_prompt_tokens, format_micros};
pub use types::{
    Delta, Effort, Message, ModelError, ModelGateway, ModelReply, ModelRequest, Part, Provider,
    Role, RoleSetting, Speaker, Stop, ToolCall, ToolSpec, Usage, default_role,
};
