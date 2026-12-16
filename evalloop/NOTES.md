# Eval loop notes (read first, every run; keep under 60 lines)

## How a run goes
1. Read this file, failures.jsonl (open groups) and the last runs/*/summary.json.
2. Laptop (Remote Control, C:\projects\Geeg-swarm): farm replay of bank/ on the phones under heavy.lock, then
   evalloop.py fixed checks, then `py evalbrain.py packet --run RUN`; commit and push runs/RUN/.
3. Here: pull, read runs/RUN/packet.jsonl, write runs/RUN/verdicts.jsonl (pass true/false/null, why, cause),
   `python3 evalbrain.py verdicts --run RUN`, `score --run RUN`, `gate`.
4. Diagnose failures by group into failures.jsonl, add a regression case per group, send the fix to the owner
   (N30 thread or laptop thread). Never name or send a held-out case.
5. Update "Where it stands" below. Commit, push.

## Where it stands
- Dec 16 09:50Z: design picked (DESIGN.md), evalbrain.py + 13 tests. Bank v1 written: 166 cases (107 dev, 10 regression, 50 held-out; 83 with a rubric, 6 must). No run yet.
- Farm run on cd9dcbb: red, 1 flaky smoke test on P4 (theMainScreenSurvivesBeingRecreated, passed on retry).
- Existing material to fold into the bank: 39 replay cases (N30 branch app/src/androidTest/assets/farm/cases.jsonl),
  16 laptop cases (laptop branch laptop/swarm/evalcases.jsonl), the 195-phrase replay, the 34-question memory test.

## Dec 16 11:40Z
- Grading v2: 0-4 scores, fail tags, levels 1-5, memory area (GRADING.md). Bank 223 cases. Batch 1 waits for the coordinator's go; the run that started as b1 is a dry run.
- "[new chat]" is supported from the next farm APKs (N30 thread, 11:32Z): new chat id, memory kept. Caveat: the app's in-process small-talk cue survives a new chat, so memory-d09 and memory-h06 (fact given in small talk) may pass from that cue and not from memory; read their answers with that in mind.

- Memory tiers: farm build 673f559 takes -e memory_pack <file>.jsonl ({"category","text"}; setup line "_memory_pack" in farm_results.jsonl with the count). Loaded once per pack name + line count; uninstall between tiers for a clean store. Live N30 memory: 47 items (Dec 16 03:21 PT), so tier 1 is the floor today and tier 2 starts at 51. The N30 count comes with each N30 report.

## Next
1. First full run on farm build c3181f4 (cases pushed with -e cases <file>.jsonl, answers in farm_results.jsonl "got").
   Model file goes in /sdcard/Android/data/app.geeg.test/files/models/ (the live N30 runs Gemma 4 E2B i1-Q4_0;
   6 GB+ phones only, worker server stopped during the run). Coding "tests" run in Termux on the phone.
2. Batch-versus-single judging check on 30 answers in that run.
3. Fold in the laptop thread's 15 cases (keep area names memory/tool for its cause labels) and grow dev to ~40 per area from real failures.

## Lessons
- (none yet)

## Queue from the plan (step 9, Dec 16 09:51Z), after the current runs
- S1 picks card to cfg once every device kind has judged bake-off results; swap only after the yes (provision.py keeps the old model).
- S2 teacher only via the laptop's gated route; off until the loop is stable.
- S4 worker models as loop subjects for coding and reasoning (pass rate per worker model in the summary = step 4's bar).
- T1 add the 7 step-5 smoke requests as "together" cases when the plan thread sends the file (needs a sixth area or a tag; they are not part of the N30 stable gate).
- cfg 09:47Z: runs go back to back, one short summary per run in the thread; ask only for a swap or download.
