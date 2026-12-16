# Batch Flow Process Test

This is the process Geeg follows for every test batch, named by cfg on Dec 16 at 6:45 AM PT. It
was approved by cfg on Dec 16 at 6:49 AM PT. It runs the same way each time and gets a little better after every batch (step 27).

**Owners:**
- **Manager:** the "Geeg - Project Development Manager and Executive" thread, also called "Bring
  Geeg together".
- **Runner:** the "Run and monitor test batches" thread. It works on the laptop.
- **Grader:** the "Grade test batches cheaply" thread.
- **Swarm:** the swarm thread. It owns the test bank and the eval loop.
- **N30:** the N30 thread. It is the only thread that touches the N30.
- **Laptop:** the laptop app thread.

**[cfg]** marks a step that needs cfg's own yes: cfg's words or a card tap. A yes from another
Claude never counts.

## Before

1. **Close the last batch.** Owner: Manager.
   - Checks that every question from the last report has cfg's answer, or is small enough for the
     owner to decide.
   - Big decisions hold the batch until cfg answers. These are a model swap, a download, dropping a
     phone for good, hardware, or a change in what gets tested.
2. **Update the tests.** Owners: Swarm for the phone bank, Laptop for the laptop cases, N30 for the
   live checks.
   - The last batch's failures become new cases (step 25).
   - The held-out set stays frozen.
   - Missing benchmark files are added.
   - Targets stay locked (plan step 8c). Changing one is a **[cfg]** step.
3. **Update the shared memory.** Owner: Manager.
   - Covers the playbook, traits, synced memory, the worker lesson pool and the rules.
   - The playbook's two copies must match.
   - A privacy scan runs on anything that goes to the phones.
   - Every change is logged in docs/MIND_CHANGES.md with how to undo it.
4. **Bake-off and picks.** Owners: Swarm for the phones, Laptop for the laptop. This step runs only
   when a model question is open.
   - Models are tried on each device, then a picks card goes to cfg.
   - A swap or download is a **[cfg]** step.
   - The bake-off is never interrupted for a batch.
   - When a bake-off runs before a batch (as for batch 2, cfg 14:13Z), the quick check in step 8
     uses the models cfg picks from it.
5. **Build.** Owner: N30.
   - JVM tests, lint and the build must be green.
   - The farm build ships no starter memory or persona about cfg. The build fails if it does.
   - The N30 thread sends the runner the APK paths and their sha256.
6. **Privacy scan.** Owner: Runner, on the laptop.
   - First the three APK sha256 values are checked against the ones the N30 thread sent.
   - Every APK asset (the test APK too) and Python tarball goes through the privacy gate before it reaches a phone.
   - The playbook must match its allowed hash.
   - A new hash goes to Swarm before it is allowed.
   - Any hit stops the batch.
