import { batteryOf, kindOf, statusOf, when } from "../lib/labels";
import type { DeviceView } from "../types";
import { Overlay } from "../ui/Overlay";

interface Props {
  device: DeviceView;
  /** The owner asked to unpair. The panel closes and a confirmation takes its place. */
  onUnpair: () => void;
  onClose: () => void;
}

/** One device, in a panel beside the list: what it reported, and the way to unpair it. */
export function DeviceDetail({ device, onUnpair, onClose }: Props) {
  const status = statusOf(device);
  return (
    <Overlay label="Device" className="panel" onClose={onClose}>
      <header className="panel-head">
        <span className={`device-status status-${status.toLowerCase()}`}>{status}</span>
        <button type="button" className="quiet" onClick={onClose} data-autofocus>
          Close <kbd>Esc</kbd>
        </button>
      </header>
      <p className="panel-goal">{device.name}</p>
      {device.unpaired ? (
        <p className="note">This device is unpaired: its key is deleted and it cannot connect. Pair it again with a new code to use it.</p>
      ) : (
        <div className="actions">
          <button type="button" className="danger" onClick={onUnpair}>
            Unpair device
          </button>
        </div>
      )}
      <dl className="facts">
        <dt>Kind</dt>
        <dd>{kindOf(device)}</dd>
        <dt>Does</dt>
        <dd>{device.program === "bridge" ? "Sends tasks and answers approvals" : "Runs work tasks"}</dd>
        <dt>Model</dt>
        <dd>{device.model}</dd>
        <dt>System</dt>
        <dd>Android {device.android_version}</dd>
        <dt>App version</dt>
        <dd>{device.app_version}</dd>
        <dt>The phone says its key is kept</dt>
        <dd>{device.key_storage === "keystore" ? "In the phone's keystore" : "In a file on the phone"}</dd>
        <dt>Battery</dt>
        <dd>{batteryOf(device) || "Not reported"}</dd>
        <dt>Network</dt>
        <dd>{device.network ?? "Not reported"}</dd>
        <dt>Paired</dt>
        <dd>{when(device.paired_at)}</dd>
        <dt>Last seen</dt>
        <dd>{device.last_seen_at ? when(device.last_seen_at) : "Never"}</dd>
        <dt>Id</dt>
        <dd className="mono">{device.id}</dd>
      </dl>
    </Overlay>
  );
}
