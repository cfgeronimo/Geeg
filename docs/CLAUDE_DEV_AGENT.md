# Claude built into Geeg for development: research, the always-on test loop, and the built-in agent's tasks

For cfg's order of Dec 16. Not committed. Not yet run on the real API; built against the agreed `claudeapi` interface.

## 0. The answer in five lines

1. Built: an always-on test loop (`split/devloop.py`) that runs the four arms on the model mixes and on eight test-subject models, plus eight dev tasks (`split/devtasks.py`) that write proposals only.
2. Money (cfg, Dec 16 update): no spending caps in our code. The $150 hard stop, the $5 daily pacer, the per-run allowance and the $1 per-task cap are gone. Spend is still metered per run and per task for the reports. The only stop is `claudeapi` itself: when it raises BudgetExhausted (credit or its ledger cap), the paid part pauses and records `credit_out`, and the free Groq runs go on.
3. Models: one table in `split/models.py` (eight Claude models with prices), our role picks, and `roles.json` overrides.
4. API rows are stand-ins, so they are marked simulated and never promote anything. They tell us which mix and which arm to try on real devices.
5. Use now: Batches, prompt caching, structured outputs, effort per task, the Models API and token counting. Later: web search, code execution, advisor. Not: cloud Managed Agents.

## 1. What was built, and how to run it

All commands run from `laptop/swarm`. Use `--dry` first: it runs offline with a fake Claude and fake money.

**The test loop: `split/devloop.py` (tag `split-loop`)**
- Picks a run, checks the API is usable, runs the arms, records the real cost, sleeps 120 s, repeats.
- One run, then a report: `python -m split.devloop --once [--dry]`
- Always on: `python -m split.devloop --loop [--matrix default|api|groq|subjects]`
- Report: `python -m split.devloop --report [--since 2026-12-16]`
- Other flags: `--max-runs-day N` (0 = no limit, the default), `--sleep 120`, `--cases-per-run 3`, `--with-devices` (adds the live-phone mix).
- No console window: start it with `pythonw -m split.devloop --loop`, or from a hidden scheduled task. No launcher is built yet (question W1).
- Stop: create the file `C:\Geeg\split\loop.stop`. The loop ends between cases. Finished rows are kept.
- Pause: create `C:\Geeg\split\loop.pause`; delete it to resume.
- Credit out: if `claudeapi` raises BudgetExhausted, the run stops between cases with `stopped: "credit_out"`, paid runs pause until the next day, Groq-only runs go on, and the loop reports instead of crashing. RateLimited: the run stops with `rate_limited` and paid runs back off 15 minutes.
- l1.off: while it is there, the live-device mix's L1 is the `l1_standin` role (Haiku 5.5 via the API). The loop never deletes l1.off and never calls `:8091`.
- Outputs: `C:\Geeg\split\loop\<run>\split_results.jsonl` (the same rows as the batch loop, plus `profile` and `combo`), and one line per run in `C:\Geeg\split\loop\loop_history.jsonl`.

**The built-in agent: `split/devtasks.py` (tag `dev-tasks`)**
- One task: `python -m split.devtasks <task> [--dry] [--no-batch] [--roles PATH] [--run R --results P --verdicts P --area A --n N --k K --range A..B --profile NAME --device ID] [--arg key=value]`
- A queue: `python -m split.devtasks --queue C:\Geeg\split\devtasks\queue.jsonl` (in order; a batch still running is collected next time, not paid twice; `credit_out` or `rate_limited` leaves the item pending and stops the queue).
- Stop: no stop file; each task is one short job. Don't start the queue.
- Statuses: ok, refused (privacy), pending (batch running), credit_out, rate_limited, error.
- Outputs: `C:\Geeg\split\devtasks\<task>\<date>.*`, plus a log line in `devtasks_history.jsonl` there.
- Prompts: `laptop/swarm/prompts/devtasks/<task>.txt`.

