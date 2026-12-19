# ADR 0016: Decisions made while building Gate 5

Status: made by the architect on 2026-12-18, while building the agent runtime and its tools. Each
is for the owner to overrule.

## Context

Gate 5 is the agent runtime and its tools: the agent loop, context building, checkpoints,
streaming and cancel; the tool registry with MCP, permissions and the audit log; the workspace
shell; the approval queue (`docs/PHASE2_SPEC.md`, "Gates"). The owner asked on the night of
2026-12-18 for the remaining gates to be finished without stopping to ask. No provider key was
used: the one run against the real host that `docs/TEST_PLAN.md` asks for is the owner's, by hand,
and is listed as not run in `docs/GATE5_REPORT.md`.

## Decisions

| Made at | Decision | Why | Cost if it is wrong |
|---|---|---|---|
| Models | Anthropic's official Rust SDK, `anthropic = "=0.3.0"` (public beta, released 2026-12-18), with its default features off: `rustls-no-provider` only, the ring provider the workspace already uses, no `log` bridge, no Managed Agents | ADR 0009, point 8: the official SDK, pinned exactly. Without `log`, nothing the SDK logs reaches a log; ring keeps the build on the C compiler alone | A later SDK changes its types; the pin holds until someone moves it |
| Models | The client is built in code: the key from the store at each call, the base URL fixed to `https://api.anthropic.com`, no proxy, never `from_env` | Hard rules 2 and 12: no environment variable (`ANTHROPIC_BASE_URL`, custom headers, a proxy) can send the key elsewhere | A network that needs a proxy cannot reach the API |
| Models | The SDK's server-side `fallbacks`, which Anthropic's own guidance turns on by default for the 5.5 models, is not sent. A refusal fails the run and names its category | The spec forbids automatic model fallback (hard rule 17, "Out" list) | A refused task fails where a fallback model might have answered |
| Models | Thinking is adaptive, the one mode the current models have, with summaries shown; effort comes from the role's setting | The run view shows what the model thought between tool calls | Summaries cost nothing extra; none |
| Models | An assistant turn is kept as the provider's own record and sent back unchanged; the system prompt and the tools are fixed for a run | The provider binds thinking to the conversation; an edited history invalidates it | None |
| Models | Compaction is simple compaction: the whole conversation becomes one message with the task and a summary written by the compactor role; nothing older and no thinking is sent again. The full steps stay in `run_steps` | The provider's guidance for client-side compaction that keeps thinking valid | The run loses detail the summary left out |
| Models | Exact model ids are the SDK's and the documentation's: `claude-opus-5-5`, `claude-sonnet-5-5`, `claude-haiku-5-5`, `claude-fable-5-2`. They were not read from the provider's live model list, which needs a key | ADR 0009, point 6 | An id that changed fails its run clearly, as intended |
| Models | Prices were read on 2026-12-18 from platform.claude.com/docs/en/about-claude/pricing and are a setting with that date: Opus 5.5 $4/$20, Sonnet 5.5 $2/$10, Haiku 5.5 $0.10/$0.50 (and $0.50/$2.50 for prompts over 100,000 tokens), Fable 5.2 $8/$40 per million input/output tokens, with their cache prices | ADR 0009, point 15 | Wrong prices make the spend check wrong; they are shown in Settings with their date |
| Models | A model with no price is not called: the run fails and says to set one | The spend check cannot work without it | None |
| Spend | The check before a call takes the worst case: the prompt estimated at a token for every three characters, at the full input price, and a reply as long as the role allows. Past the provider's daily cap or the task's budget, the call waits for the owner as a side-effect "tool" named `spend_anthropic`, with the amounts as its arguments | ADR 0009, point 14: a call that would pass a cap needs the owner's approval, and is not cut short | With a cap of 1.00 USD, a run asks after about six calls of a Sonnet role with 16,000 tokens of room; a grant for the run covers the rest |
| Spend | A call on its way holds its worst case against the day's cap until its real cost is recorded, so runs that check at the same moment cannot pass the cap together. A day's spend that cannot be read means the owner is asked | Found by the review: six runs could each see room for one more call | A run may ask a little early while another call is out |
| Spend | A day is the laptop's own date | The owner thinks in local days | A run across midnight is counted on two days |
| Tools | Built-in tool names use `_` (`fs_read`, `shell_run`, `worker_dispatch`): the API allows no dot | The architecture's `worker.dispatch` cannot be a tool name | None |
| Tools | Read-only by default: `fs_read`, `fs_list`, `fs_search`, `memory_search`, `todo_update`, `worker_collect`, `agent_spawn`, `agent_collect`. Side-effect: `fs_write`, `shell_run`, `artifact_save`, `memory_write`, `worker_dispatch` | ADR 0010's list; starting a subagent changes nothing outside the harness, and its own calls are asked for | The owner may change any class in the Tools screen |
| Tools | An MCP tool is side-effect until the owner says otherwise, whatever its server's `readOnlyHint` says, which is shown | `docs/ARCHITECTURE.md`, section 10 | None |
| Tools | The MCP client is written here: `initialize`, `tools/list`, `tools/call` and `ping` over a server's standard streams. A server whose reported version differs from its pin is stopped at once and marked refused, with the reason | The official Rust MCP SDK (`rmcp` 3.16.0) is async, carries the 2026 protocol's extensions and many crates; four requests suffice | A server that needs sampling, elicitation or resources does not get them |
| Tools | The shell is Windows PowerShell, from the workspace, with a time limit (120 s unless asked, at most 900 s), cancel, and the whole process tree ended. It runs in a Windows job object: when it exits, runs out of time or is canceled, every process it started ends, so a process left behind cannot hold the run. Its environment leaves out every variable whose name or value looks like a secret | No sandbox is built (`docs/ARCHITECTURE.md`, section 10). The scrubbed environment keeps keys out of what the process is handed, nothing more: a command can still read the user's stored environment and unwrap the user's DPAPI files, such as `providers\anthropic.key`. That is why `shell_run` asks the owner unless granted | A tool that needs one of those variables does not get it |
| Tools | The approval card of a command warns of paths outside the workspace, the network, package installs, raised privileges and deletion, and says there is no sandbox | ADR 0010, point 12 | The warnings come from words; a command can hide what it does |
| Tools | An MCP server is started with the same scrubbed environment as the shell | Found by the review: servers inherited the whole environment, `ANTHROPIC_API_KEY` included | A server that needs a secret-looking variable must be given it another way | after links and junctions are followed; a missing part of a path may not climb with `..`; device names and streams after a colon are refused; a search does not follow links | `docs/TEST_PLAN.md`, Gate 5, "Shell" | None |
| Tools | A task class has one workspace: the folder set for it in Settings, or `<data folder>\workspaces\<class>` | Runs of one kind of work see each other's files, and the memory scope "workspace" has one meaning | Two tasks of one class can step on each other's files |
| Approvals | A tool call has one `tool.call` audit row, written when its fate is decided: started, denied, switched off, interrupted. Asking stays audited as `approval.request` and `approval.answer` | `docs/TEST_PLAN.md`, Gate 5, "Tool audit" | None |
| Approvals | An answer for the session makes a grant for that tool in that run; for a task class, for that tool in every run of the class until withdrawn; once makes no grant | ADR 0010, point 9 | None |
| Approvals | A side-effect call whose arguments are too large to show the owner (over 64 KiB) is answered with an error the model can work around, such as writing a file in parts; the run goes on | Found by the review: it used to end the run | None |
| Approvals | The collect tools follow the owner's class and switch like every other tool: switched off, they are refused; made side-effect, they ask | Found by the review | None |
| Approvals | A denied or expired answer ends the run, and the task fails (ADR 0010, point 11) | The default the ADR names | A run that could have done without the tool stops |
| Runtime | The agent runtime is a device of the laptop: tier local, capability `agent`. It claims an offer of a task of the owner's own only while fewer than `max_runs` such tasks are held (two by default, four at most); the others are declined and offered again after a rest. Subagents are always claimed and start at once; a run may have three going at once. The device holds up to 52 leases: every run the setting allows, each with its subagents and theirs | Found by the review: claiming every offer filled the device's places with waiting tasks, so a subagent was never offered and its parent waited for ever | A task of the owner's own may wait up to the rest time after a place frees |
| Runtime | Each run works on a thread of its own and comes back into the engine for every decision, through a handle that does not keep the engine alive. Model and tool calls happen outside the engine's lock, and so do hashing and writing an artifact and stopping an MCP server a run still uses. A cancel reaches the run at once, and no tool or model call starts for a task that is no longer running | The engine stays one thread at a time; a minute-long call blocks nothing else | None |
| Runtime | The state of a run is written after every step: the plan, each model call, each tool call, the results going back, a compaction, the end. A run goes on from there after a restart | `docs/ARCHITECTURE.md`, section 19 | A file per step in the database |
| Runtime | A side-effect call that had started when the app stopped is not run again: the run fails as retryable, and since agent tasks are not idempotent by default the task waits for the owner | `docs/ARCHITECTURE.md`, section 19 | The owner decides each time |
| Runtime | Tool results are redacted before the model sees them, so a key in a file the agent reads goes to no provider | Hard rule 2, the core's rule that what is stored is what is acted on | A tool result that needs a key-shaped string loses it |
| Runtime | Only a task of its own gets the planner's first todo list; a subagent works from its brief | The planner role of ADR 0009 has one job | One more call per run, on Opus |
| Runtime | Subagents get the parent's read-only tools unless named, and a share (half unless asked) of what the task has left after its own spend and what its other subagents hold: one that still runs holds the budget it was given, one that ended what it spent. The task's own calls count both, so all of them together stay inside the task's budget. A run at depth 2 is not given `agent_spawn`, which also refuses at that depth | `docs/ARCHITECTURE.md`, section 9 | None |
| Runtime | Work sent to phones is child tasks of the run's task and keeps its sensitivity: a personal task's work stays off worker phones. `worker_collect` and `agent_collect` wait until every named child ended | Hard rule 16 | To use worker phones the owner ticks "A worker phone may run it" on the agent task |
| Screens | The text of a reply while it arrives is read by the run view about once a second (`live_text` of `run_get`), not pushed on a channel | One mechanism the screen already uses; deltas never touch the database | A second of delay |
| Keys | A provider's key is a DPAPI blob in `providers\<provider>.key`. It is taken from the clipboard (which is then emptied) or from `ANTHROPIC_API_KEY`, never typed into the web view, and the engine is told never to write it | Hard rule 8 | Two clicks instead of a paste |
| Debug | A debug build may run agent tasks on the fake model when `GEEG_HARNESS_FAKE_MODEL` is set; nothing calls it otherwise, and a release build has no way to | The keyboard runs exercise an agent task without a key | None |

## Known limits

- No run against the real provider: the client was tested through the SDK's own test double,
  which runs the SDK's code with no network.
- The MCP client was tested against a stand-in server written here, not against a real one.
- The shell has no sandbox (by the spec); a command can do anything this Windows account can.

## Consequences

- `docs/ARCHITECTURE.md` (sections 9, 10, 14, 16 and 18), `docs/TEST_PLAN.md` (Gate 5) and ADR
  0009 (the model ids and prices) were brought in line.
- Overruling a decision here means a change to the code it names, and its tests.
