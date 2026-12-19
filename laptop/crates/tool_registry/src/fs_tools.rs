//! The built-in file tools: read, list and search the workspace, and write in it. Each takes the
//! model's input as JSON and gives text for the model, or a tool error it is shown.

use std::fmt;
use std::fs::{self, File, OpenOptions};
use std::io::{BufRead, BufReader, Read, Write};
use std::path::Path;

use regex::RegexBuilder;
use serde_json::Value;

use crate::registry::{FS_LIST, FS_READ, FS_SEARCH, FS_WRITE};
use crate::workspace::{PathError, Workspace};

/// The most bytes of a file read in one call.
pub const READ_MAX_BYTES: u64 = 256 * 1024;
/// The most bytes written in one call.
pub const WRITE_MAX_BYTES: usize = 4 * 1024 * 1024;
/// The most lines a search gives back.
const SEARCH_MAX_MATCHES: usize = 200;
/// The most files a search looks at, and the largest it reads.
const SEARCH_MAX_FILES: usize = 5_000;
const SEARCH_MAX_FILE_BYTES: u64 = 1024 * 1024;
/// The most entries a listing gives back.
const LIST_MAX: usize = 1_000;

/// A tool call that could not be done. The model is shown the message.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ToolError(pub String);

impl fmt::Display for ToolError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.0)
    }
}

impl std::error::Error for ToolError {}

impl From<PathError> for ToolError {
    fn from(error: PathError) -> ToolError {
        ToolError(error.to_string())
    }
}

fn text<'a>(input: &'a Value, name: &str) -> Result<&'a str, ToolError> {
    input
        .get(name)
        .and_then(Value::as_str)
        .ok_or_else(|| ToolError(format!("The input needs {name}, as text.")))
}

fn number(input: &Value, name: &str) -> Option<u64> {
    input.get(name).and_then(Value::as_u64)
}

/// Runs a file tool by its name.
pub fn run(workspace: &Workspace, name: &str, input: &Value) -> Result<String, ToolError> {
    match name {
        FS_READ => read(
            workspace,
            text(input, "path")?,
            number(input, "offset"),
            number(input, "limit"),
        ),
        FS_LIST => list(
            workspace,
            input.get("path").and_then(Value::as_str).unwrap_or("."),
        ),
        FS_SEARCH => search(
            workspace,
            text(input, "pattern")?,
            input.get("path").and_then(Value::as_str).unwrap_or("."),
            input.get("regex").and_then(Value::as_bool).unwrap_or(false),
        ),
        FS_WRITE => write(
            workspace,
            text(input, "path")?,
            text(input, "content")?,
            input
                .get("append")
                .and_then(Value::as_bool)
                .unwrap_or(false),
        ),
        other => Err(ToolError(format!("{other} is not a file tool."))),
    }
}

