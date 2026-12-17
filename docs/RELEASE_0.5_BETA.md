# Geeg 0.5 beta

**Geeg 0.5 beta is the first build that runs every part of Geeg together:** the N30 phone, the laptop hub, all eight worker phones, testing and grading, and the Discord hub. All three device groups are on 0.5, and the last check passed on all 8 phones (47 cases, 0 failed, 0 crashes).

## At a glance
- **Memory you can trust:** the newest fact wins, Geeg says when something changed, and it won't store secrets such as PINs.
- **Honest answers:** Geeg never says it did something it didn't do.
- **Faster phones:** speculative decoding on all 8 workers. P7 went from 8.7 to 24.2 tokens a second.
- **Everything on for testing:** every feature switch is on, except the few kept off on purpose (listed below).
- **Steady power:** phones run in waves of 3 with a charge cap, after two laptop power cuts.

## What's new
### N30 phone
- Memory moved to v5 and kept all 47 items. Replaced facts are hidden.
- A question about a saved date ("when is bin day?") answers from memory, not the date tool.
- Geeg tracks how often it gets a task right on the first try.
- A paid model only ever gets the newest message, and nothing secret.
- Switched on: phone tools, smart conversation, projects and memory, the laptop hand-off, memory sync, screen tools, the "Hey Geeg" wake word, the second hearing engine and the Kokoro voice.

### Laptop
- The 9B is back in testing, behind the gate: 400 tokens, thinking off, a 25 s cut and a 60 s rest.
- New testing agent: a guided walkthrough of the live checks, a rotating task pool and command-goal tests.
- New web gateway: every page is checked before a worker phone sees it.
- Search reranking takes about 1 second.
- A step that can't finish hands over to the next option at once.
- Paid models are on with the Claude key. ChatGPT and DeepSeek wait for keys.

### Worker phones (P1–P8)
- Each phone runs the model it won in the bake-off, and every phone that can also does coding work.
- All 22 worker switches are on, web access included.
- Runs survive a dropped USB link, and the kill switch records who set it.

### Testing and grading
- Worker case bank v2, and command goals in the split test loop.
- Grading: Opus judges the hard cases, Sonnet the rest, and Opus spot-checks 1 in 10. Every grade records who judged it and the tokens used.
- 1,464 Python tests and 542 Android unit tests pass.

### Discord
- The bridge is always on, survives power cuts and restarts itself.
- Only full batch reports are posted. Questions come to cfg in chat.
- This updates channel, for release notes.

### Rules and docs
- AGENTS.md rules 1–11, including backups every 12 hours and the power rules.
- The Batch Flow, the report layout, a knowledge file per device, and a change log for shared memory.

## Fixes
- The laptop keeps working when it changes networks.
- Batch 1 fixes: the newest memory note wins, percent chains multiply, and whole apps go to the laptop.
- Media command and voice call fixes from the live checks.
- Worker phones no longer pause early while charging.
- Test runs are steady: order-dependent laptop tests pass, and Windows lock and timing issues are fixed.

## Kept off on purpose
- The phone firewall, pictures (laptop power) and paid models on the phone: cfg's choice.
- Self-hosted search: it needs a download, which cfg declined.

## Known issues
- The wake word listener needs a manual restart after an install. The next build restarts it by itself.
- P2's USB port is weak and P8 runs warm. Both are worked around.
- The laptop's home static IP needs restoring when cfg is home.

## Still finishing for 0.5
- The v0.5-beta tag is being made from the laptop.
- The split test loop's copy of the N30 command rules is a step behind, and 2 drift tests flag it (1,569 of 1,571 Python tests pass). The architect is syncing it. The devices aren't affected.

## Next
- Batch 2 on 0.5, when cfg gives the go after usage resets.
- Then the together test, and cfg's yes to merge into main and tag v1.

## Appendix: how 0.5 came together (Dec 16, Pacific)
- 6:40–7:05 AM: new report layout, the Batch Flow, and phone waves of 3 after the power cuts.
- 1:36 PM: cfg asks for 0.5 as one full build.
- 2:40 PM: cfg approves the bake-off picks.
- 2:58 PM: laptop on 0.5. 3:46 PM: check passes on all 8 phones.
- 4:12 PM: N30 on 0.5. 4:13–4:16 PM: features switched on.
- 4:44 PM: speed change kept on all 8 phones.
- 5:17 PM: N30's last two fixes, the check passes again, and 0.5 is complete.

The full change list, with a time and commit for every change, is in docs/CHANGELOG_0.5.md.
