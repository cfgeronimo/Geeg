import type {
  DeviceView,
  Effort,
  McpServerView,
  MemoryScope,
  Provider,
  Role,
  RoleSetting,
  RunStatus,
  TaskState,
  TaskView,
  ToolCallState,
  ToolClass,
} from "../types";

export const STATE_LABEL: Record<TaskState, string> = {
  created: "Created",
  queued: "Queued",
  assigned: "Assigned",
  running: "Running",
  blocked: "Blocked",
  needs_approval: "Needs approval",
  succeeded: "Succeeded",
  failed: "Failed",
  canceled: "Canceled",
  expired: "Expired",
};

const OPEN: ReadonlySet<TaskState> = new Set(["created", "queued", "assigned", "running", "blocked", "needs_approval"]);

/** A task in an open state can still be canceled. */
export function isOpen(task: TaskView): boolean {
  return OPEN.has(task.state);
}

/** The first eight characters of an id: enough to tell tasks apart on one screen. */
export function shortId(id: string): string {
  return id.slice(0, 8);
}

/** A time as the laptop's local date and time, to the second. */
export function when(ms: number): string {
  const d = new Date(ms);
  const two = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${two(d.getMonth() + 1)}-${two(d.getDate())} ${two(d.getHours())}:${two(d.getMinutes())}:${two(d.getSeconds())}`;
}

/** What a device is to the owner. */
export function kindOf(device: DeviceView): string {
  if (device.unpaired) return "None";
  return device.tier === "personal" ? "Your phone" : "Worker";
}

export function statusOf(device: DeviceView): "Online" | "Offline" | "Unpaired" {
  if (device.unpaired) return "Unpaired";
  return device.online ? "Online" : "Offline";
}

/** The charge a device last reported, or nothing when it has not said. */
export function batteryOf(device: DeviceView): string {
  if (device.battery_pct === null) return "";
  return device.charging ? `${device.battery_pct}%, charging` : `${device.battery_pct}%`;
}

/** A one-time code in two groups of four, which is easier to read across to a phone. */
export function grouped(text: string, size: number): string {
  const parts: string[] = [];
  for (let at = 0; at < text.length; at += size) parts.push(text.slice(at, at + size));
  return parts.join(" ");
}

/** Minutes and seconds left until a time, never below zero. */
export function timeLeft(until: number, now: number): string {
  const seconds = Math.max(0, Math.ceil((until - now) / 1000));
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}

const HEAT = ["None", "Light", "Moderate", "Severe", "Critical"];

/** A phone's heat level on Android's scale, in words with its number. */
export function heatOf(device: DeviceView): string {
  const level = device.thermal_level;
  if (level === null) return "Not reported";
  return `${HEAT[level] ?? "Level"} (${level})`;
}

/** How many tasks a phone holds of the ones it takes at once. */
export function loadOf(device: DeviceView): string {
  if (device.program !== "worker" || device.slots === 0) return "Takes none";
  return `${device.running.length} of ${device.slots}`;
}

/** A size in bytes, as the owner reads it. */
export function sizeOf(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(1)} GB`;
}

/** The time of day only, to the second: enough within one run. */
export function clock(ms: number): string {
  return when(ms).slice(11);
}

/** A whole number with thousands marked: 120,000. */
export function number(n: number): string {
  return n.toLocaleString("en-US");
}

/** "1 tool", "3 tools". */
export function count(n: number, one: string, many: string): string {
  return `${number(n)} ${n === 1 ? one : many}`;
}

/** Text from the core as a sentence: a capital first, and a full stop at the end. */
export function sentence(text: string): string {
  const trimmed = text.trim();
  if (trimmed === "") return "";
  const first = trimmed.charAt(0).toUpperCase() + trimmed.slice(1);
  return /[.!?]$/.test(first) ? first : `${first}.`;
}

// Gate 5: agent runs and their tools.

