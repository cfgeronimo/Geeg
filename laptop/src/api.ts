import { Channel, invoke } from "@tauri-apps/api/core";
import type {
  AppStatus,
  ApprovalDecision,
  ApprovalView,
  ArtifactView,
  Created,
  Decision,
  DeviceView,
  LedgerView,
  ListenerStatus,
  LogEntry,
  NewTask,
  PairTier,
  PairingView,
  ProgressView,
  TaskView,
} from "./types";

/** Everything the screen may ask the core for. Tests pass a stand-in. */
export interface Api {
  status(): Promise<AppStatus>;
  listTasks(): Promise<TaskView[]>;
  getTask(id: string): Promise<TaskView>;
  createTask(request: NewTask): Promise<Created>;
  cancelTask(id: string): Promise<TaskView>;
  decide(id: string, decision: Decision): Promise<TaskView>;
  /** The files a task made or was given. */
  taskArtifacts(id: string): Promise<ArtifactView[]>;
  /** The actions worker phones reported for a task. */
  taskLedger(id: string): Promise<LedgerView[]>;
  /** What phones reported while they ran a task, oldest first. */
  taskProgress(id: string): Promise<ProgressView[]>;
  /** Follows the session log above a number. Resolves to a function that stops following. */
  follow(after: number, onEntry: (entry: LogEntry) => void): Promise<() => void>;
  /** Where phones can reach the laptop, or why they cannot. */
  listenerStatus(): Promise<ListenerStatus>;
  listDevices(): Promise<DeviceView[]>;
  /** Unpairs a device and resolves to the devices as they are afterwards. */
  unpairDevice(id: string): Promise<DeviceView[]>;
  /** Puts a phone in a power group, or takes it out with null. Resolves to the devices. */
  setPowerGroup(id: string, group: string | null): Promise<DeviceView[]>;
  /** The open pairing, or null. */
  pairingStatus(): Promise<PairingView | null>;
  openPairing(tier: PairTier): Promise<PairingView>;
  /** The owner says that the two check strings match. */
  confirmPairing(): Promise<PairingView>;
  cancelPairing(): Promise<void>;
  /** The approval requests nobody has answered yet. */
  listApprovals(): Promise<ApprovalView[]>;
  answerApproval(id: string, decision: ApprovalDecision): Promise<ApprovalView>;
}

export const tauriApi: Api = {
  status: () => invoke<AppStatus>("app_status"),
  listTasks: () => invoke<TaskView[]>("task_list"),
  getTask: (id) => invoke<TaskView>("task_get", { id }),
  createTask: (request) => invoke<Created>("task_create", { request }),
  cancelTask: (id) => invoke<TaskView>("task_cancel", { id }),
  decide: (id, decision) => invoke<TaskView>("task_decide", { id, decision }),
  taskArtifacts: (id) => invoke<ArtifactView[]>("task_artifacts", { id }),
  taskLedger: (id) => invoke<LedgerView[]>("task_ledger", { id }),
  taskProgress: (id) => invoke<ProgressView[]>("task_progress", { id }),
  follow: async (after, onEntry) => {
    const channel = new Channel<LogEntry>();
    channel.onmessage = onEntry;
    const follower = await invoke<number>("events_follow", { after, onEntry: channel });
    return () => {
      void invoke("events_unfollow", { follower });
    };
  },
  listenerStatus: () => invoke<ListenerStatus>("listener_status"),
  listDevices: () => invoke<DeviceView[]>("device_list"),
  unpairDevice: (id) => invoke<DeviceView[]>("device_unpair", { id }),
  setPowerGroup: (id, group) => invoke<DeviceView[]>("device_set_group", { id, group }),
  pairingStatus: () => invoke<PairingView | null>("pairing_status"),
  openPairing: (tier) => invoke<PairingView>("pairing_open", { tier }),
  confirmPairing: () => invoke<PairingView>("pairing_confirm"),
  cancelPairing: () => invoke<void>("pairing_cancel"),
  listApprovals: () => invoke<ApprovalView[]>("approval_list"),
  answerApproval: (id, decision) => invoke<ApprovalView>("approval_answer", { id, decision }),
};
