# Geeg: project inventory (Gate 0)

Written 2026-12-18 for Phase 2 planning. It records what exists today, so the Phase 2 plan builds
on facts. Everything here was read, not changed. Where something was counted but not run, or not
checked at all, the text says so.

## 1. Summary

- The `main` branch holds one thing: the Phase 1 Android chat app. It is small (37 Kotlin source
  files, 1,977 lines) and matches `docs/SPEC.md` in structure.
- None of the Phase 2 folders exist yet: `laptop/`, `mobile/devicebridge/`, `swarm-worker/`,
  `tester/`, `protocol/` and `scripts/` are all new work.
- A second, much larger body of work exists outside `main`, and the handoff does not mention it:
  the unmerged "0.5" line, about 700 commits on `claude/*` branches. It already has memory, voice,
  a laptop hub, a swarm coordinator and an evaluation loop, and it is running today: on this
  laptop (in `C:\Geeg`), on the N30 and on the eight phones. It overlaps most of Phase 2.
  `CONFLICT_MAP.md` lists each overlap and how the plan treats it.
- The laptop is missing the tools the laptop app needs: Rust, Node.js and the Microsoft C++ build
  tools are not installed. Installing them is the first task of Gate 2.
- The Phase 1 tests were counted (142), not run, in this pass. Running them is the first task of
  the first slice, so there is a known-good baseline before any Phase 2 file is added.

## 2. Where things live

| Place | What it is | Git | Used how in this pass |
|---|---|---|---|
| `github.com/cfgeronimo/Geeg` | The repository | yes | Source of truth |
| `C:\Geeg-github` | Clone of the repository. Phase 2 work happens here, on branch `phase2/plan` | yes | Read and written (documents only) |
| `C:\Geeg-github-v05` | A read-only worktree of the clone at pull request #9's head (`41f7549`), holding the 0.5 line | yes | Read only |
| `C:\Geeg` | The running copy of the 0.5 line: its laptop services, phone farm and data | no | Top level listed, nothing opened for writing |

`C:\Geeg` holds key and token files. They were not opened and must never be copied into the
repository.

## 3. The Phase 1 app on `main` (commit `00de91b`)

### 3.1 Build

| Item | Value |
|---|---|
| Kotlin / Android Gradle Plugin / Gradle / JDK | 2.0.21 / 8.7.3 / 8.10.2 (wrapper) / 17 |
| compileSdk, targetSdk / minSdk | 35 / 26 |
| Compose BOM | 2024.12.01 |
| `anthropic-java` / `openai-java` | 3.21.0 / 4.119.0 (pinned, see `docs/DECISIONS.md`) |
| Robolectric | 4.14.1 |
| Gradle settings | one module `:app`, root project `Geeg`, `-Xmx3g`, build cache on, non-transitive R classes |
| Dependency wiring | by hand in `AppContainer` (no Hilt) |

### 3.2 Source, by package (`app/src/main/java/app/geeg`)

| Package | Files | Lines | What is in it |
|---|---|---|---|
| (root) | 4 | 84 | `AppContainer`, `AppInfo`, `GeegApplication`, `MainActivity` |
| `keys` | 4 | 148 | `ApiKey`, `ApiKeyStore`, `KeystoreCipher`, `SecretCipher` |
| `providers` | 9 | 295 | `ChatClient`, `ClaudeClient`, `ChatGptClient`, `DeepSeekClient`, `OpenAiSdk`, `Provider`, `ProviderResult`, `ChatMessage`, `CallDefaults` |
| `router` | 5 | 208 | `ModelRouter`, `TaskClassifier`, `TaskKind`, `RouteResult`, `RouterSources` |
| `settings` | 3 | 113 | `Defaults`, `ProviderSettings`, `SettingsStore` |
| `spend` | 4 | 142 | `Pricing`, `SpendGuard`, `SpendStore`, `Usd` |
| `ui` | 8 | 987 | `GeegApp` (two screens: chat and settings), chat screen, view models, theme. `ChatScreen.kt` alone is 482 lines |
| Total | 37 | 1,977 | |

