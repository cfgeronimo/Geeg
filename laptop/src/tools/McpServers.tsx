import { type FormEvent, useId, useRef, useState } from "react";
import type { Api } from "../api";
import { MCP_STATE_LABEL, count, sentence } from "../lib/labels";
import { type McpServerConfig, type McpServerView, messageOf } from "../types";
import { ConfirmDialog } from "../ui/ConfirmDialog";
import { useFocusLater } from "../ui/focusLater";

interface Props {
  api: Api;
  servers: McpServerView[];
  /** The core answered with the servers as they are now. */
  onChanged: (servers: McpServerView[]) => void;
  onNotice: (text: string) => void;
  /** Called with what the core answered when an action was refused. */
  onFailure: (failure: unknown) => void;
}

/** The command line a server starts with. An argument with a space in it is quoted. */
function commandLine(server: McpServerConfig): string {
  return [server.command, ...server.args.map((arg) => (/\s/.test(arg) || arg === "" ? `"${arg}"` : arg))].join(" ");
}

function nameProblem(text: string): string | null {
  const name = text.trim();
  if (name === "") return "Write a name for the server, such as files.";
  return /^[A-Za-z0-9_-]{1,64}$/.test(name) ? null : "A name is up to 64 letters, digits, _ and -, with no spaces.";
}

function commandProblem(text: string): string | null {
  return text.trim() === "" ? "Write the program that starts the server, such as npx." : null;
}

function versionProblem(text: string): string | null {
  return text.trim() === "" ? "Write the exact version the server must report, such as 1.4.2." : null;
}

