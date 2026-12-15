# Geeg worker swarm (roadmap phases 17–19)

Laptop-side tools for the eight rooted worker phones. Home network only. The OnePlus N30
(serial `de55e241`) is Geeg's own phone and is never a worker: `provision.py` refuses it.

| File | What it does |
|---|---|
| `workers.json` | Permanent IDs P1–P8 (model + RAM; identical phones ordered by serial). Never reassign. |
| `provision.py` | `map`, `inspect`, `identity`, `backup`, `push-bin`, `push-model` (see its docstring) |
| `bench.py` | llama-bench pp128/tg64 at 2 threads, 4 threads and fast cores only, with free RAM and temperature |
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
| `results/` | Bench numbers (`bench-raw.jsonl`) and picks (`first-bench.md`) |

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

## Turning a worker off, or undoing it

- Kill switch (stays off across reboots): `adb -s <serial> shell su -c touch /data/geeg/disable`
  (back on: `su -c rm /data/geeg/disable`, then reboot or run the script again).
- Remove the boot service: `su -c rm /data/adb/service.d/geeg-worker.sh` and `su -c pkill -f [/]data/geeg/bin/llama-server`.
- Remove everything Geeg put on a phone: `su -c rm -rf /data/geeg` (the identity token goes with it).
- Boot images are only read, never flashed. To restore one: `fastboot flash boot<slot> C:\Geeg\backups\<ID>\boot<slot>.img`
  (check the build fingerprint in the `.json` beside it matches the phone first).

## Coordinator

```powershell
$env:GEEG_SWARM_TOKEN = "<long random text>"; py coordinator.py   # http://192.168.1.7:8770
```

Task states (ROADMAP phase 18): pending → queued (or awaiting_approval) → assigned → running →
completed / awaiting_verification; failed (after `max_attempts`, retried with backoff), paused, cancelled.
In-flight tasks return to the queue when the coordinator restarts.

Run `py laptop_app.py` instead of `coordinator.py` (same database and API, plus the laptop app; never both).

Tests: `py -m unittest test_provision test_coordinator test_laptop_app test_vault_experiments test_testsuite`
