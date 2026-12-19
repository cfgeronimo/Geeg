import type { DeviceView, TaskState, TaskView } from "../types";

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
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}
