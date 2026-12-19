import { type RefObject, useEffect, useId, useMemo, useState } from "react";
import type { Api } from "../api";
import { number, when } from "../lib/labels";
import { type AuditView, messageOf } from "../types";

interface Props {
  api: Api;
  /** The search field, so that "/" can go to it from anywhere on the page. */
  search: RefObject<HTMLInputElement | null>;
}

/** The core sends this many rows at first, and at most 5,000. */
const STEP = 500;
const MOST = 5_000;

/** What a row says in its detail, on one line. */
function detailOf(detail: unknown): string {
  if (detail === null || detail === undefined) return "";
  if (typeof detail === "object" && Object.keys(detail).length === 0) return "";
  return typeof detail === "string" ? detail : JSON.stringify(detail);
}

/** Every action of the owner, the agent and the devices, newest first, with a search. */
export function AuditPage({ api, search }: Props) {
  const searchId = useId();
  const [phase, setPhase] = useState<"loading" | "ready" | "error">("loading");
  const [error, setError] = useState("");
  const [rows, setRows] = useState<AuditView[]>([]);
  const [limit, setLimit] = useState(STEP);
  const [attempt, setAttempt] = useState(0);
  const [query, setQuery] = useState("");

  // Read once, and again on request: rows that move while the owner reads them help nobody.
  useEffect(() => {
    let live = true;
    api
      .listAudit(limit)
      .then((found) => {
        if (!live) return;
        setRows([...found].sort((a, b) => b.seq - a.seq));
        setPhase("ready");
      })
      .catch((failure: unknown) => {
        if (!live) return;
        setError(messageOf(failure));
        setPhase("error");
      });
    return () => {
      live = false;
    };
  }, [api, limit, attempt]);

  const texts = useMemo(
    () => new Map(rows.map((row) => [row.seq, [String(row.seq), when(row.at), row.actor, row.action, row.subject ?? "", detailOf(row.detail)].join(" ").toLowerCase()])),
    [rows],
  );
  const words = query.trim().toLowerCase();
  const shown = words === "" ? rows : rows.filter((row) => texts.get(row.seq)?.includes(words));
  const more = rows.length >= limit && limit < MOST;

  return (
    <>
      <div className="page-head">
        <div>
          <h2 className="page-title">Audit log</h2>
          <p className="page-about">Every action of the owner, the agent and the devices, newest first. Nothing in it can be changed.</p>
        </div>
      </div>

      <div className="toolbar">
        <div className="search-field">
          <label htmlFor={searchId}>Search the audit log</label>
          <input
            id={searchId}
            ref={search}
            type="search"
            className="search"
            placeholder="Action, actor, subject or detail  /"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Escape") {
                setQuery("");
                event.currentTarget.blur();
              }
            }}
          />
        </div>
        <div className="toolbar-end">
          {phase === "ready" ? (
            <span className="count">{words === "" ? `${number(rows.length)} entries` : `${number(shown.length)} of ${number(rows.length)} entries`}</span>
          ) : null}
          <button
            type="button"
            onClick={() => {
              setPhase((now) => (now === "error" ? "loading" : now));
              setAttempt((n) => n + 1);
            }}
          >
            Read again
          </button>
        </div>
      </div>

      <div className="frame">
        {phase === "loading" ? <p className="frame-note">Loading the audit log…</p> : null}
        {phase === "error" ? (
          <div className="frame-note" role="alert">
            <p className="problem-title">The audit log cannot be shown.</p>
            <p>{error}</p>
            <button
              type="button"
              onClick={() => {
                setPhase("loading");
                setAttempt((n) => n + 1);
              }}
            >
              Try again
            </button>
          </div>
        ) : null}
        {phase === "ready" ? (
          <>
            {rows.length > 0 && shown.length === 0 ? (
              <p className="frame-banner">
                No entry matches “{query.trim()}”.{" "}
                <button type="button" className="quiet" onClick={() => setQuery("")}>
                  Clear search
                </button>
              </p>
            ) : null}
            <div className="table-frame">
              <table className="tasks audit-table" aria-label="Audit log">
                <thead>
                  <tr>
                    <th scope="col">No.</th>
                    <th scope="col">When</th>
                    <th scope="col">Actor</th>
                    <th scope="col">Action</th>
                    <th scope="col">Subject</th>
                    <th scope="col">Detail</th>
                  </tr>
                </thead>
                <tbody>
                  {shown.map((row) => (
                    <tr key={row.seq}>
                      <td className="num">{row.seq}</td>
                      <td className="num">{when(row.at)}</td>
                      <td className="mono">{row.actor}</td>
                      <td className="mono">{row.action}</td>
                      <td className="mono wrap">{row.subject ?? ""}</td>
                      <td className="audit-detail">{detailOf(row.detail)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {rows.length === 0 ? (
                <div className="empty">
                  <p className="empty-title">Nothing is recorded yet.</p>
                  <p>Each task, approval, grant, change of a setting and use of a key is written here as it happens.</p>
                </div>
              ) : null}
              {more ? (
                <div className="empty">
                  <button type="button" onClick={() => setLimit((now) => Math.min(now + STEP, MOST))}>
                    Show older entries
                  </button>
                </div>
              ) : null}
            </div>
          </>
        ) : null}
      </div>
    </>
  );
}
