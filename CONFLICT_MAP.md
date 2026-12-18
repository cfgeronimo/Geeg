# Geeg: conflict map (Gate 1)

Written 2026-12-18. Each row is a place where two sources disagree: the Phase 1 documents, the
Phase 2 handoff (`docs/ARCHITECT_HANDOFF.md`), work that already exists, and facts checked during
planning. Each row says how the plan treats it and where that is recorded. Facts behind the rows
are in `PROJECT_INVENTORY.md`.

No blocking questions for Gate 1. One question becomes blocking at Gate 3 (row B6); it has a
default. Other choices the owner may want to overrule are marked "Owner may overrule".

The first thing to confirm at the plan gate is row E1: Phase 2 is planned on `main`, beside the
0.5 line, and the 0.5 line is left alone. If the plan should sit on the 0.5 line instead, most of
section B changes.

## A. Phase 1 rules against Phase 2

`docs/SPEC.md` and `docs/DECISIONS.md` are not edited. These rows say how each rule applies now.

| ID | Phase 1 says | Phase 2 treatment | Recorded in |
|---|---|---|---|
| A1 | Memory and laptop hand-off are out | In scope (handoff section 4) | ADR 0001 |
| A2 | Voice, wake word, accounts, analytics and root features are out | Still out | ADR 0001 |
| A3 | No network call except the three provider hosts | The device bridge, worker protocol and laptop transport may use the local network and an optional mesh, always over TLS. Model hosts stay the same three. The chat path keeps the old rule; the manifest keeps cleartext traffic off | ADR 0001 |
| A4 | Nothing installs to a phone: no `adb`, no `installDebug`, no connected tests | Holds for `app/` and its tests. `mobile/devicebridge/`, `swarm-worker/` and `laptop/` may use them for debug builds | ADR 0002 |
| A5 | Keys encrypted with the Keystore; never logged, shown or sent elsewhere; no HTTP logging; no backup; tests use no real keys or hosts | Unchanged. The tester does call a real host with a real key, but it lives in `tester/`, is not a unit test, and `app/src/test` keeps its rule | ADR 0001, ADR 0012 |
| A6 | Key alias `geeg_keys_v1` protects API keys | Untouched. The device identity key is a new, separate Keystore entry (ECDSA P-256) | ADR 0008 |
| A7 | One Gradle module, `app` | The bridge is a new library module, `:mobile:devicebridge`, with its own screen, service and storage. It reaches a phone inside a small separate host app, `mobile/bridgehost` (package id `app.geeg.bridge`). Adding it to `:app` is one Gradle line, done later under its own ADR. No Phase 1 Kotlin file changes either way, and a test checks that chat packages never import the bridge | ADR 0011 |
| A8 | The chat router falls back to the next provider | Kept, for phone chat only. The laptop agent runtime has no fallback: a missing model fails with a clear error | ADR 0009 |
| A9 | Each change ends with `gradlew testDebugUnitTest` green and one commit | Kept for `app/` and `mobile/devicebridge/`. `laptop/` uses `cargo test` and the UI tests; `tester/` uses `pytest`. This plan commit is documents only, and the tests were not run for it | `docs/TEST_PLAN.md` |
| A10 | Phone UI: dark, warm palette, serif answers | Kept on the phone. The laptop UI follows handoff section 12 (dense, system fonts, neutral). It takes the phone's clay colour `#D97757` as its one accent. Owner may overrule | `docs/ARCHITECTURE.md` |
| A11 | Daily spend cap per provider on the phone | Kept on the phone. The tester has its own cap: 1.00 USD per run, no daily cap. The laptop runtime gets a per-task budget plus a daily cap per provider, default 1.00 USD; going over needs approval | ADR 0009, ADR 0012 |
| A12 | `openai-java` pinned to 4.119.0; Kotlin provider clients | Pin kept. The Kotlin clients cannot run inside the Rust core, so the laptop uses Anthropic's own Rust SDK (listed as beta) for Claude, behind one adapter. It starts with Claude only; other providers are added at Gate 5 after their SDKs are checked | ADR 0009 |

## B. The handoff against what already exists

