# Geeg 0.5 beta

One build of every finished line, put together on Dec 16 at cfg's request (1:36 PM PT): "compile
any and all changes and updates... as version 0.5 beta of Geeg as one full build before the next
batch testing." It goes out to the devices once the bake-off ends, before batch 2.

## What's in it
| Part | Line | What it brings |
|---|---|---|
| N30 app | N30 line (PR 1, PR 3 merged in) | Last tested at 540 of 540 tests, with lint clean. Adds right-first-time tracking, the memory "newest fact wins" rule, the honesty line and refusal to store secrets |
| Laptop app | laptop line (PR 6) and the swarm line (PR 5) | Hub, gate, synced memory, the Claude helm with an API-key switch, and the testing agent chat |
| Worker phones | swarm line (PR 5) | Worker scripts, guards, waves of 3 with the charge cap, bake-off tools, the in-app run log. Bake-off picks approved by cfg: 2B Q8 on P1 and P7, the Coder 1.5B router on P1 and P8 (every capable phone also codes), the worker agent with lockdown. Replay survives a lost adb reverse; the kill switch records who set it |
| Split loop | split line | Loop fixes: tools run only when the reply is that call alone, and the judge sees what the phone shows |
| Grading | grading line | Worker bank v2 and the grading contract (design steps 4, 5, 7, 19, 26), plus grading.json |
| Discord | Discord line (PR 7) | Always-on bridge, survives power cuts, #steer controls, posts only full batch reports |
| Rules and docs | manager line | AGENTS.md rules 1 to 11, the Batch Flow, report layout, device files, MIND_CHANGES |

The N30 app code here is the same as the N30 line's. The merge changed nothing under app/, so the
N30 thread's own tests and farm gate stand.

## Goes to each device after the bake-off
1. **Laptop:** pull this line into the app's worktree and restart the Geeg Laptop service, hidden.
   Take the lock first, and pull nothing while a phone wave runs.
2. **Worker phones P1 to P8:** push the worker scripts in waves of 3. Models are the bake-off picks,
   once cfg says yes.
3. **N30:** install the gated N30 build. It needs a green farm report on all 8, a verified backup
   and no call running. The N30 thread does this.

## Not in it yet
- Left for after 0.5: P2's weak USB port (needs cfg's hands), P8 heat (fewer threads), the laptop's
  home static IP when cfg is home, lock ownership by pid alone, fsync on result files, and a rerun
  of the laptop 9B.
- Merging into main and tagging: cfg's yes (plan step 6).

## Checks done in the cloud
- Every line merged. The only conflicts were in docs, and both sides were kept.
- Laptop and swarm Python tests: 1269 pass (8 skipped) after the laptop thread fixed 3 steering
  tests that broke when run after other tests.
- The laptop's old "mind chat" side branch is replaced by the main line and stays out.
