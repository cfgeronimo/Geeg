//! The tester's dashboard (`docs/HARNESS_PLAN.md`, section 2; ADR 0017): the runs in the tester's
//! folder, read from each run's `summary.json` and `report.md`. The app only reads them. A run is
//! started with `geeg-eval`, which only the owner starts, with `GEEG_EVAL=1` (ADR 0012).

use std::fs;
use std::io::Read;
use std::path::{Path, PathBuf};

use serde::Serialize;
use serde_json::Value;

/// The format a run's summary declares.
const SUMMARY_FORMAT: &str = "geeg-tester-summary";
/// A summary larger than this is not read.
const SUMMARY_MAX: u64 = 2 * 1024 * 1024;
/// The part of a run's report the screen shows.
const REPORT_MAX: u64 = 256 * 1024;
/// The file in the data folder that remembers the folder the owner chose.
const CHOSEN: &str = "tester-folder.txt";
/// The most runs the dashboard reads: the newest ones.
const RUNS_SHOWN: usize = 200;

/// One run, as the dashboard shows it.
#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct TesterRunView {
    /// The run's own folder.
    pub folder: String,
    /// `summary.json`, as the tester wrote it.
    pub summary: Value,
    /// The start of `report.md`, when there is one.
    pub report: Option<String>,
    /// Whether the report was longer than what is shown.
    pub report_cut: bool,
}

/// The dashboard: where the tester is, and its runs, newest first.
#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct TesterView {
    /// The tester's folder (`tester/` of the repository), when one is known.
    pub folder: Option<String>,
    pub runs: Vec<TesterRunView>,
    /// Runs whose summary could not be read, with why.
    pub unreadable: Vec<String>,
    /// How to start a run, for the screen to show.
    pub how_to_run: String,
}

/// Whether a folder is the tester's: it holds the package `geeg_tester`.
pub fn is_tester_folder(folder: &Path) -> bool {
    folder.join("geeg_tester").join("__init__.py").is_file()
}

/// The tester's folder: the one the owner chose, else `GEEG_TESTER_DIR`, else, in a debug build
/// only, the `tester` folder of the repository the app was built in, found from where the program
/// is. A release build does not look in the folders above it, where anyone could put a folder.
pub fn tester_folder(data_dir: &Path) -> Option<PathBuf> {
    if let Ok(text) = fs::read_to_string(data_dir.join(CHOSEN)) {
        let chosen = PathBuf::from(text.trim());
        if is_tester_folder(&chosen) {
            return Some(chosen);
        }
    }
    if let Some(named) = std::env::var_os("GEEG_TESTER_DIR").map(PathBuf::from)
        && is_tester_folder(&named)
    {
        return Some(named);
    }
    if !cfg!(debug_assertions) {
        return None;
    }
    let program = std::env::current_exe().ok()?;
    program
        .ancestors()
        .skip(1)
        .take(6)
        .map(|folder| folder.join("tester"))
        .find(|folder| is_tester_folder(folder))
}

/// Remembers the folder the owner chose. It must be the tester's.
pub fn choose_tester_folder(data_dir: &Path, folder: &Path) -> Result<(), String> {
    if !is_tester_folder(folder) {
        return Err("That folder is not the tester's: it has no geeg_tester package. Choose the folder named tester in the repository.".to_string());
    }
    fs::create_dir_all(data_dir)
        .map_err(|error| format!("The choice could not be kept: {}.", error.kind()))?;
    fs::write(data_dir.join(CHOSEN), folder.display().to_string())
        .map_err(|error| format!("The choice could not be kept: {}.", error.kind()))
}

/// The start of a text file, at most `max` bytes, cut at a whole character.
fn read_capped(path: &Path, max: u64) -> Option<(String, bool)> {
    let file = fs::File::open(path).ok()?;
    let total = file.metadata().ok()?.len();
    let mut bytes = Vec::new();
    file.take(max).read_to_end(&mut bytes).ok()?;
    let text = match std::str::from_utf8(&bytes) {
        Ok(text) => text.to_string(),
        // A cut through a character keeps what came before it; anything else is not text.
        Err(error) if error.error_len().is_none() => {
            String::from_utf8_lossy(&bytes[..error.valid_up_to()]).into_owned()
        }
        Err(_) => return None,
    };
    Some((text, total > max))
}

/// Every run in `<tester>/runs`, newest first.
pub fn tester_runs(folder: Option<&Path>) -> TesterView {
    let how_to_run = "Runs are started from a terminal in the repository: set GEEG_EVAL=1, then run target\\debug\\geeg-eval.exe run --kind deterministic. A deterministic run needs no key and costs nothing; graded and optimize runs use the Anthropic key and stop at 1.00 USD.".to_string();
    let Some(folder) = folder else {
        return TesterView {
            folder: None,
            runs: Vec::new(),
            unreadable: Vec::new(),
            how_to_run,
        };
    };
    let mut runs = Vec::new();
    let mut unreadable = Vec::new();
    if let Ok(entries) = fs::read_dir(folder.join("runs")) {
        // The newest folders only: a tester folder may hold many runs.
        let mut entries: Vec<fs::DirEntry> = entries.filter_map(Result::ok).collect();
        entries.sort_by_key(|entry| {
            std::cmp::Reverse(entry.metadata().and_then(|meta| meta.modified()).ok())
        });
        entries.truncate(RUNS_SHOWN);
        for entry in entries {
            let run = entry.path();
            let summary_path = run.join("summary.json");
            if !summary_path.is_file() {
                continue;
            }
            let name = entry.file_name().to_string_lossy().into_owned();
            let parsed = fs::metadata(&summary_path)
                .ok()
                .filter(|meta| meta.len() <= SUMMARY_MAX)
                .and_then(|_| fs::read_to_string(&summary_path).ok())
                .and_then(|text| serde_json::from_str::<Value>(&text).ok());
            match parsed {
                Some(summary) if summary["format"] == SUMMARY_FORMAT => {
                    let report = read_capped(&run.join("report.md"), REPORT_MAX);
                    runs.push(TesterRunView {
                        folder: run.display().to_string(),
                        summary,
                        report_cut: report.as_ref().is_some_and(|(_, cut)| *cut),
                        report: report.map(|(text, _)| text),
                    });
                }
                Some(_) => {
                    unreadable.push(format!("{name}: its summary.json is of another format"))
                }
                None => unreadable.push(format!("{name}: its summary.json cannot be read")),
            }
        }
    }
    // Newest first: by the start time the run wrote, then by folder name.
    runs.sort_by(|a, b| {
        let at = |run: &TesterRunView| run.summary["started_at"].as_str().unwrap_or("").to_string();
        at(b).cmp(&at(a)).then_with(|| b.folder.cmp(&a.folder))
    });
    unreadable.sort();
    TesterView {
        folder: Some(folder.display().to_string()),
        runs,
        unreadable,
        how_to_run,
    }
}
