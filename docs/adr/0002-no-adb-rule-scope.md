# ADR 0002: Where the no-adb rule applies

Status: accepted as the architect's default on 2026-12-18. For the owner's review at the plan gate.

## Context

Phase 1 says the repository installs nothing on a phone: no `adb`, no `installDebug`, no connected
tests. Phase 2 cannot be built that way. Pairing, heartbeats and worker execution have to be proved
on real phones. The handoff (section 4, item 2) narrows the rule.

Three facts from the inventory shape how the narrowed rule is used. The eight phones are held
today by the 0.5 line's farm through one `adb` server. The N30 runs the 0.5 app with its memory.
And the 0.5 line's house rules say who may use `adb` on which phone.

## Decision

1. The rule keeps its full force for `app/` and its existing tests.
2. `mobile/devicebridge/`, `mobile/bridgehost/`, `swarm-worker/` and `laptop/` may use `adb`,
   `installDebug` and connected tests, for debug builds only. `mobile/bridgehost/` is not named in
   the handoff; it is the host app for the device bridge (ADR 0011), so it falls under the same
   amendment.
3. Phase 2 uses the same `adb` program the farm uses, the one in the Android SDK folder, and never
   starts a second `adb` server. A second server of another version can stop the farm's.
4. Nothing is installed on the N30 until the owner says yes (ADR 0011).
5. Real-device work starts with one worker phone that the owner names. The others stay with the
   farm until the owner moves them (ADR 0005).
6. Every device test has a simulator twin that runs with no phone attached. Tests that need a
   phone are marked and never run as part of `gradlew testDebugUnitTest` or `cargo test`.

## Consequences

- Most of Phase 2 is developed and tested with no phone at all. Real phones are needed at Gate 3
  (N30) and Gate 4 (one worker), and each needs the owner's yes first.
- Release builds are not installed by Phase 2 work.
