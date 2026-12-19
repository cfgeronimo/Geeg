import { type KeyboardEvent, useEffect, useRef, useState } from "react";
import type { Api } from "../api";
import { batteryOf, heatOf, kindOf, shortId, statusOf, when } from "../lib/labels";
import { type DeviceView, messageOf } from "../types";
import { Overlay } from "../ui/Overlay";

interface Props {
  api: Api;
  device: DeviceView;
  /** The owner asked to unpair. The panel closes and a confirmation takes its place. */
  onUnpair: () => void;
  /** The core answered with the devices as they are now. */
  onChanged: (devices: DeviceView[]) => void;
  onClose: () => void;
}

/**
 * A phone's power group, changed where it is shown: the value and the field share one place,
 * Enter keeps what was typed and Escape leaves the group as it was.
 */
function PowerGroup({ api, device, onChanged }: { api: Api; device: DeviceView; onChanged: (devices: DeviceView[]) => void }) {
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(device.power_group ?? "");
  const [problem, setProblem] = useState<string | null>(null);
  const shown = useRef<HTMLButtonElement>(null);
  const returning = useRef(false);

  // When the field closes, the focus goes back to the value it replaced.
  useEffect(() => {
    if (!editing && returning.current) {
      returning.current = false;
      shown.current?.focus();
    }
  }, [editing]);

  // Set once Enter or Escape has decided, so that the blur of the field closing does not
  // decide a second time.
  const decided = useRef(false);

  /** Closes the field. The focus goes back to the value only when the keyboard closed it. */
  function leave(returnFocus = true) {
    returning.current = returnFocus;
    setProblem(null);
    setEditing(false);
  }

  async function keep(returnFocus: boolean) {
    const group = text.trim() === "" ? null : text.trim();
    if (group === (device.power_group ?? null)) {
      leave(returnFocus);
      return;
    }
    try {
      onChanged(await api.setPowerGroup(device.id, group));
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
      // Escape here leaves the field, not the panel.
      event.preventDefault();
      event.stopPropagation();
      decided.current = true;
      setText(device.power_group ?? "");
      leave();
    }
  }

  return (
    <>
      <span className="cell-edit">
        <button
          type="button"
          className="cell-display"
          ref={shown}
          hidden={editing}
          aria-label={`Power group: ${device.power_group ?? "none"}. Change it`}
          onClick={() => {
            setText(device.power_group ?? "");
            decided.current = false;
            setEditing(true);
          }}
        >
          {device.power_group ?? "None"}
        </button>
        {editing ? (
          <input
            className="cell-input"
            aria-label="Power group"
            value={text}
            autoFocus
            onChange={(event) => setText(event.target.value)}
            onKeyDown={onKey}
            onBlur={() => {
              // Leaving the field by mouse or Tab keeps what was typed, as Enter does.
              if (!decided.current) {
                decided.current = true;
                void keep(false);
              }
            }}
          />
        ) : null}
      </span>
      {problem ? (
        <span className="problem" role="alert">
          {problem}
        </span>
      ) : null}
    </>
  );
}

/** One device, in a panel beside the list: what it reported, what it runs, and the way to unpair it. */
export function DeviceDetail({ api, device, onUnpair, onChanged, onClose }: Props) {
  const status = statusOf(device);
  const worker = device.program === "worker";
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
        <dd>{worker ? "Runs work tasks" : "Sends tasks and answers approvals"}</dd>
        <dt>Tasks</dt>
        <dd>{worker ? `${device.free_slots ?? device.slots - device.running.length} of ${device.slots} free` : "Takes no work"}</dd>
        {worker ? (
          <>
            <dt>Runs now</dt>
            <dd>
              {device.running.length === 0
                ? "Nothing"
                : device.running.map((id) => (
                    <span key={id} className="mono">
                      {shortId(id)}{" "}
                    </span>
                  ))}
            </dd>
            <dt>Can do</dt>
            <dd>{device.capabilities.length > 0 ? device.capabilities.join(", ") : "Nothing reported"}</dd>
            <dt>Power group</dt>
            <dd>{device.unpaired ? (device.power_group ?? "None") : <PowerGroup api={api} device={device} onChanged={onChanged} />}</dd>
          </>
        ) : null}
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
        {worker ? (
          <>
            <dt>Heat</dt>
            <dd>{heatOf(device)}</dd>
            <dt>Free storage</dt>
            <dd>{device.storage_free_mb === null ? "Not reported" : `${device.storage_free_mb.toLocaleString("en-US")} MB`}</dd>
            <dt>Shizuku</dt>
            <dd>{device.shizuku_running === null ? "Not reported" : device.shizuku_running ? "Running" : "Not running"}</dd>
            <dt>Last heartbeat</dt>
            <dd>{device.last_heartbeat_at ? when(device.last_heartbeat_at) : "None in this session"}</dd>
          </>
        ) : null}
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
