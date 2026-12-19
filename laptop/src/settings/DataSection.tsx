import { useEffect, useId, useRef, useState } from "react";
import type { Api } from "../api";
import { count, number, sizeOf, when } from "../lib/labels";
import { type BackupInfo, type ExportInfo, messageOf } from "../types";
import { ConfirmDialog } from "../ui/ConfirmDialog";

interface Props {
  api: Api;
  /** Called with what the core answered when an action was refused. */
  onFailure: (failure: unknown) => void;
}

/** The four actions, each started by its own button. */
type Action = "backup" | "export" | "restore" | "import";

/** Where the section is: at rest, busy with one step, asking first, or waiting for the app to start again. */
type Step =
  | { at: "idle" }
  | { at: "busy"; doing: string }
  | { at: "export" }
  | { at: "restore"; info: BackupInfo }
  | { at: "import"; info: ExportInfo }
  | { at: "restarting" };

/** A sentence about files the database named but the disk no longer had, or nothing when there were none. */
function missingFiles(missing: number | undefined, made: "backup" | "export"): string {
  if (!missing) return "";
  const files = count(missing, "file", "files");
  return ` ${files} named in the database ${missing === 1 ? "was" : "were"} missing from the disk when the ${made} was made, so ${missing === 1 ? "it is" : "they are"} not in it.`;
}

/** An export's tables and their rows: "devices 2, log 1,100, tasks 40". */
function tablesOf(tables: Record<string, number>): string {
  const entries = Object.entries(tables).filter(([, rows]) => typeof rows === "number");
  return entries.length === 0 ? "None" : entries.map(([name, rows]) => `${name} ${number(rows)}`).join(", ");
}

/**
 * Backup, export, restore and import. Each action asks the core to open the system's folder
 * picker first; closing the picker does nothing. A restore or an import is checked, named in a
 * question, and then carried out by the app starting again.
 */
