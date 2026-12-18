import { useEffect, useRef, useState } from "react";
import type { Api } from "../api";
import { STATE_LABEL, isOpen, shortId, when } from "../lib/labels";
import { type Decision, type TaskView, messageOf } from "../types";
import { Overlay } from "../ui/Overlay";
import { ApprovalCard } from "./ApprovalCard";

interface Props {
  api: Api;
  task: TaskView;
  onChanged: (task: TaskView) => void;
  /** Called with what the core answered when an action was refused. */
  onFailure: (failure: unknown) => void;
  onClose: () => void;
}

/** One task, in a panel beside the board, with what the owner can do about it. */
export function TaskDetail({ api, task, onChanged, onFailure, onClose }: Props) {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const close = useRef<HTMLButtonElement>(null);
  // A task that came from a phone names the phone, by the name the owner knows it under.
  const [phone, setPhone] = useState<string | null>(null);
  const from = task.origin_device_id;
  useEffect(() => {
    if (!from) return;
    let live = true;
    api
      .listDevices()
      .then((devices) => {
        if (live) setPhone(devices.find((device) => device.id === from)?.name ?? null);
      })
      .catch(() => {});
    return () => {
      live = false;
    };
  }, [api, from]);

  async function act(work: () => Promise<TaskView>) {
    setBusy(true);
    setProblem(null);
    try {
      onChanged(await work());
    } catch (failure) {
      setProblem(messageOf(failure));
      onFailure(failure);
    } finally {
      setBusy(false);
      // The button that was pressed may be gone now. The focus stays inside the panel, so
      // Escape and Tab go on working.
      close.current?.focus();
    }
  }
  const decide = (decision: Decision) => act(() => api.decide(task.id, decision));

  return (
    <Overlay label="Task" className="panel" onClose={onClose}>
      <header className="panel-head">
        <span className={`state-tag state-${task.state}`}>{STATE_LABEL[task.state]}</span>
        <button type="button" className="quiet" ref={close} onClick={onClose} data-autofocus>
          Close <kbd>Esc</kbd>
        </button>
      </header>
      <p className="panel-goal">{task.goal}</p>
      {task.state === "blocked" && !task.late_result ? (
        <p className="note">
          This task must not run twice, and the laptop cannot tell whether its last try ran. You decide what happens next.
        </p>
      ) : null}
      {task.state === "blocked" && task.late_result ? (
        <div className="note">
          <p>A result came in late, after the laptop had stopped waiting for it. It says the task {task.late_result.outcome}.</p>
          <p className="late-summary">{task.late_result.summary || "It gave no summary."}</p>
          <p>Accept it if you trust it. Running the task again would run it a second time.</p>
        </div>
      ) : null}
      {task.state === "needs_approval" ? <ApprovalCard api={api} task={task} onChanged={onChanged} onFailure={onFailure} onNotice={setNotice} /> : null}
      {notice ? (
        <p className="note" role="status">
          {notice}
        </p>
      ) : null}
      {problem ? (
        <p className="problem" role="alert">
          {problem}
        </p>
      ) : null}
      <div className="actions">
        {task.state === "blocked" ? (
          <button type="button" disabled={busy} onClick={() => decide("run_again")}>
            Run again
          </button>
        ) : null}
        {task.state === "blocked" && task.late_result ? (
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
        <dt>From</dt>
        <dd>{from ? (phone ? `${phone}, the owner's phone` : `A phone (${shortId(from)})`) : "This laptop"}</dd>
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
