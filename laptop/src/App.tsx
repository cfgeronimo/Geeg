import { useEffect, useMemo, useRef, useState } from "react";
import type { Api } from "./api";
import { ApprovalsPage } from "./approvals/ApprovalsPage";
import { AuditPage } from "./audit/AuditPage";
import { DevicesPage } from "./devices/DevicesPage";
import { PairPage } from "./devices/PairPage";
import { PATHS, type Route, useRoute } from "./lib/route";
import { type Command, CommandPalette } from "./palette/CommandPalette";
import { SettingsPage } from "./settings/SettingsPage";
import { Board } from "./tasks/Board";
import { NewTaskDialog } from "./tasks/NewTaskDialog";
import { TaskDetail } from "./tasks/TaskDetail";
import { TaskTable } from "./tasks/TaskTable";
import { useTasks } from "./tasks/useTasks";
import { TesterPage } from "./tester/TesterPage";
import { ToolsPage } from "./tools/ToolsPage";
import { codeOf } from "./types";

type Over = { kind: "palette" } | { kind: "new" } | { kind: "task"; id: string } | null;
type View = "board" | "list";

function isTyping(target: EventTarget | null): boolean {
  return target instanceof HTMLElement && (target.matches("input, textarea, select") || target.isContentEditable);
}

/** The pages the header leads to. Pairing is reached from the devices. */
const NAV: { to: Route; label: string }[] = [
  { to: "tasks", label: "Tasks" },
  { to: "approvals", label: "Approvals" },
  { to: "devices", label: "Devices" },
  { to: "tools", label: "Tools" },
  { to: "audit", label: "Audit log" },
  { to: "tester", label: "Tester" },
  { to: "settings", label: "Settings" },
];

/** Pages longer than the window, which scroll as a whole. The others scroll inside their frame. */
const SCROLLING: ReadonlySet<Route> = new Set(["approvals", "tools", "settings"]);

