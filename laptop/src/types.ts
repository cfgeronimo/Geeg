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
  scope: "once" | "session" | "task_class" | null;
  answered_by: "laptop" | "n30" | "nobody" | null;
  answered_by_device: string | null;
  created_at: number;
  expires_at: number;
  resolved_at: number | null;
}

export type ApprovalDecision = "approve" | "deny";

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
