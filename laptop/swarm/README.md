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
P7 4B Q4_K_M, P8 2B Q8_0. `serve` takes an optional load mode (`mmap` or `none`): `serve P1 F 4 f0 4096 mmap`. Locked memory (mlock) is off: on 2026-12-15 a locked model starved Android on P8 and froze it on the boot animation. The worker script ignores mlock unless `ALLOW_MLOCK=1` is in serve.conf, and its memory guard stops the model server for 5 min when MemAvailable stays under 300 MB (`MINFREE_KB`) for 30 s. Speed without mlock is the same (P3: 5.7 tok/s).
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

## Coding and research environment on each worker (Termux, 2026-12-16)

Each phone has Termux 0.118.3 and Termux:Boot 0.8.1 (official GitHub releases, SHA-256 checked in
`worker-agent/deploy.py`), with python, git, clang, cmake, nodejs, rust, openssh, tmux, ripgrep, jq, curl, w3m and the
pip packages trafilatura, ddgs, smolagents (aider-chat if it builds). Setup runs on the little cores at lowest
priority so it doesn't slow the model server. All from `worker-agent/`:

    py deploy.py install P3      # install both apps, start Termux once so it unpacks
    py deploy.py setup P3        # packages + pip, log in ~/geeg/setup.log on the phone
    py deploy.py agent P3        # worker agent, sshd (key only, 127.0.0.1), boot start, adb links
    py deploy.py status P3

