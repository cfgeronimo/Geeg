//! The encrypted database: creating it, reopening it, a wrong key, migrations, and what can be
//! read in the raw file (`docs/TEST_PLAN.md`, section 5, Gate 2, "Storage").

use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU32, Ordering};

use geeg_storage::{AttemptRow, Database, MIGRATIONS, Migration, StorageError, TaskRow};

const KEY: [u8; 32] = [7u8; 32];
const OTHER_KEY: [u8; 32] = [8u8; 32];
const NOW: i64 = 1_800_000_000_000;
const MARKER: &str = "MARKER-geeg-7f3a91c2-plain-words-of-a-task";

fn temp_dir() -> PathBuf {
    static NEXT: AtomicU32 = AtomicU32::new(0);
    let dir = std::env::temp_dir().join(format!(
        "geeg-storage-{}-{}",
        std::process::id(),
        NEXT.fetch_add(1, Ordering::SeqCst)
    ));
    // A folder left by an earlier run that had the same process id must not be reused.
    let _ = fs::remove_dir_all(&dir);
    fs::create_dir_all(&dir).unwrap();
    dir
}

fn task(id: &str, key: &str, goal: &str) -> TaskRow {
    TaskRow {
        id: id.to_string(),
        idempotency_key: key.to_string(),
        origin: "laptop".to_string(),
        origin_device_id: None,
        parent_task_id: None,
        kind: "work".to_string(),
        task_class: "test".to_string(),
        sensitivity: "work".to_string(),
        goal: goal.to_string(),
        priority: 3,
        state: "queued".to_string(),
        attempt_count: 0,
        depends_on: vec![],
        envelope: format!(r#"{{"goal":"{goal}"}}"#),
        runtime: r#"{"state":"queued"}"#.to_string(),
        error_code: None,
        error_message: None,
        created_at: NOW,
        updated_at: NOW,
    }
}

/// Every file the database keeps beside its main file, read whole.
fn raw_bytes(db: &Path) -> Vec<u8> {
    let mut all = Vec::new();
    for suffix in ["", "-wal", "-shm", "-journal"] {
        let mut name = db.as_os_str().to_owned();
        name.push(suffix);
        if let Ok(bytes) = fs::read(PathBuf::from(name)) {
            all.extend(bytes);
        }
    }
    all
}

fn contains(haystack: &[u8], needle: &[u8]) -> bool {
    haystack
        .windows(needle.len())
        .any(|window| window == needle)
}

/// A second connection to the same file, for SQL the storage crate itself never runs.
fn raw_connection(path: &Path, key: &[u8; 32]) -> rusqlite::Connection {
    let conn = rusqlite::Connection::open(path).unwrap();
    let hex: String = key.iter().map(|byte| format!("{byte:02x}")).collect();
    conn.execute_batch(&format!("PRAGMA key = \"x'{hex}'\";"))
        .unwrap();
    conn
}

fn table_names(db: &Database) -> Vec<String> {
    db.table_names().unwrap()
}

#[test]
fn a_fresh_database_gets_the_first_migrations_tables() {
    let db = Database::open(&temp_dir().join("geeg.db"), &KEY, NOW).unwrap();
    assert_eq!(db.schema_version().unwrap(), shipped());
    assert_eq!(db.migrations_run(), shipped_levels());
    let tables = table_names(&db);
    for expected in [
        "tasks",
        "task_deps",
        "attempts",
        "events",
        "audit",
        "settings",
        "config_versions",
    ] {
        assert!(
            tables.iter().any(|t| t == expected),
            "no table {expected} in {tables:?}"
        );
    }
}

#[test]
fn reopening_keeps_what_was_stored() {
    let path = temp_dir().join("geeg.db");
    {
        let mut db = Database::open(&path, &KEY, NOW).unwrap();
        db.write(|w| {
            w.put_task(&task("t1", "k1", "first"))?;
            w.append_event(NOW, "in", Some("t1"), r#"{"event":"tick"}"#)?;
            w.append_audit(NOW, "owner", "task.create", Some("t1"), "{}")?;
            w.put_setting("theme", "dark", NOW)
        })
        .unwrap();
    }
    let db = Database::open(&path, &KEY, NOW + 1).unwrap();
    assert_eq!(db.task("t1").unwrap(), Some(task("t1", "k1", "first")));
    assert_eq!(db.events_after(0, 10).unwrap().len(), 1);
    assert_eq!(db.audit_after(0, 10).unwrap()[0].action, "task.create");
    assert_eq!(db.setting("theme").unwrap().as_deref(), Some("dark"));
}

#[test]
fn migrations_run_once() {
    let path = temp_dir().join("geeg.db");
    assert_eq!(
        Database::open(&path, &KEY, NOW).unwrap().migrations_run(),
        shipped_levels()
    );
    let again = Database::open(&path, &KEY, NOW + 1).unwrap();
    assert!(
        again.migrations_run().is_empty(),
        "a migration ran a second time"
    );
    assert_eq!(again.schema_version().unwrap(), shipped());
}

#[test]
fn a_wrong_key_fails_cleanly_and_leaves_the_file_alone() {
    let path = temp_dir().join("geeg.db");
    {
        let mut db = Database::open(&path, &KEY, NOW).unwrap();
        db.write(|w| w.put_task(&task("t1", "k1", "first")))
            .unwrap();
    }
    let before = fs::read(&path).unwrap();
    assert!(matches!(
        Database::open(&path, &OTHER_KEY, NOW),
        Err(StorageError::WrongKey)
    ));
    assert_eq!(
        fs::read(&path).unwrap(),
        before,
        "the file changed under a wrong key"
    );
    assert!(
        Database::open(&path, &KEY, NOW)
            .unwrap()
            .task("t1")
            .unwrap()
            .is_some(),
        "the right key no longer opens it"
    );
}

#[test]
fn a_key_that_is_not_32_bytes_is_refused() {
    let path = temp_dir().join("geeg.db");
    assert!(matches!(
        Database::open(&path, &[1u8; 16], NOW),
        Err(StorageError::BadKey)
    ));
    assert!(!path.exists(), "a database file was made with a bad key");
}

#[test]
fn a_marker_string_cannot_be_read_in_the_file() {
    let path = temp_dir().join("geeg.db");
    let mut db = Database::open(&path, &KEY, NOW).unwrap();
    db.write(|w| {
        w.put_task(&task("t1", "k1", MARKER))?;
        w.append_event(NOW, "in", Some("t1"), &format!(r#"{{"goal":"{MARKER}"}}"#))?;
        w.append_audit(NOW, "owner", "task.create", Some("t1"), MARKER)?;
        Ok(())
    })
    .unwrap();
    assert!(
        !contains(&raw_bytes(&path), MARKER.as_bytes()),
        "the marker is readable while the database is open"
    );
    drop(db);
    let bytes = raw_bytes(&path);
    assert!(bytes.len() > 4096);
    assert!(
        !contains(&bytes, MARKER.as_bytes()),
        "the marker is readable in the closed file"
    );
    assert!(
        !contains(&bytes, b"CREATE TABLE"),
        "the schema is readable in the file"
    );
}

#[test]
fn the_same_search_does_find_the_marker_in_a_database_that_is_not_encrypted() {
    // The control for the test above: it shows the search would catch a plain database.
    let path = temp_dir().join("plain.db");
    let conn = rusqlite::Connection::open(&path).unwrap();
    conn.execute_batch(&format!(
        "CREATE TABLE t (goal TEXT); INSERT INTO t VALUES ('{MARKER}');"
    ))
    .unwrap();
    drop(conn);
    assert!(contains(&raw_bytes(&path), MARKER.as_bytes()));
}

#[test]
fn the_file_does_not_look_like_a_plain_sqlite_database() {
    let path = temp_dir().join("geeg.db");
    drop(Database::open(&path, &KEY, NOW).unwrap());
    assert!(!fs::read(&path).unwrap().starts_with(b"SQLite format 3"));
    assert!(
        rusqlite::Connection::open(&path)
            .unwrap()
            .query_row("SELECT count(*) FROM sqlite_master", [], |r| r
                .get::<_, i64>(0))
            .is_err()
    );
}

#[test]
fn write_ahead_logging_and_foreign_keys_are_on() {
    let db = Database::open(&temp_dir().join("geeg.db"), &KEY, NOW).unwrap();
    assert_eq!(db.pragma("journal_mode").unwrap(), "wal");
    assert_eq!(db.pragma("foreign_keys").unwrap(), "1");
    assert_eq!(
        db.pragma("synchronous").unwrap(),
        "2",
        "full: a commit survives a power cut"
    );
}

#[test]
fn a_task_cannot_depend_on_a_task_that_is_not_stored() {
    let mut db = Database::open(&temp_dir().join("geeg.db"), &KEY, NOW).unwrap();
    let mut row = task("t1", "k1", "first");
    row.depends_on = vec!["missing".to_string()];
    assert!(db.write(|w| w.put_task(&row)).is_err());
    assert_eq!(
        db.task("t1").unwrap(),
        None,
        "a failed write left half a task behind"
    );
}

#[test]
fn a_task_keeps_its_dependencies() {
    let mut db = Database::open(&temp_dir().join("geeg.db"), &KEY, NOW).unwrap();
    let mut second = task("t2", "k2", "second");
    second.depends_on = vec!["t1".to_string()];
    db.write(|w| {
        w.put_task(&task("t1", "k1", "first"))?;
        w.put_task(&second)
    })
    .unwrap();
    assert_eq!(db.task("t2").unwrap().unwrap().depends_on, ["t1"]);
    assert_eq!(db.tasks().unwrap().len(), 2);
}

#[test]
fn storing_a_task_again_updates_it() {
    let mut db = Database::open(&temp_dir().join("geeg.db"), &KEY, NOW).unwrap();
    let mut row = task("t1", "k1", "first");
    db.write(|w| w.put_task(&row)).unwrap();
    row.state = "failed".to_string();
    row.attempt_count = 2;
    row.error_code = Some("lease_expired".to_string());
    row.error_message = Some("The lease ran out.".to_string());
    row.updated_at = NOW + 5;
    db.write(|w| w.put_task(&row)).unwrap();
    assert_eq!(db.task("t1").unwrap(), Some(row));
    assert_eq!(db.tasks().unwrap().len(), 1);
}

#[test]
fn the_same_idempotency_key_cannot_be_stored_for_two_tasks() {
    let mut db = Database::open(&temp_dir().join("geeg.db"), &KEY, NOW).unwrap();
    db.write(|w| w.put_task(&task("t1", "same", "first")))
        .unwrap();
    assert!(
        db.write(|w| w.put_task(&task("t2", "same", "second")))
            .is_err()
    );
    let mut from_phone = task("t3", "same", "third");
    from_phone.origin = "n30".to_string();
    from_phone.origin_device_id = Some("0123456789abcdef0123456789abcdef".to_string());
    db.write(|w| w.put_task(&from_phone)).unwrap();
    assert_eq!(
        db.task("t3").unwrap(),
        Some(from_phone),
        "the same key from another origin is another task"
    );
}

#[test]
fn an_attempt_is_stored_and_updated_by_its_number() {
    let mut db = Database::open(&temp_dir().join("geeg.db"), &KEY, NOW).unwrap();
    let mut attempt = AttemptRow {
        task_id: "t1".to_string(),
        attempt: 1,
        device_id: Some("d1".to_string()),
        lease_id: Some("l1".to_string()),
        offered_at: Some(NOW),
        claimed_at: None,
        ended_at: None,
        outcome: None,
        error_code: None,
        error_message: None,
        result: None,
    };
    db.write(|w| {
        w.put_task(&task("t1", "k1", "first"))?;
        w.put_attempt(&attempt)
    })
    .unwrap();
    attempt.claimed_at = Some(NOW + 10);
    attempt.ended_at = Some(NOW + 900);
    attempt.outcome = Some("succeeded".to_string());
    attempt.result = Some(r#"{"summary":"done"}"#.to_string());
    db.write(|w| w.put_attempt(&attempt)).unwrap();
    assert_eq!(db.attempts("t1").unwrap(), [attempt]);
}

#[test]
fn event_numbers_only_go_up_also_after_reopening() {
    let path = temp_dir().join("geeg.db");
    let mut db = Database::open(&path, &KEY, NOW).unwrap();
    let first = db.write(|w| w.append_event(NOW, "in", None, "{}")).unwrap();
    let second = db
        .write(|w| w.append_event(NOW, "task", Some("t1"), "{}"))
        .unwrap();
    assert!(second > first);
    drop(db);
    let mut db = Database::open(&path, &KEY, NOW).unwrap();
    let third = db.write(|w| w.append_event(NOW, "in", None, "{}")).unwrap();
    assert!(third > second);
    assert_eq!(db.last_event_seq().unwrap(), third);
    let after_first = db.events_after(first, 10).unwrap();
    assert_eq!(
        after_first.iter().map(|e| e.seq).collect::<Vec<_>>(),
        [second, third]
    );
    assert_eq!(after_first[0].task_id.as_deref(), Some("t1"));
    assert_eq!(
        db.events_after(0, 2).unwrap().len(),
        2,
        "the limit is respected"
    );
}

#[test]
fn the_session_log_and_the_audit_log_cannot_be_changed_or_deleted() {
    let path = temp_dir().join("geeg.db");
    let mut db = Database::open(&path, &KEY, NOW).unwrap();
    db.write(|w| {
        w.append_event(NOW, "in", None, "{}")?;
        w.append_audit(NOW, "owner", "task.create", None, "{}")?;
        Ok(())
    })
    .unwrap();
    let other = raw_connection(&path, &KEY);
    for sql in [
        "UPDATE events SET body = 'x'",
        "DELETE FROM events",
        "UPDATE audit SET detail = 'x'",
        "DELETE FROM audit",
    ] {
        let error = other.execute_batch(sql).expect_err(sql);
        assert!(error.to_string().contains("append-only"), "{sql}: {error}");
    }
    assert_eq!(db.events_after(0, 10).unwrap().len(), 1);
    assert_eq!(db.audit_after(0, 10).unwrap().len(), 1);
}

#[test]
fn a_write_that_fails_leaves_nothing_behind() {
    let mut db = Database::open(&temp_dir().join("geeg.db"), &KEY, NOW).unwrap();
    let result: Result<(), StorageError> = db.write(|w| {
        w.put_task(&task("t1", "k1", "first"))?;
        w.append_event(NOW, "in", Some("t1"), "{}")?;
        Err(StorageError::Io {
            what: "do something else",
            kind: std::io::ErrorKind::Other,
        })
    });
    assert!(result.is_err());
    assert_eq!(db.tasks().unwrap().len(), 0);
    assert_eq!(db.events_after(0, 10).unwrap().len(), 0);
}

/// The level of the newest migration the program has.
fn shipped() -> u32 {
    MIGRATIONS.last().unwrap().level
}

fn shipped_levels() -> Vec<u32> {
    MIGRATIONS.iter().map(|migration| migration.level).collect()
}

/// A migration one level above what the program has.
fn later() -> Migration {
    Migration {
        level: shipped() + 1,
        name: "notes",
        sql: "CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT NOT NULL) STRICT;",
    }
}

fn broken() -> Migration {
    Migration {
        level: shipped() + 1,
        name: "broken",
        sql: "CREATE TABLE half (id INTEGER PRIMARY KEY); CREATE TABLE tasks (again TEXT);",
    }
}

fn with(extra: &[Migration]) -> Vec<Migration> {
    MIGRATIONS.iter().chain(extra).cloned().collect()
}

#[test]
fn a_later_migration_runs_on_an_existing_database_and_keeps_its_data() {
    let path = temp_dir().join("geeg.db");
    {
        let mut db = Database::open(&path, &KEY, NOW).unwrap();
        db.write(|w| w.put_task(&task("t1", "k1", "first")))
            .unwrap();
    }
    let db = Database::open_with(&path, &KEY, NOW + 1, &with(&[later()])).unwrap();
    assert_eq!(db.migrations_run(), [shipped() + 1]);
    assert_eq!(db.schema_version().unwrap(), shipped() + 1);
    assert!(table_names(&db).iter().any(|t| t == "notes"));
    assert!(db.task("t1").unwrap().is_some());
}

#[test]
fn a_migration_that_fails_is_rolled_back_and_reported() {
    let path = temp_dir().join("geeg.db");
    {
        let mut db = Database::open(&path, &KEY, NOW).unwrap();
        db.write(|w| w.put_task(&task("t1", "k1", "first")))
            .unwrap();
    }
    match Database::open_with(&path, &KEY, NOW + 1, &with(&[broken()])) {
        Err(StorageError::MigrationFailed { level, .. }) if level == shipped() + 1 => {}
        Err(other) => panic!("expected MigrationFailed for the new level, got {other}"),
        Ok(_) => panic!("a broken migration was reported as done"),
    }
    let db = Database::open(&path, &KEY, NOW + 2).unwrap();
    assert_eq!(
        db.schema_version().unwrap(),
        shipped(),
        "the level moved although the migration failed"
    );
    assert!(
        !table_names(&db).iter().any(|t| t == "half"),
        "half of the failed migration stayed"
    );
    assert!(db.task("t1").unwrap().is_some());
}

#[test]
fn a_database_newer_than_the_program_is_refused() {
    let path = temp_dir().join("geeg.db");
    drop(Database::open_with(&path, &KEY, NOW, &with(&[later()])).unwrap());
    assert!(matches!(
        Database::open(&path, &KEY, NOW + 1),
        Err(StorageError::TooNew { found, known }) if found == shipped() + 1 && known == shipped()
    ));
}

fn backups(dir: &Path) -> Vec<String> {
    let mut names: Vec<String> = fs::read_dir(dir)
        .unwrap()
        .map(|e| e.unwrap().file_name().to_string_lossy().into_owned())
        .filter(|n| n.ends_with(".bak"))
        .collect();
    names.sort();
    names
}

#[test]
fn a_copy_is_kept_before_a_migration_changes_an_existing_database() {
    let dir = temp_dir();
    let path = dir.join("geeg.db");
    {
        let mut db = Database::open(&path, &KEY, NOW).unwrap();
        db.write(|w| w.put_task(&task("t1", "k1", MARKER))).unwrap();
    }
    assert!(
        backups(&dir).is_empty(),
        "a fresh database has nothing to copy"
    );
    let db = Database::open_with(&path, &KEY, NOW + 1, &with(&[later()])).unwrap();
    let copy = db.backup_made().expect("a copy was made").to_path_buf();
    assert_eq!(
        backups(&dir),
        [format!(
            "geeg.db.before-migration-{:04}.20270115T080000Z.bak",
            shipped() + 1
        )]
    );
    drop(db);
    assert!(
        !contains(&fs::read(&copy).unwrap(), MARKER.as_bytes()),
        "the copy is readable"
    );
    let old = Database::open(&copy, &KEY, NOW + 2).unwrap();
    assert_eq!(
        old.schema_version().unwrap(),
        shipped(),
        "the copy is the database as it was before the migration"
    );
    assert!(old.task("t1").unwrap().is_some());
}

#[test]
fn only_the_five_newest_copies_are_kept() {
    let dir = temp_dir();
    let path = dir.join("geeg.db");
    drop(Database::open(&path, &KEY, NOW).unwrap());
    let mut all = MIGRATIONS.to_vec();
    // Leaked names and SQL: a test-only way to make seven more migrations.
    for level in shipped() + 1..=shipped() + 7 {
        let sql: &'static str = Box::leak(
            format!("CREATE TABLE extra_{level} (id INTEGER PRIMARY KEY) STRICT;").into_boxed_str(),
        );
        all.push(Migration {
            level,
            name: "extra",
            sql,
        });
        drop(Database::open_with(&path, &KEY, NOW + i64::from(level) * 60_000, &all).unwrap());
    }
    let kept = backups(&dir);
    assert_eq!(kept.len(), 5, "{kept:?}");
    assert!(
        kept[0].contains(&format!("before-migration-{:04}", shipped() + 3)),
        "the oldest copies were not the ones removed: {kept:?}"
    );
    assert!(kept[4].contains(&format!("before-migration-{:04}", shipped() + 7)));
}

#[test]
fn no_error_repeats_the_key() {
    let path = temp_dir().join("geeg.db");
    drop(Database::open(&path, &KEY, NOW).unwrap());
    let key_hex = "08".repeat(32);
    // A plain file where a folder is needed: the database cannot be made there.
    let blocker = temp_dir().join("blocker");
    fs::write(&blocker, b"in the way").unwrap();
    let errors = [
        Database::open(&path, &OTHER_KEY, NOW).err().unwrap(),
        Database::open(&path, &[9u8; 5], NOW).err().unwrap(),
        Database::open(&blocker.join("geeg.db"), &OTHER_KEY, NOW)
            .err()
            .unwrap(),
    ];
    for error in errors {
        let text = format!("{error} / {error:?}");
        assert!(
            !text.contains(&key_hex) && !text.to_lowercase().contains("x'"),
            "{text}"
        );
    }
}

#[test]
fn an_attempt_is_claimed_and_ended_once() {
    let mut db = Database::open(&temp_dir().join("geeg.db"), &KEY, NOW).unwrap();
    db.write(|w| {
        w.put_task(&task("t1", "k1", "first"))?;
        w.start_attempt("t1", 1, "d1", "l1", NOW)?;
        w.claim_attempt("t1", 1, NOW + 10)?;
        w.claim_attempt("t1", 1, NOW + 99)?;
        w.end_attempt(
            "t1",
            1,
            NOW + 500,
            "failed",
            Some("internal"),
            Some("It failed."),
            Some(r#"{"summary":""}"#),
        )?;
        w.end_attempt("t1", 1, NOW + 999, "lease_expired", None, None, None)
    })
    .unwrap();
    let attempt = &db.attempts("t1").unwrap()[0];
    assert_eq!(attempt.offered_at, Some(NOW));
    assert_eq!(
        attempt.claimed_at,
        Some(NOW + 10),
        "a repeated claim moved the time"
    );
    assert_eq!(
        (attempt.ended_at, attempt.outcome.as_deref()),
        (Some(NOW + 500), Some("failed")),
        "an ended attempt was ended again"
    );
    assert_eq!(attempt.error_code.as_deref(), Some("internal"));
    assert_eq!(attempt.result.as_deref(), Some(r#"{"summary":""}"#));
}

#[test]
fn ending_an_attempt_that_was_never_started_changes_nothing() {
    let mut db = Database::open(&temp_dir().join("geeg.db"), &KEY, NOW).unwrap();
    db.write(|w| {
        w.put_task(&task("t1", "k1", "first"))?;
        w.end_attempt("t1", 3, NOW, "failed", None, None, None)
    })
    .unwrap();
    assert!(db.attempts("t1").unwrap().is_empty());
}

#[test]
fn events_can_be_read_without_one_kind_and_the_limit_counts_what_is_returned() {
    let mut db = Database::open(&temp_dir().join("geeg.db"), &KEY, NOW).unwrap();
    db.write(|w| {
        for i in 0..10 {
            w.append_event(NOW, "in", None, "{}")?;
            w.append_event(
                NOW,
                if i % 2 == 0 { "task" } else { "out" },
                Some("t1"),
                "{}",
            )?;
        }
        Ok(())
    })
    .unwrap();
    let first = db.events_after_without(0, "in", 4).unwrap();
    assert_eq!(
        first.len(),
        4,
        "the limit was spent on rows that were left out"
    );
    assert!(first.iter().all(|e| e.kind != "in"));
    let rest = db.events_after_without(first[3].seq, "in", 100).unwrap();
    assert_eq!(rest.len(), 6);
}

#[test]
fn tasks_that_refer_to_each_other_are_stored_in_any_order_within_one_write() {
    let mut db = Database::open(&temp_dir().join("geeg.db"), &KEY, NOW).unwrap();
    let mut waits = task("t1", "k1", "waits for the second");
    waits.depends_on = vec!["t2".to_string()];
    let mut child = task("t0", "k0", "child of the second");
    child.parent_task_id = Some("t2".to_string());
    db.write(|w| {
        w.put_task(&child)?;
        w.put_task(&waits)?;
        w.put_task(&task("t2", "k2", "second"))
    })
    .unwrap();
    assert_eq!(db.tasks().unwrap().len(), 3);
    assert_eq!(db.task("t1").unwrap().unwrap().depends_on, ["t2"]);
}
