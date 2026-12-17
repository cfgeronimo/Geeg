# Geeg laptop app (roadmap phases 18, 20, 21, 22)

The laptop is an extension of Geeg on the N30. The phone keeps memory, approvals and everything
personal; when a task is too heavy for it, it hands the task to the laptop. The laptop runs it on
its own model (worker **L1**, llama-server on `:8091`) or spreads it over the worker phones P1–P8,
learns which worker and model suit each kind of task, and hands the answer back.

Code: `laptop/swarm/laptop_app.py`, `learner.py`, `desktop.html`. It is built on PR 5's
`coordinator.py` and does not change it: same SQLite file (`C:\Geeg\swarm.db`), task states,
worker registry and API. Run `py laptop_app.py` **instead of** `coordinator.py`.

## How it picks a worker (phase 18, learning)

1. **Capability first.** Each task kind has a minimum model size (`learner.MIN_MODEL_B`): code and
   builds need 9B (the laptop), big thinking and merging need 4B, extraction and checking run on
   0.8B. A worker whose hottest CPU zone is 90 °C or more is skipped; 80 °C and up counts as slower.
   Heat is read over USB (adb + su) every 30 s; the N30 is never read (`provision.FORBIDDEN`).
2. **Learning orders the rest.** For each (kind, model) it keeps good/bad counts and samples from
   Beta(good+1, bad+1) on every pick (Thompson sampling), so it mostly uses what works and still
   tries others now and then. For each (worker, model) it keeps moving averages of prompt and
   generation speed, seeded from `results/bench-raw.jsonl` and updated from llama-server's
   `timings` after every task. Score = sampled quality − 0.5 × t/(t + 60 s), t = expected seconds.
3. **What counts as good or bad.** Finished unchecked: +0.5 good. Error or timeout: +0.5 bad.
   Checker PASS/FAIL (swarm jobs): ±1. cfg's thumbs up/down from the N30: ±2.

Because each worker runs one model, choosing a worker is choosing a model. Swapping a worker's
model stays with phase 19 (`provision.py push-model` / `serve`); the learning table then shows
which model earns its place on which phone (Desktop → Learning).

## Swarm jobs (phase 21)

`plan` (on a ≥4B model: split into ≤6 independent parts, JSON list) → each part on the best free
worker → a **different** worker checks it (PASS/FAIL) → one redo elsewhere on FAIL, then the part is
dropped and named as missing → `merge` on a ≥4B model. A failed plan runs the goal as one part; a
failed merge returns the parts joined. Parallelism is per task, not per layer: splitting one model
over phones (llama.cpp `rpc-server`, exo, prima.cpp) stays an experiment because USB/Wi-Fi links
and SD835 cores make it slower than one phone per task.

## N30 hand-off (phase 22)

Two ways in, both with `Authorization: Bearer <GEEG_PHONE_TOKEN>` (this token opens only
`/handoff` and `/v1`, nothing that manages workers):

- **OpenAI-compatible** `POST /v1/chat/completions`, model `geeg-auto`, `geeg-swarm` or
  `geeg-<Job>` with the N30's `TaskPlacement.Job` names (`geeg-LONG_RESEARCH`, …). The N30's
  existing `LaptopClient` (OpenAI client) can point here instead of `:8091` with no new code.
  `stream: true` works (one chunk, then `[DONE]`).
- **Hand-off** for long work with progress:
  `POST /handoff {"text", "kind", "swarm", "max_tokens", "needs_approval"}` → `{"id": "t12"|"j3", "state", "progress"}`;
  `GET /handoff/<id>?since=<state>&wait=25` long-polls (use the change for a progress notification);
  `POST /handoff/<id>/cancel`; `POST /handoff/<id>/feedback {"good": true|false}`.

What the N30 side needs (owned by the N30 thread, not built here, switch stays off until cfg
expands to the laptop): `TaskPlacement.Context.phoneOnly = false`, laptop base URL
`http://192.168.1.7:8770`, the phone token in the encrypted key store, home Wi-Fi check before
sending (already in `HomeNetwork`), and a notification per progress change. Workers only get the
text of the task, never memory, contacts or mail. Anything consequential is still confirmed on the
N30; the laptop only produces text.

## Geeg Desktop (phase 20)

`http://192.168.1.7:8770/` (token saved in the browser): **Workers** (who would get a task of a
chosen kind, and why: fits, heat, quality, tries, estimated seconds, score), **Send** (one worker
or swarm), **Tasks**, **Jobs**, **Learning**. Open WebUI or LibreChat can be added as the chat
front end by pointing them at `/v1` with model `geeg-auto` (planned in the master roadmap; not
installed by this change).

## Storage on the 5 TB drive

`vault.py`. Root = `GEEG_STORE`, else `D:\Geeg` (the external drive that already holds
`D:\Media`, `D:\Backup` and `D:\HomeHub`; nothing outside `D:\Geeg` is touched), else `C:\Geeg\store`.