- SSH over USB: `ssh -p 1902N -i C:\Geeg\ssh\geeg_workers 127.0.0.1` (N = phone number). Passwords are refused.
- The agent (`agent.py`) asks the coordinator for work at `/agent/next`, runs it in `~/work/<task>` and reports to
  `/agent/result`. Tools: web_search (ddgs, then Wikipedia's search API), read_page, run_python, shell, git, and a
  root shell that is logged. Every run is logged on the phone in `~/geeg/log.db` and on the laptop (`agent_hub.py`),
  and archived as JSONL in `D:\Geeg\archive`. A research answer is verified when it cites 2+ sources it was given
  (with no sources it fails rather than answer from memory); code is verified when its asserts pass.
- The scorecard (`GET /agent/scorecard`) ranks templates per phone, task type and model by verified rate, then speed,
  and tries another one 1 time in 10.
- Started at boot by Magisk (`/data/adb/service.d/geeg-agent.sh`) because OnePlus blocks Termux autostart after a
  low-memory kill. Off switch: `touch ~/geeg/agent.disable` in Termux.
- Play Protect: installs over USB are no longer scanned on P1–P8 (`verifier_verify_adb_installs 0`,
  `package_verifier_include_adb 0`, cfg's decision 2026-12-16; undo lines in each `undo.sh`). Android 14+ (the
  Motos) also needs `--bypass-low-target-sdk-block`, which deploy.py adds.
- The agent endpoints are in this `coordinator.py`. The laptop app (`laptop_app.py`, port 8770) builds on its own copy
  of coordinator.py and does not have them yet; until it does, the agents point at a coordinator on another port
  (`GEEG_SWARM_PORT`, 8771 in the tests).

Undo on a phone: `rm /data/adb/service.d/geeg-agent.sh`, `pm uninstall com.termux.boot`, `pm uninstall com.termux`,
`magisk --sqlite "DELETE FROM policies WHERE uid=<termux uid>"`, `dumpsys deviceidle whitelist -com.termux`,
`adb forward --remove tcp:1902N`, and the two settings lines at the top of `undo.sh`.

## Heat- and memory-aware routing

The coordinator reads each phone's hottest thermal zone, battery temperature and free RAM over USB every 30 s. A
phone at 85 °C CPU, 45 °C battery or under 400 MB free is "cooling" and gets no new task until it is under 70 °C
CPU and 40 °C battery (and has the RAM back); the phone itself pauses its model server at the same limits. New tasks go to the coolest free phone, then the one with the most RAM. On the
phone itself the worker's memory guard stops the model server for 5 min if free RAM stays under 300 MB for 30 s.

## Coordinator

```powershell
$env:GEEG_SWARM_TOKEN = "<long random text>"; py coordinator.py   # http://192.168.1.7:8770
```

Task states (ROADMAP phase 18): pending → queued (or awaiting_approval) → assigned → running →
completed / awaiting_verification; failed (after `max_attempts`, retried with backoff), paused, cancelled.
In-flight tasks return to the queue when the coordinator restarts.

Tests: `py -m unittest test_provision test_coordinator`

## Checking answers (phones as checkers)

`POST /check` on the coordinator (laptop app token, `Authorization: Bearer <token>`) sends an answer to a worker
phone that did **not** produce it (a different model family first, e.g. Gemma checks Qwen) and waits for its verdict.

Body (only `task` and `answer` are required; add the evidence you have):

```json
{"task": "what the producer was asked", "answer": "its answer (text, or JSON text)",
 "producer": "P3", "producer_model": "Qwen3.5-2B-Q8_0",
 "code": "def f(...): ...", "tests": "assert f(1) == 2",
 "numbers": [{"expr": "12*17", "value": 204}],
 "quotes": ["exact sentence the answer relies on"], "source_text": "the fetched page text",
 "schema": {"type": "object", "required": ["year"], "properties": {"year": {"type": "integer"}}},
 "timeout": 300}
```

Reply: `{"pass": true|false|null, "checks": [{"name", "pass", "detail"}], "checker": "P5", "model": "...", "task": 512}`.

Order on the phone: checks by code first (run `tests` against `code`'s definitions, recompute each `numbers` entry,
find each quote in `source_text`, validate `answer`/`json` against `schema`); any failure there is `pass: false`
with no model call. Then a short judge on the phone's model: thinking off, 120 tokens, JSON-constrained output
`{"pass": bool, "reason": str}`. Anything else from the judge, or no answer before `timeout`, is `pass: null`
(no verdict), never a pass. `503` means no checker phone is free (all busy, hot, low on battery, or only the
producer is up).

## Lanes: real, overnight, shadow, practice

The laptop answers cfg live; phones take checks, parts of big jobs, overnight work and practice. `POST /agent/submit`
takes `"lane"`:

- `real` (default): served first, and only to phones that have proven that kind of job (3 verified passes at 60%
  or better, from real and practice runs; `GET /agent/proven`). While no phone has proven a kind, any phone may
  take it. A job pinned with `"worker"` skips this rule.
- `overnight`: waits for the overnight window (`overnight_hours`, default `0-7` local time); results are kept in
  `GET /agent/tasks` for the morning.
- `shadow`: `{"type": "shadow", "kind": "coding"|"research"|..., "prompt": ...}`, a live request answered out of
  sight by an idle phone for comparison. Refused (400) if the prompt or extras hold anything personal (tags, an
  email, phone number, street address or a deny-listed name). Results go to the scorecard, lesson pool and back to
  the laptop app, never to cfg directly.
- `practice`: off by default (switch `practice`). When on, queued by the coordinator itself every minute while
  nothing real, overnight or shadow is waiting, one suite task with a known answer per idle, cool phone with 50%
  battery or more, at most 3 phones busy; never hidden tests, never a held-out or select case, no shared pool.
  A practice job asks `POST /agent/still` before each model call and stops at once when a real job needs its slot.

`GET`/`POST /agent/settings` (POST: only the admin token in `C:\Geeg\admin.token`; a worker token gets 403, and so
does the swarm token on POST): every switch of `switches.py`
(all off, `web_mode` enforce, on a fresh database; docs/COMMANDS.md section 16), `"quiet_hours": "23-7"` (no
practice), `"overnight_hours": "0-7"`, or `{"command": "worker.profile on"}`.

A phone gets an agent job only when the shared power gate (`waves.SharedGate`, `C:\Geeg\gate\leases.json`) grants
it a lease (at most 3 phones across every process, 20 s apart, one of P1/P2/P4, none cooling or low on battery,
none while heavy.lock is held); the hub and the `/tasks` chat dispatcher never wait for one. `/agent/still` renews the lease, the result releases it; a lease not
renewed for 240 s frees the slot and the job goes back to the queue once.

## Job parts with context by fingerprint (`POST /jobs`)

For the laptop app's big jobs: one URL instead of each phone's llama-server. Laptop app token.

Block id: `h` = sha256 (full lowercase hex) of the block's UTF-8 text normalised as: `\r\n`/`\r` to `\n`,
trailing whitespace stripped from every line and from the end.

```json
{"kind": "code|research|summary|extract|chat", "text": "the part's own instructions",
 "context": [{"h": "<64 hex>", "kind": "playbook|task|work_item|file", "text": "..."}, {"h": "<64 hex>"}],
 "worker": "P3", "max_tokens": 600, "lane": "real", "add_memory": true, "wait": true, "timeout": 600}
```

- Give a block's `text` once; after that `{"h"}` alone. Unknown hash: `409 {"missing": [h, ...]}` (resend those
  with text; nothing runs until all resolve). Text that doesn't match its hash: 400. Anything personal in a block
  or the text: `422`.
- Order is the sender's and is kept: playbook, task, work items sorted by hash, then `text` last. With
  `add_memory` (default) the coordinator adds up to 3 matching items from the shared lesson pool to the work-item
  group, which stays sorted by hash.
- The phone keeps work items in its own cache (`~/geeg/ctx_cache.db` in Termux, 64 MB, least recently used
  dropped first); a work item it holds is sent as `{"h"}` alone. `GET /workers/<ID>/ctx` lists what it holds. If a
  phone has lost a block it reports it and the part is resent once in full.
