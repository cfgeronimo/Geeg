# Geeg: rules for anyone (person or agent) building it

Geeg is cfg's personal assistant. It has three parts that work as one:
- **the N30**: the OnePlus N30 phone, which is the master;
- **the laptop**: the hub;
- **the worker phones**: eight phones that act as the swarm.

The one plan everything follows is **docs/FINISH_PLAN.md**, and the live copy is in the project files
as GEEG_FINISH_PLAN.md. Add new work there as a step. Never start work on the side.

Call cfg "cfg" or "los", in lowercase.

## The three code lines
| Part | Branch (PR) | Owner thread | Build and test |
|---|---|---|---|
| N30 Android app (`app/`, package app.geeg) | `claude/project-thread-3jzinm` (PR 1) | "Geeg - N30 Application Development" | On the laptop in C:\projects\Geeg: `JAVA_HOME=C:\Android\jdk-17`, `gradlew test assembleDebug lint` with a 2 GB heap, then stop the daemon. arm64 only. |
| Laptop app (`laptop/swarm/`: hub, ladder, mind, recall, media) | `claude/project-thread-5m2v38` (PR 6) | "Geeg - Laptop Application Development" | `python -m pytest laptop/swarm` (stdlib apart from tests). It runs as a hidden service on 192.168.1.7:8770. |
| Worker phones (`laptop/swarm/` coordinator, provision, tune) | `claude/project-thread-p51jdw` (PR 5) | "Swarm Phone Development" | Tests in `laptop/swarm/test_*.py`. Phones run llama-server through Magisk service.d. The coordinator is on 127.0.0.1:8771. |

