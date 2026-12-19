# Protocol

This is version 1 of the protocol between the laptop and the phones: pairing, sessions, tasks,
leases, approvals and artifacts. It follows the handoff (`docs/ARCHITECT_HANDOFF.md`, sections 5
and 7), ADR 0004 and ADR 0008. The parts of the system are described in `docs/ARCHITECTURE.md`.

The JSON Schemas in `protocol/v1/` were written in the first slice, from this document. Both the
Rust code and the Android code check messages against them. Where writing them found a gap in this
document, the gap was closed here in the same change.

This protocol is sized for one owner on a home network. It has not been formally analysed.

## 1. Rules that hold everywhere

1. Phones connect to the laptop. The laptop never connects to a phone, and phones never talk to
   each other.
2. Everything runs over TLS 1.3 on one port of the laptop, 47611 by default.
3. Only the laptop's clock counts. A time sent by a phone is information, never authority.
4. Every message that must arrive is repeated until it is acknowledged, so every receiver expects
   duplicates and removes them.
5. No message carries a model-provider key. A worker never receives one.
6. A message is never trusted for who sent it. The session it arrived on says who sent it.

## 2. Frames and versions

A device opens the WebSocket with `GET /v1/session` on the laptop's port. Each WebSocket message
is one JSON object, at most 1 MiB by default. Anything larger travels as an artifact.

| Field | Type | Meaning |
|---|---|---|
| `v` | integer | Protocol version. This document is 1 |
| `type` | string | The message type, such as `task.offer` |
| `msg_id` | UUID | Unique per message. Receivers use it to drop repeats |
| `re` | UUID, optional | The `msg_id` this message answers |
| `sent_at` | integer, optional | The sender's clock, in UTC milliseconds. Information only |
| `age_ms` | integer, optional | How long the message waited in the sender's outbox |
| `body` | object | The content, by type |

Versions:

- `hello` lists the versions the sender speaks. The laptop picks the highest one both speak. If
  there is none, it answers `unsupported_version` and closes.
- A receiver ignores fields it does not know. A new optional field is therefore not a new version.
- A change that a receiver must understand to behave correctly is a new version.

Encodings: ids are UUIDs in lowercase, except `device_id`. Hashes are lowercase hexadecimal. Other
binary values are standard base64 with padding. Money is whole micro-dollars. Durations say their
unit in the field name.

Two message types belong to the frame itself:

- `ack` says that the message named by `re` arrived and is stored. Its body is empty.
- `error` carries the error object of section 13 as its body. An `error` that names a message in
  `re` and is not retryable is the last word on that message: the sender takes it out of its
  outbox, as it does after an `ack`. After a retryable one it keeps the message and sends it again
  later.

There are thirty message types in version 1: the two above and the twenty-eight in the sections
below. A message with any other type fails with `bad_message`.

`hello` and `error` keep their version 1 form in every later version, so two sides can always
find out that they share no version.

## 3. Pairing

Pairing happens once per device (ADR 0008).

1. The owner chooses "Pair a device" on the laptop. The laptop shows a one-time code: eight
   characters with no look-alike letters, valid for five minutes and for one use. Only one pairing
   can be open at a time. The code is never sent over the network.
2. The owner types the code into the phone.
3. The phone connects. For this one exchange it accepts a certificate it does not know yet. It
   sends `pair.start` with its public key and its manifest.
4. The laptop answers `pair.ready` with a pairing id.
5. Both sides compute a six-digit check string and show it. The owner compares the two and
   confirms on each device.
6. The laptop sends `pair.laptop_confirmed` when the owner has confirmed there.
7. After the owner has confirmed on the phone as well, the phone sends `pair.confirm` with a keyed
   hash of the exchange.
8. The laptop checks the keyed hash and answers `pair.done` with the device's id, name and tier.
   The phone stores the laptop certificate's fingerprint. The laptop stores the phone's public
   key, id, tier and manifest.

Any failure of the exchange ends the pairing and uses up the code: a wrong keyed hash, a
`pair.confirm` that comes before the laptop confirmed or names another pairing, a "no" on either
screen, the connection closing after `pair.start`, or the five minutes running out. Pairing again
needs a new code. The five minutes cover the whole exchange, up to `pair.done`.

More rules of the exchange:

