import { type FormEvent, useId, useRef, useState } from "react";
import type { Api } from "../api";
import { number, taskClassProblem } from "../lib/labels";
import { type MemoryScope, type MemoryView, messageOf } from "../types";
import { Overlay } from "../ui/Overlay";

interface Props {
  api: Api;
  /** The entry to change. Without one the dialog writes a new entry. */
  entry?: MemoryView;
  /** Task classes and workspace folders the settings know, offered while the owner types. */
  classes: readonly string[];
  folders: readonly string[];
  onSaved: (entry: MemoryView) => void;
  /** Called with what the core answered when the entry was refused. */
  onFailure: (failure: unknown) => void;
  onClose: () => void;
}

const TITLE_MOST = 200;
const BODY_MOST = 4_000;

function titleProblem(text: string): string | null {
  if (text.trim() === "") return "Write a title.";
  return text.trim().length > TITLE_MOST ? `A title is at most ${TITLE_MOST} characters.` : null;
}

function bodyProblem(text: string): string | null {
  if (text.trim() === "") return "Write what runs should be told.";
  return text.trim().length > BODY_MOST ? `An entry is at most ${number(BODY_MOST)} characters.` : null;
}

function keyProblem(scope: MemoryScope, text: string): string | null {
  if (scope === "global") return null;
  if (text.trim() === "") return scope === "task_class" ? "Write the task class, such as reports." : "Write the workspace's folder.";
  return scope === "task_class" ? taskClassProblem(text) : null;
}

/** Writes a memory entry, or changes one: its title, what it says, and which runs are given it. */
export function MemoryDialog({ api, entry, classes, folders, onSaved, onFailure, onClose }: Props) {
  const titleId = useId();
  const bodyId = useId();
  const scopeId = useId();
  const keyId = useId();
  const listId = useId();
  const [title, setTitle] = useState(entry?.title ?? "");
  const [body, setBody] = useState(entry?.body ?? "");
  const [scope, setScope] = useState<MemoryScope>(entry?.scope ?? "global");
  const [key, setKey] = useState(entry?.scope_key ?? "");
  const [titleError, setTitleError] = useState<string | null>(null);
  const [bodyError, setBodyError] = useState<string | null>(null);
  const [keyError, setKeyError] = useState<string | null>(null);
  // A field is checked when the owner leaves it, once something was typed in it.
  const touched = useRef(new Set<string>(entry ? ["title", "body", "key"] : []));
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const titleField = useRef<HTMLInputElement>(null);
  const bodyField = useRef<HTMLTextAreaElement>(null);
  const keyField = useRef<HTMLInputElement>(null);
  const heading = entry ? "Edit memory entry" : "New memory entry";

  async function send(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    const wrongTitle = titleProblem(title);
    const wrongBody = bodyProblem(body);
    const wrongKey = keyProblem(scope, key);
    setTitleError(wrongTitle);
    setBodyError(wrongBody);
    setKeyError(wrongKey);
    const first = wrongTitle ? titleField : wrongBody ? bodyField : wrongKey ? keyField : null;
    if (first) {
      first.current?.focus();
      return;
    }
    setBusy(true);
    setProblem(null);
    try {
      const kept = await api.putMemory({
        ...(entry ? { id: entry.id } : {}),
        scope,
        scope_key: scope === "global" ? "" : key.trim(),
        title: title.trim(),
        body: body.trim(),
      });
      onSaved(kept);
    } catch (failure) {
      setProblem(messageOf(failure));
      setBusy(false);
      onFailure(failure);
    }
  }

  const suggestions = scope === "task_class" ? classes : folders;

  return (
    <Overlay label={heading} className="dialog tall" onClose={onClose}>
      <form onSubmit={(event) => void send(event)} noValidate>
        <h2 className="dialog-title">{heading}</h2>
        <label className="field-label" htmlFor={titleId}>
          Title
        </label>
        <input
          id={titleId}
          ref={titleField}
          className="field"
          value={title}
          data-autofocus
          aria-invalid={titleError !== null}
          aria-describedby={`${titleId}-hint`}
          onChange={(event) => {
            setTitle(event.target.value);
            setTitleError(null);
            touched.current.add("title");
          }}
          onBlur={() => {
            if (touched.current.has("title")) setTitleError(titleProblem(title));
          }}
        />
        <p className={titleError ? "field-error" : "field-hint"} id={`${titleId}-hint`}>
          {titleError ?? "A few words that say what the entry is about."}
        </p>
        <label className="field-label" htmlFor={bodyId}>
          What runs are told
        </label>
        <textarea
          id={bodyId}
          ref={bodyField}
          className="field"
          rows={5}
          value={body}
          aria-invalid={bodyError !== null}
          aria-describedby={`${bodyId}-hint`}
          onChange={(event) => {
            setBody(event.target.value);
            setBodyError(null);
            touched.current.add("body");
          }}
          onBlur={() => {
            if (touched.current.has("body")) setBodyError(bodyProblem(body));
          }}
        />
        <p className={bodyError ? "field-error" : "field-hint"} id={`${bodyId}-hint`}>
          {bodyError ?? `In plain words, at most ${number(BODY_MOST)} characters. A key or password written here is replaced before it is kept.`}
        </p>
        <label className="field-label" htmlFor={scopeId}>
          Given to
        </label>
        <select
          id={scopeId}
          className="field"
          value={scope}
          onChange={(event) => {
            setScope(event.target.value as MemoryScope);
            setKeyError(null);
          }}
        >
          <option value="global">Every run</option>
          <option value="task_class">The runs of one task class</option>
          <option value="workspace">The runs in one workspace</option>
        </select>
        {scope !== "global" ? (
          <>
            <label className="field-label" htmlFor={keyId}>
              {scope === "task_class" ? "Task class" : "Workspace folder"}
            </label>
            <input
              id={keyId}
              ref={keyField}
              className="field mono"
              value={key}
              spellCheck={false}
              list={suggestions.length > 0 ? listId : undefined}
              aria-invalid={keyError !== null}
              aria-describedby={`${keyId}-hint`}
              onChange={(event) => {
                setKey(event.target.value);
                setKeyError(null);
                touched.current.add("key");
              }}
              onBlur={() => {
                if (touched.current.has("key")) setKeyError(keyProblem(scope, key));
              }}
            />
            {suggestions.length > 0 ? (
              <datalist id={listId}>
                {suggestions.map((value) => (
                  <option key={value} value={value} />
                ))}
              </datalist>
            ) : null}
            <p className={keyError ? "field-error" : "field-hint"} id={`${keyId}-hint`}>
              {keyError ?? (scope === "task_class" ? "Such as reports." : "The folder exactly as a run shows it under Workspace.")}
            </p>
          </>
        ) : null}
        {problem ? (
          <p className="problem" role="alert">
            {problem}
          </p>
        ) : null}
        <div className="actions end">
          <button type="button" className="quiet" onClick={onClose}>
            Cancel
          </button>
          <button type="submit" className="primary" disabled={busy}>
            {entry ? "Save entry" : "Add entry"}
          </button>
        </div>
      </form>
    </Overlay>
  );
}
