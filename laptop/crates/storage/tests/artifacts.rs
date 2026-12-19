//! Migration 3 and the artifact store: artifacts named by their SHA-256, which task made or used
//! each, the action ledger of worker phones, and a device's power group
//! (`docs/ARCHITECTURE.md`, section 5; `docs/PROTOCOL.md`, sections 11 and 12).

use std::fs;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU32, Ordering};
use std::time::{Duration, SystemTime};

use geeg_storage::{
    ArtifactError, ArtifactRow, ArtifactStore, Database, DeviceRow, LedgerRow, TaskArtifactRow,
    TaskRow, sha256_hex,
};

const KEY: [u8; 32] = [7u8; 32];
const NOW: i64 = 1_800_000_000_000;
const WORKER: &str = "abababababababababababababababab";

fn temp_dir() -> PathBuf {
    static NEXT: AtomicU32 = AtomicU32::new(0);
    let dir = std::env::temp_dir().join(format!(
        "geeg-storage-artifacts-{}-{}",
        std::process::id(),
        NEXT.fetch_add(1, Ordering::SeqCst)
    ));
    let _ = fs::remove_dir_all(&dir);
    fs::create_dir_all(&dir).unwrap();
    dir
}

fn open() -> Database {
    Database::open(&temp_dir().join("geeg.db"), &KEY, NOW).unwrap()
}

/// A second connection to the same file, for SQL the storage crate itself never runs.
fn raw_connection(path: &std::path::Path) -> rusqlite::Connection {
    let conn = rusqlite::Connection::open(path).unwrap();
    let hex: String = KEY.iter().map(|byte| format!("{byte:02x}")).collect();
    conn.execute_batch(&format!("PRAGMA key = \"x'{hex}'\";"))
        .unwrap();
    conn
}

fn device(id: &str) -> DeviceRow {
    DeviceRow {
        id: id.to_string(),
        name: "P3".to_string(),
        tier: "worker".to_string(),
        public_key: Some(vec![0x30, 0x59, 0x01]),
        key_storage: "file".to_string(),
        program: "worker".to_string(),
        manifest: "{}".to_string(),
        paired_at: NOW,
        last_seen_at: None,
        unpaired_at: None,
    }
}

fn task(id: &str) -> TaskRow {
    TaskRow {
        id: id.to_string(),
        idempotency_key: format!("key-{id}"),
        origin: "laptop".to_string(),
        origin_device_id: None,
        parent_task_id: None,
        kind: "work".to_string(),
        task_class: "test".to_string(),
        sensitivity: "work".to_string(),
        goal: "make a file".to_string(),
        priority: 0,
        state: "running".to_string(),
        attempt_count: 1,
        depends_on: vec![],
        envelope: "{}".to_string(),
        runtime: "{}".to_string(),
        error_code: None,
        error_message: None,
        created_at: NOW,
        updated_at: NOW,
    }
}

fn entry(seq: u64, task_id: &str) -> LedgerRow {
    LedgerRow {
        device_id: WORKER.to_string(),
        seq,
        task_id: task_id.to_string(),
        attempt: 1,
        action: "shell".to_string(),
        target: "uname -a".to_string(),
        duration_ms: 40,
        ok: true,
        at: NOW - 5,
        received_at: NOW,
    }
}

#[test]
fn migration_3_adds_the_artifact_and_ledger_tables() {
    let db = open();
    let tables = db.table_names().unwrap();
    for table in ["artifacts", "task_artifacts", "ledger"] {
        assert!(tables.iter().any(|t| t == table), "{table} is missing");
    }
}