| ID | Conflict | Treatment | Recorded in |
|---|---|---|---|
| B1 | Handoff section 2 says the app has no memory and no voice. True on `main`. The unmerged 0.5 line, and the build installed on the N30, have both | Phase 2 builds on `main`. The 0.5 line is left as it is and is not merged by this work | ADR 0005 |
| B2 | 0.5 line: the phone's memory database is the only writer and the laptop keeps a read copy. Handoff: the laptop app has memory | These are two memories. The phone's personal memory stays phone-owned and outside Phase 2. The laptop's memory is about agent runs and is laptop-owned. Phase 2 does not sync or merge them | ADR 0006 |
| B3 | 0.5 line: the N30 holds approvals. Handoff: the laptop owns approvals and the N30 can approve or deny | The laptop stores the one approval record. Either screen may answer; the first answer wins; both show it | ADR 0010 |
| B4 | 0.5 line: models run locally, open source only. Handoff: the laptop runtime calls the paid provider APIs | Follow the handoff. The local model servers in `C:\Geeg` are not used and not disturbed. Owner may overrule (see row E7) | ADR 0005, ADR 0009 |
| B5 | The eight phones already serve the live farm in `C:\Geeg`. The handoff makes them Phase 2 workers | Development uses the simulator first. The first real worker, at Gate 4, is one phone the owner names. The farm keeps the others until the owner moves them | ADR 0005 |
| B6 | The N30 runs the 0.5 app as `app.geeg`, and that app holds the master memory. Gate 3 installs a build with the device bridge | A build from `main` can never be installed over it: it would be a downgrade, and uninstalling first wipes the data. The bridge arrives as its own app, `app.geeg.bridge`, beside it. Nothing is installed on the N30 until the owner confirms. Blocking at Gate 3 | ADR 0011 |
| B7 | 0.5 line: the phone calls the laptop over plain HTTP on port 8770 with a bearer token. Handoff: TLS, paired identity, WebSocket | Kept from 0.5: the phone opens the connection and the laptop never calls a phone. New: its own listener on its own port, with TLS and the paired identity. Port 8770 and that token are not reused | ADR 0008 |
| B8 | Pull request #7 adds a Discord laptop panel | Not merged, not used. Discord is an outside host, which the Phase 2 network rule does not allow | ADR 0005 |
| B9 | The 0.5 line has voice and a wake word (pull request #9) | Voice stays out of Phase 2. The pull request is left open | ADR 0001 |
| B10 | Pull requests #1 and #9 each carry the whole 0.5 line; #7 goes into a 0.5 branch. The 0.5 line already uses the folder `laptop/` | Phase 2 does not merge, close or rebase any of them. So that a later merge has no file collisions, Phase 2 never creates `laptop/swarm`, `laptop/geeg-hub`, `evalloop/`, `llama/` or `tools/`; its app lives in `laptop/src-tauri` and `laptop/src` | ADR 0005 |
| B11 | The 0.5 line's `AGENTS.md` has house rules that `main` lacks | Listed one by one in section E | Section E |
| B12 | 4.7 GB of memory was free with the live system up | The laptop app and tester get a memory budget; the tester process starts only for a run | `docs/ARCHITECTURE.md` |
| B13 | Rust, Node.js and the Microsoft C++ build tools are not installed. Python is 3.15.2 only. Drive C: has 27.7 GB free | Installing them is the first task of Gate 2, after a disk check. The build-tools installer needs the owner at the keyboard. The tester gets its own Python environment at Gate 6 if its packages lack 3.15 builds | `docs/FIRST_SLICE.md`, task T1 |
| B14 | The 0.5 line already has something called the "laptop app" | The new app is named "Geeg Harness" (identifier `app.geeg.harness`). Its data lives in its own app data folder, never in `C:\Geeg`. Its device listener defaults to port 47611, which nothing on this laptop uses, and the port can be changed | ADR 0003 |
| B15 | The handoff's worker is a new program in Termux. Each worker phone already runs Termux with the 0.5 line's own worker agent and a model server, both started at boot by root scripts | The Phase 2 worker lives in its own folder in Termux. It does not read, change, start or stop the 0.5 agent, its files or the phone's model server, and it needs no root. The two share the phone's memory; how much is left for Phase 2 tasks is measured at Gate 4 | ADR 0004 |
| B16 | The handoff allows three model hosts and no third-party gateway. The 0.5 code can also send work to Groq, OpenRouter and Google Gemini | Phase 2 code calls only the three official hosts and reuses nothing from the 0.5 relay. The 0.5 system is left as it is | ADR 0001 |
| B17 | The handoff describes the phones through Android 14. One worker phone, P4, runs Android 9 by its own record, and the other phones' versions were not checked | The worker reads each phone's Android version into its manifest and assumes none. How Shizuku is started on Android 9 was not checked; it is a Gate 4 task, and Shizuku stays optional | ADR 0004 |
| B18 | The handoff calls this work "Phase 2". The 0.5 roadmap already has a "Phase 2" (the main model on the phone), and its phases run to 23 | In these documents "Phase 2" means the handoff's work, as the handoff uses the name. The 0.5 roadmap is not renumbered. The owner may pick another name at the plan gate | This row |
| B19 | The handoff plans the worker phones as if nothing else planned them. The 0.5 line has its own worker plan, partly built: the phones do reasoning and coding with their local models, and every program that uses a phone takes a lease from one shared gate, at most three phones at a time | The Phase 2 worker stays a separate program (row B15), and the scheduler keeps the same limit of three (row E3). Open for Gate 4: whether a Phase 2 task on a real phone must take the farm's gate lease, which writes in `C:\Geeg`. The owner is asked before any real phone is used | ADR 0004 |

## C. The handoff against checked facts

| ID | Conflict | Treatment | Recorded in |
|---|---|---|---|
| C1 | Handoff section 13 lists Tauri plugins for sql, keychain, tray, fs, shell and http. There is no official keychain plugin (the two community ones were last updated in 2024). Tray is a feature of Tauri itself. The sql plugin runs from the web view and has no SQLCipher | The Rust core uses `rusqlite` with SQLCipher and calls Windows DPAPI directly. Tray uses Tauri's own feature. The web view gets only dialog, notification and global-shortcut; files, shell and network stay in the Rust core | ADR 0003, ADR 0007 |
| C2 | Handoff pins Tauri 2.12.x. Current stable is 2.13.1 | Follow the handoff: crate 2.12.7, CLI 2.12.6, API package 2.12.5 | ADR 0003 |
| C3 | SQLCipher needs a key, and the handoff forbids password prompts | The database key is random, protected by DPAPI and kept beside the database. A plain copy of the database is therefore readable only by this Windows account; export writes a separate file | ADR 0007 |
| C4 | A reference project verifies files with XXH64, a fast checksum | Geeg artifacts are named by their hash, so they use SHA-256 | ADR 0007 |
| C5 | Handoff section 11 says to borrow "sealed task envelopes and receipt chains". Section 5 says not to build signed envelopes | Borrow the shape only: every envelope is answered by a receipt written to the audit log. No signatures | `docs/PRIOR_ART.md` |
| C6 | Some patterns the handoff credits to a reference project were not found on the pages read | `docs/PRIOR_ART.md` marks each one "not verified on the page" | `docs/PRIOR_ART.md` |

## D. Inside the handoff

| ID | Conflict | Treatment | Recorded in |
|---|---|---|---|
| D1 | Section 21 says all of it belongs in section 10 | Done in `docs/ARCHITECT_HANDOFF.md`: it is now 10.1 to 10.14 and the closing section is 21. No other words changed | That file |
| D2 | Section 10.4 lists 19 scenario types. Section 10.14 asks for 20 | The twentieth is "laptop restarts in the middle of a run", which section 10's "crash recovery" and Gate 7's restart test both need | `docs/HARNESS_PLAN.md` |
| D3 | Trust tier has two values in one place and three in another | Three: personal, worker, untrusted. An untrusted device is seen but not paired, or was unpaired; it gets no tasks | `docs/PROTOCOL.md` |
| D4 | The budget check is to be enforced "in the eval bridge" (Rust), but the Claude calls are made in the Python tester | The Rust eval bridge keeps the budget ledger. Before each call the tester asks it to reserve the worst-case cost, and reports the real cost after. The bridge refuses, and writes a budget-exceeded event, when the 1.00 USD cap would be passed | ADR 0012 |
| D5 | The tester may reach only `api.anthropic.com`, but native sandboxing is not to be built | The tester's HTTP client refuses any other host, and the simulator passes messages in memory with no sockets. This is a guard inside the program, not a sandbox | ADR 0012 |
| D6 | The optimizer uses the most expensive model (8 USD in, 40 USD out per million tokens) under a 1.00 USD cap | The optimizer pass gets its own token limit inside the cap | `docs/HARNESS_PLAN.md` |
| D7 | Section 18 says to use subagents. Section 17 says not to delegate architecture, security or protocol decisions | Helpers gathered facts only. Every decision in these documents was made by the architect | This file |

## E. House rules of the 0.5 line

The 0.5 line's `AGENTS.md` sets rules for anyone working on this laptop and these phones. It is
not on `main`, and the handoff does not mention it. While the 0.5 system is installed here, Phase
2 work can break it, so each rule is answered.

| ID | 0.5 house rule | Treatment | Recorded in |
|---|---|---|---|
| E1 | There is one plan, `docs/FINISH_PLAN.md`, and no work is started on the side | The handoff says it is the plan, and Phase 2 follows the handoff. This is the first thing for the owner to confirm at the plan gate | ADR 0005 |
| E2 | Every Gradle build or test run is a heavy job: it takes the laptop's heavy-job lock, holds it for about ten minutes, and stops the Gradle daemon afterwards. The laptop's record counts eight sudden power cuts on 2026-12-16 and says they led to this rule | Phase 2 builds (Gradle, Cargo, npm) and tester runs follow it, through one wrapper script. Following it writes a lock file, and a wait marker while a job queues, in `C:\Geeg`, which this work was told not to change, so the owner was asked at the plan gate and said to go ahead on 2026-12-18 | `docs/TEST_PLAN.md` |
| E3 | Phones start in waves of at most three, 20 seconds apart, with one of P1, P2 and P4 per wave, and charge held between 40 and 80 percent | The scheduler has the same power policy. It is on by default for real phones and set per scenario in the simulator | ADR 0004 |
| E4 | Nothing personal goes to a worker phone or to a free cloud model, and a test enforces it | Every task envelope is marked `personal` or `work`. A device of the worker tier receives `work` only, and one test enforces it | ADR 0004 |
| E5 | Only the N30's own work thread uses the N30 over `adb`. Installs go through an install gate, with a backup under 12 hours old and passing tests | Phase 2 does not touch the N30 until the owner says so (row B6) | ADR 0011 |
| E6 | The owner's yes is needed for sends, payments, deletes, model changes and downloads, merging into `main`, and anything that leaves home | These are side-effect approvals in the new app. Phase 2 does not push or merge into `main` without a yes | ADR 0010 |
| E7 | Free and local by default; Claude only through the owner's plan, capped | The handoff's runtime uses the paid provider APIs. Follow the handoff (row B4). Owner may overrule | ADR 0009 |
| E8 | Never run `clean`. Do not start a second `adb` server | Adopted. Phase 2 uses the same `adb` program the farm uses | `docs/TEST_PLAN.md` |

## ADR index

| ADR | Subject |
|---|---|
| 0001 | Phase 2 scope |
| 0002 | Where the no-adb rule applies |
| 0003 | Laptop stack |
| 0004 | Swarm architecture |
| 0005 | Existing work (the 0.5 line, `C:\Geeg`, open pull requests) is left untouched |
| 0006 | Two memories: the phone's and the laptop's |
| 0007 | Storage and the database key (and artifact hashes) |
| 0008 | Transport and pairing |
| 0009 | Models, spend and the laptop's provider client |
| 0010 | Approvals (one record, two screens) |
| 0011 | The device bridge module, its host app, and installing it on the N30 beside the 0.5 build |
| 0012 | The tester's budget guard and isolation |
| 0013 | Decisions made while building Gate 2, and the defects left for later |