7. **Backup, once every 12 hours.** Owner: N30. (cfg, 3:30 PM PT: "No backup necessary change that
   rule to once every 12 hours.")
   - No backup is needed if a verified one under 12 hours old exists. Otherwise one runs before the
     next install.
8. **Quick check.** Owner: Runner. It runs the exact build on all 8 phones.
   - It starts only when: no bake-off or together round is running (hold.json ids empty),
     heavy.lock is free, the Geeg-swarm worktree is fast-forwarded to the swarm branch with no
     unpushed commits, and sandbox.py is on the branch.
   - If a model pick changes after it, it runs again.
   - Green means every phone installs and finishes.
   - A crash counts as passed only if the same case passes on a second phone in that run, or passed
     in the last green run.
   - Two crashes in a row block the build.
   - A green check is reported to the Manager and Swarm.
9. **Change summary.** Owner: Manager.
   - One short, plain list goes to cfg in the project chat.
   - It covers what changed in memory, tests and the build, the quick check result, and any open
     questions.
10. **cfg approves the changes.** **[cfg]**
11. **cfg gives the go.** **[cfg]** This is a separate yes, given after step 10.

## During

12. **Tell everyone and take the lock only around adb steps.** Owner: Runner.
    - The runner tells Swarm when the batch starts and ends. Swarm starts nothing on the phones
      while a batch or quick check runs.
    - C:\Geeg\heavy.lock (who, what, at, pid, started) is held only around adb steps such as
      installs and pushes, 10 minutes or less at a time with gaps of 60 s or more. Phone-only replay
      holds nothing.
    - N30 builds go first in the queue.
13. **Run.** Owners: Runner for the phones, Laptop for its own cases, N30 for live checks if the
    batch installed a build.
    - The phone call: `evalrun --run <date>-bN --tier <batch tier> --pack-items N --persona-ab`.
    - All 8 phones run at the batch's memory tier, with the memory pack. A tier goes up only once
      the batch below it is stable, and a batch never tests below the live N30's own tier (tier 1
      now, at 47 items).
    - The laptop part gets its own slot. After the phone run, or in one of its 10-minute gaps, the
      runner releases the lock and starts `python batch_laptop.py --batch N --run <run>`. The laptop
      app then takes the lock itself for its jobs. The laptop cases can't run while another program
      holds the lock: batch_laptop.py waits up to 15 minutes, then marks them "not run".
    - Phones run in waves to spare the laptop's power (cfg 15:05Z, AGENTS.md rule 2): at most 3
      at once, started 20 s or more apart, only one of P1, P2 and P4 per wave, charge capped by
      charge.py (pause at 50% or more when idle, charge under 40%, total under about 2.5 A, all
      resume charging at the end). No wave runs beside laptop GPU work. The 9B stays off for
      testing. All 8 still run.
14. **Watch the phones.** Owner: Runner.
    - Each phone keeps a running log at C:\Geeg\workers\\<ID>\phone.log.
    - A phone pauses at 85 °C CPU or 45 °C battery, and is skipped while its charge is low.
    - A phone is dropped only for a crash, low charge, being off adb or a bug. The reason is
      written down.
    - There are no heat experiments.
15. **Protect the laptop.** Owner: Runner.
    - The 9B model is used only through the app's gate, one job at a time. Background work (tests,
      jobs, practice) gets 400 tokens, thinking off, a 25 s cut and a 60 s rest. cfg's own live
      hand-offs use the same gate without the 400 cut, and if another program holds the lock they
      go to Claude at once instead of waiting.
    - No big file copies go over USB.
    - The runner never touches the N30 or the N30's install outputs, and never calls :8091.
    - Pictures stay off, and no film starts on cfg's TV.
    - After a power cut: stop, note the time, restart adb, bring the phones back one at a time
      (never all 8 at once), and go on from the last finished case.
16. **Count tokens.** Owners: all.
    - Every model call goes to the token log, C:\Geeg\logs\tokens-<date>.jsonl, by source.
    - The sources are Opus, Claude grading, the N30, the laptop and P1 to P8.
17. **Stop rules.** Owner: Runner.
    - The batch stops, and cfg is told right away which device is affected, on any of these:
      - a privacy hit;
      - two crashes in a row on the same build;
      - a second power cut in the batch;
      - a phone that won't boot.
    - Who resumes: cfg after a privacy hit; otherwise the Runner, once Swarm says the cause is fixed.

## After

18. **Collect.** Owner: Runner.
    - Per-phone log summary (phonelog.py) and token totals (swarmtokens.py).
    - The run is pushed, then the grading packet (`evalbrain packet`).
    - Recorded call results are copied in if they exist.
    - The laptop's outputs: evalloop/runs/<run>-laptop/results.jsonl, in the swarm's format and
      committed by the laptop session, which sends Swarm the path; results/batch<N>_laptop_device.json,
      the laptop's line for docs/devices/laptop.md; and the report text, also in the Discord outbox.
    - Recorded calls: D:\Geeg\calltest\<batch>\evalloop-results.jsonl is copied to
      evalloop/runs/<batch>-calls/results.jsonl.
    - The run name goes to Grader and Swarm, with a run note tagged by device group and category.