#[test]
fn an_artifact_is_stored_once_and_linked_to_the_tasks_that_made_or_used_it() {
    let mut db = open();
    let sha = "a".repeat(64);
    db.write(|w| {
        w.put_task(&task("t1"))?;
        w.put_task(&task("t2"))?;
        let row = ArtifactRow {
            sha256: sha.clone(),
            size_bytes: 12,
            media_type: Some("text/plain".to_string()),
            received_from: WORKER.to_string(),
            created_at: NOW,
        };
        assert!(w.put_artifact(&row)?);
        // The same content again is the same artifact: the first record stays.
        let again = ArtifactRow {
            received_from: "laptop".to_string(),
            created_at: NOW + 9,
            ..row
        };
        assert!(!w.put_artifact(&again)?);
        w.link_artifact("t1", 1, &sha, "report.txt", "output")?;
        w.link_artifact("t2", 1, &sha, "in.txt", "input")?;
        // A link made twice is one link.
        w.link_artifact("t1", 1, &sha, "report.txt", "output")?;
        Ok(())
    })
    .unwrap();
    let stored = db.artifact(&sha).unwrap().unwrap();
    assert_eq!(stored.received_from, WORKER);
    assert_eq!(stored.size_bytes, 12);
    assert_eq!(
        db.artifacts_for_task("t1").unwrap(),
        [TaskArtifactRow {
            task_id: "t1".to_string(),
            attempt: 1,
            sha256: sha.clone(),
            name: "report.txt".to_string(),
            role: "output".to_string(),
            size_bytes: 12,
            media_type: Some("text/plain".to_string()),
        }]
    );
    assert_eq!(db.artifacts_for_task("t2").unwrap()[0].role, "input");
    assert!(db.artifact(&"b".repeat(64)).unwrap().is_none());
}

#[test]
fn a_ledger_entry_is_stored_once_and_never_changed() {
    let path = temp_dir().join("geeg.db");
    let mut db = Database::open(&path, &KEY, NOW).unwrap();
    let fresh = db
        .write(|w| {
            w.put_device(&device(WORKER))?;
            Ok((
                w.append_ledger(&entry(1, "t1"))?,
                w.append_ledger(&entry(2, "t1"))?,
                w.append_ledger(&entry(1, "t1"))?,
            ))
        })
        .unwrap();
    assert_eq!(fresh, (true, true, false), "a repeat is not stored again");
    let rows = db.ledger_for_task("t1").unwrap();
    assert_eq!(rows.iter().map(|r| r.seq).collect::<Vec<_>>(), [1, 2]);
    assert_eq!(rows[0], entry(1, "t1"));
    assert_eq!(db.ledger_high(WORKER).unwrap(), 2);
    assert_eq!(
        db.ledger_high("cdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcd").unwrap(),
        0
    );

    let other = raw_connection(&path);
    for sql in ["UPDATE ledger SET ok = 0", "DELETE FROM ledger"] {
        let error = other.execute_batch(sql).expect_err(sql);
        assert!(error.to_string().contains("append-only"), "{sql}: {error}");
    }
}

#[test]
fn a_power_group_is_the_owners_and_survives_pairing_again() {
    let mut db = open();
    db.write(|w| {
        w.put_device(&device(WORKER))?;
        w.set_power_group(WORKER, Some("shelf-a"))
    })
    .unwrap();
    assert_eq!(
        db.power_groups().unwrap().get(WORKER).map(String::as_str),
        Some("shelf-a")
    );
    db.write(|w| w.put_device(&device(WORKER))).unwrap();
    assert_eq!(
        db.power_groups().unwrap().get(WORKER).map(String::as_str),
        Some("shelf-a")
    );
    db.write(|w| w.set_power_group(WORKER, None)).unwrap();
    assert!(db.power_groups().unwrap().is_empty());
}

// ---- the files ----

fn store() -> ArtifactStore {
    ArtifactStore::open(&temp_dir().join("artifacts")).unwrap()
}

const LIMIT: u64 = 1024;

#[test]
fn an_artifact_arrives_in_parts_and_is_kept_when_its_hash_matches_its_name() {
    let store = store();
    let content = b"hello from a worker phone\n";
    let sha = sha256_hex(content);
    let total = content.len() as u64;
    let first = store.write(&sha, 0, total, LIMIT, &content[..10]).unwrap();
    assert_eq!((first.received_bytes, first.complete), (10, false));
    // A transfer that broke continues from what the laptop holds.
    let held = store.status(&sha).unwrap();
    assert_eq!(held.received_bytes, 10);
    let done = store.write(&sha, 10, total, LIMIT, &content[10..]).unwrap();
    assert_eq!((done.received_bytes, done.complete), (total, true));
    assert_eq!(store.read(&sha, 0, 100).unwrap(), content);
    assert_eq!(store.read(&sha, 6, 4).unwrap(), b"from");
    assert_eq!(store.size(&sha), Some(total));
}

