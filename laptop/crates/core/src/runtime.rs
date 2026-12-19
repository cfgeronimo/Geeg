//! The engine on a tick, with followers of the session log.
//!
//! One lock guards the engine and the list of followers. Every call takes it, does its work, and
//! hands the log entries that work made to the followers before it lets go. So followers get
//! every entry once, in order, whichever thread caused it.

use std::collections::BTreeMap;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Condvar, Mutex, MutexGuard, Weak};
use std::thread::JoinHandle;
use std::time::Duration;

use geeg_protocol::messages::Frame;
use geeg_protocol::types::{DeviceId, Millis, TaskId};
use geeg_storage::ArtifactStore;

use crate::engine::Engine;
use crate::links::{LinkId, Push, Reply};
use crate::view::{ArtifactGrant, ArtifactOp, CoreError, LogEntry};

/// Called with each log entry, in order. It answers false to stop being called.
pub type Sink = Box<dyn FnMut(&LogEntry) -> bool + Send>;

/// Called with each thing to do on one phone's connection, in order. It must not block: the
/// transport puts the push in a queue. It answers false when the connection is gone.
pub type LinkSink = Box<dyn FnMut(Push) -> bool + Send>;

struct Inner {
    engine: Engine,
    followers: Vec<(u64, Sink)>,
    next_follower: u64,
    /// The connections of phones, by the number the engine gave each.
    links: BTreeMap<LinkId, LinkSink>,
}

impl Inner {
    /// Hands the entries made since the last time to every follower, and what the engine wants
    /// done on connections to those connections.
    fn publish(&mut self) {
        for entry in self.engine.take_new_entries() {
            self.followers.retain_mut(|(_, sink)| sink(&entry));
        }
        for out in self.engine.take_outgoing() {
            let gone = self
                .links
                .get_mut(&out.link)
                .is_some_and(|sink| !sink(out.push));
            if gone {
                self.links.remove(&out.link);
            }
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

/// A way back into the engine for work that runs on threads of its own, such as an agent run.
/// It does not keep the runtime alive: once the runtime is gone, every call answers `None`.
#[derive(Clone)]
pub struct CoreHandle {
    shared: Weak<Shared>,
}

impl CoreHandle {
    /// Runs one piece of work on the engine, as [`Runtime::call`] does.
    pub fn call<T>(&self, work: impl FnOnce(&mut Engine, Millis) -> T) -> Option<T> {
        let shared = self.shared.upgrade()?;
        let mut inner = shared.lock();
        let now = (shared.clock)();
        let value = work(&mut inner.engine, now);
        inner.publish();
        Some(value)
    }

    /// The runtime's clock.
    pub fn now(&self) -> Option<Millis> {
        self.shared.upgrade().map(|shared| (shared.clock)())
    }

    /// Whether the runtime still runs.
    pub fn alive(&self) -> bool {
        self.shared
            .upgrade()
            .is_some_and(|shared| !shared.stopping.load(Ordering::SeqCst))
    }
}

impl Runtime {
    /// Wraps an engine. Nothing ticks until [`Runtime::start_ticker`] is called.
    pub fn new(engine: Engine, clock: impl Fn() -> Millis + Send + Sync + 'static) -> Runtime {
        let inner = Inner {
            engine,
            followers: Vec::new(),
            next_follower: 1,
            links: BTreeMap::new(),
        };
        let shared = Shared {
            inner: Mutex::new(inner),
            clock: Box::new(clock),
            stopping: AtomicBool::new(false),
            wake: (Mutex::new(()), Condvar::new()),
        };
        let shared = Arc::new(shared);
        // Work on threads of its own, such as agent runs, comes back in through this.
        let handle = CoreHandle {
            shared: Arc::downgrade(&shared),
        };
        shared.lock().engine.attach(handle);
        Runtime {
            shared,
            ticker: Mutex::new(None),
        }
    }

    /// A handle to the engine for work on other threads.
    pub fn handle(&self) -> CoreHandle {
        CoreHandle {
            shared: Arc::downgrade(&self.shared),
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

    /// A phone connected. Everything the engine later wants done on this connection goes to
    /// `sink`, in order.
    pub fn link_open(&self, sink: LinkSink) -> LinkId {
        let mut inner = self.shared.lock();
        let link = inner.engine.link_open((self.shared.clock)());
        inner.links.insert(link, sink);
        link
    }

    /// Takes one message from a phone's connection and says what to send back.
    pub fn link_frame(&self, link: LinkId, text: &str) -> Reply {
        self.call(|engine, now| engine.link_frame(now, link, text))
    }

    /// The messages waiting for the phone on this connection, after the number given.
    pub fn link_outbox(&self, link: LinkId, after_seq: i64) -> Vec<(i64, Frame)> {
        self.call(|engine, now| engine.link_outbox(now, link, after_seq))
    }

    /// The files of artifacts. The bytes are written and read outside the engine's lock.
    pub fn artifact_store(&self) -> Arc<ArtifactStore> {
        self.call(|engine, _| engine.artifact_store())
    }

    /// Whether the phone with this session token may do `op` on an artifact.
    pub fn artifact_access(
        &self,
        token: &[u8],
        sha256: &str,
        op: ArtifactOp,
        task: Option<TaskId>,
    ) -> Result<ArtifactGrant, CoreError> {
        self.call(|engine, now| engine.artifact_access(now, token, sha256, op, task))
    }

    /// A phone's artifact is complete and its hash checked.
    pub fn artifact_stored(
        &self,
        device_id: &DeviceId,
        sha256: &str,
        media_type: Option<&str>,
    ) -> Result<(), CoreError> {
        self.call(|engine, now| engine.artifact_stored(now, device_id, sha256, media_type))
    }

    /// A phone's artifact was refused.
    pub fn artifact_refused(
        &self,
        device_id: &DeviceId,
        sha256: &str,
        reason: &str,
    ) -> Result<(), CoreError> {
        self.call(|engine, now| engine.artifact_refused(now, device_id, sha256, reason))
    }

    /// A phone's connection closed. Its sink is dropped.
    pub fn link_closed(&self, link: LinkId) {
        let mut inner = self.shared.lock();
        inner.links.remove(&link);
        inner.engine.link_closed((self.shared.clock)(), link);
        inner.publish();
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
        // Agent runs stop at their next step; their state is in the database.
        self.shared.lock().engine.stop_agents();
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
