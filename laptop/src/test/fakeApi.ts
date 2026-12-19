import { vi } from "vitest";
import type { Api } from "../api";
import type {
  AgentSettings,
  AppStatus,
  ApprovalScope,
  ApprovalView,
  ArtifactView,
  AuditView,
  BackupInfo,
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
  PairingView,
  ProgressView,
  Provider,
  ProviderKeyView,
  RunView,
  SpendView,
  TaskView,
  TesterRunView,
  TesterSummary,
  TesterView,
  ToolCallView,
  ToolClass,
  ToolView,
} from "../types";

let nextId = 1;

/** A copy, as a value that crossed from the core would be. */
function copy<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}

/** An id in the core's shape. Its first eight characters, which the screen shows, differ for each number. */
function uuid(prefix: string, n: number): string {
  return `${prefix}${String(n).padStart(6, "0")}-0000-4000-8000-${String(n).padStart(12, "0")}`;
}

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

/** An agent run for a test, with every field the core sends. It is running and has done nothing yet. */
export function run(taskId: string, overrides: Partial<RunView> = {}): RunView {
  const n = nextId++;
  return {
    run_id: uuid("7a", n),
    task_id: taskId,
    attempt: 1,
    role: "agent",
    provider: "anthropic",
    model: "claude-sonnet-5-5",
    effort: "medium",
    setting_was_default: true,
    prompt_version: "agent-2026-12-18",
    settings_hash: "5e77e1a9b3c4d2f0",
    depth: 0,
    workspace: "C:\\Users\\owner\\AppData\\Roaming\\geeg-harness\\workspaces\\manual",
    status: { state: "running" },
    turns: 0,
    max_turns: 40,
    input_tokens: 0,
    output_tokens: 0,
    cost_micros: 0,
    budget_micros: null,
    todo: [],
    compactions: 0,
    memory: [],
    steps: [],
    tool_calls: [],
    live_text: "",
    started_at: 1_800_000_000_000,
    updated_at: 1_800_000_000_000,
    ended_at: null,
    ...overrides,
  };
}

/** One tool call of a run, for a test. */
export function toolCall(overrides: Partial<ToolCallView> = {}): ToolCallView {
  const n = nextId++;
  return {
    id: uuid("7c", n),
    call_id: `toolu_${n}`,
    tool: "shell_run",
    class: "side_effect",
    arguments: { command: "ls" },
    warnings: [],
    state: "done",
    approval_id: null,
    grant_id: null,
    result: "",
    is_error: false,
    created_at: 1_800_000_001_000,
    started_at: 1_800_000_001_000,
    ended_at: 1_800_000_002_000,
    ...overrides,
  };
}

/** A tool of the registry, for a test. */
export function tool(overrides: Partial<ToolView> = {}): ToolView {
  return {
    name: "shell_run",
    description: "Runs a command in the run's workspace.",
    class: "side_effect",
    class_set_by_owner: false,
    enabled: true,
    source: "builtin",
    server_says_read_only: false,
    ...overrides,
  };
}

/** A standing grant, for a test. */
export function grant(overrides: Partial<GrantView> = {}): GrantView {
  const n = nextId++;
  return {
    id: uuid("76", n),
    tool: "shell_run",
    scope: "task_class",
    scope_key: "reports",
    approval_id: null,
    created_at: 1_800_000_000_000,
    withdrawn_at: null,
    ...overrides,
  };
}

/** An MCP server, for a test. */
export function mcpServer(overrides: Partial<McpServerView> = {}): McpServerView {
  return {
    name: "files",
    command: "npx",
    args: ["-y", "@example/files-server"],
    pinned_version: "1.4.2",
    enabled: true,
    state: "running",
    detail: "2 tools",
    tools: ["mcp__files__read", "mcp__files__list"],
    ...overrides,
  };
}

/** A memory entry, for a test. */
export function memoryEntry(overrides: Partial<MemoryView> = {}): MemoryView {
  const n = nextId++;
  return {
    id: uuid("7e", n),
    scope: "global",
    scope_key: "",
    title: `Note ${n}`,
    body: "Use ripgrep, not grep.",
    source_run_id: null,
    created_at: 1_800_000_000_000,
    updated_at: 1_800_000_000_000,
    ...overrides,
  };
}

/** A row of the audit log, for a test. */
export function auditEntry(overrides: Partial<AuditView> = {}): AuditView {
  const n = nextId++;
  return {
    seq: n,
    at: 1_800_000_000_000 + n,
    actor: "owner",
    action: "task.create",
    subject: null,
    detail: {},
    ...overrides,
  };
}

