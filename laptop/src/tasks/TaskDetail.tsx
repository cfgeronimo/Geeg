import { useState } from "react";
import type { Api } from "../api";
import { STATE_LABEL, isOpen, when } from "../lib/labels";
import { type Decision, type TaskView, messageOf } from "../types";
import { Overlay } from "../ui/Overlay";

interface Props {
  api: Api;
  task: TaskView;
  onChanged: (task: TaskView) => void;
  onClose: () => void;
}

/** One task, in a panel beside the board, with what the owner can do about it. */
export function TaskDetail({ api, task, onChanged, onClose }: Props) {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  async function act(work: () => Promise<TaskView>) {
    setBusy(true);
    setProblem(null);
    try {
      onChanged(await work());
    } catch (failure) {
      setProblem(messageOf(failure));
    } finally {
      setBusy(false);
    }
  }
  const decide = (decision: Decision) => act(() => api.decide(task.id, decision));

  return (
    <Overlay label="Task" className="panel" onClose={onClose}>
      <header className="panel-head">
        <span className={`state-tag state-${task.state}`}>{STATE_LABEL[task.state]}</span>
        <button type="button" className="quiet" onClick={onClose}>
          Close <kbd>Esc</kbd>
        </button>
      </header>
      <p className="panel-goal">{task.goal}</p>
      {task.state === "blocked" ? (
        <p className="note">
          This task must not run twice, and the laptop cannot tell whether its last try ran. You decide what happens next.
        </p>
      ) : null}
      {problem ? (
        <p className="problem" role="alert">
          {problem}
        </p>
      ) : null}
      <div className="actions">
        {task.state === "blocked" ? (
          <button type="button" disabled={busy} onClick={() => decide("run_again")} data-autofocus>
            Run again
          </button>
        ) : null}
        {task.state === "blocked" && task.has_late_result ? (
          <button type="button" disabled={busy} onClick={() => decide("accept_late_result")}>
            Accept late result
          </button>
        ) : null}
        {isOpen(task) ? (
          <button type="button" className="danger" disabled={busy} onClick={() => act(() => api.cancelTask(task.id))}>
            Cancel task
          </button>
        ) : null}
      </div>
      <dl className="facts">
        {task.error ? (
          <>
            <dt>Last error</dt>
            <dd>
              <span className="mono">{task.error.code}</span>
              <br />
              <span>{task.error.message}</span>
            </dd>
          </>
        ) : null}
        {task.summary ? (
          <>
            <dt>Result</dt>
            <dd>{task.summary}</dd>
          </>
        ) : null}
        <dt>Tries</dt>
        <dd>
          {task.tries} started, {task.attempt} offered
        </dd>
        {task.retry_at ? (
          <>
            <dt>Next try</dt>
            <dd>{when(task.retry_at)}</dd>
          </>
        ) : null}
        <dt>Device</dt>
        <dd className="mono">{task.device_id ?? "none"}</dd>
        <dt>Runs twice safely</dt>
        <dd>{task.idempotent ? "Yes" : "No: it must not run twice"}</dd>
        <dt>Priority</dt>
        <dd>{task.priority}</dd>
        <dt>Kind</dt>
        <dd>{task.kind}</dd>
        <dt>Class</dt>
        <dd>{task.task_class}</dd>
        <dt>Sensitivity</dt>
        <dd>{task.sensitivity}</dd>
        <dt>Created</dt>
        <dd>{when(task.created_at)}</dd>
        <dt>Changed</dt>
        <dd>{when(task.updated_at)}</dd>
        <dt>Id</dt>
        <dd className="mono">{task.id}</dd>
      </dl>
    </Overlay>
  );
}
