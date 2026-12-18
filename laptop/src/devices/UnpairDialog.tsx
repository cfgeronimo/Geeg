import { useState } from "react";
import { type DeviceView, messageOf } from "../types";
import { Overlay } from "../ui/Overlay";

interface Props {
  device: DeviceView;
  /** Unpairs the device. It rejects with what the core answered when that was refused. */
  onConfirm: () => Promise<void>;
  onClose: () => void;
}

/** Asks before a device is unpaired, and names it. Cancel has the focus; Escape does nothing. */
export function UnpairDialog({ device, onConfirm, onClose }: Props) {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  async function confirm() {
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
    <Overlay label={`Unpair device "${device.name}"?`} className="dialog" onClose={onClose}>
      <h2 className="dialog-title">Unpair device "{device.name}"?</h2>
      <p>Its key is deleted from this laptop and its connection is closed. The tasks it sent stay. To use it again, pair it with a new code.</p>
      {problem ? (
        <p className="problem" role="alert">
          {problem}
        </p>
      ) : null}
      <div className="actions end">
        <button type="button" onClick={onClose} data-autofocus>
          Cancel
        </button>
        <button type="button" className="danger" disabled={busy} onClick={() => void confirm()}>
          Unpair device
        </button>
      </div>
    </Overlay>
  );
}