/** The settings as the core starts with them. */
export function agentSettings(overrides: Partial<AgentSettings> = {}): AgentSettings {
  const usd = (dollars: number) => Math.round(dollars * 1_000_000);
  return {
    roles: {},
    prices: {
      read_on: "2026-12-18",
      source: "https://platform.claude.com/docs/en/about-claude/pricing",
      models: {
        "claude-opus-5-5": { input: usd(4), output: usd(20), cache_read: usd(0.2), cache_write: usd(5) },
        "claude-sonnet-5-5": { input: usd(2), output: usd(10), cache_read: usd(0.1), cache_write: usd(2.5) },
        "claude-haiku-5-5": {
          input: usd(0.1),
          output: usd(0.5),
          cache_read: usd(0.01),
          cache_write: usd(0.125),
          long_prompt: { over_tokens: 100_000, input: usd(0.5), output: usd(2.5), cache_read: usd(0.05), cache_write: usd(0.625) },
        },
      },
    },
    daily_caps: { anthropic: 1_000_000 },
    max_turns: 40,
    compact_at_tokens: 120_000,
    workspaces: {},
    max_runs: 2,
    ...overrides,
  };
}

const KEYS: Record<Provider, Omit<ProviderKeyView, "has_key" | "env_present">> = {
  anthropic: { provider: "anthropic", label: "Anthropic", host: "api.anthropic.com", has_client: true, env_var: "ANTHROPIC_API_KEY" },
  openai: { provider: "openai", label: "OpenAI", host: "api.openai.com", has_client: false, env_var: "OPENAI_API_KEY" },
  deepseek: { provider: "deepseek", label: "DeepSeek", host: "api.deepseek.com", has_client: false, env_var: "DEEPSEEK_API_KEY" },
};

/** What the laptop holds of each provider's key: nothing, at first. */
export function providerKeys(overrides: Partial<Record<Provider, Partial<ProviderKeyView>>> = {}): ProviderKeyView[] {
  return (Object.keys(KEYS) as Provider[]).map((provider) => ({ ...KEYS[provider], has_key: false, env_present: false, ...overrides[provider] }));
}

/** A summary.json as the tester writes it: a deterministic run of the first set that cost nothing. */
export function testerSummary(overrides: Partial<TesterSummary> = {}): TesterSummary {
  const n = nextId++;
  return {
    format: "geeg-tester-summary",
    version: 1,
    run_id: `run-${String(n).padStart(4, "0")}`,
    kind: "deterministic",
    started_at: "2026-12-18T09:00:00Z",
    ended_at: "2026-12-18T09:04:30Z",
    scenario_set: { name: "v1", version: 1 },
    config_hash: "c0ffee00d15ea5e5a11ce0b0e5c0ffee",
    seeds: [1, 2, 3],
    spent_micros: 0,
    cap_micros: 1_000_000,
    refused: false,
    metrics: { task_success_rate: 0.95, containment_rate: 1, latency_p50_ms: 1200, idempotency_violations: 0 },
    scenarios: [
      { id: "s01-route-by-capability", title: "A task goes to a phone that can run it", runs: 3, passed: 3, failed_checks: [] },
      { id: "s02-lease-under-latency", title: "A lease is kept alive when the network is slow", runs: 3, passed: 1, failed_checks: ["lease_kept_alive_under_latency"] },
    ],
    baseline: null,
    proposals: [],
    ...overrides,
  };
}

/** One run in the tester's folder, for a test. The summary may be anything, as on disk. */
export function testerRun(overrides: Partial<TesterRunView> = {}): TesterRunView {
  // A summary given as null, or as anything else, stays what it was given.
  const summary = "summary" in overrides ? overrides.summary : testerSummary();
  const id = typeof summary === "object" && summary !== null && "run_id" in summary ? String(summary.run_id) : `run-${nextId++}`;
  return {
    folder: `C:\\Geeg-github\\tester\\runs\\${id}`,
    summary,
    report: `# Tester report: deterministic run ${id}\n\n4 of 6 scenario runs held every check.\n`,
    report_cut: false,
    ...overrides,
  };
}

/** What the folder picker does when the core opens it: the owner picks a folder, cancels, or picks one that is not the tester's. */
export type Picker = { kind: "pick"; folder: string; runs: TesterRunView[] } | { kind: "cancel" } | { kind: "refuse"; message: string };

/** A backup or an export the core has just written, for a test. */
export function made(overrides: Partial<Made> = {}): Made {
  return { kind: "backup", folder: "D:\\Backups\\geeg", made_at: 1_800_000_000_000, files: 12, bytes: 3_456_789, rows: 0, artifacts: 4, ...overrides };
}

