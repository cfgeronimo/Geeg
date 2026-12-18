import { type FormEvent, useEffect, useRef, useState } from "react";
import type { Api } from "../api";
import { grouped, timeLeft } from "../lib/labels";
import { type ListenerStatus, type PairTier, type PairingView, messageOf } from "../types";

interface Props {
  api: Api;
  /** How often the page asks the core again, in milliseconds. */
  pollMs: number;
  onDone: () => void;
  /** Called with what the core answered when an action was refused. */
  onFailure: (failure: unknown) => void;
}

/** Where the owner is in the flow. `open` follows the pairing the core holds. */
type Phase = { at: "starting" } | { at: "choose" } | { at: "open" } | { at: "paired"; name: string } | { at: "ended" };

const STEPS = ["Choose what the device is", "Type the code on the phone", "Compare the numbers", "Confirm on the phone"];

function stepOf(phase: Phase, pairing: PairingView | null): number {
  if (phase.at === "paired") return STEPS.length;
  if (phase.at !== "open" || !pairing) return 0;
  return pairing.stage === "waiting" ? 1 : pairing.stage === "compare" ? 2 : 3;
}

/** Where a phone connects, or why it cannot. */
function Reach({ listener }: { listener: ListenerStatus | null }) {
  if (!listener) return null;
  if (!listener.running) {
    return (
      <p className="problem" role="alert">
        {listener.problem ?? "Phones cannot connect: the listener is not running."}
      </p>
    );
  }
  if (!listener.on_network) {
    return (
      <p className="note">
        This laptop is held on its own address, <span className="mono">127.0.0.1:{listener.port}</span>. A phone cannot reach it.
      </p>
    );
  }
  if (listener.addresses.length === 0) {
    return (
      <p className="problem" role="alert">
        This laptop has no network address right now, so a phone cannot reach it. Connect the laptop to the same network as the phone.
      </p>
    );
  }
  return (
    <>
      <p className="wizard-label">The laptop's address</p>
      {listener.addresses.map((address) => (
        <p className="wizard-value mono" key={address}>
          {address}:{listener.port}
        </p>
      ))}
      <p className="field-hint">If Windows asks whether Geeg Harness may use the network, allow it for private networks.</p>
    </>
  );
}

/**
 * Pairing one device, step by step: what it is, the code, the six digits, and the phone's own
 * confirmation. The pairing itself lives in the core, so leaving this page loses nothing.
 */
