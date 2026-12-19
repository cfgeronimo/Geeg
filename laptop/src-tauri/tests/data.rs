//! Backup and export as the web view asks for them (ADR 0018): a folder from the picker, a backup
//! that checks, an export that holds no key, and a restore staged for the next start.

use std::path::PathBuf;
use std::sync::atomic::{AtomicU32, Ordering};

use geeg_core::{Engine, NewTask, Options, Paths, Runtime, take_staged};
use geeg_harness::data_commands::{
    Bring, data_backup, data_check_backup, data_check_export, data_export, data_stage,
};
use geeg_secrets::Dpapi;

fn temp_dir() -> PathBuf {
    static NEXT: AtomicU32 = AtomicU32::new(0);
    let dir = std::env::temp_dir().join(format!(
        "geeg-app-data-{}-{}",
        std::process::id(),
        NEXT.fetch_add(1, Ordering::SeqCst)
    ));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();
    dir
}

fn runtime(dir: &std::path::Path) -> Runtime {
    let engine = Engine::open(
        &Paths::in_dir(dir),
        &Dpapi,
        Options::default(),
        1_800_000_000_000,
    )
    .unwrap();
    Runtime::new(engine, || 1_800_000_000_000)
}

#[test]
fn a_folder_must_come_whole_from_the_picker() {
    let dir = temp_dir();
    let runtime = runtime(&dir);
    for folder in ["", "relative\\folder", "   "] {
        let refused = data_backup(&runtime, folder).unwrap_err();
        assert_eq!(refused.code, "bad_request", "{folder:?}");
    }
}

#[test]
fn a_backup_and_an_export_are_made_checked_and_a_restore_is_staged() {
    let dir = temp_dir();
    let runtime = runtime(&dir);
    runtime
        .call(|engine, now| {
            engine.create_task(
                now,
                NewTask {
                    goal: "kept in the backup".to_string(),
                    idempotency_key: "kept".to_string(),
                    ..NewTask::default()
                },
            )
        })
        .unwrap();
    let out = temp_dir();
    let backup = data_backup(&runtime, &out.display().to_string()).unwrap();
    assert_eq!(backup.kind, "backup");
    let info = data_check_backup(&backup.folder).unwrap();
    assert!(info.files >= 2, "the database and its key at least");
    let export = data_export(&runtime, &out.display().to_string()).unwrap();
    assert!(export.rows > 0);
    let checked = data_check_export(&export.folder).unwrap();
    assert_eq!(checked.rows, export.rows);
    assert!(
        data_check_export(&backup.folder).is_err(),
        "a backup is not an export"
    );

    data_stage(&dir, Bring::Restore, &backup.folder).unwrap();
    drop(runtime);
    let done = take_staged(&dir, &Dpapi, 1_800_000_100_000).expect("a restore was staged");
    assert_eq!(done.unwrap().kind, "restore");
}
