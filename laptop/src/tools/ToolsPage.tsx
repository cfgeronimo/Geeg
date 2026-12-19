import { useEffect, useState } from "react";
import type { Api } from "../api";
import { CLASS_LABEL, count, shortId, when } from "../lib/labels";
import { type GrantView, type McpServerView, type ToolClass, type ToolView, messageOf } from "../types";
import { ConfirmDialog } from "../ui/ConfirmDialog";
import { useFocusLater } from "../ui/focusLater";
import { McpServers } from "./McpServers";

interface Props {
  api: Api;
  /** How often the page asks the core again, in milliseconds. */
  pollMs: number;
  /** Called with what the core answered when an action was refused. */
  onFailure: (failure: unknown) => void;
}

type Over = { kind: "read_only"; name: string } | { kind: "withdraw"; id: string } | null;

/** What a grant covers, in words: "task class reports", "run 7a000012". */
export function coverOf(grant: GrantView): string {
  return grant.scope === "task_class" ? `task class ${grant.scope_key}` : `run ${shortId(grant.scope_key)}`;
}

/** Built-in tools first, then each server's, each group by name. */
function ordered(tools: ToolView[]): ToolView[] {
  return [...tools].sort(
    (a, b) => Number(a.source !== "builtin") - Number(b.source !== "builtin") || a.source.localeCompare(b.source) || a.name.localeCompare(b.name),
  );
}

/** Grants in force before withdrawn ones, each group newest first. */
function orderedGrants(grants: GrantView[]): GrantView[] {
  return [...grants].sort((a, b) => Number(a.withdrawn_at !== null) - Number(b.withdrawn_at !== null) || b.created_at - a.created_at);
}

/**
 * The tools agent tasks may use, and what lets them run without asking: each tool's class, the
 * standing grants, and the MCP servers that add tools.
 */