export const CLASS_LABEL: Record<ToolClass, string> = {
  read_only: "Reads only",
  side_effect: "Changes things",
};

export const CALL_STATE_LABEL: Record<ToolCallState, string> = {
  asked: "Waiting for you",
  running: "Running",
  done: "Done",
  failed: "Failed",
  denied: "Denied",
  off: "Tool off",
  interrupted: "Interrupted",
};

export const RUN_STATE_LABEL: Record<RunStatus["state"], string> = {
  running: "Running",
  done: "Done",
  failed: "Failed",
};

export const PROVIDER_LABEL: Record<Provider, string> = {
  anthropic: "Anthropic",
  openai: "OpenAI",
  deepseek: "DeepSeek",
};

/** A provider's name as the owner knows it, also for one the screen does not know yet. */
export function providerLabel(name: string): string {
  return name in PROVIDER_LABEL ? PROVIDER_LABEL[name as Provider] : name;
}

export const EFFORT_LABEL: Record<Effort, string> = {
  low: "Low",
  medium: "Medium",
  high: "High",
  xhigh: "Extra high",
  max: "Max",
};

/** An effort as the owner reads it, or "None" for a model without one. */
export function effortLabel(effort: string | null | undefined): string {
  if (!effort) return "None";
  return effort in EFFORT_LABEL ? EFFORT_LABEL[effort as Effort] : effort;
}

export const ROLE_LABEL: Record<Role, string> = {
  planner: "Planner",
  agent: "Agent",
  subagent: "Subagent",
  compactor: "Compactor",
};

export const ROLE_ABOUT: Record<Role, string> = {
  planner: "Writes a run's first todo list",
  agent: "Runs an agent task",
  subagent: "Runs a task an agent hands on",
  compactor: "Summarizes a run that grew too long",
};

/** What a role uses when the owner has not set it (ADR 0009). */
export const ROLE_DEFAULT: Record<Role, RoleSetting> = {
  planner: { provider: "anthropic", model: "claude-opus-5-5", effort: "high", max_tokens: 16_000 },
  agent: { provider: "anthropic", model: "claude-sonnet-5-5", effort: "medium", max_tokens: 16_000 },
  subagent: { provider: "anthropic", model: "claude-sonnet-5-5", effort: "medium", max_tokens: 16_000 },
  compactor: { provider: "anthropic", model: "claude-haiku-5-5", effort: "low", max_tokens: 8_000 },
};

/** A role's setting in a few words: "claude-opus-5-5, high, 16,000 tokens". */
export function roleSummary(setting: RoleSetting): string {
  return `${setting.model}, ${effortLabel(setting.effort).toLowerCase()}, ${number(setting.max_tokens)} tokens`;
}

export const MCP_STATE_LABEL: Record<McpServerView["state"], string> = {
  starting: "Starting",
  running: "Running",
  refused: "Refused",
  failed: "Failed",
  stopped: "Stopped",
};

/** What a memory entry applies to, in words. */
export function memoryScopeOf(scope: MemoryScope, key: string): string {
  if (scope === "global") return "Every run";
  return scope === "workspace" ? `Workspace ${key}` : `Task class ${key}`;
}

/** The rule the core keeps for a task class: up to 64 letters, digits, -, _ and . */
export function taskClassProblem(text: string): string | null {
  const trimmed = text.trim();
  if (trimmed === "") return null;
  return trimmed.length <= 64 && /^[A-Za-z0-9._-]+$/.test(trimmed) ? null : "A task class is up to 64 letters, digits, -, _ and . with no spaces.";
}

/** A whole number of at least `least`, as the owner typed it, or null. Commas are allowed. */
export function wholeOf(text: string, least: number): number | null {
  const clean = text.trim().replace(/[,_\s]/g, "");
  if (!/^\d{1,12}$/.test(clean)) return null;
  const value = Number(clean);
  return Number.isSafeInteger(value) && value >= least ? value : null;
}
