# ADR 0011: The device bridge, its host app, and installing on the N30

Status: the architect's default on 2026-12-18. The install on the N30 is a blocking question at
Gate 3, with the default below.

## Context

The handoff asks for `mobile/devicebridge/`, "a new Android module added to the app build", that
is additive and never a dependency of the chat path.

Two facts from the inventory matter. On `main`, the app's navigation is a private two-value enum
inside `ui/GeegApp.kt`, so a bridge screen added there means editing a Phase 1 file. And the N30
does not run `main`: it runs the 0.5 app, as `app.geeg`, and that app holds the owner's memory. A
build from `main` installed over it would be a downgrade, and uninstalling it first wipes its data.

## Decision

### The module

1. `:mobile:devicebridge` is an Android library module on the same toolchain as `app/`. It brings
   its own Activity, its own service, its own DataStore file and its own Keystore alias, all
   separate from the chat app's.
2. It imports nothing from `app.geeg.keys`, `providers`, `router`, `settings`, `spend` or `ui`, and
   they import nothing from it. A test checks both directions.
3. Its own tests are JVM unit tests, run by `gradlew testDebugUnitTest`, with a fake laptop. They
   use no real host and no key.

### The host app

4. `mobile/bridgehost` is a small Android app that contains only the bridge. Its package id is
   `app.geeg.bridge`. It is not named in the handoff; it exists so the bridge can reach the N30
   without touching the 0.5 app.
5. A different package id means a separate sandbox. The host app cannot read the 0.5 app's data,
   and installing or removing it does not affect that app.
6. It holds no model-provider key.

### Joining the bridge to the chat app

7. Adding the bridge to `:app` is one Gradle line, and the bridge's Activity is then reached from
   its own launcher entry, so no Phase 1 Kotlin file changes. But the merged manifest would give
   the chat app new permissions (a foreground service, notifications). That is a change to Phase 1
   behaviour, so it waits for its own ADR and the owner's approval.

### Android 14

8. The N30 runs Android 14. Foreground-service behaviour is checked at run time and confirmed on
   the real N30 at Gate 3. Nothing assumes Android 15.

### Installing on the N30

9. Nothing is installed on the N30 until the owner says yes.
10. The house rule stands: only the N30's own work thread uses the N30 over `adb`, and installs go
    through its install gate with a backup less than 12 hours old (`CONFLICT_MAP.md` row E5). The
    default is that the owner, or that thread, does the install, of the host app only.
11. Until then Gate 3 is developed against an emulator or a simulator twin.

## Amended at Gate 3 (2026-12-18)

The owner said that another line of work is building the N30's app as Geegee, a separate package
(`app.geegee`) beside the Geeg app, and that the bridge may work around it now or be built into
it afterwards. The second is taken:

- `:mobile:devicebridge` is built now as a plain Kotlin library for the JVM, with no Android
  code: the protocol, the pairing values, the client and its outbox. It is tested on the JVM,
  and end to end against the laptop's listener on the loopback address. A plain library can be
  used by Geegee, whose build is on the 0.5 line, and by a host app alike.
- The Android parts are built afterwards, into Geegee, when that app has settled: the identity
  key in the Android Keystore, the screens, and the foreground service. The host app of points 4
  to 6 is kept only as a fallback for trying the bridge on a phone.
- Until then Phase 2 does not touch the N30 or the Geegee work tree, and the checks that need the
  real phone (pairing by hand, the foreground service on Android 14) stay open in the gate report.

## Consequences

- Two Geeg icons will sit on the N30 for a while: the 0.5 app and the bridge.
- The handoff's "added to the app build" is met at the level of the Gradle build, not inside the
  chat app's own package, until the ADR in point 7 is written.