- The pairing belongs to the connection that sent `pair.start`. Only that connection may send
  `pair.confirm`, and a second phone that sends `pair.start` meanwhile is refused.
- A `pair.start` that cannot be used does not end the pairing: a key that is not P-256 in its
  standard form, or a manifest that is not valid or names another device than the key. Otherwise a
  stranger on the network could close a pairing with nonsense.
- The laptop refuses every step with the same answer, `not_paired`, and closes the connection. It
  does not say why.
- The phone says "no" by sending `error` with the code `canceled`, or by closing the connection.
  The laptop says "no" the same way.
- After `pair.done` the laptop closes the connection. The phone then opens a session as in
  section 4, which also proves that its pin works.
- The phone stores the fingerprint only when `pair.done` answers its own `pair.confirm` (the
  `re` field names it) and names the phone's own `device_id`. It takes `pair.laptop_confirmed`
  only for the pairing id it was given. A "done" that comes any other way is somebody who wants
  to be pinned without the owner having compared the digits: the phone ends the pairing and
  stores nothing.
- A phone that is already paired may be paired again without being unpaired first. Its open
  session is closed, and the tier chosen now is the one that holds.
- Pairing is not protected against someone on the network who only wants to stop it: whoever
  sends the first usable `pair.start` holds the pairing, and the owner then sees a device on the
  laptop's screen that is not the phone in hand, and says no. Such a person can delay a pairing.
  They cannot finish one.

How the values are made:

| Value | Made from |
|---|---|
| Fingerprint | SHA-256 of the laptop's certificate in DER form: 32 bytes |
| Public key | The phone's ECDSA P-256 public key as DER SubjectPublicKeyInfo |
| Check string | SHA-256 of `geeg-pair-v1`, a zero byte, the fingerprint, the public key and the code. The first four bytes, read as an unsigned big-endian number, modulo 1,000,000, written as six digits |
| Keyed hash | HMAC-SHA-256 over `geeg-pair-confirm-v1`, a zero byte, the fingerprint, the public key and the pairing id. The key is SHA-256 of `geeg-pair-key-v1`, a zero byte and the code |
| `device_id` | The first 16 bytes of SHA-256 of the public key, as 32 hexadecimal characters |

The code is eight characters from `23456789ABCDEFGHJKMNPQRSTUVWXYZ`: digits and capitals without
0, 1, I, L and O. A phone turns typed letters into capitals before it uses them. The code and the
pairing id go into the hashes as their ASCII text, the pairing id in its lowercase 36-character
form. Fixed values for all three computations are in
`protocol/v1/examples/pairing-vectors.json`.

Someone in the middle would have to present a different certificate or a different key. That
changes the check string on one side, and without the code they cannot make the two match except
by a one in a million chance. The keyed hash is sent only after the owner has seen matching
strings.

The owner chooses the tier on the laptop during pairing. A device cannot claim a tier.

## 4. Opening a session

Every later connection:

1. The phone checks the laptop's certificate against its stored fingerprint. A mismatch ends the
   connection and is shown to the owner.
2. The phone sends `hello`: its `device_id`, the versions it speaks, its program (`bridge` or
   `worker`) and its program version.
3. If the device is unknown or unpaired, the laptop answers `error` with `not_paired`, and nothing
   more.
4. Otherwise the laptop sends `challenge`: 32 random bytes and the version it chose.
5. The phone sends `proof`: an ECDSA P-256 signature, with SHA-256 and in DER form, over the
   challenge, the laptop's fingerprint, its own `device_id` and the version. It sends its current
   manifest with it.
6. The laptop checks the signature against the stored public key and sends `welcome`: a session
   token, the heartbeat interval, the default lease length, the device's tier and the size limits.

The session token is 32 random bytes. It authorises artifact requests (section 11) and stops
working when the WebSocket closes. It is an auth header, so it is never logged.

A connection that has not signed in within 10 seconds is closed. Before `welcome` the laptop takes
nothing but `hello`, `proof` and the pairing messages: anything else is answered with
`bad_message` and the connection is closed. A new session of a device replaces its older one, and
the laptop closes the older connection.

Before that, a connection has 10 seconds for the TLS handshake and 10 seconds to ask for its
WebSocket. The laptop takes 64 connections that have not asked yet, and 64 WebSockets; past
that a new connection is dropped. A failed proof is written to the audit log once a minute for
each device, however many there are.

