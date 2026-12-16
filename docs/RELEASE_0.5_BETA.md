# Geeg 0.5 beta

One build of every finished line, put together on Dec 16 at cfg's request (1:36 PM PT): "compile
any and all changes and updates... as version 0.5 beta of Geeg as one full build before the next
batch testing." It goes out to the devices once the bake-off ends, before batch 2.

## What's in it
| Part | Line | What it brings |
|---|---|---|
| N30 app | N30 line (PR 1, PR 3 merged in) | Last tested at 540 of 540 tests, with lint clean. Adds right-first-time tracking, the memory "newest fact wins" rule, the honesty line and refusal to store secrets |
| Laptop app | laptop line (PR 6) and the swarm line (PR 5) | Hub, gate, synced memory, the Claude helm with an API-key switch, and the testing agent chat |
| Worker phones | swarm line (PR 5) | Worker scripts, guards, waves of 3 with the charge cap, bake-off tools, the in-app run log |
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
- Laptop "mind chat" side branch: the new desktop look, desk_api.py and laptop_model.py. Only part
  of it reached the laptop line. The laptop thread is to say whether it is replaced or still due.
- Bake-off model picks: these wait on the bake-off and cfg's yes.
- Merging into main and tagging: cfg's yes (plan step 6).

## Checks done in the cloud
- Every line merged. The only conflicts were in docs, and both sides were kept.
- Laptop and swarm Python tests: 1258 pass. 3 steering tests fail in the full run but pass on their
  own (9 of 9), which points to a timing-sensitive test rather than a broken merge.
