//! Geeg Harness: the Tauri shell around the Rust core.
//!
//! The web view is the least trusted part. It gets three plugins and nothing else: dialog,
//! notification and global shortcut (`capabilities/main.json`, ADR 0003).

/// Builds the application and runs it until its last window closes.
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_notification::init())
        .plugin(tauri_plugin_global_shortcut::Builder::new().build())
        .run(tauri::generate_context!())
        .expect("Geeg Harness could not start");
}