- Prompt, built the one way on the phone (`ctxjobs.build_prompt`): system = a constant per kind
  (`ctxjobs.SYSTEM`); user = the block texts in order and then `text`, joined by the separator `"\n\n---\n\n"`.
  No ids or timestamps. Sent with `cache_prompt: true`, thinking off; the model server keeps the last prompt's
  cache in its slot, and `--cache-ram` (128 MB on 6–8 GB phones, 0 on 4 GB ones) holds a few more.
- Reply (`wait: true`): `{"job", "state": "done|failed|pending", "answer", "worker", "model", "bytes_sent",
  "bytes_referenced", "resent_share", "cached_tokens", "new_prompt_tokens", "cached_share"}`. `bytes_sent` = context
  bytes that travelled to the phone as text, `bytes_referenced` = context bytes sent as a hash only; they don't overlap,
  `resent_share = sent / (sent + referenced)` (the same as the laptop app's `ctxsend.resent_share`). `cached_share` =
  the model server's cached prompt tokens / all prompt tokens for the part (llama-server timings `cache_n`,
  `prompt_n`).
- Shared-pool items the part carried count as used when it finishes. `POST /jobs/<job>/outcome {"passed": true}`
  (once per job) gives them a win, so lessons are scored on real work too.
- The phone keeps no job text after a job: its log row has no prompt or answer, and tool names only.
- Reply (`wait: true`) is the above; `wait: false` gives `{"job", "state": "pending"}` and the result is at
  `GET /agent/tasks/<job>`.

## Always-on coordinator (this laptop)

`run_coordinator.pyw` keeps `coordinator.py` running hidden on `127.0.0.1:8771` (below-normal priority, restarted
with backoff, log `C:\Geeg\coordinator-8771.log`). The scheduled task "Geeg Swarm Coordinator" (cfg's OK,
2026-12-16) starts it hidden at logon with normal user rights. Remove it with:

    schtasks /Delete /TN "Geeg Swarm Coordinator" /F

then stop the pythonw processes running `run_coordinator.pyw` and `coordinator.py`.

## Nothing personal to workers (plan 7.10): the privacy gate

Every route that sends text to a phone goes through one screen, `privacy.gate()`, right before it sends:
agent packets (`/agent/next`: real, overnight, shadow and practice jobs, `/jobs` parts and their context blocks,
`/check`), the shared-pool sync (`/agent/memory`), and the older `/tasks` route to a phone's model server. Submits
are screened too, on every lane, and personal work is refused with a reason (422 for `/jobs` and `/tasks`).
Personal means: tagged personal/private/contact/..., marked `"personal": true`, sourced from cfg's own words
(`source` cfg/chat/voice/n30...), or text with an email, phone number, street address or a name on
`C:\Geeg\deny_names.txt` (written by the laptop app; it stays on the laptop). Model files listed in
`C:\Geeg\personal_models.txt`, with a `.personal` marker, or named personal/cfg are never pushed (H13). After a job
the phone keeps no job text (H4) and its context cache holds work items only.

The gate: `py -m unittest test_privacy_gate` (four checks, made-up facts only). `deploy.py install|setup|agent`
and `provision.py push-bin|usb` refuse to push to phones unless it passes.

Known limit: a pattern screen can't recognise a private sentence that has no name, number or mark in it. Keeping
personal context out by construction is the laptop senders' job (H1, H2); this screen is the last check.

## One learning loop (plan 7.9): pool states

Every pool item has a state per model family (qwen, gemma, ...): `trial` when it arrives, `proven` once it helped at
least twice and more often than it hurt, `retired` after 5 uses with no help (it stays on the laptop for the rule
book, and leaves the phones). Counts per family: uses, helped, hurt. Scope: `all`, `family:<f>` or `device:<P3>`.
Real work (and `/jobs` parts) gets proven items for the phone's family only; practice jobs try trial items. A graded
job (known answer, hidden tests, a check) that fails counts as hurt; `POST /jobs/<id>/outcome {"passed": false}`
counts hurt for a part. Phones add evidence only (verified fixes, patterns, findings; sources and failures);
rules (`lesson`) come from the teacher or the laptop's rule book. Notes take about 10% of the phone's context.

- `GET /pool?state=trial|proven|retired&limit=` (read-only): items with `state` (overall), `scope`, `source`,
  `families` (counts) and `family_states`.
- `POST /pool/rules {"rules": [{"kind", "ttype", "topic", "text", "evidence", "state": "trial|proven",
  "scope", "source", "personal"}]}`: rules from the laptop's rule book; personal ones, or ones from cfg's words, are
  refused for the workers' pool. Reply `{"added", "refused"}`.
Run `py laptop_app.py` instead of `coordinator.py` (same database and API, plus the laptop app; never both).

Tests: `py -m unittest test_provision test_coordinator test_laptop_app test_vault_experiments test_testsuite`
