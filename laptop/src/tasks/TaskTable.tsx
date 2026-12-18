import { STATE_LABEL, shortId, when } from "../lib/labels";
import type { TaskView } from "../types";

interface Props {
  tasks: TaskView[];
  onOpen: (id: string) => void;
}

/** The same tasks as the board, as rows, newest first. */
export function TaskTable({ tasks, onOpen }: Props) {
  const rows = [...tasks].sort((a, b) => b.created_at - a.created_at);
  return (
    <div className="table-frame">
      <table className="tasks" aria-label="Tasks">
        <thead>
          <tr>
            <th scope="col">Goal</th>
            <th scope="col">State</th>
            <th scope="col">Tries</th>
            <th scope="col">Last error</th>
            <th scope="col">Created</th>
            <th scope="col">Id</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((task) => (
            <tr key={task.id}>
              <td className="cell-goal">
                <button type="button" className="row-link" onClick={() => onOpen(task.id)}>
                  {task.goal}
                </button>
              </td>
              <td>
                <span className={`state-tag state-${task.state}`}>{STATE_LABEL[task.state]}</span>
              </td>
              <td className="num">{task.tries}</td>
              <td>{task.error ? task.error.code : ""}</td>
              <td className="num">{when(task.created_at)}</td>
              <td className="mono">{shortId(task.id)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
