# Geeg — Phase 1 spec

Geeg (said "Geej") is a personal Android assistant app. Phase 1 is a text chat app
that talks to three model providers with the owner's own API keys.

## Scope

In: text chat screen, settings (API keys, models, prices, daily caps), model router
with fallback, per-provider spend counter with daily cap, dark UI.

Out (do not build, do not stub UI for): voice, wake word, memory, laptop hand-off,
root features, accounts, analytics, any network call other than the three official
provider APIs.

## Hard rules

1. API keys are stored encrypted with a key held in the Android Keystore
   (AES-256-GCM, key alias `geeg_keys_v1`, non-exportable). Only ciphertext + IV is
   written to disk.
2. A key is never logged, printed, put in an exception message, shown back in full
   in the UI, placed in a `toString()`, saved in instance state, or sent anywhere
   except as the auth header to its own provider's official host. No HTTP logging
   interceptor in any build type. Types that hold a key override `toString()`.
3. `android:allowBackup="false"` and data-extraction rules exclude everything.
4. Official APIs only: `api.anthropic.com`, `api.openai.com`, `api.deepseek.com`,
   HTTPS only (`usesCleartextTraffic=false`; tests use the JVM, not the manifest).
   No third-party gateways or shims to other hosts.
5. Tests never use real keys and never call the real hosts. Base URLs are
   injectable so tests point at OkHttp `MockWebServer`.
6. Nothing in this repo installs to a phone. No `adb`, no `installDebug`,
   no connected tests.

## Stack

Kotlin 2.0.21, AGP 8.7.3, Gradle 8.10.2 (wrapper), JDK 17, compileSdk/targetSdk 35,
minSdk 26, Jetpack Compose (BOM 2024.12.01, Material 3), ViewModel + StateFlow,
kotlinx-coroutines, kotlinx-serialization-json, DataStore Preferences for
non-secret settings and spend, OkHttp. Manual dependency wiring in an
`AppContainer` (no Hilt). Single Gradle module `app`, package `app.geeg`.

Tests: JUnit4, kotlinx-coroutines-test, MockWebServer, Robolectric + Compose UI
test (`createComposeRule`) run as JVM unit tests via `gradlew testDebugUnitTest`.

Toolchain on this laptop: JDK `C:\Android\jdk-17`, SDK `C:\Android\sdk`
(`local.properties` holds `sdk.dir`; it is git-ignored). Build with
`JAVA_HOME=C:\Android\jdk-17`.

## Packages

- `app.geeg.keys` — `SecretCipher` (interface: encrypt/decrypt bytes),
  `KeystoreCipher` (AndroidKeyStore AES-GCM), `KeyStore` (`ApiKeyStore`: set / clear /
  has / get per provider, ciphertext in its own DataStore or SharedPreferences
  file). JVM tests use a fake `SecretCipher`; `ApiKeyStore` logic is tested with it.
- `app.geeg.providers` — `Provider` enum (`CLAUDE`, `CHATGPT`, `DEEPSEEK`),
  `ChatClient` interface:
  `suspend fun complete(model: String, messages: List<ChatMessage>, apiKey: ApiKey): ProviderResult`
  where `ProviderResult` is `Success(text, inputTokens, outputTokens, model)` or
  `Failure(kind, safeMessage)` with `kind` in
  `AUTH, RATE_LIMIT, SERVER, NETWORK, BAD_REQUEST, REFUSAL, EMPTY`.
  `safeMessage` never contains the key or raw request headers.
  One implementation per provider, each with an injectable base URL.
- `app.geeg.router` — `TaskKind` (`PLANNING_WRITING_CODE`, `QUICK_GENERATION`,
  `BULK_READING`), `TaskClassifier` (local heuristic, no network), `ModelRouter`.
- `app.geeg.spend` — `Pricing` (USD per million tokens in/out per provider,
  editable), `SpendStore` (per provider per local date), `SpendGuard` (cap check).
- `app.geeg.settings` — non-secret settings (model id per provider, prices, caps).
- `app.geeg.ui` — theme, chat screen, settings screen, navigation.

## Provider clients

Use the vendor's official SDK when it builds and runs on Android (minSdk 26) and
in JVM tests:

