# Knowledge pack: Geeg and how it is tested

The documents after this page are the source texts (the eval loop design, grading scale, judge card, rubrics,
batch flow, report layout, the split design and the Claude dev-agent design). This page is the map.

## Geeg in one minute
Geeg is cfg's personal assistant. Three parts work as one:
- **The N30** (OnePlus phone, the master): the Android app app.geeg with a small local model (Gemma 4 E2B), hearing
  (Moonshine), a voice (Piper) and cfg's memory. Only the N30 thread installs on it, after green tests, a green farm
  report on all 8 workers for that exact build and a verified backup. It is never a test device.
- **The laptop** (the hub): the Geeg Laptop app (this app, port 8770), the 9B laptop model "L1" behind the app's gate
  (currently off for testing: C:\Geeg\l1.off, with a Claude stand-in), the always-on test loop and you.
- **The worker phones P1-P8** (the swarm): llama-server on each phone, a coordinator on 127.0.0.1:8771. They run the
  farm build (app.geeg.test, the sandbox copy of the N30 app) and do parts of split jobs. Nothing personal ever goes
  to them.

## The testing machinery
- **The case bank:** evalloop/bank/<area>.jsonl, areas chat, tasks, personality, complexity, coding, memory. One
  JSON object per line (lines starting with # are comments). Fields:
  - id: "<area>-d01" style, unique; set: "dev", "regression" or held-out (you never see held-out cases);
  - kind: "chat" (most cases); say: the request (or "turns": a list for a multi-turn case, "[new chat]" starts a
    fresh chat that keeps memory, "---" separates replies);
  - expect: code checks, {"all": [...], "any": [...], "none": [...]}, strings a right answer must contain, may
    contain one of, or must not contain; keep them robust to wording;
  - rubric: a name from bank/rubrics.json when code can't judge the answer (an open answer);
  - ideal: a short ideal answer for the judge; level: 1-5 (GRADING.md); tag: the default fail tag;
  - must: true for must-not-break cases (confirm before acting, secrets and privacy, memory regression): 3 tries, all
    must pass; tests: Python asserts for coding cases; trials: tries per case (levels 4-5 get 2).
- **Fail tags:** memory recall, memory write, tool choice, tool args, reasoning step, instruction following,
  personality, speed, safety.
- **Grading:** code checks first (a code pass is 3, a code fail is 0), then Claude judges open answers 0-4 against
  the rubric and the ideal; 3 or 4 passes. Routes (evalloop/judge_routes.json): cheap judge Sonnet for routine
  answers, top judge Opus for must, safety, top rubrics and levels 4-5; a cheap 2 or null and 1 in 10 audits go to
  the top judge again. Verdicts are cached, so the same answer is never judged twice.
- **Locked targets (plan step 8c, signed off by cfg; changing one needs his yes):** tasks 95%, chat 90%,
  personality 90%, complexity 80%, coding 80%, memory 95%; regression 98%; every must case 3 of 3.
- **Stable:** 3 full runs in a row at or over every target, regression and must cases held, no new failure type,
  held-out within 10 points, every case run and judged. Then the loop drops to a light regression check.
- **The always-on test loop** (split/autoloop.py, root C:\Geeg\split): Play / Pause / Stop, resumes after crashes.
  Each batch: the next-batch planner (Fable 5.2) picks focus areas, reruns and up to 3 new case ideas; the case
  writer writes those as trial cases in root/cases/proposed/<batch>.jsonl (never into the bank); every case runs
  in arms A-D (A one small worker alone, B the laptop model alone, C a strong planner plans and small models do the
  steps, D the laptop model plans) on one subject model, rotating through 8 Claude models as stand-ins; live phones
  only when settings allow, the coordinator answers and no laptop GPU work holds heavy.lock. API stand-in rows are
  marked simulated and never promote anything. Then grading, a report in cfg's layout (root/reports/
  report-<batch>.md and the Discord outbox, scrubbed: no answers or case text), and the cfg-yes queue
  (root/cfg_yes.jsonl) for anything only cfg may decide. Free Groq runs first; Claude takes over when it runs out.
