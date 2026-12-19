import { vi } from "vitest";
import type { Api } from "../api";
import type {
  AppStatus,
  ApprovalView,
  ArtifactView,
  DeviceView,
  LedgerView,
  ListenerStatus,
  LogEntry,
  NewTask,
  PairingView,
  ProgressView,
  TaskView,
} from "../types";

let nextId = 1;

/** A task for a test, with every field the core sends. */
export function task(overrides: Partial<TaskView> = {}): TaskView {
  const n = nextId++;
  return {
    id: `00000000-0000-4000-8000-${String(n).padStart(12, "0")}`,
    goal: `task ${n}`,
    state: "queued",
    priority: 0,
    kind: "work",
    task_class: "manual",
    sensitivity: "work",
    origin: "laptop",
    origin_device_id: null,
    idempotent: true,
    attempt: 0,
    tries: 0,
    device_id: null,
    error: null,
    summary: null,
    late_result: null,
    retry_at: null,
    depends_on: [],
    parent_task_id: null,
    deadline_at: null,
    created_at: 1_800_000_000_000 + n,
    updated_at: 1_800_000_000_000 + n,
    ...overrides,
  };
}

/** A paired phone for a test, with every field the core sends. */
export function device(overrides: Partial<DeviceView> = {}): DeviceView {
  const n = nextId++;
  return {
    id: String(n).padStart(32, "0"),
    name: `Phone ${n}`,
    tier: "personal",
    program: "bridge",
    model: "CPH2513",
    android_version: "14",
    app_version: "0.1.0",
    key_storage: "keystore",
    online: false,
    unpaired: false,
    paired_at: 1_800_000_000_000,
    last_seen_at: null,
    battery_pct: null,
    charging: null,
    network: null,
    thermal_level: null,
    storage_free_mb: null,
    free_slots: null,
    shizuku_running: null,
    last_heartbeat_at: null,
    slots: 0,
    capabilities: [],
    running: [],
    power_group: null,
    ...overrides,
  };
}

/** An approval request for a test. */
export function approval(taskId: string, overrides: Partial<ApprovalView> = {}): ApprovalView {
  const n = nextId++;
  return {
    id: `00000000-0000-4000-9000-${String(n).padStart(12, "0")}`,
    task_id: taskId,
    tool: "shell",
    tool_class: "side_effect",
    arguments: { command: "git status" },
    warnings: ["The command names a path outside the workspace."],
    state: "pending",
    scope: null,
    answered_by: null,
    answered_by_device: null,
    created_at: 1_800_000_000_000,
    expires_at: 1_800_000_900_000,
    resolved_at: null,
    ...overrides,
  };
}

export type FakeApi = Api & {
  /** Changes a task as the core would, and says so on the session log. */
  change(id: string, patch: Partial<TaskView>): void;
  followedFrom: number | null;
  stopped: boolean;
  /** What the core holds about phones. A test changes these as a phone would. */
  devices: DeviceView[];
  pairing: PairingView | null;
  listener: ListenerStatus;
  approvals: ApprovalView[];
  /** What the core holds about each task's work on phones, by task id. */
  artifacts: Record<string, ArtifactView[]>;
  ledger: Record<string, LedgerView[]>;
  progress: Record<string, ProgressView[]>;
  /** The last task asked for. */
  created: NewTask[];
};