/** The MCP servers, each pinned to an exact version, with a form to add one. */
export function McpServers({ api, servers, onChanged, onNotice, onFailure }: Props) {
  const headId = useId();
  const formId = useId();
  const nameId = useId();
  const versionId = useId();
  const commandId = useId();
  const argsId = useId();
  const [name, setName] = useState("");
  const [command, setCommand] = useState("");
  const [args, setArgs] = useState("");
  const [version, setVersion] = useState("");
  const [nameError, setNameError] = useState<string | null>(null);
  const [commandError, setCommandError] = useState<string | null>(null);
  const [versionError, setVersionError] = useState<string | null>(null);
  // A field is checked when the owner leaves it, once something was typed in it.
  const touched = useRef(new Set<string>());
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [removing, setRemoving] = useState<string | null>(null);
  const nameField = useRef<HTMLInputElement>(null);
  const versionField = useRef<HTMLInputElement>(null);
  const commandField = useRef<HTMLInputElement>(null);
  const [heading, focusHeading] = useFocusLater<HTMLHeadingElement>();

  function onLeave(field: string, check: () => void) {
    if (touched.current.has(field)) check();
  }

  async function add(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    const wrongName = nameProblem(name);
    const wrongVersion = versionProblem(version);
    const wrongCommand = commandProblem(command);
    setNameError(wrongName);
    setVersionError(wrongVersion);
    setCommandError(wrongCommand);
    const first = wrongName ? nameField : wrongVersion ? versionField : wrongCommand ? commandField : null;
    if (first) {
      first.current?.focus();
      return;
    }
    const config: McpServerConfig = {
      name: name.trim(),
      command: command.trim(),
      args: args
        .split(/\r?\n/)
        .map((arg) => arg.trim())
        .filter((arg) => arg !== ""),
      pinned_version: version.trim(),
    };
    setBusy(true);
    setProblem(null);
    try {
      onChanged(await api.addMcpServer(config));
      onNotice(`${config.name} is added. It starts now; its state shows in the table.`);
      setName("");
      setCommand("");
      setArgs("");
      setVersion("");
      touched.current.clear();
    } catch (failure) {
      setProblem(messageOf(failure));
      onFailure(failure);
    } finally {
      setBusy(false);
    }
  }

  const leaving = removing ? servers.find((server) => server.name === removing) : undefined;
  const replaces = name.trim() !== "" && servers.some((server) => server.name === name.trim());

  return (
    <section className="section" aria-labelledby={headId}>
      <div className="section-head">
        <h3 className="section-name focus-target" id={headId} tabIndex={-1} ref={heading}>
          MCP servers
        </h3>
        <span className="count">{count(servers.length, "server", "servers")}</span>
      </div>
      <p className="section-about">
        Each server is pinned to an exact version. A server that reports another version is refused: it is not started, and nothing is asked of it.
      </p>
      <table className="tasks" aria-label="MCP servers">
        <thead>
          <tr>
            <th scope="col">Server</th>
            <th scope="col">Command</th>
            <th scope="col">Pinned version</th>
            <th scope="col">State</th>
            <th scope="col">Tools</th>
            <th scope="col">
              <span className="hidden">Actions</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {servers.map((server) => (
            <tr key={server.name}>
              <td className="mono">{server.name}</td>
              <td className="mono wrap">{commandLine(server)}</td>
              <td className="mono">{server.pinned_version}</td>
              <td className="wrap">
                <span className={`mcp-state state-${server.state}`}>{MCP_STATE_LABEL[server.state] ?? server.state}</span>
                {server.detail && server.state !== "running" ? <span className="cell-note">{sentence(server.detail)}</span> : null}
              </td>
              <td className="wrap">{server.tools.length === 0 ? "None" : <span className="mono">{server.tools.join(", ")}</span>}</td>
              <td className="cell-actions">
                <button type="button" className="danger" aria-label={`Remove the MCP server ${server.name}`} onClick={() => setRemoving(server.name)}>
                  Remove
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {servers.length === 0 ? (
        <div className="empty">
          <p className="empty-title">No MCP server is added.</p>
          <p>Add one below to give agent tasks its tools.</p>
        </div>
      ) : null}

      <form className="form-grid" onSubmit={(event) => void add(event)} noValidate aria-labelledby={formId}>
        <h4 className="form-title" id={formId}>
          Add a server
        </h4>
        <div>
          <label className="field-label" htmlFor={nameId}>
            Name
          </label>
          <input
            id={nameId}
            ref={nameField}
            className="field mono"
            value={name}
            spellCheck={false}
            aria-invalid={nameError !== null}
            aria-describedby={`${nameId}-hint`}
            onChange={(event) => {
              setName(event.target.value);
              setNameError(null);
              touched.current.add("name");
            }}
            onBlur={() => onLeave("name", () => setNameError(nameProblem(name)))}
          />
          <p className={nameError ? "field-error" : "field-hint"} id={`${nameId}-hint`}>
            {nameError ?? (replaces ? "A server has this name. Adding replaces it." : "Letters, digits, _ and -, such as files.")}
          </p>
        </div>
        <div>
          <label className="field-label" htmlFor={versionId}>
            Exact version
          </label>
          <input
            id={versionId}
            ref={versionField}
            className="field mono"
            value={version}
            spellCheck={false}
            aria-invalid={versionError !== null}
            aria-describedby={`${versionId}-hint`}
            onChange={(event) => {
              setVersion(event.target.value);
              setVersionError(null);
              touched.current.add("version");
            }}
            onBlur={() => onLeave("version", () => setVersionError(versionProblem(version)))}
          />
          <p className={versionError ? "field-error" : "field-hint"} id={`${versionId}-hint`}>
            {versionError ?? "The version the server must report, such as 1.4.2. Any other is refused."}
          </p>
        </div>
        <div className="span-2">
          <label className="field-label" htmlFor={commandId}>
            Command
          </label>
          <input
            id={commandId}
            ref={commandField}
            className="field mono"
            value={command}
            spellCheck={false}
            aria-invalid={commandError !== null}
            aria-describedby={`${commandId}-hint`}
            onChange={(event) => {
              setCommand(event.target.value);
              setCommandError(null);
              touched.current.add("command");
            }}
            onBlur={() => onLeave("command", () => setCommandError(commandProblem(command)))}
          />
          <p className={commandError ? "field-error" : "field-hint"} id={`${commandId}-hint`}>
            {commandError ?? "The program that starts the server, such as npx or a full path."}
          </p>
        </div>
        <div className="span-2">
          <label className="field-label" htmlFor={argsId}>
            Arguments
          </label>
          <textarea
            id={argsId}
            className="field mono"
            rows={3}
            value={args}
            spellCheck={false}
            aria-describedby={`${argsId}-hint`}
            onChange={(event) => setArgs(event.target.value)}
          />
          <p className="field-hint" id={`${argsId}-hint`}>
            One argument on each line, as the program takes them.
          </p>
        </div>
        {problem ? (
          <p className="problem span-2" role="alert">
            {problem}
          </p>
        ) : null}
        <div className="actions span-2">
          <button type="submit" className="primary" disabled={busy}>
            Add server
          </button>
        </div>
      </form>

      {leaving ? (
        <ConfirmDialog
          title={`Remove the MCP server "${leaving.name}"?`}
          confirm="Remove server"
          onClose={() => setRemoving(null)}
          onConfirm={async () => {
            try {
              onChanged(await api.removeMcpServer(leaving.name));
              onNotice(`${leaving.name} is removed.`);
              setRemoving(null);
              focusHeading();
            } catch (failure) {
              onFailure(failure);
              throw failure;
            }
          }}
        >
          <p>
            It is stopped, and {leaving.tools.length === 0 ? "its tools leave" : `its ${count(leaving.tools.length, "tool leaves", "tools leave")}`} the registry. To use
            it again, add it again.
          </p>
        </ConfirmDialog>
      ) : null}
    </section>
  );
}