**The adapter: `ClaudeApi` in `split/adapters.py`**
- Adapter type `claude_api`, cost class `paid_dev`. Calls `claudeapi.complete(prompt, *, model, system, max_tokens, json_schema, effort, cache_system, timeout_s, tag)`; `claudeapi` is imported lazily, so the adapters load without it. The privacy guard runs before every call.
- BudgetExhausted becomes `Exhausted(reason="credit_out")` and RateLimited becomes `Exhausted(reason="rate_limited", 15 min)`, so a Chain falls through to its next member. A refusal comes back as finish `refusal`, not an error.
- Only profiles marked `"purpose": "test"` or `"dev"` may use `paid_dev` members. Real use keeps the free local models.
- Tests and `--dry` use `split/fakeclaude.py`, which mirrors `claudeapi` (same function names and signatures, `remaining()` returns a dict, same exceptions, refusals returned).

**The models: `split/models.py`**

| Model | $ in / out per 1M | Notes |
|---|---|---|
| claude-fable-5-2 | 8 / 40 | thinking always on; set depth with effort |
| claude-opus-5-5 | 4 / 20 | thinking can't be turned off; default effort medium, so we always send it |
| claude-opus-4-8 | 5 / 25 | |
| claude-sonnet-5-5 | 2 / 10 | |
| claude-sonnet-5 | 2 / 10 | |
| claude-sonnet-4-6 | 3 / 15 | no xhigh effort (steps down to high) |
| claude-haiku-5-5 | 0.10 / 0.50 | |
| claude-haiku-4-5 | 1 / 5 | takes no effort setting |

No temperature on any model. Our role picks (`role(name)` gives model and effort):

| Role | Model | Effort |
|---|---|---|
| next_batch_planner, case_writer, prompt_tuner | claude-fable-5-2 | medium |
| helm_planner (arm C) | claude-opus-5-5 | medium |
| top_judge | claude-opus-5-5 | low |
| cheap_judge | claude-sonnet-5-5 | low |
| l1_standin (laptop 9B while l1.off) | claude-haiku-5-5 | default |
| log_triage | claude-haiku-5-5 | default |

Overrides: `C:\Geeg\split\roles.json` (or `GEEG_ROLES`, or `--roles`), e.g. `{"top_judge": {"model": "claude-fable-5-2", "effort": "low"}}`. Dev tasks use the roles: grade_open (cheap_judge for levels 4-5, must and safety; Haiku 5.5 routine; top_judge audits 1 in 10), gen_cases (case_writer), tune_plan_prompt (prompt_tuner), triage_logs and device_notes (log_triage). Test subjects: all eight models.

**The model mixes: profiles in `split/adapters.json`** (existing profiles unchanged)
- `claude_haiku_all`: Haiku 5.5 stands in for the phones and the laptop, Sonnet 5.5 checks, Opus 5.5 plans arm C.
- `claude_mix`: Haiku workers, Sonnet as the laptop model, Haiku as the other checker, Opus plans arm C.
- `groq_then_claude`: free Groq first. When a Groq model's quota is gone (Exhausted), the chain hands over to Haiku 5.5 (the laptop role too). Opus plans arm C.
- `local_live_api_plan`: real phones P1-P8 and the laptop through the L1 gate. Only arm C's planner is Opus. Needs the phones up and your go for the batch.
- `subject_<short>` (eight: `subject_fable_5_2`, `subject_opus_5_5`, `subject_opus_4_8`, `subject_sonnet_5_5`, `subject_sonnet_5`, `subject_sonnet_4_6`, `subject_haiku_5_5`, `subject_haiku_4_5`): the subject model stands in for the phones and the laptop and plans arm C; X1 checks with Sonnet 5.5 (Haiku 5.5 when the subject is a Sonnet). The default matrix rotates through them.
- Groq's other-family checker is now `qwen/qwen3.8-27b` (`qwen/qwen3-32b` is no longer served).

Tests: `cd laptop/swarm && python3 -m pytest -q -p no:cacheprovider test_split_*.py` (all offline; fake Claude, temp folders).

## 2. Money