export function PairPage({ api, pollMs, onDone, onFailure }: Props) {
  const [phase, setPhase] = useState<Phase>({ at: "starting" });
  const [tier, setTier] = useState<PairTier>("personal");
  const [pairing, setPairing] = useState<PairingView | null>(null);
  const [listener, setListener] = useState<ListenerStatus | null>(null);
  const [now, setNow] = useState(() => Date.now());
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  /** The phone that answered, so the page can tell a finished pairing from one that ended. */
  const answered = useRef<{ id: string; name: string } | null>(null);
  /** When the pairing on this page was opened, on the laptop's clock. A code is valid for five minutes. */
  const openedAt = useRef(0);
  const noteOpened = (open: PairingView) => {
    openedAt.current = open.expires_at - 300_000;
  };
  const heading = useRef<HTMLHeadingElement>(null);

  // A pairing that is already open is picked up: after a reload, or after a look at another page.
  useEffect(() => {
    let live = true;
    Promise.all([api.pairingStatus(), api.listenerStatus()])
      .then(([open, reach]) => {
        if (!live) return;
        setListener(reach);
        setPairing(open);
        if (open) noteOpened(open);
        setPhase(open ? { at: "open" } : { at: "choose" });
      })
      .catch((failure: unknown) => {
        if (!live) return;
        setProblem(messageOf(failure));
        setPhase({ at: "choose" });
      });
    return () => {
      live = false;
    };
  }, [api]);

  // While a pairing is open the core is asked again and again: the phone's answer, the phone's
  // confirmation and the end of the five minutes all happen away from this page.
  const following = phase.at === "open";
  useEffect(() => {
    if (!following) return;
    let live = true;
    async function read() {
      try {
        const [open, reach] = await Promise.all([api.pairingStatus(), api.listenerStatus()]);
        if (!live) return;
        setNow(Date.now());
        setListener(reach);
        if (open) {
          if (open.device_id) answered.current = { id: open.device_id, name: open.device_name ?? "The device" };
          setPairing(open);
          return;
        }
        // The pairing is gone. It finished if the phone that answered was paired by it: a phone
        // that was paired before, and whose new pairing failed, is still listed as paired.
        const phone = answered.current;
        const devices = phone ? await api.listDevices() : [];
        if (!live) return;
        const paired = devices.find((device) => device.id === phone?.id && !device.unpaired && device.paired_at >= openedAt.current);
        setPairing(null);
        setPhase(paired ? { at: "paired", name: paired.name } : { at: "ended" });
      } catch (failure) {
        if (live) setProblem(messageOf(failure));
      }
    }
    const timer = window.setInterval(read, Math.min(pollMs, 1000));
    return () => {
      live = false;
      window.clearInterval(timer);
    };
  }, [api, pollMs, following]);

  // Each step is announced, and the keyboard starts at its top.
  const step = stepOf(phase, pairing);
  useEffect(() => {
    heading.current?.focus();
  }, [step, phase.at]);

  async function act(work: () => Promise<void>) {
    setBusy(true);
    setProblem(null);
    try {
      await work();
    } catch (failure) {
      setProblem(messageOf(failure));
      onFailure(failure);
    } finally {
      setBusy(false);
    }
  }

  const start = (event: FormEvent) => {
    event.preventDefault();
    void act(async () => {
      answered.current = null;
      const open = await api.openPairing(tier);
      noteOpened(open);
      setPairing(open);
      setNow(Date.now());
      setPhase({ at: "open" });
    });
  };
  const confirm = () => act(async () => setPairing(await api.confirmPairing()));
  /** Ends the pairing. Before a phone answered that is only a change of mind. */
  const cancel = (then: "leave" | "stay") =>
    act(async () => {
      await api.cancelPairing();
      setPairing(null);
      if (then === "leave") onDone();
      else setPhase({ at: "ended" });
    });

  return (
    <div className="wizard">
      <div className="page-head">
        <div>
          <h2 className="page-title">Pair a device</h2>
          <p className="page-about">Do this once for each phone, with the phone in your hand.</p>
        </div>
      </div>

      <ol className="steps" aria-label="Steps">
        {STEPS.map((name, index) => (
          <li key={name} className={index < step ? "step done" : index === step ? "step now" : "step"} aria-current={index === step ? "step" : undefined}>
            <span className="step-number">{index + 1}</span>
            {name}
            {index < step ? <span className="hidden"> (done)</span> : null}
          </li>
        ))}
      </ol>

      <section className="wizard-body" aria-live="polite">
        <h3 className="wizard-title" tabIndex={-1} ref={heading}>
          {phase.at === "paired" ? "Paired" : phase.at === "ended" ? "Not paired" : (STEPS[step] ?? "")}
        </h3>

        {phase.at === "starting" ? <p className="frame-note">Loading…</p> : null}

        {phase.at === "choose" ? (
          <form onSubmit={start} noValidate>
            <fieldset className="choices">
              <legend className="wizard-label">What is this device?</legend>
              <label className="choice">
                <input type="radio" name="tier" checked={tier === "personal"} onChange={() => setTier("personal")} />
                <span>
                  <strong>My own phone</strong>
                  <br />
                  It sends tasks and answers approvals. It may see your own tasks.
                </span>
              </label>
              <label className="choice">
                <input type="radio" name="tier" checked={tier === "worker"} onChange={() => setTier("worker")} />
                <span>
                  <strong>A worker phone</strong>
                  <br />
                  It runs work the laptop hands out. It never sees your own tasks.
                </span>
              </label>
            </fieldset>
            <p className="field-hint">The device cannot choose this itself. To change it later, unpair the device and pair it again.</p>
            {problem ? (
              <p className="problem" role="alert">
                {problem}
              </p>
            ) : null}
            <div className="actions end wizard-actions">
              <button type="button" className="quiet" onClick={onDone}>
                Cancel
              </button>
              <button type="submit" className="primary" disabled={busy}>
                Show code
              </button>
            </div>
          </form>
        ) : null}

        {phase.at === "open" && pairing?.stage === "waiting" ? (
          <>
            <p>On the phone, open the Geeg bridge and choose to pair. Type the laptop's address and this code.</p>
            <Reach listener={listener} />
            <p className="wizard-label">The code</p>
            <p className="code mono">{grouped(pairing.code, 4)}</p>
            <p className="field-hint">
              Valid for {timeLeft(pairing.expires_at, now)}, for one use. The code is never sent over the network: only you carry it to the phone.
            </p>
          </>
        ) : null}

        {phase.at === "open" && pairing?.stage === "compare" ? (
          <>
            <p>
              {pairing.device_name} ({pairing.device_model}) answered. The phone shows six digits too.
            </p>
            <p className="wizard-label">The digits on this laptop</p>
            <p className="code mono">{grouped(pairing.check_string ?? "", 3)}</p>
            <p className="note">Go on only if the phone shows exactly these digits. If they differ, something between the two changed the exchange.</p>
          </>
        ) : null}

        {phase.at === "open" && pairing?.stage === "confirmed" ? (
          <>
            <p>Now confirm on the phone that the digits match. The laptop stores the device as soon as the phone has confirmed.</p>
            <p className="field-hint">Time left: {timeLeft(pairing.expires_at, now)}.</p>
          </>
        ) : null}

        {phase.at === "open" && problem ? (
          <p className="problem" role="alert">
            {problem}
          </p>
        ) : null}

        {phase.at === "open" && pairing ? (
          <div className="actions end wizard-actions">
            {pairing.stage === "compare" ? (
              <>
                <button type="button" className="danger" disabled={busy} onClick={() => void cancel("stay")}>
                  They do not match
                </button>
                <button type="button" className="primary" disabled={busy} onClick={() => void confirm()}>
                  They match
                </button>
              </>
            ) : (
              <button type="button" disabled={busy} onClick={() => void cancel("leave")}>
                Cancel pairing
              </button>
            )}
          </div>
        ) : null}

        {phase.at === "paired" ? (
          <>
            <p className="result-good">{phase.name} is paired.</p>
            <p>It can connect from now on without a code. The phone keeps this laptop's fingerprint, and the laptop keeps the phone's key.</p>
            <div className="actions end wizard-actions">
              <button type="button" className="primary" onClick={onDone}>
                Show devices
              </button>
            </div>
          </>
        ) : null}

        {phase.at === "ended" ? (
          <>
            <p className="result-bad">The pairing ended and no device was paired.</p>
            <p>The code ran out, the digits did not match, or one side said no. A code is good for one try, so start again with a new one.</p>
            <div className="actions end wizard-actions">
              <button type="button" className="quiet" onClick={onDone}>
                Show devices
              </button>
              <button
                type="button"
                className="primary"
                onClick={() => {
                  setProblem(null);
                  setPhase({ at: "choose" });
                }}
              >
                Start again
              </button>
            </div>
          </>
        ) : null}
      </section>
    </div>
  );
}
