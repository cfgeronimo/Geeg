// What crosses between the web view and the core. The names are the core's own
// (laptop/crates/core/src/view.rs and laptop/src-tauri/src/commands.rs).

export const STATES = [
  "created",
  "queued",
  "assigned",
  "running",
  "blocked",
  "needs_approval",
  "succeeded",
  "failed",
  "canceled",
  "expired",
] as const;

export type TaskState = (typeof STATES)[number];

export interface TaskView {
  id: string;
  goal: string;
  state: TaskState;
  priority: number;
  kind: "agent" | "work";
  task_class: string;
  sensitivity: "personal" | "work";
  /** Where the task came from: typed on the laptop, or sent from the owner's phone. */
  origin: "laptop" | "n30" | "worker";
  origin_device_id: string | null;
  idempotent: boolean;
  attempt: number;
  tries: number;
  device_id: string | null;
  error: { code: string; message: string } | null;
  summary: string | null;
  /** For a blocked task: the result that came in late, which the owner can accept. */
  late_result: { outcome: "succeeded" | "failed"; summary: string } | null;
  retry_at: number | null;
  depends_on: string[];
  parent_task_id: string | null;
  deadline_at: number | null;
  created_at: number;
  updated_at: number;
}

export interface NewTask {
  goal: string;
  idempotency_key: string;
  priority?: number;
  idempotent?: boolean;
  deadline_s?: number;
  /** The owner allows a worker phone to run it. Without this it stays on the laptop's own devices. */
  worker?: boolean;
  /** A shell command to run. Without one the task is a read-only probe. */
  command?: string;
  /** Files the task must bring back, by their names in its folder. */
  collect?: string[];
  /** "agent" for a goal the agent works on with its tools; "work", when left out, for a command a device runs. */
  kind?: "agent" | "work";
  /** The kind of task, in the owner's words. Runs of one class share a folder, memory and grants. "manual" when left out. */
  task_class?: string;
  /** What an agent task may spend, in US dollars, before the owner is asked. */
  budget_usd?: number;
  /** The most model calls an agent task may make. */
  max_turns?: number;
}

/** A file a task made or was given. */
export interface ArtifactView {
  task_id: string;
  attempt: number;
  role: "input" | "output";
  name: string;
  sha256: string;
  size_bytes: number;
  media_type: string | null;
}

/** One action a worker phone reported. */
export interface LedgerView {
  device_id: string;
  seq: number;
  attempt: number;
  action: string;
  target: string;
  duration_ms: number;
  ok: boolean;
  /** The phone's own clock. Information only. */
  at: number;
  received_at: number;
}

/** What a phone reported while it ran a task. */
export interface ProgressView {
  task_id: string;
  attempt: number;
  device_id: string;
  note: string | null;
  output: string | null;
  at: number;
}

export interface Created {
  task: TaskView;
  duplicate: boolean;
}

export type Decision = "run_again" | "accept_late_result" | "cancel";

export interface LogEntry {
  seq: number;
  at: number;
  kind: string;
  task_id: string | null;
  body: unknown;
}

export interface AppStatus {
  ready: boolean;
  message: string | null;
  version: string;
  fake_device: boolean;
  last_seq: number;
  /** What a restore or an import did at this start, or why it could not be done. Shown once. */
  notice?: string | null;
}

// Gate 7: backup, export, restore and import. Times are UTC epoch milliseconds.

/** A backup or an export the core has just written. */
export interface Made {
  kind: "backup" | "export";
  folder: string;
  made_at: number;
  files: number;
  bytes: number;
  /** The rows of an export. Zero for a backup. */
  rows: number;
  artifacts: number;
  /** Files the database names that were not on the disk, or were damaged, when it was made. They are not in it. */
  missing_artifacts?: string[];
}

/** A backup the core has checked, before the owner decides to restore it. */
export interface BackupInfo {
  folder: string;
  made_at: number;
  schema_version: number;
  files: number;
  bytes: number;
  artifacts: number;
  /** Files that were missing from the disk when the backup was made. */
  missing_artifacts?: number;
}

