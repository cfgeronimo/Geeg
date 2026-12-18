//! Migration 2: paired devices, approvals, the outbox and the record of messages already seen
//! (`docs/ARCHITECTURE.md`, section 5; `docs/PROTOCOL.md`, sections 9, 10 and 14).

use std::fs;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU32, Ordering};

use geeg_storage::{ApprovalRow, Database, DeviceRow, MIGRATIONS, StorageError, TaskRow};

const KEY: [u8; 32] = [7u8; 32];
const NOW: i64 = 1_800_000_000_000;
const N30: &str = "5a7a78cca4a0f420d9bc62bb669c3c27";
const P3: &str = "abababababababababababababababab";

fn temp_dir() -> PathBuf {
    static NEXT: AtomicU32 = AtomicU32::new(0);
    let dir = std::env::temp_dir().join(format!(
        "geeg-storage-devices-{}-{}",
        std::process::id(),
        NEXT.fetch_add(1, Ordering::SeqCst)
    ));
    // A folder left by an earlier run that had the same process id must not be reused.
    let _ = fs::remove_dir_all(&dir);
    fs::create_dir_all(&dir).unwrap();
    dir
}

fn open() -> Database {
    Database::open(&temp_dir().join("geeg.db"), &KEY, NOW).unwrap()
}

