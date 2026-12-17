# Geeg 0.5

Geeg 0.5 beta is one build that brings every part together. The phone, the laptop and all eight worker phones now run it. Before it went out, it passed its tests and a check on all 8 worker phones: 47 cases ran, none failed and nothing crashed.

## Phone
- The N30 app is on 0.5. Saved memory moved to a new format and every item was kept.
- In memory, the newest fact wins, and Geeg says when something changed. Geeg won't store secrets such as PINs.
- Answers no longer claim an action ran when it didn't.
- Every tool and feature is switched on for testing: phone tools, smart conversation, projects and memory, the laptop hand-off, memory sync, screen tools, the "Hey Geeg" wake word, the second hearing engine and the Kokoro voice on calls.
- Geeg now tracks how often it gets a task right on the first try.

## Laptop
- The hub app is on 0.5. It keeps working when the laptop changes networks.
- New: a testing agent chat with a guided walkthrough of the live checks, a rotating task pool, and command-goal tests in the test loop.
- New: web access for the worker phones goes through the laptop, which checks every page before a phone sees it.
- Faster hand-offs: a step that can't finish fails fast to the next option instead of waiting.

## Swarm
- The worker phones run the models picked in the bake-off, and every phone that can also does coding work.
- Runs go in waves of at most three phones, with charging capped, so the laptop's power supply isn't overloaded.
- Test runs survive a dropped USB link, and the kill switch records who set it.
- The new worker features are switched on: a profile per worker, a code pipeline, model cross-checks, a sandbox, practice runs, lessons voting, and a skill library.

## Discord
- New updates channel. Full release notes like this one are posted here.
- Only full batch reports go to the reports channel. The bridge keeps running through power cuts and restarts itself.

## Fixes
- Test runs are steady: the laptop tests that failed depending on run order now pass.
- Worker phones no longer pause early while charging.
- Lock and timing fixes for running the tests on Windows.

## Known issues
- Asking about a saved date ("when is bin day?") can go to the date tool instead of memory. A fix is in progress.
- The first message right after an update can be lost. Sending it again works.
- One worker phone has a weak USB port, and one runs warm. Both are being worked around.
- The laptop's big model stays out of testing for now, and pictures are off, to keep the laptop's power steady.
- Batch 2 testing on 0.5 is next.
