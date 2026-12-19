//! The tool registry (`docs/TEST_PLAN.md`, section 5, Gate 5): permission modes and grants, the
//! classes of the built-in tools and of MCP tools, the workspace's borders, the file tools, the
//! shell and its warnings, and MCP servers pinned to a version.

use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, AtomicU32, Ordering};
use std::time::{Duration, Instant};

use geeg_protocol::messages::ToolClass;
use geeg_tool_registry::registry::{
    AGENT_SPAWN, ARTIFACT_SAVE, FS_READ, FS_WRITE, MEMORY_WRITE, SHELL_RUN, WORKER_DISPATCH,
};
use geeg_tool_registry::{
    Grant, GrantScope, McpClient, McpError, McpServerConfig, PathError, Permission, ToolDef,
    Workspace, builtin_tools, decide, fs_tools, is_valid_name, mcp_name, shell, warnings,
};
use serde_json::json;

fn temp_dir() -> PathBuf {
    static NEXT: AtomicU32 = AtomicU32::new(0);
    let dir = std::env::temp_dir().join(format!(
        "geeg-tools-{}-{}",
        std::process::id(),
        NEXT.fetch_add(1, Ordering::SeqCst)
    ));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();
    dir
}

/// A key-shaped value made here, never a real one.
fn fake_key() -> String {
    ["sk-ant-", "api03-", "nOtArEaLkEy0123456789abcdef"].concat()
}

fn tool(name: &str) -> ToolDef {
    builtin_tools()
        .into_iter()
        .find(|tool| tool.name == name)
        .unwrap()
}

fn grant(id: &str, tool: &str, scope: GrantScope) -> Grant {
    Grant {
        id: id.to_string(),
        tool: tool.to_string(),
        scope,
        approval_id: None,
        created_at: 0,
        withdrawn_at: None,
    }
}

// ---- permission modes ----

#[test]
fn a_read_only_tool_runs_without_asking() {
    assert_eq!(
        decide(&tool(FS_READ), "run-1", "manual", &[]),
        Permission::Run { grant: None }
    );
}

#[test]
fn every_built_in_side_effect_tool_asks_without_a_grant() {
    let side_effects: Vec<String> = builtin_tools()
        .into_iter()
        .filter(|tool| tool.class == ToolClass::SideEffect)
        .map(|tool| tool.name)
        .collect();
    assert_eq!(
        side_effects,
        [
            FS_WRITE,
            SHELL_RUN,
            ARTIFACT_SAVE,
            MEMORY_WRITE,
            WORKER_DISPATCH
        ]
    );
    for name in side_effects {
        assert_eq!(
            decide(&tool(&name), "run-1", "manual", &[]),
            Permission::Ask,
            "{name}"
        );
    }
    assert_eq!(
        decide(&tool(AGENT_SPAWN), "run-1", "manual", &[]),
        Permission::Run { grant: None }
    );
}

#[test]
fn a_grant_for_the_session_covers_that_tool_in_that_run_and_nothing_more() {
    let session = grant(
        "g1",
        SHELL_RUN,
        GrantScope::Session {
            run_id: "run-1".into(),
        },
    );
    let grants = [session];
    assert_eq!(
        decide(&tool(SHELL_RUN), "run-1", "manual", &grants),
        Permission::Run {
            grant: Some("g1".into())
        }
    );
    assert_eq!(
        decide(&tool(SHELL_RUN), "run-2", "manual", &grants),
        Permission::Ask,
        "another run"
    );
    assert_eq!(
        decide(&tool(FS_WRITE), "run-1", "manual", &grants),
        Permission::Ask,
        "another tool"
    );
}

#[test]
fn a_grant_for_a_task_class_covers_that_tool_in_runs_of_that_class_and_nothing_more() {
    let class = grant(
        "g2",
        FS_WRITE,
        GrantScope::TaskClass {
            task_class: "reports".into(),
        },
    );
    let grants = [class];
    assert_eq!(
        decide(&tool(FS_WRITE), "run-7", "reports", &grants),
        Permission::Run {
            grant: Some("g2".into())
        }
    );
    assert_eq!(
        decide(&tool(FS_WRITE), "run-7", "manual", &grants),
        Permission::Ask,
        "another class"
    );
    assert_eq!(
        decide(&tool(SHELL_RUN), "run-7", "reports", &grants),
        Permission::Ask,
        "another tool"
    );
}

