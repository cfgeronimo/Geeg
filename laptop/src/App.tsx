import { useEffect, useMemo, useRef, useState } from "react";
import type { Api } from "./api";
import { type Command, CommandPalette } from "./palette/CommandPalette";
import { Board } from "./tasks/Board";
import { NewTaskDialog } from "./tasks/NewTaskDialog";
import { TaskDetail } from "./tasks/TaskDetail";
import { TaskTable } from "./tasks/TaskTable";
import { useTasks } from "./tasks/useTasks";
import { codeOf } from "./types";

type Over = { kind: "palette" } | { kind: "new" } | { kind: "task"; id: string } | null;
type View = "board" | "list";

function isTyping(target: EventTarget | null): boolean {
  return target instanceof HTMLElement && (target.matches("input, textarea, select") || target.isContentEditable);
}

export function App({ api }: { api: Api }) {
  const { phase, error, status, tasks, upsert, reload } = useTasks(api);
  const [view, setView] = useState<View>("board");
  const [query, setQuery] = useState("");
  const [over, setOver] = useState<Over>(null);
  const search = useRef<HTMLInputElement>(null);

  // When the core says it has stopped, what the page shows may never have been stored. Read
  // the status again: the page then says what happened instead of showing stale tasks.
  function onFailure(failure: unknown) {
    if (codeOf(failure) === "stopped") reload();
  }

  // Keys that work anywhere: Ctrl+K for the palette, N for a new task, / for the search.
  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        setOver((now) => (now?.kind === "palette" ? null : { kind: "palette" }));
        return;
      }
      if (over || event.ctrlKey || event.metaKey || event.altKey || isTyping(event.target)) return;
      if (event.key === "n" || event.key === "N") {
        event.preventDefault();
        setOver({ kind: "new" });
      } else if (event.key === "/") {
        event.preventDefault();
        search.current?.focus();
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [over]);

  const commands: Command[] = useMemo(
    () => [
      { id: "new", label: "New task", keys: "N", run: () => setOver({ kind: "new" }) },
      { id: "board", label: "Show the board", run: () => setView("board") },
      { id: "list", label: "Show the list", run: () => setView("list") },
      { id: "search", label: "Search tasks", keys: "/", run: () => search.current?.focus() },
      { id: "reload", label: "Read the tasks again", run: reload },
    ],
    [reload],
  );

  const words = query.trim().toLowerCase();
  const shown = words === "" ? tasks : tasks.filter((task) => task.goal.toLowerCase().includes(words) || task.id.startsWith(words));
  const open = over?.kind === "task" ? tasks.find((task) => task.id === over.id) : undefined;

  return (
    <div className="shell">
      <a className="skip" href="#main">
        Skip to the tasks
      </a>
      <header className="shell-bar">
        <h1 className="shell-name">Geeg Harness</h1>
        <button type="button" className="quiet" onClick={() => setOver({ kind: "palette" })}>
          Commands <kbd>Ctrl K</kbd>
        </button>
      </header>

      <main className="page" id="main" tabIndex={-1}>
        <div className="page-head">
          <div>
            <h2 className="page-title">Tasks</h2>
            <p className="page-about">Work the laptop hands to devices, by state.</p>
          </div>
          <button type="button" className="primary" onClick={() => setOver({ kind: "new" })}>
            New task <kbd>N</kbd>
          </button>
        </div>

        <div className="toolbar">
          <input
            ref={search}
            type="search"
            className="search"
            aria-label="Search tasks"
            placeholder="Search tasks  /"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Escape") {
                setQuery("");
                event.currentTarget.blur();
              }
            }}
          />
          <fieldset className="views">
            <legend className="hidden">View</legend>
            <label className={view === "board" ? "view on" : "view"}>
              <input type="radio" name="view" checked={view === "board"} onChange={() => setView("board")} />
              Board
            </label>
            <label className={view === "list" ? "view on" : "view"}>
              <input type="radio" name="view" checked={view === "list"} onChange={() => setView("list")} />
              List
            </label>
          </fieldset>
        </div>

        <div className="frame">
          {phase === "loading" ? <p className="frame-note">Loading tasks…</p> : null}
          {phase === "error" ? (
            <div className="frame-note" role="alert">
              <p className="problem-title">The tasks cannot be shown.</p>
              <p>{error}</p>
              <button type="button" onClick={reload}>
                Try again
              </button>
            </div>
          ) : null}
          {phase === "ready" ? (
            <>
              {tasks.length === 0 ? (
                <p className="frame-banner">
                  No tasks yet. Press <kbd>N</kbd> to create one, or <kbd>Ctrl K</kbd> for every command.
                </p>
              ) : null}
              {tasks.length > 0 && shown.length === 0 ? (
                <p className="frame-banner">
                  No task matches “{query.trim()}”.{" "}
                  <button type="button" className="quiet" onClick={() => setQuery("")}>
                    Clear search
                  </button>
                </p>
              ) : null}
              {view === "board" ? (
                <Board tasks={shown} onOpen={(id) => setOver({ kind: "task", id })} />
              ) : (
                <TaskTable tasks={shown} onOpen={(id) => setOver({ kind: "task", id })} />
              )}
            </>
          ) : null}
        </div>
      </main>

      <footer className="status-bar">
        <span>{phase === "ready" ? `${tasks.length} ${tasks.length === 1 ? "task" : "tasks"}` : phase === "loading" ? "Starting" : "Not running"}</span>
        {status?.fake_device ? <span className="status-warn">Debug build: the fake device is on. No real device runs these tasks.</span> : null}
        {status ? <span className="status-end">Version {status.version}</span> : null}
      </footer>

      {over?.kind === "palette" ? <CommandPalette commands={commands} onClose={() => setOver(null)} /> : null}
      {over?.kind === "new" ? (
        <NewTaskDialog
          api={api}
          onFailure={onFailure}
          onClose={() => setOver(null)}
          onCreated={(task) => {
            upsert(task);
            setOver(null);
          }}
        />
      ) : null}
      {open ? <TaskDetail api={api} task={open} onChanged={upsert} onFailure={onFailure} onClose={() => setOver(null)} /> : null}
    </div>
  );
}
