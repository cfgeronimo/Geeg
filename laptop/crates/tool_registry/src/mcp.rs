//! A small client for MCP servers over their standard streams (`docs/ARCHITECTURE.md`, section
//! 10; ADR 0016).
//!
//! Each server is pinned to an exact version. The client starts it, and the server's answer to
//! `initialize` names its version: when that differs from the pin, the server is stopped at once,
//! nothing is asked of it, and the owner is told. The client asks four things only: `initialize`,
//! `tools/list`, `tools/call` and `ping`. Requests from the server get "method not found",
//! except `ping`.
//!
//! A server is started with the laptop's environment less every variable that looks like a
//! secret, as a shell command is: a provider key in the environment does not reach it.

use std::fmt;
use std::io::{BufRead, BufReader, Write};
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::mpsc::{self, Receiver, RecvTimeoutError};
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

/// The protocol version the client asks for. A server may answer with its own.
pub const PROTOCOL_VERSION: &str = "2025-06-18";

/// The longest line the client reads from a server.
const LINE_MAX: usize = 4 * 1024 * 1024;

/// How a server is started, and the version it must be.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct McpServerConfig {
    /// The registry's name for it: letters, digits, `_` and `-`.
    pub name: String,
    pub command: String,
    #[serde(default)]
    pub args: Vec<String>,
    /// The exact version the server must report.
    pub pinned_version: String,
}

/// A tool a server offers.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct McpTool {
    pub name: String,
    pub description: String,
    pub input_schema: Value,
    /// The server's `readOnlyHint`. Recorded, not trusted.
    pub read_only_hint: bool,
}

/// What a tool call gave back: its text, and whether the server marked it an error.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct McpCallResult {
    pub text: String,
    pub is_error: bool,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum McpError {
    /// The program could not be started.
    Spawn(String),
    /// The server reports another version than its pin. It was stopped.
    VersionMismatch {
        found: String,
        pinned: String,
    },
    /// The server's answers make no sense.
    Protocol(String),
    /// The server did not answer in time.
    Timeout,
    /// The server's streams closed.
    Closed,
    /// The server answered with an error.
    Rpc {
        code: i64,
        message: String,
    },
    Cancelled,
}

impl fmt::Display for McpError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            McpError::Spawn(why) => write!(f, "the server could not be started: {why}"),
            McpError::VersionMismatch { found, pinned } => write!(
                f,
                "the server reports version {found}, and its pin is {pinned}; it was not started"
            ),
            McpError::Protocol(why) => write!(f, "the server's answer makes no sense: {why}"),
            McpError::Timeout => f.write_str("the server did not answer in time"),
            McpError::Closed => f.write_str("the server stopped"),
            McpError::Rpc { code, message } => {
                write!(f, "the server answered error {code}: {message}")
            }
            McpError::Cancelled => f.write_str("the call was canceled"),
        }
    }
}

impl std::error::Error for McpError {}

/// A running server.
pub struct McpClient {
    name: String,
    child: Child,
    stdin: ChildStdin,
    lines: Receiver<Value>,
    next_id: u64,
    version: String,
}

impl fmt::Debug for McpClient {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("McpClient")
            .field("name", &self.name)
            .field("version", &self.version)
            .finish_non_exhaustive()
    }
}

fn spawn(config: &McpServerConfig) -> Result<Child, McpError> {
    let mut command = Command::new(&config.command);
    command
        .args(&config.args)
        .env_clear()
        .envs(crate::shell::scrubbed_env())
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        command.creation_flags(CREATE_NO_WINDOW);
    }
    command
        .spawn()
        .map_err(|error| McpError::Spawn(error.to_string()))
}

