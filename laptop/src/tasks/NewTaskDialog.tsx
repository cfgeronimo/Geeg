import { type FormEvent, type KeyboardEvent, useId, useState } from "react";
import type { Api } from "../api";
import { type TaskView, messageOf } from "../types";
import { Overlay } from "../ui/Overlay";

interface Props {
  api: Api;
  onCreated: (task: TaskView) => void;
  /** Called with what the core answered when the task was refused. */
  onFailure: (failure: unknown) => void;
  onClose: () => void;
}

/** Asks for a goal and creates the task. Enter sends it; Shift+Enter makes a new line. */
export function NewTaskDialog({ api, onCreated, onFailure, onClose }: Props) {
  const goalId = useId();
  const commandId = useId();
  const collectId = useId();
  const [goal, setGoal] = useState("");
  const [command, setCommand] = useState("");
  const [collect, setCollect] = useState("");
  const [worker, setWorker] = useState(false);
  const [once, setOnce] = useState(false);
  const [missing, setMissing] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // One key for this dialog: sending it twice creates one task.
  const [key] = useState(() => crypto.randomUUID());

  async function send() {
    if (busy) return;
    if (goal.trim() === "") {
      setMissing(true);
      return;
    }
    setBusy(true);
    setProblem(null);
    try {
      const files = collect
        .split(/[\s,]+/)
        .map((name) => name.trim())
        .filter((name) => name !== "");
      const created = await api.createTask({
        goal: goal.trim(),
        idempotency_key: key,
        idempotent: !once,
        worker,
        collect: files,
        ...(command.trim() === "" ? {} : { command: command.trim() }),
      });
      onCreated(created.task);
    } catch (failure) {
      setProblem(messageOf(failure));
      setBusy(false);
      onFailure(failure);
    }
  }

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    void send();
  }

  function onGoalKey(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      void send();
    }
  }

  return (
    <Overlay label="New task" className="dialog" onClose={onClose}>
      <form onSubmit={onSubmit} noValidate>
        <h2 className="dialog-title">New task</h2>
        <label className="field-label" htmlFor={goalId}>
          Goal
        </label>
        <textarea
          id={goalId}
          className="field"
          rows={3}
          value={goal}
          data-autofocus
          aria-invalid={missing}
          aria-describedby={`${goalId}-hint`}
          onChange={(event) => {
            setGoal(event.target.value);
            setMissing(false);
          }}
          onKeyDown={onGoalKey}
        />
        <p className={missing ? "field-error" : "field-hint"} id={`${goalId}-hint`}>
          {missing ? "Write what the task should do." : "What the task should do, in words."}
        </p>
        <label className="field-label" htmlFor={commandId}>
          Command
        </label>
        <input
          id={commandId}
          className="field mono"
          value={command}
          aria-describedby={`${commandId}-hint`}
          onChange={(event) => setCommand(event.target.value)}
        />
        <p className="field-hint" id={`${commandId}-hint`}>
          A shell command to run in the task's own folder. Leave it empty for a look at the device that changes nothing.
        </p>
        <label className="field-label" htmlFor={collectId}>
          Files to bring back
        </label>
        <input
          id={collectId}
          className="field mono"
          value={collect}
          aria-describedby={`${collectId}-hint`}
          onChange={(event) => setCollect(event.target.value)}
        />
        <p className="field-hint" id={`${collectId}-hint`}>
          Names in the task's folder, such as report.txt, separated by commas. Each comes back to this laptop.
        </p>
        <label className="check">
          <input type="checkbox" checked={worker} onChange={(event) => setWorker(event.target.checked)} />
          A worker phone may run it
        </label>
        <p className="field-hint">Without it, the task stays on this laptop's own devices: your words never reach a worker phone unless you allow it.</p>
        <label className="check">
          <input type="checkbox" checked={once} onChange={(event) => setOnce(event.target.checked)} />
          This task must not run twice
        </label>
        {problem ? (
          <p className="problem" role="alert">
            {problem}
          </p>
        ) : null}
        <div className="actions end">
          <button type="button" className="quiet" onClick={onClose}>
            Cancel
          </button>
          <button type="submit" className="primary" disabled={busy}>
            Create task
          </button>
        </div>
      </form>
    </Overlay>
  );
}
