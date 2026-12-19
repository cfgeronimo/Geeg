import { useId } from "react";
import { PROVIDER_LABEL, number, wholeOf } from "../lib/labels";
import { dollarsText, microsOf, usd } from "../lib/money";
import { type AgentSettings, PROVIDERS, type PriceTable, type SpendView } from "../types";
import { InlineEdit } from "../ui/InlineEdit";
import type { Save } from "./SettingsPage";

/** The cap the core uses for a provider without one of the owner's: one dollar a day. */
const DEFAULT_CAP = 1_000_000;

function capProblem(text: string): string | null {
  return microsOf(text) === null ? "Write an amount in dollars, such as 2.50." : null;
}

function wholeProblem(least: number, unit: string) {
  return (text: string) => (wholeOf(text, least) === null ? `Write a whole number of ${unit}, ${number(least)} or more.` : null);
}

/** What each provider cost today, its daily cap, and what is left. A cap is changed where it is shown. */
export function SpendAndCaps({ settings, spend, save }: { settings: AgentSettings; spend: SpendView | null; save: Save }) {
  const headId = useId();
  return (
    <section className="section" aria-labelledby={headId}>
      <div className="section-head">
        <h3 className="section-name" id={headId}>
          Spend and daily caps
        </h3>
        {spend ? <span className="count">{`Today is ${spend.day} on this laptop`}</span> : null}
      </div>
      <p className="section-about">
        Before a model call would take a provider past its cap for the day, the run stops and asks you.
        {spend ? "" : " What was spent today cannot be read right now; the page asks again."}
      </p>
      <table className="tasks" aria-label="Spend and daily caps">
        <thead>
          <tr>
            <th scope="col">Provider</th>
            <th scope="col">Spent today</th>
            <th scope="col">Daily cap</th>
            <th scope="col">Left today</th>
          </tr>
        </thead>
        <tbody>
          {PROVIDERS.map((provider) => {
            const set = settings.daily_caps[provider];
            const cap = set ?? DEFAULT_CAP;
            const spent = spend ? (spend.today_micros[provider] ?? 0) : null;
            return (
              <tr key={provider}>
                <td className="cell-strong">{PROVIDER_LABEL[provider]}</td>
                <td className="num">{spent === null ? "Not known" : usd(spent)}</td>
                <td>
                  <InlineEdit
                    label={`Daily cap for ${PROVIDER_LABEL[provider]}`}
                    shown={set === undefined ? `${usd(cap)} (default)` : usd(cap)}
                    initial={dollarsText(cap)}
                    inputMode="decimal"
                    check={capProblem}
                    onKeep={(text) => save((now) => ({ ...now, daily_caps: { ...now.daily_caps, [provider]: microsOf(text) ?? cap } }))}
                  />
                </td>
                <td className="num">{spent === null ? "Not known" : usd(Math.max(0, cap - spent))}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </section>
  );
}

/** How many runs go at once, how many model calls a run may make, and when a run is compacted. */
export function Limits({ settings, save }: { settings: AgentSettings; save: Save }) {
  const headId = useId();
  return (
    <section className="section" aria-labelledby={headId}>
      <div className="section-head">
        <h3 className="section-name" id={headId}>
          Runs
        </h3>
      </div>
      <dl className="facts settings-facts">
        <dt>Runs at once</dt>
        <dd>
          <InlineEdit
            label="Runs at once"
            shown={number(settings.max_runs)}
            initial={String(settings.max_runs)}
            inputMode="numeric"
            check={wholeProblem(1, "runs")}
            onKeep={(text) => save((now) => ({ ...now, max_runs: wholeOf(text, 1) ?? now.max_runs }))}
          />
          <span className="cell-note">Agent tasks that may run together. The subagents they hand work to do not count.</span>
        </dd>
        <dt>Model calls per run</dt>
        <dd>
          <InlineEdit
            label="Model calls per run"
            shown={number(settings.max_turns)}
            initial={String(settings.max_turns)}
            inputMode="numeric"
            check={wholeProblem(1, "calls")}
            onKeep={(text) => save((now) => ({ ...now, max_turns: wholeOf(text, 1) ?? now.max_turns }))}
          />
          <span className="cell-note">A task may ask for fewer when it is created.</span>
        </dd>
        <dt>Compact a run at</dt>
        <dd>
          <InlineEdit
            label="Compact a run at"
            shown={`${number(settings.compact_at_tokens)} tokens`}
            initial={String(settings.compact_at_tokens)}
            inputMode="numeric"
            check={wholeProblem(1_000, "tokens")}
            onKeep={(text) => save((now) => ({ ...now, compact_at_tokens: wholeOf(text, 1_000) ?? now.compact_at_tokens }))}
          />
          <span className="cell-note">When a run's conversation grows past this, its earlier steps are summarized by the compactor.</span>
        </dd>
      </dl>
    </section>
  );
}

/** The price list the laptop works costs out with, as it was read. Nothing here can be changed. */
export function Prices({ prices }: { prices: PriceTable }) {
  const headId = useId();
  const models = Object.entries(prices.models).sort(([a], [b]) => a.localeCompare(b));
  return (
    <section className="section" aria-labelledby={headId}>
      <div className="section-head">
        <h3 className="section-name" id={headId}>
          Prices
        </h3>
        <span className="count">{`Read on ${prices.read_on}`}</span>
      </div>
      <p className="section-about">
        Dollars per million tokens, read on {prices.read_on} from <span className="mono">{prices.source}</span>. Every call's cost is worked out from these.
      </p>
      <table className="tasks" aria-label="Prices">
        <thead>
          <tr>
            <th scope="col">Model</th>
            <th scope="col">Input</th>
            <th scope="col">Output</th>
            <th scope="col">Cache read</th>
            <th scope="col">Cache write</th>
          </tr>
        </thead>
        <tbody>
          {models.map(([model, price]) => (
            <tr key={model}>
              <td>
                <span className="mono">{model}</span>
                {price.long_prompt ? (
                  <span className="cell-note">
                    {`Over ${number(price.long_prompt.over_tokens)} prompt tokens: ${usd(price.long_prompt.input)} in, ${usd(price.long_prompt.output)} out, ${usd(price.long_prompt.cache_read)} cache read, ${usd(price.long_prompt.cache_write)} cache write`}
                  </span>
                ) : null}
              </td>
              <td className="num">{usd(price.input)}</td>
              <td className="num">{usd(price.output)}</td>
              <td className="num">{usd(price.cache_read)}</td>
              <td className="num">{usd(price.cache_write)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {models.length === 0 ? (
        <div className="empty">
          <p className="empty-title">The price list is empty.</p>
        </div>
      ) : null}
    </section>
  );
}