The phone, for its part, gives up a connection that has not become a session within 15 seconds,
and tries again: after 5 seconds, then 10, doubling up to 5 minutes, and from 5 seconds again
after a session. A certificate that does not match the pin is never tried again by itself.

The bytes the phone signs, in this order:

| Part | Bytes |
|---|---|
| The ASCII text `geeg-proof-v1` | 13 |
| A zero byte | 1 |
| The challenge | 32 |
| The fingerprint of the laptop's certificate | 32 |
| The `device_id`, as its ASCII text | 32 |
| The version the laptop chose, as an unsigned big-endian number | 4 |

Every part has a fixed length, so two different inputs never give the same bytes. The public
key the laptop stored at pairing is accepted in one form only: DER SubjectPublicKeyInfo with the
point uncompressed, 91 bytes. A fixed value, with a signature made by OpenSSL, is in
`protocol/v1/examples/proof-vectors.json`.

## 5. Capability manifest

A device describes itself in its manifest. It sends the manifest at pairing and at the start of
every session, because a phone changes: an Android update, Shizuku switched off, a new limit.

| Field | Meaning |
|---|---|
| `device_id`, `display_name`, `model` | Who it is |
| `android_version`, `sdk_int` | Read from the phone. Nothing assumes Android 15 |
| `program`, `app_version` | `bridge` or `worker`, and its version |
| `key_storage` | `keystore` or `file`: where its identity key is kept |
| `capabilities.compute` | CPU type, core count, memory |
| `capabilities.storage` | Total space for tasks |
| `capabilities.shell` | Whether it can run shell commands |
| `capabilities.termux` | Whether it runs inside Termux, and whether Termux's API add-on is present |
| `capabilities.shizuku` | Whether Shizuku is installed. Whether it is running is in the heartbeat |
| `capabilities.network` | Which kinds of network it has |
| `capabilities.battery` | Whether it reports charge and temperature |
| `capabilities.display` | Whether it has a screen. No capture of any kind |
| `capabilities.sensors` | Names of sensors, never a camera |
| `limits.concurrent_tasks` | How many tasks at once |
| `limits.max_artifact_bytes` | The largest artifact it will send or receive |
| `limits.battery_min_pct`, `limits.thermal_max` | When it declines work |
| `limits.allowed_hours` | When it accepts work, in the laptop's local time |

There is no imaging or capture capability in version 1.

The trust tier is not something a device reports. The laptop keeps it with the manifest:
`personal`, `worker` or `untrusted`. An `untrusted` device has been seen but not paired, or was
unpaired. It gets no tasks.

A task names what it needs as a list of requirements, each a capability name with an optional
minimum, such as free storage of 500 MB. It can also list capabilities a device must not have.

The names the laptop takes from a manifest: `shell`, `termux`, `termux_api`, `shizuku`,
`display`, and the kinds of network, `wifi`, `ethernet`, `cellular` and `mesh`, each present or
not; and with a size, `cores`, `memory_mb` and `storage_total_mb`. A capability the device says
it lacks is not listed at all. `storage_free_mb` comes from the heartbeat, and is used for
routing from Gate 4. A bridge takes no offers, whatever its manifest says about tasks at once.

## 6. Heartbeat

A device sends `heartbeat` on an interval the laptop sets, 10 seconds by default.

| Field | Meaning |
|---|---|
| `battery_pct`, `charging`, `battery_temp_c` | Power state, where the phone reports it |
| `thermal_level` | The phone's own heat level, where it reports one |
| `storage_free_mb` | Free space for tasks |
| `network` | The network in use now |
| `shizuku_running` | Whether Shizuku answers now |
| `free_slots` | How many more tasks it can take |
| `leases` | The `lease_id` of every task it is running |

The laptop answers `heartbeat.ack` with the leases it renewed and the leases the device must
abandon. A device is offline when its connection closes or three heartbeats are missed. After
three missed heartbeats the laptop closes the connection, and the device opens a new one when it
can. The device does the same from its side: when it has heard nothing from the laptop for two
and a half heartbeat intervals, it closes the connection and tries again.

## 7. Tasks

### Submitting

