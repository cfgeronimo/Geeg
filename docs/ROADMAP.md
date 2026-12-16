# Geeg roadmap (after phase 1)

Phase 1 (text chat + model router + Settings) comes first and is not replaced by anything here.
Nothing below is built yet. Figures marked *estimate* are guesses to check on the N30, not measurements.

## Rules for every phase

- **Easy to remove.** Each phase lives in its own package (`app.geeg.<feature>`), is wired in only
  through `AppContainer`, and has an on/off switch in Settings (off by default). Removing a phase means
  deleting its package, its container lines and its Settings row. Laptop parts live in their own folder
  under `laptop/` and can be uninstalled on their own.
- **Home network only.** Phone ↔ laptop traffic stays on the home Wi-Fi: the laptop service listens on
  its LAN address only (never 0.0.0.0 through the router, no port forwarding, no cloud relay), and the
  phone talks to it only when connected to the home SSID. Requests carry a shared token kept in the
  phone's encrypted key store. The AI providers and Google APIs (phases 1 and 8) and the one-time model downloads are
  the only internet calls.
- **Nothing onto the phone until cfg says yes**, per build.
- Each phase ends with JVM tests green, `assembleDebug lintDebug`, and a short on-phone check.

## Build order

Phase 2 (the on-phone model) comes right after phase 1 and is Geeg's main model from then on.
cfg's items 1–6 follow as phases 3–8, in the same order. Suggested build order:
**2 → 4 → 3 → 5 → 6 → 7 → 8**. Voice output (4) is simpler than the wake word and is needed to hear replies anyway. The laptop service
from phase 6 is reused by phase 7.

| Phase | Feature | Needs | Size |
|---|---|---|---|
| 2 | **Main model**: abliterated Qwen3.5 4B on the phone; laptop models as step-up | llama.cpp on phone; laptop part via phase 6 | Large |
| 3 | Offline wake word | mic foreground service, ONNX Runtime, a trained "Geeg" model | Large |
| 4 | Female voice replies (Piper on phone) | sherpa-onnx, one Piper voice (~60 MB) | Medium |
| 5 | Phone control | root (phone is already rooted) + standard permissions | Medium |
| 6 | Hand-off to laptop | small LAN service on the laptop | Medium |
| 7 | Memory of past chats | exports from 3 providers, index on laptop, phase 6 | Large |
| 8 | Calendar and Gmail | Google OAuth, confirm before any send | Medium |
| 9 | Phone commands | rule table + JSON grammar, tiers A/B/C, default assistant | Large |
| 10 | Laptop and home commands | allow-listed laptop programs, Spotify on the N30 | Medium |
| 11 | Info and daily life | web search, page reading, sources named | Medium |
| 12 | Live voice call (hands-free, barge-in) | sherpa-onnx ASR + Silero VAD + Kokoro/Piper TTS, echo cancellation | Large |

Speech-to-text after the wake word (so a spoken request becomes text) is needed by phases 3, 5 and 7.
Plan: Android's on-device recognizer first (`SpeechRecognizer`, offline language pack), Whisper via
sherpa-onnx later if accuracy is poor.

## Phase 2 — Main model: uncensored (abliterated) on the phone, laptop models as the step up

**Status (2026-12-15): built, 202/202 tests, on the N30 with the Qwen model** — see DECISIONS.md. Laptop side: `laptop/geeg-hub`.

**Role in Geeg.** From phase 2 on, the on-phone model is Geeg's **main model**: Auto sends every
task to it first (chat, and later the wake-word requests, phone control, memory search and email
summaries). A question the router judges harder (planning, writing, code, long reading) goes up to
a laptop model when the phone is on home Wi-Fi and the laptop answers, and to the cloud providers
from phase 1 otherwise. The model chip still lets cfg pick any model by hand. Until phase 6's laptop
service exists, the step-up goes straight to the cloud providers.

cfg wants abliterated models only. They answer without the usual refusals, and the uploaders call the
method "crude, proof-of-concept": expect some quality loss versus the original and no safety filtering.
Research of 2026-12-14. Sizes are the listed GGUF file sizes. Speeds are *estimates* for the N30
(Snapdragon 695, 8 GB RAM, CPU inference) and must be measured.

### On the phone (built-in model)

Android plus Geeg already use a large part of the 8 GB, so a model file above ~3.5 GB is
likely to be killed or to swap. That rules out the 4B Gemma 4.

| Candidate | Uploader (quant) | Q4_K_M size | Fits N30? | Notes |
|---|---|---|---|---|
| **Huihui-Qwen3.5-4B-abliterated** | huihui-ai (GGUF by mradermacher) | 2.7 GB | Yes | Newest small Qwen found abliterated. Needs a llama.cpp build with `qwen35` support. **Pick (Qwen).** |
| mlabonne/Qwen3-4B-abliterated | mlabonne (GGUF by bartowski) | 2.5 GB (Q5_K_M 2.89, Q6_K 3.31) | Yes | Older Qwen 3, best-known uploaders, ~32k downloads/month. Fallback if Qwen3.5 misbehaves. |
| **Huihui-gemma-4-E2B-it-abliterated** | huihui-ai | to check (text-only GGUF) | Likely | **Pick (Gemma).** Ollama's e2b package is 7.2 GB because it includes vision/audio parts. Use a text-only GGUF and confirm it is ≤ 3.5 GB before choosing a quant. |
| Huihui-gemma-4-E4B-it-abliterated | huihui-ai (GGUF by mradermacher) | 5.4 GB (Q4_0 5.3) | No | Too big for 8 GB alongside Android. No 3–4 GB quant exists. |

- **Default built-in model: Huihui-Qwen3.5-4B-abliterated, Q4_K_M (2.7 GB).** It is the
  smallest of the newest models, from the most active abliteration uploader, and mradermacher's
  quants are widely used. Gemma 4 E2B is the second built-in option, switchable in Settings.
- **Speed (*estimate*):** about 4–8 tokens/s writing and slow reading of long prompts on the
  695's CPU. Fine for short voice answers, too slow for bulk reading, which stays with DeepSeek.
- **How:** llama.cpp compiled into the app via JNI (arm64, NEON), model file downloaded once
  from Settings into app storage (not bundled in the APK), checksum checked. In the router it becomes a
  fourth provider "On-phone" with $0 cost, used when offline or picked by hand.
- **Limits:** heats the phone and drains the battery while generating. Load time of several seconds.
  Only one model loaded at a time.

### On the laptop (router models over home Wi-Fi)