- Claude: `com.anthropic:anthropic-java` (OkHttp client, `baseUrl` injectable).
  Default model `claude-opus-5-5`. Do not send `temperature`, `thinking` or a forced
  `tool_choice`. Read `usage` for token counts. `stop_reason == refusal` maps to
  `Failure(REFUSAL)`. Read the SDK reference before writing code — do not guess
  class or method names:
  `C:\Users\10230\AppData\Local\Temp\claude\bundled-skills\2.1.346\2cd5ef6fc1efd7d183545ea8695a1e4f\claude-api\java\claude-api\README.md`
- ChatGPT: `com.openai:openai-java` against `https://api.openai.com/v1`.
- DeepSeek: DeepSeek's official API is OpenAI-compatible and DeepSeek's own docs
  say to use the OpenAI SDK with base URL `https://api.deepseek.com`; do that.

If an official SDK cannot be made to work on Android (dex/R8/minSdk problems) after
a real attempt, use plain OkHttp + kotlinx-serialization against the same official
endpoint for that provider and record why in `docs/DECISIONS.md`.

Model ids and prices are settings with defaults, so the owner can change them
without a new build. Defaults live in one file (`Defaults.kt`) with the date and
source they were taken from.

Requests are non-streaming in Phase 1. Timeouts: connect 20 s, read 180 s.
Max output tokens default 4096.

## Router

`TaskClassifier` picks a `TaskKind` from the latest user message (and total
conversation size):

- `BULK_READING` — very long input (pasted text over ~6,000 characters) or words
  like summarise / extract / "read this" with a long paste → DeepSeek first.
- `PLANNING_WRITING_CODE` — planning, project management, writing/drafting/editing,
  code (code fences, "function", "bug", "refactor", "plan", "roadmap", "draft",
  "email", "essay" …) → Claude first.
- `QUICK_GENERATION` — everything else (short questions, generation, lists,
  ideas) → ChatGPT first.

Fallback order after the first choice is the remaining providers in the fixed
order Claude, ChatGPT, DeepSeek.

The chat screen has a model chip: Auto (default), Claude, ChatGPT, DeepSeek. A
manual pick puts that provider first; fallback still applies.

`ModelRouter.send(conversation)` walks the order:

- skip a provider with no key (`NO_KEY`), or whose spend today has reached its
  daily cap (`CAP_REACHED`);
- call the provider; on `Success` record spend and return, with the list of
  earlier attempts so the UI can say "Claude failed (rate limit) — answered by
  ChatGPT";
- on `Failure` of kind `AUTH, RATE_LIMIT, SERVER, NETWORK, EMPTY, BAD_REQUEST` try
  the next; `REFUSAL` also tries the next;
- if every provider was skipped for `NO_KEY` → result `NeedsKey` and the chat
  shows a clear "Add an API key in Settings" message with a button to Settings;
- otherwise → `AllFailed(attempts)` with a plain message per provider.

Cancelling (leaving the screen / pressing stop) cancels the call and does not
fall through to the next provider.

## Spend

Cost of a call = input tokens × input price + output tokens × output price
(prices in USD per million tokens). Stored as integer micro-dollars per provider
per local calendar date; older days are kept for a simple "today" readout only
(prune entries older than 30 days). Daily cap per provider in USD set in Settings;
default 1.00 USD each; 0 means the provider is blocked; a blank cap is invalid.
The check happens before a call (spent today ≥ cap → skip). Day rollover uses an
injectable `Clock`. Writes are atomic and safe under concurrent calls.

Settings shows per provider: spent today / cap, and a "Reset today" button.
The chat's top bar shows a small total for today.

## UI

Dark only. Claude-like: warm near-black background (`#1F1E1D`), surface
`#262624`, raised `#30302E`, text `#F5F4EF`, muted text `#A6A39A`, accent clay
`#D97757`, hairline borders, generous padding, serif (system `FontFamily.Serif`)
for assistant text and the empty-state greeting, sans for controls. No gradients,
no glass. Edge-to-edge, IME padding handled.