export function App({ api, pollMs = 2000 }: { api: Api; pollMs?: number }) {
  const { phase, error, status, tasks, upsert, reload } = useTasks(api);
  const [route, go] = useRoute();
  const [view, setView] = useState<View>("board");
  const [query, setQuery] = useState("");
  const [over, setOver] = useState<Over>(null);
  const search = useRef<HTMLInputElement>(null);
  const deviceSearch = useRef<HTMLInputElement>(null);
  const auditSearch = useRef<HTMLInputElement>(null);
  // The palette's "read the tester's runs again" reaches the tester page through this count.
  const [testerRound, setTesterRound] = useState(0);
  // What a restore or an import did at this start. Shown once: a notice the owner dismissed stays
  // away when the status is read again.
  const [dismissed, setDismissed] = useState<string | null>(null);
  const startNotice = status?.notice && status.notice !== dismissed ? status.notice : null;
  // The palette's "Search tasks" may be run from another page, where the field does not exist
  // yet. The wish is kept and granted once the tasks are on the screen.
  const [searchWanted, setSearchWanted] = useState(0);
  useEffect(() => {
    if (searchWanted > 0 && route === "tasks") search.current?.focus();
  }, [searchWanted, route]);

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
      if ((event.key === "n" || event.key === "N") && route === "tasks") {
        event.preventDefault();
        setOver({ kind: "new" });
      } else if (event.key === "/" && route !== "pair") {
        event.preventDefault();
        (route === "devices" ? deviceSearch : route === "audit" ? auditSearch : search).current?.focus();
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [over, route]);

  const commands: Command[] = useMemo(
    () => [
      {
        id: "new",
        label: "New task",
        keys: "N",
        run: () => {
          go("tasks");
          setOver({ kind: "new" });
        },
      },
      {
        id: "board",
        label: "Show the board",
        run: () => {
          go("tasks");
          setView("board");
        },
      },
      {
        id: "list",
        label: "Show the list",
        run: () => {
          go("tasks");
          setView("list");
        },
      },
      { id: "approvals", label: "Show the approvals", run: () => go("approvals") },
      { id: "devices", label: "Show the devices", run: () => go("devices") },
      { id: "pair", label: "Pair a device", run: () => go("pair") },
      { id: "tools", label: "Show the tools", run: () => go("tools") },
      { id: "audit", label: "Show the audit log", run: () => go("audit") },
      { id: "tester", label: "Show the tester", run: () => go("tester") },
      {
        id: "tester-reload",
        label: "Read the tester's runs again",
        run: () => {
          go("tester");
          setTesterRound((n) => n + 1);
        },
      },
      { id: "settings", label: "Show the settings", run: () => go("settings") },
      {
        id: "search",
        label: "Search tasks",
        keys: "/",
        run: () => {
          go("tasks");
          setSearchWanted((n) => n + 1);
        },
      },
      { id: "reload", label: "Read the tasks again", run: reload },
    ],
    [reload, go],
  );

  const words = query.trim().toLowerCase();
  const shown = words === "" ? tasks : tasks.filter((task) => task.goal.toLowerCase().includes(words) || task.id.startsWith(words));
  const open = over?.kind === "task" ? tasks.find((task) => task.id === over.id) : undefined;
  // A task that waits for an answer is in needs_approval until it gets one, from either screen.
  const waiting = tasks.filter((task) => task.state === "needs_approval").length;

  return (
    <div className="shell">
      <a
        className="skip"
        href="#main"
        onClick={(event) => {
          // The address after "#" names the page, so the jump is made by hand.
          event.preventDefault();
          document.getElementById("main")?.focus();
        }}
      >
        Skip to the page
      </a>
      <header className="shell-bar">
        <div className="shell-start">
          <h1 className="shell-name">Geeg Harness</h1>
          <nav className="nav" aria-label="Pages">
            {NAV.map(({ to, label }) => {
              const here = route === to || (to === "devices" && route === "pair");
              return (
                <a
                  key={to}
                  href={PATHS[to]}
                  className={here ? "nav-link on" : "nav-link"}
                  aria-current={here ? "page" : undefined}
                  onClick={(event) => {
                    event.preventDefault();
                    go(to);
                  }}
                >
                  {label}
                  {to === "approvals" && waiting > 0 ? (
                    <span className="nav-count">
                      {waiting}
                      <span className="hidden"> waiting</span>
                    </span>
                  ) : null}
                </a>
              );
            })}
          </nav>
        </div>
        <button type="button" className="quiet" onClick={() => setOver({ kind: "palette" })}>
          Commands <kbd>Ctrl K</kbd>
        </button>
      </header>

      {/* Always there, so that a notice arriving with the status is announced. */}
      <div aria-live="polite">
        {startNotice ? (
          <div className="start-notice">
            <p role="status">{startNotice}</p>
            <button
              type="button"
              className="quiet"
              onClick={() => {
                setDismissed(startNotice);
                // The button goes with the notice; the keyboard goes on from the page.
                document.getElementById("main")?.focus();
              }}
            >
              Dismiss
            </button>
          </div>
        ) : null}
      </div>

      <main className={route === "pair" ? "page page-narrow" : SCROLLING.has(route) ? "page page-scroll" : "page"} id="main" tabIndex={-1}>
        {route === "devices" ? <DevicesPage api={api} pollMs={pollMs} onPair={() => go("pair")} search={deviceSearch} onFailure={onFailure} /> : null}
        {route === "pair" ? <PairPage api={api} pollMs={pollMs} onDone={() => go("devices")} onFailure={onFailure} /> : null}
        {route === "approvals" ? (
          <ApprovalsPage api={api} pollMs={pollMs} tasks={tasks} onOpenTask={(id) => setOver({ kind: "task", id })} onFailure={onFailure} />
        ) : null}
        {route === "tools" ? <ToolsPage api={api} pollMs={pollMs} onFailure={onFailure} /> : null}
        {route === "audit" ? <AuditPage api={api} search={auditSearch} /> : null}
        {route === "tester" ? <TesterPage api={api} round={testerRound} onFailure={onFailure} /> : null}
        {route === "settings" ? <SettingsPage api={api} pollMs={pollMs} onFailure={onFailure} /> : null}
        {route === "tasks" ? (
          <>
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
          </>
        ) : null}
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
      {open ? <TaskDetail api={api} task={open} onChanged={upsert} onFailure={onFailure} onClose={() => setOver(null)} pollMs={Math.min(pollMs, 1000)} /> : null}
    </div>
  );
}
