import { useCallback, useEffect, useRef, useState } from "react";
import type { Api } from "../api";
import { type AgentSettings, type MemoryView, type ProviderKeyView, type SpendView, messageOf } from "../types";
import { DataSection } from "./DataSection";
import { MemorySection } from "./MemorySection";
import { Models } from "./Models";
import { Providers } from "./Providers";
import { Limits, Prices, SpendAndCaps } from "./Sections";
import { Workspaces } from "./Workspaces";

interface Props {
  api: Api;
  /** How often the spend of the day is asked again, in milliseconds. */
  pollMs: number;
  /** Called with what the core answered when an action was refused. */
  onFailure: (failure: unknown) => void;
}

/**
 * Changes the settings of agent runs. The core keeps them as one setting, so each change sends
 * them whole, made from the newest copy the screen has. It rejects with what the core answered.
 */
export type Save = (change: (now: AgentSettings) => AgentSettings) => Promise<void>;

/** Providers and their keys, the models of each role, what runs may spend, and the notes runs are given. */
export function SettingsPage({ api, pollMs, onFailure }: Props) {
  const [phase, setPhase] = useState<"loading" | "ready" | "error">("loading");
  const [error, setError] = useState("");
  const [settings, setSettings] = useState<AgentSettings | null>(null);
  const [keys, setKeys] = useState<ProviderKeyView[]>([]);
  const [spend, setSpend] = useState<SpendView | null>(null);
  const [memory, setMemory] = useState<MemoryView[]>([]);
  const [keysProblem, setKeysProblem] = useState<string | null>(null);
  const [memoryProblem, setMemoryProblem] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [notice, setNotice] = useState("");
  const latest = useRef<AgentSettings | null>(null);

  // The settings themselves are needed for the page. The keys, the spend and the memory each
  // say in their own section when they cannot be read, and the rest of the page still works.
  useEffect(() => {
    let live = true;
    void Promise.allSettled([api.agentSettings(), api.providerKeys(), api.spendToday(), api.listMemory()]).then(
      ([nowSettings, nowKeys, nowSpend, nowMemory]) => {
        if (!live) return;
        if (nowSettings.status === "rejected") {
          setError(messageOf(nowSettings.reason));
          setPhase("error");
          return;
        }
        latest.current = nowSettings.value;
        setSettings(nowSettings.value);
        setKeys(nowKeys.status === "fulfilled" ? nowKeys.value : []);
        setKeysProblem(nowKeys.status === "rejected" ? messageOf(nowKeys.reason) : null);
        setSpend(nowSpend.status === "fulfilled" ? nowSpend.value : null);
        setMemory(nowMemory.status === "fulfilled" ? nowMemory.value : []);
        setMemoryProblem(nowMemory.status === "rejected" ? messageOf(nowMemory.reason) : null);
        setPhase("ready");
      },
    );
    return () => {
      live = false;
    };
  }, [api, attempt]);

  // Runs spend while the owner looks: the day's spend is asked again on a timer.
  const ready = phase === "ready";
  useEffect(() => {
    if (!ready) return;
    let live = true;
    const timer = window.setInterval(() => {
      api.spendToday().then(
        (now) => {
          if (live) setSpend(now);
        },
        () => {},
      );
    }, pollMs);
    return () => {
      live = false;
      window.clearInterval(timer);
    };
  }, [api, pollMs, ready]);

  const save: Save = useCallback(
    async (change: (now: AgentSettings) => AgentSettings) => {
      const now = latest.current;
      if (!now) return;
      try {
        const kept = await api.setAgentSettings(change(now));
        latest.current = kept;
        setSettings(kept);
        // A cap may have changed, and with it what is left today.
        api.spendToday().then(setSpend, () => {});
      } catch (failure) {
        onFailure(failure);
        throw failure;
      }
    },
    [api, onFailure],
  );

  return (
    <>
      <div className="page-head">
        <div>
          <h2 className="page-title">Settings</h2>
          <p className="page-about">Providers and their keys, the model of each role, what runs may spend, and the notes runs are given.</p>
        </div>
      </div>

      <p className="notice" role="status">
        {notice}
      </p>

      {phase === "loading" ? <p className="frame-note section">Loading the settings…</p> : null}
      {phase === "error" ? (
        <div className="frame-note section" role="alert">
          <p className="problem-title">The settings cannot be shown.</p>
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

      {phase === "ready" && settings ? (
        <>
          <Providers api={api} keys={keys} loadProblem={keysProblem} onChanged={setKeys} onNotice={setNotice} onFailure={onFailure} />
          <SpendAndCaps settings={settings} spend={spend} save={save} />
          <Models settings={settings} keys={keys} save={save} />
          <Limits settings={settings} save={save} />
          <Workspaces settings={settings} save={save} onNotice={setNotice} />
          <MemorySection
            api={api}
            settings={settings}
            entries={memory}
            loadProblem={memoryProblem}
            onChanged={setMemory}
            onNotice={setNotice}
            onFailure={onFailure}
          />
          <DataSection api={api} onFailure={onFailure} />
          <Prices prices={settings.prices} />
        </>
      ) : null}
    </>
  );
}
