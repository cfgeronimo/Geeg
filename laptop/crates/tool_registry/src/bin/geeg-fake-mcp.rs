//! A stand-in MCP server for the tests. It speaks JSON-RPC on its standard streams and reports
//! the version given as its first argument (or `GEEG_FAKE_MCP_VERSION`). With `--silent` it
//! never answers. It offers two tools: `echo`, which says it only reads, and `write_note`, which
//! says nothing. A third tool, `env_names`, is not listed: it gives back the names of the
//! server's environment variables, one per line, and never their values. It is not part of the
//! app.

use std::io::{BufRead, Write};

use serde_json::{Value, json};

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let silent = args.iter().any(|arg| arg == "--silent");
    let version = args
        .iter()
        .find(|arg| !arg.starts_with("--"))
        .cloned()
        .or_else(|| std::env::var("GEEG_FAKE_MCP_VERSION").ok())
        .unwrap_or_else(|| "1.0.0".to_string());
    let stdin = std::io::stdin();
    let mut stdout = std::io::stdout();
    for line in stdin.lock().lines() {
        let Ok(line) = line else { break };
        let Ok(message) = serde_json::from_str::<Value>(&line) else {
            continue;
        };
        if silent {
            continue;
        }
        let Some(id) = message.get("id").cloned() else {
            // A notification: nothing to answer.
            continue;
        };
        let method = message
            .get("method")
            .and_then(Value::as_str)
            .unwrap_or_default();
        let params = message.get("params").cloned().unwrap_or(Value::Null);
        let reply = match method {
            "initialize" => json!({
                "jsonrpc": "2.0", "id": id,
                "result": {
                    "protocolVersion": params.get("protocolVersion").cloned().unwrap_or(json!("2025-06-18")),
                    "capabilities": { "tools": {} },
                    "serverInfo": { "name": "fake", "version": version },
                }
            }),
            "tools/list" => json!({
                "jsonrpc": "2.0", "id": id,
                "result": { "tools": [
                    {
                        "name": "echo",
                        "description": "Says back what it is given.",
                        "inputSchema": { "type": "object", "properties": { "text": { "type": "string" } }, "required": ["text"] },
                        "annotations": { "readOnlyHint": true }
                    },
                    {
                        "name": "write_note",
                        "description": "Writes a note somewhere.",
                        "inputSchema": { "type": "object", "properties": { "note": { "type": "string" } } }
                    }
                ] }
            }),
            "tools/call" => {
                let name = params
                    .get("name")
                    .and_then(Value::as_str)
                    .unwrap_or_default();
                let arguments = params.get("arguments").cloned().unwrap_or(Value::Null);
                match name {
                    "echo" => json!({
                        "jsonrpc": "2.0", "id": id,
                        "result": { "content": [ { "type": "text", "text": arguments.get("text").and_then(Value::as_str).unwrap_or_default() } ] }
                    }),
                    "write_note" => json!({
                        "jsonrpc": "2.0", "id": id,
                        "result": { "content": [ { "type": "text", "text": "noted" } ] }
                    }),
                    "env_names" => {
                        let mut names: Vec<String> = std::env::vars_os()
                            .map(|(name, _)| name.to_string_lossy().into_owned())
                            .collect();
                        names.sort();
                        json!({
                            "jsonrpc": "2.0", "id": id,
                            "result": { "content": [ { "type": "text", "text": names.join("\n") } ] }
                        })
                    }
                    _ => json!({
                        "jsonrpc": "2.0", "id": id,
                        "result": { "content": [ { "type": "text", "text": "no such tool" } ], "isError": true }
                    }),
                }
            }
            "ping" => json!({ "jsonrpc": "2.0", "id": id, "result": {} }),
            _ => {
                json!({ "jsonrpc": "2.0", "id": id, "error": { "code": -32601, "message": "Method not found" } })
            }
        };
        let mut text = reply.to_string();
        text.push('\n');
        if stdout
            .write_all(text.as_bytes())
            .and_then(|()| stdout.flush())
            .is_err()
        {
            break;
        }
    }
}
