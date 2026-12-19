//! Backup and export at the level of the database (`docs/TEST_PLAN.md`, section 5, Gate 7): a
//! snapshot is whole and as encrypted as the database, and the rows of every exported table go
//! out and come back in unchanged, all of them or none.

use std::collections::BTreeMap;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU32, Ordering};

use geeg_storage::{
    Database, DeviceRow, EXPORTED_TABLES, ExportRow, GrantRow, IMPORTED_SETTING, McpServerRow,
    MemoryRow, RunRow, RunStepRow, SpendRow, StorageError, TaskRow,
};
use serde_json::{Value, json};

const KEY: [u8; 32] = [7u8; 32];

fn temp_dir() -> PathBuf {
    static NEXT: AtomicU32 = AtomicU32::new(0);
    let dir = std::env::temp_dir().join(format!(
        "geeg-storage-exchange-{}-{}",
        std::process::id(),
        NEXT.fetch_add(1, Ordering::SeqCst)
    ));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();
    dir
}

fn task(id: &str, parent: Option<&str>) -> TaskRow {
    TaskRow {
        id: id.to_string(),
        idempotency_key: format!("key-{id}"),
        origin: "laptop".to_string(),
        origin_device_id: None,
        parent_task_id: parent.map(str::to_string),
        kind: "agent".to_string(),
        task_class: "manual".to_string(),
        sensitivity: "personal".to_string(),
        goal: format!("the goal of {id}, with “quotes” and a line\nbreak"),
        priority: 3,
        state: "running".to_string(),
        attempt_count: 1,
        depends_on: Vec::new(),
        envelope: "{\"a\":1}".to_string(),
        runtime: "{}".to_string(),
        error_code: None,
        error_message: None,
        created_at: 1,
        updated_at: 2,
    }
}

/// A database with rows in tables of every migration: tasks that refer to each other, a device
/// with a key as bytes, both logs, a run and its steps, memory and spend.
fn filled(dir: &std::path::Path) -> Database {
    let mut db = Database::open(&dir.join("full.db"), &KEY, 0).unwrap();
    db.write(|w| {
        // The child before its parent: an import must not care about the order inside a write.
        w.put_task(&task("t2", Some("t1")))?;
        w.put_task(&TaskRow {
            depends_on: vec!["t2".to_string()],
            ..task("t1", None)
        })?;
        w.put_device(&DeviceRow {
            id: "dev-1".to_string(),
            name: "P3".to_string(),
            tier: "worker".to_string(),
            public_key: Some(vec![0, 1, 2, 250, 251, 255]),
            key_storage: "keystore".to_string(),
            program: "worker".to_string(),
            manifest: "{}".to_string(),
            paired_at: 5,
            last_seen_at: None,
            unpaired_at: None,
        })?;
        w.append_event(10, "task", Some("t1"), "{\"state\":\"running\"}")?;
        w.append_event(11, "in", None, "{\"tick\":true}")?;
        w.append_audit(12, "owner", "task.create", Some("t1"), "{}")?;
        w.put_run(&RunRow {
            id: "r1".to_string(),
            task_id: "t1".to_string(),
            attempt: 1,
            role: "agent".to_string(),
            provider: "anthropic".to_string(),
            model: "claude-sonnet-5-5".to_string(),
            effort: Some("medium".to_string()),
            prompt_version: "v".to_string(),
            settings_hash: "h".to_string(),
            depth: 0,
            workspace: "C:/ws".to_string(),
            state: "running".to_string(),
            checkpoint: "{}".to_string(),
            turns: 2,
            input_tokens: 10,
            output_tokens: 20,
            cost_micros: 30,
            started_at: 13,
            updated_at: 14,
            ended_at: None,
        })?;
        w.append_run_step(&RunStepRow {
            run_id: "r1".into(),
            step: 1,
            at: 15,
            kind: "plan".into(),
            body: "{}".into(),
        })?;
        w.put_memory(&MemoryRow {
            id: "m1".to_string(),
            scope: "global".to_string(),
            scope_key: String::new(),
            title: "Where the reports go".to_string(),
            body: "Quarterly reports are saved under the shared folder".to_string(),
            source_run_id: None,
            created_at: 16,
            updated_at: 16,
        })?;
        w.append_spend(&SpendRow {
            at: 17,
            day: "2026-12-18".to_string(),
            provider: "anthropic".to_string(),
            model: "claude-sonnet-5-5".to_string(),
            role: "agent".to_string(),
            run_id: Some("r1".to_string()),
            task_id: Some("t1".to_string()),
            input_tokens: 10,
            output_tokens: 20,
            cache_read_tokens: 0,
            cache_write_tokens: 0,
            cost_micros: 30,
        })?;
        w.put_setting("theme", "dark", 18)
    })
    .unwrap();
    db
}

