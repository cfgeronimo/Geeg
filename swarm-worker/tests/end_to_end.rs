//! The worker against the laptop's real core and listener, over real TLS on the loopback
//! address (`docs/TEST_PLAN.md`, section 5, Gate 4): pairing with the six digits, a task routed
//! to the worker, its file sent back as an artifact and checked, its ledger in the audit log, a
//! lease that runs out stopping the task, and unpairing.

use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::sync::atomic::{AtomicU32, Ordering};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use geeg_core::{Engine, NewTask, Options, Paths, Runtime};
use geeg_orchestrator::Config;
use geeg_protocol::messages::WireTier;
use geeg_protocol::types::{State, TaskId};
use geeg_secrets::InMemoryProtector;
use geeg_storage::sha256_hex;
use geeg_transport::{Bind, Identity, Listener};
use geeg_worker::platform::Fixed;
use geeg_worker::{Worker, WorkerError, WorkerOptions};
use tokio::sync::watch;
use uuid::Uuid;

fn temp_dir(what: &str) -> PathBuf {
    static NEXT: AtomicU32 = AtomicU32::new(0);
    let dir = std::env::temp_dir().join(format!(
        "geeg-worker-e2e-{what}-{}-{}",
        std::process::id(),
        NEXT.fetch_add(1, Ordering::SeqCst)
    ));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();
    dir
}

fn now_ms() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |since| since.as_millis() as i64)
}

/// The laptop: its core on the real clock with no fake device, and its listener on a free port
/// of the loopback address.
struct Laptop {
    core: Arc<Runtime>,
    listener: Option<Listener>,
}

impl Laptop {
    fn start(config: Config) -> Laptop {
        let dir = temp_dir("laptop");
        let protector = InMemoryProtector::new();
        let engine = Engine::open(
            &Paths::in_dir(&dir),
            &protector,
            Options {
                fake_device: false,
                config,
                ..Options::default()
            },
            now_ms(),
        )
        .unwrap();
        let core = Arc::new(Runtime::new(engine, now_ms));
        core.start_ticker(Duration::from_millis(50));
        let identity = Identity::load_or_create(&dir, &protector).unwrap();
        let listener = Listener::start(core.clone(), &identity, Bind::Loopback(0)).unwrap();
        Laptop {
            core,
            listener: Some(listener),
        }
    }

    fn address(&self) -> String {
        self.listener.as_ref().unwrap().local_addr().to_string()
    }

    fn task_state(&self, id: TaskId) -> Option<State> {
        self.core
            .call(|engine, _| engine.task(id))
            .map(|task| task.state)
    }

    fn create(&self, command: &str, collect: &[&str]) -> TaskId {
        self.core
            .call(|engine, now| {
                engine.create_task(
                    now,
                    NewTask {
                        goal: "work on a worker phone".to_string(),
                        idempotency_key: Uuid::new_v4().to_string(),
                        worker: true,
                        command: Some(command.to_string()),
                        collect: collect.iter().map(|name| name.to_string()).collect(),
                        ..NewTask::default()
                    },
                )
            })
            .unwrap()
            .task
            .id
    }
}

impl Drop for Laptop {
    fn drop(&mut self) {
        if let Some(listener) = self.listener.take() {
            listener.stop();
        }
        self.core.shutdown();
    }
}

/// Pairs the worker the way the owner would: the code from the laptop's screen, the six digits
/// compared on both sides, a confirmation on each.
async fn pair(laptop: &Laptop, worker: &mut Worker) {
    let code = laptop
        .core
        .call(|engine, now| engine.open_pairing(now, WireTier::Worker))
        .unwrap()
        .code;
    let core = laptop.core.clone();
    let mut confirm = move |digits: &str| -> bool {
        let shown = core
            .call(|engine, now| engine.pairing(now))
            .and_then(|view| view.check_string);
        assert_eq!(
            shown.as_deref(),
            Some(digits),
            "both screens show the same six digits"
        );
        core.call(|engine, now| engine.confirm_pairing(now))
            .unwrap();
        true
    };
    let done = worker
        .pair(&laptop.address(), &code, &mut confirm)
        .await
        .unwrap();
    assert_eq!(done.device_id, *worker.device_id());
    assert_eq!(done.tier, WireTier::Worker);
}