- **Compacted chats**: the N30 sends `POST /archive/chats {"id", "device", "title", "project", "summary", "messages"}`.
  Saved gzipped under `chats\<device>\<year>\`, searchable (SQLite FTS5) with `GET /archive/chats?q=`,
  reopened with `GET /archive/chats/<id>`. Sending the same id again replaces it.
- **Backups**: `POST /backup/<device>/<name>` with the raw bytes (and `X-Sha256`) — the N30's own
  encrypted memory export, or a worker's `/data/geeg` tarball. The last 7 per name are kept.
- The N30 stays the authority for its memory (Dec 15 rule): these are copies it chose to send, and
  nothing here deletes anything on a phone.

## One Geeg on both devices

`persona.json` on the drive holds how Geeg talks (default = the N30's `ConversationStyle` line: cfg, los,
boss, answer first, one clarifying question at most) plus **lessons** cfg teaches it. Every laptop
answer (hand-off, `/v1`) starts from it unless the caller sends its own system message, so a hand-off
sounds like the phone. Edit it on Desktop → Geeg, or from the N30: `POST /persona {"teach": "..."}`
or `{"style": "..."}` (phone token allowed). The N30 can fetch `GET /persona` to use the same text.

## Paid models (phase 23)

`cloud.py`: Claude (`ANTHROPIC_API_KEY`, `GEEG_CLAUDE_MODEL`, default `claude-sonnet-5-5`), ChatGPT
(`OPENAI_API_KEY` + `GEEG_OPENAI_MODEL`) and DeepSeek (`DEEPSEEK_API_KEY` + `GEEG_DEEPSEEK_MODEL`).
Used only when the request names one (`"cloud": "claude"` on `/handoff`, or model `cloud-claude`
on `/v1`); never picked by the router, never a fallback, one at a time, labelled "(paid)".
`GET /cloud` shows which keys are set.

## Experiments: many models per task and phone

`experiments.py` + Desktop → Experiments. A trial = "try this model for this kind (on this phone or
any)". Trials get tasks like any other candidate (the learner's sampling explores them). With 20+
results each, **Pick winner** promotes the best (small score bonus) and retires any more than 0.1
below it for that kind only. **Load next** lists which trial model each phone should load to finish
its trials, skipping models too big for its RAM (file ≤ 40% of RAM; laptop up to 14 GB). Loading is
phase 19 (`provision.py push-model` / `serve`) and model swaps still need cfg's yes.
`experiments-seed.json` loads the current picks plus candidates on first run.

### Best laptop model (6 GB GPU + 16 GB RAM)

Fast default: Huihui-Qwen3.5-9B-abliterated Q4_K_M (mostly on the GPU). Best quality that fits:
a 27B abliterated at Q3_K_M (~13 GB, GPU + RAM, *~2–4 tok/s*). Newer 27B builds exist now
([Huihui-Qwen3.8-27B-abliterated](https://huggingface.co/huihui-ai/Huihui-Qwen3.8-27B-abliterated-GGUF),
[Qwen3.6-27B MTP](https://huggingface.co/huihui-ai/Huihui-Qwen3.6-27B-abliterated-MTP-GGUF)); they are
seeded as laptop trials against the Qwen3.5 27B already in `C:\Models\library`, so the measurements
choose. A MoE such as [Qwen3.5-35B-A3B abliterated](https://huggingface.co/noctrex/Huihui-Qwen3.5-35B-A3B-abliterated-MXFP4_MOE-GGUF)
would be faster per token but its files are ~18 GB+, past what 16 GB RAM can hold; skip until more RAM.

## The Windows app: Geeg Laptop

`laptop/swarm/GeegLaptop.pyw` + `install.ps1`. Install once, from `laptop\swarm`:

```powershell
powershell -ExecutionPolicy Bypass -File install.ps1      # -NoAutostart to skip start-with-Windows, -Uninstall to remove
```

That adds **Geeg Laptop** to the Start menu and desktop, and a "Geeg Laptop service" shortcut in
Startup. Opening it starts the service if needed (pythonw, no console; log in
`C:\Geeg\logs\laptop-app.log`) and shows the app as its own Edge app window. Tokens are created once
in `C:\Geeg\laptop.json`; the window signs itself in. `GeegLaptop.pyw --stop` stops the service.
It replaces `coordinator.py`: if that is still running on 8770 the app says so instead of starting.

### Running experiments from the app

Experiments page:
- **Load** puts a trial's model on the chosen phone (copies it from `C:\Models\library` if missing,
  sha256 checked, then restarts that phone's llama-server with its usual threads and cores). It asks
  first. Never the N30; the laptop's own model (L1) is changed by hand.
- **Run test** sends that kind's test set (`testsuite.py`: 1–5 prompts per kind with automatic checks:
  exact numbers, required words, valid JSON, length) to that phone, grades the answers, and feeds each
  pass/fail into the learner. Speed is recorded from the same runs. Results show per prompt.
- **Test every trial that's loaded** starts one run per phone for trials already loaded.
- After each run the kind is evaluated: with 20+ results each, the best is promoted, clear losers retired.

## Run

```powershell
$env:GEEG_SWARM_TOKEN = "<long random text>"
$env:GEEG_PHONE_TOKEN = "<another long random text>"   # optional, for the N30
py laptop_app.py          # http://192.168.1.7:8770
```

Options: `GEEG_LAPTOP_WORKER=0` (don't use the laptop's own model), `GEEG_LAPTOP_MODEL_URL`
(default `http://127.0.0.1:8091`), `GEEG_LAPTOP_MODEL`, `GEEG_LAPTOP_MODEL_TOKEN`, `GEEG_HEAT=0`.
Tests: `py -m unittest test_provision test_coordinator test_laptop_app test_vault_experiments test_testsuite` (68 pass in the cloud).
Storage: `GEEG_STORE` (default `D:\Geeg`).

## Research used

