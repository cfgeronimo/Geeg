//! The thirteen JSON Schemas of protocol version 1, built into the program, and checks against
//! them (`docs/PROTOCOL.md`, section 16).
//!
//! Nothing here reads a file or the network at run time: the schema texts are compiled in, and a
//! reference to anything else fails when the validators are built.

use std::fmt;
use std::sync::OnceLock;

use jsonschema::{Registry, Validator};
use serde_json::{Value, json};

/// The address every schema's `$id` starts with. `.invalid` never resolves, by design.
const BASE: &str = "https://protocol.geeg.invalid/v1/";

/// One of the schema files in `protocol/v1/`.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub enum Schema {
    /// Any message: the frame and, by its type, the body.
    Frame,
    Session,
    Pairing,
    Manifest,
    Heartbeat,
    TaskSubmission,
    TaskEnvelope,
    TaskMessages,
    Approval,
    Artifact,
    Ledger,
    Error,
    Sync,
}

macro_rules! source {
    ($stem:literal) => {
        include_str!(concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../../../protocol/v1/",
            $stem,
            ".schema.json"
        ))
    };
}

impl Schema {
    pub const ALL: [Schema; 13] = [
        Schema::Frame,
        Schema::Session,
        Schema::Pairing,
        Schema::Manifest,
        Schema::Heartbeat,
        Schema::TaskSubmission,
        Schema::TaskEnvelope,
        Schema::TaskMessages,
        Schema::Approval,
        Schema::Artifact,
        Schema::Ledger,
        Schema::Error,
        Schema::Sync,
    ];

    /// The file name without `.schema.json`.
    pub const fn stem(self) -> &'static str {
        match self {
            Schema::Frame => "frame",
            Schema::Session => "session",
            Schema::Pairing => "pairing",
            Schema::Manifest => "manifest",
            Schema::Heartbeat => "heartbeat",
            Schema::TaskSubmission => "task-submission",
            Schema::TaskEnvelope => "task-envelope",
            Schema::TaskMessages => "task-messages",
            Schema::Approval => "approval",
            Schema::Artifact => "artifact",
            Schema::Ledger => "ledger",
            Schema::Error => "error",
            Schema::Sync => "sync",
        }
    }

    pub fn from_stem(stem: &str) -> Option<Schema> {
        Self::ALL
            .iter()
            .copied()
            .find(|schema| schema.stem() == stem)
    }

    /// The schema file's text, as compiled in.
    pub const fn source(self) -> &'static str {
        match self {
            Schema::Frame => source!("frame"),
            Schema::Session => source!("session"),
            Schema::Pairing => source!("pairing"),
            Schema::Manifest => source!("manifest"),
            Schema::Heartbeat => source!("heartbeat"),
            Schema::TaskSubmission => source!("task-submission"),
            Schema::TaskEnvelope => source!("task-envelope"),
            Schema::TaskMessages => source!("task-messages"),
            Schema::Approval => source!("approval"),
            Schema::Artifact => source!("artifact"),
            Schema::Ledger => source!("ledger"),
            Schema::Error => source!("error"),
            Schema::Sync => source!("sync"),
        }
    }

    fn id(self) -> String {
        format!("{BASE}{}.schema.json", self.stem())
    }

    fn index(self) -> usize {
        Self::ALL
            .iter()
            .position(|schema| *schema == self)
            .expect("every schema is in ALL")
    }
}

/// Why a value failed its schema: where in the value, and which rule. The value itself is never
/// repeated, because it may hold something that must not reach a log.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Invalid {
    pub schema: Schema,
    /// One line per failure: a JSON pointer into the value, and the schema rule it broke.
    pub problems: Vec<String>,
}

impl fmt::Display for Invalid {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(
            f,
            "does not match {}.schema.json: {}",
            self.schema.stem(),
            self.problems.join("; ")
        )
    }
}

impl std::error::Error for Invalid {}

fn validators() -> &'static [Validator] {
    static BUILT: OnceLock<Vec<Validator>> = OnceLock::new();
    BUILT.get_or_init(|| {
        build().expect("the built-in protocol schemas are valid and refer only to each other")
    })
}

fn build() -> Result<Vec<Validator>, String> {
    let mut builder = Registry::new();
    for schema in Schema::ALL {
        let document: Value = serde_json::from_str(schema.source())
            .map_err(|e| format!("{}.schema.json is not JSON: {e}", schema.stem()))?;
        builder = builder
            .add(schema.id(), document)
            .map_err(|e| format!("{}: {e}", schema.stem()))?;
    }
    let registry = builder.prepare().map_err(|e| e.to_string())?;
    Schema::ALL
        .iter()
        .map(|schema| {
            jsonschema::options()
                .with_registry(&registry)
                .offline()
                .build(&json!({ "$ref": schema.id() }))
                .map_err(|e| format!("{}: {e}", schema.stem()))
        })
        .collect()
}

/// Checks a value against one schema file.
pub fn validate(schema: Schema, value: &Value) -> Result<(), Invalid> {
    let validator = &validators()[schema.index()];
    if validator.is_valid(value) {
        return Ok(());
    }
    let mut problems: Vec<String> = validator
        .iter_errors(value)
        .map(|error| {
            let at = error.instance_path().to_string();
            let rule = error.schema_path().to_string();
            let rule = rule.rsplit('/').next().unwrap_or("").to_string();
            format!(
                "{} breaks '{rule}'",
                if at.is_empty() { "/".to_string() } else { at }
            )
        })
        .collect();
    problems.sort();
    problems.dedup();
    Err(Invalid { schema, problems })
}

/// Checks a whole message: the frame and, by its type, the body.
pub fn validate_frame(value: &Value) -> Result<(), Invalid> {
    validate(Schema::Frame, value)
}