/** An export the core has checked, before the owner decides to import it. */
export interface ExportInfo {
  folder: string;
  made_at: number;
  schema_version: number;
  rows: number;
  tables: Record<string, number>;
  artifacts: number;
  /** Files that were missing from the disk when the export was written. */
  missing_artifacts?: number;
}

/** A phone that is or was paired. */
export interface DeviceView {
  id: string;
  name: string;
  /** What the owner chose at pairing. "untrusted" once the device is unpaired. */
  tier: "personal" | "worker" | "untrusted" | "local";
  program: "bridge" | "worker";
  model: string;
  android_version: string;
  app_version: string;
  key_storage: "keystore" | "file";
  online: boolean;
  unpaired: boolean;
  paired_at: number;
  last_seen_at: number | null;
  battery_pct: number | null;
  charging: boolean | null;
  network: string | null;
  thermal_level: number | null;
  storage_free_mb: number | null;
  free_slots: number | null;
  shizuku_running: boolean | null;
  last_heartbeat_at: number | null;
  /** How many tasks it runs at once. Zero for the owner's phone. */
  slots: number;
  capabilities: string[];
  /** The tasks it holds now. */
  running: string[];
  power_group: string | null;
}

/** What a device is to the owner. A device cannot claim this itself. */
export type PairTier = "personal" | "worker";

/** The open pairing. The code is on this screen and nowhere else. */
export interface PairingView {
  code: string;
  tier: PairTier;
  stage: "waiting" | "compare" | "confirmed";
  expires_at: number;
  check_string: string | null;
  device_id: string | null;
  device_name: string | null;
  device_model: string | null;
}

/** Where phones can reach the laptop. */
export interface ListenerStatus {
  running: boolean;
  on_network: boolean;
  /** Kept on the laptop's own address by a setting, whatever the owner has opened. */
  held: boolean;
  port: number;
  addresses: string[];
  fingerprint: string | null;
  problem: string | null;
}

/** One approval request. */
export interface ApprovalView {
  id: string;
  task_id: string;
  tool: string;
  tool_class: "read_only" | "side_effect";
  arguments: Record<string, unknown>;
  warnings: string[];
  state: "pending" | "approved" | "denied" | "expired";
  scope: ApprovalScope | null;
  answered_by: "laptop" | "n30" | "nobody" | null;
  answered_by_device: string | null;
  created_at: number;
  expires_at: number;
  resolved_at: number | null;
}

export type ApprovalDecision = "approve" | "deny";

/**
 * How far an approval reaches: this one call, every call of the tool in the same run, or every
 * run of the task's class. The core takes a missing scope as once.
 */
export type ApprovalScope = "once" | "session" | "task_class";

// Gate 5: agent runs and their tools (laptop/crates/core/src/runs.rs and
// laptop/src-tauri/src/agent_commands.rs). Times are UTC epoch milliseconds; money is whole
// micro-dollars, 1_000_000 to the dollar.

export type ToolClass = "read_only" | "side_effect";

export const PROVIDERS = ["anthropic", "openai", "deepseek"] as const;
export type Provider = (typeof PROVIDERS)[number];

export const EFFORTS = ["low", "medium", "high", "xhigh", "max"] as const;
export type Effort = (typeof EFFORTS)[number];

export const ROLES = ["planner", "agent", "subagent", "compactor"] as const;
export type Role = (typeof ROLES)[number];

export interface TodoItem {
  text: string;
  done: boolean;
}

/** Tokens of one model call, as the provider counts them. */
export interface Usage {
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens: number;
  cache_write_tokens: number;
}

export type RunStatus =
  | { state: "running" }
  | { state: "done"; summary: string }
  | { state: "failed"; code: string; message: string; retryable: boolean };

/** Why a model's reply ended. */
export interface Stop {
  kind: "end_turn" | "tool_use" | "max_tokens" | "refusal" | "context_full" | "other";
  category?: string;
  explanation?: string;
  reason?: string;
}

export interface PlanStep {
  model: string;
  default: boolean;
  todo: TodoItem[];
  usage: Usage;
}