The N30 sends `task.submit`. It makes the `idempotency_key`; the laptop makes the `task_id` and
returns it in `task.accepted`, with the key and a `duplicate` flag. A second submission with the
same key from the same device creates nothing: the laptop returns the same `task_id`, with
`duplicate` set.

A submission carries the envelope's fields that the origin chooses: the key, `kind`, `task_class`,
`sensitivity` and `goal`, and optionally the rest of the table below. The laptop adds `task_id`,
`origin`, `origin_device_id` and `created_at`, and fills in the defaults.

The laptop answers a submission with `task.accepted` and then `ack`, in that order, so the N30
knows the task's id before it takes the submission out of its outbox. A submission the laptop
cannot accept is answered with `error` instead, and creates nothing.

In version 1 a worker cannot submit a task. The origin value `worker` is reserved. A submission
from a `worker` device is answered with `policy_blocked` and audited.

### The envelope

| Field | Meaning |
|---|---|
| `task_id` | Made by the laptop |
| `idempotency_key` | Made by the origin |
| `origin`, `origin_device_id` | `n30`, `laptop` or `worker`, and which device |
| `parent_task_id`, `correlation_id` | Its place in a larger job |
| `depends_on` | Tasks that must succeed first |
| `kind` | `agent` or `work` |
| `task_class` | A name used by standing approvals and by routing |
| `sensitivity` | `personal` or `work`. A `worker` device receives `work` only |
| `goal` | What is wanted, in words |
| `inputs` | For `work`: the action (`shell`, `script` or `probe`), its arguments and input artifacts |
| `constraints` | Narrowing for this task: network, paths, Shizuku, run time. Each with a written reason |
| `required_capabilities`, `forbidden_capabilities` | For routing |
| `priority` | An integer. Higher runs first |
| `deadline_s`, `created_at` | Seconds allowed from acceptance, and when the laptop accepted it |
| `budget` | Most micro-dollars, most turns, most seconds of run time |
| `approval_policy` | Ask, or follow the grants of the task class, and on a denial fail or route elsewhere |
| `artifact_policy` | The largest artifact, and the names the task must produce |
| `lease` | Lease length and heartbeat interval, if not the defaults |
| `retry` | Most tries, and the wait between them |
| `idempotent` | True by default. False when a repeat would do harm |

A deadline is a length of time, never a clock time from a phone. The laptop works out the moment
on its own clock. A deadline is at most a year, a lease at most a day and a heartbeat interval at
most an hour; the schema refuses more.

The packet a worker receives is built from the envelope by one function that copies only listed
fields: `task_id`, `kind`, `task_class`, `goal`, `inputs`, `constraints`, `budget`,
`artifact_policy` and `idempotent`, plus `remaining_s`, the seconds left before the deadline as
the laptop works them out. It never carries memory or a transcript (ADR 0004). A packet's `kind`
is always `work`.

### States

`created`, `queued`, `assigned`, `running`, `blocked`, `needs_approval`, `succeeded`, `failed`,
`canceled`, `expired`. The transitions are in `docs/ARCHITECTURE.md`, section 6.

### Running a task

| Message | From | Meaning |
|---|---|---|
| `task.offer` | Laptop | The packet, the attempt number and a lease |
| `task.claim` | Device | It has started. The task is now `running` |
| `task.decline` | Device | It will not take it, with a reason: busy, battery, heat or capability |
| `task.progress` | Device | A short note, and output so far. Optional |
| `task.result` | Device | The outcome, under a `lease_id` |
| `task.cancel` | Laptop | Stop this task |
| `task.state` | Laptop | Sent to the N30 when one of its tasks changes state. With `succeeded` it carries the result's summary |

A result carries: the `lease_id`, `succeeded` or `failed`, an exit code where there is one, a
bounded summary, the artifacts it made (name, SHA-256, size), run time, and on failure an error
(section 13). Every artifact a result names must be uploaded and verified before the task can
become `succeeded`.

A device that receives an offer for a task and attempt it has already run does not run it again.
It sends the result it recorded.

As built at Gate 4:

- Claims, declines and progress are not acknowledged and do not wait in an outbox. A claim
  under a lease that is not the task's current one is answered `error` with
  `lease_superseded`, naming the claim in `re`; the device stops the task. A claim lost with
  its connection lets the offer run out, which returns the task to the queue, or leaves it
  `blocked` when it is not idempotent.