/// Lines `offset..offset + limit` of a text file, numbered. The lines before `offset` are read
/// past without being kept, and at most [`READ_MAX_BYTES`] of the file are kept from there, so
/// a file of any size can be read in parts.
pub fn read(
    workspace: &Workspace,
    path: &str,
    offset: Option<u64>,
    limit: Option<u64>,
) -> Result<String, ToolError> {
    let real = workspace.existing(path)?;
    if real.is_dir() {
        return Err(ToolError(format!(
            "{path} is a folder. List it with fs_list."
        )));
    }
    let unread =
        |error: std::io::Error| ToolError(format!("{path} could not be read: {}", error.kind()));
    let size = fs::metadata(&real).map_or(0, |meta| meta.len());
    let mut file = BufReader::new(File::open(&real).map_err(unread)?);
    let first = usize::try_from(offset.unwrap_or(1).max(1)).unwrap_or(usize::MAX);
    let count = usize::try_from(limit.unwrap_or(2_000).clamp(1, 5_000)).unwrap_or(2_000);
    let mut skipped = 0usize;
    while skipped < first - 1 && file.skip_until(b'\n').map_err(unread)? > 0 {
        skipped += 1;
    }
    // One byte more than is kept says whether the file goes on.
    let mut bytes = Vec::new();
    file.take(READ_MAX_BYTES + 1)
        .read_to_end(&mut bytes)
        .map_err(unread)?;
    let cut = bytes.len() as u64 > READ_MAX_BYTES;
    bytes.truncate(usize::try_from(READ_MAX_BYTES).unwrap_or(usize::MAX));
    // A character cut in two at the end of what is kept is left out.
    let valid = match std::str::from_utf8(&bytes) {
        Ok(_) => bytes.len(),
        Err(error) if cut && error.error_len().is_none() => error.valid_up_to(),
        Err(_) => return Err(ToolError(format!("{path} is not text."))),
    };
    bytes.truncate(valid);
    let Ok(mut content) = String::from_utf8(bytes) else {
        return Err(ToolError(format!("{path} is not text.")));
    };
    // A line cut at the end is left for the next call, unless it is the only one.
    let mut line_cut = false;
    if cut {
        match content.rfind('\n') {
            Some(end) => content.truncate(end + 1),
            None => line_cut = true,
        }
    }
    let mut out = String::new();
    let mut last = 0usize;
    for (number, line) in (first..).zip(content.lines()).take(count) {
        if out.len() as u64 > READ_MAX_BYTES {
            break;
        }
        out.push_str(&format!("{number:>6}\t{line}\n"));
        last = number;
    }
    if last == 0 {
        return Ok(format!(
            "{path} has {skipped} lines; none from line {first}."
        ));
    }
    let next = last.saturating_add(1);
    if line_cut {
        out.push_str(&format!(
            "[line {first} is longer than the {} KiB read in one call and was cut; give offset {next} to read on]\n",
            READ_MAX_BYTES / 1024
        ));
    } else if cut {
        out.push_str(&format!(
            "[lines {first} to {last}; the file goes on, {size} bytes in all; give offset {next} to read on]\n"
        ));
    } else {
        let total = skipped + content.lines().count();
        if last < total {
            out.push_str(&format!(
                "[lines {first} to {last} of {total}, {size} bytes; give offset {next} to read on]\n"
            ));
        }
    }
    Ok(out)
}

/// The entries of a folder, folders first.
pub fn list(workspace: &Workspace, path: &str) -> Result<String, ToolError> {
    let real = workspace.existing(path)?;
    if !real.is_dir() {
        return Err(ToolError(format!(
            "{path} is a file. Read it with fs_read."
        )));
    }
    let mut entries: Vec<(bool, String, u64)> = fs::read_dir(&real)
        .map_err(|error| ToolError(format!("{path} could not be listed: {}", error.kind())))?
        .filter_map(Result::ok)
        .map(|entry| {
            let meta = entry.metadata().ok();
            let is_dir = meta.as_ref().is_some_and(fs::Metadata::is_dir);
            let size = meta.map_or(0, |meta| meta.len());
            (
                is_dir,
                entry.file_name().to_string_lossy().into_owned(),
                size,
            )
        })
        .collect();
    entries.sort_by(|a, b| {
        b.0.cmp(&a.0)
            .then_with(|| a.1.to_lowercase().cmp(&b.1.to_lowercase()))
    });
    if entries.is_empty() {
        return Ok(format!("{} is empty.", workspace.shown(&real)));
    }
    let total = entries.len();
    let mut out = String::new();
    for (is_dir, name, size) in entries.into_iter().take(LIST_MAX) {
        if is_dir {
            out.push_str(&format!("{name}/\n"));
        } else {
            out.push_str(&format!("{name}\t{size} bytes\n"));
        }
    }
    if total > LIST_MAX {
        out.push_str(&format!("[{LIST_MAX} of {total} entries]\n"));
    }
    Ok(out)
}