Chat screen: top bar (title "Geeg", today's spend, settings icon); message list
(user bubbles right in raised surface, assistant text left without a bubble, a
small caption under each answer naming the provider/model and any fallback);
empty state greeting; composer at the bottom (multi-line field, model chip, send
button that becomes stop while a call runs); typing indicator; error rows with
Retry; "New chat" action. Messages are selectable/copyable. The conversation
lives in the ViewModel only (no history on disk in Phase 1).

Settings screen: one card per provider — status ("Key saved" / "No key"),
password-style field to enter a new key (never pre-filled with the saved key),
Save and Remove buttons, model id field, input/output price fields, daily cap
field, spent today. Inputs are validated with plain error text. Key fields
disable autofill/suggestions/clipboard history exposure as far as Compose allows
(`KeyboardType.Password`, no autocorrect) and the Activity sets `FLAG_SECURE`
while Settings is visible.

Accessibility: content descriptions on icon buttons, 48 dp touch targets,
contrast at least 4.5:1 for text.

## Tests (all on the JVM)

- key store: round trip with the fake cipher, clear, has; ciphertext on disk does
  not contain the plaintext; `toString()` of key holders is redacted;
  `KeystoreCipher` itself is not covered on the JVM (needs a device) — say so.
- each provider client against MockWebServer: success parsing + token usage,
  correct path and auth header, 401/429/500, malformed body, timeout/network drop,
  refusal; failure messages do not contain the key.
- classifier table tests; router: order per task kind, manual pick, skip no-key,
  skip cap reached, fallback on each failure kind, `NeedsKey` with no keys at all,
  `AllFailed`, cancellation does not fall through, spend recorded only on success.
- spend: cost maths, cap edge (exactly at cap), day rollover, concurrency, reset.
- UI (Robolectric + Compose): no keys → sending shows the "Add an API key" message
  and the button opens Settings; with a fake router a reply renders with its
  caption; settings saves a key and then shows "Key saved" without showing the key.
- one end-to-end JVM test: real clients + real router + MockWebServer for all
  three, first provider returns 500, second answers.
- a test that scans captured log output / stdout during a provider call and a
  failure for the test key string and finds nothing.

## Working rules

One change at a time; each change ends with `gradlew testDebugUnitTest` green and
one git commit. Final check: `gradlew testDebugUnitTest assembleDebug lintDebug`.

Added 2026-12-15 (cfg): all testing can also be done by hand on the phone itself, live. The
automated tests above must still pass before every install, and every install on the N30 still needs
cfg's yes.

## Command depth rule (cfg, 2026-12-15)

Every command Geeg has or gets is written up in `docs/COMMANDS.md` before it is built, with the
same seven parts: **how it reads the request**, **how it decides**, **its source**, **fallbacks
when something fails**, **what needs cfg's yes**, **how it learns**, and **its tests**. The logic
that decides lives in plain Kotlin with JVM tests, behind a Settings switch that starts off. A
learned shortcut never skips a confirmation.

## Task routing rules: phone or laptop (cfg, 2026-12-15)

Before a task runs, `TaskPlacement` (in `app.geeg.assist`, switch off by default) picks the machine.
The model router still picks the model inside it. Full logic: `docs/COMMANDS.md`, section 14.

- **Phone:** quick answers, phone settings, opening apps, small scripts (Termux), anything offline.
- **Laptop:** coding and app builds, big-model thinking, long research, media-server jobs.
- **Laptop off or away from home:** builds and media jobs are queued (Wake-on-LAN tried once when
  home). Thinking and research get a short phone version, and cfg can queue the full one. Queued
  tasks run oldest first when the laptop is back, and expire after 24 h (cfg is told).
- **Low battery** (under 20%, not charging): heavy phone work moves to the laptop if it can be reached.
- **Results come back** as a short spoken line plus the full result on screen. Long jobs finish with a
  notification.
- **Yes rules don't change with the machine:** tier C asks wherever it runs. A queued risky task asks
  again when it runs, and an earlier yes does not carry over.
- **Learning:** "do that on the laptop" or "do it on the phone" counts double, and a failure counts
  toward the other machine. Two net votes flip the default for that kind of job. Votes can be wiped.

- **For now, phone only (cfg, 2026-12-15):** `phoneOnly` is on by default. Every task runs on the
  phone, heavy ones as the lighter phone version, and nothing is sent to or queued for the laptop.
  The laptop rules above apply once cfg says to expand to the laptop.

## Thinking mode rule (cfg, 2026-12-15)

The phone model's thinking mode is **off** for commands, tool calls, chat and calls. It is **on** only
for harder questions (maths, "why/how", comparisons, multi-step problems) and for research. Details
and budgets are in `docs/TOOLS.md`.