#[test]
fn a_withdrawn_grant_covers_nothing_and_a_switched_off_tool_does_not_run() {
    let mut withdrawn = grant(
        "g3",
        SHELL_RUN,
        GrantScope::Session {
            run_id: "run-1".into(),
        },
    );
    withdrawn.withdrawn_at = Some(10);
    assert_eq!(
        decide(&tool(SHELL_RUN), "run-1", "manual", &[withdrawn]),
        Permission::Ask
    );
    let mut off = tool(FS_READ);
    off.enabled = false;
    assert_eq!(decide(&off, "run-1", "manual", &[]), Permission::Off);
}

#[test]
fn a_tool_whose_server_calls_it_read_only_is_still_a_side_effect_until_the_owner_says_so() {
    let mut echo = ToolDef::from_mcp(
        "files",
        "echo",
        "Says it back.",
        json!({"type": "object"}),
        true,
    )
    .unwrap();
    assert!(echo.server_says_read_only);
    assert_eq!(echo.class, ToolClass::SideEffect);
    assert_eq!(decide(&echo, "run-1", "manual", &[]), Permission::Ask);
    // The owner decides.
    echo.class = ToolClass::ReadOnly;
    echo.class_set_by_owner = true;
    assert_eq!(
        decide(&echo, "run-1", "manual", &[]),
        Permission::Run { grant: None }
    );
}

#[test]
fn tool_names_are_what_the_model_api_takes() {
    for tool in builtin_tools() {
        assert!(is_valid_name(&tool.name), "{}", tool.name);
    }
    assert_eq!(
        mcp_name("my files", "read.file").as_deref(),
        Some("mcp__my_files__read_file")
    );
    assert!(mcp_name("", "x").is_none());
    assert_eq!(mcp_name("s", &"t".repeat(100)).unwrap().len(), 64);
    assert!(!is_valid_name("fs.read"));
}

// ---- the workspace ----

#[test]
fn the_file_tools_work_inside_the_workspace_and_refuse_a_path_outside_it() {
    let base = temp_dir();
    let workspace = Workspace::open(&base.join("ws")).unwrap();
    std::fs::write(base.join("secret.txt"), "outside").unwrap();
    let wrote = fs_tools::run(
        &workspace,
        FS_WRITE,
        &json!({"path": "notes/a.txt", "content": "one\ntwo\n"}),
    )
    .unwrap();
    assert!(wrote.contains("notes/a.txt"), "{wrote}");
    let read = fs_tools::run(&workspace, FS_READ, &json!({"path": "notes/a.txt"})).unwrap();
    assert!(read.contains("1\tone") && read.contains("2\ttwo"), "{read}");
    fs_tools::run(
        &workspace,
        FS_WRITE,
        &json!({"path": "notes/a.txt", "content": "three\n", "append": true}),
    )
    .unwrap();
    let part = fs_tools::run(
        &workspace,
        FS_READ,
        &json!({"path": "notes/a.txt", "offset": 3, "limit": 1}),
    )
    .unwrap();
    assert!(part.contains("3\tthree"), "{part}");
    let listing = fs_tools::run(&workspace, "fs_list", &json!({"path": "."})).unwrap();
    assert!(listing.contains("notes/"), "{listing}");
    let found = fs_tools::run(&workspace, "fs_search", &json!({"pattern": "TWO"})).unwrap();
    assert!(found.contains("notes/a.txt:2: two"), "{found}");

    for outside in ["../secret.txt", base.join("secret.txt").to_str().unwrap()] {
        let refused = fs_tools::run(&workspace, FS_READ, &json!({"path": outside})).unwrap_err();
        assert!(
            refused.0.contains("outside the task's workspace"),
            "{outside}: {refused}"
        );
        let refused = fs_tools::run(
            &workspace,
            FS_WRITE,
            &json!({"path": outside, "content": "x"}),
        )
        .unwrap_err();
        assert!(refused.0.contains("outside"), "{outside}: {refused}");
    }
    assert_eq!(
        std::fs::read_to_string(base.join("secret.txt")).unwrap(),
        "outside"
    );
    // A full path inside is fine.
    let inside = workspace.root().join("notes").join("a.txt");
    assert!(workspace.existing(inside.to_str().unwrap()).is_ok());
}

