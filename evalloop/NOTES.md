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
- Dec 16 09:5xZ: design picked (DESIGN.md), evalbrain.py + 11 tests written. No case bank yet, no run yet.
- Farm run on cd9dcbb: red, 1 flaky smoke test on P4 (theMainScreenSurvivesBeingRecreated, passed on retry).
- Existing material to fold into the bank: 39 replay cases (N30 branch app/src/androidTest/assets/farm/cases.jsonl),
  16 laptop cases (laptop branch laptop/swarm/evalcases.jsonl), the 195-phrase replay, the 34-question memory test.

## Next
1. Write the bank: about 40 dev + 10 held-out cases per area, regression seeded from known fixed bugs.
2. Get a model into the farm build on the phones that can hold the N30's 4B (asked the N30 thread how).
3. First full run, batch-versus-single judging check on 30 answers.

## Lessons
- (none yet)
