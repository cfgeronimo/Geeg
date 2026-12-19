import { useEffect, useId, useState } from "react";
import type { Api } from "../api";
import { argumentsText, spendAsk, spendLine } from "../approvals/answer";
import {
  CALL_STATE_LABEL,
  CLASS_LABEL,
  RUN_STATE_LABEL,
  clock,
  count,
  effortLabel,
  isOpen,
  memoryScopeOf,
  number,
  providerLabel,
  sentence,
  when,
} from "../lib/labels";
import { usd } from "../lib/money";
import { type RunStatus, type RunView, type StepView, type Stop, type TaskView, type ToolCallView, type Usage, messageOf } from "../types";

interface Props {
  api: Api;
  task: TaskView;
  /** How often the panel asks again while the run goes on. Never less often than once a second. */
  pollMs: number;
}

/** How much of a long result is shown before the owner asks for the whole. */
const PREVIEW = 400;

/** A long text cut to its start, with a way to read the whole of it. */
function Preview({ text, bad = false }: { text: string; bad?: boolean }) {
  const [all, setAll] = useState(false);
  const long = text.length > PREVIEW;
  return (
    <>
      <pre className={bad ? "block bad" : "block"}>{long && !all ? `${text.slice(0, PREVIEW)}…` : text}</pre>
      {long ? (
        <button type="button" className="quiet more" aria-expanded={all} onClick={() => setAll(!all)}>
          {all ? "Show less" : `Show all ${number(text.length)} characters`}
        </button>
      ) : null}
    </>
  );
}

function byModel(model: string, isDefault: boolean): string {
  return `${model}${isDefault ? " (default)" : ""}`;
}

function usageOf(usage: Usage | undefined): string {
  if (!usage) return "";
  return `${number(usage.input_tokens)} in, ${number(usage.output_tokens)} out`;
}

/** Why a reply ended, when that is worth saying. A reply that finished or asked for tools says nothing. */
function stopNote(stop: Stop | undefined): string | null {
  if (!stop) return null;
  switch (stop.kind) {
    case "max_tokens":
      return "The reply reached its token limit and was cut off.";
    case "refusal":
      return `The provider declined to answer${stop.category ? ` (${stop.category})` : ""}.${stop.explanation ? ` ${sentence(stop.explanation)}` : ""}`;
    case "context_full":
      return "The conversation no longer fits the model's context.";
    case "other":
      return stop.reason ? `The reply ended: ${sentence(stop.reason)}` : "The reply ended for a reason the provider did not give.";
    default:
      return null;
  }
}

function statusText(status: RunStatus | undefined): string {
  if (!status) return "";
  if (status.state === "failed") return `Failed: ${status.message}`;
  return status.state === "done" ? "Done." : "Running.";
}

/** One tool call on the timeline: what ran, with what, how it went, and what it gave back. */
function Call({ call }: { call: ToolCallView }) {
  const spend = spendAsk(call);
  return (
    <li className="call">
      <div className="call-head">
        <span className="mono call-tool">{call.tool}</span>
        <span className={`tag class-${call.class}`}>{CLASS_LABEL[call.class] ?? call.class}</span>
        <span className={`call-state state-${call.state}`}>{CALL_STATE_LABEL[call.state] ?? call.state}</span>
        <span className="call-time num">{clock(call.created_at)}</span>
      </div>
      {spend ? (
        <p className="call-line">{spendLine(spend)}</p>
      ) : (
        <>
          <p className="block-label">With</p>
          <pre className="block">{argumentsText(call.arguments)}</pre>
        </>
      )}
      {call.warnings.length > 0 ? (
        <ul className="call-warnings">
          {call.warnings.map((warning) => (
            <li key={warning}>{warning}</li>
          ))}
        </ul>
      ) : null}
      {call.grant_id ? <p className="cell-note">It ran without asking, under a standing grant.</p> : null}
      {call.result ? (
        <>
          <p className="block-label">{call.is_error ? "Error" : "Result"}</p>
          <Preview text={call.result} bad={call.is_error} />
        </>
      ) : null}
    </li>
  );
}

