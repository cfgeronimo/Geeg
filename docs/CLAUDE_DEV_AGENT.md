# Claude built into Geeg for development: research, the always-on test loop, and the built-in agent's tasks

For cfg's order of Dec 16. Not committed. Not yet run on the real API; built against the agreed `claudeapi` interface.

## 0. The answer in five lines

1. Built: an always-on test loop (`split/devloop.py`) that runs the four arms on four model mixes, plus eight dev tasks (`split/devtasks.py`) that write proposals only.
2. Money: a hard stop at $150 of the $200. The last $50 is yours. The loop also has a $5 daily cap, and each dev task has a $1 cap per run.
3. A day of the loop buys about 25 paid runs (about 75 cases, about 300 answers), plus free Groq-only runs.
4. API rows are stand-ins, so they are marked simulated and never promote anything. They tell us which mix and which arm to try on real devices.
5. Use now: Batches, prompt caching, structured outputs, effort per task, the Models API and token counting. Later: web search, code execution, advisor. Not: cloud Managed Agents.

## 1. What was built, and how to run it

All commands run from `laptop/swarm`. Use `--dry` first: it runs offline with a fake Claude and fake money.

**The test loop: `split/devloop.py` (tag `split-loop`)**
- Picks a run, checks the money, runs the arms, records the real cost, sleeps 120 s, repeats.
- One run, then a report: `python -m split.devloop --once [--dry]`
- Always on: `python -m split.devloop --loop [--max-usd-day 5] [--hard-stop 150] [--matrix default|api|groq]`
- Report: `python -m split.devloop --report [--since 2026-12-16]`
- Other flags: `--max-runs-day 40`, `--sleep 120`, `--cases-per-run 3`, `--with-devices` (adds the live-phone mix).
- No console window: start it with `pythonw -m split.devloop --loop`, or from a hidden scheduled task. No launcher is built yet (question W1).
- Stop: create the file `C:\Geeg\split\loop.stop`. The loop ends between cases. Finished rows are kept.
- Pause: create `C:\Geeg\split\loop.pause`; delete it to resume.
- Outputs: `C:\Geeg\split\loop\<run>\split_results.jsonl` (the same rows as the batch loop, plus `profile` and `combo`), and one line per run in `C:\Geeg\split\loop\loop_history.jsonl`.

**The built-in agent: `split/devtasks.py` (tag `dev-tasks`)**
- One task: `python -m split.devtasks <task> [--dry] [--max-usd 1.0] [--no-batch] [--run R --results P --verdicts P --area A --n N --k K --range A..B --profile NAME --device ID] [--arg key=value]`
- A queue: `python -m split.devtasks --queue C:\Geeg\split\devtasks\queue.jsonl` (in order; a batch still running is collected next time, not paid twice).
- Stop: no stop file; each task is one short job. Don't start the queue.
- Outputs: `C:\Geeg\split\devtasks\<task>\<date>.*`, plus a log line in `devtasks_history.jsonl` there.
- Prompts: `laptop/swarm/prompts/devtasks/<task>.txt`.

**The adapter: `ClaudeApi` in `split/adapters.py`**
- New adapter type `claude_api`, cost class `paid_dev`. The privacy guard runs before every call.
- Only profiles marked `"purpose": "test"` or `"dev"` may use `paid_dev` members. Real use keeps the free local models.

**The model mixes: four new profiles in `split/adapters.json`** (existing profiles unchanged)
- `claude_haiku_all`: Haiku 5.5 stands in for the phones and the laptop, Sonnet 5.5 checks, Opus 5.5 plans arm C.
- `claude_mix`: Haiku workers, Sonnet as the laptop model, Haiku as the other checker, Opus plans arm C.
- `groq_then_claude`: free Groq first. When a Groq model runs out, it hands over to Haiku (or Sonnet for the laptop role). Opus plans arm C.
- `local_live_api_plan`: real phones P1-P8 and the laptop through the L1 gate. Only arm C's planner is Opus. Needs the phones up and your go for the batch.

Tests: 319 split tests pass. A review fixed 8 defects, each with a new test.

## 2. Budget plan for the $200

**Hard rules in code**
- Hard stop: $150 across both tags. Both the loop and every dev task check the shared ledger first. The last $50 is yours.
- Ledger unreadable: no paid call.
- Loop: $5 a day, 40 runs a day. A run whose estimate is over what's left doesn't start.
- Dev tasks: $1 per task run (`--max-usd`), checked before sending.