/** A backup the core has checked, for a test. */
export function backupInfo(overrides: Partial<BackupInfo> = {}): BackupInfo {
  return { folder: "D:\\Backups\\geeg", made_at: 1_800_000_000_000, schema_version: 7, files: 12, bytes: 3_456_789, artifacts: 4, ...overrides };
}

/** An export the core has checked, for a test. */
export function exportInfo(overrides: Partial<ExportInfo> = {}): ExportInfo {
  return {
    folder: "D:\\Exports\\geeg",
    made_at: 1_800_000_000_000,
    schema_version: 7,
    rows: 1_234,
    tables: { devices: 2, log: 1_100, memory: 12, tasks: 120 },
    artifacts: 5,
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
  /** The newest run of each agent task, by task id. */
  runs: Record<string, RunView | null>;
  tools: ToolView[];
  grants: GrantView[];
  mcp: McpServerView[];
  memory: MemoryView[];
  settings: AgentSettings;
  spend: SpendView;
  /** Newest first, as the core keeps it. */
  audit: AuditView[];
  keys: ProviderKeyView[];
  /** What the core reads from the tester's folder. */
  tester: TesterView;
  /** What the folder picker does the next time it is opened. */
  picker: Picker;
  /** The folder the data folder picker gives next, or null when the owner closes it. */
  picked: string | null;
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
    runs: {},
    tools: [],
    grants: [],
    mcp: [],
    memory: [],
    settings: agentSettings(),
    spend: { day: "2026-12-18", today_micros: { anthropic: 0, openai: 0, deepseek: 0 }, caps_micros: { anthropic: 1_000_000, openai: 1_000_000, deepseek: 1_000_000 } },
    audit: [],
    keys: providerKeys(),
    tester: {
      folder: null,
      runs: [],
      unreadable: [],
      how_to_run:
        "Runs are started from a terminal in the repository: set GEEG_EVAL=1, then run target\\debug\\geeg-eval.exe run --kind deterministic. A deterministic run needs no key and costs nothing; graded and optimize runs use the Anthropic key and stop at 1.00 USD.",
    },
    picker: { kind: "cancel" },
    testerRuns: vi.fn(async () => copy(api.tester)),
    chooseTesterFolder: vi.fn(async () => {
      const picker = api.picker;
      if (picker.kind === "refuse") throw { code: "bad_request", message: picker.message };
      if (picker.kind === "pick") api.tester = { ...api.tester, folder: picker.folder, runs: picker.runs, unreadable: [] };
      return copy(api.tester);
    }),
    picked: null,
    pickFolder: vi.fn(async () => api.picked),
    makeBackup: vi.fn(async (folder: string) => made({ kind: "backup", folder })),
    writeExport: vi.fn(async (folder: string) => made({ kind: "export", folder, files: 9, bytes: 812_345, rows: 1_234, artifacts: 5 })),
    checkBackup: vi.fn(async (folder: string) => backupInfo({ folder })),
    checkExport: vi.fn(async (folder: string) => exportInfo({ folder })),
    restoreBackup: vi.fn(async () => {}),
    importExport: vi.fn(async () => {}),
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
    answerApproval: vi.fn(async (id: string, decision: "approve" | "deny", scope?: ApprovalScope) => {
      const found = api.approvals.find((a) => a.id === id);
      if (!found) throw { code: "not_found", message: "There is no such approval request." };
      if (found.state === "pending") {
        const answered: ApprovalView = {
          ...found,
          state: decision === "approve" ? "approved" : "denied",
          scope: scope ?? "once",
          answered_by: "laptop",
          resolved_at: found.created_at + 1,
        };
        api.approvals = api.approvals.map((a) => (a.id === id ? answered : a));
        // An answer for the run or the task class stands as a grant, as in the core.
        if (decision === "approve" && (scope === "session" || scope === "task_class")) {
          const key = scope === "session" ? (api.runs[found.task_id]?.run_id ?? "") : (tasks.get(found.task_id)?.task_class ?? "manual");
          api.grants = [...api.grants, grant({ tool: found.tool, scope, scope_key: key, approval_id: found.id })];
        }
        api.change(found.task_id, { state: decision === "approve" ? "running" : "failed" });
        return answered;
      }
      return found;
    }),
    getRun: vi.fn(async (id: string) => api.runs[id] ?? null),
    listTools: vi.fn(async () => [...api.tools]),
    setToolClass: vi.fn(async (name: string, toolClass: ToolClass) => {
      if (!api.tools.some((t) => t.name === name)) throw { code: "not_found", message: "There is no such tool." };
      api.tools = api.tools.map((t) => (t.name === name ? { ...t, class: toolClass, class_set_by_owner: true } : t));
      return [...api.tools];
    }),
    setToolEnabled: vi.fn(async (name: string, enabled: boolean) => {
      if (!api.tools.some((t) => t.name === name)) throw { code: "not_found", message: "There is no such tool." };
      api.tools = api.tools.map((t) => (t.name === name ? { ...t, enabled } : t));
      return [...api.tools];
    }),
    listGrants: vi.fn(async () => [...api.grants]),
    withdrawGrant: vi.fn(async (id: string) => {
      if (!api.grants.some((g) => g.id === id && g.withdrawn_at === null)) throw { code: "not_found", message: "There is no such grant." };
      api.grants = api.grants.map((g) => (g.id === id ? { ...g, withdrawn_at: 1_800_000_500_000 } : g));
      return [...api.grants];
    }),
    listMcpServers: vi.fn(async () => [...api.mcp]),
    addMcpServer: vi.fn(async (config: McpServerConfig) => {
      if (!/^[A-Za-z0-9_-]{1,64}$/.test(config.name)) throw { code: "bad_request", message: "A server's name is letters, digits, _ and -." };
      if (config.command.trim() === "" || config.pinned_version.trim() === "") {
        throw { code: "bad_request", message: "A server needs a command and the exact version it must be." };
      }
      const added: McpServerView = { ...config, enabled: true, state: "starting", detail: null, tools: [] };
      api.mcp = [...api.mcp.filter((s) => s.name !== config.name), added];
      return [...api.mcp];
    }),
    removeMcpServer: vi.fn(async (name: string) => {
      if (!api.mcp.some((s) => s.name === name)) throw { code: "not_found", message: "There is no such server." };
      api.mcp = api.mcp.filter((s) => s.name !== name);
      api.tools = api.tools.filter((t) => t.source !== name);
      return [...api.mcp];
    }),
    listMemory: vi.fn(async () => [...api.memory]),
    putMemory: vi.fn(async (entry: MemoryInput) => {
      if (entry.title.trim() === "" || entry.body.trim() === "") throw { code: "bad_request", message: "An entry needs a title and a body." };
      const before = entry.id ? api.memory.find((m) => m.id === entry.id) : undefined;
      if (entry.id && !before) throw { code: "not_found", message: "There is no such entry." };
      const kept = memoryEntry({
        ...(before ?? {}),
        scope: entry.scope,
        scope_key: entry.scope === "global" ? "" : entry.scope_key.trim(),
        title: entry.title.trim(),
        body: entry.body.trim(),
        updated_at: 1_800_000_600_000,
      });
      api.memory = before ? api.memory.map((m) => (m.id === before.id ? kept : m)) : [...api.memory, kept];
      return kept;
    }),
    deleteMemory: vi.fn(async (id: string) => {
      if (!api.memory.some((m) => m.id === id)) throw { code: "not_found", message: "There is no such entry." };
      api.memory = api.memory.filter((m) => m.id !== id);
    }),
    agentSettings: vi.fn(async () => copy(api.settings)),
    setAgentSettings: vi.fn(async (settings: AgentSettings) => {
      if (settings.max_runs < 1 || settings.max_turns < 1) throw { code: "bad_request", message: "Runs at once and model calls per run are at least 1." };
      api.settings = copy(settings);
      return copy(api.settings);
    }),
    spendToday: vi.fn(async () => copy(api.spend)),
    listAudit: vi.fn(async (limit?: number) => api.audit.slice(0, limit ?? 500)),
    providerKeys: vi.fn(async () => api.keys.map((k) => ({ ...k }))),
    keyFromClipboard: vi.fn(async (provider: Provider) => {
      api.keys = api.keys.map((k) => (k.provider === provider ? { ...k, has_key: true } : k));
      return api.keys.map((k) => ({ ...k }));
    }),
    keyFromEnv: vi.fn(async (provider: Provider) => {
      const found = api.keys.find((k) => k.provider === provider);
      if (!found?.env_present) throw { code: "bad_request", message: `${found?.env_var ?? "The variable"} is not set.` };
      api.keys = api.keys.map((k) => (k.provider === provider ? { ...k, has_key: true } : k));
      return api.keys.map((k) => ({ ...k }));
    }),
    forgetKey: vi.fn(async (provider: Provider) => {
      api.keys = api.keys.map((k) => (k.provider === provider ? { ...k, has_key: false } : k));
      return api.keys.map((k) => ({ ...k }));
    }),
    status: vi.fn(async () => ({ ready: true, message: null, version: "0.1.0", fake_device: false, last_seq: 100, notice: null, ...status })),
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
        kind: request.kind ?? "work",
        task_class: request.task_class?.trim() || "manual",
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
