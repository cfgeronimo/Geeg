# Geeg 0.5 beta

Geeg 0.5 beta is the first build that brings every part of Geeg together: the N30 phone app, the
laptop hub, the eight worker phones, the test loop, grading and the Discord hub. cfg asked for it
on Dec 16 at 1:36 PM PT: "compile any and all changes and updates... as version 0.5 beta of Geeg
as one full build". All times below are Pacific.

## Timeline
- **Dec 16, 6:45 AM:** the Batch Flow Process Test is written and approved at 6:49 AM
  (docs/BATCH_FLOW.md).
- **Dec 16, 6:40 AM:** the report layout changes to per-device sections with grouped questions
  (AGENTS.md rule 10).
- **Dec 16, 7:05 AM:** phone runs move to waves of 3 with a charge cap, after two laptop power cuts.
- **Dec 16, 1:36 PM:** 0.5 is requested. Every line merges cleanly, apart from conflicts in the
  docs.
- **Dec 16, 2:40 PM:** cfg approves the bake-off picks, and every capable phone also codes.
- **Dec 16, 2:58 PM:** the laptop is on 0.5. It also gets a fix so it keeps working on any network.
- **Dec 16, 3:30 PM:** N30 backups change to once every 12 hours, with a backup before any memory
  format change.
- **Dec 16, 3:46 PM:** the quick check passes on all 8 worker phones (47 run, 0 failed, 0 crashes).
- **Dec 16, 3:52 PM:** cfg approves the batch 2 changes and holds batch 2.
- **Dec 16, 4:12 PM:** the N30 is on 0.5. Memory moves to v5 with all 47 items kept.
- **Dec 16, 4:13–4:16 PM:** everything that was off by default is switched on, except the phone
  firewall, pictures and paid models on the phone. The laptop 9B is back in testing, and paid
  models are on for the laptop.
- **Dec 16, 4:15 PM:** the 0.5 notes are posted to the Discord updates channel.
- **Dec 16, 4:44 PM:** the speed change is kept on all 8 phones. On P7, writing speed goes from 8.7
  to 24.2 tokens a second.
- **Dec 16, 4:56 PM:** cfg holds batch 2 and starts manual testing. Batch 2 waits until usage
  resets.
- **Dec 16, 5:17 PM:** the N30 gets its last two fixes, after the quick check passes on all 8 phones (47 run, 0 failed). The bin-day question answers from memory. 0.5 is complete.

## What's in it, per device
**N30 phone**
- Memory: the newest fact wins and Geeg says it changed. Facts that were replaced are hidden. Geeg
  refuses to store secrets.
- Answers never claim an action ran when it didn't.
- First-try tracking.
- The look-up fix: a question about a saved date goes to memory, not the date tool.
- Paid-model privacy: a paid model gets only the newest message and nothing secret.
- Switched on:
  - all assist switches;
  - phone tools;
  - smart conversation;
  - projects and memory;
  - the laptop hand-off;
  - memory sync;
  - screen tools;
  - the "Hey Geeg" wake word;
  - the second hearing engine;
  - the Kokoro voice.
- Paid models are off on the phone.

**Laptop**
- The hub and the gate. The 9B is back in testing, with a 400-token limit, thinking off, a 25 s cut
  and a 60 s rest.
- The reranker searches in about 1 second.
- Paid models are on, with the Claude key set. ChatGPT and DeepSeek still need cfg's keys.
- New: a testing agent with a guided walkthrough of the live checks, a rotating task pool,
  command-goal tests, and a web gateway that checks every page before a phone sees it.
- Failing steps hand over to the next option at once instead of waiting.
- The media command fixes.
- It keeps working when the laptop changes networks.

**Worker phones P1–P8**
- Models are the bake-off picks.
- Speculative decoding (ngram) is on all 8.
- All 22 worker switches are on, including web access.
- Runs go in waves of 3 with a charge cap.
- Replay survives a dropped USB link, and the kill switch records who set it.

**Testing and grading**
- Worker bank v2.
- The grading contract: Opus judges the hard cases, Sonnet judges the rest, and Opus spot-checks
  1 in 10.
- grading.json records who judged what, the tokens used and the audit agreement.
- The split loop has command goals.
- 1,464 Python tests and 542 Android unit tests pass.

**Discord**
- An always-on bridge that survives power cuts.
- Only full batch reports are posted.
- An updates channel for release notes.

**Rules and docs (AGENTS.md)**
- Rules 1–11, including the 12-hour backups and the power rules.
- The Batch Flow (docs/BATCH_FLOW.md).
- The report layout.
- Device knowledge files (docs/devices/).
- The change log for shared memory (docs/MIND_CHANGES.md).

## Kept off on purpose
- The phone firewall (cfg).
- Pictures (cfg, laptop power).
- Paid models on the phone (cfg).
- Self-hosted search (it would need a download, which cfg declined).

## Known issues
- The split test loop's copy of the phone's command rules is a step behind the newest N30 rules. Two drift tests flag it (1569 of 1571 Python tests pass), and the copy gets synced next. The devices themselves are not affected.
- The wake word listener needs a restart after an install. Until the next build adds an automatic restart, it's done by hand.
- P2's USB port is weak and P8 runs warm. Both are worked around.
- The laptop's home static IP needs restoring when cfg is home.

## Next
- Batch 2 on 0.5, when cfg gives the go after usage resets.
- Then the together test, and cfg's yes to merge into main and tag v1.

The full change list with timestamps is in docs/CHANGELOG_0.5.md.
