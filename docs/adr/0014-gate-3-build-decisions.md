# ADR 0014: Decisions made while building Gate 3

Status: made by the architect on 2026-12-18, while building the N30 bridge. Each is for the owner
to overrule.

## Context

Gate 3 is the N30 bridge: pairing, the device registry, the listener, heartbeats, tasks from the
phone, and approvals on two screens (`docs/PHASE2_SPEC.md`, "Gates"). The owner said on
2026-12-18 that another line of work builds the N30's app as Geegee, and that the bridge may work
around it now or be built into it afterwards. The second was taken (ADR 0011, "Amended at
Gate 3"): the laptop's side is built whole, and the phone's side is built as a plain library and
tested against the laptop's real listener. Nothing touched the N30.

Building it met places where the plan was silent or where two sentences pulled apart. Each was
decided, and the work went on. This ADR is the full list, with what each decision costs if it is
wrong. `docs/GATE3_REPORT.md` gives the evidence.

The rows marked "review" were decided after an independent review of the whole branch.

## Decisions

| Made at | Decision | Why | Cost if it is wrong |
|---|---|---|---|
| Setup | The bridge is a plain Kotlin library for the JVM now, and goes into Geegee afterwards | The owner offered both ways; this one touches neither the phone nor the other line's work tree | The checks that need the real phone stay open until Geegee has settled |
| Setup | No separate plan document for Gate 3 | The design is in the approved documents; the result is in the gate report | None |
| Libraries | tokio, rustls with the `ring` provider, axum, rcgen and p256 for the listener; OkHttp and kotlinx.serialization for the bridge, both already used by the chat app | Each is the common choice for its job; `ring` builds without a C tool chain | A library is swapped behind one crate or one file |
| Libraries | rustls is built without TLS 1.2 | The protocol says TLS 1.3 only; a version that is not compiled in cannot be switched on by mistake | None |
| Libraries | rustls marks `ring` as deprecated, because it has no post-quantum key exchange. It is kept | The other provider needs a C build chain on this laptop; a pinned link on a home network is served well by it | The provider is named in one function (`transport/src/identity.rs`) |
| Libraries | json-schema-validator 3.0.9 for the Kotlin examples test, as a test dependency only | It is the current release line; its documentation was read for the 3.x interface | A test dependency changes |
| Design | The core holds everything about phones: the open pairing, the paired devices, their sessions and the outbox. `device_registry` is rules without input or output, and `transport` only carries frames | Who is let in is then decided in one place, which needs no socket to test | `docs/ARCHITECTURE.md`, section 4, said "transport drives it"; it was brought in line |
| Design | A connection is a "link": the transport hands each message over as text and sends back what the core answers or pushes | The transport then decides nothing | None |
| Protocol | The bytes a phone signs: `geeg-proof-v1`, a zero byte, the challenge, the fingerprint, the device id as text, the version as four bytes | `docs/PROTOCOL.md` named the parts but not the bytes | Both implementations and the vector change together |
| Protocol | A public key is accepted in one form only: 91 bytes, the point uncompressed | The device id is a hash of those bytes, so one key must not have two forms | A phone whose library writes another form cannot pair |
| Protocol | The WebSocket is at `/v1/session`; after `pair.done` the laptop closes the connection and the phone opens a session | The document did not say; a session right after pairing also proves the pin | None |
| Protocol | A pairing belongs to the connection that sent `pair.start`, and ends with it | A stranger on the network must not be able to finish or take over a pairing | A phone whose connection drops in mid-pairing starts again with a new code |
| Protocol | A `pair.start` that cannot be used leaves the pairing open; only a failure of the exchange itself uses up the code | Otherwise anyone on the network could close a pairing with nonsense | The document's "any failure ends the pairing" is read as failures of the exchange |
| Protocol | Every refusal while pairing is `not_paired`, with no reason | A reason would tell a stranger what to try next | The owner reads the reason on the laptop's screen and in the audit log instead |
| Protocol | The phone says "no" with `error` and the code `canceled` | The document had no message for it | None |
| Protocol | A connection has 10 seconds to sign in. A new session of a device replaces the older one. After three missed heartbeats the laptop closes the connection | The document was silent | A slow phone is closed and connects again |
| Protocol | An `error` that names a message and is not retryable ends that message; no `ack` follows | Otherwise a refused submission would be sent for ever | None |
| Protocol | `task.accepted` first, then `ack` | The phone learns the task's id before it takes the submission out of its outbox | None |
| Protocol | `task.state` and the snapshot carry an optional `summary` of the result | Gate 3 names a "result receiver" on the N30, and version 1 had no field for the result's words. An optional field is not a new version | The field is ignored by a receiver that does not know it |
| Protocol | The laptop keeps only the newest `task.state` of a task for a phone that is away | The phone needs where the task stands, not its history; the outbox stays small | A phone does not see states it missed; the snapshot gives the current one |
| Protocol | A message is sent once on a connection, and again on the next one if it was not acknowledged | A live connection delivers; a phone that did not acknowledge gets it again when it is back | A phone that never acknowledges is sent the same messages at every sign-in |
| Protocol | The laptop remembers a device's message ids for seven days, and answers a repeat from what it stored | The document asks receivers to remember recent ids; tasks are also protected by their key | None |
| Protocol | The snapshot lists the device's own tasks only, the ones that changed last first, at most 200 and only as many as fit in one frame | A frame is at most 1 MiB | A phone with a long history sees its newest tasks only |
| Protocol | A worker's own messages (`task.claim`, `task.result`, the ledger) are answered with `policy_blocked` | The laptop gives no work to phones before Gate 4 | Gate 4 replaces the answer with the handling |
| Routing | The orchestrator learns of a device when it first signs in, through a stored event | Replaying the log must give the same state as memory, and it does (tested after every story) | A device that paired and never signed in is unknown to routing |
| Routing | A device that takes no tasks does not count as able to run one. At Gate 3 every phone is registered that way | A task must not wait for ever for a device that will never take it; no offer can be delivered before Gate 4 | Gate 4 removes the Gate 3 rule in one constant |
| Storage | Unpairing deletes the key and keeps the device's row, marked `untrusted` | The audit trail and the tasks the phone sent still name it | A row per phone ever paired |
| Storage | No grants table yet. The scope of an answer is kept on the approval | Grants that last belong to the tool registry, at Gate 5 | The scope is recorded but changes nothing yet |
| Storage | The manifest and the device's name are redacted before they are stored | A name is free text from another device | A key pasted as a device name shows as `[redacted]` |
| Approvals | A request whose task stops waiting for another reason is closed as `expired`, answered by `nobody` | The schema has no fourth result, and no screen may keep showing it | The record does not say "withdrawn"; the audit row does |
| Approvals | The phone that answers gets `approval.resolved` as the reply to its answer; other personal phones get it through the outbox | The answering phone must not be told twice | None |
| Approvals | The laptop's screen offers "Approve once" only | Answers for a session or a task class do nothing before Gate 5, and a button that does nothing would mislead | The phone's library can send the wider scopes; the laptop records them |
| Approvals | For now the built-in fake device asks, when a task's goal says `fake:approve` | Tools arrive at Gate 5, and the two screens had to be shown with a real request | The word is a debug aid, like the other `fake:` words |
| Listener | The certificate's key is P-256, named explicitly | The library's default was P-384, which a deliberate fault found; every phone's TLS checks P-256 | None |
| Listener | A certificate whose key cannot be read is reported, never replaced | A new certificate would unpair every phone without a word | The owner deletes two files to start over |
| Listener | Debug builds honour `GEEG_HARNESS_PORT` and `GEEG_HARNESS_LOOPBACK_ONLY` | The end-to-end runs must neither clash with a running app nor make Windows ask about the network | Two variables a release build ignores |
| Listener | The address shown for the phone is found with a UDP socket that sends nothing | mDNS and the UDP probe are not built at this gate | On a laptop with several networks the wrong one may be shown; the owner can type another |
| Screens | Devices is a list page; pairing is its own page, a wizard; unpairing asks in a dialog that names the device and replaces the device's panel; approving stays in the task panel | A flow of several steps that takes a minute is a page, not a dialog on a dialog | None |
| Bridge | The bridge owns no thread and no timer; the host calls `tick()` | The same code then runs in a test, a service and a screen | The host must call it about once a second |
| Bridge | `disconnect()` switches "stay connected" off. A lost connection is tried again after 5 seconds only while it is on. A pin mismatch is never tried again by itself | The owner must see a mismatch, and a phone must not connect behind the owner's back | A phone on a bad network connects a few seconds late |
| Bridge | The bridge keeps its state in one JSON file in a folder of its own | ADR 0011 said DataStore; a plain library has no Android storage, and the file is the bridge's alone either way | The host app may wrap it later |
| Tests | The laptop for the bridge's end-to-end test is a small program, `geeg-listener-probe`: the real core and listener, driven on standard input | `docs/TEST_PLAN.md` asks for the listener on the loopback address with a throwaway database | One more binary in the transport crate; it is not part of the app |
| Tests | A second end-to-end run drives the built app by keyboard while a stand-in phone, written in Node, pairs and works with it | The laptop's own screens had to be shown working with a phone, and no phone may be touched | The stand-in is test code; the Kotlin bridge is tested separately against the same listener |

Decided after the review (`docs/GATE3_REPORT.md`, "The review"):

| Made at | Decision | Why | Cost if it is wrong |
|---|---|---|---|
| Review | The phone stores the fingerprint only when `pair.done` answers its own `pair.confirm` and names its own device id | Without this, whoever answered the phone's first message could be pinned without the owner having compared the digits | None |
| Review | A pairing ends with its connection also when the laptop is the one to close it | It stayed held by a connection that was gone, and nobody else could answer it | A phone that sends a wrong message while pairing starts again with a new code |
| Review | Pairing a phone again, without unpairing it, closes its session and removes it from routing until it signs in again | The new tier must hold, and what is restored after a restart must be what the stored events give | The phone connects again a moment later |
| Review | The listener gives a connection 10 seconds for the TLS handshake and 10 more to ask for its WebSocket, and counts the two kinds of connection apart | Connections that said nothing could hold every place and keep the phones out | A very slow phone is closed and tries again |
| Review | A failed proof is audited once a minute for each device | A flood of them would only fill the audit log | Fewer rows than attempts |
| Review | At most 500 messages wait for one phone; a request that has ended is taken out of what waits; a request is at most 64 KiB | A phone that stays away must not make the database grow for ever | A phone away that long reads the snapshot instead |
| Review | The remembered message ids are looked through every hour, not only at start | The app may run for weeks | None |
| Review | The listener is started and stopped on a thread of its own | Stopping it on the app's own async threads brought the command down. This was found by a test written for it, not by the review: it would have struck the first time the owner opened pairing | None |
| Review | If the listener cannot move to the network it goes back to where it was, and the screen says why | No listener at all is worse than the old one | None |
| Review | The bridge gives up a connection that is silent for two and a half heartbeat intervals, or that has not become a session in 15 seconds; its waits between tries double from 5 seconds to 5 minutes | A dead connection was shown as online for as long as the network kept quiet about it | A phone on a bad network reconnects more often |
| Review | A message answered with a retryable error is sent again on the same connection after 5 seconds | It waited for the next reconnect, which could be hours away | None |
| Review | The bridge refuses a task while no laptop is paired; keeps at most 300 tasks and 50 answered requests; tells its host of a change only after it has let go of its state | A task with nowhere to go, a file that grows for ever, and a host that could lock up | Older finished tasks leave the phone's list |
| Review | The bridge needs Android 10 or later | TLS 1.3 is not there before it. Two file calls that need Android 13 were replaced | A phone older than Android 10 cannot run the bridge; the N30 runs Android 14 |
| Review | The pairing page calls a phone paired only if this pairing paired it; a late answer on the laptop says what had been decided | Both screens said something the core had not done | None |

## Known limits, and defects left for later

None of these changes what Gate 3 shows. They were not fixed, so that the owner decides which are
worth the time.

- Someone on the network can delay a pairing: the first usable `pair.start` holds it, and an
  early `pair.confirm` from that connection uses up the code. They cannot finish a pairing. A
  home network is assumed (ADR 0008).
- The listener has no limit for each address. Sixty-four slow connections can still fill the
  places for 10 seconds at a time.
- The fallback of the listener to its old address, when the move to the network fails, has no
  test: a test would have to listen on the network, which makes Windows ask.
- The move of the listener to the network itself was never run: every test and both end-to-end
  runs hold it on the loopback address. It is the first thing the owner will see that no test
  saw.
- The bridge writes its whole state file on each change, on the thread that made the change.
- The phone's fingerprint of the laptop is shown nowhere on the laptop's screen, so the owner
  cannot compare it by eye. The six digits are what is compared.
- The laptop's address for the phone is the one of the network it would use to reach others.
  With several networks it may be the wrong one.
- The tasks page still has a search field without a visible label. The devices page has one.
- A plain `scripts\check.ps1` does not run the two keyboard runs; `-E2e` does.
- The seventeen minor defects of Gate 2 are as they were (ADR 0013).

## Left for later gates

| Item | When |
|---|---|
| The bridge inside an Android app: the Keystore identity, the phone's screens, the foreground service | When Geegee has settled, with the owner's yes for the install |
| Pairing by hand with the real N30, and the foreground service on Android 14 | The same |
| Finding the laptop: mDNS and the UDP probe. For now the address is typed | With the Android work |
| Artifacts over HTTPS, and the lookup of the session token | Gate 4 |
| Offers, claims and results for phones | Gate 4 |
| Grants that last for a session or a task class; the approval queue as its own screen | Gate 5 |

## Consequences

- `docs/PROTOCOL.md` and `docs/ARCHITECTURE.md` were brought in line where a decision changed or
  completed them.
- Overruling a decision here means a change to the code it names, and its tests.
