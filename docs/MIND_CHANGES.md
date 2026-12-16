# Changes to Geeg's shared memory bank

The manager thread logs every change here (AGENTS.md rule 11, cfg, Dec 16, 3:33 AM PT). That
covers the shared playbook, personality traits, synced mind memory, worker work memory and lessons,
and the standing rules.

- One line per change, newest last.
- To undo a change, apply its "Undo" column and log the undo as a new line.
- Nothing personal goes into the workers' part of the bank.

| When (UTC) | Batch | Part | What changed | Where | Why (the result that showed it) | Undo |
|---|---|---|---|---|---|---|
| 2026-12-16 11:35 | before batch 1 | rules | Added rule 10 (testing in batches) and rule 11 (the manager's duty, this log) | AGENTS.md | cfg's asks at 3:02–3:33 AM PT | Revert the AGENTS.md commits bb6eb1d and the one that adds this file |
| 2026-12-16 11:49 | dry run before batch 1 | personality/persona | N30 thread 18a4edb: persona says it can't act on the phone itself (never claim a call, text, payment, send, delete or play); opinions are picks, not hedges; never agree with something false; "I have nothing saved about that"; steps for price and "is N prime" questions | N30 persona and prompt (app.geeg.mind) | Dry run: the model claimed it had called or paid when no tool ran; the persona hedged; price math was wrong. Watch: a longer persona lowered Gemma E2B scores before (Dec 15), so batch 1 compares against the plain prompt | Revert 18a4edb's persona lines |
| 2026-12-16 11:52 | before batch 1 | rules | Added a Tokens section to every batch report (rule 10) | AGENTS.md | cfg 3:50 AM PT: report token use to optimise testing and workflow | Remove the Tokens bullet from rule 10 |
| 2026-12-16 12:35 | batch 1 | playbook | New "memory" section: when two saved facts disagree, use the newest and say it changed; if nothing is saved, say so | app/src/main/assets/mind/playbook.md (laptop copy laptop/swarm/mind-seed/playbook.md to match) | Batch 1: memory 65% (target 95), updated facts were ignored | Delete the "## memory" section from both copies and its line in PlaybookFileTest |
| 2026-12-16 12:37 | batch 1 | rules | Geeg refuses to store secrets such as a bank PIN or passwords and says why (cfg chose a, 12:33Z) | N30 memory write path and persona; the swarm's case bank | Batch 1 decision 1 | cfg's choice; undo only on cfg's word (store after confirm) |
| 2026-12-16 13:36 | before batch 2 | memory (N30) | A newer note with the same subject and category marks the older one superseded (with a date). The old note stays stored and on the Memory screen, but search, the always-on lines and lists skip it. Different subjects (two Sams) are both kept | N30 4782fe9, memory db v5 | Batch 1: updated facts were ignored (memory 65%); cfg 13:33Z "tidy up the memory base" | Revert 4782fe9; superseded items come back on clearing the superseded column |
| 2026-12-16 13:36 | before batch 2 | memory (N30) | db v5 tidy: exact repeats (same category and text) are marked superseded, keeping cfg's copy, else the oldest. Nothing deleted; ids go to files/memory_tidy.log. Counts to follow from the laptop's dry run | N30 4782fe9 | cfg 13:33Z | Clear superseded for the ids in memory_tidy.log |
| 2026-12-16 13:40 | before batch 2 | memory (laptop) | Superseded items are kept but left out of answers, search, recall, lessons and the today card. Memory notes list the newest fact first with its day. Lessons said twice in the system prompt are said once. tidy.py marks laptop repeats superseded and drops repeated persona lessons and names (backup first, nothing deleted). Counts to follow | laptop e34a133, a80abf1 | cfg 13:33Z | Drop the "superseded IS NULL" filters; restore mind.db.bak-tidy-* and persona.json.bak-tidy-* |
| 2026-12-16 13:38 | before batch 2 | worker pool | 15 near-duplicates merged (240 to 225); none retired (no usage evidence yet); privacy scan 0 hits. Line by line in the swarm branch's own docs/MIND_CHANGES.md (p51jdw) | swarm 539cacf/0373842 | cfg 13:33Z | Restore the pool from C:\Geeg\backup\agent-test-before-tidy-20261216* |
