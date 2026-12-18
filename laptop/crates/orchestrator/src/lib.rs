//! The task state machine: lifecycle, queue, routing, leases, retries, duplicates, dependencies,
//! deadlines and cancellation (`docs/ARCHITECTURE.md`, sections 6 to 8).
//!
//! It does no input or output. Events go in, effects come out, and the clock is passed in, so the
//! same code runs under a virtual clock in tests and in `geeg-simhost`.
//!
//! The guarantee it keeps: at most one attempt of a task holds a live lease at any time; at most
//! one result ever settles a task; and a task marked not idempotent is never started a second
//! time without the owner.

mod engine;
mod model;

pub use engine::Orchestrator;
pub use model::*;