**Price per case, all four arms** (from devloop's price table, before real-cost correction)

| Mix | A | B | C | D | One case, ABCD | One run (3 cases) |
|---|---|---|---|---|---|---|
| claude_haiku_all | $0.0002 | $0.0003 | $0.043 | $0.008 | $0.052 | $0.16 |
| claude_mix | $0.0002 | $0.006 | $0.050 | $0.020 | $0.077 | $0.23 |
| groq_then_claude | about $0.0001 | $0.003 | $0.043 | $0.010 | $0.057 | $0.17 |
| local_live_api_plan | $0 | $0 | $0.036 | $0 | $0.036 | $0.11 |
| groq-only (ABD) | $0 | $0 | (none) | $0 | $0 | $0 |

Arm C (Opus, always thinking) is most of the cost.

**What a day buys at the $5 cap**
- About 25 paid runs: about 75 cases and about 300 graded answer rows.
- Plus free Groq-only runs, up to the 40-run daily cap.
- Grading the "open" rows (most are Haiku, levels 4-5 and must cases go to Sonnet, batched): about $0.20-0.40 a day.
- Dev tasks: about $1-2 a day at the normal mix (section 4).

**Suggested split of the $150 usable**
- Test loop: about $100, which is about 20 days at $5.
- Dev tasks: about $50.
- Reserve: the $50 above the hard stop, untouched.
- The dev-tasks share is not enforced in code yet (question B2).

**How spend is tracked**
- The shared ledger `C:\Geeg\claude-api\spend.json` (in `claudeapi`). Every call is tagged `split-loop` or `dev-tasks`.
- After each run the loop reads its real spend and corrects that combo's estimate.
- Costs also go in `loop_history.jsonl` and `devtasks_history.jsonl`. `--report` shows spent and left.

## 3. The test loop

**Run matrix (`--matrix default`)**
- Slices: each area's level 4-5 cases, plus "regression" (cases named in `evalloop/failures.jsonl`).
- For each slice: each API mix with arms ABCD, plus one Groq-only run with arms ABD (no Opus).
- `--matrix api` drops Groq-only runs; `--matrix groq` keeps only them. Live phones join only with `--with-devices`.

**How the next run is chosen**
- Score = (1/(1 + runs so far) + staleness) x (1 + weakness) x (1 + disagreement).
- Staleness: hours since last run / 24, at most 1. Never run counts as 1.
- Weakness: 1 minus the slice's pass rate (0.5 if unknown).
- Disagreement: the biggest pass-rate gap between mixes there.
- So: new and long-unrun runs first, weighted to weak areas and where mixes disagree. Runs the money rules refuse are skipped.

**What gets compared**
- Model mixes: Haiku-everywhere vs Haiku+Sonnet vs Groq-first vs live phones with an Opus planner.
- The report lists the best mix per area and cost per case, and asks you when a cheaper mix ties a pricier one.

**How results feed promotion**
- All API and Groq rows are stand-ins, marked simulated. Simulated rows never count toward promotion. That is your rule.
- Promotion rules are unchanged (3 batches, 10 points over A and 5 over B). Only `local_live_api_plan` rows can count, inside an approved batch.
- The loop tells you which arm and planner deserve a real-device batch.

**Batch Flow:** the loop's report feeds step 4 (picks); dev tasks feed steps 19-20 and 25 (section 4). The loop pauses while a batch or bake holds heavy.lock.

## 4. The built-in agent's tasks

All tasks: privacy-screened before sending, capped before sending, written to the devtasks folder only. Never applied.

| Task | What it does | Model + effort | Cost per run | Output | Batch Flow step | Guard rails |
|---|---|---|---|---|---|---|
| `grade_open` | Judges rows graded "open" | Haiku low; Sonnet low for levels 4-5, must, safety; 1 in 10 audited by Opus | $0.05-0.40 per 100 rows, batched | `.verdicts.jsonl`, `.md` | 19 Grade | Judge doesn't see arm or model; verdicts are proposals |
| `judge_agreement` | Agreement between judges (or your key) per area, rubric, level; flags rubric lines to revise | Sonnet low | $0.02-0.10 | `.md` | 19, 27 | Proposes rubric edits only |
| `diagnose_failures` | Groups failed rows by area, arm, tag; causes with evidence; proposed regression cases | Sonnet medium | $0.20-0.60 | `.md`, `.cases.jsonl` | 20 Diagnose, 25 | Held-out cases only counted; never applied |
| `gen_cases` | New made-up level 4-5 cases for an area, deduped against the bank, 20% held out | Sonnet medium | $0.10-0.50 for 10 cases | `.cases.jsonl`, `.md` | 2 Update the tests | Bank changes need your yes |
| `tune_plan_prompt` | K variants of the split plan prompt, scored on a train slice, picked on held-out | Opus medium | $0.30-1.00 (scoring counts toward the cap) | `.md`, `<date>/<variant>.txt` | 27 Improve the process | Template never edited; stops at the cap and proposes nothing |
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
- **Money:** section 2.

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
- B2. Dev-tasks spend: (a) $50 total with a $2 daily cap, enforced in code (pick); (b) only the $1 per run cap, as now.
- B3. Build `noise`, `reportfill`, `routefit` next: (a) yes, in that order (pick); (b) `noise` only; (c) later.

**Safety**
- S1. Usage and Cost API (needs an Admin key): (a) not yet, the ledger is enough (pick); (b) yes, nightly check.
- S2. Web search for research cases: (a) later, made-up case text only (pick); (b) no.

**Workflow and architecture**
- W1. Keeping the loop on: (a) a hidden scheduled task with `pythonw`, starts at login (pick); (b) you start it by hand; (c) only during set hours.
- W2. Who runs dev tasks: (a) a nightly queue after the loop's day ends (pick); (b) only when the manager asks; (c) after each batch.
- W3. Daily cap: (a) $5 for the loop (pick); (b) $3 to stretch to 30+ days; (c) $8 for faster answers.