#[test]
fn a_part_at_the_wrong_place_is_refused_and_says_where_to_go_on() {
    let store = store();
    let content = b"0123456789";
    let sha = sha256_hex(content);
    store.write(&sha, 0, 10, LIMIT, &content[..4]).unwrap();
    match store.write(&sha, 6, 10, LIMIT, &content[6..]) {
        Err(ArtifactError::WrongOffset(held)) => assert_eq!(held.received_bytes, 4),
        other => panic!("{other:?}"),
    }
    match store.write(&sha, 4, 10, LIMIT, b"456789xx") {
        Err(ArtifactError::BadRange) => {}
        other => panic!("more bytes than the artifact has: {other:?}"),
    }
    assert_eq!(store.status(&sha).unwrap().received_bytes, 4);
}

#[test]
fn an_artifact_whose_hash_is_not_its_name_is_deleted() {
    let store = store();
    let sha = sha256_hex(b"what was promised");
    match store.write(&sha, 0, 13, LIMIT, b"something else") {
        Err(ArtifactError::BadRange) => {}
        other => panic!("{other:?}"),
    }
    match store.write(&sha, 0, 14, LIMIT, b"something else") {
        Err(ArtifactError::HashMismatch) => {}
        other => panic!("{other:?}"),
    }
    let held = store.status(&sha).unwrap();
    assert_eq!((held.received_bytes, held.complete), (0, false));
    assert!(store.read(&sha, 0, 1).is_err());
}

#[test]
fn an_artifact_over_the_limit_is_refused_before_a_byte_is_written() {
    let store = store();
    let sha = sha256_hex(b"x");
    match store.write(&sha, 0, LIMIT + 1, LIMIT, b"x") {
        Err(ArtifactError::TooLarge { limit }) => assert_eq!(limit, LIMIT),
        other => panic!("{other:?}"),
    }
    assert_eq!(store.status(&sha).unwrap().received_bytes, 0);
}

#[test]
fn a_name_that_is_not_a_hash_is_refused_so_no_path_can_be_named() {
    let store = store();
    for bad in [
        "../geeg-harness.db",
        "ABCD",
        &"g".repeat(64),
        &"A".repeat(64),
    ] {
        assert!(
            matches!(store.status(bad), Err(ArtifactError::BadName)),
            "{bad}"
        );
        assert!(matches!(
            store.write(bad, 0, 1, LIMIT, b"x"),
            Err(ArtifactError::BadName)
        ));
    }
}

#[test]
fn sending_a_complete_artifact_again_changes_nothing() {
    let store = store();
    let content = b"same";
    let sha = sha256_hex(content);
    store.write(&sha, 0, 4, LIMIT, content).unwrap();
    let again = store.write(&sha, 0, 4, LIMIT, content).unwrap();
    assert!(again.complete);
    assert_eq!(store.read(&sha, 0, 4).unwrap(), content);
}

#[test]
fn the_laptop_can_store_bytes_of_its_own() {
    let store = store();
    let sha = store.put_bytes(b"an input made on the laptop").unwrap();
    assert_eq!(sha, sha256_hex(b"an input made on the laptop"));
    assert!(store.status(&sha).unwrap().complete);
}

#[test]
fn a_sweep_removes_old_unfinished_parts_and_keeps_finished_artifacts() {
    let store = store();
    let done = store.put_bytes(b"finished").unwrap();
    let half = sha256_hex(b"never finished");
    store.write(&half, 0, 14, LIMIT, b"never").unwrap();
    // Nothing is old yet.
    assert_eq!(
        store.sweep(SystemTime::now() - Duration::from_secs(3600)),
        0
    );
    assert_eq!(store.sweep(SystemTime::now() + Duration::from_secs(1)), 1);
    assert_eq!(store.status(&half).unwrap().received_bytes, 0);
    assert!(store.status(&done).unwrap().complete);
}