/** One step of the run: its plan, what the model said, a compaction, or its end. */
function Step({ step }: { step: StepView }) {
  const head = (kind: string, detail: string, usage?: Usage) => (
    <p className="step-head">
      <span className="step-kind">{kind}</span>
      {detail ? <span className="mono">{detail}</span> : null}
      {usage ? <span className="cell-note-inline">{usageOf(usage)}</span> : null}
      <span className="call-time num">{clock(step.at)}</span>
    </p>
  );
  switch (step.kind) {
    case "plan": {
      const todo = step.body.todo ?? [];
      return (
        <li className="step-item">
          {head("Plan", byModel(step.body.model, step.body.default), step.body.usage)}
          <p className="step-text">{todo.length > 0 ? `A todo list of ${count(todo.length, "item", "items")}.` : "No todo list."}</p>
        </li>
      );
    }
    case "model": {
      const body = step.body;
      const asked = (body.tool_calls ?? []).map((call) => call.name);
      const note = stopNote(body.stop);
      return (
        <li className="step-item">
          {head(`Turn ${body.turn}`, body.model, body.usage)}
          {body.text ? <p className="step-text">{body.text}</p> : null}
          {(body.thinking ?? []).length > 0 ? (
            <details className="thinking">
              <summary>Thinking</summary>
              {body.thinking.map((text, index) => (
                <p className="step-text" key={index}>
                  {text}
                </p>
              ))}
            </details>
          ) : null}
          {asked.length > 0 ? <p className="cell-note">Asked to run: {asked.join(", ")}</p> : null}
          {note ? <p className="step-note">{note}</p> : null}
        </li>
      );
    }
    case "compaction":
      return (
        <li className="step-item">
          {head("Compaction", byModel(step.body.model, step.body.default), step.body.usage)}
          <p className="cell-note">It replaced {count(step.body.replaced_messages, "message", "messages")} with this summary:</p>
          <p className="step-text">{step.body.summary}</p>
        </li>
      );
    case "end":
      return (
        <li className="step-item">
          {head("End", "")}
          <p className="step-text">{statusText(step.body.status)}</p>
        </li>
      );
    default:
      return null;
  }
}

function RunBody({ run }: { run: RunView }) {
  const todoId = useId();
  const callsId = useId();
  const stepsId = useId();
  const memoryId = useId();
  const status = run.status;
  // The timeline shows the tool calls; the steps show what the models said.
  const steps = run.steps.filter((step) => step.kind !== "tool" && step.kind !== "tools");
  return (
    <>
      {status.state === "failed" ? (
        <div className="problem run-failed">
          <p>The run failed: {status.message}</p>
          <p className="mono">
            {status.code}
            {status.retryable ? ", which may pass if the task runs again" : ""}
          </p>
        </div>
      ) : null}
      {status.state === "done" ? (
        <>
          <h4 className="section-title">Result</h4>
          <p className="late-summary">{status.summary || "The agent gave no summary."}</p>
        </>
      ) : null}
      <dl className="facts">
        <dt>Model</dt>
        <dd>{`${byModel(run.model, run.setting_was_default)}, ${providerLabel(run.provider)}`}</dd>
        <dt>Effort</dt>
        <dd>{effortLabel(run.effort)}</dd>
        <dt>Model calls</dt>
        <dd>{`${number(run.turns)} of ${number(run.max_turns)}`}</dd>
        <dt>Tokens</dt>
        <dd>{`${number(run.input_tokens)} in, ${number(run.output_tokens)} out`}</dd>
        <dt>Cost</dt>
        <dd>{run.budget_micros === null ? `${usd(run.cost_micros)}, with no budget` : `${usd(run.cost_micros)} of ${usd(run.budget_micros)}`}</dd>
        {run.compactions > 0 ? (
          <>
            <dt>Compactions</dt>
            <dd>{number(run.compactions)}</dd>
          </>
        ) : null}
        {run.role === "subagent" ? (
          <>
            <dt>Role</dt>
            <dd>{`A subagent, ${run.depth} below the task the owner gave`}</dd>
          </>
        ) : null}
        <dt>Workspace</dt>
        <dd className="mono">{run.workspace}</dd>
        <dt>Started</dt>
        <dd>{when(run.started_at)}</dd>
        {run.ended_at ? (
          <>
            <dt>Ended</dt>
            <dd>{when(run.ended_at)}</dd>
          </>
        ) : null}
        <dt>Try</dt>
        <dd>{run.attempt}</dd>
        <dt>Prompt</dt>
        <dd className="mono">{`${run.prompt_version}, settings ${run.settings_hash.slice(0, 8)}`}</dd>
      </dl>

      {status.state === "running" && run.live_text ? (
        <>
          <h4 className="section-title">Writing now</h4>
          <pre className="output live-text">{run.live_text}</pre>
        </>
      ) : null}

      <h4 className="section-title" id={todoId}>
        Todo
      </h4>
      {run.todo.length === 0 ? (
        <p className="field-hint">No todo list yet.</p>
      ) : (
        <ol className="todo" aria-labelledby={todoId}>
          {run.todo.map((item, index) => (
            <li key={index} className={item.done ? "todo-item done" : "todo-item"}>
              <span className="todo-box" aria-hidden="true" />
              <span className="hidden">{item.done ? "Done: " : "To do: "}</span>
              <span className="todo-text">{item.text}</span>
            </li>
          ))}
        </ol>
      )}

      <h4 className="section-title" id={callsId}>
        Tool calls
      </h4>
      {run.tool_calls.length === 0 ? (
        <p className="field-hint">No tool call yet.</p>
      ) : (
        <ol className="timeline" aria-labelledby={callsId}>
          {run.tool_calls.map((call) => (
            <Call key={call.id} call={call} />
          ))}
        </ol>
      )}

      <h4 className="section-title" id={stepsId}>
        Steps
      </h4>
      {steps.length === 0 ? (
        <p className="field-hint">No step yet.</p>
      ) : (
        <ol className="step-list" aria-labelledby={stepsId}>
          {steps.map((step) => (
            <Step key={step.step} step={step} />
          ))}
        </ol>
      )}

      <h4 className="section-title" id={memoryId}>
        Memory it was given
      </h4>
      {run.memory.length === 0 ? (
        <p className="field-hint">None. Notes for runs are kept on the Settings page.</p>
      ) : (
        <ul className="memory-given" aria-labelledby={memoryId}>
          {run.memory.map((entry) => (
            <li key={entry.id}>
              <span className="memory-title">{entry.title}</span> <span className="cell-note-inline">{memoryScopeOf(entry.scope, entry.scope_key)}</span>
              <p className="memory-body">{entry.body}</p>
            </li>
          ))}
        </ul>
      )}
    </>
  );
}