impl McpClient {
    /// Starts the server, and keeps it only when it reports its pinned version.
    pub fn start(config: &McpServerConfig, timeout: Duration) -> Result<McpClient, McpError> {
        let mut child = spawn(config)?;
        let (Some(stdin), Some(stdout)) = (child.stdin.take(), child.stdout.take()) else {
            let _ = child.kill();
            return Err(McpError::Spawn(
                "its streams could not be opened".to_string(),
            ));
        };
        let (sender, lines) = mpsc::channel();
        std::thread::spawn(move || {
            let mut reader = BufReader::new(stdout);
            let mut line = String::new();
            loop {
                line.clear();
                match reader.read_line(&mut line) {
                    Ok(0) | Err(_) => break,
                    Ok(_) if line.len() > LINE_MAX => break,
                    Ok(_) => {
                        if let Ok(message) = serde_json::from_str::<Value>(line.trim())
                            && sender.send(message).is_err()
                        {
                            break;
                        }
                    }
                }
            }
        });
        let mut client = McpClient {
            name: config.name.clone(),
            child,
            stdin,
            lines,
            next_id: 1,
            version: String::new(),
        };
        let answer = client.request(
            "initialize",
            json!({
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": { "name": "geeg-harness", "version": env!("CARGO_PKG_VERSION") },
            }),
            timeout,
            &|| false,
        );
        let answer = match answer {
            Ok(answer) => answer,
            Err(error) => {
                client.stop();
                return Err(error);
            }
        };
        let found = answer
            .pointer("/serverInfo/version")
            .and_then(Value::as_str)
            .unwrap_or_default()
            .to_string();
        if found != config.pinned_version {
            client.stop();
            return Err(McpError::VersionMismatch {
                found,
                pinned: config.pinned_version.clone(),
            });
        }
        client.version = found;
        if let Err(error) = client.notify("notifications/initialized", json!({})) {
            client.stop();
            return Err(error);
        }
        Ok(client)
    }

    pub fn version(&self) -> &str {
        &self.version
    }

    /// The tools the server offers, following its pages up to ten of them.
    pub fn list_tools(&mut self, timeout: Duration) -> Result<Vec<McpTool>, McpError> {
        let mut tools = Vec::new();
        let mut cursor: Option<String> = None;
        for _ in 0..10 {
            let params = match &cursor {
                Some(cursor) => json!({ "cursor": cursor }),
                None => json!({}),
            };
            let page = self.request("tools/list", params, timeout, &|| false)?;
            for tool in page
                .get("tools")
                .and_then(Value::as_array)
                .ok_or_else(|| McpError::Protocol("tools/list gave no tools".to_string()))?
            {
                let Some(name) = tool.get("name").and_then(Value::as_str) else {
                    continue;
                };
                tools.push(McpTool {
                    name: name.to_string(),
                    description: tool
                        .get("description")
                        .and_then(Value::as_str)
                        .unwrap_or_default()
                        .to_string(),
                    input_schema: tool
                        .get("inputSchema")
                        .cloned()
                        .unwrap_or_else(|| json!({ "type": "object", "properties": {} })),
                    read_only_hint: tool
                        .pointer("/annotations/readOnlyHint")
                        .and_then(Value::as_bool)
                        .unwrap_or(false),
                });
            }
            cursor = page
                .get("nextCursor")
                .and_then(Value::as_str)
                .map(str::to_string);
            if cursor.is_none() {
                break;
            }
        }
        Ok(tools)
    }

    /// Calls one tool. Its text content is joined; other content is named, not shown.
    pub fn call_tool(
        &mut self,
        tool: &str,
        arguments: Value,
        timeout: Duration,
        cancelled: &dyn Fn() -> bool,
    ) -> Result<McpCallResult, McpError> {
        let result = self.request(
            "tools/call",
            json!({ "name": tool, "arguments": arguments }),
            timeout,
            cancelled,
        )?;
        let mut text = String::new();
        for item in result
            .get("content")
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
        {
            match item.get("type").and_then(Value::as_str) {
                Some("text") => {
                    if !text.is_empty() {
                        text.push('\n');
                    }
                    text.push_str(item.get("text").and_then(Value::as_str).unwrap_or_default());
                }
                Some(other) => text.push_str(&format!("\n[{other} content left out]")),
                None => {}
            }
        }
        if let Some(structured) = result.get("structuredContent")
            && text.is_empty()
        {
            text = structured.to_string();
        }
        Ok(McpCallResult {
            text,
            is_error: result
                .get("isError")
                .and_then(Value::as_bool)
                .unwrap_or(false),
        })
    }

