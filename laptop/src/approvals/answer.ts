import type { Api } from "../api";
import { PROVIDER_LABEL } from "../lib/labels";
import { usd } from "../lib/money";
import { type ApprovalDecision, type ApprovalScope, type ApprovalView, PROVIDERS, type Provider } from "../types";

/**
 * Sends the owner's answer. "Once" and a denial go without a scope, which the core takes as once;
 * the run and the task class are sent by name.
 */
export function sendAnswer(api: Api, request: ApprovalView, decision: ApprovalDecision, scope: ApprovalScope): Promise<ApprovalView> {
  return decision === "approve" && scope !== "once" ? api.answerApproval(request.id, decision, scope) : api.answerApproval(request.id, decision);
}

/** Whether what the core stored is the answer this screen gave. The first answer wins, from either screen. */
export function isMine(result: ApprovalView, decision: ApprovalDecision): boolean {
  return result.answered_by === "laptop" && result.state === (decision === "approve" ? "approved" : "denied");
}

/** What had already been decided, when the owner's answer here came second. */
export function already(result: ApprovalView): string {
  if (result.state === "expired") return "This request had already expired. Your answer changed nothing.";
  const where = result.answered_by === "n30" ? "on the phone" : "on this laptop";
  return `This request was already ${result.state} ${where}. Your answer changed nothing.`;
}

/** What the owner's answer did, in words. */
export function answeredText(request: ApprovalView, decision: ApprovalDecision, scope: ApprovalScope, taskClass: string | null): string {
  const what = spendAsk(request) ? "the spending" : request.tool;
  if (decision === "deny") return `Denied ${what}.`;
  if (scope === "session") return `Approved ${what} for this run. It goes on without asking until the run ends.`;
  if (scope === "task_class") {
    return `Approved ${what} for task class ${taskClass ?? "of the task"}. It goes on without asking; withdraw the grant on the Tools page to stop that.`;
  }
  return `Approved ${what} once.`;
}

/** A request to spend past a cap: what it would cost, against what was spent. */
export interface SpendAsk {
  provider: string;
  model: string;
  role: string;
  estimate: number;
  spentToday: number;
  cap: number;
  runCost: number;
  budget: number | null;
}

/** The provider a spend request is for. Its tool is spend_<provider>, which the model cannot call. */
export function spendProvider(tool: string): Provider | null {
  if (!tool.startsWith("spend_")) return null;
  const name = tool.slice("spend_".length);
  return (PROVIDERS as readonly string[]).includes(name) ? (name as Provider) : null;
}

function amount(value: unknown): number {
  return typeof value === "number" && Number.isFinite(value) ? value : 0;
}

/** The amounts of a spend request, or null for a request to run a tool. */
export function spendAsk(request: { tool: string; arguments: unknown }): SpendAsk | null {
  const provider = spendProvider(request.tool);
  if (!provider) return null;
  const args = typeof request.arguments === "object" && request.arguments !== null ? (request.arguments as Record<string, unknown>) : {};
  return {
    provider: PROVIDER_LABEL[provider],
    model: typeof args.model === "string" ? args.model : "",
    role: typeof args.role === "string" ? args.role : "",
    estimate: amount(args.estimate_micros),
    spentToday: amount(args.spent_today_micros),
    cap: amount(args.daily_cap_micros),
    runCost: amount(args.run_cost_micros),
    budget: typeof args.budget_micros === "number" ? args.budget_micros : null,
  };
}

/** A spend request in one line: "This call up to $0.42; $0.98 of the $1.00 cap spent today." */
export function spendLine(ask: SpendAsk): string {
  const budget = ask.budget === null ? "" : ` This run has cost ${usd(ask.runCost)} of its ${usd(ask.budget)} budget.`;
  return `This call may cost up to ${usd(ask.estimate)}; ${usd(ask.spentToday)} of the ${usd(ask.cap)} daily cap for ${ask.provider} is spent.${budget}`;
}

/** The arguments of a call, as the owner reads them. */
export function argumentsText(args: unknown): string {
  if (args === null || args === undefined) return "Nothing";
  if (typeof args === "object" && Object.keys(args).length === 0) return "Nothing";
  return JSON.stringify(args, null, 2);
}
