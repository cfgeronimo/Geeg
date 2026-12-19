import { useEffect, useRef, useState } from "react";
import type { Api } from "../api";
import { STATE_LABEL, isOpen, shortId, sizeOf, when } from "../lib/labels";
import { type ArtifactView, type Decision, type DeviceView, type LedgerView, type ProgressView, type TaskView, messageOf } from "../types";
import { Overlay } from "../ui/Overlay";
import { AgentRun } from "./AgentRun";
import { ApprovalCard } from "./ApprovalCard";

interface Props {
  api: Api;
  task: TaskView;
  onChanged: (task: TaskView) => void;
  /** Called with what the core answered when an action was refused. */
  onFailure: (failure: unknown) => void;
  onClose: () => void;
  /** How often an agent task's run is asked again while it goes on, in milliseconds. At most a second. */
  pollMs?: number;
}

/** The device that holds a task, by the name the owner knows it under. */
function holderOf(id: string | null, devices: DeviceView[]): string {
  if (!id) return "None";
  const device = devices.find((candidate) => candidate.id === id);
  if (!device) return `A device (${shortId(id)})`;
  return device.tier === "worker" ? `${device.name}, a worker phone` : `${device.name}, your phone`;
}

/** One task, in a panel beside the board, with what the owner can do about it. */
export function TaskDetail({ api, task, onChanged, onFailure, onClose, pollMs = 1000 }: Props) {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const close = useRef<HTMLButtonElement>(null);
  // Phones are named by the names the owner knows them under: the one a task came from, and the
  // one that runs it.
  const [devices, setDevices] = useState<DeviceView[]>([]);
  const from = task.origin_device_id;
  const holder = task.device_id;
  useEffect(() => {
    if (!from && !holder) return;
    let live = true;
    api
      .listDevices()
      .then((found) => {
        if (live) setDevices(found);
      })
      .catch(() => {});
    return () => {
      live = false;
    };
  }, [api, from, holder]);
  const phone = from ? (devices.find((device) => device.id === from)?.name ?? null) : null;

  // What a phone did with the task: its files, the actions it reported, and its output so far.
  // Asked again when the task changes, and every two seconds while a phone holds it.
  const [artifacts, setArtifacts] = useState<ArtifactView[]>([]);
  const [ledger, setLedger] = useState<LedgerView[]>([]);
  const [progress, setProgress] = useState<ProgressView[]>([]);
  const working = task.state === "assigned" || task.state === "running";
  useEffect(() => {
    if (task.kind !== "work") return;
    let live = true;
    async function read() {
      try {
        const [files, actions, reports] = await Promise.all([api.taskArtifacts(task.id), api.taskLedger(task.id), api.taskProgress(task.id)]);
        if (!live) return;
        setArtifacts(files);
        setLedger(actions);
        setProgress(reports);
      } catch {
        // The panel shows what it has; the next change asks again.
      }
    }
    void read();
    const timer = working ? window.setInterval(read, 2_000) : undefined;
    return () => {
      live = false;
      if (timer !== undefined) window.clearInterval(timer);
    };
  }, [api, task.id, task.kind, task.updated_at, working]);
  const output = [...progress].reverse().find((report) => report.output)?.output ?? null;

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
    <Overlay label="Task" className={task.kind === "agent" ? "panel panel-wide" : "panel"} onClose={onClose}>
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
      {task.kind === "work" ? (
        <section className="work" aria-label="Work on a phone">
          {output ? (
            <>
              <h3 className="section-title">Output so far</h3>
              <pre className="output" aria-label="Output so far">
                {output}
              </pre>
            </>
          ) : null}
          <h3 className="section-title">Files</h3>
          {artifacts.length === 0 ? (
            <p className="field-hint">No file has come back yet.</p>
          ) : (
            <table className="tasks compact" aria-label="Files">
              <thead>
                <tr>
                  <th scope="col">Name</th>
                  <th scope="col">Size</th>
                  <th scope="col">SHA-256</th>
                  <th scope="col">Try</th>
                </tr>
              </thead>
              <tbody>
                {artifacts.map((artifact) => (
                  <tr key={`${artifact.attempt}-${artifact.role}-${artifact.name}`}>
                    <td className="mono">{artifact.name}</td>
                    <td className="num">{sizeOf(artifact.size_bytes)}</td>
                    <td className="mono" title={artifact.sha256}>
                      {artifact.sha256.slice(0, 12)}
                    </td>
                    <td className="num">{artifact.attempt}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          {ledger.length > 0 ? (
            <>
              <h3 className="section-title">Actions on the phone</h3>
              <table className="tasks compact" aria-label="Actions on the phone">
                <thead>
                  <tr>
                    <th scope="col">No.</th>
                    <th scope="col">Action</th>
                    <th scope="col">On</th>
                    <th scope="col">Took</th>
                    <th scope="col">Worked</th>
                  </tr>
                </thead>
                <tbody>
                  {ledger.map((entry) => (
                    <tr key={`${entry.device_id}-${entry.seq}`}>
                      <td className="num">{entry.seq}</td>
                      <td className="mono">{entry.action}</td>
                      <td className="mono">{entry.target}</td>
                      <td className="num">{`${entry.duration_ms} ms`}</td>
                      <td>{entry.ok ? "Yes" : "No"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </>
          ) : null}
        </section>
      ) : null}
      {task.kind === "agent" ? <AgentRun api={api} task={task} pollMs={pollMs} /> : null}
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
        <dd>{holderOf(holder, devices)}</dd>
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
