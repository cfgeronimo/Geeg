import type { TaskState, TaskView } from "../types";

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
