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
