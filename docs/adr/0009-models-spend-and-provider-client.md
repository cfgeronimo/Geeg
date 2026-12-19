# ADR 0009: Models, spend and the laptop's provider client

Status: accepted as the architect's default on 2026-12-18. For the owner's review at the plan gate.

## Context

The handoff (section 9) rules out automatic model fallback, automatic routing and automatic effort
choice on the laptop. Model and effort are explicit settings per role. A role with no setting uses
a documented default recorded in an ADR. Section 13 says not to write a second provider client on
the laptop if an existing SDK can be reused, and allows no gateway or shim to a provider.

Checked on 2026-12-18: Anthropic publishes an official Rust SDK, marked public beta. No Rust SDK
was found in OpenAI's GitHub organisation; the most used community crate is `async-openai`. No
official Rust SDK was found for DeepSeek.

The 0.5 line's house rule is "free and local by default". The handoff's runtime uses the paid
provider APIs. This ADR follows the handoff (`CONFLICT_MAP.md` rows B4 and E7).

## Decision

### Configuration

1. Each role has a model and an effort setting in Settings, changed by hand.
2. If the configured model is unavailable, the run fails with an error that names the role, the
   model and the provider's reason. Nothing is substituted and nothing is retried on another model.
3. Effort is sent only where the provider's API has such a setting. Otherwise Settings shows it as
   not applicable.
4. The Phase 1 chat router stays in the phone app, for chat. The laptop runtime does not use it.

### Defaults

5. Defaults, used only when a role has no setting. Whenever a default is used, the run records it.

| Role | Default model | Effort |
|---|---|---|
| Planner | Claude Opus 5.5 | high |
| Agent | Claude Sonnet 5.5 | medium |
| Subagent | Claude Sonnet 5.5 | medium |
| Context compaction | Claude Haiku 5.5 | low |
| Tester: scenario author | Claude Sonnet 5.5 | medium |
| Tester: simulation and tier 3 judge | Claude Haiku 5.5 | low |
| Tester: tier 4 and tier 5 judges | Claude Sonnet 5.5 | medium |
| Tester: optimizer | Claude Fable 5.2, with a token cap | high |

6. The exact model ids are read from the provider's model list at Gate 5 (Gate 6 for the tester
   roles) and written into this ADR then. Until then the names above are labels, not ids.

### The client

7. Every model call from the laptop goes through one interface in the Rust core, `ModelGateway`.
   It is the only place where a key meets a request, and where the tester injects model faults.
8. Claude comes first, through Anthropic's official Rust SDK, pinned to an exact version because
   it is a beta. If it proves unusable at Gate 5, that is recorded in a new ADR before anything
   else is used.
9. OpenAI and DeepSeek are added behind the same interface when a role needs them. With no
   official Rust SDK, the choice is between the community crate and a small HTTPS client written
   here. Either one talks straight to the official host, so neither is a gateway. That choice is
   its own ADR. Until then Settings lists both providers as not yet available on the laptop. Owner
   may overrule.
10. A key is sent only to its own provider's host. No logging of request headers, in any build.

### Spend

11. Money is whole micro-dollars in a 64-bit integer, and a cost is rounded up, as in Phase 1.
12. The cost of every call is recorded against its run and its task.
13. A task carries a budget in its envelope. Each provider has a daily cap, 1.00 USD by default,
    the same as Phase 1.
14. A call that would pass a task's budget or the daily cap is a side-effect action: it needs the
    owner's approval (ADR 0010). It is not silently cut short.
15. Prices per model are settings, each with the date it was read. They are entered at Gate 5 from
    the provider's pricing page.

## Consequences

- The agent runtime starts with one provider. That keeps Gate 5 small and follows the rule about
  not writing clients that an SDK already provides.
- A wrong or retired model name stops a run. That is intended.

## Amended at Gate 5

- Point 6: the exact ids are `claude-opus-5-5` (planner), `claude-sonnet-5-5` (agent, subagent)
  and `claude-haiku-5-5` (compactor), with `claude-fable-5-2` priced for the tester's optimizer.
  They are the official SDK's (0.3.0) and the documentation's, not read from the live model list,
  which needs a key (ADR 0016).
- Point 8: the official SDK is used, pinned to `=0.3.0`, with its default features off.
- Point 15: prices read on 2026-12-18 from platform.claude.com/docs/en/about-claude/pricing are
  the default setting, shown with that date and source.