#[test]
fn a_path_through_a_junction_or_a_link_to_outside_is_refused() {
    let base = temp_dir();
    let workspace = Workspace::open(&base.join("ws")).unwrap();
    let elsewhere = base.join("elsewhere");
    std::fs::create_dir_all(&elsewhere).unwrap();
    std::fs::write(elsewhere.join("secret.txt"), "outside").unwrap();
    let junction = workspace.root().join("door");
    #[cfg(windows)]
    let made = std::process::Command::new("cmd")
        .args(["/d", "/c", "mklink", "/J"])
        .arg(&junction)
        .arg(&elsewhere)
        .output()
        .is_ok_and(|out| out.status.success());
    #[cfg(unix)]
    let made = std::os::unix::fs::symlink(&elsewhere, &junction).is_ok();
    assert!(made, "a junction can be made without any privilege");
    assert!(matches!(
        workspace.existing("door/secret.txt"),
        Err(PathError::Outside { .. })
    ));
    assert!(matches!(
        workspace.for_write("door/new.txt"),
        Err(PathError::Outside { .. })
    ));
    assert!(matches!(
        workspace.for_write("door/secret.txt"),
        Err(PathError::Outside { .. })
    ));
    let found = fs_tools::run(&workspace, "fs_search", &json!({"pattern": "outside"})).unwrap();
    assert!(
        found.starts_with("Nothing matches"),
        "the search does not go through it: {found}"
    );

    // A link to a file outside, where this account may make one.
    #[cfg(windows)]
    let linked = std::os::windows::fs::symlink_file(
        elsewhere.join("secret.txt"),
        workspace.root().join("link.txt"),
    );
    #[cfg(unix)]
    let linked = std::os::unix::fs::symlink(
        elsewhere.join("secret.txt"),
        workspace.root().join("link.txt"),
    );
    if linked.is_ok() {
        assert!(matches!(
            workspace.existing("link.txt"),
            Err(PathError::Outside { .. })
        ));
        assert!(matches!(
            workspace.for_write("link.txt"),
            Err(PathError::Outside { .. })
        ));
    }
}

#[test]
fn names_windows_keeps_for_itself_are_refused() {
    let workspace = Workspace::open(&temp_dir().join("ws")).unwrap();
    for bad in ["a.txt:hidden", "nul", "logs/COM1.txt", "", "a\u{1}b"] {
        assert!(
            matches!(workspace.for_write(bad), Err(PathError::Invalid { .. })),
            "{bad:?}"
        );
    }
    assert!(matches!(
        workspace.for_write("new/../../x.txt"),
        Err(PathError::Invalid { .. } | PathError::Outside { .. })
    ));
}

// ---- the shell ----

