import { useEffect, useId, useRef, useState } from "react";
import type { Api } from "../api";
import { type ApprovalDecision, type ApprovalScope, type ApprovalView, type TaskView, messageOf } from "../types";
import { ApprovalRequest, askTitle } from "./ApprovalRequest";
import { already, answeredText, isMine, sendAnswer, spendAsk } from "./answer";

interface Props {
  api: Api;
  /** How often the page asks the core again, in milliseconds. */
  pollMs: number;
  /** The tasks as the screen has them, to name the task that asks. */
  tasks: TaskView[];
  onOpenTask: (id: string) => void;
  /** Called with what the core answered when an action was refused. */
  onFailure: (failure: unknown) => void;
}

/** A request's heading: what it wants, and for which task. */
function headingOf(request: ApprovalView, task: TaskView | undefined): string {
  const what = spendAsk(request) ? "Spending past a cap" : request.tool;
  return task ? `${what}: ${task.goal}` : what;
}

function Request({
  request,
  task,
  busy,
  problem,
  onOpenTask,
  onAnswer,
}: {
  request: ApprovalView;
  task: TaskView | undefined;
  busy: boolean;
  problem: string | null;
  onOpenTask: (id: string) => void;
  onAnswer: (decision: ApprovalDecision, scope: ApprovalScope) => void;
}) {
  const headingId = useId();
  return (
    <section className="request" aria-labelledby={headingId}>
      <h3 className="request-title" id={headingId}>
        {headingOf(request, task)}
      </h3>
      <p className="approval-title">{askTitle(request)}</p>
      <ApprovalRequest
        request={request}
        task={task}
        showTask
        onOpenTask={onOpenTask}
        // A device's request (a task that is not an agent's) is answered once or denied.
        reach={task?.kind !== "work"}
        busy={busy}
        problem={problem}
        onAnswer={onAnswer}
      />
    </section>
  );
}

/** The requests that wait for the owner's answer, oldest first. The same requests are on the owner's phone. */
export function ApprovalsPage({ api, pollMs, tasks, onOpenTask, onFailure }: Props) {
  const [phase, setPhase] = useState<"loading" | "ready" | "error">("loading");
  const [error, setError] = useState("");
  const [requests, setRequests] = useState<ApprovalView[]>([]);
  const [attempt, setAttempt] = useState(0);
  const [busy, setBusy] = useState<string | null>(null);
  const [problems, setProblems] = useState<Record<string, string>>({});
  const [notice, setNotice] = useState("");
  const heading = useRef<HTMLHeadingElement>(null);
  // Answered here and not yet gone from what the core sends: a slow read must not bring one back.
  const answered = useRef(new Set<string>());

  // Requests come and go without the owner: a task asks, the phone answers, a request expires.
  useEffect(() => {
    let live = true;
    async function read() {
      try {
        const waiting = await api.listApprovals();
        if (!live) return;
        setRequests(waiting.filter((request) => !answered.current.has(request.id)));
        setPhase("ready");
      } catch (failure) {
        if (!live) return;
        setError(messageOf(failure));
        setPhase("error");
      }
    }
    void read();
    const timer = window.setInterval(read, pollMs);
    return () => {
      live = false;
      window.clearInterval(timer);
    };
  }, [api, pollMs, attempt]);

  async function answer(request: ApprovalView, decision: ApprovalDecision, scope: ApprovalScope) {
    setBusy(request.id);
    setNotice("");
    setProblems((now) => {
      const next = { ...now };
      delete next[request.id];
      return next;
    });
    try {
      const result = await sendAnswer(api, request, decision, scope);
      const task = tasks.find((candidate) => candidate.id === request.task_id);
      answered.current.add(request.id);
      setRequests((now) => now.filter((candidate) => candidate.id !== request.id));
      setNotice(isMine(result, decision) ? answeredText(request, decision, scope, task?.task_class ?? null) : already(result));
      // The request is gone, and its buttons with it. The keyboard starts again at the top of the
      // queue, never on the next request's Approve.
      heading.current?.focus();
    } catch (failure) {
      setProblems((now) => ({ ...now, [request.id]: messageOf(failure) }));
      onFailure(failure);
    } finally {
      setBusy(null);
    }
  }

  return (
    <>
      <div className="page-head">
        <div>
          <h2 className="page-title focus-target" tabIndex={-1} ref={heading}>
            Approvals
          </h2>
          <p className="page-about">Requests that wait for your answer, oldest first. Your phone shows the same ones; the first answer counts.</p>
        </div>
      </div>

      <p className="notice" role="status">
        {notice}
      </p>

      <div className="section">
        {phase === "loading" ? <p className="frame-note">Loading requests…</p> : null}
        {phase === "error" ? (
          <div className="frame-note" role="alert">
            <p className="problem-title">The requests cannot be shown.</p>
            <p>{error}</p>
            <button
              type="button"
              onClick={() => {
                setPhase("loading");
                setAttempt((n) => n + 1);
              }}
            >
              Try again
            </button>
          </div>
        ) : null}
        {phase === "ready" && requests.length === 0 ? (
          <div className="empty">
            <p className="empty-title">No request waits for an answer.</p>
            <p>When an agent task wants to run a tool that changes things, or to spend past a daily cap or its budget, it waits here until you answer.</p>
          </div>
        ) : null}
        {phase === "ready"
          ? requests.map((request) => (
              <Request
                key={request.id}
                request={request}
                task={tasks.find((candidate) => candidate.id === request.task_id)}
                busy={busy === request.id}
                problem={problems[request.id] ?? null}
                onOpenTask={onOpenTask}
                onAnswer={(decision, scope) => void answer(request, decision, scope)}
              />
            ))
          : null}
      </div>
    </>
  );
}