Laptop: 16 GB RAM + 16 GB graphics card. Windows, the display and Jellyfin transcoding take some VRAM,
so plan on **~14.5 GB usable VRAM**, leaving room for the context (KV) cache. The context cache is
quantized to q8_0 to save memory.

| Model | Quant (uploader) | Size | Fits? | Plan |
|---|---|---|---|---|
| **Huihui-Qwen3.8-27B-abliterated** (dense) | UD-Q3_K_XL (huihui-ai) | 13.3 GB | Fully on GPU, ~8k context | **Pick (Qwen).** UD-IQ4_XS 14.4 GB is better quality but leaves almost no room for context. Q4_K_M 16.6 GB doesn't fit. |
| **Huihui-gemma-4-26B-A4B-it-abliterated** (MoE, 4B active) | Q4_K_M i1 (mradermacher) | 16.8 GB | GPU + RAM split | **Pick (Gemma).** Only 4B parameters work per token, so moving some expert layers to RAM (`--n-cpu-moe`) costs little speed. Q4_0 14.5 GB fits on the GPU alone with short context. |
| Huihui-gemma-4-31B-it-abliterated (dense) | Q4_0 (huihui-ai) | ~17–18 GB (to check) | Only split or at ~3-bit | Not picked. A dense 31B split with RAM runs slowly, and 3-bit hurts quality more than on the MoE. |
| gemma-4-12B-it-abliterated-uncensored | Q4_K_M / Q6_K (mradermacher) | 7.4 / 9.8 GB | Easily | Fast fallback when the GPU is busy. |

- **Speed (*estimate*, depends on the card):** roughly 15–30 tokens/s for the 27B fully on the GPU,
  and similar or faster for the 26B-A4B split. To be measured.
- **How:** llama.cpp `llama-server` (or Ollama) on the laptop, one model loaded at a time, reached
  only through the phase 6 service on `192.168.1.7`. The router gains "Laptop-Qwen" and
  "Laptop-Gemma" providers, used only on home Wi-Fi when the laptop answers. Qwen3.8 and Gemma 4
  need a recent llama.cpp build.
- **Limits:** 3-bit Qwen is noticeably weaker than 4-bit on hard reasoning. A model loaded in VRAM
  competes with Jellyfin transcoding, so the hub stops the model server after a few idle minutes. Abliterated models are "proof-of-concept" per their uploaders.
- **Remove:** delete the model files and the providers; the cloud providers are untouched.

Nothing is downloaded or installed (phone or laptop) without cfg's clear yes.

## Phase 3 — Offline wake word, screen locked

- **How:** openWakeWord's three ONNX models (melspectrogram → embedding → wake-word classifier) run
  through ONNX Runtime Android in a foreground service of type `microphone`, with a persistent
  notification. A custom "Geeg"/"Hey Geeg" model is trained on the laptop with openWakeWord's training
  notebook, using synthetic clips (it generates them with Piper), then copied into the app.
