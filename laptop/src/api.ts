import { Channel, invoke } from "@tauri-apps/api/core";
import type {
  AgentSettings,
  AppStatus,
  ApprovalDecision,
  ApprovalScope,
  ApprovalView,
  ArtifactView,
  AuditView,
  BackupInfo,
  Created,
  Decision,
  DeviceView,
  ExportInfo,
  GrantView,
  LedgerView,
  ListenerStatus,
  LogEntry,
  Made,
  McpServerConfig,
  McpServerView,
  MemoryInput,
  MemoryView,
  NewTask,
  PairTier,
  PairingView,
  ProgressView,
  Provider,
  ProviderKeyView,
  RunView,
  SpendView,
  TaskView,
  TesterView,
  ToolClass,
  ToolView,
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
  /** Answers a request. Without a scope the core takes it as once. */
  answerApproval(id: string, decision: ApprovalDecision, scope?: ApprovalScope): Promise<ApprovalView>;

  // Gate 5: agent runs and their tools.
  /** The newest run of an agent task, or null while it has none. */
  getRun(taskId: string): Promise<RunView | null>;
  listTools(): Promise<ToolView[]>;
  /** Sets a tool's class and resolves to the tools as they are afterwards. */
  setToolClass(name: string, toolClass: ToolClass): Promise<ToolView[]>;
  setToolEnabled(name: string, enabled: boolean): Promise<ToolView[]>;
  listGrants(): Promise<GrantView[]>;
  /** Withdraws a grant and resolves to the grants as they are afterwards. */
  withdrawGrant(id: string): Promise<GrantView[]>;
  listMcpServers(): Promise<McpServerView[]>;
  /** Adds a server, or replaces the one with its name, and starts it. */
  addMcpServer(config: McpServerConfig): Promise<McpServerView[]>;
  removeMcpServer(name: string): Promise<McpServerView[]>;
  listMemory(): Promise<MemoryView[]>;
  /** Writes a memory entry: a new one without an id, else the one with that id. */
  putMemory(entry: MemoryInput): Promise<MemoryView>;
  deleteMemory(id: string): Promise<void>;
  agentSettings(): Promise<AgentSettings>;
  setAgentSettings(settings: AgentSettings): Promise<AgentSettings>;
  spendToday(): Promise<SpendView>;
  /** The audit log, newest first. The core sends 500 rows when no limit is given. */
  listAudit(limit?: number): Promise<AuditView[]>;
  /** What the laptop holds of each provider's key. Never the key itself. */
  providerKeys(): Promise<ProviderKeyView[]>;
  /** The core reads the key from the clipboard, keeps it, and empties the clipboard. */
  keyFromClipboard(provider: Provider): Promise<ProviderKeyView[]>;
  /** The core reads the key from the provider's environment variable and keeps it. */
  keyFromEnv(provider: Provider): Promise<ProviderKeyView[]>;
  forgetKey(provider: Provider): Promise<ProviderKeyView[]>;

  // Gate 6: the tester.
  /** The tester's runs, newest first, read from its folder. */
  testerRuns(): Promise<TesterView>;
  /**
   * The core opens the system's folder picker. Resolves to the view unchanged when the owner
   * cancels; rejects with bad_request when the chosen folder is not the tester's.
   */
  chooseTesterFolder(): Promise<TesterView>;

  // Gate 7: backup, export, restore and import.
  /** The core opens the system's folder picker. Null when the owner closes it. */
  pickFolder(): Promise<string | null>;
  makeBackup(folder: string): Promise<Made>;
  writeExport(folder: string): Promise<Made>;
  /** Rejects, saying why, when the folder holds no backup this account and app can restore. */
  checkBackup(folder: string): Promise<BackupInfo>;
  /** Rejects, saying why, when the folder holds no export this app can import. */
  checkExport(folder: string): Promise<ExportInfo>;
  /** Stages the backup; the app then starts again by itself, within a second or two. */
  restoreBackup(folder: string): Promise<void>;
  /** Stages the export; the app then starts again by itself, within a second or two. */
  importExport(folder: string): Promise<void>;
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
  answerApproval: (id, decision, scope) => invoke<ApprovalView>("approval_answer", scope ? { id, decision, scope } : { id, decision }),
  getRun: (id) => invoke<RunView | null>("run_get", { id }),
  listTools: () => invoke<ToolView[]>("tools_list"),
  setToolClass: (name, toolClass) => invoke<ToolView[]>("tool_set_class", { name, class: toolClass }),
  setToolEnabled: (name, enabled) => invoke<ToolView[]>("tool_set_enabled", { name, enabled }),
  listGrants: () => invoke<GrantView[]>("grants_list"),
  withdrawGrant: (id) => invoke<GrantView[]>("grant_withdraw", { id }),
  listMcpServers: () => invoke<McpServerView[]>("mcp_list"),
  addMcpServer: (config) => invoke<McpServerView[]>("mcp_add", { config }),
  removeMcpServer: (name) => invoke<McpServerView[]>("mcp_remove", { name }),
  listMemory: () => invoke<MemoryView[]>("memory_list"),
  putMemory: (entry) => invoke<MemoryView>("memory_put", { entry }),
  deleteMemory: async (id) => {
    await invoke<null>("memory_delete", { id });
  },
  agentSettings: () => invoke<AgentSettings>("agent_settings_get"),
  setAgentSettings: (settings) => invoke<AgentSettings>("agent_settings_set", { settings }),
  spendToday: () => invoke<SpendView>("spend_today"),
  listAudit: (limit) => invoke<AuditView[]>("audit_list", limit === undefined ? {} : { limit }),
  providerKeys: () => invoke<ProviderKeyView[]>("provider_keys"),
  keyFromClipboard: (provider) => invoke<ProviderKeyView[]>("provider_key_from_clipboard", { provider }),
  keyFromEnv: (provider) => invoke<ProviderKeyView[]>("provider_key_from_env", { provider }),
  forgetKey: (provider) => invoke<ProviderKeyView[]>("provider_key_remove", { provider }),
  testerRuns: () => invoke<TesterView>("tester_runs"),
  chooseTesterFolder: () => invoke<TesterView>("tester_choose_folder"),
  pickFolder: () => invoke<string | null>("data_pick_folder"),
  makeBackup: (folder) => invoke<Made>("data_backup", { folder }),
  writeExport: (folder) => invoke<Made>("data_export", { folder }),
  checkBackup: (folder) => invoke<BackupInfo>("data_check_backup", { folder }),
  checkExport: (folder) => invoke<ExportInfo>("data_check_export", { folder }),
  restoreBackup: async (folder) => {
    await invoke<null>("data_restore", { folder });
  },
  importExport: async (folder) => {
    await invoke<null>("data_import", { folder });
  },
};