fn device(id: &str, name: &str) -> DeviceRow {
    DeviceRow {
        id: id.to_string(),
        name: name.to_string(),
        tier: "personal".to_string(),
        public_key: Some(vec![0x30, 0x59, 0x01, 0x02, 0x03]),
        key_storage: "keystore".to_string(),
        program: "bridge".to_string(),
        manifest: format!(r#"{{"display_name":"{name}"}}"#),
        paired_at: NOW,
        last_seen_at: None,
        unpaired_at: None,
    }
}

fn task(id: &str) -> TaskRow {
    TaskRow {
        id: id.to_string(),
        idempotency_key: format!("key-{id}"),
        origin: "n30".to_string(),
        origin_device_id: Some(N30.to_string()),
        parent_task_id: None,
        kind: "work".to_string(),
        task_class: "test".to_string(),
        sensitivity: "personal".to_string(),
        goal: "say hello".to_string(),
        priority: 0,
        state: "needs_approval".to_string(),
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

fn approval(id: &str, task_id: &str, created_at: i64) -> ApprovalRow {
    ApprovalRow {
        id: id.to_string(),
        task_id: task_id.to_string(),
        tool: "shell".to_string(),
        tool_class: "side_effect".to_string(),
        arguments: r#"{"command":"dir"}"#.to_string(),
        warnings: "[]".to_string(),
        state: "pending".to_string(),
        scope: None,
        answered_by: None,
        answered_by_device: None,
        created_at,
        expires_at: created_at + 900_000,
        resolved_at: None,
    }
}

#[test]
fn the_second_migration_adds_the_tables_of_gate_3() {
    let db = open();
    assert!(db.schema_version().unwrap() >= 2);
    assert!(
        MIGRATIONS
            .iter()
            .any(|m| m.level == 2 && m.name == "devices")
    );
    let tables = db.table_names().unwrap();
    for expected in ["devices", "approvals", "outbox", "seen_messages"] {
        assert!(
            tables.iter().any(|t| t == expected),
            "no table {expected} in {tables:?}"
        );
    }
}

#[test]
fn a_database_from_gate_2_gains_the_new_tables_and_keeps_its_tasks() {
    let path = temp_dir().join("geeg.db");
    {
        let mut old = Database::open_with(&path, &KEY, NOW, &MIGRATIONS[..1]).unwrap();
        assert_eq!(old.schema_version().unwrap(), 1);
        old.write(|w| w.put_task(&task("t1"))).unwrap();
    }
    let db = Database::open(&path, &KEY, NOW + 1).unwrap();
    assert!(db.migrations_run().contains(&2));
    assert!(
        db.backup_made().is_some(),
        "a copy is kept before it changes"
    );
    assert!(db.task("t1").unwrap().is_some());
    assert!(db.devices().unwrap().is_empty());
}

#[test]
fn a_device_is_stored_read_back_and_updated() {
    let mut db = open();
    db.write(|w| w.put_device(&device(N30, "N30"))).unwrap();
    assert_eq!(db.device(N30).unwrap(), Some(device(N30, "N30")));
    assert_eq!(db.device(P3).unwrap(), None);

    let mut renamed = device(N30, "N30 again");
    renamed.tier = "worker".to_string();
    renamed.manifest = r#"{"display_name":"N30 again","sdk_int":34}"#.to_string();
    db.write(|w| {
        w.put_device(&renamed)?;
        w.put_device(&device(P3, "P3"))
    })
    .unwrap();
    db.write(|w| w.touch_device(N30, NOW + 5)).unwrap();
    renamed.last_seen_at = Some(NOW + 5);
    assert_eq!(db.device(N30).unwrap(), Some(renamed));
    let ids: Vec<String> = db.devices().unwrap().into_iter().map(|d| d.id).collect();
    assert_eq!(
        ids,
        [N30.to_string(), P3.to_string()],
        "in the order of their ids"
    );
}

#[test]
fn unpairing_deletes_the_key_and_keeps_the_name_for_the_record() {
    let mut db = open();
    db.write(|w| {
        w.put_device(&device(N30, "N30"))?;
        w.put_device(&device(P3, "P3"))?;
        w.push_outbox(N30, "m-1", "task.state", Some("t1"), "{}", NOW, false)?;
        w.push_outbox(P3, "m-2", "task.state", Some("t1"), "{}", NOW, false)?;
        Ok(())
    })
    .unwrap();

    assert!(db.write(|w| w.unpair_device(N30, NOW + 9)).unwrap());
    let row = db.device(N30).unwrap().unwrap();
    assert_eq!(row.public_key, None, "the key is deleted");
    assert_eq!(row.tier, "untrusted");
    assert_eq!(row.unpaired_at, Some(NOW + 9));
    assert_eq!(row.name, "N30");
    assert!(
        db.outbox_for(N30, 0, 10).unwrap().is_empty(),
        "nothing waits for a device that is no longer paired"
    );
    assert_eq!(db.outbox_for(P3, 0, 10).unwrap().len(), 1);
    assert_eq!(
        db.device(P3).unwrap().unwrap().public_key,
        device(P3, "P3").public_key
    );

    assert!(
        !db.write(|w| w.unpair_device(N30, NOW + 10)).unwrap(),
        "it is already unpaired"
    );
    assert_eq!(db.device(N30).unwrap().unwrap().unpaired_at, Some(NOW + 9));
    assert!(!db.write(|w| w.unpair_device("nobody", NOW)).unwrap());

    // Pairing the same phone again brings the key back.
    db.write(|w| w.put_device(&device(N30, "N30"))).unwrap();
    let again = db.device(N30).unwrap().unwrap();
    assert!(again.public_key.is_some());
    assert_eq!(again.unpaired_at, None);
    assert_eq!(again.tier, "personal");
}

#[test]
fn an_approval_is_stored_and_the_first_answer_wins() {
    let mut db = open();
    db.write(|w| {
        w.put_task(&task("t1"))?;
        w.put_task(&task("t2"))?;
        w.put_approval(&approval("a2", "t2", NOW + 2))?;
        w.put_approval(&approval("a1", "t1", NOW + 1))
    })
    .unwrap();
    assert_eq!(
        db.approval("a1").unwrap(),
        Some(approval("a1", "t1", NOW + 1))
    );
    assert_eq!(db.approval("nope").unwrap(), None);
    let pending: Vec<String> = db
        .approvals_pending()
        .unwrap()
        .into_iter()
        .map(|a| a.id)
        .collect();
    assert_eq!(pending, ["a1", "a2"], "oldest first");

    let first = db
        .write(|w| w.resolve_approval("a1", "approved", Some("once"), "n30", Some(N30), NOW + 5))
        .unwrap();
    assert!(first);
    let second = db
        .write(|w| w.resolve_approval("a1", "denied", Some("once"), "laptop", None, NOW + 6))
        .unwrap();
    assert!(!second, "a later answer changes nothing");

    let row = db.approval("a1").unwrap().unwrap();
    assert_eq!(row.state, "approved");
    assert_eq!(row.scope.as_deref(), Some("once"));
    assert_eq!(row.answered_by.as_deref(), Some("n30"));
    assert_eq!(row.answered_by_device.as_deref(), Some(N30));
    assert_eq!(row.resolved_at, Some(NOW + 5));
    let pending: Vec<String> = db
        .approvals_pending()
        .unwrap()
        .into_iter()
        .map(|a| a.id)
        .collect();
    assert_eq!(pending, ["a2"]);
    assert!(
        !db.write(|w| w.resolve_approval("nope", "denied", None, "laptop", None, NOW))
            .unwrap()
    );

    let all: Vec<String> = db
        .approvals(10)
        .unwrap()
        .into_iter()
        .map(|a| a.id)
        .collect();
    assert_eq!(all, ["a2", "a1"], "newest first");
    assert_eq!(db.approvals(1).unwrap().len(), 1);
    let of_task: Vec<String> = db
        .approvals_for_task("t1")
        .unwrap()
        .into_iter()
        .map(|a| a.id)
        .collect();
    assert_eq!(of_task, ["a1"]);
}

#[test]
fn an_approval_needs_its_task() {
    let mut db = open();
    let result = db.write(|w| w.put_approval(&approval("a1", "no-such-task", NOW)));
    assert!(matches!(result, Err(StorageError::Sqlite { .. })));
    assert_eq!(db.approval("a1").unwrap(), None);
}

#[test]
fn the_outbox_keeps_messages_in_order_until_they_are_acknowledged() {
    let mut db = open();
    db.write(|w| {
        w.put_device(&device(N30, "N30"))?;
        w.put_device(&device(P3, "P3"))?;
        w.push_outbox(
            N30,
            "m-1",
            "task.state",
            Some("t1"),
            r#"{"n":1}"#,
            NOW,
            false,
        )?;
        w.push_outbox(P3, "m-x", "task.state", Some("t1"), "{}", NOW, false)?;
        w.push_outbox(
            N30,
            "m-2",
            "approval.request",
            Some("a1"),
            r#"{"n":2}"#,
            NOW + 1,
            false,
        )?;
        w.push_outbox(
            N30,
            "m-3",
            "task.state",
            Some("t2"),
            r#"{"n":3}"#,
            NOW + 2,
            false,
        )?;
        Ok(())
    })
    .unwrap();
    let waiting = db.outbox_for(N30, 0, 10).unwrap();
    let ids: Vec<&str> = waiting.iter().map(|m| m.msg_id.as_str()).collect();
    assert_eq!(ids, ["m-1", "m-2", "m-3"]);
    assert_eq!(waiting[1].kind, "approval.request");
    assert_eq!(waiting[1].subject.as_deref(), Some("a1"));
    assert_eq!(waiting[1].body, r#"{"n":2}"#);
    assert_eq!(waiting[1].created_at, NOW + 1);
    assert!(waiting[0].seq < waiting[1].seq && waiting[1].seq < waiting[2].seq);
    assert_eq!(db.outbox_for(N30, 0, 2).unwrap().len(), 2);
    let later: Vec<String> = db
        .outbox_for(N30, waiting[0].seq, 10)
        .unwrap()
        .into_iter()
        .map(|m| m.msg_id)
        .collect();
    assert_eq!(later, ["m-2", "m-3"], "only those after the given number");

    assert!(db.write(|w| w.ack_outbox(N30, "m-2")).unwrap());
    assert!(
        !db.write(|w| w.ack_outbox(N30, "m-2")).unwrap(),
        "already gone"
    );
    assert!(
        !db.write(|w| w.ack_outbox(P3, "m-1")).unwrap(),
        "one device cannot acknowledge another's message"
    );
    let ids: Vec<String> = db
        .outbox_for(N30, 0, 10)
        .unwrap()
        .into_iter()
        .map(|m| m.msg_id)
        .collect();
    assert_eq!(ids, ["m-1", "m-3"]);
    assert_eq!(db.outbox_for(P3, 0, 10).unwrap().len(), 1);
}

#[test]
fn a_newer_state_of_the_same_task_replaces_the_one_still_waiting() {
    let mut db = open();
    db.write(|w| {
        w.put_device(&device(N30, "N30"))?;
        w.put_device(&device(P3, "P3"))?;
        w.push_outbox(
            N30,
            "m-1",
            "task.state",
            Some("t1"),
            r#"{"state":"queued"}"#,
            NOW,
            true,
        )?;
        w.push_outbox(N30, "m-2", "task.state", Some("t2"), "{}", NOW, true)?;
        w.push_outbox(N30, "m-3", "approval.request", Some("t1"), "{}", NOW, true)?;
        w.push_outbox(P3, "m-4", "task.state", Some("t1"), "{}", NOW, true)?;
        w.push_outbox(
            N30,
            "m-5",
            "task.state",
            Some("t1"),
            r#"{"state":"running"}"#,
            NOW + 1,
            true,
        )?;
        Ok(())
    })
    .unwrap();
    let waiting = db.outbox_for(N30, 0, 10).unwrap();
    let ids: Vec<&str> = waiting.iter().map(|m| m.msg_id.as_str()).collect();
    assert_eq!(
        ids,
        ["m-2", "m-3", "m-5"],
        "only the older state of the same task, for the same device, is replaced"
    );
    assert_eq!(db.outbox_for(P3, 0, 10).unwrap().len(), 1);
}

#[test]
fn a_message_id_is_stored_once_in_the_outbox() {
    let mut db = open();
    db.write(|w| w.put_device(&device(N30, "N30"))).unwrap();
    let twice = db.write(|w| {
        w.push_outbox(N30, "m-1", "task.state", None, "{}", NOW, false)?;
        w.push_outbox(N30, "m-1", "task.state", None, "{}", NOW, false)
    });
    assert!(matches!(twice, Err(StorageError::Sqlite { .. })));
    assert!(
        db.outbox_for(N30, 0, 10).unwrap().is_empty(),
        "the write was one"
    );
    let stranger =
        db.write(|w| w.push_outbox("nobody", "m-9", "task.state", None, "{}", NOW, false));
    assert!(stranger.is_err(), "a message needs a device to go to");
}

#[test]
fn a_message_from_a_device_is_marked_seen_once() {
    let mut db = open();
    assert!(!db.message_seen(N30, "m-1").unwrap());
    assert!(
        db.write(|w| w.mark_seen(N30, "m-1", "task.submit", NOW))
            .unwrap()
    );
    assert!(
        !db.write(|w| w.mark_seen(N30, "m-1", "task.submit", NOW + 1))
            .unwrap(),
        "a repeat"
    );
    assert!(db.message_seen(N30, "m-1").unwrap());
    assert!(
        db.write(|w| w.mark_seen(P3, "m-1", "task.submit", NOW))
            .unwrap(),
        "the same id from another device is another message"
    );
    assert!(!db.message_seen(N30, "m-2").unwrap());
}

#[test]
fn old_seen_messages_are_forgotten() {
    let mut db = open();
    db.write(|w| {
        w.mark_seen(N30, "old", "task.submit", NOW)?;
        w.mark_seen(N30, "new", "task.submit", NOW + 100)?;
        Ok(())
    })
    .unwrap();
    assert_eq!(db.write(|w| w.forget_seen_before(NOW + 50)).unwrap(), 1);
    assert!(!db.message_seen(N30, "old").unwrap());
    assert!(db.message_seen(N30, "new").unwrap());
}

#[test]
fn a_failed_write_leaves_no_device_behind() {
    let mut db = open();
    let result: Result<(), StorageError> = db.write(|w| {
        w.put_device(&device(N30, "N30"))?;
        w.push_outbox("nobody", "m-1", "task.state", None, "{}", NOW, false)?;
        Ok(())
    });
    assert!(result.is_err());
    assert!(db.devices().unwrap().is_empty());
}

#[test]
fn the_requests_about_one_subject_can_be_taken_out_for_every_device() {
    let mut db = open();
    db.write(|w| {
        w.put_device(&device(N30, "N30"))?;
        w.put_device(&device(P3, "P3"))?;
        w.push_outbox(N30, "m-1", "approval.request", Some("a1"), "{}", NOW, false)?;
        w.push_outbox(P3, "m-2", "approval.request", Some("a1"), "{}", NOW, false)?;
        w.push_outbox(N30, "m-3", "approval.request", Some("a2"), "{}", NOW, false)?;
        w.push_outbox(
            N30,
            "m-4",
            "approval.resolved",
            Some("a1"),
            "{}",
            NOW,
            false,
        )?;
        Ok(())
    })
    .unwrap();
    assert_eq!(
        db.write(|w| w.drop_outbox("approval.request", "a1"))
            .unwrap(),
        2
    );
    let left: Vec<String> = db
        .outbox_for(N30, 0, 10)
        .unwrap()
        .into_iter()
        .map(|m| m.msg_id)
        .collect();
    assert_eq!(
        left,
        ["m-3", "m-4"],
        "another subject and another type stay"
    );
    assert!(db.outbox_for(P3, 0, 10).unwrap().is_empty());
}

#[test]
fn the_outbox_of_one_device_can_be_cut_to_its_newest_messages() {
    let mut db = open();
    db.write(|w| {
        w.put_device(&device(N30, "N30"))?;
        w.put_device(&device(P3, "P3"))?;
        for n in 0..10 {
            w.push_outbox(
                N30,
                &format!("n-{n}"),
                "task.state",
                Some(&format!("t{n}")),
                "{}",
                NOW + n,
                false,
            )?;
        }
        w.push_outbox(P3, "p-0", "task.state", Some("t0"), "{}", NOW, false)?;
        Ok(())
    })
    .unwrap();
    assert_eq!(db.write(|w| w.trim_outbox(N30, 4)).unwrap(), 6);
    let left: Vec<String> = db
        .outbox_for(N30, 0, 100)
        .unwrap()
        .into_iter()
        .map(|m| m.msg_id)
        .collect();
    assert_eq!(left, ["n-6", "n-7", "n-8", "n-9"], "the newest stay");
    assert_eq!(
        db.outbox_for(P3, 0, 100).unwrap().len(),
        1,
        "another device's are not touched"
    );
    assert_eq!(
        db.write(|w| w.trim_outbox(N30, 4)).unwrap(),
        0,
        "nothing more to cut"
    );
}
