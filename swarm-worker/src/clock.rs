//! Clocks. A lease is counted on a clock that keeps running while the phone sleeps
//! (`docs/PROTOCOL.md`, section 8): on Android that is `CLOCK_BOOTTIME`. The wall clock is only
//! ever sent as information.

use std::time::{SystemTime, UNIX_EPOCH};

/// Milliseconds on a clock that never goes back and counts while the phone sleeps.
#[cfg(unix)]
pub fn boot_ms() -> u64 {
    let now = rustix::time::clock_gettime(rustix::time::ClockId::Boottime);
    let seconds = u64::try_from(now.tv_sec).unwrap_or(0);
    let nanos = u64::try_from(now.tv_nsec).unwrap_or(0);
    seconds
        .saturating_mul(1_000)
        .saturating_add(nanos / 1_000_000)
}

/// Milliseconds on a clock that never goes back. On a desktop, where the worker only runs for
/// tests, the process's own monotonic clock is enough.
#[cfg(not(unix))]
pub fn boot_ms() -> u64 {
    use std::sync::OnceLock;
    use std::time::Instant;
    static START: OnceLock<Instant> = OnceLock::new();
    let start = START.get_or_init(Instant::now);
    u64::try_from(start.elapsed().as_millis()).unwrap_or(u64::MAX)
}

/// UTC milliseconds on the phone's own clock. Information only: the laptop never trusts it.
pub fn wall_ms() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |since| {
            i64::try_from(since.as_millis()).unwrap_or(i64::MAX)
        })
}