- A result is acknowledged with `ack`, naming it in `re`, once it is stored. A result under a
  lease that is not current is recorded, answered `lease_superseded` (not retryable), and
  dropped. A repeat of a stored result is answered `ack` again from the record.
- A result whose artifacts are not all stored on the laptop, each with the size the result
  names, settles nothing: it is answered `error` with `internal` and `retryable` set. The
  worker sends the artifacts, or the rest of them, and then the result again.
- A result that says `succeeded` but lacks a name the task's `artifact_policy.required_names`
  asks for is stored as a failed attempt, `bad_message`, retryable: the task did not produce
  what was asked.
- Progress is kept at most once a second for each task. Progress under a lease that is not
  current is answered `lease_superseded`.
- The worker's packet arguments: `shell` runs `args.command`; `script` writes `args.script` to
  a file and runs it with `args.interpreter` (`sh` when not given); `probe` reads the phone
  without starting a program, by `args.probe`: `device`, `battery`, `storage` or `uptime`. The
  files a task brings back are named in `artifact_policy.required_names` and `args.collect`.

## 8. Leases

- A lease has a `lease_id` and a length in milliseconds. The default is 30 seconds.
- Listing a `lease_id` in a heartbeat asks to renew it. The acknowledgement says whether it was
  renewed.
- The device counts the lease from the moment it sent its last acknowledged heartbeat, on a clock
  that keeps running while the phone sleeps. The laptop counts from the moment it received that
  heartbeat, plus 2 seconds. So the device always gives up first.
- A device that cannot renew stops the task's process when its count runs out. On waking from
  sleep it checks its leases before anything else.
- A result is accepted only if its `lease_id` is the task's current lease. Any other is recorded,
  answered with `lease_superseded` and dropped.
- When a lease runs out, an idempotent task returns to the queue within one heartbeat interval. A
  task that is not idempotent becomes `blocked` for the owner.

The guarantee: at most one attempt of a task holds a live lease at any time; at most one result is
ever accepted for a task; and a task marked not idempotent is never started a second time without
the owner.

Whether the worker's clock keeps counting through sleep on these phones is checked on a real phone
at Gate 4.

As built at Gate 4, the worker counts its leases on Android's `CLOCK_BOOTTIME`, which keeps
counting while the phone sleeps, from the moment it sent the heartbeat whose acknowledgement
renewed them (from the claim, for a lease just taken). It looks at its leases every half
second, before anything else. No real phone was used, so the clock's behaviour through sleep is
not yet confirmed on one.

## 9. Delivery, duplicates and being offline

- Every device keeps an outbox on disk. A message that must arrive stays there until the laptop
  sends `ack` for its `msg_id`. This covers task submissions, approval answers, results and ledger
  entries.
- The laptop does the same for what it sends to the N30: `task.state`, `approval.request` and
  `approval.resolved`. A newer `task.state` replaces an older one for the same task that still
  waits, so only a task's newest state is kept for a phone that is away. A message that waited
  carries `age_ms`.
- A message is sent once on a connection. What was not acknowledged is sent again on the next
  connection, with the same `msg_id`. The one exception is a message answered with a retryable
  `error`: the sender sends it again on the same connection after a few seconds.
- The laptop keeps at most 500 messages waiting for one phone. Past that the oldest are dropped:
  a phone that was away that long gets where things stand from the snapshot.
- Offers are not queued for an offline device. An offer goes only to a device that is connected.
- Receivers remember recent `msg_id` values and drop repeats. Tasks are also protected by
  `idempotency_key`, and attempts by task id and attempt number. The laptop remembers a device's
  `msg_id` values for seven days. It answers a repeat from what it stored, and does not act on it
  a second time.
- After a reconnect a screen does not replay what it missed. The bridge sends `sync.request` and
  gets `sync.snapshot`: the current state of its tasks and of the approvals that are waiting. The
  snapshot lists the device's own tasks only, the ones that changed last first, at most 200 and
  only as many as fit in one frame.

## 10. Approvals

| Message | From | Meaning |
|---|---|---|
| `approval.request` | Laptop | What wants to run: the task, the tool, its class, its arguments after redaction, any warnings, and when the request expires |
| `approval.answer` | N30 | Approve or deny, and the scope: once, this session, or this task class |
| `approval.resolved` | Laptop | The final answer, who gave it, and when |