/**
 * The newest run of an agent task, in the task panel: its model and what it cost, its todo list,
 * every tool call, the steps, and the memory it was given. While the run goes on the panel asks
 * again about once a second, and shows the reply as it arrives.
 */
export function AgentRun({ api, task, pollMs }: Props) {
  const [run, setRun] = useState<RunView | null>(null);
  const [phase, setPhase] = useState<"loading" | "ready" | "error">("loading");
  const [problem, setProblem] = useState<string | null>(null);
  const every = Math.min(pollMs, 1000);
  // Asked again while the run goes on, and while the task waits for its run to start.
  const live = run ? run.status.state === "running" : isOpen(task);

  useEffect(() => {
    let alive = true;
    let timer: number | undefined;
    async function read() {
      try {
        const now = await api.getRun(task.id);
        if (!alive) return;
        setRun(now);
        setProblem(null);
        setPhase("ready");
      } catch (failure) {
        if (!alive) return;
        setProblem(messageOf(failure));
        setPhase((before) => (before === "loading" ? "error" : before));
      }
      // The next question waits for the answer to this one, so a slow core is not asked twice.
      if (alive && live) timer = window.setTimeout(read, every);
    }
    void read();
    return () => {
      alive = false;
      window.clearTimeout(timer);
    };
  }, [api, task.id, task.updated_at, live, every]);

  return (
    <section className="run" aria-label="Agent run">
      <div className="run-head">
        <h3 className="section-title">Agent run</h3>
        {run ? <span className={`run-state run-${run.status.state}`}>{RUN_STATE_LABEL[run.status.state]}</span> : null}
      </div>
      {phase === "loading" ? <p className="field-hint">Loading the run…</p> : null}
      {phase === "error" ? (
        <p className="problem" role="alert">
          The run cannot be shown. {problem}
        </p>
      ) : null}
      {phase === "ready" && !run ? <p className="field-hint">{isOpen(task) ? "The run has not started yet." : "This task has no run."}</p> : null}
      {phase === "ready" && problem ? <p className="field-hint">The run could not be read again: {problem}</p> : null}
      {run ? <RunBody run={run} /> : null}
    </section>
  );
}
