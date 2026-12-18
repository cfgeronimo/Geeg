//! Structured events and redaction (`docs/ARCHITECTURE.md`, section 16).
//!
//! Every event passes a redaction step before it is written. The redactor replaces anything
//! shaped like a provider key or an auth header, and any secret it was told about, with
//! `[redacted]`. Events go to a local file as JSON Lines.
//!
//! The exporter to a collector, and the mapping to OpenTelemetry's names, arrive at Gate 5.

use std::fs::{self, File, OpenOptions};
use std::io::Write;
use std::path::Path;
use std::sync::OnceLock;

use regex::Regex;
use serde_json::{Map, Value};

/// What a secret is replaced with.
pub const REDACTED: &str = "[redacted]";

/// A secret shorter than this is not registered: it would blank half of every text.
const SHORTEST_SECRET: usize = 8;

/// Shapes that are secrets wherever they appear. Each starts at a boundary, so "task-..." and
/// "risk-..." are not read as "sk-...". The first group is kept: the boundary, and for a header
/// its name.
fn shapes() -> &'static [Regex] {
    static SHAPES: OnceLock<Vec<Regex>> = OnceLock::new();
    SHAPES.get_or_init(|| {
        [
            // An auth header or a bearer token, with its value.
            r"(?i)(^|[^A-Za-z0-9])bearer\s+[A-Za-z0-9._~+/=\-]{16,}",
            r"(?i)((?:^|[^A-Za-z0-9\-])(?:x-api-key|api-key|authorization)\s*[:=]\s*)[^\s,;]{16,}",
            // Provider keys: Anthropic, OpenAI and DeepSeek ("sk-"), Groq, Google, GitHub.
            r"(^|[^A-Za-z0-9])sk-[A-Za-z0-9_\-]{24,}",
            r"(^|[^A-Za-z0-9])gsk_[A-Za-z0-9]{32,}",
            r"(^|[^A-Za-z0-9])AIza[0-9A-Za-z_\-]{35}",
            r"(^|[^A-Za-z0-9])gh[pousr]_[A-Za-z0-9]{36,}",
        ]
        .iter()
        .map(|pattern| Regex::new(pattern).expect("a built-in pattern is valid"))
        .collect()
    })
}

/// Removes secrets from text. It holds the secrets it was told about, so it prints as nothing.
#[derive(Clone, Default)]
pub struct Redactor {
    secrets: Vec<String>,
}

impl std::fmt::Debug for Redactor {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "Redactor({} secrets)", self.secrets.len())
    }
}

impl Redactor {
    pub fn new() -> Redactor {
        Redactor::default()
    }

    /// Adds a value that must never be written, whatever its shape. A value shorter than eight
    /// characters is not added.
    pub fn with_secret(mut self, secret: &str) -> Redactor {
        if secret.len() >= SHORTEST_SECRET && !self.secrets.iter().any(|known| known == secret) {
            self.secrets.push(secret.to_string());
            // The longest first, so a secret that contains another is replaced whole.
            self.secrets
                .sort_by_key(|known| std::cmp::Reverse(known.len()));
        }
        self
    }

    /// The text with every secret replaced by `[redacted]`.
    pub fn redact(&self, text: &str) -> String {
        let mut clean = text.to_string();
        for secret in &self.secrets {
            if clean.contains(secret.as_str()) {
                clean = clean.replace(secret.as_str(), REDACTED);
            }
        }
        for shape in shapes() {
            if shape.is_match(&clean) {
                clean = shape
                    .replace_all(&clean, format!("${{1}}{REDACTED}"))
                    .into_owned();
            }
        }
        clean
    }

    /// True when the text holds nothing the redactor would replace.
    pub fn is_clean(&self, text: &str) -> bool {
        !self
            .secrets
            .iter()
            .any(|secret| text.contains(secret.as_str()))
            && !shapes().iter().any(|shape| shape.is_match(text))
    }

    /// Redacts every text inside a JSON value, field names included.
    pub fn redact_json(&self, value: &mut Value) {
        match value {
            Value::String(text) => {
                if !self.is_clean(text) {
                    *text = self.redact(text);
                }
            }
            Value::Array(items) => items.iter_mut().for_each(|item| self.redact_json(item)),
            Value::Object(fields) => {
                let mut clean = Map::with_capacity(fields.len());
                for (name, mut field) in std::mem::take(fields) {
                    self.redact_json(&mut field);
                    clean.insert(
                        if self.is_clean(&name) {
                            name
                        } else {
                            self.redact(&name)
                        },
                        field,
                    );
                }
                *fields = clean;
            }
            Value::Null | Value::Bool(_) | Value::Number(_) => {}
        }
    }
}

/// The local event file: one JSON object on each line, each with `ts` and `name`.
pub struct EventFile {
    file: File,
    redactor: Redactor,
}

impl EventFile {
    /// Opens the file for appending, and makes it and its folder if they are not there.
    pub fn open(path: &Path, redactor: Redactor) -> std::io::Result<EventFile> {
        if let Some(folder) = path.parent() {
            fs::create_dir_all(folder)?;
        }
        let file = OpenOptions::new().create(true).append(true).open(path)?;
        Ok(EventFile { file, redactor })
    }

    /// Writes one event. `at` is UTC milliseconds. The fields must be a JSON object; its `ts`
    /// and `name`, if it has any, are dropped in favour of the event's own.
    pub fn write(&mut self, at: i64, name: &str, fields: Value) -> std::io::Result<()> {
        let mut line = Map::new();
        line.insert("ts".to_string(), Value::from(at));
        line.insert("name".to_string(), Value::from(name));
        if let Value::Object(fields) = fields {
            for (field, value) in fields {
                if field != "ts" && field != "name" {
                    line.insert(field, value);
                }
            }
        }
        let mut line = Value::Object(line);
        self.redactor.redact_json(&mut line);
        // The whole line once more, as text: nothing a field-by-field pass missed gets through.
        let mut text = self.redactor.redact(&line.to_string());
        text.push('\n');
        self.file.write_all(text.as_bytes())?;
        self.file.flush()
    }
}
