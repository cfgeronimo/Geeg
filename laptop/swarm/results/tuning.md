# Worker tuning (2026-12-15)

`tune.py apply all` on P1–P8, then the same llama-bench runs as `first-bench.md` with
`bench.py --tuned` (worker server paused, llama-bench at nice -10 in the top-app group).
Raw rows: `bench-raw.jsonl` (rows with `"tuned": true`). Phones on USB power, room temperature, no fan.

## What tuning changes on each phone

| Change | How | Undo (in `/data/geeg/tune/undo.sh`) |
|---|---|---|
| Debloat | `pm disable-user --user 0` on an exact-name list in `tune.py` (Google media/assistant/wallet/AR/wallpapers/TTS, Chrome, OnePlus/Moto camera, gallery, backup, log and push services, Facebook/Amazon stubs). P1–P3 46 apps, P4 39, P5 26, P6 25, P7 24, P8 56. List per phone: `/data/geeg/tune/disabled.txt` | `pm enable <pkg>` per app |
| Settings | animations 0, screen timeout 15 s, brightness 1 (manual), Wi-Fi never sleeps, Wi-Fi/BLE scanning off, stay-awake off, cached-app freezer on, max 8 cached processes, Bluetooth and NFC off | original values restored |
| Boot script `geeg-tune.sh` (service.d) | CPU wake lock (no suspend with screen off), Doze off, swappiness 60 (Motos keep 100), core_ctl keeps the big cluster up, llama-server: nice -10, top-app cpuset/schedtune/uclamp group, re-pinned to the big cores every 30 s, temperatures logged every 5 min to `/data/geeg/tune/temps.log` | `touch /data/geeg/disable-tune`, script removed, values restored |
| Charge limit | OnePlus: `charging_enabled` off at 80 %, on at 40 %. Pixels: driver `charge_stop_level` 80 / `charge_start_level` 40. Motos: no limit knob found (only a current throttle), left alone | `charging_enabled 1`, Pixel levels back to 100 / 0 |
| One-off | `pm trim-caches`, `sm fstrim`, drop caches | nothing to undo |
| Load mode | plain mmap on all 8 (mlock was used on P1–P4, P8 until it froze P8 on 2026-12-15; no speed difference) | `serve.conf` `LOADMODE=""` |

Not touched: thermal throttling, battery protection, CPU governors, bootloader, partitions.
Kept on purpose: Google Play services, Play Store, WebView, location, and every app the owner
installed (Pokémon GO and its helpers, Discord, Jellyfin, LSPosed, AdAway, Magisk). Play services
and location were left on because those apps need them; say if the phones should drop them.

### The one tuning fix that matters most: big cores were being lost

On P3 after boot, llama-server had been started with `taskset f0` (4 big cores) but its mask was
`30` (2 cores). Qualcomm `core_ctl` parks big cores when the phone is idle, the kernel drops a
parked core from the process's mask, and never gives it back. A worker that had sat idle would then
answer the next request on half its cores. `geeg-tune.sh` now keeps the big cluster up
(`core_ctl/min_cpus`) and re-pins llama-server every 30 s. Short benches (fresh process) don't show
this, so the table below understates the gain for a long-running server.

### mmap vs --no-mmap

P3 2B Q8_0: mmap 19.6 / 5.59, no-mmap 19.5 / 5.78 t/s, both 20 s load. P6 2B Q4_K_M: mmap
29.1 / 8.65, no-mmap 30.9 / 8.29, both 15 s. No real difference, so mmap stays (pages can be shared
and dropped), with mlock where RAM allows. Lower swappiness only helps once the model is locked,
so the Motos (no mlock, only ~0.7 GB free) keep Android's 100.

## Before / after (best configuration per phone, tokens/s)

| ID | Model | Threads / cores | Before prompt | Before gen | After prompt | After gen | Free RAM MB after | Max CPU °C |
|---|---|---|---|---|---|---|---|---|
| P1 | 2B Q8_0 | 4 any | 19.26 | 5.31 | 20.28 | 5.60 | 3212 | 95 |
| P2 | 2B Q8_0 | 4 any | 19.45 | 5.49 | 19.51 | 5.72 | 1695 | 95 |
| P3 | 2B Q8_0 | 4 any | – | – | 19.21 | 5.61 | 1458 | 95 |
| P4 | 2B Q8_0 | 4 any | – | – | 19.54 | 5.80 | 2174 | 95 |
| P5 | 2B Q4_K_M | 2 (before: any, after: big 6-7) | 30.73 | 8.76 | 32.23 | 8.86 | 814 | 62 |
| P6 | 2B Q4_K_M | 2 any | – | – | 30.89 | 8.92 | 722 | 57 |
| P7 | 4B IQ4_XS | 4 any | 8.41 | 5.19 | 8.41 | 5.26 | 2575 | 85 |
| P7 | **4B Q4_K_M** (size up) | 4 any | – | – | **21.05** | **5.73** | 571 | 85 |
| P8 | 2B Q8_0 | 2 big 6-7 | 32.02 | 5.31 | 32.23 | 5.36 | 1584 | 94 |
| P8 | 4B IQ4_XS | 4 any | 5.21 | 3.30 | 5.18 | 3.33 | 2977 | 96 |

("–": not benched before tuning; P3/P4 are the same SoC as P2, P6 the same phone as P5.)
Generation gains are small (1–5 %): these phones are heat-bound, not software-bound. The SD835
and SD730G phones sit at 94–96 °C under load and throttle; the Motos stay near 60 °C.

Size-up tries: P5 2B Q8_0 dropped free RAM to 160–190 MB and was stopped (too big for 4 GB).
P8 4B stays at 3.3 t/s (< 4). P7 4B Q4_K_M is both better quality and faster than IQ4_XS
(IQ quants have slow ARM kernels: prompt 21 vs 8 t/s), so P7 moves to it. 4 threads on the Motos
stalled (little cores) and was stopped after 9 min; they stay at 2 threads.

## Picks now served

| Phones | Model | Threads / mask | Context | Load |
|---|---|---|---|---|
| P1–P4 | 2B Q8_0 | 4 / f0 | 4096 | mmap |
| P5, P6 | 2B Q4_K_M | 2 / c0 | 2048 | mmap |
| P7 | 4B Q4_K_M | 4 / f0 | 2048 | mmap |
| P8 | 2B Q8_0 | 2 / c0 | 4096 | mmap |

## Cheapest real speedup: a fan

The hot phones lose most of their speed to thermal throttling. A small 5 V USB fan per phone
(or one desk fan across the rack), with cases off, is the cheapest way to more tokens/s; the
software side is close to what these chips can give.

## Undo

Per phone: `adb -s <serial> shell su -c sh /data/geeg/tune/undo.sh`, then reboot
(or `py tune.py undo P3`). Copies of every phone's undo file: `C:\Geeg\workers\<ID>\undo.sh`.
Only switch the tuning off: `su -c touch /data/geeg/disable-tune` and reboot.