/** A stand-in for the core that keeps tasks in memory. */
export function fakeApi(initial: TaskView[] = [], status: Partial<AppStatus> = {}): FakeApi {
  const tasks = new Map(initial.map((t) => [t.id, t]));
  let listener: ((entry: LogEntry) => void) | null = null;
  let seq = 100;
  const api: FakeApi = {
    followedFrom: null,
    stopped: false,
    devices: [],
    pairing: null,
    listener: { running: true, on_network: true, held: false, port: 47611, addresses: ["192.168.1.5"], fingerprint: "ab".repeat(32), problem: null },
    approvals: [],
    artifacts: {},
    ledger: {},
    progress: {},
    created: [],
    taskArtifacts: vi.fn(async (id: string) => api.artifacts[id] ?? []),
    taskLedger: vi.fn(async (id: string) => api.ledger[id] ?? []),
    taskProgress: vi.fn(async (id: string) => api.progress[id] ?? []),
    setPowerGroup: vi.fn(async (id: string, group: string | null) => {
      if (!api.devices.some((d) => d.id === id && !d.unpaired)) throw { code: "not_found", message: "There is no such paired device." };
      api.devices = api.devices.map((d) => (d.id === id ? { ...d, power_group: group } : d));
      return [...api.devices];
    }),
    listenerStatus: vi.fn(async () => api.listener),
    listDevices: vi.fn(async () => [...api.devices]),
    unpairDevice: vi.fn(async (id: string) => {
      if (!api.devices.some((d) => d.id === id && !d.unpaired)) throw { code: "not_found", message: "There is no such paired device." };
      api.devices = api.devices.map((d) => (d.id === id ? { ...d, unpaired: true, online: false, tier: "untrusted" as const } : d));
      return [...api.devices];
    }),
    pairingStatus: vi.fn(async () => api.pairing),
    openPairing: vi.fn(async (tier: "personal" | "worker") => {
      if (api.pairing) throw { code: "bad_request", message: "A pairing is already open. Finish or cancel it first." };
      api.pairing = {
        code: "K7M2QX9D",
        tier,
        stage: "waiting",
        expires_at: Date.now() + 300_000,
        check_string: null,
        device_id: null,
        device_name: null,
        device_model: null,
      };
      return api.pairing;
    }),
    confirmPairing: vi.fn(async () => {
      if (!api.pairing || api.pairing.stage === "waiting") throw { code: "bad_request", message: "No device has answered yet." };
      api.pairing = { ...api.pairing, stage: "confirmed" };
      return api.pairing;
    }),
    cancelPairing: vi.fn(async () => {
      if (!api.pairing) throw { code: "bad_request", message: "No pairing is open." };
      api.pairing = null;
    }),
    listApprovals: vi.fn(async () => api.approvals.filter((a) => a.state === "pending")),
    answerApproval: vi.fn(async (id: string, decision: "approve" | "deny") => {
      const found = api.approvals.find((a) => a.id === id);
      if (!found) throw { code: "not_found", message: "There is no such approval request." };
      if (found.state === "pending") {
        const answered: ApprovalView = {
          ...found,
          state: decision === "approve" ? "approved" : "denied",
          scope: "once",
          answered_by: "laptop",
          resolved_at: found.created_at + 1,
        };
        api.approvals = api.approvals.map((a) => (a.id === id ? answered : a));
        api.change(found.task_id, { state: decision === "approve" ? "running" : "failed" });
        return answered;
      }
      return found;
    }),
    status: vi.fn(async () => ({ ready: true, message: null, version: "0.1.0", fake_device: false, last_seq: 100, ...status })),
    listTasks: vi.fn(async () => [...tasks.values()]),
    getTask: vi.fn(async (id: string) => {
      const found = tasks.get(id);
      if (!found) throw { code: "not_found", message: "There is no such task." };
      return found;
    }),
    createTask: vi.fn(async (request: NewTask) => {
      api.created.push(request);
      const created = task({
        goal: request.goal,
        state: "queued",
        idempotent: request.idempotent ?? true,
        priority: request.priority ?? 0,
        sensitivity: request.worker ? "work" : "personal",
      });
      tasks.set(created.id, created);
      return { task: created, duplicate: false };
    }),
    cancelTask: vi.fn(async (id: string) => {
      const canceled = { ...tasks.get(id)!, state: "canceled" as const };
      tasks.set(id, canceled);
      return canceled;
    }),
    decide: vi.fn(async (id: string) => {
      const again = { ...tasks.get(id)!, state: "queued" as const };
      tasks.set(id, again);
      return again;
    }),
    follow: vi.fn(async (after: number, onEntry: (entry: LogEntry) => void) => {
      api.followedFrom = after;
      listener = onEntry;
      return () => {
        api.stopped = true;
        listener = null;
      };
    }),
    change(id, patch) {
      const before = tasks.get(id)!;
      tasks.set(id, { ...before, updated_at: before.updated_at + 1, ...patch });
      listener?.({ seq: ++seq, at: 0, kind: "task", task_id: id, body: { to: patch.state } });
    },
  };
  return api;
}