- `approval.resolved` says who answered: `laptop`, `n30`, or `nobody` when the request expired.
- Only a `personal` device may answer. An answer from a `worker` device is refused and audited.
- The laptop holds the one record. The first answer wins, from either screen. A later answer gets
  the stored result back.
- A request expires after 15 minutes, and an expired request counts as denied (ADR 0010).
- `approval.request` and `approval.resolved` go to every paired `personal` device, through the
  laptop's outbox. A `worker` device is sent neither.
- The laptop answers `approval.answer` with `approval.resolved`, naming the answer in `re`, and
  then `ack`. The result is the one that is stored: the phone's own when it was first, the
  earlier one when it was late. The phone that answered is not sent the result a second time.
- A request for a task that stops waiting for another reason (a cancel, a deadline, a lease that
  ran out) is closed as `expired`, answered by `nobody`, so that no screen keeps showing it.
- A request that has ended is not sent to a phone that had not received it yet.
- A request is at most 64 KiB of JSON. A larger one is refused where it is made: it could not be
  read on a screen.
- The scope of an answer is stored with the request. Grants that last for a session or a task
  class take effect with the tool registry, at Gate 5.

## 11. Artifacts

Artifacts travel over HTTPS on the same port. Each is named by the SHA-256 of its content.

| Request | Meaning |
|---|---|
| `HEAD /v1/artifacts/{sha256}` | How many bytes the laptop already holds, and whether it is complete |
| `PUT /v1/artifacts/{sha256}` with a byte range | Send the next part |
| `GET /v1/artifacts/{sha256}` with a byte range | Fetch all or part |

- Every request carries the session token.
- `HEAD` and `PUT` answer with the artifact's status: its hash, the bytes received so far, and
  whether it is complete.
- A transfer that breaks continues from the byte count that `HEAD` reports.
- When the last byte arrives, the receiver hashes the whole file. If the hash is not the name, the
  file is deleted, the sender gets `artifact_hash_mismatch`, and the event is audited. A device
  checks what it downloads in the same way.
- A worker may upload artifacts for tasks it holds a lease on, and download the inputs of those
  tasks. The N30 may download the artifacts of tasks it can see.
- The size limit is the smallest of the device's limit, the task's `artifact_policy` and the
  laptop's setting. Over the limit is `artifact_too_large`.

As built at Gate 4:

- The token travels as `Authorization: Bearer <base64 of the 32 bytes>`.
- `HEAD` answers with no body; the status is in two headers, `x-geeg-received-bytes` and
  `x-geeg-complete`.
- `PUT` names its part with `Content-Range: bytes <first>-<last>/<total>`. Without it the
  request is the whole artifact, and `Content-Length` is its size; an empty artifact is sent
  this way, with a length of zero. A worker names the task it holds the lease of as
  `?task_id=<uuid>`, so the task's own size limit applies. The answer's body is the artifact
  status of `artifact.schema.json`.
- A part that does not start where the laptop's copy ends is answered 416, with the status, so
  the sender goes on from there. Too large is 413 with `artifact_too_large`, before a byte is
  kept; a content that is not its name is 409 with `artifact_hash_mismatch`, and is deleted and
  audited. A missing or unknown token is 401 with `not_paired`; anything the phone may not do
  is 403 with `policy_blocked`.
- `GET` takes `Range: bytes=<first>-<last>` and answers at most 4 MiB at a time, with 206 and
  `Content-Range` when the answer is not the whole artifact.
- A connection carries one request. It is closed when nothing moves on it for ten seconds, or
  when the request has taken fifteen minutes.
- The laptop's own limit is 256 MiB; the limit for a phone is the smallest of that, the
  phone's manifest and the task's `artifact_policy.max_bytes`.

Results are never overwritten silently. Every attempt's result is kept. If a later result replaces
an earlier one as the task's result, the earlier one stays in the record and an audit note says
what replaced it and why. The results of a fan-out are listed per child, never merged without a
record.

## 12. Action ledger

A worker writes every action to an append-only file on the phone, and sends the entries to the
laptop in `ledger.append`. The laptop acknowledges them by sequence number and copies them into
its audit log.

