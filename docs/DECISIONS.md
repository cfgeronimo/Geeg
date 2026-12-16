# Decisions

## 2026-12-12 — Spend: one price per direction, rounded up

- Prices and money are whole micro-dollars in a `Long`. A call's cost is rounded up to the next
  micro-dollar, and totals stop at `Long.MAX_VALUE` instead of overflowing.
- The spec has one input and one output price per provider. DeepSeek bills peak and off-peak rates
  and a lower cached-input rate; the default uses the peak, cache-miss price, so the counter may
  read a little higher than the real bill, never lower. The same holds for cached input on the
  other providers.
- A cap or price typed in Settings is valid only as a plain amount with at most six decimals and
  nine digits before the point (`Usd.parseMicros`); blank is invalid.

## 2026-12-12 — Provider clients: SDK versions and small choices

- `openai-java` is pinned to 4.119.0 (released 2026-12-05), not the newest 5.2.0. The 5.x line is
  built with Kotlin 2.4 and its Kotlin standard library cannot be read by the Kotlin 2.0.21
  compiler the spec fixes, so the app does not compile with it. Move to 5.x together with a Kotlin
  upgrade. `anthropic-java` is the current 3.21.0.
- ChatGPT uses the Responses API, which the SDK's README names as the primary way to get text,
  with `store=false` because the whole conversation is sent on every call. DeepSeek uses Chat
  Completions with `max_tokens`, as its own docs describe.
- A new SDK client is built for each call and closed afterwards, so no client object holding a key
  stays in memory. The SDK's own logging is switched off in code and its retries are set to 1.
- `anthropic-java` 3.21.0 sends the API key as `Authorization: Bearer …`, not `x-api-key`. The app
  leaves this to the SDK; the test checks what the SDK really sends.
- An answer that cannot be read (not JSON, or required fields missing) is reported as `SERVER`;
  HTTP 403 as `AUTH`; any other 4xx as `BAD_REQUEST`. A missing `usage` block counts as 0 tokens.
- `Success.model` is the model id the call asked for, the same id the settings show.

## 2026-12-12 — Router: classifier limits and small choices