    /// Asks whether the server is alive.
    pub fn ping(&mut self, timeout: Duration) -> Result<(), McpError> {
        self.request("ping", json!({}), timeout, &|| false)
            .map(|_| ())
    }

    fn send(&mut self, message: &Value) -> Result<(), McpError> {
        let mut line = message.to_string();
        line.push('\n');
        self.stdin
            .write_all(line.as_bytes())
            .and_then(|()| self.stdin.flush())
            .map_err(|_| McpError::Closed)
    }

    fn notify(&mut self, method: &str, params: Value) -> Result<(), McpError> {
        self.send(&json!({ "jsonrpc": "2.0", "method": method, "params": params }))
    }

    fn request(
        &mut self,
        method: &str,
        params: Value,
        timeout: Duration,
        cancelled: &dyn Fn() -> bool,
    ) -> Result<Value, McpError> {
        let id = self.next_id;
        self.next_id += 1;
        self.send(&json!({ "jsonrpc": "2.0", "id": id, "method": method, "params": params }))?;
        let deadline = Instant::now() + timeout;
        loop {
            if cancelled() {
                let _ = self.notify(
                    "notifications/cancelled",
                    json!({ "requestId": id, "reason": "canceled by the laptop" }),
                );
                return Err(McpError::Cancelled);
            }
            let left = deadline.saturating_duration_since(Instant::now());
            if left.is_zero() {
                return Err(McpError::Timeout);
            }
            let message = match self
                .lines
                .recv_timeout(left.min(Duration::from_millis(200)))
            {
                Ok(message) => message,
                Err(RecvTimeoutError::Timeout) => continue,
                Err(RecvTimeoutError::Disconnected) => return Err(McpError::Closed),
            };
            // A request from the server: answered, and the wait goes on.
            if let Some(server_method) = message.get("method").and_then(Value::as_str) {
                if let Some(request_id) = message.get("id").cloned() {
                    let reply = if server_method == "ping" {
                        json!({ "jsonrpc": "2.0", "id": request_id, "result": {} })
                    } else {
                        json!({ "jsonrpc": "2.0", "id": request_id, "error": { "code": -32601, "message": "Method not found" } })
                    };
                    self.send(&reply)?;
                }
                continue;
            }
            if message.get("id").and_then(Value::as_u64) != Some(id) {
                // An answer to something given up on before.
                continue;
            }
            if let Some(error) = message.get("error") {
                return Err(McpError::Rpc {
                    code: error.get("code").and_then(Value::as_i64).unwrap_or(0),
                    message: error
                        .get("message")
                        .and_then(Value::as_str)
                        .unwrap_or_default()
                        .chars()
                        .take(500)
                        .collect(),
                });
            }
            return message.get("result").cloned().ok_or_else(|| {
                McpError::Protocol(format!("{method} gave neither a result nor an error"))
            });
        }
    }

    /// Stops the server, and everything it started.
    pub fn stop(&mut self) {
        #[cfg(windows)]
        {
            let _ = Command::new("taskkill")
                .args(["/T", "/F", "/PID", &self.child.id().to_string()])
                .stdin(Stdio::null())
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .status();
        }
        let _ = self.child.kill();
        let _ = self.child.wait();
    }

    /// Whether the server's process still runs.
    pub fn alive(&mut self) -> bool {
        matches!(self.child.try_wait(), Ok(None))
    }
}

impl Drop for McpClient {
    fn drop(&mut self) {
        if self.alive() {
            self.stop();
        }
    }
}
