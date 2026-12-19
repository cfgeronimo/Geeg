import { type KeyboardEvent, useEffect, useId, useRef, useState } from "react";
import { messageOf } from "../types";

interface Props {
  /** What the value is, in words: "Daily cap for Anthropic". The field is named by it. */
  label: string;
  /** The value as it is shown. */
  shown: string;
  /** What the field holds when it opens. */
  initial: string;
  /** Says what is wrong with what was typed, or null when it can be kept. */
  check?: (text: string) => string | null;
  /** Keeps what was typed. It rejects with what the core answered when that was refused. */
  onKeep: (text: string) => Promise<void>;
  inputMode?: "text" | "decimal" | "numeric";
  mono?: boolean;
  /** A wider box, for a folder or a model id. */
  wide?: boolean;
  /** Values to offer while the owner types. */
  suggestions?: readonly string[];
}

/**
 * One value changed where it is shown, as a phone's power group is: the value and its field share
 * one place, Enter keeps what was typed, Escape leaves the value as it was, and leaving the field
 * keeps it too. What cannot be kept is said beside the field, which stays open.
 */
export function InlineEdit({ label, shown, initial, check, onKeep, inputMode = "text", mono = false, wide = false, suggestions }: Props) {
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(initial);
  const [problem, setProblem] = useState<string | null>(null);
  const display = useRef<HTMLButtonElement>(null);
  const returning = useRef(false);
  // Set once Enter, Escape or a blur has decided, so that the blur of the field closing does not
  // decide a second time.
  const decided = useRef(false);
  const problemId = useId();
  const listId = useId();

  // When the field closes by keyboard, the focus goes back to the value it replaced.
  useEffect(() => {
    if (!editing && returning.current) {
      returning.current = false;
      display.current?.focus();
    }
  }, [editing]);

  function leave(returnFocus: boolean) {
    returning.current = returnFocus;
    setProblem(null);
    setEditing(false);
  }

  async function keep(returnFocus: boolean) {
    if (text.trim() === initial.trim()) {
      leave(returnFocus);
      return;
    }
    const wrong = check?.(text) ?? null;
    if (wrong) {
      decided.current = false;
      setProblem(wrong);
      return;
    }
    try {
      await onKeep(text);
      leave(returnFocus);
    } catch (failure) {
      decided.current = false;
      setProblem(messageOf(failure));
    }
  }

  function onKey(event: KeyboardEvent<HTMLInputElement>) {
    if (event.key === "Enter") {
      event.preventDefault();
      decided.current = true;
      void keep(true);
    } else if (event.key === "Escape") {
      // Escape here leaves the field, not the page or the panel around it.
      event.preventDefault();
      event.stopPropagation();
      decided.current = true;
      setText(initial);
      leave(true);
    }
  }

  const box = ["cell-edit", wide ? "wide" : ""].filter(Boolean).join(" ");
  return (
    <>
      <span className={box}>
        <button
          type="button"
          className={mono ? "cell-display mono" : "cell-display"}
          ref={display}
          hidden={editing}
          aria-label={`${label}: ${shown}. Change it`}
          onClick={() => {
            setText(initial);
            setProblem(null);
            decided.current = false;
            setEditing(true);
          }}
        >
          {shown}
        </button>
        {editing ? (
          <input
            className={mono ? "cell-input mono" : "cell-input"}
            aria-label={label}
            value={text}
            autoFocus
            inputMode={inputMode}
            spellCheck={false}
            list={suggestions ? listId : undefined}
            aria-invalid={problem !== null}
            aria-describedby={problem ? problemId : undefined}
            onChange={(event) => {
              setText(event.target.value);
              setProblem(null);
            }}
            onKeyDown={onKey}
            onBlur={() => {
              if (!decided.current) {
                decided.current = true;
                void keep(false);
              }
            }}
          />
        ) : null}
      </span>
      {editing && suggestions ? (
        <datalist id={listId}>
          {suggestions.map((value) => (
            <option key={value} value={value} />
          ))}
        </datalist>
      ) : null}
      {problem ? (
        <span className="cell-problem" id={problemId} role="alert">
          {problem}
        </span>
      ) : null}
    </>
  );
}
