import { useId } from "react";
import { type RunSummary, changeText, costText, metricText, readSummary, runTitle, setText, timeText } from "../lib/tester";
import type { TesterRunView } from "../types";
import { Overlay } from "../ui/Overlay";

interface Props {
  run: TesterRunView;
  onClose: () => void;
}

/** What the optimizer's paired comparison can decide about a proposal. */
const VERDICTS: ReadonlySet<string> = new Set(["recommended", "rejected", "refused"]);

/** A diff as text, each line marked by what it does. It is never read as HTML. */
function Diff({ diff }: { diff: string }) {
  const lines = diff.replace(/\n$/, "").split("\n");
  return (
    <pre className="block diff">
      {lines.map((line, index) => {
        const kind = line.startsWith("+++") || line.startsWith("---") || line.startsWith("@@") ? "diff-head" : line.startsWith("+") ? "diff-add" : line.startsWith("-") ? "diff-del" : "";
        return (
          <span key={index} className={kind || undefined}>
            {line}
            {index < lines.length - 1 ? "\n" : ""}
          </span>
        );
      })}
    </pre>
  );
}

function Metrics({ summary }: { summary: RunSummary }) {
  const labelId = useId();
  const baseline = summary.baseline;
  const names = [...(summary.metrics ?? []).map(([name]) => name)];
  // A metric only the baseline counted is shown too, against nothing in this run.
  for (const name of baseline?.keys() ?? []) if (!names.includes(name)) names.push(name);
  const values = new Map(summary.metrics ?? []);
  return (
    <>
      <h3 className="section-title" id={labelId}>
        Metrics
      </h3>
      {baseline === null ? <p className="field-hint">This run has no baseline to compare with: only an optimize run measures one.</p> : null}
      {names.length === 0 ? (
        <p className="field-hint">This run counted no metrics.</p>
      ) : (
        <table className="tasks compact" aria-labelledby={labelId}>
          <thead>
            <tr>
              <th scope="col">Metric</th>
              <th scope="col">This run</th>
              {baseline ? <th scope="col">Baseline</th> : null}
              {baseline ? <th scope="col">Change</th> : null}
            </tr>
          </thead>
          <tbody>
            {names.map((name) => (
              <tr key={name}>
                <td className="mono">{name}</td>
                <td className="num">{metricText(name, values.get(name))}</td>
                {baseline ? <td className="num">{metricText(name, baseline.get(name))}</td> : null}
                {baseline ? <td className="num">{changeText(name, values.get(name), baseline.get(name))}</td> : null}
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </>
  );
}

function Scenarios({ summary }: { summary: RunSummary }) {
  const labelId = useId();
  const rows = summary.scenarios ?? [];
  return (
    <>
      <h3 className="section-title" id={labelId}>
        Scenarios
      </h3>
      {rows.length === 0 ? (
        <p className="field-hint">{summary.scenarios === null ? "The summary records no scenarios." : "This run played no scenario."}</p>
      ) : (
        <table className="tasks compact" aria-labelledby={labelId}>
          <thead>
            <tr>
              <th scope="col">Scenario</th>
              <th scope="col">Title</th>
              <th scope="col">Passed</th>
              <th scope="col">Failed checks</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row, index) => (
              <tr key={`${row.id}-${index}`}>
                <td className="mono">{row.id || "Not recorded"}</td>
                <td className="wrap">{row.title}</td>
                <td className="num">{row.passed === null || row.runs === null ? "Not recorded" : `${row.passed} of ${row.runs}`}</td>
                <td className="mono wrap">{row.failedChecks.length > 0 ? row.failedChecks.join(", ") : "None"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </>
  );
}

function Proposals({ summary }: { summary: RunSummary }) {
  const labelId = useId();
  return (
    <>
      <h3 className="section-title" id={labelId}>
        Proposals
      </h3>
      {summary.proposals.length === 0 ? (
        <p className="field-hint">This run made no proposals.</p>
      ) : (
        <>
          <p className="note proposals-note">Proposals change configuration only. Nothing here applies them: you apply one by hand.</p>
          <ol className="proposals" aria-labelledby={labelId}>
            {summary.proposals.map((proposal, index) => (
              <li key={index} className="proposal">
                <div className="proposal-head">
                  <h4 className="proposal-title">{proposal.title}</h4>
                  {proposal.verdict ? <span className={VERDICTS.has(proposal.verdict) ? `tag verdict-${proposal.verdict}` : "tag"}>{proposal.verdict}</span> : null}
                </div>
                <dl className="facts proposal-facts">
                  <dt>Reason</dt>
                  <dd>{proposal.reason || "None given"}</dd>
                  <dt>Risk</dt>
                  <dd>{proposal.risk || "None given"}</dd>
                  {proposal.reasons.length > 0 ? (
                    <>
                      <dt>Decided because</dt>
                      <dd>{proposal.reasons.join("; ")}</dd>
                    </>
                  ) : null}
                </dl>
                {proposal.diff ? <Diff diff={proposal.diff} /> : <p className="field-hint">It has no diff.</p>}
              </li>
            ))}
          </ol>
        </>
      )}
    </>
  );
}

/**
 * One tester run, in a panel beside the list: its configuration and seeds, its metrics against the
 * baseline, each scenario, the proposals, and the start of its report. All of it is text.
 */
export function TesterRunDetail({ run, onClose }: Props) {
  const summary = readSummary(run.summary);
  const title = `${runTitle(summary)}, ${timeText(summary.startedAt)}`;
  return (
    <Overlay label={title} className="panel panel-wide" onClose={onClose}>
      <header className="panel-head">
        <h2 className="run-heading">{title}</h2>
        <button type="button" className="quiet" onClick={onClose} data-autofocus>
          Close <kbd>Esc</kbd>
        </button>
      </header>
      <p className="run-meta">
        Configuration <span className="mono selectable">{summary.configHash ?? "not recorded"}</span>
        <br />
        Seeds <span className="mono selectable">{summary.seeds.length > 0 ? summary.seeds.join(", ") : "not recorded"}</span>
      </p>
      {summary.refused ? <p className="note">The cap stopped this run: it reports what it finished before the ledger refused to spend more.</p> : null}
      <dl className="facts">
        <dt>Run</dt>
        <dd className="mono selectable">{summary.runId ?? "Not recorded"}</dd>
        <dt>Ended</dt>
        <dd>{timeText(summary.endedAt)}</dd>
        <dt>Scenario set</dt>
        <dd>{setText(summary)}</dd>
        <dt>Cost</dt>
        <dd>{costText(summary)}</dd>
      </dl>
      <Metrics summary={summary} />
      <Scenarios summary={summary} />
      <Proposals summary={summary} />
      <h3 className="section-title">Report</h3>
      {typeof run.report === "string" ? (
        <>
          <pre className="block report">{run.report}</pre>
          {run.report_cut ? <p className="field-hint">The report is longer; open report.md in the run's folder for the rest.</p> : null}
        </>
      ) : (
        <p className="field-hint">The run's folder has no report.md.</p>
      )}
      <h3 className="section-title">Folder</h3>
      <p className="mono selectable folder-path">{run.folder}</p>
    </Overlay>
  );
}
