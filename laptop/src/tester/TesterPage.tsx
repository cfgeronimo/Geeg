import { type KeyboardEvent, useEffect, useMemo, useRef, useState } from "react";
import type { Api } from "../api";
import { count } from "../lib/labels";
import { usdExact } from "../lib/money";
import { costText, kindText, passedText, readSummary, runTitle, setText, spentToday, timeText } from "../lib/tester";
import { type TesterView, messageOf } from "../types";
import { TesterRunDetail } from "./TesterRunDetail";

interface Props {
  api: Api;
  /** Raised by the palette's command to read the runs again. */
  round: number;
  /** Called with what the core answered when an action was refused. */
  onFailure: (failure: unknown) => void;
}

/** What today's runs spent. The plan has no daily cap, and shows the day's total as information. */
function todayLine(spent: { micros: number; runs: number }): string {
  const rule = "Each run has its own cap; there is no daily cap.";
  if (spent.runs === 0) return `No run started today. ${rule}`;
  return `Today's ${count(spent.runs, "run", "runs")} spent ${usdExact(spent.micros)}. ${rule}`;
}

/**
 * The tester's dashboard: its runs, newest first, and one run's detail in a panel. The runs are
 * read when the page opens and when the owner asks; nothing here changes them.
 */
export function TesterPage({ api, round, onFailure }: Props) {
  const [phase, setPhase] = useState<"loading" | "ready" | "error">("loading");
  const [error, setError] = useState("");
  const [view, setView] = useState<TesterView | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [reading, setReading] = useState(true);
  const [open, setOpen] = useState<string | null>(null);
  const [choosing, setChoosing] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [notice, setNotice] = useState("");
  const shown = useRef(false);

  // No timer: a run takes minutes, and rows that move while the owner reads them help nobody.
  useEffect(() => {
    let live = true;
    setReading(true);
    api.testerRuns().then(
      (now) => {
        if (!live) return;
        shown.current = true;
        setView(now);
        setPhase("ready");
        setReading(false);
      },
      (failure: unknown) => {
        if (!live) return;
        setReading(false);
        // Runs already on the screen stay there; the reason is said above them.
        if (shown.current) {
          setProblem(`The runs could not be read again. ${messageOf(failure)}`);
        } else {
          setError(messageOf(failure));
          setPhase("error");
        }
      },
    );
    return () => {
      live = false;
    };
  }, [api, attempt, round]);

  const rows = useMemo(() => (view?.runs ?? []).map((run) => ({ run, summary: readSummary(run.summary) })), [view]);
  const opened = open ? view?.runs.find((run) => run.folder === open) : undefined;

  function readAgain() {
    setProblem(null);
    setNotice("");
    if (phase === "error") setPhase("loading");
    setAttempt((n) => n + 1);
  }

  async function choose() {
    setChoosing(true);
    setProblem(null);
    setNotice("");
    const before = view?.folder ?? null;
    try {
      // The core opens the system's folder picker. A cancel answers with the view as it was.
      const now = await api.chooseTesterFolder();
      shown.current = true;
      setView(now);
      setPhase("ready");
      if (now.folder !== null && now.folder !== before) setNotice(`The runs are read from ${now.folder} now.`);
    } catch (failure) {
      setProblem(messageOf(failure));
      onFailure(failure);
    } finally {
      setChoosing(false);
    }
  }

  // Up and down move between the runs, as on the board.
  function onRowsKey(event: KeyboardEvent<HTMLTableSectionElement>) {
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
    const links = [...event.currentTarget.querySelectorAll<HTMLButtonElement>("button.row-link")];
    const at = links.findIndex((link) => link === document.activeElement);
    const next = at < 0 ? undefined : links[at + (event.key === "ArrowDown" ? 1 : -1)];
    if (next) {
      event.preventDefault();
      next.focus();
    }
  }

  return (
    <>
      <div className="page-head">
        <div>
          <h2 className="page-title">Tester</h2>
          <p className="page-about">The tester's runs, newest first: their scores, the baseline they were compared with, and the changes they propose.</p>
          {view?.folder ? (
            <p className="tester-folder">
              <span className="muted">Runs are read from</span>
              <span className="mono selectable">{view.folder}</span>
              <button type="button" className="quiet" disabled={choosing} onClick={() => void choose()}>
                Choose another folder…
              </button>
            </p>
          ) : null}
        </div>
        <button type="button" disabled={reading && phase !== "error"} onClick={readAgain}>
          Read the runs again
        </button>
      </div>

      <p className="notice" role="status">
        {notice}
      </p>
      {problem ? (
        <p className="problem page-problem" role="alert">
          {problem}
        </p>
      ) : null}

      <div className="frame">
        {phase === "loading" ? <p className="frame-note">Loading the runs…</p> : null}
        {phase === "error" ? (
          <div className="frame-note" role="alert">
            <p className="problem-title">The runs cannot be shown.</p>
            <p>{error}</p>
            <button type="button" onClick={readAgain}>
              Try again
            </button>
          </div>
        ) : null}
        {phase === "ready" && view && view.folder === null ? (
          <div className="empty">
            <p className="empty-title">The tester's folder is not known.</p>
            <p>Choose the folder named tester in the repository. The app reads each run's summary and report from it, and changes nothing there.</p>
            <button type="button" disabled={choosing} onClick={() => void choose()}>
              Choose the tester folder…
            </button>
            <p className="how-to-run">{view.how_to_run}</p>
          </div>
        ) : null}
        {phase === "ready" && view && view.folder !== null ? (
          <>
            {rows.length > 0 ? <p className="frame-banner">{todayLine(spentToday(rows.map((row) => row.summary), new Date()))}</p> : null}
            <div className="table-frame">
              <table className="tasks runs-table" aria-label="Tester runs">
                <thead>
                  <tr>
                    <th scope="col">Started</th>
                    <th scope="col">Kind</th>
                    <th scope="col">Scenario set</th>
                    <th scope="col">Scenarios passed</th>
                    <th scope="col">Cost</th>
                  </tr>
                </thead>
                <tbody onKeyDown={onRowsKey}>
                  {rows.map(({ run, summary }) => (
                    // A click anywhere on the row opens the run; the button in it does so by keyboard.
                    <tr key={run.folder} className="clickable-row" onClick={() => setOpen(run.folder)}>
                      <td>
                        <button type="button" className="row-link" aria-label={`${timeText(summary.startedAt)}, ${runTitle(summary).toLowerCase()}`}>
                          {timeText(summary.startedAt)}
                        </button>
                      </td>
                      <td>{kindText(summary)}</td>
                      <td>{setText(summary)}</td>
                      <td className="num">{passedText(summary)}</td>
                      <td className={summary.refused ? "num text-warn" : "num"}>{costText(summary)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {rows.length === 0 ? (
                <div className="empty">
                  <p className="empty-title">No runs yet.</p>
                  <p className="how-to-run">{view.how_to_run}</p>
                </div>
              ) : null}
              {view.unreadable.length > 0 ? (
                <div className="unreadable">
                  <p>{`${count(view.unreadable.length, "run", "runs")} could not be read, and ${view.unreadable.length === 1 ? "is" : "are"} not listed:`}</p>
                  <ul>
                    {view.unreadable.map((line, index) => (
                      <li key={index} className="mono">
                        {line}
                      </li>
                    ))}
                  </ul>
                </div>
              ) : null}
            </div>
          </>
        ) : null}
      </div>

      {opened ? <TesterRunDetail run={opened} onClose={() => setOpen(null)} /> : null}
    </>
  );
}
