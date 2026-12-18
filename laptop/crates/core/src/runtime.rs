//! The engine on a tick, with followers of the session log.
//!
//! One lock guards the engine and the list of followers. Every call takes it, does its work, and
//! hands the log entries that work made to the followers before it lets go. So followers get
//! every entry once, in order, whichever thread caused it.

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::thread::JoinHandle;
use std::time::Duration;

use geeg_protocol::types::Millis;

use crate::engine::Engine;
use crate::view::{CoreError, LogEntry};

/// Called with each log entry, in order. It answers false to stop being called.
pub type Sink = Box<dyn FnMut(&LogEntry) -> bool + Send>;

struct Inner {
    engine: Engine,
    followers: Vec<(u64, Sink)>,
    next_follower: u64,
}

impl Inner {
    /// Hands the entries made since the last time to every follower.
    fn publish(&mut self) {
        for entry in self.engine.take_new_entries() {
            self.followers.retain_mut(|(_, sink)| sink(&entry));
        }
    }
}

struct Shared {
    inner: Mutex<Inner>,
    clock: Box<dyn Fn() -> Millis + Send + Sync>,
    stopping: AtomicBool,
    /// Wakes the ticker early when the runtime shuts down.
    wake: (Mutex<()>, Condvar),
}

impl Shared {
    /// A panic in one caller must not stop the app for good: the data is in the database, and
    /// the engine checks its own state on every call.
    fn lock(&self) -> MutexGuard<'_, Inner> {
        self.inner
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
    }

    fn tick(&self) -> Result<(), CoreError> {
        let mut inner = self.lock();
        let result = inner.engine.tick((self.clock)());
        inner.publish();
        result
    }
}

pub struct Runtime {
    shared: Arc<Shared>,
    ticker: Mutex<Option<JoinHandle<()>>>,
}

impl Runtime {
    /// Wraps an engine. Nothing ticks until [`Runtime::start_ticker`] is called.
    pub fn new(engine: Engine, clock: impl Fn() -> Millis + Send + Sync + 'static) -> Runtime {
        let inner = Inner {
            engine,
            followers: Vec::new(),
            next_follower: 1,
        };
        let shared = Shared {
            inner: Mutex::new(inner),
            clock: Box::new(clock),
            stopping: AtomicBool::new(false),
            wake: (Mutex::new(()), Condvar::new()),
        };
        Runtime {
            shared: Arc::new(shared),
            ticker: Mutex::new(None),
        }
    }

    /// Runs one piece of work on the engine, at the clock's time, and tells the followers what
    /// it changed.
    pub fn call<T>(&self, work: impl FnOnce(&mut Engine, Millis) -> T) -> T {
        let mut inner = self.shared.lock();
        let now = (self.shared.clock)();
        let value = work(&mut inner.engine, now);
        inner.publish();
        value
    }

    /// Lets the engine notice the time: timers that are due, and the fake device.
    pub fn tick(&self) -> Result<(), CoreError> {
        self.shared.tick()
    }

    /// Sends the stored entries with a number above `after_seq`, then every new entry as it is
    /// made, with no gap and no repeat. Returns a number to stop following with.
    pub fn follow(&self, after_seq: i64, mut sink: Sink) -> Result<u64, CoreError> {
        let mut inner = self.shared.lock();
        inner.publish();
        let id = inner.next_follower;
        inner.next_follower += 1;
        let mut after = after_seq;
        loop {
            let stored = inner.engine.entries_after(after, 500)?;
            let Some(last) = stored.last() else { break };
            after = last.seq;
            for entry in &stored {
                if !sink(entry) {
                    return Ok(id);
                }
            }
        }
        inner.followers.push((id, sink));
        Ok(id)
    }

    pub fn unfollow(&self, id: u64) {
        self.shared
            .lock()
            .followers
            .retain(|(follower, _)| *follower != id);
    }

    /// Starts the thread that ticks the engine. Calling it again does nothing.
    pub fn start_ticker(&self, every: Duration) {
        let mut ticker = self
            .ticker
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner());
        if ticker.is_some() || self.shared.stopping.load(Ordering::SeqCst) {
            return;
        }
        let shared = self.shared.clone();
        let spawned = std::thread::Builder::new()
            .name("geeg-ticker".to_string())
            .spawn(move || {
                loop {
                    let guard = shared
                        .wake
                        .0
                        .lock()
                        .unwrap_or_else(|poisoned| poisoned.into_inner());
                    let _ = shared.wake.1.wait_timeout_while(guard, every, |_| {
                        !shared.stopping.load(Ordering::SeqCst)
                    });
                    if shared.stopping.load(Ordering::SeqCst) {
                        break;
                    }
                    // An error here is kept by the engine and shown by the next call from the screen.
                    let _ = shared.tick();
                }
            });
        *ticker = spawned.ok();
    }

    /// Stops the ticker and waits for it. Calls still work afterwards; nothing ticks.
    pub fn shutdown(&self) {
        self.shared.stopping.store(true, Ordering::SeqCst);
        self.shared.wake.1.notify_all();
        let handle = self
            .ticker
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
            .take();
        if let Some(handle) = handle {
            let _ = handle.join();
        }
    }
}

impl Drop for Runtime {
    fn drop(&mut self) {
        self.shutdown();
    }
}