export interface ModelStep {
  turn: number;
  model: string;
  text: string;
  thinking: string[];
  tool_calls: { id: string; name: string; input: unknown }[];
  stop: Stop;
  usage: Usage;
}

export interface ToolStep {
  call_id: string;
  tool: string;
  is_error: boolean;
  result: string;
}

export interface CompactionStep {
  model: string;
  default: boolean;
  replaced_messages: number;
  summary: string;
  usage: Usage;
}

/** One step of a run, by kind. */
export type StepView =
  | { step: number; at: number; kind: "plan"; body: PlanStep }
  | { step: number; at: number; kind: "model"; body: ModelStep }
  | { step: number; at: number; kind: "tool"; body: ToolStep }
  | { step: number; at: number; kind: "tools"; body: { results: number } }
  | { step: number; at: number; kind: "compaction"; body: CompactionStep }
  | { step: number; at: number; kind: "end"; body: { status: RunStatus } };

export type ToolCallState = "asked" | "running" | "done" | "failed" | "denied" | "off" | "interrupted";

/** One tool call of a run. A tool named spend_<provider> is the owner's leave to spend past a cap, not a tool the model calls. */
export interface ToolCallView {
  id: string;
  call_id: string;
  tool: string;
  class: ToolClass;
  arguments: unknown;
  warnings: string[];
  state: ToolCallState;
  approval_id: string | null;
  grant_id: string | null;
  result: string | null;
  is_error: boolean;
  created_at: number;
  started_at: number | null;
  ended_at: number | null;
}

export type MemoryScope = "global" | "workspace" | "task_class";

/** A note runs are given at their start. */
export interface MemoryView {
  id: string;
  scope: MemoryScope;
  scope_key: string;
  title: string;
  body: string;
  source_run_id: string | null;
  created_at: number;
  updated_at: number;
}

/** A memory entry as the screen sends it. Without an id it is a new one. */
export interface MemoryInput {
  id?: string;
  scope: MemoryScope;
  scope_key: string;
  title: string;
  body: string;
}

/** The newest run of an agent task. */
export interface RunView {
  run_id: string;
  task_id: string;
  attempt: number;
  role: "agent" | "subagent";
  provider: string;
  model: string;
  effort: string | null;
  /** The role had no setting of the owner's, so the run used the default. */
  setting_was_default: boolean;
  prompt_version: string;
  settings_hash: string;
  depth: number;
  workspace: string;
  status: RunStatus;
  turns: number;
  max_turns: number;
  input_tokens: number;
  output_tokens: number;
  cost_micros: number;
  budget_micros: number | null;
  todo: TodoItem[];
  compactions: number;
  memory: MemoryView[];
  steps: StepView[];
  tool_calls: ToolCallView[];
  /** The text of the reply that is arriving now. */
  live_text: string;
  started_at: number;
  updated_at: number;
  ended_at: number | null;
}

/** A tool of the registry. */
export interface ToolView {
  name: string;
  description: string;
  class: ToolClass;
  class_set_by_owner: boolean;
  enabled: boolean;
  /** "builtin", or the name of the MCP server that offers it. */
  source: string;
  /** What the server says. Recorded, not trusted. */
  server_says_read_only: boolean;
}

/** A standing grant: a tool runs without asking, in one run or in every run of a task class. */
export interface GrantView {
  id: string;
  tool: string;
  scope: "session" | "task_class";
  /** The run's id, or the task class. */
  scope_key: string;
  approval_id: string | null;
  created_at: number;
  withdrawn_at: number | null;
}

/** How an MCP server is started, and the exact version it must report. */
export interface McpServerConfig {
  name: string;
  command: string;
  args: string[];
  pinned_version: string;
}

export interface McpServerView extends McpServerConfig {
  enabled: boolean;
  /** "refused": the server reported another version than its pin and was not started. */
  state: "starting" | "running" | "refused" | "failed" | "stopped";
  detail: string | null;
  tools: string[];
}

/** The model a role uses. */
export interface RoleSetting {
  provider: Provider;
  model: string;
  effort?: Effort;
  max_tokens: number;
}