### 3.3 Key handling as built

- `KeystoreCipher`: Android Keystore, AES-GCM, 256-bit key, 12-byte IV, 128-bit tag.
- `ApiKeyStore`: ciphertext and IV in the SharedPreferences file `geeg_keys`.
- Manifest: the only permission is `INTERNET`; `allowBackup="false"`;
  `res/xml/data_extraction_rules.xml` is present.
- These match the Phase 1 hard rules. Phase 2 does not touch them.

### 3.4 Tests (`app/src/test/java/app/geeg`)

21 files: 18 with tests and 3 helpers (`FakeCipher`, `MutableClock`, `TestDataStore`). 142 `@Test`
annotations were counted. They were not run in this pass.

| Area | Test files | `@Test` count |
|---|---|---|
| keys | `ApiKeyStoreTest`, `ApiKeyTest` | 12 |
| providers | `ChatClientContractTest`, `ClaudeClientTest`, `ChatGptClientTest`, `DeepSeekClientTest` | 20 |
| router | `ModelRouterTest`, `TaskClassifierTest`, `RouterEndToEndTest` | 31 |
| settings | `SettingsStoreTest` | 7 |
| spend | `PricingTest`, `SpendGuardTest`, `SpendStoreTest`, `UsdTest` | 36 |
| ui | `ChatScreenTest`, `ChatViewModelTest`, `GeegAppTest` | 35 |
| app | `AppInfoTest` | 1 |

Finding: `ui/settings/SettingsScreen.kt` is 45 lines and there is no test file under `ui/settings`,
while `docs/SPEC.md` asks for a full settings screen and a test that saving a key shows "Key saved".
So the Settings screen on `main` looks partial. Any finished version is in the 0.5 line (section
5); nothing after `00de91b` has been merged into `main`.

### 3.5 Other tracked files

20 files that are not Kotlin: the Gradle build files and wrapper, the manifest, six resource files,
`docs/SPEC.md`, `docs/DECISIONS.md`, `.gitignore`, `.gitattributes`. In total `main` tracks 78 files.

Not on `main`: a `README.md`, an `AGENTS.md`, and any `.github` folder (so no automated checks run
on GitHub).

## 4. Open pull requests

| Number | Title | Into | Size | What it is |
|---|---|---|---|---|
| 1 | Build the Settings screen | `main` | 667 commits, 974 files, +146,225 lines | The whole 0.5 line. The title is out of date |
| 7 | Geeg on Discord (laptop panel, device logs, reports, steering) | another 0.5 branch, not `main` | 196 commits, 248 files, +35,924 lines | Discord control of the 0.5 laptop app |
| 9 | Implement Geeg voice assistant core features and infrastructure | `main` | 671 commits, 972 files, +146,400 lines | The whole 0.5 line plus voice |

Nine pull requests exist. The other six were merged into 0.5 branches, never into `main`. None of
the three open ones can be reviewed as a small change. There are 16 `claude/*` branches; the
furthest is 709 commits ahead of `main`. The tag `v0.5-beta` marks commit `79481b9`.

## 5. The 0.5 line (`C:\Geeg-github-v05`)

Work that goes beyond the Phase 1 spec and is not merged. Its documents were read:

| File | What it sets out |
|---|---|
| `AGENTS.md` | Rules for anyone building Geeg. Describes three parts: the N30 master phone, a laptop hub, and the phone farm. Says not to run `clean`, and to build farm packages only when `app/` or `llama/` changed |
| `docs/MIND_SPEC.md` | A "mind" on the phone: base knowledge, a slowly changing personality, organised memory. Each part has its own switch, off by default |
| `docs/MEMORY_SYNC.md` | The phone's memory database is the only writer. The laptop keeps a read copy. The phone calls the laptop at `POST /mind/sync` with a bearer token; the laptop never calls the phone |
| `docs/BASE_MEMORY.md` | A starter pack of knowledge loaded into the phone's memory database |
| `docs/devices/N30.md` | The N30's record: it is the master phone, it is rooted, and it runs a local model with speech in and out |
| `docs/NEXT_STEPS.md` | The 0.5 roadmap: talk to Geeg on the N30, which remembers and runs at home; big jobs go to the home swarm |