The cloud containers have no Android SDK. Android builds and every device step run on the laptop
through Remote Control, with hidden windows only (no console windows on cfg's screen).

## Standing rules
1. **The N30 (adb serial de55e241)**
   - Only the N30 thread uses it.
<<<<<<< HEAD
   - Back it up once every 12 hours, not before every install (cfg, Dec 16, 3:30 PM PT: "No backup
     necessary change that rule to once every 12 hours."). An install goes ahead without a new
     backup when a verified backup under 12 hours old exists. When the newest one is older, run
     `tools/n30-backup.ps1` to D:\Geeg\backups\n30\ first and check that it opens.
     One exception: an install that changes the memory database version backs up first even inside
     the 12 hours, since a migration is where data loss is realistic.
=======
   - Run `tools/n30-backup.ps1 -Target <commit>` (the build about to go on) before every install;
     it backs up to D:\Geeg\backups\n30\ and checks that the backup opens. Backups happen at most
     once every 12 hours (cfg, Dec 16): SKIP when the newest verified backup is under 12 hours old,
     unless a database version changes. Otherwise it picks REUSE (data unchanged since the newest
     verified backup), CHANGED (only the changed files, on top of that backup) or FULL (no usable
     backup, or a database version changes). Install only when it exits 0; the install gate
     checks the backup age too and names the backup it used.
>>>>>>> origin/claude/project-thread-3jzinm
   - Install only when tests, build and lint pass.
   - Before an install, check that no Geeg call is running (an install restarts the app).
   - Live checks answer "no" at every confirm, and never start a film on cfg's TV.
   - App updates need no further yes (cfg's standing go-ahead).
2. **Heavy laptop jobs**
   - Take `C:\Geeg\heavy.lock`, a JSON file {"who", "what", "at" in unix seconds} that goes stale
     after 45 minutes, before:
     - a benchmark;
     - a swarm run;
     - loading the 9B, or background use of it (reflection, indexing, practice runs, the teacher);
     - pictures.
   - Also write "pid" and "started" (the holding process's start time in epoch seconds) into the
     lock, so a crashed job's lock is freed at once. A lock written before the last boot is free.
   - To see who holds the lock, run the laptop app's `python heavy.py holder` instead of reading
     the file (laptop app 281b144).
   - When you're waiting for the lock, write `C:\Geeg\heavy.wait`.
   - Keep each hold to about 10 minutes.
   - No exemptions (cfg, Dec 16, after the 00:50 power cut: "Make sure all other jobs won't
     replicate that"). Every Gradle build or test run, N30 backup and N30 install also waits.
     N30 builds go first in the queue, but they wait too:
     1. If another thread holds a lock under 45 minutes old, wait for it to clear.
     2. Wait for `C:\Geeg\l1.writing` (the laptop's 9B model writing an answer) to go away, up to
        60 s. If it is older than 10 minutes, report it as stale; never delete it.
     3. Write your own lock and do one job.
     4. Stop the Gradle daemon (`gradlew --stop`), also after a failure.
     5. Delete your lock.
   - Never send a request to the laptop's model (hand-off or "checked by" checks, memory questions
     that hand off) while your own build or test run is going. Do those with no lock held, one at a
     time.
   - Pictures are off, and they never run beside the 9B.
   - **Phone charge load** (cfg, Dec 16, 7:05 AM PT, after two power cuts, the second at idle while
     the 8 phones re-attached and drew about 5.7 A: "Stagger the runs so it doesn't overload the
     laptop. There is no other solution to this problem currently."):
     - Phone runs go in waves of at most 3 phones (MAX_ACTIVE=3), started at least 20 s apart, with
       only one of P1, P2 and P4 (about 1.5 A chargers) per wave. All 8 still run every batch.
     - Charge is capped (charge.py on the swarm branch): an idle phone at 50% or more has charging
       paused, a phone under 40% charges, total charge draw stays under about 2.5 A, and every
       phone resumes charging when a run ends.
     - After a cut or reconnect, phones come back one at a time, never all 8 at once.
     - No phone wave runs alongside laptop GPU work (heavy.lock). The 9B stays off for testing
       (l1.off).
   - Never call the 9B at :8091 directly. Use the laptop app only (`/v1` or `/handoff`), where the
     gate caps background answers at 400 tokens, turns thinking off, cuts at 25 s and rests 60 s
     between requests (cfg, Dec 16: "just act carefully"). Copy big model files to phones over Wi-Fi.
3. **Nothing personal goes to a worker phone or a free cloud model.** That covers cfg's memory,
   chats, old chat exports, names and message text. Workers get task-scoped packets and work-only
   memory. An automated test enforces this, and it's a hard gate.
4. **The N30 is the memory master.** The laptop holds a synced read copy. "Forget" removes an item
   everywhere.
5. **Needs cfg's yes:**
   - sends, payments and deletes (the app asks on the N30);
   - model swaps and new model downloads;
   - merging into main;
   - anything that leaves home.
   cfg's answer has to be his own words or his tap on a card.
6. **Free and local by default.** The 9B (Qwen3.5 9B abliterated, L1 on :8091) is the laptop model.
   Claude Opus runs only through cfg's plan and is capped. Free cloud models (Groq and others) are on
   hold unless cfg turns them on.
7. **HomeHub (C:\MediaServer) is read-only** apart from play controls.
   - Never delete Jellyfin items.
   - C:\Media is cfg's data.
8. **Every voice command is written up in docs/COMMANDS.md before it is built.** Every feature has a
   switch, off by default, and can be removed.
9. **Reports open with the result in plain sentences**, since they may be read out on a call.

10. **Testing runs in batches** (cfg, Dec 16, 3:02 to 3:10 AM PT).
   - Every batch follows **docs/BATCH_FLOW.md**, the "Batch Flow Process Test" (cfg, 6:45 AM PT): 27
     numbered steps before, during and after, each with an owner, ending with "Improve the process".
   - Each batch is one test run of the farm, the eval loop, a together round, a bake-off, laptop
     tests or N30 live checks. Its owner thread (N30, laptop or swarm) writes one report per batch.
     The report goes to the manager and to "Bring Geeg together", and it reaches cfg in the project
     chat. cfg answers from the phone.
   - Every farm and eval run, gating runs included, uses all 8 worker phones. A phone is dropped only
     for a crash, low charge, being off adb or a bug, and the report names it with the reason. Each
     phone keeps a running log at `C:\Geeg\workers\<ID>\phone.log`.
   - Report layout (cfg, Dec 16, 6:40 AM PT: easier to read, results and decisions per device,
     questions grouped and summed up at the end). Short lines, bold labels, plain words, no commit
     hashes or code names. Explain every part of the test simply. Sections, in this order:
     - **Verdict:** one line. Passed or not, and the one thing that matters most.
     - **What we tested:** plain sentences on the build, the areas, the levels, how many tries, the
       pass bar and the must-pass cases.
     - **One section per device group**, only for the groups the batch used: **Swarm phones**,
       **N30** and **Laptop**. Each has:
       - **Results:** scores against the targets.
       - **What got better:** before and after, from docs/devices/ (knowledge = pass rate,
         intuition = first-try pass rate).
       - **Problems:** crashes, power cuts, failing areas, log signs.
       - **Decisions:** the owner's own small choices, already made, one line each.
       The swarm section also lists the phones that ran and any dropped with the reason, and one
       line per phone (P1–P8). The N30 and laptop sections end with their device line.
     - **Tokens:** totals per source (Opus on the laptop helm, Claude grading and judging, the local
       models on the N30, the laptop and each of P1–P8), then per case, area and level, the change
       from the last batch and the biggest spenders with ideas to cut them. Where a number can't be
       measured, write "not measured" and why.
     - **Questions and decisions for you:** every open question from the device sections, grouped
       under **Models**, **Tests**, **Builds**, **Safety** and **Workflow and architecture** (leave
       out empty groups). One line each: the question, 2 to 4 options, the pick first.
       **Workflow and architecture** (cfg, 6:42 AM PT) holds the questions the run raises about the
       models' efficiency: how work splits between the phones, the N30 and the laptop, routing,
       memory use, speed and tokens. Each line also gives the evidence from the run. Mark anything that needs cfg's hands at a
       device with [cfg] and name the device. Nothing in this section appears only higher up.
   - The next batch waits on large decisions until cfg answers: a model swap, a download, dropping
     a phone for good, hardware, or a change in what gets tested. Small choices stay with the owner.

11. **The manager's standing duty after every batch** (cfg, Dec 16, 3:33 AM PT). This is the "Geeg -
   Project Development Manager and Executive" thread, also called "Bring Geeg together".
   - **Assess:** read the logs and current build state of all three parts: the per-phone logs and
     farm and eval reports for the swarm phones, the install, backup and live-check results for the
     N30, and the crash trace, heavy log and test results for the laptop app.
   - **Research:** look for local, free or open-source improvements that fit what the logs show.
     Small ones go under "Changes I'd make". Big ones become numbered "Decisions for next batch".
     Model swaps, downloads and weight changes still need cfg's yes.
   - **One shared memory bank for all three parts:**
     - the shared playbook, `app/src/main/assets/mind/playbook.md` and
       `laptop/swarm/mind-seed/playbook.md`, which stay identical;
     - personality traits (M2 on the N30);
     - the synced mind memory (N30 master, laptop copy);
     - the workers' work memory and lesson pool;
     - these rules;
     - the device files in docs/devices/ (one per device), updated after every batch, bake-off and
       install.
   - **Changes to the bank:** add or remove information, rules or personality traits when batch
     results show it helps. Log every change in `docs/MIND_CHANGES.md` with the batch, what changed,
     where, why (the result that showed it) and how to undo it. List the batch's changes in its
     report so cfg can undo any of them. Nothing personal goes into the workers' part of the bank.

## Quick answers
- **Who may install on the N30?** Only the N30 thread, with a verified backup from the last 12 hours and green tests.
- **What must you hold before a heavy laptop job?** `C:\Geeg\heavy.lock`, and every job waits
  for it, N30 builds included. Also wait for `C:\Geeg\l1.writing` to go away, and stop Gradle after
  each run.
- **What may be sent to a worker phone?** Only task text and work-only memory, never anything personal.
- Farm native code: the plain farm build compiles llama.cpp for armv8-a (all 8 workers; P1 to P4 are
  Snapdragon 835). `-PfarmArm=fast` builds the N30's armv8.2-a+dotprod+fp16 code instead, for P5 to P8
  only. Build the plain one first, copy both APKs to `C:\Geeg\farm\apk-<sha>\`, build the fast one,
  copy its app APK to `C:\Geeg\farm\apk-<sha>-fast\`, then put the plain APKs back in
  `app\build\outputs` (the install gate compares the plain app APK). The test APK is the same for both.
- Test farm (finish plan step 8): the farm build is `gradlew :app:assembleFarm :app:assembleFarmAndroidTest` (package `app.geeg.test`, test package `app.geeg.test.test`, runner `androidx.test.runner.AndroidJUnitRunner`, sandbox laptop port from `-PfarmPort`, default 8779). It goes on worker phones only and kills itself on the N30. Tests are in `app/src/androidTest`.
- Install gate (`tools/n30-install-gate.ps1`, reads `C:\Geeg\farm\reports\<commit>.json`): the live N30 gets a build only when the farm report for that exact commit is all green (phone shards plus any laptop reruns), the JVM tests, build and lint passed on the laptop, and a verified backup under 12 hours old exists. Any red or missing shard means no install.
- Farm replay (plan step 8b): `app/src/androidTest/assets/farm/cases.jsonl` holds made-up request cases (tool, recall, sorter, system, call_system, selfcheck, speech, chat); `FarmReplayTest` runs one test per case, so shards split them. Another case file: put it in `/sdcard/Android/data/app.geeg.test/files/` and add `-e cases <file>.jsonl` (no new build needed; a case may leave out `expect`, give `turns` for a conversation, and carry `area` and `rubric`). `chat` cases need a model file in `/sdcard/Android/data/app.geeg.test/files/models/` named as in `local/PhoneModel.kt` and owned by the test app's uid. Only the replay: `-e class app.geeg.farm.FarmReplayTest`. Results per case land in `/sdcard/Android/data/app.geeg.test/files/farm_results.jsonl`.
- Faster Gradle runs: while fixing, run only the test classes a change touches (`gradlew :app:testDebugUnitTest --tests "app.geeg.mind.*"`, one `--tests` per class or package); run the whole suite once before a build is called green. Keep the build cache on (`org.gradle.caching=true`); don't run `clean`; build the farm APKs only when `app/` or `llama/` changed since the last farm build (compare `git diff --name-only <last farm commit> HEAD`). The app APK and its test APK are always built together.
