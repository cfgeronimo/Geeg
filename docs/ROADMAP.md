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
  phone's encrypted key store. The AI providers and Google APIs (phases 1 and 7) are the only internet
  calls.
- **Nothing onto the phone until cfg says yes**, per build.
- Each phase ends with JVM tests green, `assembleDebug lintDebug`, and a short on-phone check.

## Build order

cfg's items 1–6 are phases 2–7 here, in the same order. Suggested build order: **3 → 2 → 4 (no-root part) → 5 → 6 → 7**.
Voice output (3) is simpler than the wake word and is needed to hear replies anyway. The laptop service
from phase 5 is reused by phase 6.

| Phase | Feature | Needs | Size |
|---|---|---|---|
| 2 | Offline wake word | mic foreground service, ONNX Runtime, a trained "Geeg" model | Large |
| 3 | Female voice replies (Piper on phone) | sherpa-onnx, one Piper voice (~60 MB) | Medium |
| 4 | Phone control | mostly no root; root only for Wi-Fi | Medium |
| 5 | Hand-off to laptop | small LAN service on the laptop | Medium |
| 6 | Memory of past chats | exports from 3 providers, index on laptop, phase 5 | Large |
| 7 | Calendar and Gmail | Google OAuth, confirm before any send | Medium |

Speech-to-text after the wake word (so a spoken request becomes text) is needed by phases 2, 4 and 6.
Plan: Android's on-device recognizer first (`SpeechRecognizer`, offline language pack), Whisper via
sherpa-onnx later if accuracy is poor.

## Phase 2 — Offline wake word, screen locked

- **How:** openWakeWord's three ONNX models (melspectrogram → embedding → wake-word classifier) run
  through ONNX Runtime Android in a foreground service of type `microphone`, with a persistent
  notification. A custom "Geeg"/"Hey Geeg" model is trained on the laptop with openWakeWord's training
  notebook, using synthetic clips (it generates them with Piper), then copied into the app.
- **Limits:**
  - Android 14+ does not let an app *start* a microphone foreground service from the background. It must
    be started while Geeg is open (or from its notification) and then keeps running with the screen locked.
  - OxygenOS battery optimisation kills background services. Geeg must be set to "Unrestricted"
    battery use, or it will stop listening.
  - A made-up word needs tuning: expect false triggers (TV, talk) and misses until the threshold is set.
  - **Battery:** the mic and inference run all the time, about every 80 ms. *Estimate:* a few percent
    per hour on the N30's Snapdragon 695, so a full day of listening could take a large part of the
    battery. Measure with Battery usage before deciding. Options: listen only while charging, only on
    home Wi-Fi, or only on a schedule.
- **Remove:** switch off → service stops; delete `app.geeg.wakeword` and the model files.

## Phase 3 — Female voice replies with Piper on the phone

- **How:** sherpa-onnx (Android AAR) runs Piper VITS voices offline. Candidate female English voices:
  `en_US-amy`, `en_US-lessac`, `en_GB-jenny_dioco` (check each voice's licence on its model card).
  "Medium" quality is ~60 MB; download it once from Settings rather than bundling it in the APK.
- **Limits:** a long answer takes a moment to synthesize, so speak sentence by sentence as they are
  ready. Read out the reply text only, skipping code blocks and markdown. Adds RAM while speaking.
- **Remove:** switch off → replies are text only; delete `app.geeg.voice` and the voice file.

## Phase 4 — Phone control (Wi-Fi, brightness, open apps, read notifications)

Most of this does **not** need root:

| Action | Without root | With root |
|---|---|---|
| Brightness | `WRITE_SETTINGS` permission (user grants once) | — |
| Open apps | launch intents; `<queries>` in the manifest for package visibility | — |
| Read notifications aloud | `NotificationListenerService` (user grants once) + phase 3 voice | — |
| Wi-Fi on/off | not allowed since Android 10, only the system Wi-Fi panel | `svc wifi enable/disable` via `su` |

- **Root limits:** rooting needs an unlocked bootloader, which **wipes the phone**. Whether the N30
  variant can be unlocked depends on the model/carrier and must be checked first. After root
  (Magisk), Play Integrity fails, so banking and some payment apps may stop working, and OTA
  updates get harder. Recommendation: build the no-root part first and decide on root separately.
- Spoken commands map to a small fixed list of actions (no free-form shell). Notifications from
  apps on a block list are never read aloud.
- **Remove:** switch off and revoke the permissions; delete `app.geeg.control`.

## Phase 5 — Hand-off to the laptop over home Wi-Fi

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

## Phase 6 — Memory: past chats, indexed on the laptop, searched by voice

- **How:** cfg downloads the exports by hand: Claude (Settings → Privacy → Export data), ChatGPT
  (Settings → Data controls → Export), DeepSeek (its data export, if available on cfg's account).
  An importer on the laptop reads each export into one SQLite database with full-text search (FTS5),
  plus local embeddings for search by meaning, computed on the laptop. The phone asks the phase 5
  service ("what did I decide about X?"). The best matches go to the chosen model as context.
- **Limits:** export formats change without notice, so the importer must tolerate unknown fields.
  Exports arrive by email link and are manual, so the index is only as fresh as the last import.
  Snippets sent as context leave the laptop for whichever provider answers. Laptop only, never stored
  on the phone.
- **Remove:** delete the database and the importer; switch off on the phone.

## Phase 7 — Calendar and Gmail: read and summarise, ask before sending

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
