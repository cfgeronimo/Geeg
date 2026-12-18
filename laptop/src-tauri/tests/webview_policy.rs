//! What the web view is allowed (`docs/TEST_PLAN.md`, sections 5 and 6): the capability file
//! grants dialog, notification and global shortcut, and nothing else. No SQL, file, shell or
//! HTTP access, and no content from anywhere but the app itself.

use std::fs;
use std::path::PathBuf;

use serde_json::Value;

fn here(relative: &str) -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join(relative)
}

fn json(relative: &str) -> Value {
    serde_json::from_str(&fs::read_to_string(here(relative)).unwrap()).unwrap()
}

fn capability_files() -> Vec<PathBuf> {
    let mut files: Vec<PathBuf> = fs::read_dir(here("capabilities"))
        .unwrap()
        .map(|e| e.unwrap().path())
        .collect();
    files.sort();
    files
}

/// Every permission a capability file grants, as its name.
fn permissions(file: &PathBuf) -> Vec<String> {
    let capability: Value = serde_json::from_str(&fs::read_to_string(file).unwrap()).unwrap();
    capability["permissions"]
        .as_array()
        .expect("a capability lists permissions")
        .iter()
        .map(|p| {
            p.as_str()
                .map(str::to_string)
                .or_else(|| p["identifier"].as_str().map(str::to_string))
                .expect("a permission has a name")
        })
        .collect()
}

const ALLOWED: [&str; 3] = ["dialog:", "notification:", "global-shortcut:"];

#[test]
fn there_is_one_capability_file_and_it_is_for_the_main_window() {
    let files = capability_files();
    assert_eq!(files.len(), 1, "{files:?}");
    let capability: Value = serde_json::from_str(&fs::read_to_string(&files[0]).unwrap()).unwrap();
    assert_eq!(capability["windows"], serde_json::json!(["main"]));
    assert!(
        capability.get("remote").is_none(),
        "no remote address may use the app's permissions"
    );
    assert!(capability.get("webviews").is_none());
}

#[test]
fn the_capability_file_grants_dialog_notification_and_global_shortcut_and_nothing_else() {
    for file in capability_files() {
        let granted = permissions(&file);
        assert!(!granted.is_empty());
        for permission in &granted {
            assert!(
                ALLOWED.iter().any(|prefix| permission.starts_with(prefix)),
                "{permission} is granted in {}",
                file.display()
            );
        }
        for plugin in ALLOWED {
            assert!(
                granted
                    .iter()
                    .any(|permission| permission.starts_with(plugin)),
                "nothing of {plugin} is granted"
            );
        }
    }
}

#[test]
fn the_web_view_has_no_sql_file_shell_or_http_access() {
    for file in capability_files() {
        for permission in permissions(&file) {
            for forbidden in [
                "sql", "fs", "shell", "http", "process", "os", "opener", "core:",
            ] {
                assert!(
                    !permission.starts_with(forbidden),
                    "{permission} is granted"
                );
            }
        }
    }
    // The plugins are not even built into the program.
    let manifest = fs::read_to_string(here("Cargo.toml")).unwrap();
    for plugin in [
        "tauri-plugin-sql",
        "tauri-plugin-fs",
        "tauri-plugin-shell",
        "tauri-plugin-http",
        "tauri-plugin-process",
        "tauri-plugin-opener",
    ] {
        assert!(!manifest.contains(plugin), "{plugin} is a dependency");
    }
}

#[test]
fn the_content_policy_allows_no_remote_script_and_no_network_of_its_own() {
    let config = json("tauri.conf.json");
    let csp = config["app"]["security"]["csp"]
        .as_str()
        .expect("a content policy is set");
    let directive = |name: &str| -> Vec<&str> {
        csp.split(';')
            .map(str::trim)
            .find(|d| d.split_whitespace().next() == Some(name))
            .map(|d| d.split_whitespace().skip(1).collect())
            .unwrap_or_default()
    };
    assert_eq!(directive("default-src"), ["'self'"]);
    assert_eq!(directive("script-src"), ["'self'"]);
    assert_eq!(
        directive("connect-src"),
        ["ipc:", "http://ipc.localhost"],
        "only the app's own channel to the core"
    );
    assert_eq!(directive("object-src"), ["'none'"]);
    assert_eq!(directive("frame-src"), ["'none'"]);
    for forbidden in [
        "'unsafe-eval'",
        "'unsafe-inline'",
        "https:",
        "http://*",
        "ws:",
        "wss:",
        "*",
    ] {
        assert!(
            !csp.split_whitespace()
                .any(|word| word.trim_end_matches(';') == forbidden),
            "{forbidden} is in the content policy"
        );
    }
}

#[test]
fn the_page_cannot_reach_the_core_through_a_global_object() {
    let config = json("tauri.conf.json");
    assert_ne!(config["app"]["withGlobalTauri"], Value::Bool(true));
}

#[test]
fn the_app_has_its_own_name_and_identifier() {
    let config = json("tauri.conf.json");
    assert_eq!(config["identifier"], "app.geeg.harness");
    assert_eq!(config["productName"], "Geeg Harness");
}