- Learning which model to route to from bandit feedback: [arXiv 2510.07429](https://arxiv.org/html/2510.07429v1),
  [arXiv 2510.00841](https://arxiv.org/html/2510.00841) (dueling feedback). Kept to a Beta posterior per kind and model.
- Splitting one model across devices: [exo](https://www.cnx-software.com/2025/02/18/exo-software-a-distributed-llm-solution-running-on-a-cluster-of-computers-smartphones-or-sbcs/),
  [prima.cpp](https://arxiv.org/html/2504.08791v2), [distributed-llama](https://raw.githubusercontent.com/b4rtaz/distributed-llama/main/README.md).
  Not used yet (link speed), noted for a later experiment with the laptop + P1.

## Staying connected to the N30 (2026-12-16)

- **Two routes.** The N30 tries `http://192.168.1.7:8770` (Wi-Fi) and `http://127.0.0.1:8770` (USB). The
  service keeps the USB route alive: every 15 s it checks `adb reverse --list` for the N30 and re-creates
  `tcp:8770 → tcp:8770` when the phone was re-plugged or adb restarted (`ensure_phone_link`; it sets the
  port link only and never changes the phone; `GEEG_PHONE_LINK=0` turns it off, `GEEG_N30_SERIAL` names the phone).
- **Self-restart.** `GeegLaptop.pyw --server` is now a small supervisor: it runs the service as a hidden
  child (`--serve`) and starts it again if it dies (2 s, doubling to 60 s on a crash loop). `--stop` ends both.
  The Startup shortcut already starts it hidden at sign-in.
- **Fits small phones.** Chat and `/v1` read each worker's context size from llama-server `/props` and trim
  the prompt (oldest turns, then memory lines, then persona) so a 2,048-token phone never refuses it.
- `/v1/chat/completions` returns `model` as `"<worker> <model>"`, which the N30 shows as who answered.

## Smarter job logic, step 1 (2026-12-16)

From the research brief `LAPTOP_TASK_LOGIC_BRIEF.md` (items 1 and 3; items 2 and 4–7 are next):

- **Structured plan and check.** The planner and the checker are sent a `json_schema` `response_format`
  (llama-server turns it into a grammar). `parse_plan` still accepts a plain list of strings and never raises.
- **A kind per part, and an order.** Each planned part carries its own kind (`extract`, `classify`, `summarize`,
  `research`, `draft`), so light parts go to small phones. A part with `depends_on` starts when those parts are
  settled and gets their results in its prompt.
- **Verification cascade.** 1) free hard checks (empty, refusal, loop, cut off); 2) a checker on another worker,
  at least as big as the producer when one is up. A failed part runs once more on another worker, then on the
  biggest model that is up, then fails. Every failed try counts against the producer in the learner.
- **Plan and merge on the biggest model** that is up (`"biggest": true` on the task), waiting for it if busy.
- **Head start for bigger models** in the router before there is feedback (`size_prior` knob, Memory & teaching page).

## Devices: see, steer and chat with each worker (2026-12-16)

The Workers page opens with a card per device (L1 and the phones): idle, working, on hold or off, what it is
doing, heat, speed and today's counts. Picking one shows:

- **Live log** of every task step on that device (`GET /devices/<id>/log?after=<time>`, polled every 2 s).
- **Hold / Release** (`POST /devices/<id>/hold {on}`): a held device gets no automatic work, only what cfg sends it.
- **Stop its current task** (`POST /devices/<id>/stop`) and **Give it a task** (`POST /devices/<id>/task {prompt}`).
- **Direct chat**: one kept conversation per device, sent raw to that model with no persona or memory
  (`POST /devices/<id>/chat`, then the normal chat send with `model: <id>, raw: true`).

`GET /devices` returns the cards' data. Held devices are stored with the routing knobs.

## Claude at the helm, on cfg's plan (2026-12-16)

`helm.py`. cfg has no API credit and does not want the API, so the earlier API-key route was removed (the
stored key is deleted at start). When switched on (Settings, or `POST /helm {"on": true}` with the full
token), Claude (`claude-opus-5-5` by default) is the laptop's main brain: "Best available" chat turns and the
N30's `geeg-auto` hand-offs go to it first, streamed, and it can be picked by name in chat. The app runs the
Claude command line signed in with cfg's plan (`claude -p`), hidden: no console window, no API key in the
child's environment, `--tools ""` (a brain only), an empty working folder, one reply per request. The app never
reads the plan's sign-in token. When the command is missing, errors or the plan's usage runs out, the request
goes to the local models and the helm rests 10 minutes. A named device or `geeg-<kind>`/`geeg-swarm` request
skips it. What is asked, the persona and the memories picked for that turn leave the laptop.
`/v1` answers from it carry `model: "Claude claude-opus-5-5"`.

Hardening (same day): connectors are denied too (`--disallowedTools mcp__*`, `--strict-mcp-config`), the
laptop's own Claude Code settings, skills and commands are not loaded (`--setting-sources ""`,
`--disable-slash-commands`), nothing is saved as a Claude Code session (`--no-session-persistence`), and the
system text goes in a temporary file (`--system-prompt-file`, deleted after) instead of the command line. A
`.cmd`/`.bat` shim is refused. `claude auth status` is checked every 3 hours: anything but the plan sign-in
stops the helm. Effort is set per use: low for N30 hand-offs, medium for chat, high for harder chat questions.
A "where you are" note is added to the system text (laptop chat, or handed over from the phone) so Claude does
not claim phone actions. `GET /helm` also reports `sign_in`, `loaded` (tools, connectors, plugins the last run
started with) and `used` (today's answers and tokens on the plan), shown in Settings.

## Free cloud models as workers (2026-12-16)

`relay.py`. Any hosted model with an OpenAI-compatible API and a free daily allowance can be attached in
Settings (address, model, key, requests a day). Each becomes a worker `C1`, `C2`, … through a small relay on
`127.0.0.1:18201+` that looks like llama-server, so chat, the Workers page, side-by-side tests and the learner
treat it like any other worker. Keys stay in `C:\\Geeg\\keys.json`; the relay accepts only the app's own token;
the daily cap is counted locally and a request over it is refused. A new one is **on hold** (answers only when
picked) until "Use automatically" is pressed. Presets: Groq, OpenRouter free models, Cerebras, Gemini.
Routes (full token only): `GET/POST /providers`, `POST /providers/<id>/test`, `POST /providers/<id>/delete`.
Not uncensored, and what is sent leaves the laptop.

## Triage: answer directly or split (2026-12-16)

`triage.py` (task-logic brief, item 2). `Triage.decide(text)` returns `{kind, mode: "direct"|"swarm", needs_web,
needs_confirm, est_parts, by}`. A short message that matches at most one kind rule is decided by the rules
with no model call. Otherwise one short call goes to L1 (thinking off, 80 tokens, JSON schema), cached by
the normalised text in `swarm.db` (table `triage`); when L1 is down the rules decide. The default is `direct`.
`swarm` needs at least two independent parts, a research or big-thinking kind, and a kind not listed in the
`swarm_off` knob. "Ask first" follows the N30's tier C words (call, text, mail, delete, pay, install) and the
rules win over the model there. Used by `POST /handoff {"swarm": "auto"}` (the Tasks page's new default "Auto:
Geeg decides"); `GET /triage?text=…` shows the verdict without running anything. Chat and `/v1` are unchanged:
they already answer directly.

## Laptop model control (2026-12-16)

`l1ctl.py`, folded in from the parallel `claude/laptop-mind-chat` build (its other parts were already covered
here by `mind.py` and `chat.py`). Settings shows whether L1 is running and which model, with Start (runs
`C:\Geeg\l1.pyw`, hidden) and Stop (ends the process listening on 8091 only if it is `llama-server`).
`GET /laptop/model`, `POST /laptop/model/start|stop` (full token). It never changes which model L1 runs.

## Learner upgrades (2026-12-16)

Task-logic brief, item 4, in `learner.py`:
- **Decay.** Good and bad counts shrink by 2% a day (`decay_per_day` knob), applied lazily when a result is
  recorded, so a retuned phone or a swapped model gets a fresh chance.
- **Length buckets.** Quality is also kept per prompt length (short ≤500 tokens, medium ≤2,000, long) in
  `learn_quality_len`; a bucket is used for scoring once it has 5 results, otherwise the overall count.
- **Pool cap.** A job's parts go only to the best 4 workers for that kind (`pool_cap` knob); plans, checks and
  merges are not limited by it.
- **Swarm against the laptop model alone.** About 1 planned job in 10 (`baseline_rate`) is also run whole on L1
  (`jobs.base_task`). When both are done, the strongest model is shown the two answers in random order and says
  which is better (`jobs.judge_task`, `base_verdict`). Counts are in `learn_baseline` and on the Learning page.
  After 20 comparisons (`baseline_min`), a kind where L1 wins more often is no longer sent to the swarm by triage.
Not built from item 4: trust-weighted votes (there is one checker per part, so there is no vote to weight yet).

## Chat polish (2026-12-16)

Task-logic brief, item 7 (part):
- Picker: Auto, Claude, Fast (laptop model), Swarm, then single phones, free cloud models and paid ones.
- While answering: one "Working…" line with the steps and seconds (click to open), "Thought for N s" folded
  once the answer starts. Both are kept with the answer (`meta.steps`, `meta.think_s`).
- A swarm job runs inside the chat turn (`model: "swarm"`, or Auto when Claude is off and triage says swarm):
  SSE event `job` carries the parts with live state, shown as a card with Cancel; kept as `meta.job`.
- Regenerate on the last answer (`regenerate: true`, uses whoever is picked), Edit on any of your messages
  (`edit_of: <message id>` drops that message and what followed), Copy on code blocks.
- Sidebar search (`GET /chat/conversations?q=`, titles and message text), double-click the title to rename.
- Keys: Enter sends, Shift+Enter new line, Esc stops or cancels an edit, Ctrl+K searches chats.
Not built yet: the right-side panel for long code and documents, moving system pages under Settings, a light theme.

## The hub: one route and one log for every request (2026-12-16)

cfg's definition of the finished laptop app (2026-12-16): the main hub for all tasks and requests; it delegates
and distributes properly, writes the prompts, and produces complete answers and products with whichever model
is chosen. Measurable items are in the finish plan, step 3.

**Routing, `hub.py`.** `Hub.route(text, picked)` returns `{route, tool, product, kind, needs, target, why}`:
- `direct`: the chosen brain answers (Claude at the helm, else the laptop model, or a model picked by name).
- `tool`: one tool first. `calculator` and `clock` need no model: the exact result is handed to the brain to word
  the answer. `web` turns the search on. `memory` and `files` use the recall the chat already does. `image` is
  recognised but not installed yet.
- `worker`: one phone alone, for small jobs on a text the request carries (extract, classify, translate,
  summarise a pasted text), or when the request names a phone. Needs a phone that is up, cool and not on hold.
- `swarm`: research and comparisons with several parts, when at least two phones are usable.
`product` is answer, document, code, spreadsheet or image. A pick by name always wins; only the calculator and
clock still run first. With Claude at the helm, Auto keeps a splittable job with Claude (measured faster and
more accurate than the swarm); the swarm is used when picked or when Claude is off.

**One log.** Table `hub_log` in `swarm.db`: when, source (`n30`, `desktop`, `worker`), text, route, tool, product,
who answered, seconds, ok, and a reference (`chat:<id>`, `t<id>`, `j<id>`, `v1`). Chat turns, `/v1` hand-offs and
`/handoff` all write to it; queued work is closed when it finishes. `GET /hub/log` (Desktop token) feeds the
"Hub log" table on the Tasks page; `GET /hub/route?text=` shows a route without running it.

**Prompt builder, `prompts.py`.** Job pieces (plan, parts, check, merge) carry a `spec`: role, goal, context
(most useful first), constraints, output format, how it is checked. The dispatcher calls
`prompts.build(spec, model, n_ctx)` once the worker is known. Profiles: `claude` (XML sections, long context, no
example), `qwen` (plain labels, one example, thinking only for hard kinds), `gemma` (no system turn), `cloud`
(Markdown sections), `generic`. Only the context that fits the worker's window is sent.

**Slow parts.** A job part that runs over 150 s on one worker (`part_deadline_s` knob) is cancelled there and
moved to the strongest model; seen live when one part sat 414 s on a phone.

**Benchmark.** `results/benchmark30.json`: 30 fixed tasks (10 quick, 5 tool, 5 writing, 5 code, 3 research,
2 image) with the reference route and a scoring sheet each. `test_hub.py` requires at least 27 of 30 routes
right with the laptop model down (30 of 30 today). Product scoring is the next piece.

**Plan usage.** The Claude command reports the plan's usage window with each answer (`rate_limit_event`). The
helm keeps the highest share in `GET /helm` → `plan.used`; at `handover_at` (default 0.85, `POST /helm
{"handover_at": 0.9}`) or when the plan says anything but "allowed", the current answer stands and the helm
rests 30 minutes, so the laptop model answers and builds keep their share. Settings shows the share.

**The chosen brain plans and merges.** A swarm job carries `brain`: with Claude at the helm, the plan and the
merge go to Claude (shaped by the `claude` profile, no "where you are" note), the parts and checks go to the
phones and the laptop model, so no plan usage is spent on parts. If Claude cannot answer, the same piece goes
back to the queue for the laptop model. Auto now sends a job that splits well to the swarm even with Claude
on. Over `/v1` (the N30 waits about three minutes) the job gets a 45 s part deadline and 140 s in all; past
that it is cancelled and the brain answers alone. `response.model` is then "Swarm with Claude".

## Complete products (documents, spreadsheets, code projects)

When the hub sees that a request wants a thing to keep (`product` = document, spreadsheet or code), the chat turn
does not just answer: `products.make` writes it, checks it, sends it back once with the exact problems, and then
moves up to the next brain. Auto uses the laptop model first and Claude second; a model picked by name does it
alone. Phones are left out because a whole product does not fit a 2,048-token window.

| Product | Saved as | Checked by |
|---|---|---|
| document | `.md`, `.docx` (Word), `.html` (prints to PDF) | length against the request, headings, not an outline or an offer, ends properly |
| spreadsheet | `.csv`, `.xlsx` | header plus two rows, every row the same width, no placeholders |
| code | its files in one folder | `python -I -m unittest` is run, hidden, 90 s limit, no tokens or keys in its environment; done only when the tests pass |

Files are kept in `<storage>/products/<time>-<name>/` and served at `GET /products/<folder>/<file>` (token needed).
The chat shows them as chips (`geeg://product/<folder>/<file>`). A product that still fails says so, lists what is
wrong, keeps the draft, and is logged as a miss in the hub log. Model-written code runs on this laptop in its own
folder; that is not a sandbox, so only requests from cfg's own devices reach it.

## Pictures (local image model)

`imagegen.py` runs a local image model through stable-diffusion.cpp's command line (`sd-cli.exe`), hidden. The hub
routes "draw…", "make a picture/logo/wallpaper…" to it. The strongest brain on hand (Claude, else the laptop
model) first writes the image prompt, then the laptop model steps aside (held and stopped, because the 6 GB card
cannot hold both), the picture is drawn, checked (a real PNG of the asked size, not one flat colour; a bad one is
drawn once more with a new seed) and the laptop model is started again, always. Pictures are saved with the other
products and shown inline in the chat.

Settings live in `image` (GET/POST `/image`, Desktop token): `exe`, `model`, `vae`, `llm`, `name`, `w`, `h`,
`steps`, `timeout_s`, `pause_l1`, `on`, and `args`, the command as a list with `{exe} {model} {vae} {llm} {prompt}
{out} {w} {h} {steps} {seed}`, so flags can follow the tool. Until the files exist the Pictures card in Settings
says what is missing and a picture request answers that the image maker isn't installed.

## Shared memory with the N30

`memsync.py` implements docs/MEMORY_SYNC.md: the phone posts its change log to `POST /mind/sync` (phone token), the
laptop applies it to `mind.db` (source `n30`), deletes what the phone forgot, and answers with its open
suggestions. Once a phone has synced, the laptop no longer writes memory itself: "remember that…" in the laptop
chat and the Memory page's Add become suggestions marked `explicit`, and a synced item cannot be edited or forgotten
on the laptop (409). `GET /mind/sync` shows the state. Worker phones and free cloud models never get memory or
project files, also when one is picked by name in the chat. The phone's cue and trait lines (`"geeg": {"cue",
"traits"}` on `/v1/chat/completions`) are added to the newest user message for Claude and the laptop model only.

## The 30-task benchmark

`py bench30.py --brain L1|helm|auto` runs `results/benchmark30.json` through the running app as real chat turns
and scores each one twice: the hub's route against the reference, and the answer against the task's checks (a code
task passes only when its project's tests passed, a picture only when a checked file exists). `--routes` scores
the routing alone without running a model. Results go to `results/benchmark30-<brain>-<time>.json` and one line per
run to `results/benchmark30-scores.jsonl`. Targets: routes 27/30, Claude 26/30, the laptop model 20/30 (pictures
left out for it). Claude runs it once per big build only, because it uses plan usage.

## The shared playbook

`app/src/main/assets/mind/playbook.md` is the one know-how file for every device (a copy sits in
`laptop/swarm/mind-seed/` as a fallback). `prompts.playbook_full()` gives Claude the whole file in a job prompt;
`prompts.playbook_for(kind=…)` gives every other model the base line plus the one `work:` section its job kind needs.

## Fixes from the first live run (Dec 16)

- A plan, a merge or an escalation waits for the strongest model even while a chat has it reserved; before, the plan
  fell to a phone and took 468 s.
- In a chat, a "one worker" job goes to a phone only when the brain is busy. A free brain answers it itself (4 s
  against 50 s on a phone). The hub log still records the route as worker, with the reason.
- A swarm job that fails or runs out of time keeps its card (what each part did) with the saved message.

## Films, music and HomeHub by voice

`media.py` (docs/COMMANDS.md section 15). `media.parse` is a fixed rule table; the hub routes a match as tool
`media`, and the chat turn, `/v1` hand-offs from the N30 and `POST /commands` ({"name", "arg"} or {"text"}; same
shape as the old geeg-hub) run it without a model: `movie.*` through `C:\Tools\movie-play\movie.py`, `spotify.play`
through `C:\Tools\spotify-play\play.py`, each as a fixed argument list with a time limit, and `hub.status` /
`hub.home` as GETs to HomeHub on 127.0.0.1:8080. Only play controls and reads exist. `GET /media/suggest` gives one
line the phone may offer ("You're 40 min into Alien"); the same line is handed to the brain when cfg talks about
what to watch. Settings has the two switches (`media.on`, `media.suggest`).

## Smallest first, checked, then escalate (`ladder.py`)

Every request that is not a plain command gets a difficulty from 0 to 3 (`ladder.difficulty`). The ladder is
phone, then the laptop model, then Claude. A request starts on the lowest level whose recorded pass rate for that
kind of work is 85% or better over at least 8 tries, and never lower than its difficulty allows.

1. The chosen level answers.
2. Cheap checks run first (empty, cut off, refusal, "as an AI", wrong number for an exact sum).
3. A second device or a model of another family judges the answer and replies in JSON (`pass`, `why`).
4. A fail is redone once on the same level by another device, then the request goes one level up.
5. Every attempt is written to the learner, so the start level moves with what really works.
6. Each climb is one line in the hub log, and the chat shows who answered and who checked.

While cfg waits in a chat or a call the laptop model goes first when it is free (cfg's pick, Dec 16); phones check
answers and take job parts and background work. The knob `live_phones` lets a phone try first again. Pass rates are
read and written per prompt length, and an answer the server cut at its length limit counts as a fail.

A phone goes first only when the laptop model is busy, hot, held or off. **Practice runs:** while the laptop model
answers, one idle phone (not hot, not low, not held) answers the same request out of sight; the laptop model
judges it when free and the phone's record for that kind grows. No practice for a request that needs cfg's memory
or files, and Claude's plan is never spent on it. Practice shows in the hub log with source `practice`; the knob
`practice` (0) turns it off. The time guess uses each kind's real average answer length once five answers are
recorded. Without Claude, the laptop model's answers are judged by a phone of another model family, or failing
that by the biggest free phone. The swarm-against-laptop comparison also keeps the seconds of both, and a kind
that is slower and wins fewer than half the comparisons stops going to the swarm.

Time budget: 60 s in chat, 20 s in a call. The top level is never skipped for lack of time. Phones and free cloud
models get no memory, project files or cue lines, so a request that needs them starts on the laptop model.

Hand-offs on `/v1` (`geeg-auto`) follow the same ladder. The phone may send `"geeg": {"kind", "difficulty", "call",
"cue", "traits"}`; the answer carries `"geeg": {"by", "checked_by", "pending": false}`. Hand-offs answered by Claude
or the laptop model also get up to four strong matches from the laptop's memory (`with_memory`).

A code product that is redone keeps the earlier try's files when the redo leaves one out, so the tests are not lost.

## Nightly reflection (`reflect.py`)

Once a night after 03:00, when nothing is running and the graphics card is cool, the laptop model reads the last
day's hub log and what cfg typed, and proposes at most three lessons and two trait changes (one step of 0.1 each,
from a fixed list of ten traits). Nothing is changed on the laptop: each one goes to the N30 as a suggestion over
the memory sync (`kind` "memory" with category LESSON, or `kind` "trait" with text like `brevity +0.1`), and the
N30 accepts or drops it within its own limits. Only the local model is used. A quiet day (fewer than five events)
is skipped. `GET /mind/reflect` shows the last run; `POST /mind/reflect` runs it now. `GEEG_REFLECT=0` turns it off.

`POST /check` (`{question, answer, exact?, by?}`) runs the same check on its own and answers `{pass, why, by}`;
`pass` null means no verdict and is never a pass. `checkbench.py` sends 30 seeded right and wrong answers through
it and reports the catch rate and the false-fail rate against the bar (80% caught, at most 10% false fails).

## One heavy job at a time (`heavy.py`)

This laptop cuts its power when heavy work overlaps, so everything heavy takes turns through one file,
`C:\Geeg\heavy.lock` (`{"who", "what", "at"}`; older than 45 minutes counts as left by a crash). The app takes it
while a swarm job runs, for the nightly reflection and for a picture; `bench30.py` and `checkbench.py` take it as
"bench". While another session holds it, job parts and test runs wait, practice runs are skipped and a picture is
not started. A session that wants the next turn writes `C:\Geeg\heavy.wait` (`{"who", "what", "at"}`, ignored after 15 minutes);
the app and the benchmarks then leave a free lock for it. Nothing heavy starts with less than 2 GB of memory free. cfg's live answers never wait for the lock.
A picture is also not started while the laptop model is writing an answer. While the lock is held, the app writes
a line every 10 s to `C:\Geeg\heavy_log.csv` (time, who, what, GPU °C, watts, load, VRAM, free RAM), flushed to
disk, so the last lines before a sudden power-off show what was running. Pictures are switched off for now
(cfg, Dec 16); the models stay on disk.

## Search by meaning (`recall.py`)

One index in `mind.db` over the synced memory, the N30's chats and cfg's old Claude and ChatGPT exports
(`conversations.json` files under `D:\Geeg\imports`). Text is cut into chunks of about 900 characters; each has
a keyword index and a 256-number vector from a small embedding model that runs as its own llama-server on the
CPU only (`GEEG_EMBED_URL`, default `http://127.0.0.1:8092`, started with `--embedding` and no GPU layers).
Without that server, search still works by words. Indexing runs every five minutes while the laptop is quiet and
takes the heavy lock. None of this text goes to a worker phone or a cloud model.

- `POST /mind/chats` (phone token): `{"v": 1, "lines": [{id, c, role, text, via, at}], "more"}` answers
  `{"have": highest id held}`. The laptop only reads the lines.
- `POST /mind/search` (phone token): `{"q", "k"}` answers `{"hits": [{text, source: memory|chat|old_chat, at (ms),
  score 0-1, title}], "good": 0.35}`. A score under `good` is a guess.
- `GET /mind/recall` shows what is indexed; `POST /mind/recall` indexes now (Desktop only).
- In the laptop chat, a question about the past ("what did I decide about…") also searches the chats.

## Training set from old chats (`tunedata.py`)

`python tunedata.py` reads the exports in `D:\Geeg\imports` and writes `train.jsonl`, `val.jsonl` and `report.json`
under `D:\Geeg\tuning\<date>`: one question-and-answer example per line, secrets blanked (keys, passwords, long
numbers, emails, phone numbers), refusals, duplicates and one-sided exchanges left out, split by conversation.
It prints numbers only. It trains nothing and uploads nothing; training a model on it needs cfg's yes.

## Job parts with context by fingerprint (`ctxsend.py`)

With the knob `ctx_jobs` on, a job part for a phone goes to the swarm coordinator's `POST /jobs`
(`GEEG_CTX_JOBS_URL`, default `http://127.0.0.1:8771`) instead of straight to the phone's llama-server. The
playbook section and the job's task travel as blocks named by the sha256 of their text: with the text the first
time a phone sees them, by fingerprint alone after that. The order is fixed (playbook, task, work items by
fingerprint, the part's own text last) so the phone's prompt cache holds. An earlier part's result changes with
every part, so it stays in the part's own text. Only work text goes this way; nothing from cfg's memory or chats.
The coordinator's byte counts are kept with each part's result. Off by default until it is timed live.

## Crash trace (crashlog.py)

The laptop cut out five times on Dec 16 (sudden power loss, nothing in the Windows log before it). The app now keeps
a trace that survives a cut, all in `C:\Geeg`, each line flushed to the disk:

- `crash_trace.csv`: every 5 s. Graphics card heat, watts, load, memory and what is on it; processor load and heat;
  free memory; mains or battery; phones on adb; USB devices; the heavy lock; answers the laptop model is writing; busy
  workers; the last request (80 characters).
- `crash_events.log`: the moment a request arrives, the laptop model starts or finishes an answer, the heavy lock
  changes hands, the service starts or stops. Other sessions append their own START/END lines in the same format.
- `crash_report.txt`: written after each start, one entry per stop that was not a clean one, with the last two
  minutes before it and the Windows System log around it.

## Load limits

- A hand-off from the phone (`/v1`) runs one at a time and holds `heavy.lock` as "laptop app hand-off" while a model
  on the laptop works. It waits 45 s (8 s in a call) for a lock somebody else holds; after that Claude answers when
  it is on, else the reply is 503 "geeg: the laptop is busy with ..." and the phone answers by itself.
- Every request to the laptop model goes through one gate (chat, checks, hand-offs, job parts, the routing question,
  chat summaries, the reflection): one answer at a time, with a rest between answers (knob `l1_rest_s`, 10 s).

## Nothing personal to worker phones (screen.py, test_private.py)

- Phones and hosted models get the request and only those earlier turns that were answered without memory, files, a
  project or past chats.
- An answer written with anything of cfg's in the prompt is checked by Claude or by the code checks, never by a phone.
- `screen.py` is the last look for every sender (chat, check, practice run, job part): an email address, a phone
  number, a street address or a name from the memory's PERSON items keeps the text on the laptop. The name list
  (`C:\Geeg\deny_names.txt`) is rebuilt at each memory sync and never leaves the laptop.
- `POST /mind/chats` takes `"history"`, a number the phone changes when its chat history is cleared; a new number
  drops the laptop's copy of the phone's chats.
- `tunedata.py` leaves out exchanges that carry a forgotten memory and blanks listed names. A model tuned on the set
  is personal: N30 and laptop only, never a worker phone, never uploaded.
- `test_private.py` holds the two check groups that gate v1: "nothing personal to workers" and "forget".

## Lessons with states and counts (lessons.py, plan 7.9 smallest form)

- cfg's own lessons (said or typed) are always followed and never go to a worker phone.
- A learned lesson (nightly reflection, or a correction seen twice) starts on trial. Per model family it is proven
  after it helped at least twice and more often than it hurt, and retired after 5 uses with no help. A checked answer
  of the laptop model and cfg's thumbs up or down are the counts.
- The always-on block holds the lines about cfg first, then lessons inside a cap of about 150 tokens: cfg's own,
  proven ones, at most two on trial. Retired lessons never enter a prompt.
- A correction typed with a thumbs down is evidence first and becomes a lesson when the same thing is seen twice.
  "No, thanks" saves nothing.
- A job part that went out by fingerprint reports its check to the swarm coordinator (`POST /jobs/<id>/outcome`), so
  the work-memory notes that part carried get a win or a miss.

## Reranker for memory search (cfg's yes, Dec 16 08:20Z)

`/mind/search` and the laptop's own memory look-ups pass their best 6 matches through a small reranker (a second
llama-server with `--reranking` on the processor, `127.0.0.1:8093`, `GEEG_RERANK_URL`, "off" disables). It reads the
question against each match and puts them in order, so the phone gets the two that really answer. Matches keep the
scores of the places they move to. It has 2.5 s (`GEEG_RERANK_TIMEOUT`); slow or down, the order stays as it was and
it is not asked again for a minute. The chat models are unchanged.

## Code tools (codetools.py)

Besides the calculator and the clock, the hub answers three more kinds of request in code and hands the model one
exact line to word: unit conversions ("5 miles to km", "72 F in C"), date arithmetic ("how many days until March 3",
"what day is March 3, 2027", "the date 3 weeks from now") and counting ("how many r's in strawberry", words in a
quoted text). The ladder's check then insists that the exact result is in the answer. Only plain requests are taken;
anything else goes to a model as before.

## Sandbox for the test farm (sandbox.py, plan step 8)

`python sandbox.py list` prints the test files; `python sandbox.py tests [files]` runs each file by itself in its own
process and prints one JSON line per file (`file`, `ok`, `ran`, `seconds`, `why`); `python sandbox.py serve` starts a
test copy of the service on `127.0.0.1:8779`. It works the same on the laptop and in Termux on a phone (Python
3.12, standard library only). The sandbox has its own data folder (`D:\Geeg\testfarm` on the laptop, a temp folder
elsewhere), its own tokens (in `sandbox.json` there), made-up data, and a stub model that gives a fixed answer; on a
phone `--model-url` may point at the phone's own llama-server. It refuses the live folders and ports, and it never
calls the live service, the laptop's models, Claude, a hosted model, adb or the swarm coordinator.

## Ready answers, hidden chat lines, use counts (Dec 16)

- **Ready answers** (`precompute.py`): "what's my plan today", "what are my open tasks" and "what did I decide recently" are put together by code from the laptop's records (PLAN and EVENT memory items that name today, open project tasks, project decisions of the last 14 days). No model runs. With nothing in the records there is no ready answer and the question goes to a model as before. The nightly run puts them together again; a change in the records does too. Laptop and N30 only.
- **Forget hides old chat lines** (cfg, Dec 16: "Hide them"): `POST /mind/chats` takes `"hide": [line ids]`, the whole list each time. Hidden lines stay stored and are left out of every exchange the search can return; a line that arrives as `[forgotten]` is left out too. A memory forgotten on the phone also hides the old exchanges (phone chats and imported chats) that carry most of its key words; only the key words are kept, not the sentence. The training-set builder leaves the same exchanges out.
- **Memory sync**: a put may carry `"origin"` (cfg, geeg, laptop, seed); a lesson is cfg's own or learned by that field when it is there. The reply's suggestions can hold one `{"sid", "kind": "uses", "counts": {"<item id>": n}}` with the uses since the phone last confirmed one (it confirms through `handled`).
- **Reranker**: reads the best 4 matches, 200 characters each, and only when the best match is not clearly ahead (0.1). Off unless it adds under half a second and makes no test question worse.
- A streamed `/v1` reply carries `"geeg": {by, checked_by, pending}` on its last piece, as the plain reply does.
- **The laptop model never works beside another program's heavy job** (after the cut of Dec 16, 12:50 AM: a phone build and the model together). The one gate every request to the model passes checks `C:\Geeg\heavy.lock` right before each answer: while a build or test run by another program holds it, the model waits up to 60 s and then answers "The laptop model is resting while ... runs ...". Claude still answers; the N30 gets its 503 and answers itself. While the model writes, `C:\Geeg\l1.writing` exists ({"who", "at"}); a build waits for that file to go (up to a minute) before it takes the lock.
- **Today card**: `GET /mind/today` gives `{"day", "plan", "tasks", "decisions"}`, the three ready answers (null where the records hold nothing). The nightly run refreshes it.
- `/mind/search` hits that a reranker read carry `"rerank"`, its own score from 0 to 1 (`"score"` keeps the place's score, so the phone's bar is unchanged). The reranker reads 4 matches of 400 characters.
- **The laptop model's start flags** (`C:\Geeg\l1.pyw`, measured Dec 16: 38.4 tokens a second, first word about 0.5 s): `-ngl 99 -c 16384 -fa on -ctk q8_0 -ctv q8_0 --jinja --reasoning-format deepseek --metrics --parallel 1`, port 8091. A 0.8B draft model on the processor gave no gain and was removed.

## DeepSeek as an option (Dec 16)

cfg: "I just want it built but it doesn't need to be the main thing right now." DeepSeek is a paid model (its API bills per token on cfg's own DeepSeek account; there is no free tier in use here). It is one of the paid models (`"cloud": "deepseek"` on `/handoff`, model `cloud-deepseek` on `/v1`): it answers only when picked, nothing routes to it by itself, and routing is unchanged. Model `deepseek-flash` (override with `GEEG_DEEPSEEK_MODEL`), thinking off unless `GEEG_DEEPSEEK_THINK=1`, endpoint `https://api.deepseek.com/chat/completions`. The key is pasted in Settings under Paid models (`POST /cloud {"provider", "key", "test"}`, full token only); it is kept in `C:\Geeg\paid_keys.json`, never shown again and never in the repository. A request that carries cfg's personal text (an address, a phone number, a name from the name list) is refused before it leaves, the same rule as for worker phones, until cfg says DeepSeek may see those.

## Eval loop, the code half (finish plan step 8b, Dec 16)

cfg, 1:37 AM: Claude is the brain of testing, not the laptop's local model. The swarm thread's `evalbrain.py` runs the loop. `laptop/swarm/evalloop.py` is the part code can decide, and asks no model. Made-up data only (`evalcases.jsonl`, seed memory in `evalseed.json`).

- **Run:** `python evalloop.py run --cases evalcases.jsonl --results results.jsonl [--variants brain_cases.jsonl] [--root folder]`. It keeps `evalloop.db`, `regression.jsonl`, `training.jsonl`, `heldout.json` and `reports/<run>.md` in that folder (`D:\Geeg\testfarm` by default).
- **A result line:** `{"case", "phone", "answer", "seconds", "route", "tool", "tool_call", "error", "run", "verdict"}`. Only `case` and `answer` (or `error`) are needed.
- **Fixed checks:** `check(case, rec)` returns `{"verdict": "pass" | "fail" | "open", "cause", "why"}` (a stable shape). Words that must or must not be there, a pattern, the tool and a readable tool call, the route, a word limit, a time limit. A case with a `rubric` whose fixed checks pass is `open`: only Claude's verdict on the result line (`"verdict": {"pass", "why", "cause", "corrected"}`) decides it, and a verdict never overrides a code check.
- **Causes:** memory miss, wrong route, slow, tone, tool error, flaky phone, wrong answer. A case that fails on one phone and passes on another is a flaky rerun and dropped; the same failure seen twice is one failure.
- **Regression set:** a failed case is kept as it is. Harder variants are written by Claude and handed in with `--variants`; one that matches a held-out question or looks personal is refused.
- **Training data:** answers that passed a code check or Claude's verdict (`eval-pass`), and failures with Claude's correction or the case's own `ideal` answer (`eval-corrected`), tagged with the skill. An undecided answer teaches nothing. Held-out cases are frozen by the fingerprint of their question the first time they are seen; `python evalloop.py check-heldout` exits 1 if a training example matches one. No model weights change: a tuning run or a model swap needs cfg's yes.
- **Only the tests a change touches:** `python evalloop.py touched chat.py recall.py` lists the test files that import those modules, directly or through another module. A change to a file that is not Python runs them all.
- **Sandbox test lines** (`sandbox.py tests`): each file's line carries `"tests"` and `"skipped"` as whole numbers beside unittest's own `"ran"` line; a file that ran nothing is not green; the last line is `{"done": true, "files", "failed"}`, so a cut-off run can be told from a finished one.
- **What never goes to a phone in an archive:** `.gitattributes` marks `laptop/swarm/mind-seed/**` (cfg's starter memory), `laptop/swarm/results/**` and `laptop/swarm/workers.json` as `export-ignore`, so `git archive` leaves them out. The one test that reads the starter memory skips where the folder is absent. A plain `tar` needs its own exclude.
- **Hand-off notes hold facts, not instructions:** memory items that say how to work (LESSON, SCRIPT, "After Task: ...") are left out of the notes added to a hand-off, because the laptop model acted them out.


One results store (plan gap L2). The eval loop keeps its cases, results and Claude's verdicts in the repo folder
`evalloop/` (`bank/<area>.jsonl`, `runs/<run>/results.jsonl`, `verdicts.jsonl`; written by `evalbrain.py`).
`python evalloop.py run --store <repo>/evalloop --run <run id>` reads that folder as it is and writes nothing into
it. The fixed verdict is the result line's own `fixed`, an open answer takes Claude's verdict from the cache by the
same key, a `must` case fails if one trial fails and any other case goes by majority. The bank's `regression` set is
the regression set, so no second one is kept. What the code half works out (failure groups, training examples, the
held-out proof, the short report) stays in `D:\Geeg\testfarm` on the laptop and never goes into git.

## The careful limits on the laptop model, in code (Dec 16)

cfg, 1:31 AM, after the graphics card cut out 35 to 60 s into full power: no power cap, no heat guard, "just act carefully". The limits live in the one gate every request to the laptop model passes (`chat.Gate`, `chat.careful`):

- **Every request:** one answer at a time; the heavy lock is checked right before it (another program's job: wait up to 60 s, then "resting"); a rest after the last answer (knob `l1_rest_s`, 10 s).
- **Everything that is not cfg's own live answer** (job parts, test runs, practice, the teacher, a bake-off, the nightly reflection, chat summaries): at most 400 tokens, thinking off, the model server's own time cut at 25 s (`t_max_predict_ms`), and a 60 s rest after the last answer.
- **Live** means a request cfg made from the phone or the Desktop: `/v1/chat/completions` hand-offs, the Desktop chat, and `/handoff` without a named source. A `/handoff` that names a source such as `teacher`, `evalloop`, `bench` or `farm`, or that names the laptop model, is background work.
- Nothing talks to port 8091 directly. Other programs use the route below.

## Asking the laptop model by name (teacher, bake-off)

`POST /handoff` with the full token: `{"text": "..." or "messages": [...], "worker": "L1", "max_tokens": 300, "kind": "QUICK_ANSWER", "source": "evalloop"}`. Reply `201 {"id": "t<n>", "state", "final": false}`. Then `GET /handoff/t<n>?since=<state>&wait=25` until `"final"` is true; read `"text"` or `"error"`. The request is queued for the laptop model and gets the careful limits above. Made-up or non-personal text only.

## Tests that run on a worker phone

A Python shard is the `laptop/` tree from `git archive` (never a plain copy): cfg's starter memory, the benchmark results and the worker list are left out by `.gitattributes`; the 30 made-up benchmark tasks go along. All test files pass from such an archive; the tests that need a left-out file skip, and the starter-memory test uses a made-up seed it writes itself.

## Each worker as a thread (cfg, Dec 16)

On the Workers page a device opens as a thread, like a chat thread: every task it was given (who sent it, the
question, its thought process folded, its answer, time and speed), the task it is on right now with its thinking
and its text appearing as they are written, the test farm's and the eval loop's cases and answers on that phone,
and one box underneath. While the device is writing, the box steers that task: the answer stops, the device gets
what it wrote so far plus the note, and carries on. The task keeps its number, so a job part or a hand-off from
the phone never notices. With nothing running the box sends a new task to that device only. The panel has three tabs: Thread, Event log (state changes as plain lines) and Direct chat
(a plain chat with that model, outside its tasks). The page is served with `Cache-Control: no-store`.

How it works (`threads.py`): the dispatcher's model call is streamed (`chat.stream_llama`) into a live entry per
task, kept in memory; the finished thinking is kept with the task's result as before. At most 4 steers per task.

| Call | What it does |
|---|---|
| `GET /devices/<id>/thread` | the thread: `tasks` (oldest first), `live`, `testing` |
| `GET /devices/<id>/live?task=&text=&thinking=&feed=` | only what is new since those positions |
| `POST /devices/<id>/steer {"text", "task"}` | a note for that task only; 409 with `outcome` ended, other, full, idle or agent when it can't take it (the page keeps the text). Without `task`: a new task; with `"follow": n` a follow-up that carries task n's question and answer. Personal text to a worker phone: 403 (laptop token only) |
| `POST /devices/<id>/feed` | test runners post lines: `{"source": farm, eval, bake or together, "run", "kind": start, case, answer, thinking, log, done or error, "case", "text", "n", "of", "ok", "ms", "model"}` or `{"lines": [...]}` (laptop token only; made-up test data only) |
| `GET /devices/<id>/feed/ask?run=` | a runner asks between cases: `{}`, `{"stop": true}` or `{"skip": "<case>"}`; taken once |
| `POST /devices/<id>/tests {"stop": true}` or `{"skip": "<case>"}` | the page's Stop tests and Skip buttons |

A run shows as "testing" on the device's card from its `start` line until its `done` line, or until it has been
quiet for 5 minutes.


## The heavy lock after a power cut (Dec 16)

A lock whose holder is dead is free at once, not after 45 minutes (`heavy.py`). Two rules: a lock written before
the laptop last started belongs to a process the cut killed; and a lock that names its process (`"pid"`, and
`"started"` = that process's start time in epoch seconds) is free when that process is gone or the number now
belongs to another program. A lock without `pid` still falls under the first rule and the 45 minutes. The app's own
lock carries both fields. `python heavy.py recover` clears a dead lock, an old `heavy.wait` and a left-over
`l1.writing`, and writes what it cleared to `crash_events.log`; the app runs it at every start, and it is the step
to run at logon before anything waits on the lock. `python heavy.py holder` prints the live holder as JSON, or
nothing with exit code 1 when the lock is free, so a script never has to read the file itself.

### Steering like Claude (Dec 16, from the steering research)

A note belongs to the task cfg is looking at, never to whatever the device is on by then. When it lands, the
answer stops, every note waiting goes in as one turn ("A change from cfg while you were writing … Write the complete
answer again with this change"), and the device writes its whole answer again, so the stored result is complete.
The half answer it stopped is kept with the note. A note after the last word is refused (409 "ended") and the
page offers it as a follow-up instead; nothing is dropped silently. Up to 4 notes per task. A retry sends the
notes already taken. A small window keeps the task's own question and the note and cuts the half answer first.
Streamed calls ask the server for a comment line every second, so a note or Stop is seen within a second even
before the first word. Stop (and a hand-off cancel or a job part's deadline) closes the phone's stream, so the
phone stops writing and is really free. A worker phone never gets a personal note (403, same screen as tasks).
Job parts sent by fingerprint run in the phone's own agent and can't take a note yet (409 "agent").

## Token counts (cfg, Dec 16: report token use per batch)

Every model call the app makes writes one line to `C:\Geeg\logs\tokens-YYYY-MM-DD.jsonl` (`tokenlog.py`):
`{"at", "brain", "model", "prompt", "completion", "cached", "seconds", "source", "kind", "task", "case", "level"}`.
Counts only, never text. Sources: streamed and plain calls to L1 and the phones (llama-server's own `prompt_n`,
`predicted_n`, `cache_n`; a stream stopped before its counts is estimated at 4 characters a token and marked
`"level": "estimate"`), Claude at the helm (the CLI's usage), paid and free hosted models (their usage), and
embeddings. Calls are tagged with where they came from: `n30`, `v1`, `desktop`, a task's own `source`, `job`.
`GET /tokens?since=<epoch>&until=<epoch>&by=brain,source` sums them; `python tokenlog.py sum --since
2026-12-16T11:00 --by brain,source` does the same from the files. The batch script puts it in the report's
**Tokens** section.