/// Lines that contain `pattern`, as `path:line: text`.
pub fn search(
    workspace: &Workspace,
    pattern: &str,
    path: &str,
    regex: bool,
) -> Result<String, ToolError> {
    if pattern.is_empty() {
        return Err(ToolError("The pattern is empty.".to_string()));
    }
    let matcher = RegexBuilder::new(&if regex {
        pattern.to_string()
    } else {
        regex::escape(pattern)
    })
    .case_insensitive(!regex)
    .size_limit(1 << 20)
    .build()
    .map_err(|error| {
        ToolError(format!(
            "The pattern is not a usable regular expression: {error}"
        ))
    })?;
    let start = workspace.existing(path)?;
    let mut files = Vec::new();
    collect_files(workspace, &start, &mut files);
    let mut out = String::new();
    let mut found = 0usize;
    for file in &files {
        if fs::metadata(file).map_or(true, |meta| meta.len() > SEARCH_MAX_FILE_BYTES) {
            continue;
        }
        let Ok(content) = fs::read_to_string(file) else {
            continue;
        };
        for (index, line) in content.lines().enumerate() {
            if matcher.is_match(line) {
                let shown: String = line.chars().take(300).collect();
                out.push_str(&format!(
                    "{}:{}: {shown}\n",
                    workspace.shown(file),
                    index + 1
                ));
                found += 1;
                if found >= SEARCH_MAX_MATCHES {
                    out.push_str(&format!("[stopped at {SEARCH_MAX_MATCHES} matches]\n"));
                    return Ok(out);
                }
            }
        }
    }
    if found == 0 {
        return Ok(format!("Nothing matches in {} files.", files.len()));
    }
    Ok(out)
}

/// The files under `start`, inside the workspace, skipping hidden folders and build output.
fn collect_files(workspace: &Workspace, start: &Path, out: &mut Vec<std::path::PathBuf>) {
    if out.len() >= SEARCH_MAX_FILES {
        return;
    }
    if start.is_file() {
        out.push(start.to_path_buf());
        return;
    }
    let Ok(entries) = fs::read_dir(start) else {
        return;
    };
    let mut entries: Vec<_> = entries.filter_map(Result::ok).collect();
    entries.sort_by_key(|entry| entry.file_name());
    for entry in entries {
        if out.len() >= SEARCH_MAX_FILES {
            return;
        }
        let name = entry.file_name().to_string_lossy().into_owned();
        let Ok(kind) = entry.file_type() else {
            continue;
        };
        // A link is not followed: it could lead out of the workspace.
        if kind.is_symlink() {
            continue;
        }
        let path = entry.path();
        if kind.is_dir() {
            if name.starts_with('.') || name == "node_modules" || name == "target" {
                continue;
            }
            // A junction is no symlink to Rust, but where it really leads still decides.
            if fs::canonicalize(&path).is_ok_and(|real| workspace.contains(&real)) {
                collect_files(workspace, &path, out);
            }
        } else if kind.is_file() {
            out.push(path);
        }
    }
}

/// Writes a text file, making its folders.
pub fn write(
    workspace: &Workspace,
    path: &str,
    content: &str,
    append: bool,
) -> Result<String, ToolError> {
    if content.len() > WRITE_MAX_BYTES {
        return Err(ToolError(format!(
            "The content is larger than {WRITE_MAX_BYTES} bytes. Write it in parts with append."
        )));
    }
    let target = workspace.for_write(path)?;
    if let Some(folder) = target.parent() {
        fs::create_dir_all(folder).map_err(|error| {
            ToolError(format!(
                "The folder for {path} could not be made: {}",
                error.kind()
            ))
        })?;
    }
    let mut file = OpenOptions::new()
        .create(true)
        .write(true)
        .append(append)
        .truncate(!append)
        .open(&target)
        .map_err(|error| ToolError(format!("{path} could not be opened: {}", error.kind())))?;
    file.write_all(content.as_bytes())
        .map_err(|error| ToolError(format!("{path} could not be written: {}", error.kind())))?;
    Ok(format!(
        "{} {} bytes to {}.",
        if append { "Added" } else { "Wrote" },
        content.len(),
        workspace.shown(&target)
    ))
}
