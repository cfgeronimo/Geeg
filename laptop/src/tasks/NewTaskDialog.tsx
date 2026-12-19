import { type FormEvent, type KeyboardEvent, useId, useRef, useState } from "react";
import type { Api } from "../api";
import { taskClassProblem, wholeOf } from "../lib/labels";
import { dollarsOf } from "../lib/money";
import { type NewTask, type TaskView, messageOf } from "../types";
import { Overlay } from "../ui/Overlay";

interface Props {
  api: Api;
  onCreated: (task: TaskView) => void;
  /** Called with what the core answered when the task was refused. */
  onFailure: (failure: unknown) => void;
  onClose: () => void;
}

type Kind = "work" | "agent";

function budgetProblem(text: string): string | null {
  if (text.trim() === "") return null;
  const dollars = dollarsOf(text);
  return dollars !== null && dollars > 0 ? null : "Write an amount in dollars above zero, such as 2.50.";
}

function turnsProblem(text: string): string | null {
  if (text.trim() === "") return null;
  return wholeOf(text, 1) === null ? "Write a whole number, 1 or more." : null;
}

/**
 * Asks for a goal and creates the task: a command for a device, or a goal for the agent, which
 * plans the steps itself. Enter in the goal sends it; Shift+Enter makes a new line.
 */
export function NewTaskDialog({ api, onCreated, onFailure, onClose }: Props) {
  const goalId = useId();
  const commandId = useId();
  const collectId = useId();
  const classId = useId();
  const budgetId = useId();
  const turnsId = useId();
  const [kind, setKind] = useState<Kind>("work");
  const [goal, setGoal] = useState("");
  const [command, setCommand] = useState("");
  const [collect, setCollect] = useState("");
  const [worker, setWorker] = useState(false);
  const [once, setOnce] = useState(false);
  const [taskClass, setTaskClass] = useState("");
  const [budget, setBudget] = useState("");
  const [turns, setTurns] = useState("");
  const [classError, setClassError] = useState<string | null>(null);
  const [budgetError, setBudgetError] = useState<string | null>(null);
  const [turnsError, setTurnsError] = useState<string | null>(null);
  const [missing, setMissing] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // One key for this dialog: sending it twice creates one task.
  const [key] = useState(() => crypto.randomUUID());
  const goalField = useRef<HTMLTextAreaElement>(null);
  const classField = useRef<HTMLInputElement>(null);
  const budgetField = useRef<HTMLInputElement>(null);
  const turnsField = useRef<HTMLInputElement>(null);

  /** The agent task as the core takes it, or null when a field is wrong; the first wrong field then has the focus. */
  function agentRequest(): NewTask | null {
    const wrongClass = taskClassProblem(taskClass);
    const wrongBudget = budgetProblem(budget);
    const wrongTurns = turnsProblem(turns);
    setClassError(wrongClass);
    setBudgetError(wrongBudget);
    setTurnsError(wrongTurns);
    const first = wrongClass ? classField : wrongBudget ? budgetField : wrongTurns ? turnsField : null;
    if (first) {
      first.current?.focus();
      return null;
    }
    const dollars = dollarsOf(budget);
    const calls = wholeOf(turns, 1);
    return {
      goal: goal.trim(),
      idempotency_key: key,
      kind: "agent",
      ...(taskClass.trim() === "" ? {} : { task_class: taskClass.trim() }),
      ...(dollars === null ? {} : { budget_usd: dollars }),
      ...(calls === null ? {} : { max_turns: calls }),
    };
  }

  function workRequest(): NewTask {
    const files = collect
      .split(/[\s,]+/)
      .map((name) => name.trim())
      .filter((name) => name !== "");
    return {
      goal: goal.trim(),
      idempotency_key: key,
      idempotent: !once,
      worker,
      collect: files,
      ...(command.trim() === "" ? {} : { command: command.trim() }),
    };
  }

  async function send() {
    if (busy) return;
    if (goal.trim() === "") {
      setMissing(true);
      goalField.current?.focus();
      return;
    }
    const request = kind === "agent" ? agentRequest() : workRequest();
    if (!request) return;
    setBusy(true);
    setProblem(null);
    try {
      const created = await api.createTask(request);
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
        <fieldset className="kind-choice">
          <legend className="field-label">Kind of task</legend>
          <div className="views">
            <label className={kind === "work" ? "view on" : "view"}>
              <input type="radio" name={`${goalId}-kind`} checked={kind === "work"} onChange={() => setKind("work")} />
              A command for a device
            </label>
            <label className={kind === "agent" ? "view on" : "view"}>
              <input type="radio" name={`${goalId}-kind`} checked={kind === "agent"} onChange={() => setKind("agent")} />
              An agent task
            </label>
          </div>
        </fieldset>
        <label className="field-label" htmlFor={goalId}>
          Goal
        </label>
        <textarea
          id={goalId}
          ref={goalField}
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
          {missing
            ? "Write what the task should do."
            : kind === "agent"
              ? "What the agent should get done. It plans the steps, and asks you before anything that changes things."
              : "What the task should do, in words."}
        </p>

        {kind === "work" ? (
          <>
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
          </>
        ) : (
          <>
            <label className="field-label" htmlFor={classId}>
              Task class
            </label>
            <input
              id={classId}
              ref={classField}
              className="field mono"
              value={taskClass}
              spellCheck={false}
              aria-invalid={classError !== null}
              aria-describedby={`${classId}-hint`}
              onChange={(event) => {
                setTaskClass(event.target.value);
                setClassError(null);
              }}
              onBlur={() => setClassError(taskClassProblem(taskClass))}
            />
            <p className={classError ? "field-error" : "field-hint"} id={`${classId}-hint`}>
              {classError ?? "Runs of one class share a folder, memory and grants, such as reports. Leave it empty for manual."}
            </p>
            <div className="field-row">
              <div>
                <label className="field-label" htmlFor={budgetId}>
                  Budget in US dollars
                </label>
                <input
                  id={budgetId}
                  ref={budgetField}
                  className="field"
                  inputMode="decimal"
                  value={budget}
                  aria-invalid={budgetError !== null}
                  aria-describedby={`${budgetId}-hint`}
                  onChange={(event) => {
                    setBudget(event.target.value);
                    setBudgetError(null);
                  }}
                  onBlur={() => setBudgetError(budgetProblem(budget))}
                />
                <p className={budgetError ? "field-error" : "field-hint"} id={`${budgetId}-hint`}>
                  {budgetError ?? "What it may spend before you are asked, such as 2.50. Leave it empty for none; the daily cap still holds."}
                </p>
              </div>
              <div>
                <label className="field-label" htmlFor={turnsId}>
                  Most model calls
                </label>
                <input
                  id={turnsId}
                  ref={turnsField}
                  className="field"
                  inputMode="numeric"
                  value={turns}
                  aria-invalid={turnsError !== null}
                  aria-describedby={`${turnsId}-hint`}
                  onChange={(event) => {
                    setTurns(event.target.value);
                    setTurnsError(null);
                  }}
                  onBlur={() => setTurnsError(turnsProblem(turns))}
                />
                <p className={turnsError ? "field-error" : "field-hint"} id={`${turnsId}-hint`}>
                  {turnsError ?? "Leave it empty for the number in Settings."}
                </p>
              </div>
            </div>
          </>
        )}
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