export function ToolsPage({ api, pollMs, onFailure }: Props) {
  const [phase, setPhase] = useState<"loading" | "ready" | "error">("loading");
  const [error, setError] = useState("");
  const [tools, setTools] = useState<ToolView[]>([]);
  const [grants, setGrants] = useState<GrantView[]>([]);
  const [servers, setServers] = useState<McpServerView[]>([]);
  const [attempt, setAttempt] = useState(0);
  const [notice, setNotice] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  const [over, setOver] = useState<Over>(null);
  const [grantsHeading, focusGrants] = useFocusLater<HTMLHeadingElement>();

  // A server starts, or is refused, without the owner doing anything here; a grant comes from an
  // approval answered elsewhere. The page asks again on a timer.
  useEffect(() => {
    let live = true;
    async function read() {
      try {
        const [nowTools, nowGrants, nowServers] = await Promise.all([api.listTools(), api.listGrants(), api.listMcpServers()]);
        if (!live) return;
        setTools(nowTools);
        setGrants(nowGrants);
        setServers(nowServers);
        setPhase("ready");
      } catch (failure) {
        if (!live) return;
        setError(messageOf(failure));
        setPhase("error");
      }
    }
    void read();
    const timer = window.setInterval(read, pollMs);
    return () => {
      live = false;
      window.clearInterval(timer);
    };
  }, [api, pollMs, attempt]);

  async function act(work: () => Promise<void>) {
    setProblem(null);
    try {
      await work();
    } catch (failure) {
      setProblem(messageOf(failure));
      onFailure(failure);
    }
  }

  async function setClass(name: string, toolClass: ToolClass) {
    setTools(await api.setToolClass(name, toolClass));
    setNotice(toolClass === "read_only" ? `${name} is read-only now. It runs without asking.` : `${name} changes things now. It asks before it runs.`);
  }

  function chooseClass(tool: ToolView, toolClass: ToolClass) {
    if (toolClass === tool.class) return;
    // A tool that changes things runs without asking once it is called read-only, so that asks first.
    if (toolClass === "read_only") setOver({ kind: "read_only", name: tool.name });
    else void act(() => setClass(tool.name, toolClass));
  }

  function toggle(tool: ToolView, enabled: boolean) {
    void act(async () => {
      setTools(await api.setToolEnabled(tool.name, enabled));
      setNotice(enabled ? `${tool.name} is on.` : `${tool.name} is off. Agent tasks cannot use it.`);
    });
  }

  const making = over?.kind === "read_only" ? tools.find((tool) => tool.name === over.name) : undefined;
  const withdrawing = over?.kind === "withdraw" ? grants.find((grant) => grant.id === over.id) : undefined;
  const active = grants.filter((grant) => grant.withdrawn_at === null).length;

  return (
    <>
      <div className="page-head">
        <div>
          <h2 className="page-title">Tools</h2>
          <p className="page-about">What agent tasks may use, and what lets a tool run without asking you.</p>
        </div>
      </div>

      <p className="notice" role="status">
        {notice}
      </p>
      {problem ? (
        <p className="problem page-problem" role="alert">
          {problem}
        </p>
      ) : null}

      {phase === "loading" ? <p className="frame-note section">Loading tools…</p> : null}
      {phase === "error" ? (
        <div className="frame-note section" role="alert">
          <p className="problem-title">The tools cannot be shown.</p>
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
          <section className="section" aria-labelledby="tools-registry">
            <div className="section-head">
              <h3 className="section-name" id="tools-registry">
                Registry
              </h3>
              <span className="count">{count(tools.length, "tool", "tools")}</span>
            </div>
            <p className="section-about">A tool that changes things asks you before each run, unless a grant covers it. A read-only tool never asks.</p>
            <table className="tasks" aria-label="Tools">
              <thead>
                <tr>
                  <th scope="col">Tool</th>
                  <th scope="col">What it does</th>
                  <th scope="col">From</th>
                  <th scope="col">Class</th>
                  <th scope="col">On</th>
                </tr>
              </thead>
              <tbody>
                {ordered(tools).map((tool) => (
                  <tr key={tool.name}>
                    <td className="mono">{tool.name}</td>
                    <td className="wrap">{tool.description}</td>
                    <td>{tool.source === "builtin" ? "Built in" : <span className="mono">{tool.source}</span>}</td>
                    <td>
                      <select
                        className="cell-select"
                        aria-label={`Class of ${tool.name}`}
                        value={tool.class}
                        onChange={(event) => chooseClass(tool, event.target.value as ToolClass)}
                      >
                        <option value="side_effect">{CLASS_LABEL.side_effect}</option>
                        <option value="read_only">{CLASS_LABEL.read_only}</option>
                      </select>
                      {tool.class_set_by_owner ? <span className="cell-note">Set by you</span> : null}
                      {tool.source !== "builtin" && tool.server_says_read_only ? <span className="cell-note">Its server says it only reads</span> : null}
                    </td>
                    <td>
                      <input
                        type="checkbox"
                        className="cell-check"
                        aria-label={`Enable ${tool.name}`}
                        checked={tool.enabled}
                        onChange={(event) => toggle(tool, event.target.checked)}
                      />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            {tools.length === 0 ? (
              <div className="empty">
                <p className="empty-title">No tool is registered.</p>
                <p>The built-in tools appear once the agent runtime has started; an MCP server's tools appear once it runs.</p>
              </div>
            ) : null}
          </section>

          <section className="section" aria-labelledby="tools-grants">
            <div className="section-head">
              <h3 className="section-name focus-target" id="tools-grants" tabIndex={-1} ref={grantsHeading}>
                Grants
              </h3>
              <span className="count">{`${active} in force`}</span>
            </div>
            <p className="section-about">
              A grant lets a tool run without asking, for the rest of one run or for every run of a task class. You make one by approving a request for this run
              or for its task class.
            </p>
            <table className="tasks" aria-label="Grants">
              <thead>
                <tr>
                  <th scope="col">Tool</th>
                  <th scope="col">Covers</th>
                  <th scope="col">Since</th>
                  <th scope="col">State</th>
                  <th scope="col">
                    <span className="hidden">Actions</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {orderedGrants(grants).map((grant) => {
                  const cover = coverOf(grant);
                  return (
                    <tr key={grant.id}>
                      <td className="mono">{grant.tool}</td>
                      <td>{cover.charAt(0).toUpperCase() + cover.slice(1)}</td>
                      <td className="num">{when(grant.created_at)}</td>
                      <td>{grant.withdrawn_at === null ? <span className="text-good">In force</span> : `Withdrawn ${when(grant.withdrawn_at)}`}</td>
                      <td className="cell-actions">
                        {grant.withdrawn_at === null ? (
                          <button
                            type="button"
                            className="danger"
                            aria-label={`Withdraw the grant for ${grant.tool} in ${cover}`}
                            onClick={() => setOver({ kind: "withdraw", id: grant.id })}
                          >
                            Withdraw
                          </button>
                        ) : null}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
            {grants.length === 0 ? (
              <div className="empty">
                <p className="empty-title">No grant yet.</p>
                <p>Answer a request with Approve for this run, or Approve for this task class, and the grant shows here.</p>
              </div>
            ) : null}
          </section>

          <McpServers
            api={api}
            servers={servers}
            onChanged={(next) => {
              setServers(next);
              // A server that is removed takes its tools with it.
              api.listTools().then(setTools, () => {});
            }}
            onNotice={setNotice}
            onFailure={onFailure}
          />
        </>
      ) : null}

      {making ? (
        <ConfirmDialog
          title={`Make ${making.name} read-only?`}
          confirm="Make read-only"
          onClose={() => setOver(null)}
          onConfirm={async () => {
            try {
              await setClass(making.name, "read_only");
              setOver(null);
            } catch (failure) {
              onFailure(failure);
              throw failure;
            }
          }}
        >
          <p>
            A read-only tool runs without asking you, every time. Do this only if <span className="mono">{making.name}</span> cannot change anything.
          </p>
        </ConfirmDialog>
      ) : null}
      {withdrawing ? (
        <ConfirmDialog
          title={`Withdraw the grant for ${withdrawing.tool} in ${coverOf(withdrawing)}?`}
          confirm="Withdraw grant"
          onClose={() => setOver(null)}
          onConfirm={async () => {
            try {
              setGrants(await api.withdrawGrant(withdrawing.id));
              setNotice(`The grant for ${withdrawing.tool} in ${coverOf(withdrawing)} is withdrawn.`);
              setOver(null);
              // Its Withdraw button is gone with it.
              focusGrants();
            } catch (failure) {
              onFailure(failure);
              throw failure;
            }
          }}
        >
          <p>
            <span className="mono">{withdrawing.tool}</span> asks you again before it runs. Requests you already answered stay as they are.
          </p>
        </ConfirmDialog>
      ) : null}
    </>
  );
}
