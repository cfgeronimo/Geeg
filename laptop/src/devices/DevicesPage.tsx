import { type RefObject, useEffect, useId, useState } from "react";
import type { Api } from "../api";
import { batteryOf, kindOf, loadOf, statusOf, when } from "../lib/labels";
import { type DeviceView, type ListenerStatus, type PairingView, messageOf } from "../types";
import { DeviceDetail } from "./DeviceDetail";
import { UnpairDialog } from "./UnpairDialog";

interface Props {
  api: Api;
  /** How often the page asks the core again, in milliseconds. */
  pollMs: number;
  onPair: () => void;
  /** The search field, so that "/" can go to it from anywhere on the page. */
  search: RefObject<HTMLInputElement | null>;
  /** Called with what the core answered when an action was refused. */
  onFailure: (failure: unknown) => void;
}

type Over = { kind: "device"; id: string } | { kind: "unpair"; id: string } | null;

const PAGE = 25;

/** Paired devices before unpaired ones, each group by name. */
function ordered(devices: DeviceView[]): DeviceView[] {
  return [...devices].sort((a, b) => Number(a.unpaired) - Number(b.unpaired) || a.name.localeCompare(b.name) || a.id.localeCompare(b.id));
}

/** Where phones can reach the laptop, in words. */
function Reach({ listener }: { listener: ListenerStatus }) {
  if (!listener.running) {
    return (
      <p className="frame-banner problem-line" role="alert">
        {listener.problem ?? "Phones cannot connect: the listener is not running."}
      </p>
    );
  }
  if (!listener.on_network) {
    return listener.held ? (
      <p className="frame-banner">
        This laptop is held on its own address, <span className="mono">127.0.0.1:{listener.port}</span>, by a setting. Phones cannot reach it.
      </p>
    ) : (
      <p className="frame-banner">Phones cannot reach this laptop yet. It opens to the network when you first pair a device.</p>
    );
  }
  if (listener.addresses.length === 0) {
    return <p className="frame-banner">This laptop has no network address right now, so phones cannot reach it.</p>;
  }
  return (
    <p className="frame-banner">
      Phones connect to <span className="mono">{listener.addresses.map((address) => `${address}:${listener.port}`).join(" or ")}</span>.
    </p>
  );
}

