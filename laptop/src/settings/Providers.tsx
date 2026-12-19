import { useId, useState } from "react";
import type { Api } from "../api";
import { type Provider, type ProviderKeyView, messageOf } from "../types";
import { ConfirmDialog } from "../ui/ConfirmDialog";
import { useFocusLater } from "../ui/focusLater";

interface Props {
  api: Api;
  keys: ProviderKeyView[];
  /** Why the providers could not be read, when they could not. */
  loadProblem: string | null;
  /** The core answered with the providers as they are now. */
  onChanged: (keys: ProviderKeyView[]) => void;
  onNotice: (text: string) => void;
  /** Called with what the core answered when an action was refused. */
  onFailure: (failure: unknown) => void;
}

/**
 * Each provider, whether the laptop keeps its key, and the ways to give one. A key never passes
 * through this screen: there is no field for it. The owner copies it, and the app takes it from
 * the clipboard and empties the clipboard; or the app takes it from its environment variable.
 */
export function Providers({ api, keys, loadProblem, onChanged, onNotice, onFailure }: Props) {
  const headId = useId();
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [forgetting, setForgetting] = useState<Provider | null>(null);
  const [heading, focusHeading] = useFocusLater<HTMLHeadingElement>();

  async function act(work: () => Promise<ProviderKeyView[]>, done: string) {
    setBusy(true);
    setProblem(null);
    try {
      onChanged(await work());
      onNotice(done);
    } catch (failure) {
      setProblem(messageOf(failure));
      onFailure(failure);
    } finally {
      setBusy(false);
    }
  }

  const leaving = forgetting ? keys.find((key) => key.provider === forgetting) : undefined;

  return (
    <section className="section" aria-labelledby={headId}>
      <div className="section-head">
        <h3 className="section-name focus-target" id={headId} tabIndex={-1} ref={heading}>
          Providers
        </h3>
      </div>
      <p className="section-about">
        To give a key, copy it from the provider's console, then press Take the key from the clipboard. The app reads the clipboard once, keeps the key under your
        Windows account, and empties the clipboard. A key is never typed or shown here.
      </p>
      {loadProblem ? (
        <p className="problem section-problem" role="alert">
          The providers cannot be read. {loadProblem}
        </p>
      ) : null}
      {problem ? (
        <p className="problem section-problem" role="alert">
          {problem}
        </p>
      ) : null}
      <table className="tasks" aria-label="Providers">
        <thead>
          <tr>
            <th scope="col">Provider</th>
            <th scope="col">Its key goes to</th>
            <th scope="col">Key</th>
            <th scope="col">Client</th>
            <th scope="col">
              <span className="hidden">Actions</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {keys.map((key) => (
            <tr key={key.provider}>
              <td className="cell-strong">{key.label}</td>
              <td className="mono">{key.host}</td>
              <td>{key.has_key ? <span className="text-good">Kept</span> : "None"}</td>
              <td>
                {key.has_client ? (
                  "Ready"
                ) : (
                  <>
                    Not yet
                    <span className="cell-note">This laptop cannot call {key.label} yet.</span>
                  </>
                )}
              </td>
              <td className="cell-actions">
                <button
                  type="button"
                  disabled={busy}
                  aria-label={`Take the key from the clipboard for ${key.label}`}
                  onClick={() => void act(() => api.keyFromClipboard(key.provider), `The ${key.label} key is kept. The clipboard is empty again.`)}
                >
                  Take the key from the clipboard
                </button>
                {key.env_present ? (
                  <button
                    type="button"
                    disabled={busy}
                    aria-label={`Take it from ${key.env_var} for ${key.label}`}
                    onClick={() => void act(() => api.keyFromEnv(key.provider), `The ${key.label} key is kept, from ${key.env_var}.`)}
                  >
                    Take it from {key.env_var}
                  </button>
                ) : null}
                {key.has_key ? (
                  <button type="button" className="danger" disabled={busy} aria-label={`Forget the key for ${key.label}`} onClick={() => setForgetting(key.provider)}>
                    Forget the key
                  </button>
                ) : null}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {keys.length === 0 && !loadProblem ? (
        <div className="empty">
          <p className="empty-title">No provider is known.</p>
        </div>
      ) : null}
      {leaving ? (
        <ConfirmDialog
          title={`Forget the ${leaving.label} key?`}
          confirm="Forget key"
          onClose={() => setForgetting(null)}
          onConfirm={async () => {
            try {
              onChanged(await api.forgetKey(leaving.provider));
              onNotice(`The ${leaving.label} key is forgotten.`);
              setForgetting(null);
              // Its Forget button is gone with it.
              focusHeading();
            } catch (failure) {
              onFailure(failure);
              throw failure;
            }
          }}
        >
          <p>The key is deleted from this laptop. Agent tasks cannot call {leaving.label} until you give a key again.</p>
        </ConfirmDialog>
      ) : null}
    </section>
  );
}