- The spec's "long paste" next to a word like summarise or extract is taken as a latest message of
  at least 1,500 characters, or a whole conversation over 6,000 characters (so "now summarise
  that" after a big paste still goes to DeepSeek). A latest message over 6,000 characters is bulk
  reading whatever it says. Both numbers are constants in `TaskClassifier`.
- A short "summarise …" with no long text is a quick question and goes to ChatGPT.
- `NeedsKey` is returned only when all three providers have no key; a provider with no key is
  reported as `NO_KEY` even if its cap is also reached.
- `Provider` got a `displayName` for the plain messages ("Claude has no API key").

## 2026-12-12 — Chat screen and app wiring: small choices

- Navigation is one saved state value (chat or Settings) in `GeegApp`, with the system back button
  handled; two screens do not need a navigation library. The chat's ViewModel belongs to the
  Activity, so the conversation is still there after a visit to Settings.
- A message that got no answer (no key, all providers failed, stopped, or an app error) is followed
  by one problem row with Retry; it is always the last row. Sending a new message instead removes
  that row and keeps the unanswered message, so a provider can then see two user turns in a row.
- Pressing stop leaves a "Stopped before an answer arrived" row with Retry.
- The caption under an answer lists every provider passed over before the one that answered,
  including those skipped for a missing key or a reached cap.
- The top bar total is all three providers together, rounded down to whole cents; a total above
  zero and under one cent shows as "<$0.01".
- The text being typed lives in the screen (saved across rotation), not in the ViewModel.
- The ViewModel talks to the router through the one-method `ChatRouter` interface, so tests can
  give it a fake.

## 2026-12-14 — Settings screen: small choices

- A typed key is kept in plain `remember` state (not `rememberSaveable`), so it never goes into the
  saved-instance bundle; rotating the phone clears a key that was typed but not saved.
- Field labels carry the provider name ("Claude API key", "DeepSeek daily cap (USD)") so screen
  readers and tests can tell the three cards apart.
- `FLAG_SECURE` is set by `SettingsRoute` while it is shown and cleared when it leaves.
- "Reset today" is disabled while nothing has been spent today.

## 2026-12-14 — Phase 2: on-phone main model

- `Provider` gained `ON_PHONE` and `LAPTOP`. The phone needs no key; the laptop's "key" is the Geeg
  hub token, kept in the same encrypted store. Local models cost 0 per token.
- `ModelRouter` takes a `RoutePolicy`. `CloudOnly` keeps phase 1's order (its tests are unchanged);
  the app uses `PhoneFirst`: quick work → phone, laptop, ChatGPT, Claude, DeepSeek; planning/writing/code
  → laptop, Claude, ChatGPT, DeepSeek, phone; bulk reading → laptop, DeepSeek, Claude, ChatGPT, phone.
- A local model that is not set up or not reachable fails as `UNAVAILABLE` and is shown as
  "skipped (not available)". `NeedsKey` now means: no cloud key, and no local model set up.
- The laptop is only tried when the phone is on Wi-Fi (connect timeout 3 s). The phone cannot tell
  *which* Wi-Fi without location permission, so on another Wi-Fi it may knock on 192.168.1.7; the hub
  token is the protection. Cleartext HTTP is allowed to 192.168.1.7 only.
- Commands: only the local models get the command prompt, and only their answers are read for a
  `CMD` line, so a cloud answer can never run anything. The phone sends the command to the hub, which
  maps it to a fixed argument list and never uses a shell. Characters that cmd.exe treats as syntax
  are refused (`&` becomes "and").
- On-phone inference: llama.cpp release b13298, built from source by CMake for arm64 with
  dot-product/fp16, CPU only, 4 threads, 4,096-token context, answers up to 512 tokens. The chat
  template comes from the model file, with ChatML as the fallback. `<think>` blocks are removed.
- Model files are copied by adb into the app's external files folder (`.../Android/data/app.geeg/files/models`)
  instead of being downloaded on the phone. Settings shows which are there and picks one.

## 2026-12-15 — Plan decisions from cfg's main chat (not built yet)

- Cloud models only on request ("ask Claude …", "use ChatGPT", until "back to local"). Phase 2's
  automatic cloud step-up is to be replaced: away from home, phone model only.
- Laptop models fit a 6 GB GPU + 16 GB RAM: Huihui Qwen3.5 9B abliterated and Gemma 4 12B abliterated, both Q4_K_M.
- The laptop llama-server uses port 8091 (8081 is qBittorrent).
- Memory lives on the phone only (SQLite + FTS5 + sqlite-vec). Health and money details are kept out unless asked.
- Command tiers A/B/C. Tier C (calls, texts, mail, deletes, money, installs) always asks, even for learned habits.

## 2026-12-15 — Copying a model file onto the phone

- Under `Android/data`, an app can only open folders it owns. A folder that adb creates belongs to
  adb's user (uid 2000), so Geeg could not see a model copied that way. Geeg now creates its
  `models` folder when it starts. A file copied with adb still belongs to uid 2000, so every copy ends with
  (root): `chown -R <geeg uid>:<gid of files/> .../Android/data/app.geeg/files/models && restorecon -R .../app.geeg`.

## 2026-12-15 — Phase 12 first version: live voice call

- Speech: sherpa-onnx (Android AAR, v1.13.8, fetched into `third_party/` by Gradle, not in git):
  streaming Zipformer English 2023-06-26 (int8) for words, Silero VAD for "cfg started talking", and
  Kokoro (preferred) or Piper lessac for the voice. The files go in `<app files>/call/`, and Geeg
  creates the subfolders itself.
- Audio uses the call path (`VOICE_COMMUNICATION` mic, `MODE_IN_COMMUNICATION`, speakerphone) with the
  phone's echo canceller, so cfg can talk over Geeg. Barge-in = VAD speech start while Geeg thinks or
  speaks: stop audio, cancel the model, keep only what was actually said.
- The answer streams from the phone model (new JNI `chatStream`), cut into sentences (or at commas after
  8 words) and spoken one by one. A `CMD` answer is never read out; it runs and the outcome is spoken.
- Turn end: 0.8 s of silence after speech (recognizer endpoint rule). Call answers are capped at 200
  tokens and told to be 1–3 spoken sentences.
- First version runs while the call screen is open (screen kept on), not in a background service yet.

## 2026-12-15 — Master roadmap for the worker swarm

- One merged plan in `ROADMAP.md` ("Master roadmap …"), new phases 16–23; nothing earlier removed.
- Workers run llama.cpp `llama-server` as a binary started by a Magisk `service.d` script, not a
  Kotlin app: the OnePlus 5/5T are on Android 9/10, and a binary is easy to undo (no system changes).
- The coordinator grows out of `laptop/geeg-hub` (stdlib Python + SQLite), not a new server.
- Geeg Desktop reuses Open WebUI (or LibreChat) for chat and prompts and LiteLLM for providers;
  only the Task, Worker and Library pages are ours.
- Worker models by RAM: 4 GB → Qwen3.5 2B Q4_K_M; 6 GB → 2B Q8_0 or 4B IQ4_XS/Q3_K_M; 8 GB → 4B
  Q4_K_M; 0.8B Q8_0 as a checker everywhere. Laptop: 9B Q4_K_M (GPU) and 27B Q3_K_M (GPU+RAM).
  Gemma 4 26B skipped (does not fit 16 GB RAM).
- Every phone gets a boot-image backup before its first root change; the laptop keeps the last good
  Geeg APK for a one-command rollback.

## 2026-12-15 — Worker tuning and no model splitting across phones

- Workers are tuned by `laptop/swarm/tune.py` + a second `service.d` script (`geeg-tune.sh`), never
  by uninstalling or flashing: apps are disabled with `pm disable-user`, every change has a line in
  the phone's `undo.sh` (copy on the laptop). Thermal throttling and battery protection stay on.
- Play services, Play Store, location and the owner's own apps stay enabled: Pokémon GO and its
  helpers on every worker need them.
- mmap stays (no-mmap measured the same); mlock only where > 1 GB stays free after load.
- llama.cpp RPC split was measured and rejected for daily use: splitting by layers is never faster
  than the slowest phone, and Wi-Fi halves it. One task per phone; 9B/27B run on the laptop.
  distributed-llama (tensor parallel) is the only candidate worth a later look.
## 2026-12-15 — Conversation and project memory (cfg's 13:32 spec, `app.geeg.mind`)

- Two new Settings switches, both off by default: "Smart conversation" (one shared persona plus a short
  "keep in mind" context) and "Projects and memory" (projects, tasks, decisions, "where were we").
- Project requests are answered by code from SQLite on the phone (`geeg_projects.db`), not by the
  model: exact, instant, and nothing invented. Labelled "Geeg memory (on phone)". Anything code does not
  recognise goes on to the phone tools and the model as before.
- The persona prompt keeps the command list first and unchanged; the context (matching notes, current
  project and open tasks, older requests) goes in a second system message, so the phone's cached prompt
  start stays valid. Same rules for chat and the voice call.
- Still phone-only, no cloud escalation; permissions stay in code (tier C confirms unchanged).

## 2026-12-15 — Conversational voice call (cfg: "still feels like chat")

- Geeg greets when the call opens; if no words are ready after 1.3 s it says a short filler
  ("Mm, one sec.") that is not saved as part of the answer; the first spoken piece may be cut at a comma
  after 4 words. "Bye" / "hang up" / "talk later" ends the call with "Okay, talk soon."
- Call prompt rewritten as phone talk: react first, chat back, sometimes one follow-up question, never
  "How can I help".
- Calls use project memory and the phone tools, rule table only (instant); model-picked tools stay in
  the chat because they take ~30 s on the N30. Tier C still asks first.
- A microphone foreground service plus a partial wake lock keeps the call going with the screen off.

## 2026-12-15 — Step 2 of NEXT_STEPS: memory database, tool log, time limits

- `geeg_memory.db` (app.geeg.mind.SqliteMemory): sorted archive (fact, preference, person, script,
  doc, event, note), rule-sorted, importance by category, use counts; ranked keyword search
  (overlap → importance → uses → recency, after Generative Agents); "core memory" (top facts, people,
  preferences about cfg) always in the context line when Smart conversation is on (after Letta).
  Existing notes are copied in on first open and stay where they were; new notes are filed in both.
- Every tool run is logged to files/tool_log.tsv (time, tool, ok/failed, ms; no arguments, newest
  500) and stopped after 20 s.
- Also in this build (switch "Smart conversation"): step 3's playbook base line and one keyword-picked
  workflow section, and conversation cues (time of day, call/chat, brief, open question, today's small
  talk), all in the second system message.