/** Every phone that is or was paired with this laptop: a list, with a way to pair another. */
export function DevicesPage({ api, pollMs, onPair, search, onFailure }: Props) {
  const searchId = useId();
  const [phase, setPhase] = useState<"loading" | "ready" | "error">("loading");
  const [error, setError] = useState("");
  const [devices, setDevices] = useState<DeviceView[]>([]);
  const [listener, setListener] = useState<ListenerStatus | null>(null);
  const [pairing, setPairing] = useState<PairingView | null>(null);
  const [query, setQuery] = useState("");
  const [page, setPage] = useState(0);
  const [over, setOver] = useState<Over>(null);
  const [notice, setNotice] = useState("");
  const [attempt, setAttempt] = useState(0);

  // The core is asked again on a timer: a phone comes online, or its battery changes, without
  // anything on this page having caused it.
  useEffect(() => {
    let live = true;
    async function read() {
      try {
        const [nowDevices, nowListener, nowPairing] = await Promise.all([api.listDevices(), api.listenerStatus(), api.pairingStatus()]);
        if (!live) return;
        setDevices(nowDevices);
        setListener(nowListener);
        setPairing(nowPairing);
        setPhase("ready");
      } catch (failure) {
        if (!live) return;
        setError(messageOf(failure));
        setPhase("error");
      }
    }
    void read();
    const timer = window.setInterval(read, pollMs);
    return () => {
      live = false;
      window.clearInterval(timer);
    };
  }, [api, pollMs, attempt]);

  const words = query.trim().toLowerCase();
  const all = ordered(devices);
  const matching = words === "" ? all : all.filter((device) => device.name.toLowerCase().includes(words) || device.model.toLowerCase().includes(words));
  const pages = Math.max(1, Math.ceil(matching.length / PAGE));
  const at = Math.min(page, pages - 1);
  const shown = matching.slice(at * PAGE, at * PAGE + PAGE);
  const open = over ? devices.find((device) => device.id === over.id) : undefined;

  async function unpair(device: DeviceView) {
    try {
      setDevices(await api.unpairDevice(device.id));
      setNotice(`${device.name} is unpaired.`);
      setOver(null);
    } catch (failure) {
      onFailure(failure);
      throw failure;
    }
  }

  return (
    <>
      <div className="page-head">
        <div>
          <h2 className="page-title">Devices</h2>
          <p className="page-about">Phones that are paired with this laptop.</p>
        </div>
        <button type="button" className="primary" onClick={onPair}>
          Pair a device
        </button>
      </div>

      <div className="toolbar">
        <div className="search-field">
          <label htmlFor={searchId}>Search devices</label>
          <input
            id={searchId}
            ref={search}
            type="search"
            className="search"
            placeholder="Name or model  /"
            value={query}
            onChange={(event) => {
              setQuery(event.target.value);
              setPage(0);
            }}
            onKeyDown={(event) => {
              if (event.key === "Escape") {
                setQuery("");
                event.currentTarget.blur();
              }
            }}
          />
        </div>
      </div>

      <p className="notice" role="status">
        {notice}
      </p>

      <div className="frame">
        {phase === "loading" ? <p className="frame-note">Loading devices…</p> : null}
        {phase === "error" ? (
          <div className="frame-note" role="alert">
            <p className="problem-title">The devices cannot be shown.</p>
            <p>{error}</p>
            <button
              type="button"
              onClick={() => {
                setPhase("loading");
                setAttempt((n) => n + 1);
              }}
            >
              Try again
            </button>
          </div>
        ) : null}
        {phase === "ready" ? (
          <>
            {listener ? <Reach listener={listener} /> : null}
            {pairing ? (
              <p className="frame-banner">
                A pairing is open.{" "}
                <button type="button" onClick={onPair}>
                  Continue pairing
                </button>
              </p>
            ) : null}
            {devices.length > 0 && matching.length === 0 ? (
              <p className="frame-banner">
                No device matches “{query.trim()}”.{" "}
                <button type="button" className="quiet" onClick={() => setQuery("")}>
                  Clear search
                </button>
              </p>
            ) : null}
            <div className="table-frame">
              <table className="tasks" aria-label="Devices">
                <thead>
                  <tr>
                    <th scope="col">Name</th>
                    <th scope="col">Status</th>
                    <th scope="col">Kind</th>
                    <th scope="col">Model</th>
                    <th scope="col">Battery</th>
                    <th scope="col">Tasks</th>
                    <th scope="col">Last seen</th>
                  </tr>
                </thead>
                <tbody>
                  {shown.map((device) => (
                    <tr key={device.id}>
                      <td className="cell-name">
                        <button type="button" className="row-link" onClick={() => setOver({ kind: "device", id: device.id })}>
                          {device.name}
                        </button>
                      </td>
                      <td>
                        <span className={`device-status status-${statusOf(device).toLowerCase()}`}>{statusOf(device)}</span>
                      </td>
                      <td>{kindOf(device)}</td>
                      <td>{device.model}</td>
                      <td className="num">{batteryOf(device)}</td>
                      <td className="num">{loadOf(device)}</td>
                      <td className="num">{device.last_seen_at ? when(device.last_seen_at) : "Never"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {devices.length === 0 ? (
                <div className="empty">
                  <p className="empty-title">No device is paired yet.</p>
                  <p>Pair your phone to send tasks from it and to answer approvals there.</p>
                  <button type="button" onClick={onPair}>
                    Pair a device
                  </button>
                </div>
              ) : null}
            </div>
            <div className="pager">
              <span>{matching.length === 0 ? "0 devices" : `${at * PAGE + 1}–${at * PAGE + shown.length} of ${matching.length}`}</span>
              <button type="button" aria-label="Previous page" disabled={at === 0} onClick={() => setPage(at - 1)}>
                Previous
              </button>
              <button type="button" aria-label="Next page" disabled={at >= pages - 1} onClick={() => setPage(at + 1)}>
                Next
              </button>
            </div>
          </>
        ) : null}
      </div>

      {open && over?.kind === "device" ? (
        <DeviceDetail
          api={api}
          device={open}
          onUnpair={() => setOver({ kind: "unpair", id: open.id })}
          onChanged={setDevices}
          onClose={() => setOver(null)}
        />
      ) : null}
      {open && over?.kind === "unpair" ? <UnpairDialog device={open} onConfirm={() => unpair(open)} onClose={() => setOver(null)} /> : null}
    </>
  );
}
