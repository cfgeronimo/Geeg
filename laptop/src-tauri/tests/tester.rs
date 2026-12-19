//! The tester's dashboard on the app's side (ADR 0017): runs read from the tester's folder, newest
//! first; runs that cannot be read are named, not shown; the folder the owner chooses must be the
//! tester's.

use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU32, Ordering};

use geeg_harness::tester_commands::{
    choose_tester_folder, is_tester_folder, tester_folder, tester_runs,
};
use serde_json::json;

fn temp_dir() -> PathBuf {
    static NEXT: AtomicU32 = AtomicU32::new(0);
    let dir = std::env::temp_dir().join(format!(
        "geeg-app-tester-{}-{}",
        std::process::id(),
        NEXT.fetch_add(1, Ordering::SeqCst)
    ));
    let _ = fs::remove_dir_all(&dir);
    fs::create_dir_all(&dir).unwrap();
    dir
}

/// A folder laid out as the tester's, with its package.
fn tester() -> PathBuf {
    let dir = temp_dir().join("tester");
    fs::create_dir_all(dir.join("geeg_tester")).unwrap();
    fs::write(dir.join("geeg_tester").join("__init__.py"), "").unwrap();
    dir
}

fn run(tester: &Path, name: &str, summary: &str, report: Option<&str>) {
    let folder = tester.join("runs").join(name);
    fs::create_dir_all(&folder).unwrap();
    fs::write(folder.join("summary.json"), summary).unwrap();
    if let Some(report) = report {
        fs::write(folder.join("report.md"), report).unwrap();
    }
}

fn summary(started_at: &str) -> String {
    json!({
        "format": "geeg-tester-summary", "version": 1, "run_id": started_at, "kind": "deterministic",
        "started_at": started_at, "spent_micros": 0, "cap_micros": 1_000_000, "refused": false,
        "metrics": { "task_success_rate": 0.95 }, "scenarios": [], "baseline": null, "proposals": []
    })
    .to_string()
}

#[test]
fn runs_are_read_newest_first_and_the_unreadable_ones_are_named() {
    let tester = tester();
    run(
        &tester,
        "older",
        &summary("2026-12-18T10:00:00Z"),
        Some("# Older"),
    );
    run(&tester, "newer", &summary("2026-12-18T11:00:00Z"), None);
    run(&tester, "foreign", "{\"format\":\"something else\"}", None);
    run(&tester, "broken", "{ not json", None);
    fs::create_dir_all(tester.join("runs").join("unfinished")).unwrap();
    let view = tester_runs(Some(&tester));
    assert_eq!(
        view.folder.as_deref(),
        Some(tester.display().to_string().as_str())
    );
    let ids: Vec<&str> = view
        .runs
        .iter()
        .map(|run| run.summary["run_id"].as_str().unwrap())
        .collect();
    assert_eq!(ids, ["2026-12-18T11:00:00Z", "2026-12-18T10:00:00Z"]);
    assert_eq!(view.runs[1].report.as_deref(), Some("# Older"));
    assert_eq!(view.runs[0].report, None);
    assert_eq!(view.unreadable.len(), 2, "{:?}", view.unreadable);
    assert!(view.unreadable.iter().any(|why| why.starts_with("broken")));
    assert!(view.unreadable.iter().any(|why| why.starts_with("foreign")));
    assert!(view.how_to_run.contains("GEEG_EVAL=1"));
}

#[test]
fn a_long_report_is_cut_and_says_so() {
    let tester = tester();
    run(
        &tester,
        "long",
        &summary("2026-12-18T12:00:00Z"),
        Some(&"line\n".repeat(80_000)),
    );
    let view = tester_runs(Some(&tester));
    assert!(view.runs[0].report_cut);
    assert_eq!(view.runs[0].report.as_ref().unwrap().len(), 256 * 1024);
}

#[test]
fn with_no_folder_there_is_nothing_but_how_to_start_a_run() {
    let view = tester_runs(None);
    assert!(view.folder.is_none() && view.runs.is_empty());
    assert!(!view.how_to_run.is_empty());
}

#[test]
fn the_folder_the_owner_chooses_must_be_the_testers_and_is_remembered() {
    let data = temp_dir();
    let not_tester = temp_dir();
    assert!(choose_tester_folder(&data, &not_tester).is_err());
    let tester = tester();
    assert!(is_tester_folder(&tester));
    choose_tester_folder(&data, &tester).unwrap();
    assert_eq!(tester_folder(&data), Some(tester));
}

#[test]
fn a_report_cut_through_a_character_keeps_what_came_before_it() {
    let tester = tester();
    // Three bytes a character: the cut at 256 KiB falls inside one.
    run(
        &tester,
        "euros",
        &summary("2026-12-18T13:00:00Z"),
        Some(&"€".repeat(100_000)),
    );
    let view = tester_runs(Some(&tester));
    let report = view.runs[0].report.as_ref().expect("the report is shown");
    assert!(view.runs[0].report_cut);
    assert_eq!(report.len(), 256 * 1024 - 1);
    assert!(report.chars().all(|c| c == '€'));
}
