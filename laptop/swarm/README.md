# Geeg worker swarm (roadmap phases 17–19)

Laptop-side tools for the eight rooted worker phones. Home network only. The OnePlus N30
(serial `de55e241`) is Geeg's own phone and is never a worker: `provision.py` refuses it.

| File | What it does |
|---|---|
| `workers.json` | Permanent IDs P1–P8 (model + RAM; identical phones ordered by serial). Never reassign. |
| `provision.py` | `map`, `inspect`, `identity`, `backup`, `push-bin`, `push-model` (see its docstring) |
| `bench.py` | llama-bench pp128/tg64 at 2 threads, 4 threads and fast cores only, with free RAM and temperature (`--tuned`: worker paused, nice -10, top-app) |
| `tune.py` | `apply` / `undo` / `status`: debloat, settings, boot tuning script, charge limit; undo file per phone |
| `worker/geeg-tune.sh` | Magisk `service.d` script: wake lock, Doze off, swappiness, big cores kept up, llama-server re-pinned and prioritised, charge 40–80 %, temperature log |
| `worker/geeg-worker.sh` | Magisk `service.d` script: llama-server on the Wi-Fi address, port 8092, token from `worker.json` |
| `coordinator.py` | Worker registry, 10 s heartbeats, SQLite task queue (phase 18 first cut) |
| `laptop_app.py` | Geeg laptop app on top of the coordinator: learning router, swarm jobs, N30 hand-off, OpenAI-compatible `/v1`, Desktop page (see `docs/LAPTOP_APP.md`) |
| `learner.py` | What the laptop learns: quality per task kind + model, speed per worker, heat |
| `vault.py` | 5 TB drive storage (`D:\Geeg`): compacted chats (searchable), backups, shared persona |
| `experiments.py`, `experiments-seed.json` | Model trials per task kind and phone; promote winners, retire losers |
| `cloud.py` | Paid models, only when cfg names one |
| `GeegLaptop.pyw`, `install.ps1` | The Windows app: Start menu/desktop shortcut, service at sign-in, Edge app window |
| `testsuite.py`, `swap.py` | Experiments run from the app: test sets per kind with grading; load a trial model on a phone |
| `desktop.html` | Geeg Desktop page served at `/` |
| `results/` | Bench numbers (`bench-raw.jsonl`), picks (`first-bench.md`), tuning before/after (`tuning.md`), split-model test (`split-model.md`) |

Off the repo (on the laptop): `C:\Geeg\workers\<ID>\` (inspect.json, worker.json with the token,
serve.json), `C:\Geeg\backups\<ID>\` (boot image + sha256 + build fingerprint), `C:\Geeg\swarm.db`.

## Worker IDs

| ID | Phone | RAM | Serial | Binary |
|---|---|---|---|---|
| P1 | OnePlus 5T | 8 GB | e06ed785 | armv8a |
| P2 | OnePlus 5T | 6 GB | 4aa30875 | armv8a |
| P3 | OnePlus 5T | 6 GB | c382aeb4 | armv8a |
| P4 | OnePlus 5 (Android 9) | 6 GB | b8bbd9f2 | armv8a |
| P5 | Moto G 5G 2024 | 4 GB | ZD222MQC7Z | dotprod |
| P6 | Moto G 5G 2024 | 4 GB | ZY22JJ7LC5 | dotprod |
| P7 | Pixel 4 | 6 GB | 9B071FFAZ00BBX | dotprod |
| P8 | Pixel 4a | 6 GB | 08181JEC209028 | dotprod |

## Building llama.cpp for the phones

Same source as the laptop's `C:\Tools\llama.cpp`: tag **b13304**, commit `2dbf557c4`
(the phone binaries print "build 1" because the clone is shallow; the commit is what counts).

```sh
# Git Bash, from laptop/swarm. Clones the source into .build/src if missing, builds both, strips into bin/.
J=4 sh build-android.sh
```

Settings: NDK 27.0.12077973, `ANDROID_PLATFORM=android-28` (P4 runs Android 9), arm64-v8a,
`c++_static`, Release, `BUILD_SHARED_LIBS=OFF`, OpenMP/curl/OpenSSL off, no web UI.
Two builds: `armv8a` (`GGML_CPU_ARM_ARCH=armv8-a`, Snapdragon 835 in P1–P4) and `dotprod`
(`armv8.2-a+dotprod`, P5–P8). `bin/` and `.build/` are gitignored.
`RPC=1 sh build-android.sh` builds `ggml-rpc-server` (GGML_RPC=ON) for the split-model test only.

## Turning a worker off, or undoing it

- Kill switch (stays off across reboots): `adb -s <serial> shell su -c touch /data/geeg/disable`
  (back on: `su -c rm /data/geeg/disable`, then reboot or run the script again).
- Remove the boot service: `su -c rm /data/adb/service.d/geeg-worker.sh` and `su -c pkill -f [/]data/geeg/bin/llama-server`.
- Remove everything Geeg put on a phone: `su -c rm -rf /data/geeg` (the identity token goes with it).
- Boot images are only read, never flashed. To restore one: `fastboot flash boot<slot> C:\Geeg\backups\<ID>\boot<slot>.img`
  (check the build fingerprint in the `.json` beside it matches the phone first).

## Tuning (2026-12-15)

```powershell
py tune.py apply all     # or P3; safe to run again (only new changes are added to the undo file)
py tune.py status all
py tune.py undo P3       # then reboot the phone
```

What it changes and the numbers: `results/tuning.md`. Off switch for the boot part:
`su -c touch /data/geeg/disable-tune`. Undo file: `/data/geeg/tune/undo.sh` on the phone and
`C:\Geeg\workers\<ID>\undo.sh`. Served picks now: P1–P4 2B Q8_0 (mlock), P5–P6 2B Q4_K_M,
P7 4B Q4_K_M, P8 2B Q8_0 (mlock). `serve` takes an optional load mode: `serve P1 F 4 f0 4096 mmap+mlock`.
P1 also keeps 9B Q4_K_M on disk (1.5 t/s; experiments only).

## USB link (2026-12-15)

The phones stay on USB. `py provision.py usb all` makes each llama-server also listen on 0.0.0.0
and links laptop port `1809N` to phone port 8092 (`adb forward`): P1 = `http://127.0.0.1:18091` …
P8 = `18098`. The coordinator uses these when `serve.json` has `usb_port`, and re-creates any missing
forward before every heartbeat (forwards vanish when a phone reconnects or adb restarts). Wi-Fi stays
on for internet. Undo per phone: drop the `HOST=` line from `/data/geeg/serve.conf`, restart the
worker, `adb -s <serial> forward --remove-all`, remove `usb_port` from `serve.json`.

Pokémon GO, its fake-GPS app, regibot and the LSPosed (Vector) manager app are disabled on P1–P8 and
location is off (cfg's pick, 2026-12-15); `undo.sh` has the lines to bring them back. The LSPosed
Magisk module itself is untouched; `hidemocklocation` was left enabled (not on the card).

## Coordinator

```powershell
$env:GEEG_SWARM_TOKEN = "<long random text>"; py coordinator.py   # http://192.168.1.7:8770
```

Task states (ROADMAP phase 18): pending → queued (or awaiting_approval) → assigned → running →
completed / awaiting_verification; failed (after `max_attempts`, retried with backoff), paused, cancelled.
In-flight tasks return to the queue when the coordinator restarts.

Run `py laptop_app.py` instead of `coordinator.py` (same database and API, plus the laptop app; never both).

Tests: `py -m unittest test_provision test_coordinator test_laptop_app test_vault_experiments test_testsuite`
