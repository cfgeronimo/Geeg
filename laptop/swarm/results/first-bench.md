# First worker bench (2026-12-15)

llama.cpp b13304 (`2dbf557c4`), CPU only, `llama-bench -p 128 -n 64 -r 2`, run as root from
`/data/geeg`. Speeds in tokens/s. "big" = pinned with `taskset` to the fast cores.
Free RAM = lowest `MemAvailable` sampled every 2 s during the run. Temp = hottest CPU zone seen.
P2 temperatures are approximate (±5 °C): that run read the SD835 zones with the first parser and
was rescaled afterwards. Raw rows: `bench-raw.jsonl`. Phones were on USB power, at room temperature.

| ID | Model | Threads | Cores | Prompt t/s | Gen t/s | Free RAM MB | Temp °C |
|---|---|---|---|---|---|---|---|
| P1 | 2B Q8_0 | 2 | any | 10.56 | 4.63 | 2883 | 85 |
| P1 | 2B Q8_0 | 4 | big 4-7 | 19.36 | 5.29 | 2870 | 96 |
| P1 | 2B Q8_0 | 4 | any | 19.26 | 5.31 | 2883 | 95 |
| P1 | 4B Q4_K_M | 2 | any | 2.08 | 1.54 | 4717 | 80 |
| P1 | 4B Q4_K_M | 4 | big 4-7 | 3.92 | 2.58 | 4710 | 95 |
| P1 | 4B Q4_K_M | 4 | any | 3.96 | 2.62 | 4700 | 96 |
| P2 | 2B Q8_0 | 2 | any | 10.62 | 4.63 | 1345 | ~80 |
| P2 | 2B Q8_0 | 4 | big 4-7 | 18.52 | 5.42 | 1366 | ~90 |
| P2 | 2B Q8_0 | 4 | any | 19.45 | 5.49 | 1335 | ~100 |
| P2 | 4B IQ4_XS | 2 | any | 1.96 | 1.50 | 3208 | ~80 |
| P2 | 4B IQ4_XS | 4 | big 4-7 | 3.52 | 2.40 | 3204 | ~100 |
| P2 | 4B IQ4_XS | 4 | any | 3.63 | 2.45 | 3186 | ~100 |
| P5 | 0.8B Q8_0 | 2 | big 6-7 | 82.08 | 14.42 | 1047 | 54 |
| P5 | 0.8B Q8_0 | 2 | any | 79.95 | 14.48 | 1125 | 53 |
| P5 | 0.8B Q8_0 | 4 | any | 75.73 | 13.24 | 1110 | 52 |
| P5 | 2B Q4_K_M | 2 | big 6-7 | 30.70 | 7.77 | 737 | 59 |
| P5 | 2B Q4_K_M | 2 | any | 30.73 | 8.76 | 609 | 58 |
| P5 | 2B Q4_K_M | 4 | any | 11.31 | 7.65 | 656 | 57 |
| P7 | 4B Q3_K_M | 2 | any | 5.88 | 3.75 | 1811 | 86 |
| P7 | 4B Q3_K_M | 4 | big 4-7 | 9.75 | 5.34 | 2162 | 85 |
| P7 | 4B Q3_K_M | 4 | any | 9.80 | 5.04 | 2081 | 86 |
| P7 | 4B IQ4_XS | 2 | any | 5.04 | 3.58 | 2384 | 86 |
| P7 | 4B IQ4_XS | 4 | big 4-7 | 8.30 | 5.17 | 2486 | 85 |
| P7 | 4B IQ4_XS | 4 | any | 8.41 | 5.19 | 2478 | 85 |

No model failed to load and no phone dropped under 400 MB free (lowest: P5 at 609 MB).

## Picks per phone type (what the boot service now serves)

| Phones | Model | Threads / cores | Context | Why |
|---|---|---|---|---|
| P1–P4 OnePlus 5T / 5 (SD835) | 2B Q8_0 | 4, big cores (`f0`) | 4096 | ~5.3 gen t/s; 4B is only ~2.5 t/s and runs at ~95 °C. P1 keeps 4B Q4_K_M on disk for slow "quality" jobs. |
| P5, P6 Moto G 5G 2024 | 2B Q4_K_M | 2, any core | 2048 | Only 2 fast cores: 4 threads halves prompt speed. ~600 MB left free, so small context. |
| P7 Pixel 4 (SD855) | 4B IQ4_XS | 4, big cores (`f0`) | 2048 | Same speed as Q3_K_M (~5.2 gen t/s) at better quality; 4B is usable here. |
| P8 Pixel 4a (SD730G) | not measured; start with 2B Q8_0, 2 threads (`c0`) | | | 2 fast cores like the Moto, more RAM |
| verifier / router (any) | 0.8B Q8_0 | 2 | 2048 | ~80 prompt / 14 gen t/s on the Moto |

Heat: the SD835 and SD855 phones reach 85–100 °C under 4 threads with no case fan. For long
swarm jobs, prefer 2–3 threads there or a cooling pause between tasks (phase 18 routing).