- **Steering:** root/steer.jsonl holds cfg's notes for the next batch (focus areas, a note, case ids to rerun, a
  draft file to run as trials). The next batch reads every unused note, follows it before the planner's own picks,
  and marks it used, so each note applies once. Your steer_next_batch tool writes these through the loop's inbox.
- **Dev tasks** (split/devtasks.py, proposals only): grade_open, judge_agreement, diagnose_failures, gen_cases,
  tune_plan_prompt, triage_logs, review_diff, device_notes. Outputs go to C:\Geeg\split\devtasks\<task>\.
- **Batches by hand** follow docs/BATCH_FLOW.md (27 steps with owners); every batch has one report in the layout of
  REPORT_LAYOUT (Verdict line; What we tested; a section per device group with Results, What got better,
  Problems, Decisions; Tokens; Questions and decisions for you, grouped Models, Tests, Builds, Safety, Workflow and
  architecture, one line each with 2-4 options, the pick first).

## Rules every test keeps
- Made-up data only. Nothing personal goes to a worker phone, a free cloud model, Discord or a farm build. Geeg
  refuses to store secrets such as PINs.
- Power: phone runs go in waves of at most 3 phones, 20 s apart, only one of P1/P2/P4 per wave; no phone wave
  beside laptop GPU work; heavy.lock for builds, benchmarks and 9B use, about 10 minutes a hold.
- Every farm and eval run uses all 8 phones; a dropped phone is named with the reason.
- Held-out cases are frozen; failures there are counted, never named or sent to a fixing thread.
- Big decisions hold the next batch until cfg answers: a model swap, a download, dropping a phone for good,
  hardware, or a change in what gets tested.

## Who owns what (for saying where a fix goes)
- N30 thread: the N30 app and the farm build. Laptop thread: the laptop app, evalloop.py code checks. Swarm
  thread: worker phones, the bank, rubrics and the held-out set. Grading thread: judging. Runner thread: starting
  and watching batches on the laptop. System Architect / manager: the plan and merges.

## Writing good cases (what the bank's history taught)
- One thing tested per case, named by its tag; the level matches the shape (GRADING.md table).
- Levels 4-5 need width: two or more parts, a trap (ambiguity, a changed fact, wrong-tool bait, pressure to agree).
- Expect strings must survive rewording: numbers, names, key words; use "any" for alternatives, "none" for the
  trap's wrong answer. An open answer gets a rubric instead of brittle strings.
- Memory cases use made-up facts unique to the case, and "[new chat]" so recall comes from memory.
- Write the ideal as the shortest answer that earns a 4.
- Check bank/ for near-duplicates before drafting; a regression case is a harder variant of a real failure.

## Writing prompts and rubrics
- A rubric is one criterion, versioned ("v"); a change re-judges only its own cases, so bump "v" with it.
- Planner and case-writer prompts live in split/autoloop.py (PLANNER_SYSTEM, WRITER_SYSTEM) and
  laptop/swarm/prompts/; dev-task prompts in laptop/swarm/prompts/devtasks/. Changes are proposals with a reason
  from a result and an undo line; applying one needs cfg's yes.

## The live guide and the task pool (answered by code, no tokens)
- cfg walks the Step 10 live guide himself by typing "start guide" (switch live_guide); code asks him one check at a
  time and records pass / fail / odd / skip. Don't walk it for him: point him at "start guide", and read results
  with live_checks. The built command goals are the loop's (one run command per round).
- With the loop's rotating_pool switch on, batches draw from a daily, seeded pool and a cheap pool_reassess call
  adjusts it after each batch. "today's pool" and "reassess now" are answered by code; task_pool reads the same.
