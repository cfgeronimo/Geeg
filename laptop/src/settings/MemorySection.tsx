import { useId, useState } from "react";
import type { Api } from "../api";
import { count, memoryScopeOf, shortId, when } from "../lib/labels";
import type { AgentSettings, MemoryView } from "../types";
import { ConfirmDialog } from "../ui/ConfirmDialog";
import { useFocusLater } from "../ui/focusLater";
import { MemoryDialog } from "./MemoryDialog";

interface Props {
  api: Api;
  settings: AgentSettings;
  entries: MemoryView[];
  /** Why the entries could not be read, when they could not. */
  loadProblem: string | null;
  onChanged: (entries: MemoryView[]) => void;
  onNotice: (text: string) => void;
  /** Called with what the core answered when an action was refused. */
  onFailure: (failure: unknown) => void;
}

type Over = { kind: "new" } | { kind: "edit"; id: string } | { kind: "delete"; id: string } | null;

/**
 * The harness memory: notes runs are given when they start, for every run, for one task class or
 * for one workspace. Runs may write their own; the owner can change or delete any.
 */
export function MemorySection({ api, settings, entries, loadProblem, onChanged, onNotice, onFailure }: Props) {
  const headId = useId();
  const [over, setOver] = useState<Over>(null);
  const [heading, focusHeading] = useFocusLater<HTMLHeadingElement>();
  const rows = [...entries].sort((a, b) => b.updated_at - a.updated_at);
  const editing = over?.kind === "edit" ? entries.find((entry) => entry.id === over.id) : undefined;
  const deleting = over?.kind === "delete" ? entries.find((entry) => entry.id === over.id) : undefined;
  const classes = Object.keys(settings.workspaces).sort();
  const folders = [...new Set(Object.values(settings.workspaces))].sort();

  function saved(entry: MemoryView) {
    const known = entries.some((candidate) => candidate.id === entry.id);
    onChanged(known ? entries.map((candidate) => (candidate.id === entry.id ? entry : candidate)) : [...entries, entry]);
    onNotice(known ? `"${entry.title}" is changed.` : `"${entry.title}" is added.`);
    setOver(null);
  }

  return (
    <section className="section" aria-labelledby={headId}>
      <div className="section-head">
        <h3 className="section-name focus-target" id={headId} tabIndex={-1} ref={heading}>
          Harness memory
        </h3>
        <div className="section-tools">
          <span className="count">{count(entries.length, "entry", "entries")}</span>
          <button type="button" onClick={() => setOver({ kind: "new" })}>
            Add an entry
          </button>
        </div>
      </div>
      <p className="section-about">Notes runs are given when they start: for every run, for the runs of one task class, or for the runs in one workspace.</p>
      {loadProblem ? (
        <p className="problem section-problem" role="alert">
          The entries cannot be read. {loadProblem}
        </p>
      ) : null}
      <table className="tasks" aria-label="Harness memory">
        <thead>
          <tr>
            <th scope="col">Entry</th>
            <th scope="col">Given to</th>
            <th scope="col">Changed</th>
            <th scope="col">Written by</th>
            <th scope="col">
              <span className="hidden">Actions</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {rows.map((entry) => (
            <tr key={entry.id}>
              <td className="wrap cell-entry">
                <span className="cell-strong">{entry.title}</span>
                <span className="memory-body">{entry.body}</span>
              </td>
              <td className="wrap">{memoryScopeOf(entry.scope, entry.scope_key)}</td>
              <td className="num">{when(entry.updated_at)}</td>
              <td>{entry.source_run_id ? <span className="mono">{`Run ${shortId(entry.source_run_id)}`}</span> : "You"}</td>
              <td className="cell-actions">
                <button type="button" aria-label={`Edit the entry "${entry.title}"`} onClick={() => setOver({ kind: "edit", id: entry.id })}>
                  Edit
                </button>
                <button type="button" className="danger" aria-label={`Delete the entry "${entry.title}"`} onClick={() => setOver({ kind: "delete", id: entry.id })}>
                  Delete
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {entries.length === 0 && !loadProblem ? (
        <div className="empty">
          <p className="empty-title">No entry yet.</p>
          <p>Add one to tell every run, or the runs of one task class, the same thing.</p>
          <button type="button" onClick={() => setOver({ kind: "new" })}>
            Add an entry
          </button>
        </div>
      ) : null}

      {over?.kind === "new" || editing ? (
        <MemoryDialog
          api={api}
          entry={editing}
          classes={classes}
          folders={folders}
          onSaved={saved}
          onFailure={onFailure}
          onClose={() => setOver(null)}
        />
      ) : null}
      {deleting ? (
        <ConfirmDialog
          title={`Delete the memory entry "${deleting.title}"?`}
          confirm="Delete entry"
          onClose={() => setOver(null)}
          onConfirm={async () => {
            try {
              await api.deleteMemory(deleting.id);
              onChanged(entries.filter((entry) => entry.id !== deleting.id));
              onNotice(`"${deleting.title}" is deleted.`);
              setOver(null);
              focusHeading();
            } catch (failure) {
              onFailure(failure);
              throw failure;
            }
          }}
        >
          <p>Runs are no longer given it. It cannot be brought back.</p>
        </ConfirmDialog>
      ) : null}
    </section>
  );
}
