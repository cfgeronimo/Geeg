//! `ghqw`: starts `ghq run` with no console window, for the laptop's rule of no visible console
//! windows. Arguments are passed on (`ghqw --demo`). If `ghq-args.txt` sits next to it, each
//! non-empty line of that file is one more argument, put first (an install keeps its folders
//! there, so a double-click starts it the same way every time). It stays running as long as GHQ
//! does.
#![cfg_attr(windows, windows_subsystem = "windows")]

fn main() {
    let me = std::env::current_exe().expect("own path");
    let ghq = me.with_file_name(if cfg!(windows) { "ghq.exe" } else { "ghq" });
    let mut command = std::process::Command::new(ghq);
    command.arg("run");
    if let Ok(text) = std::fs::read_to_string(me.with_file_name("ghq-args.txt")) {
        command.args(
            text.lines()
                .map(str::trim)
                .filter(|l| !l.is_empty() && !l.starts_with('#')),
        );
    }
    command.args(std::env::args().skip(1));
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        command.creation_flags(CREATE_NO_WINDOW);
    }
    let code = command.status().map(|s| s.code().unwrap_or(1)).unwrap_or(1);
    std::process::exit(code);
}
