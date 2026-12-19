# ADR 0015: Decisions made while building Gate 4

Status: made by the architect on 2026-12-18, while building the worker phones' gate. Each is for
the owner to overrule.

## Context

Gate 4 is the worker phones: capability manifests, offers and claims, heartbeats, results,
artifact upload and the action ledger (`docs/PHASE2_SPEC.md`, "Gates"). The owner asked on the
night of 2026-12-18 for the remaining gates to be finished without stopping to ask, deciding
what had to be decided. No worker phone is named for Phase 2 (`docs/TEST_PLAN.md`, section 7),
the N30 belongs to another line of work, and nothing touched a phone. Every check that needs a
real phone is listed as not run in `docs/GATE4_REPORT.md`.

## Decisions

| Made at | Decision | Why | Cost if it is wrong |
|---|---|---|---|
| Setup | Each gate stays on its own branch, made from the branch of the gate before it. Nothing is merged into `main` and nothing is pushed | `docs/PHASE2_SPEC.md`, "Working rules", and ADR 0010: nothing goes into `main` or out of the laptop without the owner's yes, which was given for Gates 2 and 3 only | One fast-forward of `main`, and one push, when the owner says so |
| Protocol | The orchestrator's result report, outcome and decline reason are the protocol's message types | One definition: the stored JSON is unchanged and the two cannot drift apart | None |
| Protocol | `packet_of` is the one function that builds a packet; it copies the listed fields and nothing else, and an agent task has none | `docs/PROTOCOL.md`, section 7; a test plants a marker in every other field and finds none | None |
| Protocol | The proof's bytes moved from the device registry to the protocol crate | The worker builds on the protocol crate alone, with no laptop code | None |
| Routing | A phone's readings reach the orchestrator as their own stored event, `DeviceStatus`, sent only when a reading changed; free storage is kept to 64 MB | Routing waits on them, so a replay must see them; one more stored row per heartbeat would make the log grow with every phone | Readings that move by less than 64 MB are not seen |
| Routing | A device that may run a task but cannot take it now makes the task wait. Free storage is judged against the whole storage for "may run", and against what the last heartbeat said for "now" | ADR 0013's review asked that a reading that changes must not fail a task for good | A task can wait long for a phone that stays full |
| Routing | A reading a device does not report is no objection, except free storage that a task asks for | A phone that cannot report its battery must still get work; a task that needs space must not land on a phone that may be full | A phone without Termux's API add-on is not held back by its battery |
| Routing | Hours from a manifest are the laptop's local time; the core turns them into UTC minutes when the phone signs in, and that is what is stored | Replay must give the same routing whatever the clock's time zone does | After a change to or from daylight saving, a phone's hours are an hour off until it signs in again |
| Routing | The power policy holds for the worker tier only. An idle phone given work is a start; waves of three, 20 seconds apart; one phone of a power group per wave; a phone already working, or one that started in this wave and finished, is no new start; none below 40 percent unless charging | `docs/ARCHITECTURE.md`, section 7; the laptop and the owner's phone are not a swarm | The settings are in `PowerPolicy` |
| Routing | The power policy's 80 percent bound is not built | Holding a charge below 80 needs control of the charger, which needs root, and the worker uses none | Phones charge to full |
| Routing | The power policy is off in the orchestrator's own defaults and on in the app's | The simulator sets it per scenario (ADR 0004) | None |
| Core | Offers and cancels go to a phone that is connected now, and only then | `docs/PROTOCOL.md`, section 9: offers are not queued; an offer that cannot arrive runs out like one nobody claimed | A phone that drops its connection loses its offers |
| Core | A personal task is never put in a packet for a worker phone, even if routing chose one | Hard rule 16, a second time where the packet is made | None |
| Core | A claim under a lease that is not current is answered `lease_superseded`, and the worker stops | The task is someone else's now | None |
| Core | A result settles nothing until every artifact it names is stored with its size; until then it is answered `internal`, retryable | `docs/PROTOCOL.md`, section 7; no new error code was added to version 1 | The worker's error does not say "artifact missing" in its code, only in its words |
| Core | A result that says succeeded but lacks a file the task must produce is a failed, retryable attempt | The task did not do what was asked; the stored event is the converted result, so a replay agrees | A task whose command can never make the file uses up its tries |
| Core | Progress is a row of the session log, kept at most once a second for each task; the screen shows the newest fifty | The screen follows the log; a chatty phone must not fill the database | Progress in between is not kept |
| Core | A worker may send an artifact while it holds a claimed lease (on the task it names); it may fetch the inputs of its tasks; a personal phone may fetch the artifacts of the tasks it sent; HEAD when either holds | `docs/PROTOCOL.md`, section 11 | A worker cannot fetch an artifact of another task |
| Core | The laptop's own artifact limit is 256 MiB | One owner's phones and files; the grant is the smallest of this, the phone's and the task's | A larger file must be split |
| Core | Each session keeps the SHA-256 of its token, not the token | The token is an auth header and is never kept in the clear longer than needed | None |
| Core | A ledger entry is stored with no link to the task it names | A phone's record is kept whatever it says, and a bad name must not fail the write | An entry may name a task the laptop does not know |
| Storage | Artifacts are files named by their SHA-256 in `artifacts/complete`, parts in `artifacts/partial`; a part is taken only where the stored copy ends; unfinished parts older than a day are deleted at start | `docs/PROTOCOL.md`, section 11: a broken transfer goes on from the byte count | A transfer paused for a day starts again |
| Transport | The token as `Authorization: Bearer`; `?task_id=` on a PUT; HEAD's status in two headers; PUT's in its body | The protocol named the parts but not the form | The worker and the listener change together |
| Transport | A connection carries one request and is closed when nothing moves on it for ten seconds, or after fifteen minutes | The Gate 3 rule closed every connection ten seconds after it opened, which would cut every upload that takes longer; silent connections must still give their places back | A phone on a link that stalls for ten seconds starts its part again |
| Worker | One Rust program, `geeg-worker`, built for `aarch64-linux-android` (API 26) with the NDK on this laptop | ADR 0004, point 5, left the choice to Gate 4; the NDK was already installed | A phone older than Android 8 cannot run it |
| Worker | The key is a file in the worker's own folder (0600), and the manifest says `file` | Whether Termux's Keystore add-on can sign with P-256 could not be checked without a phone (ADR 0008, point 23) | A key that could be copied by whoever can read Termux's files |
| Worker | Heat is read from the battery's temperature, on Android's scale: 0 under 40 Â°C, then 43, 46, 49, and 4 above | Android's own thermal status needs a permission Termux does not have | A hot processor with a cool battery is not seen |
| Worker | A non-zero exit is a retryable failure, except 126 and 127; a task that runs out of time is `deadline_exceeded`, not retryable | A program that is not there will not be there next time | A flaky command that exits 127 is not tried again |
| Worker | A task's processes are stopped as a group on a phone, and as a tree with `taskkill /T` on a desktop | A shell's children must not live on after their lease | None |
| Worker | The worker does not check its own hours | It has no reliable local time offset; the laptop routes by the hours in the manifest | A phone offered work at the edge of its hours takes it |
| Worker | Results and ledger entries wait on the disk, in `state.json` and `ledger.jsonl`, until the laptop acknowledges them; the state file is written whole and put in place of the old one | Power can fail on a phone as on the laptop | A file per state change |
| Worker | The worker counts leases on `CLOCK_BOOTTIME` from the heartbeat that renewed them, and looks at them every half second | `docs/PROTOCOL.md`, section 8: the worker gives up first, and sleep counts | Not confirmed on a phone |
| Screens | The new-task dialog has a command, the files to bring back, and a box the owner ticks to let a worker phone run it | ADR 0013: a task typed on the laptop is the owner's own words and goes to a worker only with leave | None |
| Screens | A phone's power group is edited in place; a worker's readings are in its panel, its load in the list | One field is edited where it is shown | None |
| Review | A result is checked, and its files linked, only under the task's current lease or the lease in doubt of a blocked task; the attempt is the lease's | A result for another task could stop the engine, and a stale one could attach files | None |
| Review | An upload and a HEAD name their task with `?task_id=`; any paired tier that holds the lease may send | The task's size limit applies, and a personal phone that runs work can send its files | The worker and the listener change together |
| Review | Disk is bounded: 1 GiB of unfinished uploads, 2 GiB a phone an hour, unfinished parts swept hourly, progress every 5 s keeping the last 4,096 characters, and a session may send 200 messages at once and 20 a second | The session log and the ledger are only ever added to, and a full disk stops the engine | A phone that legitimately sends more waits |
| Review | A restart forgets the wave of starts, and a device is restored as routing was last told about it, from the database | The memory must equal a replay | None |
| Review | The worker watches each lease inside its task every half second, as well as in its session | A reconnect could hold the session for half a minute past a lease | None |
| Review | A task's processes end with it: its group after a normal exit, every task when the worker stops (Ctrl-C, Termux closing), and at start whatever carries its folder's mark, `GEEG_TASK_OF` | A task must not outlive its lease | None |
| Review | A file named as a result that is a link, lies under one, or is larger than the phone sends, is not collected | A task could hand back the worker's own key | A task that makes its output through a link loses it |
| Review | A task with input files is refused with `bad_message`: the worker does not fetch inputs yet | Better said than run without them | Tasks with inputs cannot run on a worker |
| Tests | The UI tests run in one worker thread with thirty seconds per test | This laptop runs other heavy work, and the heavy-job wrapper runs tests at below-normal priority | A slower run |
| Tests | The eight-worker fan-out is a case file written by its test from the scenario in code | One source for the scenario, checked on every run | Changing the scenario means writing the file again (`GEEG_WRITE_CASES=1`) |

## Known limits

- No real phone ran the worker: not inside Termux, not through a period of sleep, not with
  Shizuku present or absent, not after a reboot (`docs/TEST_PLAN.md`, section 5, "On a real
  phone").
- Whether a Phase 2 task on a real phone must take the 0.5 line's shared phone lease is still
  the owner's to decide before any real phone is used (ADR 0004).
- The worker reports `wifi` as its only network, whatever it uses.
- A worker that loses its connection keeps running its tasks until their leases run out, then
  stops them; a result made meanwhile waits on its disk for the next connection.
- The UI tests fail to start their worker when the laptop's processor is saturated by other
  work: the test runner gives a worker 60 seconds to start, and that is not a setting.
- A phone that holds a task's lease can learn by HEAD whether the laptop holds a file of a given
  SHA-256. It must know the hash first.
- The worker's code for a phone (process groups, signals, the end of leftovers) was compiled and
  linted for Android, and tested only on Windows, where it does nothing.

## Consequences

- `docs/PROTOCOL.md`, `docs/ARCHITECTURE.md` and `docs/TEST_PLAN.md` were brought in line where
  a decision completed them.
- Overruling a decision here means a change to the code it names, and its tests.
