import { type KeyboardEvent, useId, useState } from "react";
import { flushSync } from "react-dom";
import { Overlay } from "../ui/Overlay";

export interface Command {
  id: string;
  label: string;
  /** The key that runs it without the palette, shown beside it. */
  keys?: string;
  run: () => void;
}

interface Props {
  commands: Command[];
  onClose: () => void;
}

/** Every action, by keyboard: type to narrow, arrows to choose, Enter to run. */
export function CommandPalette({ commands, onClose }: Props) {
  const listId = useId();
  const [query, setQuery] = useState("");
  const [chosen, setChosen] = useState(0);
  const words = query.trim().toLowerCase();
  const found = commands.filter((command) => command.label.toLowerCase().includes(words));
  const selected = found.length === 0 ? -1 : Math.min(chosen, found.length - 1);

  // The palette is gone, and the focus back where it was, before the command runs. A command
  // that moves the focus then keeps it.
  function run(command: Command) {
    flushSync(onClose);
    command.run();
  }

  function onKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      if (found.length === 0) return;
      const step = event.key === "ArrowDown" ? 1 : -1;
      setChosen((selected + step + found.length) % found.length);
    } else if (event.key === "Enter") {
      event.preventDefault();
      const command = found[selected];
      if (command) run(command);
    }
  }

  return (
    <Overlay label="Commands" className="palette" onClose={onClose}>
      <input
        className="palette-input"
        role="combobox"
        aria-label="Type a command"
        aria-expanded="true"
        aria-controls={listId}
        aria-activedescendant={selected >= 0 ? `${listId}-${selected}` : undefined}
        autoComplete="off"
        spellCheck={false}
        placeholder="Type a command"
        value={query}
        data-autofocus
        onChange={(event) => {
          setQuery(event.target.value);
          setChosen(0);
        }}
        onKeyDown={onKeyDown}
      />
      <ul className="palette-list" role="listbox" id={listId} aria-label="Commands">
        {found.map((command, index) => (
          <li
            key={command.id}
            id={`${listId}-${index}`}
            role="option"
            aria-selected={index === selected}
            className="palette-item"
            onMouseDown={(event) => {
              event.preventDefault();
              run(command);
            }}
          >
            <span>{command.label}</span>
            {command.keys ? <kbd>{command.keys}</kbd> : null}
          </li>
        ))}
      </ul>
      {found.length === 0 ? <p className="palette-empty">No command matches.</p> : null}
    </Overlay>
  );
}
