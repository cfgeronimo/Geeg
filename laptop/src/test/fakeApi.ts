import { vi } from "vitest";
import type { Api } from "../api";
import type { AppStatus, LogEntry, NewTask, TaskView } from "../types";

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

export type FakeApi = Api & {
  /** Changes a task as the core would, and says so on the session log. */
  change(id: string, patch: Partial<TaskView>): void;
  followedFrom: number | null;
  stopped: boolean;
};

/** A stand-in for the core that keeps tasks in memory. */
export function fakeApi(initial: TaskView[] = [], status: Partial<AppStatus> = {}): FakeApi {
  const tasks = new Map(initial.map((t) => [t.id, t]));
  let listener: ((entry: LogEntry) => void) | null = null;
  let seq = 100;
  const api: FakeApi = {
    followedFrom: null,
    stopped: false,
    status: vi.fn(async () => ({ ready: true, message: null, version: "0.1.0", fake_device: false, last_seq: 100, ...status })),
    listTasks: vi.fn(async () => [...tasks.values()]),
    getTask: vi.fn(async (id: string) => {
      const found = tasks.get(id);
      if (!found) throw { code: "not_found", message: "There is no such task." };
      return found;
    }),
    createTask: vi.fn(async (request: NewTask) => {
      const created = task({ goal: request.goal, state: "queued", idempotent: request.idempotent ?? true, priority: request.priority ?? 0 });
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
