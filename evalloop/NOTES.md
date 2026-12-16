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

## Next
1. First full run on farm build c3181f4 (cases pushed with -e cases <file>.jsonl, answers in farm_results.jsonl "got").
   Model file goes in /sdcard/Android/data/app.geeg.test/files/models/ (the live N30 runs Gemma 4 E2B i1-Q4_0;
   6 GB+ phones only, worker server stopped during the run). Coding "tests" run in Termux on the phone.
2. Batch-versus-single judging check on 30 answers in that run.
3. Fold in the laptop thread's 15 cases (keep area names memory/tool for its cause labels) and grow dev to ~40 per area from real failures.

## Lessons
- (none yet)
