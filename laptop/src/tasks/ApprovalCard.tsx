import { useEffect, useState } from "react";
import type { Api } from "../api";
import { when } from "../lib/labels";
import { type ApprovalDecision, type ApprovalView, type TaskView, messageOf } from "../types";

interface Props {
  api: Api;
  task: TaskView;
  onChanged: (task: TaskView) => void;
  /** Called with what the core answered when the answer was refused. */
  onFailure: (failure: unknown) => void;
}

/**
 * What a waiting task wants to run, with the owner's two answers. The same request is on the
 * owner's phone; whichever screen answers first decides, and the other then shows that.
 */
export function ApprovalCard({ api, task, onChanged, onFailure }: Props) {
  const [request, setRequest] = useState<ApprovalView | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    api
      .listApprovals()
      .then((waiting) => {
        if (live) setRequest(waiting.find((approval) => approval.task_id === task.id) ?? null);
      })
      .catch((failure: unknown) => {
        if (live) setProblem(messageOf(failure));
      });
    return () => {
      live = false;
    };
  }, [api, task.id, task.updated_at]);

  async function answer(decision: ApprovalDecision) {
    if (!request) return;
    setBusy(true);
    setProblem(null);
    try {
      await api.answerApproval(request.id, decision);
      onChanged(await api.getTask(task.id));
    } catch (failure) {
      setProblem(messageOf(failure));
      onFailure(failure);
    } finally {
      setBusy(false);
    }
  }

  if (!request) {
    return problem ? (
      <p className="problem" role="alert">
        {problem}
      </p>
    ) : null;
  }
  return (
    <section className="note approval" aria-label="Approval request">
      <p className="approval-title">This task asks to run a tool that changes things.</p>
      <dl className="facts">
        <dt>Tool</dt>
        <dd className="mono">{request.tool}</dd>
        <dt>With</dt>
        <dd>
          <pre className="mono approval-arguments">{JSON.stringify(request.arguments, null, 2)}</pre>
        </dd>
        {request.warnings.length > 0 ? (
          <>
            <dt>Be aware</dt>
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
      <div className="actions">
        <button type="button" className="primary" disabled={busy} onClick={() => void answer("approve")}>
          Approve once
        </button>
        <button type="button" className="danger" disabled={busy} onClick={() => void answer("deny")}>
          Deny
        </button>
      </div>
    </section>
  );
}
