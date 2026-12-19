import { useId, useState } from "react";
import { EFFORT_LABEL, PROVIDER_LABEL, ROLE_ABOUT, ROLE_DEFAULT, ROLE_LABEL, number, roleSummary, wholeOf } from "../lib/labels";
import {
  type AgentSettings,
  EFFORTS,
  type Effort,
  PROVIDERS,
  type Provider,
  type ProviderKeyView,
  ROLES,
  type Role,
  type RoleSetting,
  messageOf,
} from "../types";
import { InlineEdit } from "../ui/InlineEdit";
import type { Save } from "./SettingsPage";

interface Props {
  settings: AgentSettings;
  keys: ProviderKeyView[];
  save: Save;
}

/** The settings with one role back on its default. */
function withoutRole(settings: AgentSettings, role: Role): AgentSettings {
  const roles = { ...settings.roles };
  delete roles[role];
  return { ...settings, roles };
}

/** The settings with one role changed. A role that had no setting starts from its default. */
function withRole(settings: AgentSettings, role: Role, change: (setting: RoleSetting) => RoleSetting): AgentSettings {
  return { ...settings, roles: { ...settings.roles, [role]: change({ ...(settings.roles[role] ?? ROLE_DEFAULT[role]) }) } };
}

/**
 * The model each role uses: provider, model, effort and the longest reply. A role the owner has
 * not set uses its default, and says so. Each value is changed where it is shown.
 */
export function Models({ settings, keys, save }: Props) {
  const headId = useId();
  const [problem, setProblem] = useState<string | null>(null);
  const models = Object.keys(settings.prices.models).sort();
  const hasClient = (provider: Provider) => keys.find((key) => key.provider === provider)?.has_client ?? provider === "anthropic";

  async function act(change: (now: AgentSettings) => AgentSettings) {
    setProblem(null);
    try {
      await save(change);
    } catch (failure) {
      setProblem(messageOf(failure));
    }
  }

  return (
    <section className="section" aria-labelledby={headId}>
      <div className="section-head">
        <h3 className="section-name" id={headId}>
          Models
        </h3>
      </div>
      <p className="section-about">Each role has its own model. A run keeps the model it started with; a change counts from the next run.</p>
      {problem ? (
        <p className="problem section-problem" role="alert">
          {problem}
        </p>
      ) : null}
      <table className="tasks" aria-label="Models">
        <thead>
          <tr>
            <th scope="col">Role</th>
            <th scope="col">Provider</th>
            <th scope="col">Model</th>
            <th scope="col">Effort</th>
            <th scope="col">Longest reply</th>
            <th scope="col">Setting</th>
          </tr>
        </thead>
        <tbody>
          {ROLES.map((role) => {
            const set = settings.roles[role];
            const current = set ?? ROLE_DEFAULT[role];
            const name = ROLE_LABEL[role].toLowerCase();
            return (
              <tr key={role}>
                <td>
                  <span className="cell-strong">{ROLE_LABEL[role]}</span>
                  <span className="cell-note">{ROLE_ABOUT[role]}</span>
                </td>
                <td>
                  <select
                    className="cell-select"
                    aria-label={`Provider for the ${name}`}
                    value={current.provider}
                    onChange={(event) => {
                      const provider = event.target.value as Provider;
                      void act((now) => withRole(now, role, (setting) => ({ ...setting, provider })));
                    }}
                  >
                    {PROVIDERS.map((provider) => (
                      <option key={provider} value={provider}>
                        {hasClient(provider) ? PROVIDER_LABEL[provider] : `${PROVIDER_LABEL[provider]} (no client yet)`}
                      </option>
                    ))}
                  </select>
                  {hasClient(current.provider) ? null : <span className="cell-note text-warn">No client yet: runs of this role would fail.</span>}
                </td>
                <td>
                  <InlineEdit
                    label={`Model for the ${name}`}
                    shown={current.model}
                    initial={current.model}
                    mono
                    wide
                    suggestions={models}
                    check={(text) => (text.trim() === "" ? "Write the provider's model id, such as claude-sonnet-5-5." : null)}
                    onKeep={(text) => save((now) => withRole(now, role, (setting) => ({ ...setting, model: text.trim() })))}
                  />
                </td>
                <td>
                  <select
                    className="cell-select"
                    aria-label={`Effort for the ${name}`}
                    value={current.effort ?? ""}
                    onChange={(event) => {
                      const effort = event.target.value === "" ? null : (event.target.value as Effort);
                      void act((now) =>
                        withRole(now, role, (setting) => {
                          const next = { ...setting };
                          if (effort) next.effort = effort;
                          else delete next.effort;
                          return next;
                        }),
                      );
                    }}
                  >
                    <option value="">None</option>
                    {EFFORTS.map((effort) => (
                      <option key={effort} value={effort}>
                        {EFFORT_LABEL[effort]}
                      </option>
                    ))}
                  </select>
                </td>
                <td>
                  <InlineEdit
                    label={`Longest reply for the ${name}, in tokens`}
                    shown={`${number(current.max_tokens)} tokens`}
                    initial={String(current.max_tokens)}
                    inputMode="numeric"
                    check={(text) => (wholeOf(text, 1) === null ? "Write a whole number of tokens, 1 or more." : null)}
                    onKeep={(text) => save((now) => withRole(now, role, (setting) => ({ ...setting, max_tokens: wholeOf(text, 1) ?? setting.max_tokens })))}
                  />
                </td>
                <td>
                  {set ? (
                    <>
                      <button type="button" className="quiet" aria-label={`Use the default for the ${name}`} onClick={() => void act((now) => withoutRole(now, role))}>
                        Use the default
                      </button>
                      <span className="cell-note">{`Default: ${roleSummary(ROLE_DEFAULT[role])}`}</span>
                    </>
                  ) : (
                    <span className="muted">Default</span>
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </section>
  );
}