An entry has: a sequence number, the task and attempt, the action and its target, how long it
took, whether it worked, and the phone's own time, which is information only.

As built at Gate 4: the laptop answers `ledger.append` with `ledger.ack`, naming the append in
`re`, with `up_to_seq` the highest number in it. An entry is stored once for its device and
number, and copied into the audit log once, as the action `worker.action` with the task as its
subject; sending the same entries again adds nothing. Only a device of the `worker` tier keeps
a ledger; another is answered `policy_blocked`. The worker's actions are `task.start`,
`task.decline`, `task.exit`, `file.made`, `task.stopped`, `task.cancel`, `lease.lost`,
`lease.abandon`, `lease.refused` and `offer.repeat`.

## 13. Errors

An error is an object with four fields: `code`, `message` (safe to show, never containing a key or
a path outside the workspace), `retryable`, and `diagnostics_ref`, which points to stored detail.

| Code | Meaning |
|---|---|
| `unsupported_version` | No version in common |
| `not_paired` | The device is unknown or was unpaired |
| `bad_message` | The message failed its schema |
| `no_capable_device` | No paired device has a required capability |
| `lease_expired` | The lease ran out |
| `lease_superseded` | The result came under an old lease |
| `duplicate` | Already received. The earlier answer is returned |
| `approval_denied`, `approval_expired` | The owner said no, or did not answer in time |
| `artifact_hash_mismatch`, `artifact_too_large` | The artifact was refused |
| `budget_exceeded`, `deadline_exceeded` | A limit stopped the task |
| `dependency_failed` | A task it waited for failed or was canceled |
| `policy_blocked` | The active policy does not allow the action |
| `model_unavailable` | The configured model could not be used. Nothing was substituted |
| `canceled` | The task was canceled |
| `internal` | Anything else. The detail is behind `diagnostics_ref` |

## 14. Unpairing

Either side may send `unpair`, with an optional reason. On the laptop it deletes the device's
public key, closes its connection and is audited. The device's leases run out and its tasks return
to the queue. On the phone it deletes the stored fingerprint, and the phone tells the laptop when
it can next reach it. Pairing again starts with a new code.

When the owner unpairs on the laptop, the laptop sends `unpair` and closes the connection. When
the phone sends `unpair`, the laptop answers `ack` and closes it. After that the device gets
`not_paired`, and nothing waits for it any more: what was in the laptop's outbox for it is
dropped. The laptop keeps the device's name, for the audit trail, and marks it `untrusted`.

## 15. Finding the laptop

A device tries, in order: the address that worked last time; mDNS, service `_geeg._tcp`; a UDP
broadcast probe on the same port number; an address typed by hand; and the laptop's mesh address
if the owner set one. Discovery only finds an address. Trust comes from the pinned fingerprint.

## 16. Schema files

```
protocol/v1/
  frame.schema.json            task-submission.schema.json   artifact.schema.json
  session.schema.json          task-envelope.schema.json     ledger.schema.json
  pairing.schema.json          task-messages.schema.json     error.schema.json
  manifest.schema.json         approval.schema.json          sync.schema.json
  heartbeat.schema.json
  examples/valid/              examples/invalid/
```

`frame.schema.json` is the entry point. It checks the frame and, by the frame's `type`, the body
against the schema file that defines it. The other eight message files each accept a frame of one
of their own types. `manifest`, `task-envelope`, `artifact` and `error` describe objects, not
frames. No schema forbids unknown fields, because a receiver ignores them. The schemas refer only
to each other, and the Rust validator is built with network and file access switched off.

The examples are test data. An example is named `<schema>.<case>.json` and is checked against
`<schema>.schema.json`. The Rust tests and the Android tests both load every file in
`examples/valid` and expect it to pass, and every file in `examples/invalid` and expect it to
fail. That keeps the two implementations reading the schemas the same way. The pairing values in
section 3 have fixed test vectors in `examples/pairing-vectors.json`, computed outside the Rust
code.

The handoff names the files `protocol/*.schema.json`. They sit one folder down, in `v1`, so a
second version can live beside the first.

## 17. Left out of version 1

- Signatures on envelopes and on artifacts, and any certificate authority (handoff section 5).
- Tasks submitted by a worker.
- A relay. Only its interface exists in the code (ADR 0008).
- Any message between two phones.
- Imaging, capture and screen content.
