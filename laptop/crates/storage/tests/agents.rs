//! The tables of migration 4: runs and their steps, tool calls, grants, memory and its search,
//! and spend.

use std::sync::atomic::{AtomicU32, Ordering};

use geeg_storage::{
    Database, GrantRow, MemoryRow, RunRow, RunStepRow, SpendRow, TaskRow, ToolCallRow,
};

fn temp_db() -> Database {
    static NEXT: AtomicU32 = AtomicU32::new(0);
    let dir = std::env::temp_dir().join(format!(
        "geeg-storage-agents-{}-{}",
        std::process::id(),
        NEXT.fetch_add(1, Ordering::SeqCst)
    ));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();
    Database::open(&dir.join("test.db"), &[7u8; 32], 0).unwrap()
}

fn task(id: &str) -> TaskRow {
    TaskRow {
        id: id.to_string(),
        idempotency_key: format!("key-{id}"),
        origin: "laptop".to_string(),
        origin_device_id: None,
        parent_task_id: None,
        kind: "agent".to_string(),
        task_class: "manual".to_string(),
        sensitivity: "personal".to_string(),
        goal: "g".to_string(),
        priority: 0,
        state: "running".to_string(),
        attempt_count: 1,
        depends_on: Vec::new(),
        envelope: "{}".to_string(),
        runtime: "{}".to_string(),
        error_code: None,
        error_message: None,
        created_at: 1,
        updated_at: 1,
    }
}

fn run(id: &str, task_id: &str) -> RunRow {
    RunRow {
        id: id.to_string(),
        task_id: task_id.to_string(),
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
        turns: 0,
        input_tokens: 0,
        output_tokens: 0,
        cost_micros: 0,
        started_at: 10,
        updated_at: 10,
        ended_at: None,
    }
}

#[test]
fn the_steps_of_a_run_can_only_be_added_to() {
    let mut db = temp_db();
    db.write(|w| {
        w.put_task(&task("t1"))?;
        w.put_run(&run("r1", "t1"))?;
        w.append_run_step(&RunStepRow {
            run_id: "r1".into(),
            step: 1,
            at: 11,
            kind: "plan".into(),
            body: "{}".into(),
        })?;
        w.update_run("r1", "done", "{\"x\":1}", 2, 100, 20, 300, 12, Some(12))
    })
    .unwrap();
    let stored = db.run("r1").unwrap().unwrap();
    assert_eq!(
        (
            stored.state.as_str(),
            stored.turns,
            stored.cost_micros,
            stored.ended_at
        ),
        ("done", 2, 300, Some(12))
    );
    assert_eq!(db.runs_for_task("t1").unwrap().len(), 1);
    assert!(db.runs_open().unwrap().is_empty());
    assert_eq!(db.run_steps("r1").unwrap().len(), 1);
    // The database itself refuses to change or delete a step.
    let changed = db.write(|w| {
        w.append_run_step(&RunStepRow {
            run_id: "r1".into(),
            step: 1,
            at: 13,
            kind: "other".into(),
            body: "{}".into(),
        })
    });
    assert!(changed.is_err(), "a step number is used once");
}

#[test]
fn a_tool_call_is_found_by_its_run_and_by_the_approval_it_asked_for() {
    let mut db = temp_db();
    let call = ToolCallRow {
        id: "c1".into(),
        run_id: "r1".into(),
        task_id: "t1".into(),
        call_id: "toolu_1".into(),
        tool: "fs_write".into(),
        class: "side_effect".into(),
        arguments: "{\"path\":\"a\"}".into(),
        warnings: "[]".into(),
        state: "asked".into(),
        approval_id: Some("a1".into()),
        grant_id: None,
        result: None,
        is_error: false,
        created_at: 20,
        started_at: None,
        ended_at: None,
    };
    db.write(|w| {
        w.put_task(&task("t1"))?;
        w.put_run(&run("r1", "t1"))?;
        w.put_tool_call(&call)
    })
    .unwrap();
    assert_eq!(
        db.tool_call_by_approval("a1").unwrap().unwrap().call_id,
        "toolu_1"
    );
    let mut done = call.clone();
    done.state = "done".into();
    done.result = Some("wrote".into());
    db.write(|w| w.update_tool_call(&done)).unwrap();
    let stored = db.tool_call("r1", "toolu_1").unwrap().unwrap();
    assert_eq!(
        (stored.state.as_str(), stored.result.as_deref()),
        ("done", Some("wrote"))
    );
    assert_eq!(db.tool_calls_for_run("r1").unwrap().len(), 1);
    // One record per call of a run.
    assert!(db.write(|w| w.put_tool_call(&call)).is_err());
}

