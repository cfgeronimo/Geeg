# One model split across phones (2026-12-15)

llama.cpp b13304 (`2dbf557c4`) RPC backend. Phones run `ggml-rpc-server` (built with
`RPC=1 sh build-android.sh`, 4 threads pinned to the big cores, local tensor cache `-c`), bound to
127.0.0.1 and reached from the laptop through `adb forward` (USB 2), except the one Wi-Fi run.
The laptop runs `llama-bench -ngl 99 -dev ...` so every layer sits on the listed devices.
`-p 64 -n 32 -r 1`. Worker servers were paused on the phones used, and restarted afterwards;
rpc-server stopped and its cache deleted after the test.

## Results (tokens/s)

| Model | Where | Link | Prompt | Generation |
|---|---|---|---|---|
| Qwen3.5 9B Q4_K_M (5.2 GiB) | P1 alone (OnePlus 5T 8 GB, 4 big cores) | – | 2.09 | **1.51** |
| | P1 + P7 | USB | 2.85 | **1.79** |
| | P1 + P7 | Wi-Fi | 2.75 | 0.95 |
| | P1 + P7 + P2 + P3 | USB | 2.52 | 1.41 |
| Qwen3.5 27B Q3_K_M (12.4 GiB) | laptop alone (GTX 1660 Ti, 22 layers on GPU, rest i7-9750H) | – | 19.92 | **2.34** |
| | laptop GPU + P1 + P7 + P2 + P3 | USB | 0.75 | 0.54 |

First load sends the weights over the link: ~4 min for 9B over USB, ~10 min for 27B. With `-c`
the phones cache tensors, so later loads are faster, but the cache takes the model's size on each phone.

## Why splitting does not pay here

- llama.cpp RPC splits **by layers**: each token passes through the phones one after another, so a
  split is never faster than the slowest phone's share, plus a network round trip per phone per token.
- These phones are memory-bandwidth and heat bound (2B Q8_0 ≈ 5.5 t/s). Two phones holding half a
  9B each still give ~1.8 t/s; four phones add hops and drop to 1.4.
- Wi-Fi halves it again (0.95 t/s): latency per hop, not bandwidth, is the limit.
- Adding phones to the laptop's 27B makes it 4× slower (2.34 → 0.54): the laptop's GPU and DDR4 are
  far faster than any phone, so the phones become the bottleneck.

## Other split tools looked at (not built)

| Tool | License | Fit | Verdict |
|---|---|---|---|
| prima.cpp (gitee.com/zonghang-li/prima.cpp) | MIT | Android only via Termux; needs ZeroMQ and HiGHS; tested models are Llama, Qwen 2.5 / QwQ, DeepSeek distills, **no Qwen3/3.5**; ring over Wi-Fi (its own numbers: ~1.5 t/s for 70B on PCs and phones mixed) | Skipped: no Qwen3.5 support and a Termux build with two extra libraries is well over 30 min. Revisit if the phones get Termux. |
| distributed-llama (github.com/b4rtaz/distributed-llama) | MIT | Tensor parallel (splits each layer, so phones work at the same time), 2^n nodes, own `.m` format (prebuilt Qwen3.5 9B Q40 ~5 GB download), Linux/macOS/Windows on ARM and x86, **Android not supported** | Not tried: needs an Android port and a second copy of every model in its format. It is the only design that could beat one phone, and only on a wired link. |

## Verdict and recommended setup

- **One task per phone.** Each worker serves its own small model (2B/4B at 5–9 t/s); the swarm gets
  its speed from running 8 tasks at once (≈45 t/s total), not from one big model.
- **Big models stay on the laptop.** 27B Q3_K_M on the laptop (2.3 t/s) is the "big brain"; 9B
  Q4_K_M on the laptop GPU is the fast strong model. Phones do research, extraction, drafting and
  checking, the laptop merges (phase 21).
- **Splitting only helps when a model does not fit anywhere else**, e.g. a 9B on phones alone with
  the laptop off. Then use 2 phones over USB (P1 + P7), never Wi-Fi, never more than 2.
- To revisit: distributed-llama (tensor parallel) on Linux phones, or a USB 3 / Ethernet link; a
  fan per phone raises every number here.

Commands (USB, for a re-run):

```sh
adb -s <serial> shell su -c 'cd /data/geeg/rpc; HOME=/data/geeg/rpc setsid taskset f0 /data/geeg/bin/ggml-rpc-server -H 127.0.0.1 -p 50052 -t 4 -c &'
adb -s <serial> forward tcp:50061 tcp:50052
llama-bench -m <gguf> --rpc 127.0.0.1:50061,127.0.0.1:50062 -dev RPC0/RPC1 -ngl 99
# afterwards: pkill rpc-server on the phone, rm -rf /data/geeg/rpc, adb -s <serial> forward --remove-all
```