fn worker_in(home: &Path) -> Worker {
    Worker::open(
        home,
        Arc::new(Fixed::desktop()),
        WorkerOptions {
            display_name: "P3".to_string(),
            slots: 2,
            ..WorkerOptions::default()
        },
    )
    .unwrap()
}

async fn until(what: &str, seconds: u64, mut check: impl FnMut() -> bool) {
    let started = Instant::now();
    while !check() {
        assert!(
            started.elapsed() < Duration::from_secs(seconds),
            "{what} did not happen within {seconds} seconds"
        );
        tokio::time::sleep(Duration::from_millis(100)).await;
    }
}

fn run<F: std::future::Future>(test: F) -> F::Output {
    tokio::runtime::Builder::new_multi_thread()
        .worker_threads(2)
        .enable_all()
        .build()
        .unwrap()
        .block_on(test)
}

/// A command that writes a line into a file, in the shell the worker uses on this system.
fn write_file(name: &str, line: &str) -> String {
    if cfg!(windows) {
        format!("echo {line}> {name}")
    } else {
        format!("echo '{line}' > {name}")
    }
}

/// A command that prints a line a second for a minute.
fn a_minute_of_output() -> String {
    if cfg!(windows) {
        "ping -n 60 127.0.0.1".to_string()
    } else {
        "for i in $(seq 1 60); do echo $i; sleep 1; done".to_string()
    }
}

#[test]
fn a_worker_pairs_runs_a_task_and_its_file_comes_back_checked() {
    let laptop = Laptop::start(Config::default());
    let home = temp_dir("worker");
    run(async {
        let mut worker = worker_in(&home);
        pair(&laptop, &mut worker).await;
        let devices = laptop.core.call(|engine, _| engine.devices());
        assert_eq!(devices.len(), 1);
        assert_eq!(devices[0].program, "worker");
        assert_eq!(devices[0].key_storage, "file");

        let (stop, stopping) = watch::channel(false);
        let working = tokio::spawn(async move {
            let result = worker.run(stopping).await;
            (worker, result)
        });
        until("the worker signing in", 15, || {
            laptop.core.call(|engine, _| engine.devices())[0].online
        })
        .await;

        let id = laptop.create(
            &write_file("report.txt", "made on a worker"),
            &["report.txt"],
        );
        until("the task succeeding", 30, || {
            laptop.task_state(id) == Some(State::Succeeded)
        })
        .await;

        let artifacts = laptop
            .core
            .call(|engine, _| engine.task_artifacts(id))
            .unwrap();
        assert_eq!(artifacts.len(), 1);
        assert_eq!(artifacts[0].name, "report.txt");
        let store = laptop.core.artifact_store();
        let bytes = store.read(&artifacts[0].sha256, 0, 1_000).unwrap();
        assert_eq!(
            sha256_hex(&bytes),
            artifacts[0].sha256,
            "the laptop holds what was made"
        );
        assert!(String::from_utf8_lossy(&bytes).contains("made on a worker"));

        until("the ledger reaching the laptop", 15, || {
            let ledger = laptop
                .core
                .call(|engine, _| engine.task_ledger(id))
                .unwrap();
            ledger.iter().any(|entry| entry.action == "task.exit")
        })
        .await;
        let ledger = laptop
            .core
            .call(|engine, _| engine.task_ledger(id))
            .unwrap();
        let actions: Vec<&str> = ledger.iter().map(|entry| entry.action.as_str()).collect();
        assert!(actions.contains(&"task.start"), "{actions:?}");
        assert!(actions.contains(&"file.made"), "{actions:?}");
        let audited = laptop.core.call(|engine, _| {
            engine
                .database()
                .audit_after(0, 100_000)
                .unwrap()
                .into_iter()
                .filter(|row| row.action == "worker.action")
                .count()
        });
        assert_eq!(
            audited,
            ledger.len(),
            "each entry reaches the audit log once"
        );
        // An empty file is an artifact too.
        let empty = if cfg!(windows) {
            "type nul > empty.txt"
        } else {
            ": > empty.txt"
        };
        let second = laptop.create(empty, &["empty.txt"]);
        until("the second task succeeding", 30, || {
            laptop.task_state(second) == Some(State::Succeeded)
        })
        .await;
        let made = laptop
            .core
            .call(|engine, _| engine.task_artifacts(second))
            .unwrap();
        assert_eq!(made.len(), 1);
        assert_eq!(made[0].size_bytes, 0);
        assert_eq!(made[0].sha256, sha256_hex(b""));

        // The laptop and the replay of its stored events agree after all of it.
        laptop.core.call(|engine, _| {
            assert_eq!(engine.replay().unwrap(), *engine.orchestrator());
        });

        let _ = stop.send(true);
        let (worker, result) = working.await.unwrap();
        assert!(result.is_ok(), "{result:?}");
        assert!(
            worker.state().outbox.is_empty(),
            "every result was acknowledged"
        );
    });
}

