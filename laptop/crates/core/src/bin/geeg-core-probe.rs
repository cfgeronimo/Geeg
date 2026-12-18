//! A helper for the crash test (`tests/engine.rs`). It starts a real engine with the fake device,
//! creates one task, says so on standard output when the task is running, and then keeps going
//! until the test stops the process from outside. It is not part of the app.

use std::io::Write;
use std::path::PathBuf;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

fn now() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as i64)
        .unwrap_or(0)
}

#[cfg(windows)]
fn main() {
    use geeg_core::{Engine, NewTask, Options, Paths};
    use geeg_protocol::types::State;

    let dir = PathBuf::from(
        std::env::args()
            .nth(1)
            .expect("usage: geeg-core-probe <data folder>"),
    );
    let options = Options {
        fake_device: true,
        ..Options::default()
    };
    let mut engine = Engine::open(&Paths::in_dir(&dir), &geeg_secrets::Dpapi, options, now())
        .expect("the engine opens");
    let request = NewTask {
        goal: "fake:run=30s the crash test".to_string(),
        idempotency_key: "probe".to_string(),
        ..NewTask::default()
    };
    let id = engine
        .create_task(now(), request)
        .expect("the task is created")
        .task
        .id;
    let mut said = false;
    loop {
        engine.tick(now()).expect("a tick works");
        if !said
            && engine
                .task(id)
                .is_some_and(|task| task.state == State::Running)
        {
            println!("RUNNING {id}");
            std::io::stdout().flush().expect("standard output is open");
            said = true;
        }
        std::thread::sleep(Duration::from_millis(50));
    }
}

#[cfg(not(windows))]
fn main() {
    let _ = (
        now(),
        PathBuf::new(),
        Duration::ZERO,
        std::io::stdout().flush(),
    );
    eprintln!("the probe needs Windows DPAPI");
}
