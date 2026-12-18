# ADR 0001: Phase 2 scope

Status: accepted as the architect's default on 2026-12-18. For the owner's review at the plan gate.

## Context

`docs/SPEC.md` describes Phase 1: a text chat app on the phone. It puts memory and laptop hand-off
out of scope, allows no network call except to the three provider hosts, and installs nothing on a
phone. The Phase 2 handoff (`docs/ARCHITECT_HANDOFF.md`, section 4) changes some of these rules
and keeps others.

## Decision

1. `docs/SPEC.md` and `docs/DECISIONS.md` are not edited. Phase 2 documents sit beside them, and
   `docs/PHASE2_SPEC.md` is the Phase 2 spec.
2. Scrapped: "memory and laptop hand-off are out of scope". Both are in scope.
3. Amended: the network rule. The device bridge, the worker protocol and the laptop transport may
   use the local network and an optional mesh network, always over TLS. Model-provider hosts stay
   `api.anthropic.com`, `api.openai.com` and `api.deepseek.com`, with no third-party gateway.
4. Amended: the rule against installing on a phone. See ADR 0002.
5. Still out: voice, wake word, accounts, analytics and features that need root. Also out, by the
   handoff: camera, imaging, capture, 360 scanning and AR.
6. Kept without change: the seven key-handling rules listed in `docs/PHASE2_SPEC.md` under
   "Hard rules", 1 to 7. Weakening any of them needs a new ADR and the owner's approval.
7. Phase 1 must stay buildable and behave as it does now.

## Consequences

- The chat path keeps the old network rule. The manifest keeps cleartext traffic switched off, so
  the bridge has to use TLS, which it does (ADR 0008).
- The tester calls a real host with a real key. That does not break rule 6, because the tester
  lives in `tester/`, is not a unit test, and `app/src/test` keeps its rule (ADR 0012).
- The 0.5 line already has voice. It stays outside Phase 2 (ADR 0005).
