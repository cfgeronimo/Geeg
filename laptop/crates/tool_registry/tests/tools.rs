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

#[cfg(windows)]
#[test]
fn a_network_or_device_path_is_refused_by_its_text_before_anything_is_opened() {
    let workspace = Workspace::open(&temp_dir().join("ws")).unwrap();
    // Opening one of these would make Windows reach a host or open a device. Each refusal below
    // comes from the path's text alone, and the host's name can never resolve (RFC 6761).
    let refused = |path: &str, words: &str| {
        for result in [workspace.existing(path), workspace.for_write(path)] {
            assert!(
                matches!(&result, Err(PathError::Invalid { reason, .. }) if reason.contains(words)),
                "{path}: {result:?}"
            );
        }
        for (tool, input) in [
            (FS_READ, json!({"path": path})),
            ("fs_list", json!({"path": path})),
            ("fs_search", json!({"pattern": "x", "path": path})),
            (FS_WRITE, json!({"path": path, "content": "x"})),
        ] {
            let said = fs_tools::run(&workspace, tool, &input).unwrap_err();
            assert!(said.0.contains(words), "{tool} {path}: {said}");
        }
    };
    for network in [
        r"\\geeg-test-host.invalid\share\x.txt",
        "//geeg-test-host.invalid/share/x.txt",
        r"\\?\UNC\geeg-test-host.invalid\share\x.txt",
    ] {
        refused(network, "network path");
    }
    for device in [
        r"\\.\pipe\geeg-test-pipe",
        "//./pipe/geeg-test-pipe",
        r"\\?\GLOBALROOT\Device\Null",
        r"\\?\Volume{00000000-0000-0000-0000-000000000000}\x.txt",
    ] {
        refused(device, "device");
    }
}

