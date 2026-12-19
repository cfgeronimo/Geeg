import { type FormEvent, useId, useRef, useState } from "react";
import { taskClassProblem } from "../lib/labels";
import { type AgentSettings, messageOf } from "../types";
import { InlineEdit } from "../ui/InlineEdit";
import type { Save } from "./SettingsPage";

interface Props {
  settings: AgentSettings;
  save: Save;
  onNotice: (text: string) => void;
}

function classProblem(text: string): string | null {
  if (text.trim() === "") return "Write a task class, such as reports.";
  return taskClassProblem(text);
}

function folderProblem(text: string): string | null {
  return text.trim() === "" ? "Write the folder's full path, such as D:\\work\\reports." : null;
}

/** The folder each task class's runs work in. A class left out gets one in the app's own folder. */
export function Workspaces({ settings, save, onNotice }: Props) {
  const headId = useId();
  const formId = useId();
  const classId = useId();
  const folderId = useId();
  const [taskClass, setTaskClass] = useState("");
  const [folder, setFolder] = useState("");
  const [classError, setClassError] = useState<string | null>(null);
  const [folderError, setFolderError] = useState<string | null>(null);
  const touched = useRef(new Set<string>());
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const classField = useRef<HTMLInputElement>(null);
  const folderField = useRef<HTMLInputElement>(null);
  const entries = Object.entries(settings.workspaces).sort(([a], [b]) => a.localeCompare(b));

  async function act(work: () => Promise<void>) {
    setBusy(true);
    setProblem(null);
    try {
      await work();
    } catch (failure) {
      setProblem(messageOf(failure));
    } finally {
      setBusy(false);
    }
  }

  function add(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    const wrongClass = classProblem(taskClass);
    const wrongFolder = folderProblem(folder);
    setClassError(wrongClass);
    setFolderError(wrongFolder);
    if (wrongClass || wrongFolder) {
      (wrongClass ? classField : folderField).current?.focus();
      return;
    }
    const name = taskClass.trim();
    const path = folder.trim();
    void act(async () => {
      await save((now) => ({ ...now, workspaces: { ...now.workspaces, [name]: path } }));
      onNotice(`Runs of task class ${name} work in ${path}.`);
      setTaskClass("");
      setFolder("");
      touched.current.clear();
    });
  }

  const replaces = taskClass.trim() !== "" && taskClass.trim() in settings.workspaces;

  return (
    <section className="section" aria-labelledby={headId}>
      <div className="section-head">
        <h3 className="section-name" id={headId}>
          Workspaces
        </h3>
      </div>
      <p className="section-about">The folder the runs of a task class work in. A class not listed here gets a folder of its own in the app's folder.</p>
      {problem ? (
        <p className="problem section-problem" role="alert">
          {problem}
        </p>
      ) : null}
      <table className="tasks" aria-label="Workspaces">
        <thead>
          <tr>
            <th scope="col">Task class</th>
            <th scope="col">Folder</th>
            <th scope="col">
              <span className="hidden">Actions</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {entries.map(([name, path]) => (
            <tr key={name}>
              <td className="mono">{name}</td>
              <td>
                <InlineEdit
                  label={`Folder for task class ${name}`}
                  shown={path}
                  initial={path}
                  mono
                  wide
                  check={folderProblem}
                  onKeep={(text) => save((now) => ({ ...now, workspaces: { ...now.workspaces, [name]: text.trim() } }))}
                />
              </td>
              <td className="cell-actions">
                <button
                  type="button"
                  className="quiet"
                  disabled={busy}
                  aria-label={`Use the default folder for task class ${name}`}
                  onClick={() =>
                    void act(async () => {
                      await save((now) => {
                        const workspaces = { ...now.workspaces };
                        delete workspaces[name];
                        return { ...now, workspaces };
                      });
                      onNotice(`Runs of task class ${name} work in the app's own folder again.`);
                    })
                  }
                >
                  Use the default folder
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {entries.length === 0 ? (
        <div className="empty">
          <p>Every task class works in a folder of its own in the app's folder.</p>
        </div>
      ) : null}
      <form className="form-grid" onSubmit={add} noValidate aria-labelledby={formId}>
        <h4 className="form-title" id={formId}>
          Give a task class a folder
        </h4>
        <div>
          <label className="field-label" htmlFor={classId}>
            Task class
          </label>
          <input
            id={classId}
            ref={classField}
            className="field mono"
            value={taskClass}
            spellCheck={false}
            aria-invalid={classError !== null}
            aria-describedby={`${classId}-hint`}
            onChange={(event) => {
              setTaskClass(event.target.value);
              setClassError(null);
              touched.current.add("class");
            }}
            onBlur={() => {
              if (touched.current.has("class")) setClassError(classProblem(taskClass));
            }}
          />
          <p className={classError ? "field-error" : "field-hint"} id={`${classId}-hint`}>
            {classError ?? (replaces ? "This class has a folder. Adding replaces it." : "Letters, digits, -, _ and .")}
          </p>
        </div>
        <div>
          <label className="field-label" htmlFor={folderId}>
            Folder
          </label>
          <input
            id={folderId}
            ref={folderField}
            className="field mono"
            value={folder}
            spellCheck={false}
            aria-invalid={folderError !== null}
            aria-describedby={`${folderId}-hint`}
            onChange={(event) => {
              setFolder(event.target.value);
              setFolderError(null);
              touched.current.add("folder");
            }}
            onBlur={() => {
              if (touched.current.has("folder")) setFolderError(folderProblem(folder));
            }}
          />
          <p className={folderError ? "field-error" : "field-hint"} id={`${folderId}-hint`}>
            {folderError ?? "The full path of a folder on this laptop."}
          </p>
        </div>
        <div className="actions span-2">
          <button type="submit" className="primary" disabled={busy}>
            Add workspace
          </button>
        </div>
      </form>
    </section>
  );
}
