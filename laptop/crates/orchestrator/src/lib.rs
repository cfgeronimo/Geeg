//! The task state machine: lifecycle, queue, routing, leases, retries, duplicates, dependencies,
//! deadlines and cancellation (`docs/ARCHITECTURE.md`, sections 6 to 8).
//!
//! It does no input or output. Events go in, effects come out, and the clock is passed in, so the
//! same code runs under a virtual clock in tests and in `geeg-simhost`.