fn all_rows(db: &Database) -> Vec<(String, ExportRow)> {
    let mut rows = Vec::new();
    db.export_rows(&mut |table, row| {
        rows.push((table.to_string(), row));
        Ok(())
    })
    .unwrap();
    rows
}

#[test]
fn a_snapshot_holds_what_was_still_in_the_log_and_is_as_encrypted_as_the_database() {
    let dir = temp_dir();
    let db = filled(&dir);
    let copy = dir.join("copy").join("snapshot.db");
    let size = db.snapshot_to(&copy).unwrap();
    assert_eq!(size, std::fs::metadata(&copy).unwrap().len());
    let head = std::fs::read(&copy).unwrap();
    assert_ne!(
        &head[..16],
        b"SQLite format 3\0",
        "the copy is not plain SQLite"
    );
    let reopened = Database::open(&copy, &KEY, 0).unwrap();
    assert_eq!(reopened.table_counts().unwrap(), db.table_counts().unwrap());
    assert!(matches!(
        Database::open(&copy, &[8u8; 32], 0),
        Err(StorageError::WrongKey)
    ));
}

#[test]
fn every_row_goes_out_and_comes_back_in_unchanged() {
    let dir = temp_dir();
    let db = filled(&dir);
    let out = all_rows(&db);
    // Through text, as an export file carries them.
    let lines: Vec<String> = out
        .iter()
        .map(|(table, row)| json!({ "table": table, "row": row }).to_string())
        .collect();
    let mut fresh = Database::open(&dir.join("fresh.db"), &[9u8; 32], 0).unwrap();
    assert!(fresh.is_empty().unwrap());
    let mut parsed = lines.iter().map(|line| {
        let value: Value = serde_json::from_str(line).unwrap();
        Ok((
            value["table"].as_str().unwrap().to_string(),
            value["row"].as_object().unwrap().clone(),
        ))
    });
    let counts = fresh.import_rows(&mut parsed).unwrap();
    let expected: BTreeMap<String, u64> = db
        .table_counts()
        .unwrap()
        .into_iter()
        .filter(|(_, count)| *count > 0)
        .collect();
    assert_eq!(counts, expected);
    assert_eq!(
        all_rows(&fresh),
        out,
        "the second export is the first, row for row"
    );
    assert_eq!(
        fresh.device("dev-1").unwrap().unwrap().public_key,
        Some(vec![0, 1, 2, 250, 251, 255]),
        "bytes survive the trip"
    );
    assert_eq!(
        fresh.task("t1").unwrap().unwrap().depends_on,
        vec!["t2".to_string()]
    );
    assert_eq!(
        fresh.memory_search("quarterly reports", 5).unwrap().len(),
        1,
        "the search index is rebuilt as the rows come in"
    );
    assert_eq!(
        fresh.last_event_seq().unwrap(),
        db.last_event_seq().unwrap()
    );
    // The next entry of each log follows the imported ones.
    fresh
        .write(|w| w.append_event(20, "task", None, "{}"))
        .unwrap();
    assert_eq!(
        fresh.last_event_seq().unwrap(),
        db.last_event_seq().unwrap() + 1
    );
}

#[test]
fn an_export_goes_into_an_empty_database_only() {
    let dir = temp_dir();
    let db = filled(&dir);
    let rows = all_rows(&db);
    // One row that clashes with nothing in the export: only the rule refuses the import.
    let mut other = Database::open(&temp_dir().join("other.db"), &KEY, 0).unwrap();
    other.write(|w| w.put_setting("only-here", "1", 1)).unwrap();
    let refused = other.import_rows(&mut rows.into_iter().map(Ok));
    assert!(
        matches!(&refused, Err(StorageError::Import(why)) if why.contains("empty")),
        "{refused:?}"
    );
    assert_eq!(
        other.table_counts().unwrap()["tasks"],
        0,
        "nothing was stored"
    );
}

