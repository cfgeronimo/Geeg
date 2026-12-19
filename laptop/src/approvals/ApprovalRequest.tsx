import { useId } from "react";
import { CLASS_LABEL, shortId, when } from "../lib/labels";
import { usd } from "../lib/money";
import type { ApprovalDecision, ApprovalScope, ApprovalView, TaskView } from "../types";
import { spendAsk } from "./answer";

interface Props {
  request: ApprovalView;
  /** The task that asks, when the screen has it. */
  task?: TaskView;
  /** Names the task among the facts: on the queue it is not plain from the place. */
  showTask?: boolean;
  onOpenTask?: (id: string) => void;
  /**
   * Whether an answer can reach past this one call. A grant covers the tool calls of agent tasks
   * only, so a device's request is answered once or denied.
   */
  reach: boolean;
  busy: boolean;
  problem: string | null;
  onAnswer: (decision: ApprovalDecision, scope: ApprovalScope) => void;
}

/** What a request asks for, in one sentence. */
export function askTitle(request: ApprovalView): string {
  if (spendAsk(request)) return "This task asks to spend past a cap.";
  return request.tool_class === "side_effect" ? "This task asks to run a tool that changes things." : "This task asks to run a tool.";
}

/**
 * One approval request: what wants to run, with what, and until when; then the owner's answers.
 * The task panel and the queue of approvals both show it.
 */
export function ApprovalRequest({ request, task, showTask = false, onOpenTask, reach, busy, problem, onAnswer }: Props) {
  const runHint = useId();
  const classHint = useId();
  const spend = spendAsk(request);
  const taskClass = task?.task_class ?? null;
  const classWords = taskClass ? `class ${taskClass}` : "this task's class";

  return (
    <>
      <dl className="facts">
        {spend ? (
          <>
            <dt>This call</dt>
            <dd>May cost up to {usd(spend.estimate)}</dd>
            <dt>Today on {spend.provider}</dt>
            <dd>
              {usd(spend.spentToday)} spent of the {usd(spend.cap)} daily cap
            </dd>
            <dt>This run</dt>
            <dd>{spend.budget === null ? `${usd(spend.runCost)} spent, with no budget` : `${usd(spend.runCost)} spent of its ${usd(spend.budget)} budget`}</dd>
            {spend.model ? (
              <>
                <dt>Model</dt>
                <dd className="mono">{spend.role ? `${spend.model}, for the ${spend.role}` : spend.model}</dd>
              </>
            ) : null}
          </>
        ) : (
          <>
            <dt>Tool</dt>
            <dd className="mono">{request.tool}</dd>
            <dt>Class</dt>
            <dd>{CLASS_LABEL[request.tool_class]}</dd>
            <dt>With</dt>
            <dd>
              <pre className="mono approval-arguments">{JSON.stringify(request.arguments, null, 2)}</pre>
            </dd>
          </>
        )}
        {showTask ? (
          <>
            <dt>Task</dt>
            <dd>
              {task && onOpenTask ? (
                <button type="button" className="row-link" onClick={() => onOpenTask(task.id)}>
                  {task.goal}
                </button>
              ) : (
                (task?.goal ?? `A task (${shortId(request.task_id)})`)
              )}
            </dd>
            {task ? (
              <>
                <dt>Task class</dt>
                <dd className="mono">{task.task_class}</dd>
              </>
            ) : null}
          </>
        ) : null}
        {request.warnings.length > 0 ? (
          <>
            <dt>{spend ? "Why it asks" : "Be aware"}</dt>
            <dd>
              <ul>
                {request.warnings.map((warning) => (
                  <li key={warning}>{warning}</li>
                ))}
              </ul>
            </dd>
          </>
        ) : null}
        <dt>Answer by</dt>
        <dd>{when(request.expires_at)}. After that it counts as denied.</dd>
      </dl>
      {problem ? (
        <p className="problem" role="alert">
          {problem}
        </p>
      ) : null}
      <div className="actions wrap">
        <button type="button" className="primary" disabled={busy} onClick={() => onAnswer("approve", "once")}>
          Approve once
        </button>
        {reach ? (
          <>
            <button type="button" disabled={busy} aria-describedby={runHint} onClick={() => onAnswer("approve", "session")}>
              Approve for this run
            </button>
            <button type="button" disabled={busy} aria-describedby={classHint} onClick={() => onAnswer("approve", "task_class")}>
              Approve for this task class
            </button>
          </>
        ) : null}
        <button type="button" className="danger" disabled={busy} onClick={() => onAnswer("deny", "once")}>
          Deny
        </button>
      </div>
      {reach ? (
        <p className="field-hint">
          <span id={runHint}>
            {spend
              ? "For this run: the run's later calls may pass the cap without asking."
              : `For this run: ${request.tool} runs without asking until this run ends.`}
          </span>{" "}
          <span id={classHint}>
            {spend
              ? `For this task class: every run of ${classWords} may pass it without asking, until you withdraw the grant on the Tools page.`
              : `For this task class: every run of ${classWords} may run it without asking, until you withdraw the grant on the Tools page.`}
          </span>
        </p>
      ) : null}
    </>
  );
}
