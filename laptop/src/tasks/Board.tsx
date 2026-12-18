import type { KeyboardEvent } from "react";
import { STATE_LABEL, shortId } from "../lib/labels";
import { STATES, type TaskView } from "../types";

interface Props {
  tasks: TaskView[];
  onOpen: (id: string) => void;
}

/** One column for each state. A column stays when it is empty. */
export function Board({ tasks, onOpen }: Props) {
  // Arrow keys move among cards: up and down within a column, left and right between columns.
  function onKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    const step = { ArrowUp: [0, -1], ArrowDown: [0, 1], ArrowLeft: [-1, 0], ArrowRight: [1, 0] }[event.key];
    const here = document.activeElement;
    if (!step || !(here instanceof HTMLElement) || !here.dataset.card) return;
    const columns = [...event.currentTarget.querySelectorAll<HTMLElement>("[data-column]")].map((column) => [
      ...column.querySelectorAll<HTMLElement>("[data-card]"),
    ]);
    const x = columns.findIndex((cards) => cards.includes(here));
    const y = columns[x]?.indexOf(here) ?? -1;
    if (x < 0 || y < 0) return;
    const [dx, dy] = step as [number, number];
    let target: HTMLElement | undefined;
    if (dy !== 0) {
      target = columns[x]?.[y + dy];
    } else {
      for (let next = x + dx; next >= 0 && next < columns.length; next += dx) {
        const cards = columns[next] ?? [];
        if (cards.length > 0) {
          target = cards[Math.min(y, cards.length - 1)];
          break;
        }
      }
    }
    if (target) {
      event.preventDefault();
      target.focus();
    }
  }

  return (
    <div className="board" onKeyDown={onKeyDown}>
      {STATES.map((state) => {
        const cards = tasks.filter((task) => task.state === state).sort((a, b) => b.priority - a.priority || a.created_at - b.created_at);
        return (
          <section key={state} className={`column state-${state}`} aria-label={STATE_LABEL[state]} data-column>
            <header className="column-head">
              <h3 className="column-name">{STATE_LABEL[state]}</h3>
              <span className="count">{cards.length}</span>
            </header>
            <ul className="cards">
              {cards.map((task) => (
                <li key={task.id}>
                  <button
                    type="button"
                    className="card"
                    data-card="1"
                    // Read out as one sentence: the spans below run together without it.
                    aria-label={`${task.goal}. ${STATE_LABEL[state]}${task.attempt > 0 ? `, try ${task.attempt}` : ""}${task.error ? `, ${task.error.code}` : ""}`}
                    onClick={() => onOpen(task.id)}
                  >
                    <span className="card-goal">{task.goal}</span>
                    <span className="card-meta">
                      {" "}
                      {shortId(task.id)}
                      {task.attempt > 0 ? ` · try ${task.attempt}` : ""}
                      {task.priority !== 0 ? ` · priority ${task.priority}` : ""}
                    </span>
                    {task.error ? <span className="card-error"> {task.error.code}</span> : null}
                  </button>
                </li>
              ))}
            </ul>
          </section>
        );
      })}
    </div>
  );
}
