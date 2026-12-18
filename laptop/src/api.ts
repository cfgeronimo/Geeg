import { Channel, invoke } from "@tauri-apps/api/core";
import type { AppStatus, Created, Decision, LogEntry, NewTask, TaskView } from "./types";

/** Everything the screen may ask the core for. Tests pass a stand-in. */
export interface Api {
  status(): Promise<AppStatus>;
  listTasks(): Promise<TaskView[]>;
  getTask(id: string): Promise<TaskView>;
  createTask(request: NewTask): Promise<Created>;
  cancelTask(id: string): Promise<TaskView>;
  decide(id: string, decision: Decision): Promise<TaskView>;
  /** Follows the session log above a number. Resolves to a function that stops following. */
  follow(after: number, onEntry: (entry: LogEntry) => void): Promise<() => void>;
}

export const tauriApi: Api = {
  status: () => invoke<AppStatus>("app_status"),
  listTasks: () => invoke<TaskView[]>("task_list"),
  getTask: (id) => invoke<TaskView>("task_get", { id }),
  createTask: (request) => invoke<Created>("task_create", { request }),
  cancelTask: (id) => invoke<TaskView>("task_cancel", { id }),
  decide: (id, decision) => invoke<TaskView>("task_decide", { id, decision }),
  follow: async (after, onEntry) => {
    const channel = new Channel<LogEntry>();
    channel.onmessage = onEntry;
    const follower = await invoke<number>("events_follow", { after, onEntry: channel });
    return () => {
      void invoke("events_unfollow", { follower });
    };
  },
};