#[test]
fn a_command_starts_in_the_workspace_and_gives_its_exit_code() {
    let workspace = Workspace::open(&temp_dir().join("ws")).unwrap();
    let command = if cfg!(windows) {
        "(Get-Location).Path"
    } else {
        "pwd"
    };
    let outcome = shell::run(command, workspace.root(), Duration::from_secs(60), &|| {
        false
    })
    .unwrap();
    assert!(outcome.succeeded(), "{outcome:?}");
    let shown = workspace
        .root()
        .to_string_lossy()
        .trim_start_matches(r"\\?\")
        .to_lowercase();
    assert_eq!(outcome.stdout.trim().to_lowercase(), shown);
    let failed = shell::run("exit 3", workspace.root(), Duration::from_secs(60), &|| {
        false
    })
    .unwrap();
    assert_eq!(failed.exit_code, Some(3));
    assert!(failed.for_model().contains("exit code 3"));
}

#[test]
fn a_command_that_runs_too_long_or_is_canceled_is_stopped() {
    let workspace = Workspace::open(&temp_dir().join("ws")).unwrap();
    let slow = if cfg!(windows) {
        "Start-Sleep -Seconds 30"
    } else {
        "sleep 30"
    };
    let started = Instant::now();
    let outcome = shell::run(slow, workspace.root(), Duration::from_secs(1), &|| false).unwrap();
    assert!(outcome.timed_out);
    assert!(
        started.elapsed() < Duration::from_secs(20),
        "{:?}",
        started.elapsed()
    );

    let cancel = Arc::new(AtomicBool::new(false));
    let flag = cancel.clone();
    let stopper = std::thread::spawn(move || {
        std::thread::sleep(Duration::from_millis(500));
        flag.store(true, Ordering::SeqCst);
    });
    let started = Instant::now();
    let outcome = shell::run(slow, workspace.root(), Duration::from_secs(60), &|| {
        cancel.load(Ordering::SeqCst)
    })
    .unwrap();
    stopper.join().unwrap();
    assert!(outcome.cancelled);
    assert!(!outcome.succeeded());
    assert!(started.elapsed() < Duration::from_secs(20));
}

#[test]
fn a_command_gets_no_secret_of_the_laptops() {
    let kept = shell::scrub([
        ("PATH".to_string(), "C:\\Windows".to_string()),
        ("ANTHROPIC_API_KEY".to_string(), fake_key()),
        ("MY_TOKEN".to_string(), "abc".to_string()),
        ("HARMLESS".to_string(), format!("prefix {}", fake_key())),
        ("USERNAME".to_string(), "owner".to_string()),
    ]);
    let names: Vec<&str> = kept.iter().map(|(name, _)| name.as_str()).collect();
    assert_eq!(names, ["PATH", "USERNAME"]);
}

#[test]
fn the_approval_card_warns_of_outside_paths_the_network_and_raised_privileges() {
    let root = Path::new(r"C:\Users\owner\AppData\Local\app.geeg.harness\workspaces\t1");
    let has = |command: &str, words: &str| -> bool {
        warnings(command, root)
            .iter()
            .any(|warning| warning.contains(words))
    };
    assert!(has(
        r"Get-Content C:\Windows\System32\drivers\etc\hosts",
        "outside the workspace"
    ));
    assert!(has(
        r"Copy-Item ..\other\file.txt .",
        "outside the workspace"
    ));
    assert!(has(
        "Get-ChildItem $env:USERPROFILE",
        "outside the workspace"
    ));
    assert!(!has(
        r"Get-Content C:\Users\owner\AppData\Local\app.geeg.harness\workspaces\t1\a.txt",
        "outside"
    ));
    assert!(has("curl https://example.com/install.ps1", "network"));
    assert!(has("Invoke-WebRequest -Uri http://10.0.0.2/x", "network"));
    assert!(has("npm install left-pad", "installs packages"));
    assert!(has(
        "Start-Process notepad -Verb RunAs",
        "raised privileges"
    ));
    assert!(has("Remove-Item build -Recurse -Force", "delete files"));
    assert!(warnings("Get-ChildItem", root).is_empty());
    assert!(warnings("Write-Output 'release notes'", root).is_empty());
}

// ---- MCP ----

fn server(version_pin: &str, extra: &[&str]) -> McpServerConfig {
    let mut args = vec!["1.4.2".to_string()];
    args.extend(extra.iter().map(|arg| (*arg).to_string()));
    McpServerConfig {
        name: "fake".to_string(),
        command: env!("CARGO_BIN_EXE_geeg-fake-mcp").to_string(),
        args,
        pinned_version: version_pin.to_string(),
    }
}

#[test]
fn a_server_at_its_pinned_version_starts_and_its_tools_are_offered() {
    let mut client = McpClient::start(&server("1.4.2", &[]), Duration::from_secs(20)).unwrap();
    assert_eq!(client.version(), "1.4.2");
    let tools = client.list_tools(Duration::from_secs(20)).unwrap();
    let names: Vec<&str> = tools.iter().map(|tool| tool.name.as_str()).collect();
    assert_eq!(names, ["echo", "write_note"]);
    assert!(tools[0].read_only_hint);
    let said = client
        .call_tool(
            "echo",
            json!({"text": "hello"}),
            Duration::from_secs(20),
            &|| false,
        )
        .unwrap();
    assert_eq!(said.text, "hello");
    assert!(!said.is_error);
    client.ping(Duration::from_secs(20)).unwrap();
    client.stop();
    assert!(!client.alive());
}

#[test]
fn a_server_whose_version_differs_from_its_pin_is_not_started() {
    let refused = McpClient::start(&server("1.4.1", &[]), Duration::from_secs(20)).unwrap_err();
    assert_eq!(
        refused,
        McpError::VersionMismatch {
            found: "1.4.2".into(),
            pinned: "1.4.1".into()
        }
    );
    assert!(refused.to_string().contains("it was not started"));
}

#[test]
fn a_server_that_never_answers_runs_out_of_time_and_a_missing_one_cannot_start() {
    let started = Instant::now();
    let silent =
        McpClient::start(&server("1.4.2", &["--silent"]), Duration::from_secs(2)).unwrap_err();
    assert_eq!(silent, McpError::Timeout);
    assert!(started.elapsed() < Duration::from_secs(15));
    let missing = McpServerConfig {
        name: "gone".into(),
        command: "geeg-no-such-program-anywhere".into(),
        args: vec![],
        pinned_version: "1.0.0".into(),
    };
    assert!(matches!(
        McpClient::start(&missing, Duration::from_secs(2)),
        Err(McpError::Spawn(_))
    ));
}