export function DataSection({ api, onFailure }: Props) {
  const headId = useId();
  const [step, setStep] = useState<Step>({ at: "idle" });
  const [notice, setNotice] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  const buttons = useRef<Partial<Record<Action, HTMLButtonElement | null>>>({});
  // The button an action started from is disabled while it runs, which takes the focus from it.
  // Once the section is at rest again, the focus goes back to that button.
  const [returnTo, setReturnTo] = useState<Action | null>(null);
  useEffect(() => {
    if (returnTo !== null && step.at === "idle") {
      buttons.current[returnTo]?.focus();
      setReturnTo(null);
    }
  }, [returnTo, step]);

  const blocked = step.at === "busy" || step.at === "restarting";
  const doing = step.at === "busy" ? step.doing : step.at === "restarting" ? "Restarting…" : "";

  function begin() {
    setNotice("");
    setProblem(null);
  }

  function rest(from: Action) {
    setStep({ at: "idle" });
    setReturnTo(from);
  }

  function fail(from: Action, failure: unknown) {
    setProblem(messageOf(failure));
    onFailure(failure);
    rest(from);
  }

  /** The folder the owner picks. Null when the picker was closed, or could not be opened. */
  async function chooseFolder(from: Action): Promise<string | null> {
    setStep({ at: "busy", doing: "Choosing a folder…" });
    try {
      const folder = await api.pickFolder();
      if (folder === null) rest(from);
      return folder;
    } catch (failure) {
      fail(from, failure);
      return null;
    }
  }

  /** One step, with the section busy and saying so. Null when the core refused it; the section then says why. */
  async function busyWith<T>(from: Action, doing: string, work: () => Promise<T>): Promise<T | null> {
    setStep({ at: "busy", doing });
    try {
      return await work();
    } catch (failure) {
      fail(from, failure);
      return null;
    }
  }

  async function makeBackup() {
    begin();
    const folder = await chooseFolder("backup");
    if (folder === null) return;
    const made = await busyWith("backup", "Making the backup…", () => api.makeBackup(folder));
    if (made === null) return;
    setNotice(`Backup made in ${made.folder}: ${count(made.files, "file", "files")}, ${sizeOf(made.bytes)}.${missingFiles(made.missing_artifacts?.length, "backup")}`);
    rest("backup");
  }

  async function writeExport() {
    const folder = await chooseFolder("export");
    if (folder === null) return;
    const made = await busyWith("export", "Writing the export…", () => api.writeExport(folder));
    if (made === null) return;
    setNotice(`Export written in ${made.folder}: ${count(made.rows, "row", "rows")} and ${count(made.artifacts, "file", "files")}.${missingFiles(made.missing_artifacts?.length, "export")}`);
    rest("export");
  }

  async function checkBackup() {
    begin();
    const folder = await chooseFolder("restore");
    if (folder === null) return;
    const info = await busyWith("restore", "Checking the backup…", () => api.checkBackup(folder));
    if (info !== null) setStep({ at: "restore", info });
  }

  async function checkExport() {
    begin();
    const folder = await chooseFolder("import");
    if (folder === null) return;
    const info = await busyWith("import", "Checking the export…", () => api.checkExport(folder));
    if (info !== null) setStep({ at: "import", info });
  }

  /** Hands the folder to the core, which starts the app again. Nothing else happens here meanwhile. */
  async function startAgain(from: Action, work: () => Promise<void>) {
    setStep({ at: "restarting" });
    try {
      await work();
    } catch (failure) {
      fail(from, failure);
    }
  }

  function button(action: Action, label: string, onClick: () => void) {
    return (
      <button
        type="button"
        disabled={blocked}
        ref={(element) => {
          buttons.current[action] = element;
        }}
        onClick={onClick}
      >
        {label}
      </button>
    );
  }

  return (
    <section className="section" aria-labelledby={headId}>
      <div className="section-head">
        <h3 className="section-name" id={headId}>
          Backup and export
        </h3>
      </div>
      <div className="section-about">
        <p>A backup is a copy of everything the app holds, as encrypted as the app keeps it. It can be restored only under this Windows account on this computer.</p>
        <p>
          An export is plain, readable text of every task, run, log entry, memory entry and device, with no key of any kind. Keep it for the day the Windows profile is
          lost: it can be imported into a new one.
        </p>
      </div>
      {problem ? (
        <p className="problem section-problem" role="alert">
          {problem}
        </p>
      ) : null}
      {notice ? (
        <p className="notice section-notice" role="status">
          {notice}
        </p>
      ) : null}
      <div className="data-actions">
        <div className="actions">
          {button("backup", "Make a backup…", () => void makeBackup())}
          {button("export", "Write an export…", () => {
            begin();
            setStep({ at: "export" });
          })}
        </div>
        <div className="actions">
          {button("restore", "Restore a backup…", () => void checkBackup())}
          {button("import", "Import an export…", () => void checkExport())}
        </div>
      </div>
      <p className="section-busy" aria-live="polite">
        {doing}
      </p>

      {step.at === "export" ? (
        <ConfirmDialog
          title="Write an export?"
          confirm="Write the export"
          danger={false}
          onClose={() => setStep({ at: "idle" })}
          onConfirm={async () => {
            void writeExport();
          }}
        >
          <p>An export is plain text: anyone who opens the folder can read your tasks, logs and memory. It holds no keys.</p>
        </ConfirmDialog>
      ) : null}
      {step.at === "restore" ? (
        <ConfirmDialog
          title={`Restore the backup made on ${when(step.info.made_at)}?`}
          confirm="Restore and restart"
          onClose={() => setStep({ at: "idle" })}
          onConfirm={async () => {
            void startAgain("restore", () => api.restoreBackup(step.info.folder));
          }}
        >
          <p>
            The app starts again with what the backup holds. What it holds now is moved to a folder named replaced-… inside its data folder, not deleted. Phones
            paired since the backup must be paired again, and phones unpaired since the backup are trusted again: unpair them again on the Devices page.
            {missingFiles(step.info.missing_artifacts, "backup")}
          </p>
          <dl className="facts">
            <dt>Folder</dt>
            <dd className="mono">{step.info.folder}</dd>
            <dt>It holds</dt>
            <dd>{`${count(step.info.files, "file", "files")}, ${sizeOf(step.info.bytes)}`}</dd>
          </dl>
        </ConfirmDialog>
      ) : null}
      {step.at === "import" ? (
        <ConfirmDialog
          title={`Import the export made on ${when(step.info.made_at)}?`}
          confirm="Import and restart"
          onClose={() => setStep({ at: "idle" })}
          onConfirm={async () => {
            void startAgain("import", () => api.importExport(step.info.folder));
          }}
        >
          <p>
            {`${count(step.info.rows, "row", "rows")} and ${count(step.info.artifacts, "file", "files")} go into a new database with a new key. The app starts again; what it holds now is moved aside, not deleted.${missingFiles(step.info.missing_artifacts, "export")}`}
          </p>
          <p>
            Import only an export you made yourself. Nothing in it acts for you: tasks that had not ended are canceled, every phone must be paired again, grants are
            withdrawn, MCP servers are switched off and tools go back to their default classes.
          </p>
          <dl className="facts">
            <dt>Folder</dt>
            <dd className="mono">{step.info.folder}</dd>
            <dt>Tables</dt>
            <dd>{tablesOf(step.info.tables)}</dd>
          </dl>
        </ConfirmDialog>
      ) : null}
    </section>
  );
}
