//! Tools for agent runs (`docs/ARCHITECTURE.md`, section 10; ADR 0010; ADR 0016): what a tool
//! is and its class, grants and the decision whether a call may run, the task's workspace and
//! the built-in file tools, the workspace shell with its warnings, and a client for MCP servers
//! pinned to exact versions.
//!
//! Nothing here asks the owner or writes the audit log: the core does both, around every call.

pub mod fs_tools;
pub mod grants;
mod job;
pub mod mcp;
pub mod registry;
pub mod shell;
pub mod workspace;

pub use fs_tools::ToolError;
pub use grants::{Grant, GrantScope, Permission, decide, decide_class};
pub use mcp::{McpCallResult, McpClient, McpError, McpServerConfig, McpTool};
pub use registry::{ToolDef, ToolSource, builtin_tools, is_valid_name, mcp_name, spend_tool};
pub use shell::{ShellOutcome, warnings};
pub use workspace::{PathError, Workspace};