export interface LongPrompt {
  over_tokens: number;
  input: number;
  output: number;
  cache_read: number;
  cache_write: number;
}

/** A model's prices, in micro-dollars per million tokens. */
export interface Price {
  input: number;
  output: number;
  cache_read: number;
  cache_write: number;
  long_prompt?: LongPrompt;
}

export interface PriceTable {
  /** The date the prices were read, as YYYY-MM-DD. */
  read_on: string;
  source: string;
  models: Record<string, Price>;
}

/** The settings of agent runs. The core keeps them as one setting. */
export interface AgentSettings {
  /** The roles the owner set. A role left out uses its default. */
  roles: Partial<Record<Role, RoleSetting>>;
  prices: PriceTable;
  /** Micro-dollars a provider may cost in a day before the owner is asked. */
  daily_caps: Partial<Record<Provider, number>>;
  max_turns: number;
  compact_at_tokens: number;
  /** A folder for the runs of a task class. */
  workspaces: Record<string, string>;
  max_runs: number;
}

/** What the providers cost today, on the laptop's own date, against their caps. */
export interface SpendView {
  day: string;
  today_micros: Partial<Record<string, number>>;
  caps_micros: Partial<Record<string, number>>;
}

/** One row of the audit log. */
export interface AuditView {
  seq: number;
  at: number;
  actor: string;
  action: string;
  subject: string | null;
  detail: unknown;
}

/** What the settings show of a provider. Never the key. */
export interface ProviderKeyView {
  provider: Provider;
  label: string;
  /** The one host its key is sent to. */
  host: string;
  has_key: boolean;
  /** Whether the laptop has a client for it yet. */
  has_client: boolean;
  /** The variable a key may be taken from, and whether it is set. */
  env_var: string;
  env_present: boolean;
}

// Gate 6: the tester's runs, read from the run folders under tester/ of the repository.

/** The tester's runs, newest first, and where they were read from. */
export interface TesterView {
  /** The tester's folder, or null while it is not known. */
  folder: string | null;
  runs: TesterRunView[];
  /** "run-folder-name: why", for each run whose summary could not be read. */
  unreadable: string[];
  /** A sentence on starting a run from a terminal. Shown as it is. */
  how_to_run: string;
}

export interface TesterRunView {
  /** The run's own folder. */
  folder: string;
  /**
   * summary.json as the tester wrote it. Any field of it may be missing or of another type, so the
   * screen reads it only through lib/tester.ts. The shape it should have is TesterSummary.
   */
  summary: unknown;
  /** The start of report.md: text, never HTML. */
  report: string | null;
  /** The report was longer than what is shown. */
  report_cut: boolean;
}

/** summary.json as the tester documents it (format geeg-tester-summary, version 1). */
export interface TesterSummary {
  format: "geeg-tester-summary";
  version: number;
  run_id: string;
  kind: "deterministic" | "graded" | "optimize";
  /** ISO 8601 times. */
  started_at: string;
  ended_at: string;
  scenario_set: { name: string; version: string | number };
  config_hash: string;
  seeds: number[];
  /** Micro-dollars. The cap of one run is 1,000,000. */
  spent_micros: number;
  cap_micros: number;
  /** The cap stopped the run. */
  refused: boolean;
  metrics: Record<string, number | null>;
  scenarios: { id: string; title: string; runs: number; passed: number; failed_checks: string[] }[];
  /** The baseline run's values, by the same metric names. */
  baseline: Record<string, number | null> | null;
  proposals: { title: string; diff: string; reason: string; risk: string; verdict?: string; reasons?: string[] }[];
}

/** An error from the core: a code to act on and a message that is safe to show. */
export interface UiError {
  code: string;
  message: string;
}

export function codeOf(error: unknown): string {
  if (typeof error === "object" && error !== null && "code" in error && typeof error.code === "string") {
    return error.code;
  }
  return "";
}

export function messageOf(error: unknown): string {
  if (typeof error === "object" && error !== null && "message" in error && typeof error.message === "string") {
    return error.message;
  }
  return "Something went wrong, and the core gave no reason.";
}