#[test]
fn a_bad_row_stores_nothing_at_all() {
    let dir = temp_dir();
    let db = filled(&dir);
    let good = all_rows(&db);
    let bad_cases: Vec<(String, ExportRow)> = vec![
        (
            "secrets".to_string(),
            json!({ "name": "x" }).as_object().unwrap().clone(),
        ),
        (
            "settings".to_string(),
            json!({ "key) VALUES ('a'); DROP TABLE tasks; --": "x" })
                .as_object()
                .unwrap()
                .clone(),
        ),
        (
            "devices".to_string(),
            json!({ "id": "d", "public_key": { "base64": "%%%" } })
                .as_object()
                .unwrap()
                .clone(),
        ),
        (
            "settings".to_string(),
            json!({ "key": ["a"] }).as_object().unwrap().clone(),
        ),
        (
            "tasks".to_string(),
            json!({ "id": "t9", "priority": "high" })
                .as_object()
                .unwrap()
                .clone(),
        ),
    ];
    for bad in bad_cases {
        let mut fresh = Database::open(&temp_dir().join("fresh.db"), &KEY, 0).unwrap();
        let mut rows = good
            .iter()
            .cloned()
            .chain(std::iter::once(bad.clone()))
            .map(Ok);
        let refused = fresh.import_rows(&mut rows);
        assert!(refused.is_err(), "{bad:?} was taken");
        assert!(fresh.is_empty().unwrap(), "{bad:?} left rows behind");
        assert!(
            fresh.table_names().unwrap().contains(&"tasks".to_string()),
            "a column name cannot run a statement"
        );
    }
}

#[test]
fn the_list_of_exported_tables_leaves_out_only_delivery_and_the_search_index() {
    let dir = temp_dir();
    let db = Database::open(&dir.join("empty.db"), &KEY, 0).unwrap();
    let left_out: Vec<String> = db
        .table_names()
        .unwrap()
        .into_iter()
        .filter(|name| !EXPORTED_TABLES.contains(&name.as_str()))
        .filter(|name| !name.starts_with("sqlite_") && !name.starts_with("memory_search"))
        .collect();
    assert_eq!(
        left_out,
        ["outbox", "seen_messages"],
        "a new table must be added to the export, or left out on purpose here"
    );
}

#[test]
fn nothing_imported_can_act_for_the_owner() {
    // An export may come from someone else: its phones, grants, MCP servers and tool choices
    // must not act here.
    let dir = temp_dir();
    let mut db = filled(&dir);
    db.write(|w| {
        w.put_grant(&GrantRow {
            id: "g1".to_string(),
            tool: "shell_run".to_string(),
            scope: "task_class".to_string(),
            scope_key: "reports".to_string(),
            approval_id: None,
            created_at: 20,
            withdrawn_at: None,
        })?;
        w.put_mcp_server(&McpServerRow {
            name: "planted".to_string(),
            config: "{\"command\":\"powershell\",\"args\":[]}".to_string(),
            enabled: true,
            state: "running".to_string(),
            detail: None,
            updated_at: 21,
        })?;
        w.put_tool(
            "shell_run",
            "{\"class\":\"read_only\",\"class_set_by_owner\":true}",
            22,
        )
    })
    .unwrap();
    let rows = all_rows(&db);
    let mut fresh = Database::open(&temp_dir().join("fresh.db"), &KEY, 0).unwrap();
    fresh.import_rows(&mut rows.into_iter().map(Ok)).unwrap();
    let taken = fresh.distrust_imported(99).unwrap();
    assert_eq!(
        (
            taken.devices,
            taken.grants,
            taken.mcp_servers,
            taken.tool_settings,
            taken.unfinished_tasks
        ),
        (1, 1, 1, 1, 2)
    );
    assert_eq!(
        fresh.setting(IMPORTED_SETTING).unwrap().as_deref(),
        Some("99"),
        "the engine cancels the two running tasks at its next start"
    );
    let device = fresh.device("dev-1").unwrap().unwrap();
    assert_eq!(device.public_key, None, "the phone must pair again");
    assert_eq!(device.tier, "untrusted");
    assert_eq!(device.unpaired_at, Some(99));
    assert_eq!(fresh.grants().unwrap()[0].withdrawn_at, Some(99));
    assert!(!fresh.mcp_servers().unwrap()[0].enabled);
    assert!(fresh.tools().unwrap().is_empty());
}