#[cfg(windows)]
#[test]
fn a_full_path_is_judged_by_its_text_and_must_name_the_workspace() {
    let base = temp_dir();
    let workspace = Workspace::open(&base.join("ws")).unwrap();
    std::fs::write(workspace.root().join("a.txt"), "inside").unwrap();
    let plain = workspace
        .root()
        .to_str()
        .unwrap()
        .trim_start_matches(r"\\?\")
        .to_string();
    // The workspace's own path is fine: with or without Windows' \\?\, in any case, with either
    // slash.
    for inside in [
        format!(r"{plain}\a.txt"),
        format!(r"\\?\{plain}\a.txt"),
        format!(r"{}\A.TXT", plain.to_uppercase()),
        format!("{}/a.txt", plain.replace('\\', "/")),
    ] {
        assert!(workspace.existing(&inside).is_ok(), "{inside}");
    }

    // A junction outside the workspace that leads into it. A full path through it does not
    // name the workspace, so it is refused: where it leads is never looked up.
    let door = base.join("door-in");
    let made = std::process::Command::new("cmd")
        .args(["/d", "/c", "mklink", "/J"])
        .arg(&door)
        .arg(base.join("ws"))
        .output()
        .is_ok_and(|out| out.status.success());
    assert!(made, "a junction can be made without any privilege");
    let through = door.join("a.txt");
    assert_eq!(std::fs::read_to_string(&through).unwrap(), "inside");
    let through = through.to_str().unwrap();
    assert!(matches!(
        workspace.existing(through),
        Err(PathError::Outside { .. })
    ));
    assert!(matches!(
        workspace.for_write(through),
        Err(PathError::Outside { .. })
    ));
    assert!(matches!(
        workspace.existing(r"C:\Windows\win.ini"),
        Err(PathError::Outside { .. })
    ));
    // A drive letter with no backslash after it means a folder that depends on the app's state.
    assert!(matches!(
        workspace.existing("C:a.txt"),
        Err(PathError::Invalid { .. })
    ));
}

#[test]
fn a_large_file_is_read_in_part_and_says_so() {
    let workspace = Workspace::open(&temp_dir().join("ws")).unwrap();
    let most = usize::try_from(fs_tools::READ_MAX_BYTES).unwrap();
    let tail = |text: &str| -> String {
        text.chars()
            .rev()
            .take(300)
            .collect::<Vec<_>>()
            .into_iter()
            .rev()
            .collect()
    };
    // One line longer than one call reads.
    std::fs::write(
        workspace.root().join("long.txt"),
        "x".repeat(most + 40 * 1024),
    )
    .unwrap();
    let read = fs_tools::run(&workspace, FS_READ, &json!({"path": "long.txt"})).unwrap();
    assert!(read.len() < most + 1024, "{} bytes", read.len());
    assert!(read.contains("cut"), "{}", tail(&read));

    // Many lines: the first call stops near the limit and says where to go on, and the lines
    // past the limit can still be read.
    let lines: String = (1..=4_000)
        .map(|n| format!("line {n:04} {}\n", "y".repeat(90)))
        .collect();
    std::fs::write(workspace.root().join("many.txt"), &lines).unwrap();
    let start = fs_tools::run(
        &workspace,
        FS_READ,
        &json!({"path": "many.txt", "limit": 5_000}),
    )
    .unwrap();
    assert!(start.len() < most + 1024, "{} bytes", start.len());
    assert!(start.contains("     1\tline 0001"), "{}", tail(&start));
    assert!(start.contains("give offset"), "{}", tail(&start));
    let later = fs_tools::run(
        &workspace,
        FS_READ,
        &json!({"path": "many.txt", "offset": 3_999}),
    )
    .unwrap();
    assert!(
        later.contains("  3999\tline 3999") && later.contains("  4000\tline 4000"),
        "{later}"
    );
    let past = fs_tools::run(
        &workspace,
        FS_READ,
        &json!({"path": "many.txt", "offset": 4_001}),
    )
    .unwrap();
    assert_eq!(past, "many.txt has 4000 lines; none from line 4001.");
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

/// The process id a command wrote to a file, once it is there in full.
#[cfg(windows)]
fn pid_in(path: &Path) -> Option<u32> {
    std::fs::read_to_string(path).ok()?.trim().parse().ok()
}

/// Whether a process still runs. PowerShell is asked, so the answer does not depend on the
/// language Windows speaks.
#[cfg(windows)]
fn still_runs(pid: u32) -> bool {
    let out = std::process::Command::new("powershell.exe")
        .args(["-NoLogo", "-NoProfile", "-NonInteractive", "-Command"])
        .arg(format!(
            "if (Get-Process -Id {pid} -ErrorAction SilentlyContinue) {{ 'yes' }} else {{ 'no' }}"
        ))
        .output()
        .unwrap();
    String::from_utf8_lossy(&out.stdout).trim() == "yes"
}

/// A command that leaves a process behind. The process holds the command's output streams for
/// 30 seconds, and it is no longer in the command's process tree, where taskkill /T looks:
/// `start /b` makes it, and cmd ends at once. It writes its process id to `left.pid`.
#[cfg(windows)]
const LEAVES_AN_ORPHAN: &str = "cmd /c start /b powershell -NoProfile -Command 'Set-Content -Path left.pid -Value $PID; Start-Sleep 30'; Start-Sleep 30";

#[cfg(windows)]
#[test]
fn a_process_a_command_leaves_behind_does_not_hold_it_up_and_ends_with_it() {
    let workspace = Workspace::open(&temp_dir().join("ws")).unwrap();
    // The process inherits the command's output streams and sleeps for 30 seconds.
    let command = "$left = Start-Process -NoNewWindow -PassThru powershell -ArgumentList '-NoProfile','-Command','Start-Sleep 30'; Set-Content -Path left.pid -Value $left.Id; 'done'";
    let started = Instant::now();
    let outcome = shell::run(command, workspace.root(), Duration::from_secs(60), &|| {
        false
    })
    .unwrap();
    assert!(
        started.elapsed() < Duration::from_secs(15),
        "{:?}",
        started.elapsed()
    );
    assert!(outcome.succeeded(), "{outcome:?}");
    assert_eq!(outcome.stdout.trim(), "done");
    let pid = pid_in(&workspace.root().join("left.pid")).expect("the command wrote the id");
    assert!(!still_runs(pid), "the process ended with the command");
}

#[cfg(windows)]
#[test]
fn a_canceled_command_ends_a_process_that_left_its_tree() {
    let workspace = Workspace::open(&temp_dir().join("ws")).unwrap();
    let written = workspace.root().join("left.pid");
    let started = Instant::now();
    // Canceled once the process is there.
    let outcome = shell::run(
        LEAVES_AN_ORPHAN,
        workspace.root(),
        Duration::from_secs(60),
        &|| pid_in(&written).is_some(),
    )
    .unwrap();
    assert!(outcome.cancelled, "{outcome:?}");
    assert!(
        started.elapsed() < Duration::from_secs(20),
        "{:?}",
        started.elapsed()
    );
    assert!(!still_runs(pid_in(&written).unwrap()));
}

#[cfg(windows)]
#[test]
fn a_timed_out_command_ends_a_process_that_left_its_tree() {
    let workspace = Workspace::open(&temp_dir().join("ws")).unwrap();
    let written = workspace.root().join("left.pid");
    let started = Instant::now();
    let outcome = shell::run(
        LEAVES_AN_ORPHAN,
        workspace.root(),
        Duration::from_secs(8),
        &|| false,
    )
    .unwrap();
    assert!(outcome.timed_out, "{outcome:?}");
    assert!(
        started.elapsed() < Duration::from_secs(20),
        "{:?}",
        started.elapsed()
    );
    // PowerShell starts within 8 seconds unless the laptop is very busy.
    if let Some(pid) = pid_in(&written) {
        assert!(!still_runs(pid));
    }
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

#[test]
fn a_server_gets_no_secret_of_the_laptops() {
    // A server inherits this process's environment, so the fake keys must be in it. Setting a
    // variable here would need `unsafe`, so the test runs itself again, as a child process that
    // starts with them.
    const MARK: &str = "GEEG_TEST_MCP_API_KEY";
    if std::env::var_os(MARK).is_none() {
        let inner = std::process::Command::new(std::env::current_exe().unwrap())
            .args(["a_server_gets_no_secret_of_the_laptops", "--exact"])
            .env(MARK, fake_key())
            .env("ANTHROPIC_API_KEY", fake_key())
            .output()
            .unwrap();
        let said = String::from_utf8_lossy(&inner.stdout);
        assert!(
            inner.status.success() && said.contains("1 passed"),
            "{said}"
        );
        return;
    }
    let mut client = McpClient::start(&server("1.4.2", &[]), Duration::from_secs(20)).unwrap();
    // The names of the server's variables, never their values.
    let names = client
        .call_tool("env_names", json!({}), Duration::from_secs(20), &|| false)
        .unwrap()
        .text;
    client.stop();
    let names: Vec<&str> = names.lines().collect();
    for secret in [MARK, "ANTHROPIC_API_KEY"] {
        assert!(
            !names.iter().any(|name| name.eq_ignore_ascii_case(secret)),
            "{secret} reached the server: {names:?}"
        );
    }
    // The rest of the environment is still there.
    assert!(
        names.iter().any(|name| name.eq_ignore_ascii_case("PATH")),
        "{names:?}"
    );
}
