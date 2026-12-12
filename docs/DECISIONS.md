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