#[test]
fn a_grant_is_withdrawn_once_and_kept_for_the_record() {
    let mut db = temp_db();
    db.write(|w| {
        w.put_grant(&GrantRow {
            id: "g1".into(),
            tool: "shell_run".into(),
            scope: "task_class".into(),
            scope_key: "reports".into(),
            approval_id: Some("a1".into()),
            created_at: 5,
            withdrawn_at: None,
        })
    })
    .unwrap();
    assert!(db.write(|w| w.withdraw_grant("g1", 9)).unwrap());
    assert!(
        !db.write(|w| w.withdraw_grant("g1", 10)).unwrap(),
        "once only"
    );
    let grants = db.grants().unwrap();
    assert_eq!(grants.len(), 1);
    assert_eq!(grants[0].withdrawn_at, Some(9));
}

#[test]
fn memory_is_found_by_its_words_and_follows_its_changes() {
    let mut db = temp_db();
    let entry = |id: &str, title: &str, body: &str| MemoryRow {
        id: id.into(),
        scope: "global".into(),
        scope_key: String::new(),
        title: title.into(),
        body: body.into(),
        source_run_id: None,
        created_at: 1,
        updated_at: 1,
    };
    db.write(|w| {
        w.put_memory(&entry(
            "m1",
            "Printer",
            "The printer is on the second floor.",
        ))?;
        w.put_memory(&entry("m2", "Backups", "Backups run every night at two."))
    })
    .unwrap();
    let found = db.memory_search("where is the printer?", 5).unwrap();
    assert_eq!(found.len(), 1);
    assert_eq!(found[0].id, "m1");
    db.write(|w| w.put_memory(&entry("m1", "Printer", "It moved next to the kitchen.")))
        .unwrap();
    assert!(
        db.memory_search("second floor", 5).unwrap().is_empty(),
        "the old words are gone from the index"
    );
    assert_eq!(db.memory_search("kitchen", 5).unwrap()[0].id, "m1");
    assert!(db.write(|w| w.delete_memory("m1")).unwrap());
    assert!(db.memory_search("kitchen", 5).unwrap().is_empty());
    assert!(
        db.memory_search("a an", 5).unwrap().is_empty(),
        "short words search nothing"
    );
    db.write(|w| w.record_memory_read("r1", "m2", 3)).unwrap();
    db.write(|w| w.record_memory_read("r1", "m2", 4)).unwrap();
    assert_eq!(db.memory_read_by("r1").unwrap(), ["m2"]);
}

#[test]
fn spend_adds_up_by_provider_day_and_task() {
    let mut db = temp_db();
    let spent = |day: &str, provider: &str, task: &str, cost: u64| SpendRow {
        at: 1,
        day: day.into(),
        provider: provider.into(),
        model: "m".into(),
        role: "agent".into(),
        run_id: None,
        task_id: Some(task.into()),
        input_tokens: 1,
        output_tokens: 1,
        cache_read_tokens: 0,
        cache_write_tokens: 0,
        cost_micros: cost,
    };
    db.write(|w| {
        w.append_spend(&spent("2026-12-18", "anthropic", "t1", 100))?;
        w.append_spend(&spent("2026-12-18", "anthropic", "t2", 50))?;
        w.append_spend(&spent("2026-12-17", "anthropic", "t1", 1_000))?;
        w.append_spend(&spent("2026-12-18", "openai", "t1", 7))
    })
    .unwrap();
    assert_eq!(db.spent_on("anthropic", "2026-12-18").unwrap(), 150);
    assert_eq!(db.spent_on("anthropic", "2026-12-19").unwrap(), 0);
    assert_eq!(db.spent_by_task("t1").unwrap(), 1_107);
    assert_eq!(db.spend_recent(2).unwrap().len(), 2);
}
