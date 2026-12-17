# Running a batch (eval loop on the worker phones)

Checkout: `C:\projects\Geeg-swarm`, branch `claude/project-thread-p51jdw` (pull first). All commands run from
`C:\projects\Geeg-swarm\laptop\swarm` with `py` (Python on the laptop). Run them hidden (background); no window
may pop up on cfg's screen.

APKs: the N30 thread builds them and sends three sha256 values (app, test, fast). Put them in
`C:\Geeg\farm\apk-<build>\` (plain `app-farm.apk`, `app-farm-androidTest.apk`) and
`C:\Geeg\farm\apk-<build>-fast\app-farm.apk`. Never run a build whose hashes don't match what was sent.

## 1. Privacy scan (first)

    py testfarm.py scan C:\Geeg\farm\apk-<build>\app-farm.apk C:\Geeg\farm\apk-<build>\app-farm-androidTest.apk C:\Geeg\farm\apk-<build>-fast\app-farm.apk

Exit 0 and every `"findings": []` = clean. A finding (e.g. `assets/mind/playbook.md: not the allowed content`)
stops everything: report it, don't run. Allowed files and hashes: `laptop/swarm/farm_allow.json` (changed only on
the coordinator's word after it has read the file).

## 2. Gating run (all 8 phones)

    py testfarm.py run --commit <full build sha> --apk C:\Geeg\farm\apk-<build>\app-farm.apk --test-apk C:\Geeg\farm\apk-<build>\app-farm-androidTest.apk --apk-fast C:\Geeg\farm\apk-<build>-fast\app-farm.apk --sha app=<sha>,test=<sha>,fast=<sha>

Output: one JSON report; pass = `"final": true, "install_ok": true, "green": true`, `left_out` empty. Report kept in
`C:\Geeg\farm\` (`py testfarm.py gate <commit>` re-reads it). Plain build goes to P1-P4, fast to P5-P8 (picked by CPU).

## 3. The batch

    py evalrun.py --via app --build <build> --run 20261216-bN --name "batch N" --tier <1-4> --pack-items <0|N> --apk C:\Geeg\farm\apk-<build>\app-farm.apk --test-apk C:\Geeg\farm\apk-<build>\app-farm-androidTest.apk --apk-fast C:\Geeg\farm\apk-<build>-fast\app-farm.apk --sha app=<sha>,test=<sha>,fast=<sha>

- Model: Gemma 4 E2B i1-Q4_0 (the default "serving"; already on P1-P4 and P7 in /data/geeg/evalmodels).
- Phones: model phones P1, P2, P3, P4, P7; P5, P6, P8 run the app's own non-model cases (`--small`, default).
- `--tier 1 --pack-items 0` writes `meta.json` memory_items 5. Tier 2+: `--pack-items N` preloads
  `evalbrain.py pack --items N`; meta.json gets the count the app reports.
- Full bank (dev, regression, held-out), must cases 3 tries, others 1.
- Exit 2 = refused (hash mismatch or scan finding). Ends with packet, commit and push of `evalloop/runs/<run>/`.

## 4. Watching it

- Live per phone: the laptop app's Workers -> phone -> Thread (feed lines: start, case, answer, error, done).
- Lock: `C:\Geeg\heavy.lock` is held only during installs, pushes, result pulls and cleanup; free otherwise.
- `C:\Geeg\farm\hold.json`: `"ids"` lists the phones the run holds; `[]` = the run let them go.
- Runner log for a phone that gives no answers: `C:\Geeg\farm\evalapp\<P>.log`.
- Done = the command exits and prints one JSON line (`items`, `answers`, `pass/fail/open`, `phones`, `left_out`,
  `app_cases`), `hold.json` ids `[]`, and `evalloop/runs/<run>/` holds results.jsonl, packet.jsonl, run.json,
  meta.json (pushed).

## 5. Per-phone logs

`C:\Geeg\workers\<P>\phone.log` (JSON lines: run/case/failure/crash/guard/battery/vitals events).

    py phonelog.py all --since 2h        (or P3)

One line per phone: battery, CPU temp, crashes, adb drops, guard pauses, memory guard, failures, server restarts,
slowest cases. Put this in the report's Problems.

## 6. Tokens (after the run is judged)

    py evalbrain.py score --run <run>
    py evalreport.py <run>
    py swarmtokens.py eval --run <run>         (once per run; `undo --run <run>` takes it back out)

Appends to `C:\Geeg\logs\tokens-YYYY-MM-DD.jsonl` (laptop token log format). Summary numbers: summary.json "tokens".

## 7. Discord

Report copy: `C:\Geeg\discord\outbox\report-<run>-swarm.md`. Made-up case data only; no names but "cfg", no
addresses, IPs, tokens or serials.

## 8. Fixed rules

- All 8 phones every run, unless one must stop (crash, charge, bug); say which and why.
- heavy.lock only around adb/laptop steps (heavylock.Brief: at least 60 s free between holds, holds at most ~10 min).
- Model copies over Wi-Fi only (wifimodel.py), one phone at a time; no multi-GB USB copies.
- Never touch the N30 (de55e241). Never call the laptop 9B on :8091 (only POST 127.0.0.1:8770/handoff).
- No heat or temperature tests on any phone; the heat and battery guards stay on.
- Hidden windows only (pythonw / CREATE_NO_WINDOW). Never print laptop.json tokens.
- Farm test apps (app.geeg.test, app.geeg.test.test) are uninstalled after every run; the phones' own apps are
  disabled, never uninstalled.
