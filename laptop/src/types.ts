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
