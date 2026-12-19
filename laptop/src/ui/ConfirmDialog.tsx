import { type ReactNode, useState } from "react";
import { messageOf } from "../types";
import { Overlay } from "./Overlay";

interface Props {
  /** The question, naming the exact thing: "Withdraw the grant for shell_run in task class reports?" */
  title: string;
  /** The verb on the button that does it: "Withdraw grant". */
  confirm: string;
  /** What happens, in a sentence or two. */
  children?: ReactNode;
  /** Does it. It rejects with what the core answered when that was refused; the dialog then says why. */
  onConfirm: () => Promise<void>;
  onClose: () => void;
  /** The button looks destructive. Off for a question that only makes sure the owner knows. */
  danger?: boolean;
}

/**
 * Asks before something that cannot simply be taken back, as the unpairing of a device does:
 * Cancel has the focus, and Escape cancels.
 */
export function ConfirmDialog({ title, confirm, children, onConfirm, onClose, danger = true }: Props) {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  async function go() {
    setBusy(true);
    setProblem(null);
    try {
      await onConfirm();
    } catch (failure) {
      setProblem(messageOf(failure));
      setBusy(false);
    }
  }

  return (
    <Overlay label={title} className="dialog" onClose={onClose}>
      <h2 className="dialog-title">{title}</h2>
      {children}
      {problem ? (
        <p className="problem" role="alert">
          {problem}
        </p>
      ) : null}
      <div className="actions end">
        <button type="button" onClick={onClose} data-autofocus>
          Cancel
        </button>
        <button type="button" className={danger ? "danger" : "primary"} disabled={busy} onClick={() => void go()}>
          {confirm}
        </button>
      </div>
    </Overlay>
  );
}
