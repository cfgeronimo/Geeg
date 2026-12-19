import { useEffect, useState } from "react";
import type { Api } from "../api";
import { ApprovalRequest, askTitle } from "../approvals/ApprovalRequest";
import { already, answeredText, isMine, sendAnswer } from "../approvals/answer";
import { type ApprovalDecision, type ApprovalScope, type ApprovalView, type TaskView, messageOf } from "../types";

interface Props {
  api: Api;
  task: TaskView;
  onChanged: (task: TaskView) => void;
  /** Called with what the core answered when the answer was refused. */
  onFailure: (failure: unknown) => void;
  /** Called with words for the owner: when the answer came too late to count, or made a grant. */
  onNotice: (text: string) => void;
}

/**
 * What a waiting task wants to run, with the owner's answers. The same request is on the owner's
 * phone; whichever screen answers first decides, and the other then shows that. An agent task's
 * request can also be approved for the rest of its run, or for every run of its task class.
 */
export function ApprovalCard({ api, task, onChanged, onFailure, onNotice }: Props) {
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

  async function answer(decision: ApprovalDecision, scope: ApprovalScope) {
    if (!request) return;
    setBusy(true);
    setProblem(null);
    try {
      // The first answer wins, from either screen. The core answers with what is stored, which
      // is another answer when the phone was first.
      const result = await sendAnswer(api, request, decision, scope);
      if (!isMine(result, decision)) onNotice(already(result));
      else if (decision === "approve" && scope !== "once") onNotice(answeredText(request, decision, scope, task.task_class));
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
      <p className="approval-title">{askTitle(request)}</p>
      <ApprovalRequest
        request={request}
        task={task}
        reach={task.kind === "agent"}
        busy={busy}
        problem={problem}
        onAnswer={(decision, scope) => void answer(decision, scope)}
      />
    </section>
  );
}