- **Limits:**
  - Android 14+ does not let an app *start* a microphone foreground service from the background. It must
    be started while Geeg is open (or from its notification) and then keeps running with the screen locked.
  - OxygenOS battery optimisation kills background services. On this rooted phone Geeg adds itself
    to the Doze whitelist through root (phase 5's `RootShell`), or cfg sets "Unrestricted" battery use.
  - A made-up word needs tuning: expect false triggers (TV, talk) and misses until the threshold is set.
  - **Battery:** the mic and inference run all the time, about every 80 ms. *Estimate:* a few percent
    per hour on the N30's Snapdragon 695, so a full day of listening could take a large part of the
    battery. Measure with Battery usage before deciding. Options: listen only while charging, only on
    home Wi-Fi, or only on a schedule.
- **Remove:** switch off → service stops; delete `app.geeg.wakeword` and the model files.

## Phase 4 — Female voice replies with Piper on the phone

- **How:** sherpa-onnx (Android AAR) runs Piper VITS voices offline. Candidate female English voices:
  `en_US-amy`, `en_US-lessac`, `en_GB-jenny_dioco` (check each voice's licence on its model card).
  "Medium" quality is ~60 MB; download it once from Settings rather than bundling it in the APK.
- **Limits:** a long answer takes a moment to synthesize, so speak sentence by sentence as they are
  ready. Read out the reply text only, skipping code blocks and markdown. Adds RAM while speaking.
- **Remove:** switch off → replies are text only; delete `app.geeg.voice` and the voice file.

## Phase 5 — Phone control (Wi-Fi, brightness, open apps, read notifications)

The N30 is **already rooted**, so there is no bootloader unlock or wipe step. Plan: use the normal
Android API where one exists (it keeps working after OS updates and needs no `su` prompt), and root
where Android blocks apps.

| Action | How |
|---|---|
| Wi-Fi on/off | root: `su -c 'svc wifi enable'` / `disable` (apps can't do this since Android 10) |
| Brightness | `WRITE_SETTINGS`, granted once **by root** (`appops set app.geeg WRITE_SETTINGS allow`) so there is no settings screen to visit |
| Open apps | launch intents; `<queries>` in the manifest for package visibility |
| Read notifications aloud | `NotificationListenerService`, enabled once **by root** (`cmd notification allow_listener …`) + phase 4 voice |
| Keep Geeg alive (helps phase 3) | root: `dumpsys deviceidle whitelist +app.geeg` so OxygenOS battery saving does not kill the listener |

- **How root is used:** one small `RootShell` class runs `su -c` with a **fixed list of commands**,
  never text built from speech or from a model's answer. The first use triggers the root manager's
  (e.g. Magisk's) grant prompt once.
- **Limits:** an OxygenOS update can remove root until it is re-patched. Each action then falls back to
  the no-root path (Wi-Fi shows the system Wi-Fi panel instead). Root apps can fail Play Integrity,
  which is already the case on this phone and not changed by Geeg.
- Spoken commands map to a small fixed list of actions. Notifications from apps on a block list are
  never read aloud.
- **Remove:** switch off; revoke Geeg's root grant in the root manager; delete `app.geeg.control`.

## Phase 6 — Hand-off to the laptop over home Wi-Fi

- **Laptop facts:** `192.168.1.7` on home Wi-Fi. HomeHub lives at `C:\MediaServer`: Jellyfin
  (port 8096), AdGuard Home (DNS) and `hub.py`, a stdlib-only dashboard/supervisor on port 8080.
  Read `C:\MediaServer\AGENTS.md` and `HANDOVER.md` before building this phase.
- **How:** rather than a second server, add a small, allow-listed "Geeg" route set to `hub.py`
  (kept stdlib-only, in its own module so it can be deleted), or, if that is unwelcome, a
  separate stdlib-only `laptop/geeg-hub` service. Fixed actions only:
  - **Movies:** call `C:\Tools\movie-play` (Apple TV via Jellyfin/Moonfin): play by name, pause,
    resume, stop, skip, back, restart, mute, volume, random, next. Exact syntax comes from its own
    help/source when this is built.
  - **Music:** `C:\Tools\spotify-play\play "song name"` plays on the iPhone's Spotify. It works only
    while the iPhone app is awake, so Geeg says "Open Spotify on your iPhone" when it fails.
  - **HomeHub status:** read-only status from `hub.py` (is Jellyfin up, etc.).
  - **Claude Code:** start or message a session through the `claude` CLI in non-interactive mode,
    in a folder chosen from a fixed list.
  The phone reaches it at `192.168.1.7` (keep the DHCP reservation; AdGuard can also give it a
  local name).
- **Hard rules:** never delete Jellyfin items; never write to `C:\Media` (cfg's data); Geeg's
  routes cannot run anything outside the allow-list.
- **Limits:** works only while the laptop is awake. Wake-on-LAN can wake it from sleep if the
  network card and BIOS allow it, but not from shut-down on most laptops. Only allow-listed commands
  run, never arbitrary shell. The Windows firewall rule is limited to the private (home) network
  profile. A Claude Code session started this way uses cfg's Claude plan.
- **Remove:** switch off on the phone; uninstall the laptop service and delete its firewall rule.

## Phase 7 — Memory: past chats, indexed on the laptop, searched by voice

- **How:** cfg downloads the exports by hand: Claude (Settings → Privacy → Export data), ChatGPT
  (Settings → Data controls → Export), DeepSeek (its data export, if available on cfg's account).
  An importer on the laptop reads each export into one SQLite database with full-text search (FTS5),
  plus local embeddings for search by meaning, computed on the laptop. The phone asks the phase 6
  service ("what did I decide about X?"). The best matches go to the chosen model as context.
- **Limits:** export formats change without notice, so the importer must tolerate unknown fields.
  Exports arrive by email link and are manual, so the index is only as fresh as the last import.
  Snippets sent as context leave the laptop for whichever provider answers. Laptop only, never stored
  on the phone.
- **Remove:** delete the database and the importer; switch off on the phone.

## Phase 8 — Calendar and Gmail: read and summarise, ask before sending

- **How:** Google sign-in with OAuth (Android `AuthorizationClient`), read-only scopes first:
  `calendar.readonly`, `gmail.readonly`. Summaries come from the phase 1 router. Sending mail or
  creating events needs a wider scope, added only when that step is built. Every send or change shows the
  full draft and waits for cfg's spoken or tapped "yes".
- **Limits:** Gmail read scopes are "restricted". For a personal app this means a Google Cloud
  project in *testing* mode with cfg as the only test user, an "unverified app" warning at sign-in,
  and sign-ins in testing mode that expire after about 7 days, so cfg signs in again weekly. Publishing
  for real would need Google's security review, which isn't worth it for one user. Email
  text goes to the AI provider that summarises it.
- **Remove:** switch off, revoke access in the Google account, delete `app.geeg.google`.

## Plan additions of 2026-12-15 (from cfg's main chat)

These add to the phases above; nothing above is removed. cfg's rules still hold: one change at a time,
tests green, change by adding, and nothing onto the N30 without asking cfg first. Address cfg as
"cfg" or "los", in lowercase.

### A. Models: free, local and uncensored by default (changes phase 2's routing)

- Default: Huihui Qwen3.5 4B abliterated on the phone.
- On home Wi-Fi, longer chats go to the laptop's abliterated models. Away from home: the phone
  model only.
- **No automatic cloud step-up.** Claude, ChatGPT and DeepSeek answer only when cfg asks by voice
  ("ask Claude …", "use ChatGPT"), for that one request or until "back to local".
- Geeg always says which model answered.
- **Laptop models re-picked for the real hardware** (GTX 1660 Ti, 6 GB VRAM, 16 GB RAM), replacing
  the 16 GB-GPU picks in phase 2's laptop table:

  | Model | Quant | Size | Plan |
  |---|---|---|---|
  | **Huihui-Qwen3.5-9B-abliterated** (mradermacher GGUF) | Q4_K_M | 5.6 GB | **Pick (Qwen).** Nearly all on the GPU with a short context. |
  | **gemma-4-12B-it-abliterated-uncensored** (mradermacher GGUF) | Q4_K_M | 7.4 GB | **Pick (Gemma).** Split: most layers on the GPU, the rest in RAM. |

  *Estimate:* roughly 10–30 tokens/s, to be measured. The 26B/27B/31B models don't fit in 6 GB + 16 GB alongside Windows.
- The laptop model listens on `127.0.0.1:8091`, because qBittorrent uses 8081.

### B. Memory, on the phone only

- One SQLite file on the N30: an FTS5 keyword index plus sqlite-vec for vectors. A small ONNX
  embedding model (bge-small or MiniLM; also test EmbeddingGemma 300M).
- It saves facts automatically, logs habits, and keeps a **lessons** list from mistakes and corrections.
- Voice: "remember X", "forget X", "what do you know about me".
- A nightly tidy-up runs while charging.
- Health and money details stay out unless cfg asks. Laptop models get only the lines they need.

### C. Retrieval

- A **core of about 300 words** is always in the prompt: rules, nicknames, lessons and top facts. It
  is cached with llama.cpp's prompt cache. The 3–5 most relevant memory lines are added per request,
  never the whole memory.

### D. Seed memory

- An importer for a seed file of cfg's existing Claude memory, in `laptop/seed/`. cfg reviews the
  imported result on the laptop and says yes before it goes to the N30.

### E. Personality

- One shared system prompt for all models: short, plain, result first, warm, few questions. Each
  question comes with options and a recommended pick, and Geeg says when it is unsure.
- The rules live in one editable file. Recent conversation is carried along. Older turns are summarized.

### F. Memory acceptance test (on the laptop, 4B model)

- 20 sample questions. Targets: at least 18 right, lookup under 0.1 s, first spoken word in about
  2 s, prompt under about 1,000 words.

### G. Commands (phase 9)

- A fast rule table runs before the model. A llama.cpp JSON grammar handles actions.
- Three tiers:
  - **A** does it now.
  - **B** does it with a 10-second undo.
  - **C** reads it back and waits for a yes: calls, texts, mail, deletes, money, installs.
- A learned habit never skips Tier C.
- A follow-up window of about 6 s, barge-in, and short answers to commands. Geeg becomes the
  phone's default assistant.

### H. Opening apps (phases 9–10)

- "open X" and "close X" for apps on the phone.
- Laptop programs only from an allow-list that cfg grows by voice. Each new entry is confirmed once,
  with its path. "open RegiBot" goes on that list, as launch only.

### I. Spotify

- Runs on the N30 directly, through the Spotify app and Android's media controls. The laptop's
  `spotify-play` stays as the fallback for the iPhone.

### J. Speed and research add-ons

- On the phone: compare Q4_0 with Q4_K_M, add an answer cache, and test Adreno OpenCL once.
- On the laptop: speculative decoding with a small draft model from the same family.
- Web search through DuckDuckGo's plain results page, or SearXNG on the laptop when at home.
- Page reading with Readability4J on the phone and trafilatura on the laptop. Answers name their sources.

### K. New phases after 3–8

- **Phase 9:** phone commands (G, H, I).
- **Phase 10:** laptop and home commands (H, plus hub commands).
- **Phase 11:** info and daily life (J's web search and page reading).

## Phase 12 — Live voice call, like a phone call with Geeg

**Priority (2026-12-15, cfg): high, built next, before phases 3–11.** Status: first version written,
awaiting the laptop build and tests, then cfg's live test on the N30.

cfg wants a hands-free call, as good as possible: speak, hear the answer, and cut in mid-sentence.
Local and free by default. Research of 2026-12-15. Speeds marked *estimate* must be measured on
the N30.

**What Geeg has now:** text chat only. The on-phone Qwen 4B writes about 4–8 tokens/s (*estimate*).
No speech input or output yet. Phase 3 (wake word) and phase 4 (Piper voice) are planned, and this
phase reuses their parts.

### Pipeline (all on the phone, in one foreground service)

1. **Microphone with echo cancellation.** Record with `AudioSource.VOICE_COMMUNICATION` plus
   Android's `AcousticEchoCanceler` and `NoiseSuppressor`, and play through the same communication
   audio mode. The phone then removes Geeg's own voice from the mic, which barge-in depends on.
   Headphones make it near perfect.
2. **Voice activity detection:** Silero VAD (ONNX, through sherpa-onnx), on 30 ms frames. It
   detects the end of speech after about 500–700 ms of silence (tunable), and detects cfg starting to
   talk while Geeg speaks.
3. **Streaming speech recognition:** a sherpa-onnx streaming Zipformer (English, int8). It writes the
   words while cfg talks, so the text is ready almost as soon as cfg stops. A larger offline model
   (Whisper base or SenseVoice via sherpa-onnx) may re-check the last sentence if accuracy needs it.
4. **Model:** the phase 2 router, with replies kept short for calls ("answer in 1–3 sentences unless
   asked"). The model's words are taken **as they stream**: Geeg cuts them at sentence ends, or at
   commas after ~8 words, and sends each piece to the voice straight away.
5. **Voice (text-to-speech):** **Kokoro 82M** via sherpa-onnx, for the most natural female voice
   (e.g. `af_heart`), if it runs faster than real time on the N30. **Piper** (`en_US-lessac` or
   `amy`, medium) is the faster fallback, and is already in phase 4. Pick after one benchmark of both.
6. **Barge-in:** when the VAD hears cfg for over ~250 ms during playback, Geeg stops the audio, cancels
   the model and the voice, keeps what it already said, and listens. A short "mm-hm" under the
   threshold does not interrupt.

### Speed target (*estimates*)

- Time to the first spoken word after cfg stops talking: **about 1.5–2.5 s** on the phone.
  - End-of-speech wait: ~0.6 s.
  - Final recognition: ~0.1 s.
  - Model's first sentence (~15 tokens at 4–8 tokens/s): ~1.5–2 s, sped up by phase 2's prompt cache.
  - First voice audio: ~0.2–0.5 s.
- On home Wi-Fi, the laptop model writes faster, but longer calls cost the phone more battery than the network does.

### Phone-friendliness and limits

- Runs only while a call is on (button or "Geeg, call"), with a persistent notification. Ends after
  about 30 s of silence or on "bye".
- CPU load: the speech model, the LLM and the voice share the Snapdragon 695. While the model is
  writing, recognition pauses except for the VAD. Expect the phone to get warm on long calls.
- Memory: Qwen 4B (2.7 GB), plus the speech models (~100 MB), plus Kokoro (~330 MB, or Piper ~60 MB) fits in 8 GB.
- Echo cancellation on the speaker is good, not perfect. Loud speaker volume can still trigger a
  false barge-in, so the threshold is tuned on the N30.

### Build steps (one change at a time)

1. Benchmark on the N30: Kokoro vs Piper speed, streaming Zipformer speed, and AEC quality on speaker.
2. Speech in: VAD and streaming recognition into the chat box (push to talk first).
3. Speech out: streamed sentences to the chosen voice.
4. The call loop with barge-in and the end-of-speech timing.
5. Tests on the JVM: sentence chunker, turn state machine (listening, thinking, speaking, interrupted)
   with fake audio, and cancellation.

### Remove

Switch off in Settings, then delete `app.geeg.call` and the speech and voice model files.

## Phases 13–15 — added Dec 15 (build after the phase 12 voice call)

What Geeg has today: a weather, calendar or Pokémon GO source: none. Reading notifications: planned only
(phase 5). Calendar read: planned only (phase 8). Chat memory: planned (phase 7 and the Dec 15 plan).
Voice out: phase 12 (first version, not yet on the phone). These three phases reuse those pieces.
Each is its own package, can be switched off in Settings, and nothing goes on the phone without cfg's yes.

### Phase 13 — Spoken morning briefing

- Triggered by "Geeg, good morning", a button, or an optional time cfg sets. Spoken with the phase 12 voice.
- **Weather:** Open-Meteo (free, no key) for home's location, today's high/low, rain chance, and
  anything unusual. Cached so it still answers offline with the last forecast.
- **My day:** today's calendar events and reminders (phase 8 read-only Calendar; until then, the
  phone's own calendar through `CalendarContract`, read-only).
- **Pokémon GO events:** today's and the next few days' events from a public event feed (e.g. the
  community ScrapedDuck JSON of LeekDuck events; source to confirm). For each event: its name,
  the best local time to play where it is live (local-time events like Community Day run in each
  player's own time zone; global events have one fixed time), and that time in Pacific time.
- The briefing text is made by the on-phone model from these facts; numbers and times are inserted
  from the data, not written by the model, so they can't be invented.
- Tests: feed parsers with saved sample files, time-zone conversion (local vs global events, DST
  days), and the briefing builder with fakes.
- Remove: switch off, delete `app.geeg.briefing`.
- Status (Dec 15): first version built on the phone tools. "Good morning" / "morning briefing" runs
  the routine: Do Not Disturb off, the time, the weather (Open-Meteo), today's calendar, and
  Pokémon GO events (`pogo.events`, ScrapedDuck feed). Local-time events give their window
  (same clock time everywhere, so the same in Pacific); global events are converted to Pacific.
  Every sentence is built from the data, so nothing is invented and it is instant even with a slow
  model. "Pokémon GO events" asks for the events alone. A set time each morning comes later.

### Phase 14 — Notifications read out and hands-free replies (earbuds)

- Builds on phase 5's `NotificationListenerService` (enabled once by root). When earbuds are
  connected and cfg turns it on, new notifications are summarised and read aloud; a block list
  and quiet hours keep it calm. "What did I miss?" gives a summary of the waiting ones.
- Replies by voice through the notification's own reply action (`RemoteInput`), so it works for
  messaging apps that offer reply. **Every reply to another person is read back and sent only
  after cfg says "yes" (tier C).** No reply is ever sent automatically.
- Summaries use the on-phone model only; notification text never leaves the phone.
- Tests: summariser and grouping with fake notifications, the confirm-before-send gate (a reply
  with no "yes" is never sent), block list.
- Remove: switch off, revoke the listener, delete `app.geeg.notify`.

### Phase 15 — "Where was I"

- When Geeg opens, it shows (and in a call, says) the last project or task cfg was on: the last
  chat topic, the last command run, and any open task, from the on-phone memory store.
- One tap or "carry on" resumes it; "something else" clears it. Stored only on the phone.
- Tests: the resume card picks the latest open item; nothing shows when there is none.
- Remove: switch off, delete `app.geeg.resume`.
- Status (Dec 15): first version in the chat screen: when Geeg opens on a conversation idle for
  30 minutes or more, a "Where were we" card shows the last thing cfg asked, with "Carry on" and
  "Something else". Saying it in a call comes later.

## Dec 15 additions (evening)

### Phone only for now

cfg, Dec 15: "I want it built just to be on the phone, at this current build state. We'll expand
to the laptop afterwards." Auto routing now uses only the model on the phone (`RoutePolicy.PhoneOnly`).
The laptop step-up (`RoutePolicy.PhoneFirst`, `LaptopClient`, geeg-hub) stays in the code, switched
off, for the laptop phase later. Paid models are used only when cfg picks one by hand.

### Phase 12a — Text chat with Geeg (high priority, next to phase 12)

Geeg already has a chat screen (bubbles, typing box, model picker). What this phase adds:

- Answers stream word by word from the phone's Qwen model, like the call, instead of arriving whole.
- One conversation history shared by the chat, the voice call and memory: a call shows up in the
  chat afterwards and the chat carries on from it. Stored on the phone only (SQLite).
- The phone model by default; a paid model only when cfg picks one for a message.
- Tests: streaming into the bubble, stop mid-answer, history shared between call and chat, restart
  keeps the history.
- Status (Dec 15): first version written. Answers stream from the phone model into the chat
  (`AnswerStream`); command lines are run, never shown. The chat and the call share one history in
  `conversation.jsonl` in the app's private storage (`ConversationStore`); "New chat" starts a fresh
  conversation and keeps the old one on file for memory. Remove: delete `app.geeg.conversation`
  and the `conversation` parameter of `ChatViewModel`.

### Phase 12b — Get the most out of the model on the N30

After the voice-call fixes, measure Qwen 4B on the N30 alone, then tune one thing at a time and keep
only what is faster or better: quantisation (Q4_K_M vs Q4_0 / IQ4 with ARM repacking), threads (big
cores only vs all), context size and KV cache type, flash attention, GPU (Adreno 619 via OpenCL) or
NPU offload, memory use. Report prompt and answer tokens per second for each. Then try the largest
model the phone runs well. Changing settings to test is fine; swapping the model on the phone or
copying a new model file needs cfg's yes first.

### Phase 12 fixes after cfg's first live call (Dec 15)

- No reply was spoken: any voice activity (cfg's own trailing words, the room, echo) counted as an
  interruption, even while Geeg was still thinking, so every answer was cancelled before its first
  sentence. Now only recognised words that are not Geeg's own echo interrupt, and a failing turn
  says so instead of going silent.
- Hearing: the first speech model was trained on read audiobooks only. Calls now cut speech into
  utterances with the VAD and recognise each one with a stronger offline model (Parakeet TDT 0.6B,
  or Moonshine base if memory is tight), with quiet-speech gain and no noise suppressor.
- Delay: the model is loaded and the call prompt is read when the call starts, and each turn reuses
  what the model already read; the voice is Piper by default (Kokoro is a switch on the call screen).
- Every step logs its timing under `adb logcat -s GeegCall` for live testing.

## Research of 2026-12-15: search logic, voice use, conversation and learning

Added only; nothing above changes. Small, switch-off helpers for this are built in `app.geeg.assist`
(pure Kotlin, JVM-tested, **not wired in yet** so they do not clash with phase 12). Each has its own
switch in `AssistSettings`, all off by default per the rules above. Wiring them into the chat, the
call loop (phase 12) and phase 11's search, plus a Settings row for each, is the next step.

### Search: when and how

- **Model first, web only when needed.** 2025–26 adaptive-retrieval research (SeaKR, "Adaptive
  Retrieval without Self-Knowledge?", "Decide Then Retrieve") found that cheap checks decide as well
  as costly ones. Geeg's order: an explicit ask ("look it up") or live/changing topics (weather,
  prices, news, scores, "today", a 2026+ year) go to the web; everything else is answered by the
  model; if the model's answer says it is unsure, Geeg does **one** search. *Built:* `SearchGate`.
- **One clean query.** Drop the wake word and filler, and fill a short follow-up ("what about
  tomorrow?") from the last question, so one query does it. *Built:* `QueryRewriter`.
- **Fewest fetches.** One search, read at most the top 2–3 pages (Readability4J), stop as soon as
  the answer is found. *Planned for phase 11.*
- **Cache.** Same question, same answer, for as long as it stays true: live 5 min, weather/news/prices
  30 min, schedules 1 day, facts 7 days. In memory only. *Built:* `AnswerCache`.
- **Short spoken answer, sources on screen.** Speak 1–2 plain sentences (no links, markdown or
  "[1]"); the full answer and its links stay on screen. *Built:* `SpokenReply`.

### Voice use

- **Answer first, short.** Lead with the answer, 1–3 sentences, offer more instead of reading it all.
  Matches Google's and Meta's voice-design guides. *Built:* `SpokenReply`, `ConversationStyle`.
- **Wake word and push-to-talk.** Keep both: push-to-talk (button, or the headset button) costs
  nothing when idle; the offline wake word (phase 3) runs a tiny always-on detector and only then
  starts speech recognition. Large models never listen in the background.
- **Follow-ups without repeating.** Keep the last question as context for ~2 minutes (`QueryRewriter`),
  and in calls (phase 12) keep listening briefly after a reply so cfg can just keep talking.
- **Confirm before risky actions.** Calls, texts, mail, deletes, money and installs are read back
  ("Just to check: call mom. Yes or no?") and only a clear yes runs them; silence or a mishearing is
  a no. *Built:* `RiskyAction`.
- **Battery and data.** Push-to-talk by default; cache answers; search only when needed; put the
  model to sleep after a minute idle; prefer the phone model on mobile data and the laptop on home
  Wi-Fi only when plugged in or on a long task.

### Conversation skills (cfg, 2026-12-15)

- Natural turn-taking: barge-in and end-of-speech timing are phase 12.
- Short follow-ups that remember what was just said: `QueryRewriter`, plus the chat history.
- At most one clarifying question in a row, then a best guess that says it is a guess. *Built:*
  `ConversationStyle.mayClarify`.
- Match cfg's length and tone, and use their names (cfg, los, boss) now and then, not every turn.
  *Built:* `ConversationStyle`.

### Getting smarter with use (cfg, 2026-12-15)

- Log each task's outcome: worked, failed, or corrected. Corrections become lessons added to the
  prompt (newest 5). *Built:* `LearningLog`, kept on the phone only.
- A request that worked the same way 3 times in a row becomes a **learned shortcut** (no model run
  next time). A failure or correction resets it. **A shortcut never skips a confirmation.**
- A "What I learned" screen lists shortcuts and lessons, with forget-one and wipe-all. *Data side
  built (`summary`, `forget`, `wipe`); the screen is planned with the phase B memory.*
- Later: move the log into the phase B SQLite memory, and let lessons be searched like memories.

### Remove

Delete `app.geeg.assist` and its tests; nothing else refers to it yet.

### Command logic, every command (cfg, 2026-12-15)

cfg wants the same depth for every command. Each one, built or planned, is written up in
[COMMANDS.md](COMMANDS.md) with how it reads the request, decides, its source, fallbacks, what needs
a yes, how it learns, and its tests; SPEC.md now makes that a rule. New there: **queue songs**
("queue up some chill R&B", 10 by default, no repeats of what was just heard) and **make a playlist**
(25 by default, named if asked), from a music-taste memory seeded by Spotify Liked Songs and top
artists and kept up to date by plays, skips and asks. The logic is built in `app.geeg.playlist`
(off); connecting to cfg's Spotify account waits for cfg's yes.

### Phone or laptop task routing (cfg, 2026-12-15)

Rules are in SPEC.md ("Task routing rules"), and the logic is in COMMANDS.md section 14. Built as
`TaskPlacement`, `RoutingMemory` and `LaptopQueue` (off). Next: wire them into the chat and the
phase 6 hand-off, with a "waiting for the laptop" list on screen. Termux for phone scripts is
optional and needs cfg's yes to install.

### Phone model capability (2026-12-15)

What the Huihui Qwen3.5 4B can and can't do as Geeg's only brain on the phone: [PHONE_MODEL.md](PHONE_MODEL.md).

### Tools for the phone model (2026-12-15)

The full tool list, reliability on a 4B, costs, offline status, thinking-mode cost and the
recommended order are in [TOOLS.md](TOOLS.md). It's research only, with nothing built.

## Borrowed from open-source assistants (cfg, 2026-12-15)

cfg asked what already exists like Geeg and to build the useful parts in, local to the N30. Nothing
out there matches Geeg as a whole; these parts were taken (Apache/MIT only; GPL or unlicensed
projects such as Dicio and Aide are ideas only).

- **speech-android hearing (soniqo, Apache-2.0), a call switch, off by default.** Parakeet-EOU 120M
  streaming speech-to-text plus Smart Turn end-of-turn (`SoniqoEars`). Its files (~500 MB) download
  once from Hugging Face, then it runs offline. Its ONNX Runtime clashes with sherpa-onnx's, so the
  build patches its copy (`fetchSoniqoSpeech`). Needs Kotlin 2.3. **Hearing test** (`HearingTestActivity`,
  adb + root): the same clips through Geeg's hearing and speech-android's (CPU and NNAPI), word error
  rate and end-of-turn delay. Whichever wins becomes the default. Remove: switch off, delete
  `SoniqoEars`, the task and its AAR line.
- **Assistant button.** Geeg answers `ASSIST`/`VOICE_COMMAND`, so once picked as the digital
  assistant app (Settings > Apps > Default apps), a long-press on power opens a call. (Idea from Aether.)
- **Phase 3 wake word, built.** "Hey Geeg" with sherpa-onnx's keyword spotter (3.3M zipformer,
  Apache-2.0) instead of a trained openWakeWord model: it needs no training and no second ONNX
  Runtime. An openWakeWord model can replace it if it wakes by mistake or misses. Switch in Settings,
  off by default. Files (~6 MB) in `<app files>/wakeword/`.
- **Screen control (wave 4 tools, PokeClaw's pattern).** Tap by the button's words (code finds the
  button, never x/y), type, scroll, back, home; one step per request. Taps that send, pay, delete,
  call, install or post are tier C (clear yes first). Uses the existing accessibility service.
## Architecture audit and revised plan (2026-12-15)

An audit of the code as built, with a revised, prioritised plan that works around the work in progress (benchmark, PR 1 update, PR 3): `GEEG_ARCHITECTURE_AUDIT.md`, `GEEG_INFRASTRUCTURE_IMPROVEMENTS.md`, `GEEG_DEVELOPMENT_ROADMAP.md`, `GEEG_TESTING_MATRIX.md`, `GEEG_TECHNICAL_DECISIONS.md`. Nothing above is removed or renumbered; the new items point back at these phases.

## Master roadmap: phone, conversation brain and worker swarm (2026-12-15)

Merges cfg's three Dec 15 specs (architecture audit, conversational intelligence, worker swarm) into
one order. Nothing above is removed or renumbered. Work already running on the N30 (phase 12 fixes,
12a, 12b, PR 3, the model benchmark, the "Safe and measurable" milestone) keeps its place and is not
touched by the new phases. Status words used below: *proposed* (only written here), *built*, *tested*
(JVM/unit), *verified* (checked on the device).

### Rules added for the swarm

- The N30 stays the **personal memory and approval authority**. Workers get only the text a task
  needs, never memory, contacts, mail or the N30's keys.
- Workers and the coordinator are **home network only**, token per worker, coordinator listens on
  the LAN address only (same rule as `laptop/geeg-hub`).
- **No Pokémon GO or other workloads** on P1–P8 (spec 3). (The N30's morning briefing, phase 13, is
  unrelated and stays.)
- **Brick safety.** Before the first root change on any phone: pull its boot image (`dd` of the
  active `boot` partition, via su) to `C:\Geeg\backups\<id>\`, with its build fingerprint.
  Workers run llama.cpp as a plain binary + one Magisk `service.d` script, never a module that
  patches the system, so Magisk safe mode (or deleting one script) undoes everything. Geeg on the
  N30 is an app: revert = `adb install -r -d` of the last good APK, which the laptop keeps
  (`builds/last-good/`). Model files never go in system partitions.
- **Models**: abliterated or uncensored only, free, from Hugging Face, checked by sha256, laptop
  keeps the master copy (`C:\Models\library\`). Cloud (Claude, ChatGPT, DeepSeek) only when cfg
  names one for that request, labelled on every answer, back to local afterwards.

### Worker models per phone (checked 2026-12-15)

Sizes from the huihui_ai Ollama listing (includes the vision part; the text-only GGUF is smaller) and
mradermacher's GGUF table. All huihui models are Apache-2.0. Speeds are *estimates* until measured
with `tools/phone-eval/`.

| Phones | RAM | Chip | Model to use | File | Why |
|---|---|---|---|---|---|
| P5, P6 Moto G 5G 2024 | 4 GB | Dimensity 6100+ | Huihui-Qwen3.5-2B-abliterated Q4_K_M | ≤1.9 GB | ~1.5–2 GB free after Android; 4B does not fit |
| P2, P3 OnePlus 5T, P4 OnePlus 5 | 6 GB | SD835 (no dot-product) | Qwen3.5-2B-abliterated Q8_0 (try 4B IQ4_XS) | 2.7 GB | 4B Q4_K_M needed 3.6–4.0 GB on the N30; too tight on 6 GB. Old cores: slow |
| P7 Pixel 4, P8 Pixel 4a | 6 GB | SD855 / SD730G | Qwen3.5-4B-abliterated IQ4_XS or Q3_K_M, 2k context; fall back to 2B Q8_0 | ~2.3–2.6 GB | dot-product cores make 4B usable |
| P1 OnePlus 5T #1 | 8 GB | SD835 | Huihui-Qwen3.5-4B-abliterated Q4_K_M (same file as the N30) | 3.3 GB | same budget as the N30 |
| every worker (verifier/router) | — | — | Huihui-Qwen3.5-0.8B-abliterated Q8_0 | 1.0 GB | tiny checks, classification, extraction |
| Laptop, fast (6 GB GPU) | 16 GB | GTX 1660 Ti | Huihui-Qwen3.5-9B-abliterated Q4_K_M | 6.6 GB | mostly on GPU |
| Laptop, big (GPU + RAM) | 16 GB | — | Huihui-Qwen3.5-27B-abliterated Q3_K_M | 13.4 GB | best quality that fits 6 + 16 GB; slow (*~2–4 tok/s*) |

Gemma 4 E2B abliterated stays the N30 comparison model (text-only GGUF already in `C:\Models`); the
Ollama E2B package is 7.2 GB with audio/vision, too big for workers. Gemma 4 26B (18 GB at Q4) does
not fit the laptop with 16 GB RAM; skip until more RAM. Total download for the library ≈ 26 GB.

### Free open-source shortcuts (take these instead of writing our own)

| Need | Shortcut | License | Use |
|---|---|---|---|
| Worker inference | llama.cpp `llama-server` built once with the laptop's NDK, pushed as a binary | MIT | OpenAI-style API on every phone; no worker app needed on Android 9/10 |
| One big model over several phones | llama.cpp `rpc-server` | MIT | experiment only: Wi-Fi makes it slow |
| Provider routing (laptop models, workers, Claude, ChatGPT, DeepSeek) | LiteLLM proxy | MIT | Model Selection + cost info for free; cloud entries off unless asked |
| Geeg Desktop chat + prompt library | Open WebUI (or LibreChat, MIT) pointed at the coordinator | Open WebUI licence (BSD-3 + branding) | Chat, model picker, prompts, history done; we add Tasks, Workers, Library pages |
| Task queue | SQLite table in the coordinator (stdlib, like `geeg-hub`) | — | survives restarts; no broker to install |
| Device control | adb over Wi-Fi, scrcpy, Magisk `service.d` | Apache-2.0 / GPL tool | provisioning and screens without a worker app |
| Health | `dumpsys battery`, `/proc/meminfo`, `/sys/class/thermal` read by the worker script | — | Worker Dashboard numbers |
| Phone memory search | SQLite FTS5 + sqlite-vec (already chosen) | MIT/Apache | no new dependency |
| Voice | sherpa-onnx (in use), speech-android ideas | Apache-2.0 | see `similar-projects` notes |

### New phases (after or beside the running work)

| Phase | What | Where | Depends on | Size |
|---|---|---|---|---|
| 16 | **Conversation brain**: rolling summary, references ("that one", "where we left off"), intent kinds (question, idea, request, correction, authorization), one-question clarifying, projects as SQLite rows with goal/decisions/next step | N30 | audit ME1–ME3, AI items, phase 15 | Large |
| 17 | **Worker provisioning** P1–P8: inspect script (model, Android, ABI, RAM, storage, root check, thermal), permanent ID file on `/data/geeg/worker.json`, boot backup, llama-server + watchdog via `service.d` | laptop + workers | — | Medium |
| 18 | **Coordinator**: extend `laptop/geeg-hub` with worker registry, heartbeats, SQLite task queue (pending → queued → assigned → running → done/failed/paused/cancelled/awaiting approval/awaiting verification), retries, checkpoints, routing by RAM and measured speed | laptop | 17 | Large |
| 19 | **Model library + distribution**: registry table (repo, quant, size, sha256, licence, fits-which-phones), push to workers, verify hash | laptop | 17 | Medium |
| 20 | **Geeg Desktop**: Open WebUI/LibreChat for Chat + Prompts; coordinator web pages for Task Manager, Worker Dashboard, Model Library; LiteLLM for Model Selection | laptop | 18, 19 | Large |
| 21 | **Swarm tasks**: split a job into subtasks (research, extraction, drafting), fan out to workers, a second worker or the 0.8B checks results, the laptop model merges | laptop + workers | 18 | Large |
| 22 | **N30 ↔ swarm**: Geeg sends a task (on home Wi-Fi only), gets progress notifications and the result; consequential steps still confirmed on the N30 | N30 + laptop | 18, 16 | Medium |
| 23 | **Cloud by explicit request** in Desktop and by voice: labelled, one request, keys only on the laptop | laptop | 20 | Small |

### Order (cfg's pick, 2026-12-15: "Finish N30 Geeg first")

1. Running N30 work as is: phase 12 fixes → 12a text chat → 12b tuning → "Safe and measurable"
   (memory DB, tool log, timeouts, diagnostics).
2. Phase 16 conversation brain on the N30, then a tested build on the phone with a test guide
   (new questions and capabilities).
3. Only in the background meanwhile: download the model library (≈26 GB) to the laptop. No phone
   work for the swarm yet.
4. Then the swarm: phase 17 on one phone of each kind (P1, P2, P5, P7) before the rest → 18 → 19 →
   20 → 21 → 22 → 23.

### Laptop app status (2026-12-15, branch claude/project-thread-5m2v38, on top of PR 5)

*Built, tested (46 unit tests), not yet run on the laptop.* `laptop/swarm/laptop_app.py` adds to the
phase 18 coordinator without changing it: learning router (capability + heat limits, Thompson
sampling on quality per task kind and model, measured speed per worker), phase 21 swarm jobs
(plan → parts → cross-check → merge), phase 22 laptop side (`/handoff` with long-poll progress and
feedback, OpenAI-compatible `/v1` with `geeg-<TaskPlacement.Job>` models, phone-scoped token) and a
first phase 20 Desktop page. The N30 side of phase 22 is unchanged (`phoneOnly` stays on). Details:
`docs/LAPTOP_APP.md`.
### Swarm tuning and split model (2026-12-15)

- All 8 workers serve (P3, P4, P6, P8 set up; P8 picked 2B Q8_0, 4B is 3.3 t/s). `tune.py` turns
  each phone into a compute box: 24–56 apps disabled, animations/radios/scanning off, no suspend,
  no Doze, big cores kept online and llama-server pinned at nice -10, charge held at 40–80 %
  (OnePlus, Pixels). Undo file per phone. Gains 1–5 % in short benches; the bigger fix is that idle
  phones no longer lose half their big cores (core_ctl). P7 moved to 4B Q4_K_M (5.7 t/s, faster
  than IQ4_XS on ARM). Heat is the limit: a small fan per phone is the next speedup.
- One model across phones (llama.cpp RPC) is slower than one phone or the laptop: 9B 1.5 t/s on one
  phone, 1.8 on two (USB), 0.95 on Wi-Fi, 1.4 on four; 27B 2.3 t/s on the laptop, 0.54 with phones
  added. Swarm design stays one task per phone, big models on the laptop (`laptop/swarm/results/split-model.md`).
- Kept on the phones on purpose: Play services, Play Store, location and the owner's own apps.
## Conversation and project memory (cfg's spec, 2026-12-15 13:32)

Status: built in `app.geeg.mind`, switches "Smart conversation" and "Projects and memory" (off by default).
Covers: persona and clarification rules, short context from notes / project / older turns, projects with
tasks and decisions, "where were we". Not yet: agentic multi-step workflows, laptop project work (waits
for the laptop expansion), embeddings search (keyword match for now).

### Phase 12 — conversational call (2026-12-15)
Built: greeting, thinking filler, faster first words, voice hang-up, phone tools and project memory in
calls, screen-off calls (foreground service), phone-talk prompt. Next: backchannel while cfg talks,
model-picked tools under 8 s.

## Geeg's mind (cfg, 2026-12-15 20:33): see docs/MIND_SPEC.md
M1 playbook knowledge, M2 personality that grows (bounded, logged, resettable), M3 categorised memory
in one SQLite store (merges with "Safe and measurable"), M4 conversation signals and follow-ups,
M5 cfg's voice (word fixes, then a voice-sample screen, then a Moonshine fine-tune on the laptop, each
kept only if WER drops). Build after the conversational call, before the swarm.

## What is next, exact order with sources (2026-12-15 20:45Z): see docs/NEXT_STEPS.md

## Base memory starter pack (2026-12-15): see docs/BASE_MEMORY.md
Built: seed_v1 (self, about cfg, 22 learning/thinking how-tos) loaded into geeg_memory.db. Next: Kiwix offline lookup, nightly reflection.

## Finish plan to Geeg v1 (Dec 16, 2026): the one plan everything now follows

cfg asked for every piece in progress to come together into one finished product. The full plan,
with owners, starting points, done-when checks and live status, is **docs/FINISH_PLAN.md**. It is
the master for the work from here: new work goes in there as a step. In order:

1. One N30 app: PR 3 (hearing, power-button call, screen control) merged and installed. The wake
   word stays off (cfg's choice) and moves to after v1.
   - 1b: safety pieces (backup before every install, diagnostics, tool calls under 8 s).
   - 1c: command fixes from a 195-phrase replay.
2. Phone fast on its own (about 3 s to the first word with the laptop away).
3. The laptop app as the main hub. It delegates, writes a prompt per model and delivers whole
   products, including images, Spotify and HomeHub by voice. Item 10 is the routing ladder: fastest
   first while cfg waits (cfg confirmed this on Dec 15 at 10:48 PM). The phones do checks, job
   parts, overnight work and practice runs, and every real answer is checked on another device
   before it counts. Sources: docs/research/ROUTING_LADDER_RESEARCH.md.
4. Worker phones as capable devices: tuned, models picked by tests, coding and research in Termux,
   a per-phone work memory, and a teacher loop.
5. The Together test: spoken requests go from the N30 to the laptop and the swarm and come back
   spoken. The bars include cache reuse, USB and Wi-Fi switching, and cfg's blind scoring against
   the Claude and ChatGPT voice apps.
6. One code line: merge the PR stack into main (needs cfg's yes) and tag Geeg v1.
7. One mind across the three devices (docs/MIND_THREE_DEVICES.md, approved by cfg). The N30 is the
   master, the laptop is the thinker and the workers are the hands.