By top-level folder, the 0.5 tree at pull request #9's head has 413 files in `evalloop/`, 272 in
`laptop/` (`laptop/geeg-hub` and `laptop/swarm`, both Python), 230 in `app/`, 64 in `docs/`, 26 in
`tools/` and 4 in `llama/`. It also changes `docs/SPEC.md` (233 lines against 193 on `main`) and
`docs/DECISIONS.md` (180 against 57). It uses the folder name `laptop/`, which the handoff also
wants; `CONFLICT_MAP.md` says how the two stay apart.

A file-by-file inventory of this line's source is not in this document yet. A separate read-only
pass over it was still running when this section was written.

## 6. The live system in `C:\Geeg`

This is where the 0.5 line runs. It is not a git repository. Its top level was listed, nothing
more. It holds the coordinator's and the laptop app's process files and databases, farm builds
named by commit, logs and backups for eight phones, a Discord bridge, and local model servers. It
was running during this pass. Its phones are rooted. Its house rules, in the 0.5 line's
`AGENTS.md`, govern heavy jobs on this laptop and power use on the phones; `CONFLICT_MAP.md`
section E lists them.

It matters to Phase 2 for three reasons. It already drives the eight phones the handoff calls
"worker phones". It uses memory on this laptop (4.7 GB of 15.9 GB was free during the check). And
it listens on local ports the new app must not take.

A partial reading of the 0.5 code adds four facts. Each was checked in the 0.5 branch's files, not
on a phone.

- Each worker phone already runs Termux, Termux:Boot, the 0.5 line's own worker agent, and a model
  server on port 8092. The agent and the model server are started at boot by Magisk scripts, so
  they depend on root.
- One worker phone, P4, runs Android 9 by its own record. The other phones' versions were not
  checked.
- The 0.5 code can send work to three hosted model services that Phase 2 code may not call: Groq,
  OpenRouter and Google Gemini (`CONFLICT_MAP.md`, row B16). Whether keys for them are set on this
  laptop was not checked.
- The 0.5 code uses local ports that the running system did not show during the check. Port 8779
  serves its test sandbox and the Discord bridge's lock. The partial inventory also names 8790
  and 19021 to 19028, which were not checked. The new app's default port, 47611, is none of them.

## 7. This laptop

| Item | State on 2026-12-18 |
|---|---|
| Windows | 11 Home, build 26300 |
| Memory | 15.9 GB total, 4.7 GB free while the live system ran |
| Installed | git 2.56.0, GitHub CLI 2.106.1, JDK 17, Python 3.15.2 (through the `py` launcher only), Tailscale 1.104.7, WebView2 runtime 159, Android SDK with `adb` at `C:\Android\sdk\platform-tools` (not on PATH) |
| Not installed | Rust (`rustc`, `cargo`, `rustup`), Node.js, Microsoft C++ build tools, Docker, `uv` |

Docker is absent, so the optional Docker shell backend will report "not installed", which the
handoff allows.

Three more limits matter for Gate 2. The `java` on PATH is Java 8, so builds must set `JAVA_HOME`
to the JDK 17 folder. Drive C: had 27.7 GB free, and Rust, the C++ build tools, Node packages and
a Tauri build folder together need several gigabytes. And `.gitignore` does not yet cover Rust
`target/`, `node_modules/`, Python environments, SQLite files or evaluation traces.

## 8. Not verified in this pass

- The Phase 1 tests were not run. Under the 0.5 line's house rule every Gradle run is a heavy job
  that must take the laptop's heavy-job lock; the farm was live and about 4 GB of memory was free.
  Running them is the first task of the first slice.
- Pull requests #1, #7 and #9 were measured (commits, files, lines) and their folders listed.
  Their code was not read line by line.
- The 0.5 line's source code (documents only so far).
- `C:\Geeg` below its top level.
- The N30's Android version. The handoff says Android 14; the laptop reads it from the phone's
  capability manifest at pairing instead of assuming it.
