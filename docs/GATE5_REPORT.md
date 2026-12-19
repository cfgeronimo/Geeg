# Gate 5 report: the agent runtime and its tools

Written 2026-12-18. Gate 5 is the agent runtime and its tools: the agent loop, context building,
checkpoints, streaming and cancel; the tool registry with MCP, permissions and the audit log; the
workspace shell; the approval queue (`docs/PHASE2_SPEC.md`, "Gates"). This report gives the
decision, the evidence and the next step, as `docs/TEST_PLAN.md`, section 8, asks.

## Decision

Gate 5 is met with the fake model. It is not met against the real provider: the one run against
`api.anthropic.com` that the test plan asks for needs the owner's key and money, and was not done
(how to do it is below).

The work is on branch `phase2/gate5-agent-runtime`, made from Gate 4. It is not merged into
`main` and not pushed (the spec's working rules, ADR 0010). Nothing under `app/` changed, and
nothing touched the N30, `adb`, the worker phones or the other line's work tree.

| Gate 5 line | Built in | Proved by |
|---|---|---|
| Agent loop, context builder, checkpoints | `agent_runtime` | A checkpoint after each step, resume after a restart, the turn limit, compaction that keeps every step in the database, the depth limit |
| Streaming and cancel | `model_gateway`, `core` | The SDK's own test double streams a reply and is cancelled mid-stream; a cancel from the owner stops the run and its tool never runs |
| Model client | `model_gateway`, on Anthropic's official Rust SDK, pinned | 18 tests through the SDK's mock transport: tool rounds with thinking sent back unchanged, a missing model fails with one request, overload retried twice, no key sends nothing, a key in no error |
| Tool registry, MCP, permissions | `tool_registry`, `core` | Read-only tools run, side-effect tools ask, grants for once, the run and a task class cover what they say; MCP tools are side-effect until the owner says otherwise; a server whose version differs from its pin is not started |
| Audit log | `core`, `storage` | One `tool.call` row for each call, with redacted arguments; a fake key in the arguments appears nowhere that is kept |
| Workspace shell | `tool_registry` | The command starts in the workspace, has a time limit and cancel, and every process it started ends; the file tools refuse paths outside the workspace, through links, and to other computers |
| Approval queue | `core`, the screens | The Approvals page and the task panel; a request left 15 minutes counts as denied |
| Screens | `laptop/src` | 36 new UI tests; a keyboard run of an agent task in the real app |

## Evidence

From `scripts\check.ps1 -E2e`, run on 2026-12-18 from 20:44 to 20:51 on commit `a1977a8`. Every step passed.

| Step | Result |
|---|---|
| `disk` | Drive C: had about 97 GB free |
| `guard` | `app/`, `docs/SPEC.md` and `docs/DECISIONS.md` are the same as on `main` |
| `secrets` | No key-shaped string and no 0.5 credential file name in the tree |
| `scripts` | 42 passed, 0 failed |
| `phase1` | 174 run, 0 failed, 0 skipped: the same as `docs/TEST_BASELINE.md` |
| `ui` | 112 passed, 0 failed. The type check and the build pass |
| `fmt`, `clippy` | Clean, with warnings as errors |
| `rust` | 599 passed, 0 failed. Two more are not tests: a diagnostic and a fixture writer, run only when asked |
| `bridge` | 60 run, 0 failed, 0 skipped. One of them is the Kotlin bridge against the real listener |
| `e2e` | Five of five steps of the first slice, seven of seven with a stand-in phone, and four of four of an agent task with the fake model |

The Rust tests by crate: core 172, orchestrator 123, storage 59, protocol 38, the app's commands and web-view policy 34, device registry 31, secrets 28, tool registry 24, the worker 21, transport 19, model gateway 18, agent runtime 13, telemetry 13, simhost 6. Gate 4 ended with 507.

### Were the tests able to fail?

The tests were written with the code. Where a first run was green at once, the code was broken on
purpose and the tests caught it. Before the review, eight: a side-effect tool run without asking;
no audit row when a call starts; arguments not redacted; the workspace without a border; the MCP
pin not checked; spend past the cap going on; a run at depth 2 given the tool that starts a
subagent; a missing model tried again.

For the review's fixes, three more, each caught: the calls on their way left out of the cap; the
subagents' budgets counted from the whole budget; and the old device, which claimed every offer
with six places (the subagent was never offered and its parent waited until the test gave up).
Each half of that last fix (declining offers past the limit, and enough places for subagents)
holds the test green by itself.

### Measurements

| What | Value |
|---|---|
| The idle app, one window, with the listener running | 422.2 MB, against a budget of 600 MB |
| The full check with the three keyboard runs | About 7 minutes |

## Crashes and slips

The laptop did not lose power, no job ran over its time, and the laptop's own model was never called. Every build and test run took the lock.

One full check failed, at the Rust step: a simulator test compared a case file as text, and the Anthropic SDK turns on a feature of `serde_json` for the whole workspace that keeps keys in the order they were written instead of sorting them. Nothing behaves differently; the test now compares the lines as JSON, and the check ran again from the start.

## The review

One reviewer read the whole of Gate 5 (`6dae864..fd50541`) against the spec, the architecture,
ADR 0016 and the SDK's own source, without building or running anything. It found one critical
defect, five important ones and nine smaller ones. All are fixed except the one marked below, and
each fix that a test can show has one.

| Finding | Fix |
|---|---|
| Critical: the read-only file tools, which never ask, took a path to another computer (`\\host\share`) and made Windows contact it, leaking the account's hash | Paths to other computers, device paths and absolute paths outside the workspace are refused before the file system is touched |
| Six runs checking the cap at once each saw room for one more call, and could pass it together | A call on its way holds its worst case against the day's cap until its cost is known |
| Subagents' budgets were each a share of the whole budget, so four could be given four budgets | A subagent's share comes from what the task has left after its own spend and what its other subagents hold |
| The agent device claimed every offer: six waiting tasks filled its places, so a subagent was never offered and its parent waited for ever | Tasks of the owner's own past the run limit are declined and offered again later; the device has places for every run's subagents and theirs; three subagents at once for a run |
| A process a command left behind kept the run waiting for ever, past its time limit and cancel | The command runs in a Windows job object; when it exits, times out or is cancelled, everything in it ends |
| MCP servers got the laptop's whole environment, `ANTHROPIC_API_KEY` included | They get the shell's scrubbed environment |
| Smaller: a re-run `agent_spawn` after a crash stopped the engine at every start; removing an MCP server froze the engine while a run used it; artifacts were hashed inside the engine's lock; the collect tools ignored the owner's class and switch; a cancel reached the run only at the next tick; `fs_read` read a whole file before cutting it; arguments too large to show ended the run; an unreadable day's spend passed the cap check; the clipboard could be read past its end; ADR 0016 claimed a command could not read the keys | Each fixed. The claim is corrected: there is no sandbox, and a command can unwrap the user's DPAPI files, which is why the shell asks |

The re-run of `agent_spawn` after a crash needs the app to die between two writes, and has no test;
the fix makes the second call find the first one's child and write nothing.

The reviewer found these sound: the approvals and grants, the keys (the client is built in code,
the base URL is fixed, no proxy, no fallback, the SDK reads no environment variable), redaction of
everything kept, the workspace's handling of `..` and links, the step loop's bookkeeping, the
storage's parameters and append-only steps, and the threads.

## Not run

- **The real provider.** No call went to `api.anthropic.com`. To make the one run the test plan
  asks for: start the app, put the key in with Settings, Providers, "Take it from the clipboard"
  (or "Take it from ANTHROPIC_API_KEY"), keep the daily cap at 1.00 USD, and start an agent task
  such as "List the files in the workspace and say how many there are." Record its run view (the
  model, tokens, cost) in this report.
- No release build of the app. No audit of the packages for known flaws.
- The MCP client was tested against a stand-in server written here, not a real one.

## Open points for the owner

1. **The branches.** Gates 4 and 5 stay on their own branches, each made from the one before.
   `main` holds Gates 2 and 3. Fast-forwarding `main` and pushing wait for your word.
2. **The real run.** It costs a few cents of the 1.00 USD cap and needs your key.

## Next step

Gate 6: the tester, on branch `phase2/gate6-tester`.
