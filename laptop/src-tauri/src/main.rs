// No console window, in debug builds too: this laptop's house rule is hidden windows only.
#![windows_subsystem = "windows"]

fn main() {
    geeg_harness::run();
}