19. **Grade.** Owner: Grader.
    - Code checks decide what they can, and only the open answers in the packet are judged.
      Cached verdicts are never judged twice.
    - Opus judges the must-pass, safety, confirm, and level 4–5 cases from the start.
    - Sonnet judges the rest. Opus then re-judges Sonnet's 2s and unknowns, plus 1 answer in 10 as
      an audit. Agreement must stay at 0.9 or higher.
    - Verdicts go to `evalbrain verdicts` and `score`. runs/\<run>/grading.json says who judged
      what, the tokens per judge, the flips and the audit agreement.
    - Laptop and call cases are scored with `--cases laptop/cases.jsonl` and
      `--cases calls/noise.jsonl`.
    - The grader pushes the run and sends the run name to Swarm. That starts step 20.
20. **Diagnose.** Owners: Swarm, Laptop and N30, each for its own part.
    - Each owner sorts the failures by type and level, then proposes fixes.
    - Held-out failures are only counted. They are never named, never sent to a fixing thread and
      never turned into cases (also for steps 22 and 25).
21. **Update the device files.** Owner: Manager.
    - docs/devices/ gets one update per device: P1 to P8, the N30 and the laptop.
    - Each update covers state, tasking, knowledge (pass rate) and intuition (first-try pass rate)
      per task.
22. **Owner reports.** Owners: Swarm (`evalbrain report --run <run> --prev <last run>`; never
    `score` an old run, since that rescores it against today's bank), Laptop (batch_laptop.py) and N30.
    - Each uses the layout in AGENTS.md rule 10 and sends it to the manager.
23. **One batch report to cfg.** Owner: Manager.
    - The sections, in order:
      - verdict;
      - what we tested;
      - Swarm phones, N30 and Laptop;
      - tokens;
      - every question, grouped as Models, Tests, Builds, Safety, and Workflow and architecture.
    - It goes to the project chat, and to Discord once cfg says yes.
24. **Decisions.** **[cfg]** for big ones.
    - cfg answers the grouped questions.
    - Small choices stay with the owners and are listed as already made.
25. **Failures become tests.** Owner: Swarm.
    - Each new failure type gets new cases for the next batch.
    - The held-out set is not touched.
    - Training data can be built, but changing a model's weights is a **[cfg]** step.
26. **Install, if green.** Owner: N30.
    - The N30 thread installs under its standing go-ahead. It needs green tests, a green report on
      all 8 phones for that exact build, a verified backup from the last 12 hours and no call running.
27. **Improve the process.** Owner: Manager.
    - Checks what was slow, wasteful or confusing in this batch's flow: waits, tokens, reruns,
      unclear report lines.
    - Small fixes are made and logged in the changelog below.
    - A change that removes a **[cfg]** step or a safety step is a question for cfg.
    - The next batch starts again at step 1.

## Changelog

| When | Batch | Change | Why | Undo |
|---|---|---|---|---|
| 2026-12-16 23:31Z | 0.5 | Backup once every 12 hours instead of before every install | cfg 23:30Z | Restore the step 7 text from 15:06Z |
| 2026-12-16 15:06Z | before batch 2 | Phone waves of 3, 20 s apart, one 1.5 A charger phone per wave, charge cap, phones back one at a time, no wave beside GPU work, 9B off for testing | cfg 15:05Z after two power cuts | Remove the wave lines in steps 13 and 15 |
| 2026-12-16 14:49Z | before batch 2 | Approved by cfg: "Approve it as it is." | cfg's approval | n/a |
| 2026-12-16 15:05Z | before batch 2 | Runner's corrections: sha check, quick-check preconditions and rerun on a changed pick, lock only around adb steps, exact run call, start/end notices, runner never touches the N30, who resumes after a stop, call results copy | Runner, from batch 2 prep | Restore the 15:02Z version |
| 2026-12-16 15:02Z | before batch 2 | Steps 4, 13, 15, 18, 19, 20, 22 corrected: memory tier, laptop slot and outputs, live hand-off limits, held-out failures counted only, report command | Swarm and Laptop corrections | Restore the 14:58Z version |
| 2026-12-16 14:58Z | before batch 2 | Step 19 corrected: Opus judges hard cases from the start, Sonnet the rest | Grader's correction | Restore the first version's step 19 |
| 2026-12-16 14:55Z | before batch 2 | First version, built from how batch 1 ran and cfg's rules so far | cfg 14:45Z: "write down exactly what will happen before, during and after testing" | Delete this file and the line in AGENTS.md rule 10 |