#[test]
fn a_task_whose_lease_runs_out_on_the_phone_is_stopped_there() {
    // Short leases, so the test need not wait half a minute.
    let laptop = Laptop::start(Config {
        heartbeat_ms: 1_000,
        lease_ms: 3_000,
        ..Config::default()
    });
    let home = temp_dir("worker");
    run(async {
        let mut worker = worker_in(&home);
        pair(&laptop, &mut worker).await;
        let (stop, stopping) = watch::channel(false);
        let working = tokio::spawn(async move { worker.run(stopping).await });
        until("the worker signing in", 15, || {
            laptop.core.call(|engine, _| engine.devices())[0].online
        })
        .await;
        let id = laptop.create(&a_minute_of_output(), &[]);
        until("the task running", 15, || {
            laptop.task_state(id) == Some(State::Running)
        })
        .await;
        tokio::time::sleep(Duration::from_secs(2)).await;

        // The laptop goes away: no heartbeat is answered, so no lease is renewed.
        let mut laptop = laptop;
        // The listener has its own threads, which may not be stopped from these.
        let listener = laptop.listener.take().unwrap();
        std::thread::spawn(move || listener.stop()).join().unwrap();
        let output = home
            .join("tasks")
            .join(id.to_string())
            .join("1")
            .join("stdout.txt");
        until("the worker stopping the task", 20, || {
            std::fs::read_to_string(home.join("ledger.jsonl"))
                .is_ok_and(|ledger| ledger.contains("lease.lost"))
        })
        .await;
        tokio::time::sleep(Duration::from_millis(1_500)).await;
        let size = std::fs::metadata(&output).map_or(0, |meta| meta.len());
        tokio::time::sleep(Duration::from_millis(2_500)).await;
        assert_eq!(
            std::fs::metadata(&output).map_or(0, |meta| meta.len()),
            size,
            "the task's process was stopped"
        );
        let _ = stop.send(true);
        let _ = working.await;
    });
}

#[test]
fn a_worker_unpaired_on_the_laptop_forgets_the_laptop() {
    let laptop = Laptop::start(Config::default());
    let home = temp_dir("worker");
    run(async {
        let mut worker = worker_in(&home);
        pair(&laptop, &mut worker).await;
        let id = worker.device_id().clone();
        let (_stop, stopping) = watch::channel(false);
        let working = tokio::spawn(async move {
            let result = worker.run(stopping).await;
            (worker, result)
        });
        until("the worker signing in", 15, || {
            laptop.core.call(|engine, _| engine.devices())[0].online
        })
        .await;
        laptop
            .core
            .call(|engine, now| engine.unpair_device(now, &id, Some("test")))
            .unwrap();
        let (worker, result) = tokio::time::timeout(Duration::from_secs(15), working)
            .await
            .expect("the worker ends when it is unpaired")
            .unwrap();
        assert!(matches!(result, Err(WorkerError::Unpaired)), "{result:?}");
        assert!(worker.paired().is_none(), "the pin is deleted");
    });
}