**Rules in code (cfg, Dec 16 update: no caps of ours, maximize use)**
- No hard stop, no daily cap, no per-run allowance, no per-task cap.
- A paid run or task is refused only when the API is unusable: `claudeapi` missing, its ledger unreadable, or `remaining()` says a cap it keeps is at zero.
- BudgetExhausted (credit or `claudeapi`'s own ledger cap): record `credit_out`, stop the paid part, let Groq and free arms continue. The loop tries paid runs again the next day.
- RateLimited: back off (15 minutes) and retry.
- The stop file and the pause file stay.

**Price per case, all four arms** (devloop's price table, before real-cost correction; groq_then_claude assumes half the calls fall through to Claude)

| Mix | A | B | C | D | One case, ABCD | One run (3 cases) |
|---|---|---|---|---|---|---|
| claude_haiku_all | $0.0002 | $0.0003 | $0.043 | $0.008 | $0.052 | $0.16 |
| claude_mix | $0.0002 | $0.006 | $0.050 | $0.020 | $0.077 | $0.23 |
| groq_then_claude | $0.0001 | $0.0002 | $0.037 | $0.001 | $0.038 | $0.11 |
| local_live_api_plan | $0 | $0 | $0.036 | $0 | $0.036 | $0.11 |
| subject_fable_5_2 | $0.019 | $0.026 | $0.187 | $0.140 | $0.372 | $1.12 |
| subject_opus_5_5 | $0.010 | $0.013 | $0.096 | $0.073 | $0.192 | $0.58 |
| subject_opus_4_8 | $0.012 | $0.016 | $0.119 | $0.090 | $0.237 | $0.71 |
| subject_sonnet_5_5 / subject_sonnet_5 | $0.005 | $0.006 | $0.046 | $0.034 | $0.091 | $0.27 |
| subject_sonnet_4_6 | $0.007 | $0.010 | $0.068 | $0.051 | $0.136 | $0.41 |
| subject_haiku_5_5 | $0.0002 | $0.0003 | $0.008 | $0.008 | $0.017 | $0.05 |
| subject_haiku_4_5 | $0.002 | $0.003 | $0.029 | $0.023 | $0.057 | $0.17 |
| groq-only (ABD) | $0 | $0 | (none) | $0 | $0 | $0 |

Arm C (a thinking planner) is most of the cost in the mixes; Fable 5.2 as the subject is the dearest run.

**How spend is tracked**
- The shared ledger `C:\Geeg\claude-api\spend.json` (in `claudeapi`). Every call is tagged `split-loop` or `dev-tasks`.
- After each run the loop reads its real spend and corrects that combo's estimate.
- Costs also go in `loop_history.jsonl` and `devtasks_history.jsonl`. `--report` shows spent and what the `claudeapi` ledger still allows.
- Note: `claudeapi.PRICES` lists only Opus 5.5, Sonnet 5.5 and Haiku 5.5; it charges the other five models at its "unknown" price ($10 / $50), so its ledger over-counts them until its table is extended (that file is owned elsewhere).

## 3. The test loop

**Run matrix (`--matrix default`)**
- Slices: each area's level 4-5 cases, plus "regression" (cases named in `evalloop/failures.jsonl`).
- For each slice: each API mix and each `subject_<model>` profile with arms ABCD, plus one Groq-only run with arms ABD (no paid planner).
- `--matrix api` drops Groq-only runs; `--matrix groq` keeps only them; `--matrix subjects` keeps only the subject profiles. Live phones join only with `--with-devices`.

**How the next run is chosen**
- Score = (1/(1 + runs so far) + staleness) x (1 + weakness) x (1 + disagreement).
- Staleness: hours since last run / 24, at most 1. Never run counts as 1.
- Weakness: 1 minus the slice's pass rate (0.5 if unknown).
- Disagreement: the biggest pass-rate gap between mixes there.
- So: new and long-unrun runs first, weighted to weak areas and where mixes disagree. Paid runs are skipped only while the API is unusable (credit_out, rate limit back-off, unreadable ledger).

**What gets compared**
- Model mixes: Haiku-everywhere vs Haiku+Sonnet vs Groq-first vs live phones with an Opus planner.
- The report lists the best mix per area and cost per case, and asks you when a cheaper mix ties a pricier one.

**How results feed promotion**
- All API and Groq rows are stand-ins, marked simulated. Simulated rows never count toward promotion. That is your rule.
- Promotion rules are unchanged (3 batches, 10 points over A and 5 over B). Only `local_live_api_plan` rows can count, inside an approved batch.
- The loop tells you which arm and planner deserve a real-device batch.

**Batch Flow:** the loop's report feeds step 4 (picks); dev tasks feed steps 19-20 and 25 (section 4). The loop pauses while a batch or bake holds heavy.lock.

## 4. The built-in agent's tasks

All tasks: privacy-screened before sending, metered (no cap of ours), written to the devtasks folder only. Never applied. Models below are the defaults; the roles in section 1 decide them now.

| Task | What it does | Model + effort | Cost per run | Output | Batch Flow step | Guard rails |
|---|---|---|---|---|---|---|
| `grade_open` | Judges rows graded "open" | Haiku low; Sonnet low for levels 4-5, must, safety; 1 in 10 audited by Opus | $0.05-0.40 per 100 rows, batched | `.verdicts.jsonl`, `.md` | 19 Grade | Judge doesn't see arm or model; verdicts are proposals |
| `judge_agreement` | Agreement between judges (or your key) per area, rubric, level; flags rubric lines to revise | Sonnet low | $0.02-0.10 | `.md` | 19, 27 | Proposes rubric edits only |
| `diagnose_failures` | Groups failed rows by area, arm, tag; causes with evidence; proposed regression cases | Sonnet medium | $0.20-0.60 | `.md`, `.cases.jsonl` | 20 Diagnose, 25 | Held-out cases only counted; never applied |
| `gen_cases` | New made-up level 4-5 cases for an area, deduped against the bank, 20% held out | Fable 5.2 medium (case_writer) | $0.40-2.00 for 10 cases | `.cases.jsonl`, `.md` | 2 Update the tests | Bank changes need your yes |
| `tune_plan_prompt` | K variants of the split plan prompt, scored on a train slice, picked on held-out | Fable 5.2 medium (prompt_tuner) | $0.50-2.00 (scoring is metered too) | `.md`, `<date>/<variant>.txt` | 27 Improve the process | Template never edited; on credit_out or a rate limit the scores are partial and nothing is proposed |
| `triage_logs` | Findings per worker phone from log tails, crash and heat logs | Haiku low | $0.02-0.10 | `.md` | 14, 18, 21 | Worker phones only, never the N30; read-only |
| `review_diff` | Read-only review of `git diff A..B -- laptop/swarm` against Geeg's rules and for bugs | Sonnet medium | $0.30-1.00 | `.md` | 5, 6, 9 | Diff screened first; comments only, never commits |
| `device_notes` | Drafts for `docs/devices/<ID>.md` from loop history and logs | Haiku low | $0.02-0.10 | `<date>/<ID>.md`, index `.md` | 21 Device files | Drafts only; docs folder is locked |

**Researched, not built yet**
- `noise` (pass^k and error bars, so small gaps aren't read as wins; under $0.05).
- `reportfill` (fills the batch report's "(fill in)" lines; about $0.10).
- `routefit` (which arm for which area and level; about $0.10).

## 5. Research findings

**Claude API features**

| Feature | When | Geeg use | Cost |
|---|---|---|---|
| Message Batches | Now | Grading packets, arm C plans as one pre-pass, a second judge | Half price; results within 24 h |
| Prompt caching | Now | Freeze JUDGE.md + rubrics.json (~1,400 tokens) and the planner prompt; dev tasks put the design doc and split code first | Reads ~0.05-0.1x; the split code (~60k tokens) on Sonnet: $0.12 uncached vs about $0.006 cached |
| Structured outputs | Now | Verdict, plan and proposal schemas; no more fixing bad JSON | No extra cost |
| Effort per task | Now | Grading low; Opus plans low vs medium swept; review medium | Thinking is billed as output; low to medium can double it |
| Models API | Now | Check model ids at loop start, so a renamed model fails fast | Free |
| Token counting | Now | Exact estimate before a run or task; refuse if over budget | Free, own rate limit |
| Usage and Cost API | Later | Nightly check of the ledger against Anthropic's bill | Needs an Admin API key (your yes) |
| Files API | Later | Big run logs with code execution; made-up data only, 1-day expiry | Storage on Anthropic's side |
| Web search / fetch | Later | Ground truth for research cases before grading | $10 per 1,000 searches; about $0.40 per 20-case batch |
| Code execution | Later | Run coding-case tests in Anthropic's sandbox, not the laptop | 1,550 free hours a month; moving checks is a rule change |
| Advisor tool | Later | Arm E: Haiku plans, consults Opus at hard points | Beta |
| Managed Agents (cloud) | No | Doesn't fit laptop-first and privacy rules | (n/a) |

Notes:
- Server tools need a `tools=` argument that `claudeapi` lacks; `models()` and `count_tokens()` helpers are missing too.
- Keep cached prefixes byte-stable (fixed file order, sorted JSON keys).
- No forced `tool_choice` with structured outputs on Opus or Sonnet 5.5 (400 error).

**Comparable practice, and the lessons taken**
- Hamel Husain's flywheel: read failures, group them, make each group a check. Code names the fail tags, not the model.
- Inspect AI, promptfoo: fixed datasets, rubric grading, a held-out set the tools never see.
- LLM-judge studies: judges have position and batch bias; check against a small human-scored gold set.
- tau-bench pass^k: solid only if it passes every one of k tries.
- RouteLLM, FrugalGPT: cheap model first, escalate where it fails (arms A to D).
- GEPA, OPRO: a strong model reads failures and proposes prompt edits, scored on held-out cases.

**Sources**
- Claude API skill docs: shared/cost-optimization.md, shared/prompt-caching.md, shared/evals/*.md, python/claude-api/batches.md and README.md (bundled with Claude Code 2.1.348).
- Repo: docs/SWARM_SPLIT_DESIGN.md, evalloop/JUDGE.md, GRADING.md, DESIGN.md, evalgrade.py, splitarms.py.
- The named practice above.

## 6. Guard rails

- **Privacy:** every outbound text goes through `privacy.screen` and split's slot scrub. If something personal would leave, nothing is sent. Test data is made up. Logs come from worker phones only, never the N30.
- **Propose-only:** dev tasks can't write to the bank, prompt templates, docs, code (`.py`, `.kt` and so on), rubrics, judge files or `adapters.json`. The code refuses those paths.
- **Your yes:** model swaps on devices, downloads, merges to main, sends, deletes, changes to locked test targets, rubric or rule changes, an Admin API key, moving code checks to Anthropic.
- **Free local models stay the default.**
- **No 9B:** nothing calls `:8091`. The laptop model is reached only through the L1 gate (live-phone mix only).
- **No console windows:** subprocesses run hidden; start the loop with `pythonw`.
- **Money:** section 2 (no caps of ours; stop file, pause file, credit_out pause).

## 7. Questions and decisions for cfg

**Models**
- M1. Arm C planner effort: (a) Opus low, sweep medium on 1 area (pick); (b) Opus medium everywhere; (c) Sonnet medium.
- M2. Add an arm E (Haiku plans, Opus advisor): (a) later, once `tools=` exists (pick); (b) now as a test; (c) no.

**Tests**
- T1. Gold set for the judge: (a) you score 20-30 answers once (pick); (b) use Opus as the reference; (c) skip.
- T2. Proposed new cases: (a) quarantine for one batch, then you approve (pick); (b) you approve each one now.
- T3. Live-phone mix in the loop: (a) only inside approved batches (pick); (b) quiet hours each night.

**Builds**
- B1. Ask the provider thread for `models()`, `count_tokens()` and `tools=`: (a) yes, all three (pick); (b) only the first two.
- B2. Dev-tasks spend: decided by cfg on Dec 16: no caps in our code; metered only.
- B3. Build `noise`, `reportfill`, `routefit` next: (a) yes, in that order (pick); (b) `noise` only; (c) later.

**Safety**
- S1. Usage and Cost API (needs an Admin key): (a) not yet, the ledger is enough (pick); (b) yes, nightly check.
- S2. Web search for research cases: (a) later, made-up case text only (pick); (b) no.

**Workflow and architecture**
- W1. Keeping the loop on: (a) a hidden scheduled task with `pythonw`, starts at login (pick); (b) you start it by hand; (c) only during set hours.
- W2. Who runs dev tasks: (a) a nightly queue after the loop's day ends (pick); (b) only when the manager asks; (c) after each batch.
- W3. Daily cap: decided by cfg on Dec 16: none; the loop runs until `claudeapi` says the credit is out.
- W4. `claudeapi.PRICES` lacks five of the eight models (charged at $10 / $50): (a) ask the provider thread to add them from `split/models.py` (pick); (b) leave it.

## Always-on loop

`split/autoloop.py` closes the loop: press play once and it plans, runs, grades and reports batch after batch, picks up after a crash or a power cut, reports to Discord, and never waits for you. It answers question W1 with (a).

**Install and use**
- Install: from `laptop/swarm`, run `powershell -ExecutionPolicy Bypass -File install_splitloop.ps1`. This adds two hidden scheduled tasks. "Geeg Split Loop" starts `pythonw run_splitloop.pyw` at logon. "Geeg Split Loop Watchdog" runs every 5 minutes. To remove them: `-Uninstall`.
- The loop starts as **stopped**. Press play in the app (`Control(root).play()`), on Discord, or with `py -3 -m split.autoloop play`.
- Other commands: `stop` writes `loop.stop`, and a running batch stops at the next safe point. `pause`, `status`, and `run [--once] [--dry]`.
- Folder: `C:\Geeg\split`, or the `GEEG_SPLIT_ROOT` env var.
  - `control.json`: the state (`playing`, `stopped` or `paused`), plus since, by, reason, heartbeat, pid, batch, last_report and spent_usd.
  - `checkpoint.json`: the batch in flight.
  - `history.jsonl`: one line per batch.
  - `reports/`, `cases/proposed/`, `proposals/`, `cfg_yes.jsonl`, `inbox/`.
  - `logs/autoloop.log`, with lines in the form `HH:MM:SS LEVEL source event k=v`.
- Only one copy runs at a time. A second copy finds port 8775 (127.0.0.1) taken and exits 0. `loop.lock` holds the pid.

**One cycle**
1. **Plan.** The `next_batch_planner` role (Fable 5.2) reads the last batch, the history and `evalloop/failures.jsonl`. It returns JSON: focus areas, case ids to rerun, new case ideas, subject models, prompt changes, and needs-yes items.
   - The reply is checked against the schema and the bank's rules: known areas, case ids and subjects only, at most 3 new cases and 3 reruns, and the privacy screen.
   - The `case_writer` role writes the new cases into `cases/proposed/<batch>.jsonl`. Each must be level 4-5, at least width 2, made up, and not a duplicate. They run as **trial** cases only. The bank is never changed.
   - Prompt changes go to `proposals/<batch>-prompts.md`. They are proposals only.
   - With no paid API, the plan comes from code: the weakest areas, last batch's failures, and the next subject in the rotation.
2. **Run.** Every case runs in arms A-D through `splitarms.run_arms`, on one `subject_<model>` profile per batch, rotating through all eight models.
   - In a subject profile the worker phones (V1-V3) and the X1 checker are chains: free Groq first until it runs out, then Claude (the subject for V1-V3, another family for X1). The laptop model (L1) and the helm are the subject. Every member runs the privacy screen before it sends, so Groq never gets personal text.
   - A checkpoint is written after every case.
   - Live phones (`local_live_api_plan`) run only when all of these hold:
     - `settings.json` has `"with_devices": true`.
     - heavy.lock holds no laptop GPU work.
     - The coordinator (:8771) answers.
     - It is every other batch.
   - The waves power gate (at most 3 phones, 20 s apart) still decides inside each split job.
   - Otherwise the batch uses API stand-ins, and every row is marked simulated, so it never promotes anything.
3. **Grade.** The same routing as `evalgrade.py`:
   - Code checks go first.
   - Open answers go to `cheap_judge` (Sonnet).
   - Must, safety, top rubrics and levels 4-5 go straight to `top_judge` (Opus).
   - A cheap score of 2 or null goes to the top judge again, and so does a fixed 1-in-10 audit sample.
   - The judge never sees the arm or the model.
4. **Report.** `reports/report-<batch>.md` uses your layout: Verdict line; What we tested; Results; What got better; Problems; Decisions; Tokens and $; Questions and decisions for you.
   - A copy goes to the Discord outbox as `report-<batch>.md`. The outbox is `C:\Geeg\discord\outbox`, or the `GEEG_DISCORD_OUTBOX` env var.
   - Short progress lines go to the outbox as `dev-<stamp>.md`.
   - Everything is scrubbed first. Reports carry ids, areas, counts and money, never answers or case text. Emails, phone numbers, addresses and deny-list names become slots.
5. **Your yes.** Anything that needs your yes is added to `cfg_yes.jsonl` with an id and posted once as `report-yes-<id>.md`: a model swap on a device, a locked target change, a merge to main, downloads, adding trial cases to the bank, prompt changes. The loop never waits for the answer.
6. **Inbox.** The Discord bridge writes files to `inbox/*.json` in the form `{"cmd": "play"|"stop"|"pause"|"status"|"steer"|"run"|"yes"|"no", "id"?, "by"}`. Each file is applied, then deleted. "yes" and "no" only record your answer; nothing is applied by the loop.
   - `{"cmd": "run", "set": "commands"}` makes the next batch run the command goals (`evalloop/bank/commands.jsonl`, every case, arms A and B, API stand-ins only, never the phones) and presses play if the loop was stopped. It works only with `"commands_run": true` in `settings.json` (off by default); `"commands_arms"` changes the arms. With the switch on, a steer whose text is just "run commands" (or focus `["commands"]` alone) does the same. See docs/COMMANDS.md section 16.

**Crash resume**
- On start, an unfinished `checkpoint.json` carries on from its case index, and finished cases are skipped.
- An arm whose split job left a `job.jsonl` is finished with `splitrun.resume`.
- A case that was started twice without finishing (it crashed the process) is skipped as an error row.
- A thread keeps the heartbeat fresh while a long case runs, but only while the loop makes progress (30 min stall limit).
- If the state is playing and the heartbeat is older than 3 minutes, the watchdog kills the old pid and starts the task again.

**Money and errors**
- There are no caps of ours.
- On BudgetExhausted (the credit, or claudeapi's ledger cap):
  - The rest of the day runs on the free Groq-only profile (arms A, B, D).
  - A case that was cut off half-paid is run again on the free profile.
  - One outbox line is posted per day.
  - If nothing free can run either, the loop pauses itself with the reason and plays again after midnight.
- On RateLimited, the rest of the batch runs on the free profile, and paid calls back off for 15 minutes.
- An exception in a case becomes error rows. An exception in a cycle is logged, and the loop goes on after a backoff (30 s, doubling to 15 min).
- `loop.pause` (a file you create by hand) and a heavy.lock held for a batch or bake hold the loop, as in devloop.

**Settings** (`C:\Geeg\split\settings.json`, all optional): `cases_per_batch` (6), `arms` ("ABCD"), `sleep_s` (60), `budget_s` (300), `with_devices` (false), `max_new_cases` (3), `max_reruns` (3), `dry` (false).

**Tests:** `test_split_autoloop.py`. They cover:
- play, stop and pause
- one copy only
- crash resume and skipping a case that keeps crashing
- inbox commands
- the cfg-yes queue
- the report in the outbox, scrubbed
- the BudgetExhausted fallback and the self-pause
- a bad case or a failed cycle not killing the loop
- the watchdog

All tests run offline, with temp folders.
